from datetime import datetime

from pydantic import BaseModel, Field


class DraftCreateIn(BaseModel):
    channel_id: int
    # HTML-разметка Telegram
    text: str
    image_url: str | None = None
    # Желаемое время публикации (ISO 8601 со смещением); кнопка превью предложит его
    publish_at: datetime | None = None


class DraftUpdateIn(BaseModel):
    """Частичная правка. image_url=None, переданный явно, убирает картинку."""

    text: str | None = None
    image_url: str | None = None
    publish_at: datetime | None = None


class PostOut(BaseModel):
    id: int
    channel_id: int
    channel_title: str
    source: str
    status: str
    text: str
    image_url: str | None = None
    publish_at: datetime | None = None
    published_at: datetime | None = None
    revision: int
    # Текущая ревизия подтверждена автором (публикация разрешена)
    is_approved: bool
    # Ссылка на пост в канале, если опубликован
    link: str | None = None
    error: str | None = None
    created_at: datetime | None = None


class PostWithWarningsOut(BaseModel):
    post: PostOut
    # Что сервис поправил в разметке или о чём стоит знать ИИ
    warnings: list[str] = Field(default_factory=list)


class RecentPostOut(BaseModel):
    text: str
    source: str
    published_at: datetime | None = None
    link: str | None = None
