"""
side_rewards.py — массовая выдача наград игрокам стороны «Противостояния».

Команда (только для админов):
    /give_side [сторона] [что] [значение] [количество] [noadmins] [confirm]

Стороны:  regime (режим) | resistance (сопротивление)
Что выдаём:
    cents    [сумма]            — бэт-коины              /give_side regime cents 5000 confirm
    card     [id_карты] [шт.]   — карту                  /give_side regime card 245 confirm
    rollsbox [шт.]              — накопительный Rolls-Box /give_side resistance rollsbox 1 confirm

Без слова confirm команда ТОЛЬКО показывает, кому и что будет выдано (ничего не меняя).
Флаг noadmins — не выдавать администраторам.

Кто считается игроком стороны: нынешние участники кланов, которые выбрали эту сторону
(clan["injustice_side"]). Игроки, уже вышедшие из клана, и распущенные кланы в расчёт
не попадают — бот не хранит, кто в каком клане был раньше.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CommandHandler, ContextTypes

import storage
from media_tools import send_card

logger = logging.getLogger(__name__)

SIDES = {
    "regime": {"name": "Режим", "emoji": "👑"},
    "resistance": {"name": "Сопротивление", "emoji": "✊"},
}
SIDE_ALIASES = {
    "regime": "regime", "режим": "regime",
    "resistance": "resistance", "сопротивление": "resistance",
}
KIND_ALIASES = {
    "cents": "cents", "coins": "cents", "монеты": "cents", "бэт-коины": "cents", "коины": "cents",
    "card": "card", "карта": "card", "карту": "card",
    "rollsbox": "rollsbox", "rolls_box": "rollsbox", "rolls-box": "rollsbox",
    "роллс": "rollsbox", "роллсбокс": "rollsbox", "роллс-бокс": "rollsbox",
}
CONFIRM_WORDS = {"confirm", "подтвердить"}
NOADMINS_WORDS = {"noadmins", "безадминов"}
FORCE_WORDS = {"force"}

MAX_CENTS = 1_000_000
MAX_CARD_COPIES = 20
MAX_BOXES = 10
DUPLICATE_WINDOW = 10 * 60      # повтор такой же выдачи в течение 10 минут — только с force
LOG_KEY = "mass_grants_log"
NOTIFY_DELAY = 0.06             # пауза между уведомлениями (≈16 сообщений в секунду)

USAGE = (
    "ℹ️ <b>Массовая выдача наград стороне Противостояния</b>\n\n"
    "<code>/give_side [сторона] [что] [значение] [кол-во] [noadmins] [confirm]</code>\n\n"
    "<b>Стороны:</b> regime (Режим), resistance (Сопротивление)\n\n"
    "<b>Примеры:</b>\n"
    "<code>/give_side regime card 245</code> — посмотреть, кому достанется карта #245\n"
    "<code>/give_side regime card 245 confirm</code> — выдать\n"
    "<code>/give_side resistance rollsbox 1 confirm</code> — по 1 Rolls-Box\n"
    "<code>/give_side regime cents 5000 confirm</code> — по 5000 бэт-коинов\n"
    "<code>/give_side regime card 245 2 noadmins confirm</code> — 2 копии, кроме админов\n\n"
    "Без слова <b>confirm</b> команда ничего не выдаёт, а только показывает список."
)


# ======================================================================
# Разбор команды
# ======================================================================
def parse_args(args: List[str]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Возвращает (параметры, текст_ошибки)."""
    words = [a.strip().lower() for a in args if a.strip()]
    confirm = any(w in CONFIRM_WORDS for w in words)
    noadmins = any(w in NOADMINS_WORDS for w in words)
    force = any(w in FORCE_WORDS for w in words)
    pos = [w for w in words if w not in CONFIRM_WORDS | NOADMINS_WORDS | FORCE_WORDS]

    if len(pos) < 2:
        return None, "Не хватает параметров."
    side = SIDE_ALIASES.get(pos[0])
    if not side:
        return None, f"Неизвестная сторона «{html.escape(pos[0])}». Доступно: regime, resistance."
    kind = KIND_ALIASES.get(pos[1])
    if not kind:
        return None, f"Неизвестный тип награды «{html.escape(pos[1])}». Доступно: cents, card, rollsbox."

    def to_int(text: str, what: str) -> Tuple[Optional[int], Optional[str]]:
        try:
            value = int(text)
        except ValueError:
            return None, f"{what} должно быть целым числом."
        if value <= 0:
            return None, f"{what} должно быть больше нуля."
        return value, None

    params: Dict[str, Any] = {"side": side, "kind": kind, "confirm": confirm, "noadmins": noadmins, "force": force}
    if kind == "cents":
        if len(pos) < 3:
            return None, "Укажите сумму: /give_side regime cents 5000"
        amount, err = to_int(pos[2], "Сумма")
        if err:
            return None, err
        if amount > MAX_CENTS:
            return None, f"Слишком большая сумма (максимум {MAX_CENTS})."
        params["amount"] = amount
    elif kind == "card":
        if len(pos) < 3:
            return None, "Укажите id карты: /give_side regime card 245"
        card_id, err = to_int(pos[2], "ID карты")
        if err:
            return None, err
        count = 1
        if len(pos) >= 4:
            count, err = to_int(pos[3], "Количество")
            if err:
                return None, err
        if count > MAX_CARD_COPIES:
            return None, f"Слишком много копий (максимум {MAX_CARD_COPIES})."
        params["card_id"], params["count"] = card_id, count
    else:  # rollsbox
        count = 1
        if len(pos) >= 3:
            count, err = to_int(pos[2], "Количество")
            if err:
                return None, err
        if count > MAX_BOXES:
            return None, f"Слишком много боксов (максимум {MAX_BOXES})."
        params["count"] = count
    return params, None


