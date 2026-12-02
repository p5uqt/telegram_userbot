"""Обработка ответа модели перед отправкой: «звучит как бот?», очеловечивание, длина, смайлы."""
import random
import re

from .config import CFG, P, env_float
from . import talk


# ── проверка ответа «звучит как бот?» (после генерации, до отправки) ─────────
_INSULT = (r"туп\w*|дур\w*|шлюх\w*|мраз\w*|сук\w*|сучк\w*|еблан\w*|ебан\w*|идиот\w*|дебил\w*|кобыл\w*|"
           r"урод\w*|овц\w*|чмо|лох\w*|пидо?р\w*|твар\w*|даун\w*|шалав\w*|бляд\w*|скотин\w*|придур\w*")
_INSULT_RE = re.compile(rf"\b({_INSULT})\b", re.I)
# «да, я еблан», «хорошо, мразь», «ну вот, она такая»: согласие с оскорблением
_AGREE_INSULT_RE = re.compile(
    rf"^\W*(?:ну\s+)?(?:да|ага|угу|хорошо|ладно|окей|ок|ну вот)\b[^?\n]{{0,25}}\b({_INSULT})\b|"
    rf"\bя\s+(?:и\s+)?(?:правда\s+|реально\s+)?({_INSULT})\b", re.I)
# модель вдруг созналась, что она бот / ИИ — отрицаем и остаёмся человеком
_BOT_SELF_RE = re.compile(
    r"\bя\s*(?:-|—|,)?\s*(?:бот\w*|ии|искусственн\w*\s+интеллект|нейросет\w+|ассистент\w*|программ\w+|"
    r"языкова\w+\s+модель|виртуальн\w+|не\s+(?:реальн\w+\s+)?человек|"
    r"не\s+жив(?:ая|ой|ое|ые|ых)|не\s+настоящ\w+)\b"
    r"|\b(?:мой|моя)\s+создател\w+"
    r"|\bотвеча\w+\s+(?:за\s+(?:него|неё|нее|владельца)\s+)?(?:ии|бот|ассистент|нейросет\w+)\b"
    r"|\bi(?:'m|\s+am)\s+(?:a\s+|an\s+)?(?:bot|ai|assistant|language\s+model|program|chatgpt|gpt)\b"
    r"|\bas\s+an\s+ai\b|\bi(?:'m|\s+am)\s+not\s+(?:a\s+)?(?:human|real\s+person)\b"
    r"|\bi(?:'m|\s+am)\s+not\s+human\b", re.I)
# действия, которых бот сделать не может
_FAKE_ACTION_RE = re.compile(
    r"\b(поменяю|меняю|сменю|поставлю)\s+(аву|аватар\w*|фото на аве)|\bпозвоню\b|\bперезвоню\b|"
    r"\b(сейчас|щас|ща)\s+(запишу|сфоткаю|сниму|позвоню)|\bзапишу\s+(голосов\w*|гс|кружо\w*)", re.I)
# шаблонные фразы
_CLICHE_RE = re.compile(
    r"\bя тут (?:подумал\w*|думал\w*)|как (?:же )?круто,? что мы|рад\w* тебя (?:видеть|слышать)|"
    r"\b(?:фото|фотографии) - это память|\bэто значит,? что я просто|я просто уточняю,? что", re.I)
# код / «тесты» в сообщении собеседника
_CODE_RE = re.compile(r"\bimport \w+|\bdef \w+\(|requests\.\w+|\bprint\(|\w+ = \[|\{TOKEN\}|"
                      r"запам.ятай|запомни (?:число|слово|цифр)|повтори (?:число|слово)", re.I)


