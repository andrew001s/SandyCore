import asyncio
from collections import deque
import re
import unicodedata
from typing import Any, AsyncIterator

from pydantic import BaseModel

from app.adapters.websocket_adapter import WebsocketAdapter
from app.core.runtime import get_active_user_id
from app.core.ports.ai_port import AIPort
from app.domain.ai_errors import DEFAULT_MESSAGES, UNKNOWN, classify_ai_error
from app.services.avatar_events import build_system_event
from app.services.client_settings import load_effective_settings
from app.services.twitch.lifecycle import mark_activity
from app.services import autonomy
from app.domain.smart_chat import participation, smart_prompt
from app.services import long_memory
from app.domain import chat_identity
from app.domain.prompts import build_prompt_bundle, resolve_persona_profile
from app.domain.automatic_reactions import allowed_reaction_emotions, filter_reaction_decision


class Order(BaseModel):
    type: str = "interacción"
    order_name: str | None = None
    order_objective: str | None = None


# Historial de conversación por usuario. Con un solo deque global, el contexto
# de un streamer terminaba dentro del prompt de otro.
HISTORY_MAX_LEN = 10
_MAX_USER_HISTORIES = 256
_MAX_AI_CLIENT_CACHE = 16
_history_by_user: dict[str, deque[str]] = {}
_ai_client_cache: dict[tuple[str, str, str, str], AIPort] = {}


def _history_key(user_id: str | None = None) -> str:
    return str(user_id or get_active_user_id() or "__sin_usuario__")


def _store_ai_client(key: tuple[str, str, str, str], client: AIPort) -> None:
    if len(_ai_client_cache) >= _MAX_AI_CLIENT_CACHE and key not in _ai_client_cache:
        oldest_key = next(iter(_ai_client_cache))
        _ai_client_cache.pop(oldest_key, None)
    _ai_client_cache[key] = client


def ai_client_cache_size() -> int:
    return len(_ai_client_cache)


def clear_ai_client_cache() -> None:
    _ai_client_cache.clear()


def _normalize_label(value: str | None) -> str:
    text = (value or "").strip().lower()
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(char for char in normalized if not unicodedata.combining(char))


async def _get_ai_client(user_id: str | None = None) -> AIPort:
    settings = await load_effective_settings(user_id or get_active_user_id())
    provider = settings["ai_provider"]
    cache_key = (
        provider,
        str(settings.get("gemini_api_key") or settings.get("openrouter_api_key") or ""),
        str(settings.get("openrouter_model") or ""),
        str(settings.get("gemini_model") or ""),
    )
    cached = _ai_client_cache.get(cache_key)
    if cached is not None:
        return cached

    if provider == "local":
        # El modelo vive en la máquina del usuario: la inferencia que arranca en
        # el backend se delega en su navegador por el bus SSE. No se cachea
        # porque va atado al usuario.
        from app.adapters.browser_relay_adapter import BrowserRelayAdapter

        return BrowserRelayAdapter(user_id or get_active_user_id())

    if provider == "openrouter":
        openrouter_api_key = settings.get("openrouter_api_key")
        if not openrouter_api_key:
            raise Exception(
                "Falta openrouter_api_key en la configuracion del usuario en Supabase"
            )
        from app.adapters.openrouter_adapter import OpenRouterAdapter

        client = OpenRouterAdapter(
            api_key=openrouter_api_key,
            model=settings["openrouter_model"],
        )
    else:
        from app.adapters.gemini_adapter import DEFAULT_GEMINI_MODEL, GeminiAdapter

        client = GeminiAdapter(
            api_key=settings["gemini_api_key"],
            model=settings.get("gemini_model") or DEFAULT_GEMINI_MODEL,
        )

    _store_ai_client(cache_key, client)
    return client


# Marcas con las que el modelo abre un turno nuevo. El historial que le pasamos
# tiene forma de transcripción, así que a veces sigue escribiendo el siguiente
# turno además del suyo, repitiendo la respuesta con su propio nombre delante.
_TURN_MARKERS = ("user:", "usuario:", "streamer:", "bot:", "viewer:")


def persona_name(settings: dict[str, Any] | None) -> str:
    profile = resolve_persona_profile(settings)
    name = profile.get("name") if isinstance(profile, dict) else None
    return str(name).strip() if name else ""


