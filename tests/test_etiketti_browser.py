"""Which eTiketti sites read through the browser route, and how a declared site behaves.

The route itself is held by tests/test_browser_transport.py.
"""
import contextlib
import unittest

import _ctx                                                # noqa: F401
import etiketti
import registry
from test_browser_transport import no_playwright


class MissingPlaywrightTest(unittest.TestCase):

    def test_a_browser_site_fails_and_never_falls_back(self):
        site = next(s for s in etiketti.SITES if s["provider"] == "kotkanleffat")
        sent = []
        real = etiketti.fetch
        etiketti.fetch = lambda url, **kw: sent.append(url) or b""
        try:
            with no_playwright():
                with self.assertRaises(RuntimeError) as cm:
                    etiketti.fetch_site(site, sleep=0)
        finally:
            etiketti.fetch = real
        self.assertEqual(type(cm.exception).__name__, "BrowserMissing")
        self.assertEqual(sent, [], "urllib is never tried")


    def test_a_browser_site_sends_no_request_at_all(self):
        """Against a real server standing where the site's host would be."""
        import http.server
        import threading

        hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        site = {**next(s for s in etiketti.SITES if s["provider"] == "kotkanleffat"),
                "base": f"http://127.0.0.1:{srv.server_port}"}
        with no_playwright():
            with self.assertRaises(RuntimeError) as cm:
                etiketti.fetch_site(site, sleep=0)
        self.assertEqual(type(cm.exception).__name__, "BrowserMissing")
        self.assertIn("Playwright is not installed", str(cm.exception))
        self.assertIn("keeps its previous files", str(cm.exception))
        self.assertEqual(hits, [])


class RoutingTest(unittest.TestCase):

    def run_site(self, pid):
        site = next(s for s in etiketti.SITES if s["provider"] == pid)
        via_browser, via_urllib, opened = [], [], []

        @contextlib.contextmanager
        def session():
            opened.append(pid)
            yield lambda url, tries=3: via_browser.append(url) or b"<main></main>"
        real_fetch, real_session = etiketti.fetch, etiketti.browser_session
        etiketti.fetch = lambda url, **kw: via_urllib.append(url) or b"<main></main>"
        etiketti.browser_session = session
        try:
            with contextlib.suppress(Exception):
                etiketti.fetch_site(site, sleep=0)
        finally:
            etiketti.fetch, etiketti.browser_session = real_fetch, real_session
        return via_browser, via_urllib, opened

    def test_a_declared_site_reads_through_its_browser_session(self):
        b, u, opened = self.run_site("kotkanleffat")
        self.assertEqual(opened, ["kotkanleffat"])
        self.assertEqual(b, ["https://kotkanleffat.fi/elokuvat/ohjelmistossa"])
        self.assertEqual(u, [])
        self.assertIsNone(getattr(etiketti._via, "pages", None))

    def test_an_undeclared_site_reads_through_urllib(self):
        b, u, opened = self.run_site("haapamaki")
        self.assertEqual((b, opened), ([], []))
        self.assertEqual(u, ["https://haapamaenelokuvat.fi/elokuvat/ohjelmistossa"])


class DeclarationTest(unittest.TestCase):

    def test_only_local_half_sites_declare_the_browser(self):
        # The cloud workflow installs no Playwright, so a cloud site declaring the route would
        # fail every run. Moving one there is a workflow change first.
        for s in etiketti.SITES:
            if "transport" in s:
                with self.subTest(site=s["provider"]):
                    self.assertEqual(s["transport"], "browser")
                    self.assertEqual(registry.by_id(s["provider"])["where"], "local")

    def test_the_front_map_covers_the_browser_sites_and_not_haapamaki(self):
        import run
        browser = {run.host_of(s) for s in etiketti.SITES if s.get("transport") == "browser"}
        self.assertEqual(set(run.CHALLENGE_FRONTS), browser)
        self.assertLessEqual(set(run.CHALLENGE_FRONTS), set(run.SHARED_UPSTREAMS))
        self.assertNotIn("haapamaenelokuvat.fi", run.CHALLENGE_FRONTS)

    def test_kino_iiris_is_read_locally_through_the_browser_behind_the_front(self):
        """Since 2026-12-04: kinoiiris.com, the apex every committed log names, refused the
        runner behind eTiketti's Cloudflare front from 2026-12-03."""
        import run
        site = next(s for s in etiketti.SITES if s["provider"] == "kinoiiris")
        self.assertEqual(registry.by_id("kinoiiris")["where"], "local")
        self.assertEqual((site["base"], site["transport"]), ("https://kinoiiris.com", "browser"))
        self.assertEqual(run.fronts_of(site), ((run.ETIKETTI_UPSTREAM, run.ETIKETTI_CLOUDFLARE),))

    def test_bio_rex_kokkola_is_read_locally_and_biorex_fi_stays_cloud(self):
        """Since 2026-12-04: www.biorex.org refused the runner behind eTiketti's Cloudflare
        front. The BioRex module's biorex.fi is another domain and stays cloud, off the maps."""
        import biorex
        import run
        site = next(s for s in etiketti.SITES if s["provider"] == "biorexkokkola")
        self.assertEqual(registry.by_id("biorexkokkola")["where"], "local")
        self.assertEqual((site["base"], site["transport"]), ("https://www.biorex.org", "browser"))
        self.assertEqual(run.fronts_of(site), ((run.ETIKETTI_UPSTREAM, run.ETIKETTI_CLOUDFLARE),))
        self.assertEqual(registry.by_id("biorex")["where"], "cloud")
        self.assertEqual(run.fronts_of(biorex.SITES[0]), ())
        self.assertNotIn("biorex.fi", run.SHARED_UPSTREAMS)

    def test_kino_kaustinen_is_read_locally_through_the_browser_behind_the_front(self):
        """Since 2026-12-04: kinokaustinen.fi, the apex its base and both logs name, refused
        the runner behind eTiketti's Cloudflare front."""
        import run
        site = next(s for s in etiketti.SITES if s["provider"] == "kinokaustinen")
        self.assertEqual(registry.by_id("kinokaustinen")["where"], "local")
        self.assertEqual((site["base"], site["transport"]), ("https://kinokaustinen.fi", "browser"))
        self.assertEqual(run.fronts_of(site), ((run.ETIKETTI_UPSTREAM, run.ETIKETTI_CLOUDFLARE),))

    def test_haapamaki_keeps_urllib(self):
        site = next(s for s in etiketti.SITES if s["provider"] == "haapamaki")
        self.assertNotIn("transport", site)


if __name__ == "__main__":
    unittest.main()
