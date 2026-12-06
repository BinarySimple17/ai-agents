"""Интеграционные тесты resolve_access (feat-005, S05): права из таблиц настроек.

Сиды 0003: u_logist (logistics_viewer — 5 таблиц '*'), u_analyst (analyst —
orders/order_items/products), u_hr (hr_viewer — employees/bonuses). Чтение —
PgPermissionStore под agent_planner (SELECT-гранты 0002, ruling R1 ARCH-GATE
S05); правки настроек — admin-канал POSTGRES_DSN (прецедент test_infra_schema):
bump-триггеры инкрементируют счётчики → сервис перечитывает права на следующий
запрос (behavior feat-005). FSM — через собранный Container (Task 4): known →
done с картой прав в state; unknown/без identity → rejected БЕЗ единого
LLM-вызова. Скипаются без инфры с понятной причиной (conftest).
"""

import os
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.ports.permission_store import DEFAULT_DS_ID
from text_to_sql_agent.application.services.resolve_access_service import ResolveAccessService
from text_to_sql_agent.application.services.stub_nodes import initial_state
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.persistence.dev_token_auth import DevTokenAuth
from text_to_sql_agent.infrastructure.persistence.pg_columns_catalog import PgColumnsCatalog
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore

_DEMO_TOKENS = "u_analyst:dev-analyst-token,u_logist:dev-logist-token"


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
    # Канал чтения прав — agent_planner (миграция 0002:80-83; ruling R1 S05).
    # S72/BL-067 1.1: явный DSN канала — подстановка роли из POSTGRES_DSN не собирается.
    return _required_dsn("AGENT_PLANNER_DSN")


@pytest.fixture(scope="session")
def catalog_dsn(postgres_available) -> str:
    """Канал колонок (S75/R1): пусто в single → planner (co-located)."""
    return os.getenv("AGENT_CATALOG_DSN") or _required_dsn("AGENT_PLANNER_DSN")


@pytest.fixture(scope="function")
def admin_conn(postgres_available):
    # Канал правок настроек (bump-триггеры срабатывают любой роли с грантом)
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        yield conn


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key=SecretStr("sk-test"),
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        budget_per_request_rub=2.0,
        model_cheap_price_in=0,
        model_cheap_price_out=0,
        model_mid_price_in=0,
        model_mid_price_out=0,
        model_strong_price_in=0,
        model_strong_price_out=0,
        embedding_model="embed-1",
        postgres_dsn=SecretStr(_dsn("POSTGRES_DSN")),
        agent_ro_dsn=SecretStr(_dsn("AGENT_RO_DSN")),
        agent_planner_dsn=SecretStr(_required_dsn("AGENT_PLANNER_DSN")),
        # R1 S75: в split обязателен; в single пусто → fallback planner.
        agent_catalog_dsn=SecretStr(os.getenv("AGENT_CATALOG_DSN", "")),
        agent_trace_dsn=SecretStr(_dsn("AGENT_TRACE_DSN")),
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("neo4j-dev-password"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr(os.getenv("AGENT_PLANNER_PASSWORD", "agent_planner")),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        trace_jsonl_path=tmp_path / "trace-integration.jsonl",
        trace_db_enabled=False,  # S49: писатель не предмет теста — без строк в append-only
        agent_dev_tokens=_DEMO_TOKENS,
    )


class TestDevTokenAuthIntegration:
    def test_demo_tokens_verify_to_seeded_users(self, tmp_path) -> None:
        auth = DevTokenAuth(_settings(tmp_path).dev_token_map)
        assert auth.verify("dev-analyst-token") == "u_analyst"
        assert auth.verify("dev-logist-token") == "u_logist"
        with pytest.raises(AuthenticationError, match="fail-closed"):
            auth.verify("dev-hr-token")  # u_hr не в демо-списке этой сборки


