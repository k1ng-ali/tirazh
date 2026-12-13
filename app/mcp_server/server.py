"""
MCP-сервер Tirazh: инструменты из SPEC («MCP-инструменты MVP», 1.2 — list_uploads,
1.4 — приветствие подписчикам).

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
from app.enums.post_format import FormatPreferenceEnum, PostFormatEnum
from app.mcp_server import context
from app.mcp_server.context import mcp_lifespan, tool_scope
from app.repositories.user_repo import UserRepository
from app.schemas.channel import ChannelProfileIn, ChannelProfileOut, ChannelProfileWithClockOut, ChannelsOut
from app.schemas.media import MediaIn, UploadOut
from app.schemas.post import DraftCreateIn, DraftUpdateIn, PostOut, PostWithWarningsOut, RecentPostOut
from app.schemas.welcome import MAX_BUTTON_ROWS, ButtonRow, WelcomeIn, WelcomeOut, WelcomeWithWarningsOut
from app.services.channel_service import ChannelService
from app.services.factory import build_post_service
from app.services.media_upload_service import MediaUploadService
from app.services.oauth_service import OAuthProvider
from app.services.welcome_service import WelcomeService

INSTRUCTIONS = """\
Tirazh publishes posts to the user's Telegram channels.

Flow: list_channels -> get_channel_profile + get_recent_posts (style, preferred_format, recent
topics) -> create_draft (the user gets an exact preview in the Telegram bot) -> update_draft for
edits -> publish_draft / schedule_draft, or the user presses a button under the preview. If the
user requires approval, the post waits for one tap in Telegram: tell the user so.

Two formats - choose on every post (rules in create_draft, tags in its format parameter):
- text: a regular post, Telegram HTML, up to 4096 characters, one photo or video.
- rich: a rich message - headings, lists, tables, collapsible blocks, up to 50 photos/videos,
  up to 32768 characters. Prefer it for structured or long posts.

A channel can also have a welcome message for new subscribers: set_channel_welcome.

Times are ISO 8601 with an offset; list_channels returns the user's timezone and current time.
Errors are JSON {"error", "message", "hint"}: follow the hint. Read the warnings of every
create_draft/update_draft result: they include format hints.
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
TEXT_HTML_HELP = (
    "Telegram HTML (format=text): <b>, <i>, <u>, <s>, <a href>, <code>, <pre>, <blockquote>, "
    "<blockquote expandable>, <tg-spoiler>. Plain newlines, no <p>/<br>/<h1>/<li>. Up to 4096 "
    "characters; with a photo or video the text is a caption: up to 1024 (a photo by url may have "
    "longer text - it is then shown as a large preview above the text)."
)
RICH_HTML_HELP = (
    "Rich HTML (format=rich): <h1>-<h6>; <p> for every paragraph (plain newlines are not "
    "paragraphs); <b>, <i>, <u>, <s>, <code>, <mark>, <sub>, <sup>, <tg-spoiler>, <a href>; "
    '<ul>/<ol>/<li>, checklists <li><input type="checkbox" checked>; <blockquote> '
    '(<blockquote expandable>, <cite>); <aside> pull quote; <pre><code class="language-python">; '
    "<hr/>; <table bordered striped> with <caption>, <tr>, <th>, <td>; "
    "<details><summary>Title</summary>...</details> collapsible block; <footer>. "
    'Media goes into the HTML (not the media parameter): <img src="..."/>, '
    '<video src="..."></video>; with a caption <figure><img src="..."/><figcaption>...</figcaption>'
    '</figure>; a grid <tg-collage><img src="..."/><img src="..."/></tg-collage>. src is a direct '
    "https link (photo up to 5 MB, video up to 20 MB) or upload:N (a file the user sent to the bot, "
    'see list_uploads). Up to 50 media. Button: <tg-button type="url" url="https://...">Text'
    "</tg-button>. Up to 32768 characters. "
    "Example: <h2>3 ways to speed up Postgres</h2><p>Short intro.</p><ol><li><b>Indexes</b> - ...</li>"
    "<li><b>VACUUM</b> - ...</li></ol><details><summary>Benchmarks</summary><table bordered>"
    "<tr><th>Query</th><th>Before</th><th>After</th></tr><tr><td>A</td><td>120 ms</td><td>8 ms</td>"
    "</tr></table></details><p>#postgres</p>"
)
PostText = Annotated[
    str,
    Field(
        description="Post text in the post's format: Telegram HTML for format=text, Rich HTML for "
        "format=rich (tags are listed in the format parameter)."
    ),
]
FORMAT_HELP = '"text" - a regular post; "rich" - a rich message. ' + TEXT_HTML_HELP + " " + RICH_HTML_HELP
PostFormat = Annotated[PostFormatEnum, Field(description=FORMAT_HELP)]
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
    """Get the channel's style guide: language, tone, rubrics, hashtags, rules, example posts and
    preferred_format (text / rich / auto - which post format to use, see create_draft).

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
    preferred_format: Annotated[
        FormatPreferenceEnum | None,
        Field(
            description='Post format for this channel: "auto" - choose per post by its content '
            '(default), "text" - always regular posts, "rich" - always rich messages.'
        ),
    ] = None,
) -> ChannelProfileOut:
    """Save or change the channel's style guide. Only the fields you pass are changed.

    Save only what the user confirmed — this guide is used for every future post. When the user
    says the channel should always (or never) use rich posts, save it as preferred_format.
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
            "preferred_format": preferred_format,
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

    Choose the format first:
    - The user named a format, or the channel profile has preferred_format text/rich -> use it.
    - Otherwise use format="rich" when the post has any of: sections or headings, a list of 3+
      items, steps or a checklist, a comparison or table, more than one photo/video, a long
      text (over ~1000 characters), or details worth hiding in a collapsible block. Guides,
      digests, reviews, release notes, long reads -> rich.
    - Use format="text" for short everyday posts: news, an announcement, a thought, one photo
      with a caption.
    Rich is supported by current Telegram apps; very old apps may not show it.

    Nothing is published yet. publish_at only proposes a time: the preview offers a button to
    confirm it. Read the returned warnings — they may suggest the other format, the service may
    have removed unsupported tags, and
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
        Field(
            description="Switch between text and rich (see the format parameter of create_draft "
            "for tags). Needs the whole text in the new format."
        ),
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


