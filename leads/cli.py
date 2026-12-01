"""Command line: python -m leads <command>."""
import argparse
import json
import os
import pathlib
import sys

from . import db, github, leadlist, matcher, report, scoring
from .loaders import LOADERS
from .net import FetchError

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_DB = os.environ.get("LEADS_DB", str(ROOT / "data" / "leads.db"))
CONFIG = ROOT / "config" / "localities.json"
CHAINS = ROOT / "config" / "chains.txt"
CATEGORIES = ROOT / "config" / "lead_categories.txt"
SHARED_OK = ROOT / "config" / "shared_hosts_ok.txt"
SCORING = ROOT / "config" / "scoring.json"
RAW_DIR = ROOT / "data" / "raw"
CACHE_DIR = ROOT / "data" / "cache"


def get_locality(name):
    for loc in json.loads(CONFIG.read_text(encoding="utf-8")):
        if loc["name"] == name:
            return loc
    sys.exit(f"Unknown locality '{name}'. Add it to config/localities.json.")


def open_db(args):
    pathlib.Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = db.connect(args.db)
    db.migrate(conn)
    return conn


def raw_path(source, loc):
    return RAW_DIR / f"{source}_{loc['name']}.json"


def fetch_source(source, loc, out, args):
    """Download/read one source into a JSON file. Returns its metadata dict."""
    if source == "overture":
        from .fetch_overture import fetch_overture
        return fetch_overture(loc, out, release=getattr(args, "release", None))
    from .fetch_osm import fetch_osm
    return fetch_osm(loc, out, CACHE_DIR, pbf_file=getattr(args, "pbf_file", None),
                     force=getattr(args, "force", False))


def do_import(conn, source, loc, file, min_records=None):
    records = json.loads(pathlib.Path(file).read_text(encoding="utf-8"))
    places, skipped = LOADERS[source](records, loc)
    floor = min_records if min_records is not None else loc["min_records"][source]
    res = db.import_places(conn, places, source, loc["name"], floor)
    print(f"{source}: {res['records']} records imported, {res['new']} new, "
          f"{res['missing']} newly missing. Skipped: {skipped or 'none'}")
    if res["is_seed"]:
        print("  First import for this source (seed run): everything is 'new', "
              "so the first report should be suppressed.")
    return res


def do_match(conn):
    created, merged = matcher.assign_entities(conn)
    chains = matcher.mark_chains(conn, CHAINS, shared_ok_file=SHARED_OK)
    print(f"match: {created} new businesses, {merged} records merged into an existing business, "
          f"{chains} chains flagged")


def cmd_init_db(args):
    conn = db.connect(args.db) if args.db == ":memory:" else open_db(args)
    print("Database ready:", args.db)
    print("Schema version:", conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0])


def cmd_fetch(args):
    loc = get_locality(args.locality)
    out = pathlib.Path(args.out) if args.out else raw_path(args.source, loc)
    try:
        meta = fetch_source(args.source, loc, out, args)
    except FetchError as e:
        sys.exit(f"FETCH FAILED: {e}")
    print(f"{args.source}: {meta['records']} records written to {out}")


def cmd_import(args):
    conn = open_db(args)
    try:
        do_import(conn, args.source, get_locality(args.locality), args.file, args.min_records)
    except db.ImportRefused as e:
        sys.exit(f"REFUSED: {e}")


def cmd_match(args):
    do_match(open_db(args))


def cmd_update(args):
    """fetch -> import -> match for each source. One source failing does not stop the other."""
    loc = get_locality(args.locality)
    conn = open_db(args)
    failures = []
    for source in [s for s in ("overture", "osm") if s not in args.skip]:
        print(f"== {source} ==")
        try:
            out = raw_path(source, loc)
            fetch_source(source, loc, out, args)
            do_import(conn, source, loc, out)
        except (FetchError, db.ImportRefused) as e:
            failures.append(f"{source}: {e}")
            print(f"FAILED {source}: {e}", file=sys.stderr)
    do_match(conn)
    if failures:
        sys.exit("Finished with failures:\n  " + "\n  ".join(failures))
    print("update complete")


