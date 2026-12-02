"""PII-фильтр телеметрии (observability §2.2; security §3).

В логах, спанах и метриках — идентификаторы, счётчики, латентности, классы
ошибок. Текст вопроса, SQL и превью строк данных живут только в `query_trace`
и dev-sink `.harness/traces/` (D-022): sink OTel и JSON-логов прогоняют payload
через общий фильтр — новая копия списка полей разъедется.

Ключи — контракт payload'ов порта `Tracer`: `question` (`agent.start`), `sql`
(retired-события тул-контура), `rows_preview` (`agent.observation`, dev-sink).
"""

from collections.abc import Mapping
from typing import Any

PII_PAYLOAD_KEYS = frozenset({"question", "sql", "rows_preview"})

# JSON-лог пишется в stdout (agent-api) — канал, куда сырой текст БД не идёт
# (security §3, A7/S9): `detail` ошибок execute/diagnose/resolve содержит
# фрагменты SQL и сообщения psycopg. Оператору он доступен в JSONL-трейсе
# (`query_trace`/dev-sink), поэтому фильтруем только log-sink (ревью S18 C2).
LOG_SINK_PII_KEYS = PII_PAYLOAD_KEYS | frozenset({"detail"})


def public_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Копия payload'а без PII-полей (вложенные структуры не поддерживаются — payload плоский)."""
    return {key: value for key, value in payload.items() if key not in PII_PAYLOAD_KEYS}


def log_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Payload для JSON-лога: строже `public_payload` (без сырого текста БД)."""
    return {key: value for key, value in payload.items() if key not in LOG_SINK_PII_KEYS}
