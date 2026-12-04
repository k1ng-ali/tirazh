"""initial schema: users, channels, channel_members, channel_profiles, posts, post_events

Revision ID: a1f3c9e2b7d4
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1f3c9e2b7d4"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.TIMESTAMP(timezone=True)
EMPTY_JSON_LIST = sa.text("'[]'::jsonb")


def upgrade() -> None:
    # ─── users ────────────────────────────────────────────────────────────────
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.String(), nullable=True),
        sa.Column("first_name", sa.String(), nullable=True),
        sa.Column("timezone", sa.String(), server_default="UTC", nullable=False),
        sa.Column("language", sa.String(), server_default="ru", nullable=False),
        sa.Column("plan", sa.String(), server_default="free", nullable=False),
        sa.Column("is_allowed", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("require_approval", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("telegram_user_id", name="uq_users_telegram_user_id"),
    )

    # ─── channels ─────────────────────────────────────────────────────────────
    op.create_table(
        "channels",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("username", sa.String(), nullable=True),
        sa.Column("bot_status", sa.String(), nullable=False),
        sa.Column("bot_can_post", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("bot_can_edit", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("added_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_channels"),
        sa.UniqueConstraint("telegram_chat_id", name="uq_channels_telegram_chat_id"),
    )

    # ─── channel_members ──────────────────────────────────────────────────────
    op.create_table(
        "channel_members",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(), server_default="admin", nullable=False),
        sa.Column("can_post", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("verified_at", TS, nullable=True),
        sa.Column("revoked_at", TS, nullable=True),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_channel_members_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["channel_id"], ["channels.id"], name="fk_channel_members_channel_id_channels", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_channel_members"),
        sa.UniqueConstraint("user_id", "channel_id", name="uq_channel_members_user_id_channel_id"),
    )
    op.create_index("ix_channel_members_user_id", "channel_members", ["user_id"])
    op.create_index("ix_channel_members_channel_id", "channel_members", ["channel_id"])

    # ─── channel_profiles ─────────────────────────────────────────────────────
    op.create_table(
        "channel_profiles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("tone", sa.Text(), nullable=True),
        sa.Column("rubrics", postgresql.JSONB(), server_default=EMPTY_JSON_LIST, nullable=False),
        sa.Column("hashtags", postgresql.JSONB(), server_default=EMPTY_JSON_LIST, nullable=False),
        sa.Column("rules", sa.Text(), nullable=True),
        sa.Column("examples", postgresql.JSONB(), server_default=EMPTY_JSON_LIST, nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["channels.id"],
            name="fk_channel_profiles_channel_id_channels",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_channel_profiles"),
        sa.UniqueConstraint("channel_id", name="uq_channel_profiles_channel_id"),
    )

    # ─── posts ────────────────────────────────────────────────────────────────
    op.create_table(
        "posts",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("author_user_id", sa.BigInteger(), nullable=True),
        sa.Column("source", sa.String(), server_default="service", nullable=False),
        sa.Column("status", sa.String(), server_default="draft", nullable=False),
        sa.Column("text", sa.Text(), server_default="", nullable=False),
        sa.Column("parse_mode", sa.String(), server_default="HTML", nullable=False),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("image_file_id", sa.String(), nullable=True),
        sa.Column("publish_at", TS, nullable=True),
        sa.Column("published_at", TS, nullable=True),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.Column("preview_message_id", sa.BigInteger(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("approved_revision", sa.Integer(), nullable=True),
        sa.Column("approved_at", TS, nullable=True),
        sa.Column("approved_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["channel_id"], ["channels.id"], name="fk_posts_channel_id_channels", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["author_user_id"], ["users.id"], name="fk_posts_author_user_id_users", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"],
            ["users.id"],
            name="fk_posts_approved_by_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_posts"),
        sa.UniqueConstraint(
            "channel_id", "telegram_message_id", name="uq_posts_channel_id_telegram_message_id"
        ),
    )
    op.create_index("ix_posts_channel_id", "posts", ["channel_id"])
    op.create_index("ix_posts_author_user_id", "posts", ["author_user_id"])
    op.create_index("ix_posts_status_publish_at", "posts", ["status", "publish_at"])

    # ─── post_events ──────────────────────────────────────────────────────────
    op.create_table(
        "post_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["post_id"], ["posts.id"], name="fk_post_events_post_id_posts", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_post_events_user_id_users", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_post_events"),
    )
    op.create_index("ix_post_events_post_id", "post_events", ["post_id"])
    op.create_index("ix_post_events_user_id", "post_events", ["user_id"])
    op.create_index("ix_post_events_type", "post_events", ["type"])
    op.create_index("ix_post_events_created_at", "post_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_post_events_created_at", table_name="post_events")
    op.drop_index("ix_post_events_type", table_name="post_events")
    op.drop_index("ix_post_events_user_id", table_name="post_events")
    op.drop_index("ix_post_events_post_id", table_name="post_events")
    op.drop_table("post_events")

    op.drop_index("ix_posts_status_publish_at", table_name="posts")
    op.drop_index("ix_posts_author_user_id", table_name="posts")
    op.drop_index("ix_posts_channel_id", table_name="posts")
    op.drop_table("posts")

    op.drop_table("channel_profiles")

    op.drop_index("ix_channel_members_channel_id", table_name="channel_members")
    op.drop_index("ix_channel_members_user_id", table_name="channel_members")
    op.drop_table("channel_members")

    op.drop_table("channels")
    op.drop_table("users")
