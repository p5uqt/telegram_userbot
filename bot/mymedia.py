"""Свои медиа из MEDIA_DIR: какие есть, когда можно, отправка (сразу и отложенно)."""
import asyncio
import contextvars
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

from .config import CFG, MEDIA_KINDS, env_float, env_list, env_str, persona_file
from .shared import CONTROL_CONNS, client, notify, spawn, tg
from .store import count_reply, remember_bot_msg, save_state, state
from . import control, responder, talk


MEDIA_SEND = {k.strip().lower() for k in env_list("MEDIA_SEND")} & set(MEDIA_KINDS)
if "all" in {k.strip().lower() for k in env_list("MEDIA_SEND")}:
    MEDIA_SEND = set(MEDIA_KINDS)
# виды медиа для чата, которому сейчас готовится ответ (set <кто> media …); None — как MEDIA_SEND
CHAT_MEDIA: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar("CHAT_MEDIA", default=None)


def media_send() -> set[str]:
    """Какие виды медиа бот может слать сам — с учётом настройки текущего чата."""
    kinds = CHAT_MEDIA.get()
    return MEDIA_SEND if kinds is None else kinds
# у своей личности — свои фото/голосовые: media/ ищется так же, как persona.md
MEDIA_DIR = Path(os.environ.get("MEDIA_DIR") or persona_file("media")).resolve()
MEDIA_CACHE = MEDIA_DIR / ".cache"
MEDIA_LATER = (env_float("MEDIA_LATER_MIN", 10), env_float("MEDIA_LATER_MAX", 60))  # минуты
MEDIA_KIND_RU = {"photo": "фото", "video": "видео", "voice": "голосовое", "round": "кружочек"}
_MEDIA_EXT = {
    "photo": {".jpg", ".jpeg", ".png", ".webp"},
    "video": {".mp4", ".mov", ".webm", ".mkv"},
    "voice": {".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav", ".aac", ".flac"},
    "round": {".mp4", ".mov", ".webm", ".mkv"},
}
# 0 = только когда собеседник сам просит (по умолчанию); 1 = может и сам, когда к месту
MEDIA_SELF = env_str("MEDIA_SELF", default="0") == "1"
# сколько голосовых/кружков подряд можно отправить за один ответ (1 — по одному, как раньше)
MEDIA_ROW = max(1, int(env_float("MEDIA_ROW", 1)))
# Сколько файлов каждого вида показывать модели (список идёт в каждый промпт: чем он длиннее,
# тем медленнее ответ и тем чаще слабая модель путает файлы). 0 = без лимита.
MEDIA_MAX = {k: max(0, int(env_float(f"MEDIA_MAX_{k.upper()}", 60))) for k in ("photo", "video", "voice", "round")}
# просьба прислать медиа: «скинь фотку», «покажи кота», «запиши голосовое», «send a pic»
_MEDIA_WORDS = {
    "photo": r"фот\w*|фотк\w*|селфи|сэлфи|снимок|картинк\w*|pic\w*|photo\w*|selfie\w*|pics?",
    "video": r"видео\w*|видос\w*|видеосообщ\w*|video\w*|vid",
    "voice": r"голосов\w*|гс|войс\w*|голосом|голос|voice\w*|vm",
    "round": r"кружо\w*|кружк\w*|кругляш\w*|video ?note\w*|circle\w*",
}
# глагол просьбы — по корню, чтобы ловить и опечатки/формы: «скин», «скинула?», «отправишь», «покаж»
_MEDIA_ASK_RE = re.compile(
    r"\b(скин\w*|скид\w*|кинь\w*|кинеш\w*|покаж\w*|показа\w*|отправ\w*|пришл\w*|присыл\w*|"
    r"запиш\w*|записать|сфотк\w*|сними|снимешь|глян\w*|посмотреть|увидеть|услышать|послушать|"
    r"как ты выглядишь|как выглядишь|send|show|share|see)", re.I)
# «давай кружочек», «хочу фото», «жду голосовое», «фото кота?» — вид медиа + слово-просьба
_MEDIA_SOFT_ASK_RE = re.compile(r"\b(давай|хочу|можно|жду|ну|го|плиз|pls|please|где)\b|\?", re.I)


