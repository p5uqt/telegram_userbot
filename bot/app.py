"""Запуск: вход в Telegram, догоняние непрочитанного, фоновые задачи, main()."""
import asyncio
import fcntl
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from telethon import TelegramClient, events
from telethon.tl.types import User

from . import (
    anon,
    commands,
    control,
    handlers,
    llm,
    mymedia,
    prompt,
    recognize,
    responder,
    talk,
)
from .config import ACCOUNT, CFG, STATE_DIR
from .shared import (
    anon_touch,
    client,
    display_name,
    last_incoming,
    notify,
    rt,
    spawn,
    tg,
    tg_iter,
    workers,
)
from .store import SLEEP, allowed, save_state, sleep_until, state


async def catch_up() -> None:
    """Ответить на непрочитанные личные чаты, пришедшие, пока бот был выключен (или на паузе).
    CATCH_UP_HOURS — не старше стольких часов; 0 — любой давности (модель извинится за задержку,
    см. stale_note)."""
    if CFG["anon_bot"]:
        # restore whether a stranger is connected right now
        state["anon_active"] = False
        state["anon_gender"] = None
        for m in await tg_iter(client.iter_messages(CFG["anon_bot"], limit=40)):
            if m.out or not talk.is_anon_system(m):
                continue
            if talk.ANON_FOUND_RE.search(m.raw_text or ""):
                state["anon_partner"], state["anon_active"] = m.id, True
                anon_touch("found")  # после рестарта даём собеседнику полный срок заново
            break
        save_state()
        print(f"[anon] режим анонимного чата @{CFG['anon_bot']}, диалог {'идёт' if state['anon_active'] else 'не идёт'}")
        if not state["anon_active"] and CFG["auto_next"] and not state["paused"]:
            spawn(anon.auto_search(rt.anon_chat_id))
    if state["paused"]:
        return
    hours = CFG["catch_up_hours"]
    cutoff = time.time() - hours * 3600 if hours > 0 else 0.0
    for d in await tg_iter(client.iter_dialogs(limit=100), CFG["tg_timeout"] * 3):
        if not d.is_user or d.unread_count == 0 or not d.message or d.message.out:
            continue
        if d.message.date.timestamp() < cutoff or not allowed(d.entity):
            continue
        if d.id in workers:
            continue  # уже отвечаем
        if any(x["chat_id"] == d.id for x in state["drafts"]):
            continue  # ответ уже ждёт твоего подтверждения (непрочитано — потому что черновик)
        print(f"[userbot] непрочитанное от {display_name(d.entity)} — отвечу")
        last_incoming[d.id] = time.time()
        workers[d.id] = spawn(responder.worker(d.id, d.entity))


async def resume_catch_up() -> None:
    try:
        await catch_up()
    except Exception as exc:  # noqa: BLE001
        print(f"[userbot] после resume не смог поднять непрочитанное: {exc}", file=sys.stderr)
        await notify(f"⚠️ после resume не смог поднять непрочитанное: {exc}", important=True)


async def sleep_watch() -> None:
    """Анонимный чат: ночью новых собеседников не ищем, утром — сами жмём /search."""
    was = bool(sleep_until())
    while True:
        await asyncio.sleep(60)
        now_asleep = bool(sleep_until())
        if was and not now_asleep:
            print("[сон] утро — снова отвечаю")
            if CFG["anon_bot"] and rt.anon_chat_id and CFG["auto_next"] and not state["paused"] \
                    and not state.get("anon_active"):
                spawn(anon.auto_search(rt.anon_chat_id))
        elif now_asleep and not was:
            print(f"[сон] часы сна ({commands.sleep_text()}) — отвечу на накопившееся утром")
        was = now_asleep


LOG_FILE = STATE_DIR / "userbot.log"


