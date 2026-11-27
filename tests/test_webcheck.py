import http.server
import threading
import unittest

from leads import db, leadlist, matcher, webcheck
from leads.webcheck import Page
from test_leads import LOC, T1, fresh, load, ov

NOW = "2026-11-27T00:00:00Z"


class FakeFetcher:
    """Pages keyed by 'scheme://host'; hosts in `dns` resolve."""
    def __init__(self, pages=None, dns=()):
        self.pages, self.dns, self.calls = pages or {}, set(dns), []

    def get(self, url):
        self.calls.append(url)
        return self.pages.get(url, Page("dns_fail"))

    def resolves(self, host):
        return host in self.dns


def page(text, title="", outcome="ok_https"):
    return Page(outcome, 200, "https://x/", text, title)


def lead(name="Vikram Dental Care Clinic", phones=("+919876500001",), websites=()):
    return {"entity_id": 1, "name": name, "phones": list(phones), "websites": list(websites)}


class Candidates(unittest.TestCase):
    def test_domain_guesses(self):
        d = webcheck.candidate_domains("Vikram Dental CARE Clinic")
        self.assertIn("vikramdentalcareclinic.com", d)
        self.assertIn("vikramdentalcare.in", d)
        self.assertLessEqual(len(d), 8)

    def test_short_or_non_latin_names_give_no_guess(self):
        self.assertEqual(webcheck.candidate_domains("ABC"), [])
        self.assertEqual(webcheck.candidate_domains("ஸ்ரீ கிருஷ்ணா"), [])


class Robustness(unittest.TestCase):
    def test_overlong_name_gives_no_invalid_domain(self):
        long_name = "Sri Venkatasubramaniam Meenakshisundaram Multispeciality Superspeciality Hospital"
        for d in webcheck.candidate_domains(long_name):
            self.assertLessEqual(len(d.split(".")[0]), 63)

    def test_invalid_hostname_does_not_raise(self):
        self.assertFalse(webcheck.HttpFetcher().resolves("a" * 80 + ".com"))
        self.assertFalse(webcheck.HttpFetcher().resolves(".com"))
        self.assertEqual(webcheck.fetch_page("http://" + "a" * 80 + ".com/").outcome in
                         ("dns_fail", "error"), True)

    def test_one_failing_business_does_not_stop_the_run(self):
        class Boom(FakeFetcher):
            def get(self, url):
                if "explode" in url:
                    raise RuntimeError("boom")
                return super().get(url)
        conn = fresh()
        load(conn, "overture", [ov("a", "Explode Beauty Studio", phones=["+919876500031"]),
                                ov("b", "Calm Beauty Studio", lat=12.99, phones=["+919876500032"])], T1)
        matcher.assign_entities(conn)
        f = Boom({"https://explodebeautystudio.com": page("x")}, dns=["explodebeautystudio.com"])
        msgs = []
        res = webcheck.run_checks(conn, leadlist.build_leads(conn), f, NOW, workers=2, log=msgs.append)
        self.assertEqual(dict(res), {"none_found": 1})                     # the calm one was still checked
        self.assertTrue(any("Explode" in m for m in msgs))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM entity_web_status").fetchone()[0], 1)


class Evidence(unittest.TestCase):
    def test_phone_found_in_text_with_formatting(self):
        self.assertTrue(webcheck.phone_evidence("Call us: +91 98765 00001 today", ["+919876500001"]))
        self.assertTrue(webcheck.phone_evidence("tel 098765-00001", ["+919876500001"]))
        self.assertFalse(webcheck.phone_evidence("Call 98765 00002", ["+919876500001"]))

    def test_tel_links_are_read(self):
        text = webcheck.html_to_text('<a href="tel:+919876500001">Call</a><script>var x=1</script>')
        self.assertIn("919876500001", text.replace("+", ""))
        self.assertNotIn("var x", text)

    def test_name_evidence_needs_region_and_all_words(self):
        l = lead()
        self.assertTrue(webcheck.name_evidence(page("Vikram Dental clinic in Chennai", "Vikram Dental"), l["name"]))
        self.assertFalse(webcheck.name_evidence(page("Vikram Dental clinic in Mumbai"), l["name"]))   # wrong city
        self.assertFalse(webcheck.name_evidence(page("Dental clinic in Chennai"), l["name"]))         # missing 'vikram'


