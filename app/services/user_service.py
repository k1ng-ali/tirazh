from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.user import User
from app.repositories.user_repo import UserRepository
from app.schemas.telegram import TelegramUserIn


def is_telegram_id_allowed(telegram_user_id: int) -> bool:
    """
    Допуск в MVP — allowlist из .env. Источник правды — переменная окружения:
    убрали ID из списка → при следующем действии is_allowed станет false.
    На этапе 2 здесь появится открытая регистрация.
    """
    return telegram_user_id in settings.allowed_telegram_ids


class UserService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = UserRepository(db=db)

    async def register_from_telegram(self, tg_user: TelegramUserIn) -> User:
        """/start: создать пользователя или обновить имя и допуск."""
        user = await self.repo.upsert_from_telegram(
            telegram_user_id=tg_user.telegram_user_id,
            username=tg_user.username,
            first_name=tg_user.first_name,
            is_allowed=is_telegram_id_allowed(tg_user.telegram_user_id),
            timezone=settings.DEFAULT_TIMEZONE,
        )
        await self.db.commit()
        return user
