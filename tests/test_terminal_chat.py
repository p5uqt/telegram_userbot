import io
import unittest
from unittest.mock import AsyncMock, patch

from bot import config, files, llm, mymedia, prompt, terminal_chat
from tests.helpers import cfg


class TerminalChat(unittest.IsolatedAsyncioTestCase):
    async def test_persona_history_and_reset(self):
        inputs = ["привет", "а ты?", "/reset", "новый чат", "/exit"]
        generate = AsyncMock(side_effect=["приветик", "нормально", "заново"])
        with (
            cfg(history=10),
            patch("builtins.input", side_effect=inputs),
            patch("sys.stdout", new_callable=io.StringIO) as output,
            patch.object(llm, "run_model", generate),
            patch.object(files, "files_note", side_effect=AssertionError),
            patch.object(mymedia, "media_note", side_effect=AssertionError),
            patch.object(prompt, "_with_photos", side_effect=AssertionError),
            patch("asyncio.sleep", side_effect=AssertionError),
        ):
            await terminal_chat.chat()
        first, second, reset = [call.args[0] for call in generate.await_args_list]
        self.assertIn(prompt.load_persona(), first[0]["content"])
        self.assertEqual([m["role"] for m in second], ["system", "user", "assistant", "user"])
        self.assertEqual(second[1]["content"], "привет")
        self.assertEqual(second[2]["content"], "приветик")
        self.assertEqual(len(reset), 2)
        self.assertIn("новый чат", reset[-1]["content"])
        self.assertIn(f"{config.P['name']} > заново", output.getvalue())

    async def test_failed_request_does_not_enter_history(self):
        with (
            patch("builtins.input", side_effect=["раз", "два", EOFError]),
            patch("sys.stdout", new_callable=io.StringIO) as output,
            patch.object(llm, "run_model", side_effect=[RuntimeError("offline"), "ответ"]) as model,
        ):
            await terminal_chat.chat()
        self.assertIn("offline", output.getvalue())
        self.assertEqual(len(model.await_args.args[0]), 2)
        self.assertIn("два", model.await_args.args[0][-1]["content"])

    async def test_history_keeps_complete_turns(self):
        history = []
        with cfg(history=4), patch.object(llm, "run_model", return_value="ответ") as model:
            for text in ("один", "два", "три"):
                await terminal_chat.reply(history, text)
        messages = model.await_args.args[0]
        self.assertEqual(len(history), 4)
        self.assertEqual(messages[1]["content"], "два")
        self.assertEqual(messages[2]["role"], "assistant")
