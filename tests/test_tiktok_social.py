import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from TikTokLive.events import ConnectEvent, FollowEvent, LikeEvent, ShareEvent
from TikTokLive.proto import CommonMessageData
from TikTokLive.proto.custom_proto import ExtendedUser

from app.services import tiktok


class SocialTests(unittest.IsolatedAsyncioTestCase):
    async def listen(self, uid="alice"):
        self.enterContext(patch.object(tiktok.store, "get_tiktok", return_value="demo"))
        client = self.enterContext(patch.object(tiktok, "StudioClient")).return_value
        listeners = {}
        client.add_listener.side_effect = listeners.__setitem__
        client.disconnect = AsyncMock()
        ready = asyncio.Event()

        async def start():
            listeners[ConnectEvent](ConnectEvent("demo", 1))
            ready.set()
            return asyncio.create_task(asyncio.Event().wait())

        client.start = AsyncMock(side_effect=start)
        await tiktok.start(uid)
        self.addAsyncCleanup(tiktok.stop, uid)
        await asyncio.wait_for(ready.wait(), 1)
        return listeners

    def event(self, kind=FollowEvent, mid=1, name="Paz", **kwargs):
        return kind(
            common=CommonMessageData(msg_id=mid),
            user=ExtendedUser(nickname=name),
            **kwargs,
        )

    def setUp(self):
        self.settings = {
            "ai_provider": "gemini",
            "gemini_api_key": "fake",
            "persona_profile": {"name": "LunaAzul"},
        }
        for module in (
            "services.client_settings",
            "services.gemini",
            "core.use_cases.eventsub_use_case",
        ):
            self.enterContext(
                patch(
                    f"app.{module}.load_effective_settings", return_value=self.settings
                )
            )
        from app.services import gemini

        self.enterContext(patch.dict(gemini._ai_client_cache, clear=True))
        for method in ("mark_activity", "generate_context", "_record_exchange"):
            self.enterContext(patch.object(gemini, method, return_value=""))
        self.enterContext(patch.object(gemini.long_memory, "enqueue"))
        adapter = self.enterContext(patch("app.adapters.gemini_adapter.GeminiAdapter"))
        self.generate = adapter.return_value.generate_text = AsyncMock(
            return_value="¡Gracias!"
        )
        self.ws = self.enterContext(
            patch("app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message")
        )

    async def send(self, *events, uid="alice"):
        listeners = await self.listen(uid)
        for event in events:
            await listeners[type(event)](event)
        return listeners

    async def test_01_follow(self):
        await self.send(self.event())
        self.generate.assert_awaited_once()

    async def test_02_name(self):
        await self.send(self.event())
        self.assertIn("Paz", self.generate.await_args.args[0])

    async def test_03_persona(self):
        await self.send(self.event())
        self.assertIn("LunaAzul", self.generate.await_args.args[1])
        payload, uid = self.ws.await_args.args
        self.assertEqual(
            (uid, payload["metadata"]["source"], payload["text"]),
            ("alice", "tiktok_follow", "¡Gracias!"),
        )

    async def test_04_anonymous(self):
        await self.send(FollowEvent())
        self.assertIn("quien", self.generate.await_args.args[0])

    async def test_05_duplicate(self):
        await self.send(self.event(), self.event())
        self.generate.assert_awaited_once()

    async def test_06_wait(self):
        await self.send(self.event(), self.event(mid=2))
        self.generate.assert_awaited_once()

    async def test_07_resume(self):
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 9, 10]):
            await self.send(self.event(), self.event(mid=2), self.event(mid=3))
        self.assertEqual(self.generate.await_count, 2)

    async def test_08_like(self):
        self.assertIn(LikeEvent, await self.listen())

    async def test_09_sum(self):
        await self.send(
            self.event(LikeEvent, count=400), self.event(LikeEvent, 2, count=600)
        )
        self.assertIn("1000", self.generate.await_args.args[0])

    async def test_10_below(self):
        await self.send(self.event(LikeEvent, count=999))
        self.generate.assert_not_awaited()

    async def test_11_first(self):
        await self.send(self.event(LikeEvent, count=1000))
        payload = self.ws.await_args.args[0]
        self.assertEqual(payload["metadata"]["source"], "tiktok_like")
        self.assertIn("1000 likes", payload["metadata"]["message"])
        self.assertIn("LunaAzul", self.generate.await_args.args[1])

    async def test_12_multiples(self):
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 60]):
            await self.send(
                self.event(LikeEvent, count=1000), self.event(LikeEvent, 2, count=1010)
            )
        self.assertEqual(self.generate.await_count, 2)
        self.assertIn("2000 likes", self.generate.await_args.args[0])

    async def test_13_once(self):
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 80, 100]):
            await self.send(
                self.event(LikeEvent, count=1000),
                self.event(LikeEvent, count=1000),
                self.event(LikeEvent, 2, count=1),
            )
        self.generate.assert_awaited_once()

    async def test_14_wait(self):
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 59, 60]):
            await self.send(*(self.event(LikeEvent, i, count=1000) for i in (1, 2, 3)))
        self.assertEqual(self.generate.await_count, 2)
        self.assertIn("3000 likes", self.generate.await_args.args[0])

    async def test_15_reset(self):
        await self.send(self.event(LikeEvent, count=999))
        await tiktok.stop("alice")
        await self.send(self.event(LikeEvent, 2, count=1))
        self.generate.assert_not_awaited()

    async def test_16_share(self):
        self.assertIn(ShareEvent, await self.listen())

    async def test_17_share_name(self):
        await self.send(self.event(ShareEvent))
        self.assertIn("Paz", self.generate.await_args.args[0])
        self.assertIn("compartir", self.generate.await_args.args[0])
        self.assertEqual(
            self.ws.await_args.args[0]["metadata"]["source"], "tiktok_share"
        )

    async def test_18_share_anonymous(self):
        await self.send(ShareEvent())
        self.assertIn("quien acaba de compartir", self.generate.await_args.args[0])

    async def test_19_share_duplicate(self):
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 16]):
            await self.send(self.event(ShareEvent), self.event(ShareEvent))
        self.generate.assert_awaited_once()

    async def test_20_share_wait(self):
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 14, 15]):
            await self.send(
                *(self.event(ShareEvent, i, name=str(i)) for i in (1, 2, 3))
            )
        self.assertEqual(self.generate.await_count, 2)
        self.assertIn("3", self.generate.await_args.args[0])

    async def test_21_preferences(self):
        for flag in ("events", "voice_replies"):
            self.settings["feature_flags"] = {flag: False}
            await self.send(
                self.event(), self.event(LikeEvent, count=1000), self.event(ShareEvent)
            )
            await tiktok.stop("alice")
        self.generate.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_22_isolation(self):
        await self.send(self.event(), self.event(LikeEvent, count=900))
        await self.send(self.event(), self.event(LikeEvent, count=100), uid="bob")
        self.assertEqual([c.args[1] for c in self.ws.await_args_list], ["alice", "bob"])

    async def test_23_disconnect(self):
        listeners = await self.listen()
        await tiktok.stop("alice")
        for event in [
            self.event(),
            self.event(LikeEvent, count=1000),
            self.event(ShareEvent),
        ]:
            await listeners[type(event)](event)
        self.generate.assert_not_awaited()
