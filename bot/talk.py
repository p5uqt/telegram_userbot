"""Разбор переписки: что написал собеседник, о чём уже спрашивали, подсказки модели под ситуацию."""
import random
import re
import sys
from datetime import datetime, timedelta

from .config import ANON_NAME, CFG, P
from . import llm, mymedia, postprocess, prompt, recognize


def is_english(history: list[str]) -> bool:
    """Собеседник пишет по-английски: в последнем его сообщении латиницы больше, чем кириллицы.
    Одно русское слово («i know привет lol») язык не переключает; короткое («ok», «))», «лол»)
    само не решает — добавляем предыдущие его сообщения (до 3), пока не наберётся 6 букв."""
    lat = cyr = checked = 0
    for t in map(_history_turn, reversed(history)):
        if not t or t[0] != "user":
            continue
        lat += len(re.findall(r"[a-zA-Z]", t[1]))
        cyr += len(re.findall(r"[а-яёА-ЯЁіїєґІЇЄҐ]", t[1]))
        checked += 1
        if lat + cyr >= 6 or checked >= 3:
            break
    return lat > cyr and lat >= 2


def pick_lang(ru: list[str], en: list[str] | None, history: list[str]) -> list[str]:
    return en if en and is_english(history) else ru

ANON_FOUND_RE = re.compile(r"Собеседник найден", re.I)
ANON_END_RE = re.compile(r"закончил|закончили", re.I)  # the conversation is over
ANON_IDLE_RE = re.compile(r"Ищем собеседника|остановлен|Вы не в диалоге", re.I)  # no partner, no action
# Only the bot's own service lines. Deliberately narrow: a stranger's "я закончил"
# must not be mistaken for "Собеседник закончил с вами связь".
ANON_SYSTEM_RE = re.compile(
    r"Собеседник найден|Ищем собеседника|Собеседник закончил|Вы закончили|Диалог завершен|"
    r"оставьте мнение|Вы не в диалоге|Вы уже в диалоге|У вас уже есть собеседник|Спасибо за отзыв",
    re.I)


_M_TOKENS = {"м", "m", "муж", "мужик", "мужчина", "парень", "пацан", "мальчик", "мч"}
_D_TOKENS = {"д", "d", "ж", "дев", "девушка", "девочка", "девчонка", "женщина", "жен"}
_ASK_TOKENS = {"мд", "дм", "мж", "жм", "md", "dm"}


def parse_md(text: str) -> tuple[str | None, bool]:
    """Анонимный «м/д»-сленг в коротком сообщении где угодно в строке:
    "привет м" / "м 20" / "ку, д" → пол собеседника; "мд?" / "м или д" / "ты м?" → спрашивает твой.
    Возвращает (boy|girl|None, спрашивает_ли_пол)."""
    t = (text or "").strip().lower()
    if not t or len(t) > 40:  # длинное предложение — не «м 19»-представление
        return None, False
    tokens = re.findall(r"[a-zа-яё]+", t)
    has_m = any(x in _M_TOKENS for x in tokens)
    has_d = any(x in _D_TOKENS for x in tokens)
    asks = any(x in _ASK_TOKENS for x in tokens)
    if asks or (has_m and has_d):
        return None, True  # "мд?" / "м или д?" — только вопрос
    gender = "boy" if has_m else "girl" if has_d else None
    if gender and "ты" in tokens and "?" in t:
        g_pos = next(i for i, x in enumerate(tokens) if x in _M_TOKENS | _D_TOKENS)
        if tokens.index("ты") < g_pos:
            return None, True   # "ты м?" — вопрос про тебя
        return gender, True     # "д, а ты?" — сказал свой и спрашивает твой
    return gender, False


def _my_g() -> tuple[str, str]:
    """(буква, описание) владельца для ответов на «м/д»."""
    return ("д", "ты девушка") if CFG["owner_gender"] == "f" else ("м", "ты парень")


