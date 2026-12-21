"""./ub test — диалог с персоной без Telegram и без сохранения переписки."""

import asyncio
import tempfile
import time
from pathlib import Path

from . import config
from .terminal_ui import clean

HELP = "/reset — начать заново · /help — подсказка · /exit или Ctrl+D — выйти"
PEER = "Собеседник"


def line(who: str, text: str) -> str:
    return f"[{time.strftime('%d.%m %H:%M')}] {who}: {text}"


async def reply(history: list[str], text: str) -> str:
    from . import llm, postprocess, prompt

    # Оставляем целые пары реплик и место для нового сообщения.
    keep = 2 * (max(0, config.CFG["history"] - 1) // 2)
    turns = (history[-keep:] if keep else []) + [line(PEER, text)]
    messages = prompt.build_messages(PEER, turns, text_only=True)
    raw = await llm.ReplyBudget(None).generate(messages)
    answer = clean(postprocess.humanize(raw)).strip()
    if not answer:
        raise RuntimeError("модель не вернула текст")
    history[:] = turns + [line("Я", answer)]
    return answer


async def chat() -> None:
    cfg = config.CFG
    model = cfg["ollama_model" if cfg["engine"] == "ollama" else "llm_model"]
    name = clean(config.P["name"])
    print(f"Чат без Telegram · {name} · {cfg['engine']} / {clean(model)}")
    print("История хранится только до выхода. Сообщения и персона передаются настроенной модели.")
    print(HELP)
    history = []
    while True:
        try:
            text = input("Вы > ").strip()
        except EOFError:
            print()
            return
        if not text:
            continue
        if text.lower() in ("/exit", "/quit"):
            return
        if text.lower() == "/reset":
            history.clear()
            print("История очищена.")
            continue
        if text.lower() == "/help":
            print(HELP)
            continue
        try:
            answer = await reply(history, text)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Ошибка модели: {clean(exc)}. Проверь настройки в .env и доступность сервера.")
            continue
        print(f"{name} > {answer}")


def main() -> None:
    # Модули бота загружают состояние при импорте. Изолируем их до первого запроса.
    with tempfile.TemporaryDirectory(prefix="ub-test-") as directory:
        config.STATE_DIR = Path(directory)
        try:
            asyncio.run(chat())
        except KeyboardInterrupt:
            print()
