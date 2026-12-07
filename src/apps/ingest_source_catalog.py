"""Снимок каталога источника — точка запуска `make ingest-source-catalog` (S79).

Офлайн-операция (BL-067 2.3–2.4, ADR-013 §4a.5): читает allowlist реестра
`agent_data_sources`, интроспектирует задекларированный мир под каналом каталога
и одной транзакцией сервисного DSN пишет снимок `agent_source_*` + очередь
FK-кандидатов `agent_fk_candidates`. Runtime-путь запроса не затрагивается:
ingest не вызывается из `/ask`, LLM/шлюз не нужен.

Исходы (R2/R4):
- новый снимок — печатает `snapshot_id`, ревизию, счётчики, дрейф;
- та же ревизия — no-op с явным сообщением, код 0;
- историческая ревизия — ре-активация указателя, код 0;
- `missing_select`/сбой/параллельный ingest — отказ, код 1, указатель не двигается.

Секретов и DSN в вывод не попадает (R4); GRANT-дрейф — только имена таблиц.
"""

import sys

from text_to_sql_agent.application.ports.permission_store import (
    EmptySourceScopeError,
    RightsUnavailableError,
)
from text_to_sql_agent.composition.source_catalog import (
    ACTION_CREATED,
    ACTION_INCOMPLETE,
    ACTION_NOOP,
    ACTION_REACTIVATED,
    SourceSnapshotWriteError,
    UnknownConnectionRefError,
    build_source_ingest_from_env,
)

_ACTION_LABELS = {
    ACTION_CREATED: "создан",
    ACTION_REACTIVATED: "реактивирован (указатель переключён)",
    ACTION_NOOP: "без изменений (та же ревизия)",
    ACTION_INCOMPLETE: "НЕПОЛНЫЙ (указатель не сдвинут; нужен разбор)",
}


def main() -> int:
    try:
        outcome = build_source_ingest_from_env().run()
    except (
        SourceSnapshotWriteError,
        RightsUnavailableError,
        EmptySourceScopeError,
        UnknownConnectionRefError,
    ) as exc:
        print(f"ingest не выполнен: {exc}", file=sys.stderr)
        return 1
    blocked = False
    for result in outcome.results:
        label = _ACTION_LABELS.get(result.action, result.action)
        print(
            f"{result.schema_name}: снимок {result.snapshot_id} — {label}; "
            f"ревизия {result.revision}"
        )
        if result.status == "incomplete":
            blocked = True
            counts = ", ".join(
                f"{name}={count}" for name, count in sorted(result.class_counts.items()) if count
            )
            print(f"  reconciliation: incomplete ({counts or 'без классов'})")
        else:
            print(
                f"  таблиц {result.table_count}, колонок {result.column_count}, "
                f"ограничений {result.constraint_count}, "
                f"FK-кандидатов к записи {result.fk_candidate_count}"
            )
        if result.extra_visible:
            print("  GRANT-дрейф: видимы вне allowlist: " + ", ".join(result.extra_visible))
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
