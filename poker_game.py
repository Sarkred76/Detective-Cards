"""
poker_game.py — мини-игра «Покер» (7 карт, лучшая комбинация из 5).

СЕЙЧАС игра доступна только админам (POKER_ADMIN_ONLY = True) через команду /poker.
Чтобы открыть всем: поставить POKER_ADMIN_ONLY = False (и добавить кнопку в меню — это
сделаем отдельно, когда решите запускать).

КОМАНДЫ (все — только для админов, кроме самой игры после запуска для всех)
    /poker                 — меню игры и кнопка «Играть»
    /poker_upload          — загрузка 52 картинок карт (получение file_id)
    /poker_stop            — выйти из режима загрузки
    /poker_set 10h         — заменить одну карту (следующее фото будет ею)
    /poker_status          — сколько карт загружено, готова ли игра к запуску
    /poker_preview         — прислать все загруженные карты для проверки глазами
    /poker_test [комбо]    — тестовая раздача заданной комбинации (без списаний и наград)

В main.py подключается одной строкой: poker_game.register(application)
"""
from __future__ import annotations

import asyncio
import html
import logging
import random
import re
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import storage
from media_tools import send_card

logger = logging.getLogger(__name__)

# ======================================================================
# НАСТРОЙКИ
# ======================================================================
POKER_ADMIN_ONLY = True          # True — играют только админы; False — все игроки
POKER_ADMIN_FREE_PLAY = True     # админы играют бесплатно и без лимита (для проверок)
POKER_COST = 1000                # стоимость игры, бэт-коины
POKER_DAILY_LIMIT = 5            # игр в день (сброс в 00:00 МСК)
POKER_CARD_DELAY = 1.0           # пауза между картами, секунд

POKER_NOTIFY_USERNAME = "Sarkred76"   # кому слать уведомление о Флеш-рояле (без @)
POKER_COUPON_CONTACT = "@Sarkred76"   # куда игрок присылает скриншот за купон

MSK = timezone(timedelta(hours=3))
POKER_CARDS_KEY = "poker_cards"            # {"10h": file_id, ...} — хранится в БД
POKER_ROYAL_LOG_KEY = "poker_royal_log"    # журнал Флеш-роялей

# Награды. Ключи: cents, free_rolls, card_rarity, coupon.
POKER_REWARDS: Dict[str, Dict[str, Any]] = {
    "pair":           {"name": "Пара",         "cents": 500},
    "two_pair":       {"name": "Две пары",     "free_rolls": 5},
    "trips":          {"name": "Сет",          "card_rarity": "Epic"},
    "straight":       {"name": "Стрит",        "cents": 7000},
    "flush":          {"name": "Флеш",         "free_rolls": 12},
    "full_house":     {"name": "Фулл-хаус",    "card_rarity": "Epic Team-up"},
    "quads":          {"name": "Каре",         "free_rolls": 30},
    "straight_flush": {"name": "Стрит-флеш",   "card_rarity": "Highlight"},
    "royal_flush":    {"name": "Флеш-рояль",   "coupon": True},
}
COMBO_NAMES = {"high_card": "Старшая карта", **{k: v["name"] for k, v in POKER_REWARDS.items()}}

# ======================================================================
# Колода
# ======================================================================
RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
SUITS = ["c", "d", "h", "s"]  # трефы, бубны, червы, пики
SUIT_SYMBOL = {"c": "♣", "d": "♦", "h": "♥", "s": "♠"}
RANK_VALUE = {r: i + 2 for i, r in enumerate(RANKS)}
# Канонический порядок загрузки: все трефы 2..A, затем бубны, червы, пики.
DECK: List[str] = [r + s for s in SUITS for r in RANKS]


def label(key: str) -> str:
    return key[:-1] + SUIT_SYMBOL[key[-1]]


