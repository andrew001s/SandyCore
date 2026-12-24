import json

from fastapi import APIRouter
from fastapi import Depends, HTTPException
from pydantic import BaseModel
from fastapi.responses import JSONResponse, StreamingResponse

from app.adapters.gemini_services import GeminiServices
from app.core.security.clerk import ClerkUser, verify_clerk_session
from app.core.use_cases.gemini_use_case import GeminiServicesUseCase
from app.domain.errors import error_payload
from app.domain.ai_errors import UNKNOWN, AIProviderError, classify_ai_error
from app.models.ai_relay_models import (
    AiRelayResultModel,
    AiTaskResultModel,
    LocalOrderModel,
)
from app.models.message_model import MessageModel
from app.services import long_memory
from app.services import ai_relay
from app.services.client_settings import load_effective_settings
from app.services.gemini import (
    build_local_context,
    clear_history,
    get_history_entries,
    local_stream_stats,
    record_local_task,
    run_local_order,
    stream_sandy_shandrew,
)

router = APIRouter(tags=["AI"])


@router.post("/gemini")
async def gemini_response_sandy_shandrew(
    message_payload: MessageModel, current_user: ClerkUser = Depends(verify_clerk_session)
):
    use_case = GeminiServicesUseCase(GeminiServices())
    try:
        response = await use_case.execute(message_payload.message, current_user.user_id)
        return JSONResponse(status_code=200, content={"message": response})
    except AIProviderError as exc:
        # El cuerpo lleva un código estable: el cliente elige el texto que ve el
        # usuario sin tener que leer el mensaje crudo del proveedor.
        print(f"[GEMINI ROUTER] {exc!r}")
        return JSONResponse(
            status_code=exc.http_status, content={"error": exc.to_payload()}
        )
    except Exception as exc:
        # Cualquier otro fallo se clasifica igual para que el contrato de la
        # respuesta de error sea siempre el mismo.
        error = classify_ai_error(exc)
        if error.code == UNKNOWN:
            print(f"[GEMINI ROUTER] error no clasificado: {exc!r}")
        return JSONResponse(
            status_code=error.http_status, content={"error": error.to_payload()}
        )


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/gemini/stream")
async def gemini_stream(
    message_payload: MessageModel, current_user: ClerkUser = Depends(verify_clerk_session)
):
    """Misma respuesta que POST /gemini, pero entregada según se genera.

    Eventos SSE:
      delta {"text": "..."}   fragmento listo para mostrar o sintetizar
      done  {"message": "...", "reaction": true|false, "emotion": "happy"} texto y reacción visual
      error {"code", "message", ...}  mismo contrato que el endpoint no-streaming
    """

    async def event_generator():
        partes: list[str] = []
        stream_result: dict[str, bool | str | None] = {}
        try:
            if message_payload.source is None:
                response_stream = stream_sandy_shandrew(
                    message_payload.message, current_user.user_id, stream_result
                )
            else:
                response_stream = stream_sandy_shandrew(
                    message_payload.message,
                    current_user.user_id,
                    stream_result,
                    source=message_payload.source,
                    **({"event":message_payload.event} if message_payload.event else {}),
                )
            async for piece in response_stream:
                partes.append(piece)
                yield _sse("delta", {"text": piece})
            payload = {"message": "".join(partes)}
            print(
                f"[GEMINI REACTION] user_id={current_user.user_id} "
                f"decision={stream_result.get('reaction')!r} "
                f"emotion={stream_result.get('emotion')!r}"
            )
            if isinstance(stream_result.get("reaction"), bool):
                payload["reaction"] = stream_result["reaction"]
            if isinstance(stream_result.get("emotion"), str):
                payload["emotion"] = stream_result["emotion"]
            yield _sse("done", payload)
        except AIProviderError as exc:
            print(f"[GEMINI STREAM] {exc!r}")
            yield _sse("error", exc.to_payload())
        except Exception as exc:
            error = classify_ai_error(exc)
            if error.code == UNKNOWN:
                print(f"[GEMINI STREAM] error no clasificado: {exc!r}")
            yield _sse("error", error.to_payload())

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/ai/local/context")
async def local_voice_context(payload: MessageModel, current_user: ClerkUser = Depends(verify_clerk_session)):
    if payload.source == "autonomous":
        return {"context": await build_local_context(current_user.user_id, spontaneous=True,event=payload.event)}
    contexto = await build_local_context(current_user.user_id, payload.message)
    return {"context": contexto}


@router.get("/ai/local/context")
async def local_ai_context(current_user: ClerkUser = Depends(verify_clerk_session)):
    """Prompts y personalidad para un modelo local.

    El navegador llama directo a su modelo, así que necesita el system prompt
    que el backend usa con Gemini y OpenRouter: reglas base, formato de salida,
    perfil del personaje e historial de la conversación.
    """
    try:
        contexto = await build_local_context(current_user.user_id)
        return JSONResponse(status_code=200, content={"context": contexto})
    except Exception as exc:
        status_code, body = error_payload(exc)
        return JSONResponse(status_code=status_code, content=body)


@router.delete("/ai/memory/permanent")
async def clear_permanent(current_user: ClerkUser = Depends(verify_clerk_session)):
    return {"deleted": await long_memory.clear(current_user.user_id)}


