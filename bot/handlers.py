"""Обработчики событий Telegram, сторож соединения, перепроверки, синхронизация памяти."""
import asyncio
import faulthandler
import os
import random
import re
import sys
import threading
import time

from telethon.tl import functions
from telethon.tl.types import User

from . import (
    anon,
    commands,
    delivery,
    drafts,
    llm,
    memory,
    monitor,
    postprocess,
    recognize,
    responder,
    talk,
)
from .config import CFG
from .shared import (
    anon_touch,
    auto_hints,
    client,
    display_name,
    is_anon_bot,
    last_incoming,
    manual_during,
    notify,
    rt,
    spawn,
    tg,
    tg_iter,
    typing_until,
    worker_started,
    worker_users,
    workers,
)
from .store import allowed, chat_sleep_until, is_bot_msg, save_state, state

_stuck_retry: dict[int, float] = {}   # chat_id → last_incoming, на котором ответ уже перезапускали


async def watchdog() -> None:
    """Сторож от «живого, но мёртвого» процесса.

    Telethon может навсегда залипнуть на полумёртвом TCP-соединении: запрос ушёл,
    ответ не пришёл, future не разрешается. Снаружи это выглядит как «бот работает,
    но не отвечает до перезапуска». Раз в минуту проверяем, что Telegram реально
    отвечает, и снимаем воркеры, которые висят на одном ответе слишком долго.
    """
    fails = 0
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.wait_for(client.get_me(), 20)
            fails = 0
        except Exception as exc:  # noqa: BLE001
            fails += 1
            print(f"[watchdog] Telegram не отвечает ({fails}/2): {exc}", file=sys.stderr, flush=True)
            if fails >= 2:
                print("[watchdog] соединение мертво — выхожу, чтобы супервизор поднял заново",
                      file=sys.stderr, flush=True)
                os._exit(3)
                return
        now = time.time()
        for chat_id, since in list(worker_started.items()):
            if now - since < CFG["worker_max"]:
                continue
            print(f"[watchdog] {chat_id}: ответ висит {int(now - since)} с — перезапускаю воркер",
                  file=sys.stderr, flush=True)
            worker_started.pop(chat_id, None)
            task = workers.pop(chat_id, None)
            if task and task is not asyncio.current_task():
                task.cancel()
            user = worker_users.get(chat_id)
            mark = last_incoming.get(chat_id, 0)
            if user and allowed(user) and not state["paused"] and _stuck_retry.get(chat_id) != mark:
                _stuck_retry[chat_id] = mark  # одна повторная попытка на одну пачку сообщений
                workers[chat_id] = spawn(responder.worker(chat_id, user))
            elif user and allowed(user) and not state["paused"]:
                await notify(f"⚠️ {display_name(user)}: ответ завис дважды — больше не пробую, ответь сам", important=True)


# ── сторож самого процесса (поток) ───────────────────────────────────────────
# watchdog() выше — тоже часть бота: если event loop встал целиком (блокирующий вызов, зависший
# файл, ошибка в коде), не работает и он, и бот висит молча до ручного перезапуска. Поэтому
# отдельный поток раз в несколько секунд смотрит, «бьётся» ли цикл; не бьётся LOOP_STALL_SECONDS —
# в лог пишется, где именно всё встало (стек всех потоков), и процесс выходит с кодом 3.
# Время — монотонное: пока ноутбук спит, оно не идёт, и после сна ложной тревоги нет.
_beat = {"t": time.monotonic()}


async def loop_heartbeat() -> None:
    while True:
        _beat["t"] = time.monotonic()
        await asyncio.sleep(5)


def loop_stalled(now: float, last_beat: float, limit: float) -> bool:
    return limit > 0 and now - last_beat > limit


def start_loop_watchdog(limit: float | None = None) -> threading.Thread | None:
    limit = CFG["loop_stall"] if limit is None else limit
    if limit <= 0:
        return None
    _beat["t"] = time.monotonic()

    def run() -> None:
        while True:
            time.sleep(min(10.0, limit / 3))
            if loop_stalled(time.monotonic(), _beat["t"], limit):
                stuck = int(time.monotonic() - _beat["t"])
                print(f"[watchdog] бот не шевелится {stuck} с — выхожу, чтобы run.sh / systemd подняли заново. "
                      "Где встал:", file=sys.stderr, flush=True)
                try:
                    faulthandler.dump_traceback(file=sys.__stderr__, all_threads=True)
                except Exception:  # noqa: BLE001
                    pass
                os._exit(3)

    t = threading.Thread(target=run, name="loop-watchdog", daemon=True)
    t.start()
    return t


