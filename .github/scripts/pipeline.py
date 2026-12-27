"""Move releases of the catalog's plugins down their pipeline, with no human.

For each GitHub repo that holds a plugin listed in
.claude-plugin/marketplace.json (the whole repo, or a subfolder of it):

  1. merge_move_prs: merge open PRs that only MOVE work along gitflow, once
     every check on them has passed, two looks in a row (a second workflow's
     checks can show up a moment later):
       release/X.Y.Z or hotfix/X.Y.Z  -> main   (one at a time, lowest first)
       main                           -> develop or release/*   (back-merges)
     Feature PRs are never touched: they add content, so merging one is a
     human decision. Merges are always merge commits, of exactly the commit
     whose checks were read. A release must also carry its own version in
     plugin.json, and be newer than the last one.

  2. releases_to_finish + finish_release: once a release PR has merged into
     main, run the gitflow plugin's own finish-release.sh to tag that merge,
     merge back and publish. The next release waits until this one is out.

  3. aftercare: the newest release has its GitHub Release page and is merged
     back, also when a run died halfway or a human tagged it.

What isn't ready yet (checks still running, GitHub not reachable) is looked at
again every --poll seconds, for --patience seconds at most; meanwhile every
repo gets a new look every --sweep seconds, for a release that opens then. As soon as a
release is finished the run moves on, so the catalog follows at once; if
another plugin was still waiting then, `again=true` in GITHUB_OUTPUT asks the
workflow for a new run.

What needs a human goes to catalog.stuck(), and from there into a GitHub issue
(alerts.py). --dry-run says what would happen, once, and changes nothing; for
a landed release it rehearses finish with finish-release.sh's read-only `plan`,
in a real clone.

Exit code 1 only when something unexpected kept failing, so it is noticed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import bump_pins
import catalog
from catalog import EVERY_PLUGIN

VERSION_BRANCH = re.compile(r"^(release|hotfix)/(\d+\.\d+\.\d+)$")
PRODUCTION, INTEGRATION = "main", "develop"
BACK_MERGE_TARGETS = re.compile(r"^(develop|release/\d+\.\d+\.\d+)$")
PASSING_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
NAMED_REFUSALS = {2, 3}           # finish-release.sh: 2 refused, 3 merge conflict
MISNAMED = re.compile(r"^(release|hotfix)/")   # meant as a release, but not named X.Y.Z
PAGE_DAYS = 14                    # how long after its merge a release still gets a missing GitHub page
AFTERCARE_DAYS = 90               # how long after its merge a release is still looked after
NO_ACCESS = re.compile(r"not accessible by|admin rights|protected branch|GH006|GH013|denied to|write access", re.I)
NOT_YET = "base branch policy"     # a rule of main is not met, such as a required check that starts late
GRACE = 30                        # seconds for the other looks to end once a release is out
MANY = "200"                      # gh lists 30 unless told otherwise, and a release must not hide behind them


@dataclass
class Repo:
    """One plugin repo. A repo listed twice (two subfolders) is one Repo."""
    name: str                                         # owner/repo
    plugins: list = field(default_factory=list)       # the catalog's names for it
    subfolders: list = field(default_factory=list)    # where each plugin.json lives; "" for the root
    pinned: list = field(default_factory=list)        # the release tags the catalog lists

    @property
    def plugin(self):
        return self.plugins[0]                        # the name used in every line and issue


@dataclass
class Visit:
    """What one look at a repo found."""
    waiting: list = field(default_factory=list)   # not ready yet: look again
    stuck: list = field(default_factory=list)     # needs a human
    green: dict = field(default_factory=dict)     # PR number -> (head, how many checks), all passed
    unchecked: dict = field(default_factory=dict) # PR number -> (head, since when), no check has started
    withdrawn: dict = field(default_factory=dict) # version -> reason: merged, then taken back by a human
    reverted: bool = False                        # ... at least one of them with a revert on main
    blocked: dict = field(default_factory=dict)   # PR number -> (head, since when), main's rules refuse it
    finished: bool = False                        # a release went all the way out
    failed: bool = False                          # something unexpected went wrong
    unreadable: bool = False                      # the look itself broke off


def reason_of(error):
    """The useful end of an error: what the command said, else the error itself."""
    return (getattr(error, "stderr", "") or str(error)).strip()[-300:]


def is_move_pr(pr):
    """Does this PR only move work along the pipeline (see the module header)?

    Same-repo PRs only: a PR from a fork is someone else's content.
    """
    if pr.get("isCrossRepository"):
        return False
    head, base = pr["headRefName"], pr["baseRefName"]
    if VERSION_BRANCH.match(head) and base == PRODUCTION:
        return True                                          # a release/hotfix landing
    return head == PRODUCTION and bool(BACK_MERGE_TARGETS.match(base))   # a back-merge


def checks_state(rollup):
    """"passed", "failed", "pending" or "none" for the checks on a PR's head.

    gh's statusCheckRollup mixes two kinds: GitHub Actions check runs
    (status + conclusion) and older commit statuses (state). Every one must
    pass. An empty list (no CI) or only skipped checks (nothing actually ran)
    is "none", never a pass.
    """
    # A cancelled run that was started again: GitHub lists both, the later one counts,
    # also while it is still queued (it has no start time yet) or running.
    def rerun(item):
        return item.get("conclusion") == "CANCELLED" and any(
            (other.get("status") != "COMPLETED" or other.get("startedAt", "") > item.get("startedAt", ""))
            and (other.get("workflowName"), other.get("name")) == (item.get("workflowName"), item.get("name"))
            for other in rollup if item.get("name"))
    states = set()
    for item in rollup:
        if rerun(item):
            continue
        if item.get("__typename") == "StatusContext":
            state = item.get("state")
            states.add({"SUCCESS": "passed", "PENDING": "pending", "EXPECTED": "pending"}.get(state, "failed"))
        elif item.get("status") != "COMPLETED":
            states.add("pending")
        elif item.get("conclusion") not in PASSING_CONCLUSIONS:
            states.add("failed")
        elif item.get("conclusion") == "SUCCESS":
            states.add("passed")
    return next((state for state in ("failed", "pending", "passed") if state in states), "none")


def newest_release(repo):
    """The newest release tag, on origin or in the catalog; v0.0.0 when there is none."""
    tags = [*bump_pins.release_tags(repo.name), *(tag for tag in repo.pinned if bump_pins.RELEASE_TAG.match(tag))]
    return max(tags, key=bump_pins.version_key, default="v0.0.0")


def version_problem(repo, version, sha):
    """Why <sha> must not ship as <version>: some plugin.json there doesn't say so.
    None when all is well. Asked before the merge into main and again before the
    tag, which is hard to take back: the gitflow scripts only read a plugin.json
    at the root of the repo, and a human may have merged the PR."""
    for subfolder in repo.subfolders:
        path = f"{subfolder + '/' if subfolder else ''}.claude-plugin/plugin.json"
        try:
            found = bump_pins.manifest_version(repo.name, subfolder, sha)
        except (ValueError, AttributeError):
            return f"{path} is not valid JSON"
        except subprocess.CalledProcessError as error:
            if "404" in (error.stderr or ""):
                return f"{path} is missing"
            raise
        if found != version:
            return f"{path} says {found!r}, not {version}"
    return None


def release_branches(repo):
    """(open, leftover) release/* branches on origin. A leftover is finished, or was
    given up: main holds it, its version is no newer than the last release, or its PR
    was merged (and perhaps taken back since) and no new one is open."""
    listing = catalog.run("git", "ls-remote", "--heads", f"https://github.com/{repo.name}.git", "refs/heads/release/*")
    heads = {pr["headRefName"] for pr in json.loads(catalog.run(
        "gh", "pr", "list", "--repo", repo.name, "--state", "open", "--limit", MANY, "--json", "headRefName,isCrossRepository"))
        if not pr.get("isCrossRepository")}
    merged = {pr["headRefName"] for pr in merged_releases(repo)} - heads
    newest, still_open, leftover = bump_pins.version_key(newest_release(repo)), set(), set()
    for line in listing.splitlines():
        sha, ref = line.split("\t")
        name = ref.removeprefix("refs/heads/")
        match = VERSION_BRANCH.match(name)
        old = (match and bump_pins.version_key(f"v{match.group(2)}") <= newest) or name in merged or bump_pins.on_main(repo.name, sha)
        (leftover if old else still_open).add(name)
    return still_open, leftover


def hotfix_problem(repo):
    """Why a hotfix can't land, or None. gitflow merges it back into an open
    release/* when there is one, and takes a leftover on origin for open: the fix
    would never reach develop."""
    still_open, leftover = release_branches(repo)
    if leftover and not still_open:
        return (f"{', '.join(sorted(leftover))} is a release branch that is finished or was given up, but it is still on origin, and the fix would be merged back "
                "there instead of into develop. Delete it on GitHub")
    return None


def landing_order(pr):
    """Back-merges first, then what goes into main, lowest version first."""
    match = VERSION_BRANCH.match(pr["headRefName"])
    return bump_pins.version_key(f"v{match.group(2)}") if match else (-1, 0, 0)


def merge_move_prs(repo, dry_run, visit, before, overdue_after):
    """Merge each open move PR in <repo> that is ready; note the rest in <visit>.
    Returns (how many it saw, whether one landed on main).

    For each move PR (features are skipped silently), in landing order:
      1. read its checks, head commit, mergeability and draft state
      2. a draft is not a go-ahead: leave it
      3. a conflict or failed checks -> stuck; checks running, or GitHub still
         working out mergeability -> waiting. No checks: waiting, then stuck
         when none has started <overdue_after> seconds after the first look at it
      4. green for the first time: wait one more look, in case another
         workflow's checks have yet to show up
      5. into main: it must be newer than the last release, carry its version,
         and be the only one landing, or two tags would sit on the same commit.
         While a lower version waits for its checks, a higher one waits too:
         once the higher one is out, the lower one never can be
      6. merge with a merge commit, pinned to the head commit whose checks
         were read (--match-head-commit): a push in between makes it refuse
         instead of merging unchecked code; the next look judges the new head
    """
    listed = json.loads(catalog.run("gh", "pr", "list", "--repo", repo.name, "--state", "open", "--limit", MANY,
                                    "--json", "number,headRefName,baseRefName,isCrossRepository,isDraft"))
    moves = sorted((pr for pr in listed if is_move_pr(pr)), key=landing_order)
    for pr in listed:
        if (not pr.get("isCrossRepository") and not pr.get("isDraft") and pr["baseRefName"] == PRODUCTION and MISNAMED.match(pr["headRefName"])
                and not VERSION_BRANCH.match(pr["headRefName"])):
            visit.stuck.append(f"#{pr['number']} {pr['headRefName']} -> {PRODUCTION}: the branch must be named "
                               "release/X.Y.Z or hotfix/X.Y.Z, so the pipeline leaves it alone")
    landed = held = False
    for pr in moves:
        number, about = str(pr["number"]), f"#{pr['number']} {pr['headRefName']} -> {pr['baseRefName']}"
        state = json.loads(catalog.run("gh", "pr", "view", number, "--repo", repo.name,
                                       "--json", "statusCheckRollup,headRefOid,mergeable,isDraft"))
        rollup = state.get("statusCheckRollup") or []
        checks, into_main = checks_state(rollup), pr["baseRefName"] == PRODUCTION
        if state.get("isDraft"):
            catalog.report(f"{repo.plugin}: {about} — skipped: it is a draft")
            continue
        if state.get("mergeable") == "CONFLICTING":
            visit.stuck.append(f"{about} has a merge conflict")
            continue
        if checks == "failed":
            visit.stuck.append(f"{about}: its checks failed")
            continue
        if checks == "none":
            head, since = before.unchecked.get(number, (None, 0))
            since = since if head == state["headRefOid"] else time.monotonic()
            visit.unchecked[number] = state["headRefOid"], since
            if time.monotonic() - since >= overdue_after:
                visit.stuck.append(f"{about}: no checks ran, and it never merges without one")
                continue
        if checks != "passed":
            held = held or into_main
            visit.waiting.append(f"{about}: " + ("no checks have started" if checks == "none" else "its checks have not finished"))
            continue
        if state.get("mergeable") != "MERGEABLE":
            held = held or into_main
            visit.waiting.append(f"{about}: GitHub has not worked out yet whether it can be merged")
            continue
        if into_main:
            if landed or held:
                visit.waiting.append(f"{about}: another release goes first")
                continue
            kind, version = VERSION_BRANCH.match(pr["headRefName"]).groups()
            newest = newest_release(repo)
            problem = version_problem(repo, version, state["headRefOid"]) or (kind == "hotfix" and hotfix_problem(repo))
            if bump_pins.version_key(f"v{version}") <= bump_pins.version_key(newest):
                problem = f"{version} is not newer than {newest}, which is already released"
            if not problem and visit.reverted:
                problem = loses_on_merge(repo, number, state["headRefOid"])
            if problem:
                visit.stuck.append(f"{about}: {problem}")
                continue
        if dry_run:
            catalog.report(f"{repo.plugin}: {about} — would merge (checks passed)")
        else:
            visit.green[number] = (state["headRefOid"], len(rollup))
            if before.green.get(number) != visit.green[number]:
                held = held or into_main
                visit.waiting.append(f"{about}: its checks passed, making sure no more start")
                continue
            code, output = catalog.run_status("gh", "pr", "merge", number, "--repo", repo.name, "--merge",
                                              "--match-head-commit", state["headRefOid"])
            if code != 0 and NOT_YET in output:
                held = held or into_main
                head, since = before.blocked.get(number, (None, 0))
                since = since if head == state["headRefOid"] else time.monotonic()
                visit.blocked[number] = state["headRefOid"], since
                (visit.stuck if time.monotonic() - since >= overdue_after else visit.waiting).append(
                    f"{about}: the branch rules of {pr['baseRefName']} are not met (a required check or review is missing)")
                continue
            if code != 0 and NO_ACCESS.search(output):
                held = held or into_main
                visit.stuck.append(f"{about}: PIPELINE_TOKEN may not merge it: {output.strip()[-300:]}")
                continue
            if code != 0:
                held = held or into_main
                visit.waiting.append(f"{about}: the merge failed: {output.strip()[-300:]}")
                continue
            catalog.report(f"{repo.plugin}: {about} — merged (checks passed)")
        landed = landed or into_main
    return len(moves), landed and not dry_run


def merged_releases(repo):
    """The release/hotfix PRs merged into main, newest version first, each with its
    "kind", "version" and "merge" commit. Only from this repo, not a fork."""
    merged = json.loads(catalog.run(
        "gh", "pr", "list", "--repo", repo.name, "--state", "merged", "--base", PRODUCTION, "--limit", MANY,
        "--json", "number,headRefName,headRefOid,isCrossRepository,mergeCommit,mergedAt"))
    found = {}
    for pr in merged:                                 # newest PR first: a reused name counts once
        match = VERSION_BRANCH.match(pr["headRefName"])
        if match and not pr.get("isCrossRepository"):
            found.setdefault(pr["headRefName"], dict(pr, kind=match.group(1), version=match.group(2),
                                                     merge=(pr.get("mergeCommit") or {}).get("oid")))
    return sorted(found.values(), key=lambda pr: bump_pins.version_key(f"v{pr['version']}"), reverse=True)


def releases_to_finish(repo, merged):
    """Those of <merged> that landed but are not finished, lowest version first: newer
    than the newest release tag, and than what the catalog lists. Older ones without
    a tag are from before this pipeline."""
    newest = bump_pins.version_key(newest_release(repo))
    return [pr for pr in reversed(merged) if bump_pins.version_key(f"v{pr['version']}") > newest]


def prepare_clone(repo, clone, release):
    """Give a fresh clone the LOCAL branches finish-release.sh looks for.

    A clone has only its default branch locally; the gitflow scripts resolve
    main, develop and open release/* from local refs. So create:
      - main at the merge of this release's PR, not at origin's tip: finish tags
        local main, and by now more may have landed there
      - develop, from origin
      - the release/hotfix being finished, at the commit its PR merged. Taken
        from the PR, so a branch deleted on GitHub after the merge is no loss,
        and a commit pushed there later is not taken for released
      - for a hotfix: every release/* still open, so it merges back into the
        release that would otherwise ship without it
    A repo without develop merges back into main, where the release already is.
    Returns the branches this release may be merged back into.
    """
    def local(*command):
        return catalog.run("git", "-C", clone, *command)
    on_origin = {name.removeprefix("origin/") for name in
                 local("for-each-ref", "--format=%(refname:short)", "refs/remotes/origin").split()} - {"HEAD", "origin"}
    local("fetch", "-q", "origin", f"refs/pull/{release['number']}/head")
    local("checkout", "-q", "--detach", release["merge"])
    branches = {PRODUCTION: release["merge"], release["headRefName"]: release["headRefOid"]}
    if INTEGRATION in on_origin:
        branches[INTEGRATION] = f"origin/{INTEGRATION}"
    else:
        local("config", "gitflow.branch.develop", PRODUCTION)
    if release["kind"] == "hotfix":
        still_open, _ = release_branches(repo)
        branches.update({name: f"origin/{name}" for name in still_open & on_origin})
    for name, commit in branches.items():
        local("branch", "-f", name, commit)
    local("checkout", "-q", PRODUCTION)
    return set(branches) - {PRODUCTION, release["headRefName"]} or {PRODUCTION}


def taken_back(clone, release):
    """How a human took this release's merge back: "taken off", "reverted", or "" when
    it still stands (also when the revert was itself reverted)."""
    if catalog.run_status("git", "-C", clone, "merge-base", "--is-ancestor", release["merge"], f"origin/{PRODUCTION}")[0] != 0:
        return "taken off"

    def reverts(commit):
        return catalog.run("git", "-C", clone, "log", "--fixed-strings", f"--grep=This reverts commit {commit}",
                           "--format=%H", f"{commit}..origin/{PRODUCTION}").split()
    return "reverted" if any(not reverts(revert) for revert in reverts(release["merge"])) else ""


def lost_files(clone, head, merged):
    """The files that come out differently in <merged> than in the release <head>. After
    a revert on main, git takes the reverted work for merged already and leaves it out."""
    return catalog.run("git", "-C", clone, "diff", "--name-only", head, merged).split("\n")[:-1]


def lost_problem(files):
    shown = ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
    return (f"an earlier release was reverted on {PRODUCTION}, so these files would be missing or old in this one: {shown}. "
            f"Revert that revert on {PRODUCTION} first, or take the same work out of this release too")


def loses_on_merge(repo, number, head):
    """lost_problem() of merging PR <number> into main now, or None. A conflict is GitHub's to report."""
    with tempfile.TemporaryDirectory(prefix=f"look-{repo.plugin}-") as clone:
        catalog.run("git", "clone", "-q", "--no-checkout", f"https://github.com/{repo.name}.git", clone)
        catalog.run("git", "-C", clone, "fetch", "-q", "origin", f"refs/pull/{number}/head")
        code, tree = catalog.run_status("git", "-C", clone, "merge-tree", "--write-tree", f"origin/{PRODUCTION}", head)
        files = lost_files(clone, head, tree.split()[0]) if code == 0 else []
        return lost_problem(files) if files else None


def finish_release(repo, release, gitflow_dir, dry_run, visit):
    """Finish one landed release with the gitflow plugin's own scripts. True when it is out.

    First, the reasons never to tag it: a squashed PR (main doesn't contain the
    branch, so git can't tell what landed), a wrong version, and a hotfix that
    would miss develop. A human may have merged it. Then, in a fresh
    clone (git authenticates through gh's GH_TOKEN, so it can push):
      1. prepare_clone: the local branches finish works from
      2. gitflow.testCommand=true — CI already passed on this exact commit, and it
         keeps the plugin's own code from ever running with the token
      3. finish-release.sh <kind> finish — main is already merged, so finish only
         tags local main and never pushes main (RELEASE_MERGE=local); the merge
         back is pushed (BACK_MERGE=push), unless it goes to main itself, in a
         repo without develop: the release is there already. A dry run runs `plan` instead: the
         same checks, read-only.
      4. publish — push the tag, create the GitHub Release (opening the
         release was the go-ahead for this)
      5. delete the branch on origin when nothing was pushed to it since
    A refusal finish-release.sh names (exit 2 or 3) is stuck: a human looks.
    Anything else is tried again: every step skips what is already done.
    """
    kind, version, branch = release["kind"], release["version"], release["headRefName"]
    if not release["merge"]:
        visit.stuck.append(f"{branch}: GitHub names no merge commit for #{release['number']}; finish it locally")
        return False
    with tempfile.TemporaryDirectory(prefix=f"pipeline-{repo.plugin}-") as clone:
        # Without symlinks: the gitflow scripts write to files in this clone while the
        # key is around, and a link in a plugin repo could point them outside its files.
        catalog.run("git", "clone", "-q", "-c", "core.symlinks=false", f"https://github.com/{repo.name}.git", clone)
        for key, value in (("user.name", "github-actions[bot]"),
                           ("user.email", "41898282+github-actions[bot]@users.noreply.github.com"),
                           ("gitflow.testCommand", "true")):
            catalog.run("git", "-C", clone, "config", key, value)
        how = taken_back(clone, release)
        if how:
            visit.reverted = visit.reverted or how == "reverted"
            way_out = (f"revert that revert on {PRODUCTION}, and it goes out" if how == "reverted" else
                       "open a release with a higher version; it is not held up, and closes this issue")
            visit.withdrawn[version] = (f"{branch}: #{release['number']} was merged, then {how} {'on ' if how == 'reverted' else ''}{PRODUCTION} "
                                   f"before it was tagged. Nothing was released. To ship it after all, {way_out}")
            return False
        visit.withdrawn.pop(version, None)
        back_into_main = prepare_clone(repo, clone, release) == {PRODUCTION}
        if catalog.run_status("git", "-C", clone, "merge-base", "--is-ancestor", branch, PRODUCTION)[0] != 0:
            visit.stuck.append(f"{branch}: #{release['number']} was squashed or rebased, not merged with a merge commit, so it "
                               f"can't be tagged. Merge {branch} into {PRODUCTION} with a merge commit by hand, then tag it")
            return False
        problem = version_problem(repo, version, release["merge"]) or (kind == "hotfix" and hotfix_problem(repo))
        if not problem and visit.reverted:
            files = lost_files(clone, release["headRefOid"], release["merge"])
            problem = files and lost_problem(files)
        if problem:
            visit.stuck.append(f"{branch} is merged but not tagged: {problem}")
            return False
        env = dict(os.environ, CC_GITFLOW_REGULATOR_RELEASE_MERGE="local",
                   CC_GITFLOW_REGULATOR_BACK_MERGE="local" if back_into_main else "push")
        finish_script = f"{gitflow_dir}/scripts/finish-release.sh"

        def step(*args):
            """Run one gitflow step in the clone; note a non-zero exit with its last lines."""
            code, output = catalog.run_status("bash", *args, cwd=clone, env=env)
            if code != 0:
                tail = " | ".join(output.strip().splitlines()[-5:])
                line = f"{branch}: {args[1]} {args[2]} stopped (exit {code}): {tail}"
                (visit.stuck if code in NAMED_REFUSALS else visit.waiting).append(line)
                visit.failed = visit.failed or code not in NAMED_REFUSALS
            return code, output

        if dry_run:
            back = INTEGRATION if catalog.run_status("git", "-C", clone, "rev-parse", "-q", "--verify", INTEGRATION)[0] == 0 else PRODUCTION
            if kind == "release" and catalog.run_status("git", "-C", clone, "merge-tree", "--write-tree", back, PRODUCTION)[0] == 1:
                visit.stuck.append(f"{branch}: merging it back into {back} conflicts")
            elif step(finish_script, kind, "plan")[0] == 0:
                catalog.report(f"{repo.plugin}: {branch} — would finish (plan passed: tag v{version}, merge back, publish)")
            return False
        code, output = step(finish_script, kind, "finish")
        if code != 0:
            if "could not push" in output:                        # gitflow keeps git's reason to itself: ask git
                refused = re.search(r"could not push (.+?) \(", output)
                targets = refused.group(1).split() if refused else [INTEGRATION]
                pushed, why = catalog.run_status("git", "-C", clone, "push", "origin", *targets)
                if pushed != 0:
                    said = " ".join(line.removeprefix("remote:").strip() for line in why.splitlines()
                                    if line.startswith("remote:"))[:300] or why.strip()[-300:]      # GitHub's own words
                    line = f"{branch} is merged but not tagged: {' '.join(targets)} could not be pushed: {said}"
                    if visit.waiting:
                        visit.waiting.pop()
                    if NO_ACCESS.search(why):
                        visit.stuck.append(line)
                    else:
                        visit.waiting.append(line)
            return False
        if f"ask: push-tag v{version}" not in output:
            visit.stuck.append(f"{branch}: finish ended without offering the tag push; finish it locally")
            return False
        # Publish can be repeated: a refused tag push is most often over in seconds.
        if not catalog.eventually(lambda: catalog.run_status("bash", finish_script, kind, "publish", cwd=clone, env=env)[0] == 0,
                                  tries=3) and step(finish_script, kind, "publish")[0] != 0:
            return False
        if not catalog.eventually(lambda: bump_pins.release_tags(repo.name).get(f"v{version}") == release["merge"]):
            visit.stuck.append(f"{branch}: v{version} is not on origin at the merge of #{release['number']}")
            return False
        remote = re.search(r"^ask: delete-remote (\S+) (\S+)", output, re.M)
        if remote and remote.group(2) != release["headRefOid"]:
            catalog.report(f"{repo.plugin}: {branch} — left on origin: it has commits that are not in v{version}")
        elif remote and catalog.run_status("bash", f"{gitflow_dir}/scripts/finish-feature.sh", "delete-remote",
                                           remote.group(1), remote.group(2), cwd=clone, env=env)[0] != 0:
            catalog.report(f"{repo.plugin}: {branch} — left on origin: it could not be deleted")
        catalog.report(f"{repo.plugin}: {branch} — finished: v{version} tagged, merged back and published")
        visit.finished = True
        return True


def aftercare(repo, merged, dry_run, visit):
    """Recently merged releases that are not finished after all, though nothing above
    will pick them up: a run can die in between, and a human can merge or tag by hand.
      - not tagged, and a newer one is out: too late to release it, say so
      - no GitHub Release page: create it (each run tries again)
      - the newest one never reached develop: say so
    """
    def since(days):
        return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    tags = bump_pins.release_tags(repo.name)
    newest = max(tags, key=bump_pins.version_key, default="v0.0.0")
    recent = [pr for pr in merged if (pr.get("mergedAt") or "") > since(AFTERCARE_DAYS)]
    for release in recent:
        tag = f"v{release['version']}"
        if tag in tags:
            if release["mergedAt"] > since(PAGE_DAYS):
                release_page(repo, tag, dry_run, visit)
        elif bump_pins.version_key(tag) < bump_pins.version_key(newest) and not was_taken_back(repo, release):
            visit.stuck.append(f"{release['headRefName']} was merged but never released, and {newest} is already out. "
                               "Release its changes under a newer version")
    release = next((pr for pr in recent if f"v{pr['version']}" == newest), None)
    if not release:
        return
    heads = {line.split("\t")[1].removeprefix("refs/heads/") for line in
             catalog.run("git", "ls-remote", "--heads", f"https://github.com/{repo.name}.git").splitlines() if "\t" in line}
    # A hotfix may have gone back into an open release instead.
    targets = [INTEGRATION, *(sorted(release_branches(repo)[0]) if release["kind"] == "hotfix" else [])]
    if INTEGRATION in heads and not catalog.eventually(
            lambda: any(contains(repo, target, sha) for target in targets for sha in (release["headRefOid"], tags[newest]))):
        visit.stuck.append(f"{newest} is out, but it was never merged back into {INTEGRATION}")


def was_taken_back(repo, release):
    """taken_back(), for a release there is no clone of."""
    if not release["merge"]:
        return False
    with tempfile.TemporaryDirectory(prefix=f"look-{repo.plugin}-") as clone:
        catalog.run("git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"https://github.com/{repo.name}.git", clone)
        return taken_back(clone, release)


def release_page(repo, tag, dry_run, visit):
    """Create the GitHub Release page of <tag> if it has none, with the tag's own notes."""
    code, output = catalog.run_status("gh", "release", "view", tag, "--repo", repo.name)
    if code == 0:
        return
    if "not found" not in output:
        visit.waiting.append(f"could not read the GitHub Release page of {tag}: {output.strip()[-300:]}")
        return
    if dry_run:
        catalog.report(f"{repo.plugin}: {tag} — would create its GitHub Release page")
        return
    with tempfile.TemporaryDirectory(prefix=f"notes-{repo.plugin}-") as clone:
        catalog.run("git", "clone", "-q", "--bare", "--filter=blob:none", f"https://github.com/{repo.name}.git", clone)
        notes = catalog.run("git", "-C", clone, "tag", "-l", "--format=%(contents:body)", tag).strip()
    code, output = catalog.run_status("gh", "release", "create", tag, "--repo", repo.name, "--title", tag,
                                      "--notes", notes or f"Release {tag.removeprefix('v')}")
    if code != 0:
        visit.stuck.append(f"{tag} is out, but it has no GitHub Release page: {output.strip()[-300:]}")
    else:
        catalog.report(f"{repo.plugin}: {tag} — created its GitHub Release page")


def contains(repo, branch, sha):
    """True when <branch> on origin holds the commit <sha>."""
    status = json.loads(bump_pins.gh_api(f"repos/{repo.name}/compare/{branch}...{sha}"))["status"]
    return status in ("behind", "identical")


def look_at(repo, gitflow_dir, dry_run, before, overdue_after):
    """One look at one repo. Finish what has landed, lowest version first; only when
    nothing landed is left unfinished, merge what is ready and finish that too."""
    visit = Visit()

    def finish_landed():
        """(what had landed, is the way free?, what comes after the one just finished)"""
        landed = releases_to_finish(repo, merged_releases(repo))
        for place, release in enumerate(landed):
            if finish_release(repo, release, gitflow_dir, dry_run, visit):
                return landed, True, landed[place + 1:]
            if release["version"] not in visit.withdrawn:        # not out, and not taken back either
                return landed, False, []
        return landed, True, []                                  # nothing landed, or all of it taken back
    try:
        landed, free, following = finish_landed()
        moves = 0
        if free and not following:
            moves, just_landed = merge_move_prs(repo, dry_run, visit, before, overdue_after)
            if just_landed:
                finish_landed()
                if not visit.finished and not visit.stuck and not visit.waiting:
                    visit.waiting.append("merged into main; waiting for GitHub to list it")
        elif following:
            visit.waiting.append(f"{following[0]['headRefName']} is next")
        if visit.withdrawn:                                      # until a higher version is out
            newest = bump_pins.version_key(newest_release(repo))
            visit.stuck.extend(reason for version, reason in visit.withdrawn.items() if bump_pins.version_key(f"v{version}") > newest)
        aftercare(repo, merged_releases(repo), dry_run, visit)
        if not moves and not landed and not visit.stuck:
            catalog.report(f"{repo.plugin}: nothing to move")          # a quiet run still says it ran
    except Exception as error:                        # one repo's trouble never stops the others
        visit.waiting.append(f"error: {reason_of(error)}")
        visit.failed = visit.unreadable = True
    return visit


def plugin_repos(entries, only=""):
    """The GitHub repos behind the catalog's entries, each once and with all its
    plugins; with <only>, just the repo of that plugin."""
    repos = {}
    for entry in entries:
        source = entry.get("source")
        located = catalog.github_repo(source) if isinstance(source, dict) else None   # a path is a str
        if not located:
            catalog.report(f"{entry['name']}: skipped — not on GitHub")
            continue
        repo = repos.setdefault(located[0], Repo(located[0]))
        repo.plugins.append(entry["name"])
        repo.subfolders.append(located[1])
        repo.pinned.append(source.get("ref", ""))
    return [repo for repo in repos.values() if not only or only in repo.plugins]


def arguments(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--plugin", default="")
    parser.add_argument("--gitflow-dir", default="gitflow", help="cc-gitflow-regulator checkout")
    parser.add_argument("--poll", type=float, default=10, help="seconds between looks")
    parser.add_argument("--patience", type=float, default=2700, help="seconds to keep looking")
    parser.add_argument("--sweep", type=float, default=30, help="seconds between looks at the repos that weren't waiting")
    parser.add_argument("--overdue", type=float, default=300,
                        help="seconds: a PR with no check by then has no CI, a repo not readable by then is down")
    return parser.parse_args(argv)


def watch(repos, args):
    """Look at every repo until nothing is waiting, a release is out, or time is up.
    Returns (repo name -> its last Visit, the repos still waiting, whether time was up).

    Each repo is looked at on its own clock, so a slow one holds up no other:
    again after <poll> seconds while something there waits, else after <sweep>.
    Looks still running at the end get GRACE seconds; then they are stopped,
    and that repo counts as waiting. The next run carries on there.
    """
    started, visits = time.monotonic(), {}
    due, running, looking = {repo.name: started for repo in repos}, {}, {repo.name for repo in repos}

    def take_in(done):
        for future in done:
            repo = running.pop(future)
            before, visit = visits.get(repo.name, Visit()), future.result()
            visits[repo.name] = visit
            visit.finished = visit.finished or before.finished
            for reason in visit.waiting:
                if reason not in before.waiting:                       # say it once, not every poll
                    catalog.report(f"{repo.plugin}: waiting — {reason}")
            overdue = time.monotonic() - started >= args.overdue
            waits = visit.waiting and not (overdue and visit.unreadable)
            (looking.add if waits else looking.discard)(repo.name)
            due[repo.name] = time.monotonic() + (args.poll if waits else args.sweep)
    with ThreadPoolExecutor(len(repos)) as pool:
        while True:
            now, busy = time.monotonic(), {repo.name for repo in running.values()}
            for repo in repos:
                if repo.name not in busy and due[repo.name] <= now and not (args.dry_run and repo.name in visits):
                    running[pool.submit(look_at, repo, args.gitflow_dir, args.dry_run, visits.get(repo.name, Visit()), args.overdue)] = repo
            busy = {repo.name for repo in running.values()}
            pause = max(0.01, min([due[repo.name] for repo in repos if repo.name not in busy] + [started + args.patience, now + 5]) - now)
            if running:
                take_in(wait(running, timeout=pause, return_when=FIRST_COMPLETED).done)
            else:
                time.sleep(pause)
            released = any(visit.finished for visit in visits.values())
            out_of_time = time.monotonic() - started >= args.patience
            if released or out_of_time or not (running if args.dry_run else looking):
                take_in(wait(running, timeout=GRACE).done)
                # Such a last look can find something new to wait for.
                if args.dry_run or running or released or out_of_time or not looking:
                    break
        if running:
            catalog.stop_commands()
            wait(running)
            for repo in running.values():                        # also one that was idle: who knows what it had begun
                looking.add(repo.name)
                visits[repo.name] = Visit(waiting=["GitHub did not answer in time"], failed=True, unreadable=True,
                                          finished=visits.get(repo.name, Visit()).finished)
    return visits, [repo for repo in repos if repo.name in looking], out_of_time


def run(args):
    """Look at every repo; look again at those still waiting; say what is stuck."""
    if not os.environ.get("GH_TOKEN"):
        catalog.stuck(EVERY_PLUGIN, "the PIPELINE_TOKEN secret is not set, so no release can go out (README, Setup)")
        return 0
    # gh lends git its GH_TOKEN, so plain URLs can push and the token never
    # appears on a command line (or in an error message that quotes one).
    catalog.run("gh", "auth", "setup-git")
    repos = plugin_repos(catalog.load_catalog(), args.plugin)
    if not repos:
        catalog.report(f"no plugin called {args.plugin!r} in the catalog")
        return 1
    visits, looking, out_of_time = watch(repos, args)
    released = any(visit.finished for visit in visits.values())
    if args.dry_run:
        for repo in repos:
            for reason in visits[repo.name].stuck:
                catalog.report(f"{repo.plugin}: would be stuck — {reason}")
        return 1 if any(visit.unreadable for visit in visits.values()) else 0
    another_run = released and bool(looking) and not out_of_time
    if another_run and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write("again=true\n")
    failed = False
    for repo in repos:
        visit = visits[repo.name]
        for reason in visit.stuck:
            catalog.stuck(repo.plugin, reason)
        if visit.waiting and not (another_run and repo in looking):
            failed = failed or visit.failed
            for reason in visit.waiting:
                catalog.stuck(repo.plugin, f"gave up waiting. {reason}")
        elif not visit.waiting and not visit.stuck:
            for plugin in repo.plugins:
                catalog.clear(plugin)
    if not args.plugin:                                          # a run for one plugin knows nothing of the others
        catalog.clear(EVERY_PLUGIN)
    return 1 if failed else 0


def main(argv=None):
    """run(), but a crash gets an issue too: nothing was released, and nobody would know."""
    args = arguments(argv)
    try:
        code = run(args)
    except Exception as error:
        catalog.stuck(EVERY_PLUGIN, f"the pipeline stopped before it was done: {reason_of(error)}")
        code = 1
    catalog.done("pipeline.py")
    return code


if __name__ == "__main__":
    sys.exit(main())
