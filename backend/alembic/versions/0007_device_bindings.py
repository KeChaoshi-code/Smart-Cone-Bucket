"""Device binding secrets and exclusive active App ownership; no data rewrite."""
from alembic import op
import sqlalchemy as sa

revision = '0007_device_bindings'
down_revision = '0006_history_alarms'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('devices', sa.Column('binding_code_hash', sa.String(255), nullable=True))
    op.create_table('device_bindings',
        sa.Column('id', sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column('user_id', sa.BigInteger(), sa.ForeignKey('users.id', ondelete='RESTRICT', name=op.f('fk_device_bindings_user_id_users')), nullable=False),
        sa.Column('device_id', sa.BigInteger(), sa.ForeignKey('devices.id', ondelete='RESTRICT', name=op.f('fk_device_bindings_device_id_devices')), nullable=False),
        sa.Column('binding_status', sa.String(16), nullable=False, server_default='active'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.CheckConstraint("binding_status IN ('active','inactive')", name=op.f('ck_device_bindings_status_values')),
    )
    op.create_index('uq_device_bindings_active_user', 'device_bindings', ['user_id'], unique=True, postgresql_where=sa.text("binding_status = 'active'"))
    op.create_index('uq_device_bindings_active_device', 'device_bindings', ['device_id'], unique=True, postgresql_where=sa.text("binding_status = 'active'"))
    op.create_index('ix_device_bindings_user_created', 'device_bindings', ['user_id', 'created_at'])


def downgrade():
    op.drop_table('device_bindings')
    op.drop_column('devices', 'binding_code_hash')
