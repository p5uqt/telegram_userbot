"""Запросы к модели (OpenAI-совместимый API / Ollama) и общая очередь к ней."""
import asyncio
import fcntl
import json
import re
import time
import urllib.request
from contextvars import ContextVar

import accounts

from . import files, monitor, privacy
from .config import CFG, env_float, env_str

THINK_RE = re.compile(r"<think>.*?</think>", re.S)


# ── очередь к модели: общая для всех аккаунтов (все процессы userbot) ────────
# Локальная модель тянет ограниченное число запросов разом; когда несколько аккаунтов
# хотят ответить одновременно, лишние ждут свободного слота (файловые блокировки в
# корневом state/, поэтому очередь общая между процессами). LLM_PARALLEL=0 — без очереди.
LLM_SLOTS = max(0, int(env_float("LLM_PARALLEL", 1)))
LLM_QUEUE = {"waiting": 0}
_SLOT_DIR = accounts.state_dir(accounts.MAIN) / "llm_slots"


background = ContextVar("background", default=False)
current_uid = ContextVar("current_uid", default=None)
_foreground = 0
_summary_slot = asyncio.Semaphore(1)
FALLBACK = env_str("LLM_FALLBACK_MODEL")
MAX_CALLS = max(1, int(env_float("LLM_MAX_CALLS", 3)))
BUDGET = max(1, env_float("LLM_REPLY_SECONDS", 120))
generating = set()


async def llm_thread(fn, *args):
    global _foreground
    if background.get():
        async with _summary_slot:
            return await _slot(fn, *args)
    _foreground += 1
    try:
        return await _slot(fn, *args)
    finally:
        _foreground -= 1


async def _slot(fn, *args):
    """fn(*args) в потоке, но только когда свободен слот модели. Ожидание — асинхронное,
    поэтому отменённый ответ (собеседник ушёл, /next) просто выходит из очереди."""
    while background.get() and _foreground:
        await asyncio.sleep(0.2)
    if not LLM_SLOTS:
        return await asyncio.to_thread(fn, *args)
    _SLOT_DIR.mkdir(parents=True, exist_ok=True)
    fh, waited, t0 = None, False, time.monotonic()
    try:
        while fh is None:
            if background.get() and _foreground:
                await asyncio.sleep(0.2)
                continue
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


def _ollama_call(messages: list[dict], model=None) -> str:
    payload = json.dumps({
        "model": model or CFG["ollama_model"],
        "messages": privacy.sanitize(messages),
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
    tokens = (data.get("usage") or {}).get("total_tokens") or (
        (data.get("prompt_eval_count") or 0) + (data.get("eval_count") or 0))
    if tokens:
        monitor.event("usage", current_uid.get(), tokens=tokens)
    if data.get("error"):
        raise RuntimeError(f"ollama: {data['error']}")
    return str((data.get("message") or {}).get("content") or "")


async def run_ollama(messages: list[dict], model=None) -> str:
    raw = await llm_thread(_ollama_call, messages, model)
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


def _openai_call(messages: list[dict], max_tokens: int | None = None, model=None) -> str:
    """POST {LLM_URL}/chat/completions — llama.cpp, Ollama /v1, LM Studio, vLLM,
    OpenRouter, DeepSeek, OpenAI и любой другой OpenAI-совместимый сервер."""
    think = CFG["llm_think"]
    body: dict = {
        "model": model or CFG["llm_model"],
        "messages": privacy.sanitize(messages),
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
    tokens = (data.get("usage") or {}).get("total_tokens") or (
        (data.get("prompt_eval_count") or 0) + (data.get("eval_count") or 0))
    if tokens:
        monitor.event("usage", current_uid.get(), tokens=tokens)
    if data.get("error"):
        raise RuntimeError(f"LLM: {data['error']}")
    choices = data.get("choices") or [{}]
    return str((choices[0].get("message") or {}).get("content") or "")


async def run_openai(messages: list[dict], model=None) -> str:
    raw = await llm_thread(_openai_call, messages, None, model)
    text = THINK_RE.sub("", raw).strip()
    if text.startswith("["):
        return text
    # модель иногда пишет диалог за обе стороны абзацами — берём только первую реплику
    text, tags = files.keep_file_tags(text)
    first = re.split(r"\n\s*\n", text.strip(), maxsplit=1)[0].strip()
    return (first + "\n" + tags).strip()


ENGINES = ("openai", "llamacpp", "ollama")


async def run_model(messages: list[dict]) -> str:
    if CFG["engine"] not in ENGINES:
        raise RuntimeError("неизвестный ENGINE")
    fn = run_ollama if CFG["engine"] == "ollama" else run_openai
    started = time.monotonic()
    try:
        try:
            text = await fn(messages)
        except PermissionError:
            raise
        except (OSError, RuntimeError):
            if not FALLBACK:
                raise
            monitor.event("fallback", current_uid.get())
            text = await fn(messages, FALLBACK)
    except Exception:
        monitor.last_model = "ошибка последнего запроса"
        monitor.event("model_error", current_uid.get())
        raise
    monitor.last_model = "успешно " + time.strftime("%H:%M:%S")
    monitor.event("generation", current_uid.get(), time.monotonic() - started)
    return text


class ReplyBudget:
    def __init__(self, uid):
        self.uid = uid
        self.remaining = BUDGET
        self.calls = 0

    async def generate(self, messages):
        if self.calls >= MAX_CALLS or self.remaining <= 0:
            return ""
        if self.calls:
            monitor.event("retry", self.uid)
        self.calls += 1
        started = time.monotonic()
        current_uid.set(self.uid)
        task = asyncio.current_task()
        generating.add(task)
        try:
            async with asyncio.timeout(self.remaining):
                return await run_model(messages)
        except TimeoutError:
            monitor.event("timeout", self.uid)
            if self.calls == 1:
                raise RuntimeError("истёк бюджет времени модели") from None
            return ""
        finally:
            generating.discard(task)
            self.remaining -= time.monotonic() - started
