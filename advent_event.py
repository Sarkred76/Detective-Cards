"""
advent_event.py — новогодний ивент: Адвент-календарь, снежинки, ивентовый магазин.

ЖИЗНЕННЫЙ ЦИКЛ (по московскому времени, МСК)
    до 24.12      кнопки нет
    24.12 — 31.12 «🎄 Адвент-календарь»: награда раз в день; за квесты дают снежинки
    с 01.01       «❄️ Ивентовый магазин» (пока EVENT_SHOP_ENABLED = True)

КАК НАСТРАИВАТЬ (всё в блоке «НАСТРОЙКИ» ниже)
    * ADVENT_REWARDS      — награды по дням
    * EVENT_DAILY_REWARDS / EVENT_WEEKLY_REWARDS — снежинки за квесты на время ивента
    * EVENT_SHOP_ITEMS    — товары магазина: {id_карты: цена_в_снежинках}
    * EVENT_SHOP_ENABLED  — поставьте False, когда решите убрать магазин
"""
from __future__ import annotations

import asyncio
import html
import logging
import random
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import ContextTypes

import storage
from media_tools import send_card

logger = logging.getLogger(__name__)

# ======================================================================
# НАСТРОЙКИ
# ======================================================================
MSK = timezone(timedelta(hours=3))

ADVENT_START = date(2026, 12, 24)
ADVENT_END = date(2026, 12, 31)          # включительно

EVENT_SHOP_ENABLED = True                # False — магазин пропадёт из меню и перестанет работать

CALENDAR_BUTTON = "🎄 Адвент-календарь"
SHOP_BUTTON = "❄️ Ивентовый магазин"

# Награды календаря. Ключи наград:
#   cents, free_rolls, snowflakes — числа
#   card_rarity — случайная доступная карта этой редкости
#   rolls_box, collab_pack — накопительные боксы (игрок открывает кнопкой)
ADVENT_REWARDS: Dict[date, Dict[str, Any]] = {
    date(2026, 12, 24): {"cents": 3000, "snowflakes": 1},
    date(2026, 12, 25): {"free_rolls": 5, "snowflakes": 2},
    date(2026, 12, 26): {"card_rarity": "Epic", "snowflakes": 1},
    date(2026, 12, 27): {"cents": 3000, "snowflakes": 3},
    date(2026, 12, 28): {"rolls_box": 1, "snowflakes": 1},
    date(2026, 12, 29): {"free_rolls": 7, "snowflakes": 2},
    date(2026, 12, 30): {"card_rarity": "Epic Team-up", "snowflakes": 5},
    date(2026, 12, 31): {"collab_pack": 1, "snowflakes": 5},
}

# Награды за квесты в дни ивента (ВМЕСТО обычных). Ключ — id квеста.
EVENT_DAILY_REWARDS: Dict[str, int] = {
    "common_4": 1,
    "darts_win_2": 3,
    "burn_common_3": 1,
    "trade_2": 1,
    "basket_3": 1,
}
EVENT_WEEKLY_REWARDS: Dict[str, int] = {
    "weekly_casino_win": 10,
    "weekly_craft_3": 5,
    "weekly_rare_6": 5,
    "weekly_burn_rare_4": 5,
    "weekly_epic_tu_1": 10,
}

# Ивентовый магазин: {id_карты: цена_в_снежинках}. Пример: 245: 10,
EVENT_SHOP_ITEMS: Dict[int, int] = {
    373: 10,
    374: 10,
    375: 15,
    376: 15,
    377: 15,
    378: 20,
    379: 30,
}


# ======================================================================
# Даты и фазы
# ======================================================================
def _real_today() -> date:
    return datetime.now(MSK).date()


def event_today(user_id: Optional[str] = None, data: Optional[Dict] = None) -> date:
    """Сегодняшняя дата для игрока. У админов может быть тестовая дата (/event_date)."""
    data = data if data is not None else storage.load_data()
    debug = data.get("event_debug_date")
    if debug and user_id is not None and str(user_id) in data.get("admins", []):
        try:
            return date.fromisoformat(debug)
        except ValueError:
            pass
    return _real_today()


