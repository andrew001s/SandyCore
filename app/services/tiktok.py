import asyncio
import logging
import math
from weakref import WeakValueDictionary

from TikTokLive import TikTokLiveClient
from TikTokLive.client.errors import UserNotFoundError, UserOfflineError
from TikTokLive.events import (
    BarrageEvent,
    CommentEvent,
    ConnectEvent,
    FollowEvent,
    GiftEvent,
    LikeEvent,
    LiveEndEvent,
    ShareEvent,
    SubNotifyEvent,
)

from app.services.storage import supabase_store as store
from app.services.tiktok_bursts import SubscriptionBatch, Windows
from app.services.tiktok_chat import Chat
from app.services.tiktok_gifts import Gift, Gifts
from app.services.tiktok_social import Social
from app.services.tiktok_subscriptions import Subscriptions

_locks = WeakValueDictionary()
_tasks: dict[str, asyncio.Task] = {}
_states: dict[str, str] = {}


class ReactionQueue:
    def __init__(self):
        self.active = False
        self.waiting = []

    async def submit(self, priority, action, *args):
        self.waiting.append((priority, action, args, asyncio.get_running_loop().time()))
        self.waiting.sort(key=lambda job: job[0], reverse=True)
        del self.waiting[5:]
        if self.active:
            return
        self.active = True
        try:
            while self.waiting:
                priority, action, args, created = self.waiting.pop(0)
                if priority <= 8 and asyncio.get_running_loop().time() - created > 30:
                    continue
                try:
                    await action(*args)
                except Exception as exc:  # noqa: BLE001 - aislar fallos sin registrar el mensaje
                    logging.getLogger(__name__).warning(
                        "TikTok: falló una reacción (%s)", type(exc).__name__
                    )
        finally:
            self.active = False


class StudioClient(TikTokLiveClient):
    def add_listener(self, event, f):
        # Recoger la ráfaga antes de que pyee cree una tarea por mensaje.
        if event in (FollowEvent, ShareEvent, LikeEvent):
            return super().add_listener(event, lambda raw: self.social.offer(raw, f))
        if event is SubNotifyEvent:
            return super().add_listener(
                event, lambda raw: self.windows.subscription(raw, f)
            )
        if event is GiftEvent:
            return super().add_listener(event, lambda raw: self.windows.gift(raw, f))
        return super().add_listener(event, f)

    async def close(self) -> None:
        # En 7.0.1 close() también cancela tareas de otros usuarios del bucle.
        # disconnect ya se encarga del socket; solo queda la sesión HTTP.
        await self.web.close()


def status(uid: str) -> str:
    return _states.get(uid, "linked")


async def _listen(uid: str, name: str, monitor):
    client = None
    social = None
    windows = None
    accepting = True
    joined = False
    pending: set[asyncio.Task] = set()

    def ended(_):
        if accepting:
            monitor.ended = True
            monitor.room = None
            _states[uid] = "offline"

    def connected(event):
        nonlocal joined
        if not accepting:
            return
        if monitor.room == event.room_id and event.room_id:
            social.likes = monitor.likes
            social.last_reaction.update(monitor.cooldowns)
            for handler, recent in zip(handlers, monitor.history, strict=False):
                handler.recent.extend(recent)
        joined = True
        monitor.ended = False
        monitor.room = event.room_id
        monitor.attempt = 0
        _states[uid] = "connected"

    try:
        client = StudioClient(unique_id=f"@{name}")
        client.add_listener(ConnectEvent, connected)
        client.add_listener(LiveEndEvent, ended)
        reactions = ReactionQueue()
        social = Social(uid, reactions.submit)
        client.social = social
        subscriptions = Subscriptions(uid)
        chat = Chat(uid)
        gifts = Gifts(uid)
        windows = Windows(gifts)
        client.windows = windows
        handlers = (social, chat, gifts, subscriptions, windows)

        async def on_event(event):
            if not accepting:
                return
            task = asyncio.current_task()
            pending.add(task)
            try:
                if isinstance(event, SubscriptionBatch):
                    message = f"Agradece colectivamente {event.count} suscripciones de TikTok sin inventar nombres"
                    await reactions.submit(
                        11,
                        subscriptions.react,
                        event.first,
                        message,
                        1.0,
                        "tiktok_subscription_batch",
                    )
                    return
                if isinstance(event, CommentEvent):
                    handler = chat
                elif isinstance(event, (GiftEvent, Gift)):
                    await reactions.submit(9, gifts.receive, event)
                    return
                elif isinstance(event, (SubNotifyEvent, BarrageEvent)):
                    await reactions.submit(
                        11 if isinstance(event, BarrageEvent) else 10,
                        subscriptions.receive,
                        event,
                    )
                    return
                else:
                    handler = social
                await handler.receive(event)
            except Exception as error:  # noqa: BLE001 - aislar cada evento del resto del directo
                # No exponer eventos ni credenciales en los errores del proveedor.
                logging.getLogger(__name__).warning(
                    "TikTok: evento no procesado (%s)", type(error).__name__
                )

            finally:
                pending.discard(task)

        client.add_listener(BarrageEvent, on_event)
        client.add_listener(SubNotifyEvent, on_event)
        client.add_listener(FollowEvent, on_event)
        client.add_listener(LikeEvent, on_event)
        client.add_listener(ShareEvent, on_event)
        client.add_listener(CommentEvent, on_event)
        client.add_listener(GiftEvent, on_event)
        # connect() intenta limpiar todo el bucle al cancelarse, incluido FastAPI.
        stream = await client.start()
        try:
            await stream
        except asyncio.CancelledError:
            # El socket puede cancelarse sin que se haya detenido el supervisor.
            if asyncio.current_task().cancelling():
                raise
        _states[uid] = "offline" if monitor.ended else "error"
    except UserNotFoundError:
        _states[uid] = "error"
        monitor.failed = True
    except UserOfflineError:
        monitor.ended = False
        _states[uid] = "offline"
    except Exception:  # noqa: BLE001 - el SDK no debe interrumpir las otras plataformas
        _states[uid] = "error"
    finally:
        accepting = False
        if windows:
            for timer in windows.timers.values():
                timer.cancel()
            windows.items.clear()
            windows.timers.clear()
        if joined and monitor.room and _states.get(uid) == "error":
            monitor.likes = social.likes
            monitor.cooldowns = social.last_reaction
            monitor.history = [handler.recent for handler in handlers]
        if social:
            for timer in social.timers.values():
                timer.cancel()
            pending.update(social.flushing)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        try:
            if client is not None:
                await client.disconnect(close_client=True)
        except asyncio.CancelledError:
            # El SDK puede volver a esperar la tarea cancelada antes de cerrar HTTP.
            if client is not None:
                await client.close()
            if asyncio.current_task().cancelling():
                raise
        except Exception:  # noqa: BLE001 - aislar los fallos de cierre del SDK
            _states[uid] = "error"


