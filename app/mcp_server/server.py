"""
MCP-сервер Tirazh: 12 инструментов из SPEC («MCP-инструменты MVP», 1.2 — list_uploads).

Описания инструментов читает ИИ — от них зависит, правильно ли он пользуется
сервисом. Поэтому они по-английски, с ограничениями Telegram и порядком вызовов.
Сами инструменты тонкие: проверка входа делается схемами и сервисами.
"""

from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from app.core.config import settings
from app.enums.post_format import PostFormatEnum
from app.mcp_server import context
from app.mcp_server.context import mcp_lifespan, tool_scope
from app.repositories.user_repo import UserRepository
from app.schemas.channel import ChannelProfileIn, ChannelProfileOut, ChannelProfileWithClockOut, ChannelsOut
from app.schemas.media import MediaIn, UploadOut
from app.schemas.post import DraftCreateIn, DraftUpdateIn, PostOut, PostWithWarningsOut, RecentPostOut
from app.services.channel_service import ChannelService
from app.services.factory import build_post_service
from app.services.media_upload_service import MediaUploadService
from app.services.oauth_service import OAuthProvider

INSTRUCTIONS = """\
Tirazh publishes posts to the user's Telegram channels.

Typical flow:
1. list_channels — pick the channel (ask the user if there are several and they didn't say which).
2. get_channel_profile and get_recent_posts — match the channel's style and avoid repeating topics.
3. create_draft — the user immediately gets an exact preview in the Telegram bot with buttons.
4. update_draft for edits — the same preview updates in place.
5. publish_draft or schedule_draft — or the user presses a button under the preview.
   If the user requires approval, the post waits for one tap in Telegram; tell the user so.

Post text is Telegram HTML: <b>, <i>, <u>, <s>, <a href="...">, <code>, <pre>, <blockquote>,
<tg-spoiler>. Use plain newlines, not <p> or <br>. Limit: 4096 characters of visible text.

A post can have one photo or video (the media field):
- {"type": "photo", "url": ...} — JPG/PNG/WebP up to 10 MB. Text up to 1024 characters is the
  photo caption; longer text is sent as text with a large image preview on top.
- {"type": "video", "url": ...} — MP4 up to 50 MB. The text is the caption: at most 1024 characters.
- {"upload_id": N} — a photo or video the user sent to the bot in Telegram (any size). When the
  user says they sent a file to the bot, or mentions "медиа #N", call list_uploads. The text limit
  is 1024 characters for both photos and videos.

Rich posts (format="rich", Telegram rich messages): headings, lists, tables, collapsible blocks and
up to 50 photos/videos in one post, up to 32768 characters. Use them for long reads, guides,
checklists, comparisons — or when the user asks. Old Telegram apps may not show rich posts, so
keep format="text" for short everyday posts unless the user wants rich. Recent posts with
format="rich" show the channel already uses them.
Rich HTML: <h1>-<h6>, <p> for every paragraph (plain newlines are not paragraphs), <b>, <i>, <u>,
<s>, <code>, <mark>, <sub>, <sup>, <tg-spoiler>, <a href>, <ul>/<ol>/<li> (<li><input
type="checkbox" checked> for checklists), <blockquote> (<blockquote expandable>, <cite>),
<aside> (pull quote), <pre><code class="language-python">, <hr/>, <table bordered striped> with
<tr>/<th>/<td> and <caption>, <details><summary>Title</summary>...</details>, <footer>.
Media is placed in the HTML, not in the media parameter: <img src="..."/>, <video
src="..."></video>, with a caption: <figure><img src="..."/><figcaption>Caption</figcaption></figure>,
several in a grid: <tg-collage><img src="..."/><img src="..."/></tg-collage>. src is a direct
https link (photo up to 5 MB, video up to 20 MB — Telegram downloads it) or upload:N for a file the
user sent to the bot. Buttons: <tg-button type="url" url="https://...">Text</tg-button> (only url).

Times are ISO 8601 with an offset. list_channels returns the user's timezone and current time —
use them to turn "tomorrow at 9" into an exact timestamp.

Errors come back as JSON {"error", "message", "hint"}: follow the hint.
"""

