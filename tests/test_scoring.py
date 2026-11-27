import copy
import csv
import os
import re
import tempfile
import unittest

from leads import leadlist, scoring

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = scoring.load_config(os.path.join(ROOT, "config", "scoring.json"))
CENTER = (12.949, 80.255, 10000)


def lead(**kw):
    base = {"entity_id": 1, "name": "Test Clinic", "category": "dental_clinic", "basic_category": None,
            "address": "1 Road", "lat": 12.949, "lon": 80.255, "phones": ["+919876500001"], "websites": [],
            "socials": [], "emails": [], "sources": ["overture"], "confidence": 0.8, "is_chain": False,
            "verified": None, "web_status": "none_found", "web_website": None, "first_seen_at": "2026-11-01T00:00:00Z"}
    base.update(kw)
    return base


def sc(**kw):
    return scoring.score_lead(lead(**kw), CFG, CENTER)


class Scoring(unittest.TestCase):
    def test_broken_beats_none_beats_possible(self):
        broken = sc(web_status="known_broken", websites=["gone.in"])[0]
        none = sc()[0]
        possible = sc(web_status="found_possible")[0]
        self.assertGreater(broken, none)
        self.assertGreater(none, possible)

    def test_social_page_adds_points(self):
        self.assertGreater(sc(socials=["facebook.com/x"])[0], sc()[0])

    def test_directory_listing_is_not_a_social_page(self):
        self.assertEqual(sc(socials=["zomato.com/chennai/x"])[0], sc()[0])
        self.assertGreater(sc(socials=["instagram.com/x"])[0], sc(socials=["justdial.com/x"])[0])
        self.assertGreater(sc(socials=["@myshop"])[0], sc()[0])

    def test_mobile_beats_landline(self):
        self.assertGreater(sc()[0], sc(phones=["+914423456789"])[0])

    def test_both_sources_bonus(self):
        self.assertGreater(sc(sources=["osm", "overture"])[0], sc()[0])

    def test_business_type_tiers(self):
        clinic = sc(category="dental_clinic")[0]
        shop = sc(category="clothing_store")[0]
        other = sc(category="car_wash")[0]
        self.assertGreater(clinic, shop)
        self.assertGreater(shop, other)

    def test_closer_scores_higher_but_only_slightly(self):
        near = sc(lat=12.949, lon=80.255)[0]
        far = sc(lat=13.03, lon=80.255)[0]
        self.assertGreater(near, far)
        self.assertLessEqual(near - far, CFG["weights"]["distance_max"])

    def test_every_point_is_explained(self):
        total, reasons = sc(socials=["facebook.com/x"], emails=["a@b.in"], sources=["osm", "overture"])
        explained = sum(float(re.search(r"\+([\d.]+)$", r).group(1)) for r in reasons)
        self.assertAlmostEqual(total, explained, places=1)
        self.assertTrue(all(re.search(r"\+[\d.]+$", r) for r in reasons))

    def test_osm_only_uses_default_confidence(self):
        total, reasons = sc(sources=["osm"], confidence=None)
        self.assertTrue(any("confidence 0.70" in r for r in reasons))

    def test_score_is_capped(self):
        cfg = copy.deepcopy(CFG)
        cfg["weights"]["broken_website"] = 500
        self.assertEqual(scoring.score_lead(lead(web_status="known_broken"), cfg, CENTER)[0], 100)

    def test_changing_the_config_changes_the_ranking(self):
        # By default 'no website + social page' (30+15) narrowly outranks 'broken website, no social page' (40).
        a, b = lead(name="A", web_status="known_broken"), lead(name="B", socials=["facebook.com/b"])
        self.assertEqual(scoring.rank([copy.deepcopy(a), copy.deepcopy(b)], CFG, CENTER)[0]["name"], "B")
        cfg = copy.deepcopy(CFG)
        cfg["weights"]["social_only"] = 5            # the manager prefers broken sites: change one number
        self.assertEqual(scoring.rank([copy.deepcopy(a), copy.deepcopy(b)], cfg, CENTER)[0]["name"], "A")

    def test_missing_optional_fields_do_not_crash(self):
        scoring.score_lead(lead(address=None, lat=None, lon=None, emails=[]), CFG, CENTER)
        scoring.score_lead(lead(web_status=None), CFG, None)

    def test_csv_has_rank_score_and_reason(self):
        ranked = scoring.rank([lead(name="A"), lead(name="B", web_status="known_broken")], CFG, CENTER)
        path = os.path.join(tempfile.mkdtemp(), "l.csv")
        leadlist.export_csv(ranked, path)
        rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
        self.assertEqual([r["name"] for r in rows], ["B", "A"])
        self.assertEqual(rows[0]["rank"], "1")
        self.assertIn("listed website not working +40", rows[0]["why_this_score"])
        self.assertGreater(float(rows[0]["score"]), float(rows[1]["score"]))


if __name__ == "__main__":
    unittest.main()
