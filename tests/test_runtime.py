"""Время «печатает», клиент до входа, сторож зависания, буфер управления."""
import unittest
from unittest import mock

from bot import handlers, responder, shared

from .helpers import cfg, seeded


class Typing(unittest.TestCase):
    def test_longer_text_types_longer(self):
        with cfg(typing_first=-1, typing_next=-1, typing_cps=5, typing_max=30):
            seeded()
            short = responder.typing_delay("ок", first=False)
            seeded()
            long = responder.typing_delay("а" * 60, first=False)
        self.assertLess(short, long)

    def test_anon_is_faster(self):
        with cfg(typing_first=-1, typing_next=-1, typing_cps=5, typing_max=30, anon_typing_speed=2.0):
            seeded()
            normal = responder.typing_delay("а" * 60, first=False)
            seeded()
            fast = responder.typing_delay("а" * 60, first=False, fast=True)
        self.assertAlmostEqual(fast, normal / 2, places=6)

    def test_thinking_time_counts_for_first_message(self):
        with cfg(typing_first=-1, typing_next=-1, typing_cps=5, typing_max=30):
            seeded()
            fresh = responder.typing_delay("а" * 60, first=True)
            seeded()
            after_thinking = responder.typing_delay("а" * 60, first=True, thought=100)
        self.assertLess(after_thinking, fresh)
        self.assertGreater(after_thinking, 0)

    def test_fixed_minimum_kept_even_fast(self):
        with cfg(typing_first=3, typing_next=3, typing_cps=1000, typing_max=30, anon_typing_speed=5):
            self.assertEqual(responder.typing_delay("ок", first=False, fast=True), 3)


class Client(unittest.TestCase):
    def test_before_login(self):
        ref = shared._ClientRef()
        with mock.patch.object(shared._ClientRef, "_real", None):
            with self.assertRaises(RuntimeError):
                _ = ref.send_message


class LoopWatchdog(unittest.TestCase):
    def test_stalled(self):
        self.assertFalse(handlers.loop_stalled(100, 90, 60))
        self.assertTrue(handlers.loop_stalled(200, 90, 60))
        self.assertFalse(handlers.loop_stalled(10_000, 0, 0))   # 0 — выключен

    def test_disabled(self):
        self.assertIsNone(handlers.start_loop_watchdog(0))


class ControlBuffer(unittest.TestCase):
    def conn(self, buffered: int):
        writer = mock.Mock()
        writer.transport.get_write_buffer_size.return_value = buffered
        return {"writer": writer}

    def test_normal_send(self):
        c = self.conn(0)
        shared._conn_send(c, {"type": "msg"})
        c["writer"].write.assert_called_once()

    def test_stuck_reader_dropped(self):
        c = self.conn(shared.CONN_BUFFER_MAX + 1)
        with mock.patch("sys.stderr"):
            shared._conn_send(c, {"type": "msg"})
            shared._conn_send(c, {"type": "msg"})
        c["writer"].write.assert_not_called()
        c["writer"].close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
