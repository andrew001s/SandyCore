import unittest
from unittest.mock import AsyncMock, patch

from app.services import tiktok_catalog as catalog


def item(gid=5, name="Rosa", price=1):
    return {
        "id": gid,
        "name": name,
        "diamond_count": price,
        "image": {"url_list": ["https://p16-webcast.tiktokcdn.com/rose.webp"]},
    }


class Catalog(unittest.IsolatedAsyncioTestCase):
    async def test_01_fetch(self):
        client = self.enterContext(patch.object(catalog, "StudioClient")).return_value
        client.web.fetch_gift_list = AsyncMock(return_value={"gifts": [item()]})
        client.close = AsyncMock()
        result = await catalog.load("demo")
        self.assertEqual(len(result), 1)
        client.web.fetch_gift_list.assert_awaited_once()
        client.close.assert_awaited_once()
        client.start.assert_not_called()

    def test_02_fields(self):
        [row] = catalog.normalize([item()])
        self.assertEqual(
            row,
            {
                "platform": "tiktok",
                "reward_id": "5",
                "title": "Rosa",
                "cost": 1,
                "image_url": "https://p16-webcast.tiktokcdn.com/rose.webp",
                "prompt": "",
                "enabled": False,
            },
        )

    def test_03_order(self):
        rows = catalog.normalize([item(6, "León", 800), item()])
        self.assertEqual([r["cost"] for r in rows], [1, 800])

    def test_04_distinct_ids(self):
        rows = catalog.normalize([item(), item(), item(6)])
        self.assertEqual([r["reward_id"] for r in rows], ["5", "6"])

    def test_05_partial(self):
        rows = catalog.normalize(
            [
                None,
                {},
                {"id": 2},
                {"id": 1, "name": "Flor"},
                {"id": 3, "name": "Sol", "image": {"url_list": ["javascript:bad"]}},
            ]
        )
        self.assertEqual([r["title"] for r in rows], ["Flor", "Sol"])
        self.assertTrue(all(r["image_url"] is None and r["cost"] is None for r in rows))


class RewardsAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        from app.controllers.http import rewards_router as api
        from app.core.security.clerk import ClerkUser, verify_clerk_session

        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
            "alice", None, {}
        )
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.enterContext(patch.object(api, "get_twitch_tokens", return_value=None))
        self.enterContext(patch.object(api, "get_kick_tokens", return_value=None))
        self.linked = self.enterContext(
            patch("app.services.storage.supabase_store.get_tiktok", return_value="demo")
        )
        self.fetch = self.enterContext(
            patch.object(catalog, "load", return_value=catalog.normalize([item()]))
        )
        self.read = self.enterContext(
            patch.object(api, "get_custom_rewards", return_value=[])
        )
        self.write = self.enterContext(patch.object(api, "save_custom_rewards"))
        self.row = {
            "platform": "tiktok",
            "reward_id": "5",
            "title": "Rosa",
            "enabled": True,
            "prompt": "Canta",
        }

    async def test_06_unavailable(self):
        self.fetch.side_effect = TimeoutError()
        self.read.return_value = [self.row]
        normal = await self.client.get("/rewards")
        self.assertEqual(normal.json(), {"twitch": [], "kick": []})
        self.fetch.assert_not_awaited()
        response = await self.client.get("/rewards/tiktok")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "unavailable")
        self.assertEqual(response.json()["gifts"][0]["prompt"], "Canta")

    async def save(self, **changes):
        return await self.client.post(
            "/rewards", json={"rewards": [{**self.row, **changes}]}
        )

    async def test_07_save(self):
        self.assertEqual((await self.save()).status_code, 200)
        self.write.assert_awaited_once_with("alice", [self.row])

    async def test_08_reload(self):
        self.read.return_value = [self.row]
        result = (await self.client.get("/rewards/tiktok")).json()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["gifts"][0]["prompt"], "Canta")
        self.assertEqual(result["gifts"][0]["cost"], 1)
        self.read.assert_awaited_once_with("alice", "tiktok")

    async def test_09_toggle(self):
        for enabled in (False, True):
            await self.save(enabled=enabled)
            self.assertIs(self.write.await_args.args[1][0]["enabled"], enabled)

    async def test_10_disable_keeps_prompt(self):
        await self.save(enabled=False)
        self.read.return_value = self.write.await_args.args[1]
        result = (await self.client.get("/rewards/tiktok")).json()["gifts"][0]
        self.assertFalse(result["enabled"])
        self.assertEqual(result["prompt"], "Canta")

    async def test_11_account(self):
        await self.save(user_id="bob")
        self.write.assert_awaited_once_with("alice", [self.row])
        self.linked.return_value = None
        result = await self.client.get("/rewards/tiktok?user_id=bob")
        self.assertEqual(result.json(), {"gifts": [], "status": "unlinked"})
        self.linked.assert_awaited_once_with("alice")
        self.fetch.assert_not_awaited()

    async def test_12_platform(self):
        from app.services.storage import supabase_store

        with patch.object(supabase_store, "_supabase_client") as db:
            await supabase_store.save_custom_rewards(
                "alice", [dict(self.row), dict(self.row, platform="kick")]
            )
            upsert = db.return_value.table.return_value.upsert
            self.assertEqual(
                upsert.call_args.kwargs["on_conflict"], "user_id,platform,reward_id"
            )
            self.assertEqual(
                [(r["platform"], r["user_id"]) for r in upsert.call_args.args[0]],
                [("tiktok", "alice"), ("kick", "alice")],
            )


