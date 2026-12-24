import unittest
from unittest.mock import AsyncMock, patch

from TikTokLive.events import ConnectEvent, CommentEvent, GiftEvent, LikeEvent, FollowEvent, LiveEndEvent
from TikTokLive.client.errors import UserOfflineError, UserNotFoundError

from probes.tiktok.tiktok_probe import listen


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def run_probe(self, *events, error=None):
        with patch("probes.tiktok.tiktok_probe.TikTokLiveClient") as self.factory:
            client = self.factory.return_value
            client.disconnect = AsyncMock()
            handlers = {}
            client.add_listener.side_effect = handlers.__setitem__

            async def connect():
                for event in events:
                    if type(event) in handlers:
                        handlers[type(event)](event)
                if error:
                    raise error

            client.connect = connect
            output = []
            await listen("@demo", output.append)
            return output

    async def test_connect_without_password(self):
        self.assertEqual(await self.run_probe(ConnectEvent("demo", 123)), ["Conectado"])
        self.factory.assert_called_once_with(unique_id="@demo")

    async def test_comment(self):
        self.assertEqual(await self.run_probe(CommentEvent(comment="hola")), ["Comentario"])

    async def test_gift(self):
        self.assertEqual(await self.run_probe(GiftEvent(repeat_count=3)), ["Regalo ×3"])

    async def test_like(self):
        self.assertEqual(await self.run_probe(LikeEvent(count=5)), ["Likes ×5"])

    async def test_follow(self):
        self.assertEqual(await self.run_probe(FollowEvent()), ["Nuevo seguidor"])

    async def test_offline(self):
        self.assertEqual(await self.run_probe(error=UserOfflineError()), ["Sin directo activo"])

    async def test_connection_errors(self):
        for error, status in [
            (UserNotFoundError("demo"), "Usuario no encontrado"),
            (ConnectionError(), "Error de conexión"),
        ]:
            with self.subTest(status=status):
                self.assertEqual(await self.run_probe(error=error), [status])

    async def test_live_end_closes_resources(self):
        self.assertEqual(await self.run_probe(LiveEndEvent()), ["Directo finalizado"])
        self.factory.return_value.disconnect.assert_awaited_once_with(close_client=True)

    async def test_no_private_data_in_output_or_logs(self):
        from httpx import ConnectError

        with self.assertNoLogs(level="DEBUG"):
            output = await self.run_probe(
                CommentEvent(comment="conversación privada"),
                error=ConnectError("https://example.invalid/?token=secreto"),
            )
        self.assertEqual(output, ["Comentario", "Error de conexión"])
