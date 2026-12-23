"""Бот управления: полный доступ к userbot из обычного Telegram-бота (необязательно).

Включается токеном CONTROL_BOT_TOKEN в .env (бота создаёшь у @BotFather). Бот — это ещё один ub:
он подключается к control.sock аккаунтов, как ./ub, поэтому умеет всё то же самое — status, chats,
open (переписка вживую), tell, write, send, undo, set, approve, restart… — плюс accounts / use / all
для нескольких аккаунтов. Меню и карточки — кнопками; черновики (approve) — с кнопками; уведомления —
по CONTROL_BOT_NOTIFY. Язык интерфейса: английский по умолчанию (CONTROL_BOT_LANG), у каждого админа
свой — 🌐 в меню или /language.

Слушается только админов: CONTROL_BOT_ADMINS (id или @ник), по умолчанию — владельцы аккаунтов
userbot. Всем остальным бот молчит, а попытка пишется в лог и тебе в уведомления.

Несколько аккаунтов: бота держит один процесс userbot (файловая блокировка в корневом state/),
остальные ждут и подхватывают его, если тот процесс остановится.
"""
import asyncio
import fcntl
import hashlib
import json
import time

from telethon import Button, TelegramClient, events
from telethon.tl import functions, types

import accounts

from bot.control_views import label, metrics, nav, overview
from bot.control_link import Link, oneshot, running
from bot.control_ui import (
    KB_TEXT,
    LANGS,
    LOG_EVERY,
    LOG_LIVE_MIN,
    MENU,
    H,
    btn,
    chunks,
    log,
    log_tail,
    short,
    styled_button,
    tr,
)


PAGE = 8              # чатов на страницу
_ALL_SUFFIX = {"restart", "pause", "resume", "status", "media"}
_DRAFT_OK = {"+", "ok", "ок", "да", "го", "отправь", "отправить", "👍", "yes", "y", "send"}
_DRAFT_FORCE = {"ok!", "ок!", "+!"}
_DRAFT_NO = {"-", "no", "нет", "не надо", "отмена", "не отправляй", "cancel", "👎", "n"}


