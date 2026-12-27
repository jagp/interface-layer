"""What the real GitHub does and the first simulation did not: short hiccups,
a key without write access, answers that lag behind a push. See test_releases.py.
"""
import json
import os
import shutil
import threading
import time
import unittest
from unittest import mock

import catalog
import pipeline
import test_releases
from testing.world import PENDING

GITFLOW = os.environ.get("GITFLOW_DIR")


@unittest.skipUnless(GITFLOW, "GITFLOW_DIR is not set")
class LiveGitHub(unittest.TestCase):
    setUp = test_releases.Releases.setUp
    assert_released = test_releases.Releases.assert_released
    assert_alert = test_releases.Releases.assert_alert

    def refuse_next(self, command, *messages):
        with self.world.changing() as state:
            state.setdefault("refuse_next", {})[command] = list(messages)

    def calls(self, *start):
        lines = (self.world.github / "calls.log").read_text().splitlines()
        return [call for call in map(json.loads, lines) if call[:len(start)] == list(start)]

    def test_the_catalog_merge_is_tried_again(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.build_catalog()
        with self.world.changing() as state:      # the plugin's own merge is the first call, the catalog's the second
            state["before"] = {"pr merge jagp/interface-layer": [
                "echo 'GraphQL: Base branch was modified. Review and try the merge again.' >&2; exit 1"]}
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")
        self.assertEqual(len([c for c in self.calls("pr", "create") if "feat: pin alpha to 1.1.0" in c]), 1)

    def test_reading_a_released_tag_is_tried_again(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline("--dry-run")
        self.world.script("pipeline.py", "--gitflow-dir", str(self.world.gitflow), "--poll", "0.05", "--patience", "20",
                          env={"STUCK_FILE": str(self.world.folder / "stuck.jsonl")})
        self.refuse_next("api repos/jagp/alpha/compare", "HTTP 502: Bad Gateway", "HTTP 502: Bad Gateway")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_a_key_without_write_access_is_said_at_once(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        with self.world.changing() as state:
            state["refuse"] = {"pr merge": "GraphQL: Resource not accessible by personal access token (mergePullRequest)"}
        self.world.run_pipeline()
        self.assert_alert("alpha", "PIPELINE_TOKEN", "not accessible")
        self.assertEqual(len(self.calls("pr", "merge")), 1, self.world.log)

    def test_an_issue_that_could_not_be_assigned_is_assigned_later(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=([],))
        with self.world.changing() as state:
            state["assign_fails"] = 1
        env = {"GITHUB_REPOSITORY_OWNER": "jagp"}
        self.world.run_pipeline(env=env)
        self.assertEqual(self.world.open_issues()[0].get("assignees", []), [])
        self.world.run_pipeline(env=env)
        self.assertEqual(self.world.open_issues()[0]["assignees"], [{"login": "jagp"}])
        self.assertEqual(len(self.world.open_issues()), 1)

    def test_a_strangers_pull_request_does_not_block_the_listing(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.build_catalog()
        self.world.git("interface-layer", "branch", "stranger", "main")
        self.world.open_pr("interface-layer", "stranger", "main")
        self.world.update_pr("interface-layer", 1, headRefName="feature/bump-alpha-1.1.0", isCrossRepository=True)
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")
        self.assertEqual(self.world.state()["prs"]["jagp/interface-layer"][0]["state"], "OPEN")

    def test_a_link_in_a_plugin_repo_is_a_plain_file_where_the_key_is(self):
        work = self.world.plugin("alpha")
        (self.world.folder / "outside").write_text("untouched")
        (work / "link").symlink_to(self.world.folder / "outside")
        self.world.sh("git", "add", "-A", cwd=work)
        self.world.sh("git", "commit", "-q", "-m", "feat: a link", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "HEAD:develop", cwd=work)
        self.world.open_release("alpha", "1.1.0")
        seen = self.world.folder / "seen"
        spy = self.world.folder / "gitflow"
        shutil.copytree(self.world.gitflow, spy)
        script = spy / "scripts" / "finish-release.sh"
        script.write_text(script.read_text().replace("set -u\n", f"set -u\n[ -L link ] && echo link >> {seen}; [ -f link ] && echo file >> {seen}\n", 1))
        self.world.gitflow = spy
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")
        self.assertEqual(set(seen.read_text().split()), {"file"})

    def test_text_from_a_plugin_cannot_print_a_workflow_command(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", manifest_version="9\n::stop-commands::x")
        self.world.run_pipeline()
        self.assertNotRegex(self.world.log, r"(?m)^::stop-commands")
        self.assert_alert("alpha", "plugin.json says")

    def test_one_slow_plugin_does_not_hold_up_a_release_that_opens_later(self):
        for name in ("alpha", "beta", "gamma"):
            self.world.plugin(name)
        self.world.open_release("beta", "1.1.0", checks=(PENDING,))
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.1.0"), self.world.log)
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0")
        self.assertFalse(self.world.tagged("beta", "1.1.0"))

    def commit_on(self, name, branch, *command):
        """Someone changes <branch> on GitHub by hand."""
        work = self.world.folder / "work" / name
        self.world.sh("git", "fetch", "-q", "origin", cwd=work)
        self.world.sh("git", "checkout", "-q", "-B", "by-hand", f"origin/{branch}", cwd=work)
        self.world.sh(*command, cwd=work)
        self.world.sh("git", "push", "-q", "--force", "origin", f"by-hand:{branch}", cwd=work)

    def merge_by_hand(self, name, version):
        self.world.sh("gh", "pr", "merge", f"release/{version}", "--repo", f"jagp/{name}", "--merge")

    def take_back(self, *undo):
        """alpha 1.1.0 is merged by hand and then taken back, before the pipeline sees it."""
        self.world.plugin("alpha")
        self.commit_on("alpha", "develop", "bash", "-c", "echo work > work.txt; git add work.txt; git commit -qm 'feat: work'")
        self.world.open_release("alpha", "1.1.0")
        self.merge_by_hand("alpha", "1.1.0")
        self.commit_on("alpha", "main", *undo)
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.1.0"), self.world.log)

    REVERT = ("git", "revert", "--no-edit", "-m", "1", "HEAD")
    RESET = ("git", "reset", "-q", "--hard", "HEAD^1")

    def test_a_merge_taken_off_main_is_never_tagged_and_the_next_release_goes_out(self):
        self.take_back(*self.RESET)
        self.assert_alert("alpha", "taken off main", "higher version")
        self.world.open_release("alpha", "1.2.0")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.2.0")

    def test_a_revert_that_is_reverted_goes_out(self):
        self.take_back(*self.REVERT)
        self.assert_alert("alpha", "reverted on main", "revert that revert")
        self.commit_on("alpha", "main", "git", "revert", "--no-edit", "HEAD")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_a_release_that_would_lose_reverted_files_is_not_merged(self):
        self.take_back(*self.REVERT)
        n = self.world.open_release("alpha", "1.2.0")
        self.world.run_pipeline()
        self.assertEqual(self.world.state()["prs"]["jagp/alpha"][n - 1]["state"], "OPEN")
        said = json.dumps(self.world.open_issues())
        self.assertIn("work.txt", said)
        self.commit_on("alpha", "main", "git", "revert", "--no-edit", "HEAD")
        self.world.run_pipeline()                    # 1.1.0 goes out after all; 1.2.0 now conflicts on the version
        self.assertTrue(self.world.tagged("alpha", "1.1.0"), self.world.log)
        self.assertIn("work.txt", self.world.git("alpha", "ls-tree", "--name-only", "v1.1.0"))
        self.assertFalse(self.world.tagged("alpha", "1.2.0"))

    def test_a_hotfix_after_a_release_was_taken_off_main_never_misses_develop(self):
        self.take_back(*self.RESET)
        self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.0.1"))
        self.assertIn("instead of into develop", json.dumps(self.world.open_issues()))
        self.world.git("alpha", "update-ref", "-d", "refs/heads/release/1.1.0")
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.0.1"), self.world.log)
        self.assertTrue(self.world.contains("alpha", "develop", "v1.0.1"))
        # 1.1.0 is still not out: its issue stays the same one.
        self.assertEqual([issue["number"] for issue in self.world.state()["issues"] if issue["state"] == "OPEN"], [1], self.world.log)

    def leftover_catalog_pr(self, by=None):
        """A catalog PR that a run opened and never merged."""
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.build_catalog()
        with self.world.changing() as state:
            state["before"] = {"pr merge jagp/interface-layer": ["echo no >&2; exit 1"] * 4}
        self.world.run_pipeline()
        branch = "feature/bump-alpha-1.1.0"
        if by:
            work = self.world.catalog
            self.world.sh("git", "checkout", "-q", branch, cwd=work)
            (work / "note.txt").write_text("mine")
            self.world.sh("git", "add", "-A", cwd=work)
            self.world.sh("git", "-c", f"user.email={by}", "commit", "-q", "-m", "a note", cwd=work)
            self.world.sh("git", "push", "-q", "origin", branch, cwd=work)
        return self.world.git("interface-layer", "rev-parse", branch)

    def test_a_leftover_catalog_pr_is_carried_on(self):
        tip = self.leftover_catalog_pr()
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")
        self.assertTrue(self.world.contains("interface-layer", "main", tip), "the branch was rewritten")

    def test_someone_elses_commit_on_a_catalog_pr_is_kept(self):
        tip = self.leftover_catalog_pr(by="owner@example.invalid")
        self.world.run_pipeline()
        self.assertEqual(self.world.git("interface-layer", "rev-parse", "feature/bump-alpha-1.1.0"), tip)
        self.assertEqual(self.world.pin("alpha")[0], "1.0.0")
        self.assertIn("not the pipeline's", self.world.open_issues()[0]["comments"][-1], self.world.log)

    def test_a_broken_catalog_file_gets_an_issue(self):
        self.world.plugin("alpha")
        self.world.build_catalog()
        self.world.run_pipeline()
        (self.world.catalog / ".claude-plugin" / "marketplace.json").write_text("{")
        self.world.sh("git", "commit", "-qam", "oops", cwd=self.world.catalog)
        self.world.sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.world.catalog)
        self.world.run_pipeline()
        self.assert_alert("every plugin", "catalog could not be updated")

    def test_a_script_that_was_cut_off_gets_an_issue_beside_the_others(self):
        self.world.plugin("alpha")
        self.world.build_catalog()
        found = self.world.folder / "stuck.jsonl"
        env = {"STUCK_FILE": str(found)}
        found.write_text(json.dumps({"plugin": "alpha", "stuck": "its checks failed"}) + "\n" + json.dumps({"done": "bump_pins.py"}) + "\n")
        self.world.script("alerts.py", env=env)
        self.assert_alert("alpha", "checks failed")
        self.assert_alert("every plugin", "pipeline.py was cut off")
        self.world.run_pipeline()
        self.assertEqual(self.world.open_issues(), [])

    def test_a_cancelled_check_whose_rerun_is_still_running_is_waited_for(self):
        def check(status, conclusion, started):
            return {"__typename": "CheckRun", "name": "test", "workflowName": "ci", "status": status,
                    "conclusion": conclusion, "startedAt": started}
        cancelled = check("COMPLETED", "CANCELLED", "2026-01-01T00:00:00Z")
        queued = check("QUEUED", "", "0001-01-01T00:00:00Z")
        green = check("COMPLETED", "SUCCESS", "2026-01-01T00:01:00Z")
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=([cancelled, queued], [cancelled, queued], [cancelled, green]))
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_two_plugins_in_one_repo_with_a_run_for_one(self):
        work = self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.write_version(work, "beta", "plugins/beta", "1.0.0")
        self.world.sh("git", "add", "-A", cwd=work)
        self.world.sh("git", "commit", "-q", "-m", "feat: beta", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "HEAD:develop", cwd=work)
        first = self.world.entries[0]
        self.world.entries.append({"name": "beta", "version": "1.0.0", "source": dict(first["source"], path="plugins/beta")})
        self.world.open_release("alpha", "1.1.0")
        self.world.write_version(work, "beta", "plugins/beta", "1.1.0")
        self.world.sh("git", "commit", "-qam", "feat: beta 1.1.0", cwd=work)
        self.world.sh("git", "push", "-q", "origin", "release/1.1.0", cwd=work)
        self.world.run_pipeline("--plugin", "alpha")
        self.assertEqual([self.world.pin(name)[0] for name in ("alpha", "beta")], ["1.1.0", "1.1.0"], self.world.log)
        self.assertEqual(self.world.open_issues(), [])

    def test_the_same_reason_is_said_once(self):
        self.world.plugin("alpha")
        self.world.build_catalog()
        found = self.world.folder / "stuck.jsonl"
        def alert(request):
            found.write_text("\n".join(map(json.dumps, (
                {"plugin": "alpha", "stuck": f"HTTP 500: Something went wrong. Request ID: {request} at 2026-12-0{request[0]}T10:00:00Z"},
                {"done": "pipeline.py"}, {"done": "bump_pins.py"}))) + "\n")
            self.world.script("alerts.py", env={"STUCK_FILE": str(found)})
        alert("1A2B:3C4D:55AA")
        alert("9F8E:7D6C:11BB")
        with self.world.changing() as state:
            state["issues"][0]["comments"].append("I will look at this tomorrow")
        alert("4F8E:7D6C:11BB")
        self.assertEqual(self.world.open_issues()[0]["comments"], ["I will look at this tomorrow"], self.world.log)

    def test_a_refused_tag_push_is_tried_again(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        hook = self.world.bare("alpha") / "hooks" / "update"
        hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) [ -e refused ] || { touch refused; echo "500" >&2; exit 1; } ;; esac\n')
        hook.chmod(0o755)
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_a_protected_develop_is_said_at_once_with_githubs_reason(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        hook = self.world.bare("alpha") / "hooks" / "update"
        hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/develop) echo "GH006: Protected branch update failed" >&2; exit 1 ;; esac\n')
        hook.chmod(0o755)
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.1.0"))
        self.assert_alert("alpha", "develop could not be pushed", "GH006")

    def test_a_release_branch_with_the_wrong_name_is_said(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "branch", "release/v1.1.0", "develop")
        self.world.open_pr("alpha", "release/v1.1.0", "main")
        self.world.run_pipeline()
        self.assert_alert("alpha", "must be named")

    def test_one_repo_that_does_not_answer_holds_up_no_other(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.world.open_release("alpha", "1.1.0", checks=(PENDING, PENDING, test_releases.GREEN))
        self.world.build_catalog()
        git = self.world.folder / "bin" / "git"
        git.parent.mkdir()
        git.write_text('#!/bin/bash\ncase "$*" in *jagp/beta*) sleep 600 ;; esac\n'
                       'PATH="${PATH#*:}" exec git "$@"\n')
        git.chmod(0o755)
        for script in ("pipeline.py", "catalog.py"):                                 # as if time went faster
            file = self.world.catalog / ".github" / "scripts" / script
            file.write_text(file.read_text().replace("GRACE = 30 ", "GRACE = 1 ").replace("LOOKUP = 30 ", "LOOKUP = 2 "))
        started = time.monotonic()
        self.world.run_pipeline(env={"PATH": f"{git.parent}:{self.world.env['PATH']}"})
        self.assertLess(time.monotonic() - started, 25, self.world.log)
        self.assertTrue(self.world.tagged("alpha", "1.1.0"), self.world.log)
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0", self.world.log)

    def test_a_run_for_one_plugin_leaves_the_general_issue_open(self):
        self.world.plugin("alpha")
        self.world.build_catalog()
        found = self.world.folder / "stuck.jsonl"
        found.write_text(json.dumps({"done": "bump_pins.py"}) + "\n")
        self.world.script("alerts.py", env={"STUCK_FILE": str(found)})
        self.world.run_pipeline("--plugin", "alpha")
        self.assert_alert("every plugin", "cut off")
        self.world.run_pipeline()
        self.assertEqual(self.world.open_issues(), [])

    def test_a_required_check_that_starts_late_is_waited_for(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.refuse_next("pr merge", "X Pull request jagp/alpha#1 is not mergeable: the base branch policy prohibits the merge.")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_rules_that_are_never_met_get_an_issue(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        with self.world.changing() as state:
            state["refuse"] = {"pr merge": "the base branch policy prohibits the merge."}
        self.world.run_pipeline()
        self.assert_alert("alpha", "branch rules of main")

    def test_a_hotfix_into_a_protected_release_names_the_branch(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "2.0.0", checks=(PENDING,))
        self.world.open_release("alpha", "1.0.1", kind="hotfix")
        hook = self.world.bare("alpha") / "hooks" / "update"
        hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/release/*) echo "GH006: Protected branch update failed" >&2; exit 1 ;; esac\n')
        hook.chmod(0o755)
        self.world.run_pipeline("--patience", "8")
        self.assert_alert("alpha", "release/2.0.0 could not be pushed", "GH006")

    def test_a_draft_with_another_name_is_left_alone(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "branch", "release/next", "develop")
        self.world.open_pr("alpha", "release/next", "main", isDraft=True)
        self.world.run_pipeline()
        self.assertEqual(self.world.open_issues(), [])


class Watch(unittest.TestCase):
    """pipeline.watch() alone, with looks that take as long as the test says."""
    def watch(self, looks, patience=3):
        repos = [pipeline.Repo(f"jagp/{name}", [name]) for name in looks]
        def look_at(repo, *_):
            seconds, visit = looks[repo.plugin].pop(0) if len(looks[repo.plugin]) > 1 else looks[repo.plugin][0]
            end = time.monotonic() + seconds
            while time.monotonic() < end and not stopped.is_set():
                time.sleep(0.01)
            return visit
        stopped = threading.Event()
        args = pipeline.arguments(["--poll", "0.05", "--sweep", "0.3", "--patience", str(patience), "--overdue", "9"])
        with mock.patch.object(pipeline, "look_at", look_at), mock.patch.object(pipeline, "GRACE", 0.5), \
             mock.patch.object(catalog, "stop_commands", stopped.set), mock.patch.object(catalog, "report"):
            return pipeline.watch(repos, args)

    def test_an_idle_repo_that_is_cut_off_is_carried_on(self):
        waits, out = pipeline.Visit(waiting=["x"]), pipeline.Visit(finished=True)
        visits, looking, _ = self.watch({"alpha": [(0, pipeline.Visit()), (9, pipeline.Visit())], "beta": [(0.6, waits), (0, out)]})
        self.assertEqual([repo.plugin for repo in looking], ["alpha"])
        self.assertTrue(visits["jagp/alpha"].waiting)

    def test_something_new_in_the_last_look_is_waited_for(self):
        waits, red, out = pipeline.Visit(waiting=["x"]), pipeline.Visit(stuck=["red"]), pipeline.Visit(finished=True)
        visits, looking, _ = self.watch({"alpha": [(0, pipeline.Visit()), (0.3, waits), (0, out)], "beta": [(0.4, waits), (0, red)]})
        self.assertTrue(visits["jagp/alpha"].finished)
        self.assertEqual(looking, [])


if __name__ == "__main__":
    unittest.main()
