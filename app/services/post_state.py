"""
Статусная машина поста (SPEC, принцип 4).

    draft ──► awaiting_approval ──► scheduled ──► publishing ──► published
      │              │                  │              │
      └──────────────┴───► cancelled ◄──┘              └──► failed ──► (draft / снова в очередь)

- «Опубликовать сейчас» — это scheduled с publish_at = now: путь к публикации один.
- Правка поста в awaiting_approval / scheduled оставляет его там же, но сбрасывает
  подтверждение (растёт revision). Без подтверждения scheduled → awaiting_approval.
- publishing → published / failed — только планировщик (шаг 5).
- published и cancelled — конечные. Правка опубликованного поста статус не меняет.
"""

from app.core.errors import ConflictError
from app.enums.post_status import PostStatusEnum as S

TRANSITIONS: dict[S, set[S]] = {
    S.draft: {S.draft, S.awaiting_approval, S.scheduled, S.cancelled},
    S.awaiting_approval: {S.awaiting_approval, S.scheduled, S.cancelled},
    S.scheduled: {S.scheduled, S.awaiting_approval, S.publishing, S.cancelled},
    S.publishing: {S.published, S.failed},
    S.failed: {S.draft, S.awaiting_approval, S.scheduled, S.cancelled},
    S.published: set(),
    S.cancelled: set(),
}

# Статусы, в которых пост можно править, планировать и отменять
EDITABLE: frozenset[S] = frozenset({S.draft, S.awaiting_approval, S.scheduled, S.failed})

_HINTS = {
    S.published: "The post is already published. Use edit_published_post to fix its text.",
    S.cancelled: "The post was cancelled. Create a new draft with create_draft.",
    S.publishing: "The post is being published right now. Check it again with list_posts.",
}


def ensure_transition(current: str, target: S) -> None:
    current_status = S(current)
    if target not in TRANSITIONS[current_status]:
        raise ConflictError(
            f"Post is {current_status.value}, it can't become {target.value}",
            hint=_HINTS.get(current_status),
        )


def ensure_editable(current: str) -> None:
    current_status = S(current)
    if current_status not in EDITABLE:
        raise ConflictError(
            f"Post is {current_status.value} and can't be changed", hint=_HINTS.get(current_status)
        )
