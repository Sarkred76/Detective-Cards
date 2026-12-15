"""
media_tools.py — надёжная отправка карт и перенос картинок на Telegram file_id.

Что делает
----------
1. send_card(...) — замена старой функции из main.py. Порядок попыток:
     file_id  ->  (если не вышло) картинка по ссылке  ->  текстовая карточка.
   Ссылки вида https://ibb.co/XXXX — это HTML-СТРАНИЦЫ, а не картинки. Бот сам
   скачивает такую страницу, находит на ней настоящую картинку (og:image) и
   загружает её в Telegram файлом.
   Любая успешная отправка по ссылке «запоминает» file_id карты в БД
   (самолечение): со второго раза карта идёт быстро и без внешних сайтов.
   Если ничего не получилось, игрок всё равно видит текст карточки с бонусами,
   а админ получает уведомление с точной причиной.
2. /check_media [all|url|file_id] — проверяет, какие карты реально отправляются.
3. /migrate_media — один раз переносит ВСЕ карты со ссылок на file_id.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from telegram import InputFile, Update
from telegram.error import BadRequest, NetworkError, TelegramError, TimedOut
from telegram.ext import ContextTypes

import storage

logger = logging.getLogger(__name__)

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/*,video/*,text/html;q=0.8,*/*;q=0.5",
}
_DIRECT_RE = re.compile(r"\.(jpe?g|png|webp|gif|mp4|webm|mov)$", re.I)
_MAX_BYTES = 50 * 1024 * 1024  # лимит загрузки файла ботом в Telegram
_ALERT_EVERY = 6 * 3600        # не чаще раза в 6 часов на одну карту
_alert_ts: Dict[int, float] = {}
_job_running = False


# ======================================================================
# Вспомогательное
# ======================================================================
def _kind(card: Dict[str, Any]) -> str:
    """'video' — для анимаций/видео (отправляются через send_video), иначе 'photo'."""
    url = (card.get("image_url") or "").lower()
    if card.get("media_type") == "animation" or url.endswith((".mp4", ".webm", ".mov")):
        return "video"
    return "photo"


def _looks_direct(url: str) -> bool:
    """Похоже ли, что ссылка ведёт прямо на файл (а не на HTML-страницу)."""
    host = urlparse(url).netloc.lower()
    return bool(_DIRECT_RE.search(urlparse(url).path)) or host.startswith("i.ibb.co")


def _ext(content_type: str, kind: str) -> str:
    table = {
        "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
        "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov",
    }
    return table.get(content_type, "mp4" if kind == "video" else "jpg")


def _plain(text: Optional[str]) -> str:
    """HTML-подпись -> обычный текст (запасной вариант)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text or ""))


def _is_retryable(e: Exception) -> bool:
    """Временная сетевая ошибка (а не «плохой файл»)."""
    return isinstance(e, TimedOut) or (isinstance(e, NetworkError) and not isinstance(e, BadRequest))


def extract_og_media(html_text: str, base_url: str, kind: str = "photo") -> Optional[str]:
    """Достаёт адрес настоящей картинки/видео из HTML-страницы (og:image и т.п.)."""
    meta: Dict[str, str] = {}
    for tag in re.findall(r"<meta\b[^>]*>", html_text, flags=re.I):
        key = re.search(r'(?:property|name)\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        val = re.search(r'content\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        if key and val:
            meta.setdefault(key.group(1).lower(), val.group(1))
    order = ["og:image", "og:image:secure_url", "twitter:image"]
    if kind == "video":
        order = ["og:video", "og:video:url", "og:video:secure_url"] + order
    for name in order:
        if name in meta:
            return urljoin(base_url, html.unescape(meta[name]))
    return None


async def fetch_media_bytes(url: str, client: Any, kind: str = "photo", attempts: int = 3) -> Tuple[bytes, str]:
    """Скачивает файл. Если по ссылке HTML-страница — находит на ней картинку и скачивает её."""
    target = url
    for _hop in range(3):
        resp = None
        last_error: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                resp = await client.get(target, headers=_HTTP_HEADERS)
                if resp.status_code >= 500:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                break
            except Exception as e:  # noqa: BLE001
                last_error, resp = e, None
                await asyncio.sleep(1.5 * attempt)
        if resp is None:
            raise RuntimeError(f"не удалось скачать {target}: {last_error}")
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code} для {target}")

        content = resp.content
        if len(content) > _MAX_BYTES:
            raise RuntimeError(f"файл слишком большой ({len(content) / 1024 / 1024:.0f} МБ)")
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()

        if ctype.startswith(("image/", "video/")) or (
            ctype == "application/octet-stream" and _looks_direct(target)
        ):
            return content, ctype
        if ctype.startswith("text/html"):
            nxt = extract_og_media(resp.text, target, kind)
            if not nxt or nxt == target:
                raise RuntimeError(f"на странице {target} не нашлась картинка (og:image)")
            target = nxt
            continue
        raise RuntimeError(f"неожиданный тип содержимого «{ctype}» по ссылке {target}")
    raise RuntimeError("слишком много переадресаций")