# La respuesta se lee en voz alta: no debe traer markdown, saltos de línea ni
# roleo de acciones entre asteriscos. El prompt ya lo pide, pero los modelos lo
# ignoran, así que se limpia de forma determinista.
_BACKTICKS = re.compile(r"`+")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_LINE_PREFIX = re.compile(r"(?m)^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)")
_BOLD = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_ROLEPLAY = re.compile(r"\*[^*\n]+\*")
_ITALIC = re.compile(r"_([^_\n]+)_")
_DASHES = re.compile(r"[\u2014\u2013\u2015\u2E3A\u2E3B]")
# Virgulillas, ondas decorativas y tildes japonesas/estilizadas (~, 〜, ～, ˜, etc.)
# Se eliminan porque los modelos suelen colocarlas al final como entonación o coqueteo.
_TILDE = re.compile(r"[~\u007E\u02DC\u02DE\u2053\u223C\u2248\u301C\u3030\uFF5E]+")
_LEFTOVER = re.compile(r"[*_`#~>|\\]")
# Emojis y pictogramas. El prompt ya pide no usarlos y los modelos los ponen
# igual; y aquí no es solo estética: esto se lee en voz alta, y el TTS convierte
# un "✨" en un silencio raro o en la palabra literal.
#
# Se listan rangos concretos en vez de "todo lo no ASCII" para no llevarse por
# delante acentos, eñes ni los signos de apertura del español.
_EMOJI = re.compile(
    "["
    "\U0001F300-\U0001F5FF"  # símbolos y pictogramas
    "\U0001F600-\U0001F64F"  # emoticonos
    "\U0001F680-\U0001F6FF"  # transporte y mapas
    "\U0001F700-\U0001F77F"  # símbolos alquímicos
    "\U0001F780-\U0001F7FF"  # figuras geométricas extendidas
    "\U0001F800-\U0001F8FF"  # flechas suplementarias C
    "\U0001F900-\U0001F9FF"  # suplemento de pictogramas
    "\U0001FA00-\U0001FAFF"  # extendido A
    "\U0001FB00-\U0001FBFF"  # símbolos para informática clásica
    "\U0001F1E6-\U0001F1FF"  # banderas
    "\U0001F3FB-\U0001F3FF"  # tonos de piel
    "\u2600-\u26FF"          # símbolos varios
    "\u2700-\u27BF"          # dingbats (incluye el ✨)
    "\u2B00-\u2BFF"          # flechas y estrellas
    "\u2190-\u21FF"          # flechas
    "\u2300-\u23FF"          # técnico varios
    "\u2460-\u24FF"          # caracteres alfanuméricos cerrados
    "\u25A0-\u25FF"          # figuras geométricas
    "\u2900-\u297F"          # flechas suplementarias B
    "\u3030\u303D\u3297\u3299"
    "\uFE00-\uFE0F"          # selectores de variación
    "\u200D"                  # unión de emojis compuestos
    "\u20E3"                  # teclas
    "]+",
    flags=re.UNICODE,
)
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?…])")
_WHITESPACE = re.compile(r"\s+")


def strip_formatting(text: str) -> str:
    """Deja la respuesta como texto plano apto para leer en voz alta."""
    if not text:
        return ""

    cleaned = _BACKTICKS.sub("", text)
    cleaned = _MD_LINK.sub(r"\1", cleaned)
    cleaned = _LINE_PREFIX.sub("", cleaned)
    # El énfasis conserva la palabra; la acción entre asteriscos simples es
    # roleo y se elimina entera.
    cleaned = _BOLD.sub(lambda m: m.group(1) or m.group(2), cleaned)
    cleaned = _ROLEPLAY.sub(" ", cleaned)
    cleaned = _ITALIC.sub(r"\1", cleaned)
    cleaned = _DASHES.sub(" ", cleaned)
    cleaned = _TILDE.sub(" ", cleaned)
    cleaned = _EMOJI.sub(" ", cleaned)
    cleaned = _LEFTOVER.sub("", cleaned)
    cleaned = _SPACE_BEFORE_PUNCT.sub(r"\1", cleaned)
    cleaned = _WHITESPACE.sub(" ", cleaned)
    return cleaned.strip(" ,;:-~\u301C\uFF5E\u02DC\u223C\u2053")


def _sanitize_reply(response: str, name: str | None = None) -> str:
    """Recorta el turno extra que el modelo a veces añade a su propia respuesta."""
    text = (response or "").strip()
    if not text:
        return text

    markers = build_stop_sequences(name)
    lowered = text.lower()

    # Un prefijo al inicio es solo la etiqueta del turno propio: se quita.
    for marker in markers:
        if lowered.startswith(marker.lower()):
            text = text[len(marker) :].lstrip()
            lowered = text.lower()
            break

    # A partir de ahí, cualquier marca abre un turno que no le toca escribir.
    cut = len(text)
    for marker in markers:
        idx = lowered.find(marker.lower())
        if idx > 0:
            cut = min(cut, idx)
    return strip_formatting(text[:cut])


