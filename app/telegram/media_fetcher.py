"""
Скачивание медиа поста по URL (SPEC 1.1 «Картинки», 1.2 «Медиа»).

Сервис скачивает файл сам, проверяет тип и размер и отдаёт байты в Telegram.
Битая ссылка — понятная ошибка ИИ при создании черновика, а не сбой при публикации.

| Вид   | Типы               | Размер  | Почему такой лимит                     |
|-------|--------------------|---------|----------------------------------------|
| photo | JPG, PNG, WebP     | 10 МБ   | лимит Telegram на загрузку фото        |
| video | MP4                | 50 МБ   | лимит Telegram на загрузку файла ботом |

Защита от SSRF: URL присылает ИИ, поэтому адреса, которые указывают внутрь
(localhost, приватные сети, link-local), не скачиваются. Ограничение: проверка до
запроса не защищает от подмены DNS между проверкой и соединением.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import aiohttp

from app.core.errors import InvalidInputError
from app.enums.media import MediaKindEnum

MB = 1024 * 1024


@dataclass(frozen=True)
class _Rules:
    max_bytes: int
    content_types: frozenset[str]
    timeout_seconds: int
    hint: str


RULES = {
    MediaKindEnum.photo: _Rules(
        max_bytes=10 * MB,
        content_types=frozenset({"image/jpeg", "image/png", "image/webp"}),
        timeout_seconds=15,
        hint="Pass a direct public link to a JPG, PNG or WebP image up to 10 MB.",
    ),
    MediaKindEnum.video: _Rules(
        max_bytes=50 * MB,
        content_types=frozenset({"video/mp4"}),
        timeout_seconds=120,
        hint="Pass a direct public link to an MP4 video up to 50 MB. A bigger video: ask the user "
        "to send it to the bot in Telegram and use its upload_id (see list_uploads).",
    ),
}


def _is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not ip.is_multicast


def _looks_like_mp4(data: bytes) -> bool:
    """Контейнер ISO BMFF: после размера первого бокса идёт 'ftyp'."""
    return data[4:8] == b"ftyp"


async def ensure_public_host(url: str, hint: str = RULES[MediaKindEnum.photo].hint) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise InvalidInputError("Media url must be an http(s) URL", hint=hint)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, parsed.port or 443)
    except socket.gaierror as exc:
        raise InvalidInputError(f"Media host {parsed.hostname!r} not found", hint=hint) from exc
    if not infos or not all(_is_public_ip(info[4][0]) for info in infos):
        raise InvalidInputError("Media url points to a private network address", hint=hint)


class MediaFetcher:
    async def fetch(self, kind: MediaKindEnum | str, url: str) -> bytes:
        kind = MediaKindEnum(kind)
        rules = RULES[kind]
        name = "Image" if kind == MediaKindEnum.photo else "Video"
        limit_mb = rules.max_bytes // MB

        await ensure_public_host(url, rules.hint)
        timeout = aiohttp.ClientTimeout(total=rules.timeout_seconds)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, allow_redirects=True, max_redirects=3) as response:
                    if response.status != 200:
                        raise InvalidInputError(
                            f"{name} download failed: HTTP {response.status}", hint=rules.hint
                        )
                    # После редиректа хост мог смениться — проверяем итоговый адрес
                    if str(response.url) != url:
                        await ensure_public_host(str(response.url), rules.hint)
                    content_type = response.content_type.lower()
                    # Часть хостингов отдаёт MP4 как octet-stream — тогда смотрим на сам файл
                    sniff = kind == MediaKindEnum.video and content_type == "application/octet-stream"
                    if content_type not in rules.content_types and not sniff:
                        raise InvalidInputError(
                            f"Url is not a {kind.value} of a supported type "
                            f"(content type {content_type or 'unknown'})",
                            hint=rules.hint,
                        )
                    if (response.content_length or 0) > rules.max_bytes:
                        raise InvalidInputError(f"{name} is larger than {limit_mb} MB", hint=rules.hint)
                    # read(n) отдаёт то, что уже пришло, — читаем до конца или до лимита
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        data += chunk
                        if len(data) > rules.max_bytes:
                            break
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise InvalidInputError(
                f"{name} download failed: {exc.__class__.__name__}", hint=rules.hint
            ) from exc

        if len(data) > rules.max_bytes:
            raise InvalidInputError(f"{name} is larger than {limit_mb} MB", hint=rules.hint)
        if sniff and not _looks_like_mp4(data):
            raise InvalidInputError("Url is not an MP4 video", hint=rules.hint)
        return bytes(data)
