"""Офлайн-проверка экранов, кнопок и переходов с тестовыми данными."""

import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon.extensions import html

import ub
from bot import commands, store
from bot.control_views import metrics, overview
from bot.terminal_ui import Panel, cells
from control_bot import ControlBot


def sample():
    return dict(
        account="main",
        me="Алекс & Маша <test>",
        paused=False,
        asleep=False,
        simulate=True,
        approve=True,
        takeover=0,
        drafts=4,
        failed=1,
        thinking=2,
        media_queue=3,
        queue=1,
    )


def chats():
    chat = dict(
        id=123456,
        name="囧" * 60,
        muted=True,
        hint=False,
        draft=True,
        unread=123,
        preview="Текст\n\x1b[2J" + "👋" * 60,
        out=False,
        thinking=True,
    )
    return dict(items=[chat], total=9, more=False)


def data(rows):
    return [getattr(btn, "type", btn).data.decode() for row in rows for btn in row]


class Terminal(unittest.TestCase):
    def test_adaptive_width(self):
        for w in (32, 42, 65, 80, 120):
            panel = Panel(False, w)
            for text in (panel.home(sample()), panel.chats(chats(), 8), panel.drafts([])):
                self.assertNotIn("\x1b", text)
                self.assertTrue(all(cells(line) <= w for line in text.splitlines()), text)
        self.assertIn("Симуляция", panel.home(sample()))
        self.assertIn("9  ", panel.chats(chats(), 8))

    def test_selection_uses_stable_id(self):
        with (
            patch.dict(ub.state, account="main", page=None),
            patch.object(ub, "request", return_value=json.dumps(chats())),
            redirect_stdout(io.StringIO()),
        ):
            ub.display_screen("chats", 8)
            self.assertEqual(ub.navigate("9"), "open 123456")
            self.assertEqual(ub.navigate("6"), "health")

    def test_complete_help(self):
        text = ub.grouped_help(commands.help_text())
        for name, *_ in commands.COMMANDS:
            self.assertIn("  " + name + " ", text)

    def test_plain_cli_unchanged(self):
        with (
            patch.dict(ub.state, account="main"),
            patch.object(ub, "request", return_value="ok") as req,
            redirect_stdout(io.StringIO()),
        ):
            ub.execute("chats", oneshot=True)
            req.assert_called_once_with("chats")