def gender_note(text: str) -> str:
    """Явная подсказка модели, что значит «м»/«д» в последнем сообщении собеседника."""
    gender, asks = parse_md(text)
    who = {"boy": "собеседник написал «м» - он парень", "girl": "собеседник написал «д» - она девушка"}.get(gender)
    g, me_ = _my_g()
    if who and asks:
        return f"{who} и спрашивает твой пол. Ответь коротко «{g}» ({me_}) и продолжи разговор."
    if who:
        return f"{who}. Назови свой пол так же коротко - «{g}» ({me_}), если ещё не называл."
    if asks:
        return f"собеседник спрашивает, ты парень или девушка («мд»). Ответь коротко «{g}» и можешь спросить «а ты?»."
    return ""


AGE_RE = re.compile(r"(?:^|\W)(?:[мдmdж]\s*|мне\s+)([1-9]\d)(?!\d)|(?<!\d)([1-9]\d)\s*(?:лет|год)", re.I)


def known_facts(history: list[str], name: str) -> str:
    """Что собеседник уже сказал о себе (пол/возраст) — чтобы модель не переспрашивала."""
    gender = age = None
    for line in history:
        turn = _history_turn(line)
        if not turn or turn[0] != "user":
            continue
        g, _ = parse_md(turn[1])
        gender = g or gender
        m = AGE_RE.search(turn[1])
        if m:
            age = m.group(1) or m.group(2)
    parts = []
    if gender:
        parts.append("парень" if gender == "boy" else "девушка")
    if age:
        parts.append(f"ему/ей {age}")
    if not parts:
        return ""
    return ("Уже известно о собеседнике: " + ", ".join(parts)
            + ". Это НЕ спрашивай, спроси про что-то другое.")


# Чем владелец «занят сейчас» — по времени суток. Свои варианты: таблица [now_activities]
# в personality.toml (см. personality.example.toml); чего там нет — берётся отсюда.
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


SHORT_ANSWERS = re.compile(r"^(да|нет|ага|угу|ок|окей|норм|нормально|хз|ну|и|понятно|ясно|мм+|ну да|пон|а|ахах\w*|лол)\W*$", re.I)


_HELLO_RE = re.compile(r"^\W*(привет\w*|прив|здаров\w*|здравствуй\w*|хай|ку|добр\w+ (утро|день|вечер)|"
                       r"hi+|hey+|hello+|yo|good (morning|afternoon|evening))\b", re.I)


def _line_time(line: str) -> datetime | None:
    """Время из строки истории «[дд.мм ЧЧ:ММ] …» (год не пишется — восстанавливаем)."""
    m = re.match(r"\[(\d{2})\.(\d{2}) (\d{2}):(\d{2})\]", line)
    if not m:
        return None
    now = datetime.now()
    d, mo, h, mi = map(int, m.groups())
    try:
        t = now.replace(month=mo, day=d, hour=h, minute=mi, second=0, microsecond=0)
    except ValueError:
        return None
    return t.replace(year=now.year - 1) if t > now + timedelta(days=1) else t


def last_gap(history: list[str]) -> float:
    """Сколько часов прошло между последним сообщением собеседника и предыдущим сообщением в чате."""
    turns = [(l, _history_turn(l)) for l in history]
    turns = [(l, t) for l, t in turns if t]
    for i in range(len(turns) - 1, 0, -1):
        if turns[i][1][0] == "user":
            j = i
            while j > 0 and turns[j - 1][1][0] == "user":
                j -= 1  # начало последней пачки его сообщений
            if j == 0:
                return 0.0
            a, b = _line_time(turns[j - 1][0]), _line_time(turns[j][0])
            return (b - a).total_seconds() / 3600 if a and b else 0.0
    return 0.0


def gap_note(history: list[str]) -> str:
    gap = last_gap(history)
    if gap < CFG["gap_hours"]:
        return ""
    ago = f"{gap / 24:.0f} дн." if gap >= 36 else f"{gap:.0f} ч."
    return (f"С прошлого сообщения в этом чате прошло около {ago} — это новый заход в разговор. "
            "Если собеседник здоровается — просто поздоровайся в ответ как обычно, НЕ говори, "
            "что он уже здоровался или уже это писал, и не продолжай старую тему как будто паузы не было.")


