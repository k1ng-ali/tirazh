import app.models  # noqa: F401
from app.core.database import Base
from app.core.errors import NotFoundError
from app.enums import PostSourceEnum, PostStatusEnum


def test_metadata_has_mvp_tables():
    assert set(Base.metadata.tables) == {
        "users",
        "channels",
        "channel_members",
        "channel_profiles",
        "channel_welcomes",
        "posts",
        "post_events",
        "post_media",
        "media_uploads",
        "oauth_clients",
        "oauth_login_requests",
        "oauth_authorization_codes",
        "oauth_tokens",
    }


def test_every_domain_table_is_tenant_scoped():
    # Принцип 1: сущности канала привязаны к channel_id, связи — к user_id
    tables = Base.metadata.tables
    for name in ("channel_members", "channel_profiles", "channel_welcomes", "posts"):
        assert "channel_id" in tables[name].c, name
    assert "user_id" in tables["channel_members"].c
    # Загрузки медиа принадлежат автору, медиа поста — посту
    assert "user_id" in tables["media_uploads"].c
    assert "post_id" in tables["post_media"].c


def test_post_has_approval_revision_fields():
    columns = Base.metadata.tables["posts"].c
    for name in ("revision", "approved_revision", "approved_at", "approved_by_user_id"):
        assert name in columns


def test_scheduler_index_exists():
    indexes = {index.name for index in Base.metadata.tables["posts"].indexes}
    assert "ix_posts_status_publish_at" in indexes


def test_enum_values_are_plain_strings():
    assert PostStatusEnum.awaiting_approval.value == "awaiting_approval"
    assert PostSourceEnum.import_.value == "import"


def test_domain_error_to_dict_with_hint():
    error = NotFoundError("Channel not found", hint="Call list_channels to see available channels")
    assert error.to_dict() == {
        "error": "not_found",
        "message": "Channel not found",
        "hint": "Call list_channels to see available channels",
    }
