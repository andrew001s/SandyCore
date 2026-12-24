import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from TikTokLive.events import CommentEvent, ConnectEvent
from TikTokLive.proto import CommonMessageData
from TikTokLive.proto.custom_proto import ExtendedUser

from app.services import tiktok


def comment(text="Hola", mid=123):
    return CommentEvent(
        content=text,
        user=ExtendedUser(id=42, nickname="Paz", unique_id="paz"),
        common=CommonMessageData(msg_id=mid),
    )


class LiveChat(unittest.IsolatedAsyncioTestCase):
    async def listen(self, uid="alice"):
        self.enterContext(patch.object(tiktok.store, "get_tiktok", return_value="demo"))
        client = self.enterContext(patch.object(tiktok, "StudioClient")).return_value
        handlers = {}
        client.add_listener.side_effect = handlers.__setitem__
        client.disconnect = AsyncMock()
        ready = asyncio.Event()

        async def start():
            handlers[ConnectEvent](ConnectEvent("demo", 1))
            ready.set()
            return asyncio.create_task(asyncio.Event().wait())

        client.start = AsyncMock(side_effect=start)
        await tiktok.start(uid)
        self.addAsyncCleanup(tiktok.stop, uid)
        await asyncio.wait_for(ready.wait(), 1)
        return handlers[CommentEvent]

    async def test_01_receives_comments(self):
        handler = await self.listen()
        with patch(
            "app.services.tiktok_chat.Chat.receive", new_callable=AsyncMock
        ) as receive:
            event = comment()
            await handler(event)
            receive.assert_awaited_once_with(event)

    async def test_02_identity(self):
        from app.services.tiktok_chat import to_turn

        turn = to_turn(comment(" Hola Sandy "))
        self.assertEqual(
            (turn.name, turn.text, turn.viewer), ("Paz", "Hola Sandy", "tiktok:42")
        )

    async def test_03_empty(self):
        from app.services.tiktok_chat import to_turn

        self.assertIsNone(to_turn(comment("  \n ")))

    async def test_04_account_settings(self):
        a, b = await self.listen("alice"), await self.listen("bob")
        with patch(
            "app.services.client_settings.load_effective_settings",
            return_value={"feature_flags": {"chat_replies": False}},
        ) as load:
            await a(comment())
            await b(comment())
            self.assertEqual(
                [c.args[0] for c in load.await_args_list], ["alice", "bob"]
            )

    async def eligible(self, text, **settings):
        from app.services.tiktok_chat import Chat

        handler = await self.listen()
        with (
            patch(
                "app.services.client_settings.load_effective_settings",
                return_value=settings,
            ),
            patch.object(Chat, "answer", new_callable=AsyncMock) as answer,
        ):
            await handler(comment(text))
            return answer

    async def test_05_chat_disabled(self):
        answer = await self.eligible("Hola", feature_flags={"chat_replies": False})
        answer.assert_not_awaited()

    async def test_06_voice_disabled(self):
        answer = await self.eligible(
            "Hola", feature_flags={"voice_replies": False}, ai_provider="local"
        )
        answer.assert_not_awaited()

    async def test_07_custom_command(self):
        answer = await self.eligible(
            "!LUNA hola Paz", chat_trigger_mode="command", chat_command="!luna"
        )
        self.assertEqual(answer.await_args.args[0].text, "hola Paz")

    async def test_08_no_command(self):
        answer = await self.eligible(
            "!lunatic hola", chat_trigger_mode="command", chat_command="!luna"
        )
        answer.assert_not_awaited()

    def studio(self, **options):
        from app.services import gemini

        self.settings = {
            "ai_provider": "gemini",
            "gemini_api_key": "fake",
            "persona_profile": {"name": "Luna"},
            **options,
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
        self.addCleanup(gemini.participation.cache_clear)
        self.enterContext(patch.object(gemini, "_record_exchange"))
        self.enterContext(patch.object(gemini, "mark_activity"))
        self.enterContext(patch.object(gemini, "generate_context", return_value=""))
        self.enterContext(patch.object(gemini.long_memory, "context", return_value=""))
        self.enterContext(patch.object(gemini.long_memory, "enqueue"))
        adapter = self.enterContext(patch("app.adapters.gemini_adapter.GeminiAdapter"))
        self.generate = adapter.return_value.generate_text = AsyncMock(
            return_value="¡Hola Paz!"
        )
        self.relay = self.enterContext(
            patch("app.services.ai_relay.dispatch_task", return_value=True)
        )
        self.ws = self.enterContext(
            patch("app.adapters.websocket_adapter.WebsocketAdapter.broadcast_message")
        )

    async def test_09_frequency(self):
        self.studio(chat_trigger_mode="smart", smart_chat={"frequency": 0})
        handler = await self.listen()
        await handler(comment("¿Qué juego es?"))
        self.generate.assert_not_awaited()
        self.settings["smart_chat"]["frequency"] = 100
        await handler(comment("¿En qué nivel estás?", 124))
        self.generate.assert_awaited_once()

    async def test_10_cooldown(self):
        self.studio(
            chat_trigger_mode="smart", smart_chat={"frequency": 100, "cooldown": 30}
        )
        handler = await self.listen()
        with patch("app.domain.smart_chat.monotonic", return_value=100) as clock:
            await handler(comment("¿Estás jugando?"))
            clock.return_value = 101
            await handler(comment("¿Qué comiste?", 124))
            self.generate.assert_awaited_once()
            clock.return_value = 131
            await handler(comment("¿Hay partida hoy?", 125))
            self.assertEqual(self.generate.await_count, 2)

    async def test_11_persona(self):
        self.studio(persona_profile={"name": "MoraAzul"})
        await (await self.listen())(comment())
        self.assertIn("MoraAzul", self.generate.await_args.args[1])

    async def test_12_gemini(self):
        self.studio()
        await (await self.listen())(comment("¿Qué tal?"))
        self.assertEqual(self.generate.await_args.args[0], "Paz: ¿Qué tal?")
        self.relay.assert_not_awaited()

    async def test_13_local(self):
        self.studio(ai_provider="local")
        with patch(
            "app.adapters.browser_relay_adapter.BrowserRelayAdapter.generate_text",
            new_callable=AsyncMock,
            return_value="respuesta alternativa",
        ) as fallback:
            await (await self.listen())(comment())
            self.relay.assert_awaited_once()
            self.assertEqual(self.relay.await_args.args[0], "alice")
            self.assertEqual(self.relay.await_args.kwargs["message"], "Paz: Hola")
            fallback.assert_not_awaited()
            self.generate.assert_not_awaited()

    def sent(self, kind):
        return [
            (c.args[0], c.args[1])
            for c in self.ws.await_args_list
            if c.args[0]["type"] == kind
        ]

    async def test_14_speech(self):
        self.studio()
        await (await self.listen())(comment())
        self.assertEqual(
            [(event["text"], uid) for event, uid in self.sent("speech")],
            [("¡Hola Paz!", "alice")],
        )

    async def test_15_avatar_trigger(self):
        self.studio()
        await (await self.listen())(comment())
        [(event, owner)] = self.sent("avatar_trigger")
        self.assertEqual(
            (owner, event["source"], event["trigger"]),
            ("alice", "tiktok", "chat_message"),
        )
        self.assertEqual(event["data"], {"user": "Paz", "message": "Hola"})

    async def test_16_duplicate_delivery(self):
        self.studio()
        handler = await self.listen()
        await asyncio.gather(handler(comment()), handler(comment()))
        self.generate.assert_awaited_once()
        self.assertEqual(len(self.sent("speech")), 1)
        self.assertEqual(len(self.sent("avatar_trigger")), 1)
        await handler(comment(mid=456))
        self.assertEqual(len(self.sent("speech")), 2)

    async def test_17_provider_failure_does_not_stop_chat(self):
        self.studio()
        handler = await self.listen()
        self.generate.side_effect = [RuntimeError("fallo del proveedor"), "Volví"]
        await handler(comment())
        self.assertEqual(tiktok.status("alice"), "connected")
        await handler(comment("¿Sigues ahí?", 124))
        self.assertIn("Volví", [e["text"] for e, _ in self.sent("speech")])

    async def test_18_stop_discards_pending_and_new(self):
        self.studio()
        handler = await self.listen()
        generating = asyncio.Event()
        resume = asyncio.Event()

        async def delayed(*args):
            generating.set()
            await resume.wait()
            return "Respuesta tardía"

        self.generate.side_effect = delayed
        pending = asyncio.create_task(handler(comment()))
        await asyncio.wait_for(generating.wait(), 1)
        await tiktok.stop("alice")
        resume.set()
        await asyncio.gather(pending, return_exceptions=True)
        await handler(comment("otro", 124))
        self.generate.assert_awaited_once()
        self.assertEqual(self.sent("speech"), [])

    async def test_19_unlink_ignores_old_listener(self):
        self.studio()
        handler = await self.listen()
        with patch.object(tiktok.store, "delete_tiktok"):
            await tiktok.configure("alice", None)
        await handler(comment())
        self.ws.assert_not_awaited()
        self.generate.assert_not_awaited()

    async def test_20_youtube_and_tiktok(self):
        from app.services.youtube.events.handler import YouTubeEventHandler
        from app.services.youtube.events.models import YouTubeAuthor, YouTubeTextMessage

        self.studio(feature_flags={"moderation": False})
        handler = await self.listen()
        youtube = YouTubeEventHandler("alice", AsyncMock())
        event = YouTubeTextMessage(
            "123",
            "textMessageEvent",
            author=YouTubeAuthor("Sol", "42"),
            text="Buen día",
        )
        with patch(
            "app.services.youtube.events.handler.load_effective_settings",
            return_value=self.settings,
        ):
            await asyncio.gather(handler(comment()), youtube.handle_event(event, "yt"))
        self.assertCountEqual(
            [e["source"] for e, _ in self.sent("avatar_trigger")], ["youtube", "tiktok"]
        )
        self.assertCountEqual(
            [c.args[0] for c in self.generate.await_args_list],
            ["Paz: Hola", "Sol: Buen día"],
        )
        self.assertEqual([uid for _, uid in self.sent("speech")], ["alice", "alice"])