def media_requested(text: str) -> set[str] | None:
    """Какие виды медиа просит собеседник. None — не просит; пустое множество — просит
    «показать» без уточнения (подойдёт любое)."""
    kinds = {k for k, rx in _MEDIA_WORDS.items() if re.search(rf"\b(?:{rx})\b", text, re.I)}
    if not _MEDIA_ASK_RE.search(text) and not (kinds and _MEDIA_SOFT_ASK_RE.search(text)):
        return None
    if kinds == {"voice"} and re.search(r"кружо|кружк", text, re.I):
        kinds.add("round")
    return kinds


def media_asked(history: list[str]) -> set[str] | None:
    """Просьба в последних (до 4) его сообщениях — с контекстом: «скинь фотку» → «ну ты не скинула»
    всё ещё та же просьба. Считаем только с момента, как ты последний раз что-то отправил."""
    texts: list[str] = []
    for t in reversed([x for x in map(talk._history_turn, history) if x]):
        if t[0] == "assistant":
            if t[1].startswith("[ты отправил"):
                break  # на прошлую просьбу уже ответили медиа
            continue
        texts.append(t[1])
        if len(texts) >= 4:
            break
    asked = [k for k in (media_requested(x) for x in texts) if k is not None]
    if not asked:
        return None
    return set().union(*asked)


MEDIA_TAG_RE = re.compile(r"\[\s*(?:медиа|media)\s*:\s*([^\]\n]+?)\s*\]", re.I)
_media_tasks: dict[str, asyncio.Task] = {}   # отложенные отправки: "chat:имя" → задача
# отложенные отправки сохранены в state["media_queue"] и после перезапуска уходят снова
# (restore_media_queue). Пометки «pending» без записи в очереди — от прерванной отправки «сразу»:
# снимаем, иначе медиа «застрянет»
_queued = {(str(e.get("chat_id")), e.get("name")) for e in state["media_queue"]}
for _cid, _chat in state.get("media_chats", {}).items():
    for _k in [k for k, v in _chat.items() if v == "pending" and (_cid, k) not in _queued]:
        del _chat[_k]


# язык собеседника, которому сейчас готовится ответ: "ru" / "en"; None — без фильтра (твои команды)
MEDIA_LANG: contextvars.ContextVar[str | None] = contextvars.ContextVar("MEDIA_LANG", default=None)
_QUOTED_RE = re.compile(r"«([^»]+)»|\"([^\"]+)\"")


def about_from_name(f: Path, kind: str) -> str:
    """Записи в media.toml нет — что в файле, понимаем по его названию («как дела.mp3»)."""
    name = re.sub(r"\s+", " ", f.stem.replace("_", " ")).strip()
    if kind == "voice":
        # «да (грустно)» → говорю «да», пометка в скобках — как говорю, а не часть фразы
        m = re.fullmatch(r"(.+?)\s*\(([^()]+)\)", name)
        if m:
            return f"говорю: «{m.group(1)}» ({m.group(2).strip()})"
        return f"говорю: «{name}»"
    # вид («фото», «кружочек») модель и так видит рядом: в списке медиа и в «[ты отправил фото: …]»
    return name


def name_lang(f: Path, kind: str) -> str | None:
    """Язык голосового/кружка без записи в media.toml — по буквам в названии файла.
    Фото/видео без речи подходят всем."""
    if kind not in ("voice", "round"):
        return None
    cyr = len(re.findall(r"[а-яёіїєґ]", f.stem, re.I))
    lat = len(re.findall(r"[a-z]", f.stem, re.I))
    return "ru" if cyr > lat else "en" if lat > cyr else None


def media_lang(m: dict, kind: str) -> str | None:
    """Язык медиа: поле lang из media.toml; для голосовых/кружков без него — по расшифровке в «…»."""
    lang = str(m.get("lang") or "").strip().lower()
    if lang:
        return lang
    if kind in ("voice", "round"):
        said = " ".join(a or b for a, b in _QUOTED_RE.findall(str(m.get("about") or "")))
        cyr, lat = len(re.findall(r"[а-яёіїєґ]", said, re.I)), len(re.findall(r"[a-z]", said, re.I))
        if cyr + lat >= 10:
            return "en" if lat > cyr * 3 else "ru"
    return None


