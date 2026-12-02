"""Настройки: .env, аккаунт, личность (personality.toml / persona.md). Ни от чего в bot/ не зависит."""
import os
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent.parent   # корень проекта (где userbot.py)
sys.path.insert(0, str(HERE))
import accounts  # noqa: E402


# несколько аккаунтов: --account <имя> (см. accounts.py); без флага — main, как раньше
ACCOUNT = accounts.pop_account_arg(sys.argv)
ACC_DIR = accounts.account_dir(ACCOUNT)
STATE_DIR = accounts.state_dir(ACCOUNT)


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


if ACCOUNT != accounts.MAIN:
    if not ACC_DIR.is_dir():
        sys.exit(f"нет аккаунта «{ACCOUNT}»: сначала войди — login.py -a {ACCOUNT} +380… или qr_login.py -a {ACCOUNT}")
    load_env(ACC_DIR / ".env")   # сначала отличия аккаунта — load_env не перезаписывает уже заданное
load_env(HERE / ".env")


def env_list(name: str) -> list[str]:
    return [x.strip().lstrip("@").lower() for x in os.environ.get(name, "").split(",") if x.strip()]


def env_str(*names: str, default: str = "") -> str:
    """Первая непустая переменная из списка (новое имя, затем старые)."""
    for n in names:
        v = os.environ.get(n, "").strip()
        if v:
            return v
    return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


