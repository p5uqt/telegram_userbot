"""Запросы к модели (OpenAI-совместимый API / Ollama) и общая очередь к ней."""
import asyncio
import fcntl
import json
import re
import time
import urllib.request

import accounts

from .config import CFG, env_float
from . import files


THINK_RE = re.compile(r"<think>.*?</think>", re.S)


# ── очередь к модели: общая для всех аккаунтов (все процессы userbot) ────────
# Локальная модель тянет ограниченное число запросов разом; когда несколько аккаунтов
# хотят ответить одновременно, лишние ждут свободного слота (файловые блокировки в
# корневом state/, поэтому очередь общая между процессами). LLM_PARALLEL=0 — без очереди.
LLM_SLOTS = max(0, int(env_float("LLM_PARALLEL", 1)))
LLM_QUEUE = {"waiting": 0}
_SLOT_DIR = accounts.state_dir(accounts.MAIN) / "llm_slots"


async def llm_thread(fn, *args):
    """fn(*args) в потоке, но только когда свободен слот модели. Ожидание — асинхронное,
    поэтому отменённый ответ (собеседник ушёл, /next) просто выходит из очереди."""
    if not LLM_SLOTS:
        return await asyncio.to_thread(fn, *args)
    _SLOT_DIR.mkdir(parents=True, exist_ok=True)
    fh, waited, t0 = None, False, time.monotonic()
    try:
        while fh is None:
            for i in range(LLM_SLOTS):
                f = open(_SLOT_DIR / f"slot{i}.lock", "w")
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fh = f
                    break
                except OSError:
                    f.close()
            if fh is None:
                if not waited:
                    waited = True
                    LLM_QUEUE["waiting"] += 1
                    print("[llm] модель занята другим ответом — жду в очереди")
                await asyncio.sleep(0.5)
        if waited:
            print(f"[llm] очередь подошла через {time.monotonic() - t0:.0f} с")
            LLM_QUEUE["waiting"] -= 1
            waited = False
        slot, fh = fh, None   # дальше слот отпускает сам поток: даже если ответ отменят,
                              # запрос к модели досчитается, и до того слот занят честно

        def run():
            try:
                return fn(*args)
            finally:
                slot.close()   # закрытие снимает flock
        return await asyncio.to_thread(run)
    finally:
        if waited:
            LLM_QUEUE["waiting"] -= 1
        if fh is not None:
            fh.close()


def _ollama_call(messages: list[dict]) -> str:
    payload = json.dumps({
        "model": CFG["ollama_model"],
        "messages": messages,
        "stream": False,
        "think": CFG["ollama_think"],
        "options": {
            "temperature": CFG["ollama_temp"],
            "top_p": 0.9,
            "num_ctx": CFG["ollama_ctx"],
            # без штрафа за повтор 8B зацикливается; выше ~1.2 — коверкает слова
            "repeat_penalty": 1.15,
            "repeat_last_n": 128,
            # при think=True размышления сами съедают сотни токенов — если бюджета
            # на ответ не останется, content приходит ПУСТЫМ; поэтому даём с запасом
            "num_predict": 512 if CFG["ollama_think"] else 200,
        },
    }).encode()
    req = urllib.request.Request(
        CFG["ollama_url"] + "/api/chat",
        data=payload, headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=CFG["timeout"]) as resp:
        data = json.loads(resp.read().decode(errors="replace"))
    if data.get("error"):
        raise RuntimeError(f"ollama: {data['error']}")
    return str((data.get("message") or {}).get("content") or "")


async def run_ollama(messages: list[dict]) -> str:
    raw = await llm_thread(_ollama_call, messages)
    # на случай, если модель всё же выдала рассуждения инлайном
    text = THINK_RE.sub("", raw).strip()
    # служебные маркеры ([SKIP]/[ESCALATE]) отдаём как есть
    if text.startswith("["):
        return text
    # слабая 8B на пустой истории любит сочинять диалог за обе стороны и
    # выдавать его несколькими абзацами — берём только ПЕРВУЮ реплику
    text, tags = files.keep_file_tags(text)
    first = re.split(r"\n\s*\n", text.strip(), maxsplit=1)[0].strip()
    return (first + "\n" + tags).strip()


def _openai_call(messages: list[dict], max_tokens: int | None = None) -> str:
    """POST {LLM_URL}/chat/completions — llama.cpp, Ollama /v1, LM Studio, vLLM,
    OpenRouter, DeepSeek, OpenAI и любой другой OpenAI-совместимый сервер."""
    think = CFG["llm_think"]
    body: dict = {
        "model": CFG["llm_model"],
        "messages": messages,
        "stream": False,
        "temperature": CFG["llm_temp"],
        "max_tokens": 2048 if think else (max_tokens or CFG["llm_max_tokens"]),
    }
    if CFG["engine"] == "llamacpp":
        # параметры llama-server (облачные API на них ругаются — шлём только сюда).
        body["chat_template_kwargs"] = {"enable_thinking": think}
        if "qwen" in CFG["llm_model"].lower():
            # рекомендации Qwen: без размышлений top_p 0.8, с размышлениями 0.95
            body.update({
                "top_p": 0.95 if think else 0.8,
                "top_k": 20,
                "min_p": 0.0,
                "presence_penalty": 0.5,
            })
        # для остальных моделей (Gemma и т.д.) top_k/top_p/min_p/DRY берутся из
        # настроек самого llama-server (run-server.sh)
    headers = {"Content-Type": "application/json"}
    if CFG["llm_key"]:
        headers["Authorization"] = f"Bearer {CFG['llm_key']}"
    req = urllib.request.Request(
        CFG["llm_url"] + "/chat/completions",
        data=json.dumps(body).encode(), headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=CFG["timeout"]) as resp:
            data = json.loads(resp.read().decode(errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from None
    if data.get("error"):
        raise RuntimeError(f"LLM: {data['error']}")
    choices = data.get("choices") or [{}]
    return str((choices[0].get("message") or {}).get("content") or "")


async def run_openai(messages: list[dict]) -> str:
    raw = await llm_thread(_openai_call, messages)
    text = THINK_RE.sub("", raw).strip()
    if text.startswith("["):
        return text
    # модель иногда пишет диалог за обе стороны абзацами — берём только первую реплику
    text, tags = files.keep_file_tags(text)
    first = re.split(r"\n\s*\n", text.strip(), maxsplit=1)[0].strip()
    return (first + "\n" + tags).strip()


ENGINES = ("openai", "llamacpp", "ollama")


async def run_model(messages: list[dict]) -> str:
    """Один ответ модели по ролям system/user/assistant (ENGINE из .env)."""
    if CFG["engine"] in ("openai", "llamacpp"):
        return await run_openai(messages)
    if CFG["engine"] == "ollama":
        return await run_ollama(messages)
    raise RuntimeError(f"неизвестный ENGINE={CFG['engine']!r}: {' | '.join(ENGINES)}")