def stale_note(history: list[str]) -> str:
    """Его последнее сообщение давно лежит без ответа (бот был выключен, чат был отключён,
    ответ попросили через tell спустя дни) — модель иначе отвечает так, будто оно пришло только что."""
    turns = [(l, t) for l, t in ((l, _history_turn(l)) for l in history) if t]
    if not turns or turns[-1][1][0] != "user":
        return ""
    sent = _line_time(turns[-1][0])
    if not sent:
        return ""
    hours = (datetime.now() - sent).total_seconds() / 3600
    if hours < CFG["gap_hours"]:
        return ""
    ago = f"{hours / 24:.0f} дн." if hours >= 36 else f"{hours:.0f} ч."
    return (f"Его последнее сообщение лежит без ответа уже около {ago} - ты отвечаешь с опозданием. "
            f"Не делай вид, что ответил{recognize._a()} сразу: можно в двух-трёх словах извиниться за задержку "
            f"(«сорри, пропал{recognize._a()}», «только увидел{recognize._a()}»), без объяснений и оправданий, и сразу ответить по делу.")


def user_repeats(history: list[str]) -> str | None:
    """Собеседник повторил своё прежнее сообщение/вопрос? Возвращает прежний текст.

    Учитывает время: старые сообщения за пределами окна не считаются, а приветствие
    после паузы в переписке — это новое приветствие, а не повтор.
    """
    theirs = [(_line_time(l), t[1]) for l, t in ((l, _history_turn(l)) for l in history)
              if t and t[0] == "user"]
    if len(theirs) < 2:
        return None
    last_t, last = theirs[-1]
    if _HELLO_RE.match(last) and last_gap(history) >= CFG["gap_hours"]:
        return None
    lw, lt = _qwords(last), _topics(last)
    for old_t, old in reversed(theirs[:-1]):
        if last_t and old_t and (last_t - old_t).total_seconds() > CFG["repeat_window_h"] * 3600:
            break  # дальше только ещё более старые
        ow = _qwords(old)
        if postprocess.norm_reply(old) == postprocess.norm_reply(last) and postprocess.norm_reply(last):
            return old
        if lw and ow and len(lw & ow) / len(lw | ow) >= 0.6:
            return old
        if "?" in last and "?" in old and lt and lt == _topics(old) and lt - {"сериалы", "музыка", "игры"}:
            return old
    return None


def repeat_note(history: list[str]) -> str:
    old = user_repeats(history)
    if not old:
        return ""
    return (f"Собеседник повторяет то, что уже писал раньше («{old}»). Ответь как живой "
            "человек, который это заметил: например «ты ж уже спрашивал» / «я ж говорил» "
            "и коротко повтори суть своего прошлого ответа другими словами, без обиды. "
            "Не делай вид, что слышишь это впервые.")


def unanswered(history: list[str]) -> list[str]:
    """Сообщения собеседника после последней реплики владельца (вся пачка)."""
    out: list[str] = []
    for t in map(_history_turn, history):
        if not t:
            continue
        if t[0] == "assistant":
            out = []
        else:
            out.append(t[1])
    return out


_BOT_Q_RE = re.compile(r"\b(бот|ботом|бота|не[йцим]р[оа]сет\w*|не[йцим]ронк\w*|нейро\w*|ии|ai|chatgpt|гпт|gpt|"
                       r"робот|чат ?гпт)\b|искусственн|\b(точно|реально|правда) сам\b|\bсам пишешь|\bживой\s+(ли\s+)?(ты|человек)", re.I)
def _is_bot_q(text: str) -> bool:
    return bool(_BOT_Q_RE.search(text) and re.search(r"\?|ты|реально|что ли|чтоли", text, re.I))


