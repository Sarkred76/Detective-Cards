"""
apply_poker_patch.py — вносит в main.py 3 небольшие правки для мини-игры «Покер».

Запуск (в папке, где лежит main.py):
    python apply_poker_patch.py            # или: python apply_poker_patch.py путь/к/main.py

Делает копию main.py.bak_poker, вносит правки. Если нужное место не найдено —
ничего не меняет и пишет, какое именно.

То же самое можно сделать руками (в main.py):
    1) рядом с «import advent_event» добавить строку:   import poker_game
    2) прямо перед строкой print("Бот успешно запущен! ...") добавить:   poker_game.register(application)
    3) (необязательно) строки со справкой /help.
"""
import shutil
import sys

EDITS = [
    ('import poker_game',
     'import advent_event\n',
     'import advent_event\nimport poker_game\n'),
    ('poker_game.register(application)',
     '        print("Бот успешно запущен! Ctrl+C для остановки")\n',
     '        poker_game.register(application)  # мини-игра «Покер»\n\n        print("Бот успешно запущен! Ctrl+C для остановки")\n'),
    ('справка /help',
     '            response += "/advent_announce - объявление ивента + обновление кнопки у всех\\n"\n',
     '            response += "/advent_announce - объявление ивента + обновление кнопки у всех\\n"\n            response += "/poker - мини-игра Покер (пока только для админов)\\n"\n            response += "/poker_upload - загрузка 52 картинок карт для Покера\\n"\n            response += "/poker_set [карта] - заменить одну картинку (пример: /poker_set 10h)\\n"\n            response += "/poker_status - сколько карт Покера загружено\\n"\n            response += "/poker_preview - показать все загруженные карты Покера\\n"\n            response += "/poker_test [комбинация] - тестовая раздача без наград\\n"\n            response += "/poker_stop - выйти из режима загрузки картинок\\n"\n'),
]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "main.py"
    with open(path, "rb") as f:
        raw = f.read().decode("utf-8")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")

    if "poker_game" in text:
        print("Похоже, main.py уже подключает poker_game. Ничего не делаю.")
        return

    for name, old, new in EDITS:
        count = text.count(old)
        if count != 1:
            print(f"❌ Правка «{name}»: нужное место найдено {count} раз (ожидалось 1). "
                  f"Файл НЕ изменён. Добавьте строки руками (см. начало этого файла) или пришлите мне main.py.")
            sys.exit(1)
        text = text.replace(old, new)

    compile(text, path, "exec")  # проверка синтаксиса
    shutil.copyfile(path, path + ".bak_poker")
    with open(path, "wb") as f:
        f.write((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    print(f"✅ Готово. Резервная копия: {path}.bak_poker")


if __name__ == "__main__":
    main()
