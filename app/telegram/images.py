"""
Скачивание картинки по image_url (SPEC 1.1, «Картинки»).

Сервис скачивает картинку сам, проверяет тип и размер и отдаёт байты в Telegram.
Битая ссылка — понятная ошибка ИИ при создании черновика, а не сбой при публикации.

Защита от SSRF: URL присылает ИИ, поэтому адреса, которые указывают внутрь
(localhost, приватные сети, link-local), не скачиваются. Ограничение: проверка до
запроса не защищает от подмены DNS между проверкой и соединением.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

import aiohttp

from app.core.errors import InvalidInputError

# Лимит Telegram на загрузку фото — 10 МБ
MAX_IMAGE_BYTES = 10 * 1024 * 1024
ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
TIMEOUT_SECONDS = 15

_HINT = "Pass a direct public link to a JPG, PNG or WebP image up to 10 MB."


def _is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not ip.is_multicast


async def ensure_public_host(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise InvalidInputError("image_url must be an http(s) URL", hint=_HINT)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, parsed.port or 443)
    except socket.gaierror as exc:
        raise InvalidInputError(f"Image host {parsed.hostname!r} not found", hint=_HINT) from exc
    if not infos or not all(_is_public_ip(info[4][0]) for info in infos):
        raise InvalidInputError("image_url points to a private network address", hint=_HINT)


class ImageFetcher:
    async def fetch(self, url: str) -> bytes:
        await ensure_public_host(url)
        timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, allow_redirects=True, max_redirects=3) as response:
                    if response.status != 200:
                        raise InvalidInputError(f"Image download failed: HTTP {response.status}", hint=_HINT)
                    # После редиректа хост мог смениться — проверяем итоговый адрес
                    if str(response.url) != url:
                        await ensure_public_host(str(response.url))
                    content_type = response.content_type.lower()
                    if content_type not in ALLOWED_CONTENT_TYPES:
                        raise InvalidInputError(
                            f"image_url is not an image (content type {content_type or 'unknown'})",
                            hint=_HINT,
                        )
                    if (response.content_length or 0) > MAX_IMAGE_BYTES:
                        raise InvalidInputError("Image is larger than 10 MB", hint=_HINT)
                    data = await response.content.read(MAX_IMAGE_BYTES + 1)
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise InvalidInputError(f"Image download failed: {exc.__class__.__name__}", hint=_HINT) from exc

        if len(data) > MAX_IMAGE_BYTES:
            raise InvalidInputError("Image is larger than 10 MB", hint=_HINT)
        return data
