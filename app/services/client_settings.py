import copy
import os
import time
from functools import lru_cache
from typing import Any

from app.models.client_settings_model import SocialSettings
from app.core.runtime import get_active_user_id
from app.adapters.gemini_adapter import DEFAULT_GEMINI_MODEL, resolve_gemini_model
from app.core.personality import load_personality_template
from app.core.security.secret_crypto import decrypt_secret_map, encrypt_secret_map
from app.services.storage.supabase_store import get_user_settings, upsert_user_settings


SETTINGS_KEYS = {
    "twitch_channel",
    "kick_channel",
    "youtube_channel_id",
    "youtube_channel_title",
    "youtube_broadcast_id",
    "youtube_live_chat_id",
    "youtube_bot_account",
    "gemini_api_key",
    "gemini_model",
    "twitch_bot_account",
    "kick_bot_account",
    "ai_provider",
    "openrouter_api_key",
    "openrouter_model",
    "stt_provider",
    "tts_provider",
    "azure_speech_key",
    "azure_region",
    "language",
    "fish_audio_key",
    "voice_id",
    "persona_profile",
    "character_profiles",
    "vrm_idle_presets",
    "vrm_scenes",
    "prompt_overrides",
    "tiktok_social",
    "feature_flags",
    "custom_banned_words",
    "custom_banned_symbols",
    "custom_banned_links",
    "service_mode",
    "chunk_size",
    "chat_trigger_mode",
    "smart_chat",
    "chat_command",
    "onboarding_completed",
    "conversation_memory_enabled",
    "long_memory",
    "vrm_trigger_rules",
    "expression_hotkeys",
    "expression_intensities",
    "automatic_reaction_mappings",
    "automatic_reaction_scope",
}

SENSITIVE_SETTING_KEYS = {
    "gemini_api_key",
    "openrouter_api_key",
    "azure_speech_key",
    "fish_audio_key",
}

# Mensajes de chat que se acumulan antes de pedirle una respuesta a la IA.
DEFAULT_CHUNK_SIZE = 3
CHUNK_SIZE_MIN = 1
CHUNK_SIZE_MAX = 10

# Cómo se activa la respuesta del bot en el chat:
# - "batch": se agrupan `chunk_size` mensajes cualquiera y se responde al lote.
# - "command": solo responde a los mensajes que empiezan por `chat_command`
#   (p. ej. "!bot hola" -> procesa "hola"), uno a uno y sin agrupar.
CHAT_TRIGGER_BATCH = "batch"
CHAT_TRIGGER_COMMAND = "command"
CHAT_TRIGGER_MODES = {CHAT_TRIGGER_BATCH, CHAT_TRIGGER_COMMAND, "smart"}
DEFAULT_CHAT_COMMAND = "!bot"
CHAT_COMMAND_MAX_LENGTH = 32

# El onboarding antiguo guardaba 'fish' como proveedor de TTS. El valor bueno
# es 'fish_audio'; se normaliza al leer y al escribir para que un perfil viejo
# no arrastre el alias aunque nunca se ejecute la migración retroactiva.
TTS_PROVIDER_ALIASES = {"fish": "fish_audio"}

DEFAULT_FEATURE_FLAGS = {
    "chat_replies": True,
    "voice_replies": True,
    "events": True,
    "rewards": True,
    "moderation": True,
    "assist": True,
}

# Caché de la configuración efectiva por usuario. Sin ella, cada mensaje de
# chat consultaba Supabase 2 veces (y ~5 cuando llegaba a la IA): un hilo del
# pool, una petición HTTP, el descifrado Fernet y la plantilla de personalidad
# leída del disco, una y otra vez. Todas las escrituras pasan por
# `save_effective_settings`, que invalida la entrada; el TTL solo acota lo
# desfasado que puede quedar si alguien toca la tabla por fuera.
SETTINGS_CACHE_TTL_SECONDS = float(os.getenv("SETTINGS_CACHE_TTL_SECONDS", "30"))
_SETTINGS_CACHE_MAX_ENTRIES = 256
_settings_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _cache_get(owner_id: str) -> dict[str, Any] | None:
    entry = _settings_cache.get(owner_id)
    if entry is None:
        return None
    stored_at, value = entry
    if time.monotonic() - stored_at > SETTINGS_CACHE_TTL_SECONDS:
        _settings_cache.pop(owner_id, None)
        return None
    # Copia: varios llamadores modifican el dict que reciben.
    return copy.deepcopy(value)


def _cache_put(owner_id: str, value: dict[str, Any]) -> None:
    if SETTINGS_CACHE_TTL_SECONDS <= 0:
        return
    if len(_settings_cache) >= _SETTINGS_CACHE_MAX_ENTRIES:
        now = time.monotonic()
        for key, (stored_at, _) in list(_settings_cache.items()):
            if now - stored_at > SETTINGS_CACHE_TTL_SECONDS:
                _settings_cache.pop(key, None)
        if len(_settings_cache) >= _SETTINGS_CACHE_MAX_ENTRIES:
            # Sigue lleno de entradas vigentes: fuera la más antigua.
            oldest = min(_settings_cache, key=lambda k: _settings_cache[k][0])
            _settings_cache.pop(oldest, None)
    _settings_cache[owner_id] = (time.monotonic(), copy.deepcopy(value))