# ======================================================================
# Распознавание карты по подписи / имени файла
# ======================================================================
_SUIT_SYMS = {"♣": "c", "♧": "c", "♦": "d", "♢": "d", "♥": "h", "♡": "h", "♠": "s", "♤": "s"}
_SUIT_WORDS = [
    ("club", "c"), ("треф", "c"), ("крест", "c"),
    ("diamond", "d"), ("бубн", "d"), ("бубен", "d"),
    ("heart", "h"), ("черв", "h"), ("чирв", "h"),
    ("spade", "s"), ("пик", "s"),
]
_RANK_WORDS = [
    ("ace", "A"), ("king", "K"), ("queen", "Q"), ("jack", "J"),
    ("туз", "A"), ("король", "K"), ("дама", "Q"), ("валет", "J"),
    ("ten", "10"), ("nine", "9"), ("eight", "8"), ("seven", "7"), ("six", "6"),
    ("five", "5"), ("four", "4"), ("three", "3"), ("two", "2"),
    ("десят", "10"), ("девят", "9"), ("восьм", "8"), ("семер", "7"), ("шест", "6"),
    ("пят", "5"), ("четв", "4"), ("трой", "3"), ("двой", "2"),
]
_SUIT_CHARS = "cdhs♣♧♦♢♥♡♠♤"


def _key(rank: str, suit: str) -> str:
    return rank.upper() + _SUIT_SYMS.get(suit, suit)


def _parse_compact(token: str) -> Optional[str]:
    m = re.fullmatch(r"(10|[2-9]|[jqka])[\s_\-]*([" + _SUIT_CHARS + "])", token)
    if m:
        return _key(m.group(1), m.group(2))
    m = re.fullmatch(r"([" + _SUIT_CHARS + r"])[\s_\-]*(10|[2-9]|[jqka])", token)
    if m:
        return _key(m.group(2), m.group(1))
    return None


def parse_card(text: Optional[str]) -> Optional[str]:
    """'10h', 'Kd', 'card_Qh.jpg', 'ace_of_spades.png', 'король червей', '7♣' -> ключ карты ('10h', 'Kd', 'Qh', 'As', 'Kh', '7c')."""
    if not text:
        return None
    s = unicodedata.normalize("NFKC", str(text)).lower().strip()
    s = re.sub(r"\.(png|jpe?g|webp|gif|bmp)$", "", s)

    # 1) вся строка — это карта: 10h, kd, a♠, h10
    key = _parse_compact(s)
    if key:
        return key

    # 2) слова: ace_of_spades, 7 of clubs, король червей
    suits = {v for sym, v in _SUIT_SYMS.items() if sym in s}
    suits |= {v for w, v in _SUIT_WORDS if w in s}
    if len(suits) == 1:
        ranks = {v for w, v in _RANK_WORDS if w in s}
        if len(ranks) <= 1:
            if ranks:
                rank = ranks.pop()
            else:
                cand = set(re.findall(r"(?<!\d)(10|[2-9])(?!\d)", s))
                cand |= {x.upper() for x in re.findall(r"(?<![a-zа-я])([jqka])(?![a-zа-я])", s)}
                rank = cand.pop() if len(cand) == 1 else None
            if rank:
                return rank + suits.pop()
        return None

    # 3) карта «спрятана» в имени файла: card_Qh, deck-10d-front
    found = {k for k in (_parse_compact(t) for t in re.split(r"[\s_\-.,]+", s)) if k}
    return found.pop() if len(found) == 1 else None


# ======================================================================
# Оценка руки (лучшая комбинация из 7 карт)
# ======================================================================
def _straight_high(values) -> int:
    rs = set(values)
    if 14 in rs:
        rs.add(1)  # туз может быть младшей картой (A-2-3-4-5)
    for high in range(14, 4, -1):
        if all((high - i) in rs for i in range(5)):
            return high
    return 0


def evaluate(keys: List[str]) -> str:
    """Возвращает категорию: high_card, pair, two_pair, trips, straight, flush,
    full_house, quads, straight_flush, royal_flush."""
    ranks = [RANK_VALUE[k[:-1]] for k in keys]
    by_suit: Dict[str, List[int]] = {}
    for k in keys:
        by_suit.setdefault(k[-1], []).append(RANK_VALUE[k[:-1]])
    flush_suit = next((s for s, v in by_suit.items() if len(v) >= 5), None)
    if flush_suit:
        sf = _straight_high(by_suit[flush_suit])
        if sf == 14:
            return "royal_flush"
        if sf:
            return "straight_flush"
    counts = sorted(Counter(ranks).values(), reverse=True)
    if counts[0] == 4:
        return "quads"
    if counts[0] == 3 and len(counts) > 1 and counts[1] >= 2:
        return "full_house"
    if flush_suit:
        return "flush"
    if _straight_high(ranks):
        return "straight"
    if counts[0] == 3:
        return "trips"
    if counts[0] == 2 and len(counts) > 1 and counts[1] == 2:
        return "two_pair"
    if counts[0] == 2:
        return "pair"
    return "high_card"


