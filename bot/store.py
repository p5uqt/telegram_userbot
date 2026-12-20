"""state.json, белый список, настройки чатов (set), лимит ответов, часы сна."""
import json
import os
import random
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from telethon.tl.types import User

from .config import ACCOUNT, CFG, MEDIA_KINDS, STATE_DIR
from .shared import _reply_group, anon_touch, is_anon_bot, rt

STATE_FILE = STATE_DIR / "state.json"


def _read(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("paused"), bool):
        raise ValueError("нет признака паузы")
    for key, kind in (("muted", list), ("allow_add", dict), ("allow_del", dict),
                      ("drafts", list), ("media_queue", list), ("chat_cfg", dict),
                      ("bot_ids", dict), ("simulate", bool)):
        if key in data and not isinstance(data[key], kind):
            raise ValueError(f"повреждено поле {key}")
    for row in data.get("media_queue", []):
        if not isinstance(row, dict) or not isinstance(row.get("chat_id"), int) or not isinstance(row.get("due"), (int, float)) or not isinstance(row.get("name"), str):
            raise ValueError("повреждена очередь медиа")
    for row in data.get("drafts", []):
        if not isinstance(row, dict) or not isinstance(row.get("chat_id"), int) or not isinstance(row.get("no"), int) or not isinstance(row.get("acts"), list):
            raise ValueError("повреждены черновики")
    if any(not isinstance(uid, str) for uid in data.get("muted", [])):
        raise ValueError("повреждены ограничения")
    return data


def load_state() -> dict:
    backup = STATE_FILE.with_suffix(".json.bak")
    try:
        data = _read(STATE_FILE)
    except (ValueError, OSError) as exc:
        if isinstance(exc, FileNotFoundError) and not backup.exists():
            data = {}
        else:
            try:
                data = _read(backup)
            except (ValueError, OSError) as error:
                raise RuntimeError("state.json повреждён, рабочей копии нет. Запуск остановлен") from error
            data["paused"] = True
            data["media_queue"] = []
            for draft in data.get("drafts", []):
                draft["status"] = "failed"
            print("[state] восстановлена копия, проверь запреты и черновики перед resume", file=sys.stderr)
    for draft in data.get("drafts", []):
        if draft.get("status") == "sending":
            draft["status"] = "failed"
        draft.setdefault("status", "pending")
    data.setdefault("paused", False)
    data.setdefault("muted", [])
    data.setdefault("bot_ids", {})  # chat_id -> [message ids sent by the bot]
    data.setdefault("anon_active", False)
    data.setdefault("anon_partner", 0)
    data.setdefault("anon_gender", None)  # None | "girl" | "boy"
    data.setdefault("allow_add", {})     # id → подпись: добавлены командой allow (сверх ALLOW_USERS)
    data.setdefault("allow_del", {})     # id → подпись: убраны командой deny (главнее .env)
    data.setdefault("chat_cfg", {})      # id → настройки чата (команда set)
    data.setdefault("drafts", [])        # черновики, ждущие подтверждения (APPROVE / approve)
    data.setdefault("media_queue", [])   # отложенные медиа: переживают перезапуск
    data.setdefault("last_reply", {})    # id чата → id сообщений последнего ответа бота (undo)
    return data


state = load_state()


def save_state() -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()
    backup = STATE_FILE.with_suffix(".json.bak")
    atomic_write(STATE_FILE, payload)
    try:
        atomic_write(backup, payload)
    except OSError as exc:
        print(f"[state] не обновилась резервная копия: {exc}", file=sys.stderr)


def atomic_write(path: Path, payload: bytes):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
        tmp = Path(fh.name)
        try:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def remember_bot_msg(chat_id: int, msg_id: int) -> None:
    ids = state["bot_ids"].setdefault(str(chat_id), [])
    ids.append(msg_id)
    del ids[:-300]
    if chat_id in _reply_group:
        _reply_group[chat_id].append(msg_id)
    if rt.anon_chat_id is not None and chat_id == rt.anon_chat_id:
        # своих отправок Telegram этому клиенту не присылает — on_outgoing их не видит,
        # поэтому «мы написали» для таймера /next отмечаем здесь
        anon_touch("out")