def phase(d: date) -> str:
    """before — ещё не началось, calendar — идёт календарь, shop — магазин, none — всё закончилось."""
    if d < ADVENT_START:
        return "before"
    if d <= ADVENT_END:
        return "calendar"
    return "shop" if EVENT_SHOP_ENABLED else "none"


def user_phase(user_id: Optional[str]) -> str:
    return phase(event_today(user_id))


# ======================================================================
# Тексты
# ======================================================================
def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if 10 < n % 100 < 20:
        return many
    if n % 10 == 1:
        return one
    if 2 <= n % 10 <= 4:
        return few
    return many


def snowflakes_text(n: int) -> str:
    return f"{n} {_plural(n, 'снежинка', 'снежинки', 'снежинок')} ❄️"


def describe_reward(r: Dict[str, Any]) -> str:
    parts: List[str] = []
    if r.get("cents"):
        parts.append(f"{r['cents']} бэт-коинов 💰")
    if r.get("free_rolls"):
        parts.append(f"{r['free_rolls']} {_plural(r['free_rolls'], 'попытка', 'попытки', 'попыток')} 🔍")
    if r.get("card_rarity"):
        parts.append(f"случайная карта {r['card_rarity']} 🎴")
    if r.get("rolls_box"):
        parts.append("Rolls-Box 📦")
    if r.get("collab_pack"):
        parts.append("Collaboration Pack 🤝")
    if r.get("snowflakes"):
        parts.append(snowflakes_text(r["snowflakes"]))
    return " + ".join(parts)


def profile_line(user_data: Dict) -> str:
    """Строка «❄️ Снежинки: N» для профиля (пустая, если снежинок нет)."""
    n = user_data.get("snowflakes", 0)
    return f"❄️ Снежинки: {n}\n" if n else ""


# ======================================================================
# Главное меню (клавиатура)
# ======================================================================
def main_keyboard_rows(user_id: Optional[str] = None) -> List[List[KeyboardButton]]:
    """Строки главной клавиатуры + кнопка ивента, если он сейчас идёт."""
    menu_row = [KeyboardButton("📋 Меню")]
    ph = user_phase(user_id)
    if ph == "calendar":
        menu_row.append(KeyboardButton(CALENDAR_BUTTON))
    elif ph == "shop":
        menu_row.append(KeyboardButton(SHOP_BUTTON))
    return [
        [KeyboardButton("🔍 Получить досье")],
        [KeyboardButton("📁 Мой архив")],
        menu_row,
    ]


# ======================================================================
# Квесты: снежинки вместо обычных наград на время ивента
# ======================================================================
def _sync_quests(quests: List[Dict], base_pool: List[Dict], overrides: Dict[str, int], active: bool) -> None:
    base = {q["id"]: q for q in base_pool}
    for quest in quests:
        if quest.get("completed"):
            continue  # уже выданная награда остаётся как была
        qid = quest.get("id")
        if active and qid in overrides:
            quest["reward_type"] = "snowflakes"
            quest["reward_amount"] = overrides[qid]
        elif quest.get("reward_type") == "snowflakes" and qid in base:
            # ивент закончился — возвращаем обычную награду
            quest["reward_type"] = base[qid]["reward_type"]
            quest["reward_amount"] = base[qid]["reward_amount"]


def sync_daily_rewards(user_data: Dict, user_id: str, base_pool: List[Dict]) -> None:
    active = user_phase(user_id) == "calendar"
    _sync_quests(user_data.get("daily_quests", []), base_pool, EVENT_DAILY_REWARDS, active)


def sync_weekly_rewards(user_data: Dict, user_id: str, base_pool: List[Dict]) -> None:
    active = user_phase(user_id) == "calendar"
    _sync_quests(user_data.get("weekly_quests", []), base_pool, EVENT_WEEKLY_REWARDS, active)