# ======================================================================
# Вспомогательное
# ======================================================================
_busy: set = set()                      # игроки, у которых сейчас идёт раздача
_sessions: Dict[str, Dict[str, Any]] = {}   # режим загрузки картинок у админов


def _is_admin_id(uid: str, data: Dict) -> bool:
    return uid in data.get("admins", [])


def _allowed(uid: str, data: Dict) -> bool:
    return (not POKER_ADMIN_ONLY) or _is_admin_id(uid, data)


def _free_play(uid: str, data: Dict) -> bool:
    return POKER_ADMIN_FREE_PLAY and _is_admin_id(uid, data)


def _today() -> str:
    return datetime.now(MSK).strftime("%Y-%m-%d")


def plays_left(user: Dict) -> int:
    p = user.get("poker") or {}
    used = p.get("plays", 0) if p.get("day") == _today() else 0
    return max(0, POKER_DAILY_LIMIT - used)


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if 10 < n % 100 < 20:
        return many
    if n % 10 == 1:
        return one
    if 2 <= n % 10 <= 4:
        return few
    return many


def describe_reward(r: Dict[str, Any]) -> str:
    if r.get("coupon"):
        return "купон на любую карту, кроме Limited 🎟"
    if r.get("cents"):
        return f"{r['cents']} бэт-коинов 💰"
    if r.get("free_rolls"):
        return f"{r['free_rolls']} {_plural(r['free_rolls'], 'попытка', 'попытки', 'попыток')} 🔍"
    if r.get("card_rarity"):
        return f"случайная карта {r['card_rarity']} 🎴"
    return "—"


def uploaded_cards(data: Dict) -> Dict[str, str]:
    return data.get(POKER_CARDS_KEY) or {}


def missing_cards(data: Dict) -> List[str]:
    have = uploaded_cards(data)
    return [k for k in DECK if not have.get(k)]


def readiness_problems(data: Dict) -> List[str]:
    problems = []
    miss = missing_cards(data)
    if miss:
        problems.append(f"загружено карт {52 - len(miss)}/52 (команда /poker_upload)")
    for r in POKER_REWARDS.values():
        rarity = r.get("card_rarity")
        if rarity and not [c for c in data.get("cards", []) if c.get("rarity") == rarity and c.get("available", True)]:
            problems.append(f"нет доступных карт редкости {rarity} для наград")
    return sorted(set(problems))


def _find_user_by_username(data: Dict, username: str) -> Optional[str]:
    name = username.lstrip("@").lower()
    for uid, u in data.get("users", {}).items():
        if (u.get("username") or "").lower() == name:
            return uid
    return None


def _user_title(uid: str, user: Dict) -> str:
    nick = user.get("username")
    name = html.escape((user.get("first_name") or "").strip() or uid)
    return f"@{html.escape(nick)}" if nick else name


# ======================================================================
# Раздача и награды (чистая логика)
# ======================================================================
def build_outcome(data: Dict, cards: List[str], rng=random) -> Dict[str, Any]:
    category = evaluate(cards)
    reward = POKER_REWARDS.get(category)
    card = None
    if reward and reward.get("card_rarity"):
        pool = [c for c in data.get("cards", []) if c.get("rarity") == reward["card_rarity"] and c.get("available", True)]
        if not pool:
            return {"error": "no_cards", "rarity": reward["card_rarity"], "category": category, "cards": cards}
        card = rng.choice(pool)
    return {"category": category, "reward": reward, "card": card, "cards": cards}