def lang_fits(item_lang: str | None, chat_lang: str | None) -> bool:
    """Английское — только англоязычным, остальное (ru/uk/…) — только не англоязычным; без языка — всем."""
    return not item_lang or not chat_lang or (item_lang == "en") == (chat_lang == "en")


_media_limit_warned: set[str] = set()


def _media_over_limit(kind: str) -> None:
    """Один раз за запуск сказать, что часть файлов модель не видит."""
    if kind not in _media_limit_warned:
        _media_limit_warned.add(kind)
        print(f"[медиа] {MEDIA_KIND_RU[kind]}: файлов больше лимита MEDIA_MAX_{kind.upper()}={MEDIA_MAX[kind]} — "
              "лишние (последние по алфавиту) модель не видит; подними лимит в .env")


def load_media(kinds: set[str] | None = None) -> dict[str, dict]:
    """имя (путь от MEDIA_DIR) → {path, kind, about, when, delay, lang}. По умолчанию — только
    включённые в MEDIA_SEND виды; команды из «Избранного» видят все. Во время ответа собеседнику —
    только медиа на его языке (MEDIA_LANG)."""
    chat_lang = MEDIA_LANG.get()
    kinds = media_send() if kinds is None else kinds
    if not kinds or not MEDIA_DIR.is_dir():
        return {}
    meta: dict[str, dict] = {}
    mf = MEDIA_DIR / "media.toml"
    if mf.exists():
        import tomllib  # noqa: PLC0415
        try:
            with open(mf, "rb") as fh:
                for item in tomllib.load(fh).get("media", []):
                    if item.get("file"):
                        meta[str(item["file"]).strip().lower()] = item
        except Exception as exc:  # noqa: BLE001
            print(f"[медиа] media.toml не читается: {exc}", file=sys.stderr)
    items: dict[str, dict] = {}
    for kind in (k for k in MEDIA_KINDS if k in kinds):
        base = MEDIA_DIR / kind
        if not base.is_dir():
            continue
        left = MEDIA_MAX[kind] or -1   # лимит на каждый вид отдельно: голосовые не вытесняют кружки
        for f in sorted(base.rglob("*")):
            if left == 0:
                _media_over_limit(kind)
                break
            if not f.is_file() or f.name.startswith(".") or f.suffix.lower() not in _MEDIA_EXT[kind]:
                continue
            rel = f.relative_to(MEDIA_DIR).as_posix()
            m = meta.get(rel.lower()) or meta.get(f.name.lower()) or {}
            when = str(m.get("when") or ("later" if "later" in f.relative_to(base).parts[:-1] else "now")).lower()
            if when == "never":
                continue
            lang = media_lang(m, kind) if m else name_lang(f, kind)
            if not lang_fits(lang, chat_lang):
                continue
            delay = m.get("delay") or MEDIA_LATER
            if isinstance(delay, (int, float)):
                delay = (delay, delay)
            items[rel] = {"path": f, "kind": kind, "name": rel,
                          "about": str(m.get("about") or about_from_name(f, kind)).strip(),
                          "when": "later" if when == "later" else "now", "lang": lang,
                          "delay": (float(delay[0]), float(delay[-1]))}
            left -= 1
    return items


def find_media(name: str, kinds: set[str] | None = None) -> dict | None:
    want = (name or "").strip().strip("«»\"'`").lower()
    items = load_media(kinds)
    for rel, it in items.items():
        if rel.lower() == want:
            return it
    for it in items.values():  # модель часто пишет просто имя файла
        if it["path"].name.lower() == want or it["path"].stem.lower() == want:
            return it
    # длинные имена модель переписывает с искажениями («смо트рю», «_» вместо пробела,
    # без .mp3) — берём самое похожее, если оно похоже достаточно и однозначно
    import difflib  # noqa: PLC0415

    def norm(x: str) -> str:
        x = re.sub(r"\.(?:" + "|".join(e.lstrip(".") for v in _MEDIA_EXT.values() for e in v) + r")$", "", x.lower())
        return re.sub(r"[\s_]+", " ", x.replace("ё", "е")).strip()
    w = norm(want)
    scored = sorted(((difflib.SequenceMatcher(None, w, norm(rel)).ratio(), rel) for rel in items), reverse=True)
    if scored and scored[0][0] >= 0.85 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
        return items[scored[0][1]]
    return None


