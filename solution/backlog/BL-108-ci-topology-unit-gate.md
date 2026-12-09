# BL-108 — Unit-гейт CI-топологии: удаление `DB_TOPOLOGY=split` из шага `init.sh` пройдёт зелёным

- **Статус:** закрыт (2026-12-09, S87: unit-гейт `test_ci_init_step_requests_split_topology_explicitly`; попутно — ci.yml был невалидным YAML)
- **Дата:** 2026-12-09
- **Сессия-источник:** S86 (scoped re-review, остаточный Minor)
- **Приоритет:** P2
- **Назначение:** следующая правка `.github/workflows/ci.yml`/`conftest.py`

## Что обнаружено

R3 (ADR-013 §4a.12) требует, чтобы CI-прогон `bash init.sh` шёл при **явном**
`DB_TOPOLOGY=split` (строгий режим conftest: недоступная БД — FAIL, а не skip).
Сейчас это держится только строкой `env: DB_TOPOLOGY: split` в ci.yml: unit-гейта
на неё нет. Удаление строки не уронит `make check` — CI станет зелёным со ~13
скипнутыми БД-тестами (fail-open ровно в том месте, которое R3 закрывал).

`test_compose_split.py` покрывает compose-fallback и `.env.example`, но не YAML
workflow.

## Что сделать

1. Unit-тест (yaml-парсинг `.github/workflows/ci.yml`): шаг с `run: bash init.sh`
   обязан иметь `env.DB_TOPOLOGY == "split"`; тест падает на текущем ci.yml без строки.
2. Опционально: аналогичный assert для single-шага (`check-topologies-single`
   выставляет переменную внутри скрипта — проверять не нужно, только зафиксировать
   комментарием).
3. Прогнать `./init.sh`; bite-проверка: без `env`-строки тест красный.

## Evidence S86

- Первое ревью S86 — Important I4; фикс `c992516`; scoped re-review — остаточный Minor.

## Закрытие

S87: тест `test_ci_init_step_requests_split_topology_explicitly`
(`src/tests/unit/test_compose_split.py`) парсит `.github/workflows/ci.yml` и требует
`env.DB_TOPOLOGY == "split"` у единственного шага `bash init.sh`. Bite проверен дважды:
без `env`-строки тест красный, после возврата — зелёный.

Побочная находка: yaml-парсинг выявил, что workflow был **невалидным YAML** —
`name: Start infrastructure (split default: control + business PG)` (строка 79)
содержал `: ` внутри незакавыченного скаляра; GitHub Actions отклонил бы файл целиком,
и гейт R3 не работал бы даже формально. Имя шага закавычено тем же коммитом.