async def on_incoming(event):
    user = await event.get_sender()
    if not isinstance(user, User) or not allowed(user) or state["paused"]:
        return
    chat_id = event.chat_id
    if is_anon_bot(user) and talk.is_anon_system(event.message):
        text = event.raw_text or ""
        if talk.ANON_FOUND_RE.search(text):
            delivery.cancel(chat_id, persist=False)
            state["anon_partner"], state["anon_active"] = event.id, True
            state["anon_gender"] = None
            postprocess.recent_replies.pop(chat_id, None)  # новый собеседник — забываем старые реплики
            postprocess.recent_parts.pop(chat_id, None)  # и кусочки («привет, м» иначе вырежется как «повтор»)
            anon_touch("found")
            print("[anon] новый собеседник")
        elif talk.ANON_END_RE.search(text) or talk.ANON_IDLE_RE.search(text):
            delivery.cancel(chat_id, persist=False)
            ended = bool(talk.ANON_END_RE.search(text)) and state.get("anon_active")
            state["anon_active"] = False
            state["anon_gender"] = None
            if ended:
                print("[anon] диалог закончен")
                # "Вы закончили…" = you pressed /stop yourself → don't restart the search
                if CFG["auto_next"] and not state["paused"] and not re.search(r"Вы закончили", text, re.I):
                    spawn(anon.auto_search(chat_id))
        save_state()
        return
    incoming = (event.raw_text or "").strip()
    if incoming:
        print(f"[{chat_id}] ← {incoming[:200]}")
    last_incoming[chat_id] = time.time()
    if rt.anon_chat_id is not None and chat_id == rt.anon_chat_id:
        anon_touch("in")
    monitor.event("incoming", chat_id)
    if workers.get(chat_id) in llm.generating:
        workers.pop(chat_id).cancel()
        worker_started.pop(chat_id, None)
    if chat_id not in workers:
        workers[chat_id] = spawn(responder.worker(chat_id, user))


async def on_typing(event):
    if not event.is_private or not (event.typing or getattr(event, "uploading", False)):
        return
    if event.chat_id in workers:  # только когда уже ждём, чтобы ответить
        typing_until[event.chat_id] = time.time() + 6


_calls: dict[int, asyncio.Task] = {}   # id звонка → задача «сбросить через N секунд»


async def on_call(update):
    """Входящий звонок: по CALLS — не трогаем / сбрасываем / сбрасываем и пишем «не могу говорить»."""
    from telethon.tl.types import (  # noqa: PLC0415
        InputPhoneCall,
        PhoneCallDiscardReasonBusy,
        PhoneCallRequested,
    )
    call = update.phone_call
    if not isinstance(call, PhoneCallRequested):
        task = _calls.pop(getattr(call, "id", 0), None)
        if task:  # ты взял трубку сам / он сбросил — ничего не делаем
            task.cancel()
            print(f"[call] звонок {call.id}: {type(call).__name__} — не сбрасываю")
        return
    if state.get("simulate") or CFG["calls"] not in ("decline", "decline_text") or state["paused"] or (rt.me and call.admin_id == rt.me.id):
        return
    try:
        user = await tg(client.get_entity(call.admin_id))
    except Exception as exc:  # noqa: BLE001
        print(f"[call] не узнал, кто звонит: {exc}", file=sys.stderr)
        return
    if not isinstance(user, User) or not allowed(user):
        return  # чужие звонки — как обычно, звонит твой телефон
    if chat_sleep_until(user.id):
        print(f"[call] {display_name(user)} звонит в часы сна — не трогаю (спящий не сбрасывает)")
        return
    name = display_name(user)
    kind = "видеозвонок" if call.video else "звонок"
    wait = random.uniform(CFG["call_min"], max(CFG["call_min"], CFG["call_max"]))
    print(f"[call] {kind} от {name} — сброшу через {wait:.0f} с")

    async def decline() -> None:
        try:
            await asyncio.sleep(wait)
            delivery.check(user.id)
            # дальше отменять нечего: иначе апдейт «звонок сброшен» о нашем же сбросе мог бы
            # оборвать эту задачу на notify — и «не могу говорить» (decline_text) не ушло бы
            _calls.pop(call.id, None)
            await tg(client(functions.phone.DiscardCallRequest(
                peer=InputPhoneCall(id=call.id, access_hash=call.access_hash),
                duration=0, reason=PhoneCallDiscardReasonBusy(), connection_id=0, video=call.video)))
            print(f"[call] {kind} от {name} сброшен")
            await notify(f"📵 {name}: {kind} сброшен", important=True)
            if CFG["calls"] == "decline_text":
                auto_hints[user.id] = (f"Он только что звонил, ты сбросил{recognize._a()} звонок. Ответь так, будто сейчас "
                                       "не можешь говорить: коротко, по-человечески, можно предложить написать.",
                                       time.time())
                responder.kick_worker(user.id, user)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f"[call] не смог сбросить: {exc}", file=sys.stderr)
        finally:
            _calls.pop(call.id, None)

    _calls[call.id] = delivery.track(user.id, asyncio.create_task(decline()))


