from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.telegram import texts

# Диплинк «добавить бота в канал» с заранее отмеченными правами
ADD_TO_CHANNEL_URL = "https://t.me/{username}?startchannel&admin=post_messages+edit_messages"


def add_to_channel_keyboard(bot_username: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=texts.ADD_TO_CHANNEL_BUTTON,
                    url=ADD_TO_CHANNEL_URL.format(username=bot_username),
                )
            ]
        ]
    )