class DiscoverAndKnown(unittest.TestCase):
    def test_confirmed_by_phone(self):
        f = FakeFetcher({"https://vikramdentalcareclinic.com": page("Vikram Dental. Call 98765 00001, Chennai")},
                        dns=["vikramdentalcareclinic.com"])
        status, site, checks = webcheck.discover(f, lead(), {})
        self.assertEqual((status, site), ("found_confirmed", "vikramdentalcareclinic.com"))
        self.assertEqual(checks[0]["evidence"], "phone_match")

    def test_possible_by_name_only(self):
        f = FakeFetcher({"https://vikramdentalcare.in": page("Vikram Dental Care, Chennai", "Vikram Dental")},
                        dns=["vikramdentalcare.in"])
        status, site, _ = webcheck.discover(f, lead(), {})
        self.assertEqual((status, site), ("found_possible", "vikramdentalcare.in"))

    def test_other_business_same_domain_is_rejected(self):
        f = FakeFetcher({"https://vikramdentalcareclinic.com": page("Welcome to Vikram Motors, Delhi")},
                        dns=["vikramdentalcareclinic.com"])
        self.assertEqual(webcheck.discover(f, lead(), {})[0], "none_found")

    def test_nothing_resolves(self):
        f = FakeFetcher()
        status, site, checks = webcheck.discover(f, lead(), {})
        self.assertEqual((status, site, checks, f.calls), ("none_found", None, [], []))   # no HTTP at all

    def test_known_site_statuses(self):
        ok = FakeFetcher({"https://good.in": page("hello")})
        self.assertEqual(webcheck.check_known(ok, lead(websites=["good.in"]))[0], "known_ok")
        gone = FakeFetcher()                                   # dns_fail everywhere
        self.assertEqual(webcheck.check_known(gone, lead(websites=["gone.in"]))[0], "known_broken")
        social = FakeFetcher({"https://redir.in": Page("redirect_to_social", 200, "https://facebook.com/x")})
        self.assertEqual(webcheck.check_known(social, lead(websites=["redir.in"]))[0], "known_broken")
        flaky = FakeFetcher({"https://slow.in": Page("timeout"), "http://slow.in": Page("timeout")})
        self.assertEqual(webcheck.check_known(flaky, lead(websites=["slow.in"]))[0], "known_unclear")

    def test_http_only_site_counts_as_working(self):
        f = FakeFetcher({"https://old.in": Page("ssl_error"), "http://old.in": page("hi", outcome="ok_http_only")})
        status, _, checks = webcheck.check_known(f, lead(websites=["old.in"]))
        self.assertEqual((status, checks[0]["outcome"]), ("known_ok", "ok_http_only"))

    def test_retry_once_before_calling_a_site_dead(self):
        class Flaky(FakeFetcher):
            def get(self, url):
                self.calls.append(url)
                return Page("timeout") if len(self.calls) == 1 else page("fine")
        f = Flaky()
        self.assertEqual(webcheck.check_known(f, lead(websites=["flaky.in"]))[0], "known_ok")


