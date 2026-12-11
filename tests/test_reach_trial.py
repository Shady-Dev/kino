"""reach_trial.py: one request per candidate per cloud run, recorded and never a failure.

The trial asks whether a GitHub runner can read sites that run on the local half. Its line
is only worth something if the request is the adapter's own first one, if it is exactly one
request, and if the answer is classified on what urllib actually hands back, which is why
the outcomes are read off a real local HTTP server rather than a mock.
"""
import contextlib
import datetime
import http.server
import inspect
import io
import pathlib
import subprocess
import tempfile
import threading
import unittest

import _ctx                                                # noqa: F401
import check_runs
import common
import reach_trial
import registry
import test_cloud_pool as C
import test_run_pool as P

TODAY = datetime.date(2026, 11, 29)


class _Stop(BaseException):
    """Ends an adapter at its first request. A BaseException, so no adapter's own
    `except Exception` around a fetch can swallow it."""


def first_request(mod, site):
    """The adapter's first request as (url, headers, data), without sending it."""
    seen = []

    def record(url, headers=None, data=None, **kw):
        seen.append((url, dict(headers or {}), data))
        raise _Stop

    saved = [(common, "fetch", common.fetch)]
    if hasattr(mod, "fetch"):
        saved.append((mod, "fetch", mod.fetch))
    for owner, name, _ in saved:
        setattr(owner, name, record)
    try:
        kw = {"today": TODAY} if "today" in inspect.signature(mod.fetch_site).parameters else {}
        with contextlib.suppress(_Stop):
            mod.fetch_site(site, **kw)
    finally:
        for owner, name, value in saved:
            setattr(owner, name, value)
    return seen[0] if seen else None


class AdapterRequestTest(unittest.TestCase):
    """The trial reads what the adapter reads first, on the live registry and SITES."""

    def test_every_candidate_builds_on_the_local_half(self):
        trial = reach_trial.Trial(today=TODAY)
        self.assertEqual(trial.skipped, [])
        self.assertEqual([p.pid for p in trial.probes], list(reach_trial.CANDIDATES))
        self.assertGreaterEqual(len(trial.probes), 2)

    def test_each_probe_is_the_adapters_own_first_request(self):
        for probe in reach_trial.Trial(today=TODAY).probes:
            with self.subTest(probe.pid):
                mod = __import__(registry.by_id(probe.pid)["module"])
                got = first_request(mod, probe.site)
                r = probe.request
                self.assertEqual(got, (r.url, r.headers, r.data))

    def test_a_candidate_off_the_local_half_is_skipped_without_a_request(self):
        cloud = next(p["id"] for p in registry.PROVIDERS if p.get("where") == "cloud")
        trial = reach_trial.Trial((cloud, reach_trial.CANDIDATES[0]), today=TODAY)
        self.assertEqual([p.pid for p in trial.probes], [reach_trial.CANDIDATES[0]])
        self.assertEqual(trial.skipped, [f"{cloud} skipped not-a-live-local-site"])

    def test_a_parked_local_candidate_is_skipped_without_a_request(self):
        parked = next(p["id"] for p in registry.PROVIDERS
                      if p.get("where") == "local" and p.get("parked"))
        trial = reach_trial.Trial((parked, reach_trial.CANDIDATES[0]), today=TODAY)
        self.assertEqual([p.pid for p in trial.probes], [reach_trial.CANDIDATES[0]])
        self.assertEqual(trial.skipped, [f"{parked} skipped not-a-live-local-site"])

    def test_only_the_cloud_half_reads_candidates(self):
        self.assertTrue(reach_trial.trial_for("cloud").probes)
        for half in ("local", "all"):
            self.assertEqual(reach_trial.trial_for(half).probes, [])


