"""A cancelled screening says so in the list, the Ajat view and the film view, in a real
engine (2026-12-26): the label is visible, the time is struck through, the ticket takes no
click and the film view gives it no menu."""
import os
import unittest

from playwright.sync_api import expect

import _harness
import http.server
import test_client_browser as base
import test_ticket_separators as sep

AREAS = {"or-helsinki": [
    {**sep.show("or-helsinki", "orion", "Cinema Orion", "18:00", "Sali 1", "EN-A, FI-S", "2D"),
     "cancelled": True},
    sep.show("or-helsinki", "orion", "Cinema Orion", "19:30", "Sali 1", "EN-A, FI-S", "2D")]}
WORDS = {"fi": "peruttu", "sv": "inst\u00e4lld", "en": "cancelled"}


class CancelledTicket(unittest.TestCase):
    open_sheet = sep.TicketSeparators.open_sheet

    @classmethod
    def setUpClass(cls):
        saved, sep.AREAS = sep.AREAS, AREAS
        cls.addClassCleanup(setattr, sep, "AREAS", saved)
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sep.Handler)
        cls.srv.served, cls.srv.requested = [], []
        _harness.start(cls.srv)
        cls.addClassCleanup(_harness.stop, cls.srv)
        cls.origin = f"http://127.0.0.1:{cls.srv.server_port}"
        engine = os.environ.get("KINO_BROWSER_ENGINE", "chromium")
        channel = os.environ.get("KINO_BROWSER_CHANNEL") if engine == "chromium" else None
        cls.browser = getattr(_harness.playwright(), engine).launch(channel=channel or None,
                                                                    headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open(self, width, view, lang="fi"):
        ctx = self.browser.new_context(viewport={"width": width, "height": 900},
                                       timezone_id="Europe/Helsinki", locale="fi-FI",
                                       service_workers="block")
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.clock.install(time=base.FIXED)
        page.add_init_script("localStorage.setItem('kino-prefs', JSON.stringify("
                             f"{{view:'{view}', lang:'{lang}'}}))")
        page.goto(self.origin + "/index.html?area=or-helsinki")
        expect(page.locator("#main a.stub").first).to_be_visible()
        return page

    def check(self, off):
        expect(off).to_have_count(1)
        expect(off.locator(".time")).to_have_css("text-decoration-line", "line-through")
        expect(off).to_have_css("pointer-events", "none")

    def test_every_view_names_it(self):
        for width in (320, 1200):
            for lang, word in WORDS.items():
                with self.subTest(width=width, lang=lang):
                    page = self.open(width, "movies", lang)
                    off = page.locator("#main a.stub.cancelled")
                    self.check(off)
                    expect(off).to_contain_text(word)
                    self.open_sheet(page)
                    off = page.locator("#sheet a.stub.cancelled")
                    self.check(off)
                    expect(off).to_contain_text(word)
                    expect(page.locator("#sheet .tk .more")).to_have_count(1)
                    if os.environ.get("KINO_SHOT"):
                        page.screenshot(path=f"{os.environ['KINO_SHOT']}-{width}-{lang}.png")
                    page = self.open(width, "times", lang)
                    row = page.locator("#main .trow", has=page.locator("a.stub.cancelled"))
                    self.check(row.locator("a.stub"))
                    expect(row.locator("small")).to_contain_text(word)


if __name__ == "__main__":
    unittest.main()
