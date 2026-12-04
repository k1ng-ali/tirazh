from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository:
    """Доступ к данным. Только запросы: без бизнес-логики, без commit()."""

    def __init__(self, db: AsyncSession):
        self.db = db
