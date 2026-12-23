"""Входящие медиа: расшифровка голосовых (whisper), фото/видео для vision, одноразовые, описание сообщений."""
import asyncio
import base64
import io
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from telethon.tl import functions

from . import files
from .config import CFG, STATE_DIR, env_float, env_str
from .shared import client, notify, tg

# ── голосовые: распознавание речи (faster-whisper, локально на CPU) ──────────
WHISPER_MODEL = env_str("WHISPER_MODEL", default="small").strip()   # "" / 0 — выключить
WHISPER_THREADS = int(env_float("WHISPER_THREADS", 4))
WHISPER_LANG = env_str("WHISPER_LANGUAGE", default="").strip() or None  # пусто = автоопределение
VOICE_MAX_SEC = int(env_float("VOICE_MAX_SECONDS", 300))  # длиннее — не слушаем (как живой человек)
VOICE_CACHE_FILE = STATE_DIR / "voice_cache.json"


def looks_hallucinated(text: str) -> bool:
    """Whisper на шуме/тишине выдаёт «S-S-S-S-S…», «да да да да да…», «Субтитры сделал…»."""
    t = text.strip().lower()
    if not t:
        return False
    if re.search(r"субтитр|редактор субтитров|продолжение следует|спасибо за просмотр|amara\.org", t):
        return True
    tokens = re.findall(r"\w+", t)
    if len(tokens) >= 6 and len(set(tokens)) / len(tokens) < 0.3:
        return True
    return bool(re.search(r"(.{1,4})\1{7,}", t.replace(" ", "")))


try:
    voice_cache: dict[str, str] = json.loads(VOICE_CACHE_FILE.read_text(encoding="utf-8"))
    # старые «расшифровки»-галлюцинации и пустышки кружков, прочитанных до исправления, — расшифруем заново
    voice_cache = {k: v for k, v in voice_cache.items() if not looks_hallucinated(v)}
except Exception:  # noqa: BLE001
    voice_cache = {}
_whisper = None
_whisper_lock = asyncio.Lock()


def _vkey(msg) -> str:
    return f"{msg.chat_id}:{msg.id}"


def _dur(msg) -> str:
    d = int(getattr(msg.file, "duration", 0) or 0)
    return f"{d // 60}:{d % 60:02d}"


def voice_text(msg) -> str | None:
    """Расшифровка из кэша: текст, "" (тишина/без слов) или None (не расшифровано)."""
    return voice_cache.get(_vkey(msg))


def whisper_on() -> bool:
    return WHISPER_MODEL not in ("", "0", "off", "none")


def _load_whisper():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel  # noqa: PLC0415
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=WHISPER_THREADS)
    return _whisper


def _transcribe(raw: bytes) -> str:
    return _transcribe_lang(raw)[0]


def _transcribe_lang(raw: bytes) -> tuple[str, str | None]:
    """Текст + язык, который определил whisper (или WHISPER_LANGUAGE, если задан)."""
    import numpy as np  # noqa: PLC0415
    # PyAV в faster-whisper капризничает с версиями — декодируем системным ffmpeg
    # через файл, а не pipe: у видео/кружков служебный блок mp4 часто в конце файла,
    # и из потока ffmpeg его не прочитает
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.media"
        src.write_bytes(raw)
        pcm = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(src), "-vn",
             "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
            capture_output=True, check=True, timeout=120).stdout
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    segs, info = _load_whisper().transcribe(
        audio, language=WHISPER_LANG, beam_size=1, vad_filter=True, condition_on_previous_text=False,
        initial_prompt="Привет, ну короче, слушай. Да, норм, а ты как?")
    # куски, где модель «уверена», что речи нет, и зацикленный мусор — выбрасываем
    text = " ".join(x.text.strip() for x in segs if x.no_speech_prob < 0.6).strip()
    lang = WHISPER_LANG or (info.language if getattr(info, "language_probability", 0) >= 0.6 else None)
    return ("", None) if looks_hallucinated(text) else (text, lang if text else None)


