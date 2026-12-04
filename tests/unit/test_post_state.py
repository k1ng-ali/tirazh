import pytest

from app.core.errors import ConflictError
from app.enums.post_status import PostStatusEnum as S
from app.services.post_state import EDITABLE, TRANSITIONS, ensure_editable, ensure_transition


def test_every_status_has_transitions_entry():
    assert set(TRANSITIONS) == set(S)


def test_happy_path_is_allowed():
    path = [S.draft, S.awaiting_approval, S.scheduled, S.publishing, S.published]
    for current, target in zip(path, path[1:], strict=False):
        ensure_transition(current.value, target)


@pytest.mark.parametrize("terminal", [S.published, S.cancelled])
def test_terminal_statuses_have_no_exits(terminal):
    for target in S:
        with pytest.raises(ConflictError):
            ensure_transition(terminal.value, target)


def test_cannot_publish_without_queue():
    # Публикация только из очереди: draft → publishing запрещён
    with pytest.raises(ConflictError):
        ensure_transition(S.draft.value, S.publishing)


def test_only_scheduler_finishes_publishing():
    assert TRANSITIONS[S.publishing] == {S.published, S.failed}


def test_editable_statuses():
    assert EDITABLE == {S.draft, S.awaiting_approval, S.scheduled, S.failed}
    with pytest.raises(ConflictError) as exc:
        ensure_editable(S.published.value)
    assert "edit_published_post" in exc.value.hint