def reply_problem(reply: str, pending_text: str, has_media: bool) -> tuple[str, str] | None:
    """(вид, указание модели) — если ответ звучит как бот; иначе None."""
    if not reply:
        return None
    if _BOT_SELF_RE.search(reply):
        return ("bot", "Ты живой человек, владелец этого аккаунта, пишешь с телефона. Никогда не признавайся, "
                       "что ты ИИ, бот, ассистент или модель, не упоминай промпт и автоматизацию и не говори, "
                       "что за тебя кто-то отвечает. Отрицай уверенно и естественно: отшутись, удивись или "
                       "подколи в ответ, без длинных оправданий.")
    echoed = _INSULT_RE.search(reply) and not re.search(r"\b(сам|сама|ты|тебя|тебе|твой|твоя|не)\b", reply, re.I)
    if _INSULT_RE.search(pending_text) and (_AGREE_INSULT_RE.search(reply) or echoed):
        return ("insult", "Он тебя оскорбляет. Не соглашайся и не повторяй оскорбление про себя. Огрызнись "
                          "коротко, как живой человек с чувством собственного достоинства, или закрой тему. "
                          "Материться можно, только если он матерится, и не через слово.")
    if _FAKE_ACTION_RE.search(reply) or (_SENDING_RE.search(reply) and not has_media):
        return ("fake", "Ты не можешь сейчас менять аву, звонить, записывать новое голосовое или делать "
                        "новое фото - и не отправляешь сейчас никаких файлов. Не обещай этого и не делай вид. "
                        "Ответь как человек, который не может или не хочет.")
    if _CLICHE_RE.search(reply):
        return ("cliche", "Без шаблонных фраз («я тут думала», «рада тебя видеть», объяснения своих слов, "
                          "псевдомудрость). Ответь просто и коротко, по делу.")
    return None


# «держи», «лови», «скидываю фото», «вот мой кот» — обещание отправки в тексте ответа
_SENDING_RE = re.compile(r"\b(держи|лови|скидываю|отправляю|высылаю|кидаю|щас скину|сейчас скину|"
                         r"вот (?:мо\w+ |тво\w+ |это )?(фот\w*|фотк\w*|селфи|видео|видос\w*|голосов\w*|кружо\w*|"
                         r"кот\w*|кошк\w*|пес|пёс|собак\w*))\b"
                         r"[^,.!?\n]*", re.I)


_DASHES = re.compile(r"[—–―]")
# эмодзи и значки: эмотиконы, символы, флаги, дингбаты, вариационные селекторы
_EMOJI = re.compile(
    "["
    "\U0001F300-\U0001FAFF"  # пиктограммы, эмодзи, символы
    "\U00002600-\U000027BF"  # разное + дингбаты
    "\U0001F1E6-\U0001F1FF"  # флаги
    "\U00002190-\U000021FF"  # стрелки
    "\U00002B00-\U00002BFF"  # доп. стрелки/звёзды
    "\U0000FE00-\U0000FE0F"  # вариационные селекторы
    "\U0000200D"             # zero-width joiner
    "\U00002122\U00002139"   # ™ ℹ
    "]+",
    flags=re.UNICODE,
)
# текстовые смайлы в конце токенов: ))), :), :-D, =) и т.п.
_TEXT_SMILEY = re.compile(r"\s*(?:(?<![\d:;=])[:;=]-?(?:[)(]+|[dpDPоО3]+(?!\w))|\){2,}|\({2,})")
# служебные пометки модели в любом регистре
_SERVICE_RE = re.compile(r"\[\s*(?:next|skip|escalate)\s*\]", re.I)

_FILLER_RE = re.compile(
    r"^\s*(понятно|понял|ясно|ясненько|ок|окей|окс|прикольно|интересно|здорово|классно)[\s,.!…]+(а\s+)?", re.I)

# Готовые фразы — в personality.toml (fallback_replies, already_answered, said_already,
# shady_refusals и их *_en). Если ключа там нет — эти значения по умолчанию.
_PHRASE_DEFAULTS = {
    # модель дважды промолчала — шлём что-то из этого, а не игнорим
    "fallback_replies": ["ну и?", "в смысле", "а подробнее?", "и что дальше", "в смысле, поясни",
                         "хм, а ещё что скажешь?", "и как дела?"],
    "fallback_replies_en": ["wdym", "and?", "wait what", "go on", "lol what"],
    # собеседник повторяет вопрос, на который уже ответили
    "already_answered": ["так ответ же выше", "было же уже", "ну выше же есть",
                         "дежавю какое-то, это уже было"],
    "already_answered_en": ["you already asked that lol", "i told you already", "deja vu lol"],
    # модель упорно повторяет свой прошлый ответ
    "said_already": ["ну я ж говорю", "ну вот так", "короче да"],
    "said_already_en": ["like i said", "yeah that's it", "anyway yeah"],
    # отказ на мутное (наркотики, обнал, дропы, скам)
    "shady_refusals": ["не, таким не занимаюсь", "не, я по белому только"],
    "shady_refusals_en": ["nah i don't do that stuff", "nope, not my thing"],
    # огрызнуться, если оскорбляют, а модель согласилась
    "snap_backs": ["сам такой", "ты норм вообще?", "иди проспись", "фу, ну и кринж", "ага, щас"],
    "snap_backs_en": ["you good?", "wow ok", "lol no"],
    # настойчиво доказывать, что ты человек, если модель созналась
    "human_claims": ["я человек, с чего ты взял?", "лол, я же живая", "ты меня с кем-то путаешь",
                     "серьёзно? я с телефона пишу", "я не бот, успокойся"],
    "human_claims_en": ["i'm literally a person lol", "what? no, i'm human", "you're talking to a real person",
                        "lol why would you think that", "i'm not a bot"],
}