async def load_voice(m) -> None:
    """Расшифровать голосовое/кружочек собеседника (один раз, результат в кэше на диске)."""
    key = _vkey(m)
    if key in voice_cache or not whisper_on():
        return
    dur = int(getattr(m.file, "duration", 0) or 0)
    if dur > VOICE_MAX_SEC:
        voice_cache[key] = f"(очень длинное, {dur // 60} мин - ты его не слушал и слушать не хочешь)"
        return
    if m.video and not m.video_note and int(getattr(m.file, "size", 0) or 0) > VIDEO_MAX_MB * 1024 * 1024:
        return  # большое видео целиком не качаем — только кадры из превью
    try:
        raw = await download_cached(m)
        async with _whisper_lock:  # по одному, чтобы не душить CPU
            t0 = time.time()
            try:
                text = await asyncio.to_thread(_transcribe, raw)
            except subprocess.CalledProcessError as exc:
                if not (m.video or m.video_note) or b"does not contain any stream" not in (exc.stderr or b""):
                    raise
                text = ""  # видео без звуковой дорожки
        voice_cache[key] = text
        print(f"[voice] {key} {dur}с → {time.time() - t0:.1f}с: {text[:100]}")
        save_voice_cache()
    except Exception as exc:  # noqa: BLE001
        print(f"[voice] не смог расшифровать {key}: {exc}", file=sys.stderr)


