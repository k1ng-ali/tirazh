from enum import Enum


class PostSourceEnum(str, Enum):
    """Откуда пост попал в базу."""

    # Создан через сервис (MCP → черновик → публикация)
    service = "service"
    # Пойман апдейтом channel_post — опубликован в канале напрямую
    channel = "channel"
    # Переслан автором боту из канала (старые посты как примеры стиля)
    import_ = "import"
