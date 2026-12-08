"""CI-гейт активации рёбер: протокол проверок по draft-рёбрам (S83/BL-067 3.1).

Запуск: `make edge-ci-gate [EDGE=<edge_id>]` (без EDGE — все `draft`). Гейт —
детерминированный код, LLM не вызывается; пробы идут read-only на источнике под
ролью `agent_ci_probe` (ADR-013 §4a.9). **Статус ребра не меняется**: запись —
только `ci_report`; активация `draft → active` — S84 (владелец/`registry_writer`).

Отчёт — JSON в stdout (контракт `ci_report`, R5): `verdict`, `checks[]`
фиксированного порядка, `snapshot_revision`, `edge_version`, счётчики `cost`,
`errors[]` без текста исключений. PII/строк данных и DSN в выводе нет.

Коды выхода (R7): 0 — все `passing`; 1 — есть `failing` (проверка опровергла
заявку); 2 — есть `error` (проверить нельзя) или сбой тулзы. `--dry-run` — без
проб источника и без записи, только контракт статики: код 0.
"""

import argparse
import json
import sys

from text_to_sql_agent.composition.edge_ci import (
    EdgeCiGateError,
    EdgeCiProbeError,
    build_edge_ci_gate_from_env,
)
from text_to_sql_agent.domain.edge_ci import Verdict

_EXIT_PASSING = 0
_EXIT_FAILING = 1
_EXIT_ERROR = 2


def _exit_code(reports: tuple, *, dry_run: bool) -> int:
    if dry_run:
        return _EXIT_PASSING
    verdicts = {report.verdict for report in reports}
    if Verdict.ERROR in verdicts:
        return _EXIT_ERROR
    if Verdict.FAILING in verdicts:
        return _EXIT_FAILING
    return _EXIT_PASSING


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="edge_ci_gate",
        description="CI-гейт активации рёбер: протокол проверок draft-рёбер реестра",
    )
    parser.add_argument(
        "--edge",
        metavar="EDGE_ID",
        help="проверить одно ребро (по умолчанию — все draft)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="без проб источника и записи ci_report: только статика и контракт",
    )
    args = parser.parse_args(argv)
    try:
        runner = build_edge_ci_gate_from_env(dry_run=args.dry_run)
        reports = runner.run(args.edge)
    except (EdgeCiGateError, EdgeCiProbeError, ValueError) as exc:
        print(f"edge-ci-gate не выполнен: {exc}", file=sys.stderr)
        return _EXIT_ERROR
    payload = [report.as_json() for report in reports]
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return _exit_code(reports, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