# ======================================================================
# Адвент-календарь
# ======================================================================
def apply_claim(data: Dict, user_id: str, today: date, rng=random) -> Dict[str, Any]:
    """Выдаёт награду за сегодня. Ничего не сохраняет и не отправляет."""
    user = data.get("users", {}).get(user_id)
    if not user:
        return {"ok": False, "error": "no_user"}
    if phase(today) != "calendar":
        return {"ok": False, "error": "not_active"}
    reward = ADVENT_REWARDS.get(today)
    if not reward:
        return {"ok": False, "error": "no_reward"}

    adv = user.setdefault("advent", {})
    claimed = adv.setdefault("claimed", [])
    key = today.isoformat()
    if key in claimed:
        return {"ok": False, "error": "already"}

    card = None
    if reward.get("card_rarity"):
        pool = [
            c for c in data.get("cards", [])
            if c.get("rarity") == reward["card_rarity"] and c.get("available", True)
        ]
        if not pool:
            return {"ok": False, "error": "no_cards", "rarity": reward["card_rarity"]}
        card = rng.choice(pool)

    if reward.get("cents"):
        user["cents"] = user.get("cents", 0) + reward["cents"]
    if reward.get("free_rolls"):
        user["free_rolls"] = user.get("free_rolls", 0) + reward["free_rolls"]
    if reward.get("snowflakes"):
        user["snowflakes"] = user.get("snowflakes", 0) + reward["snowflakes"]
    if reward.get("rolls_box"):
        user["pending_rolls_box"] = user.get("pending_rolls_box", 0) + reward["rolls_box"]
    if reward.get("collab_pack"):
        user["pending_collab_packs"] = user.get("pending_collab_packs", 0) + reward["collab_pack"]
    if card:
        user.setdefault("cards", []).append(card["id"])

    claimed.append(key)
    return {"ok": True, "reward": reward, "card": card}


def _calendar_view(user: Dict, today: date, debug_note: str = "") -> Tuple[str, InlineKeyboardMarkup]:
    claimed = set((user.get("advent") or {}).get("claimed", []))
    lines = []
    if debug_note:
        lines.append(debug_note)
    lines += [
        "🎄 <b>Адвент-календарь</b>",
        "Каждый день с 24 по 31 декабря — новый подарок!",
        f"❄️ Ваши снежинки: <b>{user.get('snowflakes', 0)}</b>",
        "",
    ]
    for d in sorted(ADVENT_REWARDS):
        if d.isoformat() in claimed:
            icon = "✅"
        elif d == today:
            icon = "👉"
        elif d < today:
            icon = "❌"
        else:
            icon = "🔒"
        suffix = " <b>(сегодня)</b>" if d == today else ""
        lines.append(f"{icon} <b>{d.strftime('%d.%m')}</b> — {describe_reward(ADVENT_REWARDS[d])}{suffix}")

    today_claimed = today.isoformat() in claimed
    lines.append("")
    if today_claimed:
        lines.append("✅ Сегодняшняя награда получена. Возвращайтесь завтра!")
    else:
        lines.append("🎁 Сегодняшняя награда ждёт вас!")
    lines.append("")
    lines.append("💡 Пропущенный день получить нельзя. Снежинки также дают за квесты в дни ивента.")
    if EVENT_SHOP_ENABLED:
        lines.append("🛍 Потратить снежинки можно будет в ивентовом магазине после окончания календаря.")

    if today_claimed:
        button = InlineKeyboardButton("✅ Награда за сегодня получена", callback_data="advent_done")
    else:
        button = InlineKeyboardButton("🎁 Получить награду", callback_data="advent_claim")
    return "\n".join(lines), InlineKeyboardMarkup([[button]])


