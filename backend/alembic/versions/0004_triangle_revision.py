"""Monotonic task revision for delayed notifications and stale confirmations."""
from alembic import op
import sqlalchemy as sa
revision = '0004_triangle_revision'
down_revision = '0003_triangle_tasks'
branch_labels = None
depends_on = None

def upgrade():
    op.add_column('triangle_tasks', sa.Column('revision', sa.BigInteger(), nullable=False, server_default='1'))
    op.create_check_constraint('revision_positive', 'triangle_tasks', 'revision > 0')

def downgrade():
    op.drop_constraint(op.f('ck_triangle_tasks_revision_positive'), 'triangle_tasks', type_='check')
    op.drop_column('triangle_tasks', 'revision')