# Провайдер берёт сессию через context.session_factory — тесты подменяют её
oauth_provider = OAuthProvider(session_factory=lambda: context.session_factory())


def auth_settings() -> AuthSettings | None:
    """OAuth 2.1 по спецификации MCP: discovery, DCR, PKCE. Без PUBLIC_BASE_URL — выключен."""
    if not settings.PUBLIC_BASE_URL:
        return None
    return AuthSettings(
        issuer_url=settings.PUBLIC_BASE_URL,
        resource_server_url=f"{settings.PUBLIC_BASE_URL}/mcp",
        # Ресурс токена проверяет OAuthProvider.load_access_token
        validate_token_resource=False,
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    )


_auth = auth_settings()

mcp = MCPServer(
    name="tirazh",
    title="Tirazh — Telegram channel publisher",
    instructions=INSTRUCTIONS,
    version="0.1.0",
    lifespan=mcp_lifespan,
    auth=_auth,
    auth_server_provider=oauth_provider if _auth else None,
)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)

ChannelId = Annotated[int, Field(description="Channel id from list_channels.")]
PostId = Annotated[int, Field(description="Post id from create_draft or list_posts.")]
PostText = Annotated[
    str,
    Field(
        description="Post text: Telegram HTML for format=text, Rich HTML for format=rich "
        "(see server instructions for allowed tags and limits)."
    ),
]
PostFormat = Annotated[
    PostFormatEnum,
    Field(description='"text" — a regular post (default); "rich" — a rich message, see server instructions.'),
]
PUBLISH_AT_HELP = "ISO 8601 with offset, e.g. 2026-12-05T09:00:00+05:00. Must be in the future."
PublishAt = Annotated[datetime | None, Field(description=PUBLISH_AT_HELP)]
Media = Annotated[
    list[MediaIn] | None,
    Field(
        max_length=1,
        description='At most one item: {"type": "photo"|"video", "url": "..."} or {"upload_id": N} '
        "(see server instructions for limits).",
    ),
]


class PostListOut(BaseModel):
    posts: list[PostOut]


class RecentPostsOut(BaseModel):
    posts: list[RecentPostOut]


class UploadsOut(BaseModel):
    uploads: list[UploadOut]


class ScheduledOut(PostWithWarningsOut):
    # Время публикации в таймзоне пользователя — чтобы ИИ подтвердил его словами
    publish_at_local: str | None = None


# ─── Каналы ───────────────────────────────────────────────────────────────────


@mcp.tool(annotations=READ_ONLY)
async def list_channels(ctx: Context) -> ChannelsOut:
    """List the user's Telegram channels connected to the bot, plus the user's timezone and current time.

    Call this first. Only channels with can_post=true accept drafts. If the list is empty, the user
    must add the bot as an admin with the "Post messages" right to their channel.
    """
    async with tool_scope(ctx) as scope:
        return await ChannelService(db=scope.db, tg=scope.tg).list_for_user(scope.user_id)


@mcp.tool(annotations=READ_ONLY)
async def get_channel_profile(channel_id: ChannelId, ctx: Context) -> ChannelProfileWithClockOut:
    """Get the channel's style guide: language, tone, rubrics, hashtags, rules and example posts.

    Use it before writing a post. Empty fields mean the user hasn't described the style yet —
    then rely on get_recent_posts, and offer to save what you learn with update_channel_profile.
    """
    async with tool_scope(ctx) as scope:
        return await ChannelService(db=scope.db, tg=scope.tg).get_profile(scope.user_id, channel_id)


