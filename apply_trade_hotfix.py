"""
apply_trade_hotfix.py — исправляет трейд в trade_functions.py.

Что чинит:
  * имена игроков и названия карт с символами _ * [ ` < > & ломали сообщения трейда
    (из-за этого «Трейд не найден или истёк» и «кнопка не нажимается»);
  * предложение больше не удаляется при нажатии «Принять» — после перезапуска бота
    сессию можно восстановить;
  * кнопка «Отклонить» на карте предложения теперь работает;
  * вместо «мёртвых» кнопок игрок видит понятное сообщение.

Запуск (в папке с trade_functions.py):
    python apply_trade_hotfix.py            # или: python apply_trade_hotfix.py путь/к/trade_functions.py
Делает копию trade_functions.py.bak_hotfix. Если нужное место не найдено — ничего не меняет.
"""
import shutil
import sys

OPS = [
    ('replace', 'экранирование имени отправителя', '                        f"👤 От: {sender_name}\\n"\n', '                        f"👤 От: {_esc(sender_name)}\\n"\n'),
    ('replace', 'экранирование названий карт в предложении', '\n                        cards_info.append(f"• {card[\'title\']} ({card[\'rarity\']})")', '\n                        cards_info.append(f"• {_esc(card[\'title\'])} ({_esc(card[\'rarity\'])})")'),
    ('replace', 'срок действия предложения', '        cards_offered = trade_info["cards_offered"]\n', '        cards_offered = trade_info["cards_offered"]\n\n        if time.time() - trade_info.get("timestamp", 0) > TRADE_OFFER_TTL:\n            data["active_trades"].pop(user_id, None)\n            save_data(data)\n            await _edit_text(query, "❌ Трейд истёк (прошло больше 24 часов). Попросите игрока отправить предложение заново.")\n            return\n'),
    ('between', 'принятие: не удалять предложение, HTML вместо Markdown', '            # Удаляем трейд из активных (чтобы не принять дважды)\n', '                parse_mode="Markdown"\n            )\n', '            # Предложение остаётся в БД, пока получатель не ответит или не откажется:\n            # так сессию можно восстановить после перезапуска бота.\n            await _edit_text(\n                query,\n                f"✅ Запрос принят от {_esc(sender_name)}\\n\\n"\n                f"🐦\u200d🔥 Карт в обмене: {len(cards_offered)}\\n\\n"\n                f"📋 Просмотрите карты ниже:\\n"\n                f"Используйте кнопки &lt; и &gt; для навигации",\n                parse_mode="HTML"\n            )\n', True),
    ('replace', 'отклонение предложения кнопкой', '            del data["active_trades"][user_id]\n            await query.edit_message_text("❌ Трейд отклонён")\n', '            data["active_trades"].pop(user_id, None)\n            save_data(data)\n            context.user_data.pop(user_id, None)\n            await _edit_text(query, "❌ Трейд отклонён")\n'),
    ('between', 'просмотр предложения: восстановление сессии', '        # Читаем из context.user_data (туда сохранили после принятия)\n', '        if trade_info.get("step") != "view_offered_cards":\n            return\n', '        # Читаем из context.user_data (туда сохранили после принятия)\n        trade_info = context.user_data.get(user_id)\n        if trade_info is None:\n            # бот мог перезапуститься — восстанавливаем сессию из предложения в БД\n            trade_info = _restore_offer_session(context, data, user_id)\n            if trade_info is None:\n                await _edit_text(query, "❌ Сессия трейда истекла! Попросите игрока отправить предложение заново.")\n                return\n        if trade_info.get("step") != "view_offered_cards":\n            return\n', True),
    ('between', 'просмотр предложения: рабочая кнопка «Отклонить»', '        # Отклонение обмена\n        elif query.data == "trade_offer_decline":\n', '    except Exception as e:\n        logger.error(f"Ошибка trade_offer_callback: {e}")', '        # Отклонение обмена\n        elif query.data == "trade_offer_decline":\n            offer = data.get("active_trades", {}).pop(user_id, None)\n            from_user = (offer or {}).get("from_user") or trade_info.get("trade_partner")\n            context.user_data.pop(user_id, None)\n            save_data(data)\n            await _edit_text(query, "❌ Трейд отклонён")\n            if from_user:\n                try:\n                    await context.bot.send_message(chat_id=from_user, text="❌ Игрок отклонил ваш запрос на обмен.")\n                except Exception:\n                    pass\n\n', False),
    ('between', 'выбор карт: восстановление сессии', '        user_id = str(query.from_user.id)  # Это ПОЛУЧАТЕЛЬ (Игрок Б)\n', '\n        display_card_ids = trade_info.get("display_card_ids", [])\n', '        user_id = str(query.from_user.id)  # Это ПОЛУЧАТЕЛЬ (Игрок Б)\n        data = load_data()\n        trade_info = context.user_data.get(user_id)\n\n        # Игрок нажал «Поиск», но не ввёл запрос, а потом нажал кнопку — возвращаемся к выбору карт\n        if (trade_info and trade_info.get("step") == "search_mode"\n                and trade_info.get("previous_step_before_search") == "select_return_cards"):\n            trade_info["step"] = "select_return_cards"\n            trade_info.pop("previous_step_before_search", None)\n\n        if not trade_info or trade_info.get("step") != "select_return_cards":\n            # Сессия потеряна (перезапуск бота или другое действие игрока) — восстанавливаем из БД\n            restored = _restore_return_session(context, data, user_id)\n            if restored is None:\n                await _edit_text(query, "❌ Сессия трейда истекла. Попросите игрока отправить предложение заново.")\n                return\n            await _show_trade_card(query, context, restored, restored["display_card_ids"], 0)\n            await query.message.reply_text("♻️ Сессия восстановлена. Выберите карты заново и нажмите «Далее».")\n            return\n', False),
    ('between', '«Далее»: надёжная отправка ответа', '            # ⭐ СОХРАНЯЕМ В ФАЙЛ ⭐\n            data = load_data()\n            data["active_trades"][partner_id] = {\n                "from_user": partner_id,\n', '    except Exception as e:\n        logger.error(f"Ошибка trade_return_callback: {e}")', '            # ⭐ СОХРАНЯЕМ В ФАЙЛ ⭐\n            data = load_data()\n            trades = data.setdefault("active_trades", {})\n            previous_entry = trades.get(partner_id)  # на случай отката\n            trades[partner_id] = {\n                "from_user": partner_id,\n                "receiver_id": user_id,\n                "sender_cards": received_cards,\n                "receiver_cards": selected_card_ids,\n                "step": "waiting_sender_confirm",\n                "timestamp": int(time.time())\n            }\n            save_data(data)\n\n            # Отправляем уведомление отправителю (Игрок А)\n            try:\n                receiver_name = _display_name(data["users"].get(user_id, {}))\n\n                def _cards_text(ids):\n                    lines = []\n                    for cid in ids:\n                        c = find_card_by_id(cid, data["cards"])\n                        if c:\n                            lines.append(f"• {_esc(c[\'title\'])} ({_esc(c[\'rarity\'])})")\n                    return "\\n".join(lines) if lines else "Нет карт"\n\n                keyboard = [\n                    [\n                        InlineKeyboardButton("✅ Подтвердить обмен", callback_data=f"trade_final_confirm_{user_id}"),\n                        InlineKeyboardButton("❌ Отменить", callback_data=f"trade_final_decline_{user_id}"),\n                    ]\n                ]\n                await context.bot.send_message(\n                    chat_id=partner_id,\n                    text=(\n                        f"🔄 Игрок готов к обмену!\\n"\n                        f"👤 {_esc(receiver_name)} предлагает:\\n"\n                        f"{_cards_text(selected_card_ids)}\\n"\n                        f"📋 Ваше предложение:\\n"\n                        f"{_cards_text(received_cards)}\\n"\n                        f"Нажмите кнопку для подтверждения:"\n                    ),\n                    reply_markup=InlineKeyboardMarkup(keyboard),\n                    parse_mode="HTML"\n                )\n            except Exception as notify_error:\n                logger.error(f"Не удалось уведомить отправителя: {notify_error}")\n                # Откат: ответ не дошёл. Сессия сохранена — игрок может нажать «Далее» ещё раз.\n                if previous_entry is None:\n                    trades.pop(partner_id, None)\n                else:\n                    trades[partner_id] = previous_entry\n                save_data(data)\n                await query.message.reply_text(\n                    "❌ Не удалось отправить ответ отправителю (возможно, он остановил бота). "\n                    "Попробуйте нажать «Далее» ещё раз позже."\n                )\n                return\n\n            # Успех: исходное предложение обработано, сессия получателя закрыта\n            trades.pop(user_id, None)\n            save_data(data)\n            context.user_data.pop(user_id, None)\n            try:\n                await query.message.delete()\n            except Exception:\n                pass\n            await query.message.reply_text(\n                "✅ Ваш ответ отправлен!\\n"\n                "⏳ Ожидайте подтверждения от отправителя..."\n            )\n', False),
    ('global', 'безопасное редактирование', 'await query.edit_message_text(', 'await _edit_text(query, '),
    ('replace', 'вспомогательные функции', 'logger = logging.getLogger(__name__)\n', 'logger = logging.getLogger(__name__)\n\nTRADE_OFFER_TTL = 24 * 3600  # предложение обмена действует 24 часа\n\n\ndef _esc(value) -> str:\n    """Экранирование для parse_mode="HTML": имена игроков и названия карт могут содержать < > & _ * [ и т.п."""\n    import html as _html\n    return _html.escape(str(value), quote=False)\n\n\ndef _display_name(user: Dict, fallback: str = "Игрок") -> str:\n    name = user.get("first_name") or fallback\n    if user.get("last_name"):\n        name += f" {user[\'last_name\']}"\n    return name\n\n\nasync def _edit_text(query, text: str, **kwargs):\n    """edit_message_text, который не падает на сообщениях-картинках (в них нет текста, есть подпись)."""\n    try:\n        return await query.edit_message_text(text, **kwargs)\n    except Exception as e:\n        if "no text in the message" not in str(e).lower():\n            raise\n    try:\n        return await query.edit_message_caption(\n            caption=text, reply_markup=kwargs.get("reply_markup"), parse_mode=kwargs.get("parse_mode")\n        )\n    except Exception:\n        pass\n    try:\n        await query.message.delete()\n    except Exception:\n        pass\n    return await query.get_bot().send_message(chat_id=query.message.chat_id, text=text, **kwargs)\n\n\ndef _restore_offer_session(context, data: Dict, user_id: str):\n    """Сессия «просмотр предложения» из записи в БД (после перезапуска бота)."""\n    entry = data.get("active_trades", {}).get(user_id)\n    if not entry or not entry.get("cards_offered"):\n        return None\n    info = {\n        "step": "view_offered_cards",\n        "trade_partner": entry["from_user"],\n        "received_cards": entry["cards_offered"],\n        "current_offer_index": 0,\n    }\n    context.user_data[user_id] = info\n    return info\n\n\ndef _restore_return_session(context, data: Dict, user_id: str):\n    """Сессия «выбор своих карт для обмена» из записи в БД (после перезапуска бота)."""\n    entry = data.get("active_trades", {}).get(user_id)\n    user = data.get("users", {}).get(user_id)\n    if not entry or not user or not entry.get("cards_offered"):\n        return None\n    full = list(user.get("cards", []))\n    if len(full) < len(entry["cards_offered"]):\n        return None\n    info = {\n        "step": "select_return_cards",\n        "trade_partner": entry["from_user"],\n        "received_cards": entry["cards_offered"],\n        "full_card_ids": full,\n        "display_card_ids": full,\n        "display_to_full_map": {i: i for i in range(len(full))},\n        "cards_count": len(entry["cards_offered"]),\n        "selected_full_indices": [],\n        "current_index": 0,\n        "user_id": user_id,\n    }\n    context.user_data[user_id] = info\n    return info\n'),
]