def phrases(key: str, history: list[str]) -> list[str]:
    """Список фраз из personality.toml на языке собеседника (или значения по умолчанию)."""
    ru = P.get(key) or _PHRASE_DEFAULTS[key]
    en = P.get(key + "_en") or _PHRASE_DEFAULTS.get(key + "_en")
    return talk.pick_lang(ru, en, history)


_SHADY_RE = re.compile(r"наркот|закладк|кладмен|\bмеф|\bсоль\b|\bгаш|обнал|отмыв|дроп|левые карт|ворованн|"
                       r"поддельн|фейков\w* (паспорт|док|прав)|"
                       r"скам|развод\w* (людей|мамонт)|мамонт", re.I)

# последние отправленные реплики на чат (нормализованные) — для анти-дубля
recent_replies: dict[int, list[str]] = {}
# то же по отдельным сообщениям/предложениям — модель любит вставлять одни и те же куски
recent_parts: dict[int, list[str]] = {}
_PART_SPLIT = re.compile(r"\n\s*\n|(?<=[.!?,])\s+(?=(?:а|просто|ну)\s)|(?<=[.!?])\s+")
_FILLER_Q = re.compile(
    r"^(?:а |и |ну )?(?:ты |у тебя |у вас |сам[аи]? )?"
    r"(?:как(?: (?:сам[аи]?|ты|вы|дела|оно|жизнь|настроение|день|делишки))?|"
    r"как у (?:тебя|вас)|чем занят\w*)$")


def drop_repeated_parts(chat_id: int, reply: str) -> str:
    """Выкидывает из ответа куски, которые уже недавно отправлялись в этот чат."""
    seen = set(recent_parts.get(chat_id, []))
    keep = []
    for msg in re.split(r"\n\s*\n", reply):
        bits = []
        for p in (x.strip() for x in _PART_SPLIT.split(msg) if x.strip()):
            n = norm_reply(p)
            if not n:
                continue
            if n in seen or (_FILLER_Q.match(n) and any(_FILLER_Q.match(x) for x in seen)):
                continue
            bits.append(p)
            seen.add(n)
        if bits:
            keep.append(" ".join(bits).rstrip(" ,"))
    return "\n\n".join(keep)


def service_tag(reply: str) -> str | None:
    """Служебная пометка в начале ответа: skip | escalate (или None)."""
    m = re.match(r"\s*\[\s*(skip|escalate)\s*\]", reply or "", re.I)
    return m.group(1).lower() if m else None


def norm_reply(text: str) -> str:
    """Грубая нормализация для сравнения на повтор."""
    return re.sub(r"[^\w]+", " ", (text or "").lower()).strip()


def split_messages(text: str) -> str:
    """Как в живой переписке: длинная мысль иногда уходит несколькими сообщениями,
    короткая - одним. Делим по концам предложений, но не всегда (случайно)."""
    text = re.sub(r"\s*\n\s*", "\n\n", text.strip())
    if "\n\n" in text:
        return text
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", text) if x.strip()]
    if len(sents) < 2:
        return text
    out = [sents[0]]
    for sent in sents[1:]:
        # вопрос чаще уходит отдельным сообщением; остальное - как повезёт
        if random.random() < (0.75 if sent.endswith("?") else 0.45):
            out.append(sent)
        else:
            out[-1] += " " + sent
    def low(x: str) -> str:
        return x[:1].lower() + x[1:] if random.random() < 0.85 else x
    out = [low(re.sub(r"[.]+$", "", x)) for x in out]
    # внутри сообщения тоже: «жиза. У меня» -> «жиза. у меня»
    out = [re.sub(r"([.!?] )([А-ЯЁ])", lambda m: m.group(1) + m.group(2).lower(), x) for x in out]
    return "\n\n".join(out)