class Monitor:
    def __init__(self):
        self.history = []
        self.cooldowns = {}
        self.likes = 0
        self.ended = False
        self.room = None
        self.wake = None
        self.deadline = None
        self.failed = False
        self.attempt = 0

    def delay(self, uid):
        if status(uid) == "offline":
            self.attempt = 0
            return 60
        self.attempt += 1
        return (5, 10, 20, 40, 60)[self.attempt - 1] if self.attempt <= 5 else 300


_monitors: dict[str, Monitor] = {}


async def _supervise(uid, name):
    monitor = _monitors[uid] = Monitor()
    try:
        while True:
            _states[uid] = "connecting"
            await _listen(uid, name, monitor)
            wake = monitor.wake = asyncio.Event()
            timer = None
            if not monitor.failed:
                loop = asyncio.get_running_loop()
                delay = monitor.delay(uid)
                monitor.deadline = loop.time() + delay
                timer = loop.call_later(delay, wake.set)
            try:
                await wake.wait()
            finally:
                if timer:
                    timer.cancel()
                monitor.deadline = monitor.wake = None
                monitor.failed = False
    finally:
        _monitors.pop(uid, None)
        _tasks.pop(uid, None)


def retry(uid):
    monitor = _monitors.get(uid)
    if not monitor or not monitor.wake or monitor.wake.is_set():
        return False
    monitor.wake.set()
    return True


def supervision(uid):
    monitor = _monitors.get(uid)
    if not monitor:
        return None
    remaining = None
    if monitor.deadline is not None:
        remaining = max(
            0, math.ceil(monitor.deadline - asyncio.get_running_loop().time())
        )
    if monitor.failed:
        phase = "failed"
    elif status(uid) == "offline":
        phase = "ended" if monitor.ended else "waiting"
    elif status(uid) == "error":
        phase = "recovering" if monitor.attempt > 5 else "retrying"
    else:
        phase = "live" if status(uid) == "connected" else "connecting"
    return {"phase": phase, "attempt": monitor.attempt, "retry_after": remaining}


async def start(uid: str) -> bool:
    async with _locks.setdefault(uid, asyncio.Lock()):
        if uid in _tasks:
            return True
        name = await store.get_tiktok(uid)
        if not name:
            return False
        _states[uid] = "connecting"
        _tasks[uid] = asyncio.create_task(_supervise(uid, name))
        return True


async def _stop(uid: str):
    task = _tasks.pop(uid, None)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _states.pop(uid, None)


async def stop(uid: str):
    async with _locks.setdefault(uid, asyncio.Lock()):
        await _stop(uid)


async def shutdown():
    await asyncio.gather(*(stop(uid) for uid in list(_tasks)))


async def configure(uid: str, name: str | None):
    async with _locks.setdefault(uid, asyncio.Lock()):
        if name is None:
            await store.delete_tiktok(uid)
        else:
            await store.save_tiktok(uid, name)
        from app.services.twitch.lifecycle import is_running

        running = uid in _tasks or is_running(uid)
        await _stop(uid)
        if name and running:
            _states[uid] = "connecting"
            _tasks[uid] = asyncio.create_task(_supervise(uid, name))
