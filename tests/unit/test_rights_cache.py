from unittest.mock import patch

from app.policy.rights_cache import RightsCache
from app.telegram.gateway import MemberRights

ADMIN = MemberRights(status="administrator", is_admin=True, can_post=True, can_edit=True)


def test_get_returns_cached_until_ttl():
    cache = RightsCache(ttl_seconds=300)
    with patch("app.policy.rights_cache.time.monotonic", return_value=1000.0):
        cache.set(-100, 1, ADMIN)
    with patch("app.policy.rights_cache.time.monotonic", return_value=1299.0):
        assert cache.get(-100, 1) == ADMIN
    with patch("app.policy.rights_cache.time.monotonic", return_value=1300.0):
        assert cache.get(-100, 1) is None


def test_invalidate_drops_only_that_chat():
    cache = RightsCache(ttl_seconds=300)
    cache.set(-100, 1, ADMIN)
    cache.set(-100, 2, ADMIN)
    cache.set(-200, 1, ADMIN)

    cache.invalidate(-100)

    assert cache.get(-100, 1) is None
    assert cache.get(-100, 2) is None
    assert cache.get(-200, 1) == ADMIN
