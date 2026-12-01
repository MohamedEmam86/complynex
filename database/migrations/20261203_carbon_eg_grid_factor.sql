-- Egypt grid electricity, location-based, from the Egyptian Electricity Holding Company (EEHC) annual report 2023/2024:
-- fuel burnt by the connected grid (natural gas 29,758 ktoe, heavy fuel oil 5,705 ktoe, light fuel oil 105 ktoe)
-- x IPCC 2006 default factors (CO2 56.1 / 77.4 / 74.1 t per TJ, CH4 and N2O for power plants, GWP AR5)
-- / electricity generated on the connected grid (229,088 GWh, of which hydro, wind and solar 26,687 GWh)
-- = 0.388 kgCO2e per kWh. The admin publishes a new version (Emission factors page) when EEHC publishes a newer report;
-- history is kept. Idempotent: added once, never overwrites a version an admin published. No start date: it is the latest
-- published Egyptian figure, so it also applies to earlier periods (start 2000-01-01, the column is required) until a
-- dated version is published.
BEGIN;
INSERT INTO carbon_emission_factors (factor_code, scope, category, activity, unit, factor_kgco2e, source, vintage_year, notes,
                                     effective_from, version_label, region, source_url, gwp_basis, ghg_gas)
SELECT 'EG_GRID_EEHC', 'scope2', 'purchased_electricity', 'Grid electricity — Egypt (location-based, EEHC fuel mix)', 'kWh',
       0.388, 'EEHC Annual Report 2023/2024 (fuel mix) x IPCC 2006 defaults', 2024,
       'Gas 29,758 ktoe, HFO 5,705 ktoe, LFO 105 ktoe (x 41.868 TJ/ktoe) x IPCC 2006 CO2/CH4/N2O, AR5 GWP = 88.84 MtCO2e; '
       '/ 229,088 GWh generated on the connected grid (thermal 202,401; hydro 15,056; wind & solar 11,631).',
       DATE '2000-01-01', '2023/24', 'EG', 'https://www.eehc.gov.eg/CMSEehc/Files/AnnualReport2024En.pdf', 'AR5', 'CO2e'
WHERE NOT EXISTS (SELECT 1 FROM carbon_emission_factors WHERE factor_code = 'EG_GRID_EEHC');
-- simple bills of electricity use it when the sources were never set (a saved choice, even "the consultant decides",
-- is left alone)
INSERT INTO carbon_scope_config (company_label)
SELECT 'default' WHERE NOT EXISTS (SELECT 1 FROM carbon_scope_config WHERE company_label = 'default');
UPDATE carbon_scope_config SET simple_sources = '{"electricity": "EG_GRID_EEHC"}'::jsonb
 WHERE company_label = 'default' AND simple_sources IS NULL;
COMMIT;
