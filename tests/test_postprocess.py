"""Обработка ответа модели перед отправкой (bot/postprocess.py)."""
import unittest

from bot import postprocess as pp

from .helpers import cfg, seeded

H = ["[01.12 10:00] Маша: хай", "[01.12 10:01] Я: ага)", "[01.12 10:02] Маша: как ты"]


class Humanize(unittest.TestCase):
    def setUp(self):
        seeded()

    def test_no_bang_after_greeting(self):
        self.assertEqual(pp.humanize("Привет! Как дела? 😀"), "привет, как дела?")

    def test_long_dash_and_final_dot(self):
        self.assertEqual(pp.humanize("это — тест."), "это - тест")

    def test_html_removed(self):
        self.assertEqual(pp.humanize("<b>жирный</b><br>текст"), "жирный\nтекст")

    def test_emoji_and_text_smileys_removed(self):
        out = pp.humanize("ну да 😂😂 :)")
        self.assertNotIn("😂", out)
        self.assertNotIn(":)", out)

    def test_service_tags_removed(self):
        self.assertNotIn("[skip]", pp.humanize("ок [skip] давай"))

    def test_masculine_owner(self):
        with cfg(owner_gender="m"):
            self.assertEqual(pp.masculinize("я устала и рада"), "я устал и рада")
            self.assertEqual(pp.masculinize("я смогла"), "я смог")
            self.assertEqual(pp.masculinize("я уже дела закончила"), "я уже дела закончила")  # «дела» — не глагол
        with cfg(owner_gender="f"):
            self.assertEqual(pp.masculinize("я устала"), "я устала")


class Length(unittest.TestCase):
    def test_short_untouched(self):
        self.assertEqual(pp.clamp_length("коротко"), "коротко")

    def test_long_cut_by_sentences_keeps_question(self):
        out = pp.clamp_length("Привет. " + "x" * (pp.MAX_REPLY_CHARS + 20) + ". Как дела?")
        self.assertEqual(out, "Привет. Как дела?")


class SoundsLikeBot(unittest.TestCase):
    def test_bot_confession(self):
        self.assertEqual(pp.reply_problem("я бот, извини", "", False)[0], "bot")
        self.assertEqual(pp.reply_problem("as an AI I can't", "", False)[0], "bot")

    def test_agrees_with_insult(self):
        self.assertEqual(pp.reply_problem("ну да, я дура", "ты дура", False)[0], "insult")
        self.assertIsNone(pp.reply_problem("сам дурак", "ты дура", False))

    def test_promises_file_without_file(self):
        self.assertEqual(pp.reply_problem("держи фото", "", False)[0], "fake")
        self.assertIsNone(pp.reply_problem("держи фото", "", True))

    def test_normal_reply(self):
        self.assertIsNone(pp.reply_problem("да норм, а ты?", "как дела", False))


class Repeats(unittest.TestCase):
    def test_service_tag(self):
        self.assertEqual(pp.service_tag("[SKIP]"), "skip")
        self.assertEqual(pp.service_tag(" [escalate] позови"), "escalate")
        self.assertIsNone(pp.service_tag("привет"))

    def test_drop_parts_already_sent(self):
        pp.recent_parts[-1] = [pp.norm_reply("а ты как")]
        try:
            self.assertEqual(pp.drop_repeated_parts(-1, "норм. а ты как?"), "норм.")
        finally:
            pp.recent_parts.pop(-1, None)

    def test_one_smiley_per_answer(self):
        seeded()
        out = pp.ration_smileys("привет) как ты)", H)
        self.assertLessEqual(out.count(")"), 1)


class Typos(unittest.TestCase):
    def test_typo_changes_one_word(self):
        with cfg(typo_chance=1.0, typo_fix_chance=1.0):
            seeded(3)
            text, fix = pp.add_typo("сегодня хорошая погода")
            self.assertNotEqual(text, "сегодня хорошая погода")
            self.assertTrue(fix.startswith("*") and fix[1:] in "сегодня хорошая погода")

    def test_no_typo(self):
        with cfg(typo_chance=0.0):
            self.assertEqual(pp.add_typo("сегодня хорошая погода"), ("сегодня хорошая погода", None))

    def test_split_keeps_all_words(self):
        seeded()
        out = pp.split_messages("Ок. Понял. Ты где?")
        self.assertEqual(out.replace("\n\n", " ").lower().replace(".", ""), "ок понял ты где?")


if __name__ == "__main__":
    unittest.main()
