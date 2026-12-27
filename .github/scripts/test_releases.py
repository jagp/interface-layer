"""Whole releases, end to end: real git and the real gitflow scripts, on a
throwaway GitHub (testing/world.py). Needs a cc-gitflow-regulator checkout in
GITFLOW_DIR; skipped without one. CI checks out the version the catalog pins.
"""
import os
import tempfile
import threading
import time
import unittest

from testing.world import GREEN, PENDING, RED, World

GITFLOW = os.environ.get("GITFLOW_DIR")


@unittest.skipUnless(GITFLOW, "GITFLOW_DIR is not set")
class Releases(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.world = World(folder.name, GITFLOW)

    def assert_released(self, name, version):
        world = self.world
        self.assertTrue(world.tagged(name, version), world.log)
        commit = world.git(name, "rev-parse", f"v{version}^{{commit}}")
        self.assertTrue(world.contains(name, "main", commit), world.log)
        if world.git(name, "branch", "--list", "develop"):
            self.assertTrue(world.contains(name, "develop", commit), world.log)
        self.assertIn(f"v{version}", world.state()["releases"].get(f"jagp/{name}", []), world.log)
        self.assertEqual(world.pin(name), (version, f"v{version}", commit), world.log)
        self.assertEqual(world.open_issues(), [], world.log)

    def assert_alert(self, name, *words):
        issues = [issue for issue in self.world.open_issues() if name in issue["title"]]
        self.assertEqual(len(issues), 1, self.world.log)
        for word in words:
            self.assertIn(word, issues[0]["body"])

    def test_a_whole_repo_plugin(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.assertEqual(self.world.run_pipeline(), {"pipeline": 0, "bump": 0, "alerts": 0}, self.world.log)
        self.assert_released("alpha", "1.1.0")

    def test_a_subfolder_plugin(self):
        self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_a_repo_without_develop(self):
        self.world.plugin("alpha", develop=False)
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_a_hotfix(self):
        self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.0.1")

    def test_it_waits_for_checks_that_are_still_running(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=[[], PENDING, PENDING, GREEN])
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_a_release_branch_deleted_on_merge(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", deleteBranchOnMerge=True)
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_an_older_release_branch_left_on_origin(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "branch", "release/1.0.0", "v1.0.0^{commit}")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_two_plugins_at_once(self):
        self.world.plugin("alpha")
        self.world.plugin("beta", subfolder="plugins/beta")
        self.world.open_release("alpha", "1.1.0")
        self.world.open_release("beta", "2.0.0")
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")
        self.assert_released("beta", "2.0.0")

    # --- stuck: never merged or tagged, and an issue says why -------------------------------
    def assert_not_merged(self, name, version):
        self.assertFalse(self.world.tagged(name, version), self.world.log)
        self.assertEqual(self.world.pin(name)[0], "1.0.0")
        self.assertEqual(self.world.git(name, "rev-parse", "main"), self.world.git(name, "rev-parse", "v1.0.0^{commit}"))

    def test_failed_checks_raise_an_alert(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=[RED])
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "1.1.0")
        self.assert_alert("alpha", "release/1.1.0", "failed")

    def test_no_checks_at_all_raises_an_alert(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", checks=[[]])
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "1.1.0")
        self.assert_alert("alpha", "no checks")

    def test_a_conflict_raises_an_alert(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", mergeable="CONFLICTING")
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "1.1.0")
        self.assert_alert("alpha", "conflict")

    def test_a_wrong_version_in_the_subfolder_is_never_merged(self):
        self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.open_release("alpha", "1.1.0", manifest_version="1.0.9")
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "1.1.0")
        self.assert_alert("alpha", "1.0.9", "1.1.0")

    def test_a_draft_is_not_a_go_ahead(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", isDraft=True)
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "1.1.0")
        self.assertEqual(self.world.open_issues(), [])

    def test_one_issue_per_stuck_release_closed_once_it_is_out(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0", checks=[RED])
        self.world.run_pipeline()
        self.world.run_pipeline()
        self.assertEqual(len(self.world.state()["issues"]), 1)
        self.assertEqual(self.world.open_issues()[0]["comments"], [])       # same reason: not said twice
        self.world.update_pr("alpha", number, checks=[GREEN])
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_one_stuck_plugin_does_not_hold_up_another(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.world.open_release("alpha", "1.1.0", checks=[RED])
        self.world.open_release("beta", "1.1.0")
        self.world.run_pipeline()
        self.assert_alert("alpha", "failed")
        self.assertEqual(self.world.pin("beta")[0], "1.1.0", self.world.log)

    def test_a_squashed_release_is_never_tagged(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "1.1.0")
        tree = self.world.git("alpha", "rev-parse", "release/1.1.0^{tree}")
        squashed = self.world.git("alpha", "-c", "user.name=x", "-c", "user.email=x@x", "commit-tree", tree, "-p", "main", "-m", "squashed")
        self.world.git("alpha", "update-ref", "refs/heads/main", squashed)
        self.world.update_pr("alpha", number, state="MERGED", mergeCommit={"oid": squashed})
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.1.0"))
        self.assert_alert("alpha", "squashed")

    def test_a_fork_named_like_a_release_is_never_finished(self):
        self.world.plugin("alpha")
        number = self.world.open_release("alpha", "9.9.9", isCrossRepository=True)
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "9.9.9")
        self.world.update_pr("alpha", number, state="MERGED")
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "9.9.9")

    def test_an_old_version_is_never_released_again(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "0.9.0")
        self.world.run_pipeline()
        self.assert_not_merged("alpha", "0.9.0")
        self.assert_alert("alpha", "not newer than v1.0.0")

    def test_features_are_left_alone(self):
        self.world.plugin("alpha")
        self.world.git("alpha", "branch", "feature/x", "develop")
        self.world.open_pr("alpha", "feature/x", "develop")
        self.world.run_pipeline()
        self.assertEqual(self.world.state()["prs"]["jagp/alpha"][0]["state"], "OPEN")
        self.assertNotIn("feature/x", self.world.log)

    def test_a_hotfix_goes_into_the_open_release_too(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0", isDraft=True)
        self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.0.1"), self.world.log)
        self.assertTrue(self.world.contains("alpha", "release/1.1.0", "v1.0.1"), self.world.log)

    def test_a_missing_release_page_raises_an_alert_and_is_made_up_for(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.save({**self.world.state(), "refuse": {"release create": "HTTP 500"}})
        self.world.run_pipeline("--patience", "1")
        self.world.run_pipeline("--patience", "1")
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0")
        self.assert_alert("alpha", "no GitHub Release page")
        self.world.save({**self.world.state(), "refuse": {}})
        self.world.run_pipeline()
        self.assert_released("alpha", "1.1.0")

    def test_github_refusing_the_merge_ends_in_an_alert(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.save({**self.world.state(), "refuse": {"pr merge": "Resource not accessible by personal access token"}})
        self.world.run_pipeline("--patience", "1")
        self.assert_not_merged("alpha", "1.1.0")
        self.assert_alert("alpha", "not accessible by personal access token")

    def test_a_finished_release_does_not_wait_for_a_slower_one(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.world.open_release("alpha", "1.1.0")
        self.world.open_release("beta", "1.1.0", checks=[PENDING])
        output = self.world.folder / "output"
        self.world.run_pipeline(env={"GITHUB_OUTPUT": str(output)})
        self.assert_released("alpha", "1.1.0")                              # and no alert for beta yet
        self.assertEqual(output.read_text(), "again=true\n")

    def test_a_release_that_opens_while_another_one_waits(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.world.open_release("alpha", "1.1.0", checks=[PENDING])
        self.world.build_catalog()
        run = threading.Thread(target=self.world.run_pipeline)
        run.start()
        time.sleep(1)
        self.world.open_release("beta", "1.1.0")
        run.join()
        self.assert_released("beta", "1.1.0")

    def test_a_dry_run_changes_nothing(self):
        self.world.plugin("alpha", subfolder="plugins/alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.build_catalog()
        before = self.world.git("alpha", "for-each-ref")
        self.world.script("pipeline.py", "--dry-run", "--gitflow-dir", str(self.world.gitflow))
        self.assertEqual(self.world.git("alpha", "for-each-ref"), before)
        self.assertIn("would merge", self.world.log)


if __name__ == "__main__":
    unittest.main()
