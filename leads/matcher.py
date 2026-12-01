"""Group place records that are the same real business (across and within sources),
and flag chains.

Coordinates in Overture are only approximate (a few streets off in the hand check),
so matching uses the name first, with generous distances, and a shared phone number.
Possible duplicates are grouped into one entity; nothing is ever deleted.
"""
import collections
import difflib
import json
import pathlib

from .normalize import haversine_m, normalize_name, normalize_url

CELL = 0.003            # degrees, about 330 m
NAME_RADIUS_M = 300     # same/similar name within this distance = same business
PHONE_RADIUS_M = 500    # same phone number within this distance = same business

# Names that are a category, not a brand: many shops legitimately share them.
GENERIC_NAMES = {
    "pharmacy", "medicals", "medical", "medicalshop", "clinic", "hospital", "supermarket", "restaurant",
    "hotel", "bakery", "salon", "stores", "store", "provision", "provisions", "generalstore",
    "departmentalstore", "mobiles", "tailors", "sweets", "fastfood", "cafe", "tiffin", "mess",
    "parlour", "beautyparlour", "gym", "stationery", "fancystore", "juiceshop", "teashop",
}


def names_match(a, b):
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 5 and short in long_:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


def _cell(lat, lon):
    return int(lat // CELL), int(lon // CELL)


def assign_entities(conn):
    """Give every place without an entity one. Returns (new_entities, merged_into_existing)."""
    index = collections.defaultdict(list)

    def add(entity_id, name_norm, phones, lat, lon):
        index[_cell(lat, lon)].append((entity_id, name_norm, phones, lat, lon))

    for r in conn.execute("SELECT entity_id, name_norm, phones, lat, lon FROM places "
                          "WHERE entity_id IS NOT NULL AND lat IS NOT NULL"):
        add(r["entity_id"], r["name_norm"], set(json.loads(r["phones"])), r["lat"], r["lon"])

    todo = conn.execute(
        "SELECT id, name_norm, phones, lat, lon, first_seen_at FROM places WHERE entity_id IS NULL "
        "ORDER BY CASE source WHEN 'osm' THEN 0 ELSE 1 END, confidence DESC, id").fetchall()
    created = merged = 0
    with conn:
        for p in todo:
            phones = set(json.loads(p["phones"]))
            eid = None
            if p["lat"] is not None:
                cx, cy = _cell(p["lat"], p["lon"])
                for dx in range(-2, 3):
                    for dy in range(-2, 3):
                        for (e_id, e_name, e_phones, e_lat, e_lon) in index.get((cx + dx, cy + dy), ()):
                            d = haversine_m(p["lat"], p["lon"], e_lat, e_lon)
                            if (d <= NAME_RADIUS_M and names_match(p["name_norm"], e_name)) or \
                               (d <= PHONE_RADIUS_M and phones & e_phones):
                                eid = e_id
                                break
                        if eid:
                            break
                    if eid:
                        break
            if eid is None:
                eid = conn.execute("INSERT INTO entities (first_seen_at) VALUES (?)",
                                   (p["first_seen_at"],)).lastrowid
                created += 1
            else:
                merged += 1
            conn.execute("UPDATE places SET entity_id = ? WHERE id = ?", (eid, p["id"]))
            if p["lat"] is not None:
                add(eid, p["name_norm"], phones, p["lat"], p["lon"])
    return created, merged


def load_seed_chains(path):
    """Returns (contains, starts_with). A plain line matches anywhere in a name (5+ letters, to avoid accidents).
    A line starting with ^ must match the START of the name and may be short, e.g. ^OYO matches 'OYO 4664 Karapakkam'."""
    contains, prefixes = [], []
    if not path or not pathlib.Path(path).exists():
        return contains, prefixes
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("^"):
            n = normalize_name(line[1:])
            if len(n) >= 3:
                prefixes.append(n)
        else:
            n = normalize_name(line)
            if len(n) >= 5:
                contains.append(n)
    return contains, prefixes


def shared_hosts(conn, threshold=3, ok_file=None):
    """{host: set(entity_id)} for websites used by `threshold` or more different businesses (www. ignored).

    Grouped by the FULL host, so free site builders (a.wixsite.com, b.wixsite.com ...) are correctly not 'shared':
    each business has its own subdomain. Hosts listed in `ok_file` are never treated as shared."""
    ok = set()
    if ok_file and pathlib.Path(ok_file).exists():
        ok = {l.strip().lower() for l in pathlib.Path(ok_file).read_text(encoding="utf-8").splitlines()
              if l.strip() and not l.startswith("#")}
    users = collections.defaultdict(set)
    for r in conn.execute("SELECT entity_id, websites FROM places WHERE entity_id IS NOT NULL AND missing_since IS NULL"):
        for u in json.loads(r["websites"]):
            canon, own = normalize_url(u)
            if canon and own:
                users[canon.split("/")[0].removeprefix("www.")].add(r["entity_id"])
    return {h: e for h, e in users.items() if len(e) >= threshold and h not in ok}


def mark_chains(conn, seed_file=None, threshold=3, shared_ok_file=None):
    """Flag entities that look like chains. Returns the number flagged.

    A business is a chain if: its source says it has a brand, OR its (non-generic) name belongs to
    `threshold` or more separate entities, OR it contains a name from the seed list.
    Also a chain: any business whose website is shared by 3 or more different businesses (a brand's store pages).
    Known limit: branch names with a locality suffix ('Naturals Adyar') only count as a chain through
    the seed list or the brand tag.
    """
    seeds, prefixes = load_seed_chains(seed_file)
    names_of = collections.defaultdict(set)
    branded = set()
    for r in conn.execute("SELECT entity_id, name_norm, brand FROM places "
                          "WHERE entity_id IS NOT NULL AND missing_since IS NULL"):
        names_of[r["entity_id"]].add(r["name_norm"])
        if r["brand"]:
            branded.add(r["entity_id"])
    count = collections.Counter(n for names in names_of.values() for n in names)

    chains = set(branded)
    for ents in shared_hosts(conn, 3, shared_ok_file).values():
        chains |= ents
    for eid, names in names_of.items():
        for n in names:
            if len(n) >= 4 and n not in GENERIC_NAMES and count[n] >= threshold:
                chains.add(eid)
            if any(s in n for s in seeds) or (prefixes and n.startswith(tuple(prefixes))):
                chains.add(eid)
    with conn:
        conn.execute("UPDATE entities SET is_chain = 0")
        conn.executemany("UPDATE entities SET is_chain = 1 WHERE id = ?", [(e,) for e in chains])
    return len(chains)
