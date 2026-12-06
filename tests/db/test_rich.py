"""Rich Message на живой БД (SPEC 1.3): черновик, медиа в HTML, правки, публикация, посты канала."""

from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.errors import InvalidInputError
from app.enums.media import MediaKindEnum
from app.models import PostMedia
from app.repositories.post_repo import PostRepository
from app.schemas.media import MediaIn
from app.schemas.post import DraftUpdateIn
from app.services.channel_post_service import ChannelPostService
from app.services.media_upload_service import TelegramFileIn
from app.services.post_service import PostService
from app.services.preview_service import PreviewService
from app.services.publisher_service import PublisherService
from app.telegram.gateway import RejectedError
from app.telegram.renderer import RenderModeEnum
from tests.db.test_media import upload
from tests.db.test_post_service import CHAT_ID, link, setup_env  # noqa: F401
from tests.db.test_preview import FakeImages, PreviewTelegram, create

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

IMG_A = "https://example.com/a.png"
IMG_B = "https://example.com/b.png"
RICH = f'<h2>Guide</h2><p>Step <b>one</b></p><img src="{IMG_A}"/>'


@pytest.fixture
def tg() -> PreviewTelegram:
    return PreviewTelegram()


@pytest.fixture
def images() -> FakeImages:
    return FakeImages()


@pytest_asyncio.fixture
async def env(db, tg, images):
    """(user, channel, post_service, publisher)"""
    user, channel = await link(db, tg)
    preview = PreviewService(db=db, tg=tg, fetcher=images)
    return (
        user,
        channel,
        PostService(db=db, tg=tg, preview=preview),
        PublisherService(db=db, tg=tg, preview=preview),
    )


async def media_of(db, post_id: int) -> list[tuple]:
    rows = await db.execute(
        select(PostMedia).where(PostMedia.post_id == post_id).order_by(PostMedia.position)
    )
    return [(item.kind, item.url, item.upload_id, item.file_id) for item in rows.scalars()]


def channel_sends(tg) -> list:
    return [call for call in tg.send_rendered.await_args_list if call.args[0] == CHAT_ID]


# ─── Черновик ─────────────────────────────────────────────────────────────────


async def test_rich_draft_preview_and_file_ids_remembered(db, env, tg, images):
    user, channel, posts, _ = env

    result = await create(posts, user, channel, text=RICH, format="rich")

    assert result.post.format == "rich"
    assert result.post.media[0].model_dump() == {"type": "photo", "url": IMG_A, "upload_id": None}
    # Файл по ссылке скачивает сам Telegram — сервис ничего не качает
    images.fetch.assert_not_awaited()
    rendered = tg.send_rendered.await_args.args[1]
    assert rendered.mode == RenderModeEnum.rich and rendered.rich_media[0].source == IMG_A
    # file_id из ответа на превью — дальше файл идёт по нему
    assert await media_of(db, result.post.id) == [("photo", IMG_A, None, "rich-file-0")]


async def test_rich_draft_with_upload_and_kind_check(db, env, tg):
    user, channel, posts, _ = env
    video_id = await upload(db)

    result = await create(
        posts, user, channel, text=f'<p>Clip</p><video src="upload:{video_id}"></video>', format="rich"
    )
    rendered = tg.send_rendered.await_args.args[1]
    assert rendered.rich_media[0].source == "upload-uniq-1"
    assert result.post.media[0].upload_id == video_id

    with pytest.raises(InvalidInputError) as info:
        await create(posts, user, channel, text=f'<img src="upload:{video_id}"/>', format="rich")
    assert "<video>" in info.value.hint


async def test_rich_rejects_media_parameter_and_broken_html(db, env):
    user, channel, posts, _ = env
    with pytest.raises(InvalidInputError, match="not used for rich"):
        await create(
            posts, user, channel, text="<p>x</p>", format="rich", media=[MediaIn(type="photo", url=IMG_A)]
        )
    with pytest.raises(InvalidInputError, match="Unclosed tag"):
        await create(posts, user, channel, text="<p>x", format="rich")
    assert await posts.list_posts(user.id) == []


async def test_long_rich_post_allowed_where_text_is_not(db, env):
    user, channel, posts, _ = env
    long = "<p>" + "a" * 5000 + "</p>"
    with pytest.raises(InvalidInputError):
        await create(posts, user, channel, text="a" * 5000)
    assert (await create(posts, user, channel, text=long, format="rich")).post.format == "rich"


async def test_rejected_preview_is_reported_to_ai(db, env, tg):
    user, channel, posts, _ = env
    tg.send_rendered.side_effect = RejectedError("Bad Request: can't parse rich message")

    result = await create(posts, user, channel, text=RICH, format="rich")

    assert result.post.status == "draft"
    assert any("Telegram rejected the preview" in warning for warning in result.warnings)


# ─── Правки ───────────────────────────────────────────────────────────────────


