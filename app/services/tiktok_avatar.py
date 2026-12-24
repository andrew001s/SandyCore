"""Foto opcional del perfil público; no requiere un directo activo."""

import asyncio
import json
import re
from urllib.parse import urlsplit

import httpx


def extract_avatar(page: str, username: str) -> str | None:
    match = re.search(
        r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
        page,
        re.DOTALL,
    )
    if not match:
        return None
    try:
        scope = json.loads(match[1])["__DEFAULT_SCOPE__"]
        user = scope["webapp.user-detail"]["userInfo"]["user"]
        if user["uniqueId"].lower() != username.lower():
            return None
        url = user.get("avatarThumb") or user.get("avatarMedium")
        if not isinstance(url, str):
            return None
        parsed = urlsplit(url)
        if parsed.scheme == "https" and (parsed.hostname or "").endswith(
            (".tiktokcdn.com", ".tiktokcdn-us.com", ".tiktokcdn-eu.com")
        ):
            return url
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


async def public_avatar(username: str) -> str | None:
    if not re.fullmatch(r"[a-zA-Z0-9_.]{1,24}", username):
        return None
    try:
        async with asyncio.timeout(5), httpx.AsyncClient() as client:
            async with client.stream(
                "GET", f"https://www.tiktok.com/@{username}",
                headers={"User-Agent": "Mozilla/5.0"},
            ) as response:
                if response.status_code != 200:
                    return None
                page = bytearray()
                async for chunk in response.aiter_bytes():
                    page.extend(chunk)
                    if len(page) > 2_000_000:
                        return None
                return extract_avatar(page.decode(errors="replace"), username)
    except (httpx.HTTPError, TimeoutError):
        return None
