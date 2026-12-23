"""Экраны Telegram. Только разметка, без работы с сетью."""

from .control_ui import H, btn, short, tr

LABELS = {
    "detail": ("Full text", "Весь текст"),
    "updated": ("Queue updated", "Очередь обновлена"),
    "sent_check": ("Check delivery before retrying.", "Перед повтором проверь доставку."),
    "ask_stop": (
        "Stop all jobs and scheduled media for this chat?",
        "Отменить все задачи и отложенные медиа этого чата?",
    ),
    "ask_media": ("Cancel scheduled media", "Отменить отложенное медиа"),
    "jobs": ("⏳ Queue", "⏳ Очередь"),
    "metrics": ("📈 Statistics", "📈 Статистика"),
    "tools": ("⚙️ Controls", "⚙️ Управление"),
    "test": ("🧪 Simulation", "🧪 Симуляция"),
    "test_on": ("Enable simulation", "Включить симуляцию"),
    "test_off": ("Disable simulation", "Выключить симуляцию"),
    "test_info": (
        "Preview replies without sending them. Model requests are still made.",
        "Бот подготовит ответы без отправки. Запросы к модели продолжатся.",
    ),
    "live_info": (
        "Replies can reach people again. Approval and pause settings still apply.",
        "Бот снова сможет отправлять ответы с учётом паузы и настроек подтверждения.",
    ),
    "clear_info": (
        "This cancels current replies and scheduled media.",
        "Текущие ответы и отложенные медиа будут отменены.",
    ),
    "pause_info": (
        "Drafts stay available. Resume checks unread messages.",
        "Черновики сохранятся. После продолжения бот проверит непрочитанные сообщения.",
    ),
    "back": ("‹ Back", "‹ Назад"),
    "forward": ("Next ›", "Далее ›"),
    "empty": ("Nothing scheduled", "Запланированных задач нет"),
    "conversation": ("Choose a conversation below.", "Выбери собеседника в списке ниже."),
    "no_chats": ("No private chats yet.", "Личных чатов пока нет."),
    "review": ("Choose a draft to review or edit.", "Открой черновик, чтобы проверить текст или внести правку."),
    "edit": ("✏️ Edit", "✏️ Изменить"),
    "document_review": (
        "⚠️ The model saw chat documents. Check attachments before sending. Editing sends only your text.",
        "⚠️ Модель видела документы из чата. Проверь вложения перед отправкой. При правке уйдёт только текст.",
    ),
    "edit_hint": (
        "Send the replacement text in your next message. It will go directly to the recipient with the existing attachments.",
        "Следующее сообщение сразу уйдёт собеседнику вместо исходного текста. Вложения сохранятся.",
    ),
    "pending": ("Waiting for approval", "Ждёт решения"),
    "sending": ("Sending…", "Отправляется…"),
    "failed": ("Check delivery", "Проверь доставку"),
    "retry": ("Retry send", "Повторить отправку"),
    "retry_info": (
        "Part of this reply may have arrived. Check the chat before retrying.",
        "Часть ответа могла дойти. Проверь историю перед повтором.",
    ),
    "gone": ("Draft closed", "Черновик уже закрыт"),
    "clock": ("min", "мин"),
    "immediate": ("No pause", "Без паузы"),
    "manual": ("After your message", "После твоего сообщения"),
    "approval": ("Approval", "Подтверждение"),
    "custom": ("Per chat", "По чатам"),
    "auto": ("Automatic", "Автоматически"),
    "all": ("All replies", "Все ответы"),
    "count": (
        "Drafts  {d}    ·    Working  {w}    ·    Media  {m}",
        "Черновики  {d}    ·    В работе  {w}    ·    Медиа  {m}",
    ),
    "inbox": ("📥 Drafts", "📥 Черновики"),
    "wait": ("Waiting for model", "Ожидают модель"),
    "cancel_job": ("Cancel", "Отменить"),
    "stop_chat": ("Stop tasks", "Отменить задачи"),
    "reply": ("Reply", "Ответ"),
    "recheck": ("Recheck", "Проверка"),
    "task": ("Task", "Задача"),
    "preview": ("Preview", "Симуляция"),
    "media": ("Media", "Медиа"),
    "now": ("now", "сейчас"),
    "later": ("in {n} min", "через {n} мин"),
    "stats": ("Last 24 hours", "За последние сутки"),
    "incoming": ("Incoming", "Входящие"),
    "generation": ("Generations", "Генерации"),
    "usage": ("Tokens", "Токены"),
    "errors": ("Errors", "Ошибки"),
    "retries": ("Retries", "Повторные попытки"),
    "latency": ("Average generation", "Среднее время генерации"),
    "unknown": ("No data", "Нет данных"),
    "seconds": ("s", "с"),
    "reply_count": ("Replies", "Ответы"),
    "draft_sent": ("Approved replies", "По черновикам"),
    "delivery": ("Delivery", "Отправка"),
    "model": ("Model", "Модель"),
}


