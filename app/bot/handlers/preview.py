"""
Кнопки под превью поста: опубликовать сейчас, подтвердить на время, отменить, статус.

Превью после действия перерисовывает сам PostService (правка на месте),
хендлер только отвечает на нажатие.
"""

from aiogram import Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError, StalePreviewError
from app.repositories.user_repo import UserRepository
from app.services.factory import build_post_service
from app.telegram import texts
from app.telegram.gateway import TelegramGateway
from app.telegram.preview_keyboard import PreviewAction

router = Router(name="preview")


@router.callback_query(PreviewAction.filter())
async def on_preview_action(
    callback: CallbackQuery, callback_data: PreviewAction, db: AsyncSession, tg: TelegramGateway
):
    user = await UserRepository(db=db).get_by_telegram_id(callback.from_user.id)
    if user is None:
        await callback.answer(texts.PREVIEW_NEED_START, show_alert=True)
        return

    service = build_post_service(db=db, tg=tg)
    post_id = callback_data.post_id
    try:
        if callback_data.action in ("now", "at"):
            await service.approve(
                user_id=user.id,
                post_id=post_id,
                revision=callback_data.revision,
                publish_now=callback_data.action == "now",
            )
            await callback.answer(texts.PREVIEW_NOW if callback_data.action == "now" else texts.PREVIEW_AT)
        elif callback_data.action == "cancel":
            await service.cancel(user_id=user.id, post_id=post_id)
            await callback.answer(texts.PREVIEW_CANCELLED)
        else:
            hint = await service.status_hint(user_id=user.id, post_id=post_id)
            await callback.answer(hint, show_alert=True)
    except StalePreviewError:
        # Кнопки старой ревизии больше не нужны
        await db.rollback()
        if callback.message:
            await tg.edit_markup(callback.message.chat.id, callback.message.message_id, reply_markup=None)
        await callback.answer(texts.PREVIEW_STALE, show_alert=True)
    except DomainError as exc:
        await db.rollback()
        await callback.answer(texts.preview_error(exc), show_alert=True)