class TestPermissionStoreIntegration:
    def test_fetch_rights_known_users_by_seeds_0003(self, planner_dsn) -> None:
        store = PgPermissionStore(planner_dsn)
        analyst = store.fetch_rights("u_analyst")
        assert analyst.user_known is True
        assert analyst.roles == ("analyst",)
        assert analyst.tables == {"orders": ("*",), "order_items": ("*",), "products": ("*",)}
        logist = store.fetch_rights("u_logist")
        assert logist.roles == ("logistics_viewer",)
        assert set(logist.tables) == {"customers", "orders", "order_items", "campaigns", "products"}
        assert all(cols == ("*",) for cols in logist.tables.values())

    def test_fetch_rights_unknown_user_not_known(self, planner_dsn) -> None:
        store = PgPermissionStore(planner_dsn)
        rights = store.fetch_rights("integration-ghost")
        assert rights.user_known is False
        assert rights.tables == {}

    def test_versions_carry_both_counters(self, planner_dsn) -> None:
        versions = PgPermissionStore(planner_dsn).settings_versions()
        assert set(versions) == {"permissions", "user_roles"}  # ruling R3: ОБА счётчика

    def test_columns_catalog_covers_world_catalog(self, planner_dsn, catalog_dsn) -> None:
        # Инвариант R1 S33: columns_catalog покрывает весь data_catalog()
        # НЕПУСТО — GRANT-дрейф (таблица в мире без GRANT SELECT планировщику)
        # иначе молча превращался бы в hallucination-цикл ретраев ('*' + пустой
        # каталог колонок); дрейф ловится здесь, на стыке. S71: интроспекция —
        # отдельный порт/адаптер, мир — из PermissionStore.
        store = PgPermissionStore(planner_dsn)
        columns = PgColumnsCatalog(catalog_dsn)
        world = store.data_catalog()
        assert world  # мир не пуст по определению (миграции 0002/0003)
        catalog = columns.columns_catalog(frozenset(world))
        assert set(catalog) == set(world)
        assert all(cols for cols in catalog.values())

    def test_columns_catalog_known_columns_lowercased(self, catalog_dsn) -> None:
        # Сравнение валидатора — нижний регистр IR; seed 0003 создаёт orders.order_id
        catalog = PgColumnsCatalog(catalog_dsn).columns_catalog(frozenset({"orders"}))
        assert "order_id" in catalog["orders"]

    def test_columns_catalog_empty_tables_no_connection(self, catalog_dsn) -> None:
        # Нет '*'-прав — интроспекция не нужна: пустой результат без соединения
        assert PgColumnsCatalog(catalog_dsn).columns_catalog(frozenset()) == {}

    def test_columns_catalog_grant_drift_table_missing(self, catalog_dsn, admin_conn) -> None:
        # R1 S33: таблица в мире/правах, но без GRANT SELECT планировщику —
        # отсутствует в columns_catalog (дефект стыка решает вызывающий), не
        # «пустая таблица»
        catalog_adapter = PgColumnsCatalog(catalog_dsn)
        try:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_data_sources (table_name, ds_id, protocol) "
                    "VALUES ('integration_ghost_tbl', %s, 'sql') "
                    "ON CONFLICT (table_name) DO NOTHING",
                    (DEFAULT_DS_ID,),
                )
            admin_conn.commit()
            catalog = catalog_adapter.columns_catalog(
                frozenset({"integration_ghost_tbl", "orders"})
            )
            assert "orders" in catalog and catalog["orders"]
            assert "integration_ghost_tbl" not in catalog
        finally:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM agent_data_sources WHERE table_name = 'integration_ghost_tbl'"
                )
            admin_conn.commit()

    def test_data_catalog_has_seeded_seven_tables(self, planner_dsn) -> None:
        # S71/0.2: поведение на стенде не изменилось — сид 0003 (ds_id='pg')
        world = PgPermissionStore(planner_dsn).data_catalog()
        assert world == frozenset(
            {
                "customers",
                "campaigns",
                "orders",
                "order_items",
                "products",
                "employees",
                "bonuses",
            }
        )

    def test_data_catalog_filters_foreign_ds_id(self, planner_dsn, admin_conn) -> None:
        # S71/0.2 (canon-check findings): строка чужого источника не входит в мир
        # агента — удаление WHERE ds_id делает этот тест красным (регресс-пин).
        store = PgPermissionStore(planner_dsn)
        foreign_table = "integration_foreign_ds_tbl"
        try:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_data_sources (table_name, ds_id, protocol) "
                    "VALUES (%s, 'sap', 'spec') ON CONFLICT (table_name) DO NOTHING",
                    (foreign_table,),
                )
            admin_conn.commit()
            assert foreign_table not in store.data_catalog()
            assert foreign_table not in store.data_catalog(DEFAULT_DS_ID)
        finally:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM agent_data_sources WHERE table_name = %s", (foreign_table,)
                )
            admin_conn.commit()


