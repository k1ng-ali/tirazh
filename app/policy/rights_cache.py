"""
Кэш прав из getChatMember: (chat_id, user_id) → MemberRights на RIGHTS_CACHE_TTL_SECONDS.

Один на процесс. Сбрасывается по каналу, когда приходит my_chat_member, —
изменения прав бота видны сразу, прав автора — в пределах TTL.
"""

import time

from app.core.config import settings
from app.telegram.gateway import MemberRights


class RightsCache:
    def __init__(self, ttl_seconds: float):
        self.ttl = ttl_seconds
        self._items: dict[tuple[int, int], tuple[float, MemberRights]] = {}

    def get(self, chat_id: int, user_id: int) -> MemberRights | None:
        item = self._items.get((chat_id, user_id))
        if item is None:
            return None
        expires_at, rights = item
        if time.monotonic() >= expires_at:
            del self._items[(chat_id, user_id)]
            return None
        return rights

    def set(self, chat_id: int, user_id: int, rights: MemberRights) -> None:
        self._items[(chat_id, user_id)] = (time.monotonic() + self.ttl, rights)

    def invalidate(self, chat_id: int) -> None:
        for key in [key for key in self._items if key[0] == chat_id]:
            del self._items[key]

    def clear(self) -> None:
        self._items.clear()


rights_cache = RightsCache(ttl_seconds=settings.RIGHTS_CACHE_TTL_SECONDS)
