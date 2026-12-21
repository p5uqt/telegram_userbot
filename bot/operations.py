"""Команды диагностики и управления заданиями."""

import asyncio
import sqlite3
import time
from collections import deque

from . import delivery, monitor, shared
from .store import save_state, state

COMMANDS = [
    ("health", "", "соединение, модель и фоновые задачи", False),
    ("stats", "", "статистика за 24 часа", False),
    ("audit", "", "последние 30 событий без переписки", False),
    ("queue", "", "активные ответы и отложенные медиа", False),
    ("cancel", "[кто] | media N", "отменить задачи чата или одно медиа", False),
    ("panic", "", "пауза и отмена автоматических отправок", False),
    ("simulate", "[on|off]", "генерация без отправки, результаты в queue", False),
    ("purge", "<кто> yes", "удалить локальную память контакта и архив", False),
]
NAMES = {row[0] for row in COMMANDS}
previews = deque(maxlen=15)


def preview(uid, text, actions):
    previews.append((uid, (text or "")[:500], [a[1] for a in actions]))
    monitor.event("simulation", uid)


def queue():
    from . import responder

    rows = [f"ответ → {uid}" for uid in shared.workers]
    rows += [f"проверка → {uid}" for uid in responder._recheck]
    rows += [f"задачи → {uid} ({len(tasks)})" for uid, tasks in delivery.pending.items()]
    rows += [f"#{d['no']} → {d['chat_id']} {d.get('status', 'pending')}" for d in state["drafts"]]
    rows += [
        f"media {e['id']} → {e['chat_id']} {e['name']} через {max(0, int(e['due'] - time.time()))} с"
        for e in state["media_queue"]
    ]
    rows += [f"симуляция → {uid} {text} {' '.join(media)}" for uid, text, media in reversed(previews)]
    return "\n".join(rows)[:3900] or "очередь пуста"


async def run(cmd, args, current):
    from . import commands, llm, memory

    if cmd == "health":
        from .config import STATE_DIR
        backup = "есть" if (STATE_DIR / "state.json.bak").is_file() else "нет"
        return (
            f"Telegram — {'подключён' if shared.client.is_connected() else 'отключён'}\n"
            f"Модель — {monitor.last_model}, в очереди {llm.LLM_QUEUE['waiting']}\n"
            f"Ответы — {len(shared.workers)}, фоновые задачи — {len(shared._bg_tasks)}\n"
            f"Сводки — {sum(not t.done() for t in memory._summary_tasks.values())}\n"
            f"Черновики — {len(state['drafts'])}, медиа — {len(state['media_queue'])}\n"
            f"Копия состояния — {backup}, профилей в памяти — {len(memory.contact_profiles)}\n"
            f"Журнал — {monitor.error or 'без ошибок'}\n"
            f"Пауза — {state['paused']}, симуляция — {state.get('simulate', False)}"
        )
    if cmd in ("audit", "stats"):
        return await monitor.report(cmd == "audit")
    if cmd == "queue":
        return queue()
    if cmd == "panic":
        state["paused"] = True
        delivery.stop()
        monitor.event("panic")
        return "Пауза включена, автоматические отправки отменены. Для продолжения — resume"
    if cmd == "simulate":
        if args in (["on"], ["off"]):
            enabled = args == ["on"]
            if enabled != state.get("simulate", False):
                state["simulate"] = enabled
                delivery.stop()
                previews.clear()
                monitor.event("simulate_" + args[0])
        return "симуляция " + ("on" if state.get("simulate") else "off")
    if cmd == "cancel" and args[:1] == ["media"]:
        for entry in state["media_queue"]:
            if args[1:] == [str(entry["id"])]:
                delivery.cancel_media(entry)
                monitor.event("cancel_media", entry["chat_id"])
                return "отложенная отправка отменена"
        return "нет такого медиа, см. queue"
    if cmd == "purge":
        if (
            len(args) != 2
            or args[-1] != "yes"
            or not (args[0].startswith("@") or (args[0].isdigit() and int(args[0]) >= 1000))
        ):
            return "удалить память и архив без восстановления — purge <id или @username> yes"
        args = args[:-1]
    user, _, err = await commands._target(args, current, False, name_only=True)
    if err:
        return err
    if cmd == "purge":
        return await purge(user)
    delivery.cancel(user.id)
    monitor.event("cancel", user.id)
    return f"задачи чата {user.id} отменены"


async def purge(user):
    from . import drafts, files, handlers, memory, postprocess, recognize

    uid = user.id
    latest = await shared.tg(shared.client.get_messages(uid, limit=1))
    delivery.cancel(uid)
    for mapping in (handlers._sync_tasks, memory._summary_tasks):
        task = mapping.pop(uid, None)
        if task:
            task.cancel()
    await drafts.drop_chat_drafts(uid, "очистка памяти")
    async with (
        memory._sync_locks.setdefault(uid, asyncio.Lock()),
        memory._memory_locks.setdefault(uid, asyncio.Lock()),
    ):
        floor = state.setdefault("memory_floor", {})
        floor[str(uid)] = max(
            floor.get(str(uid), 0), latest[0].id if latest else 0, memory.load_contact(uid)["last_id"]
        )
        for key in ("media_chats", "last_reply", "bot_ids"):
            state.get(key, {}).pop(str(uid), None)
        for mapping in (recognize.voice_cache, recognize._raw_cache, state.get("media_msgs", {})):
            for key in list(mapping):
                if key.startswith(f"{uid}:"):
                    mapping.pop(key)
        for mapping in (
            memory.contact_profiles,
            memory.contact_owner,
            postprocess.recent_parts,
            postprocess.recent_replies,
            recognize.ttl_seen,
        ):
            mapping.pop(uid, None)
        for cache in (files.doc_cache, recognize.photo_cache, recognize.ttl_loaded):
            for key in list(cache):
                if key[0] == uid:
                    cache.pop(key)
        previews_copy = [p for p in previews if p[0] != uid]
        previews.clear()
        previews.extend(previews_copy)
        save_state()
        recognize.save_voice_cache()
        memory.contact_path(uid).unlink(missing_ok=True)
        for path in (memory.CONTACTS_DIR / "archive").glob(f"{uid}.*"):
            if path.is_file():
                path.unlink()
        try:
            await monitor.query("DELETE FROM events WHERE uid=?", uid, strict=True)
        except sqlite3.Error as exc:
            return (f"⚠️ Частичная очистка {uid}. Память и архив удалены, "
                    f"удаление событий не подтверждено ({exc}). Повтори purge {uid} yes")
    return f"локальная память {uid} очищена. Telegram и журналы процесса не изменены"