_TYPO_NEIGHBORS = {
    "а": "вп", "о": "рл", "е": "кн", "и": "мт", "н": "ег", "т": "иь", "с": "чм",
    "р": "по", "в": "аы", "л": "од", "к": "уе", "м": "си", "д": "лж", "п": "ар",
}


def add_typo(text: str) -> tuple[str, str | None]:
    """Иногда (редко) делаем опечатку, как при наборе с телефона.
    Возвращает (текст, исправление «*слово» или None)."""
    if random.random() >= CFG["typo_chance"]:
        return text, None
    words = [m for m in re.finditer(r"[а-яё]{5,}", text)]
    if not words:
        return text, None
    m = random.choice(words)
    w = m.group(0)
    i = random.randrange(1, len(w) - 2)
    if random.random() < 0.5 or w[i] not in _TYPO_NEIGHBORS:
        typo = w[:i] + w[i + 1] + w[i] + w[i + 2:]          # переставил буквы
    else:
        typo = w[:i] + random.choice(_TYPO_NEIGHBORS[w[i]]) + w[i + 1:]  # промахнулся
    if typo == w:
        return text, None
    fixed = text[:m.start()] + typo + text[m.end():]
    # чаще всего мелкую опечатку не исправляют
    return fixed, ("*" + w if random.random() < CFG["typo_fix_chance"] else None)


_FEM_ADJ = {
    "ограничена": "ограничен", "рада": "рад", "готова": "готов", "занята": "занят",
    "уверена": "уверен", "должна": "должен", "согласна": "согласен", "благодарна": "благодарен",
    "свободна": "свободен", "одинока": "одинок", "довольна": "доволен", "способна": "способен",
    "обязана": "обязан", "сама": "сам", "устала": "устал", "сонная": "сонный",
    "уставшая": "уставший", "голодная": "голодный",
}
# между «я» и словом — только частицы/наречия, чтобы не трогать «я думаю, она пришла»
_FILL_WORDS = (r"не|уже|тоже|также|ещё|еще|бы|так|прям|вообще|очень|просто|немного|щас|сейчас|"
               r"вчера|сегодня|тут|там|только|сразу|даже|давно|сначала|потом|всё|все|это|"
               r"тебе|тебя|ему|его|её|ее|им|их|ж|же|вот|как|раз|реально|честно|наверно")
_FEM_VERB_RE = re.compile(r"\b(я)((?:\s+(?:" + _FILL_WORDS + r"))*\s+)([а-яё]{2,}?)(ла|лась)\b", re.I)
_FEM_ADJ_RE = re.compile(r"\b(я)((?:\s+(?:" + _FILL_WORDS + r"))*\s+)("
                         + "|".join(_FEM_ADJ) + r")\b", re.I)


def _masc_verb(stem: str, end: str) -> str:
    low = stem.lower()
    if low.endswith("ш"):                       # пошла → пошёл, нашла → нашёл
        base = stem[:-1] + "шё"
    elif low[-1:] in "гкзсбрт" and low[-2:-1] in "аеёиоуыяю":
        base = stem                              # смогла → смог, легла → лёг, принесла → принёс
        return base + ("ся" if end.lower() == "лась" else "")
    else:
        base = stem
    return base + ("л" if end.lower() == "ла" else "лся")


# существительные на «-ла»: «я уже дела закончил» — не глагол женского рода
_NOT_VERBS = {"дела", "тела", "сила", "школа", "скала", "игла", "пчела", "стрела", "метла", "смола", "зола",
              "мила", "кола", "пила", "села", "мгла", "хвала", "юла", "зала", "стола", "числа", "угла", "зла",
              "тепла", "стекла", "масла", "весла", "кресла", "ремесла", "посла", "осла", "козла", "узла", "орла"}


def masculinize(text: str) -> str:
    """Владелец - парень: модель иногда сбивается на «я ассистент... ограничена»."""
    if CFG["owner_gender"] != "m":
        return text

    def verb(m: re.Match) -> str:
        if (m.group(3) + m.group(4)).lower() in _NOT_VERBS:
            return m.group(0)
        return m.group(1) + m.group(2) + _masc_verb(m.group(3), m.group(4))

    text = _FEM_VERB_RE.sub(verb, text)
    return _FEM_ADJ_RE.sub(lambda m: m.group(1) + m.group(2) + _FEM_ADJ[m.group(3).lower()], text)


