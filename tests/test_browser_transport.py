"""The browser route's limits, held without a browser.

`tests/browser/test_browser_transport.py` drives the route in a real Chromium against a local
server. This file holds what has to stay true on the unit suite's runner, which has no
Playwright: how the browser is launched and configured, which requests it lets out, what
counts as a challenge, what happens where Playwright is missing, and that nothing under
scripts/ disguises the browser.
"""
import ast
import contextlib
import re
import sys
import types
import unittest
from unittest import mock

import _ctx
import common
import robots

SCRIPTS = _ctx.ROOT / "scripts"


class FakeCDP:
    def __init__(self):
        self.sent, self.handlers = [], {}

    def on(self, name, fn):
        self.handlers[name] = fn

    def send(self, method, params=None):
        self.sent.append((method, params))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "MAIN"}}}
        return {}


class FakeContext:
    def __init__(self, browser, kw):
        self.browser, self.kw, self.cdps = browser, kw, []

    def new_page(self):
        page = types.SimpleNamespace(closed=False)
        page.close = lambda: setattr(page, "closed", True)
        page.goto = lambda *a, **kw: self.goto(*a, **kw)
        return page

    def goto(self, *a, **kw):
        raise AssertionError("set the context's goto for a test that navigates")

    def new_cdp_session(self, page):
        self.cdps.append(FakeCDP())
        return self.cdps[-1]

    def add_init_script(self, *a, **kw):
        raise AssertionError("an init script is never added")

    def route(self, *a, **kw):
        raise AssertionError("request decisions go over Fetch, not routes")


class FakeBrowser:
    def __init__(self, kw):
        self.kw, self.contexts, self.closed = kw, [], False

    def new_context(self, **kw):
        self.contexts.append(FakeContext(self, kw))
        return self.contexts[-1]

    def close(self):
        self.closed = True


class FakePlaywright:
    launched = []

    def __init__(self):
        self.chromium = types.SimpleNamespace(launch=self._launch)

    def _launch(self, **kw):
        FakePlaywright.launched.append(FakeBrowser(kw))
        return FakePlaywright.launched[-1]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@contextlib.contextmanager
def fake_playwright():
    FakePlaywright.launched = []
    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = FakePlaywright
    pkg = types.ModuleType("playwright")
    saved = {k: sys.modules.get(k) for k in ("playwright", "playwright.sync_api")}
    sys.modules.update({"playwright": pkg, "playwright.sync_api": mod})
    try:
        yield FakePlaywright
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


@contextlib.contextmanager
def no_playwright():
    saved = {k: sys.modules.get(k) for k in ("playwright", "playwright.sync_api")}
    sys.modules.update({"playwright": None, "playwright.sync_api": None})
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def event(url, rtype="Document", frame="MAIN", request_headers=None, **extra):
    return {"requestId": "r1", "request": {"url": url, "headers": request_headers or {}},
            "resourceType": rtype, "frameId": frame, **extra}


class LaunchTest(unittest.TestCase):

    def session(self):
        with fake_playwright() as fp:
            with common.browser_session() as pages:
                return fp.launched[0], pages

    def test_chromium_is_launched_headless_with_no_argument(self):
        browser, _ = self.session()
        self.assertEqual(browser.kw, {"headless": True},
                         "no launch argument, ignored default or channel that changes how "
                         "the browser presents itself")
        self.assertTrue(browser.closed)

    def test_the_context_names_leffavuoro_and_runs_no_script(self):
        browser, _ = self.session()
        kw = browser.contexts[0].kw
        self.assertEqual(common.UA, "Leffavuoro/1.0 (+https://leffavuoro.fi)")
        self.assertEqual(kw["extra_http_headers"]["user-agent"], common.UA)
        self.assertIs(kw["java_script_enabled"], False)
        self.assertEqual(kw["service_workers"], "block")
        # No `user_agent` override: Playwright derives client hints from it, falsely.
        self.assertEqual(set(kw), {"java_script_enabled", "service_workers",
                                   "accept_downloads", "extra_http_headers"})
        self.assertEqual(set(kw["extra_http_headers"]), {"user-agent", "accept-language"})

    def test_every_request_is_paused_before_it_is_sent(self):
        _, pages = self.session()
        enable = [p for m, p in pages.cdp.sent if m == "Fetch.enable"][0]
        self.assertIn({"urlPattern": "*", "requestStage": "Request"}, enable["patterns"])

    def test_the_browser_is_closed_when_the_site_fails(self):
        with fake_playwright() as fp:
            with self.assertRaises(ValueError):
                with common.browser_session():
                    raise ValueError("site failed")
            self.assertTrue(fp.launched[0].closed)


