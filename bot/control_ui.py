"""Тексты и представление бота управления."""
import html
import inspect
import re

from telethon import Button

CHUNK = 3900
LANGS = ("en", "ru")
# ── тексты интерфейса ────────────────────────────────────────────────────────
T = {
    "en": {
        "kb_status": "📊 Status", "kb_chats": "💬 Chats", "kb_drafts": "✋ Drafts", "kb_menu": "☰ Menu",
        "start": "👋 Userbot control bot. The buttons below are the main thing; any ub command can also be "
                 "typed as text (help lists them).",
        "help": (
            "Userbot control bot.\n\n"
            "Buttons below: 📊 Status · 💬 Chats (tap a person for a card with actions) · ✋ Drafts · ☰ Menu.\n"
            "Language: 🌐 in the menu or /language.\n\n"
            "Any ub command can be typed as text (without the dot and .ub), e.g.:\n"
            "  status · chats · open 3 · close · history @masha 30\n"
            "  tell @masha ask about the exam — an instruction the bot follows in its own words\n"
            "  write @masha hi, it's me — a message from you as is\n"
            "  note @masha her name is Anna — fix what the bot remembers about her\n"
            "  undo · drafts · ok 12 · edit 12 <text> · no 12 · redo 12\n"
            "  approve @masha on · set @masha delay 5-20 · allow @x · deny @x · mute @x\n"
            "  health · stats · audit · queue · panic · simulate on/off · cancel @x\n"
            "  pause · resume · restart · reset · sync @x\n"
            "Bot's own commands:\n"
            "  accounts · use <name> · all <command> · language\n"
            "  logs — log screen (filters, ▶️ live) · logs live — straight to live · logs 100 — as text\n\n"
            "open <who> — that chat's conversation arrives here live; close — stop.\n"
            "Drafts come with buttons; reply to a draft card with your text to send it instead.\n"
            "Note: the output of typed commands comes from the userbot and is in Russian."),
        "running": "▶️ running", "paused": "⏸ <b>paused</b>", "asleep": "🌙 asleep until {t}",
        "thinking": "💭 thinking: {n}", "drafts_wait": "✋ waiting for approval: <b>{n}</b>",
        "approve_all": "✋ reply approval: on for everyone", "sleep": "🌙 sleep: {s}",
        "anon": "🎭 anonymous chat: @{a}",
        "b_status": "📊 Status", "b_chats": "💬 Chats", "b_drafts": "✋ Drafts", "b_drafts_n": "✋ Drafts ({n})",
        "b_pause": "⏸ Pause", "b_resume": "▶️ Resume", "b_log": "📜 Log", "b_help": "❓ Help",
        "b_accounts": "👥 Accounts", "b_refresh": "🔄 Refresh", "b_menu": "⬅️ Menu", "b_lang": "🌐 Language",
        "b_back_chats": "⬅️ Chats", "b_back_chat": "⬅️ To chat", "b_cancel": "Cancel",
        "s_account": "account", "s_persona": "persona", "s_model": "model", "s_free": "free",
        "s_queue": "queue: {n}", "s_noqueue": "no queue", "s_whitelist": "whitelist",
        "s_noncontacts": "non-contacts", "s_yes": "yes", "s_no": "no", "s_anon": "anonymous chat",
        "s_muted": "muted", "s_hints": "instructions", "s_sleep": "sleep", "s_off": "off",
        "s_asleep": "{span}, asleep until {t}", "s_approve": "approval", "s_all": "everyone",
        "s_chats": "chats: {c}", "s_chatcfg": "per-chat settings", "s_notify": "notifications",
        "s_media": "own media", "s_media_ask": "only when asked", "s_media_queue": "delayed: {n}",
        "s_calls": "calls", "s_thinking": "thinking now",
        "chats_title": "💬 <b>Chats</b>  ·  {p}/{n}",
        "chats_legend": "<i>✋ draft · 📝 instruction · 💭 thinking · 🔇 muted · (n) unread</i>",
        "c_anon": "🎭 anonymous chat",
        "c_not_allowed": "⛔ the bot doesn't reply to them (not whitelisted / deny / mute)",
        "c_muted": "🔇 muted", "c_thinking": "💭 the bot is thinking about a reply",
        "c_draft": "✋ draft #{n} is waiting", "c_hint": "📝 instruction: «{h}»",
        "c_approve": "✋ approval: {v}", "c_as_all": " (same as everyone)", "on": "on", "off": "off",
        "c_night": "🌙 at night: {v}", "c_night_reply": "replies", "c_night_sleep": "sleeps, like everyone",
        "c_settings": "⚙️ {s}", "c_watching": "👁 the conversation arrives here live",
        "c_undo_q": "🗑 <b>Delete the bot's last reply for both sides?</b>",
        "b_hist": "📜 History", "b_watch": "👁 Live", "b_unwatch": "🙈 Stop watching", "b_tell": "💡 Instruction",
        "b_write": "✍️ Write", "b_memory": "🧠 Memory", "b_undo": "🗑 Delete reply", "b_mute": "🔇 Mute",
        "b_unmute": "🔈 Unmute", "b_appr_on": "✋ Approval: on", "b_appr_off": "✋ Approval: off",
        "b_night_reply": "☀️ Reply at night", "b_night_sleep": "🌙 Sleep at night", "b_yes_delete": "🗑 Yes, delete",
        "b_send_n": "✅ Send #{n}", "b_dont_send": "❌ Don't send",
        "d_title": "✋ <b>Drafts</b>", "d_none": "✋ <b>No drafts</b>", "d_item": "<b>#{no}</b> → {who} · {age} min",
        "d_legend": "<i>✅ send · 🔁 rewrite · ❌ don't send. Your own text — reply to the draft card or "
                    "edit N text</i>",
        "card_head": "✋ draft #{no} → {who}", "card_hint": "(on your instruction: «{h}»)",
        "card_media": "+ media: {m}", "card_cap": ", text with it: «{c}»", "card_file": "+ file: {f}",
        "card_create": "+ create file: {f}",
        "card_help": "Reply to this message with your own text to send it instead. Also: + send · - drop · "
                     "redo [what to change]",
        "b_card_send": "✅ Send", "b_card_redo": "🔁 Rewrite", "b_card_no": "❌ Don't send",
        "done_sent": "✅ sent", "done_edited": "✏️ your text was sent instead",
        "done_replaced": "🔁 replaced by a newer draft", "done_redo": "🔁 rewriting — a new draft will come",
        "done_cancelled": "❌ not sent",
        "a_title": "👥 <b>Accounts</b>", "a_legend": "<i>● running · ○ not running · ✓ selected</i>",
        "p_tell": "💡 Write an instruction for <b>{name}</b> — the bot will follow it in its own words, as if it "
                  "decided itself (a topic, a question, «send a cat photo»).",
        "p_write": "✍️ Write a message for <b>{name}</b> — it goes <b>from you as is</b>, and the bot steps aside "
                   "in this chat for TAKEOVER_MINUTES.",
        "p_note": "🧠 What to remember or fix about <b>{name}</b>? E.g. «her name is Anna, not Masha» or «forget "
                  "about work». Nothing is sent to them.",
        "p_next": "<i>Your next message is the text. Changed your mind — «Cancel».</i>",
        "t_cancelled": "cancelled", "t_nothing": "nothing to cancel", "t_account": "account {a}",
        "t_account_down": "account {a} (not running now — will connect when it's up)",
        "t_watch": "👁 watching live", "t_unwatch": "🙈 stopped watching", "t_muted": "🔇 muted",
        "t_unmuted": "🔈 unmuted", "t_appr_on": "✋ approval on", "t_appr_off": "✋ approval off",
        "t_night_reply": "☀️ will reply at night", "t_night_sleep": "🌙 will sleep at night",
        "t_deleted": "🗑 deleted for both sides", "t_paused": "⏸ auto-replies paused",
        "t_resumed": "▶️ auto-replies on", "t_sending": "📤 sending", "t_dropped": "🗑 won't send",
        "t_redo": "🔁 rewriting — a new draft will come",
        "t_tell_ok": "📝 instruction for {name} saved — the bot will follow it",
        "t_write_ok": "✎ sent from you to {name}", "t_note_ok": "🧠 memory about {name} updated",
        "t_force": "they wrote more after this draft — the bot is preparing a new one. Send this anyway: ok! {n}",
        "use_usage": "use <name> — accounts shows the list", "no_account": "no account «{a}» — accounts",
        "all_usage": "all <command>, e.g. all pause", "none_running": "no account is running",
        "no_log": "no log ({f}) — the bot wasn't started with ./run.sh? (under systemd — journalctl)",
        "log_head": "── log {a}, last lines: {n} ──",
        "not_needed": "not needed in the bot: just close the chat. To stop auto-replies — pause",
        "not_running": "{a} is not running",
        "conn_lost": "{a}: connection dropped (restarting?) — try again in a couple of seconds",
        "no_answer": "{a} didn't answer in {t} s",
        "unavailable": "{a} is unavailable now (not running or restarting)", "conn_error": "{a}: connection error ({e})",
        "restarting": "restarting — reconnecting…", "back_online": "back online", "chat_open": ", chat {c} is open",
        "lang_set": "🌐 Language: English",
        "log_title": "📜 <b>Log {a}</b>", "log_empty": "(nothing here yet)",
        "f_all": "all", "f_chat": "chats", "f_err": "errors",
        "b_live": "▶️ Live", "b_stop": "⏸ Stop",
        "live_on": "🟢 live · updates every {s} s · auto-stop in {m} min",
        "live_off": "⏹ stopped", "live_timeout": "⏹ stopped after {m} min — ▶️ to continue",
        "t_live_on": "🟢 live log on", "t_live_off": "⏹ live log stopped",
    },
    "ru": {
        "kb_status": "📊 Статус", "kb_chats": "💬 Чаты", "kb_drafts": "✋ Черновики", "kb_menu": "☰ Меню",
        "start": "👋 Бот управления userbot. Кнопки внизу — главное; любые команды ub можно писать текстом "
                 "(help — все).",
        "help": (
            "Бот управления userbot.\n\n"
            "Кнопки внизу: 📊 Статус · 💬 Чаты (нажми человека — карточка с действиями) · ✋ Черновики · ☰ Меню.\n"
            "Язык: 🌐 в меню или /language.\n\n"
            "Любую команду ub можно написать текстом (без точки и .ub), например:\n"
            "  status · chats · open 3 · close · history @masha 30\n"
            "  tell @masha спроси про экзамен — указание, бот выполнит своими словами\n"
            "  write @masha привет, это я — сообщение от тебя как есть\n"
            "  note @masha её зовут Аня — поправить, что бот о ней помнит\n"
            "  undo · drafts · ok 12 · edit 12 <текст> · no 12 · redo 12\n"
            "  approve @masha on · set @masha delay 5-20 · allow @x · deny @x · mute @x\n"
            "  health · stats · audit · queue · panic · simulate on/off · cancel @x\n"
            "  pause · resume · restart · reset · sync @x\n"
            "Команды самого бота:\n"
            "  accounts · use <имя> · all <команда> · language\n"
            "  logs — экран лога (фильтры, ▶️ вживую) · logs live — сразу вживую · logs 100 — текстом\n\n"
            "open <кто> — переписка этого чата будет приходить сюда вживую; close — перестать.\n"
            "Черновики приходят с кнопками; ответь на карточку своим текстом — он уйдёт вместо черновика."),
        "running": "▶️ работает", "paused": "⏸ <b>на паузе</b>", "asleep": "🌙 спит до {t}",
        "thinking": "💭 думает: {n}", "drafts_wait": "✋ ждут подтверждения: <b>{n}</b>",
        "approve_all": "✋ подтверждение ответов: вкл для всех", "sleep": "🌙 сон: {s}",
        "anon": "🎭 анонимный чат: @{a}",
        "b_status": "📊 Статус", "b_chats": "💬 Чаты", "b_drafts": "✋ Черновики", "b_drafts_n": "✋ Черновики ({n})",
        "b_pause": "⏸ Пауза", "b_resume": "▶️ Продолжить", "b_log": "📜 Лог", "b_help": "❓ Справка",
        "b_accounts": "👥 Аккаунты", "b_refresh": "🔄 Обновить", "b_menu": "⬅️ Меню", "b_lang": "🌐 Язык",
        "b_back_chats": "⬅️ Чаты", "b_back_chat": "⬅️ К чату", "b_cancel": "Отмена",
        "s_account": "аккаунт", "s_persona": "личность", "s_model": "модель", "s_free": "свободна",
        "s_queue": "очередь: {n}", "s_noqueue": "без очереди", "s_whitelist": "белый список",
        "s_noncontacts": "не-контакты", "s_yes": "да", "s_no": "нет", "s_anon": "анонимный чат",
        "s_muted": "заглушены", "s_hints": "указания", "s_sleep": "сон", "s_off": "выкл",
        "s_asleep": "{span}, сплю до {t}", "s_approve": "подтверждение", "s_all": "всё",
        "s_chats": "чаты: {c}", "s_chatcfg": "настройки чатов", "s_notify": "уведомления",
        "s_media": "свои медиа", "s_media_ask": "только по просьбе", "s_media_queue": "отложено: {n}",
        "s_calls": "звонки", "s_thinking": "думает сейчас",
        "chats_title": "💬 <b>Чаты</b>  ·  {p}/{n}",
        "chats_legend": "<i>✋ черновик · 📝 указание · 💭 думает · 🔇 заглушён · (n) непрочитанные</i>",
        "c_anon": "🎭 анонимный чат", "c_not_allowed": "⛔ бот ему не отвечает (нет в белом списке / deny / mute)",
        "c_muted": "🔇 заглушён", "c_thinking": "💭 бот сейчас думает над ответом",
        "c_draft": "✋ ждёт черновик #{n}", "c_hint": "📝 указание: «{h}»",
        "c_approve": "✋ подтверждение: {v}", "c_as_all": " (как у всех)", "on": "вкл", "off": "выкл",
        "c_night": "🌙 ночью: {v}", "c_night_reply": "отвечает", "c_night_sleep": "спит, как все",
        "c_settings": "⚙️ {s}", "c_watching": "👁 переписка приходит сюда вживую",
        "c_undo_q": "🗑 <b>Удалить у обоих последний ответ бота?</b>",
        "b_hist": "📜 История", "b_watch": "👁 Вживую", "b_unwatch": "🙈 Не смотреть", "b_tell": "💡 Указание",
        "b_write": "✍️ Написать", "b_memory": "🧠 Память", "b_undo": "🗑 Удалить ответ", "b_mute": "🔇 Заглушить",
        "b_unmute": "🔈 Включить", "b_appr_on": "✋ Подтв.: вкл", "b_appr_off": "✋ Подтв.: выкл",
        "b_night_reply": "☀️ Отвечать ночью", "b_night_sleep": "🌙 Спать ночью", "b_yes_delete": "🗑 Да, удалить",
        "b_send_n": "✅ Отправить #{n}", "b_dont_send": "❌ Не отправлять",
        "d_title": "✋ <b>Черновики</b>", "d_none": "✋ <b>Черновиков нет</b>", "d_item": "<b>#{no}</b> → {who} · {age} мин",
        "d_legend": "<i>✅ отправить · 🔁 переписать · ❌ не отправлять. Свой текст — ответь на карточку черновика "
                    "или edit N текст</i>",
        "card_head": "✋ черновик #{no} → {who}", "card_hint": "(по твоему указанию: «{h}»)",
        "card_media": "+ медиа: {m}", "card_cap": ", текст к нему: «{c}»", "card_file": "+ файл: {f}",
        "card_create": "+ создать файл: {f}",
        "card_help": "Ответь на это сообщение своим текстом — он уйдёт вместо черновика. Ещё: + отправить · "
                     "- не отправлять · redo [что иначе]",
        "b_card_send": "✅ Отправить", "b_card_redo": "🔁 Переписать", "b_card_no": "❌ Не отправлять",
        "done_sent": "✅ отправлен", "done_edited": "✏️ вместо него отправлен твой текст",
        "done_replaced": "🔁 заменён новым черновиком", "done_redo": "🔁 переписываю — придёт новый черновик",
        "done_cancelled": "❌ не отправлен",
        "a_title": "👥 <b>Аккаунты</b>", "a_legend": "<i>● запущен · ○ не запущен · ✓ выбран</i>",
        "p_tell": "💡 Напиши указание для <b>{name}</b> — бот выполнит его своими словами, как будто сам решил "
                  "(тема, вопрос, «скинь фото кота»).",
        "p_write": "✍️ Напиши сообщение для <b>{name}</b> — оно уйдёт <b>от тебя как есть</b>, а бот уступит тебе "
                   "чат на TAKEOVER_MINUTES.",
        "p_note": "🧠 Что запомнить или исправить о <b>{name}</b>? Например: «её зовут Аня, не Маша» или «забудь "
                  "про работу». Ему ничего не уходит.",
        "p_next": "<i>Следующее твоё сообщение — это он и есть. Передумал — «Отмена».</i>",
        "t_cancelled": "отменил", "t_nothing": "нечего отменять", "t_account": "аккаунт {a}",
        "t_account_down": "аккаунт {a} (сейчас не запущен — подключусь, когда поднимется)",
        "t_watch": "👁 смотрю вживую", "t_unwatch": "🙈 больше не смотрю", "t_muted": "🔇 заглушён",
        "t_unmuted": "🔈 снова отвечаю", "t_appr_on": "✋ подтверждение вкл", "t_appr_off": "✋ подтверждение выкл",
        "t_night_reply": "☀️ будет отвечать ночью", "t_night_sleep": "🌙 ночью будет спать",
        "t_deleted": "🗑 удалено у обоих", "t_paused": "⏸ автоответы на паузе", "t_resumed": "▶️ автоответы включены",
        "t_sending": "📤 отправляю", "t_dropped": "🗑 не отправляю", "t_redo": "🔁 переписываю — придёт новый черновик",
        "t_tell_ok": "📝 указание для {name} принято — бот выполнит", "t_write_ok": "✎ отправил от тебя: {name}",
        "t_note_ok": "🧠 память о {name} обновлена",
        "t_force": "после черновика он написал ещё — бот готовит новый. Отправить этот всё равно: ok! {n}",
        "use_usage": "use <имя> — accounts покажет список", "no_account": "нет аккаунта «{a}» — accounts",
        "all_usage": "all <команда>, например all pause", "none_running": "ни один аккаунт не запущен",
        "no_log": "лога нет ({f}) — бот запущен не через ./run.sh? (под systemd — journalctl)",
        "log_head": "── лог {a}, последние строки: {n} ──",
        "not_needed": "в боте это не нужно: просто закрой чат. Остановить автоответы — pause",
        "not_running": "{a} не запущен",
        "conn_lost": "{a}: соединение оборвалось (перезапускается?) — повтори через пару секунд",
        "no_answer": "{a} не ответил за {t} с",
        "unavailable": "{a} сейчас недоступен (не запущен или перезапускается)", "conn_error": "{a}: ошибка связи ({e})",
        "restarting": "перезапускается — переподключаюсь…", "back_online": "снова на связи", "chat_open": ", чат {c} открыт",
        "lang_set": "🌐 Язык: русский",
        "log_title": "📜 <b>Лог {a}</b>", "log_empty": "(пока пусто)",
        "f_all": "всё", "f_chat": "переписка", "f_err": "ошибки",
        "b_live": "▶️ Вживую", "b_stop": "⏸ Стоп",
        "live_on": "🟢 вживую · обновляется раз в {s} с · само остановится через {m} мин",
        "live_off": "⏹ остановлен", "live_timeout": "⏹ остановлен через {m} мин — ▶️, чтобы продолжить",
        "t_live_on": "🟢 живой лог включён", "t_live_off": "⏹ живой лог остановлен",
    },
}
MENU = {"en": [("menu", "main menu"), ("status", "bot status"), ("chats", "chats"), ("drafts", "drafts"),
               ("queue", "delivery queue"), ("stats", "statistics"), ("tools", "controls"),
               ("accounts", "accounts"), ("language", "language"), ("help", "help")],
        "ru": [("menu", "главное меню"), ("status", "состояние бота"), ("chats", "чаты"), ("drafts", "черновики"),
               ("queue", "очередь"), ("stats", "статистика"), ("tools", "управление"),
               ("accounts", "аккаунты"), ("language", "язык"), ("help", "справка")]}
