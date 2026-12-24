import re
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, field_validator

from app.core.security.clerk import ClerkUser, verify_clerk_session
from app.services import tiktok
from app.services.storage import supabase_store as store

router = APIRouter(prefix="/tiktok", tags=["TikTok"])


class Channel(BaseModel, extra="forbid"):
    username: str

    @field_validator("username")
    @classmethod
    def normalize(cls, value: str) -> str:
        name = value.strip().removeprefix("@")
        if not re.fullmatch(r"[a-zA-Z0-9_.]{1,24}", name) or name.endswith("."):
            raise ValueError("Usuario de TikTok inválido")
        return name


@router.put("")
async def link(channel: Channel, user: ClerkUser = Depends(verify_clerk_session)):
    await tiktok.configure(user.user_id, channel.username)
    return {"username": channel.username, "status": "linked"}


@router.get("")
async def read(user: ClerkUser = Depends(verify_clerk_session)):
    return {"username": await store.get_tiktok(user.user_id)}


@router.delete("", status_code=204)
async def unlink(user: ClerkUser = Depends(verify_clerk_session)):
    await tiktok.configure(user.user_id, None)


@router.post("/retry")
async def retry(user: Annotated[ClerkUser, Depends(verify_clerk_session)]):
    return {"accepted": tiktok.retry(user.user_id)}


@router.get("/supervision")
async def supervision(user: Annotated[ClerkUser, Depends(verify_clerk_session)]):
    """Lectura en memoria sin consultar las cuentas de otras plataformas."""
    return tiktok.supervision(user.user_id)


@router.get("/avatar")
async def avatar(user: ClerkUser = Depends(verify_clerk_session)):
    from app.services.tiktok_avatar import public_avatar

    username = await store.get_tiktok(user.user_id)
    return {
        "username": username,
        "avatar_url": await public_avatar(username) if username else None,
    }
