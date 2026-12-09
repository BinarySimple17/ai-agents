"""CI-гейт активации рёбер и evidence очереди FK-кандидатов (S83/S90).

Запуск: `make edge-ci-gate [EDGE=<edge_id>]` (без EDGE — все `draft`) или
`make edge-ci-gate FK_CANDIDATES=1` (режим `--fk-candidates`, S90/BL-105).
Гейт — детерминированный код, LLM не вызывается; пробы идут read-only на
источнике под ролью `agent_ci_probe` (ADR-013 §4a.9). **Статус ребра и
кандидата не меняется**: запись — только `ci_report` / append-only evidence;
активация `draft → active` — S84 (владелец/`registry_writer`), решение по
кандидату — владелец очереди.

Отчёт — JSON в stdout. Ребро — контракт `ci_report` v1 (R5): `verdict`,
`checks[]` фиксированного порядка, `snapshot_revision`, `edge_version`,
счётчики `cost`, `errors[]` без текста исключений. Кандидаты — контракт
`fk_candidate_evidence` v1 (R3): evidence + ranking, без значений ключей.
PII/строк данных и DSN в выводе нет.

Коды выхода (R7/R5): рёбра — 0 все `passing`, 1 есть `failing`, 2 есть `error`
или сбой тулзы; `--dry-run` — без проб/записи, код 0. Кандидаты — 0 (включая
`failing`: опровергнутый кандидат — нормальный исход) и 2 (error/сбой);
`--dry-run` в режиме кандидатов не поддерживается.
"""

import argparse
import json
import sys

from text_to_sql_agent.composition.edge_ci import (
    EdgeCiGateError,
    EdgeCiProbeError,
    build_edge_ci_gate_from_env,
    build_fk_candidate_runner_from_env,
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
    parser.add_argument(
        "--fk-candidates",
        action="store_true",
        help="режим очереди FK-кандидатов: пробы и append-only evidence, "
        "решение владельца не меняется",
    )
    args = parser.parse_args(argv)
    if args.fk_candidates and args.edge:
        parser.error("--edge и --fk-candidates взаимоисключающие")
    if args.fk_candidates and args.dry_run:
        parser.error("--dry-run не поддерживается в режиме --fk-candidates")
    try:
        if args.fk_candidates:
            candidate_report = build_fk_candidate_runner_from_env().run()
        else:
            runner = build_edge_ci_gate_from_env(dry_run=args.dry_run)
            reports = runner.run(args.edge)
    except (EdgeCiGateError, EdgeCiProbeError, ValueError) as exc:
        print(f"edge-ci-gate не выполнен: {exc}", file=sys.stderr)
        return _EXIT_ERROR
    if args.fk_candidates:
        print(json.dumps(candidate_report.as_json(), ensure_ascii=False, indent=2, sort_keys=True))
        return _EXIT_ERROR if candidate_report.verdict is Verdict.ERROR else _EXIT_PASSING
    payload = [report.as_json() for report in reports]
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return _exit_code(reports, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