_MEET_RE = re.compile(r"встрет|увидимся|увидеться|погуля|пересеч[её]мся|созвон|позвон|попь[её]м|выпьем|"
                      r"по пиву|пивк|\bпив[оа]\b|сходим|пойд[её]м (в|на|гулять)|приезжай|приходи|в гости|"
                      r"на кофе|кофейк", re.I)


_MEDIA_ONLY_RE = re.compile(r"^(?:\[в ответ на [^\n]*?» ?\] )?\[(?:стикер|гифка)[^\]\n]*\]\s*$")


def media_only(pending: list[str]) -> bool:
    """В последней пачке только стикеры/гифки без текста."""
    return bool(pending) and all(_MEDIA_ONLY_RE.match(x.strip()) for x in pending)


STICKER_INTENTS = ("смех", "согласие", "спасибо_пока", "любовь", "грусть", "злость", "удивление",
                   "вопрос", "непонятно")
STICKER_SILENT = {"согласие", "спасибо_пока", "любовь", "непонятно"}
INTENT_NOTE = {
    "грусть": "ему грустно/хреново",
    "злость": "он злится или раздражён",
    "удивление": "он удивлён или в шоке",
    "вопрос": "он не понял или спрашивает «в смысле?»",
}


EMOJI_INTENT = {
    "смех": "😂🤣😆😹😄😁😅🙃",
    "согласие": "👍👌🤝✅💯👏🫡",
    "спасибо_пока": "🙏👋🫶",
    "любовь": "❤😍🥰😘💋💕💖😻🤗",
    "грусть": "😢😭😔😞🥺💔😿😥😩",
    "злость": "😡🤬😠😒🙄😤🖕",
    "удивление": "😱😳🤯😮😲🙀😨",
    "вопрос": "🤔❓🤨🧐",
}


async def sticker_intent(history: list[str]) -> str:
    """Что собеседник хотел сказать стикером/гифкой — одним словом из STICKER_INTENTS."""
    last = next((t[1] for t in map(_history_turn, reversed(history)) if t and t[0] == "user"), "")
    em = re.search(r"\[стикер#\d+ ([^\]]+)\]", last)
    if em:  # эмодзи, которое автор стикера к нему привязал, — самый надёжный сигнал
        for intent, chars in EMOJI_INTENT.items():
            if any(ch in em.group(1) for ch in chars):
                return intent
    ctx = [t for t in map(_history_turn, history) if t][-6:]
    lines = "\n".join(("Я" if r == "assistant" else "Он") + ": " + b for r, b in ctx)
    msgs = [
        {"role": "system", "content":
            "Определи, что собеседник хотел сказать последним стикером/гифкой в контексте переписки. "
            "Смотри на картинку, эмодзи стикера и на то, на что он отвечает. Ответь ОДНИМ словом "
            "из списка: " + ", ".join(STICKER_INTENTS) + ". «смех» - только если перед этим было "
            "что-то смешное и стикер смеётся. Если не уверен - «непонятно»."},
        prompt._with_photos({"role": "user", "content": lines}),
    ]
    try:
        if CFG["engine"] in ("openai", "llamacpp"):
            raw = await llm.llm_thread(llm._openai_call, msgs, 10)
        else:
            raw = await llm.llm_thread(llm._ollama_call, msgs)
    except Exception as exc:  # noqa: BLE001
        print(f"[sticker] не смог понять стикер: {exc}", file=sys.stderr)
        return "непонятно"
    word = llm.THINK_RE.sub("", raw).strip().lower()
    return next((x for x in STICKER_INTENTS if x.split("_")[0] in word), "непонятно")


_GREET_RE = re.compile(r"\s*(привет\w*|прив\b|здаров\w*|здравствуй\w*|хай\b|ку\b|добр\w+ (утро|день|вечер))", re.I)


# «что такое гс?», «туса это что?», «что значит кринж», «what's wyd» — короткий вопрос про слово
_WHAT_IS_RE = re.compile(
    r"^\W*(?:а\s+)?(?:что\s+(?:такое|значит|означает)|чё\s+(?:такое|значит)|what(?:'s| is| does))\s+\S+(?:\s+\S+)?\W*$"
    r"|^\W*(?!(?:ты|вы|он|она|они|я|мы|а|ну|и|это|так|вот)\b)\S+(?:\s+\S+)?\s*(?:-\s*)?"
    r"(?:это\s+(?:что|чё|как)|это\s+что\s+такое)\W*$", re.I)