def media_sent_in(chat_id: int) -> dict[str, str]:
    """что уже отправлено в этот чат (и что ждёт отправки): имя → "sent"/"pending"."""
    return state.setdefault("media_chats", {}).setdefault(str(chat_id), {})


def media_status(chat_id: int) -> str:
    """Подсказка для конкретного чата: что из медиа уже ушло или ждёт отправки."""
    done = media_sent_in(chat_id)
    sent = [n for n, st in done.items() if st.startswith("sent")]
    wait = [n for n, st in done.items() if st == "pending"]
    parts = []
    if sent:
        parts.append(f"Из твоих медиа ему уже отправлено: {', '.join(sent)} - второй раз не шли.")
    if wait:
        parts.append(f"Ты уже пообещал и скоро отправится само: {', '.join(wait)} - не шли снова, "
                     "если торопит - «щас, погоди».")
    return " ".join(parts)


# слова самой просьбы — по ним тему не ищем («запиши голосовое» есть в каждой просьбе)
_TOPIC_SKIP = re.compile(r"^(?:голос|запиш|запис|скин|скид|кинь|отпра|пришл|прису|покаж|можеш|может|"
                         r"давай|пожал|плиз|хочу|сдела|расск|ладно|прям|тольк|какой|какую|какое|"
                         r"этот|этом|этой|свой|своё|твой|твоё|тебя|себя|сейча|потом|send|voice|record|"
                         r"please|could|would|about|photo|video)")


def _topic_stems(text: str) -> set[str]:
    """Основы значимых слов: первые 5 букв, слова от 4 букв («фильм», «фильме» → «фильм»)."""
    return {w[:5] for w in re.findall(r"[а-яёa-z]{4,}", text.lower().replace("ё", "е"))
            if not _TOPIC_SKIP.match(w)}


def media_on_topic(history: list[str], items: list[tuple[str, dict]]) -> list[str]:
    """Файлы, в описании которых есть слова из его последних сообщений («голосовое про фильм» →
    голосовое со словом «фильм»). Сначала — где совпало больше слов."""
    texts = [t[1] for t in map(talk._history_turn, history[-4:]) if t and t[0] == "user"]
    want = _topic_stems(" ".join(texts))
    if not want:
        return []
    scored = [(len(want & _topic_stems(it["about"])), rel) for rel, it in items]
    return [rel for n, rel in sorted(scored, key=lambda x: -x[0]) if n][:3]


def media_ask_note(chat_id: int, asked: set[str] | None, history: list[str] | None = None) -> str:
    """Подсказка к конкретной просьбе: что именно он просит и какие файлы ЭТОГО вида у тебя есть.
    Без неё модель путается (на «скинь фото» ставит тег видео или голосового)."""
    allowed_kinds = media_send()
    if asked is None or not allowed_kinds:
        return ""
    kinds = (asked & allowed_kinds) if asked else set(allowed_kinds)
    what = ", ".join(MEDIA_KIND_RU[k] for k in MEDIA_KINDS if k in asked) or "что-нибудь (вид не уточнил)"
    done = media_sent_in(chat_id)
    items = [(rel, it) for rel, it in load_media(kinds).items() if not done.get(it["name"])] if kinds else []
    if not items:
        return (f"Он просит прислать {what}. Подходящего ({what}) у тебя нет или уже отправлено - "
                "не подсовывай вместо этого другое (видео/голосовое вместо фото и т.п.), "
                "отмажься текстом по-человечески.")
    lst = "; ".join(f"[медиа: {rel}] - {it['about']}" + (" (потяни время)" if it["when"] == "later" else "")
                    for rel, it in items)
    top = media_on_topic(history or [], items)
    best = (f" По теме его просьбы больше всего подходит: {', '.join(f'[медиа: {r}]' for r in top)} - "
            "если по описанию это то, о чём он просит, отправь его тегом, а не отказывайся.") if top else ""
    return (f"Он просит прислать {what}. Подходят ТОЛЬКО эти твои файлы: {lst}.{best} "
            "Если по описанию один из них - то, что он просит, поставь его тег. Если просит другое "
            "(не то, что на них) - не ставь тег, отмажься текстом. Файлы другого вида не предлагай.")