class RequestDecisionTest(unittest.TestCase):

    def setUp(self):
        # The invented hosts below have a robots.txt with one rule, and are never asked.
        rules = robots.parse("User-agent: *\nDisallow: /kielletty\n")
        p = mock.patch.object(common, "robots_rules", lambda url: rules)
        p.start()
        self.addCleanup(p.stop)

    def test_a_document_robots_txt_disallows_is_not_sent(self):
        p = self.pages()
        self.assertEqual(self.decided(p, event("https://a.fi/kielletty")), ["Fetch.failRequest"])
        self.assertIsInstance(p._refused, common.RobotsRefused)
        self.assertFalse(common._retryable(p._refused))

    def pages(self):
        with fake_playwright():
            with common.browser_session() as pages:
                pass
        pages.cdp.sent.clear()
        pages._navigating = True        # as during a read
        return pages

    def decided(self, pages, ev):
        pages.cdp.sent.clear()
        pages._started = False          # each event judged as a read's first request
        pages._paused(ev)
        return [m for m, _ in pages.cdp.sent]

    def test_only_the_main_frame_document_goes_out(self):
        p = self.pages()
        self.assertEqual(self.decided(p, event("https://a.fi/x")), ["Fetch.continueRequest"])
        for ev in (event("https://a.fi/s.css", "Stylesheet"), event("https://a.fi/a.js", "Script"),
                   event("https://a.fi/i.png", "Image"),
                   event("https://www.youtube-nocookie.com/embed/x", frame="CHILD")):
            with self.subTest(url=ev["request"]["url"]):
                self.assertEqual(self.decided(p, ev), ["Fetch.failRequest"])

    def test_a_continued_document_carries_the_leffavuoro_agent(self):
        p = self.pages()
        p.cdp.sent.clear()
        p._paused(event("https://a.fi/x", request_headers={"User-Agent": "Mozilla/5.0 x",
                                                           "Accept": "text/html"}))
        [(method, params)] = p.cdp.sent
        self.assertEqual(method, "Fetch.continueRequest")
        sent = {h["name"].lower(): h["value"] for h in params["headers"]}
        self.assertEqual(sent["user-agent"], common.UA)
        self.assertEqual(sent["accept"], "text/html")
        self.assertEqual([h["name"].lower() for h in params["headers"]].count("user-agent"), 1)

    def test_only_the_asked_navigation_and_its_hops_go_out(self):
        p = self.pages()
        p._navigating = False
        self.assertEqual(self.decided(p, event("https://a.fi/x")), ["Fetch.failRequest"],
                         "no read in progress")
        p._navigating = True
        steps = [(event("https://a.fi/x"), "Fetch.continueRequest"),
                 (event("https://a.fi/y", redirectedRequestId="r0"), "Fetch.continueRequest"),
                 (event("https://a.fi/after"), "Fetch.failRequest")]
        for ev, want in steps:      # one read: the asked URL, its hop, then a refresh
            p.cdp.sent.clear()
            p._paused(ev)
            self.assertEqual([m for m, _ in p.cdp.sent], [want], ev["request"]["url"])
        # Chromium's Critical-CH restart: the same URL once more before any body arrived.
        p._started, p._restarted, p._got, p._from = True, False, 0, "https://a.fi/x"
        for want in ("Fetch.continueRequest", "Fetch.failRequest"):
            p.cdp.sent.clear()
            p._paused(event("https://a.fi/x"))
            self.assertEqual([m for m, _ in p.cdp.sent], [want], "one restart, never two")
        p._restarted, p._got = False, 100
        p.cdp.sent.clear()
        p._paused(event("https://a.fi/x"))
        self.assertEqual([m for m, _ in p.cdp.sent], ["Fetch.failRequest"],
                         "after body bytes it is a refresh, not a restart")
        p.cdp.sent.clear()
        p._paused(event("https://a.fi/after"))
        # Aborted commits nothing; BlockedByClient commits an error page over the read.
        self.assertEqual(p.cdp.sent[0][1]["errorReason"], "Aborted")
        self.assertIsNone(p._refused, "refused quietly; the read keeps its page")

    def test_a_redirect_off_https_is_failed_before_it_is_sent(self):
        p = self.pages()
        p._from = "https://a.fi/x"
        self.assertEqual(self.decided(p, event("http://a.fi/y")), ["Fetch.failRequest"])
        self.assertIsInstance(p._refused, common.DowngradeRefused)

    def test_a_document_past_the_cap_is_failed_on_its_headers(self):
        p = self.pages()
        p._limit = 100
        ev = event("https://a.fi/x", responseStatusCode=200,
                   responseHeaders=[{"name": "Content-Length", "value": "5000"}])
        self.assertEqual(self.decided(p, ev), ["Fetch.failRequest"])
        self.assertIsInstance(p._refused, common.BodyTooLarge)

    def test_a_body_streaming_past_the_cap_closes_the_page(self):
        p = self.pages()
        p._limit, p._from = 1000, "https://a.fi/x"
        received = p.cdp.handlers["Network.dataReceived"]
        received({"requestId": "r1", "dataLength": 600})
        self.assertFalse(p.page.closed)
        received({"requestId": "r1", "dataLength": 600})
        self.assertTrue(p.page.closed)
        self.assertIsInstance(p._refused, common.BodyTooLarge)
        self.assertIn("(1200+ bytes read)", str(p._refused))

    def test_hop_rule_matches_the_openers(self):
        self.assertTrue(common._hop_allowed(None, "https://a.fi/"))
        self.assertTrue(common._hop_allowed(None, "http://a.fi/"))
        self.assertFalse(common._hop_allowed(None, "file:///etc/passwd"))
        self.assertTrue(common._hop_allowed("https://a.fi/", "https://b.fi/"))
        self.assertFalse(common._hop_allowed("https://a.fi/", "http://a.fi/"))
        self.assertTrue(common._hop_allowed("http://a.fi/", "https://a.fi/"))
        self.assertFalse(common._hop_allowed("http://a.fi/", "ftp://a.fi/"))


