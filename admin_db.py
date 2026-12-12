"""
admin_db.py — админ-команды для работы с базой данных.

/export_data — присылает вам в чат актуальный bot_data.json (ручной бэкап).
/reload_db   — перечитывает данные из PostgreSQL (нужно после ручных правок
               в pgAdmin / DBeaver, иначе бот про них не узнает).
"""
import io
import json
import logging
import time

from telegram import Update
from telegram.ext import ContextTypes

import storage

logger = logging.getLogger(__name__)


def _is_admin(update: Update) -> bool:
    data = storage.load_data()
    return str(update.effective_user.id) in data.get("admins", [])


async def export_data_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отправляет текущее состояние базы файлом bot_data_<дата>.json."""
    try:
        if not _is_admin(update):
            await update.message.reply_text("🚫 Только для администратора!")
            return
        data = storage.load_data()
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        buffer = io.BytesIO(payload)
        filename = time.strftime("bot_data_%Y-%m-%d_%H-%M.json")
        stats = storage.get_stats()
        await update.message.reply_document(
            document=buffer,
            filename=filename,
            caption=(
                f"📦 Резервная копия\n"
                f"👥 Игроков: {stats['users']} | 🃏 Карт: {stats['cards']} | 🏰 Кланов: {stats['clans']}\n"
                f"💾 Размер: {len(payload) / 1024 / 1024:.2f} МБ"
            ),
        )
    except Exception as e:
        logger.error(f"Ошибка export_data_command: {e}", exc_info=True)
        await update.message.reply_text("❌ Не удалось сделать выгрузку")


async def reload_db_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Перечитывает все данные из PostgreSQL (несохранённые изменения в памяти теряются)."""
    try:
        if not _is_admin(update):
            await update.message.reply_text("🚫 Только для администратора!")
            return
        stats = storage.reload_from_db()
        await update.message.reply_text(
            f"🔄 Данные перечитаны из БД\n"
            f"👥 Игроков: {stats['users']} | 🃏 Карт: {stats['cards']} | 🏰 Кланов: {stats['clans']}"
        )
    except Exception as e:
        logger.error(f"Ошибка reload_db_command: {e}", exc_info=True)
        await update.message.reply_text("❌ Не удалось перечитать данные из БД")
