-- Carbon: every file the system produced (2 Dec 2026)
--  carbon_exports keeps one row per PDF / Excel / ZIP that left the system: who, when, which period and stage,
--  the period status at that moment, the SHA-256 and size of the exact bytes, and where the copy is stored, so a
--  verifier can check that the file he received is the one the system produced.
BEGIN;

CREATE TABLE IF NOT EXISTS carbon_exports (
    id SERIAL PRIMARY KEY,
    reporting_period_id INTEGER NOT NULL,
    kind VARCHAR(20) NOT NULL,
    stage VARCHAR(20),
    template_id INTEGER,
    version INTEGER NOT NULL DEFAULT 1,
    sha256 CHAR(64) NOT NULL,
    size_bytes INTEGER NOT NULL,
    status_at_export VARCHAR(30),
    filename VARCHAR(200) NOT NULL,
    storage_path TEXT NOT NULL,
    exported_by INTEGER,
    exported_at TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_carbon_exports_period ON carbon_exports (reporting_period_id, exported_at);

GRANT SELECT, INSERT ON carbon_exports TO complynex;
GRANT USAGE, SELECT ON SEQUENCE carbon_exports_id_seq TO complynex;

COMMIT;
