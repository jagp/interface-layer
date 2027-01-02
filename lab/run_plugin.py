"""Install one plugin in a clean home folder, run it in real Claude Code against
the fake model, and write down what happened. One plugin in, one JSON file out.

    python lab/run_plugin.py --spec spec.json --out result.json [--home DIR]

A spec is one entry as it stands in a plugin catalog: {"name", "source", ...}.
This file only records. judge.py decides what counts as broken.

Run it on throwaway machines only: it executes whatever the plugin ships.
The environment handed to the plugin is an allowlist, so no token or key of the
machine reaches it.
"""
import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import checks
import fake_model

WINDOWS = os.name == "nt"
KEEP_ENV = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PROGRAMDATA", "COMMONPROGRAMFILES", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "LANG",
            "PSMODULEPATH", "PSMODULEANALYSISCACHEPATH", "ALLUSERSPROFILE", "PUBLIC", "COMPUTERNAME", "PROGRAMW6432", "COMMONPROGRAMW6432", "SHELL", "USER", "USERNAME", "LOGNAME",
            # only set where a proxy is the sole way out; never holds a key on CI machines
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", "GIT_SSL_CAINFO"}
SECRET = re.compile(r"(gh[pousr]_\w{20,}|sk-[\w-]{20,}|AKIA\w{16})")
NOT_ON_UNIX = ("powershell", "powershell.exe")
TAIL = 1500                                  # characters of output kept per event
MAX_COMMANDS = 25                            # slash commands tried per plugin


def tail(text):
    return SECRET.sub("[removed]", (text or "").strip())[-TAIL:]


