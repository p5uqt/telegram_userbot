"""Клиент локального сокета управления."""
import asyncio
import json
import time

import accounts

from .control_ui import log, tr


async def oneshot(account: str, line: str, timeout: float = 180, lang: str = "en") -> str:
    """Одна команда аккаунту по отдельному соединению (как ./ub -a <имя> <команда>)."""
    try:
        reader, writer = await asyncio.open_unix_connection(str(accounts.control_sock(account)), limit=4*1024*1024)
    except OSError:
        return tr(lang, "not_running", a=account)
    try:
        writer.write((json.dumps({"line": line}, ensure_ascii=False) + "\n").encode())
        await writer.drain()
        async with asyncio.timeout(timeout):
            while raw := await reader.readline():
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if obj.get("type") == "result":
                    return obj.get("text", "")
        return tr(lang, "conn_lost", a=account)
    except TimeoutError:
        return tr(lang, "no_answer", a=account, t=int(timeout))
    except OSError as exc:
        return tr(lang, "conn_error", a=account, e=exc)
    finally:
        writer.close()


async def running() -> list[str]:
    out = []
    for name in accounts.list_accounts():
        try:
            _, w = await asyncio.open_unix_connection(str(accounts.control_sock(name)))
            w.close()
            out.append(name)
        except OSError:
            pass
    return out


class Link:
    """Постоянное соединение с control.sock одного аккаунта — как у ub: команды по очереди,
    живые сообщения открытого чата — в on_msg. После перезапуска аккаунта подключается заново
    и снова открывает чат, который был открыт. lang() — язык служебных фраз."""

    def __init__(self, account: str, on_msg, subscribe: bool = False, announce: bool = False, lang=lambda: "en"):
        self.account, self.on_msg, self.subscribe, self.announce, self.lang = account, on_msg, subscribe, announce, lang
        self.reader = self.writer = None
        self.connected = False
        self.results: asyncio.Queue = asyncio.Queue()
        self.lock = asyncio.Lock()
        self.skip = 0
        self.chat: str | None = None
        self.chat_id: int | None = None
        self.closed = False
        self.task: asyncio.Task | None = None

    def _write(self, obj: dict) -> None:
        self.writer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())

    async def _connect(self) -> bool:
        try:
            self.reader, self.writer = await asyncio.open_unix_connection(str(accounts.control_sock(self.account)), limit=4*1024*1024)
        except OSError:
            return False
        if self.subscribe:
            self._write({"subscribe": ["notify"]})   # уведомления и итоги черновиков — только этому соединению
        if self.chat_id:
            self.skip += 1
            self._write({"line": f"open {self.chat_id}"})
        self.connected = True
        return True

    async def start(self) -> bool:
        ok = await self._connect()
        self.task = asyncio.create_task(self._loop(ok))
        return ok

    async def _loop(self, connected: bool) -> None:
        lost_at = None
        while not self.closed:
            if not connected:
                await asyncio.sleep(3)
                connected = await self._connect()
                if connected and lost_at and self.announce:
                    lg = self.lang()
                    await self._say(tr(lg, "back_online") + (tr(lg, "chat_open", c=self.chat) if self.chat else ""))
                    lost_at = None
                continue
            try:
                while raw := await self.reader.readline():
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        continue
                    if obj.get("type") == "result":
                        if self.skip:
                            self.skip -= 1
                            continue
                        self.chat, self.chat_id = obj.get("chat"), obj.get("chat_id")
                        self.results.put_nowait(obj.get("text", ""))
                    elif obj.get("type") == "msg":
                        try:
                            await self.on_msg(self.account, obj)
                        except Exception as exc:  # noqa: BLE001
                            log(f"не переслал сообщение {self.account}: {exc}")
            except (OSError, asyncio.IncompleteReadError):
                pass
            if self.closed:
                return
            connected, self.connected, self.skip = False, False, 0
            if self.lock.locked():
                self.results.put_nowait(tr(self.lang(), "conn_lost", a=self.account))
            if self.announce and not lost_at:
                lost_at = time.time()
                await self._say(tr(self.lang(), "restarting"))

    async def _say(self, text: str) -> None:
        try:
            await self.on_msg(self.account, {"type": "msg", "kind": "sys", "text": text})
        except Exception:  # noqa: BLE001
            pass

    async def request(self, line: str, timeout: float = 180) -> str:
        async with self.lock:
            for _ in range(20):          # аккаунт перезапускается — подождём до 10 с
                if self.connected:
                    break
                await asyncio.sleep(0.5)
            if not self.connected:
                return tr(self.lang(), "unavailable", a=self.account)
            while not self.results.empty():
                self.results.get_nowait()
            try:
                self._write({"line": line})
                await self.writer.drain()
            except (OSError, AttributeError):
                return tr(self.lang(), "unavailable", a=self.account)
            try:
                return await asyncio.wait_for(self.results.get(), timeout)
            except asyncio.TimeoutError:
                return tr(self.lang(), "no_answer", a=self.account, t=int(timeout))

    async def close(self) -> None:
        self.closed = True
        if self.task:
            self.task.cancel()
        if self.writer:
            self.writer.close()


