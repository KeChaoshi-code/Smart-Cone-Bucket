"""Keep a recoverable encrypted pairing code for the authorized App contract."""
from alembic import op
import sqlalchemy as sa

revision = '0012_binding_secret'
down_revision = '0011_cooperation'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('devices', sa.Column('binding_code_ciphertext', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('devices', 'binding_code_ciphertext')
