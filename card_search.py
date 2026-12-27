"""
card_search.py — общий поиск карт: по номеру (id карты) или по части названия.

Запрос считается номером, если это число, возможно с приставкой: 245, #245, №245, id245, номер 245.
  * с приставкой (#245, №245, id245, номер 245) — ищем только карту с таким номером;
  * просто число (245): если карта с таким номером есть — показываем только её,
    если нет — ищем это число в названиях карт;
  * любой другой запрос — поиск по части названия (как и раньше, без учёта регистра).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable, List, Optional

_NUMBER_RE = re.compile(r"(#|№|no\.?|id|номер)?\s*(\d{1,6})")


def parse_number_query(text: str) -> Optional[int]:
    """'245', '#245', '№ 245', 'id245', 'номер 245' -> 245; всё остальное -> None."""
    match = _NUMBER_RE.fullmatch((text or "").strip().lower())
    return int(match.group(2)) if match else None


def _is_explicit_number(text: str) -> bool:
    match = _NUMBER_RE.fullmatch((text or "").strip().lower())
    return bool(match and match.group(1))


def select_matches(items: Iterable[Any], query: str, get_card: Callable[[Any], Optional[dict]]) -> List[Any]:
    """Оставляет из items те элементы, чьи карты подходят под запрос (порядок сохраняется).

    get_card(item) должна вернуть словарь карты (с полями id и title) или None.
    """
    q = (query or "").strip().lower()
    number = parse_number_query(q)
    title_query = str(number) if number is not None else q

    by_id: List[Any] = []
    by_title: List[Any] = []
    for item in items:
        card = get_card(item)
        if not card:
            continue
        if number is not None and card.get("id") == number:
            by_id.append(item)
        elif title_query and title_query in str(card.get("title", "")).lower():
            by_title.append(item)

    if number is not None and (by_id or _is_explicit_number(q)):
        return by_id
    return by_title
