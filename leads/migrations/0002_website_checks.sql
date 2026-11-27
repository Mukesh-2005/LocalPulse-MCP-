-- Website checks: evidence per URL, plus one summary status per business.

CREATE TABLE website_checks (
    id          INTEGER PRIMARY KEY,
    entity_id   INTEGER NOT NULL REFERENCES entities (id),
    kind        TEXT NOT NULL CHECK (kind IN ('known', 'guess')),   -- listed in a source / guessed from the name
    url         TEXT NOT NULL,
    outcome     TEXT NOT NULL,   -- ok_https, ok_http_only, redirect_to_social, ssl_error, dns_fail, timeout,
                                 -- http_4xx, http_5xx, parked, error
    http_status INTEGER,
    final_url   TEXT,
    evidence    TEXT,            -- phone_match | name_match | NULL
    checked_at  TEXT NOT NULL,
    UNIQUE (entity_id, url)
);
CREATE INDEX idx_website_checks_entity ON website_checks (entity_id);

CREATE TABLE entity_web_status (
    entity_id  INTEGER PRIMARY KEY REFERENCES entities (id),
    status     TEXT NOT NULL CHECK (status IN
               ('none_found', 'found_confirmed', 'found_possible', 'known_ok', 'known_broken', 'known_unclear')),
    website    TEXT,             -- the site that decided the status, if any
    checked_at TEXT NOT NULL
);