def build_stop_sequences(name: str | None = None) -> list[str]:
    """Secuencias que impiden al modelo escribir el turno siguiente.

    El nombre del personaje y sus variaciones van primero porque son las etiquetas
    con las que más veces reabre la conversación por su cuenta.
    """
    sequences = []
    if name:
        name_clean = name.strip()
        sequences.append(f"{name_clean}:")
        first_word = name_clean.split()[0]
        if first_word and first_word != name_clean:
            sequences.append(f"{first_word}:")
        sequences.append(f"[{name_clean}]:")
        if first_word and first_word != name_clean:
            sequences.append(f"[{first_word}]:")

    sequences.extend(_TURN_MARKERS)

    # También agregamos variaciones con espacio antes de los dos puntos
    extra_seqs = []
    for seq in sequences:
        if seq.endswith(":"):
            extra_seqs.append(seq[:-1] + " :")
    sequences.extend(extra_seqs)

    vistos: set[str] = set()
    unicas = []
    for seq in sequences:
        clave = seq.lower()
        if clave not in vistos:
            vistos.add(clave)
            unicas.append(seq)
    return unicas


# Corte seguro para emitir: fin de frase. Un token suelto no vale porque
# `strip_formatting` necesita ver la marca completa (`*acción*`, `**negrita**`);
# partirla en dos trozos la volvería irreconocible y se colaría en la salida.
# El lookahead exige espacio y NO fin de cadena: en streaming el final del
# buffer no es el final del texto, y un punto que caiga justo en el borde del
# fragmento (p. ej. dentro de "x.com") se tomaría por fin de frase. Lo que
# quede sin cerrar se emite igualmente en `close()`.
_SENTENCE_BOUNDARY = re.compile(r"[.!?…]+[\"'\)\]]*(?=\s)")
MAX_STREAM_SEGMENT = 240
_REACTION_MARKER = re.compile(
    r"\[\[\s*REACTION\s*:\s*(yes|no|none|happy|sad|angry|surprised|excited|sleepy|thinking|confused|shy)\s*\]\]\s*$",
    re.IGNORECASE,
)


class ReplyStreamer:
    """Va limpiando la respuesta según llega del proveedor.

    Aplica las mismas garantías que `_sanitize_reply`: corta el turno que el
    modelo se inventa y deja texto plano. Emite por frases: el primer trozo sale
    en cuanto termina la primera frase, sin esperar a la respuesta completa.
    """

    def __init__(self, name: str | None = None, allowed_emotions: tuple[str, ...] | None = None):
        self._allowed_emotions = set(allowed_emotions) if allowed_emotions is not None else None
        self._markers = build_stop_sequences(name)
        self._pending = ""
        self._parts: list[str] = []
        self._done = False
        self.reaction: bool | None = None
        self.emotion: str | None = None

    @property
    def full_text(self) -> str:
        """Concatenar todo lo emitido da exactamente esto."""
        return "".join(self._parts)

    def feed(self, delta: str) -> str:
        if self._done or not delta:
            return ""
        self._pending += delta
        self._strip_leading_marker()
        self._extract_reaction_marker()

        cut = self._turn_marker_index()
        if cut is not None:
            head, self._pending = self._pending[:cut], ""
            self._done = True
            return self._emit(head)

        boundary = self._safe_boundary()
        if boundary is None:
            return ""
        head, self._pending = self._pending[:boundary], self._pending[boundary:]
        return self._emit(head)

    def close(self) -> str:
        if self._done or not self._pending:
            return ""
        self._extract_reaction_marker()
        head, self._pending = self._pending, ""
        self._done = True
        return self._emit(head)

    # -- interno ------------------------------------------------------------

    def _extract_reaction_marker(self) -> None:
        match = _REACTION_MARKER.search(self._pending)
        if match:
            value = match.group(1).lower()
            self.reaction = value not in {"no", "none"}
            self.emotion = value if value not in {"yes", "no", "none"} else None
            if self._allowed_emotions is not None and self.emotion not in self._allowed_emotions:
                self.reaction = False
                self.emotion = None
            self._pending = self._pending[: match.start()].rstrip()

    def _emit(self, text: str) -> str:
        cleaned = strip_formatting(text)
        if not cleaned:
            return ""
        piece = cleaned if not self._parts else f" {cleaned}"
        self._parts.append(piece)
        return piece

    def _strip_leading_marker(self) -> None:
        if self._parts:
            return
        stripped = self._pending.lstrip()
        lowered = stripped.lower()
        for marker in self._markers:
            if lowered.startswith(marker.lower()):
                self._pending = stripped[len(marker) :].lstrip()
                return

    def _turn_marker_index(self) -> int | None:
        lowered = self._pending.lower()
        minimo = 0 if self._parts else 1
        mejor = None
        for marker in self._markers:
            idx = lowered.find(marker.lower())
            if idx >= minimo:
                mejor = idx if mejor is None else min(mejor, idx)
        return mejor

    def _safe_boundary(self) -> int | None:
        # No se corta dentro de una marca sin cerrar: una acción entre
        # asteriscos o un enlace markdown partido dejarían de reconocerse.
        for match in reversed(list(_SENTENCE_BOUNDARY.finditer(self._pending))):
            if self._is_balanced(self._pending[: match.end()]):
                return match.end()
        if len(self._pending) >= MAX_STREAM_SEGMENT:
            corte = self._pending.rfind(" ", 0, MAX_STREAM_SEGMENT)
            return corte if corte > 0 else MAX_STREAM_SEGMENT
        return None

    @staticmethod
    def _is_balanced(text: str) -> bool:
        return (
            text.count("*") % 2 == 0
            and text.count("[") == text.count("]")
            and text.count("(") == text.count(")")
        )


