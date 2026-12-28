"""Replay every past release of the catalog's plugins, with no human.

For each release: put a copy of the plugin's repo back to the moment its
release was ready (main before the merge, develop before the merge back, the
release branch at the commit that shipped), open the release PR with green
checks, run the pipeline, and compare the result with what really shipped.

  python3 testing/replay.py --gitflow-dir <cc-gitflow-regulator checkout> [--mirrors DIR] [--scripts DIR]

--mirrors  keep (and reuse) the downloaded repos there; default: a temp folder
--scripts  replay with another version of the catalog scripts (to compare)
--timed    how long from tests passing to listed? Uses the waiting times of the
           real workflow, a GitHub that takes a second to answer each call, all six
           plugins in the catalog, and tests that pass at a different moment in
           each replay. In every second one the run is already busy waiting for
           another plugin when the release PR opens. Fails when one takes two
           minutes or more.
Exit code 1 when any release does not come out the same.
"""
import argparse
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testing.world import GREEN, PENDING, SCRIPTS, World  # noqa: E402

# Every release the catalog has pinned: all its history up to 2026-12-25.
RELEASES = [("truename", "0.0.2"), ("omnilog", "1.0.0"), ("omnilog", "1.0.1"), ("omnilog", "1.1.0"),
            ("cc-gitflow-regulator", "1.0.0"), ("cc-gitflow-regulator", "1.0.1"), ("cc-gitflow-regulator", "1.1.0"),
            ("cc-gitflow-regulator", "1.2.0"), ("cc-gitflow-regulator", "1.3.0"), ("claude-tui-dashboard", "1.1.0"),
            ("knowledge-hub", "0.1.0"), ("knowledge-hub", "0.1.1"), ("xray-mod", "1.0.0"), ("xray-mod", "2.0.0")]


def out(*command, check=True):
    return subprocess.run(command, text=True, capture_output=True, check=check).stdout.strip()


def moment_before(mirror, version):
    """(shipped commit, main, develop or None, release head) as they were before v<version> landed."""
    git = ("git", "--git-dir", str(mirror))
    shipped = out(*git, "rev-parse", f"v{version}^{{commit}}")
    parents = out(*git, "log", "-1", "--format=%P", shipped).split()
    main_before, release_head = parents[0], parents[1] if len(parents) > 1 else shipped
    develop_before = None
    if out(*git, "branch", "--list", "develop"):
        for commit in out(*git, "rev-list", "--first-parent", "--reverse", "develop").splitlines():
            if subprocess.run([*git, "merge-base", "--is-ancestor", shipped, commit]).returncode == 0:
                develop_before = out(*git, "rev-parse", f"{commit}^1")
                break
    return shipped, main_before, develop_before, release_head


TARGET = 120                    # seconds from tests passing to listed


def others_in_catalog(world, name, mirrors):
    """List the other plugins too, as they are today: a real run looks at all of them."""
    for other in dict.fromkeys(other for other, _ in RELEASES if other != name):
        world.sh("git", "clone", "-q", "--bare", mirrors / f"{other}.git", world.bare(other))
        tags = [t for t in world.git(other, "tag").splitlines() if re.fullmatch(r"v\d+\.\d+\.\d+", t)]
        newest = max(tags, key=lambda t: [int(n) for n in t[1:].split(".")])
        files = world.git(other, "ls-tree", "-r", "--name-only", newest).splitlines()
        manifest = next(path for path in files if path.endswith(".claude-plugin/plugin.json"))
        world.list_in_catalog(other, manifest.removesuffix(".claude-plugin/plugin.json").strip("/"), newest[1:],
                              world.git(other, "rev-parse", f"{newest}^{{commit}}"))


