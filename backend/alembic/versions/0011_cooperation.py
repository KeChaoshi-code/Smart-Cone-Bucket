"""Persist coordinated routes and separate deployment verification."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0011_cooperation'
down_revision = '0010_app_warning_records'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('cooperation_plans',
        sa.Column('id', sa.String(40), primary_key=True),
        sa.Column('user_id', sa.BigInteger(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('gateway_id', sa.BigInteger(), sa.ForeignKey('devices.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('request_id', sa.String(128), nullable=False),
        sa.Column('fingerprint', sa.String(64), nullable=False),
        sa.Column('state', sa.String(32), nullable=False),
        sa.Column('data', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('user_id', 'request_id', name='uq_cooperation_request'))
    op.create_index('ix_cooperation_plans_user_id', 'cooperation_plans', ['user_id'])
    op.create_index('uq_cooperation_gateway_active', 'cooperation_plans', ['gateway_id'], unique=True,
                    postgresql_where=sa.text("state NOT IN ('completed','aborted','cancelled')"))


def downgrade():
    op.drop_table('cooperation_plans')
