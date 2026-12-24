from collections import deque
from datetime import UTC, datetime

from TikTokLive.events import CommentEvent

from app.adapters.websocket_adapter import WebsocketAdapter
from app.core.use_cases.eventsub_use_case import EventSubUseCase
from app.domain.chat_identity import Turn, chat_text, roles, viewer_key
from app.services import client_settings, gemini
from app.services.chat_delivery import delivery
from app.services.moderator import is_banned


def to_turn(event: CommentEvent) -> Turn | None:
    text = (event.content or "").strip()
    if not text:
        return None
    user = event.user
    name = (user.nickname or user.unique_id) if user else None
    viewer = viewer_key("tiktok", user.id) if user else None
    identity = event.user_identity
    badges = (
        roles(
            owner=identity.is_anchor,
            moderator=identity.is_moderator_of_anchor,
            subscriber=identity.is_subscriber_of_anchor,
        )
        if identity
        else []
    )
    return Turn(name or "Espectador", text, badges, viewer)


class Chat:
    def __init__(self, uid: str):
        self.uid = uid
        self.recent: deque[int] = deque(maxlen=500)
        self.batch: list[Turn] = []
        self.events = EventSubUseCase(WebsocketAdapter())

    async def receive(self, event: CommentEvent):
        received_at = datetime.now(UTC).isoformat(timespec="microseconds")
        turn = to_turn(event)
        if not turn:
            return
        message_id = event.common.msg_id if event.common else None
        async with delivery(
            self.uid, "tiktok", message_id, recent=self.recent
        ) as accepted:
            if not accepted:
                return
            settings = await client_settings.load_effective_settings(self.uid)
            if is_banned(turn.text, settings):
                return
            await self.events.publish_avatar_trigger(
                "chat_message",
                {"user": turn.name, "message": turn.text},
                received_at=received_at,
                user_id=self.uid,
                source="tiktok",
            )

        flags = client_settings.resolve_feature_flags(settings)
        if not flags["chat_replies"] or not flags["voice_replies"]:
            self.batch.clear()
            return
        command = client_settings.resolve_chat_command(settings)
        if command:
            self.batch.clear()
            text = client_settings.extract_command_message(turn.text, command)
            if not text:
                return
            turn.text = text
        await self.answer(turn, settings)

    async def answer(self, turn: Turn, settings: dict):
        if settings.get("chat_trigger_mode") == client_settings.CHAT_TRIGGER_BATCH:
            self.batch.append(turn)
            if len(self.batch) < client_settings.resolve_chunk_size(settings):
                return
            turns, self.batch = self.batch, []
        else:
            self.batch.clear()
            turns = [turn]

        # Sin identidad estable el rol del canal tampoco autoriza la memoria.
        remember = all(turn.viewer for turn in turns)
        if (
            settings.get("ai_provider") == "local"
            and settings.get("chat_trigger_mode") != "smart"
            and await gemini.try_local_task(
                "chat", turns, "vtuber", self.uid, use_long_memory=remember
            )
        ):
            return
        response = await gemini.response_sandy(
            turns, self.uid, use_long_memory=remember
        )
        if response:
            await self.events.handle_events(
                "speech", chat_text(turns), response, user_id=self.uid
            )
