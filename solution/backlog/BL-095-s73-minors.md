# BL-095 — Minor ревью S73: полнота parity-снимка и хвосты тестов двух историй Alembic

- **Статус:** открыт
- **Дата:** 2026-12-06
- **Сессия-источник:** S73 (code-reviewer, scoped re-review — вердикт «Yes», 0C/0I/7M)
- **Приоритет:** P3
- **Назначение:** до 2.6 (первая пост-baseline миграция бизнес-истории) — пункты 1–2; остальное — при следующей правке тестов миграций (S74/S75)

## Что обнаружено

1. **Parity-снимок не покрывает `auth`-схему и ACL функций/schema.** `_schema_snapshot`
   берёт `information_schema` только по `public`, `role_usage_grants` — только
   `SEQUENCE`, `pg_proc` — без `proacl`. Расхождение owner/состава `auth.auth_users`
   или schema-USAGE не поймается. Дёшево добавить: колонки/owner `auth.auth_users`,
   `role_usage_grants` для `SCHEMA`, `has_function_privilege('agent_ro',
   'pg_catalog.set_config(text,text,boolean)','EXECUTE')` в обеих БД.
2. **Parity-тест сравнивает `migrate()` до head, а не до baseline.** Первая
   легитимная пост-baseline миграция (отзыв грантов планёра — 2.6) сделает fresh-схему
   законно отличной от legacy-цепочки, и тест покраснеет. Либо поднимать БД B только
   до `ctrl_0001_baseline`/`biz_0001_baseline`, либо явно «retire at 2.6».
3. **`_legacy_upgrade(dsn)` игнорирует аргумент** — полагается на monkeypatched
   `POSTGRES_DSN`; сигнатура вводит в заблуждение. Убрать аргумент или принимать
   `monkeypatch` и выставлять env внутри.
4. **Legacy-цепочка в тесте исполняет кластерные `ALTER ROLE … PASSWORD/SET`** для
   6 ролей на каждом прогоне (при совпадении `.env` — no-op). Зафиксировать как
   осознанный side effect в докстринге (или проверять/восстанавливать).
5. **`_DSN_ENV_VARS` продублирован** в `apps/db_migrate.py` и
   `src/migrations/alembic_env.py`; защита — комментарий. Механическая пина дешевле:
   `assert db_migrate._DSN_ENV_VARS == alembic_env._DSN_ENV_VARS` в unit-тесте
   (тестам можно импортировать оба). Формулировку «migrations (не пакет)» уточнить
   (это namespace-пакет; смысл — направление зависимости).
6. **`test_infra_schema::test_alembic_histories_idempotent` избыточен:** цикл по
   двум ini вызывает `migrate()` 4 раза (по вызову на историю внутри каждого);
   достаточно одного `migrate()` + два assert'а. Плюс `migrate()` предпочитает
   `ALEMBIC_DSN` над `POSTGRES_DSN`, а тест читает версию из `POSTGRES_DSN`.
7. **Подсказка при пустой `alembic_version`** («Догон: make infra-migrate-legacy»)
   верна только если legacy-объектов в БД нет; при живых объектах legacy-upgrade
   тоже упадёт — уточнить текст.

## Почему вне скоупа S73

Все пункты — Minor, не блокируют merge (вердикт ревьюера «Yes»); S73 закрывает
архитектурный рубеж (две истории + stamp), и правка тестов после вердикта без
повторного ревью расширила бы контур. Пункты 1–2 обязательны к закрытию **до 2.6**
(первая миграция поверх baseline), остальные — при следующем касании тестов миграций.

## Затронутые файлы

`src/tests/integration/test_migrations_histories.py`, `src/tests/integration/test_infra_schema.py`,
`src/apps/db_migrate.py`, `src/migrations/alembic_env.py`.
