"""Набор текста и доставка ответа с учётом undo."""

import asyncio
import random
import re
import time

from . import delivery, monitor
from .config import CFG
from .shared import _reply_group, client, notify, tg
from .store import count_reply, save_state, state


def typing_seconds(part: str) -> float:
    """Сколько живой человек набирал бы это сообщение: длиннее текст — дольше «печатает»."""
    cps = max(0.5, CFG["typing_cps"]) * random.uniform(0.8, 1.25)
    return min(CFG["typing_max"], len(part) / cps)


def typing_delay(part: str, first: bool, fast: bool = False, thought: float = 0.0) -> float:
    """Сколько секунд висит «печатает» перед этим сообщением ответа.
    first — первое сообщение ответа; thought — сколько уже «думали» (модель генерировала, а
    «печатает» висело) — это время засчитывается в набор первого сообщения.
    fast — анонимный чат: набор в ANON_TYPING_SPEED раз быстрее. Фиксированные TYPING_*_SECONDS
    из .env — это твой явный минимум, его fast не трогает."""
    speed = CFG["anon_typing_speed"] if fast else 1.0
    floor = CFG["typing_first"] if first else CFG["typing_next"]
    if floor < 0:  # авто: короткая пауза по длине
        floor = min(1.5, 0.3 + len(part) / random.uniform(40, 60)) / speed
    need = typing_seconds(part) / speed
    if first:
        need -= thought
    return max(floor, need)


async def send_human(chat_id: int, text: str, fast: bool = False, started: float | None = None) -> None:
    """Отправить текст «как человек»: каждое сообщение (абзацы через пустую строку, до 4) — после
    «печатает» по его длине. started — когда начали «думать» над ответом (см. typing_delay).
    fast — анонимный чат: печатает быстрее и меньше пауза между сообщениями."""
    from . import control

    # каждое отдельное сообщение — без точки в конце
    parts = [re.sub(r"\.+$", "", p.strip()) for p in re.split(r"\n\s*\n", text) if p.strip()][:4]
    parts = [p for p in parts if p]
    if not parts:
        raise ValueError("пустой ответ после обработки")
    speed = CFG["anon_typing_speed"] if fast else 1.0
    for i, part in enumerate(parts):
        thought = time.time() - started if i == 0 and started else 0.0
        async with client.action(chat_id, "typing"):
            await asyncio.sleep(typing_delay(part, i == 0, fast, thought))
        delivery.check(chat_id)
        msg = await tg(client.send_message(chat_id, part))
        control.bot_sent(chat_id, msg)
        print(f"[{chat_id}] → {part[:120]}")
        if i < len(parts) - 1:
            await asyncio.sleep(random.uniform(0.3, 1.2) / speed)
    if chat_id not in _reply_group:
        save_state()


def remember_reply(chat_id: int, text: str) -> None:
    """Запомнить отправленный ответ для анти-дубля (recent_replies / recent_parts)."""
    from . import postprocess

    if not text:
        return
    postprocess.recent_replies.setdefault(chat_id, []).append(postprocess.norm_reply(text))
    postprocess.recent_parts.setdefault(chat_id, []).extend(
        postprocess.norm_reply(p) for p in postprocess._PART_SPLIT.split(text) if postprocess.norm_reply(p)
    )
    del postprocess.recent_parts[chat_id][:-20]  # помним ~20 последних кусочков своих реплик
    del postprocess.recent_replies[chat_id][:-6]  # помним последние 6 своих реплик


async def deliver_reply(
    chat_id: int,
    name: str,
    reply: str,
    file_actions: list,
    caption: str | None,
    anon: bool,
    now_media: bool,
    english: bool,
    started: float | None = None,
    raw: bool = False,
    strict: bool = False,
) -> bool:
    """Отправить готовый ответ: текст «как человек» (печатает, опечатки) + файлы/медиа.
    raw — текст написан тобой (edit черновика): без опечаток и без деления на сообщения.
    Возвращает, ушло ли хоть что-то. Все сообщения ответа запоминаются для undo."""
    from . import control, files, postprocess

    delivery.check(chat_id)
    if chat_id in _reply_group:
        raise RuntimeError("в этом чате уже идёт отправка")
    _reply_group[chat_id] = []
    sent = False
    try:
        if reply:
            if raw:
                delivery.check(chat_id)
                msg = await tg(client.send_message(chat_id, reply, parse_mode=None))
                control.bot_sent(chat_id, msg)
                correction = None
            else:
                text, correction = postprocess.add_typo(postprocess.split_messages(reply))
                await send_human(chat_id, text, fast=anon, started=started)
            if correction:
                await asyncio.sleep(random.uniform(0.5, 1.5))
                delivery.check(chat_id)
                msg = await tg(client.send_message(chat_id, correction))
                control.bot_sent(chat_id, msg)
                save_state()  # иначе после перезапуска «*слово» выглядит как написанное тобой вручную
            sent = True
            remember_reply(chat_id, reply)
            await notify(f"🤖 → {name}:\n{reply}")
        if file_actions:
            sent_files = await files.do_file_actions(
                chat_id, file_actions, name, anon, now=now_media, caption=caption
            )
            if strict and sent_files != len(file_actions):
                raise RuntimeError("не все вложения отправлены, проверь чат")
            if sent_files:
                sent = True
                if not reply and caption:
                    remember_reply(chat_id, caption)
            elif not reply:
                # весь ответ был тегом файла, а файл не ушёл — без этого собеседник не получит вообще ничего
                fallback = caption or random.choice(
                    ["блин, щас не получается скинуть, давай позже", "ой, не отправляется что-то, потом скину"]
                    if not english
                    else ["ugh it won't send rn, later", "hm it's not sending, i'll send it later"]
                )
                print(f"[{name}] файл не ушёл, а текста не было — пишу «{fallback}»")
                await send_human(chat_id, fallback, fast=anon)
                remember_reply(chat_id, fallback)
                await notify(f"🤖 → {name}:\n{fallback}")
                sent = True
    finally:
        ids = _reply_group.pop(chat_id, [])
        if ids:
            state["last_reply"][str(chat_id)] = ids
            save_state()
    if sent:
        count_reply(chat_id)
        monitor.event("reply", chat_id)
    return sent