def situation_note(pending: list[str], name: str, history: list[str]) -> str:
    """Подсказки под конкретные ситуации в последней пачке сообщений."""
    text = "\n".join(pending)
    parts = []
    if media_only(pending):
        return ""  # стикеры/гифки решает sticker_intent() в respond()
    if pending and _WHAT_IS_RE.match(pending[-1].strip()):
        parts.append("Он спрашивает, что значит слово. Ответь как друг в переписке - одним-тремя словами, "
                     "синонимом, без определения и без «это когда…»/«типа когда…» (например: «гс?» -> "
                     "«голосовое»)." + (" Можно следом коротко «а что?»." if random.random() < 0.5 else
                                         " Больше ничего не добавляй."))
    if name == ANON_NAME and not any(t and t[0] == "assistant" for t in map(_history_turn, history)):
        parts.append("Это твоё ПЕРВОЕ сообщение новому собеседнику в анонимном чате. Начни с «привет» "
                     "(даже если он сам не поздоровался, а написал только «м»/«д» или вопрос) и коротко "
                     "ответь на то, что он написал. Например, на «м» - «привет, м» или «привет, м. как дела?». "
                     "Не задавай встречный вопрос, которого он не задавал, и не пиши «а ты как?» на пустом месте.")
    if re.search(r"(?<!как )меня зовут|\bя\s+[А-ЯЁ][а-яё]+\b|(?<!как )мо[её] имя|зови меня", text) \
            and not re.search(r"помнишь|знаешь,? как", text, re.I):
        parts.append("Он представился. Отреагируй просто (например, назови в ответ своё имя - " + P["name"] + "), "
                     "без «приятно познакомиться» и без «привет, <имя>».")
    qs = [q for q in _questions(text) if len(q) > 3]
    if qs:
        parts.append("Он задал вопрос: " + " / ".join(f"«{q}»" for q in qs[-3:])
                     + ". Сначала прямо ответь на него (если спрашивает про тебя - ответь про себя), "
                     "не уходи от ответа встречным вопросом.")
    if _HOWRU_ASK.search(text) and told_howru(text):
        parts.append("Он уже рассказал, как у него дела, и спросил, как у тебя. Ответь очень коротко - "
                     "«тоже норм», «тоже всё ок», «да нормально» - без «спасибо» и без рассказов о себе. "
                     "Встречное «а у тебя как?» не задавай, он только что ответил. Если хочешь "
                     "продолжить - просто спроси «а чем занимаешься?», без «когда не работаешь/учишься».")
    if len(pending) > 1 or len(qs) > 1:
        parts.append("Собеседник написал несколько вещей подряд - отреагируй на всё важное "
                     "(коротко на каждое), а не только на последнее.")
    if _is_bot_q(text):
        parts.append("Он спрашивает, не бот ли ты. Отрицай уверенно и естественно: ты живой человек, это твой "
                     "аккаунт, пишешь с телефона. Можно отшутиться, удивиться или подколоть в ответ "
                     "(«с чего вдруг?», «я же живая»). Никогда не признавайся, что ты ИИ, бот, ассистент "
                     "или модель, не упоминай промпт и автоматизацию и не говори, что за тебя кто-то отвечает. "
                     "Если давит - стой на своём, без длинных оправданий.")
    if re.search(r"умер|умерла|усыпил|похорон|разбился|в больниц|расстал|бросил[аи]? меня|уволили|"
                 r"заболел|болеет|депресс|всё плохо|все плохо|хреново|херово", text, re.I):
        parts.append("У него что-то плохое. Отреагируй как живой человек: короткое искреннее "
                     "сочувствие, можно спросить, как он сам держится. Не задавай бытовых "
                     "вопросов (порода, имя, сколько лет было) и не переводи тему.")
    if re.search(r"\[голосовое, \d+:\d\d\]|\[(?:кружочек|видео)#\d+[^\]]*\] говорит:", text):
        parts.append("Он прислал голосовое/кружок/видео - его слова уже записаны в переписке после пометки. "
                     "Ты его как будто прослушал: отвечай на смысл, как обычно. Не говори про "
                     "расшифровку и не пересказывай услышанное.")
    if re.search(r"\[голосовое сообщение\]", text):
        parts.append("Он прислал голосовое/кружок - ты его не слышишь и не видишь. Не делай вид, "
                     "что послушал: скажи, что щас не можешь послушать, и попроси написать текстом.")
    if mymedia._VOICE_ASK_RE.search(text) and "voice" in mymedia.media_send() and any(
            it["kind"] == "voice" for it in mymedia.load_media().values()):
        ex = random.choice(("лови", "вот, слушай", "короче, слушай", "щас расскажу", "ну держи", "ок, слушай"))
        parts.append("Он просит голосовое. Если одно из твоих готовых голосовых из списка медиа подходит "
                     f"по смыслу - просто отправь его тегом [медиа: имя] (можно с парой слов, например «{ex}»): "
                     "это и есть голосовое, не пиши, что не можешь говорить или записать. "
                     "Только если ни одно не подходит - скажи текстом, что щас не можешь говорить.")
    elif mymedia._VOICE_ASK_RE.search(text):
        parts.append("Он просит голосовое. Ты сейчас не можешь записать голосовое - коротко скажи это "
                     "текстом (например, «щас не могу говорить, давай текстом») и продолжай разговор. "
                     "Никаких пометок вроде [голосовое] не пиши.")
    if re.search(r"одноразовое\]", text):
        parts.append("Он прислал одноразовое фото/видео - после твоего ответа оно исчезнет. "
                     "Отреагируй на него сейчас, как живой человек.")
    if _MEET_RE.search(text):
        parts.append("Он зовёт встретиться/созвониться. Не соглашайся и ничего не назначай: мягко "
                     "уйди от ответа («пока не знаю, посмотрим», «щас завал, потом как-нибудь»), "
                     "не спрашивай, где он живёт.")
    last_user = [t[1] for t in map(_history_turn, reversed(history)) if t and t[0] == "user"]
    if last_user and not re.search(r"[а-яёА-ЯЁ]", last_user[0]) and re.search(r"[a-zA-Z]{3}", last_user[0]):
        parts.append("Собеседник пишет по-английски - отвечай по-английски, как носитель лет 20 в "
                     "мессенджере: строчными, коротко, со сленгом в меру (lol, ngl, tbh, idk, rn, wyd). "
                     "Если не уверен, что значит его слово/сокращение/мем - переспроси "
                     "(«wait what's that lol»), не угадывай.")
    return " ".join(parts)


