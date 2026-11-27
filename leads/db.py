"""SQLite connection, migrations and the import (upsert) logic."""
import json
import pathlib
import sqlite3
from datetime import datetime, timezone

MIGRATIONS = pathlib.Path(__file__).parent / "migrations"


class ImportRefused(Exception):
    """Raised when an import looks partial; nothing is written."""


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrate(conn):
    """Apply numbered .sql files that have not been applied yet. Safe to call every start."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version "
                 "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    conn.commit()
    done = {r[0] for r in conn.execute("SELECT version FROM schema_version")}
    applied = []
    for f in sorted(MIGRATIONS.glob("*.sql")):
        version = int(f.name.split("_")[0])
        if version in done:
            continue
        script = ("BEGIN;\n" + f.read_text(encoding="utf-8")
                  + f"\nINSERT INTO schema_version VALUES ({version}, '{utcnow()}');\nCOMMIT;")
        conn.executescript(script)
        applied.append(version)
    return applied


_COLS = ("source", "source_id", "locality", "name", "name_norm", "category", "address", "lat", "lon",
         "phones", "websites", "socials", "emails", "brand", "confidence", "source_version", "raw")


def import_places(conn, places, source, locality, min_records, now=None):
    """Upsert `places` (dicts from leads.loaders). All-or-nothing.

    - New (source, source_id): inserted with first_seen_at = now.
    - Existing: details refreshed, first_seen_at untouched, last_seen_at = now, missing cleared.
    - Records of this source/locality not seen this time get missing_since (never deleted).
    - Fewer than `min_records` records is treated as a failed/partial fetch and refused.
    """
    now = now or utcnow()
    unique = {p["source_id"]: p for p in places}
    if len(unique) < min_records:
        raise ImportRefused(
            f"{source}: only {len(unique)} records, expected at least {min_records}. "
            "Looks like a partial fetch, so nothing was written.")

    with conn:
        existing = {r[0] for r in conn.execute(
            "SELECT source_id FROM places WHERE source = ? AND locality = ?", (source, locality))}
        is_seed = 0 if existing or conn.execute(
            "SELECT 1 FROM runs WHERE source = ? AND locality = ?", (source, locality)).fetchone() else 1

        sql = ("INSERT INTO places (" + ", ".join(_COLS) + ", first_seen_at, last_seen_at) VALUES ("
               + ", ".join("?" * (len(_COLS) + 2)) + ") "
               "ON CONFLICT (source, source_id) DO UPDATE SET "
               + ", ".join(f"{c} = excluded.{c}" for c in _COLS if c not in ("source", "source_id"))
               + ", last_seen_at = excluded.last_seen_at, missing_since = NULL")
        for p in unique.values():
            row = []
            for c in _COLS:
                v = {"source": source, "locality": locality}.get(c, p.get(c))
                if c in ("phones", "websites", "socials", "emails"):
                    v = json.dumps(v or [], ensure_ascii=False)
                elif c == "raw" and not isinstance(v, (str, type(None))):
                    v = json.dumps(v, ensure_ascii=False)
                row.append(v)
            conn.execute(sql, row + [now, now])

        n_missing = conn.execute(
            "UPDATE places SET missing_since = ? WHERE source = ? AND locality = ? "
            "AND last_seen_at < ? AND missing_since IS NULL", (now, source, locality, now)).rowcount
        n_new = len(set(unique) - existing)
        conn.execute(
            "INSERT INTO runs (source, locality, started_at, finished_at, n_records, n_new, n_missing, is_seed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source, locality, now, utcnow(), len(unique), n_new, n_missing, is_seed))
    return {"records": len(unique), "new": n_new, "missing": n_missing, "is_seed": bool(is_seed)}
