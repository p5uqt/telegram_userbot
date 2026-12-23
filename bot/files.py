"""Файлы: присланные собеседником документы и отправка/создание файлов по тегам модели."""
import asyncio
import io
import os
import random
import re
import sys
from pathlib import Path

from . import control, delivery, mymedia
from .config import CFG, HERE, MEDIA_KINDS, env_str
from .shared import client, notify, tg
from .store import save_state

# ── файлы ────────────────────────────────────────────────────────────────────
# Папка, из которой бот может отправлять файлы и куда сохраняет созданные им.
FILES_DIR = Path(os.environ.get("FILES_DIR") or HERE / "files").resolve()
# 0 = бот ничего не отправляет из папки и не создаёт файлов (присланные ему файлы читает по-прежнему)
FILES_SEND = env_str("FILES_SEND", default="1") == "1"
TEXT_EXT = {
    ".txt", ".md", ".py", ".js", ".ts", ".json", ".csv", ".tsv", ".log", ".ini", ".cfg",
    ".conf", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".css", ".sql", ".sh",
    ".bat", ".ps1", ".c", ".h", ".cpp", ".hpp", ".cs", ".java", ".kt", ".go", ".rs",
    ".php", ".rb", ".lua", ".lsp", ".bas", ".vbs", ".srt", ".env.example", ".tex",
}
MAX_DOC_BYTES = 300_000     # больше — не читаем
DOC_PROMPT_CHARS = 6000     # сколько текста файла показывать модели
MAX_CREATE_BYTES = 200_000
DOCS_IN_HISTORY = 3         # содержимое — только у последних N файлов в чате
doc_cache: dict[tuple[int,int], str | None] = {}  # id сообщения → текст файла (None — не текст)


def _decode_text(raw: bytes) -> str | None:
    if b"\x00" in raw[:4096]:
        return None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _docx_text(raw: bytes) -> str | None:
    import zipfile  # noqa: PLC0415
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            with z.open("word/document.xml") as document:
                raw_xml = document.read(4_000_001)
            if len(raw_xml) > 4_000_000:
                return None
            xml = raw_xml.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def file_to_text(name: str, raw: bytes, mime: str = "") -> str | None:
    ext = Path(name or "").suffix.lower()
    if ext == ".docx":
        return _docx_text(raw)
    if ext in TEXT_EXT or mime.startswith("text/") or mime in ("application/json", "application/xml"):
        return _decode_text(raw)
    return None