async def log_rotate_watch() -> None:
    """state/userbot.log (его ведёт run.sh) больше LOG_MAX_MB — копия в userbot.log.1, а сам лог
    обнуляется. Без этого он рос всё время работы: run.sh начинает новый лог только при своём запуске.
    run.sh пишет в лог в режиме дозаписи, поэтому после обнуления новые строки идут с начала файла."""
    limit = CFG["log_max_mb"] * 1024 * 1024
    if limit <= 0:
        return
    try:
        st_out, st_log = os.fstat(sys.__stdout__.fileno()), LOG_FILE.stat()
    except (OSError, ValueError, AttributeError):
        return
    if (st_out.st_dev, st_out.st_ino) != (st_log.st_dev, st_log.st_ino):
        return   # лог не в этот файл (systemd/journal, терминал) — не наше дело
    while True:
        await asyncio.sleep(300)
        try:
            if LOG_FILE.stat().st_size > limit:
                shutil.copyfile(LOG_FILE, LOG_FILE.with_name("userbot.log.1"))
                os.truncate(LOG_FILE, 0)
                print(f"[userbot] лог больше {CFG['log_max_mb']:g} МБ — прежний в userbot.log.1")
        except OSError as exc:
            print(f"[userbot] не смог обрезать лог: {exc}", file=sys.stderr)


_LOCK_FH = None


