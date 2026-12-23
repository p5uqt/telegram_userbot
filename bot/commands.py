"""Команды ub / «Избранного» / бота управления."""
import asyncio
import json
import re
import sys
import time

from telethon.tl.types import User

from . import (
    app,
    control,
    delivery,
    drafts,
    handlers,
    llm,
    memory,
    monitor,
    mymedia,
    operations,
    recognize,
    responder,
)
from .config import (
    ACCOUNT,
    ANON_NAME,
    CFG,
    MEDIA_KINDS,
    PERSONA_FILE,
    PERSONALITY_FILE,
    P,
    _rel,
    persona_src,
)
from .shared import (
    CONTROL_CONNS,
    anon_touch,
    client,
    display_name,
    is_anon_bot,
    manual_during,
    notify,
    owner_hints,
    rt,
    spawn,
    tg,
    tg_iter,
    worker_started,
    worker_users,
)
from .store import (
    _OFF,
    _ON,
    CHAT_KEYS,
    SLEEP,
    allowed,
    chat_cfg,
    chat_value_text,
    is_bot_msg,
    needs_approval,
    parse_chat_value,
    save_state,
    sleep_until,
    state,
)


# ── прочее для команд ───────────────────────────────────────────────────────
async def name_of(uid: int | str) -> str:
    """Имя человека по id для status (из кэша сессии; не нашёлся — сам id)."""
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return str(uid)
    u = worker_users.get(uid) or next((x for x in _last_chats if x.id == uid), None)
    if u is None:
        try:
            u = await tg(client.get_entity(uid), 10)
        except Exception:  # noqa: BLE001
            return str(uid)
    return who_name(u) if isinstance(u, User) else str(uid)


async def allow_overview() -> str:
    env = ", ".join(sorted(CFG["allow"])) or "—"
    added = ", ".join(state["allow_add"].values()) or "—"
    removed = ", ".join(state["allow_del"].values()) or "—"
    return (f"белый список:\n  из .env (ALLOW_USERS): {env}\n  добавлены командой allow: {added}\n"
            f"  убраны командой deny: {removed}\n  не-контакты (ALLOW_NON_CONTACTS): "
            f"{'да' if CFG['allow_non_contacts'] else 'нет'}\n"
            "allow <кто> — отвечать ему, deny <кто> — не отвечать (без перезапуска, главнее .env)")


def sleep_text() -> str:
    if not SLEEP:
        return "выключен" + (f" (SLEEP_HOURS={CFG['sleep']!r} не понял)" if CFG["sleep"] else "")
    a, b = SLEEP
    span = f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}"
    until = sleep_until()
    return span + (f", сейчас сплю до {time.strftime('%H:%M', time.localtime(until))}" if until else "")


# ── reset: изменения командами поверх .env ──────────────────────────────────
_RESET_PARTS = ("approve", "allow", "chats", "mute", "all")
_RESET_ALIASES = {"set": "chats", "чаты": "chats", "deny": "allow", "unmute": "mute", "всё": "all", "все": "all"}


async def overrides_text() -> str:
    """Всё, что сейчас изменено командами ub поверх .env (state.json)."""
    rows = []
    if "approve_default" in state:
        rows.append(f"approve (всем): {'on' if state['approve_default'] else 'off'} — в .env APPROVE="
                    f"{1 if CFG['approve'] else 0}   → reset approve")
    if state["allow_add"]:
        rows.append(f"allow (добавлены): {', '.join(state['allow_add'].values())}   → reset allow")
    if state["allow_del"]:
        rows.append(f"deny (убраны): {', '.join(state['allow_del'].values())}   → reset allow")
    for cid, cfg in list(state["chat_cfg"].items()):
        vals = ", ".join(f"{k} {chat_value_text(k, v)}" for k, v in cfg.items())
        rows.append(f"set {await name_of(cid)}: {vals}   → reset @ник / reset chats")
    if state["muted"]:
        rows.append(f"mute: {', '.join([await name_of(i) for i in state['muted']])}   → reset mute")
    if state["paused"]:
        rows.append("pause: бот на паузе   → resume")
    if not rows:
        return "командами ничего не изменено — всё как в .env"
    resettable = "approve_default" in state or state["allow_add"] or state["allow_del"] or state["chat_cfg"]
    return ("изменено командами (главнее .env):\n  " + "\n  ".join(rows)
            + ("\n\nreset all — сбросить approve, allow и chats" if resettable else ""))


def _reset_part(part: str) -> str:
    if part == "approve":
        n = sum(1 for cfg in state["chat_cfg"].values() if "approve" in cfg)
        state.pop("approve_default", None)
        for cid in list(state["chat_cfg"]):
            state["chat_cfg"][cid].pop("approve", None)
            if not state["chat_cfg"][cid]:
                del state["chat_cfg"][cid]
        return f"approve — снова по .env (APPROVE={1 if CFG['approve'] else 0}), снято в чатах: {n}"
    if part == "allow":
        n = len(state["allow_add"]) + len(state["allow_del"])
        state["allow_add"].clear()
        state["allow_del"].clear()
        return f"белый список — снова только ALLOW_USERS из .env (снято изменений: {n})"
    if part == "chats":
        n = len(state["chat_cfg"])
        state["chat_cfg"].clear()
        return f"настройки чатов (set) сброшены: {n}"
    n = len(state["muted"])
    state["muted"] = []
    return f"mute снят со всех: {n}"


async def reset_command(args: list[str], current: User | None) -> str:
    words = [_RESET_ALIASES.get(a.lower(), a.lower()) for a in args]
    if not args:
        return await overrides_text()
    if words[0] in _RESET_PARTS:
        part = words[0]
        if part == "all":
            if not any(w in ("yes", "да", "y") for w in words[1:]):
                return (await overrides_text()
                        + "\n\nСбросить approve, allow и chats к .env? Повтори: reset all yes (mute и pause не трогаю)")
            out = [_reset_part(x) for x in ("approve", "allow", "chats")]
        else:
            out = [_reset_part(part)]
        save_state()
        print(f"[reset] {' '.join(args)}")
        return "↩️ " + "\n↩️ ".join(out)
    user, _, err = await _target(args, current, False, name_only=True)
    if err:
        return err
    uid = str(user.id)
    changed = []
    if state["chat_cfg"].pop(uid, None):
        changed.append("set и approve")
    if state["allow_add"].pop(uid, None):
        changed.append("allow")
    if state["allow_del"].pop(uid, None):
        changed.append("deny")
    if not changed:
        return f"{who_name(user)}: командами ничего не менялось — всё как в .env"
    save_state()
    return f"↩️ {who_name(user)}: сброшено ({', '.join(changed)}) — теперь как в .env" + (
        "\n(mute не трогал — unmute)" if uid in state["muted"] else "")


