"""Общее для всего процесса: Telegram-клиент, состояние ответов в памяти, запросы с таймаутом, уведомления."""
import asyncio
import json
import sys
import time
from types import SimpleNamespace

from telethon import TelegramClient
from telethon.tl.types import User

from .config import CFG


class _ClientRef:
    """Один и тот же объект во всех модулях: from .shared import client работает до входа в Telegram,
    а настоящий TelegramClient подставляется в main() (client.bind)."""

    _real: TelegramClient | None = None

    def bind(self, real: TelegramClient) -> None:
        type(self)._real = real

    def __getattr__(self, name):
        if self._real is None:
            raise RuntimeError("Telegram-клиент ещё не создан")
        return getattr(self._real, name)

    def __call__(self, *args, **kwargs):
        return self._real(*args, **kwargs)


client: TelegramClient = _ClientRef()  # type: ignore[assignment]
# то, что становится известно только после входа: me — свой аккаунт, anon_chat_id — чат ANON_BOT,
# notify_target — куда уведомления (NOTIFY_CHAT), control_server — сокет ub
rt = SimpleNamespace(me=None, anon_chat_id=None, notify_target="me", control_server=None)


def is_anon_bot(u) -> bool:
    return bool(CFG["anon_bot"]) and (getattr(u, "username", None) or "").lower() == CFG["anon_bot"]


_reply_group: dict[int, list[int]] = {}   # chat_id → id сообщений текущего ответа (для undo)


workers: dict[int, asyncio.Task] = {}
worker_started: dict[int, float] = {}  # chat_id → когда текущий ответ начал «думать»
last_incoming: dict[int, float] = {}
# указания владельца из «Избранного» (.ub tell): chat_id → (текст, когда дано)
owner_hints: dict[int, tuple[str, float]] = {}
OWNER_HINT_TTL = 30 * 60  # неисполненное указание через полчаса забывается


# то же, но от самого бота (сбросила звонок → «не могу говорить»): chat_id → (текст, когда)
auto_hints: dict[int, tuple[str, float]] = {}


def owner_hint(chat_id: int) -> tuple[str, float] | None:
    for store in (owner_hints, auto_hints):  # твоё указание важнее автоматического
        h = store.get(chat_id)
        if h and time.time() - h[1] > OWNER_HINT_TTL:
            store.pop(chat_id, None)
            h = None
        if h:
            return h
    return None
typing_until: dict[int, float] = {}  # собеседник печатает — ждём, пока допишет
worker_users: dict[int, User] = {}   # chat_id → собеседник (чтобы watchdog мог перезапустить ответ)
_bg_tasks: set[asyncio.Task] = set()


def spawn(coro) -> asyncio.Task:
    """create_task с сильной ссылкой: цикл событий держит задачи слабо, и фоновую
    задачу без ссылки сборщик мусора может убрать посреди работы."""
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    def finished(done):
        _bg_tasks.discard(done)
        if not done.cancelled() and (error := done.exception()) is not None:
            from . import monitor
            monitor.event("background_error")
            print(f"[background] {done.get_name()}: {error}", file=sys.stderr)
    task.add_done_callback(finished)
    return task


manual_during: set[int] = set()  # chats where you typed yourself while the model was thinking


def display_name(u: User) -> str:
    return " ".join(x for x in (u.first_name, u.last_name) if x) or (u.username or str(u.id))


async def tg(aw, timeout: float | None = None):
    """Telegram-запрос с жёстким таймаутом: у Telethon своего нет.

    Без этого один полумёртвый сокет (Wi-Fi моргнул, ноут ушёл в сон) оставляет
    future навсегда неразрешённым: процесс жив, в логах тишина, чат мёртв.
    """
    try:
        return await asyncio.wait_for(aw, timeout or CFG["tg_timeout"])
    except asyncio.TimeoutError:
        raise RuntimeError("telegram: запрос не ответил вовремя") from None


async def tg_iter(aiter, timeout: float | None = None) -> list:
    """Собрать async-итератор Telethon (iter_messages/iter_dialogs) с общим таймаутом."""
    out = []
    try:
        async with asyncio.timeout(timeout or CFG["tg_timeout"] * 3):
            async for item in aiter:
                out.append(item)
    except TimeoutError:
        raise RuntimeError("telegram: история не загрузилась вовремя") from None
    return out


async def notify(text: str, important: bool = False) -> None:
    """Уведомление тебе. important — ошибки, лимиты, «ждёт тебя лично», звонки: приходят и при
    NOTIFY=important; остальное (каждый ответ бота, отправленные файлы) — только при NOTIFY=all.
    Бот управления получает их всегда (сам фильтрует по CONTROL_BOT_NOTIFY)."""
    push_subscribers({"type": "msg", "kind": "notify", "important": important, "text": text[:4000]})
    from .store import state
    if state.get("simulate") or CFG["notify"] == "off" or (CFG["notify"] == "important" and not important):
        return
    try:
        await tg(client.send_message(rt.notify_target, text[:4000], parse_mode=None, link_preview=False))
    except Exception as exc:  # noqa: BLE001
        print("[notify]", exc, file=sys.stderr)


# анонимный чат: когда нашёлся собеседник / он последний раз писал / мы писали / ты писал сам
anon_ts = {"found": 0.0, "in": 0.0, "out": 0.0, "manual": 0.0}


def anon_touch(kind: str) -> None:
    if kind == "found":
        anon_ts.update({"in": 0.0, "out": 0.0, "manual": 0.0})
    anon_ts[kind] = time.time()


CONTROL_CONNS: list[dict] = []   # подключённые ub: {"writer", "chat": User | None}


def push_subscribers(obj: dict) -> None:
    """Уведомления и итоги черновиков — только соединениям, которые на них подписались (бот управления)."""
    for conn in CONTROL_CONNS:
        if conn.get("notify"):
            _conn_send(conn, obj)


# Сообщения в ub / бот управления копятся в памяти, пока та сторона их не прочитала. Если она
# «замёрзла» (ub остановлен Ctrl+Z, бот управления завис), очередь росла бы без конца — такое
# подключение закрываем: ub и бот управления переподключаются сами.
CONN_BUFFER_MAX = 4 * 1024 * 1024


def _conn_send(conn: dict, obj: dict) -> None:
    writer = conn["writer"]
    try:
        if conn.get("dropped"):
            return
        if writer.transport.get_write_buffer_size() > CONN_BUFFER_MAX:
            conn["dropped"] = True
            print("[ub] подключение к управлению не читает сообщения (буфер переполнен) — закрываю, "
                  "оно переподключится само", file=sys.stderr)
            writer.close()
            return
        writer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
    except Exception:  # noqa: BLE001
        pass