class TestRightsFreshness:
    """Правка строк настроек действует со следующего запроса (behavior feat-005)."""

    def test_permission_edit_invalidates_cache(self, planner_dsn, admin_conn) -> None:
        store = PgPermissionStore(planner_dsn)
        service = ResolveAccessService(store)
        before = service.resolve("u_logist")
        assert "employees" not in before.tables
        try:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_permissions (role, table_name, columns, updated_by) "
                    "VALUES ('logistics_viewer', 'employees', '*', 'integration') "
                    "ON CONFLICT (role, schema_name, table_name) DO NOTHING"
                )
            admin_conn.commit()
            after = service.resolve("u_logist")  # bump 'permissions' → перечитывание
            assert "employees" in after.tables
        finally:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM agent_permissions "
                    "WHERE role = 'logistics_viewer' AND table_name = 'employees' "
                    "AND updated_by = 'integration'"
                )
            admin_conn.commit()

    def test_role_grant_invalidates_cache(self, planner_dsn, admin_conn) -> None:
        # Выдача роли инкрементирует 'user_roles' (ruling R3: кэш по одному
        # счётчику пропустил бы revoke/выдачу роли)
        store = PgPermissionStore(planner_dsn)
        service = ResolveAccessService(store)
        before = service.resolve("integration-ghost")
        assert before.user_known is False
        try:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_user_roles (user_id, role) "
                    "VALUES ('integration-ghost', 'analyst') "
                    "ON CONFLICT (user_id, role) DO NOTHING"
                )
            admin_conn.commit()
            after = service.resolve("integration-ghost")
            assert after.user_known is True
            assert after.tables == {"orders": ("*",), "order_items": ("*",), "products": ("*",)}
        finally:
            with admin_conn.cursor() as cur:
                cur.execute("DELETE FROM agent_user_roles WHERE user_id = 'integration-ghost'")
            admin_conn.commit()

    def test_role_revoke_invalidates_cache(self, planner_dsn, admin_conn) -> None:
        # Отзыв роли — опасное направление (стейл-ПОВЫШЕННЫЕ права, ревью S05
        # Minor-8): DELETE в agent_user_roles инкрементирует 'user_roles' →
        # следующий запрос перечитывает права и теряет выданные таблицы
        store = PgPermissionStore(planner_dsn)
        service = ResolveAccessService(store)
        try:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_user_roles (user_id, role) "
                    "VALUES ('integration-ghost', 'analyst') "
                    "ON CONFLICT (user_id, role) DO NOTHING"
                )
            admin_conn.commit()
            granted = service.resolve("integration-ghost")
            assert granted.user_known is True
            assert "orders" in granted.tables
            with admin_conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM agent_user_roles "
                    "WHERE user_id = 'integration-ghost' AND role = 'analyst'"
                )
            admin_conn.commit()
            revoked = service.resolve("integration-ghost")
            assert revoked.user_known is False
            assert revoked.tables == {}
        finally:
            with admin_conn.cursor() as cur:
                cur.execute("DELETE FROM agent_user_roles WHERE user_id = 'integration-ghost'")
            admin_conn.commit()

    def test_non_public_schema_rows_deny_by_default(self, planner_dsn, admin_conn) -> None:
        # Defense-in-depth M3 (re-review Minor-1): строка прав непубличной схемы
        # не попадает в карту — мир агента это public (SQL фильтрует schema_name;
        # удаление фильтра расширило бы чужую таблицу в ключ публичной)
        store = PgPermissionStore(planner_dsn)
        service = ResolveAccessService(store)
        try:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_permissions "
                    "(role, schema_name, table_name, columns, updated_by) "
                    "VALUES ('logistics_viewer', 'reporting', 'secrets', '*', 'integration') "
                    "ON CONFLICT (role, schema_name, table_name) DO NOTHING"
                )
            admin_conn.commit()
            rights = service.resolve("u_logist")
            assert "secrets" not in rights.tables
        finally:
            with admin_conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM agent_permissions "
                    "WHERE role = 'logistics_viewer' AND schema_name = 'reporting' "
                    "AND table_name = 'secrets' AND updated_by = 'integration'"
                )
            admin_conn.commit()


class _ScriptedClarify:
    """Сессия S05 тестирует resolve_access, не clarify (S08): вердикт — мок (S00-7)."""

    def clarify(self, question: str, *, ctx: object, permissions: object) -> object:
        from text_to_sql_agent.application.services.clarify_service import (
            ClarifyOutcome,
            ClarifyResult,
        )

        return ClarifyResult(outcome=ClarifyOutcome.UNAMBIGUOUS)


