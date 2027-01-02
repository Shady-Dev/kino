"""Riviera's screening language, read off the ticket page the price pass fetches (2026-09-23).

The page states the audio and the subtitles on two lines, in capitalised Finnish names and
once in English ("Kieli: Spanish" on Autofiktio). A line is published only when every
word in it names a language; a missing subtitle line says nothing, not "none". Probe:
docs/research/screening-language-sources.md. Through fetch_site so the wiring is covered.
"""
import json
import pathlib
import re
import tempfile
import unittest
from unittest import mock

import _ctx
import common
import prices
import riviera
from test_riviera_links import TICKETS, button, item, listing
from test_riviera_prices import NOW, ORDINARY, price_page

HTML = (_ctx.ROOT / "index.html").read_text(encoding="utf-8")


def lines(audio=None, subs=None):
    """The two lines as the page prints them; None leaves a line out."""
    out = ""
    if audio is not None:
        out += f'<p class="spokenLanguage"> Kieli: <b>{audio}</b> </p>'
    if subs is not None:
        out += f'<p class="showSubtitles"> Tekstitys : <b>{subs}</b> </p>'
    return out


class ScreeningLanguageTest(unittest.TestCase):
    def test_the_shapes_read_on_the_day(self):
        cases = {("Suomi", "Englanti"): "FI-A, EN-S",
                 ("Englanti", "Suomi, Ruotsi"): "EN-A, FI-S, SV-S",
                 ("Spanish", "Suomi, Ruotsi"): "ES-A, FI-S, SV-S",
                 ("Suomi", None): "FI-A",
                 ("Englanti", None): "EN-A"}
        for (a, s), want in cases.items():
            with self.subTest(audio=a, subs=s):
                self.assertEqual(riviera.screening_language(lines(a, s)), want)

    def test_a_line_that_names_anything_else_says_nothing(self):
        self.assertEqual(riviera.screening_language(lines("Alkuperäinen", "Suomi")), "FI-S")
        self.assertEqual(riviera.screening_language(lines("Suomi, Klingon", "Suomi")), "FI-S")
        self.assertEqual(riviera.screening_language(lines("Suomi", "-")), "FI-A")
        self.assertEqual(riviera.screening_language(lines("", "")), "")
        self.assertEqual(riviera.screening_language("<html>no lines</html>"), "")
        self.assertEqual(riviera.screening_language(None), "")

    def test_two_audio_languages_joined_by_ja(self):
        self.assertEqual(riviera.screening_language(lines("Suomi ja ruotsi")), "FI-A, SV-A")

    def test_the_english_names_are_the_client_s(self):
        """Any language the client can name in English, the page can too."""
        block = re.search(r"const LN = \{(.*?)\n  \};", HTML, re.S).group(1)
        en = dict(re.findall(r"([A-Z]{2}):'([^']*)'",
                             re.search(r"\ben:\{(.*?)\}", block, re.S).group(1)))
        self.assertEqual(riviera.EN_NAMES, {name.lower(): code for code, name in en.items()})


class FetchSiteLanguageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "prices-riviera.json"

    def run_site(self, pages, fail=()):
        page = listing(item("Odyssey", "Ma 14.9.2026", "18:00", "Kallio, Sali 1", button(1)),
                       item("Odyssey", "Ti 15.9.2026", "20:00", "Kallio, Sali 1", button(2)))

        def fake(url, headers=None, data=None, **kw):
            if data is not None:
                return json.dumps({"success": True, "data": {"movies": page}}).encode()
            sid = url.rsplit("/", 1)[1]
            if sid in fail:
                raise OSError("boom")
            return pages[sid].encode()

        with mock.patch.object(riviera, "fetch", fake), mock.patch.object(prices, "fetch", fake), \
             mock.patch.object(prices.time, "sleep"):
            out = riviera.fetch_site(riviera.SITE, price_sleep=0, prices_path=self.path, now=NOW)
        return sorted((s for v in out.values() for s in v), key=lambda s: s["start"])

    def test_each_screening_carries_its_page_s_language_and_price(self):
        shows = self.run_site({
            "1": price_page([(ORDINARY, "20,00 €")]).replace("</body>", lines("Englanti", "Suomi, Ruotsi") + "</body>"),
            "2": price_page([(ORDINARY, "22,00 €")]).replace("</body>", lines("Englanti") + "</body>")})
        self.assertEqual([(s["price"], s["lang"]) for s in shows],
                         [("20€", "EN-A, FI-S, SV-S"), ("22€", "EN-A")])
        cache = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(cache["1"]["fields"], {"lang": "EN-A, FI-S, SV-S"})

    def test_a_page_without_the_lines_keeps_its_price_and_no_language(self):
        shows = self.run_site({"1": price_page([(ORDINARY, "20,00 €")]),
                               "2": price_page([(ORDINARY, "22,00 €")])})
        self.assertEqual([(s["price"], s["lang"]) for s in shows], [("20€", ""), ("22€", "")])

    def test_a_failed_page_leaves_the_screening_whole(self):
        shows = self.run_site({"2": price_page([(ORDINARY, "22,00 €")]) + lines("Suomi")},
                              fail=("1",))
        self.assertEqual(len(shows), 2)
        self.assertEqual([(s["price"], s["lang"]) for s in shows], [("", ""), ("22€", "FI-A")])

