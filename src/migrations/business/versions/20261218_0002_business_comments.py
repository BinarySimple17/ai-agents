"""Business-ревизия комментариев схемы (S11014, BL-101).

Переносит смысловые пояснения из inline-комментариев baseline в `COMMENT ON`:
табличные описания — из `docs/diagrams/er-data-model.md`, колоночные — из
baseline (`orders.campaign_id`, `employees.salary`). Тексты не содержат имён
других таблиц и внутренних dev-ссылок: описания попадают в DDL-доки знаний и
проходят ACL-guard индексатора. Baseline не редактируется (D-028); downgrade
явно снимает комментарии (`IS NULL`).
"""

from alembic import op

from migrations.sql_safety import sql_string_literal

revision = "biz_0002_comments"
down_revision = "biz_0001_baseline"
branch_labels = None
depends_on = None

# (table, column | None) -> comment; None в column — COMMENT ON TABLE.
_BUSINESS_COMMENTS: dict[tuple[str, str | None], str] = {
    ("customers", None): "Клиенты витрины заказов",
    ("campaigns", None): "Рекламные кампании: каналы ads, email, partner",
    ("products", None): "Каталог товаров",
    ("orders", None): "Заказы клиентов (шапка заказа)",
    ("order_items", None): "Позиции заказов: количество и цена на момент продажи",
    ("employees", None): "Сотрудники (HR-домен)",
    ("bonuses", None): "Премии сотрудников: период и сумма",
    ("orders", "campaign_id"): "NULL — заказ вне кампаний",
    ("employees", "salary"): "PII-колонка: вне прав обычных ролей, кроме hr_viewer",
}


def _comment_sql(table: str, column: str | None, text: str | None) -> str:
    target = f"TABLE {table}" if column is None else f"COLUMN {table}.{column}"
    value = "NULL" if text is None else sql_string_literal(text)
    return f"COMMENT ON {target} IS {value}"


def upgrade() -> None:
    for (table, column), text in _BUSINESS_COMMENTS.items():
        op.execute(_comment_sql(table, column, text))


def downgrade() -> None:
    for table, column in _BUSINESS_COMMENTS:
        op.execute(_comment_sql(table, column, None))
