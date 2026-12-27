"""Plan which public plugins run next. Writes lab/queue/next.json; starts nothing by itself.

    python lab/plan.py CATALOG.json... --batch sample-1 --sample 100 --seed 7 [--done DIR...] [--size 80]
    python lab/plan.py CATALOG.json... --batch rest-1 [--done DIR...] [--systems macos-latest]

One plugin per machine, so no plugin can touch another's result. GitHub allows 256
jobs in one matrix, so a batch holds at most 80 plugins on three systems; run it again
for the next batch. --done names folders of finished results; a plugin counts as done
only when every wanted system has one, so jobs GitHub cancelled come round again.
"""
import argparse
import json
import random
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parent
HOME = {"claude-plugins-community": "https://github.com/anthropics/claude-plugins-community.git", "claude-plugins-official": "https://github.com/anthropics/claude-plugins-official.git"}
SYSTEM = {"ubuntu-latest": "linux", "macos-latest": "mac", "windows-latest": "windows"}


def entries(paths):
    """Every catalog entry with a source the lab can fetch, each plugin source once."""
    seen, out = set(), []
    for path in paths:
        catalog = Path(path).stem
        for entry in json.loads(Path(path).read_text("utf-8"))["plugins"]:
            entry = dict(entry)
            if isinstance(entry["source"], str):             # a folder of the catalog's own repository
                entry["source"] = {"source": "git-subdir", "url": HOME[catalog], "path": entry["source"].removeprefix("./")}
            source = entry["source"]
            if source.get("source") == "command":
                continue                                     # installs by running a program of the catalog's choice
            key = json.dumps([entry["name"], source.get("url") or source.get("repo"), source.get("path"), source.get("sha")])
            if key not in seen:
                seen.add(key)
                out.append({**entry, "_catalog": catalog})
    return out


def finished(folders):
    """{(catalog, name): {systems with a result}}"""
    done = {}
    for folder in folders:
        for path in Path(folder).glob("*.json"):
            for record in json.loads(path.read_text("utf-8")).get("records", []):
                if "lab_error" not in record and "os" in record:
                    done.setdefault((record["spec"].get("_catalog"), record["plugin"]), set()).add(record["os"])
    return done


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("catalogs", nargs="+")
    parser.add_argument("--batch", required=True)
    parser.add_argument("--sample", type=int)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--done", nargs="*", default=[])
    parser.add_argument("--size", type=int, default=80)
    parser.add_argument("--systems", nargs="*", default=list(SYSTEM))
    parser.add_argument("--out", default=str(LAB / "queue" / "next.json"))
    args = parser.parse_args()
    everything = entries(args.catalogs)
    wanted = random.Random(args.seed).sample(everything, args.sample) if args.sample else everything
    done = finished(args.done)
    need = {SYSTEM[s] for s in args.systems}
    left = [e for e in wanted if need - done.get((e["_catalog"], e["name"]), set())]
    now = left[:args.size]
    Path(args.out).write_text(json.dumps({"batch": args.batch, "systems": args.systems, "timeout": 120, "machines": [[e] for e in now]}, indent=1), encoding="utf-8")
    print(f"{len(everything)} plugins to test in all, {len(wanted)} wanted, {len(wanted) - len(left)} done, {len(now)} in this batch, {len(left) - len(now)} after it")


if __name__ == "__main__":
    sys.exit(main())
