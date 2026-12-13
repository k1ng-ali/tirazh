from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.enums.post_format import FormatPreferenceEnum


class ClockOut(BaseModel):
    """Текущее время: ИИ не знает, который час (SPEC 1.1, принцип 7)."""

    now_utc: datetime
    now_local: datetime
    timezone: str


class ChannelOut(BaseModel):
    id: int
    title: str
    username: str | None = None
    # Можно публиковать: бот — админ с правом публикации и автор тоже
    can_post: bool
    # Бот может править опубликованные посты
    can_edit: bool
    role: str


class ChannelsOut(BaseModel):
    clock: ClockOut
    channels: list[ChannelOut]


class ChannelProfileIn(BaseModel):
    """Частичное обновление стайлгайда: меняются только переданные поля."""

    language: str | None = Field(default=None, max_length=32)
    tone: str | None = Field(default=None, max_length=2000)
    rubrics: list[dict] | None = None
    hashtags: list[str] | None = None
    rules: str | None = Field(default=None, max_length=4000)
    examples: list[str] | None = None
    preferred_format: FormatPreferenceEnum | None = None


class ChannelProfileOut(BaseModel):
    channel_id: int
    language: str | None = None
    tone: str | None = None
    rubrics: list[dict] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)
    rules: str | None = None
    examples: list[str] = Field(default_factory=list)
    preferred_format: FormatPreferenceEnum = FormatPreferenceEnum.auto

    model_config = ConfigDict(from_attributes=True)


class ChannelProfileWithClockOut(BaseModel):
    profile: ChannelProfileOut
    clock: ClockOut