@mcp.tool(annotations=WRITES)
async def update_channel_profile(
    channel_id: ChannelId,
    ctx: Context,
    language: Annotated[str | None, Field(description="Main language, e.g. 'ru' or 'en'.")] = None,
    tone: Annotated[str | None, Field(description="Voice and tone, free text.")] = None,
    rubrics: Annotated[
        list[dict] | None,
        Field(description="Recurring rubrics, e.g. [{'name': '...', 'description': '...'}]."),
    ] = None,
    hashtags: Annotated[list[str] | None, Field(description="Hashtags the channel uses.")] = None,
    rules: Annotated[str | None, Field(description="Do's and don'ts, free text.")] = None,
    examples: Annotated[list[str] | None, Field(description="Example posts that show the style.")] = None,
) -> ChannelProfileOut:
    """Save or change the channel's style guide. Only the fields you pass are changed.

    Save only what the user confirmed — this guide is used for every future post.
    """
    values = {
        name: value
        for name, value in {
            "language": language,
            "tone": tone,
            "rubrics": rubrics,
            "hashtags": hashtags,
            "rules": rules,
            "examples": examples,
        }.items()
        if value is not None
    }
    async with tool_scope(ctx) as scope:
        return await ChannelService(db=scope.db, tg=scope.tg).update_profile(
            scope.user_id, channel_id, ChannelProfileIn(**values)
        )


@mcp.tool(annotations=READ_ONLY)
async def get_recent_posts(
    channel_id: ChannelId,
    ctx: Context,
    limit: Annotated[int, Field(ge=1, le=20, description="How many posts, newest first (1–20).")] = 10,
) -> RecentPostsOut:
    """Recent posts of the channel: posted directly in Telegram, imported by the user, or published here.

    Use them to match the style and not repeat recent topics.
    """
    async with tool_scope(ctx) as scope:
        service = build_post_service(scope.db, scope.tg)
        return RecentPostsOut(posts=await service.get_recent_posts(scope.user_id, channel_id, limit))


# ─── Черновики ────────────────────────────────────────────────────────────────


@mcp.tool(annotations=WRITES)
async def create_draft(
    channel_id: ChannelId,
    text: PostText,
    ctx: Context,
    format: PostFormat = PostFormatEnum.text,
    media: Media = None,
    publish_at: PublishAt = None,
) -> PostWithWarningsOut:
    """Create a draft and send its exact preview to the user in the Telegram bot.

    Nothing is published yet. publish_at only proposes a time: the preview offers a button to
    confirm it. Read the returned warnings — the service may have removed unsupported tags, and
    "Telegram rejected the preview" means the post must be fixed with update_draft.
    For format="rich" put media into the HTML; the media parameter is for text posts only.
    """
    payload = DraftCreateIn(
        channel_id=channel_id, text=text, format=format, media=media or [], publish_at=publish_at
    )
    async with tool_scope(ctx) as scope:
        return await build_post_service(scope.db, scope.tg).create_draft(scope.user_id, payload)


@mcp.tool(annotations=WRITES)
async def update_draft(
    post_id: PostId,
    ctx: Context,
    text: Annotated[
        str | None, Field(description="New full text, in the post's format (Telegram HTML or Rich HTML).")
    ] = None,
    format: Annotated[
        PostFormatEnum | None,
        Field(description="Switch between text and rich. Needs text in the new format."),
    ] = None,
    media: Annotated[
        list[MediaIn] | None,
        Field(
            max_length=1, description="New media, replaces the current one. Same format as in create_draft."
        ),
    ] = None,
    remove_media: Annotated[bool, Field(description="Remove the photo or video from the post.")] = False,
    publish_at: PublishAt = None,
) -> PostWithWarningsOut:
    """Change a draft (or a scheduled post before it goes out). The preview updates in place.

    Pass only what changes; text replaces the whole text. Any change cancels the user's earlier
    approval: a scheduled post goes back to waiting for approval if the user requires it.
    """
    fields: dict = {}
    if text is not None:
        fields["text"] = text
    if format is not None:
        fields["format"] = format
    if remove_media:
        fields["media"] = []
    elif media is not None:
        fields["media"] = media
    if publish_at is not None:
        fields["publish_at"] = publish_at
    async with tool_scope(ctx) as scope:
        return await build_post_service(scope.db, scope.tg).update_draft(
            scope.user_id, post_id, DraftUpdateIn(**fields)
        )