def _debug_note(user_id: str, data: Dict) -> str:
    dbg = data.get("event_debug_date")
    if dbg and user_id in data.get("admins", []):
        return f"🧪 <i>Тестовая дата для админа: {html.escape(str(dbg))}</i>"
    return ""


async def _show(update: Update, text: str, markup: Optional[InlineKeyboardMarkup]) -> None:
    query = getattr(update, "callback_query", None)
    if query:
        try:
            await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        except Exception as e:  # noqa: BLE001
            if "not modified" not in str(e).lower():
                logger.warning("advent: не удалось отредактировать сообщение: %s", e)
        return
    await update.message.reply_text(text, reply_markup=markup, parse_mode="HTML")


async def advent_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Кнопка «🎄 Адвент-календарь»."""
    try:
        user_id = str(update.effective_user.id)
        data = storage.load_data()
        user = data["users"].get(user_id)
        if not user:
            await update.message.reply_text("❌ Сначала нажмите /start")
            return
        today = event_today(user_id, data)
        ph = phase(today)
        if ph == "calendar":
            text, markup = _calendar_view(user, today, _debug_note(user_id, data))
            await _show(update, text, markup)
        elif ph == "shop":
            await update.message.reply_text(
                "🎄 Адвент-календарь завершён. Спасибо, что были с нами!\n"
                "Ваши снежинки можно потратить в ❄️ Ивентовом магазине."
            )
            await event_shop_open(update, context)
        elif ph == "before":
            await update.message.reply_text(
                f"🎄 Адвент-календарь начнётся {ADVENT_START.strftime('%d.%m')}. Загляните позже!"
            )
        else:
            await update.message.reply_text("🎄 Адвент-календарь завершён.")
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка advent_menu: %s", e, exc_info=True)
        await update.message.reply_text("❌ Произошла ошибка")


async def _send_reward_messages(context, chat_id: int, res: Dict, user: Dict, today: date) -> None:
    reward = res["reward"]
    card = res.get("card")
    lines = [
        f"🎄 <b>Награда за {today.strftime('%d.%m')}</b>",
        "",
        "🎁 Вы получили:",
    ]
    if reward.get("cents"):
        lines.append(f"• {reward['cents']} бэт-коинов 💰")
    if reward.get("free_rolls"):
        lines.append(f"• {reward['free_rolls']} {_plural(reward['free_rolls'], 'попытка', 'попытки', 'попыток')} 🔍")
    if card:
        lines.append(f"• карта <b>{html.escape(card['title'])}</b> ({html.escape(card['rarity'])}) 🎴")
    if reward.get("rolls_box"):
        lines.append("• Rolls-Box 📦 (нажмите «Открыть» ниже)")
    if reward.get("collab_pack"):
        lines.append("• Collaboration Pack 🤝 (нажмите «Открыть» ниже)")
    if reward.get("snowflakes"):
        lines.append(f"• {snowflakes_text(reward['snowflakes'])}")
    lines.append("")
    lines.append(f"❄️ Всего снежинок: <b>{user.get('snowflakes', 0)}</b>")
    text = "\n".join(lines)

    buttons = []
    if reward.get("rolls_box"):
        buttons.append([InlineKeyboardButton("📦 Открыть Rolls-Box", callback_data="open_single_rolls_box")])
    if reward.get("collab_pack"):
        buttons.append([InlineKeyboardButton("🎁 Открыть Collaboration Pack", callback_data="open_collab_single")])
    markup = InlineKeyboardMarkup(buttons) if buttons else None

    if card:
        await send_card(None, card, context, caption=text, reply_markup=markup, chat_id=chat_id)
    else:
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=markup)


_CLAIM_ERRORS = {
    "no_user": "❌ Сначала нажмите /start",
    "not_active": "🎄 Адвент-календарь сейчас недоступен.",
    "no_reward": "🎄 На сегодня награды нет.",
    "already": "✅ Награда за сегодня уже получена. Приходите завтра!",
}


async def _claim(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user_id = str(query.from_user.id)
    data = storage.load_data()
    if data.get("maintenance_mode") and user_id not in data.get("admins", []):
        await query.answer("🔧 Ведутся технические работы. Попробуйте позже.", show_alert=True)
        return

    today = event_today(user_id, data)
    res = apply_claim(data, user_id, today)
    if not res["ok"]:
        err = res["error"]
        if err == "no_cards":
            msg = f"⚠️ Сейчас нет доступных карт редкости {res['rarity']}. Сообщите администратору — награда не потеряна."
            logger.error("Адвент: нет доступных карт %s для игрока %s", res["rarity"], user_id)
        else:
            msg = _CLAIM_ERRORS.get(err, "❌ Не удалось получить награду")
        await query.answer(msg, show_alert=True)
        if err == "already":  # обновим сообщение, чтобы кнопка стала неактивной
            text, markup = _calendar_view(data["users"][user_id], today, _debug_note(user_id, data))
            await _show(update, text, markup)
        return

    storage.save_data(data)
    user = data["users"][user_id]
    logger.info("Адвент: игрок %s получил награду за %s: %s", user_id, today, res["reward"])
    await query.answer("🎁 Награда получена!")

    text, markup = _calendar_view(user, today, _debug_note(user_id, data))
    await _show(update, text, markup)
    await _send_reward_messages(context, query.message.chat_id, res, user, today)


async def advent_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    try:
        if query.data == "advent_claim":
            await _claim(update, context)
        elif query.data == "advent_done":
            await query.answer("✅ Награда за сегодня уже получена. Приходите завтра!", show_alert=True)
        else:
            await query.answer()
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка advent_callback: %s", e, exc_info=True)
        try:
            await query.answer("❌ Произошла ошибка", show_alert=True)
        except Exception:  # noqa: BLE001
            pass


# ======================================================================
# Ивентовый магазин
# ======================================================================
def _shop_entries(data: Dict) -> List[Tuple[Dict, int]]:
    by_id = {c.get("id"): c for c in data.get("cards", [])}
    out: List[Tuple[Dict, int]] = []
    for card_id, price in EVENT_SHOP_ITEMS.items():
        card = by_id.get(card_id)
        if card:
            out.append((card, int(price)))
        else:
            logger.warning("Ивентовый магазин: карта #%s не найдена в базе", card_id)
    return out


def _shop_caption(card: Dict, price: int, flakes: int) -> str:
    text = (
        f"🛍 <b>Ивентовый магазин</b>\n"
        f"❄️ Ваши снежинки: <b>{flakes}</b>\n\n"
        f"<b>{html.escape(str(card.get('title', '')))}</b>\n"
        f"Редкость: {html.escape(str(card.get('rarity', '')))}"
    )
    if card.get("catchphrase"):
        text += f"\n<blockquote><i>{html.escape(card['catchphrase'])}</i></blockquote>"
    text += f"\n\n💰 Цена: <b>{snowflakes_text(price)}</b>"
    return text


async def _render_shop_page(update: Update, context, user_id: str, page: int) -> None:
    query = getattr(update, "callback_query", None)
    chat_id = query.message.chat_id if query else update.effective_chat.id
    data = storage.load_data()
    user = data["users"].get(user_id, {})
    entries = _shop_entries(data)
    if not entries:
        text = f"🛍 <b>Ивентовый магазин</b>\n❄️ Ваши снежинки: <b>{user.get('snowflakes', 0)}</b>\n\nПока в магазине нет товаров."
        await _show(update, text, None)
        return
    page = max(0, min(page, len(entries) - 1))
    card, price = entries[page]
    flakes = user.get("snowflakes", 0)

    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"evs_nav_{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page + 1}/{len(entries)}", callback_data="evs_info"))
    if page < len(entries) - 1:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"evs_nav_{page + 1}"))
    if flakes >= price:
        buy = InlineKeyboardButton(f"❄️ Купить за {price}", callback_data=f"evs_buy_{card['id']}")
    else:
        buy = InlineKeyboardButton(f"❌ Не хватает снежинок ({flakes}/{price})", callback_data="evs_no")
    markup = InlineKeyboardMarkup([nav, [buy]])
    caption = _shop_caption(card, price, flakes)

    if query:
        try:
            media_value = card.get("file_id") if card.get("media_source") == "file_id" else card.get("image_url")
            is_video = card.get("media_type") == "animation"
            if is_video:
                media = InputMediaVideo(media=media_value, caption=caption, parse_mode="HTML", supports_streaming=True)
            else:
                media = InputMediaPhoto(media=media_value, caption=caption, parse_mode="HTML")
            await query.edit_message_media(media=media, reply_markup=markup)
            return
        except Exception as e:  # noqa: BLE001
            if "not modified" in str(e).lower():
                return
            logger.info("Магазин: редактирование не вышло (%s), отправляю карточку заново", e)
            try:
                await query.message.delete()
            except Exception:  # noqa: BLE001
                pass
    await send_card(None, card, context, caption=caption, reply_markup=markup, chat_id=chat_id)


async def event_shop_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Кнопка «❄️ Ивентовый магазин»."""
    try:
        user_id = str(update.effective_user.id)
        data = storage.load_data()
        if user_id not in data["users"]:
            await update.message.reply_text("❌ Сначала нажмите /start")
            return
        ph = phase(event_today(user_id, data))
        if ph == "calendar":
            await update.message.reply_text(
                "🛍 Ивентовый магазин откроется после окончания адвент-календаря "
                f"({(ADVENT_END + timedelta(days=1)).strftime('%d.%m')}). Копите снежинки! ❄️"
            )
            return
        if ph != "shop":
            await update.message.reply_text("🛍 Ивентовый магазин сейчас недоступен.")
            return
        await _render_shop_page(update, context, user_id, 0)
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка event_shop_open: %s", e, exc_info=True)
        await update.message.reply_text("❌ Произошла ошибка")


