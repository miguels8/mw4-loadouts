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

    def test_optional_403_refreshes_primary_builds(self):
        rc, status, guns = self.refresh_m4()
        self.assertEqual(rc, 0)
        self.assertEqual(status["failed"], [])
        self.assertTrue(status["codmunity_skipped"])
        self.assertEqual(status["checked_at"], "2026-12-15T12:00:00Z")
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
                    self.assertEqual(rc, 0)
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
            self.assertEqual(self.replay({"codmunity.gg": 403}, only=()), 0)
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
            self.assertEqual(self.replay(errors), 0)
            self.assertEqual({v["id"] for v in self.gun()["variants"]}, {v["id"] for v in self.old["variants"]})

    def test_infil_error_then_removed(self):
        self.assertEqual(self.replay({"infil.app/loadouts": 500, "codmunity.gg": 403}), 0)
        self.assertIn("m4:infil", self.read("status")["source_warnings"])
        self.assertEqual(self.gun()["builds"]["early"], self.old["builds"]["early"])
        self.assertTrue(any(s["site"] == "Infil" for v in self.gun()["variants"] for s in v["sources"]))
        self.assertEqual(self.replay({"infil.app/loadouts": 404}), 0)
        self.assertIsNone(self.gun()["builds"]["early"])
        self.assertNotIn("m4:infil", self.read("status")["source_warnings"])

    def test_intel_only_main_keeps_level(self):
        self.assertEqual(self.replay({"codmunity.gg": 403, "infil.app/loadouts": 500}), 0)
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
        self.assertEqual(self.replay({"mw4intel.app/weapons/": 500}), 0)
        matches = [v for v in self.gun()["variants"] if any(
            s["url"].endswith("/pro-dashy-m4") for s in v["sources"])]
        self.assertEqual(len(matches), 1)
        self.assertIn("5.56 NATO Hollow Point", [p["name"] for p in matches[0]["parts"]])
