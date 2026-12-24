"""Индексация знаний в pgvector — точка запуска `make index-knowledge`.

Офлайн-операция куратора (S06 Task 6; feat-006/feat-021; hw-plan §3): собирает
4 канонических типа документов (ADR-003 §4, автонаполнение запрещено) + шумовой
корпус-дистрактор (S26 Task 4, D-026 — генератор с фиксированным сидом,
`noise:`-неймспейс), эмбеддирует (EMBEDDING_MODEL, вектор 1024) и пишет в
agent_knowledge ОДНОЙ replace-транзакцией (ruling N1 ARCH-GATE S26 / BL-009 M3).
Запись — под сервисным POSTGRES_DSN (ruling W1 ARCH-GATE S06: runtime-роли писать
не могут), поиск агента — под agent_planner.

Сборка документов — `composition.knowledge_docs`, цикл эмбеддинга/записи —
`composition.refresh_steps.run_index_knowledge` (S11028: общий шаг для CLI и
refresh-job `agent-api`); здесь — только тонкая обёртка с прежним выводом.

Список бизнес-таблиц — SoT каталог `agent_data_sources` (ADR-011; BL-009 M1):
новая таблица попадает в DDL-доки добавлением строки в каталог + CREATE TABLE
в миграцию, без правки кода. Повторный запуск обновляет содержимое и векторы;
после правки glossary.md/few_shot.md/миграций просто перезапустить.
"""

import sys

from text_to_sql_agent.composition.refresh_steps import run_index_knowledge


def main() -> int:
    report = run_index_knowledge()
    print(f"Проиндексировано {report.written} документов (модель {report.model}):")
    for kind, count in report.counts.items():
        if count:
            print(f"  {kind}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
