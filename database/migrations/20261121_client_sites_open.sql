-- Client sites open to every user of the platform (client_sites/service.py user_allowed_here): on a site with
-- open_to_all_users, users bound to NO site may sign in on its host too (users bound to another site are still
-- refused; the superadmin signs in anywhere as before). Meant for a dedicated instance whose users all belong to
-- one organisation, so nobody has to be bound to the site one by one.
-- Idempotent; additive only. Nothing changes for existing sites (default FALSE).
BEGIN;
SET lock_timeout = '5s';

ALTER TABLE client_sites ADD COLUMN IF NOT EXISTS open_to_all_users BOOLEAN NOT NULL DEFAULT FALSE;

GRANT SELECT, INSERT, UPDATE, DELETE ON client_sites TO complynex;
COMMIT;