class ControlBot:
    def __init__(self, token: str, api_id: int, api_hash: str, admins: list[str], notify_level: str,
                 own_account: str, owner_notify, default_lang: str = "en"):
        self.token, self.api_id, self.api_hash = token, api_id, api_hash
        self.admins_cfg = [a.strip() for a in admins if a.strip()]
        self.notify_level = notify_level
        self.own = own_account
        self.owner_notify = owner_notify          # уведомление в userbot (о чужих попытках)
        self.default_lang = default_lang if default_lang in LANGS else "en"
        self.tag = hashlib.sha1(token.encode()).hexdigest()[:10]
        self.bot: TelegramClient | None = None
        self.chat_pages = {}
        self.sessions: dict[int, dict] = {}       # admin id → {"account", "link"}
        self.pending: dict[int, dict] = {}        # admin id → ждём текст: {"act", "acc", "cid", "name"}
        self.monitor: dict[str, Link] = {}        # аккаунт → соединение для черновиков/уведомлений
        self.cards: dict[int, dict] = {}          # id карточки черновика → {"acc", "no", "uid", "draft"}
        self.strangers: set[int] = set()
        self.live: dict[int, dict] = {}           # admin id → живой лог: {"task", "msg", "acc", "filt"}
        self._admins_cache: tuple[float, set[int], set[str]] = (0.0, set(), set())
        self.lang_file = accounts.state_dir(accounts.MAIN) / f"control_bot_{self.tag}_lang.json"
        try:
            self.langs: dict[str, str] = json.loads(self.lang_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.langs = {}

    # ── язык ───────────────────────────────────────────────────────────────
    def lang(self, admin: int) -> str:
        return self.langs.get(str(admin), self.default_lang)

    def t(self, admin: int, key: str, **kw) -> str:
        return tr(self.lang(admin), key, **kw)

    def set_lang(self, admin: int, lang: str) -> None:
        """Выбор языка — у каждого админа свой, переживает перезапуск."""
        self.langs[str(admin)] = lang
        try:
            self.lang_file.write_text(json.dumps(self.langs), encoding="utf-8")
        except OSError as exc:
            log(f"язык не сохранил: {exc}")

    def keyboard(self, admin: int) -> list:
        k = [self.t(admin, x) for x in ("kb_status", "kb_chats", "kb_drafts", "kb_menu")]
        return [[Button.text(k[0], resize=True), Button.text(k[1], resize=True)],
                [Button.text(k[2], resize=True), Button.text(k[3], resize=True)]]

    # ── кто админ ───────────────────────────────────────────────────────────
    def admins(self) -> tuple[set[int], set[str]]:
        """CONTROL_BOT_ADMINS (id и @ники); пусто — владельцы всех аккаунтов (state/me.json)."""
        if time.time() - self._admins_cache[0] < 60:
            return self._admins_cache[1], self._admins_cache[2]
        ids, names = set(), set()
        for a in self.admins_cfg:
            if a.lstrip("-").isdigit():
                ids.add(int(a))
            else:
                names.add(a.lstrip("@").lower())
        if not self.admins_cfg:
            for acc in accounts.list_accounts():
                try:
                    ids.add(int(json.loads((accounts.state_dir(acc) / "me.json").read_text())["id"]))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
        self._admins_cache = (time.time(), ids, names)
        return ids, names

    def is_admin(self, user) -> bool:
        ids, names = self.admins()
        return bool(user) and (user.id in ids or (getattr(user, "username", None) or "").lower() in names)

    async def check(self, event) -> bool:
        if not event.is_private or event.chat_id != event.sender_id or getattr(event, "via_inline", False):
            return False
        sender = await event.get_sender()
        if self.is_admin(sender):
            return True
        uid = getattr(sender, "id", 0)
        if uid not in self.strangers:   # один раз на человека: и в лог, и тебе
            self.strangers.add(uid)
            who = f"id {uid}" + (f" (@{sender.username})" if getattr(sender, "username", None) else "")
            log(f"чужой пишет боту управления: {who} — не отвечаю. Если это ты — добавь {uid} в CONTROL_BOT_ADMINS")
            await self.owner_notify(f"🛡 боту управления пишет не админ: {who}. Ему ничего не ответил. "
                                    f"Если это ты — CONTROL_BOT_ADMINS={uid} в .env", important=True)
        return False

    # ── отправка ───────────────────────────────────────────────────────────
    async def send(self, chat_id: int, text: str, buttons=None, html_mode: bool = False) -> list:
        """Текст (длинный — несколькими сообщениями); кнопки — у последнего."""
        sent = []
        parts = [text] if html_mode else chunks(text)
        for i, part in enumerate(parts):
            try:
                sent.append(await self.bot.send_message(
                    chat_id, part, buttons=buttons if i == len(parts) - 1 else None,
                    parse_mode="html" if html_mode else None, link_preview=False))
            except Exception as exc:  # noqa: BLE001 — админ ещё не нажал /start, заблокировал бота…
                log(f"не смог написать {chat_id}: {exc}")
                break
        return sent

    async def show(self, event, text: str, buttons, edit: bool) -> None:
        """Экран меню: по кнопке — на месте старого сообщения, по команде — новым."""
        if edit:
            try:
                await event.edit(text, buttons=buttons, parse_mode="html", link_preview=False)
                return
            except Exception as exc:  # noqa: BLE001
                if "not modified" in str(exc).lower():
                    return
        await self.send(event.sender_id, text, buttons, html_mode=True)

    def recipients(self) -> set[int]:
        ids, _ = self.admins()
        return ids | set(self.sessions)

    def multi(self) -> bool:
        return len(accounts.list_accounts()) > 1

    def tag_acc(self, account: str) -> str:
        return f"[{account}] " if self.multi() else ""

    # ── сессия админа: выбранный аккаунт и его соединение ──────────────────
    async def session(self, admin: int) -> dict:
        s = self.sessions.get(admin)
        if s is None:
            on = await running()
            names = accounts.list_accounts()
            default = self.own if self.own in on else (on[0] if on else (names[0] if names else self.own))
            s = self.sessions[admin] = {"account": None, "link": None}
            await self.use(admin, default)
        return s

    async def use(self, admin: int, account: str) -> str:
        s = self.sessions.setdefault(admin, {"account": None, "link": None})
        if s["account"] == account and s["link"]:
            return self.t(admin, "t_account", a=account)
        if s["link"]:
            await s["link"].close()

        async def live(acc: str, obj: dict, admin=admin) -> None:
            if obj.get("kind") in ("draft", "notify", "draft_done"):
                return   # это приходит через монитор, всем админам
            icon = "ℹ️ " if obj.get("kind") == "sys" else ""
            await self.send(admin, icon + self.tag_acc(acc) + obj.get("text", ""))

        link = Link(account, live, announce=True, lang=lambda: self.lang(admin))
        s["account"], s["link"] = account, link
        ok = await link.start()
        return self.t(admin, "t_account" if ok else "t_account_down", a=account)

    async def ask(self, admin: int, line: str) -> str:
        s = await self.session(admin)
        return await s["link"].request(line)

    async def acc_of(self, admin: int) -> str:
        return (await self.session(admin))["account"]

    async def run_on(self, admin: int, acc: str, line: str) -> str:
        return await oneshot(acc, line, lang=self.lang(admin))

    async def data(self, admin: int, acc: str, line: str):
        raw = await self.run_on(admin, acc, line)
        try:
            return json.loads(raw)
        except ValueError:
            return {"error": raw}

    # ── экраны ─────────────────────────────────────────────────────────────
    def state_line(self, admin: int, sm: dict) -> str:
        if sm["paused"]:
            return self.t(admin, "paused")
        return self.t(admin, "asleep", t=sm["sleep_until"]) if sm["asleep"] else self.t(admin, "running")

    async def menu_view(self, admin: int) -> tuple[str, list]:
        t = lambda k, **kw: self.t(admin, k, **kw)  # noqa: E731
        acc = await self.acc_of(admin)
        sm = await self.data(admin, acc, "__panel")
        if not isinstance(sm, dict) or "error" in sm:
            rows = [[btn(t("b_refresh"), acc, "menu"), btn(t("b_lang"), acc, "lang")]]
            if self.multi():
                rows.insert(0, [btn(t("b_accounts"), acc, "accs")])
            return f"⚠️ <b>{H(acc)}</b>: {H(sm.get('error') if isinstance(sm, dict) else sm)}", rows
        return overview(self.lang(admin), acc, sm, self.state_line(admin, sm), self.multi())

    async def tools_view(self, admin, acc):
        lang = self.lang(admin)
        sm = await self.data(admin, acc, "__panel")
        if "error" in sm:
            return H(sm["error"]), nav(lang, acc, "tools", 0, 1)
        mode = "test_off" if sm["simulate"] else "test_on"
        text = f"<b>{label(lang,'tools')}</b>  ·  <code>{H(acc)}</code>\n{self.state_line(admin,sm)}"
        if sm["simulate"]:
            text += "  ·  " + label(lang,"test")
        rows = [[btn(self.t(admin,"b_status"),acc,"status"),btn(self.t(admin,"b_log"),acc,"logs")],
                [btn("🧪 " + label(lang,mode),acc,mode)],
                [btn(self.t(admin,"b_lang"),acc,"lang"),btn(self.t(admin,"b_help"),acc,"help")],
                [btn(self.t(admin,"b_menu"),acc,"menu")]]
        return text, rows

    async def jobs_view(self, admin, acc, page=0):
        lang = self.lang(admin)
        data = await self.data(admin,acc,"__jobs")
        if isinstance(data,dict):
            return H(data.get("error")), nav(lang,acc,"jobs",0,1)
        pages = max(1,(len(data)+4)//5)
        page = min(page,pages-1)
        lines = [f"<b>{label(lang,'jobs')}</b>  ·  <code>{H(acc)}</code>  ·  {page+1}/{pages}"]
        rows = []
        for item in data[page*5:page*5+5]:
            kind = item["kind"]
            who = short(item["who"],36)
            lines += ["",f"<b>{H(who)}</b>  ·  {label(lang,kind)}"]
            if kind == "preview":
                lines.append(H(short(item["name"],240)))
                continue
            if kind == "media":
                mins = max(0,int((item["due"]-time.time()+59)//60))
                when = label(lang,"later",n=mins) if mins else label(lang,"now")
                lines.append(f"#{item['id']}  {H(short(item['name'],60))}  ·  {when}")
                rows.append([btn(f"×  {label(lang,'cancel_job')} #{item['id']}  ·  {short(who,16)}",acc,"dropmedia",item["id"])])
            else:
                rows.append([btn(f"×  {label(lang,'stop_chat')}  ·  {short(who,16)}",acc,"stopchat",item["uid"])])
        if not data:
            lines += ["",label(lang,"empty")]
        rows += nav(lang,acc,"jobs",page,pages)
        return "\n".join(lines),rows

    async def metrics_view(self, admin, acc):
        data = await self.data(admin,acc,"__metrics")
        if "error" in data:
            return H(data["error"]), nav(self.lang(admin),acc,"metrics",0,1)
        return metrics(self.lang(admin),acc,data)

    async def status_view(self, admin: int, acc: str) -> tuple[str, list]:
        """Состояние — из данных (__summary), а не из готового текста userbot: так оно на языке админа."""
        t = lambda k, **kw: self.t(admin, k, **kw)  # noqa: E731
        sm = await self.data(admin, acc, "__summary")
        if "error" in sm:
            return f"⚠️ {H(sm['error'])}", [[btn(t("b_menu"), acc, "menu")]]

        def j(xs) -> str:
            return H(short(", ".join(xs), 135)) if xs else "—"
        wl = j(sm["whitelist"]) + (f" + {j(sm['allow_add'])}" if sm["allow_add"] else "") \
            + (f" − {j(sm['allow_del'])}" if sm["allow_del"] else "")
        if sm["sleep_on"]:
            sleep = t("s_asleep", span=sm["sleep_span"], t=sm["sleep_until"]) if sm["asleep"] else sm["sleep_span"]
        else:
            sleep = t("s_off")
        approve = t("s_all") if sm["approve"] else t("s_off")
        if sm["approve_chats"] and not sm["approve"]:
            approve += "; " + t("s_chats", c=j(sm["approve_chats"]))
        model = t("s_queue", n=sm["queue"]) if sm["queue"] else (t("s_free") if sm["slots"] else t("s_noqueue"))
        media = j(sm["media"]) if sm["media"] else t("s_off")
        if sm["media"] and not sm["media_self"]:
            media += f" ({t('s_media_ask')})"
        if sm["media_queue"]:
            media += "; " + t("s_media_queue", n=sm["media_queue"])
        rows_txt = [
            (t("s_account"), H(f"{sm['account']} ({sm['me']})")), (t("s_persona"), H(sm["persona"])),
            (t("s_model"), model), (t("s_whitelist"), wl),
            (t("s_noncontacts"), t("s_yes") if sm["non_contacts"] else t("s_no")),
            (t("s_anon"), "@" + H(sm["anon"]) if sm["anon"] else "—"), (t("s_muted"), j(sm["muted"])),
            (t("s_hints"), j(sm["hints"])), (t("s_sleep"), H(sleep)), (t("s_approve"), approve),
            (t("s_chatcfg"), str(sm["chat_cfg"])), (t("s_notify"), H(sm["notify"])), (t("s_media"), media),
            (t("s_calls"), H(sm["calls"])), (t("s_thinking"), j(sm["thinking_names"]))]
        lines = [self.state_line(admin, sm) + ("  ·  " + label(self.lang(admin),"test") if sm.get("simulate") else "")]
        for i, (k,v) in enumerate(rows_txt):
            if i in (0,3,8,13):
                lines.append("")
            lines.append(f"{k.capitalize()}  ·  {v}")
        text = "\n".join(lines)
        pause = (t("b_resume"), "resume") if sm["paused"] else (t("b_pause"), "pauseq")
        return text, [[btn(pause[0], acc, pause[1]), btn(t("b_refresh"), acc, "status")],
                      [btn(t("b_menu"), acc, "menu")]]

    async def chats_view(self, admin: int, acc: str, page: int) -> tuple[str, list]:
        t = lambda k, **kw: self.t(admin, k, **kw)  # noqa: E731
        d = await self.data(admin, acc, f"__chats {page * PAGE} {PAGE}")
        if "error" in d:
            return f"⚠️ {H(d['error'])}", [[btn(t("b_menu"), acc, "menu")]]
        lang = self.lang(admin)
        pages = max(1, (d["total"] + PAGE - 1) // PAGE)
        if page >= pages:
            return await self.chats_view(admin,acc,pages-1)
        self.chat_pages[admin,acc] = page
        rows = []
        lines = [t("chats_title",p=page+1,n=pages) + "  ·  " + H(acc), ""]
        for i, c in enumerate(d["items"],1):
            flags = " ".join(icon for flag,icon in (("draft","✋"),("hint","📝"),("thinking","💭"),("muted","🔇")) if c[flag])
            unread = f"  +{c['unread']}" if c["unread"] else ""
            lines.append(f"<b>{i}  {H(short(c['name'],30))}</b>{unread}  {flags}".rstrip())
            lines.append(("→ " if c["out"] else "← ") + H(short(c["preview"],54) or "—"))
            if i % 2:
                rows.append([])
            rows[-1].append(btn(f"{i} · {short(c['name'],15)}{unread}",acc,"chat",c["id"]))
        lines += ["",label(lang,"conversation" if rows else "no_chats")]
        rows += nav(lang,acc,"chats",page,pages)
        return "\n".join(lines),rows

    async def chat_view(self, admin: int, acc: str, cid: int, ask_undo: bool = False) -> tuple[str, list]:
        t = lambda k, **kw: self.t(admin, k, **kw)  # noqa: E731
        c = await self.data(admin, acc, f"__chat {cid}")
        if "error" in c:
            return f"⚠️ {H(c['error'])}", [[btn(t("b_back_chats"), acc, "chats", 0)]]
        s = self.sessions.get(admin) or {}
        watching = s.get("account") == acc and s.get("link") and s["link"].chat_id == cid
        lines = [f"👤 <b>{H(c['name'])}</b>  ·  <code>{H(acc)}</code>", ""]
        if c["anon"]:
            lines.append(t("c_anon"))
        elif not c["allowed"]:
            lines.append(t("c_not_allowed"))
        if c["muted"]:
            lines.append(t("c_muted"))
        if c["thinking"]:
            lines.append(t("c_thinking"))
        if c["draft_no"]:
            lines.append(t("c_draft", n=c["draft_no"]))
        if c["hint_text"]:
            lines.append(t("c_hint", h=H(short(c["hint_text"], 120))))
        lines.append(t("c_approve", v=t("on") if c["approve"] else t("off"))
                     + ("" if c["approve_own"] is not None else t("c_as_all")))
        if c["sleep_on"]:
            lines.append(t("c_night", v=t("c_night_reply") if c["sleep_off"] else t("c_night_sleep")))
        extra = {k: v for k, v in c["settings"].items() if k not in ("approve", "sleep")}
        if extra:
            lines.append(t("c_settings", s=", ".join(f"{k} {H(v)}" for k, v in extra.items())))
        if watching:
            lines.append(t("c_watching"))
        if c["preview"]:
            lines.append(f"\n<i>{'→ ' if c['out'] else '← '}{H(short(c['preview'], 120))}</i>")
        if ask_undo:
            lines.append("\n" + t("c_undo_q"))
            return "\n".join(lines), [[btn(t("b_yes_delete"), acc, "undo!", cid),
                                       btn(t("b_cancel"), acc, "chat", cid)]]
        rows = [[btn(t("b_hist"), acc, "hist", cid),
                 btn(t("b_unwatch") if watching else t("b_watch"), acc, "unwatch" if watching else "watch", cid)],
                [btn(t("b_tell"), acc, "ask_tell", cid), btn(t("b_write"), acc, "ask_write", cid)],
                [btn(t("b_memory"), acc, "info", cid), btn(t("b_undo"), acc, "undo", cid)],
                [btn(t("b_unmute") if c["muted"] else t("b_mute"), acc, "unmute" if c["muted"] else "mute", cid),
                 btn(t("b_appr_off") if c["approve"] else t("b_appr_on"), acc, "appr", cid)]]
        if c["sleep_on"]:
            rows.append([btn(t("b_night_sleep") if c["sleep_off"] else t("b_night_reply"), acc, "sleep", cid)])
        if c["draft_no"]:
            no = c["draft_no"]
            rows.insert(0, [btn(f"{label(self.lang(admin), 'inbox')} · #{no}", acc, "draft", no)])
        rows.append([btn(t("b_back_chats"), acc, "chats", self.chat_pages.get((admin,acc),0)), btn(t("b_menu"), acc, "menu")])
        return "\n".join(lines), rows

    async def drafts_view(self, admin, acc, page=0, selected=None):
        lang = self.lang(admin)
        ds = await self.data(admin, acc, "__drafts")
        if isinstance(ds, dict):
            return H(ds.get("error")), nav(lang,acc,"drafts",0,1)
        if selected is not None:
            found = next(((i,d) for i,d in enumerate(ds) if d["no"] == selected),None)
            if not found:
                return label(lang,"gone"),nav(lang,acc,"drafts",0,1)
            i,d = found
            status = d.get("status","pending")
            body = d["text"] or "—"
            lines = [f"<b>#{selected}  ·  {H(short(d['who'],48))}</b>  ·  <code>{H(acc)}</code>",
                     label(lang,status), "", H(body[:1500] + ("…" if len(body)>1500 else ""))]
            if d.get("document_review"):
                lines.insert(1, label(lang, "document_review"))
            if d["media"]:
                lines.append("📎 " + H(short(", ".join(d["media"]),180)))
            rows = []
            if len(body)>1500:
                rows.append([btn(label(lang,"detail"),acc,"draftfull",selected)])
            if status != "sending":
                if status=="failed":
                    lines += ["","⚠️ " + label(lang,"retry_info")]
                    rows.append([btn(self.t(admin,"b_hist"),acc,"hist",d["chat_id"])])
                send = label(lang,"retry") if status == "failed" else self.t(admin,"b_card_send")
                rows += [[btn(send,acc,"retry" if status=="failed" else "approve",selected),
                          btn(label(lang,"edit"),acc,"editdraft",selected)],
                         [btn(self.t(admin,"b_card_redo"),acc,"rewrite",selected),
                          btn(self.t(admin,"b_card_no"),acc,"reject",selected)]]
            rows.append([btn(label(lang,"back"),acc,"drafts",i//5),btn(self.t(admin,"b_refresh"),acc,"draft",selected)])
            return "\n".join(lines),rows
        pages=max(1,(len(ds)+4)//5)
        page=min(page,pages-1)
        lines=[self.t(admin,"d_title" if ds else "d_none") + f"  ·  <code>{H(acc)}</code>  ·  {page+1}/{pages}"]
        rows=[]
        for d in ds[page*5:page*5+5]:
            no = d["no"]
            status = d.get("status","pending")
            who = short(d["who"],32)
            lines += ["",self.t(admin,"d_item",no=no,who=H(who),age=d["age_min"]),
                      H(short(d["text"] or ", ".join(d["media"]),120) or "—")]
            rows.append([btn(f"#{no}  {short(who,18)}  ·  {label(lang,status)}",acc,"draft",no)])
        if rows:
            lines += ["",label(lang,"review")]
        return "\n".join(lines),rows+nav(lang,acc,"drafts",page,pages)

    async def accounts_view(self, admin: int) -> tuple[str, list]:
        on, cur = set(await running()), await self.acc_of(admin)
        rows = [[btn(f"{'●' if n in on else '○'} {n}{'  ✓' if n == cur else ''}", n, "use", n)]
                for n in accounts.list_accounts()]
        rows.append([btn(self.t(admin, "b_menu"), cur, "menu")])
        return self.t(admin, "a_title") + "\n" + self.t(admin, "a_legend"), rows

    def logs_view(self, admin: int, acc: str, filt: str = "all", live: str = "") -> tuple[str, list]:
        """Экран лога: хвост, фильтры, ▶️ Вживую / ⏸ Стоп. live — строка состояния живого режима."""
        t = lambda k, **kw: self.t(admin, k, **kw)  # noqa: E731
        path = accounts.state_dir(acc) / "userbot.log"
        tail = log_tail(path, filt)
        head = t("log_title", a=H(acc)) + f"  ·  {t('f_' + filt)}"
        if tail is None:
            body = H(t("no_log", f=path.name))
        else:
            body = f"<pre>{H(tail) if tail else H(t('log_empty'))}</pre>"
        text = head + ("\n" + live if live else "") + "\n" + body
        mark = lambda f: ("✓ " if f == filt else "") + t("f_" + f)  # noqa: E731
        on = admin in self.live and self.live[admin]["acc"] == acc
        rows = [[btn(mark(f), acc, "logs", f) for f in ("all", "chat", "err")],
                [btn(t("b_stop"), acc, "stop", filt) if on else btn(t("b_live"), acc, "live", filt),
                 btn("🔄", acc, "logs", filt), btn(t("b_menu"), acc, "menu")]]
        return text, rows

    async def live_loop(self, admin: int, acc: str, msg_id: int, filt: str) -> None:
        """Живой лог: то же сообщение правится раз в LOG_EVERY с, если в логе есть новое."""
        until = time.time() + LOG_LIVE_MIN * 60
        last = None
        try:
            while time.time() < until:
                text, rows = self.logs_view(admin, acc, filt, self.t(admin, "live_on", s=LOG_EVERY, m=LOG_LIVE_MIN))
                if text != last:
                    try:
                        await self.bot.edit_message(admin, msg_id, text, buttons=rows, parse_mode="html", link_preview=False)
                    except Exception as exc:  # noqa: BLE001
                        if "not modified" not in str(exc).lower():
                            log(f"живой лог остановлен: {exc}")   # сообщение удалили и т.п.
                            return
                    last = text
                await asyncio.sleep(LOG_EVERY)
            self.live.pop(admin, None)
            text, rows = self.logs_view(admin, acc, filt, self.t(admin, "live_timeout", m=LOG_LIVE_MIN))
            try:
                await self.bot.edit_message(admin, msg_id, text, buttons=rows, parse_mode="html", link_preview=False)
            except Exception:  # noqa: BLE001
                pass
        finally:
            if self.live.get(admin, {}).get("task") is asyncio.current_task():
                self.live.pop(admin, None)

    def stop_live(self, admin: int) -> dict | None:
        cur = self.live.pop(admin, None)
        if cur:
            cur["task"].cancel()
        return cur

    def lang_view(self, admin: int, acc: str) -> tuple[str, list]:
        cur = self.lang(admin)
        rows = [[btn(("✓ " if cur == "en" else "") + "🇬🇧 English", acc, "setlang", "en"),
                 btn(("✓ " if cur == "ru" else "") + "🇷🇺 Русский", acc, "setlang", "ru")],
                [btn(self.t(admin, "b_menu"), acc, "menu")]]
        return "🌐 <b>Language / Язык</b>", rows

    def card_text(self, admin: int, acc: str, no: int, d: dict, status: str = "") -> str:
        """Карточка черновика на языке админа (поля приходят из userbot)."""
        t = lambda k, **kw: self.t(admin, k, **kw)  # noqa: E731
        head = self.tag_acc(acc) + t("card_head", no=no, who=d.get("who", ""))
        if d.get("hint"):
            head += "\n" + t("card_hint", h=d["hint"])
        parts = [head]
        if d.get("document_review"):
            parts.append(label(self.lang(admin), "document_review"))
        if d.get("reply"):
            parts.append(d["reply"])
        for a in d.get("acts") or []:
            if a[0] == "media":
                parts.append(t("card_media", m=a[1]) + (t("card_cap", c=d["caption"]) if d.get("caption") else ""))
            else:
                parts.append(t("card_file" if a[0] == "send" else "card_create", f=a[1]))
        parts.append(f"— {status}" if status else t("card_help"))
        return "\n\n".join(parts)

    def card_buttons(self, admin: int, acc: str, no: int) -> list:
        return [[styled_button(self.t(admin, "b_card_send"), f"d|{acc}|ok|{no}".encode(), "success"),
                 btn(label(self.lang(admin),"edit"),acc,"editdraft",no)],
                [styled_button(self.t(admin, "b_card_redo"), f"d|{acc}|redo|{no}".encode()),
                 styled_button(self.t(admin, "b_card_no"), f"d|{acc}|no|{no}".encode(), "danger")]]

    async def screen(self, admin: int, name: str, event, edit: bool) -> None:
        acc = await self.acc_of(admin)
        if name == "language":
            text, rows = self.lang_view(admin, acc)
        else:
            view = {"menu": lambda: self.menu_view(admin), "status": lambda: self.status_view(admin, acc),
                    "chats": lambda: self.chats_view(admin, acc, 0), "drafts": lambda: self.drafts_view(admin, acc),
                    "accounts": lambda: self.accounts_view(admin)}
            text, rows = await view[name]()
        await self.show(event, text, rows, edit)

    # ── монитор: черновики и уведомления со всех аккаунтов ─────────────────
    async def monitor_loop(self) -> None:
        while True:
            for acc in await running():
                if acc not in self.monitor:
                    link = Link(acc, self.on_monitor, subscribe=True)
                    if await link.start():
                        self.monitor[acc] = link
                    else:
                        await link.close()
            await asyncio.sleep(20)

    async def on_monitor(self, acc: str, obj: dict) -> None:
        kind = obj.get("kind")
        if kind == "draft":
            no = int(obj.get("no", 0))
            d = obj.get("draft") or {"who": "?", "reply": obj.get("text", "")}
            for uid in self.recipients():
                for m in await self.send(uid, self.card_text(uid, acc, no, d), self.card_buttons(uid, acc, no)):
                    self.cards[m.id] = {"acc": acc, "no": no, "uid": uid, "draft": d}
            while len(self.cards) > 300:
                self.cards.pop(next(iter(self.cards)))
        elif kind == "draft_done":
            no, code = int(obj.get("no", 0)), obj.get("code") or "cancelled"
            for mid, c in list(self.cards.items()):
                if c["acc"] == acc and c["no"] == no:
                    status = self.t(c["uid"], f"done_{code}")
                    try:
                        await self.bot.edit_message(c["uid"], mid,
                                                    self.card_text(c["uid"], acc, no, c["draft"], status)[:4000],
                                                    buttons=None, parse_mode=None, link_preview=False)
                    except Exception:  # noqa: BLE001 — сообщение могли удалить
                        pass
                    self.cards.pop(mid, None)
        elif kind == "notify":
            if self.notify_level == "off" or (self.notify_level == "important" and not obj.get("important")):
                return
            for uid in self.recipients():
                await self.send(uid, self.tag_acc(acc) + obj.get("text", ""))

    # ── текстовые команды ──────────────────────────────────────────────────
    async def handle_line(self, admin: int, line: str) -> str:
        parts = line.split()
        cmd = parts[0].lower()
        if cmd in _ALL_SUFFIX and any(x.lower() == "all" for x in parts[1:]):
            parts = ["all", cmd] + [x for x in parts[1:] if x.lower() != "all"]   # restart all = all restart
            cmd = "all"
        elif cmd == "all" and len(parts) > 1 and parts[1].lower() == "logs":
            parts, cmd = ["logs"] + parts[2:], "logs"   # all logs — в боте лог одного аккаунта
        if cmd in ("help", "h", "?") and len(parts) == 1:
            # по-русски — ещё и полный список команд userbot (он сам по-русски)
            return self.t(admin, "help") + ("\n\n" + await self.ask(admin, "help") if self.lang(admin) == "ru" else "")
        if cmd == "use":
            if len(parts) < 2:
                return self.t(admin, "use_usage")
            if parts[1] not in accounts.list_accounts():
                return self.t(admin, "no_account", a=parts[1])
            return await self.use(admin, parts[1])
        if cmd == "all":
            rest = " ".join(parts[1:])
            if not rest:
                return self.t(admin, "all_usage")
            on = await running()
            if not on:
                return self.t(admin, "none_running")
            res = await asyncio.gather(*(self.run_on(admin, n, rest) for n in on))
            return "\n\n".join(f"── {n} ──\n{r}" for n, r in zip(on, res))
        if cmd == "logs":
            return await self.logs_text(admin, next((int(x) for x in parts[1:] if x.isdigit()), 30))
        if cmd in ("exit", "quit", "q", "clear"):
            return self.t(admin, "not_needed")
        return self.tag_acc(await self.acc_of(admin)) + await self.ask(admin, line)

    async def logs_text(self, admin: int, n: int) -> str:
        acc = await self.acc_of(admin)
        path = accounts.state_dir(acc) / "userbot.log"
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                tail = fh.readlines()[-min(n, 300):]
        except OSError:
            return self.t(admin, "no_log", f=path.name)
        return self.t(admin, "log_head", a=acc, n=len(tail)) + "\n" + "".join(tail).rstrip()

    @staticmethod
    def draft_line(no: int, text: str) -> str:
        low = text.strip().lower()
        if low in _DRAFT_OK:
            return f"ok {no}"
        if low in _DRAFT_FORCE:
            return f"ok! {no}"
        if low in _DRAFT_NO:
            return f"no {no}"
        first, _, rest = text.strip().partition(" ")
        if first.lower() in ("redo", "заново", "переделай", "перепиши"):
            return f"redo {no} {rest}".strip()
        return f"edit {no} {text.strip()}"

    def toast(self, admin: int, act: str, res: str, ok_text: str | None = None, **kw) -> str:
        """Короткий ответ на кнопку на языке админа. Если команда ответила неожиданно (ошибка) — её текст как есть.
        Успех узнаём по значку, с которого начинается ответ userbot."""
        icon = {"ok": "📤", "edit": "📤", "no": "🗑", "redo": "🔁", "undo!": "🗑", "mute": "🔇", "unmute": "🔈",
                "tell": "📝", "write": "✎", "note": "🧠", "pause": "⏸", "resume": "▶️", "appr": "⚙️", "sleep": "⚙️"}
        key = {"ok": "t_sending", "edit": "t_sending", "no": "t_dropped", "redo": "t_redo", "undo!": "t_deleted",
               "mute": "t_muted", "unmute": "t_unmuted", "tell": "t_tell_ok", "write": "t_write_ok",
               "note": "t_note_ok", "pause": "t_paused", "resume": "t_resumed"}
        if act == "ok" and "частичную отправку" in res:
            return label(self.lang(admin),"sent_check")
        if act == "ok" and "ok!" in res:
            return self.t(admin, "t_force", n=kw.get("n", ""))
        if act in icon and res.startswith(icon[act]):
            return ok_text or (self.t(admin, key[act], **kw) if act in key else res)
        return res

    async def on_message(self, event) -> None:
        if not await self.check(event):
            return
        text = (event.raw_text or "").strip()
        if not text:
            return
        admin = event.sender_id
        card = self.cards.get(event.message.reply_to_msg_id or 0)
        if card:   # ответ на карточку черновика: «+», «-», «redo …» или свой текст
            line = self.draft_line(card["no"], text)
            res = await self.run_on(admin, card["acc"], line)
            await self.send(admin, self.tag_acc(card["acc"])
                            + self.toast(admin, line.split()[0].rstrip("!"), res, n=card["no"]))
            return
        if text in KB_TEXT:            # кнопки внизу экрана (на любом из языков)
            self.pending.pop(admin, None)
            await self.screen(admin, KB_TEXT[text], event, edit=False)
            return
        if text.startswith("/"):
            self.pending.pop(admin, None)
            first, _, rest = text[1:].partition(" ")
            text = (first.split("@", 1)[0] + (" " + rest if rest else "")).strip()
            if not text:
                return
        low = text.lower()
        if low in ("cancel", "отмена"):
            await self.send(admin, self.t(admin, "t_cancelled" if self.pending.pop(admin, None) else "t_nothing"))
            return
        wait = self.pending.pop(admin, None)
        if low in ("menu","меню","start","panic","pause","resume","queue","stats","drafts","chats","status","accounts","help","tools","language","logs","ls"):
            wait = None
        if wait and wait["act"] == "edit":
            res = await self.run_on(admin, wait["acc"], f"edit {wait['cid']} {text}")
            await self.send(admin, self.toast(admin, "edit", res, n=wait["cid"]),
                            [[btn(self.t(admin,"b_drafts"), wait["acc"], "drafts")]])
            return
        if wait:                       # после «Указание» / «Написать» / «Память» — это и есть текст
            res = await self.run_on(admin, wait["acc"], f"{wait['act']} {wait['cid']} {text}")
            await self.send(admin, self.tag_acc(wait["acc"]) + self.toast(admin, wait["act"], res, name=wait["name"]),
                            [[btn(self.t(admin, "b_back_chat"), wait["acc"], "chat", wait["cid"])]])
            return
        if low == "start":
            await self.send(admin, self.t(admin, "start"), self.keyboard(admin))
            await self.screen(admin, "menu", event, edit=False)
            return
        if low in ("language", "lang", "язык"):
            await self.screen(admin, "language", event, edit=False)
            return
        if low.split()[0] in ("language", "lang", "язык") and low.split()[1:2] and low.split()[1] in LANGS:
            self.set_lang(admin, low.split()[1])
            await self.send(admin, self.t(admin, "lang_set"), self.keyboard(admin))
            return
        if low.split()[0] in ("logs", "log", "лог") and not any(x.isdigit() for x in low.split()[1:]):
            # logs — экран лога с фильтрами; logs live — сразу вживую; logs 100 — просто текстом (ниже)
            acc = await self.acc_of(admin)
            live = any(x in ("live", "вживую") for x in low.split()[1:])
            text, rows = self.logs_view(admin, acc, "all")
            sent = await self.send(admin, text, rows, html_mode=True)
            if live and sent:
                await self.start_live(admin, acc, "all", sent[0].id)
            return
        if low in ("queue", "stats", "tools"):
            acc = await self.acc_of(admin)
            view = {"queue": self.jobs_view, "stats": self.metrics_view, "tools": self.tools_view}[low]
            text, rows = await view(admin, acc)
            await self.show(event, text, rows, edit=False)
            return
        if low in ("menu", "меню", "status", "chats", "drafts", "accounts", "ls"):
            await self.screen(admin, {"меню": "menu", "ls": "chats"}.get(low, low), event, edit=False)
            return
        try:
            async with self.bot.action(admin, "typing"):
                res = await self.handle_line(admin, text)
        except Exception as exc:  # noqa: BLE001
            res = f"⚠️ {exc}"
        await self.send(admin, res)

    # ── кнопки ─────────────────────────────────────────────────────────────
    async def on_callback(self, event) -> None:
        if not await self.check(event):
            await event.answer("⛔")
            return
        admin = event.sender_id
        self.pending.pop(admin, None)
        parts = event.data.decode(errors="replace").split("|")
        try:
            if parts[0] == "d" and len(parts) == 4:     # кнопки черновика
                _, acc, act, no = parts
                res = await self.run_on(admin, acc, f"{act} {no}")
                await event.answer(short(self.toast(admin, act, res, n=no), 190))
                if event.message_id not in self.cards:  # нажато в списке «Черновики» — обновим его
                    text, rows = await self.drafts_view(admin, acc)
                    await self.show(event, text, rows, edit=True)
                return   # карточку черновика обновит итог (draft_done)
            if parts[0] == "u" and len(parts) == 4:
                await self.on_ui(event, admin, parts[1], parts[2], parts[3])
                return
            await event.answer()
        except Exception as exc:  # noqa: BLE001
            log(f"кнопка {parts}: {exc}")
            try:
                await event.answer(f"⚠️ {exc}"[:190], alert=True)
            except Exception:  # noqa: BLE001
                pass

    async def start_live(self, admin: int, acc: str, filt: str, msg_id: int) -> None:
        self.stop_live(admin)   # у админа один живой лог: новый заменяет старый
        self.live[admin] = {"msg": msg_id, "acc": acc, "filt": filt, "task": None}
        self.live[admin]["task"] = asyncio.create_task(self.live_loop(admin, acc, msg_id, filt))

    async def on_ui(self, event, admin: int, acc: str, act: str, arg: str) -> None:
        s = await self.session(admin)
        if act == "setlang" and arg in LANGS:
            self.set_lang(admin, arg)
            await event.answer(self.t(admin, "lang_set"))
            await self.send(admin, self.t(admin, "lang_set"), self.keyboard(admin))   # клавиатура — на новом языке
            text, rows = await self.menu_view(admin)
            await self.show(event, text, rows, edit=True)
            return
        if act == "lang":
            await event.answer()
            text, rows = self.lang_view(admin, acc)
            await self.show(event, text, rows, edit=True)
            return
        if act == "use":
            await event.answer(await self.use(admin, arg))
            text, rows = await self.menu_view(admin)
            await self.show(event, text, rows, edit=True)
            return
        if acc != s["account"] and act not in ("chat", "chats"):
            await self.use(admin, acc)   # кнопка из экрана другого аккаунта — переходим в него
        lang = self.lang(admin)
        number = int(arg) if arg.isdigit() else 0
        views = {"menu": lambda: self.menu_view(admin), "status": lambda: self.status_view(admin, acc),
                 "drafts": lambda: self.drafts_view(admin, acc, number), "accs": lambda: self.accounts_view(admin),
                 "draft": lambda: self.drafts_view(admin, acc, selected=number),
                 "metrics": lambda: self.metrics_view(admin, acc), "jobs": lambda: self.jobs_view(admin, acc, number),
                 "tools": lambda: self.tools_view(admin, acc)}
        if act in ("pauseq", "test_on", "test_off"):
            await event.answer()
            title = self.t(admin, "b_pause") if act=="pauseq" else label(lang,act)
            hint = {"pauseq":"pause_info", "test_on":"test_info", "test_off":"live_info"}[act]
            text = f"<b>{title}</b>  ·  <code>{H(acc)}</code>\n\n{label(lang,hint)}\n{label(lang,'clear_info')}"
            action = {"pauseq":"pause","test_on":"simon","test_off":"simoff"}[act]
            rows = [[btn(title,acc,action)], [btn(self.t(admin,"b_cancel"),acc,"menu")]]
            await self.show(event,text,rows,edit=True)
            return
        if act in ("simon", "simoff"):
            res = await self.run_on(admin,acc,"simulate " + ("on" if act=="simon" else "off"))
            await event.answer("" if res.startswith("симуляция") else short(res,180))
            text,rows = await self.menu_view(admin)
            await self.show(event,text,rows,edit=True)
            return
        if act in ("dropmedia","stopchat") and number:
            await event.answer()
            jobs = await self.data(admin,acc,"__jobs")
            job = next((j for j in jobs if (j.get("id")==number if act=="dropmedia" else j["uid"]==number and j["kind"] not in ("media","preview"))),None) if isinstance(jobs,list) else None
            if not job:
                text,rows = await self.jobs_view(admin,acc)
                await self.show(event,text,rows,edit=True)
                return
            question = label(lang,"ask_media") if act=="dropmedia" else label(lang,"ask_stop")
            action = "drop!" if act=="dropmedia" else "stop!"
            yes = label(lang,"cancel_job" if act=="dropmedia" else "stop_chat")
            text = f"<b>{H(job['who'])}</b>  ·  <code>{H(acc)}</code>\n{H(job.get('name',''))}\n{question}"
            rows = [[btn(yes,acc,action,number)],[btn(label(lang,"back"),acc,"jobs")]]
            await self.show(event,text,rows,edit=True)
            return
        if act in ("drop!","stop!") and number:
            cmd = f"cancel media {number}" if act=="drop!" else f"cancel {number}"
            res = await self.run_on(admin,acc,cmd)
            await event.answer(label(lang,"updated") if res.startswith(("задачи чата", "отложенная отправка отменена")) else short(res,180))
            text,rows = await self.jobs_view(admin,acc)
            await self.show(event,text,rows,edit=True)
            return
        if act in ("editdraft","draftfull") and number:
            data = await self.data(admin,acc,"__drafts")
            d = next((d for d in data if d["no"]==number),None) if isinstance(data,list) else None
            if not d or (act=="editdraft" and d.get("status")=="sending"):
                await event.answer(label(lang,"gone"))
                return
            await event.answer()
            if act=="draftfull":
                await self.send(admin,d["text"])
                return
            self.pending[admin] = {"act":"edit", "cid":number, "acc":acc, "name":d["who"]}
            hint = "document_review" if d.get("document_review") else "edit_hint"
            text = f"<b>#{number} · {H(d['who'])}</b>\n\n{label(lang, hint)}"
            await self.send(admin,text,[[btn(self.t(admin,"b_cancel"),acc,"cancel",number)]],html_mode=True)
            return
        if act in ("approve","rewrite","reject","retry") and number:
            operation = {"approve":"ok","rewrite":"redo","reject":"no","retry":"ok!"}[act]
            res = await self.run_on(admin,acc,f"{operation} {number}")
            await event.answer(short(self.toast(admin,operation.rstrip("!"),res,n=number),180))
            text,rows = await self.drafts_view(admin,acc,selected=number if act in ("approve","retry") else None)
            await self.show(event,text,rows,edit=True)
            return
        if act in views:
            await event.answer()
            text, rows = await views[act]()
            await self.show(event, text, rows, edit=True)
            return
        if act == "chats":
            await event.answer()
            text, rows = await self.chats_view(admin, acc, int(arg or 0))
            await self.show(event, text, rows, edit=True)
            return
        cid = int(arg) if arg.lstrip("-").isdigit() else 0
        if act in ("pause", "resume"):
            await event.answer(short(self.toast(admin, act, await self.run_on(admin, acc, act)), 190))
            text, rows = await self.menu_view(admin)
            await self.show(event, text, rows, edit=True)
            return
        if act == "logs":   # из меню — новым сообщением (меню остаётся), из экрана лога — на месте
            await event.answer()
            in_log = arg in ("all", "chat", "err")
            filt = arg if in_log else "all"
            if in_log and admin in self.live and self.live[admin]["msg"] == event.message_id:
                await self.start_live(admin, acc, filt, event.message_id)
                return
            text, rows = self.logs_view(admin, acc, filt)
            if in_log:
                await self.show(event, text, rows, edit=True)
            else:
                await self.send(admin, text, rows, html_mode=True)
            return
        if act == "live":
            await event.answer(self.t(admin, "t_live_on"))
            await self.start_live(admin, acc, arg or "all", event.message_id)
            return
        if act == "stop":
            self.stop_live(admin)
            await event.answer(self.t(admin, "t_live_off"))
            text, rows = self.logs_view(admin, acc, arg or "all", self.t(admin, "live_off"))
            await self.show(event, text, rows, edit=True)
            return
        if act == "help":
            await event.answer()
            await self.send(admin, self.t(admin,"help"), [[btn(self.t(admin,"b_menu"),acc,"menu")]])
            return
        if act == "chat":
            await event.answer()
            text, rows = await self.chat_view(admin, acc, cid)
            await self.show(event, text, rows, edit=True)
            return
        if act in ("hist", "info"):
            await event.answer()
            await self.send(admin, await self.run_on(admin, acc, f"history {cid} 15" if act == "hist" else f"info {cid}"))
            return
        if act in ("watch", "unwatch"):
            if s["account"] != acc:
                await self.use(admin, acc)
            res = await self.sessions[admin]["link"].request(f"open {cid}" if act == "watch" else "close")
            await event.answer(self.t(admin, "t_watch" if act == "watch" else "t_unwatch"))
            if act == "watch":
                await self.send(admin, res)
            text, rows = await self.chat_view(admin, acc, cid)
            await self.show(event, text, rows, edit=True)
            return
        if act.startswith("ask_"):
            what = act[4:]
            c = await self.data(admin, acc, f"__chat {cid}")
            name = c.get("name", str(cid)) if isinstance(c, dict) else str(cid)
            self.pending[admin] = {"act": what, "acc": acc, "cid": cid, "name": name}
            await event.answer()
            await self.send(admin, self.t(admin, f"p_{what}", name=H(name)) + "\n\n" + self.t(admin, "p_next"),
                            [[btn(self.t(admin, "b_cancel"), acc, "cancel", cid)]], html_mode=True)
            return
        if act == "cancel":
            self.pending.pop(admin, None)
            await event.answer(self.t(admin, "t_cancelled"))
            try:
                await event.delete()
            except Exception:  # noqa: BLE001
                pass
            return
        if act == "undo":
            await event.answer()
            text, rows = await self.chat_view(admin, acc, cid, ask_undo=True)
            await self.show(event, text, rows, edit=True)
            return
        lines = {"undo!": f"undo {cid}", "mute": f"mute {cid}", "unmute": f"unmute {cid}"}
        ok_text = None
        if act in ("appr", "sleep"):
            c = await self.data(admin, acc, f"__chat {cid}")
            if act == "appr":
                lines[act] = f"approve {cid} {'off' if c.get('approve') else 'on'}"
                ok_text = self.t(admin, "t_appr_off" if c.get("approve") else "t_appr_on")
            else:
                lines[act] = f"set {cid} sleep {'-' if c.get('sleep_off') else 'off'}"
                ok_text = self.t(admin, "t_night_sleep" if c.get("sleep_off") else "t_night_reply")
        if act in lines:
            res = await self.run_on(admin, acc, lines[act])
            await event.answer(short(self.toast(admin, act, res, ok_text=ok_text), 190))
            text, rows = await self.chat_view(admin, acc, cid)
            await self.show(event, text, rows, edit=True)
            return
        await event.answer()

    # ── запуск ─────────────────────────────────────────────────────────────
    async def serve(self) -> None:
        session = accounts.state_dir(accounts.MAIN) / f"control_bot_{self.tag}"
        self.bot = TelegramClient(str(session), self.api_id, self.api_hash)
        self.bot.parse_mode = None   # текст как есть: в выводе команд бывают * _ ` [ ]
        await self.bot.start(bot_token=self.token)
        me = await self.bot.get_me()
        log(f"@{me.username} работает (аккаунт {self.own} держит бота)")
        # меню «/»: по умолчанию английское, у кого Telegram на русском — русское
        for code, lang in (("", "en"), ("ru", "ru")):
            try:
                await self.bot(functions.bots.SetBotCommandsRequest(
                    scope=types.BotCommandScopeDefault(), lang_code=code,
                    commands=[types.BotCommand(c, d) for c, d in MENU[lang]]))
            except Exception as exc:  # noqa: BLE001
                log(f"меню команд ({lang}) не задал: {exc}")
        self.bot.add_event_handler(self.on_message, events.NewMessage(incoming=True, func=lambda e: e.is_private))
        self.bot.add_event_handler(self.on_callback, events.CallbackQuery())
        mon = asyncio.create_task(self.monitor_loop())
        try:
            await self.bot.run_until_disconnected()
        finally:
            mon.cancel()
            for admin in list(self.live):
                self.stop_live(admin)
            for link in list(self.monitor.values()) + [s["link"] for s in self.sessions.values() if s["link"]]:
                await link.close()
            self.monitor.clear()
            self.sessions.clear()

    async def run(self) -> None:
        """Бота держит один процесс: кто взял блокировку, тот и запускает; остальные ждут."""
        lock_path = accounts.state_dir(accounts.MAIN) / f"control_bot_{self.tag}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        waiting_said = False
        while True:
            fh = open(lock_path, "w")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                if not waiting_said:
                    log("бота держит другой аккаунт — подхвачу, если тот остановится")
                    waiting_said = True
                await asyncio.sleep(30)
                continue
            try:
                await self.serve()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                name = type(exc).__name__
                if "Token" in name or "token" in str(exc).lower():
                    log(f"токен не подходит ({name}: {exc}) — проверь CONTROL_BOT_TOKEN, бот выключен")
                    fh.close()
                    return
                log(f"упал: {name}: {exc} — перезапуск через 30 с")
            finally:
                if self.bot:
                    try:
                        await self.bot.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
            fh.close()
            await asyncio.sleep(30)
