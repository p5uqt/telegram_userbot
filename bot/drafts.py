"""Черновики на подтверждение (APPROVE) и undo."""
import re
import sys
import time

from telethon.tl.types import User

from . import commands, delivery, handlers, monitor, mymedia, responder
from .shared import (
    CONTROL_CONNS,
    _conn_send,
    client,
    last_incoming,
    notify,
    owner_hints,
    push_subscribers,
    spawn,
    tg,
)
from .store import chat_cfg, save_state, state

# ── черновики на подтверждение (APPROVE=1, approve <кто> on, set <кто> approve on) ────
# Ответ не уходит сам: карточка черновика приходит в «Избранное» (и в открытые ub). Решаешь ты:
# ok — отправить как есть, edit <текст> — отправить свой текст, no — не отправлять, redo — переписать.
# С телефона проще всего ответить (reply) на карточку: «+», «-», «redo …» или сразу свой текст.
# Черновики лежат в state.json и переживают перезапуск.
_DRAFT_OK = {"+", "ok", "ок", "да", "го", "отправь", "отправить", "👍", "yes", "y"}
_DRAFT_FORCE = {"ok!", "ок!", "+!"}
_DRAFT_NO = {"-", "no", "нет", "не надо", "отмена", "не отправляй", "cancel", "👎", "n"}


def find_draft(no: int | None = None, chat_id: int | None = None) -> dict | None:
    ds = state["drafts"]
    if no is not None:
        return next((d for d in ds if d["no"] == no), None)
    if chat_id is not None:
        d = next((d for d in reversed(ds) if d["chat_id"] == chat_id), None)
        return d
    return ds[-1] if ds else None


def draft_card(d: dict) -> str:
    no = d["no"]
    head = f"✋ черновик #{no} → {d['who']}" + (f"\n(по твоему указанию: «{d['hint']}»)" if d.get("hint") else "")
    parts = [head]
    if d.get("document_review"):
        parts.append("⚠️ Модель видела документы из чата. Проверь вложения перед отправкой. При правке уйдёт только текст.")
    if d.get("edit") or d["reply"]:
        parts.append(d.get("edit") or d["reply"])
    for a in d["acts"]:
        if a[0] == "media":
            parts.append(f"+ медиа: {a[1]}" + (f", текст к нему: «{d['caption']}»" if d.get("caption") else ""))
        else:
            parts.append(f"+ {'файл' if a[0] == 'send' else 'создать файл'}: {a[1]}")
    parts.append("Ответь на это сообщение: «+» — отправить, «-» — не отправлять, «redo [что иначе]» — "
                 "переписать, любой другой текст — отправить его вместо черновика.\n"
                 f"Или командой: ok {no} · no {no} · edit {no} <текст> · redo {no} [указание]")
    return "\n\n".join(parts)


