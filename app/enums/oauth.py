from enum import Enum


class OAuthTokenKindEnum(str, Enum):
    access = "access"
    refresh = "refresh"
