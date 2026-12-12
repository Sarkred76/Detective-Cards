"""
storage.py — хранилище данных бота (PostgreSQL + кэш в памяти).

Как это работает
----------------
* В PostgreSQL создаются 4 таблицы: users, cards, clans, state.
  В каждой — колонки id, data (JSONB), updated_at. Одна строка = один игрок /
  одна карта / один клан. В state лежит всё остальное (season, admins,
  active_trades, promo_codes, injustice, user_clan, seasonal_cards,
  maintenance_mode, darkest_night_event и любые другие ключи верхнего уровня).
* При старте бот один раз читает всё из БД в память. load_data() возвращает
  этот словарь (как раньше), а save_data(data) записывает в БД ТОЛЬКО то, что
  изменилось (одним транзакционным запросом).
* При самом первом запуске, если БД пустая, а файл bot_data.json существует,
  данные автоматически импортируются и проверяются. Сам JSON не удаляется.

Весь остальной код бота (load_data / save_data / словарь data) менять не нужно.

Переменные окружения (Amvera -> проект бота -> «Переменные»):
    DB_HOST      внутреннее доменное имя БД, например cnpg-mybotdb-rw
    DB_NAME      имя базы
    DB_USER      пользователь
    DB_PASSWORD  пароль (СЕКРЕТ)
    DB_PORT      необязательно, по умолчанию 5432
или одна переменная DATABASE_URL=postgresql://user:password@host:5432/dbname
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("storage")

TABLES = ("users", "cards", "clans", "state")
_ID_TYPES = {"users": "TEXT", "cards": "INTEGER", "clans": "TEXT", "state": "TEXT"}
_META_PREFIX = "_meta_"
_IMPORT_MARK = "_meta_json_import"
# Из этих таблиц save_data никогда ничего не удаляет (в коде бота игроки и
# ключи верхнего уровня не удаляются; если вдруг «пропали» — это ошибка, а не
# команда на удаление).
_NO_DELETE = ("users", "state")

_lock = threading.RLock()
_backend: Any = None
_data: Optional[Dict[str, Any]] = None
_snap: Dict[str, Dict[str, bytes]] = {t: {} for t in TABLES}
_migrate: Optional[Callable[[Dict], Optional[Dict]]] = None
_default_factory: Optional[Callable[[], Dict]] = None


# ======================================================================
# Разбор словаря data на строки таблиц и обратно
# ======================================================================
def _split(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    cards: Dict[str, Any] = {}
    for c in data.get("cards", []):
        key = str(c["id"])
        if key in cards:
            logger.error("Дубликат id карты %s в данных — одна из копий будет потеряна!", key)
        cards[key] = c
    return {
        "users": {str(k): v for k, v in data.get("users", {}).items()},
        "cards": cards,
        "clans": {str(k): v for k, v in data.get("clans", {}).items()},
        "state": {k: v for k, v in data.items() if k not in ("users", "cards", "clans")},
    }


def _join(parts: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "users": parts["users"],
        "cards": [parts["cards"][k] for k in sorted(parts["cards"], key=int)],
        "clans": parts["clans"],
    }
    data.update(parts["state"])
    return data


def _hash(obj: Any) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.blake2b(raw, digest_size=16).digest()


def _strip_meta(parts: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    out = {t: dict(parts[t]) for t in TABLES}
    out["state"] = {k: v for k, v in out["state"].items() if not k.startswith(_META_PREFIX)}
    return out


# ======================================================================
# Работа с PostgreSQL
# ======================================================================
def _conninfo_from_env() -> str:
    from psycopg.conninfo import make_conninfo

    url = os.getenv("DATABASE_URL")
    if url:
        return make_conninfo(url, connect_timeout=10)
    missing = [n for n in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD") if not os.getenv(n)]
    if missing:
        raise RuntimeError(
            "Не заданы переменные окружения для подключения к БД: " + ", ".join(missing)
        )
    return make_conninfo(
        host=os.environ["DB_HOST"],
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=10,
    )


def _db_key(table: str, key: str):
    return int(key) if table == "cards" else key


class PgBackend:
    """Тонкая обёртка над psycopg 3 (весь SQL — только здесь)."""

    def __init__(self, conninfo: str):
        from psycopg_pool import ConnectionPool

        self.pool = ConnectionPool(
            conninfo,
            min_size=1,
            max_size=4,
            timeout=15.0,
            open=True,
            check=ConnectionPool.check_connection,
            name="bot-db",
        )
        # Если до БД не достучаться — падаем сразу и понятно (а не позже в хендлере).
        self.pool.wait(timeout=30)

    def ensure_schema(self) -> None:
        with self.pool.connection() as conn:
            for table, id_type in _ID_TYPES.items():
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} ("
                    f"id {id_type} PRIMARY KEY, "
                    f"data JSONB NOT NULL, "
                    f"updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
                )

    def count_rows(self) -> int:
        with self.pool.connection() as conn:
            total = 0
            for table in TABLES:
                total += conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            return total

    def read_all(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        with self.pool.connection() as conn:
            for table in TABLES:
                rows = conn.execute(f"SELECT id, data FROM {table}").fetchall()
                out[table] = {str(r[0]): r[1] for r in rows}
        return out

    def write(self, changes: Dict[str, Dict[str, Any]], deletes: Dict[str, List[str]]) -> None:
        """Все изменения — ОДНОЙ транзакцией: либо записалось всё, либо ничего."""
        from psycopg.types.json import Jsonb

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                for table, rows in changes.items():
                    if not rows:
                        continue
                    cur.executemany(
                        f"INSERT INTO {table} (id, data, updated_at) VALUES (%s, %s, now()) "
                        f"ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = now()",
                        [(_db_key(table, k), Jsonb(v)) for k, v in rows.items()],
                    )
                for table, keys in deletes.items():
                    if keys:
                        cur.execute(
                            f"DELETE FROM {table} WHERE id = ANY(%s)",
                            ([_db_key(table, k) for k in keys],),
                        )

    def wipe_all(self) -> None:
        with self.pool.connection() as conn:
            conn.execute("TRUNCATE users, cards, clans, state")

    def close(self) -> None:
        self.pool.close()


# ======================================================================
# Инициализация, импорт из JSON, загрузка в память
# ======================================================================
def _diff_parts(expected: Dict[str, Dict[str, Any]], actual: Dict[str, Dict[str, Any]]) -> List[str]:
    problems: List[str] = []
    for table in TABLES:
        exp, act = expected[table], actual[table]
        if set(exp) != set(act):
            problems.append(
                f"{table}: набор ключей отличается (ожидалось {len(exp)}, в БД {len(act)})"
            )
            continue
        for key, value in exp.items():
            if value != act[key]:
                problems.append(f"{table}[{key}]: содержимое отличается")
                if len(problems) >= 10:
                    return problems
    return problems


def _import_legacy_json_if_needed(path: Optional[str]) -> None:
    if not path or not os.path.exists(path):
        return
    if _backend.count_rows() > 0:
        return  # в БД уже есть данные — ничего не импортируем

    logger.warning("БД пуста. Импортирую данные из %s ...", path)
    started = time.perf_counter()
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if _migrate:
        raw = _migrate(raw) or raw

    parts = _split(raw)
    to_write = {t: dict(parts[t]) for t in TABLES}
    to_write["state"][_IMPORT_MARK] = {
        "source": path,
        "imported_at": int(time.time()),
        "users": len(parts["users"]),
        "cards": len(parts["cards"]),
        "clans": len(parts["clans"]),
    }
    _backend.write(to_write, {t: [] for t in TABLES})

    # Проверка: читаем всё обратно из БД и сравниваем с исходником.
    problems = _diff_parts(parts, _strip_meta(_backend.read_all()))
    if problems:
        _backend.wipe_all()
        raise RuntimeError(
            "Импорт из JSON НЕ прошёл проверку, БД очищена, бот не запущен. Проблемы: "
            + "; ".join(problems)
        )
    logger.warning(
        "✅ Импорт из JSON выполнен и проверен за %.2f с: игроков %d, карт %d, кланов %d. "
        "Файл %s не тронут (это ваша резервная копия).",
        time.perf_counter() - started,
        len(parts["users"]),
        len(parts["cards"]),
        len(parts["clans"]),
        path,
    )


def _load_into_memory() -> None:
    global _data, _snap
    parts = _strip_meta(_backend.read_all())
    if not any(parts[t] for t in TABLES):
        logger.warning("В БД нет данных — создаю пустую структуру.")
        data = _default_factory() if _default_factory else {"users": {}, "cards": []}
        _snap = {t: {} for t in TABLES}
    else:
        _snap = {t: {k: _hash(v) for k, v in parts[t].items()} for t in TABLES}
        data = _join(parts)
    # Миграция выполняется ПОСЛЕ снимка: если она что-то добавила, это уйдёт в БД
    # при ближайшем save_data.
    if _migrate:
        data = _migrate(data) or data
    _data = data


def init_storage(
    migrate: Optional[Callable[[Dict], Optional[Dict]]] = None,
    default_factory: Optional[Callable[[], Dict]] = None,
    legacy_json_path: Optional[str] = None,
    backend: Any = None,
) -> None:
    """Вызвать один раз в начале main(). При ошибке бот НЕ должен стартовать."""
    global _backend, _migrate, _default_factory
    with _lock:
        if _data is not None:
            return
        _migrate = migrate
        _default_factory = default_factory
        _backend = backend if backend is not None else PgBackend(_conninfo_from_env())
        _backend.ensure_schema()
        _import_legacy_json_if_needed(legacy_json_path)
        _load_into_memory()
        logger.info(
            "Хранилище готово: игроков %d, карт %d, кланов %d",
            len(_data.get("users", {})),
            len(_data.get("cards", [])),
            len(_data.get("clans", {})),
        )


# ======================================================================
# Публичный API (совместим со старым load_data / save_data)
# ======================================================================
def load_data() -> Dict[str, Any]:
    if _data is None:
        raise RuntimeError("storage.init_storage() не был вызван до первого load_data()")
    return _data


def save_data(data: Dict[str, Any]) -> bool:
    """Записывает в БД только изменившиеся строки. True — успешно."""
    global _data, _snap
    with _lock:
        started = time.perf_counter()
        if _migrate:
            data = _migrate(data) or data
        _data = data

        parts = _split(data)
        changes: Dict[str, Dict[str, Any]] = {t: {} for t in TABLES}
        deletes: Dict[str, List[str]] = {t: [] for t in TABLES}
        new_snap: Dict[str, Dict[str, bytes]] = {t: {} for t in TABLES}

        for table in TABLES:
            old = _snap.get(table, {})
            items = parts[table]
            for key, obj in items.items():
                h = _hash(obj)
                new_snap[table][key] = h
                if old.get(key) != h:
                    changes[table][key] = obj
            missing = [k for k in old if k not in items]
            if not missing:
                continue
            if table in _NO_DELETE:
                logger.critical(
                    "В данных пропали записи таблицы %s (%d шт.: %s...) — из БД НЕ удаляю.",
                    table, len(missing), missing[:3],
                )
                for k in missing:
                    new_snap[table][k] = old[k]
            elif len(missing) > max(10, len(old) // 2):
                logger.critical(
                    "Попытка удалить %d из %d записей таблицы %s — отказ.", len(missing), len(old), table
                )
                for k in missing:
                    new_snap[table][k] = old[k]
            else:
                deletes[table] = missing

        if not any(changes[t] for t in TABLES) and not any(deletes[t] for t in TABLES):
            return True

        last_error: Optional[Exception] = None
        for attempt in (1, 2):
            try:
                _backend.write(changes, deletes)
                _snap = new_snap
                elapsed = time.perf_counter() - started
                if elapsed > 0.3:
                    logger.warning("Медленное сохранение: %.2f с", elapsed)
                return True
            except Exception as e:  # noqa: BLE001
                last_error = e
                logger.error("Ошибка записи в БД (попытка %d/2): %s", attempt, e)
                time.sleep(0.5)
        logger.critical(
            "Не удалось сохранить данные в БД: %s. Изменения остаются в памяти и будут "
            "записаны при следующем успешном сохранении.", last_error
        )
        return False


def reload_from_db() -> Dict[str, int]:
    """Перечитать всё из БД (после ручных правок в pgAdmin/DBeaver)."""
    with _lock:
        _load_into_memory()
        return get_stats()


def get_stats() -> Dict[str, int]:
    d = load_data()
    return {
        "users": len(d.get("users", {})),
        "cards": len(d.get("cards", [])),
        "clans": len(d.get("clans", {})),
    }


def close_storage() -> None:
    if _backend is not None and hasattr(_backend, "close"):
        _backend.close()
