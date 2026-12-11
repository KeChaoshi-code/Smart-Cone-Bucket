"""Deterministic alarms, audit and local-control measurements; incremental only."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision='0006_history_alarms'
down_revision='0005_cone_manual_follow'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('alarms',
        sa.Column('id',sa.BigInteger(),sa.Identity(),primary_key=True,nullable=False),
        sa.Column('alarm_code',sa.String(64),nullable=False),
        sa.Column('alarm_type',sa.String(32),nullable=False),
        sa.Column('severity',sa.String(16),nullable=False),
        sa.Column('device_id',sa.BigInteger(),sa.ForeignKey('devices.id',ondelete='RESTRICT',name=op.f('fk_alarms_device_id_devices')),nullable=False),
        sa.Column('event_id',sa.BigInteger(),sa.ForeignKey('events.id',ondelete='RESTRICT',name=op.f('fk_alarms_event_id_events')),nullable=True),
        sa.Column('cone_operation_id',sa.BigInteger(),sa.ForeignKey('cone_operations.id',ondelete='RESTRICT',name=op.f('fk_alarms_cone_operation_id_cone_operations')),nullable=True),
        sa.Column('triangle_task_id',sa.BigInteger(),sa.ForeignKey('triangle_tasks.id',ondelete='RESTRICT',name=op.f('fk_alarms_triangle_task_id_triangle_tasks')),nullable=True),
        sa.Column('status',sa.String(16),nullable=False,server_default='open'),
        sa.Column('revision',sa.BigInteger(),nullable=False,server_default=sa.text('1')),
        sa.Column('title',sa.String(200),nullable=False),
        sa.Column('description',sa.Text(),nullable=True),
        sa.Column('details',postgresql.JSONB(),nullable=False,server_default=sa.text("'{}'::jsonb")),
        sa.Column('observed_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('now()')),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('now()')),
        sa.Column('acknowledged_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('resolved_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('closed_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('condition_key',sa.String(64),nullable=False),
        sa.Column('condition_active',sa.Boolean(),nullable=True),
        sa.Column('condition_observed_at',sa.DateTime(timezone=True),nullable=False),
        sa.CheckConstraint('triangle_task_id IS NULL OR cone_operation_id IS NULL',name=op.f('ck_alarms_one_task_domain')),
        sa.CheckConstraint('revision > 0',name=op.f('ck_alarms_revision_positive')),
        sa.CheckConstraint("severity IN ('low','medium','high','critical')",name=op.f('ck_alarms_severity_values')),
        sa.CheckConstraint("status IN ('open','acknowledged','resolved','closed')",name=op.f('ck_alarms_state_values')),
        sa.CheckConstraint("alarm_type IN ('device_offline','low_battery','position_abnormal','communication_error','sensor_error','triangle_task_failed','triangle_out_of_area','triangle_return_failed','master_cone_offline','slave_cone_offline','cone_tilted','cone_displaced','master_control_link_lost','slave_follow_lost','follow_distance_abnormal','cone_rejoin_failed')",name=op.f('ck_alarms_type_values')),
        sa.UniqueConstraint('alarm_code',name=op.f('uq_alarms_alarm_code')),
    )
    op.create_index('ix_alarms_device_created','alarms',['device_id', 'created_at'],unique=False)
    op.create_index('ix_alarms_event_created','alarms',['event_id', 'created_at'],unique=False)
    op.create_index('ix_alarms_status_created','alarms',['status', 'created_at'],unique=False)
    op.create_index('uq_alarms_active_condition','alarms',['condition_key'],unique=True,postgresql_where=sa.text("status IN ('open','acknowledged')"))
    op.create_table('operation_logs',
        sa.Column('id',sa.BigInteger(),sa.Identity(),primary_key=True,nullable=False),
        sa.Column('actor_type',sa.String(8),nullable=False),
        sa.Column('actor_id',sa.BigInteger(),nullable=True),
        sa.Column('action',sa.String(64),nullable=False),
        sa.Column('resource_type',sa.String(32),nullable=False),
        sa.Column('resource_id',sa.BigInteger(),nullable=True),
        sa.Column('event_id',sa.BigInteger(),sa.ForeignKey('events.id',ondelete='RESTRICT',name=op.f('fk_operation_logs_event_id_events')),nullable=True),
        sa.Column('result',sa.String(16),nullable=False,server_default='success'),
        sa.Column('description',sa.Text(),nullable=True),
        sa.Column('details',postgresql.JSONB(),nullable=False,server_default=sa.text("'{}'::jsonb")),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('now()')),
        sa.Column('idempotency_key',sa.String(64),nullable=True),
        sa.Column('payload_fingerprint',sa.String(64),nullable=True),
        sa.CheckConstraint("actor_type IN ('web','device','system')",name=op.f('ck_operation_logs_actor_values')),
        sa.CheckConstraint("result IN ('success','rejected','failed')",name=op.f('ck_operation_logs_result_values')),
        sa.UniqueConstraint('idempotency_key',name=op.f('uq_operation_logs_idempotency_key')),
    )
    op.create_index('ix_operation_logs_actor_created','operation_logs',['actor_type', 'actor_id', 'created_at'],unique=False)
    op.create_index('ix_operation_logs_event_created','operation_logs',['event_id', 'created_at'],unique=False)
    op.create_index('ix_operation_logs_resource_created','operation_logs',['resource_type', 'resource_id', 'created_at'],unique=False)
    op.add_column('cone_operation_devices',sa.Column('control_mode',sa.String(16),nullable=True))
    op.add_column('cone_operation_devices',sa.Column('control_link_status',sa.String(16),nullable=True))
    op.add_column('cone_operation_devices',sa.Column('follow_link_status',sa.String(16),nullable=True))
    op.add_column('cone_operation_devices',sa.Column('actual_follow_spacing_m',sa.Float(),nullable=True))
    op.create_check_constraint(op.f('ck_cone_operation_devices_control_link_values'),'cone_operation_devices',"control_link_status IS NULL OR (role='master' AND control_link_status IN ('connected','lost','unknown'))")
    op.create_check_constraint(op.f('ck_cone_operation_devices_control_mode_values'),'cone_operation_devices',"control_mode IS NULL OR (role='master' AND control_mode IN ('manual_app','idle'))")
    op.create_check_constraint(op.f('ck_cone_operation_devices_follow_link_values'),'cone_operation_devices',"follow_link_status IS NULL OR (role='slave' AND follow_link_status IN ('connected','lost','unknown'))")
    op.create_check_constraint(op.f('ck_cone_operation_devices_measured_spacing_range'),'cone_operation_devices',"actual_follow_spacing_m IS NULL OR (role='slave' AND actual_follow_spacing_m >= 0 AND actual_follow_spacing_m < 'Infinity'::float8)")


def downgrade():
    op.drop_constraint(op.f('ck_cone_operation_devices_measured_spacing_range'),'cone_operation_devices',type_='check')
    op.drop_constraint(op.f('ck_cone_operation_devices_follow_link_values'),'cone_operation_devices',type_='check')
    op.drop_constraint(op.f('ck_cone_operation_devices_control_mode_values'),'cone_operation_devices',type_='check')
    op.drop_constraint(op.f('ck_cone_operation_devices_control_link_values'),'cone_operation_devices',type_='check')
    op.drop_column('cone_operation_devices','actual_follow_spacing_m')
    op.drop_column('cone_operation_devices','follow_link_status')
    op.drop_column('cone_operation_devices','control_link_status')
    op.drop_column('cone_operation_devices','control_mode')
    op.drop_table('operation_logs')
    op.drop_table('alarms')
