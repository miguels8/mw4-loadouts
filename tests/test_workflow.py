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


def job_block(text, name):
    """Text of one top-level job block under `jobs:`."""
    jobs = text.split("\njobs:\n", 1)[1]
    m = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", jobs)
    return m.group(1) if m else ""


def parse_steps(body):
    """Steps of one job in order: [{name, id, uses, if, continue_on_error, run}]. Indent-based, no YAML library."""
    if "    steps:" not in body:
        return []
    sec = body.split("    steps:", 1)[1]
    out = []
    for block in re.split(r"(?m)^      - ", sec)[1:]:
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


def steps(text):
    """Build and deploy job steps in execution order."""
    return parse_steps(job_block(text, "build")) + parse_steps(job_block(text, "deploy"))


def index(ss, pred):
    return next((i for i, s in enumerate(ss) if pred(s)), None)


class DeployDoesNotDependOnPushingToMain(unittest.TestCase):
    def setUp(self):
        self.text = read()
        self.build = parse_steps(job_block(self.text, "build"))
        self.deploy = parse_steps(job_block(self.text, "deploy"))
        self.ss = self.build + self.deploy

    def test_parser_sees_the_steps(self):
        self.assertGreaterEqual(len(self.ss), 6)
        self.assertIsNotNone(index(self.ss, lambda s: (s["uses"] or "").startswith("actions/deploy-pages")))

    def test_upload_and_deploy_run_in_separate_jobs(self):
        """Uploading and deploying in one job races artifact visibility (actions/deploy-pages#451)."""
        self.assertIsNotNone(index(self.build, lambda s: (s["uses"] or "").startswith("actions/upload-pages-artifact")))
        self.assertIsNone(index(self.deploy, lambda s: (s["uses"] or "").startswith("actions/upload-pages-artifact")))
        self.assertIsNotNone(index(self.deploy, lambda s: (s["uses"] or "").startswith("actions/deploy-pages")))
        self.assertIsNone(index(self.build, lambda s: (s["uses"] or "").startswith("actions/deploy-pages")))
        self.assertRegex(job_block(self.text, "deploy"), r"(?m)^    needs: build\s*$")

    def test_pages_actions_use_current_major_versions(self):
        uses = {s["uses"] for s in self.ss if s["uses"]}
        self.assertIn("actions/configure-pages@v6", uses)
        self.assertIn("actions/upload-pages-artifact@v5", uses)
        self.assertIn("actions/deploy-pages@v5", uses)
        self.assertIn("actions/download-artifact@v8", uses)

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
        dep = index(self.deploy, lambda s: (s["uses"] or "").startswith("actions/deploy-pages"))
        pr = index(self.deploy, lambda s: "gh pr create" in s["run"])
        self.assertIsNotNone(dep)
        self.assertIsNotNone(pr)
        self.assertGreater(pr, dep)
        self.assertEqual(self.deploy[dep]["id"], "deployment")

    def test_data_pull_request_requires_successful_deploy(self):
        """A failed Pages deploy must leave main unchanged so the next scheduled run sees DATA_CHANGED=1 and retries."""
        for sid in ("checkout_datapr", "download_datapr", "datapr"):
            i = index(self.deploy, lambda s, sid=sid: s["id"] == sid)
            self.assertIsNotNone(i, f"missing deploy step {sid}")
            self.assertIn("steps.deployment.outcome == 'success'", self.deploy[i]["if"])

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
        chk = index(self.build, lambda s: s["id"] == "datacheck")
        self.assertIsNotNone(chk, "no step tests the refreshed data")
        self.assertIn("node --test", self.build[chk]["run"])
        up = index(self.build, lambda s: (s["uses"] or "").startswith("actions/upload-pages-artifact"))
        self.assertLess(chk, up)

    def test_the_run_still_fails_loudly_when_the_data_pull_request_fails(self):
        s = self.deploy[index(self.deploy, lambda s: "Fail loudly" in (s["name"] or ""))]
        self.assertIn("datapr", s["if"])
        self.assertIn("always()", s["if"])

    def test_no_deploy_runs_still_fail_loudly_on_refresh_or_heartbeat_failure(self):
        s = self.build[index(self.build, lambda s: "Fail loudly" in (s["name"] or ""))]
        self.assertIn("always()", s["if"])
        self.assertIn("steps.refresh.outcome == 'failure'", s["if"])
        self.assertIn("steps.heartbeat.outcome == 'failure'", s["if"])

    def test_heartbeat_step_is_kept(self):
        self.assertIsNotNone(index(self.build, lambda s: "heartbeat.py" in s["run"]))

    def test_a_failed_heartbeat_cannot_stop_the_deploy_but_still_fails_the_run(self):
        """Review r1 F1: the heartbeat pushes to the status branch before the deploy; its failure used to skip the deploy."""
        i = index(self.build, lambda s: "heartbeat.py" in s["run"])
        self.assertTrue(self.build[i]["continue_on_error"])
        self.assertEqual(self.build[i]["id"], "heartbeat")
        s = self.deploy[index(self.deploy, lambda s: "Fail loudly" in (s["name"] or ""))]
        self.assertIn("heartbeat_outcome == 'failure'", s["if"])


if __name__ == "__main__":
    unittest.main()
