#!/usr/bin/env python3
"""
Telegram userbot: replies in private chats on your behalf with an LLM.

Engines: any OpenAI-compatible API (llama.cpp, Ollama /v1, LM Studio, vLLM,
OpenRouter, DeepSeek, OpenAI...) or the native Ollama API.

- Answers only whitelisted chats (and optionally non-contacts), or only one
  anonymous-chat bot (ANON_BOT) with auto /search and /next.
- Human-like timing: reading delay, waits until the person stops typing,
  "typing..." status proportional to length, splits replies into short messages.
- Steps aside when you write in the chat yourself.
- Optional vision: photos are passed to the model (LLM_VISION=1).

Control: the `ub` console (./ub, talks to the bot over state/control.sock) —
status | pause | resume | mute | tell | note | restart ... (`help` lists everything).

The code itself lives in the bot/ package (see bot/__init__.py); this file only starts it.
"""
import sys

if __name__ == "__main__":   # только сам бот; login.py и прочие импортируют его без меток
    from bot.stamp import Stamped
    sys.stdout, sys.stderr = Stamped(sys.stdout), Stamped(sys.stderr)

# login.py, qr_login.py, inspect_anon.py берут это отсюда
from bot.config import ACCOUNT, CFG, STATE_DIR  # noqa: E402, F401
from bot.store import state  # noqa: E402, F401
from bot.talk import is_anon_system  # noqa: E402, F401

if __name__ == "__main__":
    import asyncio

    from bot.app import main
    asyncio.run(main())