def _make_client():
    import httpx  # httpx ставится вместе с python-telegram-bot

    return httpx.AsyncClient(timeout=httpx.Timeout(30.0), follow_redirects=True)


def _harvest(msg: Any) -> Optional[Tuple[str, str]]:
    """(file_id, тип) из отправленного сообщения."""
    if msg is None:
        return None
    if getattr(msg, "photo", None):
        return msg.photo[-1].file_id, "photo"
    if getattr(msg, "video", None):
        return msg.video.file_id, "video"
    if getattr(msg, "animation", None):
        return msg.animation.file_id, "animation"
    return None


def _remember_file_id(card: Dict[str, Any], msg: Any) -> bool:
    """Сохраняет file_id карты в БД (карта переключается на отправку по file_id)."""
    got = _harvest(msg)
    if not got:
        return False
    file_id = got[0]
    try:
        data = storage.load_data()
        for c in data["cards"]:
            if c.get("id") == card.get("id"):
                c["file_id"] = file_id
                c["media_source"] = "file_id"
                card["file_id"] = file_id
                card["media_source"] = "file_id"
                storage.save_data(data)
                logger.info("Карта #%s: сохранён file_id", card.get("id"))
                return True
    except Exception as e:  # noqa: BLE001
        logger.error("Не удалось сохранить file_id карты #%s: %s", card.get("id"), e)
    return False


# ======================================================================
# Низкоуровневая отправка
# ======================================================================
async def _send_media(bot, chat_id, kind, media, caption, reply_markup, upload=False, parse_mode="HTML"):
    kwargs: Dict[str, Any] = dict(chat_id=chat_id, caption=caption, parse_mode=parse_mode, reply_markup=reply_markup)
    if upload:
        kwargs.update(write_timeout=90, read_timeout=90)
    if kind == "photo":
        return await bot.send_photo(photo=media, **kwargs)
    return await bot.send_video(video=media, supports_streaming=True, **kwargs)


async def _send_with_caption_fallback(bot, chat_id, kind, media, caption, reply_markup, upload=False):
    """Если Telegram не смог разобрать HTML в подписи — повторяем простым текстом."""
    try:
        return await _send_media(bot, chat_id, kind, media, caption, reply_markup, upload)
    except BadRequest as e:
        if "parse entities" in str(e).lower() or "can't parse" in str(e).lower():
            logger.warning("Подпись с битым HTML, отправляю без разметки: %s", e)
            return await _send_media(bot, chat_id, kind, media, _plain(caption), reply_markup, upload, parse_mode=None)
        raise


async def _send_by_file_id(bot, chat_id, card, caption, reply_markup):
    kind = _kind(card)
    file_id = card["file_id"]
    attempts = 2
    for attempt in range(1, attempts + 1):
        try:
            try:
                return await _send_with_caption_fallback(bot, chat_id, kind, file_id, caption, reply_markup)
            except BadRequest:
                if kind != "video":
                    raise
                # file_id от GIF-анимации нельзя отправить как видео — пробуем как анимацию
                return await bot.send_animation(
                    chat_id=chat_id, animation=file_id, caption=caption,
                    parse_mode="HTML", reply_markup=reply_markup,
                )
        except Exception as e:  # noqa: BLE001
            if attempt < attempts and _is_retryable(e):
                await asyncio.sleep(1.0)
                continue
            raise


async def _send_by_url(bot, chat_id, card, caption, reply_markup):
    """Telegram сам скачивает файл по прямой ссылке."""
    return await _send_with_caption_fallback(bot, chat_id, _kind(card), card["image_url"], caption, reply_markup)


async def _send_by_download(bot, chat_id, card, caption, reply_markup):
    """Бот сам скачивает файл (в т.ч. со страницы ibb.co) и загружает его в Telegram."""
    kind = _kind(card)
    async with _make_client() as client:
        data, ctype = await fetch_media_bytes(card["image_url"], client, kind)
    upload = InputFile(data, filename=f"card_{card.get('id')}.{_ext(ctype, kind)}")
    return await _send_with_caption_fallback(bot, chat_id, kind, upload, caption, reply_markup, upload=True)