# ── команды: общие для ./ub и «Избранного» (.ub ...) ────────────────────
# (команда, аргументы, описание, только в ub)
COMMANDS = operations.COMMANDS + [
    ("help", "[команда]", "эта справка; help <команда> — подробно", False),
    ("status", "", "состояние бота: пауза, белый список, заглушённые, указания", False),
    ("chats", "[n]", "последние личные чаты (по умолчанию 15) с номерами для open", False),
    ("open", "<кто>", "открыть чат (или cd <кто>): @ник, ник/имя без @, номер из ls, id", True),
    ("close", "", "закрыть открытый чат (или cd, cd ..)", True),
    ("history", "[кто] [n]", "последние n сообщений (по умолчанию 20)", False),
    ("tell", "[кто] <текст>", "указание боту: тема, вопрос, «скинь фото кота» — выполнит своими словами", False),
    ("forget", "[кто]", "отменить указание", False),
    ("info", "[кто]", "сведения о человеке из памяти (шапка state/contacts/<id>.md); без <кто> — список всех", False),
    ("note", "[кто] [текст]", "память о человеке: запомнить/исправить/забыть факт или установку; ему ничего не пишет", False),
    ("sync", "[кто|all] [full]", "дописать переписку в память; all — со всеми, full — перечитать с начала", False),
    ("write", "[кто] <текст>", "написать сообщение от себя (бот уступит тебе на TAKEOVER_MINUTES)", False),
    ("send", "[кто] <файл>", "сразу отправить медиа из media/ без модели", False),
    ("media", "", "список медиа с описаниями", False),
    ("undo", "[кто] [n]", "удалить у обоих последний ответ бота (или n последних его сообщений)", False),
    ("drafts", "", "черновики, ждущие подтверждения", False),
    ("ok", "[N]", "отправить черновик N (без N — последний / открытого чата); ok! — даже если он дописал", False),
    ("edit", "[N] <текст>", "отправить свой текст вместо черновика", False),
    ("no", "[N]", "не отправлять черновик", False),
    ("redo", "[N] [указание]", "переписать черновик (можно сказать, что иначе)", False),
    ("approve", "[кто] [on|off]", "ответы только после твоего подтверждения: чату или всем (без <кто>)", False),
    ("set", "[кто] [ключ значение]", "настройки чата: approve, delay, limit, media, tone, sleep", False),
    ("allow", "[кто]", "отвечать человеку (без перезапуска); без <кто> — белый список", False),
    ("reset", "[кто|что|all]", "что изменено командами поверх .env; сбросить к значениям из .env", False),
    ("deny", "[кто]", "не отвечать человеку, даже если он в ALLOW_USERS", False),
    ("restart", "[cancel]", "перезапустить бота, когда закончит думать; все аккаунты — restart all", False),
    ("pause", "", "поставить все автоответы на паузу", False),
    ("resume", "", "снять с паузы", False),
    ("mute", "[кто]", "не отвечать этому человеку", False),
    ("unmute", "[кто]", "снова отвечать", False),
]
HELP_DETAILS = {
    "кто": "<кто> — @username, числовой id, номер из списка chats, имя или ник без @ из твоих чатов "
           "(как в open), или anon (анонимный чат). Если чат открыт (open), <кто> можно не писать — "
           "берётся открытый.",
    "undo": "Удаляет у обоих сообщения, которые отправил бот (не твои).\n"
            "  undo            последний ответ бота целиком (все его сообщения, опечатку, медиа)\n"
            "  undo 3          три последних сообщения бота в открытом чате\n"
            "  undo @masha 2   то же для другого чата\n"
            "Его сообщение после этого снова «без ответа»: бот ответит, когда он напишет ещё, "
            "или сразу — tell <как ответить>.",
    "approve": "Ответы не уходят сами: черновик приходит в «Избранное» (и сюда, в ub), решаешь ты.\n"
               "  approve on / off          всем чатам (без открытого чата; по умолчанию — APPROVE в .env)\n"
               "  approve @masha on / off   одному чату, главнее общего (в открытом чате — без @masha);\n"
               "                            approve @masha - — как у всех\n"
               "  approve                   показать, где включено\n"
               "Дальше: drafts — список; ok [N] — отправить; edit [N] <текст> — отправить свой текст; "
               "no [N] — не отправлять; redo [N] [что иначе] — переписать.\n"
               "С телефона: ответь (reply) на карточку черновика в «Избранном» — «+», «-», «redo …» "
               "или сразу свой текст. Пока черновик ждёт, у собеседника нет ни «прочитано», ни «печатает». "
               "Если он дописал после черновика, бот готовит новый (старый заменяется), а ok старого "
               "попросит подтвердить: ok! N. Ты написал в чат сам — черновик отменяется.",
    "set": "Настройки одного чата, главнее .env. Хранятся в state.json, перезапуск не нужен.\n"
           + "\n".join(f"  {k:<8} {v}" for k, v in CHAT_KEYS.items()) + "\n"
           "Примеры: set @masha delay 5-20 · set limit 5 (в открытом чате) · set @masha media photo,voice · "
           "set @masha tone серьёзнее, без подколов · set @boss sleep off\n"
           "set <кто> — показать; set <кто> <ключ> - — вернуть как в .env.",
    "allow": "allow @masha — бот отвечает ей, даже если её нет в ALLOW_USERS (и снимает mute).\n"
             "deny @masha — не отвечает, даже если она в ALLOW_USERS или ALLOW_NON_CONTACTS=1.\n"
             "Без перезапуска, хранится в state.json. allow без <кто> — весь белый список.\n"
             "В режиме анонимного чата (ANON_BOT) белый список не используется.",
    "tell": "Пример: tell @masha переведи разговор на концерт в субботу\n"
            "Собеседник указание не видит. Если он молчит — бот напишет сам и сразу. Если бот как раз "
            "думает — ответ переделается с указанием. Новое указание заменяет старое, невыполненное "
            "забывается через 30 мин. Медиа по указанию уходит даже при выключенном MEDIA_SEND.",
    "send": "Пример: send @masha cat.jpg   (имя файла или путь от media/, список — media)",
    "write": "Пример: write привет, это я сам\nСообщение уходит от тебя, как будто ты написал с телефона: "
             "бот это заметит и замолчит в этом чате на TAKEOVER_MINUTES.",
    "sync": "Дописывает в память о человеке (state/contacts/<id>.md) то, что было в чате без бота. "
            "Никому ничего не пишет.\n"
            "  sync <кто>        только новые сообщения этого человека\n"
            "  sync all          то же со всеми, о ком уже есть память, и людьми из белого списка\n"
            "  sync <кто> full   перечитать ВСЮ переписку с начала и построить заметку заново\n"
            "  sync all full     то же со всеми (долго: модель занята, ответы ждут в очереди)\n"
            "full стирает прежнюю заметку модели; то, что ты сказал сам (note), остаётся. Идёт в фоне, "
            "ход виден в логе ([memory]). Старая переписка сверх MEMORY_LOG_LINES уходит в contacts/archive/.",
    "restart": "Нужен после правки personality.toml, .env или кода. Ждёт, пока бот допишет все ответы, которые сейчас генерирует; новые в это время не "
               "начинает. Потом перезапускается (нужен ./run.sh или systemd), ub переподключится сам.\n"
               "persona.md и media/media.toml перезапуск НЕ нужен — они перечитываются на каждый ответ.\n"
               "restart cancel — отменить, пока не перезапустился.\n"
               "Перезапускает только текущий аккаунт (в ub — тот, что в приглашении ub[имя]>). Все аккаунты "
               "сразу — all restart (только в ub): каждый дождётся своих ответов; all restart cancel — отменить.\n"
               "Новый аккаунт, подключённый после запуска, так не подхватится — exit и снова ./run.sh.",
    "note": "Примеры (в открытом чате — без <кто>):\n"
            "  note она не Аня, а Андрей\n"
            "  note забудь, что ему нравится аниме\n"
            "  note настойчивее пытайся узнать его фамилию\n"
            "  note                — показать, что бот о нём помнит\n"
            "Правит память в state/contacts/<id>.md и ничего не отправляет: бот учтёт это, когда будет "
            "отвечать в следующий раз. В отличие от tell, действует постоянно и переживает перезапуск. "
            "Сказанное тобой хранится отдельно («от тебя») и главнее заметок из переписки; автосводка его "
            "не затирает. Отменить — тоже словами: note забудь про фамилию.",
    "open": "Пример: open @masha   open masha   open Маша Иванова   cd 3   (номер из ls)\nПосле open команды tell/write/send/... "
            "можно писать без <кто>, а в чате видно: ← он, → бот, ✎ ты сам.",
}
for _c in ("drafts", "ok", "edit", "no", "redo"):
    HELP_DETAILS[_c] = HELP_DETAILS["approve"]
