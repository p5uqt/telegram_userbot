"""Проверки перед отправкой и отмена задач одного чата."""

import asyncio
from collections import defaultdict
from contextvars import ContextVar

from . import shared
from .store import save_state, state

partner = ContextVar("delivery_partner", default=None)
pending = defaultdict(set)


def restricted(uid):
    return state["paused"] or str(uid) in state["muted"] or str(uid) in state["allow_del"]


def blocked(uid):
    return state.get("simulate", False) or restricted(uid)


def check(uid):
    expected = partner.get()
    if blocked(uid) or (
        expected is not None and (not state.get("anon_active") or state.get("anon_partner") != expected)
    ):
        raise asyncio.CancelledError("отправка отменена")


def track(uid, task):
    pending[uid].add(task)

    def finished(done):
        tasks = pending.get(uid)
        if tasks:
            tasks.discard(done)
            if not tasks:
                pending.pop(uid, None)

    task.add_done_callback(finished)
    return task


def cancel(uid, *, persist=True):
    from . import responder

    for mapping in (shared.workers, responder._recheck):
        task = mapping.pop(uid, None)
        if task and task is not asyncio.current_task():
            task.cancel()
    shared.worker_started.pop(uid, None)
    shared.worker_users.pop(uid, None)
    for task in list(pending.get(uid, ())):
        if task is not asyncio.current_task():
            task.cancel()
    shared.owner_hints.pop(uid, None)
    shared.auto_hints.pop(uid, None)
    changed = False
    for item in list(state["media_queue"]):
        if item["chat_id"] == uid:
            cancel_media(item, persist=False)
            changed = True
    sent = state.get("media_chats", {}).get(str(uid), {})
    for key in list(sent):
        if sent[key] == "pending":
            sent.pop(key)
            changed = True
    if persist and changed:
        save_state()


def cancel_media(item, *, persist=True):
    from . import mymedia

    uid, name = item["chat_id"], item["name"]
    task = mymedia._media_tasks.pop(f"{uid}:{name}", None)
    if task:
        task.cancel()
    if mymedia.media_sent_in(uid).get(name) == "pending":
        mymedia.media_sent_in(uid).pop(name)
    state["media_queue"].remove(item)
    if persist:
        save_state()


def stop():
    from . import responder

    for uid in (
        set(shared.workers) | set(pending) | set(responder._recheck) | {e["chat_id"] for e in state["media_queue"]}
    ):
        cancel(uid, persist=False)
    save_state()
