"""Tests for the parts of pipeline.py that decide. Whole releases: test_releases.py."""
import unittest
from unittest import mock

import catalog
import pipeline


def pr(head, base, cross=False, number=1):
    return {"number": number, "headRefName": head, "baseRefName": base, "isCrossRepository": cross}


class IsMovePr(unittest.TestCase):
    def test_release_and_hotfix_into_main(self):
        self.assertTrue(pipeline.is_move_pr(pr("release/1.1.0", "main")))
        self.assertTrue(pipeline.is_move_pr(pr("hotfix/1.0.1", "main")))

    def test_back_merges(self):
        self.assertTrue(pipeline.is_move_pr(pr("main", "develop")))
        self.assertTrue(pipeline.is_move_pr(pr("main", "release/1.1.0")))

    def test_not_a_move(self):
        self.assertFalse(pipeline.is_move_pr(pr("feature/x", "develop")))   # features are decisions
        self.assertFalse(pipeline.is_move_pr(pr("release/1.1", "main")))     # not X.Y.Z
        self.assertFalse(pipeline.is_move_pr(pr("release/1.1.0", "main", cross=True)))  # a fork


def check_run(status="COMPLETED", conclusion="SUCCESS"):
    return {"__typename": "CheckRun", "status": status, "conclusion": conclusion}


def status_context(state="SUCCESS"):
    return {"__typename": "StatusContext", "state": state}


class ChecksState(unittest.TestCase):
    def test_no_checks_is_not_a_pass(self):
        self.assertEqual(pipeline.checks_state([]), "none")

    def test_one_success(self):
        self.assertEqual(pipeline.checks_state([check_run()]), "passed")

    def test_pending_is_not_a_pass(self):
        self.assertEqual(pipeline.checks_state([check_run(), check_run(status="IN_PROGRESS", conclusion="")]), "pending")
        self.assertEqual(pipeline.checks_state([check_run(), status_context("PENDING")]), "pending")

    def test_a_failing_status_fails_it(self):
        self.assertEqual(pipeline.checks_state([check_run(), status_context("FAILURE")]), "failed")

    def test_a_cancelled_run_fails_it(self):
        self.assertEqual(pipeline.checks_state([check_run(), check_run(conclusion="CANCELLED")]), "failed")

    def test_skipped_beside_a_success_passes(self):
        self.assertEqual(pipeline.checks_state([check_run(conclusion="SKIPPED"), check_run()]), "passed")

    def test_only_skipped_is_not_a_pass(self):
        self.assertEqual(pipeline.checks_state([check_run(conclusion="SKIPPED")]), "none")   # nothing actually ran


class PluginRepos(unittest.TestCase):
    ENTRIES = [{"name": "local", "source": "./plugins/local"},
               {"name": "a", "source": {"source": "git-subdir", "url": "https://github.com/jagp/two.git", "path": "plugins/a"}},
               {"name": "b", "source": {"source": "git-subdir", "url": "https://github.com/jagp/two.git", "path": "plugins/b"}},
               {"name": "c", "source": {"source": "url", "url": "https://github.com/jagp/c.git"}}]

    def repos(self, only=""):
        lines = []
        with mock.patch.object(catalog, "report", lines.append):
            return [(r.name, r.plugins, r.subfolders) for r in pipeline.plugin_repos(self.ENTRIES, only)], lines

    def test_each_repo_once_and_paths_skipped(self):
        repos, lines = self.repos()
        self.assertEqual(repos, [("jagp/two", ["a", "b"], ["plugins/a", "plugins/b"]), ("jagp/c", ["c"], [""])])
        self.assertTrue(lines[0].startswith("local: skipped"))

    def test_one_plugin_brings_its_whole_repo(self):
        self.assertEqual(self.repos("b")[0], [("jagp/two", ["a", "b"], ["plugins/a", "plugins/b"])])
        self.assertEqual(self.repos("c")[0], [("jagp/c", ["c"], [""])])


class Main(unittest.TestCase):
    def test_no_token_is_stuck_not_silent(self):
        stuck = []
        with mock.patch.object(catalog, "stuck", lambda *a: stuck.append(a)), mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(pipeline.main([]), 0)
        self.assertEqual(stuck[0][0], "every plugin")
        self.assertIn("PIPELINE_TOKEN", stuck[0][1])


if __name__ == "__main__":
    unittest.main()