def draft_short(d: dict) -> str:
    text = d.get("edit") or d["reply"] or d.get("caption") or ""
    if d.get("document_review"):
        text = "⚠️ Проверь вложения. При правке уйдёт только текст. " + text
    media = [a[1] for a in d["acts"]]
    age = int((time.time() - d["created"]) // 60)
    return (f"[{d.get('status', 'pending')}] #{d['no']} → {d['who']} ({age} мин назад): «{' '.join(text.split())[:120]}»"
            + (f" + {', '.join(media)}" if media else ""))


async def make_draft(chat_id: int, user: User, name: str, reply: str, acts: list, caption: str | None,
                     now_media: bool, anon: bool, english: bool, hint_text: str, *, latest_id: int | None = None,
                     document_review: bool = False) -> None:
    for old in [d for d in state["drafts"] if d["chat_id"] == chat_id and d.get("status", "pending") == "pending"]:
        await close_draft(old, f"заменён новым #{state.get('draft_seq', 0) + 1}")
    state["draft_seq"] = state.get("draft_seq", 0) + 1
    d = {"status": "pending", "no": state["draft_seq"], "chat_id": chat_id, "who": commands.who_name(user), "name": name,
         "reply": reply, "acts": [list(a) for a in acts], "caption": caption, "now_media": now_media,
         "anon": anon, "anon_partner": state.get("anon_partner") if anon else None, "english": english,
         "hint": hint_text, "created": time.time(), "latest_id": latest_id, "card": None}
    if document_review:
        d["document_review"] = True
    state["drafts"].append(d)
    save_state()
    try:  # всегда в «Избранное», даже при NOTIFY=off: без карточки черновик не одобрить с телефона
        d["card"] = (await tg(client.send_message("me", draft_card(d)[:4000], parse_mode=None, link_preview=False))).id
    except Exception as exc:  # noqa: BLE001
        print(f"[approve] не смог прислать черновик в «Избранное»: {exc}", file=sys.stderr)
    if d not in state["drafts"]:
        return
    save_state()
    print(f"[{name}] черновик #{d['no']} ждёт подтверждения: «{reply or caption or ''}»"
          + (f" + {', '.join(a[1] for a in acts)}" if acts else ""))
    for conn in CONTROL_CONNS:   # ub покажет строку text, бот управления — карточку card с кнопками
        _conn_send(conn, {"type": "msg", "kind": "draft", "no": d["no"], "card": draft_card(d),
                          "draft": {k: d.get(k) for k in ("who", "reply", "caption", "acts", "hint", "document_review")},
                          "text": f"✋ черновик {draft_short(d)}\n   ok {d['no']} · edit {d['no']} <текст> · "
                                  f"no {d['no']} · redo {d['no']} [указание]"})


async def close_draft(d: dict, status: str) -> None:
    """Убрать черновик из очереди и дописать в его карточку, чем всё кончилось."""
    if d in state["drafts"]:
        state["drafts"].remove(d)
        save_state()
    code = ("edited" if status.startswith("вместо") else "sent" if status.startswith("отправлен")
            else "replaced" if status.startswith("заменён") else "redo" if status.startswith("переписываю")
            else "cancelled")
    push_subscribers({"type": "msg", "kind": "draft_done", "no": d["no"], "status": status, "code": code, "text": ""})
    if d.get("card"):
        try:
            await tg(client.edit_message("me", d["card"], (draft_card(d).rsplit("\n\n", 1)[0]
                                                           + f"\n\n— {status}")[:4000], parse_mode=None, link_preview=False))
        except Exception as exc:  # noqa: BLE001
            print(f"[approve] карточку #{d['no']} не обновил: {exc}", file=sys.stderr)


async def drop_chat_drafts(chat_id: int, why: str) -> None:
    for d in [d for d in state["drafts"] if d["chat_id"] == chat_id]:
        print(f"[approve] черновик #{d['no']} для {d['who']} отменён: {why}")
        await close_draft(d, f"отменён: {why}")


def _send_error(d: dict, check_freshness: bool) -> str | None:
    if d not in state["drafts"] or d.get("status") == "sending":
        return "черновик уже обрабатывается или закрыт"
    if any(other["chat_id"] == d["chat_id"] and other.get("status") == "sending" for other in state["drafts"]):
        return "в этом чате уже отправляется другой черновик"
    if delivery.blocked(d["chat_id"]):
        return "отправка заблокирована"
    if d.get("status") == "failed" and check_freshness:
        return f"проверь чат на частичную отправку, затем ok! {d['no']}"
    return None


async def send_draft(d: dict, text: str | None = None, force: bool = False) -> str:
    """ok / edit: отправить черновик (или твой текст вместо него) — «как человек», с «печатает»."""
    check_freshness = text is None and not force
    if error := _send_error(d, check_freshness):
        return error
    if check_freshness:
        # После перезапуска last_incoming пуст даже для уже прочитанных новых сообщений.
        try:
            messages = await tg(client.get_messages(d["chat_id"], limit=1))
        except Exception as exc:
            return f"#{d['no']}: не удалось проверить чат ({exc}). Черновик не отправлен"
        # Пока ждали Telegram, другой клиент мог подтвердить или закрыть черновик.
        if error := _send_error(d, check_freshness):
            return error
        changed = last_incoming.get(d["chat_id"], 0) > d["created"]
        if messages:
            latest = messages[0]
            changed |= (latest.id > d["latest_id"] if d.get("latest_id") is not None
                        else latest.date.timestamp() > d["created"])
        if changed:
            return (f"#{d['no']}: в чате появились новые сообщения. "
                    f"Переписать: redo {d['no']}. Отправить всё равно: ok! {d['no']}")
    if d["anon"] and (not state.get("anon_active") or state.get("anon_partner") != d["anon_partner"]):
        await close_draft(d, "отменён: собеседник в анонимке уже сменился")
        return f"#{d['no']}: собеседник в анонимке уже сменился — черновик удалён"
    if text is not None:
        d["edit"] = text
    d["status"] = "sending"
    save_state()
    task = delivery.track(d["chat_id"], spawn(_send_draft(d, d.get("edit"))))

    def interrupted(done):
        if d in state["drafts"] and d.get("status") == "sending":
            d["status"] = "failed"
            save_state()
    task.add_done_callback(interrupted)
    return f"📤 #{d['no']} → {d['who']}: отправляю" + (" твой текст" if text is not None else "")


async def _send_draft(d: dict, text: str | None) -> None:
    chat_id = d["chat_id"]
    delivery.partner.set(d.get("anon_partner"))
    reply, caption = d["reply"], d.get("caption")
    acts = [tuple(a) for a in d["acts"]]
    if text is not None:
        if d.get("document_review"):
            # Правка текста не даёт согласия на действия из документа.
            reply, acts, caption = text, [], None
        elif reply or not any(a[0] == "media" for a in acts):
            reply = text
        else:
            caption = text   # черновик был «медиа + подпись» — правишь подпись
    # отправка идёт из команды, а не из ответа: виды медиа и язык чата выставляем сами,
    # иначе set <кто> media … не действует и медиа из черновика «не находится»
    cm = chat_cfg(chat_id).get("media")
    mymedia.CHAT_MEDIA.set(set(cm) if cm is not None else None)
    mymedia.MEDIA_LANG.set("en" if d["english"] else "ru")
    try:
        delivery.check(chat_id)
        await tg(client.send_read_acknowledge(chat_id))
        delivery.check(chat_id)
        sent = await responder.deliver_reply(chat_id, d["name"], reply, acts, caption, d["anon"], d["now_media"],
                            d["english"], raw=text is not None, strict=True)
        if not sent:
            raise RuntimeError("ничего не отправлено")
        monitor.event("draft_sent", chat_id)
        d["status"] = "sent"
        await close_draft(d, "отправлен" if text is None else "вместо него отправлен твой текст")
        if not d["anon"]:
            handlers.schedule_contact_sync(chat_id, delay=2)
    except Exception as exc:  # noqa: BLE001
        d["status"] = "failed"
        save_state()
        monitor.event("draft_failed", chat_id)
        print(f"[approve] черновик #{d['no']} не ушёл: {exc}", file=sys.stderr)
        await notify(f"⚠️ черновик #{d['no']} для {d['who']} не ушёл: {exc}", important=True)


async def redo_draft(d: dict, wish: str = "") -> str:
    """Переписать черновик: твоё пожелание (или «скажи иначе») становится указанием, как у tell."""
    try:
        user = await tg(client.get_entity(d["chat_id"]))
    except Exception as exc:  # noqa: BLE001
        return f"#{d['no']}: не нашёл собеседника ({exc})"
    if d not in state["drafts"] or d.get("status") == "sending":
        return "черновик уже обрабатывается или закрыт"
    await close_draft(d, "переписываю" + (f": {wish}" if wish else ""))
    old = d["reply"] or d.get("caption") or ""
    owner_hints[d["chat_id"]] = (wish or f"ответь ему иначе, другими словами, не так, как собирался: «{old}»",
                                 time.time())
    responder.kick_worker(d["chat_id"], user)
    return f"🔁 #{d['no']} → {d['who']}: переписываю, новый черновик придёт сюда же"


async def draft_command(cmd: str, args: list[str], current: User | None, line: str = "") -> str:
    """drafts / ok / ok! / no / edit / redo — из ub и «Избранного». line — вся строка команды
    (чтобы текст edit сохранил переносы строк)."""
    if cmd == "drafts":
        return ("черновики, ждущие тебя:\n" + "\n".join(draft_short(d) for d in state["drafts"])
                if state["drafts"] else "черновиков нет")
    no = int(args.pop(0).lstrip("#")) if args and args[0].lstrip("#").isdigit() else None
    d = find_draft(no, current.id if current else None)
    if not d:
        return f"нет черновика #{no}" if no else "черновиков нет"
    if d.get("status") == "sending":
        return "черновик уже отправляется, остановить — cancel <кто>"
    rest = commands.keep_newlines(line, " ".join(args).strip()) if line else " ".join(args).strip()
    if cmd in ("ok", "ok!"):
        return await send_draft(d, force=cmd == "ok!")
    if cmd == "no":
        await close_draft(d, "отменён тобой")
        return f"🗑 #{d['no']} → {d['who']}: не отправляю"
    if cmd == "edit":
        if not rest:
            return f"edit {d['no']} <текст> — какой текст отправить вместо черновика?"
        return await send_draft(d, text=rest)
    if cmd == "redo":
        return await redo_draft(d, rest)
    return "?"


async def draft_by_reply(d: dict, text: str) -> str:
    """Ты ответил (reply) на карточку черновика в «Избранном»."""
    if d.get("status") == "sending":
        return "черновик уже отправляется"
    low = text.strip().lower()
    if low in _DRAFT_OK:
        return await send_draft(d)
    if low in _DRAFT_FORCE:
        return await send_draft(d, force=True)
    if low in _DRAFT_NO:
        await close_draft(d, "отменён тобой")
        return f"🗑 #{d['no']}: не отправляю"
    m = re.match(r"(?:redo|заново|переделай|перепиши)\b[\s,:-]*(.*)", text.strip(), re.I | re.S)
    if m:
        return await redo_draft(d, m.group(1).strip())
    return await send_draft(d, text=text.strip())


# ── undo: удалить последний ответ бота ──────────────────────────────────────
def forget_bot_msgs(chat_id: int, ids: list[int]) -> None:
    gone = set(ids)
    cid = str(chat_id)
    state["bot_ids"][cid] = [x for x in state["bot_ids"].get(cid, []) if x not in gone]
    if set(state["last_reply"].get(cid, [])) & gone:
        state["last_reply"].pop(cid, None)
    sent = mymedia.media_sent_in(chat_id)
    for name, st in list(sent.items()):
        if st.startswith("sent:") and int(st.split(":", 1)[1]) in gone:
            sent.pop(name, None)   # медиа удалено — его можно будет отправить снова
    for k in [k for k in state.get("media_msgs", {}) if k.startswith(f"{chat_id}:")
              and int(k.split(":", 1)[1]) in gone]:
        state["media_msgs"].pop(k, None)
    save_state()