async def client_gemini(
    message: str,
    prompt: str,
    user_id: str | None = None,
    name: str | None = None,
) -> str:
    client = await _get_ai_client(user_id)
    context = await _context_for_user(user_id)
    # El mensaje NO se repite aquí: los adaptadores ya lo mandan como turno de
    # usuario. Enviarlo también dentro del prompt lo duplicaba en la petición.
    full_prompt = f"{prompt}\nHistorial conversacion: {context}"
    raw = await client.generate_text(
        message, full_prompt, build_stop_sequences(name)
    )
    # El saneador se queda como red: los proveedores no siempre respetan `stop`,
    # y no cubre el caso de la etiqueta al inicio de la respuesta.
    return _sanitize_reply(raw, name)


async def client_gemini_order(
    message: str, prompt: str, user_id: str | None = None
) -> Order:
    client = await _get_ai_client(user_id)
    result = await client.generate_structured(prompt + message, Order)
    return result


def add_to_history(message: str, user_id: str | None = None):
    key = _history_key(user_id)
    if key not in _history_by_user and len(_history_by_user) >= _MAX_USER_HISTORIES:
        oldest_key = next(iter(_history_by_user))
        _history_by_user.pop(oldest_key, None)
    history = _history_by_user.get(key)
    if history is None:
        history = deque(maxlen=HISTORY_MAX_LEN)
        _history_by_user[key] = history
    history.append(message)


def generate_context(user_id: str | None = None) -> str:
    return "\n".join(_history_by_user.get(_history_key(user_id), ()))


def get_history_entries(user_id: str | None = None) -> list[str]:
    return list(_history_by_user.get(_history_key(user_id), ()))


def clear_history(user_id: str | None = None) -> None:
    _history_by_user.pop(_history_key(user_id), None)


async def _context_for_user(user_id: str | None = None) -> str:
    try:
        settings = await load_effective_settings(user_id or get_active_user_id())
    except Exception as exc:
        print(f"[AI MEMORY] No se pudo consultar la preferencia de memoria: {type(exc).__name__}")
        return ""
    if settings.get("conversation_memory_enabled", True) is False:
        clear_history(user_id)
        return ""
    return generate_context(user_id)


async def _record_exchange(
    user_entry: str,
    response: str,
    user_id: str | None = None,
    *,
    bot_prefix: str = "",
) -> None:
    """Registra el turno SOLO si la IA respondió.

    Escribir el mensaje del usuario antes de llamar a la IA dejaba, cuando la
    llamada fallaba, un turno sin respuesta en el historial. Ese residuo se
    reenviaba como contexto en la siguiente petición que sí funcionaba y el
    modelo terminaba contestando de golpe todos los mensajes acumulados.
    """
    if not response:
        return
    try:
        settings = await load_effective_settings(user_id or get_active_user_id())
    except Exception as exc:
        print(f"[AI MEMORY] No se pudo consultar la preferencia de memoria: {type(exc).__name__}")
        return
    if settings.get("conversation_memory_enabled", True) is False:
        clear_history(user_id)
        return
    add_to_history(user_entry, user_id)
    add_to_history(f"{bot_prefix}{response}", user_id)


async def _background_ai_response(
    message: str, prompt: str, user_id: str | None, name: str, settings: dict
) -> str:
    if not user_id or not (settings.get("smart_chat") or {}).get("autonomy"):
        return await _generate_background(message, prompt, user_id, name)

    from uuid import uuid4

    turn = uuid4().hex

    async def notify(active):
        try:
            await asyncio.wait_for(
                WebsocketAdapter().broadcast_message(
                    {"type": "conversation_activity", "id": turn, "active": active},
                    str(user_id),
                    streams_first=True,
                ),
                timeout=0.5,
            )
        except Exception:
            # An unavailable studio must not block the normal reply.
            return

    await notify(True)
    try:
        return await _generate_background(message, prompt, user_id, name)
    finally:
        await notify(False)


