"""Валидация и безопасные тексты админ-контура (S11028).

Общие хелперы слоя `application/services` (без IO): идентификаторы
роль/таблица (bare-идентификаторы без `/`, пробелов и `:`), строки метаданных
каталога и безопасный текст ошибки для БД/API/UI — без DSN-кредентов и
сырых хвостов исключений. Магические длины — константы порта `admin.py`.
"""

from __future__ import annotations

import re

from text_to_sql_agent.application.ports.admin import (
    ADMIN_CATALOG_ALIAS_MAX_CHARS,
    ADMIN_CATALOG_ALIASES_MAX_COUNT,
    ADMIN_CATALOG_DESCRIPTION_MAX_CHARS,
    ADMIN_CATALOG_NAME_MAX_CHARS,
    ADMIN_REFRESH_ERROR_MAX_CHARS,
    ADMIN_ROLE_MAX_CHARS,
    ADMIN_TABLE_NAME_MAX_CHARS,
    AdminValidationError,
)

# Bare-идентификаторы без `/`, пробелов и `:` (role/table_name; path-параметр DELETE).
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
# Креденты в DSN (`postgresql://user:pass@host`) — маскируются в безопасном тексте.
_DSN_CREDENTIALS_RE = re.compile(r"(://)[^/@\s]+@")


def validate_role(role: str) -> str:
    if (
        not isinstance(role, str)
        or not role
        or len(role) > ADMIN_ROLE_MAX_CHARS
        or not _IDENTIFIER_RE.fullmatch(role)
    ):
        raise AdminValidationError("некорректная роль")
    return role


def validate_table_name(table_name: str) -> str:
    if (
        not isinstance(table_name, str)
        or not table_name
        or len(table_name) > ADMIN_TABLE_NAME_MAX_CHARS
        or not _IDENTIFIER_RE.fullmatch(table_name)
    ):
        raise AdminValidationError("некорректное имя таблицы")
    # Каталог/снимок хранят имена в нижнем регистре — нормализуем вход.
    return table_name.lower()


def validate_source_identifier(value: str, *, field: str) -> str:
    """Идентификатор источника (`ds_id`/`protocol` каталога)."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > ADMIN_CATALOG_NAME_MAX_CHARS
        or not _IDENTIFIER_RE.fullmatch(value.strip())
    ):
        raise AdminValidationError(f"некорректное поле {field}")
    return value.strip().lower()


def normalize_optional_text(
    value: str | None, *, field: str, max_chars: int = ADMIN_CATALOG_NAME_MAX_CHARS
) -> str | None:
    """`None`/пустая строка → `None`; иначе strip + ограничение длины."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise AdminValidationError(f"некорректное поле {field}")
    text = value.strip()
    if not text:
        return None
    if len(text) > max_chars:
        raise AdminValidationError(f"поле {field} слишком длинное")
    return text


def normalize_display_name(value: str | None) -> str | None:
    return normalize_optional_text(
        value, field="display_name", max_chars=ADMIN_CATALOG_NAME_MAX_CHARS
    )


def normalize_description(value: str | None) -> str | None:
    return normalize_optional_text(
        value, field="description", max_chars=ADMIN_CATALOG_DESCRIPTION_MAX_CHARS
    )


def normalize_aliases(value: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """Алиасы: список непустых коротких строк без дублей (порядок сохраняется)."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise AdminValidationError("некорректное поле aliases")
    if len(value) > ADMIN_CATALOG_ALIASES_MAX_COUNT:
        raise AdminValidationError("слишком много алиасов")
    result: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            raise AdminValidationError("некорректное поле aliases")
        alias = raw.strip()
        if not alias:
            raise AdminValidationError("пустой алиас")
        if len(alias) > ADMIN_CATALOG_ALIAS_MAX_CHARS:
            raise AdminValidationError("алиас слишком длинный")
        key = alias.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(alias)
    return tuple(result)


def safe_error_text(exc: Exception) -> str:
    """Безопасный текст ошибки для БД/API/UI: одна строка, без DSN-кредентов, ≤300."""
    text = " ".join(str(exc).split())
    text = _DSN_CREDENTIALS_RE.sub(r"\1***@", text)
    if len(text) <= ADMIN_REFRESH_ERROR_MAX_CHARS:
        return text
    return text[: ADMIN_REFRESH_ERROR_MAX_CHARS - 1] + "…"


__all__ = [
    "normalize_aliases",
    "normalize_description",
    "normalize_display_name",
    "normalize_optional_text",
    "safe_error_text",
    "validate_role",
    "validate_source_identifier",
    "validate_table_name",
]
