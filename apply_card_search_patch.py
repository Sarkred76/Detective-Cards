"""
apply_card_search_patch.py — добавляет поиск карт по номеру (id) в архиве и в трейде.

Запуск (в папке, где лежат main.py и trade_functions.py):
    python apply_card_search_patch.py
    (или: python apply_card_search_patch.py путь/к/main.py путь/к/trade_functions.py)

Рядом должен лежать новый файл card_search.py. Делает копии *.bak_search.
Если хоть одно нужное место не найдено — НЕ меняет ни один файл и пишет, какое именно.
"""
import shutil
import sys

MAIN_OPS = [('replace', 'импорт card_search', 'import advent_event\n', 'import advent_event\nfrom card_search import select_matches\n'), ('replace', 'подсказка в поиске по архиву', '            f"Введите часть названия карты:\\n"\n', '            f"Введите часть названия или номер карты (например, 245):\\n"\n'), ('between', 'фильтр поиска по архиву', '        # ⭐ Фильтруем карты ⭐\n        filtered_cards = []\n', '                filtered_cards.append((card_id, count))\n', '        # ⭐ Фильтруем карты: по редкости, затем по названию или номеру ⭐\n        candidates = []\n        for card_id, count in card_counts.items():\n            card = find_card_by_id(card_id, data["cards"])\n            if not card:\n                continue\n\n            # Фильтр по редкости (если не "all")\n            if search_type != "all" and card.get("rarity") != search_type:\n                continue\n\n            candidates.append((card_id, count))\n\n        filtered_cards = select_matches(\n            candidates, text, lambda item: find_card_by_id(item[0], data["cards"])\n        )\n', True), ('replace', 'сообщение «не найдено» (архив)', '                f"❌ Карт с названием \\"{text}\\" не найдено!\\n"\n', '                f"❌ Карт по запросу \\"{text}\\" не найдено!\\n"\n')]

TRADE_OPS = [('replace', 'импорт card_search', 'from storage import load_data, save_data\n', 'from storage import load_data, save_data\nfrom card_search import select_matches\n'), ('between', 'фильтр поиска в трейде', '        for full_index, card_id in enumerate(full_card_ids):\n            card = find_card_by_id(card_id, data["cards"])\n            if card and search_query in card["title"].lower():\n', '                display_to_full_map[display_index] = full_index\n', '        entries = list(enumerate(full_card_ids))\n        matches = select_matches(entries, text, lambda e: find_card_by_id(e[1], data["cards"]))\n        for full_index, card_id in matches:\n            display_index = len(filtered_ids)\n            filtered_ids.append(card_id)\n            display_to_full_map[display_index] = full_index\n', True), ('replace', 'сообщение «не найдено» (трейд)', '                f"❌ Карт с названием \\"{text}\\" не найдено!\\n"\n', '                f"❌ Карт по запросу \\"{text}\\" не найдено!\\n"\n'), ('replace', 'подсказка поиска (отправитель)', '                "🔍 Поиск карт\\n"\n                "Введите часть названия:\\n"\n', '                "🔍 Поиск карт\\n"\n                "Введите часть названия или номер карты:\\n"\n'), ('replace', 'подсказка поиска (получатель)', '                "🔍 Поиск карт\\n"\n                "❌ Для отмены: /cancel",\n', '                "🔍 Поиск карт\\n"\n                "Введите часть названия или номер карты:\\n"\n                "❌ Для отмены: /cancel",\n')]


def apply(text, ops):
    for o in ops:
        kind, name = o[0], o[1]
        if kind == "replace":
            if text.count(o[2]) != 1:
                return None, name
            text = text.replace(o[2], o[3])
        else:
            _, _, start, end, new, inc = o
            if text.count(start) != 1:
                return None, name
            i = text.index(start)
            if text.count(end, i) < 1:
                return None, name
            j = text.index(end, i)
            text = text[:i] + new + text[(j + len(end)) if inc else j:]
    return text, None


def prepare(path, ops):
    with open(path, "rb") as f:
        raw = f.read().decode("utf-8")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")
    if "card_search" in text:
        return "already", None, crlf
    new_text, failed = apply(text, ops)
    if new_text is None:
        print(f"❌ {path}: правка «{failed}» — нужное место не найдено (файл отличается от ожидаемого).")
        return "fail", None, crlf
    compile(new_text, path, "exec")
    return "ok", new_text, crlf


def main():
    main_path = sys.argv[1] if len(sys.argv) > 1 else "main.py"
    trade_path = sys.argv[2] if len(sys.argv) > 2 else "trade_functions.py"
    plans = [(main_path, MAIN_OPS), (trade_path, TRADE_OPS)]
    results = [(p, prepare(p, ops)) for p, ops in plans]
    if any(r[0] == "fail" for _, r in results):
        print("Ни один файл не изменён. Пришлите мне свои main.py и trade_functions.py.")
        sys.exit(1)
    for path, (state, new_text, crlf) in results:
        if state == "already":
            print(f"ℹ️ {path}: уже пропатчен, пропускаю.")
            continue
        shutil.copyfile(path, path + ".bak_search")
        with open(path, "wb") as f:
            f.write((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
        print(f"✅ {path}: готово (копия: {path}.bak_search)")


if __name__ == "__main__":
    main()
