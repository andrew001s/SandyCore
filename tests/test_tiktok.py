import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.controllers.http.tiktok_router import router
from app.core.security.clerk import ClerkUser, verify_clerk_session


class TikTokTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.uid = "alice"
        self.app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
            self.uid, None, {}
        )
        self.http = AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.http.aclose)
        self.db = self.enterContext(
            patch("app.services.storage.supabase_store._supabase_client")
        )
        self.table = self.db.return_value.table.return_value

    async def link(self, name="canal"):
        return await self.http.put("/tiktok", json={"username": name})

    async def test_link(self):
        res = await self.link()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["username"], "canal")
        self.table.upsert.assert_called_once_with(
            {"user_id": "alice", "username": "canal"}
        )

    async def test_normalizes_handle(self):
        for handle in (" @isra.desu ", "isra.desu"):
            self.assertEqual((await self.link(handle)).json()["username"], "isra.desu")

    async def test_invalid(self):
        for handle in ("@", "a b", "https://test", "@@demo", "demo.", "a" * 25):
            self.assertEqual((await self.link(handle)).status_code, 422)
        self.table.upsert.assert_not_called()

    async def test_reload(self):
        await self.link()
        self.table.select.return_value.eq.return_value.execute.return_value.data = [
            self.table.upsert.call_args.args[0]
        ]
        self.app.dependency_overrides[verify_clerk_session] = lambda: ClerkUser(
            "alice", "new", {}
        )
        self.assertEqual((await self.http.get("/tiktok")).json()["username"], "canal")
        self.table.select.return_value.eq.assert_called_with("user_id", "alice")

    async def test_account_isolation(self):
        self.uid = "bob"
        forged = await self.http.put(
            "/tiktok", json={"username": "spam", "user_id": "alice"}
        )
        self.assertEqual(forged.status_code, 422)
        self.table.select.return_value.eq.return_value.execute.return_value.data = []
        res = await self.http.get("/tiktok?user_id=alice")
        self.assertIsNone(res.json()["username"])
        self.table.select.return_value.eq.assert_called_with("user_id", "bob")

    async def test_auth_required(self):
        from app.main import app

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as api:
            for method in ("GET", "PUT"):
                res = await api.request(method, "/tiktok", json={"username": "demo"})
                self.assertEqual(res.status_code, 401)

    async def test_save_without_live(self):
        res = await self.link("offline_channel")
        self.assertEqual(res.json()["status"], "linked")

    def live(self):
        from TikTokLive.events import ConnectEvent

        from app.services import tiktok

        self.table.select.return_value.eq.return_value.execute.return_value.data = [
            {"username": "canal"}
        ]
        self.factory = self.enterContext(patch.object(tiktok, "StudioClient"))
        self.client = self.factory.return_value
        self.client.disconnect = AsyncMock()
        self.connected = asyncio.Event()
        self.end = asyncio.Event()
        self.handlers = {}
        self.client.add_listener.side_effect = self.handlers.__setitem__

        async def connect():
            self.handlers[ConnectEvent](ConnectEvent("canal", 1))
            self.connected.set()
            return asyncio.create_task(self.end.wait())

        self.client.start = AsyncMock(side_effect=connect)
        self.addCleanup(self.end.set)
        return tiktok

    async def test_live(self):
        service = self.live()
        await service.start(self.uid)
        await asyncio.wait_for(self.connected.wait(), 1)
        self.factory.assert_called_once_with(unique_id="@canal")
        self.assertEqual(service.status(self.uid), "connected")

    def starter(self):
        from app.core.use_cases import start_services_use_case as starts

        for name in (
            "get_twitch_tokens",
            "get_kick_tokens",
            "get_youtube_tokens",
            "set_twitch_running",
        ):
            self.enterContext(patch.object(starts, name, return_value=None))
        return starts.StartServicesCase(youtube_service=AsyncMock())

    async def test_only_tiktok(self):
        self.live()
        result = await self.starter().execute(self.uid)
        self.assertEqual([key for key, value in result.items() if value], ["tiktok"])
        await asyncio.wait_for(self.connected.wait(), 1)

    async def test_simultaneous_start(self):
        service = self.live()
        await asyncio.gather(service.start(self.uid), service.start(self.uid))
        await asyncio.wait_for(self.connected.wait(), 1)
        self.assertEqual(self.factory.call_count, 1)

    async def failed_connection(self, reason, expected):
        service = self.live()
        self.client.start.side_effect = reason
        closed = asyncio.Event()
        self.client.disconnect.side_effect = lambda **_: closed.set()
        await service.start(self.uid)
        await asyncio.wait_for(closed.wait(), 1)
        self.assertEqual(service.status(self.uid), expected)

    async def test_offline(self):
        from TikTokLive.client.errors import UserOfflineError

        await self.failed_connection(UserOfflineError(), "offline")

    async def test_unavailable(self):
        await self.failed_connection(ConnectionError("private"), "error")

    async def test_failure_isolated(self):
        self.live()
        start = self.starter()
        self.table.select.side_effect = RuntimeError("missing table")
        with patch(
            "app.core.use_cases.start_services_use_case.get_youtube_tokens",
            new=AsyncMock(return_value={"token": "fake"}),
        ):
            result = await start.execute(self.uid)
        self.assertTrue(result["youtube"])
        self.assertFalse(result["tiktok"])

    async def running(self):
        service = self.live()
        await service.start(self.uid)
        await asyncio.wait_for(self.connected.wait(), 1)
        return service

    async def test_stop_preserves_link(self):
        from app.core.use_cases import stop_services_use_case as stops

        service = await self.running()
        other_service = asyncio.create_task(asyncio.sleep(60))
        self.addCleanup(other_service.cancel)
        with (
            patch.object(stops, "stop_twitch_services"),
            patch.object(stops, "is_kick_running", return_value=False),
        ):
            await stops.StopServicesUseCase(youtube_service=AsyncMock()).execute(
                self.uid
            )
        self.client.disconnect.assert_awaited_once_with(close_client=True)
        self.assertFalse(other_service.done())
        self.assertEqual(service.status(self.uid), "linked")
        self.assertEqual((await self.http.get("/tiktok")).json()["username"], "canal")
        self.table.delete.assert_not_called()

    async def test_change_channel(self):
        await self.running()
        res = await self.link("otro")
        self.assertEqual(res.json()["username"], "otro")
        self.client.disconnect.assert_awaited_once_with(close_client=True)

    async def test_unlink(self):
        await self.running()
        response = await self.http.delete("/tiktok")
        self.assertEqual(response.status_code, 204)
        self.table.delete.return_value.eq.assert_called_once_with("user_id", self.uid)
        self.table.delete.return_value.eq.return_value.execute.assert_called_once()
        self.client.disconnect.assert_awaited_once_with(close_client=True)
        self.app.dependency_overrides.clear()
        self.assertEqual((await self.http.delete("/tiktok")).status_code, 401)

    async def test_platform_status(self):
        from app.controllers.http.twitch_router import router as services

        self.app.include_router(services)
        await self.running()
        with (
            patch(
                "app.services.storage.supabase_store.get_twitch_tokens",
                return_value=None,
            ),
            patch(
                "app.services.storage.supabase_store.get_kick_tokens", return_value=None
            ),
            patch("app.services.youtube.auth.auth.get_tokens", return_value=None),
        ):
            res = await self.http.get("/service-status")
        self.assertEqual(
            res.json()["service"]["platforms"]["tiktok"],
            {
                "connected": True,
                "running": True,
                "status": "connected",
            },
        )


class AvatarTests(unittest.TestCase):
    def test_public_profile(self):
        import json
        from app.services.tiktok_avatar import extract_avatar

        def page(url):
            user = {"uniqueId": "demo", "avatarThumb": url}
            detail = {"webapp.user-detail": {"userInfo": {"user": user}}}
            return '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">' + json.dumps(
                {"__DEFAULT_SCOPE__": detail}
            ) + "</script>"

        url = "https://p16.tiktokcdn.com/demo.jpg"
        self.assertEqual(extract_avatar(page(url), "Demo"), url)
        self.assertIsNone(extract_avatar(page(url), "otro"))
        self.assertIsNone(extract_avatar(page("https://example.org/"), "demo"))
        self.assertIsNone(extract_avatar("", "demo"))