HELP_DETAILS["deny"] = HELP_DETAILS["allow"]
HELP_DETAILS["reset"] = (
    "Команды ub (approve, allow/deny, set, mute) сохраняются в state.json и главнее .env. reset показывает "
    "их и возвращает как в .env.\n"
    "  reset               показать всё, что изменено командами (ничего не сбрасывает)\n"
    "  reset @masha        всё по одному человеку: его set, approve, allow/deny\n"
    "  reset approve       подтверждение: общее и во всех чатах — снова по APPROVE из .env\n"
    "  reset allow         белый список — снова только ALLOW_USERS из .env\n"
    "  reset chats         настройки set во всех чатах\n"
    "  reset mute          снять mute со всех\n"
    "  reset all           approve + allow + chats (mute и pause не трогает); спросит подтверждение: reset all yes\n"
    "Черновики, которые уже ждут, остаются: ok / no.")
_last_chats: list[User] = []   # номера для «open 3»


def help_text(cmd: str = "", console: bool = True) -> str:
    pre = "" if console else ".ub "
    if cmd:
        c = next((c for c in COMMANDS if c[0] == cmd), None)
        if not c:
            return f"нет команды «{cmd}» — help"
        return (f"{'' if console else 'ℹ️ '}{pre}{c[0]} {c[1]}\n  {c[2]}"
                + (f"\n{HELP_DETAILS[cmd]}" if cmd in HELP_DETAILS else "")
                + ("" if console or not c[3] else "\n(только в ub)"))
    rows = [f"  {pre}{name} {args}".ljust(30) + f" {desc}"
            for name, args, desc, only_console in COMMANDS if console or not only_console]
    who = HELP_DETAILS["кто"] if console else HELP_DETAILS["кто"].split(" Если чат открыт")[0]
    return "Команды:\n" + "\n".join(rows) + "\n\n" + who + f"\nПодробнее: {pre}help <команда>"


def _looks_like_target(tok: str) -> bool:
    return tok.startswith("@") or tok.lstrip("-").isdigit() or tok.lower() in ("anon", "аноним", "анон")


async def find_by_name(query: str) -> tuple[User | None, str]:
    """Поиск среди своих личных чатов по имени или нику без @: сначала точное совпадение,
    потом начало имени, потом кусок. → (пользователь, ошибка)."""
    q = " ".join(query.lower().split())
    if not q:
        return None, "кого открыть?"
    users: list[User] = []
    for d in await tg_iter(client.iter_dialogs(limit=200)):
        u = d.entity
        if isinstance(u, User) and not u.is_self and (not u.bot or is_anon_bot(u)):
            users.append(u)
    for u in _last_chats:
        if all(u.id != x.id for x in users):
            users.append(u)

    def names(u: User) -> list[str]:
        return [x.lower() for x in (display_name(u), u.first_name or "", u.username or "") if x]

    for test in (lambda n: n == q, lambda n: n.startswith(q), lambda n: q in n):
        hits = [u for u in users if any(test(n) for n in names(u))]
        if len(hits) == 1:
            return hits[0], ""
        if hits:
            return None, (f"под «{query}» подходят несколько, уточни (или open <номер> из ls):\n"
                          + "\n".join(f"  {who_name(u)} — id {u.id}" for u in hits[:10]))
    return None, f"не нашёл {query}"


async def resolve_chat(arg: str) -> User | None:
    """@username / id / номер из chats / anon → пользователь (в личке chat_id == user.id)."""
    user, _ = await resolve_chat_ex(arg)
    return user