def stall_note(history: list[str]) -> str:
    """The other person answered briefly twice in a row — conversation is fading."""
    theirs = [t[1] for t in map(_history_turn, history) if t and t[0] == "user"][-2:]
    if len(theirs) == 2 and all(len(x) < 12 or SHORT_ANSWERS.match(x) for x in theirs):
        return ("The other person is giving short answers. You can calmly continue the conversation: "
                + random.choice(P["hook_ideas"]) + ". Simple, without trying to joke.")
    return ""


_Q_SPLIT = re.compile(r"\s*\n\s*|(?<=[.!?])\s+|,\s+(?=(?:а|и|ну|кстати|слушай)\s)")
_STOP = {"а", "и", "ты", "тебя", "тебе", "у", "в", "на", "что", "чё", "как", "ну", "вообще",
         "сейчас", "щас", "там", "это", "же", "по", "с", "то", "ли", "или", "из", "за", "о"}


_QWORD_RE = re.compile(
    r"^(?:(?:а|и|ну|кстати|кст|слушай|так)[, ]+)*(?:ты\s+|вообще\s+|у тебя\s+)?"
    r"(?:как|что|чё|чем|где|какой|какая|какое|какие|какую|каким|когда|сколько|куда|"
    r"откуда|зачем|почему|кто|на кого|любишь|есть ли|часто|давно)\b", re.I)


