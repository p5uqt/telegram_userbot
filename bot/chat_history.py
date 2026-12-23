"""История чата для модели (collect_history)."""
import re
import sys
import time

from . import files, mymedia, prompt, recognize, talk
from .config import ANON_NAME, CFG
from .shared import client, tg, tg_iter
from .store import is_bot_msg, state

REPLY_RE = re.compile(r"\[в ответ на твоё сообщение «([^\n]*?)»\] [^\n]*\Z")


def reply_prefix(m, by_id: dict) -> str:
    """«[в ответ на твоё сообщение «…»] » — если сообщение отправлено как ответ на другое."""
    rid = m.reply_to_msg_id
    if not rid:
        return ""
    # если человек выделил и процитировал кусок — берём именно его
    quote = (getattr(m.reply_to, "quote_text", None) or "").strip()
    target = by_id.get(rid)
    if not quote and target is not None:
        quote = recognize.PHOTO_TAG_RE.sub(recognize.media_plain, recognize.describe(target, include_document=False))
    quote = " ".join(quote.split())
    if not quote:
        return ""
    if len(quote) > 120:
        quote = quote[:120] + "…"
    if target is None:
        whose = "сообщение"
    elif m.out:
        whose = "своё сообщение" if target.out else "его сообщение"
    else:
        whose = "твоё сообщение" if target.out else "своё сообщение"
    return f"[в ответ на {whose} «{quote}»] "


async def collect_history(chat_id: int, name: str, *, snapshot=None, documents: list[dict] | None = None):
    """Returns (lines, manual_recent, last_text, last_manual_ts).

    documents collects untrusted attachment data separately from chat lines.

    manual_recent=True if you wrote yourself lately; last_text is the newest message
    from the stranger ("" if it was a sticker/media-only message).
    """
    lines, manual_recent, last_text, last_manual_ts = [], False, "", 0.0
    anon = name == ANON_NAME
    takeover = CFG["anon_takeover_min"] if anon else CFG["takeover_min"]
    cutoff = time.time() - takeover * 60
    limit = CFG["anon_history"] if anon else CFG["history"]
    msgs = await tg_iter(client.iter_messages(chat_id, limit=limit))
    floor_id = (state.get("anon_partner") or 0) if anon else state.get("memory_floor", {}).get(str(chat_id), 0)
    msgs = [m for m in msgs if m.id > floor_id]
    if snapshot is not None:
        snapshot[:] = msgs
    if documents is not None:
        documents.clear()  # повторный сбор после паузы
    docs = [m for m in msgs if files.is_doc(m)][:files.DOCS_IN_HISTORY]
    doc_ids = {m.id for m in docs}
    for m in docs:
        await files.load_doc(m)
    for m in [m for m in msgs if (m.voice or m.video_note or m.video) and not m.out and m.id > floor_id][:5]:
        await recognize.load_voice(m)
    # «ответ на сообщение» (свайп/кнопка «Ответить»): цитируем, на что именно ответили,
    # иначе модель видит только «да» / «это» и не понимает, к чему это относится
    by_id = {m.id: m for m in msgs}
    missing = list({m.reply_to_msg_id for m in msgs
                    if m.reply_to_msg_id and m.reply_to_msg_id > floor_id and m.reply_to_msg_id not in by_id})
    if missing:
        try:
            for r in await tg(client.get_messages(chat_id, ids=missing)):
                if r:
                    by_id[r.id] = r
        except Exception as exc:  # noqa: BLE001
            print(f"[reply] не смог загрузить цитируемые сообщения: {exc}", file=sys.stderr)
    for m in reversed(msgs):
        if anon and (m.id <= (state.get("anon_partner") or 0) or (not m.out and talk.is_anon_system(m))):
            continue  # only the current stranger, no bot service messages
        body = (m.out and mymedia.media_history_label(chat_id, m.id)) or recognize.describe(m, include_document=False)
        # Текст и имя файла не должны влиять на распознавание просьб, язык или системные подсказки.
        if documents is not None and m.id in doc_ids:
            documents.append(files.document_data(m))
            body = body.replace("[файл]", f"[файл №{len(documents)}]", 1)
        if m.out and m.voice and recognize.voice_text(m) and not mymedia.media_history_label(chat_id, m.id):
            body = recognize.voice_text(m)  # своё голосовое: только слова, иначе модель копирует «[голосовое, 0:06]»
        if not body or (anon and m.out and body.startswith("/")):
            continue
        if not floor_id or (m.reply_to_msg_id or 0) > floor_id:
            body = reply_prefix(m, by_id) + body
        if m.out:
            mine = is_bot_msg(chat_id, m.id)
            if not mine:
                last_manual_ts = max(last_manual_ts, m.date.timestamp())
                if m.date.timestamp() > cutoff:
                    manual_recent = True
            who = "Я"
        else:
            who = name
            last_text = (m.text or "").strip()  # "" for stickers/media-only
        stamp = m.date.astimezone().strftime("%d.%m %H:%M")
        lines.append(f"[{stamp}] {who}: {body}")
    if prompt.vision_on():
        floor = (state.get("anon_partner") or 0) if anon else 0  # только текущий собеседник
        visual = [m for m in msgs if (m.photo or m.sticker or m.gif or m.video or m.video_note)
                  and not m.out and m.id > floor]  # новые первыми
        # одноразовые смотрим всегда (потом их уже не будет), остальное — последние MAX_PHOTOS
        for m in {x.id: x for x in visual[:recognize.MAX_PHOTOS] + [x for x in visual if recognize.is_ttl(x)]}.values():
            if m.photo:
                await recognize.load_photo(m)
            elif (m.video or m.video_note) and not m.gif:
                await recognize.load_video(m)
            else:
                await recognize.load_media_frame(m)
            if recognize.is_ttl(m) and (chat_id, m.id) in recognize.photo_cache:
                recognize.ttl_loaded[chat_id, m.id] = chat_id
    return lines, manual_recent, last_text, last_manual_ts
