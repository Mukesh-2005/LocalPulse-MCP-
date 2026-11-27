"""Fetch Overture Maps 'places' for a locality, reading only the needed area from the public cloud files.

Needs DuckDB (pip install duckdb). Overture publishes a new release about monthly; the latest one is found
from its public STAC catalog. Records are written in the format leads.loaders.load_overture expects.
"""
import datetime as dt
import json
import math
import pathlib
import re

from . import net

STAC_CATALOG = "https://stac.overturemaps.org/catalog.json"
PLACES_GLOB = "s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"


def _jsonable(o):
    """DuckDB can hand back Decimal/date values that plain json cannot store."""
    import decimal
    if isinstance(o, decimal.Decimal):
        return float(o)
    return str(o)


def latest_release():
    cat = net.get_json(STAC_CATALOG)
    rel = cat.get("latest")
    if not rel:
        raise net.FetchError("Overture catalog did not name a latest release")
    return rel


def _query(table_source, box):
    return f"""
SELECT id,
       names."primary"                       AS name,
       taxonomy."primary"                    AS category,
       basic_category,
       confidence,
       phones, websites, socials, emails, operating_status,
       addresses[1].freeform                 AS addr,
       bbox.xmin                             AS lon,
       bbox.ymin                             AS lat,
       brand.names."primary"                 AS brand,
       list_transform(sources, lambda s: s.dataset) AS src,
       list_transform(sources, lambda s: s.license) AS lic
FROM {table_source}
WHERE bbox.xmin BETWEEN {box[2]} AND {box[3]}
  AND bbox.ymin BETWEEN {box[0]} AND {box[1]}
"""


def fetch_overture(locality, out_path, release=None, source=None, log=print):
    """Write the locality's Overture places to out_path (JSON). Returns a metadata dict.

    `source` (a parquet path/glob) overrides the cloud location; used by tests.
    """
    try:
        import duckdb
    except ImportError:
        raise net.FetchError("DuckDB is not installed. Run: pip install duckdb")

    if source is None:
        release = release or latest_release()
        source = PLACES_GLOB.format(release=release)
    log(f"Overture release {release or '(local file)'}: reading places near {locality['name']} ...")

    lat, lon, r = locality["lat"], locality["lon"], locality["radius_m"]
    pad = 1.15 * r / 111_320.0
    box = (lat - pad, lat + pad, lon - pad / math.cos(math.radians(lat)), lon + pad / math.cos(math.radians(lat)))

    out_path = pathlib.Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    con = duckdb.connect()
    try:
        if source.startswith("s3://"):
            con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2';")
        sql = _query(f"read_parquet('{source}', hive_partitioning=1)", box)
        rows = con.execute(sql).fetchall()
        cols = [d[0] for d in con.description]
    except (duckdb.BinderException, duckdb.CatalogException) as e:
        # Overture has renamed columns between releases before (categories -> taxonomy), so fail loudly.
        raise net.FetchError(f"Overture's data layout does not match what we expect "
                             f"(did the schema change in this release?): {e}")
    except duckdb.Error as e:
        raise net.FetchError(f"Could not read Overture data (network, permissions or a blocked "
                             f"DuckDB extension): {e}")
    finally:
        con.close()

    records = [dict(zip(cols, row)) for row in rows]
    tmp.write_text(json.dumps(records, ensure_ascii=False, default=_jsonable), encoding="utf-8")
    tmp.replace(out_path)

    age = None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", release or "")
    if m:
        age = (dt.date.today() - dt.date.fromisoformat(m.group(1))).days
    max_age = locality.get("max_age_days", {}).get("overture", 60)
    meta = {"source": "overture", "release": release, "release_age_days": age,
            "stale": age is not None and age > max_age, "records": len(records)}
    out_path.with_name(out_path.stem + ".meta.json").write_text(json.dumps(meta, indent=2))
    return meta
