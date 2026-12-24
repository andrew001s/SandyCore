import asyncio
import json
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_tiktok_chat import comment

from app.adapters.websocket_adapter import WebsocketAdapter
from app.domain import chat_identity as identity
from app.services import tiktok_chat as tt
from app.services.kick.events import webhook_handler as kick
from app.services.twitch.chat import chat_handler as tw
from app.services.youtube.events import handler as yt


class Multistream(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.uid = self.id()
        self.settings = {"feature_flags": {"moderation": False, "chat_replies": False}}
        for module in (tt.client_settings, tw, yt, kick):
            self.enterContext(
                patch.object(
                    module, "load_effective_settings", return_value=self.settings
                )
            )
        self.send = self.enterContext(
            patch.object(WebsocketAdapter, "broadcast_message")
        )
        self.chat = tt.Chat(self.uid)
        self.twitch = tw.TwitchChatSession(self.uid)
        self.enterContext(patch.object(self.twitch, "_schedule_channel_emote_refresh"))
        self.youtube = yt.YouTubeEventHandler(self.uid, AsyncMock())
        self.enterContext(
            patch.object(
                kick,
                "_resolve_user_id_from_subscription",
                return_value=(self.uid, False),
            )
        )
        self.enterContext(
            patch.object(kick.auth, "authenticate_kick", return_value=AsyncMock())
        )
        self.block = self.enterContext(
            patch.object(kick, "check_banned_words", return_value=False)
        )
        self.enterContext(
            patch.object(kick, "should_delete_message", return_value=True)
        )
        self.ai = self.enterContext(
            patch.object(tt.gemini, "response_sandy", return_value=None)
        )

    async def receive(self, source, mid=1, text="Hola"):
        if source == "tiktok":
            await self.chat.receive(comment(text, mid))
        elif source == "twitch":
            await self.twitch.on_message(
                NS(
                    id=str(mid),
                    user=NS(name="Paz", id=42, mod=False),
                    room=NS(),
                    text=text,
                )
            )
        elif source == "youtube":
            await self.youtube._handle_text_message(
                NS(
                    author=NS(
                        display_name="Paz",
                        channel_id="42",
                        is_owner=False,
                        is_moderator=False,
                        is_sponsor=False,
                    ),
                    text=text,
                    event_id=str(mid),
                ),
                "room",
            )
        else:
            payload = {
                "message_id": str(mid),
                "sender": {"identity": {"username": "Paz"}},
                "content": text,
            }
            headers = {
                "Kick-Event-" + k: v
                for k, v in {
                    "Message-Id": str(mid),
                    "Message-Timestamp": "1",
                    "Type": "chat.message.sent",
                    "Version": "1",
                    "Subscription-Id": "sub",
                }.items()
            }
            await kick.handle_kick_webhook(
                NS(
                    headers=headers,
                    body=AsyncMock(return_value=json.dumps(payload).encode()),
                )
            )

    sources = ("tiktok", "twitch", "kick", "youtube")

    def messages(self):
        return [
            call.args[0]
            for call in self.send.await_args_list
            if call.args[0].get("trigger") == "chat_message"
        ]

    async def test_01_tiktok(self):
        await self.receive("tiktok")
        self.assertEqual([m["source"] for m in self.messages()], ["tiktok"])

    async def test_02_twitch(self):
        await self.receive("twitch")
        self.assertEqual([m["source"] for m in self.messages()], ["twitch"])

    async def test_03_kick(self):
        await self.receive("kick")
        self.assertEqual([m["source"] for m in self.messages()], ["kick"])

    async def test_04_youtube(self):
        await self.receive("youtube")
        self.assertEqual([m["source"] for m in self.messages()], ["youtube"])

    async def test_05_normalized(self):
        for source in self.sources:
            await self.receive(source)
        self.assertEqual(
            [(m["data"]["user"], m["data"]["message"]) for m in self.messages()],
            [("Paz", "Hola")] * 4,
        )

    async def test_06_time(self):
        for source in self.sources:
            await self.receive(source)
            event = self.messages()[-1]
            self.assertTrue(event["id"])
            self.assertIsNotNone(datetime.fromisoformat(event["timestamp"]).tzinfo)

    async def test_07_disabled(self):
        for source in self.sources:
            await self.receive(source)
        self.ai.assert_not_awaited()
        self.assertEqual(len(self.messages()), 4)

    async def test_08_empty(self):
        for source in self.sources:
            await self.receive(source, text="  ")
        self.assertFalse(self.messages())

    async def test_09_duplicates(self):
        for source in ("twitch", "tiktok"):
            await self.receive(source)
            await self.receive(source)
        self.assertEqual(len(self.messages()), 2)

    async def test_10_same_content(self):
        for source in self.sources:
            await self.receive(source)
            await self.receive(source, 2)
        self.assertEqual(len(self.messages()), 8)

    async def test_11_concurrent(self):
        await asyncio.gather(*(self.receive(source) for source in self.sources))
        self.assertCountEqual([m["source"] for m in self.messages()], self.sources)

    async def test_12_order(self):
        for source in reversed(self.sources):
            await self.receive(source)
        self.assertEqual(
            [m["source"] for m in self.messages()], list(reversed(self.sources))
        )

    async def test_13_identity(self):
        self.assertEqual(
            [identity.viewer_key(s, 42) for s in self.sources],
            ["tiktok:42", "twitch:42", "kick:42", "youtube:42"],
        )

    async def test_14_recall(self):
        from app.domain.long_memory import recall

        rows = [
            {"category": "viewer", "viewer": s + ":42", "text": "Paz prefiere " + s}
            for s in self.sources
        ]
        for row in rows:
            self.assertEqual(recall(rows, "Paz", {}, "free", row["viewer"]), [row])

    async def test_15_personality(self):
        turns = [identity.Turn("Paz", "Hola", [], s + ":42") for s in self.sources]
        self.assertIn("Habla con calma", identity.chat_prompt("Habla con calma", turns))

    async def test_16_smart(self):
        from app.domain.smart_chat import Participation

        p = Participation()
        self.assertFalse(p.accept("¿Cómo estás?", "Sandy", {"frequency": 0}))
        self.assertTrue(p.accept("Sandy, ¿cómo estás?", "Sandy", {"frequency": 0}))

    async def test_17_command(self):
        self.settings.update(
            feature_flags={}, chat_trigger_mode="command", chat_command="!luna"
        )
        await self.receive("tiktok")
        await self.receive("tiktok", 2, "!luna Hola")
        self.ai.assert_awaited_once()
        self.assertEqual(len(self.messages()), 2)

    async def test_18_batch(self):
        self.settings.update(feature_flags={}, chat_trigger_mode="batch", chunk_size=2)
        await self.receive("tiktok")
        self.ai.assert_not_awaited()
        await self.receive("tiktok", 2, "otro")
        self.assertEqual(len(self.ai.await_args.args[0]), 2)
        self.assertEqual(len(self.messages()), 2)

    async def test_19_duplicate_ai(self):
        self.settings["feature_flags"]["chat_replies"] = True
        with patch.object(kick, "response_sandy", return_value=None) as ai:
            await asyncio.gather(self.receive("kick"), self.receive("kick"))
            ai.assert_awaited_once()
        self.assertEqual(len(self.messages()), 1)

    async def test_21_moderated(self):
        self.block.return_value = True
        await self.receive("kick")
        self.assertFalse(self.messages())

    async def test_22_accounts(self):
        from app.controllers.websocket.websocket_server import manager
        from app.core.ports.websocket_port import WebsocketPort
        from app.core.use_cases.eventsub_use_case import EventSubUseCase

        a = await manager.connect_stream("first")
        b = await manager.connect_stream("second")
        self.addAsyncCleanup(manager.disconnect_stream, a, "first")
        self.addAsyncCleanup(manager.disconnect_stream, b, "second")
        port = AsyncMock(spec=WebsocketPort)
        port.broadcast_message.side_effect = manager.broadcast
        await EventSubUseCase(port).publish_avatar_trigger(
            "chat_message",
            {"user": "Paz", "message": "Hola"},
            source="kick",
            user_id="first",
        )
        self.assertEqual(a.get_nowait()["source"], "kick")
        self.assertTrue(b.empty())

    async def test_23_disconnect(self):
        from app.services import tiktok

        await self.receive("tiktok")
        await tiktok.stop(self.uid)
        for source in self.sources[1:]:
            await self.receive(source)
        self.assertEqual([m["source"] for m in self.messages()], list(self.sources))

    async def test_24_reconnect(self):
        await self.receive("youtube")
        self.youtube = yt.YouTubeEventHandler(self.uid, AsyncMock())
        await self.receive("youtube")
        await self.receive("youtube", 2)
        self.assertEqual(len(self.messages()), 2)

    async def test_25_burst(self):
        from app.controllers.websocket.websocket_server import ConnectionManager

        manager = ConnectionManager()
        queue = await manager.connect_stream(self.uid)
        for i in range(500):
            await manager.broadcast({"id": i, "source": self.sources[i % 4]}, self.uid)
        self.assertEqual(queue.qsize(), 100)
        self.assertEqual(
            [queue.get_nowait()["id"] for _ in range(100)], list(range(400, 500))
        )

    async def test_26_stop(self):
        from app.services import tiktok

        with (
            patch.object(tiktok.store, "get_tiktok", return_value="demo"),
            patch.object(tiktok, "StudioClient") as factory,
        ):
            client = factory.return_value
            client.start = AsyncMock(
                return_value=asyncio.get_running_loop().create_future()
            )
            client.disconnect = AsyncMock()
            await tiktok.start(self.uid)
            await asyncio.sleep(0)
            await tiktok.stop(self.uid)
            client.disconnect.assert_awaited_once()
            self.assertIsNone(tiktok.supervision(self.uid))

    async def test_retry_after_kick_auth_failure(self):
        with (
            patch.object(kick.auth, "authenticate_kick", side_effect=ConnectionError()),
            self.assertRaises(ConnectionError),
        ):
            await self.receive("kick")
        await self.receive("kick")
        self.assertEqual(len(self.messages()), 1)

    async def test_retry_after_sse_failure(self):
        for source in self.sources:
            self.send.side_effect = ConnectionError()
            with self.assertRaises(ConnectionError):
                await self.receive(source)
            self.send.side_effect = None
            self.send.reset_mock()
            await self.receive(source)
            await self.receive(source)
            self.assertEqual(len(self.messages()), 1, source)

    async def test_arrival_before_moderation(self):
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def slow(*args):
            entered.set()
            await gate.wait()
            return False

        self.block.side_effect = slow
        first = asyncio.create_task(self.receive("kick"))
        await asyncio.wait_for(entered.wait(), 1)
        await self.receive("tiktok")
        gate.set()
        await first
        ordered = sorted(
            self.messages(), key=lambda m: datetime.fromisoformat(m["timestamp"])
        )
        self.assertEqual([m["source"] for m in ordered], ["kick", "tiktok"])

    async def test_separate_batches(self):
        self.settings.update(feature_flags={}, chat_trigger_mode="batch", chunk_size=2)
        with (
            patch.object(kick, "response_sandy", return_value=None) as k,
            patch.object(yt, "response_sandy", return_value=None) as y,
            patch.object(yt, "try_local_task", return_value=False),
        ):
            for source, ai in (("kick", k), ("youtube", y)):
                await self.receive(source)
                ai.assert_not_awaited()
            for source, ai in (("kick", k), ("youtube", y)):
                await self.receive(source, 2, "otro")
                self.assertEqual(
                    [turn.text for turn in ai.await_args.args[0]], ["Hola", "otro"]
                )
                ai.assert_awaited_once()

    async def test_concurrent_redelivery_after_failure(self):
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def publish(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                await resume.wait()
                raise ConnectionError

        self.send.side_effect = publish
        first = asyncio.create_task(self.receive("kick"))
        await asyncio.wait_for(entered.wait(), 1)
        retry = asyncio.create_task(self.receive("kick"))
        await asyncio.sleep(0)
        resume.set()
        with self.assertRaises(ConnectionError):
            await first
        await retry
        await self.receive("kick")
        self.assertEqual(self.send.await_count, 2)

    async def test_batch_cleared_after_mode_switch(self):
        self.settings.update(feature_flags={}, chat_trigger_mode="batch", chunk_size=2)
        with patch.object(kick, "response_sandy", return_value=None) as ai:
            await self.receive("kick")
            self.settings.update(chat_trigger_mode="command", chat_command="!sandy")
            await self.receive("kick", 2)
            self.settings.update(chat_trigger_mode="batch")
            await self.receive("kick", 3)
            ai.assert_not_awaited()
            await self.receive("kick", 4)
            ai.assert_awaited_once()
