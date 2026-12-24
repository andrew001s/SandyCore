import asyncio
from collections import deque
from time import monotonic

from TikTokLive.events import FollowEvent, LikeEvent, ShareEvent

from app.adapters.websocket_adapter import WebsocketAdapter
from app.core.use_cases.eventsub_use_case import EventSubUseCase
from app.services import client_settings, gemini

EVENTS = {FollowEvent: "follow", LikeEvent: "like", ShareEvent: "share"}
COOLDOWNS = {FollowEvent: 10, LikeEvent: 60, ShareEvent: 15}


def like_message(reached: int, milestone: int, prompt: str) -> str:
    prompt = prompt.replace("{siguiente_meta}", str(reached + milestone))
    return with_prompt(
        f"Celebra los {reached} likes en TikTok",
        prompt.replace("{likes}", str(reached)),
    )


def viewer_message(kind: str, viewer: str, prompt: str) -> str:
    action = "compartir el directo" if kind == "share" else "seguir el canal"
    message = (
        f"Agradece a {viewer} por {action} en TikTok"
        if viewer
        else f"Agradece a quien acaba de {action} en TikTok"
    )
    return with_prompt(message, prompt.replace("{usuario}", viewer or "alguien"))


def with_prompt(message: str, prompt: str) -> str:
    if prompt.strip():
        return f"{message}\nInstrucciones del streamer: {prompt.strip()}"
    return message


class Social:
    def __init__(self, uid: str, submit=None):
        self.submit = submit
        self.uid = uid
        self.likes = 0
        self.last_reaction = {}
        self.recent = deque(maxlen=500)
        self.counts = {}
        self.incoming = {}
        self.timers = {}
        self.flushing = set()

    def schedule(self, kind, delay):
        if kind not in self.timers:

            def trigger():
                self.timers.pop(kind)
                task = asyncio.create_task(self.flush(kind))
                self.flushing.add(task)
                task.add_done_callback(self.flushing.discard)

            self.timers[kind] = asyncio.get_running_loop().call_later(delay, trigger)

    async def flush(self, kind):
        count = self.counts.pop(kind)
        self.last_reaction[kind] = monotonic()
        settings = await client_settings.load_effective_settings(self.uid)
        rule = settings.get("tiktok_social", {}).get(EVENTS[kind], {})
        prompt = rule.get("prompt", "")
        if kind is LikeEvent:
            reached, milestone = count
            await self.say(like_message(reached, milestone, prompt), "tiktok_like")
            return
        label = "seguidores" if kind is FollowEvent else "compartidos"
        message = with_prompt(
            f"Agradece colectivamente los {count} {label} de TikTok sin inventar nombres",
            prompt.replace("{usuario}", "el grupo"),
        )
        await self.say(message, f"tiktok_{EVENTS[kind]}")

    async def say(self, message, source):
        if self.submit:
            priority = {"tiktok_follow": 8, "tiktok_share": 7, "tiktok_like": 5}[source]
            return await self.submit(priority, self.generate, message, source)
        await self.generate(message, source)

    async def generate(self, message, source):
        settings = await client_settings.load_effective_settings(self.uid)
        rule = settings.get("tiktok_social", {}).get(source.removeprefix("tiktok_"), {})
        flags = client_settings.resolve_feature_flags(settings)
        if (
            not rule.get("enabled", True)
            or not flags["events"]
            or not flags["voice_replies"]
        ):
            return
        response = await gemini.response_gemini_events(message, self.uid)
        if response:
            await EventSubUseCase(WebsocketAdapter()).handle_events(
                "reaction", message, response, user_id=self.uid, source=source
            )

    def duplicate(self, event):
        if event.common and event.common.msg_id:
            key = (type(event), event.common.msg_id)
            if key in self.recent:
                return True
            self.recent.append(key)
        return False

    def offer(self, event, callback):
        # Una entrega por tipo mientras se resuelven los ajustes del primer evento.
        if self.duplicate(event):
            return
        kind = type(event)
        if kind in self.incoming:
            self.incoming[kind] += max(0, event.count) if kind is LikeEvent else 1
            return
        self.incoming[kind] = 0
        task = asyncio.create_task(callback(event))
        self.flushing.add(task)
        task.add_done_callback(self.flushing.discard)

    async def receive(self, event):
        kind = type(event)
        if kind not in self.incoming and self.duplicate(event):
            return
        try:
            settings = await client_settings.load_effective_settings(self.uid)
        finally:
            extra = self.incoming.pop(kind, 0)
        rule = settings.get("tiktok_social", {}).get(EVENTS[type(event)], {})
        flags = client_settings.resolve_feature_flags(settings)
        if (
            not rule.get("enabled", True)
            or not flags["events"]
            or not flags["voice_replies"]
        ):
            return
        if isinstance(event, LikeEvent):
            milestone = rule.get("milestone", 1000)
            previous = self.likes // milestone
            self.likes += max(0, event.count)
            first = self.likes // milestone
            self.likes += extra
            if self.likes // milestone == previous:
                return
        now = monotonic()
        cooldown = rule.get("cooldown", COOLDOWNS[type(event)])
        last = self.last_reaction.get(type(event))
        if last is not None and now - last < cooldown:
            if isinstance(event, LikeEvent):
                self.counts[LikeEvent] = (
                    self.likes // milestone * milestone,
                    milestone,
                )
                self.schedule(LikeEvent, cooldown - (now - last))
            else:
                kind = type(event)
                self.counts[kind] = self.counts.get(kind, 0) + 1 + extra
                self.schedule(kind, cooldown - (now - last))
            return
        if timer := self.timers.pop(type(event), None):
            timer.cancel()
            self.counts.pop(type(event), None)
        self.last_reaction[type(event)] = now
        if isinstance(event, LikeEvent):
            source = "tiktok_like"
            latest = self.likes // milestone
            reached = (first if first > previous else latest) * milestone
            if latest * milestone > reached:
                self.counts[kind] = (latest * milestone, milestone)
                self.schedule(kind, cooldown)
            message = like_message(reached, milestone, rule.get("prompt", ""))
        else:
            if extra:
                self.counts[kind] = extra
                self.schedule(kind, cooldown)
            viewer = (event.user.nickname or event.user.unique_id) if event.user else ""
            source = f"tiktok_{EVENTS[type(event)]}"
            message = viewer_message(
                EVENTS[type(event)], viewer, rule.get("prompt", "")
            )
        await self.say(message, source)
