-- Removed users are archived, not hard-deleted: their history (who created, decided, logged) keeps pointing
-- at them, while current responsibilities were moved to a colleague. deleted_at hides them from user lists.
ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_users_not_deleted ON users (id) WHERE deleted_at IS NULL;
