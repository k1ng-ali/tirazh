"""
Команды для ручной проверки превью без ИИ-клиента. Подключаются только при DEV_MODE.

/testdraft [photo|long]       — черновик в первый доступный канал, выход через 10 минут
/testedit <id> [photo|long|text] — правка черновика (вид поста можно сменить)
"""

from datetime import UTC, datetime, timedelta

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.repositories.user_repo import UserRepository
from app.schemas.post import DraftCreateIn, DraftUpdateIn
from app.services.channel_service import ChannelService
from app.services.factory import build_post_service
from app.telegram.gateway import TelegramGateway

router = Router(name="dev")
router.message.filter(F.chat.type == ChatType.PRIVATE)

SAMPLE_IMAGE = "https://telegram.org/img/t_logo.png"
SHORT_TEXT = '<b>Тестовый пост</b>\n\nПроверка превью: <i>курсив</i>, <a href="https://t.me">ссылка</a>.'
LONG_PARAGRAPH = (
    "Длинный текст, который не помещается в подпись к фото, поэтому картинка показывается "
    "превью ссылки над текстом. "
)


def _sample(kind: str, stamp: str) -> tuple[str, str | None]:
    text = f"{SHORT_TEXT}\n\nВерсия от {stamp}"
    if kind == "photo":
        return text, SAMPLE_IMAGE
    if kind == "long":
        return f"{text}\n\n" + LONG_PARAGRAPH * 12, SAMPLE_IMAGE
    return text, None


def _stamp() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S UTC")


@router.message(Command("testdraft"))
async def on_test_draft(message: Message, command: CommandObject, db: AsyncSession, tg: TelegramGateway):
    user = await UserRepository(db=db).get_by_telegram_id(message.from_user.id)
    if user is None:
        await message.answer("Сначала /start.")
        return
    try:
        channels = (await ChannelService(db=db, tg=tg).list_for_user(user.id)).channels
        channel = next((item for item in channels if item.can_post), None)
        if channel is None:
            await message.answer("Нет канала, где можно публиковать.")
            return
        text, image_url = _sample((command.args or "").strip(), _stamp())
        result = await build_post_service(db=db, tg=tg).create_draft(
            user.id,
            DraftCreateIn(
                channel_id=channel.id,
                text=text,
                image_url=image_url,
                publish_at=datetime.now(UTC) + timedelta(minutes=10),
            ),
        )
    except DomainError as exc:
        await message.answer(f"Ошибка: {exc.message}")
        return
    note = f"Черновик #{result.post.id} создан."
    if result.warnings:
        note += "\n" + "\n".join(result.warnings)
    await message.answer(note)


@router.message(Command("testedit"))
async def on_test_edit(message: Message, command: CommandObject, db: AsyncSession, tg: TelegramGateway):
    args = (command.args or "").split()
    if not args or not args[0].isdigit():
        await message.answer("Формат: /testedit <id> [photo|long|text]")
        return
    user = await UserRepository(db=db).get_by_telegram_id(message.from_user.id)
    if user is None:
        await message.answer("Сначала /start.")
        return

    stamp = _stamp()
    if len(args) > 1:
        text, image_url = _sample(args[1], stamp)
        payload = DraftUpdateIn(text=text, image_url=image_url)
    else:
        payload = DraftUpdateIn(text=_sample("text", stamp)[0])
    try:
        result = await build_post_service(db=db, tg=tg).update_draft(user.id, int(args[0]), payload)
    except DomainError as exc:
        await message.answer(f"Ошибка: {exc.message}")
        return
    note = f"Черновик #{result.post.id}: ревизия {result.post.revision}."
    if result.warnings:
        note += "\n" + "\n".join(result.warnings)
    await message.answer(note)
