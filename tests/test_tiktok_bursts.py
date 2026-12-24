import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from pyee.asyncio import AsyncIOEventEmitter
from TikTokLive.events import (
    FollowEvent,
    GiftEvent,
    LikeEvent,
    ShareEvent,
    SubNotifyEvent,
)
from TikTokLive.proto import CommonMessageData
from TikTokLive.proto.custom_proto import ExtendedGift, ExtendedUser

from app.services import client_settings, gemini, tiktok


class Bursts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 100.0
        loop = asyncio.get_running_loop()
        self.enterContext(patch.object(loop, "time", lambda: self.now))
        self.enterContext(
            patch("app.services.tiktok_social.monotonic", lambda: self.now)
        )
        self.settings = {"tiktok_social": {}}
        self.enterContext(
            patch.object(
                client_settings, "load_effective_settings", return_value=self.settings
            )
        )
        self.enterContext(
            patch(
                "app.core.use_cases.eventsub_use_case.load_effective_settings",
                return_value=self.settings,
            )
        )
        self.enterContext(
            patch.object(tiktok.store, "get_tiktok", return_value="canal")
        )
        self.enterContext(
            patch.object(
                tiktok.store, "get_custom_reward_by_id_or_title", return_value=None
            )
        )
        self.events = self.enterContext(
            patch.object(gemini, "response_gemini_events", return_value="Gracias")
        )
        self.rewards = self.enterContext(
            patch.object(gemini, "response_gemini_rewards", return_value="Gracias")
        )
        self.ws = self.enterContext(
            patch("app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message")
        )

        def offline(client, **kwargs):
            AsyncIOEventEmitter.__init__(client)

        async def start(client):
            self.latest = client
            return asyncio.create_task(asyncio.Event().wait())

        self.enterContext(patch.object(tiktok.TikTokLiveClient, "__init__", offline))
        self.enterContext(patch.object(tiktok.StudioClient, "start", start))
        self.enterContext(patch.object(tiktok.StudioClient, "disconnect", AsyncMock()))
        self.client = await self.listen("alice")

    async def listen(self, uid):
        await tiktok.start(uid)
        self.addAsyncCleanup(tiktok.stop, uid)
        await self.advance()
        return self.latest

    async def advance(self, seconds=0):
        self.now += seconds
        for _ in range(8):
            await asyncio.sleep(0)

    def emit(self, kind, mid, client=None, **kwargs):
        event = kind(
            common=CommonMessageData(msg_id=mid),
            user=ExtendedUser(id=mid, nickname=f"Ana{mid}"),
            **kwargs,
        )
        (client or self.client).emit(kind.get_type(), event)

    @property
    def messages(self):
        return [call.args[0] for call in self.events.await_args_list]

    async def test_01_first(self):
        self.emit(FollowEvent, 1)
        await self.advance()
        self.assertIn("Ana1", self.messages[0])

    async def test_02_accumulate(self):
        for mid in range(1, 51):
            self.emit(FollowEvent, mid)
        await self.advance()
        await self.advance(9)
        self.events.assert_awaited_once()

    async def test_03_collective(self):
        for mid in range(1, 51):
            self.emit(FollowEvent, mid)
        await self.advance()
        await self.advance(10)
        self.assertEqual(len(self.messages), 2)
        self.assertIn("49 seguidores", self.messages[1])

    async def test_04_exclude_first(self):
        for i in range(1, 4):
            self.emit(FollowEvent, i)
        await self.advance()
        await self.advance(10)
        self.assertNotIn("Ana1", self.messages[-1])
        self.assertIn("2 seguidores", self.messages[-1])

    async def test_05_shares(self):
        for i in range(1, 5):
            self.emit(FollowEvent, i)
            self.emit(ShareEvent, i)
        await self.advance()
        await self.advance(10)
        self.assertIn("3 seguidores", self.messages[-1])
        await self.advance(5)
        self.assertIn("3 compartidos", self.messages[-1])
        self.assertEqual(len(self.messages), 4)

    async def test_06_custom(self):
        self.settings["tiktok_social"]["share"] = {"cooldown": 30}
        self.emit(ShareEvent, 1)
        await self.advance()
        await self.advance(12)
        self.emit(ShareEvent, 2)
        await self.advance()
        await self.advance(17)
        self.events.assert_awaited_once()
        await self.advance(1)
        self.assertEqual(len(self.messages), 2)

    async def test_07_duplicate(self):
        for mid in (1, 2, 2, 3):
            self.emit(FollowEvent, mid)
        await self.advance()
        await self.advance(10)
        self.assertIn("2 seguidores", self.messages[-1])

    async def test_08_custom_prompt(self):
        self.settings["tiktok_social"]["follow"] = {"prompt": "Canta para {usuario}"}
        for mid in (1, 2, 3):
            self.emit(FollowEvent, mid)
        await self.advance()
        await self.advance(10)
        self.assertIn("Canta para", self.messages[-1])
        self.assertNotIn("{usuario}", self.messages[-1])

    async def test_09_likes(self):
        self.emit(LikeEvent, 1, count=1000)
        await self.advance()
        self.assertIn("1000 likes", self.messages[0])

    async def test_10_more(self):
        for mid in range(1, 6):
            self.emit(LikeEvent, mid, count=1000)
        await self.advance()
        await self.advance(59)
        self.events.assert_awaited_once()

    async def test_11_latest(self):
        for mid in range(1, 6):
            self.emit(LikeEvent, mid, count=1000)
        await self.advance()
        await self.advance(60)
        self.assertEqual(len(self.messages), 2)
        self.assertIn("5000 likes", self.messages[-1])

    async def test_12_milestone(self):
        self.settings["tiktok_social"]["like"] = {
            "milestone": 250,
            "cooldown": 10,
            "prompt": "Vamos a {siguiente_meta}",
        }
        for i in range(1, 4):
            self.emit(LikeEvent, i, count=250)
        await self.advance()
        await self.advance(10)
        self.assertIn("750 likes", self.messages[-1])
        self.assertIn("Vamos a 1000", self.messages[-1])

    async def test_13_once(self):
        for i in range(1, 3):
            self.emit(LikeEvent, i, count=1000)
        await self.advance()
        await self.advance(60)
        self.emit(LikeEvent, 2, count=1000)
        self.emit(LikeEvent, 3, count=1)
        await self.advance()
        await self.advance(60)
        self.assertEqual(len(self.messages), 2)

    def gift(self, i, *, count=1, price=2, group=0, end=True):
        self.emit(
            GiftEvent,
            i,
            gift=ExtendedGift(
                id=9, name="Rosa", diamond_count=price, type=int(bool(group))
            ),
            repeat_count=count,
            group_id=group,
            repeat_end=int(end),
        )

    @property
    def sources(self):
        return [call.args[0]["metadata"]["source"] for call in self.ws.await_args_list]

    async def test_14_individual(self):
        for i in range(1, 5):
            self.gift(i)
        await self.advance()
        await self.advance(4)
        self.rewards.assert_not_awaited()
        await self.advance(1)
        self.assertEqual(self.rewards.await_count, 4)
        self.assertIn("Ana4", self.rewards.await_args.args[0])

    async def test_15_five(self):
        for i in range(1, 6):
            self.gift(i)
        await self.advance()
        self.rewards.assert_not_awaited()
        await self.advance(5)
        self.rewards.assert_awaited_once()
        self.assertIn("grupo", self.rewards.await_args.args[2])

    async def test_16_combo(self):
        self.gift(1, count=2, group=8, end=False)
        self.gift(1, count=4, group=8)
        self.gift(1, count=4, group=8)
        for i in (2, 3, 4):
            self.gift(i)
        await self.advance(5)
        self.assertEqual(self.rewards.await_count, 4)

    async def test_17_total(self):
        import json

        for i in range(1, 11):
            self.gift(i, count=2, price=5)
        await self.advance(5)
        self.rewards.assert_awaited_once()
        self.assertEqual(json.loads(self.rewards.await_args.args[0])["cantidad"], 20)
        self.assertEqual(self.ws.await_args.args[0]["intensity"], 0.75)

    async def test_18_subscriptions(self):
        for i in range(1, 4):
            self.emit(SubNotifyEvent, i)
        await self.advance()
        self.events.assert_not_awaited()
        await self.advance(5)
        self.events.assert_awaited_once()
        self.assertIn("3 suscripciones", self.messages[0])

    async def test_19_distinct_batches(self):
        from TikTokLive.events import BarrageEvent
        from TikTokLive.proto import (
            BarrageMessageBarrageType,
            BarrageTypeSubscribeGiftParam,
            MessageType,
        )

        self.emit(
            BarrageEvent,
            80,
            msg_type=BarrageMessageBarrageType.SUBSCRIBE_GIFT,
            subscribe_gift_param=BarrageTypeSubscribeGiftParam(
                gift_sub_count=7, show_gift_sub_count=True
            ),
        )
        self.emit(SubNotifyEvent, 10, message_type=MessageType.ANCHOR_REMINDER)
        for i in (1, 2, 2):
            self.emit(SubNotifyEvent, i)
        await self.advance()
        self.assertIn("7 suscripciones", self.messages[0])
        await self.advance(5)
        self.assertEqual(
            self.sources,
            ["tiktok_subscription_batch", "tiktok_subscription", "tiktok_subscription"],
        )

    async def test_20_sources(self):
        for mid in range(1, 9):
            self.gift(mid)
            self.emit(SubNotifyEvent, mid)
        await self.advance(5)
        self.assertCountEqual(
            self.sources, ["tiktok_subscription_batch", "tiktok_gift"]
        )
        self.assertIn("8 suscripciones", self.messages[0])

    async def block(self):
        gate = asyncio.Event()

        async def delayed(*args):
            await gate.wait()
            return "Gracias"

        self.events.side_effect = delayed
        self.emit(FollowEvent, 1)
        await self.advance()
        self.events.assert_awaited_once()
        return gate

    async def test_21_serial(self):
        gate = await self.block()
        self.emit(ShareEvent, 2)
        self.gift(3)
        self.emit(SubNotifyEvent, 4)
        await self.advance(5)
        self.events.assert_awaited_once()
        self.rewards.assert_not_awaited()
        gate.set()
        await self.advance()
        self.assertEqual(len(self.sources), 4)

    async def test_22_before_ai(self):
        for i in range(1, 51):
            self.gift(i)
            self.emit(SubNotifyEvent, i)
        await self.advance(4)
        self.events.assert_not_awaited()
        self.rewards.assert_not_awaited()
        await self.advance(1)
        self.events.assert_awaited_once()
        self.rewards.assert_awaited_once()

    async def test_23_priority(self):
        gate = await self.block()
        self.emit(LikeEvent, 2, count=1000)
        self.emit(ShareEvent, 3)
        self.gift(4)
        self.emit(SubNotifyEvent, 5)
        await self.advance()
        await self.advance(5)
        gate.set()
        await self.advance()
        self.assertEqual(
            self.sources,
            [
                "tiktok_follow",
                "tiktok_subscription",
                "tiktok_gift",
                "tiktok_share",
                "tiktok_like",
            ],
        )

    async def test_24_limit(self):
        gate = await self.block()
        self.emit(LikeEvent, 2, count=1000)
        self.emit(ShareEvent, 3)
        for i in (1, 2, 3, 4):
            self.gift(i)
        for i in (1, 2):
            self.emit(SubNotifyEvent, i)
        await self.advance()
        await self.advance(5)
        gate.set()
        await self.advance()
        self.assertEqual(
            self.sources,
            ["tiktok_follow"] + ["tiktok_subscription"] * 2 + ["tiktok_gift"] * 3,
        )

    async def test_31_recovery(self):
        gate = await self.block()
        self.emit(ShareEvent, 2)
        for mid in range(1, 10):
            self.gift(mid)
        await self.advance()
        await self.advance(5)
        await self.advance(26)
        gate.set()
        await self.advance()
        self.assertEqual(self.sources, ["tiktok_follow", "tiktok_gift"])
        self.gift(23)
        await self.advance(5)
        self.assertEqual(self.rewards.await_count, 2)
        self.assertIn("Ana23", self.rewards.await_args.args[0])

    async def test_32_provider_error(self):
        gate = asyncio.Event()

        async def fail(message, user):
            if "Ana1" in message:
                await gate.wait()
                raise RuntimeError("proveedor")
            return "Gracias"

        self.events.side_effect = fail
        self.emit(FollowEvent, 1)
        await self.advance()
        self.emit(ShareEvent, 2)
        await self.advance()
        gate.set()
        await self.advance()
        self.assertEqual(self.sources, ["tiktok_share"])

    async def test_33_accounts(self):
        bob = await self.listen("bob")
        gate = await self.block()
        self.emit(FollowEvent, 2)
        self.emit(FollowEvent, 1, client=bob)
        await self.advance()
        self.assertEqual(self.events.await_count, 2)
        gate.set()
        await self.advance()
        await self.advance(10)
        self.assertCountEqual(
            [call.args[1] for call in self.events.await_args_list],
            ["alice", "alice", "bob"],
        )

    async def test_34_stop(self):
        self.emit(FollowEvent, 1)
        self.emit(FollowEvent, 2)
        self.emit(ShareEvent, 3)
        self.emit(ShareEvent, 4)
        self.gift(5)
        self.emit(SubNotifyEvent, 6)
        await self.advance()
        await tiktok.stop("alice")
        await self.advance(65)
        self.assertEqual(len(self.messages), 2)
        self.rewards.assert_not_called()

    async def test_35_disable(self):
        for mid in (1, 2):
            self.emit(FollowEvent, mid)
            self.emit(ShareEvent, mid)
            self.gift(mid)
        await self.advance()
        self.settings["tiktok_social"]["follow"] = {"enabled": False}
        self.settings["feature_flags"] = {"rewards": False}
        await self.advance(5)
        await self.advance(5)
        self.settings["feature_flags"]["events"] = False
        await self.advance(5)
        self.assertEqual(len(self.messages), 2)
        self.rewards.assert_not_awaited()

    async def test_36_burst_1000(self):
        baseline = len(asyncio.all_tasks())
        for i in range(1, 201):
            self.emit(FollowEvent, i)
            self.emit(ShareEvent, i)
            self.emit(LikeEvent, i, count=1000)
            self.emit(SubNotifyEvent, i)
            self.gift(i)
        self.assertLessEqual(len(asyncio.all_tasks()) - baseline, 8)
        await self.advance()
        await self.advance(5)
        await self.advance(5)
        await self.advance(5)
        await self.advance(45)
        self.assertEqual(len(self.sources), 8)
        self.assertIn("199 seguidores", " ".join(self.messages))
        self.assertIn("199 compartidos", " ".join(self.messages))
        self.assertIn("200000 likes", " ".join(self.messages))
        self.assertIn("200 suscripciones", " ".join(self.messages))
        self.rewards.assert_awaited_once()
