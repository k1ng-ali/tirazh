from sqlalchemy import select

from app.models.post_event import PostEvent
from app.repositories.base_repo import BaseRepository


class PostEventRepository(BaseRepository):

    async def add(self, post_id: int, user_id: int | None, type: str, payload: dict | None = None) -> None:
        self.db.add(PostEvent(post_id=post_id, user_id=user_id, type=type, payload=payload))
        await self.db.flush()

    async def list_for_post(self, post_id: int) -> list[PostEvent]:
        result = await self.db.execute(
            select(PostEvent).where(PostEvent.post_id == post_id).order_by(PostEvent.id)
        )
        return list(result.scalars().all())
