"""Память о собеседниках: state/contacts/<id>.md, сводки моделью, команда note."""
import asyncio
import os
import re
import sys
import time
from pathlib import Path

from telethon.tl.types import User

from . import commands, llm, mymedia, recognize
from .config import CFG, STATE_DIR, _rel, env_float
from .shared import client, display_name, spawn
from .store import is_bot_msg, state

# ── память о собеседниках ────────────────────────────────────────────────────
# state/contacts/<id>.md: заметка «что я о нём знаю» + полный лог переписки.
# Только личные чаты (анонимка — каждый раз новый человек, там не нужно).
CONTACTS_DIR = STATE_DIR / "contacts"
RETENTION_DAYS = env_float("MEMORY_RETENTION_DAYS", 0)
SUMMARY_EVERY = int(env_float("MEMORY_SUMMARY_EVERY", 10))  # обновлять заметку каждые N новых сообщений
# сколько последних сообщений читать при первом знакомстве с чатом; 0 = всю переписку
BOOTSTRAP_MESSAGES = max(0, int(env_float("MEMORY_BOOTSTRAP_MESSAGES", 400)))
contact_profiles: dict[int, str] = {}   # Telegram ID → заметка (для промпта)
_summary_tasks: dict[int, asyncio.Task] = {}
_META_RE = re.compile(r"<!--\s*last_id=(\d+)\s+summarized_id=(\d+)\s*-->")
_PROFILE_H, _LOG_H = "## Что я о нём знаю", "## Переписка"
_OWNER_H = "## От владельца"            # что владелец сказал сам (команда note) — автосводка это не трогает
contact_owner: dict[int, str] = {}      # Telegram ID → «от владельца» (для промпта)
_memory_locks: dict[int, asyncio.Lock] = {}   # сводка и note не переписывают заметку одновременно


def contact_path(uid: int) -> Path:
    return CONTACTS_DIR / f"{uid}.md"


def load_contact(uid: int) -> dict:
    data = {"last_id": 0, "summarized_id": 0, "profile": "", "owner": "", "log": []}
    try:
        raw = contact_path(uid).read_text(encoding="utf-8")
    except FileNotFoundError:
        return data
    m = _META_RE.search(raw)
    if not m or _LOG_H not in raw:
        raise ValueError(f"повреждён файл контакта {uid}")
    data["last_id"], data["summarized_id"] = int(m.group(1)), int(m.group(2))
    head = raw.split(_LOG_H, 1)[0]
    if _PROFILE_H in head:
        data["profile"] = head.split(_PROFILE_H, 1)[1].split(_OWNER_H, 1)[0].strip()
    if _OWNER_H in head:
        data["owner"] = head.split(_OWNER_H, 1)[1].strip()
    if _LOG_H in raw:
        data["log"] = [x for x in raw.split(_LOG_H, 1)[1].strip().splitlines() if x.strip()]
    return data


# Сколько последних строк переписки держать в contacts/<id>.md; старое уезжает в
# contacts/archive/<id>.md. 0 = не архивировать. Файл читается и переписывается на каждом ответе.
LOG_KEEP = max(0, int(env_float("MEMORY_LOG_LINES", 300)))


def _line_id(line: str) -> int | None:
    m = re.search(r"#(\d+) ", line[:40])
    return int(m.group(1)) if m else None