# ======================================================================
# Кто получит
# ======================================================================
def collect_recipients(data: Dict, side: str, exclude_admins: bool = False) -> Dict[str, Any]:
    users = data.get("users", {})
    admins = set(data.get("admins", []))
    clans_info: List[Tuple[str, int]] = []
    user_ids: List[str] = []
    seen = set()
    admins_included = 0
    unknown_members = 0
    for clan_id, clan in data.get("clans", {}).items():
        if clan.get("injustice_side") != side:
            continue
        count = 0
        for member_id in (clan.get("members") or {}):
            if member_id not in users:
                unknown_members += 1
                continue
            if member_id in seen:
                continue
            if exclude_admins and member_id in admins:
                continue
            seen.add(member_id)
            user_ids.append(member_id)
            count += 1
            if member_id in admins:
                admins_included += 1
        clans_info.append((clan.get("name", clan_id), count))
    # кланы, которые выбирали сторону, но уже распущены — достать их участников нельзя
    existing = set(data.get("clans", {}).keys())
    disbanded = [
        e.get("name", e.get("id", "?"))
        for e in data.get("injustice", {}).get(side, {}).get("clans", [])
        if e.get("id") not in existing
    ]
    return {
        "user_ids": user_ids,
        "clans": clans_info,
        "disbanded": disbanded,
        "admins_included": admins_included,
        "unknown_members": unknown_members,
    }


def _signature(p: Dict[str, Any]) -> str:
    return "|".join(str(p.get(k)) for k in ("side", "kind", "amount", "card_id", "count"))


def describe_grant(p: Dict[str, Any], card: Optional[Dict] = None) -> str:
    if p["kind"] == "cents":
        return f"💰 {p['amount']} бэт-коинов каждому"
    if p["kind"] == "rollsbox":
        return f"📦 Rolls-Box × {p['count']} каждому"
    title = html.escape(str(card["title"])) if card else f"#{p['card_id']}"
    rarity = f" ({html.escape(str(card['rarity']))})" if card else ""
    return f"🃏 Карта «{title}»{rarity} × {p['count']} каждому"


# ======================================================================
# Выдача
# ======================================================================
def apply_grant(data: Dict, user_ids: List[str], p: Dict[str, Any]) -> None:
    for uid in user_ids:
        user = data["users"][uid]
        if p["kind"] == "cents":
            user["cents"] = user.get("cents", 0) + p["amount"]
        elif p["kind"] == "rollsbox":
            user["pending_rolls_box"] = user.get("pending_rolls_box", 0) + p["count"]
        else:
            user.setdefault("cards", []).extend([p["card_id"]] * p["count"])