async def _generate_background(message, prompt, user_id, name):
    try:
        return await client_gemini(message, prompt, user_id, name)
    except Exception as exc:
        owner = user_id
        if owner:
            error = classify_ai_error(exc)
            event = build_system_event(
                DEFAULT_MESSAGES.get(error.code, DEFAULT_MESSAGES[UNKNOWN]),
                metadata={
                    "source": "ai_error",
                    "user_id": str(owner),
                    "error": {"code": error.code, "provider": error.provider},
                },
            )
            try:
                await asyncio.wait_for(
                    WebsocketAdapter().broadcast_message(
                        event, str(owner), streams_first=True
                    ),
                    timeout=2,
                )
            except Exception as notification_error:
                print(
                    f"[AI ERROR] No se pudo avisar al panel: {type(notification_error).__name__}"
                )
        raise


async def response_sandy(
    message: str | list[chat_identity.Turn], user_id: str | None = None,
    *, use_long_memory: bool = True,
) -> str:
    turns = message if isinstance(message, list) else None
    if isinstance(message, list):
        message = chat_identity.chat_text(message)
    settings = await load_effective_settings(user_id or get_active_user_id())
    prompts = build_prompt_bundle(
        settings, message if settings.get("ai_provider") != "local" else ""
    )
    name = persona_name(settings)
    prompt = chat_identity.chat_prompt(prompts["vtuber"], turns)
    if turns and use_long_memory:
        long_memory.enqueue(user_id, settings, "chat", turns)
    if turns and settings.get("chat_trigger_mode") == "smart":
        options = {"frequency": 50, **(settings.get("smart_chat") or {})}
        policy = participation(str(user_id or get_active_user_id()), name)
        if policy.busy or not policy.accept(turns[0].text, name, options):
            return ""
        policy.busy = True
        try:
            if use_long_memory:
                prompt += await long_memory.context(user_id, settings, message, turns)
            response = await _background_ai_response(
                message, smart_prompt(prompt), user_id, name, settings
            )
            if not policy.publish(response, options):
                return ""
        finally:
            policy.busy = False
    else:
        if use_long_memory:
            prompt += await long_memory.context(user_id, settings, message, turns)
        response = await _background_ai_response(
            message, prompt, user_id, name, settings
        )
    await _record_exchange("user:" + message, response, user_id)
    await mark_activity(user_id)
    return response


async def response_sandy_shandrew(message: str, user_id: str | None = None) -> str:
    settings = await load_effective_settings(user_id or get_active_user_id())
    prompts = build_prompt_bundle(settings, message if settings.get("ai_provider") != "local" else "")
    prompts["vtuber_shandrew"] += await long_memory.context(user_id, settings, message)
    long_memory.enqueue(user_id, settings, "voice", message)
    response_assist = await client_gemini_order(
        message, prompt=prompts["assist"], user_id=user_id
    )
    print("response_assist", response_assist)
    response_type = _normalize_label(getattr(response_assist, "type", None))
    from app.services.twitch.events.moderation_handler import (
        get_stream_info,
        moderator_actions,
    )

    if response_type == "orden":
        await moderator_actions(
            title=response_assist.order_objective,
            name=response_assist.order_name,
            user_id=user_id,
        )
        response = await client_gemini(message, prompts["vtuber"], user_id, persona_name(settings))
        await mark_activity(user_id)
        return response
    elif response_type == "statistics":
        stadistics = await get_stream_info(user_id)
        response = await client_gemini(str(stadistics), prompts["statistics"], user_id, persona_name(settings))
        await mark_activity(user_id)
        return response
    elif response_type == "interaccion":
        response = await client_gemini(message, prompts["vtuber_shandrew"], user_id, persona_name(settings))
        await _record_exchange("streamer:" + message, response, user_id, bot_prefix="bot:")
        await mark_activity(user_id)
        return response

    print(
        f"[GEMINI] response_assist.type inesperado: {getattr(response_assist, 'type', None)!r}"
    )
    response = await client_gemini(message, prompts["vtuber_shandrew"], user_id, persona_name(settings))
    await _record_exchange("streamer:" + message, response, user_id, bot_prefix="bot:")
    await mark_activity(user_id)
    return response


