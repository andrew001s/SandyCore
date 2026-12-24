import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from TikTokLive.events import CommentEvent, ConnectEvent, GiftEvent
from TikTokLive.proto import CommonMessageData
from TikTokLive.proto.custom_proto import ExtendedGift, ExtendedUser

from app.services import tiktok


class GiftTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_01_individual(self):
        listeners = await self.listen()
        with patch(
            "app.services.tiktok_gifts.Gifts.receive", new_callable=AsyncMock
        ) as receive:
            event = GiftEvent(gift=ExtendedGift(name="Rosa", type=0))
            await listeners[GiftEvent](event)
            receive.assert_awaited_once_with(event)

    def event(self, *, uid=42, mid=1, group=0, count=1, price=1, end=True):
        return GiftEvent(
            user=ExtendedUser(id=uid, nickname="Paz", unique_id="paz"),
            gift=ExtendedGift(
                name="Rosa", id=8, type=int(bool(group)), diamond_count=price
            ),
            common=CommonMessageData(msg_id=mid),
            group_id=group,
            repeat_end=int(end),
            repeat_count=count,
        )

    def session(self):
        from app.services.tiktok_gifts import Gifts

        return Gifts("alice")

    def test_02_viewer(self):
        self.assertEqual(self.session().accept(self.event()).viewer, "Paz")

    def test_03_item(self):
        item = self.session().accept(self.event())
        self.assertEqual((item.name, item.count), ("Rosa", 1))

    def test_04_unit_value(self):
        self.assertEqual(self.session().accept(self.event(price=99)).diamonds, 99)

    def test_05_partial(self):
        session = self.session()
        self.assertIsNone(session.accept(GiftEvent()))
        item = session.accept(GiftEvent(gift=ExtendedGift(id=7)))
        self.assertEqual(
            (item.viewer, item.name, item.count, item.diamonds),
            ("Alguien", "regalo", 1, 0),
        )

    def test_06_intermediate(self):
        self.assertIsNone(
            self.session().accept(self.event(group=9, count=6, end=False))
        )

    def test_07_final_once(self):
        session = self.session()
        items = [
            session.accept(self.event(mid=i, group=9, count=min(i, 3), end=i >= 3))
            for i in range(1, 5)
        ]
        self.assertEqual([i for i, item in enumerate(items, 1) if item], [3])

    def test_08_final_count(self):
        session = self.session()
        session.accept(self.event(group=9, mid=1, count=5, end=False))
        self.assertEqual(session.accept(self.event(group=9, mid=2, count=8)).count, 8)

    def test_09_total_value(self):
        self.assertEqual(
            self.session().accept(self.event(group=9, price=25, count=4)).diamonds, 100
        )

    def test_10_delivery_retry(self):
        session = self.session()
        self.assertIsNotNone(session.accept(self.event()))
        self.assertIsNone(session.accept(self.event()))
        self.assertIsNotNone(session.accept(self.event(mid=2)))

    def test_11_simultaneous_combos(self):
        session = self.session()
        for uid in (7, 8):
            self.assertIsNone(
                session.accept(self.event(uid=uid, group=9, end=False, mid=uid))
            )
        items = [
            session.accept(self.event(uid=uid, group=9, count=uid, mid=uid + 10))
            for uid in (8, 7)
        ]
        self.assertEqual([item.count for item in items], [8, 7])

    def studio(self, **options):
        self.enterContext(patch.object(tiktok.store, "get_custom_reward_by_id_or_title", return_value=None))
        from app.services import gemini

        settings = {
            "ai_provider": "gemini",
            "gemini_api_key": "fake",
            "persona_profile": {"name": "LunaAzul"},
            **options,
        }
        for module in (
            "services.client_settings",
            "services.gemini",
            "core.use_cases.eventsub_use_case",
        ):
            self.enterContext(
                patch(f"app.{module}.load_effective_settings", return_value=settings)
            )
        self.enterContext(patch.dict(gemini._ai_client_cache, clear=True))
        self.enterContext(patch.object(gemini, "mark_activity"))
        self.enterContext(patch.object(gemini, "generate_context", return_value=""))
        self.enterContext(patch.object(gemini, "_record_exchange"))
        adapter = self.enterContext(patch("app.adapters.gemini_adapter.GeminiAdapter"))
        self.generate = adapter.return_value.generate_text = AsyncMock(
            return_value="¡Gracias Paz por la Rosa!"
        )
        self.local = self.enterContext(
            patch(
                "app.services.ai_relay.request_completion", return_value="¡Gracias Paz!"
            )
        )
        self.ws = self.enterContext(
            patch("app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message")
        )

    async def test_12_personality(self):
        self.studio()
        await self.session().receive(self.event())
        self.generate.assert_awaited_once()
        message, instruction, _ = self.generate.await_args.args
        self.assertIn("Paz", message)
        self.assertIn("Rosa", message)
        self.assertIn("LunaAzul", instruction)
        self.assertIn("TikTok", instruction)

    async def test_13_small(self):
        self.studio()
        await self.session().receive(self.event(price=9))
        self.assertIn("30%", self.generate.await_args.args[1])

    def test_14_thresholds(self):
        for price, expected in [
            (1, 30),
            (9, 30),
            (10, 50),
            (99, 50),
            (100, 75),
            (999, 75),
            (1000, 90),
            (9999, 90),
            (10000, 100),
            (20000, 100),
        ]:
            with self.subTest(price=price):
                self.assertEqual(
                    self.session().accept(self.event(price=price)).intensity, expected
                )

    def reactions(self):
        return [
            (call.args[0], call.args[1])
            for call in self.ws.await_args_list
            if call.args[0]["type"] == "reaction"
        ]

    async def test_15_combo_intensity(self):
        self.studio()
        handler = (await self.listen())[GiftEvent]
        await handler(self.event(group=7, count=3, price=25, end=False))
        self.generate.assert_not_awaited()
        await handler(self.event(group=7, count=4, price=25, mid=2))
        await handler(self.event(group=7, count=4, price=25, mid=3))
        self.generate.assert_awaited_once()
        self.assertIn("75%", self.generate.await_args.args[1])
        self.assertEqual([p["intensity"] for p, _ in self.reactions()], [0.75])

    async def test_16_disabled_expressions(self):
        from app.domain.automatic_reactions import REACTION_EMOTIONS

        self.studio(
            automatic_reaction_mappings={
                e: '{"enabled":false}' for e in REACTION_EMOTIONS
            }
        )
        await self.session().receive(self.event(price=10000))
        [(payload, _)] = self.reactions()
        self.assertFalse(payload["reaction"])
        self.assertIsNone(payload["expression"])
        self.assertEqual(payload["intensity"], 0)
        self.assertTrue(payload["text"])

    async def test_17_gemini(self):
        self.studio()
        await (await self.listen())[GiftEvent](self.event())
        self.generate.assert_awaited_once()
        self.local.assert_not_awaited()
        self.assertEqual(self.reactions()[0][0]["text"], "¡Gracias Paz por la Rosa!")

    async def test_18_local(self):
        self.studio(ai_provider="local")
        await (await self.listen())[GiftEvent](self.event(price=1000))
        self.local.assert_awaited_once()
        self.assertEqual(self.local.await_args.args[0], "alice")
        self.assertIn("90%", self.local.await_args.kwargs["system_instruction"])
        self.generate.assert_not_awaited()
        self.assertEqual(self.reactions()[0][0]["text"], "¡Gracias Paz!")

    async def test_19_voice_event(self):
        self.studio()
        await (await self.listen())[GiftEvent](self.event())
        [(payload, uid)] = self.reactions()
        self.assertEqual(uid, "alice")
        self.assertEqual(payload["metadata"]["source"], "tiktok_gift")
        self.assertTrue(payload["metadata"]["voice_enabled"])
        self.assertEqual(payload["text"], "¡Gracias Paz por la Rosa!")

    async def test_20_chat_priority(self):
        self.studio()
        listeners = await self.listen()
        await listeners[CommentEvent](CommentEvent(content="hola"))
        await listeners[GiftEvent](self.event())
        speech = next(
            c.args[0] for c in self.ws.await_args_list if c.args[0]["type"] == "speech"
        )
        self.assertGreater(self.reactions()[0][0]["priority"], speech["priority"])

    async def test_21_rewards_off(self):
        self.studio(feature_flags={"rewards": False})
        await (await self.listen())[GiftEvent](self.event())
        self.generate.assert_not_awaited()
        self.local.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_22_voice_off(self):
        self.studio(feature_flags={"voice_replies": False}, ai_provider="local")
        await (await self.listen())[GiftEvent](self.event())
        self.local.assert_not_awaited()
        self.generate.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_23_provider_failure(self):
        self.studio()
        self.generate.side_effect = [RuntimeError("proveedor"), "Gracias de nuevo"]
        handler = (await self.listen())[GiftEvent]
        await handler(self.event())
        self.assertEqual(tiktok.status("alice"), "connected")
        await handler(self.event(mid=2))
        self.assertIn("Gracias de nuevo", [p["text"] for p, _ in self.reactions()])

    async def test_24_cancel_pending(self):
        self.studio()
        for owner in ("stop", "unlink"):
            handler = (await self.listen(owner))[GiftEvent]
            waiting = asyncio.Event()
            resume = asyncio.Event()

            async def delayed(*args, waiting=waiting, resume=resume):
                waiting.set()
                await resume.wait()
                return "Respuesta tardía"

            self.generate.side_effect = delayed
            pending = asyncio.create_task(handler(self.event()))
            await asyncio.wait_for(waiting.wait(), 1)
            if owner == "stop":
                await tiktok.stop(owner)
            else:
                with patch.object(tiktok.store, "delete_tiktok"):
                    await tiktok.configure(owner, None)
            resume.set()
            await asyncio.gather(pending, return_exceptions=True)
            await handler(self.event(mid=2))
        self.assertEqual(self.generate.await_count, 2)
        self.assertEqual(self.reactions(), [])

    async def test_25_accounts_and_platforms(self):
        self.studio()
        from app.adapters.websocket_adapter import WebsocketAdapter
        from app.core.use_cases.eventsub_use_case import EventSubUseCase

        alice = (await self.listen("alice"))[GiftEvent]
        bob = (await self.listen("bob"))[GiftEvent]
        await asyncio.gather(
            alice(self.event(group=7)),
            bob(self.event(group=7)),
            EventSubUseCase(WebsocketAdapter()).handle_events(
                "reaction", "Bits", "Gracias", user_id="alice"
            ),
        )
        self.assertCountEqual(
            [(uid, p["metadata"]["source"]) for p, uid in self.reactions()],
            [("alice", "tiktok_gift"), ("bob", "tiktok_gift"), ("alice", "eventsub")],
        )
