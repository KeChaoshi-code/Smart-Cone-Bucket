"""Independent device credential digests; existing devices start unprovisioned."""

from alembic import op
import sqlalchemy as sa

revision = "0002_device_credentials"
down_revision = "0001_core_tables"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("devices", sa.Column("device_token_hash", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("devices", "device_token_hash")
