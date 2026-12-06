from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from app.enums.media import MediaKindEnum
from app.enums.post_format import PostFormatEnum
from app.schemas.media import MediaIn, MediaOut

# Пока у поста одно медиа (SPEC 1.2); альбомы и Rich Message поднимут лимит
MAX_MEDIA = 1


def _image_as_media(image_url: str | None) -> list[MediaIn]:
    return [] if image_url is None else [MediaIn(type=MediaKindEnum.photo, url=image_url)]


class DraftCreateIn(BaseModel):
    channel_id: int
    # HTML-разметка Telegram (format=text) или Rich HTML (format=rich, SPEC 1.3)
    text: str
    format: PostFormatEnum = PostFormatEnum.text
    media: list[MediaIn] = Field(default_factory=list, max_length=MAX_MEDIA)
    # Старый способ задать картинку (до SPEC 1.2) — превращается в media
    image_url: str | None = None
    # Желаемое время публикации (ISO 8601 со смещением); кнопка превью предложит его
    publish_at: datetime | None = None

    @model_validator(mode="after")
    def _legacy_image(self) -> "DraftCreateIn":
        if self.image_url is not None:
            if self.media:
                raise ValueError("Pass either media or image_url, not both")
            self.media = _image_as_media(self.image_url)
        return self


class DraftUpdateIn(BaseModel):
    """
    Частичная правка. media заменяет медиа поста целиком; media=[] (или
    image_url=None, переданный явно) убирает его.
    """

    text: str | None = None
    # Смена формата — только вместе с новым текстом в этом формате
    format: PostFormatEnum | None = None
    media: list[MediaIn] | None = Field(default=None, max_length=MAX_MEDIA)
    image_url: str | None = None
    publish_at: datetime | None = None

    @model_validator(mode="after")
    def _legacy_image(self) -> "DraftUpdateIn":
        if "image_url" in self.model_fields_set:
            if "media" in self.model_fields_set:
                raise ValueError("Pass either media or image_url, not both")
            # Присваивание отмечает media как переданное (model_fields_set)
            self.media = _image_as_media(self.image_url)
        return self

    @property
    def media_changed(self) -> bool:
        return "media" in self.model_fields_set


class PostOut(BaseModel):
    id: int
    channel_id: int
    channel_title: str
    source: str
    status: str
    text: str
    format: str = PostFormatEnum.text.value
    media: list[MediaOut] = Field(default_factory=list)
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
    format: str = PostFormatEnum.text.value
    source: str
    published_at: datetime | None = None
    link: str | None = None