CFG = {
    "api_id": int(os.environ.get("TG_API_ID", "0") or 0),
    "api_hash": os.environ.get("TG_API_HASH", ""),
    "allow": set(env_list("ALLOW_USERS")),
    "allow_non_contacts": os.environ.get("ALLOW_NON_CONTACTS", "0") == "1",
    # Движок: openai (любой OpenAI-совместимый API), llamacpp (то же + параметры
    # llama-server), ollama (родной API Ollama)
    "engine": os.environ.get("ENGINE", "openai").strip().lower(),
    "ollama_url": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
    "ollama_model": os.environ.get("OLLAMA_MODEL", "qwen3:8b"),
    "ollama_ctx": int(env_float("OLLAMA_NUM_CTX", 16384)),
    # размышления Qwen3: связнее, но ~в 5 раз дольше (в чат не попадают, вырезаются)
    "ollama_think": os.environ.get("OLLAMA_THINK", "0") == "1",
    "ollama_temp": env_float("OLLAMA_TEMP", 0.6),
    # ENGINE=openai / llamacpp. Старые имена LLAMA_* тоже понимаются.
    "llm_url": env_str("LLM_URL", "LLAMA_URL", default="http://127.0.0.1:8080/v1").rstrip("/"),
    "llm_model": env_str("LLM_MODEL", "LLAMA_MODEL", default="local"),
    "llm_key": env_str("LLM_API_KEY", default=""),
    "llm_think": env_str("LLM_THINK", "LLAMA_THINK", default="0") == "1",
    "llm_temp": float(env_str("LLM_TEMP", "LLAMA_TEMP", default="0.7")),
    "llm_max_tokens": int(env_float("LLM_MAX_TOKENS", 300)),
    # 1 = передавать фото модели (нужна vision-модель; для llama.cpp — с --mmproj)
    "vision": env_str("LLM_VISION", default="0") == "1",
    # пол владельца аккаунта: m | f — от него зависят ответы на «м/д»
    "owner_gender": "f" if os.environ.get("OWNER_GENDER", "m").strip().lower() in ("f", "д", "ж", "female") else "m",
    "read_min": env_float("READ_DELAY_MIN", 15),
    "read_max": env_float("READ_DELAY_MAX", 90),
    "quiet": env_float("QUIET_SECONDS", 12),
    # «печатает» перед отправкой, сек: первое сообщение ответа / последующие. -1 = авто по длине
    "typing_first": env_float("TYPING_FIRST_SECONDS", -1),
    "typing_next": env_float("TYPING_NEXT_SECONDS", -1),
    # «печатает» растёт с длиной сообщения: ~N символов в секунду, как на телефоне
    "typing_cps": env_float("TYPING_CHARS_PER_SECOND", 5),
    "typing_max": env_float("TYPING_MAX_SECONDS", 30),
    # анонимный чат: во сколько раз быстрее «печатает» (там отвечают быстро, а молчуна скипают)
    "anon_typing_speed": max(0.1, env_float("ANON_TYPING_SPEED", 1.6)),
    "takeover_min": env_float("TAKEOVER_MINUTES", 30),
    # В анонимном чате один общий чат: не глушим его на полчаса из-за одной твоей реплики
    "anon_takeover_min": env_float("ANON_TAKEOVER_MINUTES", 2),
    "max_per_hour": int(env_float("MAX_REPLIES_PER_HOUR", 20)),
    # после запуска (и после resume) ответить на непрочитанное не старше стольких часов. 0 — любой давности
    "catch_up_hours": env_float("CATCH_UP_HOURS", 24),
    "history": int(env_float("HISTORY_MESSAGES", 40)),
    # повтор старого сообщения дольше этого окна — уже не «повтор», а новый заход
    "repeat_window_h": env_float("REPEAT_WINDOW_HOURS", 3),
    # пауза в переписке, после которой новое «привет» — нормальное приветствие
    "gap_hours": env_float("CONVERSATION_GAP_HOURS", 2),
    "anon_history": int(env_float("ANON_HISTORY_MESSAGES", 24)),
    # уведомления: all — всё (каждый ответ бота), important — только важное (ошибки, лимиты,
    # «ждёт тебя лично», звонки), off — ничего. Старые значения: 1 = all, 0 = off
    "notify": {"0": "off", "off": "off", "no": "off", "false": "off", "нет": "off",
               "important": "important", "errors": "important", "важное": "important", "2": "important",
               }.get(os.environ.get("NOTIFY", "1").strip().lower(), "all"),
    # куда слать уведомления: пусто — «Избранное»; @канал / @группа / числовой id
    "notify_chat": os.environ.get("NOTIFY_CHAT", "").strip(),
    # часы сна: «1-9», «23:30-08:00»; ночью бот не отвечает, утром отвечает на накопившееся. Пусто — выключено
    "sleep": os.environ.get("SLEEP_HOURS", "").strip(),
    # просыпается не ровно в конец SLEEP_HOURS, а случайно до стольких минут позже
    "sleep_jitter": env_float("SLEEP_WAKE_JITTER_MINUTES", 40),
    # 1 = ответы не уходят сами: бот присылает черновик в «Избранное», ты подтверждаешь (ok / edit / no).
    # Можно включать для отдельных чатов: approve @ник on
    "approve": env_str("APPROVE", default="0") == "1",
    # лог state/userbot.log больше стольких МБ — уезжает в userbot.log.1 и начинается заново. 0 — не трогать
    "log_max_mb": env_float("LOG_MAX_MB", 20),
    # бот управления (control_bot.py): токен от @BotFather; пусто — выключен
    "control_bot_token": os.environ.get("CONTROL_BOT_TOKEN", "").strip(),
    # кто может им пользоваться: id / @ник через запятую; пусто — владельцы аккаунтов userbot
    "control_bot_admins": [x.strip() for x in os.environ.get("CONTROL_BOT_ADMINS", "").split(",") if x.strip()],
    # язык бота управления по умолчанию: en | ru (каждый админ может сменить в меню)
    "control_bot_lang": "ru" if os.environ.get("CONTROL_BOT_LANG", "en").strip().lower().startswith("ru") else "en",
    # какие уведомления присылает бот управления: all | important | off
    "control_bot_notify": {"0": "off", "off": "off", "all": "all", "1": "all"}.get(
        os.environ.get("CONTROL_BOT_NOTIFY", "important").strip().lower(), "important"),
    "timeout": float(env_str("LLM_TIMEOUT_SECONDS", default="240")),
    # У Telethon нет таймаута на запрос: на полумёртвом соединении future не
    # разрешается никогда, и воркер чата залипает навсегда. Ждём столько секунд.
    "tg_timeout": float(env_str("TG_TIMEOUT_SECONDS", default="60")),
    # Сколько секунд один ответ может «думать», прежде чем watchdog его снимет
    "worker_max": float(env_str("WORKER_MAX_SECONDS", default="900")),
    # Сторож самого процесса: если бот целиком не шевелится столько секунд (event loop завис
    # на блокирующем вызове) — выход с кодом 3, run.sh / systemd поднимут заново. 0 — выключен
    "loop_stall": env_float("LOOP_STALL_SECONDS", 180),
    # Anonymous-chat mode: answer ONLY inside this bot (e.g. AnonRuBot)
    "anon_bot": os.environ.get("ANON_BOT", "").strip().lstrip("@").lower(),
    "auto_next": os.environ.get("AUTO_NEXT", "1") == "1",
    # анонимный чат: собеседник молчит столько минут после нашего сообщения (или с начала
    # диалога, если никто ничего не написал) — /next. 0 = выключено. Только для ANON_BOT.
    "anon_idle_min": env_float("ANON_IDLE_MINUTES", 6),
    "anon_max_per_hour": int(env_float("ANON_MAX_REPLIES_PER_HOUR", 60)),
    # входящие звонки: ignore — не трогать (звонок идёт как обычно); decline — сбросить;
    # decline_text — сбросить и написать, что сейчас не может говорить
    "calls": (os.environ.get("CALLS", "ignore").strip().lower() or "ignore"),
    # через сколько секунд сбрасывать (как человек, который посмотрел на экран и сбросил)
    "call_min": env_float("CALL_DECLINE_MIN", 4),
    "call_max": env_float("CALL_DECLINE_MAX", 12),
    # опечатки «как с телефона»: доля ответов с опечаткой и доля исправлений «*слово»
    "typo_chance": env_float("TYPO_CHANCE", 0.06),
    "typo_fix_chance": env_float("TYPO_FIX_CHANCE", 0.35),
    # после запуска пройти по всем недавним перепискам и дописать их в память (state/contacts).
    # 0 — не сканировать: память чата обновится, когда в нём придёт новое сообщение или напишешь ты
    "sync_all": env_str("SYNC_ALL_CONTACTS", default="1") != "0",
    # кого сканировать при запуске в любом случае (даже при SYNC_ALL_CONTACTS=0): @ник, id, +номер
    "sync_list": [x.strip() for x in os.environ.get("SYNC_CONTACTS", "").split(",") if x.strip()],
}


