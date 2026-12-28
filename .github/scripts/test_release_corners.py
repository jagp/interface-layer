"""More ways to break the release promise, from a second independent checker:
repos without develop, hotfixes beside releases, aftercare, the periodic sweep,
asking for another run, dry runs, steps that crash."""
import shutil
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone

from test_release_failures import QUICK, Base
from testing.world import GREEN, PENDING, RED, SCRIPTS

LONG_AGO = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()


class More(Base):
    def output(self):
        return self.world.folder / "output"

    def run_out(self, *arguments):
        """One run; returns whether it asked for another."""
        self.output().unlink(missing_ok=True)
        self.world.run_pipeline(*arguments, env={"GITHUB_OUTPUT": str(self.output())})
        return self.output().exists() and "again=true" in self.output().read_text()

    def dry(self):
        if not self.world.catalog.exists():
            self.world.build_catalog()
        start = len(self.world.outputs)
        env = {"STUCK_FILE": str(self.world.folder / "dry.jsonl"), "GITHUB_OUTPUT": str(self.output())}
        self.world.script("pipeline.py", "--dry-run", "--gitflow-dir", str(self.world.gitflow), env=env)
        self.world.script("bump_pins.py", "--dry-run", env=env)
        return "\n".join(self.world.outputs[start:])

    def refs(self):
        state = self.world.state()
        return ([self.world.git(n, "for-each-ref") for n in ("alpha", "interface-layer")],
                [(p["number"], p["state"]) for p in state["prs"].get("jagp/alpha", [])], state["issues"], state["releases"])

    def fix_reached_develop(self, version):
        return f"feature-{version}.txt" in self.world.git("alpha", "ls-tree", "--name-only", "develop").split()


class NoDevelop(More):
    def test_01_hotfix(self):
        self.world.plugin("alpha", develop=False)
        n = self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        self.assert_out("alpha", "1.0.1", n)
        self.assertEqual(self.world.open_issues(), [])

    def test_02_hotfix_and_open_release_together(self):
        self.world.plugin("alpha", develop=False)
        r = self.world.open_release("alpha", "1.1.0")
        h = self.world.open_release("alpha", "1.0.1", kind="hotfix")
        runs = 1
        while self.run_out() and runs < 6:
            runs += 1
        self.assertLess(runs, 6, "loops")
        self.assert_out("alpha", "1.1.0", r)
        self.assert_tag_is_right("alpha", "1.0.1", h)
        self.assertTrue(self.world.contains("alpha", "v1.1.0", "v1.0.1^2"))
        self.assertEqual(self.world.open_issues(), [], self.world.log)


class HotfixAndRelease(More):
    def test_03_both_green(self):
        self.world.plugin("alpha")
        r = self.world.open_release("alpha", "1.1.0")
        h = self.world.open_release("alpha", "1.0.1", kind="hotfix")
        runs = 1
        while self.run_out() and runs < 6:
            runs += 1
        self.assertLess(runs, 6, "loops")
        self.assert_tag_is_right("alpha", "1.0.1", h)
        self.assert_out("alpha", "1.1.0", r)
        self.assertTrue(self.fix_reached_develop("1.0.1"), self.world.log)
        self.assertEqual(self.world.open_issues(), [], self.world.log)

    def test_04_release_checks_finish_before_the_hotfix_checks(self):
        """'one at a time, lowest first': 1.0.1 still has checks running when 1.1.0 is green."""
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.open_release("alpha", "1.0.1", kind="hotfix", checks=[PENDING] * 6 + [GREEN])
        for _ in range(4):
            self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.0.1"), "the hotfix was overtaken and can never go out\n" + self.world.log)

    def test_05_hotfix_with_a_stale_release_branch_whose_pr_was_squashed_long_ago(self):
        self.world.plugin("alpha")
        self.push_commit("alpha", "release/0.9.0", "old.txt", "x\n", start="origin/main")
        self.world.open_release("alpha", "1.0.1", kind="hotfix")
        self.world.run_pipeline()
        self.world.run_pipeline()
        self.assertTrue(self.fix_reached_develop("1.0.1") or self.issues("alpha"),
                        "the fix went into dead release/0.9.0, never develop; nobody is told\n" + self.world.log)

    def test_06_human_merges_a_hotfix_the_pipeline_refused(self):
        """1.1.0 is out; hotfix 1.0.5 is refused as too old; the owner merges it anyway."""
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.push_commit("alpha", "hotfix/1.0.5", "fix.txt", "x\n", start="origin/main")
        n = self.world.open_pr("alpha", "hotfix/1.0.5", "main")
        self.world.run_pipeline()
        self.assert_one_issue("alpha", "not newer")
        self.human_merges("alpha", n)
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.0.5") or self.issues("alpha"),
                        "in main, untagged, unlisted, not in develop - and the issue was closed\n" + self.world.log)


