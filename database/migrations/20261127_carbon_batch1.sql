-- Carbon accounting, batch 1 (27 Nov 2026)
--  * entries keep the quantity and unit as written on the bill (converted to the factor unit)
--  * data status per record: measured / zero_documented / not_applicable / out_of_boundary
--  * gases outside the GHG Protocol basket (e.g. HCFC-22) disclosed separately, never in scope totals
--  * GWP basis (IPCC AR4 / AR5 / AR6) carried by each factor and by each entry that used it
--  * regulator submission: actual date and receipt; offset obligation states its Scope 2 basis
--  * certificate retirement recorded separately from the purchase
--  * parameter carbon.report_threshold_strict next to an installed carbon.report_threshold_egp
BEGIN;

ALTER TABLE carbon_emission_factors ADD COLUMN IF NOT EXISTS gwp_basis VARCHAR(10);
ALTER TABLE carbon_emission_factors ADD COLUMN IF NOT EXISTS reported_separately BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE carbon_activity_entries ADD COLUMN IF NOT EXISTS quantity_raw DOUBLE PRECISION;
ALTER TABLE carbon_activity_entries ADD COLUMN IF NOT EXISTS unit_raw VARCHAR(30);
ALTER TABLE carbon_activity_entries ADD COLUMN IF NOT EXISTS data_status VARCHAR(20) NOT NULL DEFAULT 'measured';
ALTER TABLE carbon_activity_entries ADD COLUMN IF NOT EXISTS reported_separately BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE carbon_activity_entries ADD COLUMN IF NOT EXISTS gwp_basis_used VARCHAR(10);

ALTER TABLE esg_reporting_periods ADD COLUMN IF NOT EXISTS fra_receipt_ref VARCHAR(100);

ALTER TABLE carbon_offset_obligations ADD COLUMN IF NOT EXISTS scope2_basis VARCHAR(10) NOT NULL DEFAULT 'location';
ALTER TABLE carbon_offset_obligations ADD COLUMN IF NOT EXISTS report_receipt_ref VARCHAR(100);

ALTER TABLE carbon_offset_purchases ADD COLUMN IF NOT EXISTS retirement_ref VARCHAR(150);

-- Demo factor label: 2,088 kgCO2e/kg is the IPCC AR4 GWP-100 of R-410A (AR5 = 1,924).
-- Only the label is corrected; values and recorded figures are unchanged.
UPDATE carbon_emission_factors SET source = replace(source, 'AR5', 'AR4'), gwp_basis = 'AR4'
 WHERE factor_code = 'NMF_R410A' AND factor_kgco2e = 2088 AND source LIKE '%AR5%';
UPDATE carbon_activity_entries SET factor_source_used = replace(factor_source_used, 'AR5', 'AR4'), gwp_basis_used = 'AR4'
 WHERE factor_code = 'NMF_R410A' AND factor_kgco2e_used = 2088 AND factor_source_used LIKE '%AR5%';

-- "exceeds" (strict) applicability wording. Pack content (the same row the FRA packs install on a fresh
-- install, see packs/*/library.py); added here only for installations where those packs are already installed.
INSERT INTO rc_parameters (param_key, licence_type, value_text, value_type, unit, legal_reference,
                           description_en, description_ar, needs_review, review_note, approved_at, framework_id, pack_code)
SELECT 'carbon.report_threshold_strict', t.licence_type, 'true', 'boolean', NULL,
       'FRA Board Decision 36/2026, art. 1 (يزيد رأس مالها المصدر أو صافي حقوق ملكيتها على مائة مليون جنيه)',
       'The carbon-report threshold applies when capital or equity EXCEEDS it (true) or is equal or more (false)',
       'يسري حد تقرير الكربون عندما يزيد رأس المال أو حقوق الملكية عليه (true) أو يساويه فأكثر (false)',
       FALSE, NULL, now(), t.framework_id, t.pack_code
  FROM rc_parameters t
 WHERE t.param_key = 'carbon.report_threshold_egp' AND t.pack_code IN ('fra_sustainability', 'fra_nbfi')
   AND NOT EXISTS (SELECT 1 FROM rc_parameters x WHERE x.param_key = 'carbon.report_threshold_strict'
                                                  AND x.licence_type = t.licence_type)
ON CONFLICT DO NOTHING;

INSERT INTO rc_parameter_changes (parameter_id, param_key, licence_type, change_type, new_value, value_type, unit,
                                  effective_from, reason, status, decided_at, applied_parameter_id)
SELECT p.id, p.param_key, p.licence_type, 'create', p.value_text, p.value_type, p.unit, p.effective_from,
       'Installed by migration 20261127_carbon_batch1', 'approved', now(), p.id
  FROM rc_parameters p
 WHERE p.param_key = 'carbon.report_threshold_strict'
   AND NOT EXISTS (SELECT 1 FROM rc_parameter_changes c WHERE c.applied_parameter_id = p.id);

-- The offset share is confirmed by the published text (art. 2: 20%); clear the pending-review flag set at install.
UPDATE rc_parameters SET needs_review = FALSE, review_note = NULL
 WHERE param_key = 'carbon.offset_pct' AND value_text = '20' AND review_note LIKE '%approximately 20%';

GRANT SELECT, INSERT, UPDATE, DELETE ON carbon_emission_factors, carbon_activity_entries, esg_reporting_periods,
      carbon_offset_obligations, carbon_offset_purchases, rc_parameters, rc_parameter_changes TO complynex;

COMMIT;
