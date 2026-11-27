-- Carbon accounting, batch 2 (27 Nov 2026)
--  * uncertainty assessment per period and emission source (activity data and factor, % at 95 % confidence)
--  * reduction actions linked to the source and site they act on, with their place in the mitigation hierarchy,
--    a baseline and the measured result
BEGIN;

CREATE TABLE IF NOT EXISTS carbon_uncertainty (
    id SERIAL PRIMARY KEY,
    reporting_period_id INTEGER NOT NULL,
    factor_code VARCHAR(60) NOT NULL,
    activity_pct NUMERIC(6,2),
    factor_pct NUMERIC(6,2),
    note TEXT,
    updated_by INTEGER,
    updated_at TIMESTAMP NOT NULL DEFAULT now(),
    UNIQUE (reporting_period_id, factor_code)
);

ALTER TABLE carbon_initiatives ADD COLUMN IF NOT EXISTS factor_code VARCHAR(60);
ALTER TABLE carbon_initiatives ADD COLUMN IF NOT EXISTS site_id INTEGER;
ALTER TABLE carbon_initiatives ADD COLUMN IF NOT EXISTS action_type VARCHAR(20);
ALTER TABLE carbon_initiatives ADD COLUMN IF NOT EXISTS baseline_tco2e NUMERIC(18,3);
ALTER TABLE carbon_initiatives ADD COLUMN IF NOT EXISTS result_source TEXT;

GRANT SELECT, INSERT, UPDATE, DELETE ON carbon_uncertainty, carbon_initiatives TO complynex;
GRANT USAGE, SELECT ON SEQUENCE carbon_uncertainty_id_seq TO complynex;

COMMIT;
