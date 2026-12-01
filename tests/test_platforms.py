import contextlib
import io
import json
import os
import tempfile
import unittest

from leads import cli, db, leadlist, matcher
from leads.normalize import normalize_url
from test_leads import T1, fresh, load, ov


def own(url):
    return normalize_url(url)[1]


class NotTheirOwnWebsite(unittest.TestCase):
    def test_platforms_listings_shorteners_and_google_pages(self):
        for u in ("https://www.oyorooms.com/12345-hotel-x", "fabhotels.com/hotels/x", "treebo.com/hotel-y",
                  "https://bit.ly/3abcd", "https://g.co/kgs/xyz", "https://www.google.com/search?q=my+shop",
                  "https://play.google.com/store/apps/details?id=x", "https://en.wikipedia.org/wiki/Marina_Beach",
                  "https://www.amazon.in/shops/abc", "https://getmy.clinic/dr-x", "https://x.ueniweb.com/",
                  "https://backend.singleinterface.com/store/1", "https://www.openstreetmap.org/node/1",
                  "https://www.facebook.com/x", "https://www.justdial.com/Chennai/x"):
            self.assertFalse(own(u), u)

    def test_real_sites_and_free_site_builders_still_count(self):
        for u in ("https://www.mybakery.in", "https://shalom-academy.wixsite.com/home", "https://kipling.blogspot.com",
                  "https://sva-bike.wordpress.com", "https://champion.weebly.com", "https://sites.google.com/view/myshop",
                  "http://drsmith-dental.co.in/contact"):
            self.assertTrue(own(u), u)


def with_websites(conn, name, sites):
    with conn:
        conn.execute("UPDATE places SET websites = ? WHERE name = ?", (json.dumps(sites), name))


class InTheLeadList(unittest.TestCase):
    def test_business_whose_only_site_is_a_platform_page_becomes_a_lead(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Hotel Kensington Place", phones=["+919876500401"])], T1)
        matcher.assign_entities(conn)
        matcher.mark_chains(conn)
        with_websites(conn, "Hotel Kensington Place", ["oyorooms.com/1234-hotel-kensington"])
        with conn:       # the old verdict from when the platform page counted as a working website
            conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) "
                         "SELECT entity_id, 'known_ok', 'oyorooms.com/1234-hotel-kensington', ? FROM places", (T1,))
        lead = leadlist.build_leads(conn)[0]
        self.assertEqual(lead["websites"], [])
        self.assertEqual(lead["listing_pages"], ["oyorooms.com/1234-hotel-kensington"])
        self.assertIsNone(lead["web_status"])                      # stale verdict dropped: it needs a new check
        self.assertTrue(leadlist.is_lead(lead))

    def test_a_real_site_next_to_a_platform_page_still_excludes_the_lead(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Good Dental Studio", phones=["+919876500402"])], T1)
        matcher.assign_entities(conn)
        with_websites(conn, "Good Dental Studio", ["oyorooms.com/x", "gooddental.in"])
        with conn:
            conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) "
                         "SELECT entity_id, 'known_ok', 'gooddental.in', ? FROM places", (T1,))
        lead = leadlist.build_leads(conn)[0]
        self.assertEqual(lead["websites"], ["gooddental.in"])
        self.assertFalse(leadlist.is_lead(lead))


class JunkRecords(unittest.TestCase):
    def test_platform_names_and_wikipedia_places_are_not_leads(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Youtube", lat=12.90, phones=["+919876500801"]),
                                ov("b", "Injambakkam Beachside Studio", lat=12.92, phones=["+919876500802"]),
                                ov("c", "Real Local Studio", lat=12.94, phones=["+919876500803"])], T1)
        matcher.assign_entities(conn)
        with_websites(conn, "Injambakkam Beachside Studio", ["en.wikipedia.org/wiki/Injambakkam"])
        names = {l["name"] for l in leadlist.build_leads(conn) if leadlist.is_lead(l)}
        self.assertEqual(names, {"Real Local Studio"})