def real_folder(path):
    """Create a folder and return its full plain path. Windows can answer with a \\\\?\\ path
    when folders are being made beside it; cmd.exe refuses such a path as a working folder."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return Path(str(path.resolve()).removeprefix("\\\\?\\"))


def without_programs(place, copy, names):
    """place itself, or, if it holds one of names, a folder of links to everything else in it."""
    if not any((Path(place) / name).exists() for name in names):
        return place
    copy.mkdir(parents=True, exist_ok=True)
    for item in Path(place).iterdir():
        if item.name not in names and not (copy / item.name).is_symlink():
            (copy / item.name).symlink_to(item)
    return str(copy)


def clean_env(home, base_url):
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP_ENV}
    temp = home / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp),
               ANTHROPIC_BASE_URL=base_url, ANTHROPIC_API_KEY="lab-not-a-key", IS_SANDBOX="1",
               DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", ENABLE_TOOL_SEARCH="false",
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", CI="1")
    if WINDOWS:
        env.update(APPDATA=str(home / "AppData" / "Roaming"), LOCALAPPDATA=str(home / "AppData" / "Local"),
                   HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):])
        # Only the module folders a normal PC has. PSMODULEANALYSISCACHEPATH (kept above) is
        # the CI machine's ready index of them; without it every PowerShell start takes 20 s.
        env["PSMODULEPATH"] = ";".join([os.environ.get("ProgramFiles", "C:\\Program Files") + "\\WindowsPowerShell\\Modules",
                                        os.environ.get("SystemRoot", "C:\\Windows") + "\\System32\\WindowsPowerShell\\v1.0\\Modules"])
        env = {k: v for k, v in env.items() if k != "PSModulePath"}
        for key in ("APPDATA", "LOCALAPPDATA"):
            Path(env[key]).mkdir(parents=True, exist_ok=True)
    else:
        # CI images add programs a user's Mac or Linux machine does not have. Take them off PATH
        # altogether: a stand-in that only fails would still be found by "command -v".
        # LAB_ALLOW_POWERSHELL=1 lets a real one through, to test a PowerShell plugin away from Windows.
        if not os.environ.get("LAB_ALLOW_POWERSHELL"):
            env["PATH"] = os.pathsep.join(without_programs(place, home / "path" / str(number), NOT_ON_UNIX)
                                          for number, place in enumerate(env["PATH"].split(os.pathsep)))
    return env


def run(args, cwd, env, timeout, stdin=None):
    """Run to completion or kill the whole process tree. Output goes through files,
    because a leftover background child would hold a pipe open forever."""
    exe = shutil.which(args[0], path=env.get("PATH")) or args[0]
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as fed:
        fed.write((stdin or "").encode())
        fed.seek(0)
        start = time.time()
        extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
        try:
            proc = subprocess.Popen([exe, *args[1:]], cwd=cwd, env=env, stdin=fed, stdout=out, stderr=err, **extra)
        except OSError as error:
            return {"exit": None, "out": "", "err": str(error), "ms": 0, "timed_out": False}
        timed_out = False
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        if WINDOWS:
            if timed_out:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            try:                                     # also ends servers the plugin left behind
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if timed_out:
            proc.wait(30)
        texts = []
        for handle in (out, err):
            handle.seek(0)
            texts.append(handle.read().decode("utf-8", "replace"))
    return {"exit": proc.returncode, "out": texts[0], "err": texts[1], "ms": int((time.time() - start) * 1000), "timed_out": timed_out}


def json_lines(text):
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            yield item


def steps_for(work):
    """What the fake model asks Claude Code to do: every common tool once, one failing
    command, a subagent and a worktree, so that each kind of hook has a reason to fire."""
    note = str(work / "note.txt")
    return [
        ("Write", {"file_path": note, "content": "one\n"}),
        ("Read", {"file_path": note}),
        ("Edit", {"file_path": note, "old_string": "one", "new_string": "two"}),
        ("Write", {"file_path": str(work / "app.py"), "content": "print('hi')\n"}),
        ("Write", {"file_path": str(work / "app.ts"), "content": "export const a: number = 1;\n"}),
        ("Glob", {"pattern": "*.txt"}),
        ("Grep", {"pattern": "two"}),
        ("Bash", {"command": "echo hello", "description": "Say hello"}),
        ("Bash", {"command": "git add -A && git commit -q -m lab-commit", "description": "Commit the notes"}),
        ("Bash", {"command": "exit 3", "description": "Fail on purpose"}),
        ("Agent", {"description": "Lab helper", "prompt": fake_model.SUBAGENT_MARK + " run one command", "subagent_type": "general-purpose"}),
        ("EnterWorktree", {"name": "lab-tree"}),
    ]


HOOK_DONE = re.compile(r"^(\S+) \[(?:DEBUG|ERROR)\] (?:Hooks: )?(\w+)(?::(\S*))? \[(.*)\] (?:\(plugin [^)]*\) )?(?:completed|finished) with status (-?\d+)(?: \((\d+)ms\))?")
MCP_LINE = re.compile(r"MCP server \"plugin:[^:\"]*:([^\"]+)\":? (.*)")
LOAD_ERROR = re.compile(r"Plugin loading errors: (.*)|\[ERROR\] (.*(?:hooks module|[Pp]lugin).*)")


def read_debug(path):
    """Pull hook results, tool-server errors and load errors out of Claude Code's debug log."""
    hooks, servers, load_errors = [], {}, []
    if not path.exists():
        return hooks, servers, load_errors
    for line in path.read_text("utf-8", "replace").splitlines():
        done = HOOK_DONE.match(line)
        if done:
            hooks.append({"event": done[2], "matcher": done[3] or "", "command": done[4][:400], "exit": int(done[5]),
                          "ms": int(done[6]) if done[6] else None})
        server = MCP_LINE.search(line)
        if server and re.search(r"stderr|failed|error|connected|auth|missing|invalid|not set|skipp", server[2], re.I):
            servers.setdefault(server[1], []).append(server[2][:600])
        load = None if "MCP server" in line or "] Hook " in line else LOAD_ERROR.search(line)
        if load:
            message = (load[1] or load[2]).strip()[:600]
            if message not in load_errors:
                load_errors.append(message)
    return hooks, servers, load_errors


def wait_for_servers(log, longest=60):
    """Hold the conversation until every tool server has either connected or failed. Many fetch
    themselves on first use (npx, uvx), and a person would not type faster than that."""
    until = time.time() + longest
    while time.time() < until:
        text = log.read_text("utf-8", "replace") if log.exists() else ""
        begun = set(re.findall(r'MCP server "(plugin:[^"]+)": Starting connection', text))
        ended = set(re.findall(r'MCP server "(plugin:[^"]+)":? (?:Successfully connected|Connection failed|HTTP Connection failed)', text))
        if begun <= ended:
            return
        time.sleep(0.5)