class HandlerErrorTest(unittest.TestCase):
    """The DevTools handlers run inside Playwright's event dispatch, where an exception
    printed a traceback into the run log (review, 2026-11-29)."""

    def pages(self, raising):
        with fake_playwright():
            with common.browser_session() as pages:
                pass
        pages._closing = False

        def send(method, params=None):
            if method.startswith("Fetch."):
                raise raising
            return {}
        pages.cdp.send = send
        return pages, pages.cdp.handlers["Fetch.requestPaused"]

    def test_expected_errors_are_dropped_quietly(self):
        class TargetClosedError(Exception):
            pass
        for e in (RuntimeError("Protocol error (Fetch.continueRequest): Invalid InterceptionId."),
                  TargetClosedError("Target page, context or browser has been closed")):
            with self.subTest(e=e):
                pages, handler = self.pages(e)
                handler(event("https://a.fi/x"))
                self.assertIsNone(pages._refused)

    def test_any_other_error_fails_the_read(self):
        pages, handler = self.pages(ValueError("boom"))
        handler(event("https://a.fi/x"))
        self.assertIsInstance(pages._refused, RuntimeError)
        self.assertIn("request handling failed (ValueError: boom)", str(pages._refused))
        self.assertFalse(common._retryable(pages._refused))

    def test_after_the_session_ends_nothing_is_recorded(self):
        pages, handler = self.pages(ValueError("late"))
        pages._closing = True
        handler(event("https://a.fi/x"))
        self.assertIsNone(pages._refused)

    def test_the_session_marks_itself_closing(self):
        with fake_playwright():
            with common.browser_session() as pages:
                self.assertFalse(pages._closing)
        self.assertTrue(pages._closing)


class RetryTest(unittest.TestCase):

    def test_only_what_fetch_would_retry_is_retried(self):
        self.assertTrue(common._retryable(common.BrowserTimeout("slow")))
        self.assertTrue(common._retryable(RuntimeError("net::ERR_CONNECTION_RESET at x")))
        for e in (RuntimeError("net::ERR_BLOCKED_BY_CLIENT at x"),
                  RuntimeError("net::ERR_ABORTED at x"),
                  RuntimeError("Protocol error: Request content was evicted"),
                  common.BodyTooLarge("cap"), common.BrowserChallenge("cf"),
                  common.DowngradeRefused("http"), common.HostBusy("held")):
            with self.subTest(e=e):
                self.assertFalse(common._retryable(e))