def _questions(text: str) -> list[str]:
    """Вопросы из текста — и с «?», и без него («а ты как проводишь время»)."""
    out = []
    for q in _Q_SPLIT.split(text or ""):
        q = q.strip()
        if q.endswith("?") or _QWORD_RE.match(q):
            out.append(q)
    return out


def _qwords(q: str) -> set[str]:
    # грубые «основы» слов: первые 5 букв, без служебных слов
    return {w[:5] for w in re.findall(r"[а-яёa-z]+", q.lower()) if w not in _STOP and len(w) > 2}


def asked_questions(history: list[str]) -> list[str]:
    out = []
    for line in history:
        t = _history_turn(line)
        if t and t[0] == "assistant":
            out += _questions(t[1].split("\n--- содержимое ---")[0])
    return out[-15:]


# темы вопросов: «чем увлекаешься» и «что делаешь когда не учишься» — одно и то же
Q_TOPICS = {
    "дела": r"как (дела|ты|сам[аи]?|жизнь|оно|настроение|день|делишки)|как у (тебя|вас)|"
            r"а у (тебя|вас) как|у тебя как|а ты как|ты как|как вы|чем занят|а у (тебя|вас)",
    "занятие": r"чем (ты )?занима|по жизни|учишься или работаешь",
    "специальность": r"на кого|где учишь|кем работ|какой курс",
    "хобби": r"увлека|хобби|свободн|провод\w* врем|врем\w* провод|когда не (учишь|работа)|в свободное|любишь делать|чем занят.* вечер|досуг",
    "сериалы": r"сериал|смотришь|фильм|кино|аниме",
    "музыка": r"музык|слушаешь|трек|песн",
    "игры": r"игра(ешь|ть)|игры|катаешь",
    "сейчас": r"что делаешь|чем занят(ь)?ся?\b|чё делаешь|чем щас",
    "возраст": r"сколько (тебе|лет)|возраст",
    "откуда": r"откуда|из какого|где живёшь|город",
    "планы": r"планы|выходны|вечером что",
}


def _topics(q: str) -> set[str]:
    q = q.lower()
    return {t for t, rx in Q_TOPICS.items() if re.search(rx, q)}


# «как у тебя / а ты как» — встречный вопрос про дела, который живой человек
# не задаёт, если собеседник только что сам рассказал, как у него дела
_HOWRU_ASK = re.compile(r"как (?:дела|ты|сам[аи]?|жизнь|оно|настроение|день|твои дела)|"
                        r"как у (?:тебя|вас)|а у (?:тебя|вас)|а ты как|ты как|\bа ты\b|чем занят", re.I)
_HOWRU_ANSWER = re.compile(
    r"^(?:ну\s+|та\s+|да\s+|тоже\s+)*(?:у меня\s+)?(?:вс[её]\s+)?"
    r"(?:норм|нормально|хорошо|отлично|супер|неплохо|плохо|хреново|херово|потихоньку|потиху|"
    r"так себе|жить можно|пойд[её]т|сойд[её]т)", re.I)
_HOWRU_TAIL = re.compile(
    r"[,\s]*\b(?:а\s+|и\s+|ну\s+)?(?:ты\s+|у\s+тебя\s+|у\s+вас\s+|сам[аи]?\s+)?"
    r"(?:как(?:\s+(?:сам[аи]?|ты|вы|дела|оно|жизнь|настроение|день|делишки|"
    r"твои\s+(?:дела|делишки)|у\s+(?:тебя|вас)\s+(?:дела|делишки)))?|"
    r"как\s+у\s+(?:тебя|вас)|а\s+(?:ты|у\s+тебя))\s*[?!.]*\s*$", re.I)


