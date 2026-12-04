from enum import Enum


class PostEventTypeEnum(str, Enum):
    """Типы записей журнала post_events."""

    created = "created"
    updated = "updated"
    approval_requested = "approval_requested"
    approved = "approved"
    scheduled = "scheduled"
    publishing = "publishing"
    published = "published"
    failed = "failed"
    cancelled = "cancelled"
    edited = "edited"
