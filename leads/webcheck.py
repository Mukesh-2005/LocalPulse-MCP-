"""Website checker.

Two jobs for each candidate lead:
  1. Listed website(s): is it working, broken (domain gone / parked / just a redirect to Facebook), or unclear?
  2. No listed website: look for a hidden one by guessing likely domains from the business name, and accept a
     guess only with evidence on the page:
       confirmed = the business's phone number appears on the page
       possible  = every distinctive word of the name appears AND a Chennai-area word appears (needs a human look)

Politeness: identifying User-Agent, homepage only (so robots.txt is not in play), one page per site per run,
many different sites at once but each site only once or twice, a retry before calling a site dead. No search engines are scraped.
Note: "none found" means none found by this method, not that the business has no website.
"""
import concurrent.futures as cf
import html as htmllib
import http.client
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse

from . import net
from .normalize import NON_OWN_HOSTS

OK = {"ok_https", "ok_http_only"}
NO_REAL_SITE = {"dns_fail", "parked", "redirect_to_social"}   # evidence the listed site is not a real working site
RECHECK_DAYS = {"none_found": 30, "found_possible": 30, "found_confirmed": 90,
                "known_ok": 90, "known_broken": 14, "known_unclear": 7}

CHECKER_VERSION = 2          # bump when the rules change: older results are then re-checked on the next run

# Clear signs of a parked / for-sale domain. A page with these and little text is parked.
STRONG_PARKED = ("this domain is for sale", "buy this domain", "domain is for sale", "domain parking",
                 "parked free", "parked domain", "this domain may be for sale", "hugedomains", "sedo.com",
                 "domain name is available", "is available for purchase", "domain for sale")
# Placeholder wording that real (tiny, JavaScript-built) sites can also contain. It only counts when the page is
# tiny AND has no real title of its own.
WEAK_PARKED = ("future home of", "website coming soon", "coming soon", "under construction")

GENERIC_TOKENS = {"the", "and", "shop", "store", "stores", "chennai", "clinic", "clinics", "hospital", "restaurant",
                  "hotel", "cafe", "sweets", "bakery", "salon", "studio", "academy", "centre", "center", "care",
                  "mart", "fashion", "family", "multispeciality", "speciality", "pvt", "ltd", "private", "limited",
                  "india", "sri", "shri", "new", "royal", "super", "market", "fast", "food", "foods", "bar", "grill"}
TRAILING_GENERIC = ("clinic", "hospital", "restaurant", "hotel", "cafe", "sweets", "bakery", "salon", "studio",
                    "academy", "centre", "center", "stores", "store", "shop", "mart")
REGION_WORDS = ("chennai", "tamil nadu", "tamilnadu", "neelankarai", "injambakkam", "thiruvanmiyur", "sholinganallur",
                "besant nagar", "adyar", "velachery", "palavakkam", "perungudi", "thoraipakkam", "omr", "ecr")
TLDS = (".com", ".in", ".co.in")


@dataclass
class Page:
    outcome: str
    status: int = None
    final_url: str = None
    text: str = None          # visible text of the page (plus tel: numbers), None when no page was read
    title: str = ""


# ---------------------------------------------------------------- fetching
class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5


_OPENER = urllib.request.build_opener(_Redirects)


def looks_parked(title, text):
    text = text or ""
    title_l = (title or "").lower().strip()
    low = title_l + " " + text[:4000].lower()
    if len(text) < 1500 and any(p in low for p in STRONG_PARKED):
        return True
    if len(text) < 400 and any(p in low for p in WEAK_PARKED):
        # a real title means a real (if tiny) site; placeholders have no title or a placeholder one
        return not title_l or any(p in title_l for p in WEAK_PARKED) or title_l in ("welcome", "home", "index")
    return False


META_NAMES = r"(?:description|og:title|og:site_name|og:description)"