def apply_reward(user: Dict, outcome: Dict[str, Any]) -> None:
    reward = outcome.get("reward") or {}
    if reward.get("cents"):
        user["cents"] = user.get("cents", 0) + reward["cents"]
    if reward.get("free_rolls"):
        user["free_rolls"] = user.get("free_rolls", 0) + reward["free_rolls"]
    if outcome.get("card"):
        user.setdefault("cards", []).append(outcome["card"]["id"])


async def _notify_royal(bot, data: Dict, uid: str, user: Dict, cards: List[str], test: bool = False) -> bool:
    header = "🧪 <b>ТЕСТ</b>\n" if test else ""
    footer = (
        "Это проверка уведомления, выдавать ничего не нужно."
        if test
        else "Игрок должен прислать скриншот в личные сообщения. Нужно выдать карту на выбор (любая, кроме Limited)."
    )
    text = (
        f"{header}👑 <b>ФЛЕШ-РОЯЛЬ в Покере!</b>\n\n"
        f"👤 Игрок: {_user_title(uid, user)} (<code>{uid}</code>)\n"
        f"🃏 Карты: {' '.join(label(k) for k in cards)}\n\n"
        f"{footer}"
    )
    recipients: List[str] = []
    target = _find_user_by_username(data, POKER_NOTIFY_USERNAME)
    if target:
        recipients.append(target)
    else:
        logger.warning("Покер: @%s не найден среди игроков, уведомление уйдёт первому админу", POKER_NOTIFY_USERNAME)
    admins = data.get("admins", [])
    if admins and admins[0] not in recipients:
        recipients.append(admins[0])
    for rid in recipients:
        try:
            await bot.send_message(chat_id=int(rid), text=text, parse_mode="HTML")
            return True
        except Exception as e:  # noqa: BLE001
            logger.error("Покер: не удалось уведомить %s о Флеш-рояле: %s", rid, e)
    return False


# ======================================================================
# Игра
# ======================================================================
def _rules_text(data: Dict, user: Dict, uid: str) -> str:
    lines = [
        "🃏 <b>Покер</b>",
        "📜 <b>Правила:</b>",
        f"• Стоимость игры: {POKER_COST} бэт-коинов",
        "• Вам раздают 7 карт; берётся лучшая комбинация из 5 карт",
        f"• Лимит: {POKER_DAILY_LIMIT} игр в день (сброс в 00:00 МСК)",
        "",
        "🎁 <b>Награды:</b>",
    ]
    for key in ("pair", "two_pair", "trips", "straight", "flush", "full_house", "quads", "straight_flush", "royal_flush"):
        r = POKER_REWARDS[key]
        lines.append(f"• {r['name']} — {describe_reward(r)}")
    lines.append("")
    lines.append(f"💰 Ваш баланс: <b>{user.get('cents', 0)}</b> бэт-коинов")
    if _free_play(uid, data):
        lines.append("🛠 <i>Режим администратора: бесплатно и без лимита. Награды настоящие.</i>")
    else:
        lines.append(f"🎮 Осталось игр сегодня: <b>{plays_left(user)}/{POKER_DAILY_LIMIT}</b>")
    return "\n".join(lines)


def _result_text(outcome: Dict[str, Any], user: Dict, uid: str, data: Dict, test: bool) -> str:
    cat = outcome["category"]
    cards = outcome["cards"]
    lines = []
    if test:
        lines.append("🧪 <b>ТЕСТОВАЯ РАЗДАЧА</b> (награда не выдаётся)")
    lines.append("🃏 <b>Покер</b>")
    lines.append(f"Ваши карты: {' '.join(label(k) for k in cards)}")
    lines.append("")
    if cat == "high_card":
        best = max(cards, key=lambda k: RANK_VALUE[k[:-1]])
        lines.append(f"😔 Комбинация не собрана. Старшая карта: {label(best)}")
    else:
        reward = outcome["reward"]
        lines.append(f"✨ Комбинация: <b>{reward['name']}</b>")
        if reward.get("coupon"):
            lines.append("🎟 <b>Купон на получение любой карты, кроме Limited!</b>")
            lines.append(
                f"Отправьте скриншот этого сообщения в личные сообщения {html.escape(POKER_COUPON_CONTACT)} — "
                f"администратор выдаст вам карту."
            )
        elif outcome.get("card"):
            c = outcome["card"]
            lines.append(f"🎁 Награда: карта <b>{html.escape(str(c['title']))}</b> ({html.escape(str(c['rarity']))}) 🎴")
        else:
            lines.append(f"🎁 Награда: {describe_reward(reward)}")
    lines.append("")
    lines.append(f"💰 Баланс: <b>{user.get('cents', 0)}</b> бэт-коинов")
    if _free_play(uid, data):
        lines.append("🛠 Режим администратора: бесплатно и без лимита")
    else:
        lines.append(f"🎮 Осталось игр сегодня: <b>{plays_left(user)}/{POKER_DAILY_LIMIT}</b>")
    return "\n".join(lines)


