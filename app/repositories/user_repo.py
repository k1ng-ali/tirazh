from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.models.user import User
from app.repositories.base_repo import BaseRepository


class UserRepository(BaseRepository):

    async def get(self, user_id: int) -> User | None:
        result = await self.db.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_telegram_id(self, telegram_user_id: int) -> User | None:
        result = await self.db.execute(select(User).where(User.telegram_user_id == telegram_user_id))
        return result.scalar_one_or_none()

    async def upsert_from_telegram(
        self,
        telegram_user_id: int,
        username: str | None,
        first_name: str | None,
        is_allowed: bool,
        timezone: str,
    ) -> User:
        """Создаёт пользователя или обновляет имя и допуск. Таймзона — только при создании."""
        stmt = (
            insert(User)
            .values(
                telegram_user_id=telegram_user_id,
                username=username,
                first_name=first_name,
                is_allowed=is_allowed,
                timezone=timezone,
            )
            .on_conflict_do_update(
                index_elements=[User.telegram_user_id],
                set_={
                    "username": username,
                    "first_name": first_name,
                    "is_allowed": is_allowed,
                    "updated_at": func.now(),
                },
            )
            .returning(User)
            .execution_options(populate_existing=True)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one()
