"""Ways to break the release promise: races, crashes halfway, conflicts, odd
tags, repos that are gone, broken manifests, alerts that fail. Written by an
independent checker. Same throwaway GitHub as test_releases.py.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from testing.world import GREEN, PENDING, RED, World

GITFLOW = os.environ.get("GITFLOW_DIR")
QUICK = ("--patience", "1")


@unittest.skipUnless(GITFLOW, "GITFLOW_DIR is not set")
class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.world = World(folder.name, GITFLOW)

    # --- acting -----------------------------------------------------------------------------
    def change(self, **changes):
        self.world.save({**self.world.state(), **changes})

    def push_commit(self, name, branch, file, text, message="feat: more", start=None):
        """Someone commits <file> on origin/<branch>. Returns the commit."""
        world, work = self.world, self.world.folder / "work" / name
        world.sh("git", "fetch", "-q", "origin", cwd=work)
        world.sh("git", "checkout", "-q", "--detach", start or f"origin/{branch}", cwd=work)
        (work / file).parent.mkdir(parents=True, exist_ok=True)
        (work / file).write_bytes(text if isinstance(text, bytes) else text.encode())
        world.sh("git", "add", "-A", cwd=work)
        world.sh("git", "commit", "-q", "-m", message, cwd=work)
        world.sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=work)
        return world.sh("git", "rev-parse", "HEAD", cwd=work)

    def shell_push(self, name, branch, file):
        """The same, as a shell script for the fake gh's "before"."""
        return (f'd=$(mktemp -d); git clone -q -b {branch} https://github.com/jagp/{name}.git "$d"; cd "$d"; '
                f'echo late > {file}; git add -A; git commit -q -m "fix: late"; git push -q origin {branch}')

    def human_merges(self, name, number):
        """A person presses the merge button."""
        self.world.sh("gh", "pr", "merge", number, "--repo", f"jagp/{name}", "--merge")

    def crash_at(self, step, first=""):
        """pipeline.py is killed (-9) once, as it starts the gitflow <step>, after running <first>."""
        shim = self.world.folder / "shim" / "scripts"
        shim.mkdir(parents=True)
        for script in (Path(GITFLOW).resolve() / "scripts").iterdir():
            (shim / script.name).symlink_to(script)
        (shim / "finish-release.sh").unlink()
        marker = self.world.folder / "crashed"
        (shim / "finish-release.sh").write_text(
            f'if [ "$2" = {step} ] && [ ! -e {marker} ]; then touch {marker}; {first or ":"}; kill -9 $PPID; exit 9; fi\n'
            f'exec bash {Path(GITFLOW).resolve()}/scripts/finish-release.sh "$@"\n')
        self.world.gitflow = shim.parent

    def crash(self):
        """Run only the pipeline step; it must die (the job is gone, nothing after it runs)."""
        if not self.world.catalog.exists():
            self.world.build_catalog()
        code = self.world.script("pipeline.py", "--gitflow-dir", str(self.world.gitflow), "--poll", "0.05", "--patience", "20",
                                 env={"STUCK_FILE": str(self.world.folder / "lost.jsonl")})
        self.assertEqual(code, -9, self.world.log)

    def open_next_release(self):
        """1.2.0, cut after 1.1.0 and containing it, so it merges into main without a conflict."""
        number = self.world.open_release("alpha", "1.2.0")
        work = self.world.folder / "work" / "alpha"
        self.world.sh("git", "merge", "-q", "-X", "ours", "origin/release/1.1.0", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "release/1.2.0", cwd=work)
        return number

    # --- asking -----------------------------------------------------------------------------
    def commit(self, name, ref):
        return self.world.git(name, "rev-parse", f"{ref}^{{commit}}")

    def assert_tag_is_right(self, name, version, number):
        """The tag marks the merge of exactly that release's pull request, with its version."""
        world = self.world
        self.assertTrue(world.tagged(name, version), world.log)
        pr = world.state()["prs"][f"jagp/{name}"][number - 1]
        self.assertEqual(self.commit(name, f"v{version}^2"), pr["headRefOid"], f"v{version} is on another commit\n{world.log}")

    def assert_out(self, name, version, number=None):
        world = self.world
        if number:
            self.assert_tag_is_right(name, version, number)
        self.assertTrue(world.tagged(name, version), world.log)
        if world.git(name, "branch", "--list", "develop"):
            self.assertTrue(world.contains(name, "develop", f"v{version}"), "not merged back\n" + world.log)
        self.assertEqual(world.pin(name), (version, f"v{version}", self.commit(name, f"v{version}")), world.log)

    def issues(self, name):
        return [issue for issue in self.world.open_issues() if issue["title"].endswith(f": {name}")]

    def assert_one_issue(self, name, *words):
        issues = self.issues(name)
        self.assertEqual(len(issues), 1, self.world.log)
        for word in words:
            self.assertIn(word, issues[0]["body"], self.world.log)
        return issues[0]

    def assert_untouched(self, name, version):
        self.assertFalse(self.world.tagged(name, version), self.world.log)
        self.assertEqual(self.world.pin(name)[0], "1.0.0")
        self.assertEqual(self.commit(name, "main"), self.commit(name, "v1.0.0"), self.world.log)


