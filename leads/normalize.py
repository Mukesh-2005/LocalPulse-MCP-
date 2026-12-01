"""Cleaning helpers: names, phone numbers, URLs, distances."""
import math
import re
import unicodedata
from urllib.parse import urlparse

LEGAL_WORDS = {"pvt", "ltd", "private", "limited", "llp", "inc", "the"}


def _keep(ch):
    # Letters, numbers and combining marks (so Tamil vowel signs survive).
    return unicodedata.category(ch)[0] in "LNM"


def normalize_name(name):
    """'Sri Krishna Sweets Pvt. Ltd.' -> 'srikrishnasweets'. Safe for Tamil text."""
    if not name:
        return ""
    spaced = "".join(ch if _keep(ch) else " " for ch in name.casefold())
    return "".join(t for t in spaced.split() if t not in LEGAL_WORDS)


def split_phones(raw):
    if not raw:
        return []
    return [p for p in re.split(r"[;,/|]| or ", raw) if p.strip()]


def normalize_phone(raw, std="44"):
    """Return '+91XXXXXXXXXX' or None. 8-digit numbers are assumed local to `std` (Chennai = 44)."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("0091"):
        d = d[4:]
    elif d.startswith("91") and len(d) >= 12:
        d = d[2:]
    if d.startswith("0"):
        d = d[1:]
    if len(d) == 10 and d[0] in "6789":      # mobile
        return "+91" + d
    if len(d) == 10 and d[0] in "12345":     # landline with STD code
        return "+91" + d
    if len(d) == 8 and d[0] in "234567":     # local landline
        return "+91" + std + d
    return None


# Hosts that are not the business's own website.
NON_OWN_HOSTS = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "twitter.com", "x.com",
    "linkedin.com", "youtube.com", "youtu.be", "wa.me", "whatsapp.com", "linktr.ee",
    "g.page", "business.site", "goo.gl", "justdial.com", "zomato.com", "swiggy.com",
    "tripadvisor.com", "sulekha.com", "indiamart.com",
    # listing / booking directories (a listing is not the business's own website)
    "timescity.com", "placestars.com", "dineout.co.in", "magicpin.in", "practo.com", "lybrate.com",
    "yellowpages.in", "booking.com", "makemytrip.com", "agoda.com", "restaurantguru.com", "nearbuy.com",
    "eazydiner.com", "bookmyshow.com", "wanderlog.com", "foursquare.com", "yelp.com",
    # hotel / stay / travel booking platforms (the property has a listing page, not its own site)
    "oyorooms.com", "fabhotels.com", "treebo.com", "goibibo.com", "cleartrip.com", "ixigo.com", "yatra.com",
    "trivago.in", "trivago.com", "hotels.com", "expedia.com", "airbnb.com", "airbnb.co.in", "trip.com", "zostel.com",
    # shopping marketplaces (a seller page is not the shop's own site)
    "amazon.in", "amazon.com", "flipkart.com", "meesho.com", "myntra.com", "snapdeal.com", "indiamart.com",
    "tradeindia.com", "exportersindia.com",
    # doctor / health / service listing platforms
    "getmy.clinic", "credihealth.com", "1mg.com", "pharmeasy.in", "netmeds.com", "docplexus.com", "medindia.net",
    "urbancompany.com", "housejoy.in", "wedmegood.com", "weddingwire.in", "shaadisaga.com",
    # property portals, local-business listing portals, map and data sites
    "99acres.com", "magicbricks.com", "housing.com", "nobroker.in", "commonfloor.com", "squareyards.com",
    "asklaila.com", "hotfrog.in", "tupalo.com", "cityinfo.in", "mappls.com", "mapmyindia.com", "waze.com",
    "openstreetmap.org", "wikipedia.org", "wikidata.org", "maps.apple.com",
    # small-business listing / mini-page vendors
    "ueniweb.com", "singleinterface.com",
    # more social and link-in-bio sites
    "pinterest.com", "tiktok.com", "threads.net", "t.me", "telegram.me", "snapchat.com", "quora.com", "reddit.com",
    "linkin.bio", "lnk.bio", "bio.link", "taplink.cc", "beacons.ai", "campsite.bio",
    # link shorteners and deep-link services (they hide the real target)
    "bit.ly", "tinyurl.com", "t.co", "g.co", "rb.gy", "cutt.ly", "is.gd", "ow.ly", "wa.link", "onelink.me",
    "app.link", "page.link", "zoma.to", "swiggy.link", "maps.app.goo.gl",
)


# Real social platforms: a business active on these is online, unlike a mere directory listing.
SOCIAL_HOSTS = ("facebook.com", "fb.com", "fb.me", "instagram.com", "twitter.com", "x.com", "linkedin.com",
                "youtube.com", "youtu.be", "wa.me", "whatsapp.com", "linktr.ee")


def is_social(entry):
    """True for a social-platform URL or a plain handle ('@shop'); False for directory listings."""
    e = (entry or "").strip().lower()
    if not e:
        return False
    if "/" not in e and "." not in e:
        return True                                  # a bare handle
    host = e.split("/")[0]
    return any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS)


def normalize_url(raw):
    """Return (canonical 'host/path', is_own_site) or (None, False)."""
    s = (raw or "").strip()
    if not s:
        return None, False
    if "://" not in s:
        s = "http://" + s
    p = urlparse(s)
    host = (p.hostname or "").lower()
    if not host or "." not in host:
        return None, False
    path = p.path.rstrip("/")
    canon = host + path + (("?" + p.query) if p.query else "")
    non_own = any(host == h or host.endswith("." + h) for h in NON_OWN_HOSTS)
    if (host == "google.com" or host.endswith(".google.com")) and host != "sites.google.com":
        non_own = True                     # any Google page (search, maps, business profile); Google Sites is a real site
    return canon, not non_own


def split_links(urls, socials):
    """Sort URLs into (own websites, social/listing pages). Facebook etc. never count as a website."""
    sites, soc = [], []
    for u in urls or []:
        canon, own = normalize_url(u)
        if canon is None:
            continue
        (sites if own else soc).append(canon)
    for s in socials or []:
        s = (s or "").strip()
        if not s:
            continue
        if "/" in s and "." in s:               # a URL: store it the same way as other links
            canon, _ = normalize_url(s)
            s = canon or s
        soc.append(s)                           # otherwise a plain handle like "@shop", kept as is
    return list(dict.fromkeys(sites)), list(dict.fromkeys(soc))


def haversine_m(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(a))
