"""What one throwaway machine does: prove the lab works here, run the plugins it was
given, and seal the results so that a public build log shows nothing about them.

    python lab/batch.py --queue lab/queue/x.json --index 3 --out sealed/

Other people's plugins are refused unless lab/APPROVED lists that exact entry; it
records the owner's yes. Plugins in this repository's own catalog need no such file.
"""
import argparse
import base64
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import judge
import own_tests
import run_plugin
from fixtures import make

CATALOG = HERE.parent / ".claude-plugin" / "marketplace.json"


def allowed(spec):
    """True for an entry of our own catalog, or for one that the owner approved by name and source."""
    approved = HERE / "APPROVED"
    key = hashlib.sha256(json.dumps([spec["name"], spec["source"]], sort_keys=True).encode()).hexdigest()
    if approved.exists() and key in {line.split()[0] for line in approved.read_text("utf-8").splitlines() if line and line[0] != "#"}:
        return True
    ours = {p["name"]: p["source"] for p in json.loads(CATALOG.read_text("utf-8"))["plugins"]}
    return ours.get(spec["name"]) == spec["source"]


def patched(spec, folder):
    """The same plugin with one of lab/patches applied, as a local folder the lab can install."""
    checkout, source = folder / "checkout", spec["source"]
    for command in (["init", "-q", str(checkout)], ["-C", str(checkout), "fetch", "-q", "--depth", "1", source["url"], source["sha"]],
                    ["-C", str(checkout), "-c", "core.autocrlf=false", "checkout", "-q", "FETCH_HEAD"],
                    ["-C", str(checkout), "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", str((HERE / "patches" / spec["_patch"]).resolve())]):
        subprocess.run(["git", *command], check=True, capture_output=True)
    # Commit it and install from that repository: Claude Code treats a git source differently from a
    # folder (it installs packages named in a lock file only for the former). Start a new history:
    # git lets nobody clone in full from the one-commit copy fetched above.
    shutil.rmtree(checkout / ".git", onerror=lambda remove, path, _: (os.chmod(path, 0o700), remove(path)))
    for command in (["init", "-q", "-b", "main"], ["-c", "core.autocrlf=false", "add", "-A", "-f"], ["-c", "user.name=lab", "-c", "user.email=lab@example.invalid", "commit", "-q", "-m", "patched"]):
        subprocess.run(["git", "-C", str(checkout), *command], check=True, capture_output=True)
    sha = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    place = {k: v for k, v in source.items() if k in ("source", "path")}
    here = checkout.resolve().as_uri()
    # Some plugins fetch their own repository again when they start; give them the patched one then too.
    return {**spec, "source": {**place, "url": here, "sha": sha}, "_instead_of": [source["url"], here]}, checkout


def lab_works(folder):
    """One good and one broken plugin must be judged right on this very machine."""
    cases = [c for c in make.write(folder / "plugins") if c[0]["name"] in ("good-hooks", "bad-exit", "bad-off-windows")]
    for spec, kinds, _ in cases:
        got = judge.judge(run_plugin.run_one(spec, folder / "homes" / spec["name"]))
        if (got["verdict"] == "breaks") != bool(kinds.get(got["os"])):
            return False, got
    return True, None


def seal(data, out, name):
    """Encrypt to results-key.pem and print it, in lines short enough for a build log.
    Only the holder of the private key can read the result."""
    plain, sealed = out / f"{name}.gz", out / f"{name}.sealed"
    plain.write_bytes(gzip.compress(json.dumps(data).encode()))
    subprocess.run(["openssl", "smime", "-encrypt", "-binary", "-aes256", "-outform", "DER", "-in", str(plain),
                    "-out", str(sealed), str(HERE / "results-key.pem")], check=True)
    plain.unlink()
    text = base64.b64encode(sealed.read_bytes()).decode()
    for start in range(0, len(text), 3000):
        print(f"SEALED {text[start:start + 3000]}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", required=True)
    parser.add_argument("--index", type=int, required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    queue = json.loads(Path(args.queue).read_text("utf-8"))
    specs = queue["machines"][args.index]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    refused = [s["name"] for s in specs if not allowed(s)]
    if refused:
        print(f"refused: {len(refused)} plugin(s) are not ours and not in lab/APPROVED")
        return 1
    with tempfile.TemporaryDirectory(prefix="lab-", ignore_cleanup_errors=True) as folder:
        folder = Path(folder)
        good, why = lab_works(folder / "check")
        records = []
        if good:
            for number, spec in enumerate(specs):
                home = folder / f"p{number}"
                try:
                    checkout = None
                    if spec.get("_patch"):
                        spec, checkout = patched(spec, folder / f"patched{number}")
                    if queue.get("repeat"):                  # [[check, times, how many at once], ...]
                        records.append({"plugin": spec["name"], "patch": spec.get("_patch"), "os": sys.platform, "repeat": [
                            {"check": c, "at_once": m, "runs": run_plugin.repeat_check(spec, folder / f"r{number}-{i}", c, n, m)} for i, (c, n, m) in enumerate(queue["repeat"])]})
                        continue
                    record = run_plugin.run_one(spec, home, queue.get("timeout", 180))
                    if queue.get("own_tests"):
                        record["own_tests"] = own_tests.run_suites(spec, folder / f"t{number}", checkout)
                except Exception as error:                   # the lab's own crash is never a plugin's bug
                    record = {"plugin": spec["name"], "lab_error": repr(error)}
                records.append(record)
        name = f"{queue['batch']}-{sys.platform}-{args.index}"
        seal({"batch": queue["batch"], "lab_works": good, "lab_problem": why, "records": records}, out, name)
    print(f"lab check {'passed' if good else 'FAILED'}; {len(records)} result(s) sealed")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