def _again_markup(uid: str, data: Dict, user: Dict) -> Optional[InlineKeyboardMarkup]:
    if _free_play(uid, data) or plays_left(user) > 0:
        return InlineKeyboardMarkup([[InlineKeyboardButton("🃏 Сыграть ещё раз", callback_data="poker_play")]])
    return None


async def _reveal(context, chat_id: int, uid: str, outcome: Dict[str, Any], test: bool) -> None:
    """Показывает 7 карт с паузой в 1 секунду и итог. Выдача награды уже произошла."""
    bot = context.bot
    try:
        data = storage.load_data()
        images = uploaded_cards(data)
        for i, key in enumerate(outcome["cards"], 1):
            file_id = images.get(key)
            try:
                if not file_id:
                    raise RuntimeError("нет file_id")
                await bot.send_photo(chat_id=chat_id, photo=file_id, caption=f"🃏 Карта {i}/7")
            except Exception as e:  # noqa: BLE001
                logger.error("Покер: не удалось отправить картинку %s: %s", key, e)
                await bot.send_message(chat_id=chat_id, text=f"🃏 Карта {i}/7: {label(key)}")
            await asyncio.sleep(POKER_CARD_DELAY)

        data = storage.load_data()
        user = data["users"].get(uid, {})
        text = _result_text(outcome, user, uid, data, test)
        markup = _again_markup(uid, data, user)
        if outcome.get("card") and not test:
            await send_card(None, outcome["card"], context, caption=text, reply_markup=markup, chat_id=chat_id)
        else:
            await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=markup)
    except Exception as e:  # noqa: BLE001
        logger.error("Покер: ошибка показа раздачи: %s", e, exc_info=True)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text="⚠️ Не удалось показать раздачу целиком, но результат учтён. Проверьте баланс и архив.",
            )
        except Exception:  # noqa: BLE001
            pass
    finally:
        _busy.discard(uid)


async def play_round(context, uid: str, chat_id: int, forced_cards: Optional[List[str]] = None, rng=None) -> Dict[str, Any]:
    """Одна игра. Возвращает {"ok": bool, "error": str|None}. Показ раздачи идёт в фоне."""
    rng = rng or random.SystemRandom()
    test = forced_cards is not None
    data = storage.load_data()
    user = data.get("users", {}).get(uid)
    if not user:
        return {"ok": False, "error": "❌ Сначала нажмите /start"}
    if not _allowed(uid, data):
        return {"ok": False, "error": "🚫 Игра пока недоступна"}
    if data.get("maintenance_mode") and not _is_admin_id(uid, data):
        return {"ok": False, "error": "🔧 Ведутся технические работы. Попробуйте позже."}
    if uid in _busy:
        return {"ok": False, "error": "⏳ Раздача уже идёт, дождитесь результата."}
    if not test:
        problems = readiness_problems(data)
        if problems:
            return {"ok": False, "error": "⚠️ Игра не готова: " + "; ".join(problems)}

    free = _free_play(uid, data)
    if not test and not free:
        if plays_left(user) <= 0:
            return {"ok": False, "error": "❌ Лимит игр на сегодня исчерпан. Приходите завтра после 00:00 МСК."}
        if user.get("cents", 0) < POKER_COST:
            return {"ok": False, "error": f"❌ Недостаточно бэт-коинов! Нужно {POKER_COST}, у вас {user.get('cents', 0)}."}

    cards = forced_cards if test else rng.sample(DECK, 7)
    outcome = build_outcome(data, cards, rng)
    if outcome.get("error") == "no_cards":
        logger.error("Покер: нет доступных карт редкости %s", outcome["rarity"])
        return {"ok": False, "error": f"⚠️ Сейчас нет доступных карт редкости {outcome['rarity']}. Игра не списала деньги."}

    if not test:
        if not free:
            user["cents"] = user.get("cents", 0) - POKER_COST
            p = user.get("poker") or {}
            if p.get("day") != _today():
                p = {"day": _today(), "plays": 0}
            p["plays"] = p.get("plays", 0) + 1
            user["poker"] = p
        apply_reward(user, outcome)
        if outcome["category"] == "royal_flush":
            log = data.setdefault(POKER_ROYAL_LOG_KEY, [])
            log.append({"time": int(time.time()), "user_id": uid, "username": user.get("username"), "cards": cards})
        storage.save_data(data)
        logger.info("Покер: игрок %s, карты %s, комбинация %s", uid, " ".join(cards), outcome["category"])

    if outcome["category"] == "royal_flush":
        ok = await _notify_royal(context.bot, data, uid, user, cards, test=test)
        if not ok:
            logger.critical("Покер: УВЕДОМЛЕНИЕ О ФЛЕШ-РОЯЛЕ НЕ ДОСТАВЛЕНО (игрок %s). См. журнал %s", uid, POKER_ROYAL_LOG_KEY)

    _busy.add(uid)
    context.application.create_task(_reveal(context, chat_id, uid, outcome, test))
    return {"ok": True, "outcome": outcome}


