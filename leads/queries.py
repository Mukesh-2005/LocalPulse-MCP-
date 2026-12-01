"""Read-only questions about the lead database. Plain Python: no MCP, no network.

The MCP server (leads/mcp_server.py) is a thin wrapper around these functions, so the weekly job never depends
on MCP. The database is opened read-only: nothing here can change it.
Phone numbers are personal data, so they are left out unless include_phone=True is asked for.
"""
import json
import pathlib
import re
import sqlite3
from urllib.parse import quote_plus

from . import leadlist, scoring
from .normalize import is_social

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAX_LIMIT = 50
WEBSITE_FILTERS = {"broken": "known_broken", "none": "none_found", "possible": "found_possible"}


def open_readonly(path):
    p = pathlib.Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Database not found: {path}. Download the latest one with: "
            "git fetch origin data && git show origin/data:leads.db > data/leads.db")
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _website_label(lead):
    s = lead.get("web_status")
    return ("broken website" if s == "known_broken" else "possible website (needs a look)" if s == "found_possible"
            else "working website" if s in ("known_ok", "found_confirmed") else "no website found (unverified)" if s
            else "not checked yet")


def public_view(lead, include_phone=False):
    q = quote_plus(f"{lead['name']} {lead.get('address') or ''} Chennai".strip())
    out = {"entity_id": lead["entity_id"], "name": lead["name"], "category": lead.get("category"),
           "address": lead.get("address"), "website": _website_label(lead),
           "website_note": leadlist.website_note(lead),
           "has_social_page": any(is_social(x) for x in lead["socials"]), "sources": lead["sources"],
           "map": f"https://www.google.com/maps/search/?api=1&query={q}"}
    if "score" in lead:
        out.update(rank=lead.get("rank"), score=lead["score"], why=lead["why"].split("; "))
    if include_phone:
        out["phones"] = lead["phones"]
    return out


class LeadStore:
    """Loads and ranks the leads once, and reloads automatically when the database file changes."""

    def __init__(self, path, locality="neelankarai", min_confidence=0.7):
        self.path, self.locality, self.min_confidence = str(path), locality, min_confidence
        self._stamp = None
        self._all, self._ranked = [], []
        self.words = leadlist.load_category_words(ROOT / "config" / "lead_categories.txt")
        self.cfg = scoring.load_config(ROOT / "config" / "scoring.json")
        locs = json.loads((ROOT / "config" / "localities.json").read_text(encoding="utf-8"))
        loc = next(l for l in locs if l["name"] == locality)
        self.center = (loc["lat"], loc["lon"], loc["radius_m"])

    def conn(self):
        return open_readonly(self.path)

    def _load(self):
        stamp = pathlib.Path(self.path).stat().st_mtime if pathlib.Path(self.path).exists() else None
        if stamp is not None and stamp == self._stamp:
            return
        conn = self.conn()
        try:
            self._all = leadlist.build_leads(conn)
        finally:
            conn.close()
        ok = [l for l in self._all if leadlist.is_lead(l, self.min_confidence, self.words)]
        self._ranked = scoring.rank(ok, self.cfg, self.center)
        for i, l in enumerate(self._ranked, 1):
            l["rank"] = i
        self._stamp = stamp

    @property
    def leads(self):
        self._load()
        return self._ranked

    @property
    def everything(self):
        self._load()
        return self._all


def search_leads(store, text="", category="", website="", min_score=0, limit=10, include_phone=False):
    """Leads, best first. text: words that must all appear in the name, address or category."""
    website = (website or "").strip().lower()
    if website and website not in WEBSITE_FILTERS:
        raise ValueError(f"website must be one of {sorted(WEBSITE_FILTERS)} or empty, not '{website}'")
    limit = max(1, min(int(limit), MAX_LIMIT))
    words = [w for w in re.split(r"\s+", (text or "").lower()) if w]
    cat = (category or "").strip().lower()
    out = []
    for l in store.leads:
        hay = f"{l['name']} {l.get('address') or ''} {l.get('category') or ''} {l.get('basic_category') or ''}".lower()
        if words and not all(w in hay for w in words):
            continue
        if cat and cat not in f"{l.get('category') or ''} {l.get('basic_category') or ''}".lower():
            continue
        if website and l.get("web_status") != WEBSITE_FILTERS[website]:
            continue
        if l["score"] < float(min_score):
            continue
        out.append(l)
    return {"total_matches": len(out), "returned": min(len(out), limit),
            "leads": [public_view(l, include_phone) for l in out[:limit]]}


