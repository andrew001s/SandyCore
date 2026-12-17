import unittest
from unittest.mock import patch, AsyncMock


class SmartTests(unittest.IsolatedAsyncioTestCase):
    def test_other_prompts_unchanged(self):
        from app.domain.prompts import build_prompt_bundle
        previous = build_prompt_bundle({})
        smart = build_prompt_bundle({"chat_trigger_mode":"smart"})
        for channel in ("vtuber_shandrew", "mod", "events", "rewards", "assist"):
            self.assertEqual(previous[channel], smart[channel])

    async def test_kick(self):
        from app.services.kick.events import webhook_handler as kick
        request = AsyncMock()
        request.body.return_value = b'{"sender":{"username":"Mar"},"content":"hey"}'
        with patch.object(kick, "_header", return_value="chat.message.sent"), \
             patch.object(kick.auth, "verify_webhook_signature", return_value=True), \
             patch.object(kick, "_resolve_user_id_from_subscription", return_value=("stream",False)), \
             patch.object(kick, "load_effective_settings", return_value={"chat_trigger_mode":"smart"}), \
             patch.object(kick.auth, "authenticate_kick"), patch.object(kick, "event_use_case", AsyncMock()) as events, \
             patch.object(kick, "check_banned_words", return_value=False), \
             patch.object(kick, "response_sandy", return_value="") as generate:
            result = await kick.handle_kick_webhook(request)
            self.assertEqual(result.status_code, 200)
            generate.assert_awaited_once()
            events.handle_events.assert_not_awaited()

    async def test_youtube(self):
        from types import SimpleNamespace
        from app.services.youtube.events import handler as yt
        from app.services.youtube.events.models import YouTubeAuthor
        events = AsyncMock()
        handler = yt.YouTubeEventHandler("stream", AsyncMock(), event_use_case=events)
        event = SimpleNamespace(text="hey", author=YouTubeAuthor(display_name="Mar"), event_id="1")
        settings = {"chat_trigger_mode":"smart", "feature_flags":{"moderation":False}}
        with patch.object(yt, "load_effective_settings", return_value=settings), \
             patch.object(yt, "try_local_task") as relay, patch.object(yt, "response_sandy", return_value="") as generate:
            await handler._handle_text_message(event, "stream")
            generate.assert_awaited_once()
            relay.assert_not_awaited()
            events.handle_events.assert_not_awaited()

    async def test_twitch(self):
        from types import SimpleNamespace
        from app.services.twitch.chat import chat_handler as chat
        session = chat.TwitchChatSession("stream")
        settings = {"chat_trigger_mode":"smart", "feature_flags":{"moderation":False}, "chunk_size":4}
        with patch.object(chat, "load_effective_settings", return_value=settings), \
             patch.object(session, "_schedule_channel_emote_refresh"), \
             patch.object(chat.avatar_trigger_use_case, "publish_avatar_trigger"), \
             patch.object(chat, "try_local_task") as relay, \
             patch.object(chat, "response_sandy", return_value="") as generate, \
             patch.object(session, "_reply") as reply:
            await session.on_message(SimpleNamespace(user=SimpleNamespace(name="Mar"), text="hey", room=None))
            generate.assert_awaited_once()
            relay.assert_not_awaited()
            reply.assert_not_awaited()

    async def test_silence(self):
        from app.services import gemini
        from app.domain.chat_identity import Turn
        settings = {"chat_trigger_mode":"smart", "smart_chat":{"frequency":100}, "ai_provider":"local"}
        with patch.object(gemini, "load_effective_settings", return_value=settings), \
             patch.object(gemini, "_background_ai_response", return_value="[[SILENCIO]] [[REACTION:none]]") as generate, \
             patch.object(gemini, "_record_exchange") as record, patch.object(gemini, "mark_activity") as mark:
            reply = await gemini.response_sandy([Turn("Mar", "¿Jugamos?", [])], "silent")
            self.assertFalse(reply)
            generate.assert_awaited_once()
            self.assertIn("[[SILENCIO]]", generate.call_args.args[1])
            record.assert_not_awaited()
            mark.assert_not_awaited()

    def test_replies(self):
        from app.domain.smart_chat import Participation
        p = Participation()
        self.assertTrue(p.publish("Hola, ¿cómo estás? [[REACTION:happy]]", {}))
        self.assertFalse(p.publish("hola como estás? [[REACTION:none]]".replace("como", "cómo"), {}))
        self.assertTrue(p.publish("Hola, ¿cómo estás?", {"deduplicate":False}))

    def test_smart_prompt(self):
        from app.domain.prompts import BASE_PROMPT_VTUBER
        from app.domain.smart_chat import smart_prompt
        prompt = smart_prompt(BASE_PROMPT_VTUBER)
        self.assertIn("[[SILENCIO]]", prompt)
        self.assertNotIn("elige el menos vacío", prompt)
        self.assertNotIn("SILENCIO", BASE_PROMPT_VTUBER)

    def test_cooldown(self):
        from app.domain.smart_chat import Participation
        policy = Participation()
        with patch("app.domain.smart_chat.monotonic", return_value=14):
            policy.last_reply = 10
            self.assertFalse(policy.accept("Sandy hola", "Sandy", {"cooldown":5}))
            self.assertTrue(policy.accept("Sandy hola", "Sandy", {"cooldown":4}))

    def test_frequency(self):
        from app.domain.smart_chat import Participation
        with patch("random.randrange", return_value=65):
            self.assertFalse(Participation().accept("pregunta", "Sandy", {"frequency":50}))
            self.assertTrue(Participation().accept("pregunta", "Sandy", {"frequency":70}))
            self.assertTrue(Participation().accept("Sandy hola", "Sandy", {"frequency":0}))
            self.assertFalse(Participation().accept("Sandy hola", "Sandy", {"frequency":0,"mentions":False}))

    def test_mentions(self):
        from app.domain.smart_chat import Participation
        self.assertTrue(Participation().accept("@SANDY hola", "Sandy Mimoré", {}))
        self.assertFalse(Participation().accept("@SandyFans hola", "Sandy", {}))

    def test_other_people(self):
        from app.domain.smart_chat import Participation
        self.assertFalse(Participation().accept("@Pepe jugamos mañana", "Sandy", {}))

    def test_duplicates(self):
        from app.domain.smart_chat import Participation
        policy = Participation()
        self.assertTrue(policy.accept("Sandy, ¿qué juego prefieres?", "Sandy", {}))
        self.assertFalse(policy.accept("sandy qué juego prefieres hoy", "Sandy", {}))
        self.assertTrue(policy.accept("sandy qué juego prefieres", "Sandy", {"deduplicate":False}))

    def test_noise(self):
        from app.domain.smart_chat import Participation
        policy = Participation()
        for text in ("🤣🤣", "jajajajaja", "!!!!!!", "spam spam spam spam", "https://spam.test"):
            self.assertFalse(policy.accept(text, "Sandy", {}), text)
        self.assertTrue(policy.accept("¿Cómo estás?", "Sandy", {}))

    async def test_settings(self):
        from app.services import client_settings as cs
        from app.models.client_settings_model import ClientSettingsModel
        values = dict(frequency=0, cooldown=0, deduplicate=False, mentions=False)
        payload = ClientSettingsModel(chat_trigger_mode="smart", smart_chat=values)
        with patch.object(cs, "get_user_settings", return_value=None) as get, \
             patch.object(cs, "upsert_user_settings") as put, \
             patch.object(cs, "encrypt_secret_map", side_effect=lambda data, keys: data):
            await cs.save_effective_settings(payload.model_dump(exclude_unset=True), "smart-test")
            get.return_value = put.call_args.args[1]
            saved = await cs.load_effective_settings("smart-test")
            cs.invalidate_settings_cache("smart-test")
            self.assertEqual(saved["chat_trigger_mode"], "smart")
            self.assertEqual(saved["smart_chat"], values)

