"""Настройки чатов, часы сна, время словами, разбор команд."""
import unittest
from datetime import datetime
from unittest import mock

from bot import commands, store, talk


class ChatSettings(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(store.parse_chat_value("delay", "30-5"), ([5.0, 30.0], ""))
        self.assertEqual(store.parse_chat_value("media", "фото, гс"), (["photo", "voice"], ""))
        self.assertEqual(store.parse_chat_value("media", "off"), ([], ""))
        self.assertEqual(store.parse_chat_value("approve", "вкл"), (True, ""))
        self.assertIsNone(store.parse_chat_value("limit", "-1")[0])

    def test_text(self):
        self.assertEqual(store.chat_value_text("delay", [5.0, 30.0]), "5-30 с")
        self.assertEqual(store.chat_value_text("media", []), "off")


class Sleep(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(store._parse_sleep("1-9"), (60, 540))
        self.assertEqual(store._parse_sleep("23:30-08:00"), (1410, 480))
        self.assertIsNone(store._parse_sleep("ночью"))
        self.assertIsNone(store._parse_sleep("5-5"))

    def test_overnight(self):
        with mock.patch.object(store, "SLEEP", (23 * 60, 8 * 60)), \
                mock.patch.dict(store.CFG, {"sleep_jitter": 0}):
            self.assertIsNotNone(store.sleep_until(datetime(2026, 3, 4, 2, 0)))
            self.assertIsNotNone(store.sleep_until(datetime(2026, 3, 4, 23, 30)))
            self.assertIsNone(store.sleep_until(datetime(2026, 3, 4, 12, 0)))
            wake = datetime.fromtimestamp(store.sleep_until(datetime(2026, 3, 4, 2, 0)))
            self.assertEqual((wake.hour, wake.minute), (8, 0))

    def test_off(self):
        with mock.patch.object(store, "SLEEP", None):
            self.assertIsNone(store.sleep_until())


class SpokenTime(unittest.TestCase):
    def test_words(self):
        st = talk.spoken_time
        self.assertEqual(st(datetime(2026, 1, 1, 23, 27)), "полдвенадцатого вечера")
        self.assertEqual(st(datetime(2026, 1, 1, 23, 55)), "почти полночь")
        self.assertEqual(st(datetime(2026, 1, 1, 16, 45)), "без пятнадцати пять вечера")
        self.assertEqual(st(datetime(2026, 1, 1, 0, 3)), "полночь")


class Commands(unittest.TestCase):
    def test_keep_newlines(self):
        k = commands.keep_newlines
        self.assertEqual(k("write 123 привет\n\nкак дела", "привет как дела"), "привет\n\nкак дела")
        self.assertEqual(k("edit 5 a\nb", "a b"), "a\nb")
        self.assertEqual(k("write привет", "привет"), "привет")
        self.assertEqual(k("note", ""), "")
        # текст команды переписан (алиас «забудь») — хвост строки уже не тот: оставляем как есть
        self.assertEqual(k("забудь @x что-то", "забудь что-то"), "забудь что-то")

    def test_help_lists_commands(self):
        text = commands.help_text("")
        for c in ("status", "tell", "approve", "undo"):
            self.assertIn(c, text)


if __name__ == "__main__":
    unittest.main()
