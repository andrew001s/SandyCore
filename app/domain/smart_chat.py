from functools import lru_cache
import random
import re
from collections import deque
from difflib import SequenceMatcher
from time import monotonic


def normalize(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def repeated(clean, recent, now):
    return any(
        now - stamp < 45 and (clean == old or (
            min(len(clean), len(old)) >= 16 and SequenceMatcher(None, clean, old).ratio() >= 0.9
        ))
        for stamp, old in recent
    )


def smart_prompt(prompt: str) -> str:
    base = prompt.replace("Si ninguno merece respuesta, elige el menos vacío y responde breve.", "")
    return base + (
        "\nDecide si vale la pena intervenir. Si el mensaje es para otra persona, "
        "ya lo respondiste o no aportas nada, escribe únicamente [[SILENCIO]] "
        "sin reacción ni explicación. En otro caso, responde directamente y evita repetirte."
    )


class Participation:
    def __init__(self):
        self.inputs = deque(maxlen=12)
        self.outputs = deque(maxlen=6)
        self.busy = False
        self.last_reply = float("-inf")

    def publish(self, response: str, options: dict) -> bool:
        if re.search(r"\[\s*\[?\s*silencio\s*\]?\s*\]", response, re.I):
            return False
        clean = normalize(re.sub(r"\[\[\s*REACTION:[^]]*\]\]", "", response, flags=re.I))
        now = monotonic()
        if not clean or (options.get("deduplicate", True) and repeated(clean, self.outputs, now)):
            return False
        self.outputs.append((now, clean))
        self.last_reply = now
        return True

    def accept(self, text: str, name: str, options: dict) -> bool:
        clean = normalize(re.sub(r"https?://\S+", "", text, flags=re.I))
        if not clean or re.fullmatch(r"(?:(?:[jh][aeiou])|ha|xd|\s)+[jh]?", clean):
            return False
        if re.fullmatch(r"(\w+)(?: \1){3,}", clean):
            return False
        first = normalize(name).split()
        mentioned = bool(first and re.search(rf"(?<!\w){re.escape(first[0])}(?!\w)", text.casefold()))
        if not mentioned and re.match(r"^\s*@\w", text):
            return False
        now = monotonic()
        if now - self.last_reply < options.get("cooldown", 5):
            return False
        if options.get("deduplicate", True) and repeated(clean, self.inputs, now):
            return False
        if not (mentioned and options.get("mentions", True)):
            if random.randrange(100) >= options.get("frequency", 100):
                return False
        self.inputs.append((now, clean))
        return True


@lru_cache(maxsize=256)
def participation(user_id: str, name: str) -> Participation:
    return Participation()
