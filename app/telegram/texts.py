"""
Тексты бота (HTML). Названия каналов всегда экранируются.
"""

from html import escape

from app.core.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    PermissionDeniedError,
    QuotaExceededError,
)
from app.enums.channel import ImportOutcomeEnum
from app.enums.media import MediaKindEnum, UploadOutcomeEnum
from app.telegram.gateway import MemberRights

# ─── /start и справка ─────────────────────────────────────────────────────────

START_ALLOWED = (
    "Привет! Я публикую в ваши каналы посты, которые пишет ИИ-ассистент.\n\n"
    "<b>Как подключить канал:</b> добавьте меня в канал администратором с правом "
    "публикации сообщений — кнопка ниже.\n\n"
    "<b>Примеры стиля:</b> перешлите мне старые посты канала, я сохраню их, "
    "чтобы ИИ писал в том же стиле.\n\n"
    "<b>Фото и видео для постов:</b> пришлите их мне — я отвечу номером медиа, "
    "по нему ИИ прикрепит файл к посту."
)

START_NOT_ALLOWED = "Сервис пока работает в закрытом режиме. Доступ скоро откроется."

HELP = (
    "Я принимаю пересланные посты из подключённых каналов — сохраняю их как примеры "
    "стиля, — а также фото и видео для постов. Посты пишет ИИ-ассистент через "
    "коннектор, превью придут сюда."
)

ADD_TO_CHANNEL_BUTTON = "➕ Добавить в канал"


# ─── Привязка канала ──────────────────────────────────────────────────────────


def _bot_rights_warnings(bot_rights: MemberRights) -> list[str]:
    warnings = []
    if not bot_rights.can_post:
        warnings.append("⚠️ У меня нет права публиковать сообщения — включите его в настройках админа.")
    if not bot_rights.can_edit:
        warnings.append("⚠️ Нет права редактировать сообщения — не смогу исправлять опубликованные посты.")
    return warnings


def channel_linked(title: str, bot_rights: MemberRights, actor_rights: MemberRights, is_new: bool) -> str:
    head = "✅ Канал «{}» подключён." if is_new else "🔄 Права в канале «{}» обновлены."
    lines = [head.format(escape(title))]
    lines += _bot_rights_warnings(bot_rights)
    if not actor_rights.can_post:
        lines.append(
            "⚠️ У вас самого нет права публикации в этом канале — публиковать от вашего имени не буду."
        )
    if bot_rights.can_post and actor_rights.can_post:
        lines.append("Можно писать посты через ИИ-ассистента.")
    return "\n".join(lines)


def bot_rights_changed(title: str, bot_rights: MemberRights) -> str:
    lines = [f"🔄 Мои права в канале «{escape(title)}» изменились."]
    lines += _bot_rights_warnings(bot_rights) or ["Публиковать и редактировать могу."]
    return "\n".join(lines)


def bot_removed(title: str) -> str:
    return (
        f"⛔️ Меня убрали из канала «{escape(title)}» или сняли права администратора. "
        "Публиковать туда больше не могу."
    )


def actor_not_admin(title: str) -> str:
    return (
        f"Не смог подключить канал «{escape(title)}»: вы не администратор этого канала " "по данным Telegram."
    )


# ─── Импорт пересланных постов ────────────────────────────────────────────────


def import_result(outcome: ImportOutcomeEnum, channel_title: str | None) -> str | None:
    """None — отвечать не нужно (пустое сообщение из альбома и т.п.)."""
    title = escape(channel_title or "")
    return {
        ImportOutcomeEnum.saved: f"💾 Сохранил пост из «{title}» как пример стиля.",
        ImportOutcomeEnum.duplicate: "Этот пост уже сохранён.",
        ImportOutcomeEnum.not_linked: (
            f"Канал «{title}» не подключён. Сначала добавьте меня в него администратором."
        ),
        ImportOutcomeEnum.not_member: f"Вы не подключали канал «{title}», не могу сохранить пост.",
        ImportOutcomeEnum.not_allowed: START_NOT_ALLOWED,
        ImportOutcomeEnum.empty: None,
    }[outcome]


# ─── Загрузка медиа ───────────────────────────────────────────────────────────

