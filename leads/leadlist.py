"""Roll the place records up into one lead per business, and decide which are real leads."""
import csv
import json
import pathlib
import re
from urllib.parse import quote_plus

from .normalize import is_social, normalize_name, normalize_url

SOURCE_PRIORITY = {"osm": 0, "overture": 1}


def _union(rows, col):
    out = []
    for r in rows:
        out.extend(json.loads(r[col]))
    return list(dict.fromkeys(out))


def build_leads(conn):
    """One dict per entity, combining all of its current (not missing) place records."""
    rows = conn.execute(
        "SELECT p.*, e.is_chain, e.verified, w.status AS web_status, w.website AS web_website "
        "FROM places p JOIN entities e ON e.id = p.entity_id "
        "LEFT JOIN entity_web_status w ON w.entity_id = p.entity_id "
        "WHERE p.missing_since IS NULL").fetchall()
    grouped = {}
    for r in rows:
        grouped.setdefault(r["entity_id"], []).append(r)

    leads = []
    for eid, rs in grouped.items():
        rs.sort(key=lambda r: (SOURCE_PRIORITY[r["source"]], -(r["confidence"] or 0)))
        confs = [r["confidence"] for r in rs if r["confidence"] is not None]
        located = next((r for r in rs if r["lat"] is not None), rs[0])   # OSM position preferred
        all_sites = _union(rs, "websites")
        own_sites = [u for u in all_sites if normalize_url(u)[1]]        # platform / directory pages do not count
        web_status = rs[0]["web_status"]
        if web_status and web_status.startswith("known") and not own_sites:
            web_status = None            # its old verdict was about a page that is not its own site: needs a new check
        leads.append({
            "entity_id": eid,
            "name": rs[0]["name"],
            "category": next((r["category"] for r in rs if r["category"]), None),
            "basic_category": next((json.loads(r["raw"] or "{}").get("basic_category") for r in rs
                                   if r["source"] == "overture"), None),
            "address": next((r["address"] for r in sorted(rs, key=lambda r: -SOURCE_PRIORITY[r["source"]])
                             if r["address"]), None),
            "lat": located["lat"], "lon": located["lon"],
            "phones": _union(rs, "phones"), "websites": own_sites, "listing_pages": [u for u in all_sites if u not in own_sites],
            "socials": _union(rs, "socials"), "emails": _union(rs, "emails"),
            "sources": sorted({r["source"] for r in rs}),
            "confidence": max(confs) if confs else None,
            "is_chain": bool(rs[0]["is_chain"]), "verified": rs[0]["verified"],
            "web_status": web_status, "web_website": rs[0]["web_website"],
            "first_seen_at": min(r["first_seen_at"] for r in rs),
        })
    return leads


def load_category_words(path):
    """Words that make a category count as a shop/service lead. None = no filtering."""
    p = pathlib.Path(path) if path else None
    if not p or not p.exists():
        return None
    return {l.strip().lower() for l in p.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")}


def category_ok(lead, words):
    if words is None:
        return True
    text = f"{lead.get('category') or ''} {lead.get('basic_category') or ''}".lower()
    return bool(words & set(re.split(r"[^a-z]+", text)))


NOT_BUSINESS_NAMES = {"youtube", "facebook", "instagram", "google", "twitter"}


def is_not_a_business(lead):
    """Junk records: a platform's own name used as a place name, or a place that is really a Wikipedia article
    (a locality or landmark), not a shop or service."""
    if normalize_name(lead["name"]) in NOT_BUSINESS_NAMES:
        return True
    return any("wikipedia.org" in u or "wikidata.org" in u for u in lead.get("listing_pages", []))


def passes_basic(lead, min_confidence=0.7, category_words=None):
    """Everything except the website question: phone, not a chain, not rejected by hand,
    shop/service category, decent confidence. These are the businesses worth a website check."""
    if not lead["phones"] or lead["is_chain"] or lead["verified"] == "rejected":
        return False
    if is_not_a_business(lead):
        return False
    if not category_ok(lead, category_words):
        return False
    if "osm" not in lead["sources"] and (lead["confidence"] or 0) < min_confidence:
        return False
    return True


def unchecked_share(leads, min_confidence=0.7, category_words=None):
    """(unchecked, total) among the businesses that should have had a website check."""
    cands = [l for l in leads if passes_basic(l, min_confidence, category_words)]
    return sum(1 for l in cands if l.get("web_status") is None), len(cands)


def is_lead(lead, min_confidence=0.7, category_words=None):
    """A lead passes the basic checks AND has no working website:
    - a website we found or confirmed working -> not a lead
    - a listed website that is dead, parked or just redirects to a social page -> lead (broken website)
    - a listed website we could not judge (timeouts etc.) -> not a lead, to be safe
    - no website known, none found by the checker -> lead
    A 'possible' website found by name only stays a lead, flagged for a human to look at."""
    if not passes_basic(lead, min_confidence, category_words):
        return False
    status = lead.get("web_status")
    if status in ("found_confirmed", "known_ok"):
        return False
    if lead["websites"] and status not in ("known_broken", "found_possible"):
        return False
    return True


def website_note(lead):
    status = lead.get("web_status")
    if status == "found_possible":
        return f"POSSIBLE website found, please look: {lead.get('web_website')}"
    if status == "known_broken":
        return f"listed website not working: {lead.get('web_website')}"
    if status is None:
        return "website not checked yet"
    return "no website found by our checker (unverified)"


def export_csv(leads, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["rank", "score", "name", "category", "address", "phone", "website_check", "has_social_page",
                    "sources", "confidence", "why_this_score", "first_seen_at", "maps_search"])
        for i, l in enumerate(leads, 1):
            q = quote_plus(f"{l['name']} {l['address'] or ''} Chennai".strip())
            w.writerow([i, l.get("score", ""), l["name"], l["category"], l["address"] or "", l["phones"][0], website_note(l),
                        "yes" if any(is_social(x) for x in l["socials"]) else "no", "+".join(l["sources"]),
                        "" if l["confidence"] is None else round(l["confidence"], 2), l.get("why", ""),
                        l["first_seen_at"], f"https://www.google.com/maps/search/?api=1&query={q}"])