def replay(name, version, mirror, folder, options, turn=0):
    """Returns (problems, seconds)."""
    world = World(folder, options.gitflow_dir)
    shipped, main_before, develop_before, release_head = moment_before(mirror, version)
    git = ("git", "--git-dir", str(mirror))
    world.sh("git", "clone", "-q", "--bare", mirror, world.bare(name))
    earlier = []
    for tag in out(*git, "tag").splitlines():
        if out(*git, "merge-base", "--is-ancestor", tag, main_before, check=False) == "" and \
                subprocess.run([*git, "merge-base", "--is-ancestor", tag, main_before], capture_output=True).returncode == 0:
            earlier.append(tag)
    for ref in world.git(name, "for-each-ref", "--format=%(refname)").splitlines():
        if ref.removeprefix("refs/tags/") not in earlier:
            world.git(name, "update-ref", "-d", ref)
    world.git(name, "symbolic-ref", "HEAD", "refs/heads/main")
    world.git(name, "update-ref", "refs/heads/main", main_before)
    if develop_before:
        world.git(name, "update-ref", "refs/heads/develop", develop_before)
    world.git(name, "update-ref", f"refs/heads/release/{version}", release_head)
    manifest = next(path for path in out(*git, "ls-tree", "-r", "--name-only", release_head).splitlines()
                    if path.endswith(".claude-plugin/plugin.json"))
    subfolder = manifest.removesuffix(".claude-plugin/plugin.json").strip("/")
    releases = sorted((t for t in earlier if re.fullmatch(r"v\d+\.\d+\.\d+", t)), key=lambda t: [int(n) for n in t[1:].split(".")])
    pinned = releases[-1] if releases else "v0.0.0"                  # a first release: the entry is there, unpinned
    world.list_in_catalog(name, subfolder, pinned[1:], out(*git, "rev-parse", f"{pinned}^{{commit}}") if releases else "0" * 40)
    if options.timed:
        others_in_catalog(world, name, mirror.parent)
    busy = options.timed and turn % 2
    if busy:
        other = "omnilog" if name != "omnilog" else "knowledge-hub"
        world.git(other, "update-ref", "refs/heads/release/9.9.9", "refs/heads/develop")
        world.open_pr(other, "release/9.9.9", "main", [PENDING])
    else:
        world.open_pr(name, f"release/{version}", "main", [[], PENDING, GREEN] if options.new else [GREEN])
    world.build_catalog(options.scripts)
    started = time.monotonic()
    if options.timed:
        tests = 12 + 3 * turn % 10                                   # so they pass at any point between two looks
        checks = {"checks": [PENDING, GREEN], "green_at": time.time() + tests}
        if busy:                                                     # opens when the run has had its first look
            threading.Timer(tests - 3, world.open_pr, (name, f"release/{version}", "main"), checks).start()
        else:
            world.update_pr(name, 1, **checks)
        started += tests
        world.run_pipeline(waits=(), env={"FAKE_LATENCY": "1", "RETRY_SECONDS": "4"})
        seconds = world.listed_at - started
    elif options.new:
        world.run_pipeline()
    else:
        world.script("pipeline.py", "--gitflow-dir", str(world.gitflow))
        world.script("bump_pins.py", "--open-prs", "--merge")
    if not options.timed:
        seconds = time.monotonic() - started
    problems = []
    if options.timed and seconds >= TARGET:
        problems.append(f"listed only {seconds:.0f} seconds after its tests passed")
    if not world.tagged(name, version):
        problems.append(f"v{version} was not tagged")
    else:
        tag = world.git(name, "rev-parse", f"v{version}^{{commit}}")
        if world.git(name, "rev-parse", f"{tag}^{{tree}}") != out(*git, "rev-parse", f"{shipped}^{{tree}}"):
            problems.append("the tagged files differ from what shipped")
        if world.git(name, "log", "-1", "--format=%P", tag).split() != [main_before, release_head]:
            problems.append("the tag is not on the merge of the release into main")
        if develop_before and not world.contains(name, "develop", release_head):
            problems.append("not merged back into develop")
        if world.pin(name) != (version, f"v{version}", tag):
            problems.append(f"the catalog says {world.pin(name)[0]}")
        if f"v{version}" not in world.state()["releases"].get(f"jagp/{name}", []):
            problems.append("no GitHub Release")
    if world.open_issues():
        problems.append("an alert was raised: " + world.open_issues()[0]["body"].splitlines()[0])
    if problems and options.verbose:
        print(world.log)
    return problems, seconds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gitflow-dir", required=True)
    parser.add_argument("--mirrors")
    parser.add_argument("--scripts", default=str(SCRIPTS))
    parser.add_argument("--only", default="", help="name or name@version")
    parser.add_argument("--timed", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    options = parser.parse_args()
    options.new = (Path(options.scripts) / "alerts.py").exists()      # the version before had no waiting, no alerts
    same = 0
    chosen = [r for r in RELEASES if not options.only or options.only in (r[0], "@".join(r))]
    with tempfile.TemporaryDirectory() as temp:
        mirrors = Path(options.mirrors or temp) / "mirrors"
        for name in dict.fromkeys(name for name, _ in chosen):
            if not (mirrors / f"{name}.git").exists():
                out("git", "clone", "-q", "--bare", f"https://github.com/jagp/{name}.git", str(mirrors / f"{name}.git"))

        if options.timed:                                 # the others are in the catalog too
            for name in dict.fromkeys(name for name, _ in RELEASES):
                if not (mirrors / f"{name}.git").exists():
                    out("git", "clone", "-q", "--bare", f"https://github.com/jagp/{name}.git", str(mirrors / f"{name}.git"))

        def one(turn):
            name, version = chosen[turn]
            return replay(name, version, mirrors / f"{name}.git", Path(temp) / f"world-{name}-{version}", options, turn)
        with ThreadPoolExecutor(14 if options.timed else 4) as pool:     # timed: nearly all of it is waiting
            results = list(pool.map(one, range(len(chosen))))
        for (name, version), (problems, seconds) in zip(chosen, results):
            same += not problems
            print(f"{'same  ' if not problems else 'DIFFERS'} {name} {version}  {seconds:.1f}s  {'; '.join(problems)}", flush=True)
    print(f"{same} of {len(chosen)} releases came out as they shipped, with no click")
    if options.timed:
        waits = sorted(seconds for _, seconds in results)
        print(f"tests passed to listed: median {waits[len(waits) // 2]:.0f}s, slowest {waits[-1]:.0f}s")
    return 0 if same == len(chosen) else 1


if __name__ == "__main__":
    sys.exit(main())
