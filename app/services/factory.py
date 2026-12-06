"""
Сборка сервисов со всеми зависимостями — для бота, MCP (шаг 6) и воркера (шаг 5).
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.post_service import PostService
from app.services.preview_service import PreviewService
from app.services.publisher_service import PublisherService
from app.telegram.gateway import TelegramGateway


def build_post_service(db: AsyncSession, tg: TelegramGateway) -> PostService:
    """PostService с превью в личке автора."""
    return PostService(db=db, tg=tg, preview=PreviewService(db=db, tg=tg))


def build_publisher_service(db: AsyncSession, tg: TelegramGateway) -> PublisherService:
    """Издатель для воркера: публикация в канал и обновление превью."""
    return PublisherService(db=db, tg=tg, preview=PreviewService(db=db, tg=tg))