async def test_text_edit_keeps_media_and_reorder_reuses_file_ids(db, env, tg):
    user, channel, posts, _ = env
    post = (
        await create(posts, user, channel, text=f'<img src="{IMG_A}"/><img src="{IMG_B}"/>', format="rich")
    ).post
    before = await media_of(db, post.id)
    assert [row[3] for row in before] == ["rich-file-0", "rich-file-1"]

    # Только текст: строки медиа не пересоздаются
    await posts.update_draft(
        user.id, post.id, DraftUpdateIn(text=f'<p>New</p><img src="{IMG_A}"/><img src="{IMG_B}"/>')
    )
    assert await media_of(db, post.id) == before

    # Порядок сменился: медиа переставлены, file_id сохранены
    await posts.update_draft(
        user.id, post.id, DraftUpdateIn(text=f'<img src="{IMG_B}"/><img src="{IMG_A}"/>')
    )
    assert await media_of(db, post.id) == [
        ("photo", IMG_B, None, "rich-file-1"),
        ("photo", IMG_A, None, "rich-file-0"),
    ]
    rendered = tg.edit_rendered.await_args.args[2]
    assert [item.source for item in rendered.rich_media] == ["rich-file-1", "rich-file-0"]


async def test_switching_format_needs_text_and_drops_rich_media(db, env):
    user, channel, posts, _ = env
    post = (await create(posts, user, channel, text=RICH, format="rich")).post

    with pytest.raises(InvalidInputError, match="needs the whole text"):
        await posts.update_draft(user.id, post.id, DraftUpdateIn(format="text"))

    result = await posts.update_draft(user.id, post.id, DraftUpdateIn(format="text", text="<b>Plain</b>"))
    assert result.post.format == "text" and result.post.media == []
    assert await media_of(db, post.id) == []

    back = await posts.update_draft(user.id, post.id, DraftUpdateIn(format="rich", text="<p>Rich again</p>"))
    assert back.post.format == "rich" and back.post.revision == 3


# ─── Публикация ───────────────────────────────────────────────────────────────


async def published_rich(env, text: str = RICH) -> int:
    user, channel, posts, publisher = env
    post = (await create(posts, user, channel, text=text, format="rich")).post
    await posts.approve(user.id, post.id, revision=1, publish_now=True)
    await publisher.claim_due()
    assert await publisher.publish(post.id) == "published"
    return post.id


async def test_rich_post_published_by_file_id(db, env, tg):
    await published_rich(env)
    [send] = channel_sends(tg)
    rendered = send.args[1]
    assert rendered.mode == RenderModeEnum.rich
    # В канал — файл из превью, без повторного скачивания по ссылке
    assert rendered.rich_media[0].source == "rich-file-0"


async def test_edit_published_rich_post_changes_media(db, env, tg):
    user, channel, posts, _ = env
    post_id = await published_rich(env)
    tg.edit_rendered.reset_mock()

    result = await posts.edit_published_post(user.id, post_id, f'<p>Fixed</p><img src="{IMG_B}"/>')

    channel_edit = next(c for c in tg.edit_rendered.await_args_list if c.args[0] == CHAT_ID)
    assert channel_edit.args[2].mode == RenderModeEnum.rich
    assert channel_edit.args[2].rich_media[0].source == IMG_B
    assert result.post.media[0].url == IMG_B and result.post.revision == 2
    assert await media_of(db, post_id) == [("photo", IMG_B, None, None)]

    with pytest.raises(InvalidInputError, match="Unclosed"):
        await posts.edit_published_post(user.id, post_id, "<p>broken")


# ─── Посты канала ─────────────────────────────────────────────────────────────


async def test_channel_rich_post_saved_with_format_and_service_rich_text_kept(db, env):
    user, channel, posts, _ = env
    service = ChannelPostService(db=db)
    kwargs = dict(
        telegram_chat_id=CHAT_ID,
        chat_title=channel.title,
        chat_username="chan",
        published_at=datetime.now(UTC),
    )
    await service.save_channel_post(
        telegram_message_id=500, text="<h2>From channel</h2>", post_format="rich", **kwargs
    )

    # Свой rich-пост сервиса: апдейт из канала не перезаписывает исходный HTML
    post_id = await published_rich(env)
    post = await PostRepository(db=db).get(post_id)
    await service.save_channel_post(
        telegram_message_id=post.telegram_message_id, text="<p>[photo]</p>", post_format="rich", **kwargs
    )

    recent = await posts.get_recent_posts(user.id, channel.id)
    by_text = {item.text: item.format for item in recent}
    assert by_text == {"<h2>From channel</h2>": "rich", post.text: "rich"}


async def test_uploaded_photo_in_rich_collage(db, env, tg):
    user, channel, posts, _ = env
    photo_id = await upload(
        db, file=TelegramFileIn(kind=MediaKindEnum.photo, file_id="ph-up", file_unique_id="u-ph")
    )
    text = f'<tg-collage><img src="upload:{photo_id}"/><img src="{IMG_A}"/></tg-collage>'

    await create(posts, user, channel, text=text, format="rich")

    rendered = tg.send_rendered.await_args.args[1]
    assert [item.source for item in rendered.rich_media] == ["ph-up", IMG_A]
