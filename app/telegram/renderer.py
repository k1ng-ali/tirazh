"""
Как пост выглядит в Telegram. Одна функция для превью (шаг 4) и публикации
(шаг 5) — поэтому превью в личке совпадает с постом в канале.

| Пост                                | Сообщение                                    |
|-------------------------------------|----------------------------------------------|
| только текст                        | sendMessage, превью ссылок выключено          |
| фото + текст ≤ 1024                 | sendPhoto с подписью                         |
| фото по URL + текст > 1024          | sendMessage с большим превью картинки сверху |
| видео + текст ≤ 1024                | sendVideo с подписью                         |
| format = rich (SPEC 1.3)            | sendRichMessage, медиа по tg://…?id=mN       |

Видео и фото из загрузки с текстом длиннее 1024 не бывает: validate_post_content
отклоняет такой пост раньше (SPEC 1.2).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from app.enums.media import MediaKindEnum
from app.enums.post_format import PostFormatEnum
from app.telegram.formatting import CAPTION_LIMIT, sanitize_html


class RenderModeEnum(str, Enum):
    text = "text"
    photo = "photo"
    video = "video"
    text_with_image_preview = "text_with_image_preview"
    rich = "rich"


# Сообщения, где медиа — сам файл (а не превью ссылки)
MEDIA_MODES = {RenderModeEnum.photo, RenderModeEnum.video}


class MediaLike(Protocol):
    """PostMedia или любое медиа с теми же полями."""

    kind: str
    url: str | None
    file_id: str | None


@dataclass(frozen=True)
class RichMediaItem:
    """Медиа rich-поста: вид и источник (file_id, если уже есть, иначе URL)."""

    kind: str
    source: str


@dataclass(frozen=True)
class RenderedPost:
    mode: RenderModeEnum
    html: str
    # Для photo/video — источник файла (file_id предпочтительнее), для превью ссылки — url
    media_url: str | None = None
    file_id: str | None = None
    # Для rich — все медиа по порядку появления в HTML
    rich_media: tuple[RichMediaItem, ...] = ()

    @property
    def has_media_file(self) -> bool:
        return self.mode in MEDIA_MODES


def render_post(
    text: str, media: Sequence[MediaLike] = (), post_format: str = PostFormatEnum.text.value
) -> RenderedPost:
    """text — уже очищенный HTML из posts.text, media — медиа поста по порядку."""
    if post_format == PostFormatEnum.rich.value:
        items = tuple(RichMediaItem(kind=item.kind, source=item.file_id or item.url) for item in media)
        return RenderedPost(mode=RenderModeEnum.rich, html=text, rich_media=items)
    if not media:
        return RenderedPost(mode=RenderModeEnum.text, html=text)
    media = media[0]
    kind = MediaKindEnum(media.kind)
    if kind == MediaKindEnum.photo and media.url and sanitize_html(text).length > CAPTION_LIMIT:
        return RenderedPost(mode=RenderModeEnum.text_with_image_preview, html=text, media_url=media.url)
    mode = RenderModeEnum.video if kind == MediaKindEnum.video else RenderModeEnum.photo
    return RenderedPost(mode=mode, html=text, media_url=media.url, file_id=media.file_id)