def save_voice_cache() -> None:
    while len(voice_cache) > 2000:
        voice_cache.pop(next(iter(voice_cache)))
    tmp = VOICE_CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(voice_cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(VOICE_CACHE_FILE)


_raw_cache: dict[str, bytes] = {}   # последние скачанные файлы: видео нужно и для звука, и для кадров


async def download_cached(m) -> bytes:
    key = _vkey(m)
    if key not in _raw_cache:
        _raw_cache[key] = await tg(client.download_media(m, file=bytes), CFG["tg_timeout"] * 3)
        while len(_raw_cache) > 3:
            _raw_cache.pop(next(iter(_raw_cache)))
    return _raw_cache[key]


async def preload_whisper() -> None:
    if whisper_on():
        try:
            await asyncio.to_thread(_load_whisper)
            print(f"[voice] whisper «{WHISPER_MODEL}» готов")
        except Exception as exc:  # noqa: BLE001
            print(f"[voice] whisper не загрузился ({exc}) — голосовые не расшифровываю", file=sys.stderr)


def _a() -> str:
    """Окончание рода владельца: «сбросил» / «сбросила»."""
    return "а" if CFG["owner_gender"] == "f" else ""


def describe_call(msg) -> str | None:
    """Служебное «звонок» в истории — чтобы модель знала, что он звонил и его сбросили."""
    from telethon.tl.types import (  # noqa: PLC0415
        MessageActionPhoneCall,
        PhoneCallDiscardReasonBusy,
        PhoneCallDiscardReasonMissed,
    )
    act = getattr(msg, "action", None)
    if not isinstance(act, MessageActionPhoneCall):
        return None
    kind = "видеозвонок" if act.video else "звонок"
    if act.duration:
        return f"[{kind}, поговорили {act.duration // 60}:{act.duration % 60:02}]"
    if msg.out:
        return f"[твой {kind} - он не ответил]"
    if isinstance(act.reason, PhoneCallDiscardReasonBusy):
        return f"[{kind} от него - ты сбросил{_a()}, не можешь говорить]"
    if isinstance(act.reason, PhoneCallDiscardReasonMissed):
        return f"[{kind} от него - пропущен, ты не взял{_a()}]"
    return f"[{kind} от него - не состоялся]"


def describe(msg, *, include_document: bool = True) -> str:
    call = describe_call(msg)
    if call:
        return call
    text = (msg.text or "").strip()
    if msg.sticker:
        emoji = getattr(msg.file, "emoji", "") or ""
        return f"[стикер#{msg.id}{' ' + emoji if emoji else ''}]"
    if msg.gif:
        return f"[гифка#{msg.id}] {text}".strip()
    once = " одноразовое" if is_ttl(msg) else ""
    if msg.photo:
        return f"[фото#{msg.id}{once}] {text}".strip()
    if is_ttl_gone(msg):
        return "[одноразовое медиа - уже просмотрено и исчезло]"
    if files.is_doc(msg):
        if not include_document:
            return f"[файл] {text}".strip()
        return files.describe_doc(msg)
    if msg.voice:
        heard = voice_text(msg)
        if heard and heard.startswith("(очень длинное"):
            return f"[голосовое на {_dur(msg)}] {heard}"
        if heard:
            return f"[голосовое, {_dur(msg)}] {heard}"
        if heard == "":
            return "[голосовое без слов]"
        return "[голосовое сообщение]"
    if msg.video_note or msg.video:
        kind = "кружочек" if msg.video_note else "видео"
        heard = voice_text(msg)
        tag = f"[{kind}#{msg.id}{once} {_dur(msg)}]"
        if heard and heard.startswith("(очень длинное"):
            said = " " + heard
        elif heard:
            said = f" говорит: {heard}"
        elif heard == "":
            said = " (без слов)"
        else:
            said = ""
        return f"{tag}{said}" + (f" подпись: {text}" if text else "")
    if msg.media and not text:
        return "[вложение]"
    return text


# id сообщения → data:URL картинки (уменьшенной), чтобы модель видела фото
photo_cache: dict[tuple[int,int], str] = {}
# [фото#id] / [стикер#id 😂] / [гифка#id] — картинка (или кадр) подставляется для модели
PHOTO_TAG_RE = re.compile(r"\[(фото|стикер|гифка|видео|кружочек)#(\d+)((?: [^\]\n]*)?)\]")
NO_PHOTO = "[фото - ты его НЕ видишь, не выдумывай что на нём]"


def media_plain(m: re.Match) -> str:
    return f"[{m.group(1)}{m.group(3)}]"


def media_unseen(m: re.Match) -> str:
    kind, extra = m.group(1), m.group(3)
    if kind == "фото":
        return NO_PHOTO
    if kind == "гифка":
        return "[гифка - ты её не видишь, не выдумывай что на ней]"
    if kind in ("видео", "кружочек"):
        return f"[{kind}{extra} - картинку ты не видишь, не выдумывай что там]"
    return f"[стикер{extra}]"


def media_seen(m: re.Match) -> str:
    kind, extra = m.group(1), m.group(3)
    if kind in ("видео", "кружочек"):
        return (f"[{kind}{extra} - смотри картинку: это {VIDEO_FRAMES} кадра из него по порядку "
                "(слева направо, сверху вниз). Реагируй на то, что в нём происходит, как будто посмотрел]")
    return {"фото": f"[фото{extra}, смотри картинку]", "гифка": "[гифка, смотри кадр из неё]"}.get(
        kind, f"[стикер{extra}, смотри картинку]")
MAX_PHOTOS = 2      # сколько последних фото собеседника показывать модели
PHOTO_SIDE = 768    # длинная сторона, px: больше — медленнее и больше VRAM


async def load_photo(m) -> None:
    if (m.chat_id, m.id) in photo_cache:
        return
    try:
        raw = await tg(client.download_media(m, file=bytes), CFG["tg_timeout"] * 3)
        if not raw:
            return
        from PIL import Image  # noqa: PLC0415
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        photo_cache[m.chat_id, m.id] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        while len(photo_cache) > 50:
            key = next(iter(photo_cache))
            photo_cache.pop(key)
            ttl_loaded.pop(key, None)
    except Exception as exc:  # noqa: BLE001
        print(f"[photo] не смог загрузить {m.id}: {exc}", file=sys.stderr)


def _frame_from_video(raw: bytes, suffix: str, duration: float) -> bytes | None:
    """Один кадр из середины гифки/видеостикера (ffmpeg). PNG-байты или None."""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / ("in" + suffix)
        src.write_bytes(raw)
        for ss in ([f"{max(0.0, duration / 2):.2f}"] if duration else []) + ["0"]:
            r = subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", ss, "-i", str(src),
                 "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                capture_output=True, timeout=60)
            if r.returncode == 0 and r.stdout:
                return r.stdout
    return None


def _to_data_url(raw: bytes) -> str:
    from PIL import Image  # noqa: PLC0415
    img = Image.open(io.BytesIO(raw))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))  # прозрачный фон стикера → белый, не чёрный
        bg.paste(img, mask=img.split()[-1])
        img = bg
    img = img.convert("RGB")
    img.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def load_media_frame(m) -> None:
    """Стикер/гифка → одна картинка для модели: статичный стикер как есть, видеостикер и
    гифка — кадр из середины, анимированный .tgs — его превью от Telegram."""
    if (m.chat_id, m.id) in photo_cache:
        return
    try:
        mime = (getattr(m.file, "mime_type", "") or "").lower()
        frame = None
        if m.sticker and mime == "application/x-tgsticker":
            frame = await tg(client.download_media(m, file=bytes, thumb=-1), CFG["tg_timeout"] * 3)
        else:
            raw = await tg(client.download_media(m, file=bytes), CFG["tg_timeout"] * 3)
            if raw and mime.startswith("image/"):
                frame = raw
            elif raw:
                dur = float(getattr(m.file, "duration", 0) or 0)
                suffix = ".webm" if "webm" in mime else ".mp4"
                frame = await asyncio.to_thread(_frame_from_video, raw, suffix, dur)
            if not frame:  # запасной вариант — превью
                frame = await tg(client.download_media(m, file=bytes, thumb=-1), CFG["tg_timeout"] * 3)
        if not frame:
            return
        photo_cache[m.chat_id, m.id] = await asyncio.to_thread(_to_data_url, frame)
        while len(photo_cache) > 50:
            key = next(iter(photo_cache))
            photo_cache.pop(key)
            ttl_loaded.pop(key, None)
    except Exception as exc:  # noqa: BLE001
        print(f"[media] не смог взять кадр {m.id}: {exc}", file=sys.stderr)