@mcp.tool(annotations=WRITES)
async def publish_draft(post_id: PostId, ctx: Context) -> PostWithWarningsOut:
    """Publish the draft as soon as possible.

    If the user requires approval, the status becomes awaiting_approval: tell the user to press
    "Опубликовать сейчас" under the preview in Telegram. Otherwise it goes out within seconds;
    call list_posts later to get the link.
    """
    async with tool_scope(ctx) as scope:
        return await build_post_service(scope.db, scope.tg).publish_draft(scope.user_id, post_id)


@mcp.tool(annotations=WRITES)
async def schedule_draft(
    post_id: PostId,
    publish_at: Annotated[datetime, Field(description=PUBLISH_AT_HELP)],
    ctx: Context,
) -> ScheduledOut:
    """Schedule the draft for publish_at.

    If the user requires approval, the post waits for the "Подтвердить на …" button under the
    preview. publish_at_local in the result is the time in the user's timezone — confirm it to the user.
    """
    async with tool_scope(ctx) as scope:
        service = build_post_service(scope.db, scope.tg)
        result = await service.schedule_draft(scope.user_id, post_id, publish_at)
        user = await UserRepository(db=scope.db).get(scope.user_id)
        local = None
        if result.post.publish_at is not None and user is not None:
            local = result.post.publish_at.astimezone(ZoneInfo(user.timezone)).isoformat()
        return ScheduledOut(**result.model_dump(), publish_at_local=local)


@mcp.tool(annotations=READ_ONLY)
async def list_posts(
    ctx: Context,
    channel_id: Annotated[int | None, Field(description="Only this channel.")] = None,
    status: Annotated[
        str | None,
        Field(
            description="Only this status: draft, awaiting_approval, scheduled, publishing, "
            "published, failed, cancelled."
        ),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=100, description="How many posts, newest first.")] = 20,
) -> PostListOut:
    """List posts created through this service.

    Drafts, scheduled, published (with links) and failed (with the error text).
    """
    async with tool_scope(ctx) as scope:
        posts = await build_post_service(scope.db, scope.tg).list_posts(
            scope.user_id, channel_id=channel_id, status=status, limit=limit
        )
        return PostListOut(posts=posts)


@mcp.tool(annotations=DESTRUCTIVE)
async def cancel_post(post_id: PostId, ctx: Context) -> PostOut:
    """Cancel a draft or a scheduled post. It can't be resumed — create a new draft instead.

    Already published posts can't be cancelled here.
    """
    async with tool_scope(ctx) as scope:
        return await build_post_service(scope.db, scope.tg).cancel(scope.user_id, post_id)


@mcp.tool(annotations=DESTRUCTIVE)
async def edit_published_post(post_id: PostId, text: PostText, ctx: Context) -> PostWithWarningsOut:
    """Fix the text of a post already published in the channel. The change is visible to subscribers at once.

    Pass the whole new text in the post's format. A post sent as a photo or video keeps its caption
    limit of 1024 characters and its media; a rich post can change its media in the HTML. The
    format can't be changed. Ask the user before editing a published post.
    """
    async with tool_scope(ctx) as scope:
        return await build_post_service(scope.db, scope.tg).edit_published_post(scope.user_id, post_id, text)


# ─── Медиа ────────────────────────────────────────────────────────────────────


@mcp.tool(annotations=READ_ONLY)
async def list_uploads(
    ctx: Context,
    limit: Annotated[int, Field(ge=1, le=50, description="How many uploads, newest first.")] = 10,
) -> UploadsOut:
    """Photos and videos the user sent to the Telegram bot, newest first.

    The bot answers each upload with "медиа #N" — N is upload_id. Attach one to a post with
    media=[{"upload_id": N}] in create_draft or update_draft. Uploads have no size limit, unlike
    links. If the list is empty, ask the user to send the photo or video to the bot.
    """
    async with tool_scope(ctx) as scope:
        uploads = await MediaUploadService(db=scope.db).list_for_user(scope.user_id, limit)
        return UploadsOut(uploads=uploads)