def do_check_websites(conn, min_confidence, limit=None, max_minutes=None, workers=16):
    from . import webcheck
    words = leadlist.load_category_words(CATEGORIES)
    cands = [l for l in leadlist.build_leads(conn) if leadlist.passes_basic(l, min_confidence, words)]
    res = webcheck.run_checks(conn, cands, webcheck.HttpFetcher(), db.utcnow(), workers=workers, limit=limit,
                              max_seconds=max_minutes * 60 if max_minutes else None)
    print("website check results:", dict(res) or "nothing was due")


def cmd_check_websites(args):
    do_check_websites(open_db(args), args.min_confidence, args.limit, args.max_minutes, args.workers)


def _utf8_console():
    for stream in (sys.stdout, sys.stderr):              # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def cmd_search(args):
    from . import queries
    _utf8_console()
    store = queries.LeadStore(args.db)
    try:
        res = queries.search_leads(store, " ".join(args.text), args.category or "", args.website or "",
                                   args.min_score, args.limit, args.phones)
    except (ValueError, FileNotFoundError) as e:
        sys.exit(str(e))
    print(f"{res['total_matches']} leads match (showing {res['returned']})")
    print()
    for l in res["leads"]:
        print(f"#{l['rank']:<5} {l['score']:5.1f}  {l['name']}  [{l['category']}]")
        print(f"        {l['website']}" + (f"  | {', '.join(l['phones'])}" if args.phones else "")
              + f"  | {l.get('address') or 'no address'}")
        print(f"        why: {'; '.join(l['why'][:3])}")


def cmd_details(args):
    from . import queries
    _utf8_console()
    try:
        res = queries.lead_details(queries.LeadStore(args.db), " ".join(args.business), args.phones)
    except FileNotFoundError as e:
        sys.exit(str(e))
    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))


def cmd_html(args):
    from . import queries, webview
    store = queries.LeadStore(args.db)
    try:
        leads = [queries.public_view(l, args.phones) for l in store.leads]
    except FileNotFoundError as e:
        sys.exit(str(e))
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(webview.build_html(leads, db.utcnow().replace("T", " ").replace("Z", " UTC"), args.phones),
                   encoding="utf-8")
    print(f"{len(leads)} leads written to {out}. Open it in a browser."
          + (" It contains phone numbers: keep it private." if args.phones else ""))


def cmd_domains(args):
    """Audit: which websites are treated as 'shared brand site' and which as 'not their own website'."""
    _utf8_console()
    conn = open_db(args)
    shared = matcher.shared_hosts(conn, 3, SHARED_OK)
    print(f"{len(shared)} websites are used by 3+ different businesses: those businesses are treated as chain/brand outlets.")
    print("Top shared sites (businesses | host):")
    for h, ents in sorted(shared.items(), key=lambda kv: -len(kv[1]))[: args.top]:
        print(f"  {len(ents):>4} | {h}")
    from .normalize import normalize_url
    import collections
    listing = collections.defaultdict(set)
    for r in conn.execute("SELECT entity_id, websites FROM places WHERE entity_id IS NOT NULL AND missing_since IS NULL"):
        for u in json.loads(r["websites"]):
            canon, own = normalize_url(u)
            if canon and not own:
                listing[canon.split("/")[0].removeprefix("www.")].add(r["entity_id"])
    print(f"\n{len(listing)} listed websites are platforms/directories/social pages: NOT counted as the business's own website.")
    print("Top ones (businesses | host):")
    for h, ents in sorted(listing.items(), key=lambda kv: -len(kv[1]))[: args.top]:
        print(f"  {len(ents):>4} | {h}")


def cmd_mcp(args):
    from .mcp_server import main as serve_mcp
    serve_mcp(args.db)


