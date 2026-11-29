#!/usr/bin/env python3
"""Strategy notes (Q8): for each variant that has the source site's own text and no note yet, ask the cheap OpenCode Go
pool for a 3-sentence summary of THAT text (never Claude, never invented), write site/data/strategy.json and land it on
main through a bot pull request (branch protection refuses a direct push; the merge deploys the site). Runs every 3 h from
a user timer; does nothing when no variant is new.

  mw4_strategy.py [--repo DIR] [--dry-run] [--no-push]

Every call goes through /home/santo/.hermes/scripts/ask_opencode_go.py, which records it in the Go usage ledger
(~/.hermes/state/usage-gate/go-usage.jsonl); this script also appends {at, variant_id, status} to
~/.local/state/mw4-loadouts/strategy-calls.jsonl so the ledger lines can be matched to variants.
Max 20 calls per run. A failed or malformed reply counts an attempt; after 2 attempts the fixed template stays."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mw4_common as C  # noqa: E402

ASK = "/home/santo/.hermes/scripts/ask_opencode_go.py"
MAX_CALLS = 20
MAX_ATTEMPTS = 2
GH_REPO = "miguels8/mw4-loadouts"


def pending(weapons, strat):
    """[(gun, variant)] with source text and no usable note yet, still within the attempt cap."""
    out = []
    for g in weapons.get("guns", []):
        for v in g.get("variants") or []:
            if not v.get("source_text"):
                continue
            e = strat.get(v["id"])
            if e is None or (not e.get("text") and e.get("attempts", 0) < MAX_ATTEMPTS):
                out.append((g, v))
    return out


def prompt_for(gun, v):
    return (f"Summarize, in 3 short plain sentences for a casual player, how to use this {gun['name']} {v['type']} build, "
            f"using ONLY this text:\n\n{v['source_text']}")


def valid(reply):
    """3 short plain sentences (2 to 5 accepted), not empty, not a wall of text."""
    t = (reply or "").strip()
    if not 30 <= len(t) <= 600:
        return False
    return 2 <= len(re.split(r"(?<=[.!?])\s+", t)) <= 5


def run(weapons, strat, runner, now, model, max_calls=MAX_CALLS, log=None):
    """Pure core. runner(prompt) -> (exit code, reply). Returns {"strategy", "changed", "calls"}."""
    new = {k: dict(v) for k, v in strat.items()}
    calls = 0
    for gun, v in pending(weapons, strat):
        if calls >= max_calls:
            break
        calls += 1
        code, reply = runner(prompt_for(gun, v))
        ok = code == 0 and valid(reply)
        prev = new.get(v["id"], {}).get("attempts", 0)
        new[v["id"]] = {"text": reply.strip() if ok else None, "model": model if ok else None, "at": now, "attempts": prev + 1}
        if log:
            log({"at": now, "variant_id": v["id"], "status": "ok" if ok else f"failed (exit {code})"})
    return {"strategy": new, "changed": new != strat, "calls": calls}


HERMES_PYTHON = "/home/santo/.hermes/venv/bin/python3"
HERMES_SRC = "/home/santo/dev/.worktrees/hermes-agent/update-20260917"   # the source tree report.py and email-watch also use


def ask_command(environ):
    """(argv, env) for the helper. It resolves the Go key through hermes_cli, which the system python cannot import
    (found live 2026-11-17: 20 calls failed at once), so it runs under the Hermes venv python with its source tree."""
    env = dict(environ)
    env["PYTHONPATH"] = HERMES_SRC + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return [HERMES_PYTHON, ASK], env


def _runner(prompt):
    cmd, env = ask_command(os.environ)
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=240, check=False, env=env)
    return p.returncode, p.stdout.strip()


def _sh(argv):
    """(exit code, stdout or stderr) of one command. gh lives in ~/.local/bin, which a systemd user unit's PATH may lack.
    A timeout or a missing program is a failed step (124 / 127), never an exception: the cleanup after it must still run."""
    argv = list(argv)
    if argv[0] == "gh":
        argv[0] = shutil.which("gh", path=os.environ.get("PATH", "") + ":" + os.path.expanduser("~/.local/bin")) or "gh"
    try:
        p = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=120)
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]} timed out after 120 s"
    except OSError as e:
        return 127, f"{argv[0]} could not run: {e}"
    return p.returncode, (p.stdout if p.returncode == 0 else p.stderr or p.stdout).strip()


def publish(repo, now, sh=_sh):
    """Land the strategy notes on main through a pull request: branch, commit, push the BRANCH, open the pull request, merge
    it, come back to main. Never pushes main (branch protection, GH006). Returns 0, or 1 with the clone back on main."""
    branch = "data/strategy-" + re.sub(r"[-:]", "", now)
    steps = [(["git", "-C", repo, "checkout", "-q", "-b", branch], "branch"),
             (["git", "-C", repo, "add", "site/data/strategy.json"], "add"),
             (["git", "-C", repo, "commit", "-q", "-m", "data: strategy notes"], "commit"),
             (["git", "-C", repo, "push", "-u", "origin", branch], "push branch")]
    for argv, what in steps:
        code, out = sh(argv)
        if code != 0:
            print(f"{what} failed: {out}", file=sys.stderr)
            sh(["git", "-C", repo, "checkout", "-q", "main"])
            return 1
    # --repo: the unit's working directory is not a checkout, so gh cannot find the repository by itself
    code, url = sh(["gh", "pr", "create", "--repo", GH_REPO, "--base", "main", "--head", branch,
                    "--title", f"data: strategy notes {now}",
                    "--body", "Automatic strategy notes from the MiguelPC timer: a cheap summary of each new variant's own site text."])
    if code == 0:
        code, out = sh(["gh", "pr", "merge", "--repo", GH_REPO, url.splitlines()[-1], "--squash", "--delete-branch"])
        url = out if code != 0 else url
    if code != 0:
        print(f"pull request failed: {url}", file=sys.stderr)
        sh(["git", "-C", repo, "checkout", "-q", "main"])
        return 1
    sh(["git", "-C", repo, "checkout", "-q", "main"])
    sh(["git", "-C", repo, "pull", "--ff-only", "--quiet"])
    sh(["git", "-C", repo, "branch", "-D", branch])
    return 0


def main(argv=None, now=None, runner=None, sh=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=C.REPO)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    a = ap.parse_args(argv)
    now = now or C.utc_now()
    run_sh = sh or _sh
    if not a.dry_run and runner is None:
        run_sh(["git", "-C", a.repo, "checkout", "-q", "main"])   # a failed earlier run must not leave the clone on a data branch
        code, out = run_sh(["git", "-C", a.repo, "pull", "--ff-only", "--quiet"])
        if code != 0:
            print("git pull failed: " + out, file=sys.stderr)
            return 1
    if not a.dry_run and not a.no_push and (runner is None or sh is not None):
        # notes a failed add or commit left changed on main are published first, whatever pending() says
        code, out = run_sh(["git", "-C", a.repo, "status", "--porcelain", "--", "site/data/strategy.json"])
        if code == 0 and out.strip():
            print("publishing notes left over from a failed run")
            return publish(a.repo, now, run_sh)
    weapons = C.read_json(os.path.join(a.repo, "site", "data", "weapons.json"), {"guns": []})
    path = os.path.join(a.repo, "site", "data", "strategy.json")
    strat = C.read_json(path, {})
    todo = pending(weapons, strat)
    if not todo:
        print("nothing new")
        return 0
    if a.dry_run:
        print(f"dry run: {len(todo)} variant(s) would be summarized: " + ", ".join(v["id"] for _, v in todo[:20]))
        return 0
    calls_log = os.path.join(C.STATE_DIR, "strategy-calls.jsonl")
    os.makedirs(C.STATE_DIR, exist_ok=True)

    def log(row):
        with open(calls_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    model = os.environ.get("OPENCODE_GO_MODEL") or "opencode-go pool (ask_opencode_go.py default)"
    res = run(weapons, strat, runner or _runner, now, model, log=log)
    print(f"{res['calls']} call(s), changed={res['changed']}")
    if not res["changed"]:
        return 0
    C.write_json(path, res["strategy"])
    if a.no_push or (runner is not None and sh is None):
        return 0
    return publish(a.repo, now, run_sh)


if __name__ == "__main__":
    sys.exit(main())
