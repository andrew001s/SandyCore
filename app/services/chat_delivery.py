"""Entregas por cuenta y origen; no retener mensajes después de publicar."""

import asyncio
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from functools import lru_cache
from weakref import WeakValueDictionary

from app.services.client_settings import resolve_chunk_size

_locks = WeakValueDictionary()
_batches = OrderedDict()


@lru_cache(maxsize=256)
def _recent(uid, source):
    return deque(maxlen=500)


@asynccontextmanager
async def delivery(uid, source, message_id, *, recent=None):
    """Si falla o se cancela, otra entrega puede volver a intentarlo."""
    if not message_id:
        yield True
        return
    key = (uid, source, message_id)
    async with _locks.setdefault(key, asyncio.Lock()):
        ids = recent if recent is not None else _recent(uid, source)
        if message_id in ids:
            yield False
            return
        yield True
        ids.append(message_id)


def clear_batch(uid, source):
    _batches.pop((uid, source), None)


def collect(uid, source, turn, settings):
    key = (uid, source)
    batch = _batches.pop(key, [])
    if settings.get("chat_trigger_mode") != "batch":
        return [turn]
    batch.append(turn)
    if len(batch) >= resolve_chunk_size(settings):
        return batch
    _batches[key] = batch
    if len(_batches) > 256:
        _batches.popitem(last=False)
    return []
