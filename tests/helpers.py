import contextlib
import random

from bot.config import CFG


@contextlib.contextmanager
def cfg(**values):
    """Временно поменять CFG (настройки из .env у всех разные — тесты от них не зависят)."""
    old = {k: CFG[k] for k in values}
    CFG.update(values)
    try:
        yield
    finally:
        CFG.update(old)


def seeded(n: int = 1):
    random.seed(n)