def session(prompt, work, env, logs, name, timeout, more=()):
    log = logs / f"{name}.log"
    done = run(["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--include-hook-events",
                "--dangerously-skip-permissions", "--debug-file", str(log), *more], work, env, timeout)
    events = list(json_lines(done["out"]))
    hooks, servers, load_errors = read_debug(log)
    init = next((e for e in events if e.get("subtype") == "init"), {})
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    return {"name": name, "prompt": prompt, "exit": done["exit"], "timed_out": done["timed_out"], "ms": done["ms"], "stderr": tail(done["err"]),
            "hook_events": [{"event": e.get("hook_event"), "name": e.get("hook_name"), "exit": e.get("exit_code"), "outcome": e.get("outcome"),
                             "stdout": tail(e.get("stdout")), "stderr": tail(e.get("stderr"))}
                            for e in events if e.get("subtype") == "hook_response"],
            "hooks_log": hooks, "servers_log": {k: [tail(x) for x in v[-12:]] for k, v in servers.items()}, "load_errors": [tail(x) for x in load_errors],
            "init": {k: init.get(k) for k in ("plugins", "plugin_errors", "mcp_servers", "tools", "slash_commands", "skills", "agents")} if init else None,
            "result": {"is_error": result.get("is_error"), "text": tail(str(result.get("result", "")))} if result else None}



def install(spec, home, env):
    """Install through a one-plugin catalog that copies the entry, so the plugin is
    fetched the same way it is for a user of the original catalog."""
    catalog = home / "catalog"
    (catalog / ".claude-plugin").mkdir(parents=True)
    entry = {k: v for k, v in spec.items() if not k.startswith("_")}
    (catalog / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "lab", "owner": {"name": "lab"}, "plugins": [entry]}), encoding="utf-8")
    source = entry.get("source")
    if isinstance(source, str) and spec.get("_root"):       # fixtures: a folder beside the catalog
        shutil.copytree(Path(spec["_root"]) / source, catalog / source, dirs_exist_ok=True)
    added = run(["claude", "plugin", "marketplace", "add", str(catalog)], home, env, 120)
    if added["exit"] != 0:
        return {"ok": False, "stage": "catalog", "message": tail(added["out"] + added["err"])}
    done = run(["claude", "plugin", "install", f"{spec['name']}@lab", "--json"], home, env, 300)
    if done["exit"] != 0 and re.search(r"timed? ?out|early EOF|RPC failed|Could not resolve|reset by peer|50[234]", done["out"] + done["err"], re.I):
        time.sleep(15)                                       # one retry: the network, not the plugin
        done = run(["claude", "plugin", "install", f"{spec['name']}@lab", "--json"], home, env, 300)
    report = next(json_lines(done["out"]), {})
    ok = done["exit"] == 0 and report.get("outcome", "ok") == "ok"
    short = isinstance(source, dict) and re.fullmatch(r"[\w.-]+/[\w.-]+", source.get("url", ""))
    if not ok and short and re.search(r"git@github\.com|publickey|ssh", done["out"] + done["err"]):
        # Claude Code fetches "owner/name" over SSH, which fails without a GitHub SSH key. That is the
        # catalog entry's fault; note it, and test the same commit of the plugin by its full address.
        shutil.rmtree(catalog)
        run(["claude", "plugin", "marketplace", "remove", "lab"], home, env, 60)
        full = install({**spec, "source": {**source, "url": f"https://github.com/{source['url']}.git"}}, home, env)
        return {**full, "needs_ssh": True, "ssh_message": tail(report.get("message") or done["out"] + done["err"])}
    listed = run(["claude", "plugin", "list", "--json"], home, env, 60)
    path = None
    try:
        items = json.loads(listed["out"])
        items = items if isinstance(items, list) else items.get("installed", [])
        path = next((i.get("installPath") for i in items if i.get("id") == f"{spec['name']}@lab"), None)
    except ValueError:
        pass
    return {"ok": ok, "stage": "install", "ms": done["ms"], "timed_out": done["timed_out"],
            "message": tail(report.get("message") or done["out"] + done["err"]), "path": path}


class Context:
    """What a behaviour check gets: the installed plugin and ways to use it."""

    def __init__(self, root, home, env, system):
        self.root, self.home, self.env, self.system = Path(root), home, env, system
        self.count = 0

    def folder(self, name="work", git=False):
        """A fresh empty folder; with git=True, a repository on main with one commit."""
        self.count += 1
        path = self.home / f"{name}-{self.count}"
        path.mkdir(parents=True)
        if git:
            for command in (["init", "-q", "-b", "main"], ["config", "user.email", "lab@example.invalid"], ["config", "user.name", "Lab"],
                            ["commit", "-q", "--allow-empty", "-m", "start"]):
                self.run(["git", *command], path)
        return path

    def run(self, args, cwd, timeout=60, stdin=None, env=None):
        """Run a program; returns {"exit", "out", "err", "ms", "timed_out"}. stdin is text or None."""
        return run([str(a) for a in args], cwd, {**self.env, **(env or {})}, timeout, stdin)

    def session(self, steps, cwd, prompt="run the script", timeout=120, more=()):
        """One real Claude Code session in cwd whose model performs steps: [(tool, input), ...]."""
        self.count += 1
        script = fake_model.Script(steps)
        server, url = fake_model.serve(script)
        logs = self.home / "logs"
        logs.mkdir(exist_ok=True)
        try:
            return session(f"{fake_model.MAIN_MARK} {prompt}", cwd, {**self.env, "ANTHROPIC_BASE_URL": url}, logs, f"behaviour-{self.count}", timeout, more)
        finally:
            server.shutdown()