async def resolve_chat_ex(arg: str) -> tuple[User | None, str]:
    """Как resolve_chat, но понимает ещё имя/ник без @ (как в ls) и объясняет, что не так."""
    arg = arg.strip()
    if arg.isdigit() and 0 < int(arg) <= len(_last_chats) and int(arg) < 1000:
        return _last_chats[int(arg) - 1], ""
    if arg.lower() in ("anon", "аноним", "анон"):
        if not CFG["anon_bot"]:
            return None, "анонимный чат не настроен (ANON_BOT в .env)"
        arg = CFG["anon_bot"]
    if arg.startswith("@") or arg.lstrip("-").isdigit() or arg == CFG["anon_bot"]:
        try:
            ent = await tg(client.get_entity(int(arg) if arg.lstrip("-").isdigit() else arg))
        except Exception:  # noqa: BLE001
            return None, f"не нашёл {arg}"
        return (ent, "") if isinstance(ent, User) else (None, f"{arg} — не личный чат")
    # без @: сначала имя/ник среди своих чатов (Ar44y, Alexej Alexej), потом — как @username
    user, err = await find_by_name(arg)
    if user or "несколько" in err:
        return user, err
    if " " not in arg:
        try:
            ent = await tg(client.get_entity(arg))
            if isinstance(ent, User):
                return ent, ""
        except Exception:  # noqa: BLE001
            pass
    return None, err


_NO_TARGET = "кому? укажи @username / id / имя из своих чатов / номер из chats, или сначала open"


async def _target(args: list[str], current: User | None, need_rest: bool,
                  name_only: bool = False) -> tuple[User | None, str, str]:
    """Разобрать «[кто] остальное». → (пользователь, остальной текст, ошибка).

    <кто> — @ник, id, номер из chats, anon, а ещё имя или ник без @ среди твоих чатов, как в open
    («tell masha привет», «mute Маша Иванова»). Имя ищем только в своих чатах, не глобально: иначе
    «tell hello …» нашло бы чужого @hello. name_only — все аргументы и есть <кто> (mute, info, undo…):
    тогда в открытом чате «mute petya» заглушит Петю, а не открытый чат."""
    if args and _looks_like_target(args[0]) and (len(args) > 1 or not need_rest or current is None):
        user = await resolve_chat(args[0])
        return user, " ".join(args[1:]), "" if user else f"не нашёл {args[0]}"
    if args and (name_only or current is None):
        # имя может быть из двух слов («Маша Иванова привет») — пробуем длинное, потом короткое
        spans = [len(args)] if name_only else \
            [k for k in (2, 1) if k < len(args) or (k == len(args) and not need_rest)]
        for k in spans:
            user, err = await find_by_name(" ".join(args[:k]))
            if user:
                return user, " ".join(args[k:]), ""
            if "несколько" in err:
                return None, "", err
        if name_only or not need_rest:
            return None, "", f"не нашёл «{' '.join(args)}» среди своих чатов — @ник, id или номер из chats"
        return None, "", _NO_TARGET
    if current is None:
        return None, "", _NO_TARGET
    return current, " ".join(args), ""


def keep_newlines(line: str, rest: str) -> str:
    """rest — последние слова команды line, склеенные через пробел (split() съел переносы строк).
    Возвращает тот же хвост прямо из line, с переносами: иначе многострочный write / tell / edit
    из бота управления или «Избранного» уходит одной строкой."""
    n = len(rest.split())
    if not n:
        return rest
    tail = re.split(r"\s+", line.strip(), maxsplit=len(line.split()) - n)[-1].strip()
    return tail if tail.split() == rest.split() else rest


def who_name(user: User) -> str:
    if is_anon_bot(user):
        return "анонимный чат"
    return display_name(user) + (f" (@{user.username})" if user.username else "")


def format_msg(m, name: str) -> str:
    stamp = m.date.astimezone().strftime("%d.%m %H:%M")
    if m.out:
        body = mymedia.media_history_label(m.chat_id, m.id) or recognize.describe(m)
        arrow = "→ бот" if is_bot_msg(m.chat_id, m.id) else "✎ ты"
    else:
        body, arrow = recognize.describe(m), f"← {name}"
    body = recognize.PHOTO_TAG_RE.sub(recognize.media_plain, body or "")
    return f"[{stamp}] {arrow}: {body}"


RESTART = {"pending": False, "exit": False}
RESTART_CODE = 75   # run.sh: перезапуск по команде — без 5-секундной паузы


async def restart_when_idle() -> None:
    """Ждём, пока ни один ответ не «думает», и выходим — run.sh / systemd поднимут бота заново."""
    while RESTART["pending"]:
        if not worker_started and not any(d.get("status") == "sending" for d in state["drafts"]):
            print("[userbot] перезапуск по команде restart")
            save_state()
            RESTART["exit"] = True
            # сначала закрываем управление — чтобы ub не подключился к уходящему процессу
            if rt.control_server:
                rt.control_server.close()
            control.CONTROL_SOCK.unlink(missing_ok=True)
            for conn in list(CONTROL_CONNS):
                conn["writer"].close()
            await client.disconnect()
            return
        await asyncio.sleep(0.5)


async def send_media_now(chat_id: int, user: User, it: dict) -> None:
    anon = is_anon_bot(user)
    name = ANON_NAME if anon else display_name(user)
    try:
        await mymedia._deliver_media(chat_id, it, name, state.get("anon_partner") if anon else None, force=True)
    except Exception as exc:  # noqa: BLE001
        mymedia.media_sent_in(chat_id).pop(it["name"], None)
        await notify(f"⚠️ не смог отправить {it['name']}: {exc}", important=True)


def _chat_item(u: User, d=None) -> dict:
    last = d.message if d is not None else None
    preview = " ".join(recognize.PHOTO_TAG_RE.sub(recognize.media_plain, recognize.describe(last) if last else "").split())[:60]
    return {"id": u.id, "name": who_name(u), "muted": str(u.id) in state["muted"], "hint": u.id in owner_hints,
            "thinking": u.id in worker_started, "unread": d.unread_count if d is not None else 0,
            "draft": any(x["chat_id"] == u.id for x in state["drafts"]),
            "out": bool(last and last.out), "preview": preview}


