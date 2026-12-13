from enum import Enum


class WelcomeOutcomeEnum(str, Enum):
    """Чем закончилась обработка подписки на канал (SPEC 1.4)."""

    sent = "sent"
    # Канал не подключён, приветствия нет или оно выключено
    skipped = "skipped"
    # Telegram не принял приветствие
    failed = "failed"
