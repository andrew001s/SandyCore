import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from TikTokLive.events import ConnectEvent, SubNotifyEvent
from TikTokLive.proto import (
    CommonMessageData,
    GiftSource,
    MessageType,
    OldSubscribeStatus,
    RoomNotifyMessageEventTracking,
    SubscribingStatus,
)
from TikTokLive.proto.custom_proto import ExtendedUser

from app.services import tiktok


class SubscriptionTests(unittest.IsolatedAsyncioTestCase):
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

    def event(self, mid=1, **fields):
        return SubNotifyEvent(common=CommonMessageData(msg_id=mid), **fields)

    def payload(self):
        return self.ws.await_args.args[0]

    async def test_01_listener(self):
        self.assertIn(SubNotifyEvent, await self.listen())

    async def test_02_first(self):
        await self.send(
            self.event(
                message_type=MessageType.SUB_SUCCESS,
                old_subscribe_status=OldSubscribeStatus.FIRST,
            )
        )
        self.generate.assert_awaited_once()
        self.assertIn("nueva suscripción", self.generate.await_args.args[0])

    async def test_03_name(self):
        await self.send(self.event(user=ExtendedUser(nickname="Paz", unique_id="paz")))
        self.assertIn("Paz", self.generate.await_args.args[0])

    async def test_04_fallback(self):
        await self.send(self.event())
        self.assertIn("sin mencionar nombres", self.generate.await_args.args[0])

    async def test_05_personality(self):
        await self.send(self.event())
        self.assertIn("LunaAzul", self.generate.await_args.args[1])

    async def test_06_intensity(self):
        await self.send(self.event())
        self.assertEqual(self.payload()["intensity"], 0.8)
        self.assertEqual(self.payload()["metadata"]["source"], "tiktok_subscription")

    async def test_07_events(self):
        self.settings["feature_flags"] = {"events": False}
        await self.send(self.event())
        self.generate.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_08_voice_replies(self):
        self.settings["feature_flags"] = {"voice_replies": False}
        await self.send(self.event())
        self.generate.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_09_resub(self):
        await self.send(self.event(old_subscribe_status=OldSubscribeStatus.RESUB))
        self.assertIn("renovación", self.generate.await_args.args[0])

    async def test_10_months(self):
        await self.send(
            self.event(old_subscribe_status=OldSubscribeStatus.RESUB, sub_month=6)
        )
        self.assertIn("6 meses", self.generate.await_args.args[0])

    async def test_11_missing_months(self):
        await self.send(self.event(old_subscribe_status=OldSubscribeStatus.RESUB))
        self.assertIn("sin indicar antigüedad", self.generate.await_args.args[0])

    async def test_12_intensity(self):
        await self.send(self.event(old_subscribe_status=OldSubscribeStatus.RESUB))
        self.assertEqual(self.payload()["intensity"], 0.85)

    async def test_13_gift(self):
        await self.send(
            self.event(gift_source=GiftSource.USER_BUY_SPECIFIC),
            self.event(2, gift_source=GiftSource.USER_BUY_RANDOM),
        )
        self.assertEqual(self.generate.await_count, 2)
        for call in self.generate.await_args_list:
            self.assertIn("suscripción regalada", call.args[0])

    async def test_14_sender(self):
        tracking = RoomNotifyMessageEventTracking(
            gift_sub_sender_id=55, gift_sub_receiver_id=9
        )
        await self.send(
            self.event(
                user=ExtendedUser(id=55, nickname="Ana"),
                event_tracking=tracking,
                gift_source=GiftSource.USER_BUY_SPECIFIC,
            )
        )
        self.assertIn("Ana", self.generate.await_args.args[0])

    async def test_15_no_guess(self):
        tracking = RoomNotifyMessageEventTracking(
            gift_sub_sender_id=55, gift_sub_receiver_id=9
        )
        await self.send(
            self.event(
                user=ExtendedUser(id=9, nickname="Paz"),
                event_tracking=tracking,
                gift_source=GiftSource.USER_BUY_SPECIFIC,
                sub_month=5,
            )
        )
        message = self.generate.await_args.args[0]
        self.assertNotIn("Paz", message)
        self.assertNotIn("5", message)
        self.assertIn("sin indicar destinatarios ni cantidades", message)

    async def test_16_gift_intensity(self):
        await self.send(self.event(gift_source=GiftSource.USER_BUY_SPECIFIC))
        self.assertEqual(self.payload()["intensity"], 0.9)

    def batch(self, count=5, visible=True, mid=99):
        from TikTokLive.events import BarrageEvent
        from TikTokLive.proto import (
            BarrageMessageBarrageType,
            BarrageTypeSubscribeGiftParam,
        )

        raw = BarrageEvent.FromString(b"")
        raw.msg_type = BarrageMessageBarrageType.SUBSCRIBE_GIFT
        raw.common = CommonMessageData(msg_id=mid)
        raw.subscribe_gift_param = BarrageTypeSubscribeGiftParam(
            gift_sub_count=count,
            show_gift_sub_count=visible,
            gift_source=GiftSource.USER_BUY_RANDOM,
        )
        return BarrageEvent().parse(bytes(raw))

    async def test_17_batch(self):
        from TikTokLive.events import BarrageEvent

        listeners = await self.listen()
        self.assertIn(BarrageEvent, listeners)
        for event in [self.batch(5, False, 1), self.batch(0, True, 2), self.batch()]:
            await listeners[BarrageEvent](event)
        self.generate.assert_awaited_once()
        self.assertIn("5 suscripciones", self.generate.await_args.args[0])

    async def test_18_batch_intensity(self):
        from TikTokLive.events import BarrageEvent

        listeners = await self.listen()
        await listeners[BarrageEvent](self.batch())
        self.assertEqual(self.payload()["intensity"], 1.0)
        self.assertEqual(
            self.payload()["metadata"]["source"], "tiktok_subscription_batch"
        )

    async def test_19_inactive(self):
        await self.send(
            *(
                self.event(i, subscribing_status=status)
                for i, status in enumerate(
                    (
                        SubscribingStatus.CIRCLE_CANCEL,
                        SubscribingStatus.REFUND,
                        SubscribingStatus.IN_GRACE_PERIOD,
                        SubscribingStatus.NOT_IN_GRACE_PERIOD,
                    ),
                    1,
                )
            )
        )
        self.generate.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_20_notices(self):
        await self.send(
            SubNotifyEvent(),
            *(
                self.event(i, message_type=kind)
                for i, kind in enumerate(
                    (
                        MessageType.ANCHOR_REMINDER,
                        MessageType.ENTER_ROOM_EXPIRE_SOON,
                        MessageType.SUB_GOAL_COMPLETE_TO_ANCHOR,
                        MessageType.SUB_GIFTS_END_SUCCEED_ANCHOR_NOTICE,
                        MessageType.SUB_COMMON_TEXT_NOTICE,
                    ),
                    1,
                )
            ),
        )
        self.generate.assert_not_awaited()

    async def test_21_duplicate(self):
        from TikTokLive.events import BarrageEvent

        listeners = await self.listen()
        for _ in range(2):
            await listeners[SubNotifyEvent](self.event())
            await listeners[BarrageEvent](self.batch())
        self.assertEqual(self.generate.await_count, 2)
        self.assertEqual(self.ws.await_count, 2)

    async def test_22_no_cooldown(self):
        await self.send(self.event(1), self.event(2), self.event(3))
        self.assertEqual(self.ws.await_count, 3)

    async def test_23_owners(self):
        await self.send(self.event(), uid="alice")
        await self.send(self.event(), uid="bob")
        self.assertEqual(
            [call.args[1] for call in self.ws.await_args_list], ["alice", "bob"]
        )

    async def test_24_disconnect(self):
        from TikTokLive.events import BarrageEvent

        listeners = await self.listen()
        await tiktok.stop("alice")
        await listeners[SubNotifyEvent](self.event())
        await listeners[BarrageEvent](self.batch())
        self.generate.assert_not_awaited()
        self.ws.assert_not_awaited()
