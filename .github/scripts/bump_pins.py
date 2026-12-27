"""Find plugins whose own repo has a newer release tag than the catalog pins, and
open one pull request per plugin that moves its pin.

How it works, for each plugin entry in .claude-plugin/marketplace.json:
  1. Work out the plugin's GitHub repo (and subfolder, for a git-subdir source).
     Entries that are not on github.com are skipped.
  2. List the repo's tags with `git ls-remote` (public repos need no token) and keep
     only strict release tags, vX.Y.Z. Messy tags such as `vv.0.0.1` or
     `name--v0.3.0` are ignored.
  3. Take the highest release tag. If it is not newer than the pinned `ref`, stop.
  4. Use the COMMIT the tag points at (annotated tags are peeled with `^{}`), not
     the tag object - the catalog pins a commit.
  5. Refuse the bump if that commit is not on the plugin's `main` branch, or if the
     plugin.json at that commit names a different version than the tag.
  6. Update `version`, `ref` and `sha` in the entry plus the plugin's row in
     README.md, then (with --open-prs) commit that one change on its own branch
     off main and open a PR, unless one is already open for that branch.

Usage:
  python bump_pins.py --dry-run              # report what would change
  python bump_pins.py --open-prs [--plugin X] # what the workflow runs
Exit code 1 means at least one plugin was refused; the others still proceed.
"""
import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import catalog                  # shared: catalog.run() (faked in tests), github_repo(), MANIFEST
from catalog import MANIFEST, ROOT, github_repo