async def _buy(update: Update, context, card_id: int) -> None:
    query = update.callback_query
    user_id = str(query.from_user.id)
    data = storage.load_data()
    user = data["users"].get(user_id)
    if not user:
        await query.answer("❌ Профиль не найден", show_alert=True)
        return
    if data.get("maintenance_mode") and user_id not in data.get("admins", []):
        await query.answer("🔧 Ведутся технические работы. Попробуйте позже.", show_alert=True)
        return
    if phase(event_today(user_id, data)) != "shop":
        await query.answer("🛍 Магазин сейчас недоступен.", show_alert=True)
        return
    entries = _shop_entries(data)
    index = next((i for i, (c, _) in enumerate(entries) if c["id"] == card_id), None)
    if index is None:
        await query.answer("⚠️ Этот товар больше не продаётся.", show_alert=True)
        return
    card, price = entries[index]
    flakes = user.get("snowflakes", 0)
    if flakes < price:
        await query.answer("❌ Недостаточно снежинок!", show_alert=True)
        return

    user["snowflakes"] = flakes - price
    user.setdefault("cards", []).append(card["id"])
    storage.save_data(data)
    logger.info("Ивентовый магазин: игрок %s купил карту #%s за %s снежинок", user_id, card["id"], price)

    await query.answer(f"✅ Вы купили {card['title']}!", show_alert=True)
    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text=(
            f"✅ <b>Покупка успешна!</b>\n"
            f"🃏 Карта: <b>{html.escape(card['title'])}</b>\n"
            f"🌟 Редкость: {html.escape(card['rarity'])}\n"
            f"❄️ Списано: {snowflakes_text(price)}\n"
            f"💳 Остаток: {snowflakes_text(user['snowflakes'])}"
        ),
        parse_mode="HTML",
    )
    await _render_shop_page(update, context, user_id, index)


