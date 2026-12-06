"""
Загрузки медиа боту (SPEC 1.2, «Медиа»).

Автор присылает боту фото или видео в личку — бот сохраняет file_id и отвечает
номером. ИИ видит загрузки через list_uploads и прикрепляет их к посту по
upload_id. Через file_id размер не ограничен (в отличие от загрузки по URL).
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, PermissionDeniedError
from app.enums.media import MediaKindEnum, UploadOutcomeEnum
from app.models.media import MediaUpload
from app.repositories.media_repo import MediaUploadRepository
from app.repositories.user_repo import UserRepository
from app.schemas.media import UploadOut
from app.services.user_service import is_telegram_id_allowed

UPLOADS_LIMIT = 50
UPLOAD_NOT_FOUND_HINT = (
    "Call list_uploads to see the user's uploads, or ask the user to send the photo or video to the bot."
)


@dataclass(frozen=True)
class TelegramFileIn:
    kind: MediaKindEnum
    file_id: str
    file_unique_id: str
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    file_size: int | None = None
    mime_type: str | None = None


class MediaUploadService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = MediaUploadRepository(db=db)
        self.user_repo = UserRepository(db=db)

    async def save_from_telegram(
        self, telegram_user_id: int, file: TelegramFileIn
    ) -> tuple[UploadOutcomeEnum, MediaUpload | None]:
        if not is_telegram_id_allowed(telegram_user_id):
            return UploadOutcomeEnum.not_allowed, None
        user = await self.user_repo.get_by_telegram_id(telegram_user_id)
        if user is None:
            return UploadOutcomeEnum.not_registered, None

        existing = await self.repo.get_by_unique_id(user.id, file.file_unique_id)
        if existing is not None:
            return UploadOutcomeEnum.duplicate, existing

        upload = await self.repo.create(
            user_id=user.id,
            kind=file.kind.value,
            file_id=file.file_id,
            file_unique_id=file.file_unique_id,
            width=file.width,
            height=file.height,
            duration=file.duration,
            file_size=file.file_size,
            mime_type=file.mime_type,
        )
        await self.db.commit()
        return UploadOutcomeEnum.saved, upload

    async def get(self, user_id: int, upload_id: int) -> MediaUpload:
        upload = await self.repo.get_for_user(upload_id=upload_id, user_id=user_id)
        if upload is None:
            raise NotFoundError(f"Upload {upload_id} not found", hint=UPLOAD_NOT_FOUND_HINT)
        return upload

    async def list_for_user(self, user_id: int, limit: int = 10) -> list[UploadOut]:
        user = await self.user_repo.get(user_id)
        if user is None or not is_telegram_id_allowed(user.telegram_user_id):
            raise PermissionDeniedError(
                "Access to the service is closed for this account", hint="The service is in private beta."
            )
        uploads = await self.repo.list_for_user(user_id=user_id, limit=min(max(limit, 1), UPLOADS_LIMIT))
        return [
            UploadOut(
                upload_id=upload.id,
                type=upload.kind,
                width=upload.width,
                height=upload.height,
                duration=upload.duration,
                file_size=upload.file_size,
                created_at=upload.created_at,
            )
            for upload in uploads
        ]