async def _notify_job(bot, admin_chat_id: int, user_ids: List[str], p: Dict[str, Any], card: Optional[Dict]) -> None:
    ok = failed = 0
    try:
        for uid in user_ids:
            try:
                data = storage.load_data()
                user = data["users"].get(uid, {})
                if p["kind"] == "cents":
                    await bot.send_message(
                        chat_id=int(uid), parse_mode="HTML",
                        text=(
                            f"🎁 <b>Вам выдана награда!</b>\n\n"
                            f"💰 Получено: <b>{p['amount']}</b> бэт-коинов\n"
                            f"💳 Баланс: <b>{user.get('cents', 0)}</b>"
                        ),
                    )
                elif p["kind"] == "rollsbox":
                    for _ in range(p["count"]):
                        await bot.send_message(
                            chat_id=int(uid), parse_mode="HTML",
                            text=(
                                f"🎁 <b>Вам начислен Rolls-Box!</b>\n\n"
                                f"🔍 <b>Содержимое:</b> 15 бесплатных попыток\n"
                                f"📊 <b>Всего накоплено:</b> {user.get('pending_rolls_box', 0)}\n\n"
                                f"💡 Нажмите кнопку ниже, чтобы открыть."
                            ),
                            reply_markup=InlineKeyboardMarkup(
                                [[InlineKeyboardButton("📦 Открыть", callback_data="open_single_rolls_box")]]
                            ),
                        )
                else:
                    count_text = f"\n📦 <b>Количество:</b> {p['count']} шт." if p["count"] > 1 else ""
                    caption = (
                        f"🎁 <b>Вам выдана награда!</b>\n\n"
                        f"🃏 <b>Карта:</b> {html.escape(str(card['title']))}\n"
                        f"🌟 <b>Редкость:</b> {html.escape(str(card['rarity']))}{count_text}"
                    )
                    await send_card(None, card, bot, caption=caption, chat_id=int(uid))
                ok += 1
            except Exception as e:  # noqa: BLE001
                failed += 1
                logger.warning("give_side: не удалось уведомить игрока %s: %s", uid, e)
            await asyncio.sleep(NOTIFY_DELAY)
    finally:
        await bot.send_message(
            chat_id=admin_chat_id,
            text=(
                f"📢 Уведомления отправлены: ✅ {ok}, ❌ {failed}.\n"
                f"Награда начислена всем {len(user_ids)} игрокам в любом случае "
                f"(❌ — это те, кто заблокировал бота)."
            ),
        )


async def give_side_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    data = storage.load_data()
    if uid not in data.get("admins", []):
        await update.message.reply_text("🚫 Только для администратора!")
        return
    if not context.args:
        await update.message.reply_text(USAGE, parse_mode="HTML")
        return

    p, err = parse_args(context.args)
    if err:
        await update.message.reply_text(f"⚠️ {err}\n\n{USAGE}", parse_mode="HTML")
        return

    card = None
    if p["kind"] == "card":
        card = next((c for c in data.get("cards", []) if c.get("id") == p["card_id"]), None)
        if not card:
            await update.message.reply_text(f"⚠️ Карта #{p['card_id']} не найдена!")
            return

    side = SIDES[p["side"]]
    rec = collect_recipients(data, p["side"], exclude_admins=p["noadmins"])
    ids = rec["user_ids"]

    lines = [
        f"{side['emoji']} <b>Сторона: {side['name']}</b>",
        f"🎁 {describe_grant(p, card)}",
        "",
        f"👥 Получателей: <b>{len(ids)}</b>" + (f" (из них админов: {rec['admins_included']})" if rec["admins_included"] else ""),
    ]
    for name, cnt in rec["clans"]:
        lines.append(f"• {html.escape(str(name))} — {cnt}")
    if rec["disbanded"]:
        lines.append(f"\nℹ️ Распущенные кланы стороны (их участников достать нельзя): "
                     f"{html.escape(', '.join(map(str, rec['disbanded'])))}")
    if rec["unknown_members"]:
        lines.append(f"ℹ️ Участников без профиля пропущено: {rec['unknown_members']}")

    if not ids:
        lines.append("\n⚠️ Получателей нет — выдавать некому.")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if not p["confirm"]:
        cmd = "/give_side " + " ".join(context.args) + " confirm"
        lines.append("\n⚠️ Это <b>предпросмотр</b>, ничего не выдано.")
        lines.append(f"Чтобы выдать, отправьте:\n<code>{html.escape(cmd)}</code>")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    # защита от случайного повтора
    sig = _signature(p)
    log = data.setdefault(LOG_KEY, [])
    now = int(time.time())
    last = next((e for e in reversed(log) if e.get("sig") == sig), None)
    if last and now - last.get("time", 0) < DUPLICATE_WINDOW and not p["force"]:
        mins = (now - last["time"]) // 60
        await update.message.reply_text(
            f"⛔ Точно такая же выдача уже была {mins} мин. назад. Если это не ошибка, добавьте слово force."
        )
        return

    apply_grant(data, ids, p)
    log.append({"time": now, "admin": uid, "sig": sig, "side": p["side"], "kind": p["kind"],
                "amount": p.get("amount"), "card_id": p.get("card_id"), "count": p.get("count"),
                "recipients": len(ids)})
    del log[:-50]
    storage.save_data(data)
    logger.info("give_side: админ %s выдал %s стороне %s (%d игроков)", uid, sig, p["side"], len(ids))

    await update.message.reply_text(
        "\n".join(lines) + "\n\n✅ <b>Выдано!</b> Уведомления игрокам отправляются в фоне, итог пришлю сюда.",
        parse_mode="HTML",
    )
    context.application.create_task(_notify_job(context.bot, update.effective_chat.id, ids, p, card))


def register(application) -> None:
    application.add_handler(CommandHandler("give_side", give_side_command))