def archive_old_log(uid: int, data: dict) -> int:
    """Перенести старые строки лога в архив; сколько перенесли. В архив уходит только то, что уже
    учтено в заметке (id <= summarized_id) — несведённые сообщения остаются, чтобы память о
    человеке ничего не потеряла. Режем с запасом, а не по одной строке на каждый ответ."""
    log = data["log"]
    if not LOG_KEEP or len(log) <= LOG_KEEP + max(20, LOG_KEEP // 5):
        return 0
    cut = 0
    for line in log[:len(log) - LOG_KEEP]:
        mid = _line_id(line)
        if mid is not None and mid > data["summarized_id"]:
            break   # дальше — ещё не сведённое в заметку
        cut += 1
    if not cut:
        return 0
    arch = CONTACTS_DIR / "archive" / f"{uid}.md"
    arch.parent.mkdir(parents=True, exist_ok=True)
    # сначала дописываем архив, потом укорачиваем лог: при сбое между ними будет дубль в архиве, а не потеря
    with open(arch, "a", encoding="utf-8") as fh:
        fh.write("\n".join(log[:cut]) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    del log[:cut]
    return cut


def save_contact(user: User, data: dict) -> None:
    CONTACTS_DIR.mkdir(parents=True, exist_ok=True)
    moved = archive_old_log(user.id, data)
    if moved:
        print(f"[memory] {display_name(user)}: {moved} старых сообщений → contacts/archive/{user.id}.md")
    head = display_name(user) + (f" (@{user.username})" if user.username else "") + f", id {user.id}"
    body = (f"# {head}\n<!-- last_id={data['last_id']} summarized_id={data['summarized_id']} -->\n\n"
            f"{_PROFILE_H}\n{data['profile'] or '(пока ничего)'}\n\n"
            + (f"{_OWNER_H}\n{data['owner']}\n\n" if data.get("owner") else "")
            + f"{_LOG_H}\n" + "\n".join(data["log"]) + "\n")
    tmp = contact_path(user.id).with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(contact_path(user.id))
    contact_profiles[user.id] = data["profile"]
    contact_owner[user.id] = data.get("owner", "")


def _log_line(m) -> str | None:
    # своё медиа, отправленное ботом, — с описанием («[ты отправил голосовое: говорю: «…»]»),
    # а не пустым «[голосовое сообщение]»: иначе в памяти о человеке теряется, о чём оно
    body = (m.out and mymedia.media_history_label(m.chat_id, m.id)) or recognize.describe(m)
    if not body:
        return None
    body = recognize.PHOTO_TAG_RE.sub(recognize.media_plain, body).split("\n--- содержимое ---")[0]
    body = " ".join(body.split())
    who = ("Я" if is_bot_msg(m.chat_id, m.id) else "Я (вручную)") if m.out else "Он/она"
    return f"[{m.date.astimezone().strftime('%d.%m.%y %H:%M')}] #{m.id} {who}: {body}"


_sync_locks: dict[int, asyncio.Lock] = {}


async def sync_contact(chat_id: int, user: User, full: bool = False, *, snapshot=None) -> dict:
    async with _sync_locks.setdefault(user.id, asyncio.Lock()):
        return await _sync_contact(chat_id, user, full, snapshot)


async def _sync_contact(chat_id: int, user: User, full: bool, snapshot) -> dict:
    """Дописать в файл собеседника новые сообщения из Telegram. В первый раз — последние
    MEMORY_BOOTSTRAP_MESSAGES (0 = вся переписка). full — перечитать всю переписку заново:
    лог и заметка строятся с нуля (то, что сказал о человеке ты сам, остаётся)."""
    data = load_contact(user.id)
    try:
        floor = state.get("memory_floor", {}).get(str(user.id), 0)
        first = full or not data["last_id"]
        cursor = floor if first else max(floor, data["last_id"])
        # Только первая загрузка ограничена последними N. Дальше идём от старых к новым.
        recent = first and not full and BOOTSTRAP_MESSAGES > 0
        limit = BOOTSTRAP_MESSAGES if recent else None
        lines = []
        cutoff = time.time() - RETENTION_DAYS * 86400 if RETENTION_DAYS > 0 else None

        def append(msg):
            expired = cutoff is not None and msg.date.timestamp() < cutoff
            lines.append((msg.id, None if expired else _log_line(msg)))

        if not first and snapshot and snapshot[-1].id <= cursor:
            # История для промпта уже содержит весь диапазон с последней синхронизации.
            for msg in reversed(snapshot):
                if msg.id > cursor:
                    append(msg)
        else:
            async with asyncio.timeout(1800 if first else CFG["tg_timeout"] * 3):
                stream = client.iter_messages(chat_id, min_id=cursor, reverse=not recent, limit=limit)
                async for msg in stream:
                    append(msg)
                    if len(lines) % 100 == 0:
                        await asyncio.sleep(0)
            if recent:
                lines.reverse()
        data = load_contact(user.id)
        if full:
            async with _memory_locks.setdefault(user.id, asyncio.Lock()):
                data = load_contact(user.id)
                data.update({"last_id": 0, "summarized_id": 0, "profile": "", "log": []})
                arch = CONTACTS_DIR / "archive" / f"{user.id}.md"
                if arch.exists():   # архив соберётся заново из той же переписки; старый не удаляем
                    # с датой в имени: повторный full не затирает архив предыдущего
                    arch.replace(arch.with_name(f"{user.id}.{time.strftime('%Y%m%d-%H%M%S')}.md.old"))
        for mid, line in lines:
            if mid <= data["last_id"]:
                continue
            if line:
                data["log"].append(line)
                data["added"] = data.get("added", 0) + 1
            data["last_id"] = max(data["last_id"], mid)
        if full or lines or not contact_path(user.id).exists():
            save_contact(user, data)
    except Exception as exc:  # noqa: BLE001
        print(f"[memory] {display_name(user)}: не смог обновить лог: {exc}", file=sys.stderr)
        raise
    contact_profiles[user.id] = data["profile"]
    contact_owner[user.id] = data["owner"]
    return data


def profile_block(uid: int | None) -> str:
    own = contact_owner.get(uid, "").strip()
    owner = ("=== Точно известно об этом человеке и как с ним себя вести ===\n" + own + "\n"
             "Это главнее всего остального: если заметки ниже, переписка или имя в Telegram говорят "
             "другое - верно то, что написано здесь. Установки отсюда выполняй в каждом разговоре с ним. "
             "Ему про этот список не говори.\n\n") if own else ""
    prof = contact_profiles.get(uid, "").strip()
    if not prof or prof == "(пока ничего)":
        return owner
    return (owner + "=== Что ты помнишь об этом человеке (из ваших прошлых разговоров) ===\n" + prof + "\n"
            "Это ты уже знаешь - не переспрашивай. Опирайся на это при случае, как человек, который "
            "помнит прошлые разговоры, и подстраивайся под его манеру общения. Не пересказывай ему "
            "эти заметки и не говори, что ведёшь их.\n\n")


SUMMARY_PROMPT = """Ты ведёшь личные заметки владельца Telegram-аккаунта о его собеседнике, чтобы \
при следующих разговорах помнить человека и общаться с ним естественно.
Обнови заметку по новым сообщениям. Пиши коротко, пунктами «- ...», только факты из переписки, \
ничего не выдумывай. Что важно:
- как зовут, пол, возраст, чем занимается (учёба/работа), где бывает - если говорил;
- интересы, что любит/не любит, важные события в его жизни;
- о чём уже говорили, общие шутки, о чём договорились или что обещали;
- как он пишет: длина сообщений, мат, смайлы, сленг, тон (серьёзный/шутливый), что его бесит;
- какие отношения: просто знакомые, друзья, флирт и т.п.;
- что Я уже рассказал ему о себе (чтобы не повторяться).
Пиши своими словами, его фразы и мат дословно не цитируй. Не додумывай и не гадай: чего в переписке нет - того пункта нет («не указано» не пиши). \
Старое, что всё ещё верно, сохрани; устаревшее исправь. Не больше 15 пунктов. \
В заметке «Я» = владелец, «Он/она» = собеседник (строки «Я (вручную)» - тоже владелец, он писал сам). Выведи только пункты, без вступлений."""


async def _memory_llm(msgs: list[dict], max_tokens: int = 700) -> str:
    if CFG["engine"] in ("openai", "llamacpp"):
        raw = await llm.llm_thread(llm._openai_call, msgs, max_tokens)
    else:
        raw = await llm.llm_thread(llm._ollama_call, msgs)
    return llm.THINK_RE.sub("", raw).strip()


def _note_lines(text: str) -> str:
    text = "\n".join(x.rstrip() for x in text.strip().splitlines() if x.strip())
    return "" if re.fullmatch(r"\(?(?:пусто|пока ничего|нет)\)?\.?", text, re.I) else text


NOTE_PROMPT = """Ты редактируешь память владельца Telegram-аккаунта о его собеседнике. В памяти две части:
ЗАМЕТКА - факты о человеке, собранные из переписки (пункты «- ...»; «Я» = владелец, «Он/она» = собеседник);
ОТ ВЛАДЕЛЬЦА - то, что владелец сказал сам: точные факты о человеке и постоянные установки, как с ним себя вести.
Владелец дал команду. Примени её и выведи обе части целиком в новом виде.
- Исправление факта («она не Аня, а Андрей»): в ЗАМЕТКЕ исправь или убери всё, что этому противоречит (имя, пол и род слов «он/она» тоже), а верный факт запиши пунктом в ОТ ВЛАДЕЛЬЦА.
- Новый факт о человеке: добавь пунктом в ОТ ВЛАДЕЛЬЦА.
- «Забудь ...», «удали ...», «убери ...»: убери это из обеих частей и ничего про это не добавляй.
- Установка на поведение («настойчивее пытайся узнать его фамилию»): добавь пунктом в ОТ ВЛАДЕЛЬЦА; если владелец отменяет прежнюю установку - убери её.
Всё, чего команда не касается, оставь дословно как было. Ничего не выдумывай и не добавляй от себя. Пункты пиши коротко, утверждениями («- Его зовут Андрей, это парень»), а не пересказом команды.
Формат ответа строго такой, без вступлений и пояснений:
=== ЗАМЕТКА ===
- ...
=== ОТ ВЛАДЕЛЬЦА ===
- ...
Если часть пустая - напиши под её заголовком «(пусто)»."""
_NOTE_OUT_RE = re.compile(r"=+\s*ЗАМЕТКА\s*=+(.*?)=+\s*ОТ ВЛАДЕЛЬЦА\s*=+(.*)", re.S | re.I)


def memory_view(user: User, data: dict) -> str:
    prof = data["profile"] if data["profile"] and data["profile"] != "(пока ничего)" else "(пусто)"
    return (f"── память: {commands.who_name(user)} ──\nот тебя:\n{data['owner'] or '(пусто)'}\n\n"
            f"из переписки:\n{prof}")


def contact_info(uid: int) -> str:
    """Команда info: шапка state/contacts/<id>.md — кто это, что о нём известно, сколько переписки."""
    path = contact_path(uid)
    try:
        title = path.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip()
    except OSError:
        return ""
    data = load_contact(uid)
    prof = data["profile"] if data["profile"] and data["profile"] != "(пока ничего)" else "(пусто)"
    log = data["log"]
    span = (f"{len(log)} сообщ., {log[0][1:15]} — {log[-1][1:15]}" if log and log[0].startswith("[")
            else f"{len(log)} сообщ.")
    try:
        with open(CONTACTS_DIR / "archive" / path.name, encoding="utf-8") as fh:
            span += f" (+ {sum(1 for x in fh if x.strip())} в архиве: {_rel(CONTACTS_DIR / 'archive' / path.name)})"
    except OSError:
        pass
    return (f"── {title} ──\nфайл: {_rel(path)}\nпереписка: {span}\n\n"
            f"от тебя:\n{data['owner'] or '(пусто)'}\n\nчто бот о нём знает:\n{prof}")


def contacts_overview() -> str:
    """info без аргументов и без открытого чата: все, о ком есть память."""
    rows = []
    for f in sorted(CONTACTS_DIR.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True):
        try:
            title = f.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip()
        except OSError:
            continue
        d = load_contact(int(f.stem)) if f.stem.lstrip("-").isdigit() else {"profile": "", "owner": "", "log": []}
        facts = len([x for x in d["profile"].splitlines() if x.strip().startswith("-")])
        rows.append(f"  {title} — фактов: {facts}{', от тебя: есть' if d['owner'] else ''}, "
                    f"сообщений: {len(d['log'])}")
    return ("память о собеседниках (info <кто> — подробно):\n" + "\n".join(rows)) if rows else \
        "памяти пока нет (state/contacts пуст)"


async def edit_contact_note(user: User, text: str) -> str:
    """Команда note: владелец правит память о человеке своими словами. Собеседнику ничего не уходит."""
    await sync_contact(user.id, user)
    async with _memory_locks.setdefault(user.id, asyncio.Lock()):
        data = load_contact(user.id)
        old = data["profile"] if data["profile"] != "(пока ничего)" else ""
        msgs = [{"role": "system", "content": NOTE_PROMPT},
                {"role": "user", "content": f"=== ЗАМЕТКА ===\n{old or '(пусто)'}\n=== ОТ ВЛАДЕЛЬЦА ===\n"
                                            f"{data['owner'] or '(пусто)'}\n\nКоманда владельца: {text}"}]
        warn = ""
        try:
            m = _NOTE_OUT_RE.search(await _memory_llm(msgs, 1200))
            if not m:
                raise ValueError("модель ответила не по формату")
            prof, owner = _note_lines(m.group(1)), _note_lines(m.group(2))
        except Exception as exc:  # noqa: BLE001
            # модель не справилась — хотя бы сохраним сказанное как есть, оно всё равно главнее заметки
            prof, owner = old, (data["owner"] + "\n" if data["owner"] else "") + f"- {text}"
            warn = f"\n⚠️ заметку из переписки не тронул ({exc}) — записал твой текст как есть"
        data = load_contact(user.id)  # пока думали, лог мог пополниться
        data["profile"], data["owner"] = prof, owner
        save_contact(user, data)
    print(f"[memory] {display_name(user)}: память поправлена владельцем: «{text}»")
    return f"🧠 память обновлена, ему ничего не пишу{warn}\n{memory_view(user, data)}"


async def summarize_contact(chat_id: int, user: User) -> None:
    async with _memory_locks.setdefault(user.id, asyncio.Lock()):
        await _summarize_contact(chat_id, user)


SUMMARY_CHUNK = 200   # сколько сообщений модель сводит в заметку за один заход


async def _summarize_contact(chat_id: int, user: User) -> None:
    """Свести в заметку всё несведённое — по порядку, пачками по SUMMARY_CHUNK. После каждой пачки
    заметка сохраняется, а пройденное может уйти в архив (см. archive_old_log): так длинная
    переписка прочитывается целиком, а в файле остаются последние MEMORY_LOG_LINES строк."""
    llm.background.set(True)
    llm.current_uid.set(user.id)
    total = 0
    for _ in range(500):   # предохранитель от вечного цикла; 500 пачек = 100 тыс. сообщений
        data = load_contact(user.id)
        new = [x for x in data["log"] if (mid := _line_id(x)) is not None and mid > data["summarized_id"]]
        if not new:
            break
        part = new[:SUMMARY_CHUNK]   # самые старые из несведённых
        old = data["profile"] if data["profile"] != "(пока ничего)" else ""
        msgs = [{"role": "system", "content": SUMMARY_PROMPT},
                {"role": "user", "content": f"Текущая заметка:\n{old or '(пусто)'}\n\n"
                                            + (f"Владелец сам сказал об этом человеке (это точно верно - не пиши "
                                               f"в заметку ничего, что этому противоречит, и сами эти пункты в неё "
                                               f"не переноси):\n{data['owner']}\n\n" if data["owner"] else "")
                                            + "Новые сообщения:\n"
                                            + "\n".join(re.sub(r" #\d+ ", " ", x) for x in part)}]
        try:
            raw = await _memory_llm(msgs, 700)
        except Exception as exc:  # noqa: BLE001
            print(f"[memory] {display_name(user)}: заметка не обновилась: {exc}", file=sys.stderr)
            break
        prof = "\n".join(x.rstrip() for x in raw.splitlines() if x.strip())
        if not prof:
            break
        data = load_contact(user.id)  # пока думали, лог мог пополниться
        data["profile"] = prof
        data["summarized_id"] = max(data["summarized_id"], max(_line_id(x) for x in part))
        save_contact(user, data)
        total += len(part)
        if len(new) > len(part):
            print(f"[memory] {display_name(user)}: свёл {total} сообщений, осталось {len(new) - len(part)}")
    if total:
        print(f"[memory] {display_name(user)}: заметка обновлена ({total} новых сообщений)")


def schedule_summary(chat_id: int, user: User) -> None:
    data = load_contact(user.id)
    pending = sum(1 for x in data["log"] if (mm := re.search(r"#(\d+) ", x)) and int(mm.group(1)) > data["summarized_id"])
    first_time = not data["profile"] or data["profile"] == "(пока ничего)"
    if pending >= SUMMARY_EVERY or (first_time and pending >= 4):
        t = _summary_tasks.get(chat_id)
        if not t or t.done():
            _summary_tasks[chat_id] = spawn(summarize_contact(chat_id, user))


def _fresh(line, cutoff):
    try:
        return time.mktime(time.strptime(line[:16], "[%d.%m.%y %H:%M]")) >= cutoff
    except ValueError:
        return True


async def expire_logs(now):
    """Срок хранения строк переписки. Оставляем заметки и курсор синхронизации."""
    days = env_float("MEMORY_RETENTION_DAYS", 0)
    if days <= 0:
        return
    from .store import atomic_write
    for folder in (CONTACTS_DIR, CONTACTS_DIR / "archive"):
        for path in folder.glob("*.md*"):
            name = path.name.split(".")[0]
            if not name.isdigit() or not path.is_file():
                continue
            uid = int(name)
            async with _sync_locks.setdefault(uid, asyncio.Lock()), _memory_locks.setdefault(uid, asyncio.Lock()):
                def trim():
                    raw = path.read_text(encoding="utf-8")
                    if folder == CONTACTS_DIR:
                        head, sep, body = raw.partition(_LOG_H)
                        if not sep:
                            return
                    else:
                        head, sep, body = "", "", raw
                    kept = "".join(line for line in body.splitlines(True) if _fresh(line, now - days * 86400))
                    if body != kept:
                        atomic_write(path, (head + sep + kept).encode())
                await asyncio.to_thread(trim)
