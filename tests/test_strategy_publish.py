"""The strategy timer pushed its notes straight to main. Branch protection refuses that (GH006), the same class that kept
the site stale for ten days, and its next `git pull --ff-only` then fails on the diverged clone. It now publishes through
a bot pull request (branch, push the branch, open, merge, back to main) and never pushes main. Injected command runner:
no git, no gh, no network."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pc"))
import mw4_strategy as S  # noqa: E402

NOW = "2026-11-29T18:00:00Z"


class Recorder:
    def __init__(self, fail_on=None):
        self.calls, self.fail_on = [], fail_on

    def __call__(self, argv):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        if self.fail_on and self.fail_on in joined:
            return 1, "boom"
        if "pr create" in joined:
            return 0, "https://github.com/miguels8/mw4-loadouts/pull/99"
        return 0, ""

    def text(self):
        return "\n".join(" ".join(c) for c in self.calls)


class PublishThroughAPullRequest(unittest.TestCase):
    def test_pushes_a_branch_opens_and_merges_a_pull_request_and_returns_to_main(self):
        sh = Recorder()
        self.assertEqual(S.publish("/clone", NOW, sh), 0)
        t = sh.text()
        self.assertIn("checkout -q -b data/strategy-20261129T180000Z", t)
        self.assertIn("push -u origin data/strategy-20261129T180000Z", t)
        self.assertIn("pr create", t)
        self.assertIn("--base main", t)
        self.assertIn("pr merge --repo miguels8/mw4-loadouts https://github.com/miguels8/mw4-loadouts/pull/99 --squash --delete-branch", t)
        order = [" ".join(c) for c in sh.calls]
        merged = next(i for i, c in enumerate(order) if "pr merge" in c)
        self.assertTrue(any("checkout -q main" in c for c in order[merged:]), "back on main after the merge")
        self.assertTrue(any(" pull --ff-only" in c for c in order[merged:]), "main brought up to date after the merge")

    def test_gh_names_the_repository_because_a_systemd_unit_has_no_checkout_as_its_working_directory(self):
        sh = Recorder()
        S.publish("/clone", NOW, sh)
        gh = [c for c in sh.calls if c[0] == "gh" and c[1:3] in (["pr", "create"], ["pr", "merge"])]
        self.assertEqual(len(gh), 2)
        for c in gh:
            self.assertIn("--repo", c)
            self.assertEqual(c[c.index("--repo") + 1], "miguels8/mw4-loadouts")

    def test_never_pushes_main_and_never_bypasses_protection(self):
        sh = Recorder()
        S.publish("/clone", NOW, sh)
        t = sh.text()
        self.assertNotRegex(t, r"push[^\n]*\bmain\b")
        self.assertNotIn("--admin", t)

    def test_a_failed_push_leaves_the_clone_on_main_and_reports_it(self):
        sh = Recorder(fail_on="push -u")
        self.assertEqual(S.publish("/clone", NOW, sh), 1)
        self.assertIn("checkout -q main", sh.text())
        self.assertNotIn("pr merge", sh.text())

    def test_a_failed_merge_leaves_the_clone_on_main_and_reports_it(self):
        sh = Recorder(fail_on="pr merge")
        self.assertEqual(S.publish("/clone", NOW, sh), 1)
        self.assertIn("checkout -q main", sh.text())

    def test_a_timeout_or_a_missing_program_is_a_failed_step_not_an_exception(self):
        """Review r1 F6: exceptions used to skip the cleanup that puts the clone back on main."""
        import subprocess
        with mock.patch.object(S.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 1)):
            code, out = S._sh(["git", "status"])
        self.assertNotEqual(code, 0)
        self.assertIn("timed out", out)
        code, out = S._sh(["/nonexistent/program-for-test"])
        self.assertNotEqual(code, 0)

    def test_notes_stranded_by_a_failed_commit_are_published_by_the_next_run(self):
        """Review r1 F5: a failed add or commit left strategy.json changed on main and the next run said 'nothing new'."""
        calls = []

        def sh(argv):
            calls.append(list(argv))
            joined = " ".join(argv)
            if "status --porcelain" in joined:
                return 0, " M site/data/strategy.json"
            if "pr create" in joined:
                return 0, "https://github.com/miguels8/mw4-loadouts/pull/98"
            return 0, ""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(S.C, "STATE_DIR", os.path.join(d, "state")):
            os.makedirs(os.path.join(d, "site", "data"))
            code = S.main(["--repo", d], now=NOW, runner=lambda p: (0, "x"), sh=sh)
        text = "\n".join(" ".join(c) for c in calls)
        self.assertEqual(code, 0)
        self.assertIn("pr create", text)
        self.assertNotRegex(text, r"push[^\n]*\bmain\b")

    def test_main_publishes_through_the_pull_request_when_notes_changed(self):
        sh = Recorder()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(S.C, "STATE_DIR", os.path.join(d, "state")):
            os.makedirs(os.path.join(d, "site", "data"))
            import json
            with open(os.path.join(d, "site", "data", "weapons.json"), "w") as f:
                json.dump({"guns": [{"name": "M4", "variants": [{"id": "a", "type": "Versatile", "source_text": "Stay mid range."}]}]}, f)
            code = S.main(["--repo", d], now=NOW, runner=lambda p: (0, "It is quick. Use it up close. Keep moving."), sh=sh)
        self.assertEqual(code, 0)
        self.assertIn("pr create", sh.text())
        self.assertNotRegex(sh.text(), r"push[^\n]*\bmain\b")


if __name__ == "__main__":
    unittest.main()