async def event_shop_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    try:
        user_id = str(query.from_user.id)
        data = query.data
        if data.startswith("evs_nav_"):
            await query.answer()
            await _render_shop_page(update, context, user_id, int(data.replace("evs_nav_", "")))
        elif data.startswith("evs_buy_"):
            await _buy(update, context, int(data.replace("evs_buy_", "")))
        elif data == "evs_no":
            await query.answer("❌ Недостаточно снежинок для покупки!", show_alert=True)
        elif data == "evs_info":
            await query.answer("Используйте ◀️ и ▶️ для навигации")
        else:
            await query.answer()
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка event_shop_callback: %s", e, exc_info=True)
        try:
            await query.answer("❌ Произошла ошибка", show_alert=True)
        except Exception:  # noqa: BLE001
            pass


# ======================================================================
# Админ-команды
# ======================================================================
def _is_admin(update: Update) -> bool:
    return str(update.effective_user.id) in storage.load_data().get("admins", [])


def _find_user(data: Dict, target: str) -> Optional[str]:
    if target.startswith("@"):
        name = target[1:].strip().lower()
        for uid, u in data["users"].items():
            if (u.get("username") or "").lower() == name:
                return uid
        return None
    return target if target in data["users"] else None


async def add_snowflakes_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_snowflakes [@никнейм_или_ID] [количество] — выдать (или списать, если число отрицательное)."""
    try:
        if not _is_admin(update):
            await update.message.reply_text("🚫 Только для администратора!")
            return
        if not context.args or len(context.args) < 2:
            await update.message.reply_text(
                "ℹ️ Формат: /add_snowflakes [@никнейм или ID] [количество]\n"
                "Примеры:\n/add_snowflakes @username 5 — выдать 5 снежинок\n"
                "/add_snowflakes 881692999 -2 — списать 2 снежинки"
            )
            return
        data = storage.load_data()
        try:
            amount = int(context.args[1])
        except ValueError:
            await update.message.reply_text("⚠️ Количество должно быть целым числом!")
            return
        uid = _find_user(data, context.args[0])
        if not uid:
            await update.message.reply_text(f"⚠️ Игрок {html.escape(context.args[0])} не найден!")
            return
        user = data["users"][uid]
        old = user.get("snowflakes", 0)
        new = old + amount
        if new < 0:
            await update.message.reply_text(f"⚠️ Нельзя списать больше, чем есть: у игрока {old} ❄️")
            return
        user["snowflakes"] = new
        storage.save_data(data)

        shown = f"@{html.escape(user['username'])}" if user.get("username") else html.escape(user.get("first_name") or uid)
        await update.message.reply_text(
            f"✅ <b>Снежинки изменены!</b>\n👤 Игрок: {shown} (<code>{uid}</code>)\n"
            f"❄️ Было: {old}\n❄️ Стало: {new}",
            parse_mode="HTML",
        )
        if amount > 0:
            try:
                await context.bot.send_message(
                    chat_id=int(uid),
                    text=(
                        f"🎁 <b>Вам выдана награда!</b>\n\n❄️ Получено: {snowflakes_text(amount)}\n"
                        f"❄️ Всего снежинок: <b>{new}</b>"
                    ),
                    parse_mode="HTML",
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("Не удалось уведомить игрока %s о снежинках: %s", uid, e)
        logger.info("Админ %s изменил снежинки игрока %s: %s -> %s", update.effective_user.id, uid, old, new)
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка add_snowflakes_command: %s", e, exc_info=True)
        await update.message.reply_text("❌ Ошибка при изменении снежинок")


async def event_date_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/event_date [ГГГГ-ММ-ДД | off] — тестовая дата ивента ТОЛЬКО для админов."""
    if not _is_admin(update):
        await update.message.reply_text("🚫 Только для администратора!")
        return
    data = storage.load_data()
    if context.args:
        arg = context.args[0].lower()
        if arg == "off":
            # ключ верхнего уровня из БД не удаляется, поэтому «выключаем» значением None
            data["event_debug_date"] = None
            storage.save_data(data)
            await update.message.reply_text("✅ Тестовая дата выключена. Все видят реальную дату.")
            return
        try:
            d = date.fromisoformat(arg)
        except ValueError:
            await update.message.reply_text("⚠️ Формат даты: ГГГГ-ММ-ДД, например /event_date 2026-12-26")
            return
        data["event_debug_date"] = d.isoformat()
        storage.save_data(data)
        await update.message.reply_text(
            f"🧪 Тестовая дата для админов: {d.isoformat()} (фаза: {phase(d)}).\n"
            f"Игроки видят реальную дату. Не забудьте выключить: /event_date off\n"
            f"Награды, полученные на тестовой дате, настоящие: после проверки сбросьте их /advent_reset."
        )
        return
    dbg = data.get("event_debug_date")
    await update.message.reply_text(
        f"📅 Реальная дата (МСК): {_real_today().isoformat()} (фаза: {phase(_real_today())})\n"
        f"🧪 Тестовая дата для админов: {dbg or 'выключена'}\n\n"
        f"Команды: /event_date ГГГГ-ММ-ДД, /event_date off"
    )