def is_bot_msg(chat_id: int, msg_id: int) -> bool:
    return msg_id in state["bot_ids"].get(str(chat_id), [])


sent_log: dict[int, list[float]] = {}


def allowed(u: User) -> bool:
    if str(u.id) in state["muted"] or str(u.id) in state["allow_del"]:
        return False
    if CFG["anon_bot"]:
        return is_anon_bot(u)  # anon mode: nothing else gets answered
    if u.bot or u.is_self or u.support:
        return False
    if str(u.id) in state["allow_add"]:
        return True
    if str(u.id) in CFG["allow"] or (u.username or "").lower() in CFG["allow"]:
        return True
    # номер телефона: «+380 99 123-45-67» в ALLOW_USERS. Telegram отдаёт номер,
    # только если человек есть у тебя в контактах (или открыл номер в приватности)
    phones = {re.sub(r"\D", "", x) for x in CFG["allow"] if x.startswith("+")}
    if u.phone and re.sub(r"\D", "", u.phone) in phones:
        return True
    return CFG["allow_non_contacts"] and not u.contact


def chat_limit(chat_id: int, anon: bool = False) -> int:
    lim = chat_cfg(chat_id).get("limit")
    if lim is not None:
        return int(lim)
    return CFG["anon_max_per_hour"] if anon else CFG["max_per_hour"]


def count_reply(chat_id: int) -> None:
    """Один ответ — одна отметка, сколько бы сообщений он ни занял (лимит — в ответах, не в сообщениях)."""
    sent_log.setdefault(chat_id, []).append(time.time())


def rate_ok(chat_id: int, anon: bool = False) -> bool:
    now = time.time()
    log = [t for t in sent_log.get(chat_id, []) if now - t < 3600]
    sent_log[chat_id] = log
    limit = chat_limit(chat_id, anon)
    if limit <= 0:
        return True  # 0 = без лимита
    return len(log) < limit


def rate_free_at(chat_id: int) -> float:
    """Когда освободится место в лимите (самый старый ответ за час выйдет из окна)."""
    log = sent_log.get(chat_id) or [time.time()]
    return min(log) + 3600


# ── настройки отдельного чата (команда set) ─────────────────────────────────
CHAT_KEYS = {
    "approve": "on|off — ответы этому человеку только после твоего подтверждения",
    "delay": "мин-макс сек — пауза перед прочтением (например 5-30; 0 — без паузы)",
    "limit": "N — лимит ответов в час (0 — без лимита)",
    "media": "off | all | photo,video,voice,round — какие свои медиа бот может слать ему сам",
    "tone": "текст — как писать именно ему («серьёзнее, без подколов»)",
    "sleep": "on|off — соблюдать ли часы сна (SLEEP_HOURS) в этом чате",
}
_ON = {"on", "1", "да", "yes", "вкл", "true"}
_OFF = {"off", "0", "нет", "no", "выкл", "false"}
_KIND_ALIASES = {"фото": "photo", "видео": "video", "голосовые": "voice", "голосовое": "voice", "гс": "voice",
                 "кружки": "round", "кружочки": "round", "кружок": "round"}


def chat_cfg(chat_id: int) -> dict:
    return state["chat_cfg"].get(str(chat_id), {})


