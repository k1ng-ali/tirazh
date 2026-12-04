from enum import Enum


class PlanEnum(str, Enum):
    """Тариф пользователя. В MVP у всех free, лимиты не применяются."""

    free = "free"
    pro = "pro"
