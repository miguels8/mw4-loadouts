import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import refresh as R


class RefreshFetch(unittest.TestCase):
    def test_http2_html(self):
        url = R.CODMUNITY.format(slug="m4")
        html = (HERE / "fixtures/codmunity-live-m4.html").read_bytes()
        result = subprocess.CompletedProcess([], 0, html + b"\n200", b"")
        # external-boundary: Replay saved CODMunity HTML without contacting the public website.
        with patch("subprocess.run", return_value=result) as run, \
                patch("urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertEqual(R.fetch_status(url, wait=0), ("ok", html.decode()))
        argv = run.call_args.args[0]
        self.assertIsInstance(argv, list)
        self.assertEqual(argv[0], "curl")
        self.assertIn("--http2", argv)
        self.assertEqual(argv[-1], url)
        self.assertFalse(run.call_args.kwargs.get("shell"))
        self.assertTrue(R.P.parse_codmunity(R.P.html_lines(html.decode()))["builds"])

    def test_forbidden_and_transport_errors_are_bounded(self):
        for rc, code, attempts in [(0, 403, 1), (22, 403, 1), (28, 0, 2), (6, 0, 2)]:
            with self.subTest(rc=rc, code=code):
                result = subprocess.CompletedProcess([], rc, f"error\n{code:03}".encode(), b"failed")
                # external-boundary: Simulate curl DNS failures, timeouts and HTTP denials offline.
                with patch("subprocess.run", return_value=result) as run, patch("time.sleep") as sleep:
                    self.assertEqual(R.fetch_status("https://example.invalid", tries=50), ("error", None))
                self.assertEqual(run.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)

    def test_stats_page_is_not_a_build_fallback(self):
        stats = "<h1>Weapon Stats</h1><table><tr><td>Attachments</td><td>Level</td></tr></table>"
        self.assertEqual(R.P.parse_codmunity(R.P.html_lines(stats))["builds"], [])
        old = {"guns": [{"slug": "m4"}]}
        for status in [403, 200]:
            urls = []

            def respond(argv, **kwargs):
                urls.append(argv[-1])
                code = 404 if "infil.app" in argv[-1] else status
                return subprocess.CompletedProcess(argv, 0, f"{stats}\n{code}".encode(), b"")

            # external-boundary: Record outbound site requests and supply deterministic HTTP responses.
            with patch("subprocess.run", side_effect=respond):
                pages = R.load_pages(old["guns"], pause=0)
            result = R.build_data(old["guns"], pages, old, "2026-12-14")
            self.assertEqual(result["failed"], ["m4"])
            self.assertEqual(result["data"]["guns"], old["guns"])
            self.assertEqual(urls, [R.CODMUNITY.format(slug="m4"), R.INFIL.format(slug="m4")])

    def refresh_m4(self, infil=True, intel=True, cm=False, status="{}"):
        import json
        import tempfile
        from test_refresh_variants import make_data, make_offline
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data, pages = Path(make_data(tmp.name)), Path(make_offline(tmp.name))
        (data / "status.json").write_text(status)
        files = {R.INFIL_PATCHES: "infil-patches.html", R.MW4INTEL_SITEMAP: "mi-sitemap.xml"}
        if infil:
            files[R.INFIL.format(slug="m4")] = "infil-m4.html"
        if intel:
            files[R.MW4INTEL_LOADOUT.format(slug="m4-all-rounder")] = "mi-m4-all-rounder.html"
        if cm:
            files[R.CODMUNITY.format(slug="m4")] = "codmunity-m4.html"

        def respond(argv, **kwargs):
            url = argv[-1]
            body = b"denied\n403" if "codmunity.gg" in url else b"missing\n404"
            if url in files:
                body = (pages / files[url]).read_bytes() + b"\n200"
            return subprocess.CompletedProcess(argv, 0, body, b"")

        # external-boundary: replay HTTPS responses and skip network pacing.
        with patch("subprocess.run", side_effect=respond), patch("time.sleep"):
            rc = R.main(["--data-dir", str(data), "--only", "m4", "--now", "2026-12-15T12:00:00Z"])
        return rc, json.loads((data / "status.json").read_text()), json.loads((data / "weapons.json").read_text())["guns"]

    def test_403_refreshes_primary_builds_but_reports_incomplete(self):
        rc, status, guns = self.refresh_m4()
        self.assertEqual(rc, 1)
        self.assertIn("m4:codmunity", status["failed"])
        self.assertTrue(status["codmunity_skipped"])
        self.assertIsNone(status["checked_at"])
        main = guns[0]["builds"]["main"]
        self.assertIn("infil.app", main["url"])
        self.assertTrue(main["date"])
        self.assertGreaterEqual(len(main["parts"]), 4)
        self.assertTrue(any("mw4intel.app" in s["url"] for v in guns[0]["variants"] for s in v["sources"]))

    def test_neither_primary_available_even_with_bonus(self):
        for cm in (True, False):
            rc, status, guns = self.refresh_m4(False, False, cm)
            self.assertEqual(rc, 1)
            self.assertIn("m4", status["failed"])
            self.assertIsNone(status["checked_at"])

    def test_one_primary_and_damaged_status(self):
        for bad in ("{", "[]", '{"patch":{"date":3}}'):
            for infil in (True, False):
                with self.subTest(bad=bad, infil=infil):
                    rc, status, guns = self.refresh_m4(infil, not infil, status=bad)
                    self.assertEqual(rc, 1)
                    self.assertIn("infil.app" if infil else "mw4intel.app", guns[0]["builds"]["main"]["url"])

    def test_malformed_response_trailer_is_not_a_status(self):
        result = subprocess.CompletedProcess([], 0, b"404", b"")
        # external-boundary: curl omitted its status separator.
        with patch("subprocess.run", return_value=result):
            self.assertEqual(R.fetch_status("https://example.invalid", tries=1), ("error", None))


class PreviousData(unittest.TestCase):
    def setUp(self):
        import tempfile
        from test_refresh_variants import make_data, make_offline
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(make_data(tmp.name))
        self.pages = Path(make_offline(tmp.name))
        self.urls = []
        self.assertEqual(R.main(["--data-dir", str(self.data), "--offline", str(self.pages),
                                 "--only", "m4", "--now", "2026-11-17T12:00:00Z"]), 0)
        self.old = self.gun()
        self.gates = self.read("calc_gate")

    def read(self, name):
        return R.read_json(self.data / (name + ".json"), None)

    def gun(self):
        return next(g for g in self.read("weapons")["guns"] if g["slug"] == "m4")

    def replay(self, errors, only=("m4",)):
        files = {R.INFIL_PATCHES: "infil-patches.html", R.MW4INTEL_SITEMAP: "mi-sitemap.xml",
                 R.INFIL.format(slug="m4"): "infil-m4.html", R.CODMUNITY.format(slug="m4"): "codmunity-m4.html",
                 R.MW4INTEL_WEAPON.format(slug="m4"): "mi-weapon-m4.html"}
        for page in self.pages.glob("mi-*.html"):
            files[R.MW4INTEL_LOADOUT.format(slug=page.stem[3:])] = page.name

        def respond(argv, **kwargs):
            url = argv[-1]
            self.urls.append(url)
            code = next((v for k, v in errors.items() if k in url), 200 if url in files else 404)
            body = (self.pages / files[url]).read_bytes() if code == 200 else b""
            return subprocess.CompletedProcess(argv, 0, body + f"\n{code}".encode(), b"")

        # external-boundary: simulate a second run with individual sites unavailable.
        with patch("subprocess.run", side_effect=respond), patch("time.sleep"):
            return R.main(["--data-dir", str(self.data), "--only", *only, "--now", "2026-11-18T12:00:00Z"])

    def test_denied_keeps_levels_candidates_close_and_gate(self):
        R.write_json(str(self.data / "registry.json"), {"guns": [g for g in self.read("registry")["guns"] if g["slug"] == "m4"]})
        for _ in range(2):
            self.assertEqual(self.replay({"codmunity.gg": 403}, only=()), 1)
            gun = self.gun()
            levels = {(s, c["name"]): c["level"] for s, cs in self.old["cands"].items() for c in cs}
            for v in gun["variants"]:
                for p in v["parts"]:
                    known = levels.get((p["slot"], p["name"]))
                    if known is not None:
                        self.assertEqual(p["level"], known, p["name"])
            self.assertEqual(gun["builds"]["close"], self.old["builds"]["close"])
            self.assertEqual(gun["calc_gate"], self.old["calc_gate"])
            self.assertEqual(self.read("calc_gate"), self.gates)
            self.assertEqual(gun["cands"], self.old["cands"])

    def test_intel_outage_and_recovery_keep_variants(self):
        for errors in ({"mw4intel.app/sitemap": 500}, {}):
            self.assertEqual(self.replay(errors), int(bool(errors)))
            self.assertEqual({v["id"] for v in self.gun()["variants"]}, {v["id"] for v in self.old["variants"]})

    def test_infil_error_or_missing_does_not_confirm_removal(self):
        self.assertEqual(self.replay({"infil.app/loadouts": 500, "codmunity.gg": 403}), 1)
        self.assertIn("m4:infil", self.read("status")["source_warnings"])
        self.assertEqual(self.gun()["builds"]["early"], self.old["builds"]["early"])
        self.assertTrue(any(s["site"] == "Infil" for v in self.gun()["variants"] for s in v["sources"]))
        self.assertEqual(self.replay({"infil.app/loadouts": 404}), 1)
        self.assertEqual(self.gun()["builds"]["early"], self.old["builds"]["early"])
        self.assertIn("m4:infil", self.read("status")["source_warnings"])

    def test_intel_only_main_keeps_level(self):
        self.assertEqual(self.replay({"codmunity.gg": 403, "infil.app/loadouts": 500}), 1)
        main = self.gun()["builds"]["main"]
        self.assertIn("mw4intel.app", main["url"])
        self.assertEqual(next(p["level"] for p in main["parts"] if p["name"] == "45 Round Mag"), 9)

    def test_denials_are_per_host_and_reset_each_run(self):
        for _ in range(2):
            self.urls.clear()
            self.assertEqual(self.replay({"": 403}, only=("m4", "han-86")), 1)
            for host in ("infil.app", "codmunity.gg", "mw4intel.app"):
                self.assertEqual(sum(host in u for u in self.urls), 1, host)
            self.assertEqual(self.gun(), self.old)
            self.assertEqual(self.read("status")["checked_at"], "2026-11-17T12:00:00Z")

    def test_intel_weapon_error_does_not_duplicate_updated_loadout(self):
        page = self.pages / "mi-pro-dashy-m4.html"
        page.write_text(page.read_text().replace("5.56 NATO High Velocity", "5.56 NATO Hollow Point"))
        self.assertEqual(self.replay({"mw4intel.app/weapons/": 500}), 1)
        matches = [v for v in self.gun()["variants"] if any(
            s["url"].endswith("/pro-dashy-m4") for s in v["sources"])]
        self.assertEqual(len(matches), 1)
        self.assertIn("5.56 NATO Hollow Point", [p["name"] for p in matches[0]["parts"]])

    def test_denied_exclusive_and_shared_records_survive_repeated_runs(self):
        cm = self.pages / "codmunity-m4.html"
        original = cm.read_text()
        for split in (False, True):
            if split:
                cm.write_text(original.replace("FSS Tac90 Grip", "Fixture Grip")
                              .replace("5.56 NATO Overpressured", "Fixture Rounds"))
            self.assertEqual(self.replay({}), 0)
            baseline = self.gun()
            expected = [v for v in baseline["variants"] if any(s["site"] == "CODMunity" for s in v["sources"])]
            self.assertEqual(len(expected), 1)
            self.assertEqual(expected[0]["agree"], 1 if split else 2)
            held = None
            for _ in range(3):
                self.assertEqual(self.replay({"codmunity.gg": 403}), 1)
                status = self.read("status")
                self.assertIn("m4:codmunity", status["failed"])
                self.assertEqual(status["incomplete"], True)
                self.assertEqual(self.gun()["variants"], baseline["variants"])
                self.assertIn("CODMunity", self.gun()["stale_sources"])
                if held:
                    self.assertEqual(self.gun(), held)
                held = self.gun()
            self.assertEqual(self.replay({}), 0)
            self.assertFalse(self.gun().get("stale_sources"))

    def test_patch_floor_is_applied_before_merging(self):
        page = self.pages / "mi-pro-dashy-m4.html"
        page.write_text(page.read_text().replace("16 Nov 2026", "5 Nov 2026"))
        self.assertEqual(self.replay({}), 0)
        for _ in range(2):
            self.assertEqual(self.replay({"codmunity.gg": 403, "infil.app/loadouts": 500}), 1)
            self.assertEqual(self.gun()["patch_date"], self.old["patch_date"])
            self.assertFalse(any("pro-dashy" in s["url"] for v in self.gun()["variants"] for s in v["sources"]))
            self.assertTrue(any("pro-dashy" in d["url"] for d in self.gun()["dropped"]))

    def test_malformed_page_retains_its_build_while_healthy_source_changes(self):
        (self.pages / "mi-pro-dashy-m4.html").write_text("<html>Unavailable</html>")
        page = self.pages / "codmunity-m4.html"
        page.write_text(page.read_text().replace("FSS Tac90 Grip", "Fixture Grip"))
        self.assertEqual(self.replay({}), 1)
        self.assertIn("mw4intel:pro-dashy-m4", self.read("status")["failed"])
        self.assertIn("Fixture Grip", [p["name"] for p in self.gun()["builds"]["main"]["parts"]])
        self.assertEqual(sum("pro-dashy" in s["url"] for v in self.gun()["variants"] for s in v["sources"]), 1)

    def test_missing_date_and_weapon_description_keep_previous_values(self):
        page = self.pages / "mi-pro-dashy-m4.html"
        page.write_text(page.read_text().replace("16 Nov 2026", "unknown"))
        self.assertEqual(self.replay({"mw4intel.app/weapons/": 500}), 1)
        self.assertEqual(self.gun()["variants"], self.old["variants"])

    def test_rate_limit_stops_requests(self):
        self.assertEqual(self.replay({"": 429}, only=("m4", "han-86")), 1)
        self.assertEqual(sum("infil.app" in u for u in self.urls), 1)

    def test_truncated_sitemap_is_unknown_but_verified_empty_is_not(self):
        sitemap = self.pages / "mi-sitemap.xml"
        sitemap.write_text("<urlset><url><loc>https://mw4intel.app/loadouts/m4-all-rounder</loc></url>")
        self.assertEqual(self.replay({}), 1)
        self.assertEqual(self.gun()["variants"], self.old["variants"])
        sitemap.write_text('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>')
        self.assertEqual(self.replay({}), 0)
        self.assertFalse(any(s["site"] == "MW4 Intel" for v in self.gun()["variants"] for s in v["sources"]))
        self.assertIn("mw4intel:empty", self.read("status")["source_warnings"])
        self.assertTrue(any(c["kind"] == "variant-removed" for c in self.read("changes")["history"][0]["changes"]))

    def test_legacy_cluster_preserved_without_duplicate_or_invented_provenance(self):
        old = self.read("weapons")
        old["guns"][0].pop("source_builds", None)
        R.write_json(str(self.data / "weapons.json"), old)
        for _ in range(2):
            self.assertEqual(self.replay({"codmunity.gg": 403}), 1)
            self.assertEqual(self.gun()["variants"], self.old["variants"])
            self.assertEqual(self.read("status")["checked_at"], "2026-11-17T12:00:00Z")

    def test_unrecognized_primary_does_not_remove_known_intel_build(self):
        page = self.pages / "mi-pro-dashy-m4.html"
        page.write_text(page.read_text().replace("Primary: M4", "Primary: Unknown"))
        self.assertEqual(self.replay({}), 1)
        self.assertEqual(self.gun()["variants"], self.old["variants"])

    def test_verified_change_and_addition_survive_unrelated_denial(self):
        page = self.pages / "mi-pro-dashy-m4.html"
        page.write_text(page.read_text().replace("5.56 NATO High Velocity", "5.56 NATO Hollow Point"))
        sitemap = self.pages / "mi-sitemap.xml"
        sitemap.write_text(sitemap.read_text().replace("</urlset>",
            "<url><loc>https://mw4intel.app/loadouts/test-addition</loc></url></urlset>"))
        (self.pages / "mi-test-addition.html").write_text(page.read_text().replace(
            "5.56 NATO Hollow Point", "Fixture Rounds"))
        self.assertEqual(self.replay({"codmunity.gg": 403}), 1)
        urls = [s["url"] for v in self.gun()["variants"] for s in v["sources"]]
        self.assertEqual(sum(u.endswith("/test-addition") for u in urls), 1)
        self.assertEqual(sum(u.endswith("/pro-dashy-m4") for u in urls), 1)
        self.assertTrue(any(p[1] == "5.56 NATO Hollow Point" for b in self.gun()["source_builds"] for p in b["parts"]))

    def test_no_false_history_when_outage_changes_available_spelling(self):
        cm = self.pages / "codmunity-m4.html"
        cm.write_text(cm.read_text().replace("FSS Tac90 Grip", "Fixture Grip")
                      .replace("5.56 NATO Overpressured", "Fixture Rounds"))
        # Start a separate healthy baseline with no older attachment table.
        R.write_json(str(self.data / "weapons.json"), {"guns": []})
        self.assertEqual(self.replay({}), 0)
        before = self.gun()
        self.assertEqual(self.replay({"codmunity.gg": 403}), 1)
        self.assertEqual([v["id"] for v in self.gun()["variants"]], [v["id"] for v in before["variants"]])
        self.assertFalse(any(c["kind"].startswith("variant-") for c in self.read("changes")["history"][0]["changes"]))

    def test_stale_only_primary_cannot_be_selected_as_main(self):
        for path in self.pages.glob("mi-*.html"):
            path.write_text(path.read_text().replace("16 Nov 2026", "5 Nov 2026"))
        self.assertEqual(self.replay({"codmunity.gg": 403, "infil.app/loadouts": 500}), 1)
        self.assertGreaterEqual(self.gun()["builds"]["main"]["date"], self.old["patch_date"])


class SyntheticSourceMerge(unittest.TestCase):
    def test_failed_url_is_local_to_its_owner_and_recovery_clears_stale_flag(self):
        ctx = R.make_ctx(str(HERE.parent / "site/data"), [], "2026-12-21T00:00:00Z")
        cm = {"builds": [], "table": {}, "patch_dates": ["2026-12-10"]}

        def merge(gun, pages, previous, failed):
            reg = {"name": gun, "slug": gun, "type": "AR"}
            loads = [{"slug": name, "name": name, "updated": "2026-12-15",
                      "parts": [[slot, name + slot] for slot in ("Muzzle", "Barrel", "Stock", "Laser")]}
                     for name in pages]
            return R._source_variants(reg, {"mw4intel": loads, "failed_loadouts": set(failed)},
                                      cm, {}, {}, {}, ctx, previous)

        a = merge("alpha", ["a1"], {}, ())
        b = merge("beta", ["b1"], {}, ())
        failed = [R.MW4INTEL_LOADOUT.format(slug="a1")]
        held = merge("alpha", ["a2"], a, failed)
        self.assertEqual(len(held["variants"]), 2)
        self.assertEqual(held["stale_sources"], ["MW4 Intel"])
        self.assertEqual(merge("beta", ["b1"], b, ()), b)
        recovered = merge("alpha", ["a1", "a2"], held, ())
        self.assertEqual(recovered["variants"], held["variants"])
        self.assertEqual(recovered["stale_sources"], [])