class Answers(http.server.BaseHTTPRequestHandler):
    """One fixed answer per path, and a count of every request it was sent."""
    protocol_version = "HTTP/1.1"
    ROUTES = {
        "/ok": (200, {}, b"<div>MARK</div>"),
        "/shell": (200, {}, b"<meta http-equiv=refresh>"),
        "/cf": (403, {"cf-mitigated": "challenge"}, b"Just a moment"),
        "/sg": (202, {"SG-Captcha": "challenge"}, b"<meta>"),
        "/moved": (302, {"Location": "/ok"}, b""),
        "/down": (503, {}, b""),
    }
    SERVERS = {"/cf": "cloudflare", "/odd": "Weird Name/1.0 <x>"}

    def version_string(self):
        return self.SERVERS.get(self.path.split("?")[0], "test")

    def answer(self, body_in=b""):
        path = self.path.split("?")[0]
        with self.server.lock:
            self.server.hits.append((path, self.command, body_in))
        code, headers, body = self.ROUTES.get(path, (200, {}, b"MARK"))
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.answer(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    def log_message(self, *a):
        pass


def serve(test):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
    srv.daemon_threads, srv.lock, srv.hits = True, threading.Lock(), []
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return srv, f"127.0.0.1:{srv.server_address[1]}"


def probe(netloc, path, pid="cand", marker=lambda p: "MARK" in p, data=None):
    req = reach_trial.Request(f"http://{netloc}{path}", {"user-agent": common.UA}, data, 5,
                              marker)
    return reach_trial.Probe(pid, {"base": f"http://{netloc}"}, req, [netloc])


class OneAnswerTest(unittest.TestCase):
    """`common.one_answer`, the trial's one request: never retried, never followed, and
    the host claimed like any read."""

    def setUp(self):
        common.reset_accounting()
        self.addCleanup(common.reset_accounting)
        self.srv, self.netloc = serve(self)

    def answer(self, path):
        with contextlib.redirect_stdout(io.StringIO()):
            return common.one_answer(f"http://{self.netloc}{path}")

    def hits(self, path):
        return [h for h in self.srv.hits if h[0] == path]

    def test_a_200_returns_its_status_and_body(self):
        a = self.answer("/ok")
        self.assertEqual((a.status, a.body), (200, b"<div>MARK</div>"))

    def test_a_redirect_is_the_answer_and_is_not_followed(self):
        a = self.answer("/moved")
        self.assertEqual((a.status, a.headers.get("Location")), (302, "/ok"))
        self.assertEqual((len(self.hits("/moved")), self.hits("/ok")), (1, []))

    def test_a_refusal_is_returned_after_one_request(self):
        for path, code in (("/down", 503), ("/cf", 403), ("/sg", 202)):
            with self.subTest(path=path):
                self.assertEqual(self.answer(path).status, code)
                self.assertEqual(len(self.hits(path)), 1)

    def test_a_host_another_site_holds_is_not_requested(self):
        wait = common.HOST_CLAIM_WAIT
        common.HOST_CLAIM_WAIT = 0.1
        self.addCleanup(setattr, common, "HOST_CLAIM_WAIT", wait)
        common._host_owner[self.netloc] = "other"
        with self.assertRaises(common.HostBusy):
            with common.reading("trial"):
                self.answer("/ok")
        self.assertEqual(self.srv.hits, [])


class ProbeOutcomeTest(unittest.TestCase):
    def setUp(self):
        common.reset_accounting()
        self.addCleanup(common.reset_accounting)
        self.srv, self.netloc = serve(self)

    def outcome(self, path, **kw):
        quiet = io.StringIO()
        with contextlib.redirect_stdout(quiet):
            line = probe(self.netloc, path, **kw).read()
        stamp, pid, rest = line.split(" ", 2)
        datetime.datetime.fromisoformat(stamp)
        self.assertEqual(pid, "cand")
        return rest

    def hits(self, path):
        return [h for h in self.srv.hits if h[0] == path]

    def test_a_200_with_the_marker_is_ok(self):
        self.assertEqual(self.outcome("/ok"), "ok")

    def test_a_200_without_the_marker_is_a_refusal_that_says_so(self):
        self.assertEqual(self.outcome("/shell"),
                         "refused status=200 marker=absent server=test cf-mitigated=- "
                         "sg-captcha=-")

    def test_a_marker_that_raises_counts_as_absent(self):
        self.assertIn("marker=absent", self.outcome("/ok", marker=lambda p: 1 / 0))

    def test_a_cloudflare_challenge_names_its_layer(self):
        self.assertEqual(self.outcome("/cf"),
                         "refused status=403 server=cloudflare cf-mitigated=challenge "
                         "sg-captcha=-")

    def test_a_2xx_challenge_is_not_read_as_ok(self):
        # SiteGround's answer to a refused address is a 202 with the body of a shell.
        self.assertEqual(self.outcome("/sg"),
                         "refused status=202 server=test cf-mitigated=- sg-captcha=challenge")

    def test_a_redirect_is_recorded_and_not_followed(self):
        # Its own outcome: a moved path is neither a refusal nor a read of the page.
        self.assertEqual(self.outcome("/moved"),
                         "redirected status=302 to=same-host server=test")
        self.assertEqual(len(self.hits("/moved")), 1)
        self.assertEqual(self.hits("/ok"), [])

    def test_a_refusal_is_asked_once_and_never_retried(self):
        for path in ("/down", "/cf"):
            self.assertTrue(self.outcome(path).startswith("refused "))
            self.assertEqual(len(self.hits(path)), 1, path)

    def test_a_header_value_becomes_one_token(self):
        self.assertIn("server=Weird_Name/1.0__x_ ", self.outcome("/odd", marker=lambda p: 0))

    def test_a_post_sends_the_adapters_body(self):
        self.assertEqual(self.outcome("/ok", data=b"getShowtimesMovies=2026-11-29"), "ok")
        self.assertEqual(self.hits("/ok"), [("/ok", "POST", b"getShowtimesMovies=2026-11-29")])

    def test_an_unreachable_host_is_an_error_with_its_type(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Answers)
        netloc = f"127.0.0.1:{srv.server_address[1]}"
        srv.server_close()
        quiet = io.StringIO()
        with contextlib.redirect_stdout(quiet):
            line = probe(netloc, "/ok").read()
        self.assertTrue(line.endswith(" cand error URLError(ConnectionRefusedError)"), line)


class PooledRunTest(C.CloudTestCase):
    """The trial inside a whole coordinator run: grouped like a site, never a failure."""

    def run_with(self, probes, sites):
        trial = reach_trial.Trial(())
        trial.candidates, trial.probes = tuple(p.pid for p in probes), probes
        saved = reach_trial.trial_for
        reach_trial.trial_for = lambda half, fold=None: trial
        self.addCleanup(lambda: setattr(reach_trial, "trial_for", saved))
        return self.cloud([C.module("mod_a", *sites)], workers=8)

    def test_a_probe_on_a_sites_host_follows_it_and_a_refusal_fails_nothing(self):
        h = self.hosts(2, delay=0.2)
        srv, netloc = serve(self)
        # Short enough that a probe raced against the site would be refused its host
        # rather than wait for it: only the grouping can put it after the site.
        saved = common.HOST_CLAIM_WAIT
        common.HOST_CLAIM_WAIT = 0.01
        self.addCleanup(lambda: setattr(common, "HOST_CLAIM_WAIT", saved))
        shared = h.servers[0].netloc
        probes = [probe(shared, "/cand_a/listing", pid="cand_a", marker=lambda p: p == "ok"),
                  probe(netloc, "/cf", pid="cand_b")]
        code, logs = self.run_with(probes, [P.site("a_one", h.base(0)),
                                            P.site("a_two", h.base(1))])
        self.assertEqual(code, 0)
        site_spans, probe_spans = h.spans("a_one"), h.spans("cand_a")
        self.assertEqual(len(probe_spans), 1)
        self.assertGreaterEqual(probe_spans[0][0], max(b for _, b in site_spans))

        trial = (self.logs / reach_trial.LOG_NAME).read_text(encoding="utf-8")
        lines = [l.split(" ", 1)[1] for l in trial.splitlines() if not l.startswith("#")]
        self.assertEqual(lines, ["cand_a ok", "cand_b refused status=403 server=cloudflare "
                                 "cf-mitigated=challenge sg-captcha=-"])
        self.assertIn("[cloud] reach trial: 2 candidate(s), 2 read", logs["cloud"])
        for name, text in logs.items():
            self.assertNotIn("cand_", text if name != "cloud" else "", name)
            self.assertNotIn("[http] 403", text, name)
        self.assertFalse([p for p in self.out.rglob("*cand*")])
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(check_runs.main(["--dir", str(self.logs)]), 0)

    def test_no_candidates_means_no_request_and_no_log(self):
        h = self.hosts(2)
        code, _ = self.run_with([], [P.site("a_one", h.base(0)), P.site("a_two", h.base(1))])
        self.assertEqual(code, 0)
        self.assertFalse((self.logs / reach_trial.LOG_NAME).exists())
        self.assertEqual({path.split("/")[1] for _, path, _, _ in h.log}, {"a_one", "a_two"})


class CheckRunsBoundaryTest(unittest.TestCase):
    def test_the_trial_log_is_not_a_run_log(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "run-x.log").write_text("exit=0\n", encoding="utf-8")
            (pathlib.Path(d) / reach_trial.LOG_NAME).write_text(
                "2026-11-29T12:00:00+00:00 engel refused status=403 server=- "
                "cf-mitigated=- sg-captcha=-\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(check_runs.main(["--dir", d]), 0)


V1 = """# reach trial
2026-11-29T02:31:05+00:00 engel ok
2026-11-29T02:31:06+00:00 regina refused status=202 server=nginx cf-mitigated=- sg-captcha=challenge
"""
V2 = """# reach trial
2026-11-29T06:31:05+00:00 engel error URLError(TimeoutError)
2026-11-29T06:31:06+00:00 regina ok
2026-11-29T06:31:07+00:00 heureka skipped not-reached
2026-11-29T06:31:08+00:00 kinohuovi redirected status=301 to=same-host server=nginx
"""


class TallyTest(unittest.TestCase):
    def test_counts_each_reading_once_across_versions(self):
        rows = reach_trial.readings([V1, V2, V2])
        t = reach_trial.tally(rows)
        self.assertEqual({k: t["engel"][k] for k in ("reads", "ok", "refused", "error")},
                         {"reads": 2, "ok": 1, "refused": 0, "error": 1})
        self.assertEqual({k: t["regina"][k] for k in ("reads", "ok", "refused")},
                         {"reads": 2, "ok": 1, "refused": 1})
        self.assertEqual(t["regina"]["notes"],
                         ["2026-11-29T02:31 refused status=202 server=nginx cf-mitigated=- "
                          "sg-captcha=challenge"])
        self.assertEqual((t["heureka"]["reads"], t["heureka"]["skipped"]), (0, 1))
        self.assertEqual({k: t["kinohuovi"][k] for k in ("reads", "ok", "redirected",
                                                         "refused")},
                         {"reads": 1, "ok": 0, "redirected": 1, "refused": 0})

    def test_reads_the_committed_history(self):
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d)

            def git(*a):
                subprocess.run(["git", "-C", d, *a], check=True, capture_output=True)
            git("init", "-q")
            git("config", "user.name", "t")
            git("config", "user.email", "t" + "@" + "example.invalid")
            log = repo / "logs" / reach_trial.LOG_NAME
            log.parent.mkdir()
            for text in (V1, V2):
                log.write_text(text, encoding="utf-8")
                git("add", "-A")
                git("commit", "-q", "-m", "run")
            log.write_text(V1.replace("ok", "error X"), encoding="utf-8")  # not committed
            texts, shallow = reach_trial.history(log)
            self.assertEqual((texts, shallow), ([V1, V2], False))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(reach_trial.main(["--tally", "--file", str(log)]), 0)
            text = out.getvalue()
            self.assertIn("2 committed version(s), 2 run(s) with a reading", text)
            self.assertRegex(text, r"(?m)^engel\s+2\s+1\s+0\s+0\s+1\s+0$")
            self.assertRegex(text, r"(?m)^regina\s+2\s+1\s+0\s+1\s+0\s+0$")
            self.assertRegex(text, r"(?m)^kinohuovi\s+1\s+0\s+1\s+0\s+0\s+0$")
            self.assertIn("    2026-11-29T02:31 refused status=202", text)


class EndTest(unittest.TestCase):
    def test_an_empty_list_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(reach_trial.Trial(()).write(d))
            self.assertEqual(list(pathlib.Path(d).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
