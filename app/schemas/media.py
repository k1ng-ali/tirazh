from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from app.enums.media import MediaKindEnum


class MediaIn(BaseModel):
    """Медиа поста: публичная ссылка (type + url) или загрузка автора (upload_id)."""

    type: MediaKindEnum | None = Field(
        default=None, description="photo or video. Required with url; taken from the upload otherwise."
    )
    url: str | None = Field(
        default=None,
        description="Direct public link: JPG/PNG/WebP image up to 10 MB or MP4 video up to 50 MB.",
    )
    upload_id: int | None = Field(
        default=None, description="Id of a photo or video the user sent to the bot (see list_uploads)."
    )

    @model_validator(mode="after")
    def _one_source(self) -> "MediaIn":
        if (self.url is None) == (self.upload_id is None):
            raise ValueError("Pass exactly one of url or upload_id")
        if self.url is not None and self.type is None:
            raise ValueError("Pass type (photo or video) together with url")
        return self


class MediaOut(BaseModel):
    type: str
    url: str | None = None
    upload_id: int | None = None


class UploadOut(BaseModel):
    upload_id: int
    type: str
    width: int | None = None
    height: int | None = None
    # Секунды, только у видео
    duration: int | None = None
    file_size: int | None = None
    created_at: datetime | None = None
