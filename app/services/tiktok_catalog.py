import asyncio

from app.services.tiktok import StudioClient


async def load(username: str) -> list[dict]:
    client = StudioClient(unique_id=f"@{username}")
    try:
        data = await asyncio.wait_for(client.web.fetch_gift_list(), timeout=10)
        return normalize(data["gifts"])
    finally:
        await client.close()


def normalize(gifts):
    rows = {}
    for gift in gifts:
        if not isinstance(gift, dict):
            continue
        key = str(gift.get("id") or "")
        title = gift.get("name")
        if not key.isdecimal() or not isinstance(title, str) or not title.strip():
            continue
        image = gift.get("image")
        urls = image.get("url_list") if isinstance(image, dict) else None
        url = (
            next(
                (u for u in urls if isinstance(u, str) and u.startswith("https://")),
                None,
            )
            if isinstance(urls, list)
            else None
        )
        price = gift.get("diamond_count")
        rows[key] = {
            "platform": "tiktok",
            "reward_id": key,
            "title": title.strip(),
            "cost": price if isinstance(price, int) and price >= 0 else None,
            "image_url": url,
            "enabled": False,
            "prompt": "",
        }
    return sorted(
        rows.values(), key=lambda r: (r["cost"] is None, r["cost"], r["title"])
    )