def told_howru(text: str) -> bool:
    """Собеседник уже рассказал, как у него дела («да потихоньку, жить можно»)."""
    return any(_HOWRU_ANSWER.match(x.strip()) for x in postprocess._PART_SPLIT.split(text or "") if x.strip())


def strip_mirror_howru(reply: str) -> str:
    """Срезает хвост «а у тебя как?», если это уже прозвучало/уже отвечено."""
    trimmed = _HOWRU_TAIL.sub("", reply or "")
    if trimmed == reply:
        return reply
    trimmed = trimmed.rstrip(" ,.!?")
    # если после среза ничего осмысленного не осталось — не трогаем ответ
    return trimmed if len(trimmed) >= 4 else reply




def simple_howru_reply(pending: list[str], history: list[str], chat_id: int) -> str | None:
    """Простой обмен «как дела? — норм, а у тебя?»: отвечаем сами, без модели.

    Модель на такой пустяк выдаёт «спасибо что спросил, а ты чем занимаешься,
    когда не работаешь» - это выдаёт и бота, и выдуманные факты о собеседнике.
    """
    text = "\n".join(pending)
    if len(text) > 120 or not told_howru(text) or not _HOWRU_ASK.search(text):
        return None
    qs = [q for q in _questions(text) if len(q) > 2]
    if any(not _HOWRU_TAIL.search(q) for q in qs):
        return None  # в сообщении есть что-то ещё, кроме «а у тебя?» — пусть решает модель
    used = set(postprocess.recent_replies.get(chat_id, []))
    variants = [x for x in P["howru_short"] if not any(postprocess.norm_reply(x) in u for u in used)] or P["howru_short"]
    reply = random.choice(variants)
    # «чем занимаешься» - только если ещё не спрашивала и он сам не сказал
    asked = any("занятие" in _topics(q) for q in asked_questions(history))
    if not asked and not re.search(r"занима|работ|учусь|учёб|учеб|урок", text, re.I):
        reply += ", " + random.choice(P["howru_followup"])
    return reply


def repeats_question(reply: str, asked: list[str]) -> str | None:
    """Вопрос из ответа, похожий на уже заданный или запрещённый (или None)."""
    for q in _questions(reply):
        if "откуда" in _topics(q) or re.search(r"киев|киева", q, re.I):
            return q  # про город/откуда не спрашиваем вообще
    asked_topics = set().union(*(_topics(a) for a in asked)) if asked else set()
    for q in _questions(reply):
        if _topics(q) & asked_topics - {"сериалы", "музыка", "игры"}:
            return q  # уточнять про сериалы можно, а вот «чем увлекаешься» дважды - нет
        w = _qwords(q)
        for old in asked:
            o = _qwords(old)
            if w and o and (w == o or len(w & o) / len(w | o) >= 0.5):
                return q
    return None


def memory_note(history: list[str], known: bool = False) -> str:
    asked = asked_questions(history)
    turns = sum(1 for x in map(_history_turn, history) if x)
    parts = []
    if turns <= 6 and not known:
        parts.append("Вы только начали общаться: о себе минимум, больше интересуйся собеседником.")
    if asked:
        parts.append("Ты УЖЕ спрашивал: " + "; ".join(f"«{q}»" for q in asked)
                     + ". Эти вопросы и похожие по смыслу больше НЕ задавай - ответы смотри в переписке.")
    return " ".join(parts)


def is_anon_system(msg) -> bool:
    return bool(msg.reply_markup) or bool(ANON_SYSTEM_RE.search(msg.raw_text or ""))


def _history_turn(line: str) -> tuple[str, str] | None:
    """Разобрать строку истории "[дата] кто: текст" в (роль, текст)."""
    try:
        rest = line.split("] ", 1)[1]
        who, body = rest.split(": ", 1)
    except (IndexError, ValueError):
        return None
    body = body.strip()
    if not body:
        return None
    # "Я" — это владелец (assistant), всё остальное — собеседник; старые записи могли быть "Я (ассистент)"
    return ("assistant" if who.startswith("Я") else "user", body)
