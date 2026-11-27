import unittest

from leads import db, leadlist, matcher
from leads.loaders import load_osm, load_overture
from leads.normalize import normalize_name, normalize_phone, normalize_url, split_links

LOC = {"name": "t", "lat": 12.949, "lon": 80.255, "radius_m": 10000, "std_code": "44",
       "min_records": {"osm": 1, "overture": 1}}
T1, T2, T3 = "2026-11-01T00:00:00Z", "2026-11-08T00:00:00Z", "2026-11-15T00:00:00Z"


def ov(id_, name, lat=12.95, lon=80.26, phones=("+919876500001",), websites=(), socials=(), conf=0.9, brand=None):
    return {"id": id_, "name": name, "category": "shop", "basic_category": "shopping", "confidence": conf,
            "phones": list(phones), "websites": list(websites), "socials": list(socials), "emails": [],
            "addr": "1 Test Road", "lat": lat, "lon": lon, "src": ["meta"], "lic": ["CDLA-Permissive-2.0"],
            "brand": brand}


def osm(id_, name, lat=12.95, lon=80.26, **tags):
    t = {"name": name, "shop": "clothes"}
    t.update({k.replace("_", ":"): v for k, v in tags.items()})
    return {"type": "node", "id": id_, "version": 1, "lat": lat, "lon": lon, "tags": t}


def fresh():
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


def load(conn, source, records, now, loc=LOC):
    places, _ = {"osm": load_osm, "overture": load_overture}[source](records, loc)
    return db.import_places(conn, places, source, loc["name"], loc["min_records"][source], now=now)


class Normalize(unittest.TestCase):
    def test_phone_formats(self):
        for raw in ("+91 98765 00001", "09876500001", "919876500001", "98765-00001", "+919876500001"):
            self.assertEqual(normalize_phone(raw), "+919876500001", raw)
        self.assertEqual(normalize_phone("+91 44 2345 6789"), "+914423456789")
        self.assertEqual(normalize_phone("044-23456789"), "+914423456789")
        self.assertEqual(normalize_phone("23456789"), "+914423456789")   # local Chennai number
        self.assertIsNone(normalize_phone("12345"))
        self.assertIsNone(normalize_phone(None))

    def test_name_norm(self):
        self.assertEqual(normalize_name("Sri Krishna Sweets Pvt. Ltd."), normalize_name("SRI KRISHNA  sweets"))
        self.assertEqual(normalize_name("ஸ்ரீ கிருஷ்ணா"), "ஸ்ரீகிருஷ்ணா")   # Tamil survives

    def test_facebook_is_not_a_website(self):
        sites, socials = split_links(["https://www.facebook.com/shop", "http://myshop.in/"], ["@shop"])
        self.assertEqual(sites, ["myshop.in"])
        self.assertIn("www.facebook.com/shop", socials)
        self.assertEqual(normalize_url("example.com/")[0], "example.com")


class Migrations(unittest.TestCase):
    def test_idempotent(self):
        conn = fresh()
        self.assertEqual(db.migrate(conn), [])
        self.assertEqual(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0], 3)

    def test_unique_key_enforced(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Shop A")], T1)
        with self.assertRaises(Exception):
            conn.execute("INSERT INTO places (source, source_id, locality, name, name_norm, first_seen_at, last_seen_at) "
                         "VALUES ('overture','a','t','x','x','z','z')")


class Importing(unittest.TestCase):
    def test_second_run_is_idempotent(self):
        conn = fresh()
        recs = [ov("a", "Shop A"), ov("b", "Shop B")]
        r1 = load(conn, "overture", recs, T1)
        r2 = load(conn, "overture", recs, T2)
        self.assertEqual((r1["new"], r1["is_seed"]), (2, True))
        self.assertEqual((r2["new"], r2["is_seed"]), (0, False))
        row = conn.execute("SELECT first_seen_at, last_seen_at FROM places WHERE source_id='a'").fetchone()
        self.assertEqual((row[0], row[1]), (T1, T2))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM places").fetchone()[0], 2)

    def test_partial_fetch_refused_and_nothing_written(self):
        conn = fresh()
        loc = dict(LOC, min_records={"osm": 1, "overture": 5})
        places, _ = load_overture([ov("a", "Shop A")], loc)
        with self.assertRaises(db.ImportRefused):
            db.import_places(conn, places, "overture", "t", 5, now=T1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM places").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_missing_marked_then_cleared_never_deleted(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Shop A"), ov("b", "Shop B")], T1)
        r = load(conn, "overture", [ov("a", "Shop A")], T2)
        self.assertEqual(r["missing"], 1)
        self.assertEqual(conn.execute("SELECT missing_since FROM places WHERE source_id='b'").fetchone()[0], T2)
        load(conn, "overture", [ov("a", "Shop A"), ov("b", "Shop B")], T3)
        self.assertIsNone(conn.execute("SELECT missing_since FROM places WHERE source_id='b'").fetchone()[0])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM places").fetchone()[0], 2)

    def test_loader_filters(self):
        places, skipped = load_overture(
            [ov("a", "Near"), ov("b", "Far", lat=13.5), ov("c", ""), ov("d", "NoCoords", lat=None)], LOC)
        self.assertEqual([p["name"] for p in places], ["Near"])
        self.assertEqual(skipped, {"outside_radius": 1, "no_name": 1, "no_coords": 1})

    def test_osm_loader_reads_tags(self):
        places, _ = load_osm([osm(1, "Cafe X", contact_phone="044 23456789; 9876500002",
                                  website="http://cafex.in", contact_facebook="cafex")], LOC)
        p = places[0]
        self.assertEqual(p["source_id"], "node/1")
        self.assertEqual(p["phones"], ["+914423456789", "+919876500002"])
        self.assertEqual(p["websites"], ["cafex.in"])
        self.assertEqual(p["socials"], ["cafex"])


