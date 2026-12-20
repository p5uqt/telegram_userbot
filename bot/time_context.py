"""Время и контекст дня для подсказок модели."""
import random
from datetime import datetime

from .config import P

_NOW_DEFAULTS = {
    "night": ["can't sleep, scrolling my phone", "still up even though I have to wake up early"],
    "morning_weekday": ["just woke up, getting ready", "drinking coffee, can barely keep my eyes open"],
    "morning_weekend": ["just woke up, can't think straight", "lying in bed, don't wanna get up"],
    "day_weekday": ["busy with my usual stuff, took a short break", "having lunch"],
    "day_weekend": ["lounging at home, doing nothing", "watching a series, got distracted"],
    "evening": ["just got home, thinking about what to eat", "resting after the day"],
    "late": ["lying in bed, watching YouTube", "sitting at my computer", "ordered food, waiting for it"],
}


_HOUR_NOM = ("двенадцать", "час", "два", "три", "четыре", "пять", "шесть", "семь", "восемь",
             "девять", "десять", "одиннадцать")
_HOUR_GEN = ("двенадцатого", "первого", "второго", "третьего", "четвёртого", "пятого", "шестого",
             "седьмого", "восьмого", "девятого", "десятого", "одиннадцатого")
_WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
               "сентября", "октября", "ноября", "декабря")


def _day_part(h: int) -> str:
    return "ночи" if h < 4 else "утра" if h < 12 else "дня" if h < 17 else "вечера"


def spoken_time(now: datetime) -> str:
    """Время так, как его говорят вслух: «полдвенадцатого вечера», «почти полночь».
    Слабая модель сама 23:27 в слова переводит с ошибками («почти одиннадцать»)."""
    h, m = now.hour, now.minute
    nxt = (h + 1) % 24

    def whole(hour: int) -> str:
        if hour == 0:
            return "полночь"
        if hour == 12:
            return "полдень"
        return f"{_HOUR_NOM[hour % 12]} {_day_part(hour)}"

    if m < 5:
        return whole(h)  # 23:03 — это всё ещё «одиннадцать вечера», точные цифры идут рядом
    if m < 23:
        return f"начало {_HOUR_GEN[nxt % 12]} {_day_part(h)}"
    if m < 38:
        return f"пол{_HOUR_GEN[nxt % 12]} {_day_part(h)}"
    if m < 53:
        left = {40: "двадцати", 45: "пятнадцати", 50: "десяти"}[min((40, 45, 50), key=lambda x: abs(x - m))]
        return f"без {left} {_HOUR_NOM[nxt % 12]} {'ночи' if nxt == 0 else _day_part(nxt)}"
    return f"почти {whole(nxt)}"


def time_hint(now: datetime | None = None) -> str:
    """Готовая строка о текущем времени для модели — чтобы она ничего не считала сама."""
    now = now or datetime.now()
    h12 = now.hour % 12 or 12
    return (f"сейчас {now.strftime('%H:%M')} ({h12}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'}), "
            f"словами «{spoken_time(now)}», {_WEEKDAYS[now.weekday()]}, {now.day} {_MONTHS_GEN[now.month - 1]} "
            f"{now.year}. Это справка на фоне: сам время, время суток и день недели НЕ упоминай и не "
            "вставляй в реплики («в среду вечером такой…» - нельзя), только если собеседник прямо "
            "спросил про время/день/планы или это действительно нужно по смыслу. Если упоминаешь - "
            "только по этим данным, сам не считай и не противоречь тому, что уже писал про время выше")


def now_context() -> str:
    """What the owner is 'doing' right now — something to share about themselves.
    Stable within an hour, so they don't contradict themselves in one conversation."""
    now = datetime.now()
    rnd = random.Random(now.strftime("%Y%m%d%H"))
    h, weekend = now.hour, now.weekday() >= 5
    if 0 <= h < 5:
        key = "night"
    elif h < 10:
        key = "morning_weekend" if weekend else "morning_weekday"
    elif h < 16:
        key = "day_weekend" if weekend else "day_weekday"
    elif h < 20:
        key = "evening"
    else:
        key = "late"
    mine = P.get("now_activities")
    mine = mine if isinstance(mine, dict) else {}
    opts = mine.get(key) or mine.get(key.split("_")[0]) or _NOW_DEFAULTS[key]
    if isinstance(opts, str):
        opts = [opts]
    return (f"It's {now.strftime('%H:%M')} now ({spoken_time(now)}), {'weekend' if weekend else 'a weekday'}. "
            f"I'm currently: {rnd.choice(opts)}. On 'how are you' a simple 'good' is enough; if they ask directly "
            "what I'm doing — a short mention is fine.")


