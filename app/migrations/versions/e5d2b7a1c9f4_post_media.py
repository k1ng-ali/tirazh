"""post media: post_media, media_uploads; posts.image_url / image_file_id → post_media

Revision ID: e5d2b7a1c9f4
Revises: c7e2a4b9d1f3
"""

import sqlalchemy as sa
from alembic import op

revision = "e5d2b7a1c9f4"
down_revision = "c7e2a4b9d1f3"
branch_labels = None
depends_on = None

TS = sa.TIMESTAMP(timezone=True)


def upgrade() -> None:
    # ─── media_uploads ────────────────────────────────────────────────────────
    op.create_table(
        "media_uploads",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("file_id", sa.String(), nullable=False),
        sa.Column("file_unique_id", sa.String(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration", sa.Integer(), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("mime_type", sa.String(), nullable=True),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_media_uploads_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_media_uploads"),
    )
    op.create_index("ix_media_uploads_user_id", "media_uploads", ["user_id"])

    # ─── post_media ───────────────────────────────────────────────────────────
    op.create_table(
        "post_media",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("upload_id", sa.BigInteger(), nullable=True),
        sa.Column("file_id", sa.String(), nullable=True),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("url IS NOT NULL OR file_id IS NOT NULL", name="ck_post_media_has_source"),
        sa.ForeignKeyConstraint(
            ["post_id"], ["posts.id"], name="fk_post_media_post_id_posts", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["media_uploads.id"],
            name="fk_post_media_upload_id_media_uploads",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_post_media"),
        sa.UniqueConstraint("post_id", "position", name="uq_post_media_post_id_position"),
    )
    op.create_index("ix_post_media_post_id", "post_media", ["post_id"])
    op.create_index("ix_post_media_upload_id", "post_media", ["upload_id"])

    # Картинки существующих постов переезжают в post_media
    op.execute(
        "INSERT INTO post_media (post_id, position, kind, url, file_id) "
        "SELECT id, 0, 'photo', image_url, image_file_id FROM posts WHERE image_url IS NOT NULL"
    )
    op.drop_column("posts", "image_file_id")
    op.drop_column("posts", "image_url")


def downgrade() -> None:
    op.add_column("posts", sa.Column("image_url", sa.Text(), nullable=True))
    op.add_column("posts", sa.Column("image_file_id", sa.String(), nullable=True))
    # Обратно переносятся только фото по URL: видео и загрузок в старой схеме не было
    op.execute(
        "UPDATE posts SET image_url = m.url, image_file_id = m.file_id FROM post_media m "
        "WHERE m.post_id = posts.id AND m.position = 0 AND m.kind = 'photo' AND m.url IS NOT NULL"
    )
    op.drop_index("ix_post_media_upload_id", table_name="post_media")
    op.drop_index("ix_post_media_post_id", table_name="post_media")
    op.drop_table("post_media")
    op.drop_index("ix_media_uploads_user_id", table_name="media_uploads")
    op.drop_table("media_uploads")
