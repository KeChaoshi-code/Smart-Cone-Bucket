-- Preserved from backend/alembic; do not edit an applied migration.
ALTER TABLE app_records DROP CONSTRAINT ck_app_records_kind_values;

ALTER TABLE app_records ADD CONSTRAINT ck_app_records_kind_values CHECK (kind IN ('task','snapshot','feedback','warning'));
