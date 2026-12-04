"""
Доменные исключения.

Сервисы бросают их, а не HTTPException: те же сервисы вызывают MCP, бот и
HTTP-роуты, и каждый транспорт сам переводит ошибку в свой формат.

- message: что не так (коротко, по-английски — читает ИИ)
- hint: что сделать, чтобы исправить (необязательно)
"""


class DomainError(Exception):
    code = "error"

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict:
        data = {"error": self.code, "message": self.message}
        if self.hint:
            data["hint"] = self.hint
        return data


class NotFoundError(DomainError):
    """Ресурса нет — или он чужой (чужое не отличаем от несуществующего)."""

    code = "not_found"


class PermissionDeniedError(DomainError):
    """Ресурс свой, но прав на действие нет (например, бот или автор потерял админку)."""

    code = "permission_denied"


class ConflictError(DomainError):
    """Действие не подходит к текущему статусу поста."""

    code = "conflict"


class StalePreviewError(ConflictError):
    """Нажата кнопка превью старой ревизии: пост с тех пор правили."""

    code = "stale_preview"


class InvalidInputError(DomainError):
    """Вход не прошёл проверку: длина, разметка, время в прошлом."""

    code = "invalid_input"


class QuotaExceededError(DomainError):
    """Превышен лимит тарифа или rate limit."""

    code = "quota_exceeded"
