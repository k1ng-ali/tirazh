"""post format: posts.format (text / rich) for Rich Message

Revision ID: f2c8d4e6a0b5
Revises: e5d2b7a1c9f4
"""

import sqlalchemy as sa
from alembic import op

revision = "f2c8d4e6a0b5"
down_revision = "e5d2b7a1c9f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("format", sa.String(), server_default="text", nullable=False))


def downgrade() -> None:
    # Rich-посты в старой схеме не отрисовать — оставляем их текст как есть
    op.drop_column("posts", "format")