class SharedSites(unittest.TestCase):
    def setUp(self):
        self.conn = fresh()

    def seed(self, sites_by_name):
        recs = [ov(f"id{i}", n, lat=12.90 + i * 0.01, phones=[f"+91987650050{i}"]) for i, n in enumerate(sites_by_name)]
        load(self.conn, "overture", recs, T1)
        matcher.assign_entities(self.conn)
        for n, sites in sites_by_name.items():
            with_websites(self.conn, n, sites)

    def chains(self, **kw):
        matcher.mark_chains(self.conn, **kw)
        return {r[0] for r in self.conn.execute(
            "SELECT p.name FROM places p JOIN entities e ON e.id = p.entity_id WHERE e.is_chain = 1")}

    def test_one_site_used_by_three_businesses_marks_them_as_outlets(self):
        self.seed({"Alpha Studio One": ["www.brandsite.com/s1"], "Beta Studio Two": ["brandsite.com/s2"],
                   "Gamma Studio Three": ["brandsite.com"], "Delta Solo Studio": ["delta-solo.in"]})
        self.assertEqual(self.chains(), {"Alpha Studio One", "Beta Studio Two", "Gamma Studio Three"})

    def test_two_businesses_sharing_a_site_is_not_enough(self):
        self.seed({"Alpha Studio One": ["pair.in"], "Beta Studio Two": ["www.pair.in"]})
        self.assertEqual(self.chains(), set())

    def test_free_site_builders_are_not_a_shared_site(self):
        self.seed({"Alpha Studio One": ["alpha.wixsite.com/x"], "Beta Studio Two": ["beta.wixsite.com/y"],
                   "Gamma Studio Three": ["gamma.wixsite.com/z"], "Delta Solo Studio": ["delta.blogspot.com"]})
        self.assertEqual(self.chains(), set())                      # each has its own subdomain: its own website

    def test_platform_pages_are_not_counted_as_a_shared_site(self):
        self.seed({"Alpha Studio One": ["oyorooms.com/1"], "Beta Studio Two": ["oyorooms.com/2"],
                   "Gamma Studio Three": ["oyorooms.com/3"]})
        self.assertEqual(self.chains(), set())                      # they are leads, not chain outlets

    def test_exception_file(self):
        self.seed({"Alpha Studio One": ["assoc.org/a"], "Beta Studio Two": ["assoc.org/b"], "Gamma Studio Three": ["assoc.org/c"]})
        ok = os.path.join(tempfile.mkdtemp(), "ok.txt")
        with open(ok, "w", encoding="utf-8") as f:
            f.write("# fine\nassoc.org\n")
        self.assertEqual(self.chains(shared_ok_file=ok), set())


class BrandPrefixes(unittest.TestCase):
    def test_starts_with_rule_and_place_suffix_names(self):
        conn = fresh()
        names = ["OYO 4664 Karapakkam", "Capital O 14933 RPR Residency", "Oyster Bay Cafe", "Royal OYO Mansion",
                 "Health & Glow - Neelankarai", "Green Trends Taramani", "Local Tailor Studio"]
        load(conn, "overture", [ov(f"i{i}", n, lat=12.90 + i * 0.01, phones=[f"+91987650060{i}"]) for i, n in enumerate(names)], T1)
        matcher.assign_entities(conn)
        path = os.path.join(tempfile.mkdtemp(), "chains.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("^OYO\n^Capital O\nHealth & Glow\nGreen Trends\n")
        matcher.mark_chains(conn, path)
        flagged = {r[0] for r in conn.execute(
            "SELECT p.name FROM places p JOIN entities e ON e.id = p.entity_id WHERE e.is_chain = 1")}
        self.assertEqual(flagged, {"OYO 4664 Karapakkam", "Capital O 14933 RPR Residency",
                                   "Health & Glow - Neelankarai", "Green Trends Taramani"})


class AuditCommand(unittest.TestCase):
    def test_domains_command_lists_both_decisions(self):
        path = os.path.join(tempfile.mkdtemp(), "d.db")
        conn = db.connect(path)
        db.migrate(conn)
        load(conn, "overture", [ov(f"i{i}", f"Outlet Number{i} Studio", lat=12.90 + i * 0.01, phones=[f"+91987650070{i}"])
                                for i in range(4)], T1)
        matcher.assign_entities(conn)
        for i in range(3):
            with_websites(conn, f"Outlet Number{i} Studio", [f"brandsite.com/s{i}"])
        with_websites(conn, "Outlet Number3 Studio", ["oyorooms.com/9"])
        conn.close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["--db", path, "domains"])
        text = out.getvalue()
        self.assertIn("brandsite.com", text)
        self.assertIn("oyorooms.com", text)
        self.assertIn("NOT counted as the business's own website", text)


if __name__ == "__main__":
    unittest.main()