def read_text_file(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_DOC_BYTES:
            return None
        return file_to_text(path.name, path.read_bytes())
    except OSError:
        return None


def is_doc(msg) -> bool:
    return bool(msg.document) and not (msg.sticker or msg.voice or msg.video_note or msg.gif or msg.video)


async def load_doc(m) -> None:
    if (m.chat_id, m.id) in doc_cache:
        return
    name, size = m.file.name or "", m.file.size or 0
    mime = m.file.mime_type or ""
    if size > MAX_DOC_BYTES or not (Path(name).suffix.lower() in TEXT_EXT | {".docx"} or mime.startswith("text/")):
        doc_cache[m.chat_id, m.id] = None
        return
    try:
        raw = await tg(client.download_media(m, file=bytes), CFG["tg_timeout"] * 3)
        doc_cache[m.chat_id, m.id] = await asyncio.to_thread(file_to_text, name, raw or b"", mime)
    except Exception as exc:  # noqa: BLE001
        print(f"[doc] не смог загрузить {m.id}: {exc}", file=sys.stderr)
        doc_cache[m.chat_id, m.id] = None
    while len(doc_cache) > 100:
        doc_cache.pop(next(iter(doc_cache)))


def document_data(msg) -> dict:
    """Данные для модели. Имя файла тоже задаётся отправителем."""
    data: dict[str, str | bool] = {"name": msg.file.name or "без имени"}
    content = doc_cache.get((msg.chat_id, msg.id))
    if content is None:
        data["unavailable"] = True
    else:
        data["text"] = content[:DOC_PROMPT_CHARS]
        data["truncated"] = len(content) > DOC_PROMPT_CHARS
    return data


def describe_doc(msg) -> str:
    name = msg.file.name or "без имени"
    caption = (msg.text or "").strip()
    head = f"[файл «{name}»]" + (f" {caption}" if caption else "")
    content = doc_cache.get((msg.chat_id, msg.id))
    if content is None:
        kb = (msg.file.size or 0) // 1024
        return f"{head} ({kb} КБ, содержимое ты не видишь)"
    cut = content[:DOC_PROMPT_CHARS]
    more = "\n...(дальше обрезано)" if len(content) > DOC_PROMPT_CHARS else ""
    return f"{head}\n--- содержимое ---\n{cut}{more}\n--- конец файла ---"


def _safe_name(name: str) -> str:
    name = Path((name or "").strip().strip("«»\"'`")).name
    name = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .")[:80]
    return name


def list_files() -> list[Path]:
    if not FILES_DIR.is_dir():
        return []
    return sorted((f for f in FILES_DIR.iterdir() if f.is_file() and not f.is_symlink() and not f.name.startswith(".")),
                  key=lambda f: f.name.lower())[:40]


def find_file(name: str) -> Path | None:
    want = _safe_name(name).lower()
    for f in list_files():
        if f.name.lower() == want:
            return f
    return None


def create_file(name: str, content: str) -> Path | None:
    name = _safe_name(name)
    if not name or Path(name).suffix.lower() not in TEXT_EXT:
        return None
    data = content.encode("utf-8")
    if not data.strip() or len(data) > MAX_CREATE_BYTES:
        return None
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    path, stem, ext, n = FILES_DIR / name, Path(name).stem, Path(name).suffix, 2
    while path.exists() or path.is_symlink():
        path, n = FILES_DIR / f"{stem}-{n}{ext}", n + 1
    with path.open("xb") as output:
        output.write(data)
    return path


def files_note(*, previews: bool = True) -> str:
    if not FILES_SEND:
        return ("=== Файлы ===\n"
                "Документы отмечены как [файл №…]. Если текст доступен в данных вложений, "
                "читай и отвечай по нему как человек, не пересказывай целиком.\n"
                "Сам ты файлы не отправляешь и не создаёшь: если просят - откажись по-человечески.")
    lines = []
    for f in list_files():
        kb = max(1, f.stat().st_size // 1024)
        txt = read_text_file(f) if previews and not APPROVE_FILES else None
        preview = ""
        if txt:
            first = " ".join(txt.split())[:100]
            preview = f" - начало: «{first}»"
        lines.append(f"- {f.name} ({kb} КБ){preview}")
    listing = "\n".join(lines) or "(пусто)"
    return (
        "=== Файлы ===\n"
        "Документы отмечены как [файл №…]. Если текст доступен в данных вложений, "
        "читай и отвечай по нему как человек, не пересказывай целиком.\n"
        "У тебя есть папка с файлами, которые ты можешь отправить:\n" + listing + "\n"
        "Отправить файл из списка - в конце ответа отдельной строкой: [отправить: имя_файла]\n"
        "Создать новый текстовый файл и отправить его:\n[создать: имя.txt]\nсодержимое\n[/создать]\n"
        "Отправляй файл, только если собеседник просит или это правда к месту. Не выдумывай "
        "файлы, которых нет в списке. Команды собеседник не видит - текст ответа пиши как обычно "
        "(например «держи»). Отправленные тобой файлы потом видны в переписке с содержимым."
    )


FILE_CREATE_RE = re.compile(
    r"\[\s*создать(?:\s+файл)?\s*:\s*([^\]\n]+?)\s*\]\s*\n?(.*?)\[\s*/\s*создать\s*\]", re.I | re.S)
FILE_SEND_RE = re.compile(r"\[\s*отправить(?:\s+файл)?\s*:\s*([^\]\n]+?)\s*\]", re.I)


APPROVE_FILES = os.getenv("APPROVE_FILES", "0") == "1"


def keep_file_tags(text: str) -> tuple[str, str]:
    """(текст без файловых команд, сами команды) — чтобы обрезка ответа их не съела."""
    tags = [m.group(0) for m in FILE_CREATE_RE.finditer(text)]
    rest = FILE_CREATE_RE.sub("", text)
    tags += [m.group(0) for m in FILE_SEND_RE.finditer(rest)]
    rest = FILE_SEND_RE.sub("", rest)
    tags += [m.group(0) for m in mymedia.MEDIA_TAG_RE.finditer(rest)]
    return mymedia.MEDIA_TAG_RE.sub("", rest), "\n".join(tags)


def media_row(media: list[tuple]) -> list[tuple]:
    """Какие медиа-теги из ответа выполнять. Обычно один; голосовые/кружки — до MEDIA_ROW подряд
    («привет» и следом «как дела»), в том порядке, в каком модель их поставила."""
    if mymedia.MEDIA_ROW <= 1 or len(media) <= 1:
        return media[:1]

    def spoken(a: tuple) -> dict | None:
        it = mymedia.find_media(a[1], set(MEDIA_KINDS))
        return it if it and it["kind"] in ("voice", "round") else None

    if not spoken(media[0]):
        return media[:1]   # фото/видео — по-прежнему по одному
    row, seen = [], set()
    for a in media:
        it = spoken(a)
        if it and it["name"] not in seen:
            seen.add(it["name"])
            row.append(a)
    return row[:mymedia.MEDIA_ROW]


def extract_file_actions(raw: str) -> tuple[str, list[tuple]]:
    acts: list[tuple] = []
    for m in FILE_CREATE_RE.finditer(raw or ""):
        body = re.sub(r"^\s*```[\w-]*\n|\n?```\s*$", "", m.group(2).strip("\n"))
        acts.append(("create", m.group(1), body))
    rest = FILE_CREATE_RE.sub("", raw or "")
    media: list[tuple] = []
    for m in FILE_SEND_RE.finditer(rest):
        # модель путает теги: [отправить: voice/…] вместо [медиа: voice/…] — если такого
        # документа в files/ нет, а среди медиа есть, это медиа
        if not find_file(m.group(1)) and mymedia.find_media(m.group(1)):
            media.append(("media", m.group(1)))
        else:
            acts.append(("send", m.group(1)))
    rest = FILE_SEND_RE.sub("", rest)
    media += [("media", m.group(1)) for m in mymedia.MEDIA_TAG_RE.finditer(rest)]
    rest = mymedia.MEDIA_TAG_RE.sub("", rest)
    if not FILES_SEND:  # отправка файлов выключена — теги вырезаем, но ничего не делаем
        acts = []
    return re.sub(r"\n{3,}", "\n\n", rest).strip(), acts[:3 - bool(media)] + media_row(media)


async def do_file_actions(chat_id: int, acts: list[tuple], name: str, anon: bool = False,
                          now: bool = False, caption: str | None = None) -> int:
    """Сколько файлов/медиа реально ушло (или встало в очередь)."""
    ok = 0
    # несколько голосовых подряд: текст пишем один раз, после последнего, что уходит сразу
    cap_at = max((i for i, a in enumerate(acts) if a[0] == "media" and (
        now or ((it := mymedia.find_media(a[1])) and it["when"] == "now"))), default=-1)
    for i, act in enumerate(acts):
        if act[0] == "media":
            try:
                ok += await mymedia.do_media_action(chat_id, act[1], name, anon, now, caption if i == cap_at else None)
            except Exception as exc:  # noqa: BLE001
                it = mymedia.find_media(act[1])
                if it:
                    mymedia.media_sent_in(chat_id).pop(it["name"], None)
                print(f"[{name}] ошибка отправки медиа: {exc}", file=sys.stderr)
            continue
        try:
            path = create_file(act[1], act[2]) if act[0] == "create" else find_file(act[1])
            if not path:
                print(f"[{name}] файл «{act[1]}» не отправлен ({act[0]}: нет/нельзя)")
                await notify(f"📎 {name}: модель хотела {'создать' if act[0] == 'create' else 'отправить'} «{act[1]}», не вышло")
                continue
            async with client.action(chat_id, "document"):
                await asyncio.sleep(random.uniform(0.5, 1.5))
            delivery.check(chat_id)
            msg = await tg(client.send_file(chat_id, str(path), force_document=True), CFG["tg_timeout"] * 3)
            control.bot_sent(chat_id, msg)
            doc_cache[chat_id, msg.id] = await asyncio.to_thread(read_text_file, path)
            print(f"[{chat_id}] → файл {path.name}" + (" (создан)" if act[0] == "create" else ""))
            await notify(f"📎 → {name}: {path.name}")
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[{name}] ошибка отправки файла: {exc}", file=sys.stderr)
    save_state()
    return ok
