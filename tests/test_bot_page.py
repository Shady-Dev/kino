"""/bot/ tells a site owner who is reading their pages and how to stop it."""
import html
import re
import unittest

import _ctx
import common

PAGE = (_ctx.ROOT / "bot" / "index.html").read_text(encoding="utf-8")


class BotPageTest(unittest.TestCase):

    def test_it_names_the_user_agent_the_pipeline_sends(self):
        self.assertIn(f"<code>{common.UA}</code>", PAGE)

    def test_it_gives_the_contact_address_and_loads_nothing_from_elsewhere(self):
        status = (_ctx.ROOT / "status" / "index.html").read_text(encoding="utf-8")
        contact = re.search(r'href="mailto:([^"]+)"', status).group(1)
        self.assertIn(contact.replace("@", "[@]"), PAGE)
        self.assertNotIn(contact, PAGE)
        self.assertEqual(re.findall(r'(?:src|href)="(?:https?:)?//(?!leffavuoro\.fi/)', PAGE), [])

    def test_it_is_the_maintainer_s_text(self):
        body = PAGE.split("<main>")[1].split("</main>")[0]
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", body)).split())
        self.assertTrue(text.startswith("Leffavuoro bot Leffavuoro brings together showtimes"))
        self.assertIn("a few times a day, one page at a time", text)


if __name__ == "__main__":
    unittest.main()