UPLOAD_VIDEO_AS_FILE = (
    "Это видео пришло файлом. Пришлите его как видео (без «Отправить как файл»), "
    "тогда его можно будет прикрепить к посту."
)


def upload_result(outcome: UploadOutcomeEnum, kind: MediaKindEnum, upload_id: int | None) -> str:
    what = "Видео" if kind == MediaKindEnum.video else "Фото"
    icon = "🎬" if kind == MediaKindEnum.video else "🖼"
    ask = f"Попросите ИИ-ассистента: «сделай пост с медиа #{upload_id}»."
    return {
        UploadOutcomeEnum.saved: f"{icon} {what} сохранено — медиа #{upload_id}.\n{ask}",
        UploadOutcomeEnum.duplicate: f"{icon} {what} уже сохранено — медиа #{upload_id}.\n{ask}",
        UploadOutcomeEnum.not_registered: "Сначала нажмите /start.",
        UploadOutcomeEnum.not_allowed: START_NOT_ALLOWED,
    }[outcome]


# ─── Превью ───────────────────────────────────────────────────────────────────

PREVIEW_NOW = "✅ Подтверждено — пост уйдёт в канал в ближайшие секунды."
PREVIEW_AT = "🕒 Подтверждено — пост выйдет в назначенное время."
PREVIEW_CANCELLED = "❌ Пост отменён."
PREVIEW_STALE = "Это превью устарело: пост изменили. Используйте кнопки под новым превью."
PREVIEW_NEED_START = "Сначала нажмите /start."


def preview_error(exc: DomainError) -> str:
    """Ошибка доменного слоя → понятный автору текст во всплывающем окне."""
    if isinstance(exc, NotFoundError):
        return "Пост не найден."
    if isinstance(exc, PermissionDeniedError):
        return (
            "Нет прав на публикацию. Проверьте, что вы и бот — администраторы канала "
            "с правом публиковать сообщения."
        )
    if isinstance(exc, QuotaExceededError):
        return "Лимит тарифа исчерпан, попробуйте позже."
    if isinstance(exc, ConflictError) and "already approved" in exc.message:
        return "Пост уже подтверждён."
    if isinstance(exc, ConflictError):
        return "Это действие сейчас недоступно для поста."
    return "Не получилось: " + exc.message


# ─── Публикация (планировщик) ─────────────────────────────────────────────────


def post_published(title: str, post_id: int, link: str | None) -> str:
    """Запасной вариант, если превью с кнопкой-ссылкой обновить не удалось."""
    text = f"✅ Пост #{post_id} опубликован в «{escape(title)}»."
    if link:
        text += f"\n{escape(link)}"
    return text


def post_publish_failed(title: str, post_id: int, error: str) -> str:
    return (
        f"❌ Не удалось опубликовать пост #{post_id} в «{escape(title)}».\n"
        f"Причина: <code>{escape(error)}</code>\n\n"
        "Под превью снова есть кнопки: исправьте причину и опубликуйте ещё раз."
    )


def post_publish_interrupted(title: str, post_id: int) -> str:
    return (
        f"⚠️ Публикация поста #{post_id} в «{escape(title)}» прервалась на середине: "
        "пост мог выйти, а мог и не выйти.\n\n"
        "Проверьте канал, прежде чем публиковать его снова, — иначе получится дубль."
    )


# ─── Приветствие подписчикам (SPEC 1.4) ───────────────────────────────────────


def welcome_preview(title: str, enabled: bool) -> str:
    state = "включено" if enabled else "<b>выключено</b> — подписчики его не получат"
    return (
        f"👋 Приветствие для новых подписчиков «{escape(title)}» ({state}).\n"
        "Ниже — как его увидит подписчик сразу после подписки: только он, в ленте канала. "
        "Вместо {name} подписчик увидит своё имя."
    )


def welcome_failed(title: str, no_right: bool) -> str:
    if no_right:
        reason = "у меня нет права «Приветственные сообщения». Включите его: канал → Администраторы → бот."
    else:
        reason = "Telegram не принял сообщение. Попросите ИИ проверить и поправить приветствие."
    return (
        f"⚠️ Не смог отправить приветствие новому подписчику «{escape(title)}»: {reason}\n"
        "Напишу снова, только если ошибка повторится после успешной отправки."
    )