class Aftercare(More):
    def not_merged_back(self, **pr):
        self.world.plugin("alpha")
        n = self.world.open_release("alpha", "1.1.0")
        self.human_merges("alpha", n)
        self.world.git("alpha", "tag", "v1.1.0", "main")
        return n

    def test_07_the_merge_back_alert_is_not_closed_by_time_passing(self):
        n = self.not_merged_back()
        self.world.run_pipeline()
        self.assert_one_issue("alpha", "never merged back")
        self.world.update_pr("alpha", n, mergedAt=LONG_AGO)
        self.world.run_pipeline()
        self.assertFalse(self.world.contains("alpha", "develop", "v1.1.0"))
        self.assertEqual(len(self.issues("alpha")), 1, "closed with 'Nothing is in the way any more', still not merged back\n" + self.world.log)

    def test_08_hand_squashed_tagged_and_merged_back(self):
        """Hand-made: squash merge, tag, main merged into develop. All is well: no alarm."""
        self.world.plugin("alpha")
        n = self.world.open_release("alpha", "1.1.0")
        tree = self.world.git("alpha", "rev-parse", "release/1.1.0^{tree}")
        who = ("-c", "user.name=x", "-c", "user.email=x@x")
        squashed = self.world.git("alpha", *who, "commit-tree", tree, "-p", "main", "-m", "squashed")
        for branch in ("main", "develop"):
            self.world.git("alpha", "update-ref", f"refs/heads/{branch}", squashed)
        self.world.git("alpha", "tag", "v1.1.0", squashed)
        self.world.update_pr("alpha", n, state="MERGED", mergeCommit={"oid": squashed}, mergedAt=datetime.now(timezone.utc).isoformat())
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0")
        self.assertEqual(self.world.open_issues(), [], "false alarm\n" + self.world.log)

    def test_09_missing_page_of_the_previous_release(self):
        """1.1.0 has no page (issue open); 1.2.0 then goes out fine."""
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.change(refuse={"release create": "HTTP 500"})
        self.world.run_pipeline(*QUICK)
        self.assert_one_issue("alpha", "no GitHub Release page")
        self.change(refuse={})
        self.world.open_release("alpha", "1.2.0")
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.2.0"), self.world.log)
        self.world.run_pipeline()
        self.assertTrue("v1.1.0" in self.world.state()["releases"]["jagp/alpha"] or self.issues("alpha"),
                        "1.1.0 still has no page; its issue was closed\n" + self.world.log)

    def test_10_a_hiccup_reading_the_page_makes_no_second_page(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        self.change(refuse_next={"release view": ["HTTP 502"]})
        self.world.run_pipeline()
        self.assertEqual(self.world.state()["releases"]["jagp/alpha"], ["v1.1.0"],
                         "it tried to create the page again (real gh: 'already exists' -> false alarm)")

    def test_11_repeated_release_name(self):
        """release/1.1.0 is out; someone opens a second release/1.1.0 PR."""
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline()
        tag = self.commit("alpha", "v1.1.0")
        self.push_commit("alpha", "release/1.1.0", "again.txt", "x\n", start="origin/develop")
        self.world.open_pr("alpha", "release/1.1.0", "main")
        self.world.run_pipeline()
        self.assertEqual(self.commit("alpha", "v1.1.0"), tag)
        self.assert_one_issue("alpha", "already released")


class Sweep(More):
    def test_12_red_turns_green_while_another_waits(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        n = self.world.open_release("alpha", "1.1.0", checks=[RED])
        self.world.open_release("beta", "1.1.0", checks=[PENDING])
        self.world.build_catalog()
        run = threading.Thread(target=self.world.run_pipeline)
        run.start()
        time.sleep(1.5)
        self.world.update_pr("alpha", n, checks=[GREEN])
        run.join()
        self.assert_out("alpha", "1.1.0", n)
        self.assertEqual(self.issues("alpha"), [])

    def test_13_a_pr_opened_late_in_a_run_gets_time_for_its_checks_to_start(self):
        """--overdue is over when beta opens; its CI needs a moment to appear, and alpha goes out meanwhile."""
        self.world.plugin("alpha")
        self.world.plugin("beta")
        a = self.world.open_release("alpha", "1.1.0", checks=[PENDING])
        self.world.build_catalog()
        result = []
        run = threading.Thread(target=lambda: result.append(self.run_out("--overdue", "7")))
        run.start()
        time.sleep(7)
        self.world.open_release("beta", "1.1.0", checks=[[]])
        time.sleep(1.2)                                   # one sweep has seen it
        self.world.update_pr("alpha", a, checks=[GREEN])
        run.join()
        self.assertTrue(self.world.tagged("alpha", "1.1.0"), self.world.log)
        self.assertEqual(self.issues("beta"), [], "false 'no checks ran' for a PR about a second old\n" + self.world.log)
        self.assertEqual(result, [True], "beta was dropped from the next run")

    def test_14_release_pr_behind_thirty_newer_prs(self):
        """gh pr list shows 30 by default, newest first."""
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.git("alpha", "branch", "feature/x", "develop")
        for _ in range(30):
            self.world.open_pr("alpha", "feature/x", "develop")
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.1.0") or self.issues("alpha"),
                        "never seen: silent stall\n" + self.world.log)


class Again(More):
    def test_15_waiting_plugin_is_carried_and_the_chain_ends(self):
        for name in ("alpha", "beta", "gamma"):
            self.world.plugin(name)
        self.world.open_release("alpha", "1.1.0")
        b = self.world.open_release("beta", "1.1.0", checks=[PENDING])
        self.world.open_release("gamma", "1.1.0", checks=[RED])
        self.assertTrue(self.run_out())
        self.assertEqual(self.issues("beta"), [])
        self.assertEqual(len(self.issues("gamma")), 1)
        self.world.update_pr("beta", b, checks=[PENDING, GREEN])
        self.assertFalse(self.run_out(), "asks again with nothing waiting")
        self.assertFalse(self.run_out())
        self.assert_out("beta", "1.1.0", b)

    def test_16_never_green_ends_in_one_issue_not_a_loop(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.world.open_release("alpha", "1.1.0")
        self.world.open_release("beta", "1.1.0", checks=[PENDING])
        self.assertTrue(self.run_out())
        self.assertFalse(self.run_out(*QUICK))
        self.assert_one_issue("beta", "gave up waiting")

    def test_17_unknown_plugin_name_is_not_a_silent_success(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        codes = self.world.run_pipeline("--plugin", "alhpa")
        self.assertTrue(codes["pipeline"] or self.world.open_issues() or "alhpa" in self.world.log.replace("--plugin alhpa", ""),
                        "green and says nothing\n" + self.world.log)


class DryRuns(More):
    def test_18_changes_nothing_with_a_landed_release(self):
        self.world.plugin("alpha")
        n = self.world.open_release("alpha", "1.1.0")
        self.human_merges("alpha", n)
        self.world.build_catalog()
        before = self.refs()
        said = self.dry()
        self.assertEqual(self.refs(), before)
        self.assertIn("would finish", said)
        self.assertFalse(self.output().exists())

    def test_19_does_not_promise_a_finish_that_conflicts(self):
        self.world.plugin("alpha")
        n = self.world.open_release("alpha", "1.1.0")
        self.push_commit("alpha", "develop", "feature-1.1.0.txt", "something else\n")
        self.human_merges("alpha", n)
        said = self.dry()
        self.world.run_pipeline()
        self.assertFalse(self.world.tagged("alpha", "1.1.0"))
        self.assertNotIn("would finish", said, "real run: stuck on a merge conflict")

    def test_20_reports_what_aftercare_would(self):
        self.world.plugin("alpha")
        n = self.world.open_release("alpha", "1.1.0")
        self.human_merges("alpha", n)
        self.world.git("alpha", "tag", "v1.1.0", "main")
        said = self.dry()
        self.world.run_pipeline()
        self.assert_one_issue("alpha", "never merged back")
        self.assertNotIn("nothing to move", said, "real run: makes the page and opens an issue")


class StepCrash(More):
    def test_21_the_pipeline_step_crashes_before_any_repo(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.change(refuse={"auth setup-git": "failed to set up git credential helper"})
        codes = self.world.run_pipeline()
        self.assertNotEqual(codes["pipeline"], 0)
        self.assertTrue(self.world.open_issues(), "no release, no issue\n" + self.world.log)

    def test_22_a_crash_does_not_close_the_pipeline_issue(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.run_pipeline(env={"GH_TOKEN": ""})
        self.assertEqual(len(self.issues("every plugin")), 1)
        self.change(refuse={"auth setup-git": "boom"})
        self.world.run_pipeline()
        self.assertEqual(len(self.issues("every plugin")), 1, "closed while no release can go out\n" + self.world.log)

    def modified(self, *changes):
        scripts = self.world.folder / "scripts"
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        for file, old, new in changes:
            text = (scripts / file).read_text()
            assert old in text
            (scripts / file).write_text(text.replace(old, new))
        self.world.build_catalog(scripts)

    def test_23_a_hanging_catalog_merge_of_one_plugin(self):
        """gh hangs while merging alpha's pin: beta must still be pinned, and alpha's issue raised."""
        for name in ("alpha", "beta"):
            self.world.plugin(name)
            n = self.world.open_release(name, "1.1.0")
            self.human_merges(name, n)
        self.modified(("catalog.py", "TIMEOUT = 300", "TIMEOUT = 5"))
        self.change(before={"pr merge jagp/interface-layer": ["sleep 8"]})
        self.world.run_pipeline()                                  # finishes alpha and beta or asks again
        self.world.run_pipeline()
        first = [self.world.pin(n)[0] for n in ("alpha", "beta")]
        self.assertIn("1.1.0", first, self.world.log)
        self.assertNotIn("Traceback", self.world.log)

    def test_24_a_manifest_that_is_a_list_does_not_block_the_catalog(self):
        self.world.plugin("alpha")
        self.world.plugin("beta")
        self.push_commit("alpha", "main", ".claude-plugin/plugin.json", "[]\n")
        self.world.git("alpha", "tag", "v1.1.0", "main")
        self.world.open_release("beta", "1.1.0")
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("beta")[0], "1.1.0", "beta is out but never listed\n" + self.world.log)


class CatalogPins(More):
    def test_25_no_downgrade_when_the_pin_is_not_a_plain_tag(self):
        """Pinned by commit / another tag style at 1.0.0; an old v0.9.0 tag exists."""
        self.world.plugin("alpha")
        self.world.git("alpha", "tag", "v0.9.0", "v1.0.0^{commit}")
        self.world.git("alpha", "tag", "alpha--v2.0.0", "v1.0.0^{commit}")
        self.push_commit("alpha", "old", ".claude-plugin/plugin.json", '{"name":"alpha","version":"0.9.0"}\n', start="origin/main")
        self.world.git("alpha", "tag", "-f", "v0.9.0", "old")
        self.world.git("alpha", "update-ref", "refs/heads/main", "old")
        self.world.git("alpha", "tag", "-d", "v1.0.0")
        self.world.entries[0]["source"]["ref"] = "alpha--v2.0.0"
        self.world.entries[0]["version"] = "2.0.0"
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("alpha")[0], "2.0.0", "the catalog was downgraded\n" + self.world.log)

    def test_26_reruns_of_a_cancelled_check(self):
        """gh's statusCheckRollup keeps the cancelled first run beside its green rerun."""
        self.world.plugin("alpha")
        run = {"__typename": "CheckRun", "status": "COMPLETED", "name": "test", "workflowName": "ci"}
        old = dict(run, conclusion="CANCELLED", startedAt="2026-01-01T00:00:00Z")
        new = dict(run, conclusion="SUCCESS", startedAt="2026-01-01T00:05:00Z")
        self.world.open_release("alpha", "1.1.0", checks=[[old, new]])
        self.world.run_pipeline()
        self.assertTrue(self.world.tagged("alpha", "1.1.0"), "green on GitHub, 'its checks failed' here\n" + self.world.log)


class ClosedTooEarly(More):
    def test_27_an_unreadable_manifest_does_not_hold_up_a_failed_pin(self):
        """alpha's pin failed (issue open); next run beta, listed first, can't be read."""
        self.world.plugin("beta")
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.world.build_catalog()
        self.change(refuse={"pr merge jagp/interface-layer": "x"}, before={"pr merge jagp/interface-layer": ["exit 1"] * 4})
        self.world.run_pipeline()
        self.assertEqual(len(self.issues("alpha")), 1, self.world.log)
        self.push_commit("beta", "main", ".claude-plugin/plugin.json", "[]\n")
        self.world.git("beta", "tag", "v1.1.0", "main")
        self.world.run_pipeline()
        self.assertEqual(self.world.pin("alpha")[0], "1.1.0", self.world.log)
        self.assertEqual(self.issues("alpha"), [])
        self.assert_one_issue("beta", "could not read")

    def test_28_page_of_1_1_0_still_missing_when_1_2_0_is_out(self):
        self.world.plugin("alpha")
        self.world.open_release("alpha", "1.1.0")
        self.change(refuse={"release create": "HTTP 500"})
        self.world.run_pipeline(*QUICK)
        self.world.open_release("alpha", "1.2.0")
        self.world.run_pipeline(*QUICK)
        self.assertTrue(self.world.tagged("alpha", "1.2.0"), self.world.log)
        self.change(refuse={})
        self.world.run_pipeline()
        self.assertTrue("v1.1.0" in self.world.state()["releases"]["jagp/alpha"] or self.issues("alpha"),
                        "no page for 1.1.0, issue closed\n" + self.world.log)


if __name__ == "__main__":
    unittest.main()