def panel_data() -> dict:
    """Снимок без сетевых вызовов для главного меню обоих клиентов."""
    until = sleep_until()
    a,b = SLEEP or (0,0)
    return {
        "account": ACCOUNT, "me": display_name(rt.me) if rt.me else ACCOUNT,
        "paused": state["paused"], "simulate": state.get("simulate", False),
        "asleep": bool(until), "sleep_until": time.strftime("%H:%M", time.localtime(until)) if until else "",
        "approve": bool(state.get("approve_default", CFG["approve"])),
        "custom_approval": any(v.get("approve") for v in state["chat_cfg"].values()),
        "takeover": CFG["anon_takeover_min"] if CFG["anon_bot"] else CFG["takeover_min"],
        "drafts": len(state["drafts"]), "failed": sum(d.get("status") == "failed" for d in state["drafts"]),
        "thinking": len(worker_started), "media_queue": len(state["media_queue"]),
        "queue": llm.LLM_QUEUE["waiting"], "anon": CFG["anon_bot"],
        "sleep_on": bool(SLEEP), "sleep_span": f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}" if SLEEP else "",
    }


async def data_command(cmd: str, args: list[str]) -> str:
    """__summary / __chats [сдвиг] [n] / __chat <id> / __drafts — для кнопок бота управления."""
    if cmd == "__metrics":
        rows = await monitor.daily()
        return json.dumps({"error": monitor.error} if monitor.error else
                          {k: {"n": n, "seconds": sec, "tokens": tokens} for k, n, sec, tokens in rows})
    if cmd == "__jobs":
        from .shared import workers
        jobs = []
        for uid in sorted(set(workers) | set(responder._recheck) | set(delivery.pending)):
            kind = "reply" if uid in workers else "recheck" if uid in responder._recheck else "task"
            jobs.append({"kind": kind, "uid": uid, "who": display_name(worker_users[uid]) if uid in worker_users else str(uid)})
        for e in state["media_queue"]:
            jobs.append({"kind": "media", "uid": e["chat_id"], "who": e["who"], "name": e["name"],
                         "id": e["id"], "due": e["due"]})
        for uid, text, media in reversed(operations.previews):
            jobs.append({"kind": "preview", "uid": uid, "who": str(uid), "name": " ".join([text, *media])})
        return json.dumps(jobs, ensure_ascii=False)
    if cmd == "__panel":
        return json.dumps(panel_data(), ensure_ascii=False)
    if cmd == "__summary":
        async def names(ids) -> list[str]:
            values = list(ids)
            result = [await name_of(i) for i in values[:12]]
            if len(values)>12:
                result.append(f"+{len(values)-12}")
            return result
        return json.dumps({
            **panel_data(), "persona": P["name"],
            "sleep": sleep_text(),
            "approve_chats": await names(k for k, v in list(state["chat_cfg"].items()) if v.get("approve")),
            "thinking_names": await names(worker_started),
            "whitelist": sorted(CFG["allow"]),
            "allow_add": list(state["allow_add"].values()), "allow_del": list(state["allow_del"].values()),
            "non_contacts": CFG["allow_non_contacts"], "muted": await names(state["muted"]),
            "hints": await names(owner_hints), "slots": llm.LLM_SLOTS,
            "media": sorted(mymedia.MEDIA_SEND), "media_self": mymedia.MEDIA_SELF,
            "calls": CFG["calls"], "notify": CFG["notify"], "chat_cfg": len(state["chat_cfg"]),
        }, ensure_ascii=False)
    if cmd == "__chats":
        off = int(args[0]) if args and args[0].isdigit() else 0
        n = int(args[1]) if len(args) > 1 and args[1].isdigit() else 8
        users, items = [], []
        for d in await tg_iter(client.iter_dialogs(limit=80)):
            u = d.entity
            if not isinstance(u, User) or u.is_self or (u.bot and not is_anon_bot(u)):
                continue
            users.append(u)
            items.append(_chat_item(u, d))
        _last_chats[:] = users
        return json.dumps({"items": items[off:off + n], "more": len(items) > off + n, "total": len(items)},
                          ensure_ascii=False)
    if cmd == "__chat":
        user = await resolve_chat(args[0]) if args else None
        if not user:
            return json.dumps({"error": "не нашёл чат"}, ensure_ascii=False)
        cfg = chat_cfg(user.id)
        hint = owner_hints.get(user.id)
        draft = next((x for x in state["drafts"] if x["chat_id"] == user.id), None)
        return json.dumps({**_chat_item(user), "allowed": allowed(user), "anon": is_anon_bot(user),
                           "approve": needs_approval(user.id), "approve_own": cfg.get("approve"),
                           "sleep_on": bool(SLEEP), "sleep_off": cfg.get("sleep") is False,
                           "hint_text": hint[0] if hint else "", "draft_no": draft["no"] if draft else None,
                           "settings": {k: chat_value_text(k, v) for k, v in cfg.items()}}, ensure_ascii=False)
    if cmd == "__drafts":
        return json.dumps([{"no": d["no"], "who": d["who"], "chat_id": d["chat_id"],
                            "status": d.get("status", "pending"), "document_review": d.get("document_review", False),
                            "text": d.get("edit") or d["reply"] or d.get("caption") or "", "media": [a[1] for a in d["acts"]],
                            "age_min": int((time.time() - d["created"]) // 60)} for d in state["drafts"]],
                          ensure_ascii=False)
    return json.dumps({"error": f"нет команды {cmd}"}, ensure_ascii=False)


async def run_command(line: str, current: User | None = None, console: bool = False) -> str:
    """Выполнить команду (без префикса .ub). Возвращает текст ответа."""
    parts = line.split()
    cmd = (parts[0] if parts else "status").lower()
    args = parts[1:]
    aliases = {"тема": "tell", "скажи": "tell", "забудь": "forget", "напиши": "write", "запомни": "note", "?": "help",
               "инфо": "info", "whois": "info", "кто": "info",
               "quit": "exit", "q": "exit", "h": "help", "ls": "chats"}
    if cmd == "забудь" and args and not (len(args) == 1 and _looks_like_target(args[0])):
        cmd, args = "note", ([] if current else args[:1]) + ["забудь"] + (args if current else args[1:])
        if not current and not _looks_like_target(args[0]):
            return "о ком забыть? забудь @username <что>, или сначала open"
    cmd = aliases.get(cmd, cmd)
    if not console and any(c[0] == cmd and c[3] for c in COMMANDS):
        return f"«{cmd}» работает только в ub (./ub в терминале)"
    if cmd in operations.NAMES:
        return await operations.run(cmd, args, current)
    if cmd == "help":
        return help_text(args[0].lower() if args else "", console)
    if cmd.startswith("__"):   # служебные команды для бота управления: данные в JSON, в справке их нет
        return await data_command(cmd, args)
    if cmd == "status":
        async def names(ids) -> str:
            snapshot = list(ids)   # пока ждём имена, бот может начать/закончить ответ — словарь изменится
            return ", ".join([await name_of(i) for i in snapshot]) or "—"
        acc = (f"аккаунт: {ACCOUNT}" + (f" ({display_name(rt.me)})" if rt.me else "")
               + f"\nличность: {P['name']} (поведение — {persona_src(PERSONALITY_FILE)}, "
               f"о себе — {persona_src(PERSONA_FILE)}, медиа — {persona_src(mymedia.MEDIA_DIR)})")
        q = llm.LLM_QUEUE["waiting"]
        allow_extra = "".join(
            [f" + {', '.join(state['allow_add'].values())}" if state["allow_add"] else "",
             f" − {', '.join(state['allow_del'].values())}" if state["allow_del"] else ""])
        approve_chats = [k for k, v in state["chat_cfg"].items() if v.get("approve")]
        approve_all = state.get("approve_default", CFG["approve"])
        target = "«Избранное»" if rt.notify_target == "me" else CFG["notify_chat"]
        return (f"{'⏸ пауза' if state['paused'] else '▶️ работает'}\n{acc}\n"
                f"модель: {'ждёт очереди ' + str(q) if q else 'свободна' if llm.LLM_SLOTS else 'без очереди'}\n"
                f"белый список: {', '.join(sorted(CFG['allow'])) or '—'}{allow_extra}\n"
                f"не-контакты: {'да' if CFG['allow_non_contacts'] else 'нет'}\n"
                f"анонимный чат: {'@' + CFG['anon_bot'] if CFG['anon_bot'] else '—'}\n"
                f"заглушены: {await names(state['muted'])}\n"
                f"указания: {await names(owner_hints)}\n"
                f"сон: {sleep_text()}\n"
                f"подтверждение: {'всё' if approve_all else 'выкл'}"
                + (f"; чаты: {await names(approve_chats)}" if approve_chats and not approve_all else "")
                + (f" — ждут черновики: {len(state['drafts'])} (drafts)" if state["drafts"] else "") + "\n"
                f"настройки чатов: {len(state['chat_cfg'])} (set <кто>)\n"
                f"уведомления: {CFG['notify']} → {target}\n"
                f"медиа: {', '.join(sorted(mymedia.MEDIA_SEND)) or 'выключено'}"
                f"{' (сам не предлагает)' if mymedia.MEDIA_SEND and not mymedia.MEDIA_SELF else ''}"
                + (f"; отложено: {len(state['media_queue'])}" if state["media_queue"] else "") + "\n"
                f"звонки: {CFG['calls']}\n"
                f"думает сейчас: {await names(worker_started)}")
    if cmd in ("drafts", "ok", "ok!", "no", "edit", "redo"):
        return await drafts.draft_command(cmd, list(args), current, line)
    if cmd == "approve":
        val = args[-1].lower() if args and (args[-1].lower() in _ON | _OFF or args[-1] == "-") else None
        who = args[:-1] if val is not None else args
        if not who and (val is None or current is None):
            if val is not None:   # approve on/off без <кто> и без открытого чата — для всех
                state["approve_default"] = val in _ON
                save_state()
                return ("✋ теперь все ответы — только после твоего подтверждения (черновики в «Избранном»)"
                        if state["approve_default"] else "▶️ подтверждение выключено: бот отвечает сам"
                        + (" (кроме чатов, где approve on)" if any(v.get("approve") for v in state["chat_cfg"].values()) else ""))
            on = [k for k, v in state["chat_cfg"].items() if v.get("approve") is True]
            off = [k for k, v in state["chat_cfg"].items() if v.get("approve") is False]
            names_on = ", ".join([await name_of(i) for i in on]) or "—"
            names_off = ", ".join([await name_of(i) for i in off]) or "—"
            return (f"подтверждение для всех: {'вкл' if state.get('approve_default', CFG['approve']) else 'выкл'}\n"
                    f"включено в чатах: {names_on}\nвыключено в чатах: {names_off}\n"
                    "approve on|off — всем, approve <кто> on|off|- — одному чату")
        if val is None:   # approve @masha — показать, а не включить молча
            user, _, err = await _target(who, current, False, name_only=True)
            if err:
                return err
            own = chat_cfg(user.id).get("approve")
            general = state.get("approve_default", CFG["approve"])
            return (f"подтверждение для {who_name(user)}: {'вкл' if needs_approval(user.id) else 'выкл'} "
                    + (f"(своя настройка; для всех — {'вкл' if general else 'выкл'})" if own is not None
                       else "(как для всех)")
                    + f"\napprove {'@ник ' if not current else ''}on | off | - — включить / выключить / как для всех")
        return await run_command(f"set {' '.join(who)} approve {val}".strip(), current, console)
    if cmd == "set":
        # «set [кто] ключ значение»: <кто> — всё до первого ключа (имя может быть из двух слов)
        at = next((i for i, a in enumerate(args) if a.lower() in CHAT_KEYS), len(args))
        who, rest = args[:at], " ".join(args[at:])
        if who:
            user, _, err = await _target(who, current, False, name_only=True)
        else:
            user, err = current, "" if current else "кому? set <кто> <ключ> <значение>, или сначала open"
        if err:
            return err
        cid = str(user.id)
        cfg = state["chat_cfg"].get(cid, {})
        bits = rest.split(None, 1)
        if not bits:
            rows = [f"  {k:<8} {chat_value_text(k, v)}" for k, v in cfg.items()]
            return (f"⚙️ {who_name(user)}:\n" + ("\n".join(rows) if rows else "  (всё как в .env)")
                    + "\n\nключи:\n" + "\n".join(f"  {k:<8} {v}" for k, v in CHAT_KEYS.items()))
        key = bits[0].lower()
        if key not in CHAT_KEYS:
            return f"нет настройки «{key}» — {', '.join(CHAT_KEYS)} (help set)"
        raw = bits[1] if len(bits) > 1 else ""
        if raw.strip() in ("-", "reset", "сброс"):
            cfg.pop(key, None)
            msg = f"⚙️ {who_name(user)}: {key} — снова как в .env"
        else:
            if not raw.strip():
                return f"{key}: {CHAT_KEYS[key]}"
            val, perr = parse_chat_value(key, raw)
            if perr:
                return perr
            cfg[key] = val
            msg = f"⚙️ {who_name(user)}: {key} = {chat_value_text(key, val)}"
        if cfg:
            state["chat_cfg"][cid] = cfg
        else:
            state["chat_cfg"].pop(cid, None)
        save_state()
        if key == "approve" and cfg.get("approve") is False:
            await drafts.drop_chat_drafts(user.id, "подтверждение выключено")
        return msg
    if cmd == "reset":
        return await reset_command(args, current)
    if cmd in ("allow", "deny"):
        if CFG["anon_bot"]:
            return "режим анонимного чата (ANON_BOT): белый список не используется"
        if not args and current is None:
            return await allow_overview()
        user, _, err = await _target(args, current, False, name_only=True)
        if err:
            return err
        uid, label = str(user.id), who_name(user)
        if cmd == "allow":
            state["allow_del"].pop(uid, None)
            state["allow_add"][uid] = label
            was_muted = uid in state["muted"]
            state["muted"] = [x for x in state["muted"] if x != uid]
            save_state()
            return f"✅ {label}: бот ему отвечает" + (" (и снял mute)" if was_muted else "")
        state["allow_add"].pop(uid, None)
        state["allow_del"][uid] = label
        delivery.cancel(user.id, persist=False)
        save_state()
        await drafts.drop_chat_drafts(user.id, "deny")
        return f"⛔ {label}: бот ему больше не отвечает (главнее ALLOW_USERS; вернуть — allow)"
    if cmd == "undo":
        rest, n = list(args), None
        if rest and rest[-1].isdigit() and len(rest[-1]) <= 2 and (len(rest) > 1 or current):
            n = int(rest.pop())
        user, _, err = await _target(rest, current, False, name_only=True)
        if err:
            return err
        cid = str(user.id)
        mine = state["bot_ids"].get(cid, [])
        ids = mine[-n:] if n else (state["last_reply"].get(cid) or mine[-1:])
        if not ids:
            return f"{who_name(user)}: бот ему ничего не отправлял (или уже удалено)"
        await tg(client.delete_messages(user.id, ids, revoke=True))
        drafts.forget_bot_msgs(user.id, ids)
        print(f"[undo] {who_name(user)}: удалил {len(ids)} сообщ. бота {ids}")
        return (f"🗑 {who_name(user)}: удалил у обоих {len(ids)} сообщ. бота. Ответить заново — "
                "tell <как ответить>, иначе бот ответит, когда он напишет ещё")
    if cmd == "chats":
        n = int(args[0]) if args and args[0].isdigit() else 15
        _last_chats.clear()
        rows = []
        for d in await tg_iter(client.iter_dialogs(limit=80)):
            u = d.entity
            if not isinstance(u, User) or u.is_self or (u.bot and not is_anon_bot(u)):
                continue
            _last_chats.append(u)
            last = d.message
            preview = recognize.PHOTO_TAG_RE.sub(recognize.media_plain, recognize.describe(last) if last else "")
            preview = " ".join(preview.split())[:50]
            flags = ("🔇" if str(u.id) in state["muted"] else "") + ("📝" if u.id in owner_hints else "") \
                + ("💭" if u.id in worker_started else "") + (f" ({d.unread_count})" if d.unread_count else "")
            rows.append(f"{len(_last_chats):>2}. {who_name(u)}{flags} — {'→ ' if last and last.out else ''}{preview}")
            if len(_last_chats) >= n:
                break
        return "\n".join(rows) or "чатов нет"
    if cmd == "media":
        items = mymedia.load_media(set(MEDIA_KINDS))
        return ("🖼 медиа (" + (", ".join(sorted(mymedia.MEDIA_SEND)) or "бот сам не шлёт") + "):\n"
                + ("\n".join(f"{n} — {mymedia.MEDIA_KIND_RU[i['kind']]}, {i['when']}: {i['about']}"
                             for n, i in items.items()) or f"пусто (папка {mymedia.MEDIA_DIR})"))
    if cmd == "restart":
        if args and args[0].lower() in ("cancel", "отмена"):
            if not RESTART["pending"]:
                return "перезапуск и так не запланирован"
            RESTART["pending"] = False
            return "↩️ перезапуск отменён"
        if RESTART["pending"]:
            return "перезапуск уже ждёт — бот ещё думает: " + (", ".join(map(str, worker_started)) or "—")
        RESTART["pending"] = True
        spawn(restart_when_idle())
        lost = (f"\n⏳ отложенные медиа ({len(state['media_queue'])}) уйдут после перезапуска"
                if state["media_queue"] else "")
        if worker_started:
            return (f"🔄 перезапущусь, как только бот допишет ответ (думает: "
                    f"{', '.join(map(str, worker_started))}); новые ответы пока не начинаю{lost}")
        return f"🔄 перезапускаюсь…{lost}"
    if cmd in ("pause", "resume"):
        was_paused = state["paused"]
        state["paused"] = cmd == "pause"
        if state["paused"]:
            delivery.stop()
        else:
            save_state()
        if cmd == "resume" and was_paused:
            # на паузе входящие вообще не обрабатываются: поднимаем непрочитанное за это время
            # и заново выясняем, идёт ли диалог в анонимном чате (служебные сообщения тоже пропущены)
            spawn(app.resume_catch_up())
            return "▶️ автоответы включены — отвечу на непрочитанное за время паузы"
        return "⏸ автоответы на паузе" if state["paused"] else "▶️ автоответы включены"
    if cmd == "history":
        rest, n = list(args), 20
        # «history 50» в открытом чате или «history @x 50» — число в конце = сколько сообщений
        if rest and rest[-1].isdigit() and len(rest[-1]) <= 3 and (len(rest) > 1 or current):
            n = int(rest.pop())
        user, _, err = await _target(rest, current, False, name_only=True)
        if err:
            return err
        msgs = await tg_iter(client.iter_messages(user.id, limit=min(n, 200)))
        name = display_name(user) if not is_anon_bot(user) else "он"
        return f"── {who_name(user)} ──\n" + ("\n".join(format_msg(m, name) for m in reversed(msgs)) or "пусто")
    if cmd in ("mute", "unmute", "forget"):
        user, _, err = await _target(args, current, False, name_only=True)
        if err:
            return err
        uid = str(user.id)
        if cmd == "forget":
            return (f"🗑 {who_name(user)}: указание отменено" if owner_hints.pop(user.id, None)
                    else f"{who_name(user)}: указаний нет")
        state["muted"] = sorted(set(state["muted"]) | {uid}) if cmd == "mute" else [x for x in state["muted"] if x != uid]
        if cmd == "mute":
            delivery.cancel(user.id, persist=False)
        save_state()
        if cmd == "mute":
            await drafts.drop_chat_drafts(user.id, "mute")
        return f"🔇 {who_name(user)} — больше не отвечаю" if cmd == "mute" else f"🔈 {who_name(user)} — снова отвечаю"
    if cmd == "sync":
        full = any(a.lower() in ("full", "полностью") for a in args)
        args = [a for a in args if a.lower() not in ("full", "полностью")]
        if args and args[0].lower() in ("all", "все", "всех"):
            if CFG["anon_bot"]:
                return "в анонимном чате памяти нет — там каждый раз новый человек"
            people = await handlers.memory_people()
            if not people:
                return "🧠 некого синхронизировать: нет ни памяти о ком-то, ни людей из белого списка в недавних чатах"
            spawn(handlers.sync_everyone(people, full))
            return (f"🧠 {'перечитываю всю переписку и строю заметки заново' if full else 'дописываю новое в память'}: "
                    f"{len(people)} чел. — это в фоне, ход виден в логе ([memory])"
                    + ("; то, что ты сам говорил о людях (note), остаётся" if full else ""))
        user, _, err = await _target(args, current, False, name_only=True)
        if err:
            return err
        if is_anon_bot(user):
            return "в анонимном чате памяти нет — там каждый раз новый человек"
        if full:
            async def rescan() -> None:
                try:
                    n = await handlers.sync_one(user, full=True)
                    print(f"[memory] {display_name(user)}: перечитал всю переписку — {n} сообщ., свожу в заметку")
                except Exception as exc:  # noqa: BLE001
                    print(f"[memory] {display_name(user)}: sync full не удался: {exc}", file=sys.stderr)
            spawn(rescan())
            return (f"🧠 {who_name(user)}: перечитываю всю переписку и строю заметку заново — это в фоне, "
                    "ход виден в логе ([memory]); то, что ты сам говорил о нём (note), остаётся")
        n = await handlers.sync_one(user)
        return (f"🧠 {who_name(user)}: дописал в память {n} сообщ." if n
                else f"🧠 {who_name(user)}: нового нет, память и так полная")
    if cmd == "info":
        if not args and current is None:
            return memory.contacts_overview()
        user, _, err = await _target(args, current, False, name_only=True)
        if err:
            return err
        if is_anon_bot(user):
            return "в анонимном чате памяти нет — там каждый раз новый человек"
        return memory.contact_info(user.id) or f"{who_name(user)}: памяти пока нет ({_rel(memory.contact_path(user.id))} не создан)"
    if cmd == "note":
        user, rest, err = await _target(args, current, len(args) > 1)
        if err:
            return err
        if is_anon_bot(user):
            return "в анонимном чате памяти нет — там каждый раз новый человек"
        if not rest.strip():
            return memory.memory_view(user, await memory.sync_contact(user.id, user))
        return await memory.edit_contact_note(user, keep_newlines(line, rest.strip()))
    if cmd in ("tell", "write", "send"):
        user, rest, err = await _target(args, current, True)
        if err:
            return err
        if not rest.strip():
            return f"а что {'сказать' if cmd != 'send' else 'отправить'}? help {cmd}"
        rest = rest.strip() if cmd == "send" else keep_newlines(line, rest.strip())
        if (state.get("simulate") and cmd != "tell") or (cmd != "write" and delivery.restricted(user.id)):
            return "отправка запрещена настройками или режимом симуляции"
        if cmd == "tell":
            owner_hints[user.id] = (rest, time.time())
            busy = user.id in worker_started
            responder.kick_worker(user.id, user)
            return (f"📝 {who_name(user)}: «{rest}»\n"
                    + ("бот сейчас думает — переделает ответ с указанием" if busy else "напишу с учётом этого"))
        if cmd == "write":
            delivery.cancel(user.id)
            msg = await tg(client.send_message(user.id, rest, parse_mode=None))
            # событий о своих отправках Telegram этому клиенту не шлёт — делаем то же, что
            # on_outgoing для сообщения с телефона: показать в ub, отметить «ты влез», в память
            control.watch_push(user.id, msg)
            manual_during.add(user.id)
            await drafts.drop_chat_drafts(user.id, "ты написал сам")
            if not (rt.anon_chat_id is not None and user.id == rt.anon_chat_id):
                handlers.schedule_contact_sync(user.id)
            else:
                anon_touch("out")
                anon_touch("manual")
            mins = int(CFG["takeover_min"])
            return "✎ отправил от тебя" + (f" — бот уступит чат на {mins} мин" if mins > 0
                                           else " (TAKEOVER_MINUTES=0 — бот не уступает чат)")
        it = mymedia.find_media(rest, set(MEDIA_KINDS))
        if not it:
            return f"нет медиа «{rest}» — список: media"
        mymedia.media_sent_in(user.id)[it["name"]] = "pending"
        delivery.track(user.id, spawn(send_media_now(user.id, user, it)))
        return f"📤 {who_name(user)}: отправляю {mymedia.MEDIA_KIND_RU[it['kind']]} {it['name']}"
    return f"не знаю команду «{cmd}» — help"


async def on_command(event):
    text = (event.raw_text or "").strip()
    rid = event.message.reply_to_msg_id
    d = next((x for x in state["drafts"] if x.get("card") == rid), None) if rid else None
    if d and text and not re.match(r"\.ub(\s|$)", text):
        # ответ (reply) на карточку черновика: «+», «-», «redo …» или свой текст вместо черновика
        try:
            reply = await drafts.draft_by_reply(d, text)
        except Exception as exc:  # noqa: BLE001
            reply = f"⚠️ {exc}"
        await tg(event.reply(reply[:4000]))
        return
    if not re.match(r"\.ub(\s|$)", text):
        return
    try:
        reply = await run_command(text[3:].strip())
    except Exception as exc:  # noqa: BLE001
        reply = f"⚠️ {exc}"
    await tg(event.reply(reply[:4000]))
