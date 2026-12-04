from enum import Enum


class PostStatusEnum(str, Enum):
    """
    Статусы поста (SPEC, принцип 4):

    draft → awaiting_approval → scheduled → publishing → published
    плюс failed и cancelled. Переходы — только через сервис постов (шаг 3).
    """

    draft = "draft"
    awaiting_approval = "awaiting_approval"
    scheduled = "scheduled"
    publishing = "publishing"
    published = "published"
    failed = "failed"
    cancelled = "cancelled"
