-- Preserved from backend/alembic; do not edit an applied migration.
ALTER TABLE users ADD COLUMN account_type VARCHAR(16) DEFAULT 'both' NOT NULL;

ALTER TABLE users ADD CONSTRAINT ck_users_account_type_values CHECK (account_type IN ('web','app','both'));

ALTER TABLE users ADD CONSTRAINT ck_users_app_role CHECK (account_type <> 'app' OR role = 'viewer');