@router.get("/ai/memory/permanent")
async def memory_usage(current_user: ClerkUser = Depends(verify_clerk_session)):
    plan, _, rows = await long_memory.snapshot(current_user.user_id)
    return {"count": len(rows), "plan": plan, "plans": long_memory.domain.PLANS}


@router.get("/ai/memory")
async def get_conversation_memory(current_user: ClerkUser = Depends(verify_clerk_session)):
    settings = await load_effective_settings(current_user.user_id)
    enabled = settings.get("conversation_memory_enabled", True) is not False
    if enabled:
        entries = get_history_entries(current_user.user_id)
    else:
        clear_history(current_user.user_id)
        entries = []
    return JSONResponse(status_code=200, content={"enabled": enabled, "entries": entries})


@router.delete("/ai/memory")
async def delete_conversation_memory(current_user: ClerkUser = Depends(verify_clerk_session)):
    deleted_count = len(get_history_entries(current_user.user_id))
    clear_history(current_user.user_id)
    return JSONResponse(status_code=200, content={"deleted": deleted_count})


@router.post("/ai/local/order")
async def local_ai_order(
    payload: LocalOrderModel, current_user: ClerkUser = Depends(verify_clerk_session)
):
    """Aplica una orden del stream pedida por voz con el modelo local.

    El navegador clasifica el mensaje con su propio modelo, pero cambiar el
    título, la categoría o el modo de chat exige el token de Twitch del usuario,
    que solo tiene el backend. La orden se ejecuta siempre contra el canal de
    quien hace la petición, nunca contra el que venga en el cuerpo.
    """
    try:
        ejecutada = await run_local_order(
            payload.order_name, payload.order_objective, current_user.user_id
        )
        return JSONResponse(status_code=200, content={"executed": ejecutada})
    except Exception as exc:
        status_code, body = error_payload(exc)
        return JSONResponse(status_code=status_code, content=body)


@router.get("/ai/local/stats")
async def local_ai_stats(current_user: ClerkUser = Depends(verify_clerk_session)):
    """Datos del canal para que el modelo local conteste sobre el stream."""
    try:
        return JSONResponse(
            status_code=200,
            content={"stats": await local_stream_stats(current_user.user_id)},
        )
    except Exception as exc:
        status_code, body = error_payload(exc)
        return JSONResponse(status_code=status_code, content=body)


@router.post("/ai/local/result")
async def local_relay_result(
    payload: AiRelayResultModel, current_user: ClerkUser = Depends(verify_clerk_session)
):
    """El navegador entrega el resultado de su modelo local.

    La petición la abrió el backend por el canal SSE de este mismo usuario; aquí
    solo se desbloquea a quien estaba esperando. Que ya no espere nadie no es un
    error: pudo vencer el plazo mientras el modelo generaba.
    """
    try:
        if payload.error_code or payload.error_message:
            entregado = ai_relay.fail(
                payload.request_id, payload.error_code, payload.error_message
            )
        else:
            entregado = ai_relay.resolve(
                payload.request_id, payload.text or "", payload.partial
            )
        return JSONResponse(
            status_code=200,
            content={"delivered": entregado, "pending": ai_relay.pending_count()},
        )
    except Exception as exc:
        status_code, body = error_payload(exc)
        return JSONResponse(status_code=status_code, content=body)


@router.post("/ai/local/task-result")
async def local_task_result(
    payload: AiTaskResultModel, current_user: ClerkUser = Depends(verify_clerk_session)
):
    """El navegador informa del texto con el que respondió a una tarea local.

    No sirve para hablar —eso ya lo hizo el navegador— sino para que el backend
    limpie el texto y lo guarde en el historial de la conversación.
    """
    try:
        clean = await record_local_task(
            payload.message, payload.response, current_user.user_id
        )
        return JSONResponse(status_code=200, content={"message": clean})
    except Exception as exc:
        status_code, body = error_payload(exc)
        return JSONResponse(status_code=status_code, content=body)


@router.get("/ai/memory/permanent/entries")
async def list_memories(current_user: ClerkUser = Depends(verify_clerk_session)):
    return [
        {k: row[k] for k in ("id", "text", "category", "viewer", "active") if k in row}
        for row in await long_memory.entries(current_user.user_id)
    ]


class MemoryChange(BaseModel):
    text: str | None = None
    active: bool | None = None


@router.patch("/ai/memory/permanent/entries/{entry_id}")
async def update_memory(
    entry_id: str,
    payload: MemoryChange,
    current_user: ClerkUser = Depends(verify_clerk_session),
):
    changes = {}
    if payload.text is not None:
        if not long_memory.domain.safe(payload.text.strip()):
            raise HTTPException(422, "Comprueba el texto y evita datos sensibles")
        changes["text"] = payload.text.strip()
    if payload.active is not None:
        changes["active"] = payload.active
    if not changes:
        raise HTTPException(422, "Falta el cambio")
    return await _change_memory(current_user, entry_id, changes)


@router.delete("/ai/memory/permanent/entries/{entry_id}")
async def delete_memory(
    entry_id: str, current_user: ClerkUser = Depends(verify_clerk_session)
):
    return await _change_memory(current_user, entry_id, None)


async def _change_memory(current_user, entry_id, changes):
    try:
        count = await long_memory.change(current_user.user_id, entry_id, changes)
        return {"count": count}
    except KeyError:
        raise HTTPException(404, "Recuerdo no encontrado") from None
