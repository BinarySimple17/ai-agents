"""Integration-тесты политики подавления source-комментариев (S90/BL-101).

Control-таблица `agent_source_suppressions`: читается снимком в той же
транзакции, адресуется по данным источника, default fail-closed; грантов
агентным ролям нет. Строки теста удаляются в teardown.
"""

import os
import uuid

import psycopg
import pytest

from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    PgSourceSnapshotReader,
)

_DIGEST = "a" * 64


def _dsn() -> str:
    return os.environ.get("POSTGRES_DSN", "").strip()


@pytest.fixture()
def admin_conn(postgres_available):
    with psycopg.connect(_dsn()) as conn:
        yield conn


@pytest.fixture()
def suppression_factory(admin_conn):
    created: list[int] = []

    def make(
        *,
        table_name: str = "orders",
        column_name: str | None = None,
        kind: str = "table_comment",
        digest: str = _DIGEST,
    ) -> int:
        row = admin_conn.execute(
            """
            INSERT INTO agent_source_suppressions
                (ds_id, schema_name, table_name, column_name, kind, content_sha256,
                 reason, decided_by)
            VALUES ('pg', 'public', %s, %s, %s, %s, 'test', 'ci')
            RETURNING suppression_id
            """,
            (table_name, column_name, kind, digest),
        ).fetchone()
        admin_conn.commit()
        created.append(int(row[0]))
        return int(row[0])

    yield make
    if created:
        admin_conn.execute(
            "DELETE FROM agent_source_suppressions WHERE suppression_id = ANY(%s)",
            (created,),
        )
        admin_conn.commit()


def test_suppressions_have_no_agent_grants(postgres_available, admin_conn) -> None:
    with admin_conn.cursor() as cur:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            allowed = cur.execute(
                "SELECT has_table_privilege('agent_planner', 'agent_source_suppressions', %s)",
                (privilege,),
            ).fetchone()[0]
            assert allowed is False, (
                f"planner {privilege} на agent_source_suppressions запрещён (S90/R6)"
            )
        agent_ro_grants = cur.execute(
            "SELECT count(*) FROM information_schema.role_table_grants"
            " WHERE grantee = 'agent_ro' AND table_name = 'agent_source_suppressions'"
        ).fetchone()[0]
        assert agent_ro_grants == 0, "политика — control plane, agent_ro грантов не имеет"


def test_snapshot_reader_loads_suppressions(
    postgres_available, admin_conn, suppression_factory
) -> None:
    unique_table = f"orders_{uuid.uuid4().hex[:6]}"
    suppression_factory(table_name=unique_table)
    reader = PgSourceSnapshotReader(_dsn())
    # Скоп — таблица, точно присутствующая в текущем снимке; политика читается
    # по (ds_id, schema_name), а не по списку таблиц.
    snapshot = reader.read_current("pg", "public", ("orders",))
    assert any(item.table_name == unique_table for item in snapshot.suppressions)


def test_table_and_column_suppressions_are_independent(
    postgres_available, admin_conn, suppression_factory
) -> None:
    unique_table = f"orders_{uuid.uuid4().hex[:6]}"
    suppression_factory(table_name=unique_table)
    suppression_factory(table_name=unique_table, column_name="status", kind="column_comment")
    with pytest.raises(psycopg.errors.UniqueViolation):
        with admin_conn.transaction():
            admin_conn.execute(
                "INSERT INTO agent_source_suppressions"
                " (ds_id, schema_name, table_name, kind, content_sha256, reason, decided_by)"
                " VALUES ('pg', 'public', %s, 'table_comment', %s, 'dup', 'ci')",
                (unique_table, "b" * 64),
            )


def test_kind_and_target_must_agree(postgres_available, admin_conn) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        with admin_conn.transaction():
            admin_conn.execute(
                "INSERT INTO agent_source_suppressions"
                " (ds_id, schema_name, table_name, column_name, kind, content_sha256,"
                "  reason, decided_by)"
                " VALUES ('pg', 'public', 'orders', 'status', 'table_comment', %s, 'x', 'ci')",
                (_DIGEST,),
            )