class Matching(unittest.TestCase):
    def setUp(self):
        self.conn = fresh()

    def run_match(self):
        return matcher.assign_entities(self.conn)

    def n_entities(self):
        return self.conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]

    def test_same_business_across_sources_merges(self):
        load(self.conn, "osm", [osm(1, "Naturals", lat=12.9500, lon=80.2600)], T1)
        load(self.conn, "overture", [ov("a", "Naturals Besant Nagar", lat=12.9512, lon=80.2610)], T1)
        self.run_match()
        self.assertEqual(self.n_entities(), 1)

    def test_far_apart_same_name_stays_separate(self):
        load(self.conn, "overture", [ov("a", "Green Mart", lat=12.95), ov("b", "Green Mart", lat=12.99)], T1)
        self.run_match()
        self.assertEqual(self.n_entities(), 2)

    def test_shared_phone_merges_different_names(self):
        load(self.conn, "osm", [osm(1, "Dr Rao Clinic", contact_phone="9876500009")], T1)
        load(self.conn, "overture", [ov("a", "Rao Multispeciality Hospital", lat=12.9525, phones=["+919876500009"])], T1)
        self.run_match()
        self.assertEqual(self.n_entities(), 1)

    def test_matching_twice_creates_nothing_new(self):
        load(self.conn, "overture", [ov("a", "Shop A"), ov("b", "Shop B", lat=12.99)], T1)
        self.run_match()
        self.assertEqual(self.run_match(), (0, 0))

    def test_chain_detection(self):
        recs = [ov(f"m{i}", "Fresh Basket", lat=12.90 + i * 0.02) for i in range(3)]
        recs += [ov(f"p{i}", "Pharmacy", lat=12.90 + i * 0.02, lon=80.30) for i in range(4)]   # generic, not a chain
        recs += [ov("s", "Subway Neelankarai", lat=12.97, lon=80.20)]                           # seed list
        recs += [ov("b", "Local Bakery Co", brand="BigBrand", lat=13.0, lon=80.21)]              # brand tag
        recs += [ov("u", "Unique Tailors", lat=12.88, lon=80.21)]
        load(self.conn, "overture", recs, T1)
        self.run_match()
        import os, tempfile
        seed = os.path.join(tempfile.mkdtemp(), "chains.txt")
        with open(seed, "w", encoding="utf-8") as f:
            f.write("# comment\nSubway\n")
        matcher.mark_chains(self.conn, seed)
        flagged = {r[0] for r in self.conn.execute(
            "SELECT p.name FROM places p JOIN entities e ON e.id=p.entity_id WHERE e.is_chain=1")}
        self.assertEqual(flagged, {"Fresh Basket", "Subway Neelankarai", "Local Bakery Co"})


class Leads(unittest.TestCase):
    def test_eligibility_rules(self):
        conn = fresh()
        load(conn, "overture", [
            ov("good", "Good Shop", lat=12.90),
            ov("web", "Has Site", lat=12.91, websites=["http://hassite.in"]),
            ov("fb", "Facebook Only", lat=12.92, websites=["https://facebook.com/fbonly"]),
            ov("nophone", "No Phone", lat=12.93, phones=[]),
            ov("lowconf", "Low Conf", lat=12.94, conf=0.4),
        ], T1)
        matcher.assign_entities(conn)
        matcher.mark_chains(conn)
        names = {l["name"] for l in leadlist.build_leads(conn) if leadlist.is_lead(l)}
        self.assertEqual(names, {"Good Shop", "Facebook Only"})   # a Facebook page is not a website

    def test_rejected_by_hand_is_excluded(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Closed Shop")], T1)
        matcher.assign_entities(conn)
        with conn:
            conn.execute("UPDATE entities SET verified='rejected'")
        self.assertEqual([l for l in leadlist.build_leads(conn) if leadlist.is_lead(l)], [])

    def test_website_from_either_source_removes_lead(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Dual Shop", lat=12.95, lon=80.26)], T1)
        load(conn, "osm", [osm(1, "Dual Shop", lat=12.9501, lon=80.2601, website="http://dual.in")], T1)
        matcher.assign_entities(conn)
        leads = leadlist.build_leads(conn)
        self.assertEqual(len(leads), 1)
        self.assertFalse(leadlist.is_lead(leads[0]))


if __name__ == "__main__":
    unittest.main()
