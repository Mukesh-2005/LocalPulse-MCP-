-- Schema v1. Every table is created inside one transaction by leads.db.migrate().

-- One "entity" = one real-world business, possibly seen in several sources.
CREATE TABLE entities (
    id            INTEGER PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    is_chain      INTEGER NOT NULL DEFAULT 0,
    verified      TEXT CHECK (verified IN ('confirmed', 'rejected')),
    verified_note TEXT
);

-- One row per record in a source. Identity = (source, source_id).
-- OSM ids are only unique per type, so osm source_id is "node/123", "way/123".
CREATE TABLE places (
    id             INTEGER PRIMARY KEY,
    source         TEXT NOT NULL CHECK (source IN ('osm', 'overture')),
    source_id      TEXT NOT NULL,
    locality       TEXT NOT NULL,
    entity_id      INTEGER REFERENCES entities (id),
    name           TEXT NOT NULL,
    name_norm      TEXT NOT NULL,
    category       TEXT,
    address        TEXT,
    lat            REAL,
    lon            REAL,
    phones         TEXT NOT NULL DEFAULT '[]',   -- JSON list, normalised +91...
    websites       TEXT NOT NULL DEFAULT '[]',   -- JSON list, the business's own sites
    socials        TEXT NOT NULL DEFAULT '[]',   -- JSON list, social pages / directory listings
    emails         TEXT NOT NULL DEFAULT '[]',
    brand          TEXT,
    confidence     REAL,                         -- Overture only
    source_version INTEGER,                      -- OSM object version only
    raw            TEXT,                         -- small JSON blob of source-specific fields
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    missing_since  TEXT,
    UNIQUE (source, source_id)
);
CREATE INDEX idx_places_entity   ON places (entity_id);
CREATE INDEX idx_places_locality ON places (locality, source);

-- One row per import, so the report can tell "first run (seeding)" from a normal run.
CREATE TABLE runs (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    locality    TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    n_records   INTEGER NOT NULL,
    n_new       INTEGER NOT NULL,
    n_missing   INTEGER NOT NULL,
    is_seed     INTEGER NOT NULL
);
