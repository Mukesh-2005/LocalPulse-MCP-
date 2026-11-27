-- Reports: what each report contained, so the next one can say what is NEW since then.
CREATE TABLE reports (
    id         INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('baseline', 'weekly')),   -- the first report is a baseline, not "new"
    n_leads    INTEGER NOT NULL,
    n_new      INTEGER NOT NULL,
    issue_url  TEXT
);

-- The full lead list at the time of each report (not just the top 50).
CREATE TABLE report_leads (
    report_id INTEGER NOT NULL REFERENCES reports (id),
    entity_id INTEGER NOT NULL REFERENCES entities (id),
    score     REAL NOT NULL,
    PRIMARY KEY (report_id, entity_id)
);
