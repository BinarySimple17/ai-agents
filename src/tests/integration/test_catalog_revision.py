"""Интеграционные тесты ревизии каталога A′ (S70/BL-067 0.4) — живая БД.

`PgCatalogRevision` считается под ролью каталога (`agent_planner`) в схеме мира
из Settings; GRANT-дрейф обязан менять хэш (R5: пин режима видимости —
information_schema фильтруется привилегиями, pg_catalog — нет). Скипаются без
инфры с понятной причиной (conftest).
"""

import os

import psycopg
import pytest

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


def _required_dsn(env_var: str) -> str:
    """Обязательный канал карты DSN: отсутствие — fail, не skip (canon-check S72 R4)."""
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.fail(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


@pytest.fixture(scope="session")
def planner_dsn(postgres_available) -> str:
    # Канал скоупа (control): agent_data_sources — тот же, что у PgPermissionStore.
    # S72/BL-067 1.1: явный DSN канала вместо подстановки роли.
    return _required_dsn("AGENT_PLANNER_DSN")


@pytest.fixture(scope="session")
def catalog_dsn(postgres_available) -> str:
    """Канал колонок (S75/R1): пусто в single → planner (co-located)."""
    return os.getenv("AGENT_CATALOG_DSN") or _required_dsn("AGENT_PLANNER_DSN")


@pytest.fixture(scope="function")
def catalog_admin_conn(postgres_available, topology):
    """Владелец схемы той БД, где живут бизнес-таблицы (split — business-PG)."""
    if topology == "split":
        dsn = _required_dsn("BUSINESS_POSTGRES_DSN")
    else:
        dsn = _dsn("POSTGRES_DSN")
    with psycopg.connect(dsn) as conn:
        yield conn


class TestCatalogRevisionIntegration:
    def test_revision_is_stable_hex(self, planner_dsn, catalog_dsn) -> None:
        store = PgCatalogRevision(planner_dsn, catalog_dsn=catalog_dsn)
        first = store.revision()
        assert len(first) == 32 and all(ch in "0123456789abcdef" for ch in first)
        # Порядок агрегата детерминирован — повторная проба даёт тот же хэш
        assert store.revision() == first

    def test_empty_world_schema_is_defect(self, planner_dsn, catalog_dsn) -> None:
        # 0 строк в скоупе — RightsUnavailableError (S00-8), не md5('')
        store = PgCatalogRevision(
            planner_dsn, catalog_dsn=catalog_dsn, world_schema="no_such_world_schema"
        )
        with pytest.raises(RightsUnavailableError, match="дефект стыка"):
            store.revision()

    def test_grant_revoke_changes_revision(
        self, planner_dsn, catalog_dsn, catalog_admin_conn
    ) -> None:
        # Тест-лист A′ (R5): GRANT отозван → ревизия изменилась. На адаптере,
        # читающем pg_catalog, хэш НЕ изменился бы (тихий stale) — тест кусает.
        # В split грант живёт на business-PG: режем владельцем этой БД (S75/R1).
        store = PgCatalogRevision(planner_dsn, catalog_dsn=catalog_dsn)
        before = store.revision()
        try:
            with catalog_admin_conn.cursor() as cur:
                cur.execute("REVOKE SELECT ON campaigns FROM agent_planner")
            catalog_admin_conn.commit()
            after = store.revision()
        finally:
            with catalog_admin_conn.cursor() as cur:
                cur.execute("GRANT SELECT ON campaigns TO agent_planner")
            catalog_admin_conn.commit()
        assert after != before
