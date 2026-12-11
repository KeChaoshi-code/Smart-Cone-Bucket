-- Preserved from backend/alembic; do not edit an applied migration.
ALTER TABLE triangle_tasks ADD COLUMN revision BIGINT DEFAULT '1' NOT NULL;

ALTER TABLE triangle_tasks ADD CONSTRAINT ck_triangle_tasks_revision_positive CHECK (revision > 0);