def media_note(kinds: set[str] | None = None) -> str:
    """Список медиа для системного промпта (одинаковый для всех чатов — кэшируется)."""
    items = load_media(kinds)
    if not items:
        return ""
    lines = []
    for rel, it in items.items():
        when = "можно сразу" if it["when"] == "now" else "ПОТЯНИ ВРЕМЯ"
        lines.append(f"- {rel} [{MEDIA_KIND_RU[it['kind']]}, {when}]: {it['about']}")
    plural = {"photo": "фото", "video": "видео", "voice": "голосовые", "round": "кружочки"}
    kinds = ", ".join(plural[k] for k in MEDIA_KINDS if k in {i["kind"] for i in items.values()})
    return (
        "=== Твои медиа ===\n"
        f"У тебя есть свои готовые {kinds} (это исключение из правила «не давай фото»: эти - можно):\n"
        + "\n".join(lines) + "\n"
        "Отправить - в конце ответа отдельной строкой: [медиа: имя]. Только из списка, по одному за раз.\n"
        + (f"Исключение - голосовые и кружочки: их можно несколько подряд (не больше {MEDIA_ROW}), если "
           "вместе они звучат как живая речь (одно «привет», следом другое «как дела»). Каждый тег - на "
           "своей строке, в том порядке, в каком отправлять. Не лепи подряд несвязанные и не повторяй одно "
           "и то же.\n" if MEDIA_ROW > 1 else "")
        + ("«можно сразу» - отправляй, когда просят или это к месту по разговору.\n" if MEDIA_SELF else
           "Отправляй ТОЛЬКО если собеседник сам просит прислать фото/видео/голосовое/кружок или "
           "показать что-то. Сам, без просьбы, никогда не предлагай и не отправляй.\n") +
        "«ПОТЯНИ ВРЕМЯ» - на первую просьбу не отправляй: отмажься как человек («щас не могу», "
        "«потом скину», «а зачем тебе)»). Если просит снова и общение нормальное - скажи что-то вроде "
        "«ладно, позже скину» и поставь тег: оно уйдёт само через какое-то время.\n"
        "Отправляй то, что просят: просят фото - фото, голосовое - голосовое; и только если по "
        "описанию оно подходит к разговору, иначе отмажься текстом. "
        "Не пиши «ладно, вот моё фото», «держи» - просто тег; если хочешь что-то сказать к фото - "
        "коротко и по-живому («это мой кот, спит как обычно»), это уйдёт подписью к фото. "
        "Не описывай своё фото/видео подробно и не пиши пометки вроде [фото] - только тег. "
        "К голосовому/кружку не пиши текстом то, что в нём уже сказано: слова из «…» собеседник "
        "услышит сам - ставь только тег.\n\n"
    )


def _ffprobe_duration(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=30)
        return max(0.0, float(r.stdout.strip() or 0))
    except Exception:  # noqa: BLE001
        return 0.0


def _cached_convert(src: Path, suffix: str, args: list[str]) -> Path | None:
    """ffmpeg-конвертация с кэшем в MEDIA_DIR/.cache (пересобирается, если исходник новее)."""
    MEDIA_CACHE.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^\w.-]+", "_", src.relative_to(MEDIA_DIR).as_posix())
    out = MEDIA_CACHE / f"{key}{suffix}"
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), *args, str(out)],
                       check=True, capture_output=True, timeout=300)
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[медиа] ffmpeg не смог {src.name}: {exc}", file=sys.stderr)
        out.unlink(missing_ok=True)
        return None


