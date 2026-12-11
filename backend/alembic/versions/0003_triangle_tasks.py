"""Triangle task lifecycle, independent from device and event states."""
from alembic import op
import sqlalchemy as sa
from geoalchemy2 import Geometry
revision = '0003_triangle_tasks'
down_revision = '0002_device_credentials'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('triangle_tasks',
        sa.Column('id', sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column('task_code', sa.String(64), nullable=False),
        sa.Column('device_id', sa.BigInteger(), sa.ForeignKey('devices.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('event_id', sa.BigInteger(), sa.ForeignKey('events.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('road_scene', sa.String(64), nullable=False),
        sa.Column('traffic_direction', sa.String(128), nullable=False),
        sa.Column('target_distance_m', sa.Float(), nullable=False),
        sa.Column('target_position', Geometry('POINT', srid=4326, spatial_index=False), nullable=False),
        sa.Column('actual_position', Geometry('POINT', srid=4326, spatial_index=False), nullable=True),
        sa.Column('task_status', sa.String(32), nullable=False, server_default='created'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        *[sa.Column(name, sa.DateTime(timezone=True), nullable=True) for name in ['started_at','deployed_at','return_requested_at','returned_at','completed_at']],
        sa.Column('failure_reason', sa.Text(), nullable=True),
        sa.UniqueConstraint('task_code'),
        sa.CheckConstraint("task_status IN ('created','checking','deploying','deployed','return_requested','returning','completed','rejected','paused','aborted','failed')", name='task_status_values'),
        sa.CheckConstraint('target_distance_m > 0 AND target_distance_m <= 10000', name='distance_range'),
        sa.CheckConstraint('ST_X(target_position) BETWEEN -180 AND 180 AND ST_Y(target_position) BETWEEN -90 AND 90', name='target_coordinates_range'),
        sa.CheckConstraint('ST_X(actual_position) BETWEEN -180 AND 180 AND ST_Y(actual_position) BETWEEN -90 AND 90', name='actual_coordinates_range'),
    )
    op.create_index('uq_triangle_tasks_active_device', 'triangle_tasks', ['device_id'], unique=True, postgresql_where=sa.text("task_status IN ('created','checking','deploying','deployed','return_requested','returning','paused')"))
    for column in ['target_position','actual_position']:
        op.create_index('ix_triangle_tasks_' + column, 'triangle_tasks', [column], postgresql_using='gist')
    op.create_index('ix_triangle_tasks_event_id_created_at', 'triangle_tasks', ['event_id','created_at'])

def downgrade():
    op.drop_table('triangle_tasks')
