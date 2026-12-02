"""Сокет управления (ub, бот управления): подключения, показ сообщений открытого чата."""
import asyncio
import json
import os
import sys

from telethon import events
from telethon.tl.types import User

import accounts

from .config import ACCOUNT
from .shared import CONTROL_CONNS, _conn_send, client, display_name, is_anon_bot, rt
from .store import is_bot_msg, remember_bot_msg
from . import commands, talk


def bot_sent(chat_id: int, msg) -> None:
    """Пометить сообщение как отправленное ботом и показать его в ub, где этот чат открыт.
    Telegram не присылает событий о сообщениях, которые отправил сам этот клиент, поэтому
    on_watch их не видит — шлём в ub отсюда."""
    remember_bot_msg(chat_id, msg.id)
    try:
        watch_push(chat_id, msg)
    except Exception as exc:  # noqa: BLE001 — показ в ub не должен ломать отправку
        print(f"[ub] не показал сообщение бота: {exc}", file=sys.stderr)


# ── управление из отдельной программы: ./ub (в другом терминале) ───────────
# Бот слушает локальный сокет state/control.sock (только для твоего пользователя).
# Протокол — JSON-строки: ub шлёт {"line": "команда"}, бот отвечает {"type": "result", ...};
# сообщения открытого чата и лог бота приходят сами: {"type": "msg" | "log", ...}.
CONTROL_SOCK = accounts.control_sock(ACCOUNT)


def chat_label(user: User | None) -> str | None:
    return commands.who_name(user) if user else None


def watch_push(chat_id: int, message) -> None:
    """Сообщение — во все ub, где открыт этот чат."""
    for conn in [c for c in CONTROL_CONNS if c["chat"] and c["chat"].id == chat_id]:
        u = conn["chat"]
        if is_anon_bot(u) and not message.out and talk.is_anon_system(message):
            _conn_send(conn, {"type": "msg", "kind": "sys",
                              "text": f"[анонимный чат] {(message.raw_text or '').strip()[:200]}"})
            continue
        line = commands.format_msg(message, display_name(u) if not is_anon_bot(u) else "он")
        kind = "me" if "✎ ты" in line else "bot" if "→ бот" in line else "in"
        _conn_send(conn, {"type": "msg", "kind": kind, "text": line})


async def on_watch(event):
    """Новые сообщения чатов, открытых в ub (open), — туда вживую.
    Сообщения самого бота сюда обычно не приходят — их показывает bot_sent."""
    if not any(c["chat"] and c["chat"].id == event.chat_id for c in CONTROL_CONNS):
        return
    if event.out:
        await asyncio.sleep(1.5)  # чтобы bot_sent успел пометить сообщение бота
        if is_bot_msg(event.chat_id, event.id):
            return  # уже показано из bot_sent — не дублировать
    watch_push(event.chat_id, event.message)


async def control_exec(conn: dict, line: str) -> str:
    parts = line.split()
    cmd = parts[0].lower() if parts else ""
    if cmd in ("cd..", "cd/", "cd~") or cmd == "cd" and (len(parts) < 2 or parts[1] in ("..", "/", "~", "-")):
        cmd = "close"  # cd / cd .. — назад в ub>, как в терминале
    if cmd == "close":
        conn["chat"] = None
        return "чат закрыт"
    if cmd in ("open", "cd"):
        if len(parts) < 2:
            return "кого открыть? open @username / имя или ник из ls / номер из ls / id / anon"
        user, err = await commands.resolve_chat_ex(line.split(None, 1)[1])
        if not user:
            return err
        conn["chat"] = user
        return (await commands.run_command("history 20", user, console=True)
                + "\n(новые сообщения будут появляться здесь; tell/write/send/note — без @; close — закрыть)")
    return await commands.run_command(line, conn["chat"], console=True)


async def control_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    conn = {"writer": writer, "chat": None}
    CONTROL_CONNS.append(conn)
    _conn_send(conn, {"type": "hello", "me": commands.who_name(rt.me) if rt.me else "",
                      "commands": [c[0] for c in commands.COMMANDS] + ["cd", "ls"]})
    try:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            try:
                obj = json.loads(raw)
                if "subscribe" in obj:   # {"subscribe": ["notify"]} — без ответа, как служебная строка
                    conn["notify"] = "notify" in (obj.get("subscribe") or [])
                    continue
                line = str(obj.get("line", "")).strip()
                text = await control_exec(conn, line)
            except Exception as exc:  # noqa: BLE001
                text = f"⚠️ ошибка: {exc}"
            _conn_send(conn, {"type": "result", "text": text, "chat": chat_label(conn["chat"]),
                              "chat_id": conn["chat"].id if conn["chat"] else None})
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        CONTROL_CONNS.remove(conn)
        writer.close()


async def start_control_server() -> None:
    CONTROL_SOCK.unlink(missing_ok=True)  # второй копии бота быть не может (userbot.lock)
    old = os.umask(0o177)  # сокет — только для твоего пользователя
    try:
        rt.control_server = await asyncio.start_unix_server(control_client, path=str(CONTROL_SOCK))
    finally:
        os.umask(old)
    client.add_event_handler(on_watch, events.NewMessage(func=lambda e: e.is_private))
    print(f"[userbot] управление: ub ({CONTROL_SOCK.name})")
