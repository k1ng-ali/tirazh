"""
Как пост выглядит в Telegram. Одна функция для превью (шаг 4) и публикации
(шаг 5) — поэтому превью в личке совпадает с постом в канале.

| Пост                                | Сообщение                                    |
|-------------------------------------|----------------------------------------------|
| только текст                        | sendMessage, превью ссылок выключено          |
| фото + текст ≤ 1024                 | sendPhoto с подписью                         |
| фото по URL + текст > 1024          | sendMessage с большим превью картинки сверху |
| видео + текст ≤ 1024                | sendVideo с подписью                         |

Видео и фото из загрузки с текстом длиннее 1024 не бывает: validate_post_content
отклоняет такой пост раньше (SPEC 1.2).
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from app.enums.media import MediaKindEnum
from app.telegram.formatting import CAPTION_LIMIT, sanitize_html


class RenderModeEnum(str, Enum):
    text = "text"
    photo = "photo"
    video = "video"
    text_with_image_preview = "text_with_image_preview"


# Сообщения, где медиа — сам файл (а не превью ссылки)
MEDIA_MODES = {RenderModeEnum.photo, RenderModeEnum.video}


class MediaLike(Protocol):
    """PostMedia или любое медиа с теми же полями."""

    kind: str
    url: str | None
    file_id: str | None


@dataclass(frozen=True)
class RenderedPost:
    mode: RenderModeEnum
    html: str
    # Для photo/video — источник файла (file_id предпочтительнее), для превью ссылки — url
    media_url: str | None = None
    file_id: str | None = None

    @property
    def has_media_file(self) -> bool:
        return self.mode in MEDIA_MODES


def render_post(text: str, media: MediaLike | None) -> RenderedPost:
    """text — уже очищенный HTML из posts.text, media — первое медиа поста или None."""
    if media is None:
        return RenderedPost(mode=RenderModeEnum.text, html=text)
    kind = MediaKindEnum(media.kind)
    if kind == MediaKindEnum.photo and media.url and sanitize_html(text).length > CAPTION_LIMIT:
        return RenderedPost(mode=RenderModeEnum.text_with_image_preview, html=text, media_url=media.url)
    mode = RenderModeEnum.video if kind == MediaKindEnum.video else RenderModeEnum.photo
    return RenderedPost(mode=mode, html=text, media_url=media.url, file_id=media.file_id)
