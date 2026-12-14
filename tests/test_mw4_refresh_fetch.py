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
