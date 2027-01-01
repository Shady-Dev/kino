"""robots.txt: read the way RFC 9309 reads it, and obeyed before anything is sent."""
import http.server
import threading
import time
import unittest
from unittest import mock

import _ctx                                                # noqa: F401
import _no_sleep as no_sleep
import common
import robots

WORDPRESS = "User-agent: *\nDisallow: /wp-admin/\nAllow: /wp-admin/admin-ajax.php\n"


def ok(text, path):
    return robots.allowed(robots.parse(text), "https://example.test" + path)[0]


class MatchTest(unittest.TestCase):
    def test_the_longest_rule_decides_and_allow_wins_a_tie(self):
        self.assertTrue(ok(WORDPRESS, "/wp-admin/admin-ajax.php"))
        self.assertFalse(ok(WORDPRESS, "/wp-admin/options.php"))
        self.assertTrue(ok(WORDPRESS, "/ohjelmisto/"))
        self.assertTrue(ok("User-agent: *\nDisallow: /a\nAllow: /a\n", "/a"))
        self.assertTrue(ok("User-agent: *\nAllow: /a\nDisallow: /a\n", "/a"))

    def test_wildcards_and_the_end_anchor(self):
        for rule, path, want in (("/*?", "/?rest_route=/x", False), ("/*?", "/wp-json/x", True),
                                 ("*.pdf", "/a/b.pdf?x=1", False), ("/*.pdf$", "/a/b.pdf", False),
                                 ("/*.pdf$", "/a/b.pdf?x=1", True), ("/a$", "/a", False),
                                 ("/a$", "/ab", True), ("/a*a$", "/a", True),
                                 ("/api/*/seatmaps", "/api/shop/fi/seatmaps/1", False),
                                 ("/api/*/seatmaps", "/api/shop/fi/shows.json", True)):
            with self.subTest(rule=rule, path=path):
                self.assertIs(ok(f"User-agent: *\nDisallow: {rule}\n", path), want)

    def test_an_empty_or_missing_rule_allows_everything(self):
        for text in ("", "User-agent: *\nDisallow:\n", "<html><p>Not: found</p></html>",
                     "Disallow: /\n"):
            with self.subTest(text=text):
                self.assertTrue(ok(text, "/ohjelmisto/"))

    def test_our_own_group_replaces_the_general_one(self):
        text = ("User-agent: GPTBot\nUser-agent: Leffavuoro\nDisallow: /a # ours\n\n"
                "User-agent: *\nDisallow: /\nCrawl-delay: 9\n")
        self.assertFalse(ok(text, "/a"))
        self.assertTrue(ok(text, "/b"))
        self.assertEqual(robots.parse(text).delay, 0)
        self.assertFalse(ok("User-agent: GPTBot\nDisallow: /b\nUser-agent: *\nDisallow: /a\n", "/a"))
        self.assertTrue(ok("User-agent: GPTBot\nDisallow: /\n", "/a"))

    def test_groups_for_the_same_agent_are_joined(self):
        text = "User-agent: *\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\nCrawl-delay: 3\n"
        self.assertFalse(ok(text, "/a"))
        self.assertFalse(ok(text, "/b"))
        self.assertEqual(robots.parse(text).delay, 3)

    def test_an_escape_and_its_letter_are_the_same_path(self):
        self.assertFalse(ok("User-agent: *\nDisallow: /n\u00e4yt\u00f6s\n", "/n%c3%a4yt%C3%B6s/1"))
        self.assertFalse(ok("User-agent: *\nDisallow: /n%c3%a4\n", "/n\u00e4yt\u00f6s"))

    def test_a_hostile_pattern_is_answered_quickly(self):
        text = "User-agent: *\nDisallow: /" + "*a" * 20000 + "b\n"
        began = time.monotonic()
        self.assertTrue(ok(text, "/" + "a" * 30000))
        self.assertLess(time.monotonic() - began, 2)


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers["User-Agent"]))
        code, body, hdrs = self.server.answers.get(self.path, (200, b"page", {}))
        self.send_response(code)
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class ObeyTest(unittest.TestCase):
    def setUp(self):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        self.srv.seen, self.srv.answers = [], {}
        threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        for name, value in (("ROBOTS_EXEMPT", {}), ("_robots", {}), ("_robots_locks", {}),
                            ("_robots_last", {})):
            p = mock.patch.object(common, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.clock = no_sleep.patch(self, common)

    def robots(self, text, code=200):
        self.srv.answers["/robots.txt"] = (code, text.encode(), {})

    def paths(self):
        return [p for p, _ in self.srv.seen]

    def test_a_disallowed_page_is_never_requested(self):
        self.robots("User-agent: *\nDisallow: /private\n")
        with self.assertRaisesRegex(common.RobotsRefused, "Disallow: /private"):
            common.fetch(self.base + "/private/x")
        self.assertEqual(self.srv.seen, [("/robots.txt", common.UA)])
        self.assertEqual(self.clock.slept, [], "a refusal is not retried")

    def test_the_file_is_read_once_for_every_page(self):
        self.robots("User-agent: *\nDisallow: /private\n")
        for p in ("/a", "/b", "/c"):
            self.assertEqual(common.fetch(self.base + p), b"page")
        self.assertEqual(self.paths(), ["/robots.txt", "/a", "/b", "/c"])

    def test_a_redirect_into_a_disallowed_page_is_not_followed(self):
        self.robots("User-agent: *\nDisallow: /private\n")
        self.srv.answers["/a"] = (302, b"", {"Location": "/private/x"})
        with self.assertRaises(common.RobotsRefused):
            common.fetch(self.base + "/a")
        self.assertEqual(self.paths(), ["/robots.txt", "/a"])

    def test_an_opener_of_an_adapter_s_own_obeys_too(self):
        self.robots("User-agent: *\nDisallow: /private\n")
        with self.assertRaises(common.RobotsRefused):
            common.fetch(self.base + "/private", opener=common.make_opener(common._Recorded()))
        with self.assertRaises(common.RobotsRefused):
            common.one_answer(self.base + "/private")
        self.assertEqual(self.paths(), ["/robots.txt"])

    def test_no_file_means_no_rules(self):
        for code in (403, 404, 410):
            with self.subTest(code=code):
                common._robots.clear()
                self.robots("no", code)
                self.assertEqual(common.fetch(self.base + "/a"), b"page")

    def test_a_file_that_redirects_elsewhere_is_no_file(self):
        self.srv.answers["/robots.txt"] = (302, b"", {"Location": "/home"})
        self.assertEqual(common.fetch(self.base + "/a"), b"page")
        self.assertEqual(self.paths(), ["/robots.txt", "/a"])

    def test_a_redirect_to_another_robots_txt_is_followed(self):
        self.srv.answers["/robots.txt"] = (301, b"", {"Location": "/fi/robots.txt"})
        self.srv.answers["/fi/robots.txt"] = (200, b"User-agent: *\nDisallow: /a\n", {})
        with self.assertRaises(common.RobotsRefused):
            common.fetch(self.base + "/a")

    def test_an_interim_answer_is_read_through(self):
        """Johku sends 103 Early Hints before the real one."""
        self.assertIn(common.InterimHTTPS, [type(h) for h in common._ROBOTS_OPENER.handlers])

    def test_a_server_error_means_nothing_is_read(self):
        for code in (429, 500, 503):
            with self.subTest(code=code):
                common._robots.clear()
                self.srv.seen.clear()
                self.robots("busy", code)
                for _ in range(2):
                    with self.assertRaisesRegex(common.RobotsRefused, f"HTTP {code}"):
                        common.fetch(self.base + "/a")
                self.assertEqual(self.paths(), ["/robots.txt"] * 3, "asked as a page is, then remembered")

    def test_a_crawl_delay_spaces_the_requests(self):
        for delay, want in ((3, 3), (600, common.CRAWL_DELAY_MAX)):
            with self.subTest(delay=delay):
                common._robots.clear()
                common._robots_last.clear()
                self.clock.slept.clear()
                self.robots(f"User-agent: *\nCrawl-delay: {delay}\n")
                common.fetch(self.base + "/a")
                self.assertEqual(self.clock.slept, [])
                common.fetch(self.base + "/b")
                self.assertEqual(len(self.clock.slept), 1)
                self.assertAlmostEqual(self.clock.slept[0], want, delta=1)

    def test_an_exempt_host_is_not_asked(self):
        with mock.patch.object(common, "ROBOTS_EXEMPT", {"127.0.0.1": "test"}):
            common.fetch(self.base + "/a")
        self.assertEqual(self.paths(), ["/a"])


if __name__ == "__main__":
    unittest.main()
