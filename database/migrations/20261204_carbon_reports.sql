-- Carbon: the company's report template (header, footer, logo, consultant mention) and the key that makes an
-- approved report immutable (4 Dec 2026)
--  carbon_report_templates: one or more templates per instance (each client has its own instance). The report PDF
--  is built from a template; the consultant mention ("prepared by ...") can be switched on and off and placed in the
--  footer, on the cover or both.
--  carbon_exports.content_key: SHA-256 of the template settings + the figures of the period. An approved report with
--  the same key is served from the stored copy (same bytes, same version); any change gives a new version.
BEGIN;

CREATE TABLE IF NOT EXISTS carbon_report_templates (
    id SERIAL PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    lang VARCHAR(4) NOT NULL DEFAULT 'ar',
    company_name_ar VARCHAR(200),
    company_name_en VARCHAR(200),
    subtitle VARCHAR(300),
    primary_color VARCHAR(7) NOT NULL DEFAULT '#0F7F74',
    logo_path TEXT,
    logo_mime VARCHAR(40),
    logo_sha256 CHAR(64),
    footer_text VARCHAR(500),
    page_numbers BOOLEAN NOT NULL DEFAULT TRUE,
    issue_date BOOLEAN NOT NULL DEFAULT TRUE,
    classification VARCHAR(20) NOT NULL DEFAULT 'internal',
    sections JSONB NOT NULL DEFAULT '["summary", "boundary", "emissions", "quality", "offsets"]'::jsonb,
    cover BOOLEAN NOT NULL DEFAULT TRUE,
    consultant_on BOOLEAN NOT NULL DEFAULT TRUE,
    consultant_where VARCHAR(10) NOT NULL DEFAULT 'footer',
    consultant_logo BOOLEAN NOT NULL DEFAULT TRUE,
    consultant_about BOOLEAN NOT NULL DEFAULT FALSE,
    consultant_name VARCHAR(200) NOT NULL DEFAULT 'Integrys Consulting',
    consultant_about_text TEXT,
    consultant_reg VARCHAR(120),
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    created_by INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    updated_by INTEGER,
    updated_at TIMESTAMP
);

ALTER TABLE carbon_exports ADD COLUMN IF NOT EXISTS content_key CHAR(64);
CREATE INDEX IF NOT EXISTS idx_carbon_exports_key ON carbon_exports (reporting_period_id, kind, content_key);

GRANT SELECT, INSERT, UPDATE ON carbon_report_templates TO complynex;
GRANT USAGE, SELECT ON SEQUENCE carbon_report_templates_id_seq TO complynex;

COMMIT;