class CustomReaction(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.services import gemini
        from app.services.tiktok_gifts import Gifts

        self.gifts = Gifts("alice")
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
        self.enterContext(patch.dict(gemini._ai_client_cache, clear=True))
        self.enterContext(patch.object(gemini, "generate_context", return_value=""))
        self.enterContext(patch.object(gemini, "mark_activity"))
        adapter = self.enterContext(patch("app.adapters.gemini_adapter.GeminiAdapter"))
        self.generate = adapter.return_value.generate_text = AsyncMock(
            return_value="Gracias"
        )
        self.local = self.enterContext(
            patch("app.services.ai_relay.request_completion", return_value="Gracias")
        )
        self.ws = self.enterContext(
            patch("app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message")
        )
        self.rule = self.enterContext(
            patch(
                "app.services.storage.supabase_store.get_custom_reward_by_id_or_title",
                return_value={"prompt": "Canta un bolero", "enabled": True},
            )
        )

    def event(self, count=1, end=True):
        from TikTokLive.events import GiftEvent
        from TikTokLive.proto.custom_proto import ExtendedGift, ExtendedUser

        return GiftEvent(
            gift=ExtendedGift(id=5655, name="Rose", type=1, diamond_count=1),
            user=ExtendedUser(id=7, nickname="Paz"),
            group_id=11,
            repeat_count=count,
            repeat_end=int(end),
        )

    async def test_13_custom(self):
        await self.gifts.receive(self.event())
        self.rule.assert_awaited_once_with("alice", "tiktok", "5655")
        self.assertIn("Canta un bolero", self.generate.await_args.args[1])

    async def test_14_persona(self):
        await self.gifts.receive(self.event())
        self.assertIn("LunaAzul", self.generate.await_args.args[1])

    async def test_15_default(self):
        for rule in (
            None,
            {"enabled": True, "prompt": " "},
            RuntimeError("unavailable"),
        ):
            self.rule.side_effect = [rule]
            event = self.event()
            event.group_id = 0
            await self.gifts.receive(event)
            self.assertIn("Agradece", self.generate.await_args.args[1])
            self.assertNotIn(
                "Instrucción del creador", self.generate.await_args.args[1]
            )
        self.assertEqual(self.generate.await_count, 3)

    async def test_16_disabled(self):
        self.rule.return_value["enabled"] = False
        await self.gifts.receive(self.event())
        self.assertNotIn("bolero", self.generate.await_args.args[1])
        self.assertIn("Agradece", self.generate.await_args.args[1])

    async def test_17_combo(self):
        await self.gifts.receive(self.event(2, False))
        self.rule.assert_not_awaited()
        await self.gifts.receive(self.event(10))
        await self.gifts.receive(self.event(10))
        self.rule.assert_awaited_once()
        self.generate.assert_awaited_once()
        self.assertIn('"cantidad": 10', self.generate.await_args.args[0])
        self.assertIn("bolero", self.generate.await_args.args[1])

    async def test_18_intensity(self):
        await self.gifts.receive(self.event(100))
        self.assertEqual(self.ws.await_args.args[0]["intensity"], 0.75)
        self.assertIn("75%", self.generate.await_args.args[1])

    async def test_19_global(self):
        for i, flag in enumerate(("voice_replies", "rewards"), 1):
            self.settings["feature_flags"] = {flag: False}
            event = self.event()
            event.group_id = i
            await self.gifts.receive(event)
        self.generate.assert_not_awaited()
        self.rule.assert_not_awaited()
        self.ws.assert_not_awaited()

    async def test_20_providers(self):
        await self.gifts.receive(self.event())
        self.settings["ai_provider"] = "local"
        event = self.event()
        event.group_id = 12
        await self.gifts.receive(event)
        self.assertIn("bolero", self.local.await_args.kwargs["system_instruction"])
        self.assertIn("bolero", self.generate.await_args.args[1])
        self.assertEqual(self.ws.await_count, 2)
