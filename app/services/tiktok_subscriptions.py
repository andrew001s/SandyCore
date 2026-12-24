import sys
from collections import deque

from pydantic.dataclasses import rebuild_dataclass
from TikTokLive.events import BarrageEvent, SubNotifyEvent
from TikTokLive.proto import (
    BarrageMessageBarrageType,
    GiftSource,
    MessageType,
    OldSubscribeStatus,
    SubscribingStatus,
    WebcastBarrageMessage,
)

from app.adapters.websocket_adapter import WebsocketAdapter
from app.core.use_cases.eventsub_use_case import EventSubUseCase
from app.services import client_settings, gemini


def successful(event: SubNotifyEvent) -> bool:
    # Los valores por defecto de un mensaje vacío son SUB_SUCCESS y FIRST.
    if not event.user and not (event.common and event.common.msg_id):
        return False
    if event.subscribing_status in (
        SubscribingStatus.CIRCLE_CANCEL,
        SubscribingStatus.REFUND,
        SubscribingStatus.IN_GRACE_PERIOD,
        SubscribingStatus.NOT_IN_GRACE_PERIOD,
    ):
        return False
    return event.message_type == MessageType.SUB_SUCCESS


class Subscriptions:
    def __init__(self, uid: str):
        self.uid = uid
        self.recent = deque(maxlen=500)
        # TikTokLive 7.0.1: resolver referencias del proto en el módulo
        # que lo define, no en el de la subclase BarrageEvent.
        rebuild_dataclass(
            WebcastBarrageMessage,
            _types_namespace=vars(sys.modules[WebcastBarrageMessage.__module__]),
        )

    async def receive(self, event: SubNotifyEvent | BarrageEvent):
        if isinstance(event, BarrageEvent):
            gift = event.subscribe_gift_param
            if (
                event.msg_type == BarrageMessageBarrageType.SUBSCRIBE_GIFT
                and gift
                and gift.show_gift_sub_count
                and gift.gift_sub_count > 1
            ):
                message = f"Agradece el regalo de {gift.gift_sub_count} suscripciones de TikTok sin mencionar nombres"
                await self.react(event, message, 1.0, "tiktok_subscription_batch")
            return
        if not successful(event):
            return
        gifted = event.gift_source in (
            GiftSource.USER_BUY_RANDOM,
            GiftSource.USER_BUY_SPECIFIC,
            GiftSource.PLATFORM,
        )
        renewal = not gifted and event.old_subscribe_status == OldSubscribeStatus.RESUB
        action = "renovación" if renewal else "nueva suscripción"
        if gifted:
            action = "suscripción regalada"
        message = f"Agradece la {action} de TikTok"
        viewer = (event.user.nickname or event.user.unique_id) if event.user else ""
        if gifted:
            tracking = event.event_tracking
            sender = tracking.gift_sub_sender_id if tracking else 0
            if not sender or not event.user or event.user.id != sender:
                viewer = ""
        if viewer:
            message += f" de {viewer}"
        else:
            message += " sin mencionar nombres"
        if gifted:
            message += " sin indicar destinatarios ni cantidades"
        if renewal and event.sub_month > 0:
            message += (
                f" ({event.sub_month} {'mes' if event.sub_month == 1 else 'meses'})"
            )
        elif renewal:
            message += " sin indicar antigüedad"
        intensity = 0.9 if gifted else (0.85 if renewal else 0.8)
        await self.react(event, message, intensity, "tiktok_subscription")

    async def react(
        self,
        event: SubNotifyEvent | BarrageEvent,
        message: str,
        intensity: float,
        source: str,
    ):
        if event.common and event.common.msg_id:
            if event.common.msg_id in self.recent:
                return
            self.recent.append(event.common.msg_id)
        settings = await client_settings.load_effective_settings(self.uid)
        flags = client_settings.resolve_feature_flags(settings)
        if not flags["events"] or not flags["voice_replies"]:
            return
        response = await gemini.response_gemini_events(message, self.uid)
        if response:
            await EventSubUseCase(WebsocketAdapter()).handle_events(
                "reaction",
                message,
                response,
                user_id=self.uid,
                source=source,
                reaction_intensity=intensity,
            )
