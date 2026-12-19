# BL-100 — S11001 review minors: split-инфраструктура

- **Статус:** закрыт (2026-12-19)
- **Дата:** 2026-12-18
- **Сессия-источник:** S11001 (ревью `code-reviewer`, диапазон `0a14462..db7a37a`)
- **Приоритет:** P3

## Что обнаружено

Minor-находки ревью S11001 (Important — дубли ключей `.env.example` — исправлен
до закрытия сессии):

1. `src/tests/conftest.py` `postgres_available` проверяет только `127.0.0.1:5432`
   (control); split-тесты ходят и на business `5433` — при погашенном business
   тесты упадут коннектом вместо skip. Нужна проба второго endpoint (после
   появления роли/схемы business в S11002).
2. `Settings._dsn_endpoint` сравнивает host строково (`lower()`/strip):
   `localhost` и `127.0.0.1` считаются разными плоскостями. Нужна нормализация
   loopback-алиасов либо явная фиксация строкового сравнения в каноне.
3. `Makefile` `infra-up` подставляет `POSTGRES_USER/DB` и `BUSINESS_POSTGRES_*`
   из shell, а не из `.env`; при кастомных значениях в `.env` `pg_isready`
   выполняет пробу с дефолтами. Брать значения из `docker compose config` или
   не параметризовать вручную.

## Почему вне скоупа S11001

Minor-находки не влияют на корректность/безопасность split-карты и не блокируют
приёмку S11001; п. 1 естественно закрывается в S11002 вместе с ролями/схемой
business.

## Критерий закрытия

Пункты 1–3 закрыты или явно отклонены решением владельца; тесты/skip-поведение
не маскируют недоступную бизнес-инфру.

## Закрытие (заполняется при закрытии)

2026-12-19, волна `harness/backlog-minors-100-104-106`:
- п.1 — выполнен в S11002 (`business_available` в `src/tests/conftest.py` проверяет business-endpoint и скипает без инфры);
- п.2 — `Settings._dsn_endpoint` нормализует loopback-алиасы (`localhost`/`127.0.0.1`/`::1` → канон `loopback`), split-валидация не различает их как разные плоскости и не пропускает один кластер между плоскостями; тесты `test_loopback_aliases_normalized_within_plane`, `test_loopback_aliases_do_not_hide_same_cluster_between_planes` (`test_split_settings.py`);
- п.3 — `Makefile` `infra-up` выполняет `pg_isready` через `sh -c` в контейнере, беря `POSTGRES_USER/DB` и `BUSINESS_POSTGRES_*` из окружения контейнера (compose/.env), без shell-дефолтов Makefile; pin в `test_compose_split.py::test_makefile_infra_up_checks_both_postgres`.
