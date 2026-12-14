# Mini-eval HW-05

Регрессионный набор из 12 бизнес-вопросов разной сложности для FSM-контура
(`python -m apps.cli --fsm`). Фиксирует качество ответов после экспериментов
S99041 (однотабличные планы, обязательные таблицы пути, `having`, контекст
ретраев) и позволяет повторять замер одной командой.

## Состав

- [mini-eval.json](mini-eval.json) — датасет: `id`, `role`, `question`,
  `expected_outcome`, `clarify_answers`, `sql_required` / `sql_forbidden`,
  `answer_patterns`, `ground_truth`.
- `src/apps/mini_eval.py` — раннер и скорер: запускает каждый кейс отдельным
  процессом CLI, подаёт сценарные ответы на уточнения через stdin, разбирает
  stdout (исход, маршрут, ответ, SQL, стоимость) и пишет отчёты.
- `src/tests/unit/test_mini_eval.py` — юнит-тесты парсера/нормализации/скоринга.
- Отчёты по умолчанию: `.harness/eval/mini-eval/report.json` и `report.md`,
  сырые stdout/stderr — `.harness/eval/mini-eval/raw/` (gitignored).

## Запуск

```bash
make mini-eval                      # все 12 кейсов
make mini-eval ARGS="--only q1,q10" # выборочно
```

Токены ролей `u_logist`, `u_hr`, `u_analyst` читаются из `AGENT_DEV_TOKENS`
(окружение или `.env.local`), в отчёты и логи не попадают. Нужны поднятая
инфраструктура и миграции (`make infra-up`, `make infra-migrate`), живой
LLM-шлюз из `.env`.

## Критерии прохождения

- `expected_outcome` совпадает с `Исход:` CLI (`done` для q1–q10, q12;
  `clarification` для q11 — у `u_hr` нет прав на `orders`, SQL запрещён).
- Для `done` присутствует выполненный SQL; для q11 SQL отсутствует.
- Ответ содержит эталонные факты: regex-паттерны из `answer_patterns`
  (числа нормализуются — пробелы между разрядами склеиваются, `26 299` → `26299`).
- Уточнения считаются легитимной частью диалога: `clarify_answers` подаются
  в stdin, поэтому проверяется способность довести вопрос до ответа после
  уточнения, а не штраф за сам уточняющий вопрос.

## Последний прогон

2026-12-14, ветка `harness/exp-ddl-context`, облачный шлюз из `.env`:

- **12/12 (100%)**; стоимость 1.0133 руб.; длительность 173.9 с.
- q1–q10 и q12 — `done` с верными эталонами (включая q6 с именами товаров,
  q8 без fanout, q10 с `HAVING`), q11 (`u_hr`) — `clarification` без SQL.
- Сырые отчёты: `.harness/eval/mini-eval/report.json`, `report.md`, `raw/`.
