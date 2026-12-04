"""Гвард текста уточнения: схемные вопросы бизнес-пользователю (S60, ruling Q4).

Пользователь — бизнес-аналитик, а не владелец схемы: уточнение вправе спрашивать
период, метрику и фильтры, но не имена таблиц и колонок. Схемный маркер — точный
токен идентификатора мира (имя таблицы; ``таблица.колонка`` содержит его же) из
контекста прав. Голые имена колонок («email») и русские бизнес-слова («кампании»)
не банятся: ложный отказ хуже вопроса (canon-check S60 F3).

Без IO, без LLM: чистая проверка текста, одна для обоих каналов clarify —
классификатора (`clarify_service`) и узла `plan_joins` (свободный текст модели
и шаблоны, `plan_joins_service`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

# Границы токена: латиница/цифры/подчёркивание — идентификаторы схемы; кириллица
# рядом не мешает («кампании» не содержит токен «campaigns»).
_TOKEN = r"(?<![0-9A-Za-z_]){token}(?![0-9A-Za-z_])"


def world_identifiers(permissions: Mapping[str, object] | None) -> frozenset[str]:
    """Идентификаторы мира пользователя — ключи карты прав (deny-by-default)."""
    return frozenset(permissions) if permissions else frozenset()


def find_schema_mentions(text: str | None, identifiers: Iterable[str]) -> list[str]:
    """Схемные идентификаторы, названные в тексте (точным токеном, без регистра).

    Пустой список — текст бизнес-уровня. Возвращаются имена таблиц: упоминание
    ``products.category`` даёт ``products`` — колонка без таблицы не банится.
    """
    if not text:
        return []
    found: list[str] = []
    for identifier in sorted({item for item in identifiers if item}):
        pattern = _TOKEN.format(token=re.escape(identifier))
        if re.search(pattern, text, re.IGNORECASE):
            found.append(identifier)
    return found
