"""Fetch OpenStreetMap businesses for a locality from a Geofabrik regional extract.

Why a file and not live Overpass queries: the free Overpass servers are overloaded and refuse automated
clients. The Geofabrik file is refreshed about daily and has no rate limits.
The big file is cached in data/cache; it is re-downloaded only when Geofabrik's copy has changed.
"""
import datetime as dt
import email.utils
import json
import pathlib
import sys

from . import net, osm_pbf


def _age_days(last_modified_header):
    try:
        when = email.utils.parsedate_to_datetime(last_modified_header)
    except (TypeError, ValueError):
        return None
    return (dt.datetime.now(dt.timezone.utc) - when).total_seconds() / 86400


def get_extract(url, cache_dir, force=False, log=print):
    """Return (local_path, last_modified_header). Reuses the cached copy if the remote is unchanged."""
    cache_dir = pathlib.Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    name = url.rstrip("/").rsplit("/", 1)[-1]
    path, meta_path = cache_dir / name, cache_dir / (name + ".meta.json")
    h = net.head(url)
    remote = {"last_modified": h.get("Last-Modified"), "size": int(h.get("Content-Length") or 0)}
    if not force and path.exists() and meta_path.exists():
        if json.loads(meta_path.read_text()) == remote and path.stat().st_size == remote["size"]:
            log(f"OSM extract unchanged ({remote['last_modified']}), using the cached copy.")
            return path, remote["last_modified"]
    log(f"Downloading OSM extract ({remote['size'] / 1e6:.0f} MB) ...")
    net.download(url, path)
    meta_path.write_text(json.dumps(remote))
    return path, remote["last_modified"]


def fetch_osm(locality, out_path, cache_dir, pbf_file=None, force=False, log=print):
    """Write the locality's OSM business elements to out_path (JSON). Returns a metadata dict."""
    if pbf_file:
        path = pathlib.Path(pbf_file)
        last_modified = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).strftime(
            "%a, %d %b %Y %H:%M:%S GMT")
    else:
        path, last_modified = get_extract(locality["osm_extract_url"], cache_dir, force, log)

    def progress(blocks, nodes, found):
        log(f"  ... {blocks} blocks, {nodes / 1e6:.0f}M nodes read, {found} businesses so far")

    log(f"Reading {path.name} for businesses within {locality['radius_m'] / 1000:g} km of "
        f"{locality['name']} (pure Python, takes several minutes) ...")
    try:
        elements = osm_pbf.extract(path, locality["lat"], locality["lon"], locality["radius_m"], progress)
    except (ValueError, OSError, IndexError) as e:
        raise net.FetchError(f"could not read OSM file {path}: {e}")

    out_path = pathlib.Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    tmp.write_text(json.dumps(elements), encoding="utf-8")
    tmp.replace(out_path)

    age = _age_days(last_modified)
    max_age = locality.get("max_age_days", {}).get("osm", 4)
    meta = {"source": "osm", "extract": path.name, "extract_last_modified": last_modified,
            "extract_age_days": None if age is None else round(age, 1),
            "stale": age is not None and age > max_age, "records": len(elements)}
    out_path.with_name(out_path.stem + ".meta.json").write_text(json.dumps(meta, indent=2))
    if meta["stale"]:
        print(f"WARNING: the OSM extract is {age:.1f} days old (limit {max_age}). "
              "Geofabrik may have stopped updating.", file=sys.stderr)
    return meta