def behaviour(name, root, home, env, system, only=None):
    """Results of lab/scenarios/<plugin>.py, if there is one: [{"check", "ok", "detail"}]."""
    path = Path(__file__).parent / "scenarios" / (name.replace("-", "_") + ".py")
    if not path.exists():
        return None
    found = importlib.util.spec_from_file_location("scenario", path)
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    home.mkdir(parents=True, exist_ok=True)
    if only:
        module.CHECKS[:] = [c for c in module.CHECKS if c.__name__ == only]
    results = []
    for check in module.CHECKS:
        start = time.time()
        try:
            problem = check(Context(root, home / check.__name__, env, system))     # None or "" means fine
        except Exception as error:
            problem = f"the check itself stopped: {error!r}"
        results.append({"check": (check.__doc__ or check.__name__).strip().split("\n")[0], "id": check.__name__, "ok": not problem,
                        "detail": tail(str(problem or "")), "ms": int((time.time() - start) * 1000)})
    return results


def repeat_check(spec, home, check, times, at_once):
    """Run one behaviour check many times, for faults that come and go. Returns its results in order."""
    home = real_folder(home)
    server, url = fake_model.serve(fake_model.Script([]))
    env = clean_env(home, url)
    installed = install(spec, home, env)
    system = {"Windows": "windows", "Darwin": "mac"}.get(platform.system(), "linux")
    with ThreadPoolExecutor(at_once) as pool:
        done = list(pool.map(lambda n: behaviour(spec["name"], installed["path"], home / f"again-{n}", env, system, check)[0], range(times)))
    server.shutdown()
    return [{"ok": d["ok"], "ms": d["ms"], "detail": d["detail"][-300:]} for d in done]


def server_table(root, spec):
    """{name: settings} of the tool servers a plugin declares, wherever it declares them."""
    def load(path):
        try:
            return json.loads(path.read_text("utf-8-sig"))
        except (OSError, ValueError):
            return {}
    found, manifest = {}, load(root / ".claude-plugin" / "plugin.json")
    sources = [load(root / ".mcp.json"), spec.get("mcpServers"), manifest.get("mcpServers")]
    for source in sources:
        if isinstance(source, str):
            source = load(root / source)
        if isinstance(source, dict):
            found.update({k: v for k, v in source.get("mcpServers", source).items() if isinstance(v, dict)})
    return found


def ask_server(settings, root, data, work, env):
    """Start one tool server by itself and say hello, to hear why it did not start for Claude Code,
    which keeps little of what a dying server prints."""
    data.mkdir(parents=True, exist_ok=True)
    def fill(text):
        text = str(text).replace("${CLAUDE_PLUGIN_ROOT}", str(root)).replace("${CLAUDE_PLUGIN_DATA}", str(data)).replace("${CLAUDE_PROJECT_DIR}", str(work))
        return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: env.get(m[1], m[2] or ""), text)
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "lab", "version": "1"}}}
    extra = {k: fill(v) for k, v in (settings.get("env") or {}).items()}
    done = run([fill(settings["command"]), *map(fill, settings.get("args") or [])], work, {**env, "CLAUDE_PLUGIN_ROOT": str(root), "CLAUDE_PLUGIN_DATA": str(data), **extra}, 60, json.dumps(hello) + "\n")
    return {"exit": done["exit"], "timed_out": done["timed_out"], "ms": done["ms"], "answered": '"serverInfo"' in done["out"], "out": tail(done["out"]), "err": tail(done["err"])}