# ── личность: personality.toml (или personality.example.toml) ───────────────
# Где искать persona.md и personality.toml (каждый файл — отдельно, первый найденный):
#   1. personas/<PERSONA>/  — именованная личность, если в .env аккаунта задано PERSONA=<имя>
#                             (одну такую личность могут делить несколько аккаунтов)
#   2. accounts/<аккаунт>/  — своя личность этого аккаунта
#   3. корень               — общая личность (как раньше)
PERSONA_NAME = os.environ.get("PERSONA", "").strip()
if PERSONA_NAME and not accounts.NAME_RE.match(PERSONA_NAME):
    sys.exit(f"PERSONA={PERSONA_NAME!r}: латиница, цифры, _ и -")
if PERSONA_NAME and not (HERE / "personas" / PERSONA_NAME).is_dir():
    sys.exit(f"PERSONA={PERSONA_NAME}: нет папки personas/{PERSONA_NAME}/")
PERSONA_DIRS = ([HERE / "personas" / PERSONA_NAME] if PERSONA_NAME else []) \
    + ([ACC_DIR] if ACC_DIR != HERE else []) + [HERE]


def persona_file(name: str) -> Path:
    """Первый существующий name по PERSONA_DIRS (или общий, если нет нигде)."""
    return next((d / name for d in PERSONA_DIRS if (d / name).exists()), HERE / name)


def _rel(f: Path) -> str:
    return str(f.relative_to(HERE)) if f.is_relative_to(HERE) else str(f)


def persona_src(f: Path) -> str:
    """Откуда взят файл личности — для status: общая / своя аккаунта / personas/<имя>."""
    if not f.exists():
        return "пример" if f.name != "media" else "нет"
    if f.parent == HERE:
        return "общая"
    return "своя аккаунта" if f.parent == ACC_DIR else _rel(f.parent)


PERSONALITY_FILE = persona_file("personality.toml")
_P_KEYS = ("name", "rules", "style_examples", "hook_ideas", "meet_deflect", "laughs",
           "howru_short", "howru_followup")


def load_personality() -> dict:
    import tomllib
    for f in (PERSONALITY_FILE, HERE / "personality.example.toml"):
        if f.exists():
            with open(f, "rb") as fh:
                data = tomllib.load(fh)
            missing = [k for k in _P_KEYS if not data.get(k)]
            if missing:
                sys.exit(f"{f.name}: не заданы {', '.join(missing)}")
            print(f"[личность] {_rel(f)}: {data['name']}")
            return data
    sys.exit("нет personality.toml / personality.example.toml")


P = load_personality()
if str(P.get("gender", "")).strip():
    CFG["owner_gender"] = "f" if str(P["gender"]).strip().lower() in ("f", "д", "ж", "female") else "m"


PERSONA_FILE = persona_file("persona.md")
print(f"[личность] о себе: {_rel(PERSONA_FILE) if PERSONA_FILE.exists() else 'persona.example.md'}")


# ── медиа: фото, видео, голосовые и кружочки из папки MEDIA_DIR ─────────────
# MEDIA_DIR/photo, video, voice, round — по виду; подпапка later/ внутри — «потянуть время».
# Описания и настройки по файлам — в MEDIA_DIR/media.toml (см. README / media.example.toml).
MEDIA_KINDS = ("photo", "video", "voice", "round")


ANON_NAME = "Собеседник (анонимный чат, незнакомец)"