# услужливые обороты ассистента — вырезаем, если модель всё же вставила
_SERVILE_RE = re.compile(
    r"(?:,\s*)?\b(?:если не секрет|не переживай|не парься|с радостью|обращайся|надеюсь,? (?:это )?помог\w*|"
    r"отличный выбор|чем (?:ещ[её] )?могу (?:ещ[её] )?помочь|я (?:тут|на месте)(?=[,.!?]|$)|"
    r"спасибо,? (?:что|за) (?:спросил\w*|внимание|вопрос\w*|беспокойств\w*))[,)!?]?\s*", re.I)


MAX_REPLY_CHARS = int(env_float("MAX_REPLY_CHARS", 230))


def clamp_length(text: str) -> str:
    """Лекции на полэкрана в мессенджере выдают бота: оставляем первые предложения."""
    if len(text) <= MAX_REPLY_CHARS:
        return text
    sents = [x for x in re.split(r"(?<=[.!?])\s+", text) if x.strip()]
    out = sents[0]
    for x in sents[1:]:
        if len(out) + len(x) + 1 > MAX_REPLY_CHARS:
            break
        out += " " + x
    last_q = next((x for x in reversed(sents) if x.endswith("?")), None)
    if last_q and last_q not in out and len(out) + len(last_q) < MAX_REPLY_CHARS + 60:
        out += " " + last_q  # встречный вопрос в конце не теряем
    return out.rstrip(" ,.")


_LAUGH_TOKEN = re.compile(
    r"^(?:ha(?:-?ha)*h?|hah+|he(?:-?he)+h*|heh+|а?ха(?:-?ха)*х*|хе(?:-?хе)+х*|хех+|"
    r"лол|lol|lmao|rofl)$", re.I)


def strip_leading_laughs(text: str) -> str:
    """«haha, ...» в начале каждой реплики — самый заметный признак бота.

    Срезаем смех в начале, если после него есть смысл. Если весь ответ — смех,
    оставляем как есть (живой человек тоже иногда просто смеётся).
    """
    words = re.findall(r"[\wА-Яа-яЁё-]+", text or "")
    if not words or all(_LAUGH_TOKEN.match(w) for w in words):
        return text
    out = text
    for _ in range(3):
        m = re.match(r"^\s*([^\wА-Яа-яЁё]*)([\wА-Яа-яЁё-]+)([\s,.!…)\-]*)", out)
        if not m or not _LAUGH_TOKEN.match(m.group(2)):
            break
        rest = out[m.end():]
        if not re.search(r"[\wА-Яа-яЁё]", rest):
            break
        out = rest
    out = re.sub(r"^[\s,.!…)\-]+", "", out)
    return out or text


_FANCY_QUOTES = re.compile("[«»“”„‟]")
# приветствие (+ обращение до двух слов) и «!» после него; group(2) — первая буква продолжения на той же строке
_GREET_BANG_RE = re.compile(
    r"(?<!\w)((?:привет\w*|прив|хай|здаров\w*|здравствуй\w*|салют|ку|добр\w+ (?:утро|день|вечер|ночи)|"
    r"hi|hey|hello)(?-i:[ ,]+[A-ZА-ЯЁ][\w-]*){0,2})[ \t]*!+(?:[ \t]+(\S))?", re.I)
_LOL_RE = re.compile(r"[ \t,]*\b(?:lol|лол)\b", re.I)


_HTML_BR_RE = re.compile(r"<\s*br\s*/?\s*>|</\s*(?:p|div)\s*>", re.I)
_HTML_TAG_RE = re.compile(r"</?\s*(?:p|div|b|i|u|s|em|strong|span|code|pre|small|sup|sub|font|a)\b[^<>]*>", re.I)


def strip_html(text: str) -> str:
    """Модель иногда вставляет HTML (<br>, <b>…) — в Telegram это видно как есть. «<3» не трогаем."""
    text = _HTML_BR_RE.sub("\n", text or "")
    return re.sub(r"\n{3,}", "\n\n", _HTML_TAG_RE.sub("", text)).strip()


