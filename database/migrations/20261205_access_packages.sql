-- Access packages (owner requirement: "user packages" — e.g. a custodian user gets sanctions screening + transaction
-- monitoring in one step, and the administrator can still tick extra services).
--  * access_packages: a named, editable set of features + where the user works (mode) + the CMS level.
--    Applying a package ticks the boxes of the per-user access matrix; the user's access is then saved as usual
--    (user_access_grants), so a later change to a package never silently changes existing users.
--  * preset_code: set when the row was created from a template a content pack offers (never overwritten after).
--  * transactions.attributes: sector fields of a transaction (custody, brokerage, insurance, finance …) that the
--    core table has no column for. Filled by the upload from the columns of the chosen sector template and read
--    by the sector rules of transaction-monitoring packs. The core never interprets them.
-- Idempotent; additive only.
BEGIN;
SET lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS access_packages (
    id           SERIAL PRIMARY KEY,
    name_en      VARCHAR(120) NOT NULL,
    name_ar      VARCHAR(120),
    description  TEXT,
    mode         VARCHAR(12) NOT NULL DEFAULT 'cms',
    cms_level    VARCHAR(10) NOT NULL DEFAULT 'view',
    features     JSONB NOT NULL DEFAULT '[]'::jsonb,
    preset_code  VARCHAR(60) UNIQUE,
    is_active    BOOLEAN NOT NULL DEFAULT TRUE,
    created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    updated_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

DO $$ BEGIN
    ALTER TABLE access_packages ADD CONSTRAINT access_packages_mode_check
        CHECK (mode IN ('cms', 'portal', 'restricted'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS sector_profile VARCHAR(40);

GRANT SELECT, INSERT, UPDATE, DELETE ON access_packages TO complynex;
GRANT USAGE, SELECT ON SEQUENCE access_packages_id_seq TO complynex;
COMMIT;