README = ROOT / "README.md"
BASE_BRANCH = "main"            # bump PRs go straight to main (users install from it)
RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def release_tags(repo):
    """Map each vX.Y.Z tag to the commit it points at (peeled), via git ls-remote."""
    out = catalog.run("git", "ls-remote", "--tags", f"https://github.com/{repo}.git", timeout=catalog.LOOKUP)
    plain, peeled = {}, {}
    for line in out.splitlines():
        sha, ref = line.split("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            peeled[name[:-3]] = sha          # annotated tag -> its commit
        else:
            plain[name] = sha                # lightweight tag commit, or a tag object
    tags = {}
    for name, sha in plain.items():
        if RELEASE_TAG.match(name):
            tags[name] = peeled.get(name, sha)
    return tags


def version_key(tag):
    return tuple(int(part) for part in RELEASE_TAG.match(tag).groups())


def gh_api(path, raw=False):
    args = ["gh", "api", path]
    if raw:
        args += ["-H", "Accept: application/vnd.github.raw"]
    return catalog.run(*args, timeout=catalog.LOOKUP)


def on_main(repo, sha):
    """True when the commit is reachable from the repo's main branch."""
    status = json.loads(gh_api(f"repos/{repo}/compare/{BASE_BRANCH}...{sha}"))["status"]
    return status in ("behind", "identical")


def manifest_version(repo, subfolder, sha):
    path = f"{subfolder}/.claude-plugin/plugin.json" if subfolder else ".claude-plugin/plugin.json"
    return json.loads(gh_api(f"repos/{repo}/contents/{path}?ref={sha}", raw=True)).get("version")


def find_bump(entry):
    """What to do about one catalog entry: ("bump", (name, repo, new_tag, new_sha,
    version)), ("refused", (name, reason)), or None when there is nothing newer."""
    name, source = entry["name"], entry.get("source")
    located = github_repo(source) if isinstance(source, dict) else None
    if not located:
        return None                                          # relative path or non-GitHub host
    repo, subfolder = located
    latest = max(tags := release_tags(repo), key=version_key, default=None)
    # What is listed now: the pinned tag, or the entry's version when the pin is something else.
    pinned = next((tag for tag in (source.get("ref", ""), f"v{entry.get('version', '')}") if RELEASE_TAG.match(tag)), None)
    if not latest or (pinned and version_key(latest) <= version_key(pinned)):
        return None                                          # already current (never downgrade)
    sha = tags[latest]
    if not on_main(repo, sha):
        return "refused", (name, f"{latest} ({sha[:7]}) is not on {repo}@{BASE_BRANCH}")
    version = manifest_version(repo, subfolder, sha)
    if version != latest[1:]:
        return "refused", (name, f"tag {latest} but plugin.json at {sha[:7]} says {version!r}")
    return "bump", (name, repo, latest, sha, version)


def find_bumps(manifest, only=None):
    """(bumps, refusals) over the whole catalog, see find_bump. An entry whose
    repo or plugin.json can't be read is a refusal, and never stops the others."""
    def home(entry):
        source = entry.get("source")
        return (github_repo(source) if isinstance(source, dict) else None) or (entry["name"],)
    # With <only>, every plugin of that repo: they are released together.
    wanted = {home(entry)[0] for entry in manifest["plugins"] if not only or entry["name"] == only}
    def ask(entry):
        try:
            return catalog.retrying(lambda: find_bump(entry))
        except Exception as error:                           # unreachable, not JSON, not an object, too slow
            return "refused", (entry["name"], f"could not read it: {(getattr(error, 'stderr', '') or str(error)).strip()[-300:]}")
    found = {"bump": [], "refused": []}
    with ThreadPoolExecutor(8) as pool:                          # one slow repo must not hold up the rest
        for answer in pool.map(ask, [entry for entry in manifest["plugins"] if home(entry)[0] in wanted]):
            if answer:
                found[answer[0]].append(answer[1])
    return found["bump"], found["refused"]


class OtherWork(Exception):
    """The bump's branch holds commits this script did not make."""


def apply_bump(bump):
    """Rewrite marketplace.json and the README row for one plugin, on disk."""
    name, _repo, tag, sha, version = bump
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    for entry in manifest["plugins"]:
        if entry["name"] == name:
            if "version" in entry:
                entry["version"] = version
            entry["source"]["ref"] = tag
            entry["source"]["sha"] = sha
    MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    readme = README.read_text(encoding="utf-8")
    readme = re.sub(rf"^(\| {re.escape(name)} \| )[^|]+( \|)", rf"\g<1>{version}\g<2>", readme, flags=re.M)
    README.write_text(readme, encoding="utf-8")


def open_pr(bump, merge=False):
    """Commit one bump on its own branch off main and open a PR for it.

    With merge: merge that PR straight away (merge commit). find_bumps already
    refused anything it could not verify (strict vX.Y.Z tag, tagged commit on
    the plugin's main, matching plugin.json version), so a bump that got this
    far needs no human: those checks are stricter than a click.
    """
    name, repo, tag, sha, version = bump
    branch = f"feature/bump-{name}-{version}"
    catalog.run("git", "fetch", "-q", "--prune", "origin")
    main = f"origin/{BASE_BRANCH}"
    catalog.run("git", "checkout", "-q", "-B", branch, main)
    apply_bump(bump)
    catalog.run("git", "add", str(MANIFEST), str(README))
    if not catalog.run("git", "status", "--porcelain", "--untracked-files=no").strip():
        catalog.report(f"{name}: already pinned to {tag}")
        return
    catalog.run("git", "commit", "-q", "-m", f"feat: pin {name} to {version}\n\n{repo}@{tag} ({sha}).")
    if catalog.run("git", "for-each-ref", f"refs/remotes/origin/{branch}").strip():
        # Left by a run that didn't get to the merge. Never forced: build on it, with
        # the files as they should be now. Someone else's commits there are theirs.
        me = catalog.run("git", "config", "user.email").strip()
        authors = set(catalog.run("git", "log", "--no-merges", "--format=%ae", f"{main}..origin/{branch}").split())
        if authors - {me}:
            raise OtherWork(f"{branch} holds commits that are not the pipeline's. Merge or delete that branch")
        if (catalog.run_status("git", "diff", "--quiet", f"origin/{branch}", "HEAD")[0] == 0
                and catalog.run_status("git", "merge-base", "--is-ancestor", main, f"origin/{branch}")[0] == 0):
            joined = f"origin/{branch}"                      # it is all there already
        else:
            joined = catalog.run("git", "commit-tree", "HEAD^{tree}", "-p", f"origin/{branch}", "-p", "HEAD",
                                 "-m", f"feat: pin {name} to {version}, on today's catalog").strip()
        catalog.run("git", "reset", "-q", "--hard", joined)
    catalog.run("git", "push", "-q", "origin", branch)
    head = catalog.run("git", "rev-parse", "HEAD").strip()
    listed = json.loads(catalog.run("gh", "pr", "list", "--head", branch, "--base", BASE_BRANCH, "--state", "open",
                                    "--json", "number,isCrossRepository"))
    # Not a fork's: anyone can open a PR from a branch with this name.
    pr = next((str(listing["number"]) for listing in listed if not listing["isCrossRepository"]), None)
    if not pr:
        body = (f"Moves `{name}` to `{tag}`.\n\n- version: `{version}`\n- ref: `{tag}`\n- sha: `{sha}`\n\n"
                f"The commit is on `{repo}@{BASE_BRANCH}` and its `plugin.json` says `{version}`.\n\n"
                "Opened by `.github/workflows/pipeline.yml`.")
        pr = catalog.run("gh", "pr", "create", "--base", BASE_BRANCH, "--head", branch,
                         "--title", f"feat: pin {name} to {version}", "--body", body).strip()       # its URL
    if merge:
        catalog.run("gh", "pr", "merge", pr, "--merge", "--delete-branch", "--match-head-commit", head)


def main():
    """run(), but a crash gets an issue too: a release would be out and not listed."""
    try:
        code = run()
    except Exception as error:
        catalog.stuck(catalog.EVERY_PLUGIN, f"the catalog could not be updated: {(getattr(error, 'stderr', '') or str(error)).strip()[-300:]}")
        code = 1
    catalog.done("bump_pins.py")
    return code


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--open-prs", action="store_true")
    parser.add_argument("--merge", action="store_true", help="merge each bump PR once it is open")
    parser.add_argument("--plugin", default="")
    args = parser.parse_args()

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    bumps, refusals = find_bumps(manifest, args.plugin or None)
    # catalog.report: each line also lands in the GitHub Actions run summary.
    for name, repo, tag, sha, version in bumps:
        catalog.report(f"bump  {name}: -> {version} ({repo}@{tag}, {sha})")
    for name, reason in refusals:
        catalog.stuck(name, f"the catalog can't follow it: {reason}")
    if not bumps and not refusals:
        catalog.report("all pins current")
    failed = False
    if args.open_prs:
        for bump in bumps:
            try:                                   # one stuck bump never blocks the others
                catalog.retrying(lambda: open_pr(bump, merge=args.merge))   # it can pick up its own PR
            except Exception as error:
                catalog.stuck(bump[0], f"released, but its catalog pull request failed: {(getattr(error, 'stderr', '') or str(error)).strip()[-300:]}")
                failed = True
    return 1 if refusals or failed else 0


if __name__ == "__main__":
    sys.exit(main())
