"""The 7 h stale alarm (PR #11) read only the heartbeat on the status branch, which says "the refresher ran". From
2026-11-19 to 11-27 the refresh worked but nothing deployed (the data push to main was refused), so the heartbeat looked
fresh while the live site showed 11-19 data, and the alarm never fired. The alarm now also compares the heartbeat's
data_hash with the live site's status.json and with main's: a copy that stays different for DRIFT_HOURS means the deploy
or the data pull request did not happen. Pure functions with injected fetch/run: no network, no Discord."""
import datetime as dt
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pc"))
import mw4_alarm as A  # noqa: E402

NOW = "2026-11-29T18:00:00Z"


def ago(h):
    t = dt.datetime.fromisoformat(NOW.replace("Z", "+00:00")) - dt.timedelta(hours=h)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


HEARTBEAT = {"checked_at": ago(1), "failed": [], "data_hash": "NEW"}
STUCK_SITE = {"checked_at": "2026-11-19T15:34:38Z", "failed": [], "data_hash": "OLD"}   # what the live site served for 10 days
MAIN_OK = {"checked_at": ago(1), "failed": [], "data_hash": "NEW"}


class AssessSites(unittest.TestCase):
    def test_same_data_everywhere_is_fine_and_clears_any_drift_timer(self):
        bad, why, drift = A.assess_sites(HEARTBEAT, {"live site": dict(HEARTBEAT), "main": dict(HEARTBEAT)}, NOW,
                                         {"live site": ago(5)})
        self.assertEqual((bad, why, drift), (False, None, {}))

    def test_a_fresh_difference_starts_a_timer_but_is_not_yet_an_alarm(self):
        bad, why, drift = A.assess_sites(HEARTBEAT, {"live site": STUCK_SITE, "main": MAIN_OK}, NOW, {})
        self.assertEqual((bad, why), (False, None))
        self.assertEqual(drift, {"live site": NOW})

    def test_a_difference_older_than_two_hours_is_an_alarm_naming_the_stale_copy(self):
        bad, why, drift = A.assess_sites(HEARTBEAT, {"live site": STUCK_SITE, "main": MAIN_OK}, NOW,
                                         {"live site": ago(3)})
        self.assertTrue(bad)
        self.assertIn("live site", why)
        self.assertIn("2026-11-19T15:34:38Z", why)       # says how old the shown data is
        self.assertEqual(drift, {"live site": ago(3)})   # the timer keeps its start

    def test_main_that_never_gets_the_data_pull_request_is_an_alarm_too(self):
        stale_main = {"checked_at": "2026-11-19T15:34:38Z", "failed": [], "data_hash": "OLD"}
        bad, why, _ = A.assess_sites(HEARTBEAT, {"live site": dict(HEARTBEAT), "main": stale_main}, NOW, {"main": ago(2.5)})
        self.assertTrue(bad)
        self.assertIn("main", why)

    def test_an_unreadable_copy_counts_as_a_difference_not_as_fine(self):
        bad, _, drift = A.assess_sites(HEARTBEAT, {"live site": None, "main": dict(HEARTBEAT)}, NOW, {})
        self.assertFalse(bad)
        self.assertEqual(drift, {"live site": NOW})
        bad, why, _ = A.assess_sites(HEARTBEAT, {"live site": None, "main": dict(HEARTBEAT)}, NOW, {"live site": ago(4)})
        self.assertTrue(bad)
        self.assertIn("could not be read", why)

    def test_a_heartbeat_without_a_hash_skips_the_comparison(self):
        hb = {"checked_at": ago(1), "failed": []}
        self.assertEqual(A.assess_sites(hb, {"live site": STUCK_SITE, "main": None}, NOW, {"main": ago(9)}),
                         (False, None, {}))


class ReplayOfTheTenDayIncident(unittest.TestCase):
    """Red control: the exact state the system was in (fresh heartbeat, live site stuck on 11-19) must reach #alerts."""

    def test_stuck_site_posts_to_alerts_once_after_two_hours_then_clears(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []

            def at(h):
                return dt.datetime.fromisoformat(NOW.replace("Z", "+00:00")) + dt.timedelta(hours=h)

            def iso(t):
                return t.strftime("%Y-%m-%dT%H:%M:%SZ")
            # the heartbeat's hash is whatever the fake status carries; make live differ
            hb = {"failed": [], "data_hash": "NEW"}

            def fetch_for(t, live):
                status = dict(hb, checked_at=iso(t))
                return lambda url: status if "/status/" in url else (live if "github.io" in url else dict(status))
            for h, expect_posts in ((0, 0), (1, 0), (2.5, 1), (3.5, 1)):   # hourly runs; the alarm fires once the gap is 2 h old
                A.main(["--state", os.path.join(d, "alarm.json")], now=iso(at(h)), fetch=fetch_for(at(h), STUCK_SITE),
                       run=lambda cmd, text: calls.append((cmd, text)) or 0)
                self.assertEqual(len(calls), expect_posts, f"after {h} h")
            cmd, text = calls[0]
            self.assertEqual(cmd[:3], ["python3", A.TG_ROUTE, "alerts"])      # the real delivery route: tg_route.py alerts
            self.assertIn("live site", text)
            A.main(["--state", os.path.join(d, "alarm.json")], now=iso(at(4.5)),
                   fetch=fetch_for(at(4.5), {"failed": [], "data_hash": "NEW", "checked_at": iso(at(4.5))}),
                   run=lambda cmd, text: calls.append((cmd, text)) or 0)
            self.assertEqual(len(calls), 2)
            self.assertIn("back to normal", calls[1][1])

    def test_source_recovery_does_not_clear_an_alarm_while_the_site_is_still_stale(self):
        """Review r1 F4: a failed source used to skip the copy checks, so recovery posted 'back to normal' with the site still old."""
        with tempfile.TemporaryDirectory() as d:
            calls = []

            def at(h):
                return dt.datetime.fromisoformat(NOW.replace("Z", "+00:00")) + dt.timedelta(hours=h)

            def iso(t):
                return t.strftime("%Y-%m-%dT%H:%M:%SZ")

            def fetch_for(t, failed):
                status = {"failed": failed, "data_hash": "NEW", "checked_at": iso(t)}
                return lambda url: status if "/status/" in url else (STUCK_SITE if "github.io" in url else dict(status))
            for h, failed in ((0, ["m4:infil"]), (3, ["m4:infil"]), (4, [])):
                A.main(["--state", os.path.join(d, "alarm.json")], now=iso(at(h)), fetch=fetch_for(at(h), failed),
                       run=lambda cmd, text: calls.append((cmd, text)) or 0)
            self.assertEqual(len(calls), 1, "one post for the failed source; recovery must not say back to normal")
            self.assertIn("m4:infil", calls[0][1])
            self.assertNotIn("back to normal", " ".join(t for _, t in calls))

    def test_a_stale_heartbeat_still_posts_to_alerts(self):
        with tempfile.TemporaryDirectory() as d:
            calls = []
            old = {"checked_at": ago(9), "failed": [], "data_hash": "NEW"}
            A.main(["--state", os.path.join(d, "alarm.json")], now=NOW, fetch=lambda url: old,
                   run=lambda cmd, text: calls.append((cmd, text)) or 0)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0][:3], ["python3", A.TG_ROUTE, "alerts"])
            self.assertIn("9 h old", calls[0][1])


if __name__ == "__main__":
    unittest.main()
