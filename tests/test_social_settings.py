import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from TikTokLive.events import FollowEvent, LikeEvent, ShareEvent
from TikTokLive.proto.custom_proto import ExtendedUser

from app.controllers.http.settings_router import router
from app.core.security.clerk import ClerkUser, verify_clerk_session
from app.services import client_settings, gemini
from app.services.tiktok_social import Social


class SocialSettings(unittest.IsolatedAsyncioTestCase):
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

        self.rows = {
            "alice": {
                "ai_provider": "gemini",
                "gemini_api_key": "fake",
                "persona_profile": {"name": "LunaAzul"},
            }
        }
        client_settings.invalidate_settings_cache()
        self.addCleanup(client_settings.invalidate_settings_cache)
        self.enterContext(
            patch.object(
                client_settings, "get_user_settings", side_effect=self.rows.get
            )
        )
        self.enterContext(
            patch.object(
                client_settings,
                "upsert_user_settings",
                side_effect=self.rows.__setitem__,
            )
        )
        self.enterContext(patch.dict(gemini._ai_client_cache, clear=True))
        for method in ("mark_activity", "generate_context", "_record_exchange"):
            self.enterContext(patch.object(gemini, method, return_value=""))
        self.enterContext(patch.object(gemini.long_memory, "enqueue"))
        adapter = self.enterContext(patch("app.adapters.gemini_adapter.GeminiAdapter"))
        self.generate = adapter.return_value.generate_text = AsyncMock(
            return_value="Gracias"
        )
        self.enterContext(
            patch("app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message")
        )
        self.session = Social("alice")

    def configure(self, **rules):
        self.rows["alice"]["tiktok_social"] = rules

    async def save(self, **rules):
        return await self.client.put("/settings", json={"tiktok_social": rules})

    async def send(self, kind, count=1000):
        event = (
            kind(count=count)
            if kind is LikeEvent
            else kind(user=ExtendedUser(nickname="Paz"))
        )
        await self.session.receive(event)

    async def test_01_defaults(self):
        data = (await self.client.get("/settings")).json()["settings"]["tiktok_social"]
        self.assertEqual(data["like"]["milestone"], 1000)
        for name, seconds in [("follow", 10), ("share", 15), ("like", 60)]:
            self.assertEqual(data[name]["cooldown"], seconds)
            self.assertTrue(data[name]["enabled"])
            self.assertEqual(data[name]["prompt"], "")

    async def test_02_disable_follow(self):
        self.configure(follow={"enabled": False})
        await self.send(FollowEvent)
        self.generate.assert_not_awaited()
        await self.send(ShareEvent)
        self.generate.assert_awaited_once()

    async def test_03_disable_share(self):
        self.configure(share={"enabled": False})
        await self.send(ShareEvent)
        self.generate.assert_not_awaited()
        await self.send(LikeEvent)
        self.generate.assert_awaited_once()

    async def test_04_disable_like(self):
        self.configure(like={"enabled": False})
        await self.send(LikeEvent)
        self.generate.assert_not_awaited()
        await self.send(FollowEvent)
        self.generate.assert_awaited_once()

    async def test_05_wait_follow(self):
        self.configure(follow={"cooldown": 30})
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 29, 30]):
            await self.send(FollowEvent)
            await self.send(FollowEvent)
            self.generate.assert_awaited_once()
            await self.send(FollowEvent)
        self.assertEqual(self.generate.await_count, 2)

    async def test_06_wait_share(self):
        self.configure(share={"cooldown": 30})
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 29, 30]):
            await self.send(ShareEvent)
            await self.send(ShareEvent)
            self.generate.assert_awaited_once()
            await self.send(ShareEvent)
        self.assertEqual(self.generate.await_count, 2)

    async def test_07_wait_like(self):
        self.configure(like={"cooldown": 30})
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 29, 30]):
            await self.send(LikeEvent)
            await self.send(LikeEvent)
            self.generate.assert_awaited_once()
            await self.send(LikeEvent)
        self.assertEqual(self.generate.await_count, 2)

    async def test_08_limits(self):
        for key, minimum in [("share", 5), ("follow", 5), ("like", 10)]:
            for value in (minimum - 1, 601, 5.5):
                self.assertEqual(
                    (await self.save(**{key: {"cooldown": value}})).status_code, 422
                )

    async def test_09_global(self):
        for flag in ("events", "voice_replies"):
            self.rows["alice"]["feature_flags"] = {flag: False}
            client_settings.invalidate_settings_cache()
            for kind in (FollowEvent, ShareEvent, LikeEvent):
                await Social("alice").receive(
                    kind(count=1000) if kind is LikeEvent else kind()
                )
        self.generate.assert_not_awaited()

    async def test_10_prompt_follow(self):
        self.configure(follow={"prompt": "Habla como pirata"})
        await self.send(FollowEvent)
        self.assertIn("Habla como pirata", self.generate.await_args.args[0])

    async def test_11_prompt_share(self):
        self.configure(share={"prompt": "Habla como pirata"})
        await self.send(ShareEvent)
        self.assertIn("Habla como pirata", self.generate.await_args.args[0])

    async def test_12_prompt_like(self):
        self.configure(like={"prompt": "Habla como pirata"})
        await self.send(LikeEvent)
        self.assertIn("Habla como pirata", self.generate.await_args.args[0])

    async def test_13_viewer(self):
        self.configure(
            follow={"prompt": "Bienvenida a {usuario}"},
            share={"prompt": "Gracias {usuario}"},
        )
        await self.send(FollowEvent)
        await self.send(ShareEvent)
        self.assertIn("Bienvenida a Paz", self.generate.await_args_list[0].args[0])
        self.assertIn("Gracias Paz", self.generate.await_args_list[1].args[0])

    async def test_14_likes(self):
        self.configure(like={"prompt": "Total: {likes}"})
        await self.send(LikeEvent, 1010)
        self.assertIn("Total: 1000", self.generate.await_args.args[0])

    async def test_15_next(self):
        self.configure(like={"prompt": "Objetivo: {siguiente_meta}"})
        await self.send(LikeEvent, 2100)
        self.assertIn("Objetivo: 3000", self.generate.await_args.args[0])

    async def test_16_persona(self):
        self.configure(follow={"prompt": "Rima"})
        await self.send(FollowEvent)
        self.assertIn("LunaAzul", self.generate.await_args.args[1])

    async def test_17_automatic(self):
        self.configure(share={"prompt": "  "})
        await self.send(ShareEvent)
        self.assertEqual(
            self.generate.await_args.args[0],
            "Agradece a Paz por compartir el directo en TikTok",
        )

    async def test_18_length(self):
        self.assertEqual(
            (await self.save(like={"prompt": "a" * 2001})).status_code, 422
        )

    async def test_19_milestone(self):
        self.configure(
            like={"milestone": 250, "prompt": "{likes} de camino a {siguiente_meta}"}
        )
        await self.send(LikeEvent, 249)
        self.generate.assert_not_awaited()
        await self.send(LikeEvent, 3)
        self.generate.assert_awaited_once()
        self.assertIn("250 de camino a 500", self.generate.await_args.args[0])

    async def test_20_bounds(self):
        for value in (99, 100001):
            self.assertEqual(
                (await self.save(like={"milestone": value})).status_code, 422
            )

    def storage(self):
        from cryptography.fernet import Fernet

        self.enterContext(
            patch(
                "app.core.security.secret_crypto._fernet",
                return_value=Fernet(Fernet.generate_key()),
            )
        )

    async def test_21_persist(self):
        self.storage()
        saved = await self.save(
            follow={"prompt": "Versos", "cooldown": 5},
            like={"milestone": 100000},
            share={"enabled": False},
        )
        self.assertEqual(saved.status_code, 200)
        rules = (await self.client.get("/settings")).json()["settings"]["tiktok_social"]
        self.assertEqual(rules["follow"]["prompt"], "Versos")
        self.assertEqual(rules["follow"]["cooldown"], 5)
        self.assertEqual(rules["like"]["milestone"], 100000)
        self.assertFalse(rules["share"]["enabled"])
        self.assertEqual(rules["share"]["cooldown"], 15)

    async def test_22_live(self):
        self.storage()
        with patch("app.services.tiktok_social.monotonic", side_effect=[0, 5]):
            await self.send(FollowEvent)
            await self.save(follow={"prompt": "Canta", "cooldown": 5})
            await self.send(FollowEvent)
        self.assertEqual(self.generate.await_count, 2)
        self.assertIn("Canta", self.generate.await_args.args[0])

    async def test_23_accounts(self):
        self.storage()
        await self.save(share={"prompt": "Personal"})
        self.app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
            "bob", None, {}
        )
        rules = (await self.client.get("/settings")).json()["settings"]["tiktok_social"]
        self.assertEqual(rules["share"]["prompt"], "")

    async def test_24_restore(self):
        self.storage()
        original = (await self.client.get("/settings")).json()["settings"][
            "tiktok_social"
        ]
        await self.save(
            follow={"enabled": False}, share={"cooldown": 600}, like={"milestone": 100}
        )
        self.assertNotEqual(self.rows["alice"]["tiktok_social"], original)
        await self.save()
        self.assertEqual(self.rows["alice"]["tiktok_social"], original)
