"""Представление для ub. Не загружает .env, сессии и Telegram."""

import re
import shutil
import time
import unicodedata

SHORTCUTS = {"1": "chats", "2": "drafts", "3": "queue", "4": "status", "5": "stats", "6": "health"}
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(value):
    return CONTROL.sub("", str(value))


def cells(s):
    return sum(
        0
        if unicodedata.combining(c) or c in "\ufe0f\u200d"
        else 2
        if unicodedata.east_asian_width(c) in "WF"
        else 1
        for c in s
    )


def clip(value, width):
    s = " ".join(clean(value).split())
    if cells(s) <= width:
        return s
    used, end = 0, 0
    for c in s:
        used += cells(c)
        if used >= width:
            break
        end += 1
    return s[:end] + "…"


def wrap(value, width):
    for line in clean(value).splitlines():
        chunk, used = "", 0
        for c in line:
            n = cells(c)
            if n + used > width:
                yield chunk
                chunk, used = "", 0
            chunk += c
            used += n
        yield chunk


def padded(value, width):
    s = clip(value, width)
    return s + " " * (width - cells(s))


class Panel:
    def __init__(self, color=False, width=None):
        self.width = max(24, min(94, width or shutil.get_terminal_size((84, 24)).columns - 1))
        self.color = color

    def ink(self, text, code="1;36"):
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def title(self, value):
        label = clip(value, self.width - 4)
        return self.ink(label, "1") + self.ink("  " + "─" * (self.width - cells(label) - 2), "2")

    def grid(self, entries, cols):
        cols = min(cols, max(1, self.width // 22))
        span = self.width // cols
        rows = []
        for i in range(0, len(entries), cols):
            items = []
            for key, value in entries[i : i + cols]:
                items.append(self.ink(key) + " " + padded(value, span - cells(key) - 2) + " ")
            rows.append("".join(items).rstrip())
        return rows

    def home(self, data, chat=None):
        w = self.width
        mode = "На паузе" if data["paused"] else "Сон до " + data["sleep_until"] if data["asleep"] else "Работает"
        if data.get("simulate"):
            mode += " · Симуляция"
        lines = [
            self.title("UB  /  " + data["account"] + "  ·  " + data["me"]),
            self.ink(clip("● " + mode, w), "1;33" if data["paused"] or data.get("simulate") else "1;32"),
        ]
        if chat:
            lines.append(clip("Открыт чат · " + chat, w))
        approval = "все ответы" if data["approve"] else "по чатам" if data.get("custom_approval") else "выключено"
        takeover = f"{data['takeover']:g} мин" if data["takeover"] else "нет"
        lines += [
            self.ink(clip("Подтверждение · " + approval, w), "2"),
            self.ink(clip("Пауза после тебя · " + takeover, w), "2"),
            "",
        ]
        lines += self.grid(
            [
                ("Черновики", str(data["drafts"])),
                ("В работе", str(data["thinking"])),
                ("Отложено медиа", str(data["media_queue"])),
            ],
            3,
        )
        if data.get("failed"):
            lines.append(self.ink(clip(f"Не отправлено · {data['failed']}   → drafts", w), "1;31"))
        lines += [
            "",
            self.title("Быстрые действия"),
            *self.grid(
                [
                    ("1", "Чаты"),
                    ("2", "Черновики"),
                    ("3", "Очередь"),
                    ("4", "Статус"),
                    ("5", "Статистика"),
                    ("6", "Диагностика"),
                ],
                3,
            ),
        ]
        control = ("resume", "продолжить") if data["paused"] else ("pause", "приостановить")
        lines += ["", *self.grid([control, ("menu", "главная"), ("help", "команды")], 3)]
        return "\n".join(lines)

    def chats(self, data, offset):
        rows = [
            self.title(
                f"Чаты  /  {offset + 1}–{offset + len(data['items'])} из {data['total']}"
                if data["items"]
                else "Чаты"
            )
        ]
        for i, item in enumerate(data["items"], offset + 1):
            tags = [
                t
                for ok, t in (
                    (item["unread"], f"+{item['unread']}"),
                    (item["draft"], "черновик"),
                    (item["muted"], "заглушён"),
                    (item["thinking"], "пишет"),
                )
                if ok
            ]
            suffix = "  " + " · ".join(tags) if tags else ""
            rows.append(
                self.ink(f"{i:>2}  ")
                + self.ink(clip(item["name"], max(8, self.width - 4 - len(suffix))), "1")
                + self.ink(
                    clip(suffix.strip(), max(1, self.width - 14)).rjust(min(len(suffix), self.width - 12)), "33"
                )
            )
            rows.append(
                self.ink(
                    "    " + ("→ " if item["out"] else "← ") + clip(item["preview"] or "—", self.width - 6), "2"
                )
            )
        if not data["items"]:
            rows.append("Здесь пока нет чатов")
        rows += ["", "Номер · открыть чат"] if data["items"] else []
        rows += self.grid(
            [
                (k, v)
                for k, v, show in (
                    ("prev", "назад", offset),
                    ("next", "дальше", data["more"]),
                    ("menu", "главная", True),
                )
                if show
            ],
            3,
        )
        return "\n".join(rows)

    def jobs(self, items):
        rows = [self.title(f"Очередь  /  {len(items)}")]
        labels = {
            "task": "Задача",
            "recheck": "Повторная проверка",
            "reply": "Ответ",
            "preview": "Симуляция",
            "media": "Медиа",
        }
        if not items:
            rows.append("Активных задач нет")
        for job in items:
            kind = job["kind"]
            rows.append(self.ink(clip(f"{labels[kind]} · {job['who']}", self.width), "1"))
            if kind == "media":
                mins = max(0, int((job["due"] - time.time() + 59) // 60))
                when = f"через {mins} мин" if mins else "сейчас"
                rows.append(clip(f"#{job['id']} · {when} · {job['name']}", self.width))
                rows.append(self.ink(f"cancel media {job['id']}", "33"))
            elif kind == "preview":
                rows.extend(wrap(job["name"], self.width))
            else:
                rows.append(self.ink(f"cancel {job['uid']}", "33"))
            rows.append("")
        rows += self.grid([("drafts", "черновики"), ("menu", "главная")], 2)
        return "\n".join(rows)

    def stats(self, data):
        def count(key):
            return data.get(key, {}).get("n", 0)

        secs = data.get("generation", {}).get("seconds")
        tokens = data.get("usage", {}).get("tokens")
        rows = [self.title("За последние 24 часа")]
        for k, v in (
            ("Входящие", count("incoming")),
            ("Ответы", count("reply")),
            ("Из черновиков", count("draft_sent")),
            ("Генерации", count("generation")),
            ("Повторные попытки", count("retry")),
            ("Среднее время", f"{secs:.1f} с" if secs else "—"),
            ("Токены", tokens or "—"),
            ("Ошибки модели", count("model_error")),
            ("Таймауты", count("timeout")),
            ("Ошибки черновиков", count("draft_failed")),
        ):
            rows.append(padded(k, min(26, self.width - 11)) + self.ink(str(v)))
        return "\n".join(rows)

    def drafts(self, items):
        rows = [self.title(f"Черновики  /  {len(items)}")]
        statuses = {"pending": "Ждёт решения", "failed": "Проверь доставку", "sending": "Отправляется"}
        for d in items:
            status = d.get("status", "pending")
            rows += [
                self.ink(clip(f"#{d['no']}  {d['who']}", self.width), "1"),
                self.ink(
                    clip(f"{statuses.get(status, status)} · {d['age_min']} мин", self.width),
                    "1;31" if status == "failed" else "33",
                ),
                *("  " + line for line in wrap(d["text"] or "Без текста", self.width - 2)),
            ]
            if d.get("document_review"):
                rows.extend(wrap("Проверь вложения после чтения документа. При правке уйдёт только текст.", self.width))
            if d["media"]:
                rows.append("  " + clip(", ".join(d["media"]), self.width - 2))
            if status == "failed":
                rows.append(clip("Сначала проверь чат. Повтор — ok! " + str(d["no"]), self.width))
            rows.append("")
        if not items:
            rows.append("Нет черновиков для проверки")
        elif any(d.get("status", "pending") == "pending" for d in items):
            no = next(d["no"] for d in items if d.get("status", "pending") == "pending")
            rows += self.grid(
                [(f"ok {no}", "Отправить"), (f"no {no}", "Отменить"), (f"redo {no}", "Переписать")], 3
            )
            rows.append(clip(f"edit {no} <текст> · отправить правку", self.width))
        return "\n".join(rows)
