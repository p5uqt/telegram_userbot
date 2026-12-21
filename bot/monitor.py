"""Журнал без текстов сообщений. Все обращения к SQLite идут в одном потоке."""

import asyncio
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from .config import STATE_DIR, env_float

DB = STATE_DIR / "events.sqlite3"
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audit")
enabled = False
error = ""
last_model = "ещё не вызывалась"


def _query(sql, args, strict=False):
    global error
    try:
        with closing(sqlite3.connect(DB, timeout=2)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events(ts REAL, uid INTEGER, kind TEXT, seconds REAL, tokens INTEGER)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS event_time ON events(ts)")
            result = db.execute(sql, args).fetchall()
            error = ""
            return result
    except sqlite3.Error as exc:
        error = str(exc)
        print("[audit]", exc, file=sys.stderr)
        if strict:
            raise
        return []


def event(kind, uid=None, seconds=0, tokens=0):
    if enabled:
        _pool.submit(_query, "INSERT INTO events VALUES(?,?,?,?,?)", (time.time(), uid, kind, seconds, tokens))


async def query(sql, *args, strict=False):
    return await asyncio.wrap_future(_pool.submit(_query, sql, args, strict))


async def report(history=False):
    if history:
        rows = await query("SELECT ts,uid,kind FROM events ORDER BY ts DESC LIMIT 30")
        return (
            "\n".join(
                f"{time.strftime('%d.%m %H:%M', time.localtime(ts))} {uid or '—'} {kind}" for ts, uid, kind in rows
            )
            or error
            or "журнал пуст"
        )
    rows = await daily()
    counts = {k: n for k, n, _, _ in rows}
    generations = counts.get("generation", 0) + counts.get("model_error", 0) + counts.get("timeout", 0)
    retry = f"Повторных попыток — {counts.get('retry', 0) / generations:.0%}\n" if generations else ""
    return "За 24 ч\n" + retry + (
        "\n".join(
            f"{k} — {n}" + (f", среднее {sec:.2f} с" if sec else "") + (f", токенов {tokens}" if tokens else "")
            for k, n, sec, tokens in rows
        )
        or error
        or "нет событий"
    )


async def cleanup():
    days = env_float("AUDIT_DAYS", 30)
    if days > 0:
        await query("DELETE FROM events WHERE ts < ?", time.time() - days * 86400)


async def daily():
    return await query(
        "SELECT kind,count(*),avg(seconds),sum(tokens) FROM events WHERE ts>? GROUP BY kind", time.time() - 86400
    )
