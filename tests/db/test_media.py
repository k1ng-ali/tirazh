"""Видео и загрузки медиа боту (SPEC 1.2): черновик, превью, замена медиа, публикация."""

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.core.errors import InvalidInputError, NotFoundError, PermissionDeniedError
from app.enums.media import MediaKindEnum, UploadOutcomeEnum
from app.models import MediaUpload, PostMedia, User
from app.schemas.media import MediaIn
from app.schemas.post import DraftUpdateIn
from app.services.media_upload_service import MediaUploadService, TelegramFileIn
from app.services.post_service import PostService
from app.services.preview_service import PreviewService
from app.services.publisher_service import PublisherService
from app.telegram.renderer import RenderModeEnum
from tests.db.test_post_service import CHAT_ID, OTHER_TG, OWNER_TG, link, setup_env  # noqa: F401
from tests.db.test_preview import IMAGE, FakeImages, PreviewTelegram, create

pytestmark = [pytest.mark.db, pytest.mark.asyncio]

VIDEO_URL = "https://example.com/clip.mp4"


def video_file(file_unique_id: str = "uniq-1") -> TelegramFileIn:
    return TelegramFileIn(
        kind=MediaKindEnum.video,
        file_id=f"upload-{file_unique_id}",
        file_unique_id=file_unique_id,
        width=1280,
        height=720,
        duration=42,
        file_size=200 * 1024 * 1024,
        mime_type="video/mp4",
    )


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
    posts = PostService(db=db, tg=tg, preview=preview)
    publisher = PublisherService(db=db, tg=tg, preview=preview)
    return user, channel, posts, publisher


async def upload(db, telegram_user_id: int = OWNER_TG, file: TelegramFileIn | None = None) -> int:
    outcome, saved = await MediaUploadService(db=db).save_from_telegram(
        telegram_user_id, file or video_file()
    )
    assert outcome == UploadOutcomeEnum.saved
    return saved.id


async def media_rows(db, post_id: int) -> int:
    result = await db.execute(select(func.count(PostMedia.id)).where(PostMedia.post_id == post_id))
    return result.scalar()


# ─── Загрузки боту ────────────────────────────────────────────────────────────


async def test_upload_saved_then_duplicate_returns_same_id(db, env):
    service = MediaUploadService(db=db)
    outcome, first = await service.save_from_telegram(OWNER_TG, video_file())
    assert outcome == UploadOutcomeEnum.saved
    outcome, second = await service.save_from_telegram(OWNER_TG, video_file())
    assert outcome == UploadOutcomeEnum.duplicate and second.id == first.id

    user, *_ = env
    [listed] = await service.list_for_user(user.id)
    assert (listed.upload_id, listed.type, listed.duration) == (first.id, "video", 42)


async def test_upload_refused_for_stranger_and_unregistered(db):
    service = MediaUploadService(db=db)
    assert (await service.save_from_telegram(424242, video_file()))[0] == UploadOutcomeEnum.not_allowed
    # В allowlist, но /start не нажимал — пользователя ещё нет
    assert (await service.save_from_telegram(OTHER_TG, video_file()))[0] == UploadOutcomeEnum.not_registered
    assert (await db.execute(select(func.count(MediaUpload.id)))).scalar() == 0


async def test_list_uploads_requires_allowed_user(db):
    stranger = User(telegram_user_id=424242, is_allowed=False)
    db.add(stranger)
    await db.commit()
    with pytest.raises(PermissionDeniedError):
        await MediaUploadService(db=db).list_for_user(stranger.id)


# ─── Видео по ссылке ──────────────────────────────────────────────────────────


async def test_video_by_url_downloaded_and_sent_as_video(db, env, tg, images):
    user, channel, posts, _ = env
    images.fetch.return_value = b"mp4-bytes"

    result = await create(posts, user, channel, media=[MediaIn(type="video", url=VIDEO_URL)])

    images.fetch.assert_awaited_once_with("video", VIDEO_URL)
    rendered, _, media_bytes = tg.send_rendered.await_args.args[1:]
    assert rendered.mode == RenderModeEnum.video and media_bytes == b"mp4-bytes"
    assert result.post.media[0].type == "video"
    post = await posts.repo.get(result.post.id)
    assert post.media[0].file_id == "file-xyz"