def label(lang, key, **kw):
    return LABELS[key][lang == "ru"].format(**kw)


def nav(lang, acc, action, page, pages):
    rows = []
    arrows = []
    if page > 0:
        arrows.append(btn(label(lang, "back"), acc, action, page - 1))
    if page + 1 < pages:
        arrows.append(btn(label(lang, "forward"), acc, action, page + 1))
    if arrows:
        rows.append(arrows)
    rows.append([btn(tr(lang, "b_menu"), acc, "menu"), btn(tr(lang, "b_refresh"), acc, action, page)])
    return rows


def overview(lang, acc, sm, status, multi):
    def t(key):
        return tr(lang, key)

    def l(key):
        return label(lang, key)

    approval = "all" if sm["approve"] else "custom" if sm.get("custom_approval") else "auto"
    minutes = sm.get("takeover", 0)
    pause = f"{minutes:g} {l('clock')}" if minutes else l("immediate")
    lines = [
        f"<b>{H(short(sm['me'], 42))}</b>  ·  <code>{H(acc)}</code>",
        status + ("   ·   " + l("test") if sm.get("simulate") else ""),
        "",
        label(lang, "count", d=sm["drafts"], w=sm["thinking"], m=sm["media_queue"]),
    ]
    if sm.get("failed"):
        lines.append(f"⚠️ {l('failed')} · <b>{sm['failed']}</b>")
    if sm.get("queue"):
        lines.append(f"{l('wait')} · {sm['queue']}")
    lines += ["", f"{l('approval')} · <b>{l(approval)}</b>", f"{l('manual')} · {pause}"]
    if sm.get("anon"):
        lines.append(tr(lang, "anon", a=H(sm["anon"])))
    if sm.get("sleep_on"):
        lines.append(tr(lang, "sleep", s=H(sm["sleep_span"])))
    draft = l("inbox") + (f" ({sm['drafts']})" if sm["drafts"] else "")
    rows = [
        [btn(t("b_chats"), acc, "chats", 0), btn(draft, acc, "drafts", 0)],
        [btn(l("jobs"), acc, "jobs", 0), btn(l("metrics"), acc, "metrics")],
        [
            btn(t("b_resume") if sm["paused"] else t("b_pause"), acc, "resume" if sm["paused"] else "pauseq"),
            btn(l("tools"), acc, "tools"),
        ],
    ]
    footer = [btn(t("b_refresh"), acc, "menu")]
    if multi:
        footer.insert(0, btn(t("b_accounts"), acc, "accs"))
    rows.append(footer)
    return "\n".join(lines), rows


def metrics(lang, acc, data):
    def l(key):
        return label(lang, key)

    def count(k):
        return data.get(k, {}).get("n", 0)

    avg = data.get("generation", {}).get("seconds")
    tokens = data.get("usage", {}).get("tokens")
    errors = sum(count(k) for k in ("model_error", "timeout", "draft_failed", "background_error"))
    lines = [f"📈 <b>{l('stats')}</b>  ·  <code>{H(acc)}</code>", "", f"<b>{l('delivery')}</b>"]
    for key, value in (
        ("incoming", count("incoming")),
        ("reply_count", count("reply")),
        ("draft_sent", count("draft_sent")),
    ):
        lines.append(f"{l(key)}    <b>{value}</b>")
    lines += ["", f"<b>{l('model')}</b>"]
    for key, value in (
        ("generation", count("generation")),
        ("retries", count("retry")),
        ("latency", f"{avg:.1f} {l('seconds')}" if avg else l("unknown")),
        ("usage", f"{tokens:,}".replace(",", " ") if tokens else l("unknown")),
        ("errors", errors),
    ):
        lines.append(f"{l(key)}    <b>{value}</b>")
    return "\n".join(lines), nav(lang, acc, "metrics", 0, 1)
