"""Разбор переписки (bot/talk.py), теги файлов и медиа в ответе модели."""
import unittest

from bot import files, mymedia, talk

H = ["[01.12 10:00] Маша: привет", "[01.12 10:01] Я: привет, как ты?",
     "[01.12 10:05] Маша: норм, а ты как?", "[01.12 10:05] Маша: чем занимаешься"]


class History(unittest.TestCase):
    def test_history_turn(self):
        self.assertEqual(talk._history_turn("[01.12 10:00] Я: ок"), ("assistant", "ок"))
        self.assertEqual(talk._history_turn("[01.12 10:00] Маша: ок"), ("user", "ок"))
        self.assertIsNone(talk._history_turn("мусор"))

    def test_unanswered_is_last_batch(self):
        self.assertEqual(talk.unanswered(H), ["норм, а ты как?", "чем занимаешься"])

    def test_language(self):
        self.assertFalse(talk.is_english(H))
        self.assertTrue(talk.is_english(H + ["[01.12 11:00] Маша: hey what's up"]))

    def test_gap_hours(self):
        self.assertEqual(talk.last_gap(["[01.12 10:00] Я: a", "[01.12 15:00] Маша: b"]), 5.0)

    def test_known_facts(self):
        self.assertIn("ему/ей 25", talk.known_facts(["[01.12 10:00] Маша: м 25"], "Маша"))


class Gender(unittest.TestCase):
    def test_parse_md(self):
        self.assertEqual(talk.parse_md("м 20"), ("boy", False))
        self.assertEqual(talk.parse_md("ты м?"), (None, True))
        self.assertEqual(talk.parse_md("д, а ты?"), ("girl", True))
        self.assertEqual(talk.parse_md("мд"), (None, True))
        self.assertEqual(talk.parse_md("привет"), (None, False))


class Questions(unittest.TestCase):
    def test_questions_without_question_mark(self):
        self.assertEqual(talk._questions("а ты как? чем занимаешься"), ["а ты как?", "чем занимаешься"])

    def test_city_never_asked(self):
        self.assertEqual(talk.repeats_question("а откуда ты?", []), "а откуда ты?")

    def test_same_topic_twice(self):
        self.assertTrue(talk.repeats_question("чем увлекаешься?", ["какое у тебя хобби?"]))

    def test_howru(self):
        self.assertTrue(talk.told_howru("да норм, а ты как?"))
        self.assertEqual(talk.strip_mirror_howru("тоже норм, а у тебя как?"), "тоже норм")


class Tags(unittest.TestCase):
    def test_send_file_tag(self):
        self.assertEqual(files.extract_file_actions("держи\n[отправить: x.txt]"), ("держи", [("send", "x.txt")]))

    def test_create_file_tag(self):
        text, acts = files.extract_file_actions("вот\n[создать: a.txt]\n```\nhello\n```\n[/создать]")
        self.assertEqual(text, "вот")
        self.assertEqual(acts, [("create", "a.txt", "hello")])

    def test_media_request(self):
        self.assertEqual(mymedia.media_requested("скинь фотку"), {"photo"})
        self.assertEqual(mymedia.media_requested("покажи"), set())
        self.assertIsNone(mymedia.media_requested("как дела"))


if __name__ == "__main__":
    unittest.main()
