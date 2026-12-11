"""Separate App and platform accounts while preserving existing access.

Revision ID: 0009_account_types
Revises: 0008_business_gateway
"""
from alembic import op
import sqlalchemy as sa

revision = '0009_account_types'
down_revision = '0008_business_gateway'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('account_type', sa.String(16), nullable=False, server_default='both'))
    op.create_check_constraint(op.f('ck_users_account_type_values'), 'users', "account_type IN ('web','app','both')")
    op.create_check_constraint(op.f('ck_users_app_role'), 'users', "account_type <> 'app' OR role = 'viewer'")


def downgrade():
    op.drop_constraint(op.f('ck_users_app_role'), 'users', type_='check')
    op.drop_constraint(op.f('ck_users_account_type_values'), 'users', type_='check')
    op.drop_column('users', 'account_type')