def second_start(home, work, logs, env, timeout):
    """A later session, for servers that answer when asked alone but missed Claude Code's 30 seconds.
    Claude Code remembers the failure and skips them for a while; forget it, as reconnecting in /mcp does."""
    (home / ".claude" / "mcp-needs-auth-cache.json").unlink(missing_ok=True)
    script = fake_model.Script(steps_for(work))
    script.before_first = lambda: wait_for_servers(logs / "again.log")
    server, url = fake_model.serve(script)
    try:
        return session(fake_model.MAIN_MARK + " run the script", work, {**env, "ANTHROPIC_BASE_URL": url}, logs, "again", timeout)
    finally:
        server.shutdown()


def run_one(spec, home, timeout=180):
    home, started = real_folder(home), time.time()
    work, logs = home / "project", home / "logs"
    work.mkdir(), logs.mkdir()
    if spec.get("_instead_of"):
        old, new = spec["_instead_of"]
        (home / ".gitconfig").write_text(f'[url "{new}"]\n\tinsteadOf = {old}\n', encoding="utf-8")
    script = fake_model.Script(steps_for(work), [("Bash", {"command": "echo from-helper", "description": "Say hello"})])
    server, url = fake_model.serve(script)
    env = clean_env(home, url)
    if spec.get("_instead_of"):                              # uv asks GitHub's API for the newest commit, past git's own settings
        env["UV_NO_GITHUB_FAST_PATH"] = "1"
    version = run(["claude", "--version"], home, env, 60)
    record = {"plugin": spec["name"], "spec": {k: v for k, v in spec.items() if k != "_root"}, "os": {"Windows": "windows", "Darwin": "mac"}.get(platform.system(), "linux"),
              "machine": platform.platform(), "claude": version["out"].strip(), "started": int(started), "sessions": []}
    record["install"] = install(spec, home, env)
    if record["install"]["ok"]:
        root = record["install"]["path"]
        if root:
            valid = run(["claude", "plugin", "validate", root], home, env, 60)
            record["validate"] = {"exit": valid["exit"], "out": tail(valid["out"] + valid["err"])}

            record["checks"] = checks.check_folder(Path(root), env)
        for command in (["init", "-q", "-b", "main"], ["config", "user.email", "lab@example.invalid"], ["config", "user.name", "Lab"],
                        ["commit", "-q", "--allow-empty", "-m", "start"]):
            run(["git", *command], work, env, 30)
        script.before_first = lambda: wait_for_servers(logs / "main.log")
        main = session(fake_model.MAIN_MARK + " run the script", work, env, logs, "main", timeout)
        main["steps_done"] = sum(1 for r in script.requests if not r["subagent"])
        record["sessions"].append(main)
        session("Say hello", work, env, logs, "chat", timeout)     # a conversation in this folder for /compact to shorten
        record["sessions"].append(session("/compact", work, env, logs, "compact", timeout, ["--continue"]))
        failed = {x["name"].split(":", 2)[-1] for x in (main["init"] or {}).get("mcp_servers") or [] if x.get("name", "").startswith("plugin:") and x.get("status") != "connected"}
        if failed and root:
            record["asked"] = {name: ask_server(settings, Path(root), home / "asked" / name, work, env)
                               for name, settings in server_table(Path(root), spec).items() if name in failed and settings.get("command")}
            if any(a["answered"] for a in record["asked"].values()):
                record["sessions"].append(second_start(home, work, logs, env, timeout))
        own = [c for c in (main["init"] or {}).get("slash_commands") or [] if c.startswith(spec["name"] + ":")]
        own += [f"{spec['name']}:{s}" if ":" not in s else s for s in (main["init"] or {}).get("skills") or [] if s.startswith(spec["name"] + ":") and s not in own]
        record["commands"] = own
        for index, command in enumerate(own[:MAX_COMMANDS]):
            one = session("/" + command, work, env, logs, f"command-{index}", 60)
            record["sessions"].append({k: one[k] for k in ("name", "prompt", "exit", "timed_out", "ms", "stderr", "result")})
        if root:
            record["behaviour"] = behaviour(spec["name"], root, home / "behaviour", env, record["os"])
        record["left_behind"] = sorted(str(p.relative_to(work)) for p in work.rglob("*") if ".git" not in p.parts and p.is_file())[:60]
    server.shutdown()
    record["seconds"] = round(time.time() - started, 1)
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--home")
    args = parser.parse_args()
    spec = json.loads(Path(args.spec).read_text("utf-8"))
    with tempfile.TemporaryDirectory(prefix="lab-", ignore_cleanup_errors=True) as folder:
        record = run_one(spec, args.home or Path(folder) / "home")
    Path(args.out).write_text(json.dumps(record, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    main()
