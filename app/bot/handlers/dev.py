"""
Команды для ручной проверки превью без ИИ-клиента. Подключаются только при DEV_MODE.

/testdraft [photo|long|rich]  — черновик в первый доступный канал, выход через 10 минут
/testedit <id> [photo|long|text|rich] — правка черновика (вид поста и формат можно сменить)
"""

from datetime import UTC, datetime, timedelta

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.enums.post_format import PostFormatEnum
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


def _rich_sample(stamp: str) -> str:
    """Rich Message (SPEC 1.3): заголовок, список, таблица, сворачиваемый блок, фото с подписью."""
    return (
        "<h2>Тестовый rich-пост</h2>"
        f"<p>Проверка <b>Rich Message</b> от {stamp}.</p>"
        '<ul><li>пункт списка</li><li><input type="checkbox" checked> выполненный пункт</li></ul>'
        "<table bordered><tr><th>Поле</th><th>Значение</th></tr><tr><td>формат</td><td>rich</td></tr></table>"
        f'<figure><img src="{SAMPLE_IMAGE}"/><figcaption>Картинка по ссылке</figcaption></figure>'
        "<details><summary>Подробнее</summary><p>Скрытый текст.</p></details>"
    )


def _sample(kind: str, stamp: str) -> tuple[str, str | None]:
    text = f"{SHORT_TEXT}\n\nВерсия от {stamp}"
    if kind == "photo":
        return text, SAMPLE_IMAGE
    if kind == "long":
        return f"{text}\n\n" + LONG_PARAGRAPH * 12, SAMPLE_IMAGE
    if kind == "rich":
        return _rich_sample(stamp), None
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
        kind = (command.args or "").strip()
        text, image_url = _sample(kind, _stamp())
        result = await build_post_service(db=db, tg=tg).create_draft(
            user.id,
            DraftCreateIn(
                channel_id=channel.id,
                text=text,
                format=PostFormatEnum.rich if kind == "rich" else PostFormatEnum.text,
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
        await message.answer("Формат: /testedit <id> [photo|long|text|rich]")
        return
    user = await UserRepository(db=db).get_by_telegram_id(message.from_user.id)
    if user is None:
        await message.answer("Сначала /start.")
        return

    stamp = _stamp()
    if len(args) > 1:
        text, image_url = _sample(args[1], stamp)
        post_format = PostFormatEnum.rich if args[1] == "rich" else PostFormatEnum.text
        payload = DraftUpdateIn(text=text, image_url=image_url, format=post_format)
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
