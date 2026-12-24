import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.controllers.http.rewards_router import router
from app.core.security.clerk import ClerkUser, verify_clerk_session
from app.services import gemini


class SocialPreview(unittest.IsolatedAsyncioTestCase):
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

    async def simulate(self, kind="follow", **fields):
        return await self.client.post(
            "/rewards/tiktok/social/preview", json={"kind": kind, **fields}
        )

    async def test_01_auth(self):
        self.app.dependency_overrides.clear()
        self.assertEqual((await self.simulate(viewer="Paz")).status_code, 401)
        self.generate.assert_not_awaited()

    async def test_02_follow(self):
        res = await self.simulate(viewer="Paz")
        self.assertEqual(res.json()["text"], "Gracias Paz")
        self.assertIn("Paz por seguir el canal", self.generate.await_args.args[0])

    async def test_03_share(self):
        res = await self.simulate("share", viewer="Ana")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Ana por compartir el directo", self.generate.await_args.args[0])

    async def test_04_likes(self):
        res = await self.simulate("like", milestone=250, multiplier=5)
        self.assertEqual(res.status_code, 200)
        self.assertIn("1250 likes", self.generate.await_args.args[0])

    async def test_05_next(self):
        res = await self.simulate("like", milestone=250, multiplier=5)
        self.assertEqual(res.json()["next_goal"], 1500)

    async def test_06_viewer(self):
        for name in ("  ", "x" * 65, None):
            self.assertEqual((await self.simulate(viewer=name)).status_code, 422)
        self.generate.assert_not_awaited()

    async def test_07_type(self):
        self.assertEqual((await self.simulate("gift", viewer="Ana")).status_code, 422)
        self.generate.assert_not_awaited()

    async def test_08_invalid(self):
        for milestone, multiplier in [
            (99, 1),
            (100001, 1),
            (1000, 0),
            (500, 3),
            (500, 1.5),
            (500, True),
            (500, 1.0),
        ]:
            self.assertEqual(
                (
                    await self.simulate(
                        "like", milestone=milestone, multiplier=multiplier
                    )
                ).status_code,
                422,
            )
        self.generate.assert_not_awaited()

    async def test_09_offline(self):
        with patch("app.services.tiktok.start") as start:
            self.assertEqual((await self.simulate(viewer="Ana")).status_code, 200)
            start.assert_not_awaited()

    async def test_10_disabled(self):
        self.settings.update(
            feature_flags={"events": False, "voice_replies": False},
            tiktok_social={"follow": {"enabled": False}},
        )
        self.assertEqual((await self.simulate(viewer="Ana")).status_code, 200)
        self.generate.assert_awaited_once()

    async def test_11_draft(self):
        self.settings["tiktok_social"] = {"follow": {"prompt": "Baila"}}
        res = await self.simulate(viewer="Ana", prompt="Rima en dos versos")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Rima en dos versos", self.generate.await_args.args[0])
        self.assertNotIn("Baila", self.generate.await_args.args[0])
        self.assertEqual(
            (await self.simulate(viewer="Paz", prompt="a" * 2001)).status_code, 422
        )

    async def test_12_user(self):
        for kind in ("follow", "share"):
            await self.simulate(kind, viewer="Luz", prompt="Hola {usuario}")
            self.assertIn("Hola Luz", self.generate.await_args.args[0])

    async def test_13_likes(self):
        await self.simulate("like", milestone=400, multiplier=2, prompt="Total {likes}")
        self.assertIn("Total 800", self.generate.await_args.args[0])

    async def test_14_next_variable(self):
        await self.simulate(
            "like", milestone=500, multiplier=10, prompt="Pronto {siguiente_meta}"
        )
        self.assertIn("Pronto 5500", self.generate.await_args.args[0])

    async def test_15_persona(self):
        await self.simulate(viewer="Paz", prompt="Canta")
        self.assertIn("LunaAzul", self.generate.await_args.args[1])

    async def test_16_auto(self):
        await self.simulate("share", viewer="Paz", prompt="   ")
        self.assertEqual(
            self.generate.await_args.args[0],
            "Agradece a Paz por compartir el directo en TikTok",
        )

    async def test_17_error(self):
        self.generate.side_effect = [RuntimeError("clave privada"), ""]
        for _ in range(2):
            with self.subTest():
                res = await self.simulate(viewer="Paz")
                self.assertEqual(res.status_code, 502)
                self.assertNotIn("clave privada", res.text)

    async def test_18_memory(self):
        self.settings["long_memory"] = {"enabled": True}
        with (
            patch.object(gemini.long_memory, "enqueue") as memory,
            patch.object(gemini, "_record_exchange") as history,
        ):
            self.assertEqual((await self.simulate(viewer="Ana")).status_code, 200)
            memory.assert_not_called()
            history.assert_not_called()

    async def test_19_overlay(self):
        self.settings["smart_chat"] = {"autonomy": True}
        with patch(
            "app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message"
        ) as ws:
            self.assertEqual(
                (await self.simulate("share", viewer="Paz")).status_code, 200
            )
            ws.assert_not_called()

    async def test_20_no_live(self):
        with (
            patch("app.services.tiktok_social.Social.receive") as receive,
            patch.object(gemini, "mark_activity") as activity,
        ):
            self.assertEqual(
                (await self.simulate("like", milestone=100, multiplier=1)).status_code,
                200,
            )
            receive.assert_not_called()
            activity.assert_not_called()

    async def test_21_no_save(self):
        self.settings["tiktok_social"] = {"follow": {"prompt": "Canta"}}
        with patch("app.services.client_settings.upsert_user_settings") as write:
            self.assertEqual(
                (await self.simulate(viewer="Paz", prompt="Baila")).status_code, 200
            )
            write.assert_not_called()
            self.assertEqual(
                self.settings["tiktok_social"]["follow"]["prompt"], "Canta"
            )