class RetryLoopTest(unittest.TestCase):
    """The read's own loop, not just `_retryable`: what it does with each error."""

    def attempts(self, error):
        with fake_playwright():
            with common.browser_session() as pages:
                pass
        calls = []

        def goto(url, **kw):
            calls.append(url)
            raise error
        pages.context.goto = goto
        with self.assertRaises(type(error)):
            pages("https://a.fi/x", tries=3, backoff=0)
        return len(calls)

    def test_a_network_error_is_tried_three_times(self):
        self.assertEqual(self.attempts(RuntimeError("net::ERR_CONNECTION_RESET at x")), 3)

    def test_a_failure_is_one_line_and_says_no_response_came(self):
        with fake_playwright():
            with common.browser_session() as pages:
                pass

        def goto(url, **kw):
            raise RuntimeError("Page.goto: net::ERR_ABORTED at https://a.fi/x\nCall log:\n"
                               '  - navigating to "https://a.fi/x"')
        pages.context.goto = goto
        with self.assertRaises(common.BrowserFailed) as cm:
            pages("https://a.fi/x", tries=1, backoff=0)
        self.assertEqual(str(cm.exception),
                         "https://a.fi/x: the browser's navigation failed (Page.goto: "
                         "net::ERR_ABORTED at https://a.fi/x); no response arrived")

    def test_a_browser_fault_is_raised_at_once(self):
        self.assertEqual(self.attempts(
            RuntimeError("Protocol error: Request content was evicted from inspector cache")), 1)


class ChallengeTest(unittest.TestCase):

    def test_what_counts_as_a_challenge(self):
        page = "<html><title>Elokuvat - Ohjelmistossa nyt</title></html>"
        self.assertEqual(common._challenge(200, {}, page), "")
        self.assertIn("cf-mitigated", common._challenge(200, {"cf-mitigated": "challenge"}, page))
        self.assertEqual(common._challenge(403, {}, page), "HTTP 403")
        for title in ("Just a moment...", "Attention Required! | Cloudflare",
                      "One moment, please..."):
            with self.subTest(title=title):
                self.assertTrue(common._challenge(200, {}, f"<title>{title}</title>"))
        self.assertEqual(common._challenge(404, {}, page), "")


class ChallengeRecordTest(unittest.TestCase):

    def test_a_bot_check_page_is_recorded_for_the_site(self):
        with self.assertRaises(common.BotCheck):
            with common.reading("met"):
                common.bot_check(f"<title>{common.BOT_CHECK_TITLE}</title>", "https://a.fi/")
        self.assertIn("a.fi", common.take_challenge("met") or "")

    def test_nothing_is_recorded_outside_a_site(self):
        with self.assertRaises(common.BotCheck):
            common.bot_check(f"<title>{common.BOT_CHECK_TITLE}</title>", "https://a.fi/")
        self.assertEqual(common._challenged, {})


class MissingPlaywrightTest(unittest.TestCase):

    def test_the_session_says_what_is_missing(self):
        with no_playwright():
            with self.assertRaises(RuntimeError) as cm:
                with common.browser_session():
                    pass
        self.assertEqual(type(cm.exception).__name__, "BrowserMissing")
        self.assertIn("Playwright is not installed", str(cm.exception))



