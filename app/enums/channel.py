from enum import Enum


class BotStatusEnum(str, Enum):
    """Статус бота в канале — из апдейта my_chat_member."""

    administrator = "administrator"
    member = "member"
    left = "left"
    kicked = "kicked"


class MemberRoleEnum(str, Enum):
    """Роль пользователя сервиса в канале."""

    owner = "owner"
    admin = "admin"


class LinkOutcomeEnum(str, Enum):
    """Чем закончилась обработка my_chat_member."""

    # Канал привязан к добавившему (или права подтверждены заново)
    linked = "linked"
    # Бота добавил не допущенный пользователь, канал никому не привязан — бот вышел
    not_allowed = "not_allowed"
    # Добавивший не админ канала по getChatMember
    not_admin = "not_admin"
    # Права бота поменял кто-то посторонний; привязанные авторы уведомлены
    rights_updated = "rights_updated"
    # Бота удалили или сняли админку
    bot_removed = "bot_removed"


class ImportOutcomeEnum(str, Enum):
    """Чем закончился импорт пересланного поста."""

    saved = "saved"
    duplicate = "duplicate"
    not_linked = "not_linked"
    not_member = "not_member"
    not_allowed = "not_allowed"
    empty = "empty"