def acquire_instance_lock() -> None:
    """Refuse to start a second copy: two clients would fight over the session DB
    and answer the same messages twice."""
    global _LOCK_FH
    path = STATE_DIR / "userbot.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    _LOCK_FH = open(path, "w")
    try:
        fcntl.flock(_LOCK_FH, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(f"userbot аккаунта {ACCOUNT} уже запущен ({path}) — второй экземпляр не нужен")
    _LOCK_FH.write(str(os.getpid()))
    _LOCK_FH.flush()


def recover_session(session: Path) -> bool:
    """Roll back a hot SQLite journal left by a hard kill and swap in a clean session.

    In place the DB stays "locked" forever; on a fresh copy SQLite can roll the
    journal back, and then the file is replaced (new inode).
    """
    journal = Path(str(session) + "-journal")
    if not session.exists() or not journal.exists():
        return False
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "recovered.session"
            shutil.copy2(session, tmp)
            shutil.copy2(journal, Path(str(tmp) + "-journal"))
            con = sqlite3.connect(tmp, timeout=5)
            con.execute("delete from sessions where 0")
            con.commit()
            con.close()
            shutil.copy2(tmp, Path(str(session) + ".recovered"))
        journal.unlink(missing_ok=True)
        os.replace(str(session) + ".recovered", session)
        print("[userbot] сессия восстановлена после жёсткого завершения")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[userbot] не удалось восстановить сессию: {exc}")
        try:
            Path(str(session) + ".recovered").unlink(missing_ok=True)
        except OSError:
            pass
        return False


async def main() -> None:
    if CFG["engine"] not in llm.ENGINES:
        sys.exit(f"ENGINE={CFG['engine']!r} не поддерживается: {' | '.join(llm.ENGINES)}"
                 + (". DeepSeek Harness (dsh) больше не поддерживается — DeepSeek подключается напрямую: "
                    "ENGINE=openai, LLM_URL=https://api.deepseek.com/v1, LLM_MODEL=deepseek-chat, LLM_API_KEY=…"
                    if CFG["engine"] == "dsh" else ""))
    if "--test-model" in sys.argv or "--test-harness" in sys.argv:   # --test-harness — старое имя
        hist = ["[01.01 12:00] Тест: привет, как дела?"]
        print(await llm.run_model(prompt.build_messages("Тест", hist)))
        return
    if not CFG["api_id"] or not CFG["api_hash"]:
        sys.exit("Заполни TG_API_ID и TG_API_HASH в .env (https://my.telegram.org → API development tools)")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    acquire_instance_lock()
    from . import maintenance, monitor
    os.umask(0o077)
    STATE_DIR.chmod(0o700)
    monitor.enabled = True
    spawn(maintenance.run())
    session_path = STATE_DIR / "account"
    session = str(session_path)
    for attempt in range(6):
        client.bind(TelegramClient(session, CFG["api_id"], CFG["api_hash"]))
        try:
            await client.start()
            break
        except sqlite3.OperationalError as exc:
            # the previous process may not have released its session lock yet,
            # or it died mid-write and left a hot journal
            if "locked" not in str(exc).lower():
                raise
            print(f"[userbot] сессия занята ({exc}), жду и пробую снова")
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            if attempt == 2:
                recover_session(session_path)
            if attempt == 5:
                raise
            await asyncio.sleep(3)
    client.add_event_handler(handlers.on_incoming, events.NewMessage(incoming=True, func=lambda e: e.is_private))
    client.add_event_handler(handlers.on_outgoing, events.NewMessage(outgoing=True, func=lambda e: e.is_private))
    client.add_event_handler(handlers.on_typing, events.UserUpdate())
    from telethon.tl.types import UpdatePhoneCall  # noqa: PLC0415
    client.add_event_handler(handlers.on_call, events.Raw(UpdatePhoneCall))
    rt.me = await tg(client.get_me(), 60)
    try:   # кто владелец аккаунта — бот управления по умолчанию слушается владельцев всех аккаунтов
        (STATE_DIR / "me.json").write_text(json.dumps({"id": rt.me.id, "username": rt.me.username}), encoding="utf-8")
    except OSError as exc:
        print(f"[userbot] me.json не записал: {exc}", file=sys.stderr)
    if CFG["anon_bot"]:
        rt.anon_chat_id = (await tg(client.get_entity(CFG["anon_bot"]), 60)).id
    print(f"[userbot:{ACCOUNT}] вошёл как {display_name(rt.me)} (@{rt.me.username}); "
          f"белый список={sorted(CFG['allow']) or '—'}, не-контакты={CFG['allow_non_contacts']}, "
          f"анонимный чат=@{CFG['anon_bot'] or '—'}")
    if CFG["anon_bot"]:
        print(f"[userbot] режим «только анонимный чат»: отвечаю лишь в @{CFG['anon_bot']}")
    elif not CFG["allow"] and not CFG["allow_non_contacts"]:
        print("[userbot] внимание: белый список пуст — отвечать некому")
    if CFG["notify_chat"] and CFG["notify_chat"].lower() not in ("me", "self"):
        ref = CFG["notify_chat"]
        try:
            rt.notify_target = await tg(client.get_entity(int(ref) if ref.lstrip("-").isdigit() else ref), 30)
            if isinstance(rt.notify_target, User) and rt.notify_target.bot:
                # твои сообщения боту управления — это команды: уведомления туда стали бы командами
                print(f"[userbot] NOTIFY_CHAT={ref} — это бот; уведомления в «Избранное». "
                      "Уведомления в бота управления — CONTROL_BOT_NOTIFY", file=sys.stderr)
                rt.notify_target = "me"
            else:
                print(f"[userbot] уведомления ({CFG['notify']}) → {ref}")
        except Exception as exc:  # noqa: BLE001
            print(f"[userbot] NOTIFY_CHAT={ref}: не нашёл ({exc}) — уведомления в «Избранное»", file=sys.stderr)
    if SLEEP:
        print(f"[сон] часы сна: {commands.sleep_text()}")
    spawn(recognize.preload_whisper())
    spawn(handlers.watchdog())
    spawn(handlers.loop_heartbeat())
    handlers.start_loop_watchdog()
    spawn(log_rotate_watch())
    if CFG["anon_bot"]:
        spawn(anon.anon_idle_watch())
    if SLEEP:
        spawn(sleep_watch())
    if not (STATE_DIR / "state.json.bak").exists():
        save_state()
    await catch_up()
    if state["media_queue"]:
        await mymedia.restore_media_queue()
    if state["drafts"]:
        print(f"[approve] ждут подтверждения черновики: {', '.join('#' + str(d['no']) for d in state['drafts'])}")
    if CFG["sync_all"]:
        spawn(handlers.sync_all_contacts())
    else:
        print("[memory] SYNC_ALL_CONTACTS=0 — все переписки после запуска не сканирую"
              + (f", только SYNC_CONTACTS ({len(CFG['sync_list'])})" if CFG["sync_list"] else ""))
    if CFG["sync_list"]:
        spawn(handlers.sync_listed_contacts())
    await control.start_control_server()
    if CFG["control_bot_token"]:
        import control_bot  # noqa: PLC0415 — только если включён
        spawn(control_bot.ControlBot(CFG["control_bot_token"], CFG["api_id"], CFG["api_hash"],
                                     CFG["control_bot_admins"], CFG["control_bot_notify"], ACCOUNT, notify,
                                     CFG["control_bot_lang"]).run())
    await client.run_until_disconnected()
    if commands.RESTART["exit"]:
        sys.exit(commands.RESTART_CODE)
