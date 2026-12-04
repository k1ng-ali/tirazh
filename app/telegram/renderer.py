"""
Как пост выглядит в Telegram. Одна функция для превью (шаг 4) и публикации
(шаг 5) — поэтому превью в личке совпадает с постом в канале.

| Пост                          | Сообщение                                    |
|-------------------------------|----------------------------------------------|
| только текст                  | sendMessage, превью ссылок выключено          |
| картинка + текст ≤ 1024       | sendPhoto с подписью                         |
| картинка + текст > 1024       | sendMessage с большим превью картинки сверху |
"""

from dataclasses import dataclass
from enum import Enum

from app.telegram.formatting import CAPTION_LIMIT, sanitize_html


class RenderModeEnum(str, Enum):
    text = "text"
    photo = "photo"
    text_with_image_preview = "text_with_image_preview"


@dataclass(frozen=True)
class RenderedPost:
    mode: RenderModeEnum
    html: str
    image_url: str | None = None
    image_file_id: str | None = None


def render_post(text: str, image_url: str | None, image_file_id: str | None) -> RenderedPost:
    """text — уже очищенный HTML из posts.text."""
    if image_url is None:
        return RenderedPost(mode=RenderModeEnum.text, html=text)
    if sanitize_html(text).length <= CAPTION_LIMIT:
        return RenderedPost(
            mode=RenderModeEnum.photo, html=text, image_url=image_url, image_file_id=image_file_id
        )
    return RenderedPost(mode=RenderModeEnum.text_with_image_preview, html=text, image_url=image_url)
