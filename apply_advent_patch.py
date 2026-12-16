"""
apply_advent_patch.py — автоматически вносит в main.py правки для адвент-календаря.

Запуск (в папке, где лежит main.py):
    python apply_advent_patch.py            # или: python apply_advent_patch.py путь/к/main.py

Что делает: делает копию main.py.bak_advent, затем вносит 20 небольших правок
(кнопки меню, награды квестов, регистрация команд). Если хоть один из «якорей»
не найден — НИЧЕГО не меняет и пишет, какой именно.
"""
import shutil
import sys

EDITS = [
    ('import advent_event',
     'from storage import load_data, save_data, init_storage\n',
     'from storage import load_data, save_data, init_storage\nimport advent_event\n'),
    ('клавиатура в /start',
     '        # Показываем главное меню\n        keyboard = [\n            [KeyboardButton("🔍 Получить досье")],\n            [KeyboardButton("📁 Мой архив")],\n            [KeyboardButton("📋 Меню")],\n        ]\n',
     '        # Показываем главное меню\n        keyboard = advent_event.main_keyboard_rows(user_id)\n'),
    ('клавиатура: отмена расследования',
     '\n            main_keyboard = [\n                [KeyboardButton("🔍 Получить досье")],\n                [KeyboardButton("📁 Мой архив")],\n                [KeyboardButton("📋 Меню")],\n            ]\n',
     '\n            main_keyboard = advent_event.main_keyboard_rows(user_id)\n'),
    ('клавиатура: после чужого профиля',
     '\n        main_keyboard = [\n            [KeyboardButton("🔍 Получить досье")],\n            [KeyboardButton("📁 Мой архив")],\n            [KeyboardButton("📋 Меню")],\n        ]\n',
     '\n        main_keyboard = advent_event.main_keyboard_rows(str(update.effective_user.id))\n'),
    ('клавиатура: Назад в главное меню',
     '\n            keyboard = [\n                [KeyboardButton("🔍 Получить досье")],\n                [KeyboardButton("📁 Мой архив")],\n                [KeyboardButton("📋 Меню")],\n            ]\n            reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)\n            await update.message.reply_text(\n                "🏠 Главное меню',
     '\n            keyboard = advent_event.main_keyboard_rows(user_id)\n            reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)\n            await update.message.reply_text(\n                "🏠 Главное меню'),
    ('кнопки ивента в handle_message',
     '        # ⭐ КНОПКА "🏰 Кланы" в главном меню ⭐\n',
     '        # ⭐ ИВЕНТ: Адвент-календарь / Ивентовый магазин ⭐\n        if text == advent_event.CALENDAR_BUTTON:\n            await advent_event.advent_menu(update, context)\n            return\n        if text == advent_event.SHOP_BUTTON:\n            await advent_event.event_shop_open(update, context)\n            return\n\n        # ⭐ КНОПКА "🏰 Кланы" в главном меню ⭐\n'),
    ('daily: уведомление',
     '    # ⭐ НОВОЕ: Супер-коины ⭐\n    elif quest["reward_type"] == "super_coins":\n        amount = quest["reward_amount"]\n        # Склонение',
     '    elif quest["reward_type"] == "snowflakes":\n        reward_text = advent_event.snowflakes_text(quest["reward_amount"])\n    # ⭐ НОВОЕ: Супер-коины ⭐\n    elif quest["reward_type"] == "super_coins":\n        amount = quest["reward_amount"]\n        # Склонение'),
    ('daily: синхронизация наград (прогресс)',
     '    quests = user_data.get("daily_quests", [])\n    changed = False\n',
     '    advent_event.sync_daily_rewards(user_data, user_id, DAILY_QUESTS_POOL)\n    quests = user_data.get("daily_quests", [])\n    changed = False\n'),
    ('daily: выдача снежинок',
     '                elif quest["reward_type"] == "free_rolls":\n                    user_data["free_rolls"] = user_data.get("free_rolls", 0) + quest["reward_amount"]\n                # ⭐ НОВОЕ: Начисление супер-коинов в бюджет клана ⭐\n',
     '                elif quest["reward_type"] == "free_rolls":\n                    user_data["free_rolls"] = user_data.get("free_rolls", 0) + quest["reward_amount"]\n                elif quest["reward_type"] == "snowflakes":\n                    user_data["snowflakes"] = user_data.get("snowflakes", 0) + quest["reward_amount"]\n                # ⭐ НОВОЕ: Начисление супер-коинов в бюджет клана ⭐\n'),
    ('daily: синхронизация в просмотре',
     '    check_daily_quests_reset(user_data)\n    save_data(data)\n',
     '    check_daily_quests_reset(user_data)\n    advent_event.sync_daily_rewards(user_data, user_id, DAILY_QUESTS_POOL)\n    save_data(data)\n'),
    ('daily: текст награды в просмотре',
     '            reward_text = f"{quest[\'reward_amount\']} 🔍"\n        elif quest["reward_type"] == "super_coins":\n            reward_text = f"{quest[\'reward_amount\']} 🪙"',
     '            reward_text = f"{quest[\'reward_amount\']} 🔍"\n        elif quest["reward_type"] == "snowflakes":\n            reward_text = f"{quest[\'reward_amount\']} ❄️"\n        elif quest["reward_type"] == "super_coins":\n            reward_text = f"{quest[\'reward_amount\']} 🪙"'),
    ('weekly: синхронизация (прогресс)',
     '    quests = user_data.get("weekly_quests", [])\n    changed = False\n',
     '    advent_event.sync_weekly_rewards(user_data, user_id, WEEKLY_QUESTS_POOL)\n    quests = user_data.get("weekly_quests", [])\n    changed = False\n'),
    ('weekly: выдача снежинок',
     '                    user_data["total_points"] = user_data.get("total_points", 0) + quest["reward_amount"]\n                elif quest["reward_type"] == "super_coins":\n                    clan_id = get_user_clan(user_id, data)\n',
     '                    user_data["total_points"] = user_data.get("total_points", 0) + quest["reward_amount"]\n                elif quest["reward_type"] == "snowflakes":\n                    user_data["snowflakes"] = user_data.get("snowflakes", 0) + quest["reward_amount"]\n                elif quest["reward_type"] == "super_coins":\n                    clan_id = get_user_clan(user_id, data)\n'),
    ('weekly: текст уведомления',
     '                    reward_text = f"{quest[\'reward_amount\']} очков репутации 💥"\n                elif quest["reward_type"] == "super_coins":\n                    amount = quest["reward_amount"]\n',
     '                    reward_text = f"{quest[\'reward_amount\']} очков репутации 💥"\n                elif quest["reward_type"] == "snowflakes":\n                    reward_text = advent_event.snowflakes_text(quest["reward_amount"])\n                elif quest["reward_type"] == "super_coins":\n                    amount = quest["reward_amount"]\n'),
    ('weekly: синхронизация в просмотре',
     '    check_weekly_quests_reset(user_data)\n    save_data(data)\n',
     '    check_weekly_quests_reset(user_data)\n    advent_event.sync_weekly_rewards(user_data, user_id, WEEKLY_QUESTS_POOL)\n    save_data(data)\n'),
    ('weekly: текст награды в просмотре',
     '            reward_text = f"{quest[\'reward_amount\']} 💥"\n        elif quest["reward_type"] == "super_coins":\n            reward_text = f"{quest[\'reward_amount\']} 🪙"',
     '            reward_text = f"{quest[\'reward_amount\']} 💥"\n        elif quest["reward_type"] == "snowflakes":\n            reward_text = f"{quest[\'reward_amount\']} ❄️"\n        elif quest["reward_type"] == "super_coins":\n            reward_text = f"{quest[\'reward_amount\']} 🪙"'),
    ('профиль: снежинки',
     '            f"🔍 Бесплатные попытки: {user_data.get(\'free_rolls\', 0)}\\n"\n        )',
     '            f"🔍 Бесплатные попытки: {user_data.get(\'free_rolls\', 0)}\\n"\n            f"{advent_event.profile_line(user_data)}"\n        )'),
    ('команды ивента',
     '            CommandHandler("export_data", admin_db.export_data_command),\n',
     '            CommandHandler("export_data", admin_db.export_data_command),\n            CommandHandler("add_snowflakes", advent_event.add_snowflakes_command),\n            CommandHandler("event_date", advent_event.event_date_command),\n            CommandHandler("advent_reset", advent_event.advent_reset_command),\n            CommandHandler("advent_announce", advent_event.advent_announce_command),\n'),
    ('кнопки ивента (callback)',
     '            CallbackQueryHandler(open_collab_pack, pattern=r"^open_collab_single$"),\n        ]',
     '            CallbackQueryHandler(open_collab_pack, pattern=r"^open_collab_single$"),\n            CallbackQueryHandler(advent_event.advent_callback, pattern=r"^advent_"),\n            CallbackQueryHandler(advent_event.event_shop_callback, pattern=r"^evs_"),\n        ]'),
    ('справка /help',
     '            response += "/clans_list - список всех кланов и их участников с @никнеймами\\n"\n',
     '            response += "/clans_list - список всех кланов и их участников с @никнеймами\\n"\n            response += "/add_snowflakes [@никнейм] [кол-во] - выдать/списать снежинки\\n"\n            response += "/event_date [ГГГГ-ММ-ДД|off] - тестовая дата ивента (только для админов)\\n"\n            response += "/advent_reset [@никнейм] - сбросить отметки адвент-календаря\\n"\n            response += "/advent_announce - объявление ивента + обновление кнопки у всех\\n"\n'),
]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "main.py"
    with open(path, "rb") as f:
        raw = f.read().decode("utf-8")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")

    if "advent_event" in text:
        print("Похоже, main.py уже пропатчен (найдено advent_event). Ничего не делаю.")
        return

    for name, old, new in EDITS:
        count = text.count(old)
        if count != 1:
            print(f"❌ Правка «{name}»: нужное место найдено {count} раз (ожидалось 1). "
                  f"Файл НЕ изменён. Пришлите мне свой main.py, я подгоню правку.")
            sys.exit(1)
        text = text.replace(old, new)

    compile(text, path, "exec")  # проверка синтаксиса
    shutil.copyfile(path, path + ".bak_advent")
    with open(path, "wb") as f:
        f.write((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    print(f"✅ Готово: внесено правок — {len(EDITS)}. Резервная копия: {path}.bak_advent")


if __name__ == "__main__":
    main()
