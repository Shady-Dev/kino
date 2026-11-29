"""Reads to a front that challenged the pipeline are paced across its sites (2026-11-29).

Both browser runs that day were challenged after two eTiketti sites, about 50 to 60 requests
a minute. `run.FRONT_GAP` seconds now separate requests to a front in `run.CHALLENGE_FRONTS`,
measured from when each request goes out, across every site behind it; nothing else is
paced. Time here is a fake clock that only a sleep moves, so the waits are exact.
"""
import contextlib
import io
import unittest

import _ctx                                                # noqa: F401
import common
import run
from test_run_pool import PoolMod, PoolTestCase, site


class FakeTime:
    """`time` for common: monotonic() is a clock that only sleep() advances."""

    def __init__(self):
        self.now, self.slept = 1000.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds

    def __getattr__(self, name):
        return getattr(__import__("time"), name)


def fake_time(test):
    clock, real = FakeTime(), common.time
    common.time = clock
    test.addCleanup(setattr, common, "time", real)
    return clock


class PaceTest(unittest.TestCase):

    def setUp(self):
        self.clock = fake_time(self)
        saved = dict(common.FRONT_PACE)
        self.addCleanup(lambda: (common.FRONT_PACE.clear(), common.FRONT_PACE.update(saved),
                                 common._front_last.clear()))
        common._front_last.clear()
        common.FRONT_PACE.clear()
        common.FRONT_PACE.update({"a.fi": ("front", 5.0), "b.fi": ("front", 5.0)})

    def test_the_gap_runs_from_when_the_last_request_went_out(self):
        common._pace("https://a.fi/listing")
        self.assertEqual(self.clock.slept, [], "the first request waits for nothing")
        self.clock.now += 1.2                   # the adapter's own pause
        common._pace("https://a.fi/film")
        self.assertEqual(self.clock.slept, [3.8], "counted toward the gap, not added")
        self.clock.now += 3.0                   # a slow answer
        common._pace("https://b.fi/listing")    # the next site behind the same front
        self.assertEqual(self.clock.slept, [3.8, 2.0])
        self.clock.now += 9.0
        common._pace("https://b.fi/film")
        self.assertEqual(self.clock.slept, [3.8, 2.0], "a gap already past costs nothing")

    def test_a_host_off_the_front_is_not_paced(self):
        common._pace("https://a.fi/listing")
        for _ in range(3):
            common._pace("https://haapamaenelokuvat.fi/listing")
        self.assertEqual(self.clock.slept, [])


    def test_each_browser_attempt_is_paced(self):
        from test_browser_transport import fake_playwright
        with fake_playwright():
            with common.browser_session() as pages:
                pass

        def goto(url, **kw):
            raise RuntimeError("Page.goto: net::ERR_CONNECTION_RESET at " + url)
        pages.context.goto = goto
        with self.assertRaises(RuntimeError):
            pages("https://a.fi/listing", tries=3, backoff=0)
        self.assertEqual([s for s in self.clock.slept if s > 0], [5.0, 5.0])


class RunPaceTest(PoolTestCase):
    """Through run_sites: two sites behind a front and one off it, over the wire."""

    def test_two_sites_behind_a_front_share_one_pace_and_the_other_has_none(self):
        clock = fake_time(self)
        saved = dict(run.CHALLENGE_FRONTS)
        self.addCleanup(lambda: (run.CHALLENGE_FRONTS.clear(),
                                 run.CHALLENGE_FRONTS.update(saved),
                                 common.FRONT_PACE.clear(), common._front_last.clear()))
        h = self.hosts(3, delay=0)
        net = lambda i: h.base(i).split("//", 1)[1]
        run.CHALLENGE_FRONTS.clear()
        run.CHALLENGE_FRONTS.update({net(0): "the edge", net(1): "the edge"})
        mod = PoolMod([site("front_a", h.base(0)), site("front_b", h.base(1)),
                       site("alone", h.base(2))], requests=2)
        with contextlib.redirect_stdout(io.StringIO()):
            got = list(run.run_sites(mod, mod.SITES, "2026-11-29T12:00:00+00:00"))
        self.assertEqual([e for _, _, e in got], [None] * 3)
        # Four requests to the front, three gaps of FRONT_GAP; the site off it waits for none.
        self.assertEqual(clock.slept, [run.FRONT_GAP] * 3)
        self.assertEqual(len(h.log), 6)


if __name__ == "__main__":
    unittest.main()
