"""
Хук лимитов (SPEC, принцип 6). В MVP тарифы не применяются, но точки вызова
уже стоят: перед созданием черновика и перед публикацией.

Работает только защита от зацикленного ИИ: MAX_DRAFTS_PER_HOUR черновиков в час.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import QuotaExceededError
from app.models.user import User
from app.repositories.post_repo import PostRepository


class QuotaService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.post_repo = PostRepository(db=db)

    async def check_create_draft(self, user: User) -> None:
        since = datetime.now(UTC) - timedelta(hours=1)
        created = await self.post_repo.count_created_by(author_user_id=user.id, since=since)
        if created >= settings.MAX_DRAFTS_PER_HOUR:
            raise QuotaExceededError(
                f"Too many drafts: {created} in the last hour (limit {settings.MAX_DRAFTS_PER_HOUR})",
                hint="Edit an existing draft with update_draft instead of creating new ones.",
            )

    async def check_publish(self, user: User) -> None:
        """Этап 3: лимит постов в месяц по тарифу user.plan."""
        return None