async def stream_sandy_shandrew(
    message: str,
    user_id: str | None = None,
    stream_result: dict[str, Any] | None = None,
    source: str | None = None,
    event: str | None = None,
) -> AsyncIterator[str]:
    """Versión en streaming de `response_sandy_shandrew`.

    La clasificación previa no se puede transmitir (necesita el JSON completo),
    así que se resuelve primero y solo se emite en streaming la generación final,
    que es la parte lenta.
    """
    settings = await load_effective_settings(user_id or get_active_user_id())
    prompts = build_prompt_bundle(settings, message if settings.get("ai_provider") != "local" else "")
    name = persona_name(settings)

    # El diálogo por micrófono ya es una conversación directa con Sandy.
    # Clasificarla antes de responder añade una llamada completa al LLM (en
    # modelos lentos puede duplicar la latencia inicial). El chat conserva el
    # clasificador para órdenes del stream y consultas de estadísticas.
    response_assist = None
    response_type = "interaccion"
    spontaneous = source == "autonomous"
    if spontaneous and not (settings.get("smart_chat") or {}).get("autonomy"):
        return
    if source not in ("microphone", "autonomous"):
        response_assist = await client_gemini_order(
            message, prompt=prompts["assist"], user_id=user_id
        )
        response_type = _normalize_label(getattr(response_assist, "type", None))
    from app.services.twitch.events.moderation_handler import (
        get_stream_info,
        moderator_actions,
    )

    entrada = message
    clave_prompt = "vtuber_shandrew"
    registrar = not spontaneous

    if source == "microphone":
        prompts[clave_prompt] += chat_identity.microphone(settings)

    if response_type == "orden":
        await moderator_actions(
            title=response_assist.order_objective,
            name=response_assist.order_name,
            user_id=user_id,
        )
        clave_prompt = "vtuber"
        registrar = False
    elif response_type == "statistics":
        entrada = str(await get_stream_info(user_id))
        clave_prompt = "statistics"
        registrar = False
    elif response_type != "interaccion":
        print(
            f"[GEMINI] response_assist.type inesperado: {getattr(response_assist, 'type', None)!r}"
        )

    if spontaneous:
        topic = await autonomy.instructions(
            user_id, settings, generate_context(user_id),event
        )
        if not topic:
            return
        prompts[clave_prompt]+="\n"+topic
    elif clave_prompt == "vtuber_shandrew":
        prompts[clave_prompt] += await long_memory.context(user_id, settings, message)
        long_memory.enqueue(user_id, settings, "voice", message)
    memory_enabled = settings.get("conversation_memory_enabled", True) is not False
    context = generate_context(user_id) if memory_enabled and not spontaneous else ""
    if not memory_enabled:
        clear_history(user_id)
    # Igual que en client_gemini: el mensaje no se repite dentro del prompt.
    full_prompt = f"{prompts[clave_prompt]}\nHistorial conversacion: {context}"

    client = await _get_ai_client(user_id)
    streamer = ReplyStreamer(name, allowed_emotions=allowed_reaction_emotions(settings))
    async for delta in client.generate_text_stream(
        entrada, full_prompt, build_stop_sequences(name)
    ):
        piece = streamer.feed(delta)
        if piece:
            yield piece
    tail = streamer.close()
    if tail:
        yield tail
    if stream_result is not None:
        current_settings = await load_effective_settings(user_id or get_active_user_id())
        reaction, emotion = filter_reaction_decision(streamer.reaction, streamer.emotion, current_settings)
        stream_result["reaction"] = reaction
        stream_result["emotion"] = emotion

    if registrar:
        # El historial solo se toca si hubo respuesta, igual que en el modo
        # no-streaming: un fallo a mitad no debe dejar el turno sin contestar.
        await _record_exchange(
            "streamer:" + message, streamer.full_text, user_id, bot_prefix="bot:"
        )
    await mark_activity(user_id)


async def build_local_context(
    user_id: str | None = None, message: str = "", *, spontaneous: bool = False,event: str | None = None
) -> dict[str, Any]:
    """Prompts y personalidad listos para un modelo que corre fuera del backend.

    Con proveedor local el navegador habla directo con el modelo del usuario, así
    que el backend no puede inyectar nada por su cuenta. Aquí entrega lo que solo
    él conoce —los prompts base, las reglas de formato, el perfil del personaje y
    el historial— ya compuesto, para que el cliente lo ponga tal cual en el
    system prompt.

    El historial cambia en cada turno: pídelo antes de cada mensaje si quieres
    que el modelo tenga memoria de la conversación.
    """
    settings = await load_effective_settings(user_id or get_active_user_id())
    prompts = build_prompt_bundle(settings)
    name = persona_name(settings)
    memory_enabled = settings.get("conversation_memory_enabled", True) is not False
    history = generate_context(user_id) if memory_enabled else ""
    if not memory_enabled:
        clear_history(user_id)

    def compose(clave: str) -> str:
        # Mismo formato que usa `client_gemini` para los proveedores en la nube,
        # para que el modelo local reciba exactamente lo mismo.
        return f"{prompts[clave]}\nHistorial conversacion: {history}"

    system_prompt = compose("vtuber_shandrew") + chat_identity.microphone(settings)
    if spontaneous:
        if not (settings.get("smart_chat") or {}).get("autonomy"):
            return {}
        topic=await autonomy.instructions(user_id,settings,history,event)
        if not topic:
            return {}
        system_prompt=prompts["vtuber_shandrew"]+"\n"+topic
    elif message:
        system_prompt += await long_memory.context(user_id, settings, message)
        long_memory.enqueue(user_id, settings, "voice", message)

    return {
        "persona_name": name,
        "conversation_examples": resolve_persona_profile(settings).get("conversation_examples", []),
        "stop": build_stop_sequences(name),
        "history": history,
        # `system_prompt` es el que necesita el dictáfono: el creador del canal
        # hablándole a la VTuber. Los demás quedan disponibles por si el cliente
        # cubre otros casos.
        "system_prompt": system_prompt,
        "prompts": {
            "vtuber": compose("vtuber"),
            "vtuber_shandrew": compose("vtuber_shandrew"),
            "statistics": compose("statistics"),
            "rewards": compose("rewards"),
            "events": compose("events"),
            "assist": prompts["assist"],
        },
    }


