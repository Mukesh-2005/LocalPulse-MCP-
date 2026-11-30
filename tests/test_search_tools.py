import contextlib
import io
import json
import os
import re
import tempfile
import unittest

from leads import cli, queries, webview
from test_mcp_server import make_db


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.main(list(argv))
    return out.getvalue()


class SearchCommand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path, cls.ids = make_db()

    def test_search_prints_matches_without_phones_by_default(self):
        out = run_cli("--db", self.path, "search", "biryani")
        self.assertIn("1 leads match", out)
        self.assertIn("Hot Biryani House", out)
        self.assertNotIn("98765001", out)

    def test_search_filters_and_phones_on_request(self):
        out = run_cli("--db", self.path, "search", "--website", "broken", "--phones")
        self.assertIn("Broken Link Gym", out)
        self.assertIn("+919876500105", out)
        self.assertNotIn("Hot Biryani", out)

    def test_details_explains_a_non_lead(self):
        out = json.loads(run_cli("--db", self.path, "details", "Chain", "Burger"))
        self.assertFalse(out["is_lead"])
        self.assertIn("looks like a chain", out["why_not_a_lead"])

    def test_missing_database_exits_with_a_clear_message(self):
        with self.assertRaises(SystemExit) as cm:
            run_cli("--db", os.path.join(tempfile.mkdtemp(), "none.db"), "search", "x")
        self.assertIn("Database not found", str(cm.exception))


class HtmlPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path, _ = make_db()

    def build(self, *extra):
        out = os.path.join(tempfile.mkdtemp(), "leads.html")
        run_cli("--db", self.path, "html", "--out", out, *extra)
        return open(out, encoding="utf-8").read()

    def test_page_holds_the_leads_and_no_phones_by_default(self):
        page = self.build()
        self.assertIn("Hot Biryani House", page)
        self.assertIn("Phone numbers are not included", page)
        self.assertNotIn("+9198765", page)
        self.assertIn("PHONES = false", page)

    def test_phones_only_when_asked(self):
        page = self.build("--phones")
        self.assertIn("+919876500102", page)
        self.assertIn("keep private", page)

    def test_data_cannot_break_out_of_the_script_tag(self):
        evil = [{"rank": 1, "score": 50, "name": "</script><script>alert(1)</script>", "category": "x",
                 "address": None, "website": "no website found", "why": ["a"], "map": "https://x"}]
        page = webview.build_html(evil, "now")
        data = re.search(r'<script id="d" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertNotIn("<", data)
        self.assertEqual(json.loads(data)[0]["name"], "</script><script>alert(1)</script>")
        self.assertEqual(page.count("<script"), 2)                 # only our two script tags

    def test_page_is_built_with_safe_dom_calls(self):
        page = self.build()
        self.assertNotIn("innerHTML", page)                        # names are inserted as text, never as HTML


if __name__ == "__main__":
    unittest.main()