def code_tokens(path):
    """Every identifier, import name and non-docstring string literal in one file: what the
    code does, not what its comments and docstrings say about it."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)
            and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            yield n.id
        elif isinstance(n, ast.Attribute):
            yield n.attr
        elif isinstance(n, ast.keyword) and n.arg:
            yield n.arg
        elif isinstance(n, ast.alias):
            yield n.name
        elif isinstance(n, ast.ImportFrom) and n.module:
            yield n.module
        elif (isinstance(n, ast.Constant) and isinstance(n.value, str)
              and id(n) not in docs):
            yield n.value


# Words that would make the browser pass for something it is not, or run code in the page.
DISGUISE = ("stealth", "add_init_script", "AutomationControlled", "ignore_default_args",
            "--disable-blink-features", "navigator.webdriver", "undetected", "evaluate",
            "add_script_tag", "expose_function", "expose_binding", "set_extra_http_headers",
            "bypass_csp")

# The DevTools methods the transport may call and the events it may listen to. Anything
# else -- Emulation.setAutomationOverride, Page.addScriptToEvaluateOnNewDocument,
# Network.setUserAgentOverride, Runtime.evaluate -- fails the guard below, wherever it is
# written under scripts/.
CDP_SEND = {"Page.getFrameTree", "Network.enable", "Fetch.enable", "Fetch.continueRequest",
            "Fetch.failRequest"}
CDP_EVENTS = {"Fetch.requestPaused", "Network.dataReceived"}
CDP_DOMAINS = ("Accessibility", "Animation", "Audits", "Autofill", "BackgroundService",
               "Browser", "CacheStorage", "Cast", "CSS", "Database", "Debugger",
               "DeviceAccess", "DeviceOrientation", "DOM", "DOMDebugger", "DOMSnapshot",
               "DOMStorage", "Emulation", "EventBreakpoints", "Extensions", "FedCm", "Fetch",
               "HeadlessExperimental", "HeapProfiler", "IndexedDB", "Input", "Inspector",
               "IO", "LayerTree", "Log", "Media", "Memory", "Network", "Overlay", "Page",
               "Performance", "PerformanceTimeline", "Preload", "Profiler", "PWA", "Runtime",
               "Schema", "Security", "ServiceWorker", "Storage", "SystemInfo", "Target",
               "Tethering", "Tracing", "WebAudio", "WebAuthn")
CDP_NAME = re.compile(r"^(?:%s)\.[a-z][A-Za-z]*$" % "|".join(CDP_DOMAINS))


class NoDisguiseTest(unittest.TestCase):

    def test_nothing_under_scripts_disguises_the_browser(self):
        found = []
        for path in sorted(SCRIPTS.rglob("*.py")):
            for token in code_tokens(path):
                found += [(path.name, w) for w in DISGUISE if w.lower() in token.lower()]
        self.assertEqual(found, [])

    def test_the_scan_sees_code_and_skips_prose(self):
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            src = pathlib.Path(d) / "a.py"
            src.write_text('"""no stealth here"""\n# nor add_init_script\n'
                           'from playwright_stealth import stealth_sync\n'
                           'ctx.add_init_script("x")\nb.launch(args=["--disable-blink-features"])\n',
                           encoding="utf-8")
            hits = {w for t in code_tokens(src) for w in DISGUISE if w.lower() in t.lower()}
        self.assertEqual(hits, {"stealth", "add_init_script", "--disable-blink-features"})

    def test_only_the_allowed_devtools_methods_are_named(self):
        found = []
        for path in sorted(SCRIPTS.rglob("*.py")):
            for token in code_tokens(path):
                if CDP_NAME.match(token) and (token not in CDP_SEND | CDP_EVENTS
                                              or path.name != "common.py"):
                    found.append((path.name, token))
        self.assertEqual(found, [])

    def test_every_devtools_call_names_its_method_literally(self):
        tree = ast.parse((SCRIPTS / "providers" / "common.py").read_text(encoding="utf-8"))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr in ("send", "on")
                 and ast.unparse(n.func.value) == "self.cdp"]
        self.assertTrue(calls)
        for call in calls:
            with self.subTest(line=call.lineno):
                arg = call.args[0]
                self.assertIsInstance(arg, ast.Constant)
                allowed = CDP_SEND if call.func.attr == "send" else CDP_EVENTS
                self.assertIn(arg.value, allowed)

    def test_the_guard_sees_a_devtools_method_it_does_not_allow(self):
        for name in ("Emulation.setAutomationOverride", "Network.setUserAgentOverride",
                     "Page.addScriptToEvaluateOnNewDocument",
                     "Emulation.setScriptExecutionDisabled"):
            with self.subTest(name=name):
                self.assertTrue(CDP_NAME.match(name))
                self.assertNotIn(name, CDP_SEND | CDP_EVENTS)
        self.assertFalse(CDP_NAME.match("common.fetch"))

    def test_playwright_is_imported_only_inside_the_session(self):
        found = []
        for path in sorted(SCRIPTS.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
            for node in ast.walk(tree):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                if any(n.split(".")[0] == "playwright" for n in names):
                    fn = parents.get(node)
                    while fn is not None and not isinstance(fn, ast.FunctionDef):
                        fn = parents.get(fn)
                    found.append((path.relative_to(_ctx.ROOT).as_posix(),
                                  fn.name if fn else None))
        self.assertEqual(found, [("scripts/providers/common.py", "browser_session")])

    def test_the_only_user_agent_the_browser_is_given_is_leffavuoro(self):
        overrides, headers = [], []
        for path in sorted(SCRIPTS.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            overrides += [path.name for n in ast.walk(tree) if isinstance(n, ast.Call)
                          for k in n.keywords if k.arg == "user_agent"]
            if path.name == "common.py":
                headers = {ast.unparse(v) for n in ast.walk(tree) if isinstance(n, ast.Dict)
                           for key, v in zip(n.keys, n.values)
                           if isinstance(key, ast.Constant) and key.value == "user-agent"}
        self.assertEqual(overrides, [], "Playwright's user_agent override derives false hints")
        self.assertEqual(headers, {"UA"})


if __name__ == "__main__":
    unittest.main()