async def run_local_order(
    name: str | None, objective: str | None, user_id: str | None = None
) -> bool:
    """Ejecuta una orden del stream que el navegador clasificó con su modelo.

    Con proveedor local la clasificación ocurre en el navegador, pero la orden
    no puede: cambiar el título o el modo de chat necesita el token de Twitch
    del usuario, que solo vive aquí. El nombre llega de un modelo, así que se
    valida contra la lista conocida antes de tocar nada del canal.
    """
    from app.domain.errors import ORDER_FAILED, AppError
    from app.services.twitch.events.moderation_handler import (
        ORDENES,
        _context,
        moderator_actions,
    )

    clave = (name or "").strip().lower()
    if clave not in ORDENES:
        raise ValueError(f"Orden desconocida: {name!r}")

    # `moderator_actions` se traga sus errores y devuelve False, así que sin esto
    # un Twitch desconectado llegaba al usuario como "no se aplicó" y sin motivo.
    # Aquí la excepción sí sube y se traduce al código que toca.
    await _context(user_id)

    ejecutada = await moderator_actions(
        title=objective or "", name=clave, user_id=user_id
    )
    if not ejecutada:
        # Sin esto el navegador recibía un 200 y la VTuber decía "ya está" sin
        # que se hubiera cambiado nada en el canal.
        raise AppError(ORDER_FAILED)

    await mark_activity(user_id)
    return True


async def local_stream_stats(user_id: str | None = None) -> str:
    """Datos del canal para la rama de estadísticas del modelo local."""
    from app.services.twitch.events.moderation_handler import get_stream_info

    return await get_stream_info(user_id)


async def try_local_task(
    kind: str,
    message: str | list[chat_identity.Turn],
    clave_prompt: str,
    user_id: str | None = None,
    *, use_long_memory: bool = True,
) -> bool:
    """Delega la respuesta en el navegador cuando el proveedor es el modelo local.

    El backend compone el prompt —persona, reglas e historial— y manda la tarea;
    el navegador llama a su modelo y encadena la voz sin dar la vuelta por aquí,
    igual que hace el micrófono. Devuelve False si no aplica, para que el
    llamador siga por el camino normal.
    """
    settings = await load_effective_settings(user_id or get_active_user_id())
    if settings.get("ai_provider") != "local":
        return False

    from app.services import ai_relay

    prompts = build_prompt_bundle(settings)
    if isinstance(message, list):
        prompts[clave_prompt] = chat_identity.chat_prompt(prompts[clave_prompt], message)
        if use_long_memory:
            long_memory.enqueue(user_id, settings, "chat", message)
            prompts[clave_prompt] += await long_memory.context(
                user_id, settings, chat_identity.chat_text(message), message
            )
        message = chat_identity.chat_text(message)
    name = persona_name(settings)
    memory_enabled = settings.get("conversation_memory_enabled", True) is not False
    context = generate_context(user_id) if memory_enabled else ""
    if not memory_enabled:
        clear_history(user_id)
    full_prompt = f"{prompts[clave_prompt]}\nHistorial conversacion: {context}"

    enviado = await ai_relay.dispatch_task(
        user_id or get_active_user_id(),
        kind=kind,
        message=message,
        system_instruction=full_prompt,
        stop=build_stop_sequences(name),
    )
    if enviado:
        if clave_prompt == "events":
            long_memory.enqueue(user_id, settings, "event", message)
        await mark_activity(user_id)
    else:
        print(
            "[AI TASK] No hay pestaña abierta para atender el modelo local; "
            "el mensaje se queda sin respuesta."
        )
    return enviado


async def record_local_task(
    message: str, response: str, user_id: str | None = None
) -> str:
    """Cierra una tarea resuelta en el navegador: limpia y guarda el historial."""
    settings = await load_effective_settings(user_id or get_active_user_id())
    clean = _sanitize_reply(response, persona_name(settings))
    if clean:
        await _record_exchange("user:" + message, clean, user_id)
    return clean


# Un veredicto de moderación tarda menos que una respuesta hablada, y esperar
# tres minutos para decidir si se borra un mensaje del chat no sirve de nada:
# para entonces ya lo ha leído todo el mundo.
MODERATION_TIMEOUT_SECONDS = 20.0

