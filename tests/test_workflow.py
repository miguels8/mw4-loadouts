"""The refresh-and-deploy workflow must never gate the Pages deploy on a push to main.

2026-11-19 -> 11-29 the "Commit changed data" step ran `git push origin HEAD:main`; branch protection refused it
(GH006: changes must be made through a pull request), the step failed, and upload-pages-artifact / deploy-pages after it
never ran: the live site stayed on 11-19 data while the heartbeat said the refresh worked. The same class bit on 11-17.
The fix: deploy the freshly built site from the workflow artifact, then land the data on main through a bot pull request
(branch protection stays on). stdlib only: the workflow is read as text (CI installs no YAML library)."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.path.join(HERE, "..", ".github", "workflows", "pages.yml")


def read():
    with open(PAGES, encoding="utf-8") as f:
        return f.read()


def steps(text):
    """The deploy job's steps in order: [{name, id, uses, if, continue_on_error, run}]. Indent-based, no YAML library."""
    body = text.split("  deploy:", 1)[1].split("    steps:", 1)[1]
    out = []
    for block in re.split(r"(?m)^      - ", body)[1:]:
        s = {"name": None, "id": None, "uses": None, "if": None, "continue_on_error": False, "run": ""}
        first, *rest = block.split("\n")
        lines = ["- " + first] + [ln[6:] if ln.startswith("      ") else ln for ln in rest]   # same indent as the first line
        run, in_run = [], False
        for ln in lines:
            m = re.match(r"^(?:- |  )(name|id|uses|if|continue-on-error): ?(.*)$", ln)
            if m and not in_run:
                k, v = m.group(1).replace("-", "_"), m.group(2).split("   #")[0].strip()   # a trailing YAML comment is not the value
                s[k] = (v == "true") if k == "continue_on_error" else v
            elif re.match(r"^  run: ?[|>]?\s*$", ln) or re.match(r"^  run: \S", ln):
                in_run = True
                rest = ln.split("run:", 1)[1].strip()
                if rest and rest not in ("|", ">"):
                    run.append(rest)
            elif in_run:
                run.append(ln)
        s["run"] = "\n".join(run)
        out.append(s)
    return out


def index(ss, pred):
    return next((i for i, s in enumerate(ss) if pred(s)), None)


class DeployDoesNotDependOnPushingToMain(unittest.TestCase):
    def setUp(self):
        self.text = read()
        self.ss = steps(self.text)

    def test_parser_sees_the_steps(self):
        self.assertGreaterEqual(len(self.ss), 6)
        self.assertIsNotNone(index(self.ss, lambda s: (s["uses"] or "").startswith("actions/deploy-pages")))

    def test_no_step_pushes_to_main(self):
        for s in self.ss:
            self.assertNotRegex(s["run"], r"git push[^\n]*\bmain\b", f"step {s['name']!r} pushes to main")

    def test_every_step_that_writes_to_the_repo_comes_after_the_deploy_or_cannot_block_it(self):
        dep = index(self.ss, lambda s: (s["uses"] or "").startswith("actions/deploy-pages"))
        for i, s in enumerate(self.ss):
            if re.search(r"git push|gh pr (create|merge)|heartbeat\.py", s["run"]):
                self.assertTrue(i > dep or s["continue_on_error"],
                                f"step {s['name']!r} runs before the deploy and can stop it")

    def test_data_lands_on_main_through_a_bot_pull_request(self):
        i = index(self.ss, lambda s: "gh pr create" in s["run"])
        self.assertIsNotNone(i, "no step opens a pull request for the data commit")
        run = self.ss[i]["run"]
        self.assertIn("gh pr merge", run)
        self.assertIn("--base main", run)
        self.assertNotIn("--admin", run)              # never bypass branch protection
        self.assertRegex(self.text, r"(?m)^\s+pull-requests: write")
        self.assertNotRegex(self.text, r"(?i)branches/[^\s]*/protection")

    def test_data_pull_request_step_runs_after_the_deploy(self):
        dep = index(self.ss, lambda s: (s["uses"] or "").startswith("actions/deploy-pages"))
        pr = index(self.ss, lambda s: "gh pr create" in s["run"])
        self.assertIsNotNone(pr)
        self.assertGreater(pr, dep)

    def test_data_pull_request_runs_even_when_an_earlier_source_failed_but_never_on_unchecked_data(self):
        s = self.ss[index(self.ss, lambda s: "gh pr create" in s["run"])]
        self.assertIn("always()", s["if"])
        self.assertIn("changed == 'true'", s["if"])
        self.assertIn("datacheck", s["if"])           # the refreshed data passed its tests

    def test_data_pull_request_only_from_main(self):
        """A manual run of another branch must never open a "data" pull request that carries that branch's code."""
        s = self.ss[index(self.ss, lambda s: "gh pr create" in s["run"])]
        self.assertIn("github.ref == 'refs/heads/main'", s["if"])

    def test_refreshed_data_is_tested_before_anything_publishes_it(self):
        chk = index(self.ss, lambda s: s["id"] == "datacheck")
        self.assertIsNotNone(chk, "no step tests the refreshed data")
        self.assertIn("node --test", self.ss[chk]["run"])
        up = index(self.ss, lambda s: (s["uses"] or "").startswith("actions/upload-pages-artifact"))
        self.assertLess(chk, up)

    def test_the_run_still_fails_loudly_when_the_data_pull_request_fails(self):
        s = self.ss[index(self.ss, lambda s: "Fail loudly" in (s["name"] or ""))]
        self.assertIn("datapr", s["if"])
        self.assertIn("always()", s["if"])

    def test_heartbeat_step_is_kept(self):
        self.assertIsNotNone(index(self.ss, lambda s: "heartbeat.py" in s["run"]))

    def test_a_failed_heartbeat_cannot_stop_the_deploy_but_still_fails_the_run(self):
        """Review r1 F1: the heartbeat pushes to the status branch before the deploy; its failure used to skip the deploy."""
        i = index(self.ss, lambda s: "heartbeat.py" in s["run"])
        self.assertTrue(self.ss[i]["continue_on_error"])
        self.assertEqual(self.ss[i]["id"], "heartbeat")
        s = self.ss[index(self.ss, lambda s: "Fail loudly" in (s["name"] or ""))]
        self.assertIn("steps.heartbeat.outcome == 'failure'", s["if"])


if __name__ == "__main__":
    unittest.main()