async def advent_reset_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/advent_reset [@никнейм_или_ID] — сбросить отметки получения календаря (без отзыва наград!)."""
    if not _is_admin(update):
        await update.message.reply_text("🚫 Только для администратора!")
        return
    data = storage.load_data()
    target = context.args[0] if context.args else str(update.effective_user.id)
    uid = _find_user(data, target)
    if not uid:
        await update.message.reply_text("⚠️ Игрок не найден!")
        return
    data["users"][uid].pop("advent", None)
    storage.save_data(data)
    await update.message.reply_text(
        f"✅ Отметки календаря сброшены у {html.escape(target)}. Выданные награды НЕ отозваны: "
        f"при необходимости уберите их вручную (/add_snowflakes с минусом и т.д.).",
        parse_mode="HTML",
    )


async def _announce_job(bot, admin_chat_id: int, ph: str) -> None:
    data = storage.load_data()
    if ph == "calendar":
        text = (
            "🎄 <b>Стартовал Адвент-календарь!</b>\n\n"
            f"С {ADVENT_START.strftime('%d.%m')} по {ADVENT_END.strftime('%d.%m')} заходите в "
            f"«{CALENDAR_BUTTON}» каждый день и забирайте подарки.\n"
            "❄️ Снежинки — новая валюта ивента: их дают за календарь и за квесты."
        )
    else:
        text = (
            "❄️ <b>Открылся Ивентовый магазин!</b>\n\n"
            f"Тратьте снежинки на эксклюзивные карты: кнопка «{SHOP_BUTTON}» в главном меню."
        )
    ok = failed = 0
    for uid in list(data["users"].keys()):
        try:
            await bot.send_message(
                chat_id=int(uid), text=text, parse_mode="HTML",
                reply_markup=ReplyKeyboardMarkup(main_keyboard_rows(uid), resize_keyboard=True),
            )
            ok += 1
        except Exception:  # noqa: BLE001
            failed += 1
        await asyncio.sleep(0.05)
    await bot.send_message(chat_id=admin_chat_id, text=f"📢 Объявление ивента отправлено: ✅ {ok}, ❌ {failed}")


async def advent_announce_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/advent_announce — рассылка с обновлением кнопки в главном меню у всех игроков."""
    if not _is_admin(update):
        await update.message.reply_text("🚫 Только для администратора!")
        return
    ph = phase(_real_today())
    if ph not in ("calendar", "shop"):
        await update.message.reply_text("ℹ️ Сейчас нечего объявлять (по реальной дате ивент не идёт и магазин закрыт).")
        return
    n = len(storage.load_data()["users"])
    await update.message.reply_text(f"📢 Рассылаю объявление {n} игрокам (около {max(1, n // 20)} сек)…")
    context.application.create_task(_announce_job(context.bot, update.effective_chat.id, ph))
