import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

from leads import db, matcher, mcp_server, queries
from test_leads import LOC, T1, load, ov

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_db():
    path = os.path.join(tempfile.mkdtemp(), "leads.db")
    conn = db.connect(path)
    db.migrate(conn)
    load(conn, "overture", [
        ov("a", "Zeta Dental Clinic", lat=12.95, phones=["+919876500101"]),
        ov("b", "Hot Biryani House", lat=12.96, phones=["+919876500102"], socials=["facebook.com/hb"]),
        ov("c", "Working Site Salon", lat=12.97, phones=["+919876500103"], websites=["http://ok.in"]),
        ov("d", "Chain Burger", lat=12.98, phones=["+919876500104"], brand="BigBurger"),
        ov("e", "Broken Link Gym", lat=12.99, phones=["+919876500105"], websites=["http://gone.in"]),
    ], T1)
    matcher.assign_entities(conn)
    matcher.mark_chains(conn)
    ids = {r["name"]: r["entity_id"] for r in conn.execute("SELECT name, entity_id FROM places")}
    with conn:
        conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) VALUES (?, 'known_ok', 'ok.in', ?)", (ids["Working Site Salon"], T1))
        conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) VALUES (?, 'known_broken', 'gone.in', ?)", (ids["Broken Link Gym"], T1))
        conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) VALUES (?, 'none_found', NULL, ?)", (ids["Zeta Dental Clinic"], T1))
        conn.execute("INSERT INTO entity_web_status (entity_id, status, website, checked_at) VALUES (?, 'none_found', NULL, ?)", (ids["Hot Biryani House"], T1))
    conn.close()
    return path, ids


def ask(store, *messages):
    """Send JSON-RPC messages through the server loop and return the parsed replies."""
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    stdout = io.StringIO()
    mcp_server.serve(store, stdin, stdout)
    return [json.loads(l) for l in stdout.getvalue().splitlines()]


def call(store, name, args=None, id_=1):
    r = ask(store, {"jsonrpc": "2.0", "id": id_, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})[0]
    res = r["result"]
    return res["isError"], json.loads(res["content"][0]["text"]) if not res["isError"] else res["content"][0]["text"]


class Queries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path, cls.ids = make_db()
        cls.store = queries.LeadStore(cls.path)

    def test_only_real_leads_are_listed(self):
        names = {l["name"] for l in self.store.leads}
        self.assertEqual(names, {"Zeta Dental Clinic", "Hot Biryani House", "Broken Link Gym"})

    def test_search_filters(self):
        self.assertEqual(queries.search_leads(self.store, website="broken")["leads"][0]["name"], "Broken Link Gym")
        self.assertEqual(queries.search_leads(self.store, text="biryani")["total_matches"], 1)
        self.assertEqual(queries.search_leads(self.store, text="zzz")["total_matches"], 0)
        self.assertEqual(queries.search_leads(self.store, min_score=999)["total_matches"], 0)
        with self.assertRaises(ValueError):
            queries.search_leads(self.store, website="nonsense")

    def test_limit_is_capped(self):
        self.assertLessEqual(queries.search_leads(self.store, limit=10_000)["returned"], queries.MAX_LIMIT)

    def test_phones_hidden_unless_asked(self):
        hidden = json.dumps(queries.search_leads(self.store))
        self.assertNotIn("98765001", hidden)
        shown = queries.search_leads(self.store, include_phone=True)["leads"][0]
        self.assertIn("phones", shown)

    def test_details_explain_why_not_a_lead(self):
        chain = queries.lead_details(self.store, "Chain Burger")
        self.assertFalse(chain["is_lead"])
        self.assertIn("looks like a chain", chain["why_not_a_lead"])
        site = queries.lead_details(self.store, "Working Site")
        self.assertIn("has a working website", site["why_not_a_lead"])
        lead = queries.lead_details(self.store, str(self.ids["Broken Link Gym"]))     # by entity_id
        self.assertTrue(lead["is_lead"])
        self.assertTrue(lead["why"])
        self.assertEqual(queries.lead_details(self.store, "no such place")["found"], False)

    def test_stats(self):
        s = queries.stats(self.store)
        self.assertEqual(s["leads"], 3)
        self.assertEqual(s["chains_excluded"], 1)
        self.assertEqual(s["leads_by_website_status"], {"broken website": 1, "no website found (unverified)": 2})

    def test_database_is_read_only(self):
        conn = self.store.conn()
        with self.assertRaises(Exception):
            conn.execute("DELETE FROM places")
        conn.close()

    def test_missing_database_gives_a_helpful_message(self):
        with self.assertRaises(FileNotFoundError) as cm:
            queries.open_readonly("nope.db")
        self.assertIn("git show origin/data:leads.db", str(cm.exception))

    def test_reloads_when_the_database_changes(self):
        path, _ = make_db()
        store = queries.LeadStore(path)
        self.assertNotIn("Brand New Beauty Studio", {l["name"] for l in store.leads})
        conn = db.connect(path)
        load(conn, "overture", [ov("z", "Brand New Beauty Studio", lat=12.91, phones=["+919876500199"])], "2026-12-01T00:00:00Z")
        matcher.assign_entities(conn)
        conn.close()
        os.utime(path, (1, os.stat(path).st_mtime + 10))
        self.assertIn("Brand New Beauty Studio", {l["name"] for l in store.leads})   # seen without restarting


class Protocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path, _ = make_db()
        cls.store = queries.LeadStore(cls.path)

    def test_handshake(self):
        r = ask(self.store,
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},       # a notification: no reply
                {"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(len(r), 2)
        self.assertEqual(r[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r[0]["result"]["capabilities"])
        self.assertEqual(r[0]["result"]["serverInfo"]["name"], "neelankarai-leads")
        self.assertEqual(r[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_unknown_client_version_falls_back(self):
        r = ask(self.store, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "weird"}})
        self.assertEqual(r[0]["result"]["protocolVersion"], mcp_server.DEFAULT_PROTOCOL)

    def test_tools_are_listed_with_schemas(self):
        r = ask(self.store, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})[0]["result"]["tools"]
        self.assertEqual({t["name"] for t in r}, {"lead_stats", "search_leads", "lead_details"})
        self.assertTrue(all(t["inputSchema"]["type"] == "object" and t["description"] for t in r))

    def test_tool_calls(self):
        err, stats = call(self.store, "lead_stats")
        self.assertFalse(err)
        self.assertEqual(stats["leads"], 3)
        err, found = call(self.store, "search_leads", {"website": "broken", "limit": 5})
        self.assertEqual(found["leads"][0]["name"], "Broken Link Gym")
        err, one = call(self.store, "lead_details", {"business": "biryani"})
        self.assertEqual(one["name"], "Hot Biryani House")

    def test_bad_input_is_an_error_result_not_a_crash(self):
        err, text = call(self.store, "search_leads", {"website": "nonsense"})
        self.assertTrue(err)
        self.assertIn("website must be one of", text)
        err, text = call(self.store, "search_leads", {"unknown_arg": 1})
        self.assertTrue(err)

    def test_protocol_errors(self):
        r = ask(self.store, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "delete_all"}},
                {"jsonrpc": "2.0", "id": 2, "method": "no/such"})
        self.assertEqual(r[0]["error"]["code"], -32602)
        self.assertEqual(r[1]["error"]["code"], -32601)
        out = io.StringIO()
        mcp_server.serve(self.store, io.StringIO("this is not json\n"), out)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"], -32700)

    def test_no_tool_can_change_data(self):
        self.assertTrue(all(not any(w in t["name"] for w in ("delete", "update", "write", "mark", "set"))
                            for t in mcp_server.TOOLS))

    def test_non_ascii_names_survive(self):
        path = os.path.join(tempfile.mkdtemp(), "u.db")
        conn = db.connect(path)
        db.migrate(conn)
        load(conn, "overture", [ov("u", "Škoda Beauty Studio", phones=["+919876500177"])], T1)
        matcher.assign_entities(conn)
        conn.close()
        err, res = call(queries.LeadStore(path), "search_leads", {"text": "škoda"})
        self.assertEqual(res["leads"][0]["name"], "Škoda Beauty Studio")


class RealProcess(unittest.TestCase):
    def test_stdio_server_in_a_real_subprocess(self):
        path, _ = make_db()
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "lead_stats", "arguments": {}}}]
        p = subprocess.run([sys.executable, "-m", "leads", "mcp"], cwd=ROOT, env=dict(os.environ, LEADS_DB=path),
                           input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, timeout=60)
        lines = p.stdout.strip().splitlines()
        self.assertEqual(len(lines), 2, p.stderr)                    # stdout carries ONLY protocol messages
        self.assertEqual(json.loads(lines[1])["id"], 2)
        self.assertIn("MCP server", p.stderr)                        # logs went to stderr


if __name__ == "__main__":
    unittest.main()
