-- Carbon, simple company experience (1 Dec 2026)
--  * the person responsible for each site (branch officer) — sees and uploads for his own sites only
--  * carbon_bills: what a branch uploaded (photo + what it could read). The official figures stay in
--    carbon_activity_entries: a bill read by the branch creates its entries at once (one per month it covers);
--    a bill the branch could not read waits for the consultant, who creates the entries. Never a second engine.
--  * carbon_events: append-only log of what happened (uploads, help requests, returns, reminders, exports)
BEGIN;

ALTER TABLE carbon_sites ADD COLUMN IF NOT EXISTS responsible_user_id INTEGER;
ALTER TABLE carbon_scope_config ADD COLUMN IF NOT EXISTS simple_sources JSONB;

CREATE TABLE IF NOT EXISTS carbon_bills (
    id SERIAL PRIMARY KEY,
    reporting_period_id INTEGER NOT NULL,
    site_id INTEGER,
    kind VARCHAR(20) NOT NULL,
    factor_code VARCHAR(60),
    month_from DATE,
    month_to DATE,
    quantity NUMERIC(18,4),
    unit VARCHAR(20),
    amount_egp NUMERIC(18,2),
    status VARCHAR(16) NOT NULL DEFAULT 'recorded',
    help_reason VARCHAR(30),
    flag VARCHAR(20),
    flag_ref NUMERIC(18,4),
    entry_ids INTEGER[] NOT NULL DEFAULT '{}',
    photo_path TEXT,
    photo_name VARCHAR(255),
    note TEXT,
    return_reason VARCHAR(30),
    return_note TEXT,
    returned_by INTEGER,
    returned_at TIMESTAMP,
    reviewed_by INTEGER,
    reviewed_at TIMESTAMP,
    created_by INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    updated_at TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_carbon_bills_period ON carbon_bills (reporting_period_id, status);
CREATE INDEX IF NOT EXISTS idx_carbon_bills_site ON carbon_bills (site_id, month_from);

CREATE TABLE IF NOT EXISTS carbon_events (
    id SERIAL PRIMARY KEY,
    reporting_period_id INTEGER,
    kind VARCHAR(30) NOT NULL,
    bill_id INTEGER,
    site_id INTEGER,
    user_id INTEGER,
    note TEXT,
    details JSONB,
    at TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_carbon_events_period ON carbon_events (reporting_period_id, at);

GRANT SELECT, INSERT, UPDATE, DELETE ON carbon_bills TO complynex;
GRANT SELECT, INSERT ON carbon_events TO complynex;
GRANT USAGE, SELECT ON SEQUENCE carbon_bills_id_seq, carbon_events_id_seq TO complynex;

COMMIT;
