"""Manual lead / local following operations and durable parking evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from geoalchemy2 import Geometry

revision='0005_cone_manual_follow'
down_revision='0004_triangle_revision'
branch_labels=None
depends_on=None
ACTIVE="operation_status IN ('created','grouping','ready','active','returning','paused')"


def timestamp(name,default=False):
    return sa.Column(name,sa.DateTime(timezone=True),nullable=not default,server_default=sa.func.now() if default else None)


def upgrade():
    op.create_table('cone_operations',
        sa.Column('id',sa.BigInteger(),sa.Identity(),primary_key=True),
        sa.Column('operation_code',sa.String(64),nullable=False),
        sa.Column('name',sa.String(128),nullable=False),
        sa.Column('event_id',sa.BigInteger(),sa.ForeignKey('events.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('master_device_id',sa.BigInteger(),sa.ForeignKey('devices.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('operation_status',sa.String(16),nullable=False,server_default='created'),
        sa.Column('revision',sa.BigInteger(),nullable=False,server_default='1'),
        sa.Column('default_follow_spacing_m',sa.Float(),nullable=False,server_default='1.5'),
        sa.Column('speed_limit_mps',sa.Float(),nullable=False,server_default='0.5'),
        sa.Column('actual_geometry',Geometry('GEOMETRY',srid=4326,spatial_index=False),nullable=True),
        timestamp('geometry_recorded_at'),
        sa.Column('layout_label',sa.String(16),nullable=True),
        sa.Column('paused_from',sa.String(16),nullable=True),
        sa.Column('failure_reason',sa.Text(),nullable=True),
        timestamp('created_at',True),timestamp('updated_at',True),
        *[timestamp(name) for name in ['started_at','active_at','returning_at','completed_at']],
        sa.UniqueConstraint('operation_code'),
        sa.UniqueConstraint('id','operation_status','master_device_id',name='uq_cone_operations_reservation_key'),
        sa.CheckConstraint("operation_status IN ('created','grouping','ready','active','returning','completed','paused','failed','aborted')",name='state_values'),
        sa.CheckConstraint('revision > 0',name='revision_positive'),
        sa.CheckConstraint('default_follow_spacing_m BETWEEN 0.3 AND 20',name='spacing_range'),
        sa.CheckConstraint('speed_limit_mps BETWEEN 0.05 AND 1',name='speed_range'),
        sa.CheckConstraint("layout_label IS NULL OR layout_label IN ('linear','taper','enclosure','irregular')",name='layout_values'),
        sa.CheckConstraint("actual_geometry IS NULL OR (GeometryType(actual_geometry) IN ('LINESTRING','POLYGON') AND ST_IsValid(actual_geometry) AND ST_IsSimple(actual_geometry) AND NOT ST_IsEmpty(actual_geometry))",name='actual_valid'),
    )
    op.create_index('uq_cone_operations_active_master','cone_operations',['master_device_id'],unique=True,postgresql_where=sa.text(ACTIVE))
    op.create_index('ix_cone_operations_event_created','cone_operations',['event_id','created_at'])
    op.create_index('ix_cone_operations_actual_geometry','cone_operations',['actual_geometry'],postgresql_using='gist')
    op.create_table('cone_operation_devices',
        sa.Column('id',sa.BigInteger(),sa.Identity(),primary_key=True),
        sa.Column('operation_id',sa.BigInteger(),nullable=False),
        sa.Column('operation_status',sa.String(16),nullable=False),
        sa.Column('master_device_id',sa.BigInteger(),nullable=False),
        sa.Column('device_id',sa.BigInteger(),sa.ForeignKey('devices.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('role',sa.String(8),nullable=False),
        sa.Column('sequence_no',sa.BigInteger(),nullable=False),
        sa.Column('follow_spacing_m',sa.Float(),nullable=True),
        sa.Column('device_operation_status',sa.String(16),nullable=False,server_default='assigned'),
        sa.Column('revision',sa.BigInteger(),nullable=False,server_default='1'),
        sa.Column('parked_position',Geometry('POINT',srid=4326,spatial_index=False),nullable=True),
        *[timestamp(name) for name in ['parked_recorded_at','parked_at','rejoined_at','returned_at','report_recorded_at','report_received_at']],
        sa.Column('communication_quality',sa.Float(),nullable=True),
        sa.Column('position_accuracy',sa.Float(),nullable=True),
        sa.Column('state_before_exception',sa.String(16),nullable=True),
        sa.Column('failure_reason',sa.Text(),nullable=True),
        sa.Column('last_report_fingerprint',sa.String(64),nullable=True),
        timestamp('created_at',True),timestamp('updated_at',True),
        sa.ForeignKeyConstraint(['operation_id','operation_status','master_device_id'],['cone_operations.id','cone_operations.operation_status','cone_operations.master_device_id'],onupdate='CASCADE',ondelete='RESTRICT'),
        sa.UniqueConstraint('operation_id','device_id',name='uq_cone_members_operation_device'),
        sa.UniqueConstraint('operation_id','sequence_no',name='uq_cone_members_operation_sequence',deferrable=True,initially='DEFERRED'),
        sa.CheckConstraint("(role='master' AND device_id=master_device_id AND sequence_no=0 AND follow_spacing_m IS NULL) OR (role='slave' AND device_id<>master_device_id AND sequence_no BETWEEN 1 AND 63)",name='role_sequence'),
        sa.CheckConstraint("device_operation_status IN ('assigned','following','parked','rejoining','returning','returned','offline','tilted','displaced','follow_lost','failed')",name='member_state_values'),
        sa.CheckConstraint('follow_spacing_m IS NULL OR follow_spacing_m BETWEEN 0.3 AND 20',name='spacing_range'),
        sa.CheckConstraint('communication_quality IS NULL OR communication_quality BETWEEN 0 AND 1',name='quality_range'),
        sa.CheckConstraint('position_accuracy IS NULL OR position_accuracy >= 0',name='accuracy_range'),
        sa.CheckConstraint('revision > 0',name='revision_positive'),
        sa.CheckConstraint("parked_position IS NULL OR (role='slave' AND ST_X(parked_position) BETWEEN -180 AND 180 AND ST_Y(parked_position) BETWEEN -90 AND 90)",name='park_coordinates'),
    )
    op.create_index('uq_cone_members_active_device','cone_operation_devices',['device_id'],unique=True,postgresql_where=sa.text(ACTIVE))
    op.create_index('ix_cone_members_parked_position','cone_operation_devices',['parked_position'],postgresql_using='gist')
    op.create_table('cone_operation_history',
        sa.Column('id',sa.BigInteger(),sa.Identity(),primary_key=True),
        sa.Column('operation_id',sa.BigInteger(),sa.ForeignKey('cone_operations.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('device_id',sa.BigInteger(),sa.ForeignKey('devices.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('actor_type',sa.String(8),nullable=False),
        sa.Column('actor_id',sa.BigInteger(),nullable=False),
        sa.Column('action',sa.String(64),nullable=False),
        sa.Column('old_status',sa.String(16),nullable=True),
        sa.Column('new_status',sa.String(16),nullable=True),
        sa.Column('confirmation_id',sa.String(64),nullable=True),
        sa.Column('details',JSONB(),nullable=False,server_default=sa.text("'{}'::jsonb")),
        timestamp('created_at',True),
        sa.CheckConstraint("actor_type IN ('web','device')",name='actor_values'),
        sa.UniqueConstraint('operation_id','confirmation_id',name='uq_cone_history_confirmation'),
    )
    op.create_index('ix_cone_history_operation_created','cone_operation_history',['operation_id','created_at'])


def downgrade():
    op.drop_table('cone_operation_history')
    op.drop_table('cone_operation_devices')
    op.drop_table('cone_operations')
