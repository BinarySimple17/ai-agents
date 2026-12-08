"""Активация ребра реестра `draft → active` (S84/BL-067 3.2–3.3).

Запуск: `make activate-edge EDGE=<edge_id>` (или `python -m apps.activate_edge
--edge …`). Операторская команда под ролью `registry_writer` — канал записи
владельца реестра, не runtime-путь ответа (ADR-013 §4a.10, R1/R5).

Порядок: свежесть источника S82 (composition) → SECURITY DEFINER функция
`agent_activate_edge(edge_id)` (`ctrl_0007`): ребро `draft`, `ci_report` v1 с
`verdict=passing`, `edge_version` = версии ребра, `snapshot_revision` = текущей
ревизии снимка, `join_operator='='`. Версия при активации не меняется,
проставляется `reviewed_at`.

Коды выхода: 0 — активировано; 1 — отказ гейта/свежести (ребро не изменено);
2 — сбой инструмента (канал/роль/конфигурация). Отказ печатает машинный код
причины, не SQL-текст БД и не DSN.
"""

import argparse
import json
import sys

from text_to_sql_agent.composition.edge_ci import (
    EdgeActivationError,
    EdgeActivationRefused,
    EdgeCiGateError,
    build_edge_activator_from_env,
)

_EXIT_ACTIVATED = 0
_EXIT_REFUSED = 1
_EXIT_ERROR = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="activate_edge",
        description="Активация draft-ребра реестра по passing-отчёту CI-гейта",
    )
    parser.add_argument(
        "--edge",
        metavar="EDGE_ID",
        required=True,
        help="идентификатор draft-ребра реестра",
    )
    args = parser.parse_args(argv)
    try:
        record = build_edge_activator_from_env().activate(args.edge)
    except EdgeActivationRefused as exc:
        print(f"активация отклонена: {exc.code}", file=sys.stderr)
        return _EXIT_REFUSED
    except (EdgeActivationError, EdgeCiGateError, ValueError) as exc:
        print(f"активация не выполнена: {exc}", file=sys.stderr)
        return _EXIT_ERROR
    print(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True))
    return _EXIT_ACTIVATED


if __name__ == "__main__":
    sys.exit(main())
