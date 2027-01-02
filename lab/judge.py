"""Decide what a recorded run means: works, breaks, or untested, and why.

Order of suspicion: the lab first, then missing accounts, then the plugin. A
failure is only counted against a plugin when neither the lab nor a missing
account explains it.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ACCOUNT = re.compile(r"(api[ _-]?key|access[ _-]?token|auth[ _-]?token|\btoken\b.{0,40}(required|missing|not set|invalid)|credential|unauthori[sz]ed|"
                     r"\b40[13]\b|not logged in|log ?in (first|required)|needs[ -]auth|authenticat|[A-Z]{2,}_(KEY|TOKEN|SECRET|URL|HOST|ID)\b.{0,60}(required|missing|not set|must|undefined|empty|unset)|"
                     r"(missing|set|required|requires).{0,60}\b[A-Z][A-Z0-9]+_[A-Z0-9_]+\b)", re.I)
NOT_FOUND = [re.compile(p) for p in (
    r"/bin/sh: \d+: (\S+): not found", r"sh: (?:line \d+: )?(\S+): command not found", r"line \d+: (\S+): command not found",
    r"env: (?:.)?([\w.-]+)(?:.)?: No such file or directory", r"'([^']+)' is not recognized", r"The term '([^']+)' is not recognized",
    r"Executable not found in \$PATH: \"([^\"]+)\"", r"spawn (\S+) ENOENT", r"command not found: (\S+)")]
# The lab runs each command bare. A command that says what it wants first is not broken.
NEEDS_INPUT = re.compile(r"missing (required )?argument|^\s*usage:|\busage: |(run|use) [`/\w:.-]+ first|not (yet )?(initiali[sz]ed|configured|set ?up)|not a git repository|no .{0,40}(specified|provided|given)|is required|please (provide|specify)", re.I | re.M)
WINDOWS_ONLY = {"powershell", "powershell.exe", "cmd", "cmd.exe", "wscript", "cscript"}
UNIX_ONLY = {"osascript", "afplay", "say", "terminal-notifier", "notify-send", "pbcopy", "open", "xdg-open", "stat", "sw_vers", "aplay", "paplay"}
BUILT_IN_ENV = {"CLAUDE_PLUGIN_ROOT"}
HIDDEN = [re.compile(p) for p in (r"Traceback \(most recent call last\)", r"Cannot find module", r"command not found", r": not found$",
                                  r"is not recognized as", r"SyntaxError:", r"ModuleNotFoundError", r"syntax error near")]


def missing_program(text):
    for pattern in NOT_FOUND:
        match = pattern.search(text or "")
        if match:
            return match[1]
    return None


def failure(kind, where, evidence, **more):
    return {"kind": kind, "where": where, "evidence": (evidence or "")[-900:], **more}


def judge_hooks(session):
    """One failure per distinct hook that ended badly. Exit 2 is how a hook says no, so it is a note."""
    failures, notes, fired = {}, [], {}
    rows = [(h["event"], h.get("name") or h["event"], h["exit"], h.get("outcome"), h["stderr"], h["stdout"]) for h in session.get("hook_events", [])]
    streamed = {(r[0], r[2]) for r in rows}
    for h in session.get("hooks_log", []):                       # events the stream leaves out, such as SessionEnd
        if (h["event"], h["exit"]) not in streamed:
            rows.append((h["event"], h["event"], h["exit"], "error" if h["exit"] else "success", session.get("stderr", "") if h["exit"] else "", ""))
    for event, name, code, outcome, err, out in rows:
        fired[event] = fired.get(event, 0) + 1
        text = f"{err}\n{out}"
        program = missing_program(text)
        if outcome == "cancelled":
            # Background (async) hooks are cut off when the scripted session moves on or ends. That
            # is the lab's doing; a hook that really hangs shows as a session that did not finish.
            notes.append(f"{name} hook was still running when the session moved on")
        elif code == 2 and not program and not any(p.search(text) for p in HIDDEN):
            notes.append(f"{name} hook refused an ordinary step")
        elif code not in (0, None):
            if ACCOUNT.search(text) and not program:
                notes.append(f"{name} hook asks for an account")
            else:
                key = (event, program or re.sub(r"\d+|/\S+", "", text)[:80])
                failures.setdefault(key, failure("hook_failed", name, text, exit=code, program=program))
        elif any(p.search(err) for p in HIDDEN):
            failures.setdefault((event, "hidden"), failure("hook_hides_error", name, err, exit=0, program=program))
    return list(failures.values()), notes, fired


def judge_servers(session, asked=None, unset=False):
    failures, untested, ok = [], [], []
    logs = session.get("servers_log", {})
    for server in ((session.get("init") or {}).get("mcp_servers") or []):
        if server.get("source") not in (None, "plugin") or not server.get("name", "").startswith("plugin:"):
            continue
        short = server["name"].split(":", 2)[-1]
        alone = (asked or {}).get(short) or {}
        text = "\n".join([*logs.get(short, []), alone.get("err", ""), "" if alone.get("answered") else alone.get("out", "")]).strip()
        program = missing_program(text)
        if server.get("status") == "connected" or server.get("status") == "pending" and "Successfully connected" in text:
            ok.append(short)
        elif server.get("status") in ("needs-auth", "disabled") or (ACCOUNT.search(text) and not program):
            untested.append({"where": f"tool server {short}", "why": "needs an account or key"})
        elif alone.get("answered") and re.search(r"CONNECT_TIMEOUT|timed out", text):
            untested.append({"where": f"tool server {short}", "why": "its first start takes longer than Claude Code waits, for example while it downloads itself"})
        elif server.get("status") == "pending" and "Connection failed" not in text:
            untested.append({"where": f"tool server {short}", "why": "still starting when the session ended"})
        elif unset and not program:
            untested.append({"where": f"tool server {short}", "why": "needs its settings filled in first"})
        elif not alone and re.search(r"HTTP transport|https?://", text) and re.search(r"ENOTFOUND|ECONNREFUSED|\b(404|410|5\d\d)\b|timed? ?out", text, re.I):
            failures.append(failure("remote_server_down", f"tool server {short}", text))
        else:
            failures.append(failure("server_failed", f"tool server {short}", text, program=program))
    return failures, untested, ok


def judge(record):
    out = {"plugin": record["plugin"], "os": record["os"], "claude": record.get("claude"), "seconds": record.get("seconds"),
           "failures": [], "untested": [], "notes": [], "fired": {}, "servers_ok": [], "commands": len(record.get("commands") or [])}
    installed = record.get("install") or {}
    if installed.get("stage") == "catalog":                  # the lab's own catalog was refused: not the plugin's doing
        out["untested"].append({"where": "install", "why": "the lab could not offer it: " + (installed.get("message") or "")[-300:]})
        out["verdict"] = "untested"
        return out
    if not installed.get("ok"):
        gone = re.search(r"not found|could not read Username|Authentication failed|does not exist|404|403", installed.get("message", ""), re.I)
        out["failures"].append(failure("install_failed", "install", installed.get("message"), source_gone=bool(gone)))
        out["verdict"] = "breaks"
        return out
    if installed.get("needs_ssh"):
        out["failures"].append(failure("install_needs_ssh", "catalog entry", installed.get("ssh_message")))
    for item in record.get("checks") or []:
        if item["kind"] == "missing_file_in_text":
            out["notes"].append(f"{item['file']} mentions {item['detail']}, which is not in the plugin")
        elif item["kind"] == "does_not_parse" and item["file"].startswith("workflows/"):
            continue                                          # records made before checks.py skipped these
        elif item["kind"] == "windows_line_endings":           # harmful only where the script is really started, and then its hook fails
            out["notes"].append(f"{item['detail']} has Windows line endings")
        elif item["kind"] == "does_not_parse_here":
            out["notes"].append(f"{item['file']} does not parse here (newer Python only, or a file the plugin may not use)")
        else:
            out["failures"].append(failure(item["kind"], item["file"], item["detail"]))
    sessions = {s["name"]: s for s in record["sessions"]}
    main = sessions.get("main") or {}
    init = main.get("init") or {}
    for message in main.get("load_errors") or []:
        out["failures"].append(failure("load_error", "loading", message))
    for error in init.get("plugin_errors") or []:
        out["failures"].append(failure("load_error", "loading", json.dumps(error)))
    if main.get("timed_out") or not init:
        out["failures"].append(failure("session_did_not_finish", "session", main.get("stderr"), exit=main.get("exit")))
    seen = set()
    for name in ("main", "compact"):
        if name not in sessions:
            continue
        failures, notes, fired = judge_hooks(sessions[name])
        for item in failures:
            key = (item["kind"], item["where"], item.get("program"))
            if key not in seen:
                seen.add(key)
                out["failures"].append(item)
        out["notes"] += [n for n in dict.fromkeys(notes) if n not in out["notes"]]
        for event, count in fired.items():
            out["fired"][event] = out["fired"].get(event, 0) + count
    failures, out["untested"], out["servers_ok"] = judge_servers(main, record.get("asked"), bool(re.search(r"userConfig options? not yet set", (record.get("install") or {}).get("message") or "")))
    later = {s for name in ("compact", "again") if name in sessions for s in judge_servers(sessions[name])[2]}
    for item in [u for u in out["untested"] if u["where"].removeprefix("tool server ") in later]:
        out["untested"].remove(item)
        out["servers_ok"].append(item["where"].removeprefix("tool server "))
        out["notes"].append(f"{item['where']} misses Claude Code's 30 seconds on its first start and connects on the next")
    for item in [f for f in failures if f["where"].removeprefix("tool server ") in later]:
        failures.remove(item)                               # it set itself up during the first session
        out["servers_ok"].append(item["where"].removeprefix("tool server "))
        out["notes"].append(f"{item['where']} starts only from the second session on")
    out["failures"] += failures
    for name, one in sessions.items():
        if not name.startswith("command-"):
            continue
        text = ((one.get("result") or {}).get("text") or "") + "\n" + (one.get("stderr") or "")
        if one.get("timed_out"):
            out["failures"].append(failure("command_timeout", one["prompt"], text))
        elif re.search(r"Shell command failed|Shell command permission check failed", text):
            if ACCOUNT.search(text) and not missing_program(text):
                out["untested"].append({"where": one["prompt"], "why": "needs an account or key"})
            elif NEEDS_INPUT.search(text) and not missing_program(text):
                out["untested"].append({"where": one["prompt"], "why": "needs an argument or an earlier set-up step"})
            else:
                out["failures"].append(failure("command_failed", one["prompt"], text, program=missing_program(text)))
    for item in record.get("behaviour") or []:
        if not item["ok"]:
            out["failures"].append(failure("wrong_behaviour", item["check"], item["detail"]))
    out["behaviour_checks"] = len(record.get("behaviour") or [])
    for item in out["failures"]:
        program = (item.get("program") or "").strip("\"'").lower()
        if program:
            item["cause"] = ("windows_only_program" if program in WINDOWS_ONLY and record["os"] != "windows" else
                             "unix_only_program" if program in UNIX_ONLY else "missing_program")
    # A tool server that wants an account does not hide what else ran.
    ran = sum(out["fired"].values()) + len(out["servers_ok"]) + out["commands"] + len(init.get("agents") or [])
    out["verdict"] = "breaks" if out["failures"] else "untested" if out["untested"] and not (sum(out["fired"].values()) + len(out["servers_ok"]) + out["commands"]) else "works"
    out["ran_anything"] = bool(ran)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("records", nargs="+")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    for path in args.records:
        verdict = judge(json.loads(Path(path).read_text("utf-8")))
        if args.json:
            print(json.dumps(verdict))
            continue
        print(f"{verdict['plugin']} on {verdict['os']}: {verdict['verdict'].upper()}  fired={verdict['fired']} servers={verdict['servers_ok']} commands={verdict['commands']} {verdict['seconds']}s")
        for item in verdict["failures"]:
            print("   -", item["kind"], "|", item["where"], "|", item.get("program") or "", "|", item["evidence"][-160:].replace("\n", " / "))
        for item in verdict["untested"]:
            print("   ?", item["where"], "|", item["why"])
        for item in verdict["notes"]:
            print("   .", item)


if __name__ == "__main__":
    sys.exit(main())
