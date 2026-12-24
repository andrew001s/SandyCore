from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.adapters.kick_services import KickService
from app.adapters.twitch_services import TwitchService
from app.core.security.clerk import ClerkUser, verify_clerk_session
from app.services import gemini, tiktok_catalog
from app.services.tiktok_social import like_message, viewer_message
from app.services.tiktok_gifts import Gift
from app.services.storage import supabase_store as store
from app.services.storage.supabase_store import (
    get_custom_rewards,
    save_custom_rewards,
    get_twitch_tokens,
    get_kick_tokens,
)

router = APIRouter(prefix="/rewards", tags=["Rewards"])


@router.get("")
async def get_rewards(current_user: ClerkUser = Depends(verify_clerk_session)):
    user_id = current_user.user_id
    
    # 1. Obtener configuraciones de la BD
    try:
        saved_rewards = await get_custom_rewards(user_id)
        saved_map = {(r["platform"], r["reward_id"]): r for r in saved_rewards}
    except Exception as exc:
        print(f"[REWARDS ROUTER] Error al cargar configuraciones de Supabase para {user_id}: {repr(exc)}")
        saved_map = {}
    
    twitch_rewards = []
    kick_rewards = []
    
    # 2. Obtener recompensas de Twitch si está conectado
    try:
        twitch_tokens = await get_twitch_tokens(user_id, bot=False)
        if twitch_tokens:
            twitch_service = TwitchService()
            twitch_client, _, broadcaster_id = await twitch_service.return_instance(bot=False, user_id=user_id)
            twitch_resp = await twitch_client.get_custom_reward(broadcaster_id)
            for r in twitch_resp:
                r_dict = r.to_dict() if hasattr(r, 'to_dict') else r
                r_id = r_dict.get("id")
                r_title = r_dict.get("title")
                r_cost = r_dict.get("cost", 0)
                r_color = r_dict.get("background_color")
                
                # Imagen
                image_url = None
                img_obj = r_dict.get("image") or r_dict.get("default_image")
                if isinstance(img_obj, dict):
                    image_url = img_obj.get("url_1x") or img_obj.get("url_2x") or img_obj.get("url_4x")
                
                # Mezclar con guardados
                saved = saved_map.get(("twitch", r_id))
                enabled = saved.get("enabled", False) if saved else False
                prompt = saved.get("prompt", "") if saved else ""
                
                twitch_rewards.append({
                    "reward_id": r_id,
                    "platform": "twitch",
                    "title": r_title,
                    "cost": r_cost,
                    "enabled": enabled,
                    "prompt": prompt,
                    "background_color": r_color,
                    "image_url": image_url
                })
    except Exception as exc:
        print(f"[REWARDS ROUTER] Error al cargar recompensas de Twitch para {user_id}: {repr(exc)}")
        
    # 3. Obtener recompensas de Kick si está conectado
    try:
        kick_tokens = await get_kick_tokens(user_id, bot=False)
        if kick_tokens:
            kick_service = KickService()
            _, kick_client, broadcaster_id = await kick_service.return_instance(bot=False, user_id=user_id)
            if broadcaster_id:
                try:
                    kick_resp = await kick_client.request_json(
                        "GET", f"/public/v1/channels/{broadcaster_id}/channel_points/rewards", authenticated=True
                    )
                    data = kick_resp.get("data") if isinstance(kick_resp, dict) else None
                    if isinstance(data, list):
                        for r_dict in data:
                            r_id = r_dict.get("id") or r_dict.get("subscription_id")
                            r_title = r_dict.get("title") or r_dict.get("name")
                            r_cost = r_dict.get("cost") or r_dict.get("points") or 0
                            
                            # Mezclar con guardados
                            saved = saved_map.get(("kick", str(r_id)))
                            enabled = saved.get("enabled", False) if saved else False
                            prompt = saved.get("prompt", "") if saved else ""
                            
                            kick_rewards.append({
                                "reward_id": str(r_id),
                                "platform": "kick",
                                "title": r_title,
                                "cost": int(r_cost),
                                "enabled": enabled,
                                "prompt": prompt,
                                "background_color": None,
                                "image_url": None
                            })
                except Exception as exc:
                    print(f"[REWARDS ROUTER] Kick API retornó error de recompensas para {user_id}: {repr(exc)}")
    except Exception as exc:
        print(f"[REWARDS ROUTER] Error al iniciar Kick para cargar recompensas para {user_id}: {repr(exc)}")
        
    return JSONResponse(status_code=200, content={
        "twitch": twitch_rewards,
        "kick": kick_rewards
    })


