"""Безопасная видимая строка бизнес-текста: снятие ANSI/управляющих + маркеры.

Вынесено из `react_solve_nodes` (BL-106/S11008) для повторного использования
в S11009: свободный текст модели/пользователя (finish.summary, вопрос
`ask_clarification`, ответ уточнения) не должен попадать в пользовательский
вывод с ANSI/управляющими или внутренними именами инструментов/трассы.
"""

from __future__ import annotations

import re
import unicodedata

from text_to_sql_agent.application.services.tool_catalog import (
    ASK_CLARIFICATION,
    CHECK_COST,
    EXECUTE_QUERY,
    FIND_JOIN_PATHS,
    FINISH,
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    VALIDATE_SQL,
)

# Внутренние маркеры/имена инструментов не должны попадать в пользовательский
# текст из свободного вывода модели. Короткое `finish` проверяется отдельно по
# word-boundary: как подстрока оно ложно срабатывало бы на «The query finished…».
_INTERNAL_MARKERS: tuple[str, ...] = (
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    FIND_JOIN_PATHS,
    VALIDATE_SQL,
    CHECK_COST,
    EXECUTE_QUERY,
    ASK_CLARIFICATION,
    "solve.step",
    "solve.tool",
    "trace_id",
    "policy_denied",
    "permission_denied",
    "SolveFinal",
    "SolveArtifact",
    "finish_gate_failed",
)
_INTERNAL_BOUNDARY_MARKERS: tuple[str, ...] = (FINISH,)
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf"})
# CSI (`\x1b[...m`) и OSC (`\x1b]0;title\x07`/ST) снимаются целиком: иначе
# после удаления ESC у OSC оставался бы видимый остаток `]0;title` (BL-106).
_ANSI_ESCAPE_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]")
# DSN/адреса инфраструктуры в бизнес-тексте — утечка внутренней конфигурации
# (S11010/R2): сообщение модели не должно нести строку подключения.
_DSN_LIKE_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|redis|rediss|bolt|neo4j(?:\+s)?|https?)://\S+",
    re.IGNORECASE,
)
# Склеенные моделью число+слово/пуля («45Итого», «45Total», «117•Сентябрь»)
# ломают читаемость и разметку ответа (S11012: q8 мини-прогона) — разделяем
# пробелом. Не разрываем alphanumeric-токены (схемные имена вроде events2024,
# бизнес-коды B2B/KPI2024): пробел ставится только перед заглавным русским или
# английским словом от 3 букв после цифры и по обе стороны маркера списка.
_GLUED_TEXT_RE = re.compile(
    r"(?<=[0-9])(?=(?:[А-ЯЁ][а-яё]{2,}|[A-Z][a-z]{2,}))"
    r"|(?<=[^\s•●▪◦])(?=[•●▪◦])"
    r"|(?<=[•●▪◦])(?=[^\s])"
)


def normalize_visible_text(text: str) -> str:
    """Очистка без переформатирования токенов: ANSI/управляющие сняты, пробелы нормированы.

    Используется для проверок guard (схемные имена/маркеры) ДО разделения
    склеенных токенов, чтобы санитайзер не мог скрыть запрещённый токен.
    """
    without_ansi = _ANSI_ESCAPE_RE.sub("", text)
    visible = "".join(
        ch for ch in without_ansi if unicodedata.category(ch) not in _CONTROL_CATEGORIES
    )
    return " ".join(visible.split())


def sanitize_visible_text(text: str) -> str:
    """Очистка бизнес-текста: ANSI/управляющие/форматирующие сняты, пробелы нормированы."""
    return _GLUED_TEXT_RE.sub(" ", normalize_visible_text(text))


def contains_internal_marker(text: str) -> bool:
    """Содержит ли текст внутреннее имя инструмента/служебный маркер/DSN."""
    lowered = text.lower()
    if any(marker.lower() in lowered for marker in _INTERNAL_MARKERS):
        return True
    if _DSN_LIKE_RE.search(text):
        return True
    return any(
        re.search(rf"\b{re.escape(marker.lower())}\b", lowered)
        for marker in _INTERNAL_BOUNDARY_MARKERS
    )