class FilmPageLanguageTest(unittest.TestCase):
    """Ticket pages refused by robots.txt: the language comes from the film's own page."""
    FILTER = ('<select name="select-movie" id="" class="select-movie p-4">'
              '<option selected value="">Kaikki elokuvat</option>'
              '<option value="32323" >Odyssey</option><option value="9" >Tom &amp; Jerry</option>'
              '<option value="5" >Twice</option><option value="6" >Twice</option></select>')
    FILM = ("<table><tr>\n<th>Kieli</th>\n  <td>{}</td></tr><tr><th>Tekstitys</th>\n"
            "<td>{}</td></tr></table>")

    def run_site(self, films, saved=None):
        page = listing(item("Odyssey", "Ma 14.9.2026", "18:00", "Kallio, Sali 1", button(1)),
                       item("Odyssey", "Ti 15.9.2026", "20:00", "Kallio, Sali 1", button(2)),
                       item("Tom &amp; Jerry", "Ke 16.9.2026", "20:00", "Kallio, Sali 1", button(3)),
                       item("Twice", "To 17.9.2026", "20:00", "Kallio, Sali 1", button(4)))
        gets = []

        def fake(url, headers=None, data=None, **kw):
            if data is not None:
                return json.dumps({"success": True, "data": {"movies": page}}).encode()
            gets.append(url)
            if "tickets." in url:
                raise common.RobotsRefused("robots.txt says no")
            return (self.FILTER if url.endswith("/elokuvat/")
                    else films[url.split("/Event/")[1]]).encode()
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "prices-riviera.json"
            path.write_text(json.dumps(saved or {}))
            with mock.patch.object(riviera, "fetch", fake), \
                 mock.patch.object(prices.time, "sleep"):
                out = riviera.fetch_site(riviera.SITE, prices_path=path, now=NOW)
        return sorted((s for v in out.values() for s in v), key=lambda s: s["start"]), gets

    def test_a_saved_answer_stays_and_the_rest_take_the_film_s_language(self):
        shows, gets = self.run_site(
            {"32323/": self.FILM.format("suomi", "englanti"),
             "9/": self.FILM.format("englanti", "suomi, ruotsi")},
            {"1": {"price": "20€", "at": "2026-09-01T00:00:00+00:00",
                   "fields": {"lang": "FI-A"}}})
        self.assertEqual([(s["price"], s["lang"]) for s in shows],
                         [("20€", "FI-A"), ("", "FI-A, EN-S"), ("", "EN-A, FI-S, SV-S"),
                          ("", "")])
        self.assertEqual(len([g for g in gets if "tickets." in g]), 1)
        self.assertEqual(len([g for g in gets if "/Event/" in g]), 2, "one page per film")

    def test_a_film_page_that_cannot_be_read_leaves_the_schedule_whole(self):
        shows, _ = self.run_site({})
        self.assertEqual([s["lang"] for s in shows], [""] * 4)

    def test_a_value_that_is_no_language_says_nothing(self):
        self.assertEqual(riviera.film_page_language(self.FILM.format("suomi", "No Subtitles")),
                         "FI-A")
        self.assertEqual(riviera.film_page_language("<th>Kesto</th><td>1h</td>"), "")


if __name__ == "__main__":
    unittest.main()
