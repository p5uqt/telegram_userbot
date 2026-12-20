"""Анонимный чат (ANON_BOT): /next, /search, молчащий собеседник."""
import asyncio
import random
import sys
import time

from . import control, delivery, responder
from .config import CFG
from .shared import anon_ts, client, rt, tg, workers
from .store import save_state, sleep_until, state

_searching = False


async def anon_idle_watch() -> None:
    """Собеседник в анонимке подозрительно долго молчит — скипаем (/next).

    Работает ТОЛЬКО для чата ANON_BOT: обычные личные чаты сюда не попадают никогда.
    Не скипаем, если собеседник написал последним (ответ за нами), пока бот пишет ответ,
    на паузе, или если ты сам недавно писал в анонимку.
    """
    while True:
        await asyncio.sleep(30)
        idle = CFG["anon_idle_min"] * 60
        chat_id = rt.anon_chat_id
        if idle <= 0 or chat_id is None or not CFG["anon_bot"]:
            continue
        if delivery.blocked(chat_id) or not state.get("anon_active") or chat_id in workers or sleep_until():
            continue
        now = time.time()
        if now - anon_ts["manual"] < max(idle, CFG["anon_takeover_min"] * 60):
            continue  # ты сам ведёшь диалог — не мешаем
        since = max(anon_ts["found"], anon_ts["out"])
        if not since or anon_ts["in"] > since:
            continue  # собеседник написал последним — ответ за нами, а не он молчит
        if now - since < idle:
            continue
        try:
            await anon_next(chat_id, f"молчит {int((now - since) // 60)} мин")
        except Exception as exc:  # noqa: BLE001
            print(f"[anon] idle skip error: {exc}", file=sys.stderr)


async def anon_next(chat_id: int, reason: str, farewell: str | None = None) -> None:
    """Skip the current stranger: /next ends the dialog and searches for a new one."""
    if delivery.blocked(chat_id) or not state.get("anon_active"):
        return
    expected = state.get("anon_partner")
    delivery.cancel(chat_id)
    if farewell:
        try:
            await responder.send_human(chat_id, farewell, fast=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[anon] farewell error: {exc}", file=sys.stderr)
    if expected != state.get("anon_partner") or not state.get("anon_active"):
        return
    state["anon_active"] = False
    state["anon_gender"] = None
    await asyncio.sleep(random.uniform(0.8, 2))
    if delivery.blocked(chat_id) or state.get("anon_active"):
        return
    msg = await tg(client.send_message(chat_id, "/next"))
    control.bot_sent(chat_id, msg)
    save_state()
    print(f"[anon] скип ({reason}) → /next")


async def auto_search(chat_id: int) -> None:
    """After a conversation ends, look for the next stranger like a person would."""
    global _searching
    if _searching:
        return
    _searching = True
    try:
        await asyncio.sleep(random.uniform(3, 8))
        if delivery.blocked(chat_id) or state.get("anon_active"):
            return
        if sleep_until():
            print("[anon] сейчас часы сна — следующего собеседника поищу утром")
            return
        msg = await tg(client.send_message(chat_id, "/search"))
        control.bot_sent(chat_id, msg)
        save_state()
        print("[anon] ищу следующего (/search)")
    except Exception as exc:  # noqa: BLE001
        print(f"[anon] auto search error: {exc}", file=sys.stderr)
    finally:
        _searching = False