def html_to_text(raw):
    """Visible text, preceded by the page description tags and followed by every phone number hidden in links or
    structured data (tel: links, WhatsApp links, JSON-LD 'telephone'), because those are rarely in the visible text."""
    phones = re.findall(r'href=["\']tel:([^"\']+)', raw, flags=re.I)
    phones += re.findall(r'(?:wa\.me/|whatsapp\.com/send\?[^"\'\s]*?phone=)\+?(\d{10,15})', raw, flags=re.I)
    phones += re.findall(r'"telephone"\s*:\s*"([^"]+)"', raw, flags=re.I)
    phones += re.findall(r'"telephone"\s*:\s*\[([^\]]*)\]', raw, flags=re.I)
    meta = re.findall(r'(?is)<meta[^>]+(?:name|property)=["\']' + META_NAMES + r'["\'][^>]*?content=["\']([^"\']*)', raw)
    meta += re.findall(r'(?is)<meta[^>]+content=["\']([^"\']*)["\'][^>]*?(?:name|property)=["\']' + META_NAMES + r'["\']', raw)
    raw = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", htmllib.unescape(" ".join(meta) + " " + text) + " " + " ".join(phones)).strip()


def fetch_page(url, timeout=8, max_bytes=300_000):
    req = urllib.request.Request(url, headers={"User-Agent": net.USER_AGENT, "Accept": "text/html,*/*;q=0.5"})
    status = final = body = None
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            status, final = r.status, r.geturl()
            ctype = r.headers.get("Content-Type", "")
            body = r.read(max_bytes)
            charset = r.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as e:
        code = e.code
        outcome = "http_4xx" if 400 <= code < 500 else "http_5xx" if code >= 500 else "error"
        return Page(outcome, code, e.geturl())
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, ssl.SSLError):
            return Page("ssl_error")
        if isinstance(reason, socket.gaierror):
            return Page("dns_fail")
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return Page("timeout")
        return Page("error")
    except ssl.SSLError:
        return Page("ssl_error")
    except (socket.timeout, TimeoutError):
        return Page("timeout")
    except (ConnectionError, OSError, http.client.HTTPException, ValueError):
        return Page("error")

    host = (urlparse(final).hostname or "").lower()
    text = title = None
    if "html" in ctype.lower() or body[:200].lstrip().lower().startswith((b"<!doctype", b"<html")):
        raw = body.decode(charset, "replace")
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
        title = re.sub(r"\s+", " ", htmllib.unescape(m.group(1))).strip() if m else ""
        text = html_to_text(raw)
    if any(host == h or host.endswith("." + h) for h in NON_OWN_HOSTS):
        return Page("redirect_to_social", status, final, text, title or "")
    if looks_parked(title, text):
        return Page("parked", status, final, text, title or "")
    outcome = "ok_https" if final.startswith("https://") else "ok_http_only"
    return Page(outcome, status, final, text, title or "")


class HttpFetcher:
    def get(self, url):
        return fetch_page(url)

    def resolves(self, host):
        try:
            socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            return True
        except (OSError, UnicodeError):      # UnicodeError: invalid hostname (empty or over-long label)
            return False


# ---------------------------------------------------------------- checking one site
def _get_retry(fetcher, url):
    r = fetcher.get(url)
    if r.outcome in ("timeout", "error", "http_5xx"):      # one retry before believing it
        r = fetcher.get(url)
    return r


def check_site(fetcher, canon):
    """Check 'host/path'. Tries https, then http; one www. retry if the name does not resolve."""
    hosts = [canon] if canon.startswith("www.") else [canon, "www." + canon]
    last = Page("error")
    for host in hosts:
        for scheme in ("https", "http"):
            r = _get_retry(fetcher, f"{scheme}://{host}")
            last = r
            if r.outcome not in ("ssl_error", "error"):     # only these are worth trying plain http for
                break
        if last.outcome != "dns_fail":
            break
    return last


# ---------------------------------------------------------------- evidence on a page
def distinctive_tokens(name):
    toks = re.split(r"[^\w]+", name.casefold())
    return [t for t in toks if len(t) >= 3 and t not in GENERIC_TOKENS and not t.isdigit()]


def phone_evidence(page_text, phones):
    digits = re.sub(r"\D", "", page_text or "")
    return any(re.sub(r"\D", "", p)[-10:] in digits for p in phones if len(re.sub(r"\D", "", p)) >= 10)