def _waveform(path: Path) -> bytes | None:
    """Волна голосового (100 столбиков по 5 бит), как рисует сам Telegram."""
    from telethon.utils import encode_waveform  # noqa: PLC0415
    try:
        pcm = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-ac", "1",
                              "-ar", "8000", "-f", "s16le", "-"], capture_output=True, check=True, timeout=60).stdout
    except Exception:  # noqa: BLE001
        return None
    import array  # noqa: PLC0415
    samples = array.array("h", pcm[: len(pcm) // 2 * 2])
    if not samples:
        return None
    n = 100
    step = max(1, len(samples) // n)
    peaks = [max((abs(x) for x in samples[i * step:(i + 1) * step]), default=0) for i in range(n)]
    top = max(peaks) or 1
    return encode_waveform(bytes(min(31, p * 31 // top) for p in peaks))


def _audio_codec(path: Path) -> str:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                            "stream=codec_name", "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip().lower()
    except Exception:  # noqa: BLE001
        return ""


def _prepare_voice(src: Path) -> tuple[Path, float, bytes | None] | None:
    # голосовое в Telegram — это Opus в OGG; .ogg с Vorbis внутри тоже перекодируем
    native = src.suffix.lower() in (".ogg", ".oga", ".opus") and _audio_codec(src) == "opus"
    path = src if native else _cached_convert(
        src, ".ogg", ["-vn", "-ac", "1", "-c:a", "libopus", "-b:a", "48k", "-application", "voip"])
    if not path:
        return None
    return path, _ffprobe_duration(path), _waveform(path)


def _prepare_round(src: Path) -> tuple[Path, float] | None:
    # кружок — квадратное видео до 640px и до 60 сек: обрезаем по центру
    path = _cached_convert(src, ".mp4", [
        "-t", "60", "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=384:384,setsar=1",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart"])
    if not path:
        return None
    return path, _ffprobe_duration(path)


async def send_media(chat_id: int, it: dict, caption: str | None = None) -> int | None:
    """Отправить медиа «как человек»: перед голосовым висит «записывает аудио» столько,
    сколько оно длится, перед кружком — «записывает видео»."""
    from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo  # noqa: PLC0415
    kind, src = it["kind"], it["path"]
    if kind == "photo":
        async with client.action(chat_id, "photo"):
            await asyncio.sleep(random.uniform(1, 3))
            msg = await tg(client.send_file(chat_id, str(src), caption=caption or None), CFG["tg_timeout"] * 3)
    elif kind == "video":
        async with client.action(chat_id, "video"):
            await asyncio.sleep(random.uniform(1, 3))
            msg = await tg(client.send_file(chat_id, str(src), supports_streaming=True, caption=caption or None),
                           CFG["tg_timeout"] * 5)
    elif kind == "voice":
        prep = await asyncio.to_thread(_prepare_voice, src)
        if not prep:
            return None
        path, dur, wave = prep
        async with client.action(chat_id, "record-audio"):
            await asyncio.sleep(min(300, dur * random.uniform(1.0, 1.15) + random.uniform(0.5, 1.5)))
        async with client.action(chat_id, "audio"):
            msg = await tg(client.send_file(
                chat_id, str(path), voice_note=True,
                attributes=[DocumentAttributeAudio(duration=int(round(dur)), voice=True, waveform=wave)]),
                CFG["tg_timeout"] * 3)
    else:  # round
        prep = await asyncio.to_thread(_prepare_round, src)
        if not prep:
            return None
        path, dur = prep
        async with client.action(chat_id, "record-round"):
            await asyncio.sleep(min(70, dur * random.uniform(1.0, 1.15) + random.uniform(0.5, 1.5)))
        async with client.action(chat_id, "round"):
            msg = await tg(client.send_file(
                chat_id, str(path), video_note=True,
                attributes=[DocumentAttributeVideo(duration=int(round(dur)), w=384, h=384, round_message=True)]),
                CFG["tg_timeout"] * 3)
    return msg.id


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower().replace("ё", "е")))


def drop_spoken(caption: str, it: dict) -> str:
    """Убрать из текста к голосовому/кружку то, что в нём уже сказано вслух: человек не
    пишет следом то же самое, что только что произнёс."""
    if it["kind"] not in ("voice", "round"):
        return caption
    said = _words(" ".join(x or y for x, y in _QUOTED_RE.findall(str(it.get("about") or ""))))
    if not said:
        return caption

    def repeats(text: str) -> bool:
        w = _words(text)
        same = w & said
        return bool(same) and len(same) >= 0.6 * len(said) and len(same) >= 0.5 * len(w)

    # по фразам: повтор убираем, а то, что добавлено от себя («только честно»), оставляем
    parts = [x for x in re.split(r"(?<=[.!?…])\s+", caption) if x.strip()]
    left = " ".join(x for x in parts if not repeats(x)).strip()
    return "" if repeats(left) else left


def _media_label(it: dict) -> str:
    return f"[ты отправил {MEDIA_KIND_RU[it['kind']]}: {it['about']}]"


async def _deliver_media(chat_id: int, it: dict, name: str, anon_partner: int | None,
                         force: bool = False, caption: str | None = None, count: bool = False) -> None:
    """count — засчитать в лимит ответов в час (отложенное медиа уходит отдельно от ответа)."""
    done = media_sent_in(chat_id)
    if not force and (state["paused"] or str(chat_id) in state["muted"]):
        done.pop(it["name"], None)
        save_state()
        return
    if anon_partner is not None and (not state.get("anon_active") or state.get("anon_partner") != anon_partner):
        done.pop(it["name"], None)  # иначе «pending» висит до перезапуска
        save_state()
        return  # анонимный собеседник уже сменился
    msg_id = await send_media(chat_id, it, caption if it["kind"] in ("photo", "video") else None)
    if not msg_id:
        done.pop(it["name"], None)
        save_state()
        await notify(f"🖼 {name}: не смог отправить {it['name']}", important=True)
        return
    remember_bot_msg(chat_id, msg_id)
    done[it["name"]] = f"sent:{msg_id}"   # id — чтобы потом проверить, не удалено ли
    state.setdefault("media_msgs", {})[f"{chat_id}:{msg_id}"] = _media_label(it) + (
        f" с подписью «{caption}»" if caption and it["kind"] in ("photo", "video") else "")
    keys = list(state["media_msgs"])
    for k in keys[:-500]:
        state["media_msgs"].pop(k, None)
    if count:
        count_reply(chat_id)
    save_state()
    if any(c["chat"] and c["chat"].id == chat_id for c in CONTROL_CONNS):
        try:
            sent = await tg(client.get_messages(chat_id, ids=msg_id))
            if sent:
                control.watch_push(chat_id, sent)
        except Exception as exc:  # noqa: BLE001
            print(f"[ub] не показал медиа бота: {exc}", file=sys.stderr)
    print(f"[{chat_id}] → {MEDIA_KIND_RU[it['kind']]} {it['name']}" + (f" + «{caption}»" if caption else ""))
    if caption and it["kind"] in ("voice", "round"):
        # к голосовому/кружку подпись не цепляют — пишут после, отдельным сообщением
        await asyncio.sleep(random.uniform(1, 3))
        await responder.send_human(chat_id, caption, fast=anon_partner is not None)
    await notify(f"🖼 → {name}: {MEDIA_KIND_RU[it['kind']]} {it['name']}" + (f"\n{caption}" if caption else ""))


async def media_still_there(chat_id: int, it: dict) -> bool:
    """Отправленное медиа ещё в чате? (могли удалить — тогда «уже отправлено» неправда)."""
    st = media_sent_in(chat_id).get(it["name"], "")
    msg_id = int(st.split(":", 1)[1]) if st.startswith("sent:") else None
    if msg_id is None:  # старая запись без id — ищем по подписи в media_msgs
        label = _media_label(it)
        ids = [int(k.split(":", 1)[1]) for k, v in state.get("media_msgs", {}).items()
               if k.startswith(f"{chat_id}:") and v == label]
        msg_id = ids[-1] if ids else None
    if msg_id is None:
        return False
    try:
        m = await tg(client.get_messages(chat_id, ids=msg_id))
    except Exception:  # noqa: BLE001
        return True  # не смогли проверить — считаем, что на месте (лучше не дублировать)
    return bool(m)


async def do_media_action(chat_id: int, ref: str, name: str, anon: bool = False, now: bool = False,
                          caption: str | None = None) -> bool:
    """True — медиа ушло или поставлено в очередь; False — ничего не отправлено."""
    it = find_media(ref, set(MEDIA_KINDS) if now else None)  # по твоему указанию — любые виды
    if not it:
        print(f"[{name}] медиа «{ref}» нет / вид выключен (MEDIA_SEND)")
        await notify(f"🖼 {name}: модель хотела отправить «{ref}», такого нет")
        return False
    done = media_sent_in(chat_id)
    if done.get(it["name"], "").startswith("sent") and not await media_still_there(chat_id, it):
        done.pop(it["name"], None)  # то сообщение удалили из чата — можно отправить снова
    if done.get(it["name"]):
        print(f"[{name}] {it['name']} уже {'в очереди' if done[it['name']] == 'pending' else 'отправлено'} — не дублирую")
        return False
    anon_partner = state.get("anon_partner") if anon else None
    if it["when"] == "now" or now:  # now — ты сам попросил через .ub tell: без оттягивания
        done[it["name"]] = "pending"
        await asyncio.sleep(random.uniform(1, 4))
        await _deliver_media(chat_id, it, name, anon_partner, caption=caption)
        return True
    lo, hi = sorted(it["delay"])
    wait = random.uniform(lo, hi) * 60
    done[it["name"]] = "pending"
    entry = {"chat_id": chat_id, "name": it["name"], "due": time.time() + wait,
             "anon_partner": anon_partner, "who": name}
    state["media_queue"].append(entry)
    save_state()
    print(f"[{name}] {it['name']} — потяну время, отправлю через {int(wait // 60)} мин")
    await notify(f"⏳ {name}: {it['name']} уйдёт через ~{int(wait // 60)} мин")
    schedule_later_media(entry, it)
    return True


def schedule_later_media(entry: dict, it: dict) -> None:
    """Отложенная отправка по записи из state["media_queue"]: запись живёт, пока медиа не ушло,
    поэтому перезапуск бота её не теряет (см. restore_media_queue)."""
    chat_id, key = entry["chat_id"], f"{entry['chat_id']}:{entry['name']}"

    async def later() -> None:
        try:
            await asyncio.sleep(max(0.0, entry["due"] - time.time()))
            await _deliver_media(chat_id, it, entry["who"], entry.get("anon_partner"), count=True)
        except asyncio.CancelledError:
            _media_tasks.pop(key, None)
            raise   # остановка бота: запись остаётся в очереди и уйдёт после перезапуска
        except Exception as exc:  # noqa: BLE001
            print(f"[{entry['who']}] отложенное медиа не ушло: {exc}", file=sys.stderr)
            media_sent_in(chat_id).pop(it["name"], None)
        _media_tasks.pop(key, None)
        _drop_queue_entry(entry)

    _media_tasks[key] = spawn(later())


def _drop_queue_entry(entry: dict) -> None:
    if entry in state["media_queue"]:
        state["media_queue"].remove(entry)
        save_state()


async def restore_media_queue() -> None:
    """После запуска: отложенные медиа, обещанные до перезапуска, уходят по расписанию.
    Просроченные (бот был выключен) — через пару минут; просроченные больше чем на 3 ч — уже не к месту."""
    now = time.time()
    for entry in list(state["media_queue"]):
        it = find_media(entry.get("name", ""), set(MEDIA_KINDS))
        late = now - entry.get("due", 0)
        if not it or late > 3 * 3600:
            print(f"[медиа] отложенное {entry.get('name')} для {entry.get('who')} — "
                  + ("файла больше нет" if not it else "слишком поздно, не отправляю"))
            media_sent_in(entry["chat_id"]).pop(entry.get("name"), None)
            state["media_queue"].remove(entry)
            continue
        if late > 0:
            entry["due"] = now + random.uniform(60, 180)
        media_sent_in(entry["chat_id"])[it["name"]] = "pending"
        schedule_later_media(entry, it)
        print(f"[медиа] после перезапуска: {it['name']} для {entry['who']} уйдёт через "
              f"{int((entry['due'] - now) // 60)} мин")
    save_state()


def media_history_label(chat_id: int, msg_id: int) -> str | None:
    return state.get("media_msgs", {}).get(f"{chat_id}:{msg_id}")


# просьбы записать голосовое — бот голосом не отвечает
_VOICE_ASK_RE = re.compile(
    r"(запиши|скинь|отправь|кинь|пришли|давай|можешь|хочу|скажи)\b[^.!?\n]{0,30}"
    r"(голосов\w*|гс\b|войс\w*|голосом)|голосом скажи|голос (твой )?(услышать|послушать)|"
    r"\b(send|record)\b[^.!?\n]{0,20}\b(voice|vm)\b|voice (message|note)", re.I)
# модель иногда копирует пометки из истории («[голосовое, 0:06]», «[кружочек 0:03]») — в ответ их не шлём
_FAKE_MEDIA_RE = re.compile(r"\[\s*(?:ты отправил|голос\w*|кружоч\w*|видео|фото|стикер|гифк\w*|voice)[^\]\n]*\]\s*", re.I)


def strip_fake_media(text: str) -> str:
    return _FAKE_MEDIA_RE.sub("", text).strip() if text else text