# ======================================================================
# Команды игры
# ======================================================================
async def poker_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    data = storage.load_data()
    if not _allowed(uid, data):
        return  # пока игра скрыта от обычных игроков — молчим
    user = data["users"].get(uid)
    if not user:
        await update.message.reply_text("❌ Сначала нажмите /start")
        return
    text = _rules_text(data, user, uid)
    problems = readiness_problems(data)
    if problems and _is_admin_id(uid, data):
        text += "\n\n⚠️ <b>Игра не готова:</b> " + html.escape("; ".join(problems))
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("🃏 Играть", callback_data="poker_play")]])
    await update.message.reply_text(text, reply_markup=markup, parse_mode="HTML")


async def poker_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    try:
        if query.data != "poker_play":
            await query.answer()
            return
        uid = str(query.from_user.id)
        res = await play_round(context, uid, query.message.chat_id)
        if res["ok"]:
            await query.answer()
        else:
            await query.answer(res["error"], show_alert=True)
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка poker_callback: %s", e, exc_info=True)
        try:
            await query.answer("❌ Произошла ошибка", show_alert=True)
        except Exception:  # noqa: BLE001
            pass


TEST_HANDS = {
    "royal":    ["10h", "Jh", "Qh", "Kh", "Ah", "2c", "7d"],
    "sf":       ["5s", "6s", "7s", "8s", "9s", "Kd", "2c"],
    "quads":    ["9c", "9d", "9h", "9s", "2c", "5d", "Kh"],
    "fh":       ["Kc", "Kd", "Kh", "4s", "4c", "9d", "2h"],
    "flush":    ["2d", "5d", "9d", "Jd", "Kd", "3c", "7h"],
    "straight": ["5c", "6d", "7h", "8s", "9c", "Kd", "2h"],
    "trips":    ["Qc", "Qd", "Qh", "3s", "8c", "Jd", "2h"],
    "two_pair": ["Jc", "Jd", "6h", "6s", "Ac", "3d", "9h"],
    "pair":     ["10c", "10d", "3h", "6s", "Ac", "Kd", "8h"],
    "high":     ["2c", "5d", "9h", "Js", "Kc", "3d", "7h"],
}


async def poker_test_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    data = storage.load_data()
    if not _is_admin_id(uid, data):
        return
    arg = context.args[0].lower() if context.args else ""
    if arg not in TEST_HANDS:
        await update.message.reply_text(
            "🧪 Тестовая раздача (без списаний и наград).\nИспользуйте: /poker_test [комбинация]\n"
            "Варианты: " + ", ".join(TEST_HANDS) + "\n\n"
            "royal — проверка уведомления о Флеш-рояле (придёт с пометкой ТЕСТ)."
        )
        return
    res = await play_round(context, uid, update.effective_chat.id, forced_cards=list(TEST_HANDS[arg]))
    if not res["ok"]:
        await update.message.reply_text(res["error"])