async def on_outgoing(event):
    chat_id = event.chat_id
    if rt.me and chat_id == rt.me.id:
        await commands.on_command(event)
        return
    if rt.anon_chat_id is not None and chat_id == rt.anon_chat_id:
        if (event.raw_text or "").strip().startswith("/"):
            return  # /search, /next, /stop — служебные, не «ты сам влез в диалог»
    await asyncio.sleep(0)  # дать завершиться регистрации отправки
    is_anon = rt.anon_chat_id is not None and chat_id == rt.anon_chat_id
    if is_anon:
        anon_touch("out")
    if not is_bot_msg(chat_id, event.id):
        if is_anon:
            anon_touch("manual")
        manual_during.add(chat_id)
        delivery.cancel(chat_id)
        await drafts.drop_chat_drafts(chat_id, "ты написал сам")
        if not (rt.anon_chat_id is not None and chat_id == rt.anon_chat_id):
            schedule_contact_sync(chat_id)


_sync_tasks: dict[int, asyncio.Task] = {}


def schedule_contact_sync(chat_id: int, delay: float = 5) -> None:
    """Ты написал сам — через пару секунд дописываем это в файл собеседника
    (пачку сообщений подряд — одним заходом)."""
    t = _sync_tasks.get(chat_id)
    if t and not t.done():
        return

    async def run() -> None:
        await asyncio.sleep(delay)
        try:
            user = await tg(client.get_entity(chat_id))
        except Exception as exc:  # noqa: BLE001
            print(f"[memory] {chat_id}: не смог получить собеседника: {exc}", file=sys.stderr)
            return
        if isinstance(user, User) and not user.bot and (memory.contact_path(user.id).exists() or allowed(user)):
            await memory.sync_contact(chat_id, user)
            memory.schedule_summary(chat_id, user)
    _sync_tasks[chat_id] = spawn(run())


async def memory_people() -> list[User]:
    """Все, с кем бот ведёт память: у кого уже есть файл в contacts/ и люди из белого списка
    среди последних 200 чатов. Чужие чаты (не из белого списка и без файла) сюда не попадают."""
    out = []
    for d in await tg_iter(client.iter_dialogs(limit=200), CFG["tg_timeout"] * 3):
        if not d.is_user or not d.message or getattr(d.entity, "bot", False) or (rt.me and d.id == rt.me.id):
            continue
        if memory.contact_path(d.id).exists() or allowed(d.entity):
            out.append(d.entity)
    return out


async def sync_everyone(people: list[User], full: bool = False) -> None:
    """sync all [full]: по очереди, чтобы не завалить Telegram запросами; сводки встают в очередь к модели."""
    done = added = 0
    for user in people:
        try:
            n = await sync_one(user, full)
            done, added = done + 1, added + n
            if n:
                print(f"[memory] sync all: {display_name(user)} — {n} сообщ. ({done}/{len(people)})")
        except Exception as exc:  # noqa: BLE001
            print(f"[memory] sync all: {display_name(user)}: {exc}", file=sys.stderr)
        await asyncio.sleep(1)
    print(f"[memory] sync all{' full' if full else ''}: прошёл {done} из {len(people)} чатов, {added} сообщ. — "
          "заметки обновляются в фоне")


async def sync_one(user: User, full: bool = False) -> int:
    """Дописать в память переписку с одним человеком; сколько сообщений добавилось.
    full — перечитать всю переписку с начала и построить заметку заново."""
    data = await memory.sync_contact(user.id, user, full)
    memory.schedule_summary(user.id, user)
    return data.get("added", 0)


async def sync_listed_contacts() -> None:
    """SYNC_CONTACTS из .env — эти чаты сканируем при запуске всегда."""
    for ref in CFG["sync_list"]:
        user, err = await commands.resolve_chat_ex(ref)
        if not user or is_anon_bot(user):
            print(f"[memory] SYNC_CONTACTS: {ref} — {err or 'анонимный чат не сканируется'}", file=sys.stderr)
            continue
        n = await sync_one(user)
        print(f"[memory] {display_name(user)}: дописал в память {n} сообщ.")


async def sync_all_contacts(max_age_hours: float = 72) -> None:
    """После запуска: дописать в файлы всё, что было в чатах, пока бот был выключен,
    включая то, что ты писал сам."""
    cutoff = time.time() - max_age_hours * 3600
    n = 0
    for d in await tg_iter(client.iter_dialogs(limit=200), CFG["tg_timeout"] * 3):
        if not d.is_user or not d.message or getattr(d.entity, "bot", False):
            continue
        if rt.me and d.id == rt.me.id:
            continue
        has_file = memory.contact_path(d.id).exists()
        if not has_file and not (allowed(d.entity) and d.message.date.timestamp() > cutoff):
            continue
        if has_file and d.message.id <= memory.load_contact(d.id)["last_id"]:
            continue  # ничего нового
        await memory.sync_contact(d.id, d.entity)
        memory.schedule_summary(d.id, d.entity)
        n += 1
    if n:
        print(f"[memory] после запуска дописал историю в {n} чат(ов)")