def invalidate_settings_cache(user_id: str | None = None) -> None:
    """Olvida la configuración cacheada de un usuario (o de todos)."""
    if user_id is None:
        _settings_cache.clear()
    else:
        _settings_cache.pop(str(user_id), None)


def settings_cache_size() -> int:
    return len(_settings_cache)


@lru_cache(maxsize=1)
def _personality_template() -> dict[str, Any]:
    # El fichero viene con el despliegue y no cambia en caliente.
    return load_personality_template()


def _merge_dicts(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    payload = dict(base)
    if not override:
        return payload

    for key, value in override.items():
        if isinstance(payload.get(key), dict) and isinstance(value, dict):
            payload[key] = _merge_dicts(payload[key], value)
        elif value is not None:
            payload[key] = value
    return payload


def _defaults() -> dict[str, Any]:
    return {
        "gemini_api_key": os.getenv("GEMINI_API_KEY"),
        "twitch_bot_account": os.getenv("TWITCH_BOT_ACCOUNT"),
        "kick_bot_account": os.getenv("KICK_BOT_ACCOUNT"),
        "youtube_bot_account": os.getenv("YOUTUBE_BOT_ACCOUNT"),
        "ai_provider": os.getenv("AI_PROVIDER", "gemini"),
        "gemini_model": os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
        "openrouter_model": os.getenv(
            "OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free"
        ),
        "stt_provider": os.getenv("STT_PROVIDER", "azure"),
        "tts_provider": os.getenv("TTS_PROVIDER", "fish_audio"),
        "azure_speech_key": os.getenv("AZURE_SPEECH_KEY"),
        "azure_region": os.getenv("AZURE_REGION"),
        "language": os.getenv("LANGUAGE", "es-ES"),
        "fish_audio_key": os.getenv("FISH_AUDIO_KEY"),
        "voice_id": os.getenv("VOICE_ID"),
        "persona_profile": copy.deepcopy(_personality_template()),
        "character_profiles": [],
        "vrm_idle_presets": [],
        "vrm_scenes": [],
        "youtube_channel_id": None,
        "youtube_channel_title": None,
        "youtube_broadcast_id": None,
        "youtube_live_chat_id": None,
        "prompt_overrides": {},
        "tiktok_social": SocialSettings().model_dump(),
        "feature_flags": DEFAULT_FEATURE_FLAGS.copy(),
        "custom_banned_words": [],
        "custom_banned_symbols": [],
        "custom_banned_links": [],
        # Solo existe el modo manual: el híbrido arrancaba y paraba servicios
        # por su cuenta y quemaba tokens sin que el cliente lo decidiera.
        "service_mode": "manual",
        "chunk_size": int(os.getenv("CHUNK_SIZE", str(DEFAULT_CHUNK_SIZE))),
        "chat_trigger_mode": CHAT_TRIGGER_BATCH,
        "chat_command": DEFAULT_CHAT_COMMAND,
        # Vive en la cuenta, no en el navegador: si no, el onboarding reaparece
        # en cada dispositivo, en incógnito y al limpiar el almacenamiento.
        "onboarding_completed": False,
        "conversation_memory_enabled": True,
        "long_memory": {"enabled": False, "creator": True, "viewer": True, "event": True, "pending": True},
    }


def normalize_tts_provider(value: Any) -> Any:
    if isinstance(value, str):
        return TTS_PROVIDER_ALIASES.get(value.strip().lower(), value)
    return value


def _normalize_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    payload = _defaults()
    if settings:
        for key in SETTINGS_KEYS:
            if key in settings and settings[key] is not None:
                if isinstance(payload.get(key), dict) and isinstance(settings[key], dict):
                    payload[key] = _merge_dicts(payload[key], settings[key])
                else:
                    payload[key] = settings[key]
    payload["tts_provider"] = normalize_tts_provider(payload.get("tts_provider"))
    # Un modelo retirado guardado en la cuenta deja al bot mudo entero: no falla
    # una llamada, fallan el chat, la moderación, los eventos y las recompensas.
    # Se corrige aquí para que lo vea todo el que lea la configuración.
    payload["gemini_model"] = resolve_gemini_model(payload.get("gemini_model"))
    # Se ignora lo que hubiera guardado: ya no hay otro modo.
    payload["service_mode"] = "manual"
    payload["onboarding_completed"] = bool(payload.get("onboarding_completed"))
    _normalize_chat_trigger(payload)
    return decrypt_secret_map(payload, SENSITIVE_SETTING_KEYS)


def normalize_chat_command(value: Any) -> str:
    """Comando de activación limpio: una sola palabra, sin espacios, acotada.

    Un valor vacío o inválido vuelve al comando por defecto en vez de dejar al
    bot en modo comando sin forma de invocarlo.
    """
    if not isinstance(value, str):
        return DEFAULT_CHAT_COMMAND
    parts = value.strip().split()
    if not parts:
        return DEFAULT_CHAT_COMMAND
    return parts[0][:CHAT_COMMAND_MAX_LENGTH]


def _normalize_chat_trigger(payload: dict[str, Any]) -> None:
    mode = str(payload.get("chat_trigger_mode") or "").strip().lower()
    payload["chat_trigger_mode"] = (
        mode if mode in CHAT_TRIGGER_MODES else CHAT_TRIGGER_BATCH
    )
    payload["chat_command"] = normalize_chat_command(payload.get("chat_command"))


def resolve_chat_command(settings: dict[str, Any] | None) -> str | None:
    """Comando activo si el modo de activación es por comando; si no, None."""
    settings = settings or {}
    mode = str(settings.get("chat_trigger_mode") or "").strip().lower()
    if mode != CHAT_TRIGGER_COMMAND:
        return None
    return normalize_chat_command(settings.get("chat_command"))


def extract_command_message(text: str | None, command: str) -> str | None:
    """Texto tras el comando, o None si el mensaje no lo invoca.

    "!bot hola" -> "hola". Sin distinguir mayúsculas y exigiendo que el comando
    vaya seguido de un espacio o del final, para que "!botón" no cuente como
    "!bot". Un comando sin texto ("!bot") también devuelve None: no hay nada
    que preguntarle a la IA.
    """
    if not text or not command:
        return None
    stripped = text.strip()
    if not stripped.lower().startswith(command.lower()):
        return None
    rest = stripped[len(command):]
    if rest and not rest[0].isspace():
        return None
    rest = rest.strip()
    return rest or None


def resolve_chunk_size(settings: dict[str, Any] | None) -> int:
    """Tamaño de lote de mensajes de chat, acotado a un rango usable.

    Un valor fuera de rango o no numérico llega desde ajustes del usuario, así
    que se recorta en vez de reventar el chat en pleno directo.
    """
    raw = (settings or {}).get("chunk_size", DEFAULT_CHUNK_SIZE)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_CHUNK_SIZE
    return max(CHUNK_SIZE_MIN, min(CHUNK_SIZE_MAX, value))


def resolve_feature_flags(settings: dict[str, Any] | None) -> dict[str, bool]:
    current = _defaults()["feature_flags"]
    if not settings:
        return current
    incoming = settings.get("feature_flags")
    if isinstance(incoming, dict):
        for key, value in incoming.items():
            if value is not None:
                current[key] = bool(value)
    return current


async def load_effective_settings(user_id: str | None = None) -> dict[str, Any]:
    owner_id = user_id or get_active_user_id()
    if not owner_id:
        defaults = _defaults()
        persona = defaults.get("persona_profile") or {}
        print(
            f"[PERSONALIDAD] Sin usuario activo, usando plantilla por defecto: "
            f"'{persona.get('name', 'Desconocido')}'"
        )
        return defaults
    owner_id = str(owner_id)
    cached = _cache_get(owner_id)
    if cached is not None:
        return cached
    stored = await get_user_settings(owner_id)
    if stored:
        persona = stored.get("persona_profile") or {}
        name = persona.get("name") or "Sin nombre definido"
        archetype = persona.get("archetype") or "Sin arquetipo"
        print(
            f"[PERSONALIDAD] Cargada desde Supabase para '{owner_id}': "
            f"Nombre='{name}', Arquetipo='{archetype}'"
        )
    else:
        print(
            f"[PERSONALIDAD] No se encontraron ajustes en Supabase para '{owner_id}'; "
            "usando valores por defecto."
        )
    effective = _normalize_settings(stored)
    _cache_put(owner_id, effective)
    return effective


async def save_effective_settings(
    settings: dict[str, Any], user_id: str | None = None
) -> dict[str, Any]:
    owner_id = user_id or get_active_user_id()
    if not owner_id:
        raise ValueError("No hay un usuario activo para guardar la configuración")
    current = await load_effective_settings(owner_id)
    current.update(
        {key: value for key, value in settings.items() if key in SETTINGS_KEYS}
    )
    current["tts_provider"] = normalize_tts_provider(current.get("tts_provider"))
    current["service_mode"] = "manual"
    current["onboarding_completed"] = bool(current.get("onboarding_completed"))
    _normalize_chat_trigger(current)
    try:
        await upsert_user_settings(
            owner_id, encrypt_secret_map(current, SENSITIVE_SETTING_KEYS)
        )
    finally:
        # También si falla: no sabemos qué quedó guardado.
        invalidate_settings_cache(owner_id)
    return current
