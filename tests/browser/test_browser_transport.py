"""`common.browser_session` against a local server, in a real headless Chromium.

The route reads one document per page with scripts off and fails every other request before
it is sent, so the server's own log is the evidence: each test asserts the exact paths it
was asked for. Chromium only, because the transport drives Chromium alone and its request
decisions go over Chromium's DevTools Fetch domain; the WebKit leg checks that choice.
"""
import http.server
import os
import platform
import re
import threading
import time
import unittest
import urllib.error

import _harness

import sys
import pathlib
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "providers"))
import common  # noqa: E402

ENGINE = os.environ.get("KINO_BROWSER_ENGINE", "chromium")

PAGE = (b'<!doctype html><html><head><title>%s</title><link rel="stylesheet" href="/s.css">'
        b'<script src="/app.js"></script><script>fetch("/js")</script></head><body>'
        b'<img src="/i.png"><iframe src="/frame"></iframe>'
        b'<a href="/elokuvat/1/a">a</a></body></html>')


class Handler(http.server.BaseHTTPRequestHandler):
    log = []
    hints = []                      # (sec-ch-ua, sec-ch-ua-platform) per request
    arch = []                       # sec-ch-ua-arch per request: sent only once asked for
    release = threading.Event()     # set at teardown so a stalled answer ends
    chunks = 0                      # chunks of /chunked written before the reader left

    def do_GET(self):
        Handler.log.append((self.path, self.headers.get("user-agent")))
        Handler.hints.append((self.headers.get("sec-ch-ua"),
                              self.headers.get("sec-ch-ua-platform")))
        Handler.arch.append(self.headers.get("sec-ch-ua-arch"))
        p = self.path
        if p in ("/list", "/film/1", "/target"):
            return self._send(200, PAGE % p.encode(), {"Cache-Control": "no-store"})
        if p == "/refreshh":
            return self._send(200, b"<html><head><title>r</title></head><body>kept</body></html>",
                              {"Refresh": "0;url=/afterh"})
        if p == "/selfrefresh":
            return self._send(200, b'<html><head><title>r</title><meta http-equiv="refresh" '
                                   b'content="0"></head><body>kept</body></html>')
        if p in ("/refresh0", "/refresh1"):
            delay = p[-1].encode()
            return self._send(200, b'<html><head><title>r</title><meta http-equiv="refresh" '
                                   b'content="' + delay + b';url=/after' + delay + b'">'
                                   b'</head><body>kept</body></html>')
        if p == "/scripted":
            # What a page with scripts on would do at once: navigate to /ran.
            return self._send(200, b'<html><title>s</title><script>location.replace("/ran")'
                                   b'</script></html>')
        if p == "/cf":
            return self._send(403, b"<title>Just a moment...</title>",
                              {"cf-mitigated": "challenge", "Server": "cloudflare"})
        if p in ("/cf_hints", "/ok_hints"):
            # What a Cloudflare challenge sends besides cf-mitigated: Accept-CH and
            # Critical-CH, which make Chromium restart the request to add those hints.
            hints = "Sec-CH-UA-Arch, Sec-CH-UA-Bitness, Sec-CH-UA-Platform-Version"
            extra = {"Accept-CH": hints, "Critical-CH": hints}
            if p == "/cf_hints":
                extra.update({"cf-mitigated": "challenge", "Server": "cloudflare"})
                return self._send(429, b"<title>Just a moment...</title><meta "
                                       b'http-equiv="refresh" content="360">', extra)
            return self._send(200, PAGE % b"/ok_hints", extra)
        if p == "/moment":
            return self._send(200, b"<html><title>Just a moment...</title></html>")
        if p == "/gone":
            return self._send(404, b"<title>Not here</title>")
        if p == "/hop":
            return self._send(302, b"", {"Location": "/target"})
        if p == "/stall":
            # Headers and part of the body, then nothing for longer than any test waits.
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.write(b"<html><title>slow</title>" + b"a" * 1000)
            self.wfile.flush()
            Handler.release.wait(30)
            return
        if p == "/chunked":
            # No Content-Length: the cap can only be held on the bytes as they arrive.
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for _ in range(400):
                    chunk = b"x" * 65536
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                    Handler.chunks += 1
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass
            return
        if p == "/nobody":
            return self._send(204, b"")
        if p == "/big":
            return self._send(200, b"x" * 5000)
        self._send(404, b"")

    def _send(self, code, body, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if ENGINE != "chromium":
    class EngineTest(unittest.TestCase):
        def test_the_transport_drives_chromium_alone(self):
            self.assertEqual(common.BROWSER_ENGINE, "chromium")

else:
    class BrowserTransportTest(unittest.TestCase):

        @classmethod
        def setUpClass(cls):
            cls.srv = _harness.start(http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                                     Handler))
            cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
            cls.host = f"127.0.0.1:{cls.srv.server_port}"
            cls.stack = __import__("contextlib").ExitStack()
            cls.get = cls.stack.enter_context(common.browser_session())

        @classmethod
        def tearDownClass(cls):
            Handler.release.set()
            cls.stack.close()
            _harness.stop(cls.srv)

        def setUp(self):
            Handler.log.clear()
            common.reset_accounting()

        def paths(self):
            return [p for p, _ in Handler.log]

        def test_two_pages_cost_one_document_request_each(self):
            before = common.cache_stats()
            a = self.get(self.base + "/list")
            b = self.get(self.base + "/film/1")
            # Scripts, stylesheets, images and the frame are failed before they are sent.
            self.assertEqual(self.paths(), ["/list", "/film/1"])
            self.assertEqual({ua for _, ua in Handler.log}, {common.UA})
            # The bytes as served, not the browser's re-serialised DOM.
            self.assertEqual(a, PAGE % b"/list")
            self.assertEqual(b, PAGE % b"/film/1")
            after = common.cache_stats()
            self.assertEqual(after["miss"] - before["miss"], 2)
            self.assertEqual(after["nostore"] - before["nostore"], 2)
            self.assertIn(self.host, common.hosts_attempted())

        def test_client_hints_are_true_and_name_headless_chrome(self):
            Handler.hints.clear()
            self.get(self.base + "/list")
            [(brands, platform_hint)] = Handler.hints
            self.assertEqual(Handler.log[0][1], common.UA)
            self.assertIn('"HeadlessChrome"', brands or "")
            # Absent is true as well; a value has to name the system actually running.
            truth = {"Darwin": '"macOS"', "Linux": '"Linux"',
                     "Windows": '"Windows"'}[platform.system()]
            self.assertIn(platform_hint, (None, truth))

        def test_a_refresh_never_leaves_and_the_read_keeps_its_page(self):
            for path, after in (("/refresh0", "/after0"), ("/refresh1", "/after1"),
                                ("/refreshh", "/afterh")):
                with self.subTest(path=path):
                    Handler.log.clear()
                    body = self.get(self.base + path)
                    self.assertIn(b"<body>kept</body>", body)
                    # Long enough for either refresh to fire while events are processed.
                    self.get.page.wait_for_timeout(1500)
                    self.assertEqual(self.paths(), [path], f"{after} reached the server")
                    # The refused navigation commits nothing. Refused as BlockedByClient it
                    # committed Chromium's error page over the document every time, and the
                    # read's body was gone whenever that came first (CI, 2026-11-29): this
                    # holds the cause, not the race.
                    self.assertEqual(self.get.page.url, self.base + path)
            # And nothing left over reaches it when the next read starts.
            Handler.log.clear()
            self.get(self.base + "/list")
            self.assertEqual(self.paths(), ["/list"])

        def test_scripts_do_not_run(self):
            self.get(self.base + "/scripted")
            self.get.page.wait_for_timeout(500)
            self.assertEqual(self.paths(), ["/scripted"], "an inline script ran")

        def test_a_challenge_header_fails_at_once(self):
            with self.assertRaises(common.BrowserChallenge) as cm:
                self.get(self.base + "/cf", backoff=0)
            self.assertEqual(self.paths(), ["/cf"])
            self.assertIn("cf-mitigated: challenge", str(cm.exception))

        def test_a_challenge_that_asks_for_client_hints_is_still_a_challenge(self):
            with self.assertRaises(common.BrowserChallenge) as cm:
                with common.reading("hinted"):
                    self.get(self.base + "/cf_hints", backoff=0)
            self.assertEqual(self.paths(), ["/cf_hints"], "no restart, no retry")
            for part in ("cf-mitigated: challenge", "HTTP 429", "Server: "):
                self.assertIn(part, str(cm.exception))
            self.assertIn("cf-mitigated", common.take_challenge("hinted") or "",
                          "recorded, so the front stop engages")

        def test_a_page_asking_for_client_hints_is_read_after_one_restart(self):
            Handler.arch.clear()
            self.assertEqual(self.get(self.base + "/ok_hints"), PAGE % b"/ok_hints")
            # What any Chromium does on Critical-CH: the same request once more, with the
            # hints the page asked for. Never a third time.
            self.assertEqual(self.paths(), ["/ok_hints", "/ok_hints"])
            self.assertIsNone(Handler.arch[0])
            self.assertIsNotNone(Handler.arch[1])
            for _, ua in Handler.log:
                self.assertEqual(ua, common.UA)

        def test_a_refresh_to_the_same_page_is_not_a_restart(self):
            self.assertIn(b"<body>kept</body>", self.get(self.base + "/selfrefresh"))
            self.get.page.wait_for_timeout(1500)
            self.assertEqual(self.paths(), ["/selfrefresh"])

        def test_every_failure_is_one_line_naming_what_the_server_answered(self):
            cases = (("/nobody", common.BrowserFailed, "HTTP 204"),
                     ("/gone", urllib.error.HTTPError, "404"),
                     ("/cf", common.BrowserChallenge, "HTTP 403"),
                     ("/cf_hints", common.BrowserChallenge, "HTTP 429"),
                     ("/moment", common.BrowserChallenge, "Just a moment..."),
                     ("/stall", common.BrowserTimeout, "HTTP 200"))
            for path, kind, answered in cases:
                with self.subTest(path=path):
                    with self.assertRaises(kind) as cm:
                        self.get(self.base + path, tries=1, timeout=2, backoff=0)
                    text = str(cm.exception)
                    self.assertNotIn("\n", text)
                    self.assertNotIn("Call log", text)
                    self.assertIn(answered, text)

        def test_a_challenge_title_fails_at_once(self):
            with self.assertRaises(common.BrowserChallenge) as cm:
                self.get(self.base + "/moment", backoff=0)
            self.assertEqual(self.paths(), ["/moment"])
            self.assertIn("Just a moment...", str(cm.exception))

        def test_a_challenge_is_recorded_for_the_site_that_met_it(self):
            with self.assertRaises(common.BrowserChallenge):
                with common.reading("met"):
                    self.get(self.base + "/moment", backoff=0)
            self.assertIn("Just a moment...", common.take_challenge("met") or "")
            self.assertIsNone(common.take_challenge("met"))

        def test_an_http_error_is_retried_and_raised_as_fetch_raises_it(self):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self.get(self.base + "/gone", tries=2, backoff=0)
            self.assertEqual(cm.exception.code, 404)
            self.assertEqual(self.paths(), ["/gone", "/gone"])

        def test_an_allowed_redirect_is_followed(self):
            self.assertEqual(self.get(self.base + "/hop"), PAGE % b"/target")
            self.assertEqual(self.paths(), ["/hop", "/target"])

        def test_every_request_a_hop_included_carries_the_leffavuoro_agent(self):
            Handler.hints.clear()
            self.get(self.base + "/hop")
            self.assertEqual(Handler.log, [("/hop", common.UA), ("/target", common.UA)])
            truth = {"Darwin": '"macOS"', "Linux": '"Linux"',
                     "Windows": '"Windows"'}[platform.system()]
            for brands, platform_hint in Handler.hints:
                self.assertIn('"HeadlessChrome"', brands or "")
                self.assertIn(platform_hint, (None, truth))

        def test_a_redirect_hop_is_refused_before_it_is_sent(self):
            real = common._hop_allowed
            common._hop_allowed = lambda frm, to: frm is None or not to.endswith("/target")
            try:
                with self.assertRaises(common.DowngradeRefused):
                    self.get(self.base + "/hop", backoff=0)
            finally:
                common._hop_allowed = real
            self.assertEqual(self.paths(), ["/hop"])

        def test_a_host_another_site_holds_is_not_requested(self):
            wait = common.HOST_CLAIM_WAIT
            common.HOST_CLAIM_WAIT = 0.1
            common._host_owner[self.host] = "other"
            try:
                with self.assertRaises(common.HostBusy):
                    with common.reading("this"):
                        self.get(self.base + "/list", backoff=0)
            finally:
                common.HOST_CLAIM_WAIT = wait
                common.reset_accounting()
            self.assertEqual(self.paths(), [])

        def test_a_body_that_stalls_ends_within_the_timeout(self):
            started = time.monotonic()
            with self.assertRaises(common.BrowserTimeout) as cm:
                self.get(self.base + "/stall", tries=1, timeout=2)
            self.assertLess(time.monotonic() - started, 6)
            self.assertIn("did not arrive within 2s", str(cm.exception))
            # The session reads the next page normally.
            self.assertEqual(self.get(self.base + "/list"), PAGE % b"/list")

        def test_a_chunked_body_past_the_cap_is_refused_once(self):
            Handler.chunks = 0
            with self.assertRaises(common.BodyTooLarge) as cm:
                self.get(self.base + "/chunked", max_bytes=1000, backoff=0)
            self.assertIn("1000-byte cap", str(cm.exception))
            self.assertEqual(self.paths(), ["/chunked"], "never retried")
            # Measured 2026-11-29 on loopback, ten runs: Chromium reports body bytes in
            # batches and the first was 1,048,576 B every time, so the page closed at that
            # count; the server had written 5.2 to 7.9 MB into its socket and Chromium's
            # read-ahead by then. Bounded here at 2 MiB reported and 16 MiB written.
            reported = int(re.search(r"\((\d+)\+ bytes", str(cm.exception)).group(1))
            self.assertLessEqual(reported, 2 * 1024 * 1024)
            self.assertLess(Handler.chunks * 65536, 16 * 1024 * 1024)
            self.assertEqual(self.get(self.base + "/list"), PAGE % b"/list")

        def test_a_body_past_the_cap_is_refused(self):
            with self.assertRaises(common.BodyTooLarge):
                self.get(self.base + "/big", max_bytes=1000, backoff=0)

    class SessionSequenceTest(unittest.TestCase):
        """Sites read one after another in one process, as run.py reads a front's group."""

        def test_two_good_sites_then_a_challenge_then_a_good_one(self):
            srv = _harness.start(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler))
            self.addCleanup(_harness.stop, srv)
            base = f"http://127.0.0.1:{srv.server_port}"
            got = []
            for path in ("/list", "/film/1", "/cf_hints", "/target"):
                with common.browser_session() as get:
                    try:
                        get(base + path, backoff=0)
                        got.append("ok")
                    except Exception as e:
                        got.append(type(e).__name__)
            self.assertEqual(got, ["ok", "ok", "BrowserChallenge", "ok"])

    class SessionCloseTest(unittest.TestCase):

        def test_the_session_closes_its_browser_when_the_site_fails(self):
            srv = _harness.start(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler))
            try:
                with self.assertRaises(common.BrowserChallenge):
                    with common.browser_session() as get:
                        browser = get.context.browser
                        get(f"http://127.0.0.1:{srv.server_port}/cf")
                self.assertFalse(browser.is_connected())
            finally:
                _harness.stop(srv)


if __name__ == "__main__":
    unittest.main()