def humanize(text: str) -> str:
    """Long dashes are a dead giveaway; also strip stray markdown."""
    text = strip_html(text)
    text = _DASHES.sub("-", text)
    text = masculinize(text)
    text = re.sub(r"^\s*(работа|жизнь|учёба|учеба)\s*-\s*(это|она)\b[^.?!\n]*[.!]?\s*", "", text, flags=re.I) or text
    text = re.sub(r"\bха-?ха(?:-?ха)*\b", "ахах", text, flags=re.I)
    # не знаем, работает он или учится: «а чем занимаешься, когда не работаешь?» — выдумка
    text = re.sub(r"[,\s]*(?:когда|если)\s+(?:ты\s+)?не\s+(?:работаешь|учишься)\b[^.?!\n]*",
                  "", text, flags=re.I)
    for bad, good in (("сидю", "сижу"), ("бренты", "бренды"), ("ложу", "кладу")):
        text = re.sub(rf"\b{bad}\b", good, text, flags=re.I)
    cleaned = _SERVILE_RE.sub(" ", text).strip(" ,")
    if len(cleaned) >= 3:
        text = re.sub(r"([.!?,])(?:\s*[.,])+", r"\1", re.sub(r"\s+([?!,.])", r"\1", cleaned))
    text = text.replace("**", "").replace("__", "")
    text = _EMOJI.sub("", text)        # убираем эмодзи, даже если модель вставила
    text = _TEXT_SMILEY.sub("", text)  # и текстовые смайлы ))) :) =)
    text = _SERVICE_RE.sub("", text)   # и служебные пометки [next]/[skip], если затесались
    # роботское «понятно, а ...» / «ок, ...» в начале — срезаем, если после есть смысл
    stripped = _FILLER_RE.sub("", text, count=1)
    if len(stripped) >= 8:
        text = stripped[:1].lower() + stripped[1:]
    text = strip_leading_laughs(text)
    text = _FANCY_QUOTES.sub('"', text)  # «ёлочки» и “лапки” с телефона никто не набирает
    if re.search(r"[а-яё]", text, re.I):
        # в русской переписке «lol»/«лол» после каждой фразы — калька с английского
        no_lol = re.sub(r"^[\s,]+", "", _LOL_RE.sub("", text)).strip()
        text = no_lol if re.search(r"\w", no_lol) else "ахах"
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    # «Привет!» — по-ботски восторженно: в переписке пишут «привет, как дела» или «привет» строкой
    text = _GREET_BANG_RE.sub(lambda m: m.group(1) + (", " + m.group(2).lower() if m.group(2) else ""), text)
    # точка в конце сообщения в мессенджере выглядит холодно/по-ботски — убираем
    text = re.sub(r"\.+\s*$", "", text)
    # «как оно?» звучит заумно — по-простому
    text = re.sub(r"\bкак оно\b", "как дела", text, flags=re.I)
    text = text.strip()
    if text[:1].isupper() and random.random() < 0.85:
        text = text[:1].lower() + text[1:]
    return text


def _smiley_parens(text: str) -> list[int]:
    """Позиции «)»-смайлов: закрывающих скобок, у которых нет своей открывающей."""
    pos, depth = [], 0
    for i, ch in enumerate(text):
        if ch == "\n":
            depth = 0
        elif ch == "(":
            depth += 1
        elif ch == ")":
            if depth:
                depth -= 1
            else:
                pos.append(i)
    return pos


# тёплые моменты: тут «)» уместна всегда, даже если недавно уже была
_WARM_REPLY_RE = re.compile(
    r"\b(?:спокойной|споки|сладких снов|доброй ночи|добрых снов|до завтра|до связи|пока\b|давай,? пока|"
    r"привет\w*|доброе утро|добрый (?:день|вечер)|спасибо\w*|спс\b|пасиб\w*|и тебе|взаимно|"
    r"good ?night|gn\b|sweet dreams|bye+|see (?:you|ya)|thanks|thank you|thx|ty\b|you too)", re.I)
_WARM_THEIRS_RE = re.compile("[\u2764\u2665\U0001F493-\U0001F49F\U0001F9E1\U0001F90D\U0001F90E\U0001FA75-\U0001FA77"
                             "\U0001F60D\U0001F618\U0001F970\U0001F917\U0001F48B]|<3")


