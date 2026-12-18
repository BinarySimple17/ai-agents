"""Ingest снимка business-схемы в control-БД — `make ingest-schema` (S11003).

Точка входа только вызывает composition-функцию (границы слоёв):
чтение схемы — под `AGENT_RO_DSN` (read-only), запись снимка — в control-БД
через `POSTGRES_DSN`. Ошибки подключения/пустой схемы/рассогласования каталога
— ненулевой exit с понятным сообщением без DSN и паролей.
"""

from __future__ import annotations

import sys

from text_to_sql_agent.composition.schema_ingest import (
    ingest_schema_snapshot,
    shorten_error_message,
)

_NEXT_STEP_HINT = "Следующий шаг: make refresh-schema (index-knowledge → sync-graph)"


def main() -> int:
    try:
        report = ingest_schema_snapshot()
    except Exception as exc:  # noqa: BLE001 — граница CLI: понятный отказ, не traceback
        print(f"ОШИБКА ingest схемы: {shorten_error_message(str(exc))}", file=sys.stderr)
        return 1
    status = "обновлён" if report.changed else "без изменений (тот же revision_hash)"
    print(
        f"Снимок схемы {report.source_key}/{report.schema_name} {status}: "
        f"revision_hash={report.revision_hash}, таблиц={report.tables_count}, "
        f"колонок={report.columns_count}"
    )
    print(_NEXT_STEP_HINT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
