"""MCP-инструменты через настоящий MCP-клиент в том же процессе: схема, вызовы, ошибки."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from mcp import Client
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.mcp_server import context
from app.mcp_server.server import mcp
from app.services.media_upload_service import MediaUploadService
from tests.db.test_media import video_file
from tests.db.test_post_service import OTHER_TG, OWNER_TG, link, set_require_approval, setup_env  # noqa: F401
from tests.db.test_preview import PreviewTelegram

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

TOOLS = {
    "list_channels",
    "get_channel_profile",
    "update_channel_profile",
    "get_recent_posts",
    "create_draft",
    "update_draft",
    "publish_draft",
    "schedule_draft",
    "list_posts",
    "cancel_post",
    "edit_published_post",
    "list_uploads",
    "get_channel_welcome",
    "set_channel_welcome",
}


@pytest.fixture
def tg() -> PreviewTelegram:
    return PreviewTelegram()


@pytest_asyncio.fixture
async def owner(db, migrated_db_url, tg, monkeypatch):
    """
    (пользователь, канал): владелец токена /mcp — владелец канала.

    Сам MCP-клиент открывается в теле теста (async with Client(mcp)): anyio не
    даёт закрыть его в другой задаче, а pytest-asyncio закрывает фикстуры отдельно.
    """
    user, channel = await link(db, tg)
    engine = create_async_engine(migrated_db_url)

    @asynccontextmanager
    async def fake_gateway():
        yield tg

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(context, "session_factory", factory)
    monkeypatch.setattr(context, "gateway_factory", fake_gateway)
    # Вместо OAuth-токена (его проверку покрывает test_oauth.py)
    monkeypatch.setattr(context, "current_user_id", lambda: user.id)
    yield user, channel
    await engine.dispose()


async def call(mcp_client, name: str, **arguments) -> dict:
    result = await mcp_client.call_tool(name, arguments)
    assert not result.is_error, result.content[0].text
    return result.structured_content


async def call_error(mcp_client, name: str, **arguments) -> dict:
    """Ошибка инструмента → JSON {"error", "message", "hint"} после префикса SDK."""
    result = await mcp_client.call_tool(name, arguments)
    assert result.is_error
    text = result.content[0].text
    return json.loads(text[text.index("{") :])


async def test_all_tools_listed_with_descriptions(owner):
    async with Client(mcp) as mcp_client:
        tools = (await mcp_client.list_tools()).tools
        assert {tool.name for tool in tools} == TOOLS
        for tool in tools:
            assert tool.description and len(tool.description) > 40, tool.name
            assert "ctx" not in tool.input_schema.get("properties", {}), tool.name


async def test_list_channels_with_clock(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        data = await call(mcp_client, "list_channels")
        assert [item["id"] for item in data["channels"]] == [channel.id]
        assert data["channels"][0]["can_post"] is True
        assert data["clock"]["timezone"] == settings.DEFAULT_TIMEZONE


async def test_draft_flow_publish_without_approval(owner, tg, db):
    user, channel = owner
    await set_require_approval(db, user, False)
    async with Client(mcp) as mcp_client:
        created = await call(mcp_client, "create_draft", channel_id=channel.id, text="<b>Hello</b>")
        post_id = created["post"]["id"]
        assert created["post"]["status"] == "draft"
        tg.send_rendered.assert_awaited_once()

        updated = await call(mcp_client, "update_draft", post_id=post_id, text="<b>Hello again</b>")
        assert updated["post"]["revision"] == 2

        published = await call(mcp_client, "publish_draft", post_id=post_id)
        assert published["post"]["status"] == "scheduled"
        assert published["post"]["is_approved"] is True

        listed = await call(mcp_client, "list_posts", status="scheduled")
        assert [post["id"] for post in listed["posts"]] == [post_id]


async def test_publish_with_approval_waits_for_button(owner, db):
    user, channel = owner
    async with Client(mcp) as mcp_client:
        await set_require_approval(db, user, True)
        created = await call(mcp_client, "create_draft", channel_id=channel.id, text="Post")
        result = await call(mcp_client, "publish_draft", post_id=created["post"]["id"])
        assert result["post"]["status"] == "awaiting_approval"


async def test_schedule_returns_local_time(owner, db):
    user, channel = owner
    await set_require_approval(db, user, False)
    async with Client(mcp) as mcp_client:
        created = await call(mcp_client, "create_draft", channel_id=channel.id, text="Post")
        when = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
        result = await call(
            mcp_client, "schedule_draft", post_id=created["post"]["id"], publish_at=when.isoformat()
        )
        assert result["post"]["status"] == "scheduled"
        assert datetime.fromisoformat(result["publish_at_local"]) == when


async def test_uploaded_video_attached_by_upload_id(owner, db):
    _, channel = owner
    _, saved = await MediaUploadService(db=db).save_from_telegram(OWNER_TG, video_file())
    async with Client(mcp) as mcp_client:
        uploads = await call(mcp_client, "list_uploads")
        assert [item["upload_id"] for item in uploads["uploads"]] == [saved.id]

        created = await call(
            mcp_client, "create_draft", channel_id=channel.id, text="Clip", media=[{"upload_id": saved.id}]
        )
        assert created["post"]["media"] == [{"type": "video", "url": None, "upload_id": saved.id}]

        removed = await call(mcp_client, "update_draft", post_id=created["post"]["id"], remove_media=True)
        assert removed["post"]["media"] == [] and removed["post"]["revision"] == 2


async def test_remove_media_and_cancel(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        created = await call(mcp_client, "create_draft", channel_id=channel.id, text="Post")
        post_id = created["post"]["id"]
        # Нечего менять — сервис предупреждает, ревизия та же
        same = await call(mcp_client, "update_draft", post_id=post_id, remove_media=True)
        assert same["post"]["revision"] == 1 and "Nothing changed." in same["warnings"]

        cancelled = await call(mcp_client, "cancel_post", post_id=post_id)
        assert cancelled["status"] == "cancelled"


async def test_profile_update_and_get(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        saved = await call(
            mcp_client, "update_channel_profile", channel_id=channel.id, tone="Friendly", hashtags=["#dev"]
        )
        assert saved["tone"] == "Friendly"
        profile = await call(mcp_client, "get_channel_profile", channel_id=channel.id)
        assert profile["profile"]["hashtags"] == ["#dev"]
        assert "now_utc" in profile["clock"]
        assert profile["profile"]["preferred_format"] == "auto"


async def test_format_hints_in_warnings(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        listed = await call(mcp_client, "create_draft", channel_id=channel.id, text="Plan:\n1. a\n2. b\n3. c")
        assert any('format="rich"' in warning for warning in listed["warnings"])

        await call(mcp_client, "update_channel_profile", channel_id=channel.id, preferred_format="rich")
        profile = await call(mcp_client, "get_channel_profile", channel_id=channel.id)
        assert profile["profile"]["preferred_format"] == "rich"

        short = await call(mcp_client, "create_draft", channel_id=channel.id, text="Hello")
        assert any("prefers rich" in warning for warning in short["warnings"])
        # Пост уже в rich — подсказка пропадает
        switched = await call(
            mcp_client, "update_draft", post_id=short["post"]["id"], format="rich", text="<p>Hello</p>"
        )
        assert not any("prefer" in warning for warning in switched["warnings"])


async def test_rich_guide_is_in_tool_schema(owner):
    async with Client(mcp) as mcp_client:
        tools = {tool.name: tool for tool in (await mcp_client.list_tools()).tools}
        create = tools["create_draft"]
        assert 'format="rich"' in create.description
        format_help = create.input_schema["properties"]["format"]
        assert "<details>" in str(format_help) and "<tg-collage>" in str(format_help)


async def test_domain_error_has_message_and_hint(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        error = await call_error(mcp_client, "create_draft", channel_id=channel.id, text="<b>broken")
        assert error["error"] == "invalid_input"
        assert "hint" in error

        error = await call_error(mcp_client, "publish_draft", post_id=999)
        assert error["error"] == "not_found"


async def test_foreign_channel_not_found(owner, db, tg):
    async with Client(mcp) as mcp_client:
        _, foreign = await link(db, tg, actor_tg=OTHER_TG, chat_id=-100777)
        error = await call_error(mcp_client, "get_recent_posts", channel_id=foreign.id)
        assert error["error"] == "not_found"


async def test_invalid_arguments_rejected(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        result = await mcp_client.call_tool("get_recent_posts", {"channel_id": channel.id, "limit": 500})
        assert result.is_error


async def test_requires_token(owner, monkeypatch):
    monkeypatch.setattr(context, "current_user_id", lambda: None)
    async with Client(mcp) as mcp_client:
        result = await mcp_client.call_tool("list_channels", {})
        assert result.is_error and "Not authenticated" in result.content[0].text


async def test_rich_draft_via_mcp(owner):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        created = await call(
            mcp_client,
            "create_draft",
            channel_id=channel.id,
            text="<h2>Guide</h2><ul><li>one</li></ul>",
            format="rich",
        )
        assert created["post"]["format"] == "rich"
        assert created["post"]["text"] == "<h2>Guide</h2><ul><li>one</li></ul>"

        switched = await call(
            mcp_client, "update_draft", post_id=created["post"]["id"], format="text", text="<b>Plain</b>"
        )
        assert switched["post"]["format"] == "text" and switched["post"]["revision"] == 2


async def test_welcome_via_mcp(owner, tg):
    _, channel = owner
    async with Client(mcp) as mcp_client:
        empty = await call(mcp_client, "get_channel_welcome", channel_id=channel.id)
        assert empty["configured"] is False

        saved = await call(
            mcp_client,
            "set_channel_welcome",
            channel_id=channel.id,
            text="<h2>Hi</h2><p>Welcome!</p>",
            buttons=[[{"text": "Rules", "url": "https://t.me/rules"}]],
        )
        assert saved["welcome"]["enabled"] is True
        assert saved["welcome"]["buttons"] == [[{"text": "Rules", "url": "https://t.me/rules"}]]
        # У бота в тестах нет права на приветствия — ИИ узнаёт об этом из warnings
        assert any("Welcome messages" in warning for warning in saved["warnings"])

        # Кнопки проверяются схемой инструмента: javascript: и прочее — отказ
        bad = await mcp_client.call_tool(
            "set_channel_welcome",
            {"channel_id": channel.id, "buttons": [[{"text": "Bad", "url": "javascript:alert(1)"}]]},
        )
        assert bad.is_error and "url" in bad.content[0].text
