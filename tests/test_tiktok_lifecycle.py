import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyee.asyncio import AsyncIOEventEmitter
from TikTokLive.client.errors import UserNotFoundError, UserOfflineError
from TikTokLive.events import (
    CommentEvent,
    ConnectEvent,
    GiftEvent,
    LikeEvent,
    LiveEndEvent,
    LivePauseEvent,
    LiveUnpauseEvent,
)

from app.services import tiktok
from app.services.tiktok import StudioClient


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.loop = asyncio.get_running_loop()
        self.now = self.loop.time()
        self.enterContext(patch.object(self.loop, "time", lambda: self.now))
        self.channel = self.enterContext(
            patch.object(tiktok.store, "get_tiktok", return_value="demo")
        )
        for op in ("delete_tiktok", "save_tiktok"):
            self.enterContext(patch.object(tiktok.store, op, AsyncMock()))
        self.clients = []
        self.plan = []
        self.enterContext(patch.object(tiktok, "StudioClient", side_effect=self.client))
        self.addAsyncCleanup(tiktok.shutdown)

    def client(self, unique_id):
        listeners = {}

        async def start():
            result = self.plan.pop(0) if self.plan else 1
            if isinstance(result, Exception):
                raise result
            listeners[ConnectEvent](ConnectEvent("demo", result))
            return client.stream

        client = SimpleNamespace(
            name=unique_id,
            events=listeners,
            add_listener=listeners.__setitem__,
            start=start,
            stream=self.loop.create_future(),
            disconnect=AsyncMock(),
            close=AsyncMock(),
        )
        self.clients.append(client)
        return client

    async def advance(self, seconds=0):
        self.now += seconds
        for _ in range(16):
            await asyncio.sleep(0)

    async def begin(self, *plan):
        self.plan = list(plan)
        await tiktok.start("a")
        await self.advance()

    async def drop(self):
        self.clients[-1].stream.set_result(None)
        await self.advance()

    async def test_01_linked(self):
        await self.begin()
        self.assertEqual(self.clients[0].name, "@demo")

    async def test_02_unlinked(self):
        self.channel.return_value = None
        await self.begin()
        self.assertFalse(self.clients)

    async def test_03_live(self):
        await self.begin()
        self.assertEqual(tiktok.status("a"), "connected")

    async def test_04_offline(self):
        await self.begin(UserOfflineError())
        self.assertEqual(tiktok.status("a"), "offline")

    async def test_05_wait(self):
        await self.begin(UserOfflineError())
        await self.advance(59)
        self.assertEqual(len(self.clients), 1)
        await self.advance(1)
        self.assertEqual(len(self.clients), 2)

    async def test_06_later(self):
        await self.begin(UserOfflineError())
        await self.advance(60)
        self.assertEqual(tiktok.status("a"), "connected")

    async def test_07_handlers(self):
        await self.begin(UserOfflineError())
        await self.advance(60)
        self.assertTrue(
            {CommentEvent, GiftEvent, LikeEvent} <= self.clients[-1].events.keys()
        )

    async def test_08_unique(self):
        await asyncio.gather(tiktok.start("a"), tiktok.start("a"))
        await self.advance()
        self.assertEqual(len(self.clients), 1)

    async def test_09_accounts(self):
        await self.begin(UserOfflineError())
        await tiktok.start("b")
        await self.advance()
        self.assertEqual(tiktok.status("b"), "connected")
        self.assertEqual(tiktok.status("a"), "offline")

    async def test_10_no_chat(self):
        with patch.object(tiktok.Chat, "receive") as receive:
            await self.begin(UserOfflineError())
            await self.clients[0].events[CommentEvent](CommentEvent())
            receive.assert_not_called()

    async def test_11_disconnect(self):
        await self.begin()
        await self.drop()
        self.assertEqual(tiktok.status("a"), "error")

    async def test_12_retry(self):
        await self.begin()
        await self.drop()
        await self.advance(4)
        self.assertEqual(len(self.clients), 1)
        await self.advance(1)
        self.assertEqual(len(self.clients), 2)

    async def test_13_backoff(self):
        await self.begin(*[ConnectionError() for _ in range(5)])
        for i, delay in enumerate((5, 10, 20, 40, 60), 1):
            await self.advance(delay - 1)
            self.assertEqual(len(self.clients), i)
            await self.advance(1)
            self.assertEqual(len(self.clients), i + 1)

    async def test_14_recovery(self):
        await self.begin(*[ConnectionError() for _ in range(7)])
        for delay in (5, 10, 20, 40, 60):
            await self.advance(delay)
        for expected in (6, 7):
            await self.advance(299)
            self.assertEqual(len(self.clients), expected)
            await self.advance(1)
            self.assertEqual(len(self.clients), expected + 1)

    async def test_15_reset(self):
        await self.begin(ConnectionError())
        await self.advance(5)
        await self.drop()
        await self.advance(5)
        self.assertEqual(len(self.clients), 3)

    async def test_16_wait_again(self):
        await self.begin(1, UserOfflineError())
        await self.drop()
        await self.advance(5)
        await self.advance(59)
        self.assertEqual(len(self.clients), 2)
        await self.advance(1)
        self.assertEqual(len(self.clients), 3)

    async def test_17_terminal(self):
        await self.begin(UserNotFoundError("demo"))
        await self.advance(600)
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(tiktok.status("a"), "error")

    async def test_18_room(self):
        await self.begin(42, 42)
        await self.drop()
        await self.advance(5)
        self.assertEqual(tiktok._monitors["a"].room, 42)

    async def test_19_likes(self):
        await self.begin()
        self.clients[0].social.likes = 99
        self.plan = [ConnectionError(), 1]
        await self.drop()
        await self.advance(5)
        await self.advance(10)
        self.assertEqual(self.clients[-1].social.likes, 99)

    async def test_20_history(self):
        await self.begin()
        social = self.clients[0].social
        social.last_reaction[LikeEvent] = self.now
        social.recent.append(47)
        await self.drop()
        await self.advance(5)
        new = self.clients[-1].social
        self.assertEqual(new.last_reaction, social.last_reaction)
        self.assertIn(47, new.recent)

    async def test_21_pending(self):
        await self.begin()
        with patch.object(
            tiktok.Chat, "receive", side_effect=asyncio.Event().wait
        ) as receive:

            async def block(event):
                await asyncio.Event().wait()

            receive.side_effect = block
            job = asyncio.create_task(
                self.clients[0].events[CommentEvent](CommentEvent())
            )
            await self.advance()
            await self.drop()
            self.assertTrue(job.cancelled())

    async def test_22_isolation(self):
        others = [
            asyncio.create_task(asyncio.sleep(90), name=p)
            for p in ("twitch", "kick", "youtube")
        ]
        for task in others:
            self.addCleanup(task.cancel)
        await self.begin()
        await self.drop()
        await self.advance(5)
        self.assertFalse(any(task.done() for task in others))

    async def test_23_end(self):
        await self.begin()
        self.clients[0].events[LiveEndEvent](LiveEndEvent())
        await self.drop()
        await self.advance(5)
        self.assertEqual(tiktok.status("a"), "offline")
        self.assertEqual(len(self.clients), 1)
        await self.advance(55)
        self.assertEqual(len(self.clients), 2)

    async def test_24_pause(self):
        client = StudioClient.__new__(StudioClient)
        AsyncIOEventEmitter.__init__(client)
        stream = self.loop.create_future()
        with (
            patch.object(tiktok, "StudioClient", return_value=client),
            patch.object(client, "start", return_value=stream),
            patch.object(client, "disconnect", AsyncMock()),
            patch.object(tiktok.Chat, "receive") as receive,
        ):
            await self.begin()
            client.emit(ConnectEvent.get_type(), ConnectEvent("demo", 1))
            client.emit(LivePauseEvent.get_type(), LivePauseEvent())
            await self.advance(90)
            self.assertEqual(tiktok.status("a"), "connected")
            client.emit(LiveUnpauseEvent.get_type(), LiveUnpauseEvent())
            comment = CommentEvent()
            client.emit(CommentEvent.get_type(), comment)
            await self.advance()
            receive.assert_awaited_once_with(comment)
            client.emit(LiveEndEvent.get_type(), LiveEndEvent())
            self.assertEqual(tiktok.status("a"), "offline")
            await tiktok.stop("a")

    async def test_25_new_room(self):
        await self.begin(10, 11)
        self.clients[0].social.likes = 800
        await self.drop()
        await self.advance(5)
        self.assertEqual(self.clients[-1].social.likes, 0)

    async def test_26_stop(self):
        await self.begin(ConnectionError())
        await tiktok.stop("a")
        await self.advance(300)
        self.assertEqual(len(self.clients), 1)

    async def test_27_unlink(self):
        await self.begin(UserOfflineError())
        await tiktok.configure("a", None)
        await self.advance(60)
        self.assertEqual(len(self.clients), 1)

    async def test_28_change(self):
        await self.begin()
        await tiktok.configure("a", "other")
        await self.advance()
        self.assertEqual(self.clients[-1].name, "@other")
        self.assertTrue(self.clients[0].stream.cancelled())

    async def test_29_cleanup(self):
        await self.begin()
        client = self.clients[0]
        timer = self.loop.call_later(60, lambda: None)
        client.social.timers[LikeEvent] = timer
        await tiktok.stop("a")
        client.disconnect.assert_awaited_once_with(close_client=True)
        self.assertTrue(timer.cancelled())
        self.assertNotIn("a", tiktok._monitors)
        self.assertNotIn("a", tiktok._tasks)

    async def test_30_authenticated_retry(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        from app.controllers.http.tiktok_router import (
            ClerkUser,
            router,
            verify_clerk_session,
        )

        app = FastAPI()
        app.include_router(router)
        await self.begin(ConnectionError())
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as api:
            self.assertEqual((await api.post("/tiktok/retry")).status_code, 401)
            self.assertEqual((await api.get("/tiktok/supervision")).status_code, 401)
            self.assertEqual(
                tiktok.supervision("a"),
                {"phase": "retrying", "attempt": 1, "retry_after": 5},
            )
            app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
                "b", None, {}
            )
            self.assertFalse(
                (await api.post("/tiktok/retry?user_id=a")).json()["accepted"]
            )
            app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
                "a", None, {}
            )
            self.assertEqual(
                (await api.get("/tiktok/supervision?user_id=b")).json(),
                tiktok.supervision("a"),
            )
            self.assertTrue((await api.post("/tiktok/retry")).json()["accepted"])
            await self.advance()
            self.assertFalse((await api.post("/tiktok/retry")).json()["accepted"])
            await self.advance(5)
            self.assertEqual(len(self.clients), 2)
            self.assertEqual(tiktok.supervision("a")["phase"], "live")

    async def test_socket_cancelled_without_stop(self):
        await self.begin()
        client = self.clients[0]
        client.disconnect.side_effect = asyncio.CancelledError()
        client.stream.cancel()
        await self.advance()
        self.assertEqual(tiktok.supervision("a")["phase"], "retrying")
        client.close.assert_awaited_once()
        await self.advance(5)
        self.assertEqual(len(self.clients), 2)
        await tiktok.stop("a")
        await self.advance(300)
        self.assertEqual(len(self.clients), 2)

    async def test_waiting_after_end(self):
        await self.begin(1, UserOfflineError())
        self.clients[0].events[LiveEndEvent](LiveEndEvent())
        await self.drop()
        self.assertEqual(tiktok.supervision("a")["phase"], "ended")
        await self.advance(60)
        self.assertEqual(tiktok.supervision("a")["phase"], "waiting")
