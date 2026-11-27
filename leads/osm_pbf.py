"""Pure-Python reader for OpenStreetMap .osm.pbf files (no compiled dependencies).

Reads one file in a single pass and returns the businesses (shops, food places, clinics, offices,
hotels, crafts) within `radius_m` of a point, in the format leads.loaders.load_osm expects.
Ways get the average position of their nodes. Relations are skipped (a small share of businesses).

It is slower than pyosmium (several minutes for a 560 MB regional file) but works anywhere Python does,
including locked-down Windows machines where compiled libraries are blocked.
"""
import math
import struct
import zlib
from itertools import accumulate

from .normalize import haversine_m

BUSINESS_AMENITIES = {"restaurant", "cafe", "fast_food", "bar", "pub", "ice_cream", "food_court", "clinic",
                      "dentist", "doctors", "pharmacy", "veterinary"}


def wanted(tags):
    if "shop" in tags or "craft" in tags or "office" in tags or "healthcare" in tags:
        return True
    if tags.get("amenity") in BUSINESS_AMENITIES:
        return True
    return tags.get("tourism") in ("hotel", "guest_house")


def _varint(buf, pos):
    r = s = 0
    while True:
        b = buf[pos]
        pos += 1
        r |= (b & 0x7F) << s
        if b < 0x80:
            return r, pos
        s += 7


def _fields(buf):
    pos, n = 0, len(buf)
    while pos < n:
        key, pos = _varint(buf, pos)
        f, w = key >> 3, key & 7
        if w == 0:
            v, pos = _varint(buf, pos)
        elif w == 2:
            ln, pos = _varint(buf, pos)
            v = buf[pos:pos + ln]
            pos += ln
        elif w == 1:
            v = buf[pos:pos + 8]
            pos += 8
        elif w == 5:
            v = buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported protobuf wire type {w}")
        yield f, w, v


def _packed(buf):
    out, pos, n = [], 0, len(buf)
    while pos < n:
        r = s = 0
        while True:
            b = buf[pos]
            pos += 1
            r |= (b & 0x7F) << s
            if b < 0x80:
                break
            s += 7
        out.append(r)
    return out


def _zz(v):
    return (v >> 1) ^ -(v & 1)


class _Extractor:
    def __init__(self, lat, lon, radius_m):
        self.lat, self.lon, self.radius = lat, lon, radius_m
        pad = 1.15 * radius_m / 111_320.0                      # degrees, a little more than the radius
        padlon = pad / max(math.cos(math.radians(lat)), 0.01)
        self.bb = (lat - pad, lat + pad, lon - padlon, lon + padlon)
        self.out = []
        self.nodeloc = {}
        self.nodes_seen = 0

    def inside_bbox(self, la, lo):
        b = self.bb
        return b[0] <= la <= b[1] and b[2] <= lo <= b[3]

    def block(self, data):
        strings, groups = [], []
        gran, lat_off, lon_off = 100, 0, 0
        for f, _, v in _fields(data):
            if f == 1:
                strings = [x for ff, _, x in _fields(v) if ff == 1]
            elif f == 2:
                groups.append(v)
            elif f == 17:
                gran = v
            elif f == 19:
                lat_off = v
            elif f == 20:
                lon_off = v

        def s(i):
            return strings[i].decode("utf-8", "replace")

        for g in groups:
            for f, _, v in _fields(g):
                if f == 2:
                    self.dense(v, s, gran, lat_off, lon_off)
                elif f == 3:
                    self.way(v, s)

    def dense(self, buf, s, gran, lat_off, lon_off):
        ids = lats = lons = kv = vers = None
        for f, _, v in _fields(buf):
            if f == 1:
                ids = list(accumulate(_zz(x) for x in _packed(v)))
            elif f == 8:
                lats = list(accumulate(_zz(x) for x in _packed(v)))
            elif f == 9:
                lons = list(accumulate(_zz(x) for x in _packed(v)))
            elif f == 10:
                kv = _packed(v)
            elif f == 5:
                for ff, _, vv in _fields(v):
                    if ff == 1:
                        vers = _packed(vv)
        if ids is None:
            return
        self.nodes_seen += len(ids)
        i = 0
        for k in range(len(ids)):
            tags = None
            if kv:
                while kv[i] != 0:
                    if tags is None:
                        tags = {}
                    tags[s(kv[i])] = s(kv[i + 1])
                    i += 2
                i += 1
            la = 1e-9 * (lat_off + gran * lats[k])
            lo = 1e-9 * (lon_off + gran * lons[k])
            if self.inside_bbox(la, lo):
                self.nodeloc[ids[k]] = (la, lo)
                if tags and wanted(tags) and haversine_m(self.lat, self.lon, la, lo) <= self.radius:
                    self.out.append({"type": "node", "id": ids[k], "version": vers[k] if vers else None,
                                     "lat": la, "lon": lo, "tags": tags})

    def way(self, buf, s):
        wid = ks = vs = refs = ver = None
        for f, _, v in _fields(buf):
            if f == 1:
                wid = v
            elif f == 2:
                ks = _packed(v)
            elif f == 3:
                vs = _packed(v)
            elif f == 8:
                refs = v
            elif f == 4:
                for ff, _, vv in _fields(v):
                    if ff == 1:
                        ver = vv
        if not ks or refs is None:
            return
        tags = {s(a): s(b) for a, b in zip(ks, vs)}
        if not wanted(tags):
            return
        pts = [self.nodeloc[r] for r in accumulate(_zz(x) for x in _packed(refs)) if r in self.nodeloc]
        if not pts:
            return
        la = sum(p[0] for p in pts) / len(pts)
        lo = sum(p[1] for p in pts) / len(pts)
        if haversine_m(self.lat, self.lon, la, lo) <= self.radius:
            self.out.append({"type": "way", "id": wid, "version": ver, "lat": la, "lon": lo, "tags": tags})


def extract(path, lat, lon, radius_m, progress=None):
    """Return the business elements within radius_m of (lat, lon) from an .osm.pbf file."""
    ex = _Extractor(lat, lon, radius_m)
    blocks = 0
    with open(path, "rb") as fh:
        while True:
            head = fh.read(4)
            if not head:
                break
            if len(head) < 4:
                raise ValueError("truncated PBF file (bad block header)")
            hl = struct.unpack(">I", head)[0]
            typ, dsz = None, 0
            for f, _, v in _fields(fh.read(hl)):
                if f == 1:
                    typ = v
                elif f == 3:
                    dsz = v
            blob = fh.read(dsz)
            if len(blob) < dsz:
                raise ValueError("truncated PBF file (incomplete block)")
            if typ != b"OSMData":
                continue
            raw = None
            for f, _, v in _fields(blob):
                if f == 1:
                    raw = v
                elif f == 3:
                    raw = zlib.decompress(v)
            if raw is None:
                raise ValueError("unsupported PBF compression (only raw and zlib are handled)")
            ex.block(raw)
            blocks += 1
            if progress and blocks % 500 == 0:
                progress(blocks, ex.nodes_seen, len(ex.out))
    return ex.out