async def test_video_caption_longer_than_1024_rejected_before_save(db, env, images):
    user, channel, posts, _ = env
    with pytest.raises(InvalidInputError) as info:
        await create(posts, user, channel, text="a" * 1025, media=[MediaIn(type="video", url=VIDEO_URL)])
    assert "1024" in info.value.message
    images.fetch.assert_not_awaited()
    assert await posts.list_posts(user.id) == []


# ─── Видео из загрузки ────────────────────────────────────────────────────────


async def test_uploaded_video_sent_by_file_id_without_download(db, env, tg, images):
    user, channel, posts, publisher = env
    upload_id = await upload(db)

    result = await create(posts, user, channel, media=[MediaIn(upload_id=upload_id)])

    images.fetch.assert_not_awaited()
    rendered, _, media_bytes = tg.send_rendered.await_args.args[1:]
    assert rendered.mode == RenderModeEnum.video
    assert rendered.file_id == "upload-uniq-1" and media_bytes is None
    assert result.post.media[0].model_dump() == {"type": "video", "url": None, "upload_id": upload_id}

    # Публикация — по file_id загрузки, без скачивания
    await posts.approve(user.id, result.post.id, revision=1, publish_now=True)
    await publisher.claim_due()
    assert await publisher.publish(result.post.id) == "published"
    [send] = [c for c in tg.send_rendered.await_args_list if c.args[0] == CHAT_ID]
    assert send.args[1].mode == RenderModeEnum.video and send.args[1].file_id == "upload-uniq-1"
    assert send.args[3] is None
    images.fetch.assert_not_awaited()


async def test_foreign_upload_not_found(db, env, tg):
    user, channel, posts, _ = env
    await link(db, tg, actor_tg=OTHER_TG, chat_id=CHAT_ID - 1, username=None)
    foreign = await upload(db, telegram_user_id=OTHER_TG)

    with pytest.raises(NotFoundError) as info:
        await create(posts, user, channel, media=[MediaIn(upload_id=foreign)])
    assert "list_uploads" in info.value.hint


async def test_upload_type_mismatch_rejected(db, env):
    user, channel, posts, _ = env
    upload_id = await upload(db)
    with pytest.raises(InvalidInputError, match="is a video"):
        await create(posts, user, channel, media=[MediaIn(type="photo", upload_id=upload_id)])


async def test_uploaded_photo_long_text_rejected(db, env):
    user, channel, posts, _ = env
    photo = TelegramFileIn(kind=MediaKindEnum.photo, file_id="ph-1", file_unique_id="ph-u1")
    upload_id = await upload(db, file=photo)
    with pytest.raises(InvalidInputError) as info:
        await create(posts, user, channel, text="a" * 1500, media=[MediaIn(upload_id=upload_id)])
    assert "public url" in info.value.hint


# ─── Замена медиа ─────────────────────────────────────────────────────────────


async def test_update_replaces_photo_with_video_and_removes_media(db, env, tg, images):
    user, channel, posts, _ = env
    post = (await create(posts, user, channel, image_url=IMAGE)).post
    upload_id = await upload(db)

    result = await posts.update_draft(user.id, post.id, DraftUpdateIn(media=[MediaIn(upload_id=upload_id)]))

    assert result.post.revision == 2 and result.post.media[0].type == "video"
    assert await media_rows(db, post.id) == 1
    # Медиа сменилось — превью меняет файл, а не только подпись
    rendered = tg.edit_rendered.await_args.args[2]
    assert rendered.mode == RenderModeEnum.video and rendered.file_id == "upload-uniq-1"
    assert tg.edit_rendered.await_args.kwargs["keep_media"] is False

    # То же медиа ещё раз — ничего не меняется
    same = await posts.update_draft(user.id, post.id, DraftUpdateIn(media=[MediaIn(upload_id=upload_id)]))
    assert same.post.revision == 2 and "Nothing changed." in same.warnings

    removed = await posts.update_draft(user.id, post.id, DraftUpdateIn(media=[]))
    assert removed.post.media == [] and removed.post.revision == 3
    assert await media_rows(db, post.id) == 0
