import http.server
import json
import os
import threading
import unittest

from leads import github, leadlist, matcher, net, report, scoring
from test_leads import T1, fresh, load, ov
from test_scoring import CENTER, CFG

NOW1 = "2026-11-28T02:30:00Z"      # 08:00 IST
NOW2 = "2026-12-05T02:30:00Z"


def ranked(conn):
    leads = [l for l in leadlist.build_leads(conn) if leadlist.is_lead(l)]
    return scoring.rank(leads, CFG, CENTER)


def seeded(n=3):
    conn = fresh()
    load(conn, "overture", [ov(f"id{i}", f"Shop Number{i} Studio", lat=12.90 + i * 0.01,
                               phones=[f"+91987650010{i}"]) for i in range(n)], T1)
    matcher.assign_entities(conn)
    return conn


class Report(unittest.TestCase):
    def test_first_report_is_a_baseline_not_new(self):
        conn = seeded()
        body, stats = report.build_report(conn, ranked(conn), NOW1)
        self.assertEqual((stats["kind"], stats["n_new"]), ("baseline", 0))
        self.assertIn("Baseline report", body)
        self.assertNotIn("New leads", body)
        self.assertIn("08:00 IST", body)                       # 02:30 UTC shown in Indian time
        self.assertIn("baseline", stats["title"])

    def test_second_report_lists_only_what_changed(self):
        conn = seeded()
        r1 = ranked(conn)
        body1, s1 = report.build_report(conn, r1, NOW1)
        report.save_snapshot(conn, r1, NOW1, s1)

        same = [ov(f"id{i}", f"Shop Number{i} Studio", lat=12.90 + i * 0.01, phones=[f"+91987650010{i}"]) for i in range(3)]
        load(conn, "overture", same + [ov("fresh1", "Brand New Beauty Studio", lat=12.99, phones=["+919876500199"])],
             "2026-12-01T00:00:00Z")           # a full snapshot: the three old records plus one new
        matcher.assign_entities(conn)
        r2 = ranked(conn)
        body2, s2 = report.build_report(conn, r2, NOW2)
        self.assertEqual((s2["kind"], s2["n_new"], s2["n_leads"]), ("weekly", 1, 4))
        self.assertIn("1 new to our database", body2)
        new_section = body2.split("## New leads")[1].split("## Highest-ranked")[0]
        self.assertIn("Brand New Beauty Studio", new_section)
        self.assertNotIn("Shop Number0", new_section)

    def test_newly_qualifying_is_reported_as_such(self):
        conn = seeded(2)
        # one business is not a lead at first because its website works
        with conn:
            conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) VALUES ((SELECT MIN(entity_id) FROM places), 'known_ok', 'x.in', ?)", (T1,))
            conn.execute("UPDATE places SET websites = '[\"x.in\"]' WHERE entity_id = (SELECT MIN(entity_id) FROM places)")
        r1 = ranked(conn)
        self.assertEqual(len(r1), 1)
        _, s1 = report.build_report(conn, r1, NOW1)
        report.save_snapshot(conn, r1, NOW1, s1)
        with conn:                                              # its website stops working
            conn.execute("UPDATE entity_web_status SET status = 'known_broken'")
            conn.execute("UPDATE places SET websites = '[\"x.in\"]' WHERE entity_id = (SELECT MIN(entity_id) FROM places)")
        body, s2 = report.build_report(conn, ranked(conn), NOW2)
        self.assertEqual(s2["n_new"], 1)
        self.assertIn("1 newly qualifying", body)

    def test_nothing_new_is_said_plainly(self):
        conn = seeded()
        r = ranked(conn)
        _, s = report.build_report(conn, r, NOW1)
        report.save_snapshot(conn, r, NOW1, s)
        body, s2 = report.build_report(conn, ranked(conn), NOW2)
        self.assertEqual(s2["n_new"], 0)
        self.assertIn("No new leads since the last report", body)

    def test_honesty_and_attribution_are_present(self):
        conn = seeded()
        body, _ = report.build_report(conn, ranked(conn), NOW1,
                                      {"osm": {"extract_last_modified": "Thu, 26 Nov 2026", "stale": False},
                                       "overture": {"release": "2026-11-18.0", "stale": False}})
        for must in ("© OpenStreetMap contributors", "ODbL", "Overture Maps", "not proof that none exists",
                     "does not mean the business just opened", "Keep the repository private",
                     "2026-11-18.0", "Thu, 26 Nov 2026"):
            self.assertIn(must, body)

    def test_stale_source_warns(self):
        conn = seeded()
        body, _ = report.build_report(conn, ranked(conn), NOW1,
                                      {"osm": {"stale": True, "extract_age_days": 9.0}})
        self.assertIn("WARNING: the osm data is 9.0 days old", body)

    def test_pipes_in_names_do_not_break_the_table(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Fish | Chips Cafe", phones=["+919876500123"])], T1)
        matcher.assign_entities(conn)
        body, _ = report.build_report(conn, ranked(conn), NOW1)
        self.assertIn("Fish \\| Chips Cafe", body)

    def test_body_is_kept_under_the_github_limit(self):
        conn = fresh()
        load(conn, "overture", [ov(f"i{i}", f"Long Name Beauty Studio {i}", lat=12.9 + i * 0.0005,
                                   phones=[f"+9198765{i:05d}"]) for i in range(300)], T1)
        matcher.assign_entities(conn)
        body, _ = report.build_report(conn, ranked(conn), NOW1, top=300)
        self.assertLess(len(body), 65_000)

    def test_snapshot_stores_the_full_list_not_just_the_top(self):
        conn = seeded(5)
        r = ranked(conn)
        _, s = report.build_report(conn, r, NOW1, top=2)
        rid = report.save_snapshot(conn, r, NOW1, s)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM report_leads WHERE report_id=?", (rid,)).fetchone()[0], 5)


class Gate(unittest.TestCase):
    def test_unchecked_share_counts_only_candidates(self):
        conn = seeded(4)
        leads = leadlist.build_leads(conn)
        self.assertEqual(leadlist.unchecked_share(leads), (4, 4))
        with conn:
            conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) SELECT entity_id, 'none_found', NULL, '2026-11-01T00:00:00Z' "
                         "FROM places LIMIT 3")
        self.assertEqual(leadlist.unchecked_share(leadlist.build_leads(conn)), (1, 4))

    def test_report_waits_until_checks_are_done(self):
        import tempfile
        from leads import cli
        conn = seeded(3)
        path = os.path.join(tempfile.mkdtemp(), "t.db")
        import sqlite3
        disk = sqlite3.connect(path)
        conn.backup(disk)
        disk.close()
        args = cli.argparse.Namespace(db=path, min_confidence=0.7, top=50, locality="neelankarai",
                                      out=os.path.join(tempfile.mkdtemp(), "r.md"), post=False, dry_run=False,
                                      allow_unchecked=False)
        cli.cmd_report(args)                                     # nothing checked yet: no report, nothing remembered
        self.assertFalse(os.path.exists(args.out))
        self.assertEqual(sqlite3.connect(path).execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)
        args.allow_unchecked = True
        cli.cmd_report(args)                                     # override works
        self.assertTrue(os.path.exists(args.out))


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        FakeGitHub.seen.append((self.path, dict(self.headers), json.loads(self.rfile.read(n))))
        if self.headers.get("Authorization") == "Bearer bad":
            code, out = 403, b'{"message":"Resource not accessible by integration"}'
        else:
            code, out = 201, b'{"html_url":"https://github.com/o/r/issues/7"}'
        self.send_response(code)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class Posting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
        cls.api = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        FakeGitHub.seen = []

    def test_posts_title_body_labels_with_token(self):
        url = github.post_issue("T", "B", "me/repo", "tok", self.api)
        self.assertEqual(url, "https://github.com/o/r/issues/7")
        path, headers, payload = FakeGitHub.seen[0]
        self.assertEqual(path, "/repos/me/repo/issues")
        self.assertEqual(headers["Authorization"], "Bearer tok")
        self.assertEqual(payload, {"title": "T", "body": "B", "labels": ["lead-report"]})

    def test_refusal_gives_a_helpful_error_and_is_not_retried(self):
        with self.assertRaises(net.FetchError) as cm:
            github.post_issue("T", "B", "me/repo", "bad", self.api)
        self.assertIn("issues: write", str(cm.exception))
        self.assertEqual(len(FakeGitHub.seen), 1)

    def test_missing_credentials_explained(self):
        old = {k: os.environ.pop(k, None) for k in ("GITHUB_TOKEN", "GITHUB_REPOSITORY")}
        try:
            with self.assertRaises(net.FetchError) as cm:
                github.post_issue("T", "B")
            self.assertIn("GitHub Actions", str(cm.exception))
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
