from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.keyboards import add_to_channel_keyboard
from app.schemas.telegram import TelegramUserIn
from app.services.user_service import UserService
from app.telegram import texts

router = Router(name="start")


@router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def on_start(message: Message, db: AsyncSession, bot: Bot):
    user = await UserService(db=db).register_from_telegram(
        TelegramUserIn(
            telegram_user_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )
    )
    if not user.is_allowed:
        await message.answer(texts.START_NOT_ALLOWED)
        return

    me = await bot.me()
    await message.answer(texts.START_ALLOWED, reply_markup=add_to_channel_keyboard(me.username))