async def _alert_admin(bot, card, errors: List[str]) -> None:
    card_id = card.get("id", 0)
    now = time.time()
    if now - _alert_ts.get(card_id, 0) < _ALERT_EVERY:
        return
    _alert_ts[card_id] = now
    try:
        admins = storage.load_data().get("admins", [])
        if not admins:
            return
        text = (
            f"⚠️ Карта #{card_id} «{card.get('title')}» не отправилась игроку.\n"
            f"Источник: {card.get('media_source', 'url')}\n"
            f"Ошибки: {' | '.join(errors)[:600]}\n\n"
            f"Для переноса всех картинок на file_id: /migrate_media"
        )
        await bot.send_message(chat_id=int(admins[0]), text=text)
    except Exception as e:  # noqa: BLE001
        logger.warning("Не удалось уведомить админа о карте #%s: %s", card_id, e)


# ======================================================================
# Публичная замена send_card
# ======================================================================
async def send_card(
    update_or_chat_id,
    card: Dict,
    context,
    caption: Optional[str] = None,
    reply_markup=None,
    chat_id: Optional[int] = None,
):
    """Отправляет карту. Не падает: в худшем случае пришлёт текстовую карточку."""
    if isinstance(update_or_chat_id, Update):
        chat_id = update_or_chat_id.effective_chat.id
    if chat_id is None:
        logger.error("send_card: не указан chat_id (карта #%s)", card.get("id"))
        return None
    bot = getattr(context, "bot", context)  # поддержка вызова и с context, и с bot

    errors: List[str] = []

    # 1) file_id
    if card.get("media_source") == "file_id" and card.get("file_id"):
        try:
            return await _send_by_file_id(bot, chat_id, card, caption, reply_markup)
        except Exception as e:  # noqa: BLE001
            errors.append(f"file_id: {e}")
            logger.error("Карта #%s: отправка по file_id не удалась: %s", card.get("id"), e)

    # 2) ссылка (только если она есть)
    url = (card.get("image_url") or "").strip()
    if url:
        strategies = (
            [("url", _send_by_url), ("download", _send_by_download)]
            if _looks_direct(url)
            else [("download", _send_by_download), ("url", _send_by_url)]
        )
        for name, func in strategies:
            try:
                msg = await func(bot, chat_id, card, caption, reply_markup)
                _remember_file_id(card, msg)  # самолечение: запоминаем file_id
                return msg
            except Exception as e:  # noqa: BLE001
                errors.append(f"{name}: {e}")
                logger.error("Карта #%s: способ «%s» не удался: %s (url=%s)", card.get("id"), name, e, url)

    # 3) крайний случай — текстовая карточка, чтобы игрок не остался ни с чем
    logger.error("Карта #%s: не отправилась ни одним способом: %s", card.get("id"), errors)
    text = f"{caption or ''}\n\n🖼 <i>Изображение временно недоступно</i>"
    try:
        await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=reply_markup)
    except Exception:  # noqa: BLE001
        try:
            await bot.send_message(chat_id=chat_id, text=_plain(text), reply_markup=reply_markup)
        except Exception as e2:  # noqa: BLE001
            logger.error("Карта #%s: не удалось даже отправить текст: %s", card.get("id"), e2)
    await _alert_admin(bot, card, errors or ["нет ни file_id, ни ссылки"])
    return None


# ======================================================================
# Админ-команды
# ======================================================================
def _is_admin(update: Update) -> bool:
    return str(update.effective_user.id) in storage.load_data().get("admins", [])


async def _reply_long(bot, chat_id, text: str) -> None:
    for i in range(0, len(text), 3800):
        await bot.send_message(chat_id=chat_id, text=text[i:i + 3800])


async def _check_media_job(bot, chat_id: int, cards: List[Dict], mode: str) -> None:
    global _job_running
    broken_fid: List[str] = []
    broken_url: List[str] = []
    ok = 0
    try:
        for n, card in enumerate(cards, 1):
            await asyncio.sleep(1.2)
            is_fid = card.get("media_source") == "file_id"
            cap = f"#{card.get('id')} {card.get('title', '')}"
            try:
                if is_fid:
                    msg = await _send_by_file_id(bot, chat_id, card, cap, None)
                else:
                    msg = await _send_by_url(bot, chat_id, card, cap, None)
                ok += 1
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=msg.message_id)
                except Exception:  # noqa: BLE001
                    pass
            except Exception as e:  # noqa: BLE001
                line = f"#{card.get('id')}: {str(e)[:120]}"
                (broken_fid if is_fid else broken_url).append(line)
            if n % 60 == 0:
                await bot.send_message(chat_id=chat_id, text=f"🔎 Проверено {n}/{len(cards)}…")
        report = [f"✅ Проверка завершена. Отправляются без проблем: {ok} из {len(cards)}."]
        if broken_fid:
            report.append(f"\n❌ Сломанные file_id ({len(broken_fid)}):\n" + "\n".join(broken_fid))
        if broken_url:
            report.append(
                f"\n⚠️ Ссылки, которые Telegram не может скачать сам ({len(broken_url)}). "
                f"Бот всё равно покажет их через скачивание, но надёжнее перенести: /migrate_media\n"
                + "\n".join(broken_url[:40])
                + ("\n…" if len(broken_url) > 40 else "")
            )
        await _reply_long(bot, chat_id, "\n".join(report))
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка _check_media_job: %s", e, exc_info=True)
        await bot.send_message(chat_id=chat_id, text=f"❌ Проверка прервалась: {e}")
    finally:
        _job_running = False