class Races(Base):
    def test_push_between_reading_checks_and_merging(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=[GREEN, RED])
        self.change(before={"pr merge jagp/alpha": [self.shell_push("alpha", "release/1.1.0", "unchecked.txt")]})
        self.world.run_pipeline()
        self.assert_untouched("alpha", "1.1.0")
        self.assert_one_issue("alpha", "failed")

    def test_push_to_the_release_branch_just_after_it_merged_is_not_lost(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.change(before={"auth setup-git": [self.shell_push("alpha", "release/1.1.0", "late.txt")]})
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.1.0"), self.world.log)
        held = [b for b in self.world.git("alpha", "for-each-ref", "--format=%(refname)", "refs/heads").split()
                if "late.txt" in self.world.git("alpha", "ls-tree", "--name-only", b).split()]
        self.assertTrue(held, "the late commit is on no branch any more\n" + self.world.log)

    def test_a_second_check_that_shows_up_late(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=[GREEN, GREEN + PENDING, GREEN + RED])
        self.world.run_pipeline()
        self.assert_untouched("alpha", "1.1.0")

    def test_develop_moves_while_finishing(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        hook, marker = self.world.bare("alpha") / "hooks" / "pre-receive", self.world.folder / "moved"
        hook.parent.mkdir(exist_ok=True)
        # A teammate's push wins the race once: origin/develop moves, ours is rejected.
        hook.write_text(f'''#!/bin/bash
while read old new ref; do
  if [ "$ref" = refs/heads/develop ] && [ ! -e {marker} ]; then
    touch {marker}
    unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
    new=$(git -c user.name=t -c user.email=t@t commit-tree "$old^{{tree}}" -p "$old" -m "feat: teammate")
    git update-ref refs/heads/develop "$new"; echo "$new" > {marker}
    exit 1
  fi
done''')
        hook.chmod(0o755)
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)
        self.assertTrue(self.world.contains("alpha", "develop", marker.read_text().strip()))
        self.assertEqual(self.world.open_issues(), [])

    def test_the_catalog_moves_on_during_the_run(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.change(before={"pr merge jagp/interface-layer": [self.shell_push("interface-layer", "main", "other.txt")]})
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0")
        self.assertIn("other.txt", self.world.git("interface-layer", "ls-tree", "--name-only", "main"))

    def test_someone_else_pins_the_release_during_the_run(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.build_catalog()
        env = {"STUCK_FILE": str(self.world.folder / "s.jsonl")}
        self.world.script("pipeline.py", "--gitflow-dir", str(self.world.gitflow), "--poll", "0.05", env=env)
        other = self.world.folder / "other"
        self.world.sh("git", "clone", "-q", "https://github.com/jagp/interface-layer.git", other)
        manifest = other / ".claude-plugin" / "marketplace.json"
        listed = json.loads(manifest.read_text())
        listed["plugins"][0]["version"] = "1.1.0"
        listed["plugins"][0]["source"].update(ref="v1.1.0", sha=self.commit("alpha", "v1.1.0"))
        manifest.write_text(json.dumps(listed, indent=2, ensure_ascii=False) + "\n")
        (other / "README.md").write_text("| alpha | 1.1.0 | x |\n")
        self.world.sh("git", "commit", "-qam", "pinned by hand", cwd=other)
        self.world.sh("git", "push", "-q", "origin", "main", cwd=other)
        self.world.script("bump_pins.py", "--open-prs", "--merge", env=env)
        self.world.script("alerts.py", env=env)
        self.assert_out("alpha", "1.1.0")
        self.assertEqual(self.world.open_issues(), [], "a false alarm\n" + self.world.log)


class Crashes(Base):
    def crashed_after_landing(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        self.crash_at("finish")
        self.crash()
        self.assertFalse(self.world.tagged("alpha", "1.1.0"))
        return number

    def test_after_main_merged(self):
        number = self.crashed_after_landing()
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)

    def test_after_main_merged_then_main_moves_on(self):
        number = self.crashed_after_landing()
        self.push_commit("alpha", "main", "unreleased.txt", "x\n")
        self.world.run_pipeline()
        self.assert_tag_is_right("alpha", "1.1.0", number)

    def test_after_main_merged_then_the_next_release_opens(self):
        number = self.crashed_after_landing()
        second = self.open_next_release()
        self.world.run_pipeline()
        self.world.run_pipeline()
        self.assert_tag_is_right("alpha", "1.2.0", second)
        self.assert_tag_is_right("alpha", "1.1.0", number)

    def test_after_develop_pushed_before_the_tag(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        self.crash_at("publish")
        self.crash()
        self.assertTrue(self.world.contains("alpha", "develop", "main"))
        self.assertFalse(self.world.tagged("alpha", "1.1.0"))
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)
        self.assertIn("v1.1.0", self.world.state()["releases"]["jagp/alpha"])

    def test_after_the_tag_before_the_release_page_and_catalog(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        self.crash_at("publish", first="git push -q origin refs/tags/v1.1.0")
        self.crash()
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)
        self.assertTrue(self.world.state()["releases"].get("jagp/alpha") or self.world.open_issues(),
                        "no GitHub Release page, and nobody is told\n" + self.world.log)


class MergeBack(Base):
    def conflict(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        self.push_commit("alpha", "develop", "feature-1.1.0.txt", "something else\n")
        self.world.run_pipeline()
        return number

    def test_a_conflict_into_develop_then_resolved_by_hand(self):
        number = self.conflict()
        self.assertFalse(self.world.tagged("alpha", "1.1.0"))
        self.assert_one_issue("alpha", "feature-1.1.0.txt", "develop")
        work = self.world.folder / "work" / "alpha"
        self.world.sh("git", "fetch", "-q", "origin", cwd=work)
        self.world.sh("git", "checkout", "-q", "-B", "develop", "origin/develop", cwd=work)
        self.world.sh("git", "merge", "-q", "-X", "ours", "origin/release/1.1.0", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "develop", cwd=work)
        self.world.run_pipeline()
        # gitflow calls it merged back once develop has the BRANCH (not main's merge commit).
        self.assert_tag_is_right("alpha", "1.1.0", number)
        self.assertTrue(self.world.contains("alpha", "develop", "v1.1.0^2"), self.world.log)
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0")
        self.assertEqual(self.world.open_issues(), [])

    def test_a_conflict_into_develop_then_the_next_release(self):
        number = self.conflict()
        self.open_next_release()
        self.world.run_pipeline()
        self.world.run_pipeline()
        if self.world.tagged("alpha", "1.1.0"):
            self.assert_tag_is_right("alpha", "1.1.0", number)
        else:
            self.assertTrue(self.issues("alpha"), "1.1.0 was dropped and nobody is told\n" + self.world.log)

    def test_a_hotfix_with_an_old_release_branch_left_on_origin(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "branch", "release/1.0.0", "v1.0.0^{commit}")
        number = self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        self.assert_untouched("alpha", "1.0.1")                 # gitflow would lose the fix in the old branch
        self.assert_one_issue("alpha", "release/1.0.0", "Delete it")
        self.world.git("alpha", "branch", "-D", "release/1.0.0")
        self.world.run_pipeline()
        self.assert_out("alpha", "1.0.1", number)

    def test_a_human_merges_a_hotfix_with_an_old_release_branch_left_on_origin(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "branch", "release/1.0.0", "v1.0.0^{commit}")
        number = self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.human_merges("alpha", number)
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.0.1"), self.world.log)
        self.assert_one_issue("alpha", "release/1.0.0", "Delete it")
        self.world.git("alpha", "branch", "-D", "release/1.0.0")
        self.world.run_pipeline()
        self.assert_out("alpha", "1.0.1", number)

    def test_a_repo_without_develop_whose_main_moved_on(self):
        self.world.plugin("alpha", develop=False)
        number = self.world.open_release("alpha", "1.1.0")
        self.human_merges("alpha", number)
        self.push_commit("alpha", "main", "later.txt", "x\n")
        self.world.run_pipeline(*QUICK)
        self.assert_out("alpha", "1.1.0", number)
        self.assertIn("later.txt", self.world.git("alpha", "ls-tree", "--name-only", "main"))
        self.assertEqual(self.world.open_issues(), [])

    def test_a_subfolder_hotfix_while_a_release_is_open(self):
        self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.open_release("alpha", "1.1.0", isDraft=True)
        self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        if not self.world.tagged("alpha", "1.0.1"):
            self.assert_one_issue("alpha", "plugin.json")
            self.skipTest("allowed by the promise: not released, but one clear issue")


class Tags(Base):
    def test_the_tag_already_exists_on_a_wrong_commit(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "tag", "v1.1.0", "v1.0.0^{commit}")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("alpha")[0], "1.0.0")
        self.assertEqual(self.commit("alpha", "main"), self.commit("alpha", "v1.0.0"))
        self.assert_one_issue("alpha", "v1.1.0")

    def test_a_human_tags_the_merge_before_the_pipeline_does(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        self.human_merges("alpha", number)
        self.world.git("alpha", "tag", "v1.1.0", "main")
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0")
        self.assertTrue(self.world.contains("alpha", "develop", "v1.1.0") or self.issues("alpha"),
                        "never merged back, and nobody is told\n" + self.world.log)

    def test_lightweight_and_messy_tags(self):
        work = self.world.plugin("alpha")
        at = self.commit("alpha", "v1.0.0")
        self.world.git("alpha", "tag", "-f", "v1.0.0", at)
        for messy in ("vv.0.0.1", "alpha--v9.0.0", "v1", "vbump-0.3.1", "v1.1.0-beta", "9.9.9"):
            self.world.git("alpha", "tag", messy, at)
        self.world.sh("git", "fetch", "-qf", "--tags", cwd=work)
        number = self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)
        self.assertEqual(self.world.open_issues(), [])

    def test_old_releases_of_a_repo_that_never_used_plain_tags(self):
        """1.0.0 went out long ago as alpha--v1.0.0; main has moved on since. No release is open."""
        self.world.plugin("alpha")
        self.world.git("alpha", "tag", "alpha--v1.0.0", "v1.0.0^{commit}")
        self.world.git("alpha", "tag", "-d", "v1.0.0")
        self.world.git("alpha", "branch", "release/1.0.0", "alpha--v1.0.0")
        self.world.open_pr("alpha", "release/1.0.0", "main", state="MERGED")
        self.push_commit("alpha", "main", "unreleased.txt", "x\n")
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.0.0"), "an old release was tagged on today's main\n" + self.world.log)

    def test_a_human_merges_a_release_with_the_wrong_version(self):
        self.world.plugin("alpha", subfolder="plugins/alpha")
        number = self.world.open_release("alpha", "1.1.0", manifest_version="1.0.9")
        self.human_merges("alpha", number)
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("alpha")[0], "1.0.0")
        self.assertTrue(self.issues("alpha"))
        self.assertFalse(self.world.tagged("alpha", "1.1.0"), "v1.1.0 marks a plugin.json that says 1.0.9\n" + self.world.log)


class Several(Base):
    def test_two_releases_of_one_repo(self):
        self.world.plugin("alpha")
        first = self.world.open_release("alpha", "1.1.0")
        second = self.open_next_release()
        for _ in range(3):
            self.world.run_pipeline()
        self.assert_tag_is_right("alpha", "1.2.0", second)
        self.assert_tag_is_right("alpha", "1.1.0", first)

    def test_a_hotfix_opened_before_a_release(self):
        self.world.plugin("alpha")
        fix = self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.open_release("alpha", "1.1.0")
        for _ in range(3):
            self.world.run_pipeline()
        self.assert_tag_is_right("alpha", "1.0.1", fix)

    def two_in_one_repo(self):
        work = self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.write_version(work, "beta", "plugins/beta", "1.0.0")
        self.world.sh("git", "add", "-A", cwd=work)
        self.world.sh("git", "commit", "-q", "--amend", "--no-edit", cwd=work)
        self.world.sh("git", "tag", "-f", "-a", "v1.0.0", "-m", "v1.0.0", cwd=work)
        self.world.sh("git", "push", "-qf", "origin", "HEAD:main", "HEAD:develop", "v1.0.0", cwd=work)
        self.world.entries.clear()
        for name in ("alpha", "beta"):
            self.world.list_in_catalog(name, f"plugins/{name}", "1.0.0", self.commit("alpha", "v1.0.0"))
            self.world.entries[-1]["source"]["url"] = "https://github.com/jagp/alpha.git"

    def open_both(self, beta="1.1.0"):
        work = self.world.folder / "work" / "alpha"
        number = self.world.open_release("alpha", "1.1.0")
        self.world.write_version(work, "beta", "plugins/beta", beta)
        self.world.sh("git", "commit", "-qam", "chore: beta too", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "release/1.1.0", cwd=work)
        return number

    def test_two_catalog_entries_in_one_repo(self):
        self.two_in_one_repo()
        self.open_both()
        self.world.run_pipeline()
        self.assertEqual([self.world.pin(n)[0] for n in ("alpha", "beta")], ["1.1.0", "1.1.0"], self.world.log)
        self.assertEqual(self.world.open_issues(), [])

    def test_two_entries_and_one_has_the_wrong_version(self):
        self.two_in_one_repo()
        self.open_both(beta="1.0.9")
        self.world.run_pipeline()
        self.assert_untouched("alpha", "1.1.0")
        self.assert_one_issue("alpha", "plugins/beta", "1.0.9")

    def test_a_run_for_only_one_of_two_entries_checks_both_versions(self):
        self.two_in_one_repo()
        self.open_both(beta="1.0.9")
        self.world.run_pipeline("--plugin", "alpha")
        self.assert_untouched("alpha", "1.1.0")

    def test_the_issue_of_the_second_entry_closes_too(self):
        self.two_in_one_repo()
        self.open_both()
        self.world.build_catalog()
        self.change(before={"pr merge jagp/interface-layer": [":", *["exit 1"] * 4]})   # beta's catalog PR fails for a whole run
        self.world.run_pipeline()
        self.assertEqual(len(self.issues("beta")), 1, self.world.log)
        self.world.run_pipeline()
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("beta")[0], "1.1.0", self.world.log)
        self.assertEqual(self.issues("beta"), [], "beta is out, its issue stays open for good\n" + self.world.log)


class Unreachable(Base):
    def gone(self, *names):
        for name in names:
            self.world.bare(name).rename(self.world.bare(name + "-gone"))

    def test_one_repo_is_gone_and_another_releases(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        number = self.world.open_release("beta", "1.1.0")
        self.gone("alpha")
        for _ in range(2):
            self.world.run_pipeline(*QUICK)
        self.assert_one_issue("alpha")
        self.assert_tag_is_right("beta", "1.1.0", number)
        self.assertEqual(self.world.pin("beta")[0], "1.1.0", "beta is out but never listed\n" + self.world.log)

    def test_every_repo_is_gone_then_back(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.world.open_release("beta", "1.1.0")
        self.gone("alpha", "beta")
        self.world.run_pipeline(*QUICK)
        for name in ("alpha", "beta"):
            self.assert_one_issue(name, "Could not resolve to a Repository")
            self.world.bare(name + "-gone").rename(self.world.bare(name))
        self.world.run_pipeline()
        self.assert_out("beta", "1.1.0")
        self.assertEqual(self.world.open_issues(), [], self.world.log)

    def test_github_is_down_for_the_first_few_looks(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        self.change(refuse_next={"pr list": ["HTTP 502"] * 3})
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)
        self.assertEqual(self.world.open_issues(), [])

    def test_no_token_is_not_a_silent_stall(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        codes = self.world.run_pipeline(env={"GH_TOKEN": ""})
        self.assertTrue(self.world.open_issues() or codes["pipeline"], "green run, no issue, no release\n" + self.world.log)


class Manifests(Base):
    def broken_release(self, text):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        work = self.world.folder / "work" / "alpha"
        manifest = work / ".claude-plugin" / "plugin.json"
        if text is None:
            manifest.unlink()
        else:
            manifest.write_text(text)
        self.world.sh("git", "commit", "-qam", "chore: oops", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "release/1.1.0", cwd=work)
        self.world.run_pipeline(*QUICK)
        self.assert_untouched("alpha", "1.1.0")

    def test_malformed(self):
        self.broken_release('{"name": "alpha", "version": "1.1.0",}\n')
        self.assert_one_issue("alpha", "plugin.json", "release/1.1.0")

    def test_missing(self):
        self.broken_release(None)
        self.assert_one_issue("alpha", "plugin.json", "release/1.1.0")

    def test_a_broken_release_of_one_plugin_does_not_block_the_catalog(self):
        """alpha was tagged by hand with a plugin.json that is not JSON; beta releases normally."""
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.push_commit("alpha", "main", ".claude-plugin/plugin.json", "{oops\n")
        self.world.git("alpha", "tag", "v1.1.0", "main")
        self.world.open_release("beta", "1.1.0")
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("beta", "1.1.0"))
        self.assertEqual(self.world.pin("beta")[0], "1.1.0", "beta is out but never listed\n" + self.world.log)


class Alerts(Base):
    def two_stuck(self):
        for name in ("alpha", "beta"):
            self.world.plugin(name)
            self.world.open_release(name, "1.1.0", checks=[RED])

    def test_one_alert_fails_the_others_still_go_out(self):
        self.two_stuck()
        self.change(refuse_next={"issue create": ["HTTP 422: Validation Failed"]})
        self.world.run_pipeline()
        self.assertEqual(len(self.issues("beta")), 1, "beta's alert was lost with alpha's\n" + self.world.log)

    def test_an_alert_that_failed_is_raised_by_the_next_run(self):
        self.two_stuck()
        self.change(refuse_next={"issue create": ["HTTP 502"]})
        self.world.run_pipeline()
        self.world.run_pipeline()
        self.assert_one_issue("alpha", "failed")
        self.assert_one_issue("beta", "failed")

    def test_a_missing_release_page_whose_alert_failed(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.change(refuse={"release create": "HTTP 500"}, refuse_next={"issue create": ["HTTP 502"]})
        for _ in range(3):        # releases (and asks for another run), finds no page, tells
            self.world.run_pipeline(*QUICK)
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0")
        self.assertTrue(self.issues("alpha"), "no release page, and nobody is ever told\n" + self.world.log)

    def test_odd_characters(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        odd = "--body `rm -rf` $(touch pwned) \"q\" 'q' %s \\n | <b>é漢🙂</b>\n\n\ttab \u2028 {x} end"
        self.change(refuse={"pr merge": odd})
        self.world.run_pipeline(*QUICK)
        self.world.run_pipeline(*QUICK)
        issue = self.assert_one_issue("alpha", odd)
        self.assertEqual(issue["comments"], [], "the same reason was said twice")

    def test_a_reason_that_changes(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0", checks=[RED])
        self.world.run_pipeline()
        self.world.update_pr("alpha", number, mergeable="CONFLICTING")
        self.world.run_pipeline()
        self.world.run_pipeline()
        self.world.update_pr("alpha", number, mergeable="MERGEABLE")
        self.world.run_pipeline()
        comments = self.assert_one_issue("alpha")["comments"]
        self.assertEqual(["conflict" in comments[0], "failed" in comments[1], len(comments)], [True, True, 2], comments)

    def test_mergeability_never_settles(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", mergeable="UNKNOWN")
        self.world.run_pipeline(*QUICK)
        self.assertNotIn("its checks have not finished", self.assert_one_issue("alpha")["body"], "green checks, wrong reason")

    def test_release_notes_that_are_not_utf8(self):
        self.world.plugin("alpha")
        self.push_commit("alpha", "develop", "RELEASING.md", "## Notify\n- the list\n")
        number = self.world.open_release("alpha", "1.1.0")
        work = self.world.folder / "work" / "alpha"
        (work / "CHANGELOG.md").write_bytes(b"# Changelog\n\n## 1.1.0 \xe2\x80\x94 2026-01-01\n\n- caf\xe9\n")
        self.world.sh("git", "commit", "-qam", "docs: notes", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "release/1.1.0", cwd=work)
        self.world.run_pipeline()
        self.assert_out("alpha", "1.1.0", number)
        self.assertNotIn("codec can't decode", self.world.log)


if __name__ == "__main__":
    unittest.main()
