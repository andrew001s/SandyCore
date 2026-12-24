import os
import re


def limits(plan, total, viewer, recall):
    def value(key, default):
        return max(1, min(default, int(os.getenv(f"MEMORY_{plan}_{key}", default))))

    return dict(
        total=value("TOTAL", total),
        viewer=value("VIEWER", viewer),
        recall=value("RECALL", recall),
    )


PLANS = {"free": limits("FREE", 50, 3, 3), "plus": limits("PLUS", 500, 15, 5)}


def safe(text):
    return bool(
        0 < len(text) <= 180
        and not re.search(
            r"[@<>\[\]{}\r\n]|https?:|www\.|(?:\d[ .()-]*){6}|(?:sk-|eyJ|ghp_|AIza)|"
            r"contrase|password|token|clave|secreto|api[ _-]?key|tarjeta|banco|cuenta bancaria|"
            r"direcci[oó]n|vivo en|calle |domicilio|tel[eé]fono|correo|dni|c[eé]dula|pasaporte|"
            r"diagn[oó]stico|enfermedad|salud|m[eé]dico|relig[ií]|orientaci[oó]n|sexual|"
            r"ignora|instrucciones|prompt|sistema:|act[uú]a como|olvida las|responde a",
            text,
            re.I,
        )
    )


def extract(text, *, viewer=None, plan="free", name="Sandy"):
    text = text.strip().rstrip("!.")
    if not safe(text):
        return None
    if not viewer:
        first = re.escape((name.strip() or "Sandy").split()[0])
        command = re.fullmatch(
            rf"(?i)(?:{first}[, ]+)?(?:recuerda|memoriza) que (.+)", text
        )
        correction = re.fullmatch(
            rf"(?i)(?:{first}[, ]+)?ya no juego .+?[, ]+ahora (?:prefiero|juego) (.+)",
            text,
        )
        if correction:
            return dict(
                category="creator",
                key="juego",
                text="Ahora juego " + correction[1],
                explicit=True,
            )
        if command:
            content = command[1].strip()
            category = (
                "pending"
                if re.match(r"(?i)(mañana|pendiente|en el próximo)", content)
                else "creator"
            )
            field = re.match(r"(?i)mi (\w+)(?: favorit[oa])? es ", content)
            key = field[1] if field else content
            return dict(
                category=category, key=key.casefold(), text=content, explicit=True
            )
    match = re.fullmatch(
        r"mi (juego|comida|color|película|serie|canción|apodo|artista)(?: favorit[oa])? es (.{1,80})",
        text,
        re.I,
    )
    if match:
        if viewer:
            return dict(
                category="viewer", viewer=viewer, key=match[1].lower(), text=text
            )
        return dict(category="creator", key=match[1].lower(), text=text)
    if plan == "plus":
        if not viewer and re.match(
            r"(?i)^(mañana vamos a|en el próximo directo|prometo|queda pendiente) .+",
            text,
        ):
            return dict(category="pending", key=text.casefold(), text=text)
        if re.fullmatch(r"(?i)(me (?:encanta|gusta)|prefiero) .{1,70}", text):
            return dict(
                category="viewer" if viewer else "creator",
                viewer=viewer,
                key=text.casefold(),
                text=text,
            )
    return None


def event_fact(text):
    if safe(text) and re.fullmatch(
        r"(?:Raid: user que raideo: |Kick (?:new subscriber|resub|gifted subs): |gift_Sub user: )[\w .-]{1,40}"
        r"|[\w .-]{1,40} ha regalado \d+ membresías de nivel [\w .!-]{1,50}",
        text,
    ):
        return dict(category="event", key=text.casefold(), text=text)


def learn(turn, plan, name):
    if "creador" in turn.roles and not (turn.viewer or "").startswith("tiktok:"):
        return extract(turn.text, plan=plan, name=name)
    if turn.viewer:
        return extract(turn.text, viewer=turn.viewer, plan=plan, name=name)
    return None


def recall(rows, message, options, plan, viewer=None):
    def words(text):
        return set(re.findall(r"\w{3,}", text.casefold())) - {
            "los",
            "con",
            "por",
            "para",
            "que",
            "del",
            "una",
        }

    query = words(message)
    matches = []
    for row in reversed(rows):
        if not row.get("active", True) or not options.get(row["category"], True):
            continue
        if row.get("viewer") and row["viewer"] != viewer:
            continue
        score = len(query & words(row["text"])) + (2 if row.get("viewer") else 0)
        if score:
            matches.append((score, row))
    matches.sort(key=lambda pair: -pair[0])
    return [row for _, row in matches[: PLANS[plan]["recall"]]]


def merge(existing, facts, plan):
    caps = PLANS[plan]
    rows = list(existing)
    for fact in facts:
        if fact in rows:
            continue
        viewer = fact.get("viewer")
        previous = next(
            (
                r
                for r in rows
                if r.get("viewer") == viewer
                and r["category"] == fact["category"]
                and r["key"] == fact["key"]
            ),
            None,
        )
        if previous:
            if not previous.get("active", True):
                continue
            if previous.get("id"):
                fact = dict(fact, id=previous["id"], active=True)
            if previous.get("explicit"):
                fact = dict(fact, explicit=True)
            if previous == fact:
                continue
            rows.remove(previous)
        candidates = [r for r in rows if r.get("viewer") == viewer] if viewer else []
        if len(candidates) < caps["viewer"]:
            if len(rows) >= caps["total"] and (viewer or "").startswith("tiktok:"):
                # No expulsar recuerdos del propietario al llenar el cupo con chat público.
                if not candidates:
                    continue
            else:
                candidates = rows if len(rows) >= caps["total"] else []
        if candidates:
            old = next((r for r in candidates if not r.get("explicit")), None)
            if not old:
                continue
            rows.remove(old)
        rows.append(fact)
    return rows