def _why_not_lead(lead, store):
    reasons = []
    if not lead["phones"]:
        reasons.append("no phone number")
    if lead["is_chain"]:
        reasons.append("looks like a chain")
    if lead["verified"] == "rejected":
        reasons.append("rejected by hand")
    if not leadlist.category_ok(lead, store.words):
        reasons.append("not a shop/service type")
    if "osm" not in lead["sources"] and (lead["confidence"] or 0) < store.min_confidence:
        reasons.append("low data confidence")
    if lead.get("web_status") in ("found_confirmed", "known_ok"):
        reasons.append("has a working website")
    elif lead["websites"] and lead.get("web_status") != "known_broken":
        reasons.append("has a listed website that could not be judged")
    return reasons


def lead_details(store, business, include_phone=False):
    """Everything known about one business: by entity_id (a number) or part of its name."""
    key = str(business).strip()
    pool = store.everything
    if key.isdigit():
        found = [l for l in pool if l["entity_id"] == int(key)]
    else:
        found = [l for l in pool if key.lower() in l["name"].lower()]
        found.sort(key=lambda l: (l["name"].lower() != key.lower(), len(l["name"])))
    if not found:
        return {"found": False, "message": f"No business matching '{business}'."}
    lead = found[0]
    ranked = next((l for l in store.leads if l["entity_id"] == lead["entity_id"]), None)
    detail = public_view(ranked or lead, include_phone)
    detail["found"] = True
    detail["is_lead"] = ranked is not None
    if ranked is None:
        detail["why_not_a_lead"] = _why_not_lead(lead, store)
    if len(found) > 1:
        detail["other_matches"] = [{"entity_id": l["entity_id"], "name": l["name"]} for l in found[1:6]]
    conn = store.conn()
    try:
        detail["records"] = [dict(source=r["source"], name=r["name"], category=r["category"],
                                  websites=json.loads(r["websites"]), socials=json.loads(r["socials"]),
                                  confidence=r["confidence"], first_seen_at=r["first_seen_at"])
                             for r in conn.execute("SELECT * FROM places WHERE entity_id = ? AND missing_since IS NULL",
                                                   (lead["entity_id"],))]
        detail["website_checks"] = [dict(url=r["url"], outcome=r["outcome"], evidence=r["evidence"],
                                         checked_at=r["checked_at"])
                                    for r in conn.execute("SELECT * FROM website_checks WHERE entity_id = ?",
                                                          (lead["entity_id"],))]
    finally:
        conn.close()
    return detail


def stats(store):
    conn = store.conn()
    try:
        per_source = {r["source"]: r["n"] for r in conn.execute(
            "SELECT source, COUNT(*) n FROM places WHERE missing_since IS NULL GROUP BY source")}
        web = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) n FROM entity_web_status GROUP BY status")}
        ents = conn.execute("SELECT COUNT(*) n, SUM(is_chain) c FROM entities").fetchone()
        last_report = conn.execute(
            "SELECT created_at, kind, n_leads, n_new, issue_url FROM reports ORDER BY id DESC LIMIT 1").fetchone()
        last_runs = {r["source"]: {"imported_at": r["finished_at"], "records": r["n_records"]}
                     for r in conn.execute("SELECT * FROM runs WHERE id IN (SELECT MAX(id) FROM runs GROUP BY source)")}
    finally:
        conn.close()
    leads = store.leads
    by_status = {}
    for l in leads:
        label = _website_label(l)
        by_status[label] = by_status.get(label, 0) + 1
    return {"leads": len(leads), "leads_by_website_status": by_status,
            "businesses_total": ents["n"], "chains_excluded": ents["c"] or 0,
            "place_records_by_source": per_source, "website_check_results": web,
            "last_import": last_runs, "last_report": dict(last_report) if last_report else None,
            "notes": ["'no website found' means none found by our checker, not proof that none exists.",
                      "Scores are starting estimates, not measured results."]}
