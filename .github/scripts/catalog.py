"""What the catalog scripts (bump_pins.py, pipeline.py) share.

  ROOT, MANIFEST      this repo and its marketplace.json
  run(*args)          the ONE way these scripts run a command (git, gh, bash).
                      Tests replace it with a fake, so nothing real happens.
  run_status(*args)   the same, for commands whose exit code is the answer
  load_catalog()      the plugin entries of marketplace.json
  github_repo(source) where a GitHub-hosted plugin lives: (owner/repo, subfolder)
  report(line)        print one result line, and add it to the GitHub Actions
                      run summary when running there
  stuck / clear       tell alerts.py which plugins need a human, and which don't
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".claude-plugin" / "marketplace.json"
EVERY_PLUGIN = "every plugin"     # whose issue it is when the pipeline itself can't work
TIMEOUT = 300                     # seconds for any one command: a hung one must not hold the run


def run(*args, check=True, cwd=ROOT, env=None):
    """Run a command in <cwd>; return its stdout as text."""
    result = subprocess.run(args, cwd=cwd, capture_output=True, check=check, env=env, timeout=TIMEOUT,
                            encoding="utf-8", errors="replace")
    return result.stdout


def run_status(*args, cwd=ROOT, env=None):
    """Run a command that may fail on purpose; return (exit code, stdout+stderr).

    For scripts whose exit code is the answer (finish-release.sh exits 2 on a
    refusal, 3 on a conflict), where run()'s raise-on-failure would hide it.
    """
    try:
        result = subprocess.run(args, cwd=cwd, capture_output=True, env=env, timeout=TIMEOUT,
                                encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 124, f"no answer after {TIMEOUT} seconds"
    return result.returncode, result.stdout + result.stderr


def load_catalog():
    """The catalog's plugin entries, as listed in marketplace.json."""
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["plugins"]


def github_repo(source):
    """Return (owner/repo, subfolder) for a GitHub-hosted source, else None.

    `github` sources name the repo directly; `url` and `git-subdir` sources
    are recognised by their github.com URL. Anything else (another host, a
    relative path) is not ours to act on.
    """
    kind = source.get("source")
    if kind == "github":
        return source["repo"], ""
    if kind in ("url", "git-subdir"):
        url = source.get("url", "")
        match = re.match(r"^(?:https://github\.com/|git@github\.com:)?([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
        if match and (url.startswith(("https://github.com/", "git@github.com:")) or kind == "git-subdir"):
            return match.group(1), source.get("path", "").strip("/")
    return None


def eventually(true, tries=4, pause=None):
    """Ask again until <true>() is true: GitHub can lag a few seconds behind a push."""
    pause = float(os.environ.get("RETRY_SECONDS", 4)) if pause is None else pause
    for attempt in range(tries):
        try:
            if true():
                return True
        except subprocess.SubprocessError:
            if attempt == tries - 1:
                raise
        if attempt < tries - 1:
            time.sleep(pause)
    return False


def retrying(action, tries=4, pause=None):
    """action(), tried again when a command in it fails: most of GitHub's refusals
    pass within seconds. The last failure is raised."""
    pause = float(os.environ.get("RETRY_SECONDS", 4)) if pause is None else pause
    for attempt in range(tries):
        try:
            return action()
        except subprocess.SubprocessError:
            if attempt == tries - 1:
                raise
            time.sleep(pause)


def report(line):
    """One line of what happened: to the log, and to the run summary on GitHub.
    Always one line: text from a plugin repo must not print a workflow command."""
    line = " ".join(str(line).split())
    print(line, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"- {line}\n")


def note(**entry):
    """Append one line to STUCK_FILE, which alerts.py reads at the end of the run."""
    path = os.environ.get("STUCK_FILE")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")


def stuck(plugin, reason):
    """<plugin>'s release can't go on without a human: alerts.py opens an issue."""
    report(f"{plugin}: STUCK — {reason}")
    print(f"::warning::{plugin}: {' '.join(reason.split())}", flush=True)
    note(plugin=plugin, stuck=reason)


def done(script):
    """<script> came to its end. Without this line alerts.py knows it was cut off."""
    note(done=script)


def clear(plugin):
    """<plugin> was looked at and nothing is in the way: alerts.py closes its issue."""
    note(plugin=plugin)