# ── видео и кружочки: несколько кадров одной картинкой-сеткой ────────────────
VIDEO_FRAMES = int(env_float("VIDEO_FRAMES", 4))          # 4 → сетка 2×2, 6 → 3×2, 9 → 3×3
VIDEO_MAX_MB = env_float("VIDEO_MAX_MB", 300)              # больше — не качаем, только превью
_GRID = {1: (1, 1), 2: (2, 1), 3: (3, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}


def _video_grid(raw: bytes, duration: float, n: int) -> bytes | None:
    """N кадров, равномерно по длине видео, склеенных в одну сетку. JPEG или None.
    Одна картинка вместо N — модель обрабатывает её в разы быстрее."""
    from PIL import Image  # noqa: PLC0415
    cols, rows = _GRID.get(n, (2, 2))
    n = cols * rows
    side = 768 // max(cols, rows)
    dur = duration if duration > 0 else 3.0
    frames = []
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.mp4"
        src.write_bytes(raw)
        for k in range(n):  # середины n равных отрезков: без чёрного первого кадра
            r = subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{dur * (k + 0.5) / n:.3f}", "-i", str(src),
                 "-frames:v", "1", "-vf", f"scale={side}:{side}:force_original_aspect_ratio=decrease",
                 "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=60)
            if r.returncode == 0 and r.stdout:
                frames.append(Image.open(io.BytesIO(r.stdout)).convert("RGB"))
    if not frames:
        return _frame_from_video(raw, ".mp4", duration)
    if len(frames) == 1:
        cols = rows = 1
    grid = Image.new("RGB", (cols * side, rows * side), (0, 0, 0))
    for k, f in enumerate(frames[:cols * rows]):
        x, y = (k % cols) * side, (k // cols) * side
        grid.paste(f, (x + (side - f.width) // 2, y + (side - f.height) // 2))
    buf = io.BytesIO()
    grid.save(buf, "JPEG", quality=85)
    return buf.getvalue()


async def load_video(m) -> None:
    """Видео/кружочек → сетка кадров в photo_cache (для vision-модели)."""
    if (m.chat_id, m.id) in photo_cache:
        return
    try:
        dur = float(getattr(m.file, "duration", 0) or 0)
        size = int(getattr(m.file, "size", 0) or 0)
        frame = None
        if size and size <= VIDEO_MAX_MB * 1024 * 1024:
            raw = await download_cached(m)
            if raw:
                t0 = time.time()
                frame = await asyncio.to_thread(_video_grid, raw, dur, VIDEO_FRAMES)
                print(f"[video] {m.chat_id}:{m.id} {int(dur)}с → кадры за {time.time() - t0:.1f}с")
        if not frame:  # слишком большое или ffmpeg не справился — превью от Telegram
            frame = await tg(client.download_media(m, file=bytes, thumb=-1), CFG["tg_timeout"] * 3)
        if not frame:
            return
        photo_cache[m.chat_id, m.id] = await asyncio.to_thread(_to_data_url, frame)
        while len(photo_cache) > 50:
            key = next(iter(photo_cache))
            photo_cache.pop(key)
            ttl_loaded.pop(key, None)
    except Exception as exc:  # noqa: BLE001
        print(f"[video] не смог взять кадры {m.id}: {exc}", file=sys.stderr)


# ── одноразовые фото/видео («просмотр один раз» / таймер) ────────────────────
# Бот смотрит их как обычные, а после ответа «открывает» в Telegram — они сгорают
# у обоих, как если бы ты сам открыл. Из памяти бота картинка тоже удаляется.
ttl_loaded: dict[tuple[int,int], int] = {}      # id одноразового → chat_id (скачано, ждёт просмотра)
ttl_seen: dict[int, set[int]] = {}   # chat_id → id одноразовых, которые модель уже видела


def is_ttl(msg) -> bool:
    return bool(getattr(msg.media, "ttl_seconds", None)) and bool(msg.photo or msg.video or msg.video_note)


def is_ttl_gone(msg) -> bool:
    """Одноразовое, которое уже открыли: медиа остаётся, но без файла."""
    media = msg.media
    return bool(getattr(media, "ttl_seconds", None)) and not (msg.photo or msg.document)


async def burn_ttl(chat_id: int) -> None:
    ids = sorted(ttl_seen.pop(chat_id, set()))
    from .store import state
    if not ids or state.get("simulate"):
        return
    try:
        res = await tg(client(functions.messages.ReadMessageContentsRequest(id=ids)))
        print(f"[ttl] {chat_id}: открыл одноразовые {ids} (pts_count={getattr(res, 'pts_count', '?')})")
        await asyncio.sleep(2)
        left = [m.id for m in await tg(client.get_messages(chat_id, ids=ids)) if m and is_ttl(m)]
        if left:
            print(f"[ttl] {chat_id}: ВНИМАНИЕ, после открытия файл ещё доступен: {left}", file=sys.stderr)
            await notify(f"⚠️ одноразовые {left} не сгорели после открытия", important=True)
        else:
            print(f"[ttl] {chat_id}: {ids} сгорели (на сервере файла больше нет)")
    except Exception as exc:  # noqa: BLE001
        print(f"[ttl] {chat_id}: не смог открыть одноразовые {ids}: {exc}", file=sys.stderr)
    for i in ids:
        photo_cache.pop((chat_id, i), None)
        ttl_loaded.pop((chat_id, i), None)
        _raw_cache.pop(f"{chat_id}:{i}", None)
