"""Диагностика reconciliation «объявлено/физика/гранты» (S82/BL-067 2.7).

Read-only: интроспекция источника под `agent_ro` + предыдущий complete-снимок
control + реестр `agent_data_sources`; ничего не пишет (для обновления снимка —
`make ingest-source-catalog`). Отчёт sink — stdout; имена таблиц в выводе
оператора допустимы (PII/строк данных нет), DSN/секретов нет.

Код выхода: 0 — блокирующих классов нет; 1 — есть (`declared_missing`/
`declared_without_select`) или сбой чтения. Ingest в этом случае писал бы
служебную `incomplete`-строку и не двигал указатель (R5).
"""

import sys

from text_to_sql_agent.application.ports.permission_store import (
    EmptySourceScopeError,
    RightsUnavailableError,
)
from text_to_sql_agent.composition.source_catalog import (
    SourceSnapshotReadError,
    SourceSnapshotWriteError,
    UnknownConnectionRefError,
    build_source_reconciliation_from_env,
)


def main() -> int:
    try:
        outcomes = build_source_reconciliation_from_env().run()
    except (
        SourceSnapshotReadError,
        SourceSnapshotWriteError,
        RightsUnavailableError,
        EmptySourceScopeError,
        UnknownConnectionRefError,
    ) as exc:
        print(f"reconciliation не выполнен: {exc}", file=sys.stderr)
        return 1
    blocked = False
    for outcome in outcomes:
        compared = outcome.compared_with
        reference = (
            "первый снимок"
            if compared is None
            else f"snapshot {compared.get('snapshot_id')} ({compared.get('revision')})"
        )
        counts = ", ".join(
            f"{name}={count}" for name, count in sorted(outcome.counts.items()) if count
        )
        print(
            f"{outcome.schema_name}: {outcome.verdict}; против {reference}; "
            f"классы: {counts or 'нет'}"
        )
        if outcome.blocking:
            blocked = True
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
