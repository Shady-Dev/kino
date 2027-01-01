"""No run of either half sends a request to a parked provider's hosts.

The maintainer's requirement of 2026-12-12: "make sure there are no runs to those websites
from cloud or local". Both halves run here with the real registry and modules, every
request recorded at urllib's opener and at the browser route, and every one failing at
once. Posters are held in test_mirror_posters.py.
"""
import contextlib
import importlib
import io
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import _ctx                                                # noqa: F401
import common
import registry
import run
import run_cloud


def bare(host):
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def hosts_of_provider(p):
    """Every host the registry and the site entry name, with and without `www.`."""
    mod = importlib.import_module(p["module"])
    site = next(s for s in mod.SITES if s.get("provider") == p["id"])
    names = set(run.hosts_of(site)) | {p["host"]} | set(p.get("links") or ())
    names |= {urlsplit(u).netloc for u in (site.get("site"), p.get("site")) if u}
    return {h for n in names if n for h in (bare(n), "www." + bare(n))}


class ParkedRequestTest(unittest.TestCase):

    def setUp(self):
        self.seen, lock = [], threading.Lock()

        def record(url):
            with lock:
                self.seen.append(urlsplit(url).netloc.lower())

        def fake_open(opener, req, data=None, timeout=None):
            record(req.full_url if hasattr(req, "full_url") else req)
            raise urllib.error.URLError("stubbed")

        @contextlib.contextmanager
        def fake_session(*a, **k):
            def pages(url, *a, **k):
                record(url)
                raise common.BrowserFailed(f"{url}: stubbed")
            yield pages

        for name in registry.modules():                     # before the patch below looks
            importlib.import_module(name)
        patches = [(urllib.request.OpenerDirector, "open", fake_open),
                   (time, "sleep", lambda s: None)]
        patches += [(m, "browser_session", fake_session) for m in list(sys.modules.values())
                    if getattr(m, "browser_session", None) is common.browser_session]
        for owner, name, value in patches:
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.addCleanup(setattr, run, "OUT", run.OUT)
        run.OUT = self.root / "data"
        run.OUT.mkdir()

    def run_halves(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            run_cloud.main(["--where", "cloud", "--logs", str(self.root / "logs")])
            for name in registry.modules("local"):
                run.main([name, "--half", "local"])
        self.assertTrue(self.seen, "the stubbed run sent nothing at all, so it proves nothing")

    def parked_hosts(self):
        return set().union(*(hosts_of_provider(p) for p in registry.PROVIDERS
                             if p.get("parked")))

    def test_no_request_reaches_a_parked_provider(self):
        hosts = self.parked_hosts()
        for host in ("kotkanleffat.fi", "kinojuha.fi", "biovuoksi.fi", "haapamaenelokuvat.fi"):
            self.assertIn(host, hosts)
        self.run_halves()
        self.assertEqual(sorted(set(self.seen) & hosts), [])

    def test_the_check_sees_a_site_that_is_not_parked(self):
        """Kotkan Leffat unparked in this test's copy of the registry is requested."""
        by_id = registry.by_id
        self.addCleanup(setattr, registry, "by_id", by_id)
        registry.by_id = lambda pid: ({k: v for k, v in by_id(pid).items() if k != "parked"}
                                      if pid == "kotkanleffat" else by_id(pid))
        self.run_halves()
        self.assertIn("kotkanleffat.fi", {bare(h) for h in self.seen})


if __name__ == "__main__":
    unittest.main()