def cmd_stats(args):
    conn = open_db(args)
    for r in conn.execute("SELECT source, COUNT(*) n, SUM(missing_since IS NOT NULL) m FROM places GROUP BY source"):
        print(f"{r['source']:9} records: {r['n']:6}  (missing: {r['m']})")
    both = conn.execute("SELECT COUNT(*) FROM (SELECT entity_id FROM places WHERE entity_id IS NOT NULL "
                        "GROUP BY entity_id HAVING COUNT(DISTINCT source) = 2)").fetchone()[0]
    ents = conn.execute("SELECT COUNT(*), SUM(is_chain) FROM entities").fetchone()
    print(f"businesses (entities): {ents[0]}   in both sources: {both}   chains: {ents[1]}")
    leads = leadlist.build_leads(conn)
    words = leadlist.load_category_words(CATEGORIES)
    ok = [l for l in leads if leadlist.is_lead(l, args.min_confidence, words)]
    print(f"leads (phone, no working website, not a chain, shop/service category, "
          f"confidence >= {args.min_confidence}): {len(ok)}")
    web = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM entity_web_status GROUP BY status")}
    print("website checks:", web or "none run yet")


def ranked_leads(conn, min_confidence, locality="neelankarai"):
    loc = get_locality(locality)
    words = leadlist.load_category_words(CATEGORIES)
    ok = [l for l in leadlist.build_leads(conn) if leadlist.is_lead(l, min_confidence, words)]
    return scoring.rank(ok, scoring.load_config(SCORING), (loc["lat"], loc["lon"], loc["radius_m"]))


def load_meta():
    meta = {}
    for src in ("osm", "overture"):
        f = RAW_DIR / f"{src}_neelankarai.meta.json"
        if f.exists():
            meta[src] = json.loads(f.read_text(encoding="utf-8"))
    return meta


MAX_UNCHECKED_SHARE = 0.02      # post the report only when at least 98% of candidates have had a website check


def cmd_report(args):
    conn = open_db(args)
    words = leadlist.load_category_words(CATEGORIES)
    unchecked, total = leadlist.unchecked_share(leadlist.build_leads(conn), args.min_confidence, words)
    if total and unchecked / total > MAX_UNCHECKED_SHARE and not args.allow_unchecked:
        print(f"NO REPORT YET: website checks are incomplete ({unchecked} of {total} businesses still unchecked). "
              "The data is saved; the checks continue on the next run and the report goes out once they are done. "
              "(Use --allow-unchecked to override.)")
        return
    ranked = ranked_leads(conn, args.min_confidence, args.locality)
    now = db.utcnow()
    body, stats = report.build_report(conn, ranked, now, load_meta(), top=args.top, place=args.locality.title())
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")
    url = None
    if args.post:
        try:
            url = github.post_issue(stats["title"], body)
        except FetchError as e:
            sys.exit(f"REPORT NOT POSTED: {e}")
        print("posted:", url)
    if not args.dry_run:                       # remembered only after a successful post
        report.save_snapshot(conn, ranked, now, stats, url)
    print(f"{stats['kind']} report: {stats['n_leads']} leads, {stats['n_new']} new -> {out}"
          + ("  (dry run, not remembered)" if args.dry_run else ""))


def cmd_leads(args):
    ok = ranked_leads(open_db(args), args.min_confidence, args.locality)
    if args.top:
        ok = ok[:args.top]
    leadlist.export_csv(ok, args.out)
    print(f"{len(ok)} leads written to {args.out}, best first (contains phone numbers: keep it private)")
    for l in ok[:5]:
        print(f"  {l['score']:5.1f}  {l['name']}  ({l['why'].split(';')[0]})")