# ======================================================================
# Загрузка картинок карт (получение file_id)
# ======================================================================
def _next_missing(data: Dict) -> Optional[str]:
    miss = missing_cards(data)
    return miss[0] if miss else None


def _status_text(data: Dict) -> str:
    have = uploaded_cards(data)
    lines = [f"🃏 Загружено карт: <b>{len([k for k in DECK if have.get(k)])}/52</b>"]
    for s in SUITS:
        keys = [r + s for r in RANKS]
        miss = [label(k) for k in keys if not have.get(k)]
        done = 13 - len(miss)
        lines.append(f"{SUIT_SYMBOL[s]} {done}/13" + (f" — нет: {' '.join(miss)}" if miss and done else ""))
    problems = readiness_problems(data)
    lines.append("")
    lines.append("✅ Игра готова к запуску." if not problems else "⚠️ Не готово: " + html.escape("; ".join(problems)))
    return "\n".join(lines)


async def poker_upload_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    data = storage.load_data()
    if not _is_admin_id(uid, data):
        return
    nxt = _next_missing(data)
    if nxt is None:
        await update.message.reply_text(
            "✅ Все 52 карты уже загружены. Проверить: /poker_preview. Заменить одну: /poker_set 10h"
        )
        return
    _sessions[uid] = {"mode": "seq"}
    await update.message.reply_text(
        "📥 <b>Загрузка карт включена.</b>\n\n"
        "Присылайте картинки — как <b>фото</b> или как <b>файлы</b>. Как бот понимает, какая это карта:\n"
        "1) если в подписи или в имени файла есть карта (<code>10h</code>, <code>Kd</code>, "
        "<code>ace_of_spades</code>, <code>король червей</code>, <code>7♣</code>) — по ней;\n"
        "2) иначе по порядку: трефы 2…A, бубны 2…A, червы 2…A, пики 2…A.\n\n"
        f"Сейчас жду: <b>{label(nxt)}</b> (загружено {52 - len(missing_cards(data))}/52).\n"
        "Выйти из режима: /poker_stop. Статус: /poker_status.",
        parse_mode="HTML",
    )


async def poker_stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    if not _is_admin_id(uid, storage.load_data()):
        return
    if _sessions.pop(uid, None):
        await update.message.reply_text("⏹ Режим загрузки выключен.")
    else:
        await update.message.reply_text("Режим загрузки и так выключен.")


async def poker_set_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    if not _is_admin_id(uid, storage.load_data()):
        return
    key = parse_card(" ".join(context.args)) if context.args else None
    if not key:
        await update.message.reply_text("Использование: /poker_set 10h\nПримеры: 2c, Kd, As, Jh (c♣ d♦ h♥ s♠)")
        return
    _sessions[uid] = {"mode": "set", "target": key}
    await update.message.reply_text(f"📥 Отправьте новое фото для карты <b>{label(key)}</b>.", parse_mode="HTML")


async def poker_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    data = storage.load_data()
    if not _is_admin_id(uid, data):
        return
    await update.message.reply_text(_status_text(data), parse_mode="HTML")


async def _preview_job(bot, chat_id: int, mapping: Dict[str, str]) -> None:
    try:
        keys = [k for k in DECK if mapping.get(k)]
        for i in range(0, len(keys), 10):
            chunk = keys[i:i + 10]
            await bot.send_message(chat_id=chat_id, text=f"Слева направо, сверху вниз: {' '.join(label(k) for k in chunk)}")
            if len(chunk) == 1:
                await bot.send_photo(chat_id=chat_id, photo=mapping[chunk[0]], caption=label(chunk[0]))
            else:
                await bot.send_media_group(
                    chat_id=chat_id,
                    media=[InputMediaPhoto(media=mapping[k], caption=label(k)) for k in chunk],
                )
            await asyncio.sleep(1.5)
        await bot.send_message(chat_id=chat_id, text="✅ Это все загруженные карты. Если какая-то не на месте: /poker_set 10h")
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка _preview_job: %s", e, exc_info=True)
        await bot.send_message(chat_id=chat_id, text=f"❌ Не удалось показать: {e}")


