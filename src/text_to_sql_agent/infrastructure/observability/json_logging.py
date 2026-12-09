"""Структурные JSON-логи (S18/feat-018, observability §2.2, ruling R3).

Форматтер stdlib `logging` → одна JSON-строка на событие (без structlog):
`ts`, `level`, `event`, `trace_id`, `user_id` + служебные поля события.
`trace_id` — OTel trace id текущего прогона: у `llm.*`/`graph.node` его в
payload нет, поэтому sink-трейсер берёт id провайдером composition
(`AppRuntime` знает открытый корневой спан); вне прогона — текущий спан
контекста (если есть) или поле отсутствует.

Источник событий — тот же порт `Tracer`, что у JSONL/консоли: третий sink в
цепочке, а не отдельная система логирования. PII-поля (вопрос, SQL, превью,
сырой текст БД в `detail`) отфильтрованы `privacy.log_payload` — политика §2.2
единая для спанов и логов.

Формат выбирает composition (ruling R3): `auto` → json у долгоживущего
`agent-api`, console у CLI (CLI-этапы уже рендерит `ConsoleTracer` в stderr;
дублировать их JSON-ом в stdout нельзя — stdout CLI занят ответом, D-022).
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from text_to_sql_agent.application.ports.tracer import (
    EVENT_API_BOUNDARY_FAIL,
    EVENT_CAPABILITY_FAIL,
    EVENT_GUARDRAIL_BLOCK,
    EVENT_LLM_BREAKER_OPEN,
    EVENT_LLM_BUDGET_STOP,
    EVENT_LLM_REJECT,
    EVENT_LLM_TIMEOUT,
    EVENT_RATE_LIMITED,
    EVENT_RESOLVE_RIGHTS_UNAVAILABLE,
    EVENT_SESSION_OWNER_REJECTED,
    EVENT_SOURCE_CATALOG_INCOMPLETE,
    EVENT_SOURCE_CATALOG_PROBE_ERROR,
    EVENT_SOURCE_CATALOG_REFUSED,
    EVENT_SOURCE_CATALOG_STALE,
    EVENT_TRACE_WRITE_FAILED,
    Tracer,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.privacy import log_payload

LOG_FORMAT_CONSOLE = "console"
LOG_FORMAT_JSON = "json"
LOG_FORMAT_AUTO = "auto"

_EVENT_LOGGER_NAME = "agent.events"
# Ключи верхнего уровня JSON-строки: payload не должен их перезаписывать.
_RESERVED_FIELDS = frozenset({"ts", "level", "event", "trace_id", "user_id", "message", "fields"})
_LOG_LEVEL = logging.INFO
# Отказы и сбои — WARNING (observability §2.2: `llm.timeout` с уровнем WARN),
# иначе фильтрация логов по уровню не отличает проблему от нормы.
# `*.unavailable` добавляется суффиксом — семейство шире списка (S18 ревью 11).
_WARNING_EVENTS = frozenset(
    {
        EVENT_LLM_TIMEOUT,
        EVENT_LLM_REJECT,
        EVENT_LLM_BREAKER_OPEN,
        EVENT_LLM_BUDGET_STOP,
        EVENT_TRACE_WRITE_FAILED,
        EVENT_RATE_LIMITED,
        EVENT_GUARDRAIL_BLOCK,
        EVENT_CAPABILITY_FAIL,
        EVENT_API_BOUNDARY_FAIL,
        EVENT_SESSION_OWNER_REJECTED,
        # S82/R7: свежесть/целостность каталога — WARNING, не INFO.
        EVENT_SOURCE_CATALOG_STALE,
        EVENT_SOURCE_CATALOG_INCOMPLETE,
        EVENT_SOURCE_CATALOG_PROBE_ERROR,
        EVENT_SOURCE_CATALOG_REFUSED,
        # суффикс `_unavailable` (подчёркивание) — не покрыт эвристикой ниже.
        EVENT_RESOLVE_RIGHTS_UNAVAILABLE,
    }
)
_WARNING_EVENT_SUFFIX = ".unavailable"


def resolve_log_format(value: str, *, default: str) -> str:
    """`auto` → дефолт вызывающего (composition), явный формат — как задан."""
    return default if value == LOG_FORMAT_AUTO else value


def _event_level(event: str, default: int = _LOG_LEVEL) -> int:
    """Уровень строки по событию: отказы/сбои — WARNING, остальное — INFO."""
    if event in _WARNING_EVENTS or event.endswith(_WARNING_EVENT_SUFFIX):
        return logging.WARNING
    return default


def _utc_timestamp() -> str:
    """ISO-8601 UTC с миллисекундами и `Z` (пример observability §2.2)."""
    now = datetime.now(UTC)
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _otel_context_trace_id() -> str | None:
    """trace_id из текущего OTel-спана (fallback, если composition не дал провайдер)."""
    try:
        from opentelemetry import trace as otel_trace
    except ImportError:  # pragma: no cover — SDK — обязательная зависимость
        return None
    context = otel_trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None


class ConsoleFormatter(logging.Formatter):
    """console-формат: строка события + payload-поля в хвосте.

    Стоковый `Formatter` рендерит только `message`, а вердикт/классы события
    лежат в `record.fields` — в консоли они терялись, хотя observability §2.2
    обещает payload (BL-104(4)). Порядок ключей стабилен — строки сравнимы.
    """

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        fields = getattr(record, "fields", None) or {}
        if not fields:
            return line
        rendered = " ".join(f"{key}={value}" for key, value in sorted(fields.items()))
        return f"{line} {rendered}"


class JsonFormatter(logging.Formatter):
    """`LogRecord` → JSON-строка; служебные поля события — из `record.fields`."""

    def format(self, record: logging.LogRecord) -> str:
        fields = dict(getattr(record, "fields", None) or {})
        event = getattr(record, "event", None)
        entry: dict[str, Any] = {
            "ts": _utc_timestamp(),
            "level": record.levelname,
            "event": event or record.name,
        }
        if event is None:
            # Логи uvicorn/сторонних логгеров: имени события нет — исходный текст
            # в `message`, иначе строка теряла бы содержимое (R3: один формат).
            entry["message"] = record.getMessage()
        trace_id = getattr(record, "trace_id_override", None) or _otel_context_trace_id()
        if trace_id:
            entry["trace_id"] = trace_id
        user_id = fields.pop("user_id", None)
        if user_id:
            entry["user_id"] = user_id
        for key, value in fields.items():
            if key not in _RESERVED_FIELDS:
                entry[key] = value
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


class JsonLogTracer:
    """Sink `Tracer` → структурная JSON-строка (stdlib logging).

    Best-effort (политика TeeTracer): сбой записи события не рвёт прогон.
    """

    def __init__(
        self,
        *,
        trace_id_provider: Callable[[], str | None] | None = None,
        logger_name: str = _EVENT_LOGGER_NAME,
        level: int = _LOG_LEVEL,
    ) -> None:
        self._logger = logging.getLogger(logger_name)
        self._trace_id_provider = trace_id_provider
        self._level = level

    def record(self, trace: Trace) -> None:
        # log_payload: `detail` (сырой текст БД) в stdout не попадает (C2).
        fields = log_payload(trace.payload)
        trace_id = self._trace_id_provider() if self._trace_id_provider is not None else None
        self._logger.log(
            _event_level(trace.event, self._level),
            "event: %s",
            trace.event,
            extra={
                "event": trace.event,
                "fields": fields,
                "trace_id_override": trace_id,
            },
        )


def configure_logging(log_format: str) -> None:
    """Настроить корневой логгер процесса под формат (idempotent, без дублей)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout if log_format == LOG_FORMAT_JSON else sys.stderr)
    if log_format == LOG_FORMAT_JSON:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(ConsoleFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(_LOG_LEVEL)
    # uvicorn ставит собственные handlers в dictConfig: иначе stdout смешан
    # (plain-строки uvicorn рядом с JSON приложения) — снимаем, пусть пишут в root.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True


def event_log_tracer_for(
    log_format: str, *, trace_id_provider: Callable[[], str | None] | None = None
) -> Tracer | None:
    """Sink JSON-логов только для json-формата (console — уже `ConsoleTracer`)."""
    if log_format != LOG_FORMAT_JSON:
        return None
    return JsonLogTracer(trace_id_provider=trace_id_provider)


__all__ = [
    "ConsoleFormatter",
    "JsonFormatter",
    "JsonLogTracer",
    "LOG_FORMAT_AUTO",
    "LOG_FORMAT_CONSOLE",
    "LOG_FORMAT_JSON",
    "configure_logging",
    "event_log_tracer_for",
    "resolve_log_format",
]
