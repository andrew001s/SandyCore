import unittest
from unittest.mock import patch, AsyncMock
from app.services import autonomy as auto
from app.services import long_memory as memory


class AutonomyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = {"long_memory": {"enabled": True}}
        self.rows = []
        self.snapshot = self.enterContext(
            patch.object(memory, "snapshot", return_value=("free", 1, self.rows))
        )

    async def prompt(self):
        return await auto.instructions(
            "owner", self.settings, "streamer: jugaremos Zelda"
        )

    async def test_11_recent(self):
        self.assertIn("jugaremos Zelda", await self.prompt())
        self.settings["conversation_memory_enabled"] = False
        self.assertNotIn("Zelda", await self.prompt())

    async def test_12_pending(self):
        self.rows.extend(
            [
                dict(category="pending", text="Probar mapa"),
                dict(category="creator", text="Juego Halo"),
            ]
        )
        self.assertIn("Probar mapa", await self.prompt())
        self.assertNotIn("Juego Halo", await self.prompt())

    async def test_13_creator(self):
        self.rows.append(dict(category="creator", text="Me gusta Halo"))
        self.assertIn("Me gusta Halo", await self.prompt())

    async def test_14_inactive(self):
        self.rows.append(dict(category="creator", text="Secreto", active=False))
        self.assertNotIn("Secreto", await self.prompt())

    async def test_15_off(self):
        self.rows.append(dict(category="creator", text="Juego Halo"))
        self.settings["long_memory"]["creator"] = False
        self.assertNotIn("Halo", await self.prompt())
        self.snapshot.reset_mock()
        self.settings["long_memory"]["enabled"] = False
        await self.prompt()
        self.snapshot.assert_not_awaited()

    async def test_16_private(self):
        for category in ("viewer", "pending"):
            self.rows.append(dict(category=category, text="Privado", viewer="kick:2"))
        self.assertNotIn("Privado", await self.prompt())

    async def test_17_persona(self):
        self.assertIn("personalidad", await self.prompt())

    async def test_19_short(self):
        self.assertIn("una o dos frases", await self.prompt())

    async def test_20_no_vision(self):
        self.assertIn("pantalla", await self.prompt())

    async def test_29_cloud(self):
        from app.services import gemini as g
        from app.models.message_model import MessageModel
        from unittest.mock import MagicMock

        payload = MessageModel(source="autonomous", message="Inicia un tema")
        for provider in ("gemini", "openrouter"):
            settings = {"ai_provider": provider, "smart_chat": {"autonomy": True}}
            calls = []

            async def stream(message, prompt, stop):
                calls.append(prompt)
                yield "Hola."

            client = MagicMock(generate_text_stream=stream)
            with patch.object(
                g, "load_effective_settings", return_value=settings
            ), patch.object(g, "_get_ai_client", return_value=client), patch.object(
                g, "mark_activity"
            ), patch.object(
                g, "client_gemini_order"
            ) as classify:
                result = "".join(
                    [
                        s
                        async for s in g.stream_sandy_shandrew(
                            payload.message, "owner", source=payload.source
                        )
                    ]
                )
                self.assertEqual(result, "Hola.")
                self.assertEqual(len(calls), 1)
                self.assertIn("una o dos frases", calls[0])
                classify.assert_not_called()

    async def test_30_local_context(self):
        from app.services import gemini as g
        from app.controllers.http.gemini_router import local_voice_context
        from app.models.message_model import MessageModel
        from unittest.mock import MagicMock

        self.settings["smart_chat"] = {"autonomy": True}
        with patch.object(
            g, "load_effective_settings", return_value=self.settings
        ), patch.object(memory, "enqueue") as enqueue:
            response = await local_voice_context(
                MessageModel(message="Inicia un tema", source="autonomous"),
                MagicMock(user_id="owner"),
            )
            self.assertIn("una o dos frases", response["context"]["system_prompt"])
            enqueue.assert_not_called()

    async def test_33_no_orders(self):
        from app.services import gemini as g
        from unittest.mock import MagicMock

        async def stream(message, prompt, stop):
            yield "Hola."

        settings = {"smart_chat": {"autonomy": True}}
        with patch.object(
            g, "load_effective_settings", return_value=settings
        ), patch.object(
            g, "_get_ai_client", return_value=MagicMock(generate_text_stream=stream)
        ), patch.object(
            g, "mark_activity"
        ), patch.object(
            g, "client_gemini_order"
        ) as classify, patch.object(
            g, "_record_exchange"
        ) as record, patch.object(
            memory, "enqueue"
        ) as enqueue:
            _ = [
                s
                async for s in g.stream_sandy_shandrew(
                    "cambia el título", "owner", source="autonomous"
                )
            ]
            classify.assert_not_called()
            record.assert_not_called()
            enqueue.assert_not_called()

    async def test_37_save(self):
        from app.models.client_settings_model import ClientSettingsModel
        from app.services import client_settings as service

        settings = ClientSettingsModel(
            smart_chat={"autonomy": True, "frequency": 10}
        ).model_dump(exclude_unset=True)
        with patch.object(
            service, "load_effective_settings", return_value={}
        ), patch.object(service, "upsert_user_settings") as write:
            await service.save_effective_settings(settings, "owner")
            self.assertEqual(
                write.call_args.args[1]["smart_chat"],
                {"frequency": 10, "autonomy": True},
            )

    async def test_26_cloud_priority(self):
        from app.services import gemini as g

        self.settings["smart_chat"] = {"autonomy": True}
        with patch.object(
            g, "load_effective_settings", return_value=self.settings
        ), patch.object(g, "client_gemini", return_value="Hola"), patch.object(
            g, "mark_activity"
        ), patch.object(
            g, "WebsocketAdapter"
        ) as adapter:
            send = AsyncMock()
            adapter.return_value.broadcast_message = send
            await g.response_gemini_events("Evento", "owner")
            signals = [c.args[0] for c in send.await_args_list]
            self.assertEqual([s["active"] for s in signals], [True, False])
            self.assertEqual(signals[0]["id"], signals[1]["id"])