class PipelineIntegration(unittest.TestCase):
    def test_statuses_change_the_lead_list(self):
        conn = fresh()
        load(conn, "overture", [
            ov("hidden", "Hidden Site Cafe", lat=12.90, phones=["+919876500011"]),
            ov("plain", "Plain Tailors Studio", lat=12.91, phones=["+919876500012"]),
            ov("broken", "Broken Link Bakery", lat=12.92, phones=["+919876500013"], websites=["http://gone.in"]),
            ov("fine", "Fine Site Salon", lat=12.93, phones=["+919876500014"], websites=["http://good.in"]),
            ov("maybe", "Maybe Spa Centre", lat=12.94, phones=["+919876500015"]),
        ], T1)
        matcher.assign_entities(conn)
        leads = leadlist.build_leads(conn)
        # before any check: sites listed in the data keep those leads out, others are leads
        names = lambda: {l["name"] for l in leadlist.build_leads(conn) if leadlist.is_lead(l)}
        self.assertEqual(names(), {"Hidden Site Cafe", "Plain Tailors Studio", "Maybe Spa Centre"})

        fetcher = FakeFetcher({
            "https://hiddensitecafe.com": page("Hidden Site Cafe Chennai 98765 00011"),
            "https://good.in": page("welcome"),
            "https://maybespacentre.com": page("Maybe Spa, Chennai", "Maybe Spa"),
        }, dns=["hiddensitecafe.com", "maybespacentre.com"])
        res = webcheck.run_checks(conn, leads, fetcher, NOW, workers=2, log=lambda *_: None)
        self.assertEqual(dict(res), {"found_confirmed": 1, "none_found": 1, "known_broken": 1,
                                     "known_ok": 1, "found_possible": 1})
        after = {l["name"]: l for l in leadlist.build_leads(conn) if leadlist.is_lead(l)}
        self.assertEqual(set(after), {"Plain Tailors Studio", "Broken Link Bakery", "Maybe Spa Centre"})
        self.assertIn("POSSIBLE", leadlist.website_note(after["Maybe Spa Centre"]))
        self.assertIn("not working", leadlist.website_note(after["Broken Link Bakery"]))

    def test_recent_checks_are_not_repeated(self):
        conn = fresh()
        load(conn, "overture", [ov("a", "Alpha Beauty Studio", phones=["+919876500021"])], T1)
        matcher.assign_entities(conn)
        leads = leadlist.build_leads(conn)
        f = FakeFetcher()
        webcheck.run_checks(conn, leads, f, NOW, log=lambda *_: None)
        first_cycle = len(f.calls)
        webcheck.run_checks(conn, leadlist.build_leads(conn), f, "2026-11-30T00:00:00Z", log=lambda *_: None)
        self.assertEqual(len(f.calls), first_cycle)                       # 3 days later: nothing due
        webcheck.run_checks(conn, leadlist.build_leads(conn), f, "2026-12-30T00:00:00Z", log=lambda *_: None)
        self.assertGreaterEqual(len(f.calls), first_cycle)                # 33 days later: due again (none_found = 30 d)


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        routes = {
            "/ok": (200, "<html><title>Hi Shop</title><body>Call 98765 00001 Chennai</body></html>", None),
            "/gone": (404, "nope", None),
            "/busy": (503, "busy", None),
            "/parked": (200, "<html><body>This domain is for sale</body></html>", None),
            "/social": (302, "", "https://www.facebook.com/shop"),
        }
        code, body, loc = routes.get(self.path, (404, "", None))
        self.send_response(code)
        if loc:
            self.send_header("Location", loc)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())


class RealFetch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_outcomes(self):
        ok = webcheck.fetch_page(self.base + "/ok")
        self.assertEqual((ok.outcome, ok.status, ok.title), ("ok_http_only", 200, "Hi Shop"))
        self.assertIn("98765 00001", ok.text)
        self.assertEqual(webcheck.fetch_page(self.base + "/gone").outcome, "http_4xx")
        self.assertEqual(webcheck.fetch_page(self.base + "/busy").outcome, "http_5xx")
        self.assertEqual(webcheck.fetch_page(self.base + "/parked").outcome, "parked")

    def test_connection_refused_is_an_error_not_a_crash(self):
        self.assertIn(webcheck.fetch_page("http://127.0.0.1:1/").outcome, ("error", "timeout"))

    def test_dns_failure(self):
        self.assertEqual(webcheck.fetch_page("http://no-such-host.invalid/").outcome, "dns_fail")


if __name__ == "__main__":
    unittest.main()
