-- Carbon: first-time questions of the company (5 Dec 2026)
--  carbon_scope_config.onboarding: the answers (company name, size against the regulator's threshold, ...) and
--  who / when finished them. carbon_sites.simple_kinds: what each branch uses (electricity, vehicle fuel,
--  generator, gas, air conditioning): the monthly bills expected from that branch follow from it.
BEGIN;
ALTER TABLE carbon_scope_config ADD COLUMN IF NOT EXISTS onboarding JSONB;
ALTER TABLE carbon_scope_config ADD COLUMN IF NOT EXISTS onboarded_at TIMESTAMP;
ALTER TABLE carbon_scope_config ADD COLUMN IF NOT EXISTS onboarded_by INTEGER;
ALTER TABLE carbon_sites ADD COLUMN IF NOT EXISTS simple_kinds JSONB;
COMMIT;