class _ScriptedPlanJoins:
    """S10 подключила планер к FSM: прогон тестов resolve_access идёт мимо LLM-ног
    (S00-7) — PLAN-исход с планом из активных рёбер сидов (orders ↔ order_items)."""

    def plan(
        self, question: str, *, ctx: object, permissions: object, retry_context: object = None
    ) -> object:
        from text_to_sql_agent.application.services.plan_joins_service import (
            PlanJoinsResult,
            PlanOutcome,
        )
        from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge

        return PlanJoinsResult(
            outcome=PlanOutcome.PLAN,
            plan=JoinPlan(
                tables=["orders", "order_items"],
                edges=[
                    JoinPlanEdge(
                        rel_id="e_orders_items",
                        from_table="orders",
                        to_table="order_items",
                        from_columns=("order_id",),
                        to_columns=("order_id",),
                        join_type="inner",
                    )
                ],
                graph_version=1,
            ),
        )


class _ScriptedGenerateSql:
    """Генератор — мок (S00-7): SQL достаточен, чтобы happy path дошёл до done.
    S11: SQL соответствует скелету плана — реальный валидатор сверяет структуру
    (однотабличный SELECT дал бы hallucination-маршрут вместо done)."""

    def generate(self, **kwargs: object) -> object:
        from text_to_sql_agent.application.services.generate_sql_service import (
            GenerateSqlOutcome,
            GenerateSqlResult,
        )

        return GenerateSqlResult(
            outcome=GenerateSqlOutcome.SQL,
            sql=(
                "SELECT count(*) FROM orders o INNER JOIN order_items i ON o.order_id = i.order_id"
            ),
        )


class TestFSMThroughContainer:
    """Task 4: FSM-путь жив — тест через собранный Container, не напрямую сервис."""

    @pytest.fixture()
    def container(self, tmp_path, postgres_available):
        # clarify/plan_joins/generate_sql — скриптовые сервисы (реальные узлы
        # зовут LLM; здесь проверяется resolve_access); checkpointer — MemorySaver
        # (живой Valkey — test_clarify_resume)
        from langgraph.checkpoint.memory import MemorySaver

        return build_container(
            _settings(tmp_path),
            checkpointer=MemorySaver(),
            clarify_service=_ScriptedClarify(),  # type: ignore[arg-type]
            plan_joins_service=_ScriptedPlanJoins(),  # type: ignore[arg-type]
            generate_sql_service=_ScriptedGenerateSql(),  # type: ignore[arg-type]
        )

    def test_known_user_done_with_permissions_in_state(self, container) -> None:
        state = initial_state("Сколько заказов у клиентов из РФ?", user_id="u_analyst")
        result = container.fsm_runner.run(state)
        assert result["outcome"] == "done"
        assert result["permissions"] == {
            "orders": ["*"],
            "order_items": ["*"],
            "products": ["*"],
        }
        assert result["visited_nodes"][0] == "resolve_access"

    def test_unknown_user_rejected_without_llm_calls(self, container) -> None:
        # Fail-closed (ruling R6) + behavior feat-005: rejected ДО первого
        # LLM-узла — ни одного вызова шлюза
        state = initial_state("Сколько заказов?", user_id="integration-ghost")
        result = container.fsm_runner.run(state)
        assert result["outcome"] == "rejected"
        assert result["budget_used"]["llm_calls"] == 0
        assert result["error"]["class"] == "unknown_user"

    def test_missing_identity_rejected_without_llm_calls(self, container) -> None:
        # Сырой user_id не проходит (R4): identity в state не пришла — rejected
        state = initial_state("Сколько заказов?")
        result = container.fsm_runner.run(state)
        assert result["outcome"] == "rejected"
        assert result["budget_used"]["llm_calls"] == 0
        assert result["error"]["class"] == "identity_missing"

    def test_auth_verify_roundtrip_into_fsm(self, container) -> None:
        # Полный контур R4: токен → verify → user_id → FSM → done с правами
        user_id = container.auth_provider.verify("dev-analyst-token")
        assert user_id == "u_analyst"
        result = container.fsm_runner.run(initial_state("Сколько заказов?", user_id=user_id))
        assert result["outcome"] == "done"
        assert result["permissions"]