async def _migrate_media_job(bot, chat_id: int, cards: List[Dict]) -> None:
    global _job_running
    done: List[int] = []
    failed: List[str] = []
    try:
        async with _make_client() as client:
            for n, card in enumerate(cards, 1):
                kind = _kind(card)
                cap = f"#{card.get('id')} {card.get('title', '')} ({card.get('rarity', '')})"
                try:
                    data, ctype = await fetch_media_bytes(card["image_url"], client, kind)
                    upload = InputFile(data, filename=f"card_{card.get('id')}.{_ext(ctype, kind)}")
                    # Сообщение НЕ удаляем: пусть остаётся в чате как резервная копия картинки.
                    msg = await _send_media(
                        bot, chat_id, kind, upload, cap, None, upload=True, parse_mode=None
                    )
                    if _remember_file_id(card, msg):
                        done.append(card["id"])
                    else:
                        failed.append(f"#{card.get('id')}: Telegram не вернул file_id")
                except Exception as e:  # noqa: BLE001
                    failed.append(f"#{card.get('id')}: {str(e)[:150]}")
                    logger.error("migrate_media: карта #%s: %s", card.get("id"), e)
                await asyncio.sleep(1.5)
                if n % 25 == 0:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=f"📦 Обработано {n}/{len(cards)} (успешно {len(done)}, ошибок {len(failed)})…",
                    )
        report = [f"✅ Перенос завершён. Успешно: {len(done)} из {len(cards)}."]
        if failed:
            report.append(
                f"\n❌ Не удалось ({len(failed)}) — они продолжат работать через запасные способы:\n"
                + "\n".join(failed)
            )
        else:
            report.append("\nВсе карточки теперь отправляются по file_id.")
        await _reply_long(bot, chat_id, "\n".join(report))
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка _migrate_media_job: %s", e, exc_info=True)
        await bot.send_message(chat_id=chat_id, text=f"❌ Перенос прервался: {e}")
    finally:
        _job_running = False


async def check_media_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/check_media [all|url|file_id] — какие карты реально отправляются."""
    global _job_running
    if not _is_admin(update):
        await update.message.reply_text("🚫 Только для администратора!")
        return
    if _job_running:
        await update.message.reply_text("⏳ Уже выполняется другая проверка/перенос. Дождитесь завершения.")
        return
    mode = (context.args[0].lower() if context.args else "all")
    cards = list(storage.load_data()["cards"])
    if mode == "url":
        cards = [c for c in cards if c.get("media_source") != "file_id"]
    elif mode == "file_id":
        cards = [c for c in cards if c.get("media_source") == "file_id"]
    if not cards:
        await update.message.reply_text("Нет карт для проверки.")
        return
    _job_running = True
    minutes = max(1, int(len(cards) * 1.5 / 60))
    await update.message.reply_text(
        f"🔎 Проверяю {len(cards)} карт (примерно {minutes} мин). Тестовые сообщения в этом чате "
        f"будут удаляться. Бот продолжает работать как обычно, итог пришлю сюда."
    )
    context.application.create_task(_check_media_job(context.bot, update.effective_chat.id, cards, mode))


async def migrate_media_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/migrate_media — перенос всех карт со ссылок на file_id."""
    global _job_running
    if not _is_admin(update):
        await update.message.reply_text("🚫 Только для администратора!")
        return
    if _job_running:
        await update.message.reply_text("⏳ Уже выполняется другая проверка/перенос. Дождитесь завершения.")
        return
    cards = [
        c for c in storage.load_data()["cards"]
        if c.get("media_source") != "file_id" and (c.get("image_url") or "").strip()
    ]
    if not cards:
        await update.message.reply_text("✅ Все карточки уже используют file_id.")
        return
    _job_running = True
    minutes = max(1, int(len(cards) * 3 / 60))
    await update.message.reply_text(
        f"📦 Переношу {len(cards)} карт на file_id (примерно {minutes} мин).\n"
        f"Картинки будут приходить в этот чат: НЕ удаляйте их, это заодно резервная копия. "
        f"Можно запускать повторно — уже перенесённые пропускаются."
    )
    context.application.create_task(_migrate_media_job(context.bot, update.effective_chat.id, cards))
