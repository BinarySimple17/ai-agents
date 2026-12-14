"""Права пользователя для CLI/plan_joins_demo (S99105) — чистый разбор настроек.

БД не нужна: `parse_permission_rows` отделён от чтения, чтобы правило
`agent_permissions.columns` (CSV, миграция 0001) проверялось на фейках.
"""

from apps._permissions import parse_permission_rows


def test_parse_permission_rows_csv_and_duplicate_tables() -> None:
    rows = [
        {"table_name": "customers", "columns": "customer_id, country"},
        {"table_name": "orders", "columns": "*"},
        {"table_name": "customers", "columns": "created_at"},
    ]
    assert parse_permission_rows(rows) == {
        "customers": ["customer_id", "country", "created_at"],
        "orders": ["*"],
    }


def test_parse_permission_rows_empty_and_blank_columns() -> None:
    assert parse_permission_rows([]) == {}
    assert parse_permission_rows([{"table_name": "orders", "columns": ""}]) == {"orders": []}