async def poker_preview_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = str(update.effective_user.id)
    data = storage.load_data()
    if not _is_admin_id(uid, data):
        return
    mapping = dict(uploaded_cards(data))
    if not mapping:
        await update.message.reply_text("Пока ни одной карты не загружено: /poker_upload")
        return
    await update.message.reply_text(f"🔎 Присылаю {len(mapping)} карт по 10 штук (около {len(mapping) // 6 + 5} сек)…")
    context.application.create_task(_preview_job(context.bot, update.effective_chat.id, mapping))


async def poker_upload_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Принимает фото/файлы-картинки от админа в режиме загрузки (группа -1: идёт раньше остальных)."""
    msg = update.message
    if not msg or not update.effective_user:
        return
    uid = str(update.effective_user.id)
    session = _sessions.get(uid)
    if not session:
        return
    data = storage.load_data()
    if not _is_admin_id(uid, data):
        return

    try:
        name_hint = None
        if msg.photo:
            file_id = msg.photo[-1].file_id
        elif msg.document:
            name_hint = msg.document.file_name
            tg_file = await context.bot.get_file(msg.document.file_id)
            raw = await tg_file.download_as_bytearray()
            sent = await context.bot.send_photo(
                chat_id=msg.chat_id, photo=bytes(raw), caption="⬆️ " + (name_hint or "картинка"), disable_notification=True
            )
            file_id = sent.photo[-1].file_id
        else:
            return

        if session["mode"] == "set":
            key = session["target"]
            how = "заменена"
        else:
            key = parse_card(msg.caption) or parse_card(name_hint)
            how = None
            if key is None:
                key = _next_missing(data)
                if key is None:
                    await msg.reply_text("✅ Все 52 карты уже есть. Заменить одну: /poker_set 10h")
                    raise ApplicationHandlerStop

        cards = data.setdefault(POKER_CARDS_KEY, {})
        replaced = bool(cards.get(key))
        cards[key] = file_id
        storage.save_data(data)
        total = len([k for k in DECK if cards.get(k)])

        if session["mode"] == "set":
            _sessions.pop(uid, None)
            await msg.reply_text(f"✅ Карта <b>{label(key)}</b> {how}. Загружено {total}/52.", parse_mode="HTML")
        elif total == 52:
            _sessions.pop(uid, None)
            await msg.reply_text("🎉 Все 52 карты загружены! Проверьте глазами: /poker_preview")
        elif replaced:
            await msg.reply_text(f"♻️ Карта <b>{label(key)}</b> заменена ({total}/52).", parse_mode="HTML")
        elif total % 13 == 0:
            nxt = _next_missing(data)
            await msg.reply_text(
                f"✅ Принято {total}/52. Дальше жду: <b>{label(nxt)}</b>", parse_mode="HTML"
            )
    except ApplicationHandlerStop:
        raise
    except Exception as e:  # noqa: BLE001
        logger.error("Покер: ошибка загрузки картинки: %s", e, exc_info=True)
        await msg.reply_text(f"❌ Не удалось принять картинку: {html.escape(str(e))}")
    raise ApplicationHandlerStop


# ======================================================================
# Подключение к боту
# ======================================================================
def register(application) -> None:
    """Вызывается из main(): poker_game.register(application)."""
    application.add_handler(CommandHandler("poker", poker_command))
    application.add_handler(CommandHandler("poker_test", poker_test_command))
    application.add_handler(CommandHandler("poker_upload", poker_upload_command))
    application.add_handler(CommandHandler("poker_stop", poker_stop_command))
    application.add_handler(CommandHandler("poker_set", poker_set_command))
    application.add_handler(CommandHandler("poker_status", poker_status_command))
    application.add_handler(CommandHandler("poker_preview", poker_preview_command))
    application.add_handler(CallbackQueryHandler(poker_callback, pattern=r"^poker_"))
    # группа -1: обработчик загрузки картинок срабатывает раньше основного handle_message
    application.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, poker_upload_message), group=-1)
