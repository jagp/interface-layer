"""Put old bugs back, one at a time, and count how many the lab notices.

    python lab/exam.py --bugs open.json --plugins DIR --out results.json [--own-tests] [--only ID] [--workers 4]

--plugins holds a checkout of each released plugin. A bug is caught when the lab
reports a failure that the released version, run the same way, does not have.
Prints totals only, so whoever runs a sealed exam can share the output.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import judge
import own_tests
import run_plugin

CATALOG = {p["name"]: p for p in json.loads((HERE.parent / ".claude-plugin" / "marketplace.json").read_text("utf-8"))["plugins"]}


def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=lab", "-c", "user.email=lab@example.invalid", "-c", "core.autocrlf=false", *args], cwd=folder, capture_output=True, text=True, errors="replace")


def faults(name, checkout, patch, folder, with_own):
    """({failures the lab reports}, {the plugin's own suites that fail}) for one version."""
    copy = folder / "source"
    shutil.copytree(checkout, copy, ignore=shutil.ignore_patterns(".git"))
    git(copy, "init", "-q", "-b", "main")
    if patch:
        done = git(copy, "apply", "--whitespace=nowarn", str(patch))
        if done.returncode:
            raise RuntimeError("patch does not apply: " + done.stderr[-300:])
    git(copy, "add", "-A")
    git(copy, "commit", "-q", "-m", "version under test")
    subfolder = CATALOG[name]["source"].get("path", ".")
    record = run_plugin.run_one({"name": name, "source": "./" + name, "description": "x", "_root": str(link_root(folder, copy / subfolder, name))}, folder / "home")
    got = judge.judge(record)
    if got["verdict"] == "untested":
        raise RuntimeError(f"lab could not test: {got['untested']}")
    own = {t["suite"] for t in own_tests.run_suites({"name": name}, folder / "own", copy) if t["exit"]} if with_own else set()
    return {(f["kind"], f["where"]): f["evidence"][-300:] for f in got["failures"]}, own


def link_root(folder, plugin, name):
    root = folder / "root"
    shutil.copytree(plugin, root / name)
    return root


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bugs", required=True)
    parser.add_argument("--plugins", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--own-tests", action="store_true")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    bugs_file = Path(args.bugs).resolve()
    data = json.loads(bugs_file.read_text("utf-8"))
    bugs = [b for b in (data["items"] if isinstance(data, dict) else data) if b.get("patch") and b.get("put_back", True)
            and (not args.only or b["id"] in args.only or b["plugin"] in args.only)]

    def one(job):
        name, patch = job
        with tempfile.TemporaryDirectory(prefix="lab-", ignore_cleanup_errors=True) as folder:
            try:
                return faults(name, Path(args.plugins).resolve() / name, patch, Path(folder), args.own_tests)
            except Exception as error:
                return error

    names = sorted({b["plugin"] for b in bugs})
    with ThreadPoolExecutor(args.workers) as pool:
        base = dict(zip(names, pool.map(one, [(n, None) for n in names])))
        found = list(pool.map(one, [(b["plugin"], bugs_file.parent / b["patch"]) for b in bugs]))
    rows = []
    for bug, got in zip(bugs, found):
        clean = base[bug["plugin"]]
        if isinstance(got, Exception) or isinstance(clean, Exception):
            rows.append({"id": bug["id"], "plugin": bug["plugin"], "error": repr(got if isinstance(got, Exception) else clean)})
            continue
        new = {k: v for k, v in got[0].items() if k not in clean[0]}
        rows.append({"id": bug["id"], "plugin": bug["plugin"], "lab": bool(new), "own": bool(got[1] - clean[1]) if args.own_tests else None, "seen": [list(k) + [v] for k, v in new.items()][:6]})
    Path(args.out).write_text(json.dumps({"system": sys.platform, "false_alarms_on_release": {n: (repr(b) if isinstance(b, Exception) else [list(k) for k in b[0]]) for n, b in base.items()}, "bugs": rows}, indent=1), encoding="utf-8")
    for name in [*names, None]:
        mine = [r for r in rows if name in (None, r["plugin"])]
        ok = [r for r in mine if "error" not in r]
        print(f"{name or 'all':24} caught by the lab {sum(r['lab'] for r in ok)} of {len(mine)}" + (f", lab or own tests {sum(r['lab'] or bool(r['own']) for r in ok)}" if args.own_tests else "") + (f", {len(mine) - len(ok)} could not run" if len(ok) < len(mine) else ""))


if __name__ == "__main__":
    main()