# ─── Приветствие подписчикам (SPEC 1.4) ───────────────────────────────────────


@mcp.tool(annotations=READ_ONLY)
async def get_channel_welcome(channel_id: ChannelId, ctx: Context) -> WelcomeOut:
    """The channel's welcome message for new subscribers: text, buttons, on/off, how many were sent,
    the last delivery error, and whether the bot has the permission to send it.
    """
    async with tool_scope(ctx) as scope:
        return await WelcomeService(db=scope.db, tg=scope.tg).get(scope.user_id, channel_id)


@mcp.tool(annotations=WRITES)
async def set_channel_welcome(
    channel_id: ChannelId,
    ctx: Context,
    text: Annotated[
        str | None,
        Field(
            description="Welcome text in Rich HTML - the same tags as a rich post (see the format "
            "parameter of create_draft): <h2>, <p>, lists, <details>, <img>/<video> with a https src or "
            'upload:N, <tg-button type="url" url="...">. '
            "Placeholders: {name} - the subscriber's first name, {full_name} - first and last name, "
            "{channel} - the channel title, e.g. <h2>Hi, {name}!</h2>. Required when creating the welcome."
        ),
    ] = None,
    buttons: Annotated[
        list[ButtonRow] | None,
        Field(
            max_length=MAX_BUTTON_ROWS,
            description='Url buttons under the message, as rows: [[{"text": "Rules", "url": '
            '"https://..."}], [{"text": "Chat", "url": "https://t.me/..."}]]. Up to 8 rows, 1-4 buttons '
            "per row. [] removes all buttons.",
        ),
    ] = None,
    enabled: Annotated[
        bool | None, Field(description="Turn the welcome on or off. A new welcome is on.")
    ] = None,
) -> WelcomeWithWarningsOut:
    """Create or change the welcome message that new subscribers of the channel get right after
    they subscribe. Only that subscriber sees it ("Only visible to you"), in the channel feed,
    sent as the channel. Pass only what changes.

    The user immediately gets a preview in the Telegram bot. Telegram delivers the welcome only if
    the bot has the admin permission for welcome messages in the channel: if the result warns
    about it, tell the user to enable it (channel -> Administrators -> the bot). Keep the welcome
    short and friendly: what the channel is about, what to read first, links as buttons.
    Address the subscriber by name with {name} (also works in button labels); the preview shows
    the user's own name instead. Callback buttons are not supported, only links.
    """
    payload = WelcomeIn(text=text, buttons=buttons, enabled=enabled)
    async with tool_scope(ctx) as scope:
        return await WelcomeService(db=scope.db, tg=scope.tg).set(scope.user_id, channel_id, payload)
