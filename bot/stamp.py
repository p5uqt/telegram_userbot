"""Время в начале каждой строки лога. Без зависимостей: ставится до загрузки остального кода."""
import os
import re
import time

LOG_TIME_FMT = "%d.%m %H:%M:%S"


class Stamped:
    """Время в начале каждой строки лога: «11.11 20:07:49 [userbot] …»."""

    def __init__(self, stream):
        self._s, self._bol = stream, True

    def write(self, text: str) -> int:
        if os.getenv("PRIVATE_LOGS", "0") == "1" and text.strip():
            # Оставляем только имена известных подсистем, без идентификаторов и цитат.
            match = re.match(r"^\[(userbot|watchdog|memory|llm|media|медиа|voice|notify|audit|state|approve|ttl|anon|call|maintenance)\]", text)
            text = (match[0] if match else "[event]") + " …" + ("\n" if text.endswith("\n") else "")
        out = []
        for part in text.splitlines(keepends=True):
            if self._bol and part not in ("\n", ""):
                out.append(time.strftime(LOG_TIME_FMT) + " ")
            out.append(part)
            self._bol = part.endswith("\n")
        self._s.write("".join(out))
        return len(text)

    def __getattr__(self, name):  # flush, fileno, isatty, encoding… — как у настоящего потока
        return getattr(self._s, name)
