"""Review round 1 (mw4-refresh-unstick-20261129): one test per reported variant of F2, F3, F4 and F6.
Each fails on the reviewed head 53a324e and passes on the fold. Classes start with Test so pytest nodes name them."""
import datetime as dt
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, os.path.join(HERE, "..", "pc"))
import mw4_alarm as A  # noqa: E402
import mw4_parse as P  # noqa: E402
import mw4_strategy as S  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
NOW = "2026-11-29T18:00:00Z"


def fixture_text(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def mixed_page(early_levels, end_levels):
    """A minimal Infil page: parts of each build with the given levels (None = level left out), no completion chip."""
    def build(heading, levels):
        out = [heading]
        for n, lv in enumerate(levels, 1):
            out += [str(n), f"Slot{n}"] + ([f"Weapon Lvl {lv}"] if lv is not None else []) + [f"Part {heading} {n}"]
        return out + ["Copy build"]
    return ["Builds"] + build("Early game build", early_levels) + build("Endgame build", end_levels)


class TestF2NoGuessedCompletionLevel(unittest.TestCase):
    def test_mixed_known_unknown_early(self):
        e = P.parse_infil(mixed_page([2, None, None], [4, 7]))["early"]
        self.assertIsNone(e["complete_level"])

    def test_mixed_known_unknown_endgame(self):
        g = P.parse_infil(mixed_page([2, 3], [4, None, 9]))["endgame"]
        self.assertIsNone(g["complete_level"])


class TestF3UnreadableIsNotAbsence(unittest.TestCase):
    def test_renamed_early_heading(self):
        renamed = fixture_text("infil-20261129-m4.html").replace("Multiplayer early-game build", "MP starter build")
        self.assertFalse(P.parse_infil(P.html_lines(renamed))["valid"])

    def test_empty_endgame_section(self):
        L = P.html_lines(fixture_text("infil-20261129-oden-no-early.html"))
        h = L.index("Multiplayer endgame build")
        self.assertFalse(P.parse_infil(L[:h + 1] + L[L.index("Copy build", h):])["valid"])


def ago(h):
    return (dt.datetime.fromisoformat(NOW.replace("Z", "+00:00")) + dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")


def replay(live, main):
    """Failed source at hours 0 and 3, source recovered at hour 4, one copy still on OLD data: every message posted."""
    posts = []
    with tempfile.TemporaryDirectory() as d:
        for h, failed in ((0, ["m4:infil"]), (3, ["m4:infil"]), (4, [])):
            status = {"failed": failed, "data_hash": "NEW", "checked_at": ago(h)}
            copies = {"github.io": live, "raw.githubusercontent": main}

            def fetch(url, status=status, copies=copies):
                if "/status/" in url:
                    return status
                return next(v for k, v in copies.items() if k in url)
            A.main(["--state", os.path.join(d, "alarm.json")], now=ago(h), fetch=fetch,
                   run=lambda cmd, text: posts.append(text) or 0)
    return posts


class TestF4SourceRecoveryKeepsTheCopyAlarm(unittest.TestCase):
    OLD = {"checked_at": "2026-11-19T15:34:38Z", "failed": [], "data_hash": "OLD"}
    NEW = {"checked_at": ago(4), "failed": [], "data_hash": "NEW"}

    def test_failed_source_stale_site(self):
        self.assertFalse(any("back to normal" in t for t in replay(self.OLD, self.NEW)))

    def test_failed_source_stale_main(self):
        self.assertFalse(any("back to normal" in t for t in replay(self.NEW, self.OLD)))


def fake_run(failing):
    """subprocess.run stand-in: `failing(argv)` returns an exception to raise or None; everything else succeeds."""
    calls = []

    def run(argv, **kw):
        calls.append(list(argv))
        exc = failing(argv)
        if exc:
            raise exc
        out = "https://github.com/miguels8/mw4-loadouts/pull/97" if "create" in argv else ""
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
    return run, calls


class TestF6ExceptionsStillCleanUp(unittest.TestCase):
    def publish_with(self, failing):
        run, calls = fake_run(failing)
        with mock.patch.object(S.subprocess, "run", run):
            try:
                code = S.publish("/clone", NOW)
            except Exception as e:  # noqa: BLE001 - the point of the test
                self.fail(f"publish raised {type(e).__name__} instead of cleaning up")
        text = "\n".join(" ".join(c) for c in calls)
        self.assertEqual(code, 1)
        self.assertIn("checkout -q main", text.split("push -u")[-1] if "push -u" in text else text)
        return text

    def test_push_timeout(self):
        self.publish_with(lambda a: subprocess.TimeoutExpired(a, 1) if "push" in a else None)

    def test_gh_missing_executable(self):
        self.publish_with(lambda a: FileNotFoundError(2, "no such file") if os.path.basename(a[0]) == "gh" else None)

    def test_gh_timeout(self):
        self.publish_with(lambda a: subprocess.TimeoutExpired(a, 1) if os.path.basename(a[0]) == "gh" else None)


if __name__ == "__main__":
    unittest.main()
