import asyncio
from collections import deque
from dataclasses import dataclass

from TikTokLive.events import SubNotifyEvent

from app.services.tiktok_gifts import Gift
from app.services.tiktok_subscriptions import successful


@dataclass
class SubscriptionBatch:
    first: SubNotifyEvent
    count: int


class Windows:
    def __init__(self, gifts):
        self.gifts = gifts
        self.recent = deque(maxlen=500)
        self.items = {}
        self.timers = {}

    def collect(self, key, item, callback):
        if key not in self.items:
            self.items[key] = []

            def flush():
                self.timers.pop(key)
                for value in self.items.pop(key):
                    asyncio.create_task(callback(value))

            self.timers[key] = asyncio.get_running_loop().call_later(5, flush)
        self.items[key].append(item)

    def gift(self, event, callback):
        gift = self.gifts.accept(event)
        if not gift:
            return
        self.collect("gift", gift, callback)
        items = self.items["gift"]
        if len(items) >= 5 or items[0].collective:
            same = all(x.gift_id == gift.gift_id and x.name == gift.name for x in items)
            items[:] = [
                Gift(
                    "grupo",
                    gift.name if same else "regalos variados",
                    sum(x.count for x in items),
                    sum(x.diamonds for x in items),
                    gift.gift_id if same else 0,
                    True,
                )
            ]

    def subscription(self, event, callback):
        if not successful(event):
            return
        if event.common and event.common.msg_id:
            if event.common.msg_id in self.recent:
                return
            self.recent.append(event.common.msg_id)
        self.collect("sub", event, callback)
        items = self.items["sub"]
        if isinstance(items[0], SubscriptionBatch):
            items[0].count += 1
            items.pop()
        elif len(items) >= 3:
            items[:] = [SubscriptionBatch(items[0], len(items))]
