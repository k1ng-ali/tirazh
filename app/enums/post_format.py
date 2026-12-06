from enum import Enum


class PostFormatEnum(str, Enum):
    """Как пост отправляется в Telegram (SPEC 1.3)."""

    # Обычное сообщение: Telegram HTML, до 4096 символов, одно медиа
    text = "text"
    # Rich Message (sendRichMessage): Rich HTML, до 32 768 символов, до 50 медиа
    rich = "rich"