LOG_LINES = 25        # строк в экране лога
LOG_EVERY = 3         # живой лог: раз в столько секунд (чаще Telegram не даёт править одно сообщение)
LOG_LIVE_MIN = 15     # живой лог сам останавливается через столько минут
_LOG_TIME = re.compile(r"^\d\d\.\d\d (\d\d:\d\d:\d\d) ")
_LOG_ERR = re.compile(r"error|ошибк|traceback|exception|не смог|не удалось|не вышло|упал|⚠️|внимание|"
                      r"warning|\[watchdog\]|не отвечает|timeout|таймаут", re.I)


def log_tail(path, filt: str, n: int = LOG_LINES, limit: int = 3300) -> str | None:
    """Последние строки лога для экрана: фильтр all / chat (← и →) / err; без даты, только время;
    не длиннее limit символов (сообщение Telegram — до 4096). None — файла нет."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 256 * 1024))   # хвоста в 256 КБ хватает и с фильтром
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if size > 256 * 1024:
        lines = lines[1:]   # первая строка обрезана посередине
    if filt == "chat":
        lines = [x for x in lines if " ← " in x or "] → " in x]
    elif filt == "err":
        lines = [x for x in lines if _LOG_ERR.search(x)]
    out, total = [], 0
    for line in reversed(lines):
        line = _LOG_TIME.sub(r"\1 ", line.rstrip())
        if len(line) > 300:
            line = line[:299] + "…"
        if len(out) >= n or total + len(line) + 1 > limit:
            break
        out.append(line)
        total += len(line) + 1
    return "\n".join(reversed(out))


# надписи клавиатуры внизу — на обоих языках: старая клавиатура работает и после смены языка
KB_TEXT = {T[lg][k]: k[3:] for lg in LANGS for k in ("kb_status", "kb_chats", "kb_drafts", "kb_menu")}


def tr(lang: str, key: str, **kw) -> str:
    text = T.get(lang, T["en"]).get(key) or T["en"].get(key, key)
    return text.format(**kw) if kw else text


def log(*args) -> None:
    print("[бот управления]", *args, flush=True)


def H(text) -> str:
    return html.escape(str(text if text is not None else ""), quote=False)


def short(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def chunks(text: str) -> list[str]:
    """Длинный ответ (history, help) — на несколько сообщений, по границам строк."""
    out, cur = [], ""
    for line in (text or "—").split("\n"):
        while len(line) > CHUNK:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:CHUNK])
            line = line[CHUNK:]
        if cur and len(cur) + len(line) + 1 > CHUNK:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur.strip():
        out.append(cur)
    return out or ["—"]


def cb(acc: str, act: str, arg="") -> bytes:
    """callback_data ≤ 64 байт: «u|аккаунт|действие|аргумент»."""
    return f"u|{acc}|{act}|{arg}".encode()[:64]


_HAS_STYLE = "style" in inspect.signature(Button.inline).parameters
_STYLES = {
    "chats": "primary", "editdraft": "primary", "approve": "success", "resume": "success",
    "reject": "danger", "undo!": "danger", "drop!": "danger", "stop!": "danger",
    "pause": "danger", "simoff": "danger", "simon": "primary",
}


def styled_button(text, payload, style=None):
    if _HAS_STYLE and style:
        return Button.inline(text, payload, style=style)
    return Button.inline(text, payload)


def btn(text: str, acc: str, act: str, arg="") -> Button:
    return styled_button(text, cb(acc, act, arg), _STYLES.get(act))


