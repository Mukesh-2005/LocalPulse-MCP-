"""Turn raw source records into the common 'place' dict that leads.db.import_places expects.

Input formats (produced by the fetchers, Stage 2):
  osm:      [{"type": "node", "id": 1, "version": 3, "lat": .., "lon": .., "tags": {...}}, ...]
  overture: [{"id": .., "name": .., "category": .., "basic_category": .., "confidence": ..,
              "phones": [..], "websites": [..], "socials": [..], "emails": [..],
              "addr": .., "lat": .., "lon": .., "src": [..], "brand": ..(optional)}, ...]
Both loaders drop nameless records and records outside the locality radius,
and return (places, skipped_counts).
"""
import collections

from .normalize import haversine_m, normalize_name, normalize_phone, split_links, split_phones

OSM_CATEGORY_KEYS = ("shop", "amenity", "craft", "office", "healthcare", "tourism")
OSM_PHONE_KEYS = ("phone", "contact:phone", "contact:mobile", "mobile")
OSM_WEB_KEYS = ("website", "contact:website", "url")
OSM_SOCIAL_KEYS = ("contact:facebook", "contact:instagram", "facebook", "instagram", "contact:twitter")


def _phones(values, std="44"):
    out = []
    for v in values:
        for part in split_phones(v):
            n = normalize_phone(part, std)
            if n:
                out.append(n)
    return list(dict.fromkeys(out))


def _inside(locality, lat, lon):
    return haversine_m(locality["lat"], locality["lon"], lat, lon) <= locality["radius_m"]


def load_osm(records, locality):
    places, skipped = [], collections.Counter()
    std = locality.get("std_code", "44")
    for r in records:
        tags = r.get("tags") or {}
        name = (tags.get("name") or "").strip()
        if not name:
            skipped["no_name"] += 1
            continue
        if r.get("lat") is None or r.get("lon") is None:
            skipped["no_coords"] += 1
            continue
        if not _inside(locality, r["lat"], r["lon"]):
            skipped["outside_radius"] += 1
            continue
        category = next((f"{k}={tags[k]}" for k in OSM_CATEGORY_KEYS if k in tags), None)
        addr = tags.get("addr:full") or ", ".join(
            tags[k] for k in ("addr:housenumber", "addr:street", "addr:suburb", "addr:city") if tags.get(k))
        sites, socials = split_links([tags[k] for k in OSM_WEB_KEYS if k in tags],
                                     [tags[k] for k in OSM_SOCIAL_KEYS if k in tags])
        email = tags.get("email") or tags.get("contact:email")
        places.append({
            "source_id": f"{r['type']}/{r['id']}", "name": name, "name_norm": normalize_name(name),
            "category": category, "address": addr or None, "lat": r["lat"], "lon": r["lon"],
            "phones": _phones([tags[k] for k in OSM_PHONE_KEYS if k in tags], std),
            "websites": sites, "socials": socials, "emails": [email] if email else [],
            "brand": tags.get("brand") or tags.get("brand:wikidata"),
            "confidence": None, "source_version": r.get("version"), "raw": tags,
        })
    return places, dict(skipped)


def load_overture(records, locality):
    places, skipped = [], collections.Counter()
    std = locality.get("std_code", "44")
    for r in records:
        name = (r.get("name") or "").strip()
        if not name:
            skipped["no_name"] += 1
            continue
        if r.get("lat") is None or r.get("lon") is None:
            skipped["no_coords"] += 1
            continue
        if not _inside(locality, r["lat"], r["lon"]):
            skipped["outside_radius"] += 1
            continue
        sites, socials = split_links(r.get("websites"), r.get("socials"))
        places.append({
            "source_id": r["id"], "name": name, "name_norm": normalize_name(name),
            "category": r.get("category"), "address": r.get("addr"), "lat": r["lat"], "lon": r["lon"],
            "phones": _phones(r.get("phones") or [], std),
            "websites": sites, "socials": socials, "emails": r.get("emails") or [],
            "brand": r.get("brand"), "confidence": r.get("confidence"), "source_version": None,
            "raw": {"basic_category": r.get("basic_category"), "operating_status": r.get("operating_status"),
                    "datasets": r.get("src"), "licenses": r.get("lic")},
        })
    return places, dict(skipped)


LOADERS = {"osm": load_osm, "overture": load_overture}