@router.post("")
async def save_rewards(payload: dict, current_user: ClerkUser = Depends(verify_clerk_session)):
    user_id = current_user.user_id
    rewards = payload.get("rewards", [])
    if not isinstance(rewards, list):
        raise HTTPException(status_code=400, detail="Formato de rewards inválido")
    
    validated_rewards = []
    for r in rewards:
        if not isinstance(r, dict):
            continue
        platform = r.get("platform")
        reward_id = r.get("reward_id")
        title = r.get("title")
        if not platform or not reward_id or not title:
            continue
        validated_rewards.append({
            "platform": str(platform),
            "reward_id": str(reward_id),
            "title": str(title),
            "enabled": bool(r.get("enabled", False)),
            "prompt": str(r.get("prompt", ""))
        })
        
    try:
        await save_custom_rewards(user_id, validated_rewards)
        return JSONResponse(status_code=200, content={"message": "Configuración guardada exitosamente"})
    except Exception as e:
        print(f"[REWARDS ROUTER] Error al guardar recompensas para {user_id}: {repr(e)}")
        raise HTTPException(status_code=500, detail=f"Error interno al guardar: {str(e)}")


@router.get("/tiktok")
async def get_tiktok_catalog(current_user: ClerkUser = Depends(verify_clerk_session)):
    uid = current_user.user_id
    username = await store.get_tiktok(uid)
    if not username:
        return {"status": "unlinked", "gifts": []}
    saved = await get_custom_rewards(uid, "tiktok")
    try:
        gifts = await tiktok_catalog.load(username)
    except Exception:  # noqa: BLE001 - fallos del proveedor no invalidan las reglas guardadas
        gifts = []
    if not gifts:
        return {
            "status": "unavailable",
            "gifts": [
                dict(
                    platform="tiktok",
                    reward_id=r["reward_id"],
                    title=r["title"],
                    cost=None,
                    image_url=None,
                    enabled=r["enabled"],
                    prompt=r["prompt"],
                )
                for r in saved
            ],
        }
    by_id = {r["reward_id"]: r for r in saved}
    for gift in gifts:
        if rule := by_id.get(gift["reward_id"]):
            gift.update(enabled=rule["enabled"], prompt=rule["prompt"])
    return {"status": "ready", "gifts": gifts}


class GiftPreview(BaseModel, extra="forbid", str_strip_whitespace=True):
    enabled: bool = False
    prompt: str = Field(default="", max_length=4000)
    viewer: str = Field(min_length=1, max_length=64)
    gift: str = Field(min_length=1, max_length=150)
    count: int = Field(ge=1, le=100, strict=True)
    cost: int = Field(ge=0, le=100000000, strict=True)


@router.post("/tiktok/preview")
async def preview(
    data: GiftPreview, current_user: ClerkUser = Depends(verify_clerk_session)
):
    gift = Gift(data.viewer, data.gift, data.count, data.count * data.cost)
    message, prompt = gift.instructions(data.prompt if data.enabled else "")
    try:
        text = await gemini.preview_reward(message, current_user.user_id, prompt)
    except Exception:  # noqa: BLE001 - no exponer datos del proveedor ni avisar al directo
        raise HTTPException(502, "No se pudo generar la reacción de prueba.") from None
    if not text:
        raise HTTPException(502, "La IA no devolvió una respuesta.")
    return {"text": text, "diamonds": gift.diamonds, "intensity": gift.intensity}


class SocialPreviewBase(BaseModel, extra="forbid"):
    prompt: str = Field(default="", max_length=2000)


class LikePreview(SocialPreviewBase):
    kind: Literal["like"]
    milestone: int = Field(ge=100, le=100000, strict=True)
    multiplier: Literal[1, 2, 5, 10]

    @field_validator("multiplier", mode="before")
    @classmethod
    def require_integer(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("El multiplicador debe ser un número entero.")
        return value


class ViewerPreview(SocialPreviewBase, str_strip_whitespace=True):
    kind: Literal["follow", "share"]
    viewer: str = Field(min_length=1, max_length=64)


@router.post("/tiktok/social/preview")
async def preview_social(
    data: ViewerPreview | LikePreview,
    current_user: ClerkUser = Depends(verify_clerk_session),
):
    if isinstance(data, LikePreview):
        reached = data.milestone * data.multiplier
        message = like_message(reached, data.milestone, data.prompt)
    else:
        message = viewer_message(data.kind, data.viewer, data.prompt)
    try:
        text = await gemini.preview_social_event(message, current_user.user_id)
    except Exception:  # noqa: BLE001 - no exponer detalles del proveedor
        raise HTTPException(502, "No se pudo generar la reacción de prueba.") from None
    if not text:
        raise HTTPException(502, "La IA no devolvió una respuesta.")
    if isinstance(data, LikePreview):
        return {"text": text, "next_goal": reached + data.milestone}
    return {"text": text}
