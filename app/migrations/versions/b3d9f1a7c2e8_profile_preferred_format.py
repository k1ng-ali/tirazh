"""channel profile: preferred_format (auto / text / rich)

Revision ID: b3d9f1a7c2e8
Revises: f2c8d4e6a0b5
"""

import sqlalchemy as sa
from alembic import op

revision = "b3d9f1a7c2e8"
down_revision = "f2c8d4e6a0b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "channel_profiles",
        sa.Column("preferred_format", sa.String(), server_default="auto", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("channel_profiles", "preferred_format")
