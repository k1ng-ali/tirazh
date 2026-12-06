from enum import Enum


class MediaKindEnum(str, Enum):
    """Вид медиа поста или загрузки."""

    photo = "photo"
    video = "video"


class UploadOutcomeEnum(str, Enum):
    """Чем закончилась загрузка медиа боту."""

    saved = "saved"
    # Тот же файл уже загружен — возвращаем прежний номер
    duplicate = "duplicate"
    # Пользователь не нажимал /start
    not_registered = "not_registered"
    not_allowed = "not_allowed"