def main(argv=None):
    p = argparse.ArgumentParser(prog="leads", description="Neelankarai local business lead finder")
    p.add_argument("--db", default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db").set_defaults(fn=cmd_init_db)

    s = sub.add_parser("fetch", help="download one source into data/raw")
    s.add_argument("--source", choices=sorted(LOADERS), required=True)
    s.add_argument("--locality", default="neelankarai")
    s.add_argument("--out")
    s.add_argument("--release", help="overture: release name (default: latest)")
    s.add_argument("--pbf-file", help="osm: use this local .osm.pbf instead of downloading")
    s.add_argument("--force", action="store_true", help="osm: download again even if unchanged")
    s.set_defaults(fn=cmd_fetch)

    s = sub.add_parser("import")
    s.add_argument("--source", choices=sorted(LOADERS), required=True)
    s.add_argument("--file", required=True)
    s.add_argument("--locality", default="neelankarai")
    s.add_argument("--min-records", type=int)
    s.set_defaults(fn=cmd_import)

    sub.add_parser("match").set_defaults(fn=cmd_match)

    s = sub.add_parser("update", help="fetch + import + match for both sources")
    s.add_argument("--locality", default="neelankarai")
    s.add_argument("--skip", nargs="*", default=[], choices=sorted(LOADERS))
    s.add_argument("--release")
    s.add_argument("--pbf-file")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_update)

    s = sub.add_parser("check-websites", help="look for hidden/broken websites among candidate leads")
    s.add_argument("--min-confidence", type=float, default=0.7)
    s.add_argument("--limit", type=int, help="check at most this many businesses")
    s.add_argument("--max-minutes", type=float, help="stop starting new checks after this long")
    s.add_argument("--workers", type=int, default=16)
    s.set_defaults(fn=cmd_check_websites)

    s = sub.add_parser("search", help="search the leads from the command line (no AI needed)")
    s.add_argument("text", nargs="*", help="words that must all appear in the name, address or type")
    s.add_argument("--category", help="business type, e.g. dental, restaurant, salon")
    s.add_argument("--website", choices=["broken", "none", "possible"])
    s.add_argument("--min-score", type=float, default=0)
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--phones", action="store_true", help="show phone numbers (personal data)")
    s.set_defaults(fn=cmd_search)

    s = sub.add_parser("details", help="everything known about one business (name or entity_id)")
    s.add_argument("business", nargs="+")
    s.add_argument("--phones", action="store_true")
    s.set_defaults(fn=cmd_details)

    s = sub.add_parser("html", help="write a searchable web page of the leads (open it in a browser)")
    s.add_argument("--out", default=str(ROOT / "data" / "leads.html"))
    s.add_argument("--phones", action="store_true", help="include phone numbers (personal data: keep private)")
    s.set_defaults(fn=cmd_html)

    s = sub.add_parser("domains", help="audit which websites count as shared brand sites or as platforms")
    s.add_argument("--top", type=int, default=25)
    s.set_defaults(fn=cmd_domains)

    sub.add_parser("mcp", help="run the read-only MCP server (stdio) for Claude and other MCP clients").set_defaults(fn=cmd_mcp)

    s = sub.add_parser("stats")
    s.add_argument("--min-confidence", type=float, default=0.7)
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("report", help="build the report (and optionally post it as a GitHub Issue)")
    s.add_argument("--min-confidence", type=float, default=0.7)
    s.add_argument("--top", type=int, default=50)
    s.add_argument("--locality", default="neelankarai")
    s.add_argument("--out", default=str(ROOT / "data" / "report.md"))
    s.add_argument("--post", action="store_true", help="post as a GitHub Issue (needs GITHUB_TOKEN/GITHUB_REPOSITORY)")
    s.add_argument("--dry-run", action="store_true", help="write the file but do not remember this report")
    s.add_argument("--allow-unchecked", action="store_true", help="report even if website checks are incomplete")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("leads")
    s.add_argument("--min-confidence", type=float, default=0.7)
    s.add_argument("--out", default=str(ROOT / "data" / "leads.csv"))
    s.add_argument("--top", type=int, help="write only the best N leads")
    s.add_argument("--locality", default="neelankarai")
    s.set_defaults(fn=cmd_leads)

    args = p.parse_args(argv)
    args.fn(args)
