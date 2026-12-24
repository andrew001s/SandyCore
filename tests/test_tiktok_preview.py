import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.controllers.http.rewards_router import router
from app.core.security.clerk import ClerkUser, verify_clerk_session
from app.services import gemini


class Preview(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
            "alice", None, {}
        )
        self.client = AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.settings = {
            "ai_provider": "gemini",
            "gemini_api_key": "fake",
            "persona_profile": {"name": "LunaAzul"},
        }
        self.enterContext(
            patch.object(gemini, "load_effective_settings", return_value=self.settings)
        )
        self.enterContext(patch.dict(gemini._ai_client_cache, clear=True))
        adapter = self.enterContext(patch("app.adapters.gemini_adapter.GeminiAdapter"))
        self.generate = adapter.return_value.generate_text = AsyncMock(
            return_value="Gracias Paz"
        )

    async def simulate(self, **changes):
        return await self.client.post(
            "/rewards/tiktok/preview",
            json={"viewer": "Paz", "gift": "Rose", "count": 1, "cost": 1, **changes},
        )

    async def test_01_offline(self):
        with patch("app.services.tiktok.start") as start:
            res = await self.simulate()
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["text"], "Gracias Paz")
            start.assert_not_awaited()

    async def test_02_auth(self):
        self.app.dependency_overrides.clear()
        self.assertEqual((await self.simulate()).status_code, 401)
        self.generate.assert_not_awaited()

    async def test_03_viewer(self):
        for name in ("   ", "x" * 65, None):
            self.assertEqual((await self.simulate(viewer=name)).status_code, 422)
        self.generate.assert_not_awaited()

    async def test_04_count(self):
        for count in (0, -1, 1.5, 101, True):
            self.assertEqual((await self.simulate(count=count)).status_code, 422)
        self.generate.assert_not_awaited()

    async def test_05_diamonds(self):
        self.assertEqual(
            (await self.simulate(cost=25, count=10)).json()["diamonds"], 250
        )

    async def test_06_intensity(self):
        for price, percent in [(1, 30), (10, 50), (100, 75), (1000, 90), (10000, 100)]:
            self.assertEqual(
                (await self.simulate(cost=price)).json()["intensity"], percent
            )
            self.assertIn(f"{percent}%", self.generate.await_args.args[1])

    async def test_07_draft(self):
        res = await self.simulate(enabled=True, prompt="Usa una rima", count=5)
        self.assertEqual(res.status_code, 200)
        message, prompt, _ = self.generate.await_args.args
        self.assertIn("Usa una rima", prompt)
        self.assertIn("Paz", message)
        self.assertIn('"cantidad": 5', message)

    async def test_08_automatic(self):
        await self.simulate(enabled=False, prompt="Canta")
        prompt = self.generate.await_args.args[1]
        self.assertIn("Agradece", prompt)
        self.assertNotIn("Canta", prompt)

    async def test_09_persona(self):
        await self.simulate()
        self.assertIn("LunaAzul", self.generate.await_args.args[1])

    async def test_10_gemini(self):
        with patch("app.services.ai_relay.request_completion") as relay:
            await self.simulate()
            self.generate.assert_awaited_once()
            relay.assert_not_called()

    async def test_11_browser(self):
        self.settings["ai_provider"] = "local"
        with patch(
            "app.services.ai_relay.request_completion", return_value="Gracias local"
        ) as relay:
            self.assertEqual((await self.simulate()).json()["text"], "Gracias local")
            self.assertEqual(relay.await_args.args[0], "alice")
            self.assertEqual(relay.await_args.kwargs["kind"], "text")
            self.generate.assert_not_called()

    async def test_12_manual(self):
        self.settings["feature_flags"] = {"voice_replies": False, "rewards": False}
        self.assertEqual((await self.simulate()).status_code, 200)
        self.generate.assert_awaited_once()

    async def test_13_no_live(self):
        with (
            patch("app.services.tiktok_gifts.Gifts.receive") as receive,
            patch.object(gemini, "mark_activity") as mark,
        ):
            await self.simulate()
            receive.assert_not_called()
            mark.assert_not_called()

    async def test_14_no_storage(self):
        self.settings["long_memory"] = {"enabled": True}
        with (
            patch("app.services.storage.supabase_store._supabase_client") as db,
            patch.object(gemini.long_memory, "enqueue") as memory,
            patch.object(gemini, "_record_exchange") as history,
        ):
            await self.simulate(enabled=True, prompt="Bromea")
            db.assert_not_called()
            memory.assert_not_called()
            history.assert_not_called()

    async def test_15_no_obs(self):
        self.settings["smart_chat"] = {"autonomy": True}
        with patch(
            "app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message"
        ) as ws:
            await self.simulate()
            ws.assert_not_called()

    async def test_16_errors(self):
        self.generate.side_effect = [RuntimeError("secreto"), ""]
        for _ in range(2):
            res = await self.simulate()
            self.assertEqual(res.status_code, 502)
            self.assertNotIn("secreto", res.text)
