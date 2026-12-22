import unittest
from unittest.mock import patch
from app.models import client_settings_model as schema


class Options(unittest.IsolatedAsyncioTestCase):
    def test_defaults(self):
        prefs = schema.AutonomyOptions()
        self.assertEqual(
            (prefs.silence, prefs.interval, prefs.limit, prefs.initiative),
            (90, 5, 1, True),
        )

    async def test_account(self):
        from app.services import client_settings as cs

        payload = schema.ClientSettingsModel(
            smart_chat={"autonomy": True, "options": {"interval": 7}}
        )
        with patch.object(cs, "load_effective_settings", return_value={}), patch.object(
            cs, "upsert_user_settings"
        ) as write:
            await cs.save_effective_settings(
                payload.model_dump(exclude_none=True), "alice"
            )
            owner, data = write.call_args.args
            self.assertEqual(
                (owner, data["smart_chat"]["options"]["interval"]), ("alice", 7)
            )

    def test_silence(self):
        for n in (14, 601):
            with self.assertRaises(ValueError):
                schema.AutonomyOptions(silence=n)
        for n in (15, 600):
            self.assertEqual(schema.AutonomyOptions(silence=n).silence, n)

    def test_interval(self):
        for n in (0, 31):
            with self.assertRaises(ValueError):
                schema.AutonomyOptions(interval=n)
        for n in (1, 30):
            self.assertEqual(schema.AutonomyOptions(interval=n).interval, n)

    def test_limit(self):
        for n in (0, 4):
            with self.assertRaises(ValueError):
                schema.AutonomyOptions(limit=n)
        for n in (1, 3):
            self.assertEqual(schema.AutonomyOptions(limit=n).limit, n)

    def test_topics(self):
        data = dict(
            idle=False, history=False, pending=False, new_topics=False, events=True
        )
        self.assertEqual(
            schema.AutonomyOptions(**data).model_dump(exclude_unset=True), data
        )

    def test_triggers(self):
        self.assertEqual(schema.AutonomyOptions(triggers=["raid"]).triggers, ["raid"])
        with self.assertRaises(ValueError):
            schema.AutonomyOptions(triggers=["chat_message"])

    async def prompt(self, rows=None, enabled=True, **prefs):
        from app.services import autonomy as auto

        settings = {
            "smart_chat": {"options": prefs},
            "long_memory": {"enabled": enabled},
        }
        with patch.object(
            auto.long_memory, "snapshot", return_value=("free", 1, rows or [])
        ):
            return await auto.instructions(
                "alice", settings, "streamer: partida de Halo"
            )

    async def test_history(self):
        self.assertNotIn("Halo", await self.prompt(history=False))
        self.assertIn("Halo", await self.prompt())

    async def test_pending(self):
        rows = [dict(category="pending", text="Explorar el bosque")]
        self.assertNotIn("bosque", await self.prompt(rows, pending=False))
        self.assertIn("bosque", await self.prompt(rows))

    async def test_new(self):
        self.assertNotIn("propón", await self.prompt(new_topics=False))

    async def test_disabled_fact(self):
        self.assertNotIn(
            "bosque",
            await self.prompt([dict(category="pending", text="bosque", active=False)]),
        )

    async def test_disabled_memory(self):
        self.assertNotIn(
            "bosque",
            await self.prompt([dict(category="pending", text="bosque")], enabled=False),
        )

    async def test_no_topics(self):
        self.assertFalse(await self.prompt(history=False, new_topics=False))
        from app.services import gemini as g

        settings = {
            "smart_chat": {
                "autonomy": True,
                "options": {"new_topics": False, "history": False},
            }
        }
        with patch.object(
            g, "load_effective_settings", return_value=settings
        ), patch.object(g, "_get_ai_client") as client:
            self.assertEqual(await g.build_local_context("alice", spontaneous=True), {})
            self.assertEqual(
                [
                    s
                    async for s in g.stream_sandy_shandrew(
                        "habla", "alice", source="autonomous"
                    )
                ],
                [],
            )
            client.assert_not_called()

    async def test_event_instructions(self):
        from app.services import autonomy

        settings = {
            "smart_chat": {
                "options": {"idle": False, "events": True, "triggers": ["raid"]}
            }
        }
        topic = await autonomy.instructions("owner", settings, "", event="raid")
        self.assertIn("raid", topic)
        self.assertIn("No repitas", topic)
        self.assertFalse(
            await autonomy.instructions("owner", settings, "", event="follow")
        )
        self.assertFalse(await autonomy.instructions("owner", settings, ""))

    async def test_event_routes(self):
        from app.controllers.http import gemini_router as api
        from app.services import gemini as g
        from app.models.message_model import MessageModel
        from unittest.mock import MagicMock

        settings = {
            "smart_chat": {
                "autonomy": True,
                "options": {"idle": False, "events": True, "triggers": ["raid"]},
            }
        }
        request = MessageModel(
            message="Inicia un tema", source="autonomous", event="raid"
        )
        owner = MagicMock(user_id="owner")
        prompts = []

        async def stream(message, prompt, stop):
            prompts.append(prompt)
            yield "Hola."

        with patch.object(
            g, "load_effective_settings", return_value=settings
        ), patch.object(
            g, "_get_ai_client", return_value=MagicMock(generate_text_stream=stream)
        ), patch.object(
            g, "mark_activity"
        ):
            ctx = await api.local_voice_context(request, owner)
            self.assertIn("raid", ctx["context"]["system_prompt"])
            response = await api.gemini_stream(request, owner)
            _ = [c async for c in response.body_iterator]
            self.assertIn("raid", prompts[0])
