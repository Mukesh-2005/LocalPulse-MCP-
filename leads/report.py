"""Build the lead report (Markdown, written for a GitHub Issue or a file).

Honesty rules baked in:
- The first report is a BASELINE: everything is new to us then, so it is not called "new".
- "New" only ever means "was not in the previous report's lead list": either new to our database or newly
  qualifying (for example its website stopped working). It never claims a business just opened.
- "No website found" means none found by our checker.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

IST = timezone(timedelta(hours=5, minutes=30))
MAX_BODY_CHARS = 60_000          # GitHub Issue bodies are limited to 65,536 characters


def ist_text(now_iso):
    dt = datetime.strptime(now_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(IST)
    return dt.strftime("%d %b %Y, %H:%M IST")


def esc(value):
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def _short_why(why, n=3):
    """The first reason is the website status, which has its own column, so start from the second."""
    return "; ".join(why.split("; ")[1:n + 1])


def _status_label(lead):
    s = lead.get("web_status")
    if s == "known_broken":
        return "listed website not working"
    if s == "found_possible":
        return "possible website: check"
    return "no website found (unverified)" if s else "not checked yet"


def _table(leads, start=1):
    rows = ["| # | Score | Business | Type | Phone | Website | Why |", "|---|---|---|---|---|---|---|"]
    for i, l in enumerate(leads, start):
        q = quote_plus(f"{l['name']} {l.get('address') or ''} Chennai".strip())
        name = f"[{esc(l['name'])}](https://www.google.com/maps/search/?api=1&query={q})"
        rows.append(f"| {i} | {l['score']:.0f} | {name} | {esc(l.get('category'))} | {esc(l['phones'][0])} | "
                    f"{_status_label(l)} | {esc(_short_why(l.get('why', '')))} |")
    return "\n".join(rows)


def _previous(conn):
    prev = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 1").fetchone()
    ids = set()
    if prev:
        ids = {r[0] for r in conn.execute("SELECT entity_id FROM report_leads WHERE report_id = ?", (prev["id"],))}
    return prev, ids


def build_report(conn, leads, now, meta=None, top=50, place="Neelankarai"):
    """`leads` must already be ranked (leads.scoring.rank). Returns (markdown, stats)."""
    meta = meta or {}
    prev, prev_ids = _previous(conn)
    kind = "weekly" if prev else "baseline"
    current = {l["entity_id"] for l in leads}
    new = [l for l in leads if l["entity_id"] not in prev_ids] if prev else []
    new_to_db = [l for l in new if l["first_seen_at"] > prev["created_at"]] if prev else []
    dropped = len(prev_ids - current) if prev else 0
    by_status = {"broken website": 0, "no website found (unverified)": 0, "possible website": 0, "not checked yet": 0}
    for l in leads:
        s = l.get("web_status")
        by_status["broken website" if s == "known_broken" else "possible website" if s == "found_possible"
                  else "no website found (unverified)" if s else "not checked yet"] += 1

    out = [f"# Lead report: {place}, {ist_text(now)}", ""]
    if kind == "baseline":
        out += ["> **Baseline report.** This is the first run, so every business is new to our database and nothing "
                "is reported as \"new\". From the next report on, this section shows what changed.", ""]
    out += ["## Summary", "",
            f"- **{len(leads)} leads** right now (phone number, no working website, not a chain, shop or service type).",
            "- Breakdown: " + ", ".join(f"{n} {k}" for k, n in by_status.items() if n) + "."]
    if kind == "weekly":
        out += [f"- **New since the last report:** {len(new)} "
                f"({len(new_to_db)} new to our database, {len(new) - len(new_to_db)} newly qualifying, "
                "for example a website that stopped working).",
                f"- No longer leads: {dropped}."]
    out.append("")

    for src in ("osm", "overture"):
        m = meta.get(src)
        if m and m.get("stale"):
            age = m.get("extract_age_days") or m.get("release_age_days")
            out += [f"> **WARNING: the {src} data is {age} days old.** The source may have stopped updating.", ""]

    if kind == "baseline":
        out += [f"## Top {min(top, len(leads))} leads", "", _table(leads[:top]) if leads else "_No leads._"]
    else:
        out += [f"## New leads (top {min(top, len(new))} of {len(new)})", "",
                _table(new[:top]) if new else "_No new leads since the last report._", "",
                "## Highest-ranked overall (top 10)", "", _table(leads[:10]) if leads else "_No leads._"]

    out += ["", "## How to read this", "",
            "- **Score** (0 to 100) adds points for: listed website not working, no website found, an active social "
            "page, a mobile number, being listed in both sources, business type, data confidence and distance from "
            "the centre. The weights are starting estimates, not measured results.",
            "- **\"No website found (unverified)\"** means our checker found none. It is not proof that none exists: in "
            "a test on businesses whose real website we knew, the checker found only about 1 in 5 of them (its guesses "
            "come from the business name). Check before contacting.",
            "- **\"Possible website\"** was matched by name only: please look at it yourself.",
            "- **New** means not in the previous report. It does not mean the business just opened.",
            "- Map positions in the sources are approximate: use the name and address.", ""]

    fresh = []
    if meta.get("osm"):
        fresh.append(f"OpenStreetMap extract dated {meta['osm'].get('extract_last_modified')}")
    fresh.append(f"Overture Maps release {meta['overture'].get('release')}" if meta.get("overture")
                 else "Overture Maps (release not recorded for this file)")
    if fresh:
        out += ["**Data used:** " + "; ".join(fresh) + ".", ""]
    out += ["---", "This report contains business phone numbers (personal data). Keep the repository private.",
            "Contains data from OpenStreetMap, © OpenStreetMap contributors, available under the "
            "[ODbL](https://www.openstreetmap.org/copyright). Contains data from the "
            "[Overture Maps Foundation](https://overturemaps.org) (mostly CDLA-Permissive-2.0)."]

    body = "\n".join(out)
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS].rsplit("\n", 1)[0] + "\n\n_(report shortened to fit GitHub's size limit)_"
    title = (f"Lead report {ist_text(now)[:11]}: baseline, {len(leads)} leads" if kind == "baseline"
             else f"Lead report {ist_text(now)[:11]}: {len(new)} new, {len(leads)} total")
    return body, {"kind": kind, "n_leads": len(leads), "n_new": len(new), "title": title}


def save_snapshot(conn, leads, now, stats, issue_url=None):
    """Remember this report's full lead list so the next report can say what is new."""
    with conn:
        rid = conn.execute("INSERT INTO reports (created_at, kind, n_leads, n_new, issue_url) VALUES (?, ?, ?, ?, ?)",
                           (now, stats["kind"], stats["n_leads"], stats["n_new"], issue_url)).lastrowid
        conn.executemany("INSERT INTO report_leads (report_id, entity_id, score) VALUES (?, ?, ?)",
                         [(rid, l["entity_id"], l["score"]) for l in leads])
    return rid