def parse_chat_value(key: str, raw: str) -> tuple[object, str]:
    """Значение настройки чата из текста → (значение, ошибка)."""
    v = raw.strip().lower()
    if key in ("approve", "sleep"):
        if v in _ON:
            return True, ""
        if v in _OFF:
            return False, ""
        return None, f"{key}: on или off"
    if key == "delay":
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?", v)
        if not m:
            return None, "delay: например 5-30 (секунд) или 0"
        lo, hi = float(m.group(1)), float(m.group(2) or m.group(1))
        return [min(lo, hi), max(lo, hi)], ""
    if key == "limit":
        return (int(v), "") if v.isdigit() else (None, "limit: целое число, 0 — без лимита")
    if key == "media":
        if v in _OFF:
            return [], ""
        if v in ("all", "все", "всё"):
            return list(MEDIA_KINDS), ""
        kinds = [_KIND_ALIASES.get(x, x) for x in re.split(r"[\s,]+", v) if x]
        bad = [x for x in kinds if x not in MEDIA_KINDS]
        if bad:
            return None, f"media: не знаю {', '.join(bad)} — photo, video, voice, round, all или off"
        return sorted(set(kinds)), ""
    if key == "tone":
        return (raw.strip(), "") if raw.strip() else (None, "tone: напиши, как с ним общаться")
    return None, f"нет настройки «{key}» — {', '.join(CHAT_KEYS)}"


def chat_value_text(key: str, val) -> str:
    if key in ("approve", "sleep"):
        return "on" if val else "off"
    if key == "delay":
        return "0" if not val[1] else f"{val[0]:g}-{val[1]:g} с"
    if key == "media":
        return ", ".join(val) if val else "off"
    return str(val)


def chat_read_delay(chat_id: int) -> tuple[float, float]:
    d = chat_cfg(chat_id).get("delay")
    return (float(d[0]), float(d[1])) if d else (CFG["read_min"], CFG["read_max"])


def needs_approval(chat_id: int) -> bool:
    v = chat_cfg(chat_id).get("approve")
    if v is not None:
        return bool(v)
    return bool(state.get("approve_default", CFG["approve"]))


# ── часы сна (SLEEP_HOURS) ─────────────────────────────────────────────────────
def _parse_sleep(spec: str) -> tuple[int, int] | None:
    """«1-9», «23:30-08:00» → (минута начала, минута конца) от полуночи; пусто/ошибка — None."""
    m = re.fullmatch(r"\s*(\d{1,2})(?::(\d\d))?\s*-\s*(\d{1,2})(?::(\d\d))?\s*", spec or "")
    if not m:
        return None
    a = int(m.group(1)) * 60 + int(m.group(2) or 0)
    b = int(m.group(3)) * 60 + int(m.group(4) or 0)
    if a >= 24 * 60 or b > 24 * 60 or a == b:
        return None
    return a, b % (24 * 60)


SLEEP = _parse_sleep(CFG["sleep"])
if CFG["sleep"] and not SLEEP:
    print(f"[сон] SLEEP_HOURS={CFG['sleep']!r} не понял (нужно вроде 1-9 или 23:30-08:00) — сон выключен",
          file=sys.stderr)


def sleep_until(now: datetime | None = None) -> float | None:
    """Сейчас «сплю»? → когда проснусь (epoch), иначе None. Время пробуждения — конец SLEEP_HOURS плюс
    случайная задержка до SLEEP_WAKE_JITTER_MINUTES, одна и та же в пределах одной ночи."""
    if not SLEEP:
        return None
    now = now or datetime.now()
    a, b = SLEEP
    for shift in (-1, 0, 1):
        day = (now + timedelta(days=shift)).replace(hour=0, minute=0, second=0, microsecond=0)
        start = day + timedelta(minutes=a)
        end = day + timedelta(minutes=b, days=1 if b <= a else 0)
        jitter = random.Random(f"{ACCOUNT}:{end.date()}").uniform(0, max(0.0, CFG["sleep_jitter"]))
        end += timedelta(minutes=jitter)
        if start <= now < end:
            return end.timestamp()
    return None


def chat_sleep_until(chat_id: int) -> float | None:
    if chat_cfg(chat_id).get("sleep") is False:
        return None
    return sleep_until()