def name_evidence(page, name):
    toks = distinctive_tokens(name)
    if not toks or max(len(t) for t in toks) < 4:
        return False
    head = ((page.title or "") + " " + (page.text or "")[:5000]).casefold()
    return all(t in head for t in toks) and any(w in head for w in REGION_WORDS)


def evidence(page, lead):
    if page.text is None:
        return None
    if phone_evidence(page.text, lead["phones"]):
        return "phone_match"
    if name_evidence(page, lead["name"]):
        return "name_match"
    return None


LEADING_GENERIC = ("the", "sri", "shri", "new", "hotel", "royal", "super")


def candidate_domains(name, limit=18):
    """Likely domains from a business name. 'Vikram Dental Care Clinic' gives names such as
    vikramdentalcare.com / .in / .co.in, with and without the trailing generic word, a leading 'Sri'/'The' dropped,
    a 'chennai' suffix, and a hyphenated form."""
    toks = [t for t in re.split(r"[^a-z0-9]+", normalize_name_ascii(name)) if t]
    if not toks:
        return []
    trimmed = list(toks)
    while len(trimmed) > 1 and trimmed[-1] in TRAILING_GENERIC:
        trimmed.pop()
    stripped = list(trimmed)
    while len(stripped) > 1 and stripped[0] in LEADING_GENERIC:
        stripped.pop(0)
    plain = ["".join(trimmed), "".join(toks)]
    if len(toks) >= 2:
        plain.append("".join(toks[:2]))
    plain.append("".join(stripped))
    # Too short (a generic name like 'abc') is not a safe guess, and too long is not a valid domain label.
    plain = [b for b in dict.fromkeys(plain) if 6 <= len(b) <= 60]
    bases = list(plain)
    if len(trimmed) >= 2 and 6 <= len("-".join(trimmed)) <= 60:
        bases.append("-".join(trimmed))                      # sri-sai-dental
    bases += [b + "chennai" for b in plain[:2] if len(b) + 7 <= 60]    # only names that were already long enough
    out = []
    for b in dict.fromkeys(bases):
        out.extend(b + tld for tld in TLDS)
    return out[:limit]


def normalize_name_ascii(name):
    """Latin letters/digits only, lower-case (Tamil-only names give no usable domain guess)."""
    return re.sub(r"[^a-z0-9 ]+", " ", (name or "").casefold())


# ---------------------------------------------------------------- one business
BUSINESS_BUDGET_S = 40      # stop trying more sites for one business after this long


def check_known(fetcher, lead):
    checks = []
    started = time.time()
    for canon in lead["websites"][:4]:
        if checks and time.time() - started > BUSINESS_BUDGET_S:
            break
        p = check_site(fetcher, canon)
        checks.append({"kind": "known", "url": canon, "outcome": p.outcome, "http_status": p.status,
                       "final_url": p.final_url, "evidence": None})
    outcomes = [c["outcome"] for c in checks]
    if any(o in OK for o in outcomes):
        status, site = "known_ok", next(c["url"] for c in checks if c["outcome"] in OK)
    elif all(o in NO_REAL_SITE for o in outcomes):
        status, site = "known_broken", lead["websites"][0]
    else:
        status, site = "known_unclear", None
    return status, site, checks


def discover(fetcher, lead, cache):
    checks, best = [], None
    started = time.time()
    for dom in candidate_domains(lead["name"]):
        if time.time() - started > BUSINESS_BUDGET_S:
            break
        if dom in cache:
            p = cache[dom]
        else:
            if not (fetcher.resolves(dom) or fetcher.resolves("www." + dom)):
                cache[dom] = None
                continue
            p = cache[dom] = check_site(fetcher, dom)
        if p is None or p.outcome not in OK:
            continue
        ev = evidence(p, lead)
        checks.append({"kind": "guess", "url": dom, "outcome": p.outcome, "http_status": p.status,
                       "final_url": p.final_url, "evidence": ev})
        if ev == "phone_match":
            return "found_confirmed", dom, checks
        if ev == "name_match" and best is None:
            best = dom
    if best:
        return "found_possible", best, checks
    return "none_found", None, checks


