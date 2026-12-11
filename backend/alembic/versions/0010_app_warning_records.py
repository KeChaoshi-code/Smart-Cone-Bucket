"""Persist owned App warning submissions without bypassing event review."""
from alembic import op

revision = '0010_app_warning_records'
down_revision = '0009_account_types'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(op.f('ck_app_records_kind_values'), 'app_records', type_='check')
    op.create_check_constraint(op.f('ck_app_records_kind_values'), 'app_records', "kind IN ('task','snapshot','feedback','warning')")


def downgrade():
    # Existing warning records deliberately prevent a lossy rollback.
    op.drop_constraint(op.f('ck_app_records_kind_values'), 'app_records', type_='check')
    op.create_check_constraint(op.f('ck_app_records_kind_values'), 'app_records', "kind IN ('task','snapshot','feedback')")