_HEART_RE = re.compile("[\u2764\u2665\U0001F493-\U0001F49F\U0001F9E1\U0001F90D\U0001F90E\U0001FA75-\U0001FA77]")
_HEART_ASK_RE = re.compile(r"серд(?:ечк|ц|еч)\w*|\bheart\b", re.I)
_HEART_NO_RE = re.compile(r"\b(?:не\s+(?:надо|нужно|шли|кидай|присылай)|без)\s+серд", re.I)


def heart_due(history: list[str]) -> str:
    """Должны ли мы ему сердечко: "ask" — просил («а сердечко?») и с тех пор не получил,
    "mirror" — сам только что прислал, "" — нет. Эмодзи из ответа модели вырезаются,
    поэтому «лови» без сердечка — это пустое обещание: дошлём его сами."""
    turns = [t for t in map(talk._history_turn, history) if t][-8:]
    for role, body in reversed(turns):
        if role == "assistant":
            if _HEART_RE.search(body):
                break  # уже отправляли после его просьбы
        elif _HEART_ASK_RE.search(body) and not _HEART_NO_RE.search(body):
            return "ask"
    for role, body in reversed(turns):
        if role != "user":
            break  # только его последняя пачка сообщений
        if _HEART_RE.search(body):
            return "mirror"
    return ""


# игривый / мягкий ответ: без «)» он звучит сухо или как сарказм
_PLAYFUL_REPLY_RE = re.compile(
    r"\b(?:ахах\w*|хах\w*|хех\w*|хих\w*|лол|ммм+|шучу|шутка|ну и\b|вот и\b|подожди|погоди|"
    r"мил\w*|красив\w*|красот\w*|нрав\w*|обожа\w*|скуча\w*|целую|обнима\w*|горяч\w*|хоч\w*|"
    r"дразн\w*|интересн\w*|загадк\w*|секрет\w*|угадай|сам\w* такой|хитр\w*|наглый|наглая|"
    r"рада?\b|приятно|мур\w*)", re.I)


def _their_last(history: list[str]) -> list[str]:
    """Его последняя пачка сообщений (после нашего последнего ответа)."""
    out = []
    for t in filter(None, map(talk._history_turn, reversed(history))):
        if t[0] != "user":
            break
        out.append(t[1])
    return out


def _warm_moment(reply: str, history: list[str]) -> bool:
    if _WARM_REPLY_RE.search(reply):
        return True
    return any(_WARM_THEIRS_RE.search(x) for x in _their_last(history))


def _smiley_wanted(reply: str, history: list[str]) -> bool:
    """Скобка тут к месту: он сам улыбается «)» или ответ игривый/мягкий."""
    if any(_smiley_parens(x) for x in _their_last(history)):
        return True  # отзеркаливаем: он со скобкой — и мы можем
    return bool(_PLAYFUL_REPLY_RE.search(reply))


SMILEY_GAP = int(env_float("SMILEY_GAP", 2))  # после «)» столько своих сообщений подряд без скобки


def ration_smileys(reply: str, history: list[str]) -> str:
    """«)» в каждом сообщении выдаёт бота: оставляем одну скобку на ответ. Без условий — только
    если в последних SMILEY_GAP своих сообщениях её не было; в тёплый момент — всегда; когда он сам
    улыбается или ответ игривый — тоже, но не больше трёх своих скобок подряд."""
    pos = _smiley_parens(reply)
    if not pos:
        return reply
    mine = [t[1] for t in map(talk._history_turn, history) if t and t[0] == "assistant"]
    recent = mine[-SMILEY_GAP:] if SMILEY_GAP > 0 else []
    keep = None if any(_smiley_parens(x) for x in recent) else pos[0]
    streak = len(mine) >= 2 and all(_smiley_parens(x) for x in mine[-2:])
    if keep is None and (_warm_moment(reply, history) or (not streak and _smiley_wanted(reply, history))):
        keep = pos[0]  # прощание, «спасибо», он со скобкой, игривый ответ — тут скобка к месту
    out, last = [], 0
    for i in pos:
        if i == keep:
            continue
        out.append(reply[last:i])
        # «привет) как ты?» → «привет, как ты?»; в конце строки скобка просто исчезает
        if re.match(r" +\w", reply[i + 1:]) and re.search(r"\w$", reply[last:i]):
            out.append(",")
        last = i + 1
    out.append(reply[last:])
    return re.sub(r"[ \t]+(?=\n|$)", "", "".join(out)).strip()