class Telegram(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = ControlBot("demo", 0, "", [], "off", "main", AsyncMock(), "ru")
        self.bot.langs = {}
        self.bot.sessions[42] = {"account": "main", "link": None}
        self.bot.multi = lambda: False
        self.event = SimpleNamespace(answer=AsyncMock(), edit=AsyncMock(), sender_id=42)
        self.bot.data = AsyncMock(return_value=sample())
        self.bot.run_on = AsyncMock(return_value="⏸ автоответы на паузе")
        self.bot.send = AsyncMock()
        self.drafts = [
            dict(no=n, who="<контакт>", age_min=5, status="pending", chat_id=12345, text="пример & текст", media=[])
            for n in range(1, 13)
        ]

    async def test_private_controls(self):
        event = self.event
        event.get_sender = AsyncMock(return_value=SimpleNamespace(id=42))
        self.bot.admins = lambda: ({42}, set())
        for event.is_private, event.chat_id, event.via_inline in (
            (False, -100, False), (True, 43, False), (True, 42, True)
        ):
            await self.bot.on_callback(event)
        event.get_sender.assert_not_awaited()
        self.bot.run_on.assert_not_awaited()
        event.via_inline = False
        self.assertTrue(await self.bot.check(event))

    async def test_no_link_preview(self):
        self.bot.bot = AsyncMock()
        await ControlBot.send(self.bot, 42, "https://example.org/")
        self.assertIs(self.bot.bot.send_message.await_args.kwargs["link_preview"], False)

    def test_bilingual_home(self):
        for lang in ("en", "ru"):
            text, rows = overview(lang, "main", sample(), "OK", True)
            self.assertIn("Алекс & Маша <test>", html.parse(text)[0])
            self.assertIn("u|main|pauseq|", data(rows))
            self.assertIn("u|main|jobs|0", data(rows))
            self.assertIn("u|main|metrics|", data(rows))
            for button in data(rows):
                self.assertLessEqual(len(button.encode()), 64)
            self.assertIn("123", metrics(lang, "main", {"usage": {"tokens": 123}})[0])

    async def test_real_panel(self):
        with patch.dict(store.state, paused=True, simulate=True):
            self.bot.data = AsyncMock(return_value=json.loads(await commands.run_command("__panel")))
            text, rows = await self.bot.menu_view(42)
            self.assertIn("Симуляция", text)
            self.assertIn("u|main|resume|", data(rows))

    async def test_pause_requires_button_confirmation(self):
        await self.bot.on_ui(self.event, 42, "main", "pauseq", "")
        self.bot.run_on.assert_not_awaited()
        self.assertIn("u|main|pause|", data(self.event.edit.await_args.kwargs["buttons"]))
        await self.bot.on_ui(self.event, 42, "main", "pause", "")
        self.bot.run_on.assert_awaited_once_with(42, "main", "pause")

    async def test_last_draft_reachable(self):
        self.bot.data.return_value = self.drafts
        text, rows = await self.bot.drafts_view(42, "main", 2)
        self.assertIn("3/3", text)
        self.assertIn("u|main|draft|12", data(rows))
        text, rows = await self.bot.drafts_view(42, "main", selected=12)
        self.assertIn("&lt;контакт&gt;", text)
        self.assertIn("u|main|editdraft|12", data(rows))
        self.assertIn("u|main|drafts|2", data(rows))
        self.drafts[-1]["status"] = "failed"
        text, rows = await self.bot.drafts_view(42, "main", selected=12)
        self.assertIn("u|main|retry|12", data(rows))
        self.assertNotIn("u|main|approve|12", data(rows))

    async def test_document_review_warning(self):
        self.drafts[-1]["document_review"] = True
        self.bot.data.return_value = self.drafts
        text, _ = await self.bot.drafts_view(42, "main", selected=12)
        self.assertIn("только текст", text)
        self.assertIn("только текст", self.bot.card_text(42, "main", 12, self.drafts[-1]))
        await self.bot.on_ui(self.event, 42, "main", "editdraft", "12")
        self.assertIn("только текст", self.bot.send.await_args.args[1])

    async def test_pending_edit_not_sent_on_navigation(self):
        self.bot.data.return_value = self.drafts
        await self.bot.on_ui(self.event, 42, "main", "editdraft", "12")
        self.assertEqual(self.bot.pending[42]["cid"], 12)
        self.bot.check = AsyncMock(return_value=True)
        self.event.raw_text = "/menu"
        self.event.message = SimpleNamespace(reply_to_msg_id=None)
        self.bot.data.return_value = sample()
        await self.bot.on_message(self.event)
        self.bot.run_on.assert_not_awaited()
        self.assertNotIn(42, self.bot.pending)

    async def test_queue_cancel(self):
        self.bot.data.return_value = [dict(kind="media", id=8, due=0, who="A", name="photo")]
        text, rows = await self.bot.jobs_view(42, "main")
        self.assertIn("u|main|dropmedia|8", data(rows))
        await self.bot.on_ui(self.event, 42, "main", "dropmedia", "8")
        self.bot.run_on.assert_not_awaited()
        await self.bot.on_ui(self.event, 42, "main", "drop!", "8")
        self.bot.run_on.assert_awaited_once_with(42, "main", "cancel media 8")

    async def test_chat_page_preserved(self):
        self.bot.data.return_value = chats()
        await self.bot.chats_view(42, "main", 1)
        self.bot.data.return_value = dict(
            **chats()["items"][0],
            allowed=True,
            anon=False,
            draft_no=None,
            hint_text="",
            approve=False,
            approve_own=None,
            sleep_on=False,
            settings={},
        )
        text, rows = await self.bot.chat_view(42, "main", 123456)
        self.assertIn("u|main|chats|1", data(rows))


class LocalProtocol(unittest.IsolatedAsyncioTestCase):
    async def test_interactive_session(self):
        """Настоящие ub и control_client, отдельный сокет без записи истории."""
        import asyncio
        import sys
        import tempfile
        from pathlib import Path

        from bot import control, monitor

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.enterContext(patch.object(monitor, "DB", path / "events.sqlite3"))
            self.enterContext(patch.dict(store.state, paused=False, drafts=[], media_queue=[], simulate=True))
            server = await asyncio.start_unix_server(control.control_client, str(path / "control.sock"))
            async with server:
                script = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.argv = ["ub", "-a", "main"]
import ub
ub.accounts.state_dir = lambda _: root
ub.sock_path = lambda _: root / "control.sock"
ub.accounts.list_accounts = lambda: ["main"]
ub.main()
"""
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-c", script, directory, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                try:
                    out, err = await asyncio.wait_for(process.communicate(b"2\n3\n5\n0\nexit\n"), 10)
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                self.assertEqual(process.returncode, 0, err.decode())
                self.assertFalse((path / "ub_history").exists())
                screen = out.decode()
                self.assertEqual(screen.count("Быстрые действия"), 2)
                for expected in ("Симуляция", "Нет черновиков", "Очередь", "За последние 24 часа"):
                    self.assertIn(expected, screen)
                self.assertNotIn("\x1b", screen)
