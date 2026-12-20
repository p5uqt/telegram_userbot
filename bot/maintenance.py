"""Очистка кэшей, старых журналов и завершённых задач."""

import asyncio
import sys
import time

from . import handlers, memory, monitor, mymedia, postprocess, responder, shared, store
from .config import env_float


def clean_cache(now):
    days = env_float("MEDIA_CACHE_DAYS", 0)
    if days > 0:
        for path in mymedia.MEDIA_CACHE.glob("*"):
            if path.suffix in (".ogg", ".mp4") and path.is_file() and path.stat().st_mtime < now - days * 86400:
                path.unlink(missing_ok=True)


def trim_tasks(now):
    for tasks in (handlers._sync_tasks, memory._summary_tasks):
        for uid, task in list(tasks.items()):
            if task.done():
                tasks.pop(uid, None)
    active = set(shared.workers) | set(responder._recheck) | {d["chat_id"] for d in store.state["drafts"]}
    for uid, ts in list(shared.last_incoming.items()):
        if uid in active or now - ts < 86400:
            continue
        for mapping in (
            shared.last_incoming,
            shared.typing_until,
            shared.worker_users,
            handlers._stuck_retry,
            memory.contact_owner,
            memory.contact_profiles,
            postprocess.recent_parts,
            postprocess.recent_replies,
            responder._limit_noted,
        ):
            mapping.pop(uid, None)
        shared.manual_during.discard(uid)
    for uid, times in list(store.sent_log.items()):
        if not times or now - times[-1] > 3600:
            store.sent_log.pop(uid, None)


async def run():
    while True:
        try:
            now = time.time()
            trim_tasks(now)
            await monitor.cleanup()
            await asyncio.to_thread(clean_cache, now)
            await memory.expire_logs(now)
        except Exception as exc:
            print(f"[maintenance] {exc}", file=sys.stderr)
        await asyncio.sleep(3600)