def apply(text):
    for op in OPS:
        kind, name = op[0], op[1]
        if kind == "replace":
            _, _, old, new = op
            if text.count(old) != 1:
                return None, name
            text = text.replace(old, new)
        elif kind == "between":
            _, _, start, end, new, inc = op
            if text.count(start) != 1:
                return None, name
            i = text.index(start)
            if text.count(end, i) < 1:
                return None, name
            j = text.index(end, i)
            text = text[:i] + new + text[(j + len(end)) if inc else j:]
        else:
            _, _, old, new = op
            if text.count(old) < 1:
                return None, name
            text = text.replace(old, new)
    return text, None


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "trade_functions.py"
    with open(path, "rb") as f:
        raw = f.read().decode("utf-8")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")
    if "_restore_return_session" in text:
        print("Похоже, хотфикс уже применён. Ничего не делаю.")
        return
    new_text, failed = apply(text)
    if new_text is None:
        print(f"❌ Правка «{failed}»: нужное место не найдено (файл отличается от ожидаемого). "
              f"Файл НЕ изменён. Пришлите мне свой trade_functions.py.")
        sys.exit(1)
    compile(new_text, path, "exec")
    shutil.copyfile(path, path + ".bak_hotfix")
    with open(path, "wb") as f:
        f.write((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
    print(f"✅ Готово. Резервная копия: {path}.bak_hotfix")


if __name__ == "__main__":
    main()
