import asyncio

from app.services.storage.supabase_store import _supabase_client


async def read(owner: str):
    if not owner:
        raise ValueError("Missing account")

    def fetch():
        return (
            _supabase_client()
            .table("account_memory")
            .select("revision,entries")
            .eq("user_id", owner)
            .execute()
            .data
        )

    rows = await asyncio.to_thread(fetch)
    return (rows[0]["revision"], rows[0]["entries"]) if rows else (0, [])


async def write(owner: str, revision: int, entries: list) -> bool:
    if not owner:
        raise ValueError("Missing account")

    def save():
        table = _supabase_client().table("account_memory")
        data = {"revision": revision + 1, "entries": entries}
        if revision == 0:
            query = table.upsert(
                {**data, "user_id": owner},
                on_conflict="user_id",
                ignore_duplicates=True,
            )
        else:
            query = table.update(data).eq("user_id", owner).eq("revision", revision)
        return bool(query.execute().data)

    return await asyncio.to_thread(save)