# "NO PERMITIDO" contiene "PERMITIDO", así que la negación se busca primero y
# pegada: hasta dos palabras entre medias cubre "no está permitido" sin tragarse
# un "no, el mensaje es permitido", donde el "no" va por otra cosa.
_NEGADO_RE = re.compile(r"\bNO\b(?:\s+\w+){0,2}\s+PERMITIDO\b")
_PERMITIDO_RE = re.compile(r"\bPERMITIDO\b")


def parse_moderation_verdict(raw: str) -> bool | None:
    """True = borrar, False = dejar pasar, None = no se entendió.

    El prompt pide una sola palabra, pero los modelos —sobre todo los locales
    pequeños— añaden punto final, comillas o una frase alrededor. Comparar por
    igualdad exacta dejaba pasar todo eso.
    """
    texto = unicodedata.normalize("NFKD", raw or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c)).upper()

    if _NEGADO_RE.search(texto):
        return True
    if _PERMITIDO_RE.search(texto):
        return False
    return None


async def should_delete_message(message: str, user_id: str | None = None) -> bool:
    """¿La IA dice que este mensaje hay que borrarlo?

    Ante cualquier duda se deja pasar: borrar el mensaje de un espectador por
    error es visible y no tiene vuelta atrás, mientras que uno que se cuela lo
    puede quitar el streamer a mano. Por eso un fallo del modelo, un plazo
    vencido o un veredicto ininteligible no borran nada.
    """
    try:
        veredicto = await asyncio.wait_for(
            check_message(message, user_id), MODERATION_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        print(
            f"[MODERACION] El modelo no contestó en {MODERATION_TIMEOUT_SECONDS:.0f}s; "
            "el mensaje se deja pasar."
        )
        return False
    except Exception as exc:
        print(f"[MODERACION] No se pudo consultar al modelo: {repr(exc)}")
        return False

    decision = parse_moderation_verdict(veredicto)
    print(f"[MODERACION] Veredicto {veredicto!r} -> borrar={decision}")
    if decision is None:
        print(f"[MODERACION] Veredicto ininteligible {veredicto!r}; se deja pasar.")
        return False
    return decision


async def check_message(message: str, user_id: str | None = None) -> str:
    """Pide el veredicto al modelo y lo devuelve en crudo.

    No pasa por `client_gemini` a propósito: juzgar un mensaje no depende de la
    conversación anterior, así que no se le adjunta el historial —gasta tokens y
    puede sesgar la decisión—, y el texto se devuelve sin sanear porque quien lo
    interpreta es `parse_moderation_verdict`, que prefiere verlo tal cual.
    """
    settings = await load_effective_settings(user_id or get_active_user_id())
    prompts = build_prompt_bundle(settings)
    client = await _get_ai_client(user_id)
    return await client.generate_verdict(message, prompts["mod"])


def _reward_prompt(settings: dict, custom_prompt: str | None) -> str:
    if custom_prompt and custom_prompt.strip():
        from app.domain.prompts import PLAIN_TEXT_RULES, build_persona_block
        persona_block = build_persona_block(settings)
        rewards_prompt = "\n".join(
            part
            for part in [
                custom_prompt.strip(),
                PLAIN_TEXT_RULES.strip(),
                persona_block,
            ]
            if part
        )
    else:
        prompts = build_prompt_bundle(settings)
        rewards_prompt = prompts["rewards"]

    return rewards_prompt


async def response_gemini_rewards(
    message: str, user_id: str | None = None, custom_prompt: str | None = None
) -> str:
    settings = await load_effective_settings(user_id or get_active_user_id())

    rewards_prompt = _reward_prompt(settings, custom_prompt)
    response = await _background_ai_response(
        message, rewards_prompt, user_id, persona_name(settings), settings
    )
    await mark_activity(user_id)
    return response


async def response_gemini_events(message: str, user_id: str | None = None) -> str:
    settings = await load_effective_settings(user_id or get_active_user_id())
    long_memory.enqueue(user_id, settings, "event", message)
    prompts = build_prompt_bundle(settings)
    response = await _background_ai_response(
        message, prompts["events"], user_id, persona_name(settings), settings
    )
    await mark_activity(user_id)
    return response


async def preview_reward(message: str, user_id: str, instruction: str) -> str:
    client = await _get_ai_client(user_id)
    settings = await load_effective_settings(user_id)
    name = persona_name(settings)
    raw = await client.generate_text(
        message, _reward_prompt(settings, instruction), build_stop_sequences(name)
    )
    return _sanitize_reply(raw, name)


async def preview_social_event(message: str, user_id: str) -> str:
    client = await _get_ai_client(user_id)
    settings = await load_effective_settings(user_id)
    name = persona_name(settings)
    raw = await client.generate_text(
        message, build_prompt_bundle(settings)["events"], build_stop_sequences(name)
    )
    return _sanitize_reply(raw, name)
