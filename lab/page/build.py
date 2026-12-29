"""Turn judged results into the page's two data files.

    python lab/page/build.py --runs DIR... --survey DIR --out SITE [--exam exam.json]

Later run folders replace earlier ones for the same plugin and system.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import judge

PLAIN = {"install_failed": "It could not be installed", "load_error": "Claude Code could not load part of it", "hook_failed": "A hook stopped with an error",
         "hook_hides_error": "A hook hit an error and hid it", "hook_timeout": "A hook never finished", "server_failed": "A tool server did not start",
         "remote_server_down": "Its remote server did not answer", "command_failed": "A command stopped with an error", "command_timeout": "A command never finished",
         "missing_file": "A file it needs is not in the plugin", "does_not_parse": "A script or settings file has a syntax error", "windows_line_endings": "A script has Windows line endings",
         "session_did_not_finish": "The session did not finish", "wrong_behaviour": "It did not do what it says"}


def clean(text):
    return re.sub(r"(/\S*?/|[A-Z]:\\\S*?\\)(?:lab-|labself-)\w+[/\\]", "…/", re.sub(r"\x1b\[[0-9;]*m", "", text or "")).strip()[-420:]


def cell(record):
    got = judge.judge(record)
    return {"verdict": got["verdict"], "claude": (got["claude"] or "").split()[0] if got["claude"] else "", "seconds": got["seconds"],
            "fired": got["fired"], "servers": got["servers_ok"], "commands": got["commands"], "behaviour": got.get("behaviour_checks", 0),
            "failures": [{"what": PLAIN.get(f["kind"], f["kind"]), "where": f["where"], "program": f.get("program"), "evidence": clean(f["evidence"])} for f in got["failures"]],
            "untested": got["untested"], "notes": [clean(n) for n in got["notes"]][:6],
            "own": [{"suite": t["suite"], "exit": t["exit"], "out": "" if t["exit"] == 0 else clean(t["out"])} for t in record.get("own_tests") or []]}


def survey_row(item):
    """One line for the lookup: what reading alone shows."""
    row = {"n": item["name"], "c": "official" if "official" in item["catalog"] else "community", "u": re.sub(r"\.git$", "", item.get("url") or "")}
    if item.get("fetch") != "ok":
        error = item.get("fetch_error", "")
        row["s"] = "gone"
        row["w"] = ["The repository is gone or private" if "Username" in error or "not found" in error.lower() else "The listed commit no longer exists" if "not our ref" in error
                    else "The plugin folder is not in the repository" if item.get("fetch") == "folder missing" else "Installed in a way that reading cannot check" if item.get("fetch") == "not a git source"
                    else "The download did not finish"]
        if item.get("fetch") in ("not a git source", "timed out") or (item.get("fetch") == "failed" and "Username" not in error and "not our ref" not in error and "not found" not in error.lower()):
            row["s"] = "unknown"
        return row
    faults = [c for c in item.get("checks", []) if c["kind"] in ("missing_file", "does_not_parse", "windows_line_endings")]
    row["s"] = "suspect" if faults else "read"
    row["w"] = [f"{PLAIN[c['kind']]}: {c['detail'] if c['kind'] == 'missing_file' else c['file']}" for c in faults][:4]
    parts = [("hooks", len(item.get("hooks", []))), ("tool servers", len(item.get("servers", {}))), ("commands", item.get("commands", 0)), ("skills", item.get("skills", 0)), ("agents", item.get("agents", 0))]
    row["h"] = ", ".join(f"{n} {k if n != 1 else k[:-1]}" for k, n in parts if n) or "no parts found by reading"
    row["l"] = item.get("licence") or "none found"
    return row


def proof(patch):
    """One line for a fault that comes and goes, where a single run before and after shows nothing."""
    path = patch.with_suffix(".proof")
    return path.read_text("utf-8").strip() if path.exists() else ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", nargs="*", default=[])
    parser.add_argument("--survey")
    parser.add_argument("--defects", help="JSON: plugin -> list of defects reproduced by hand or by the checking agents")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    ours = [p["name"] for p in json.loads((LAB.parent / ".claude-plugin" / "marketplace.json").read_text("utf-8"))["plugins"]]
    defects = json.loads(Path(args.defects).read_text("utf-8")) if args.defects else {}
    results, fixes = {}, {}
    for folder in args.runs:
        for path in sorted(Path(folder).glob("*.json")):
            for record in json.loads(path.read_text("utf-8"))["records"]:
                if "lab_error" in record:
                    continue
                if (record.get("spec") or {}).get("_patch"):
                    fixes.setdefault((record["plugin"], record["spec"]["_patch"]), {})[record["os"]] = cell(record)
                else:
                    results.setdefault(record["plugin"], {})[record["os"]] = cell(record)
    (out / "six.json").write_text(json.dumps([{"name": n, "results": results.get(n, {}), "defects": defects.get(n, [])} for n in ours], indent=0), encoding="utf-8")
    (out / "fixes.json").write_text(json.dumps([
        {"plugin": plugin, "file": file, "patch": (LAB / "patches" / file).read_text("utf-8"), "text": (LAB / "patches" / file).with_suffix(".md").read_text("utf-8"),
         "proof": proof(LAB / "patches" / file), "after": {k: {"verdict": v["verdict"], "behaviour": v["behaviour"]} for k, v in cells.items()}, "before": {k: v["verdict"] for k, v in results.get(plugin, {}).items()}}
        for (plugin, file), cells in fixes.items()]), encoding="utf-8")
    rows = [survey_row(json.loads(p.read_text("utf-8"))) for p in sorted(Path(args.survey, "res").glob("*.json"))] if args.survey else []
    rows.sort(key=lambda r: r["n"].lower())
    (out / "plugins.json").write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]", encoding="utf-8")
    shutil.copy(LAB / "page" / "index.html", out / "index.html")
    print({n: {k: v["verdict"] for k, v in results.get(n, {}).items()} for n in ours}, len(rows), {s: sum(r["s"] == s for r in rows) for s in ("read", "suspect", "gone", "unknown")})


if __name__ == "__main__":
    main()