def check_entity(fetcher, lead, cache):
    if lead["websites"]:
        status, site, checks = check_known(fetcher, lead)
        if status == "known_broken":
            # The listed address may just be old or mistyped: the business can have a working site elsewhere.
            d_status, d_site, d_checks = discover(fetcher, lead, cache)
            checks = checks + d_checks
            if d_status in ("found_confirmed", "found_possible"):
                return d_status, d_site, checks
        return status, site, checks
    return discover(fetcher, lead, cache)


# ---------------------------------------------------------------- run over the database
def due(now_ts, status_row, lead=None):
    """Is this business due for a (re)check?"""
    if status_row is None:
        return True
    if lead is not None and status_row["status"].startswith("known") and not lead["websites"]:
        return True            # its listed website was removed or reclassified (e.g. a directory page): look again
    if status_row["checker_version"] < CHECKER_VERSION and status_row["status"] in (
            "none_found", "found_possible", "known_broken"):
        return True            # checked with older, weaker rules: check again now
    age_days = (now_ts - time.mktime(time.strptime(status_row["checked_at"], "%Y-%m-%dT%H:%M:%SZ"))) / 86400
    return age_days >= RECHECK_DAYS[status_row["status"]]


def save(conn, entity_id, status, site, checks, now):
    with conn:
        for c in checks:
            conn.execute(
                "INSERT INTO website_checks (entity_id, kind, url, outcome, http_status, final_url, evidence, checked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (entity_id, url) DO UPDATE SET "
                "kind = excluded.kind, outcome = excluded.outcome, http_status = excluded.http_status, "
                "final_url = excluded.final_url, evidence = excluded.evidence, checked_at = excluded.checked_at",
                (entity_id, c["kind"], c["url"], c["outcome"], c["http_status"], c["final_url"], c["evidence"], now))
        conn.execute(
            "INSERT INTO entity_web_status (entity_id, status, website, checked_at, checker_version) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (entity_id) DO UPDATE SET status = excluded.status, "
            "website = excluded.website, checked_at = excluded.checked_at, "
            "checker_version = excluded.checker_version", (entity_id, status, site, now, CHECKER_VERSION))


def run_checks(conn, leads, fetcher, now, workers=16, limit=None, max_seconds=None, log=print):
    """Check the given leads (dicts from leadlist.build_leads). Returns a Counter of resulting statuses."""
    import collections
    now_ts = time.mktime(time.strptime(now, "%Y-%m-%dT%H:%M:%SZ"))
    rows = {r["entity_id"]: r for r in conn.execute("SELECT * FROM entity_web_status")}
    todo = [l for l in leads if due(now_ts, rows.get(l["entity_id"]), l)]
    todo.sort(key=lambda l: bool(l["websites"]))     # businesses with no listed website first: they are the leads
    if limit:
        todo = todo[:limit]
    log(f"website check: {len(todo)} businesses due ({len(leads) - len(todo)} recently checked)")
    cache = {}
    results = collections.Counter()
    deadline = time.time() + max_seconds if max_seconds else None

    def work(lead):
        if deadline and time.time() > deadline:
            return lead, None, None                # out of time: leave it for the next run
        try:
            return lead, check_entity(fetcher, lead, cache), None
        except Exception as e:                     # one bad record must not kill the whole run
            return lead, None, f"{type(e).__name__}: {e}"

    done = skipped = 0
    failed = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, l) for l in todo]
        for fut in cf.as_completed(futures):
            lead, res, err = fut.result()
            if err:
                failed.append((lead["name"], err))
                continue
            if res is None:
                skipped += 1
                continue
            status, site, checks = res
            save(conn, lead["entity_id"], status, site, checks, now)   # only this thread touches the database
            results[status] += 1
            done += 1
            if done % 100 == 0:
                log(f"  ... {done}/{len(todo)} checked")
    if skipped:
        log(f"time budget reached: {skipped} businesses wait for the next run")
    for name, err in failed[:10]:
        log(f"  could not check '{name}': {err}")
    if failed:
        log(f"{len(failed)} businesses could not be checked (they will be retried next run)")
    return results
