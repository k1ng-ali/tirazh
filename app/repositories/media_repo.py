from sqlalchemy import select

from app.models.media import MediaUpload
from app.repositories.base_repo import BaseRepository


class MediaUploadRepository(BaseRepository):
    async def create(self, **values) -> MediaUpload:
        upload = MediaUpload(**values)
        self.db.add(upload)
        await self.db.flush()
        await self.db.refresh(upload)
        return upload

    async def get_for_user(self, upload_id: int, user_id: int) -> MediaUpload | None:
        """Чужая загрузка неотличима от несуществующей."""
        result = await self.db.execute(
            select(MediaUpload).where(MediaUpload.id == upload_id, MediaUpload.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_by_unique_id(self, user_id: int, file_unique_id: str) -> MediaUpload | None:
        result = await self.db.execute(
            select(MediaUpload)
            .where(MediaUpload.user_id == user_id, MediaUpload.file_unique_id == file_unique_id)
            .order_by(MediaUpload.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_for_user(self, user_id: int, limit: int) -> list[MediaUpload]:
        result = await self.db.execute(
            select(MediaUpload)
            .where(MediaUpload.user_id == user_id)
            .order_by(MediaUpload.id.desc())
            .limit(limit)
        )
        return list(result.scalars().all())
