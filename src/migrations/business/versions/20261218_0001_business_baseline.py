"""Business baseline-ревизия (S11002, ADR-013).

Снимок final-state бизнес-объектов V5: 7 таблиц демо-схемы, детерминированные
демо-данные (0003), RLS final-state 0011 (одна политика `agent_ro_allowed_tables`
на таблицу, fail-closed по `app.user_id`/`app.allowed_tables`), `REVOKE set_config`
(0012). Роль `agent_ro` создаётся здесь (create-if-absent + пароль из
`AGENT_RO_PASSWORD`, fail-fast) до политик; `default_transaction_read_only = on`,
`statement_timeout = '30s'` — рубеж 5 (ADR-005 §4).

Дополнительные роли (включая control-роли/`agent_planner`) в business-истории
не создаются: control и business — разные кластеры, control-роли грантов на
business-объекты не получают. Control-объектов (`agent_*`/`query_trace`) в
business-истории нет по построению.

Роли — кластерные: downgrade снимает только объекты плоскости, роли не удаляет.
"""

import os

from alembic import op

from migrations.sql_safety import dollar_quote, sql_string_literal

revision = "biz_0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

_BUSINESS_ROLES = {"agent_ro": "AGENT_RO_PASSWORD"}

_BUSINESS_DDL_SQL = r"""
-- === Бизнес-схема: витрина заказов + HR-домен (er-data-model) ===
CREATE TABLE customers (
    customer_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    country     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE campaigns (
    campaign_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    channel     text NOT NULL CHECK (channel IN ('ads', 'email', 'partner')),
    started_at  date NOT NULL
);

CREATE TABLE products (
    product_id  integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    category    text NOT NULL,
    price       numeric(12, 2) NOT NULL
);

CREATE TABLE orders (
    order_id    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers (customer_id),
    campaign_id integer REFERENCES campaigns (campaign_id),
    -- NULL = вне кампаний (ловушка INNER JOIN, ADR-006)
    order_date  date NOT NULL,
    status      text NOT NULL CHECK (status IN ('paid', 'shipped', 'cancelled')),
    total       numeric(12, 2) NOT NULL
);

CREATE TABLE order_items (
    order_item_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id      integer NOT NULL REFERENCES orders (order_id),
    product_id    integer NOT NULL REFERENCES products (product_id),
    quantity      integer NOT NULL CHECK (quantity > 0),
    unit_price    numeric(12, 2) NOT NULL
);

CREATE TABLE employees (
    employee_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    department  text NOT NULL CHECK (department IN ('sales', 'logistics', 'hr')),
    salary      numeric(12, 2) NOT NULL
    -- salary: PII-колонка, вне прав кроме hr_viewer (er-data-model)
);

CREATE TABLE bonuses (
    bonus_id    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    employee_id integer NOT NULL REFERENCES employees (employee_id),
    period      text NOT NULL,
    amount      numeric(12, 2) NOT NULL
);
"""

# Whitelist грантов (FIX-007): только SELECT на 7 бизнес-таблиц, без DDL/DML.
_BUSINESS_GRANTS_SQL = r"""
GRANT USAGE ON SCHEMA public TO agent_ro;
GRANT SELECT ON customers, campaigns, orders, order_items, products, employees, bonuses
    TO agent_ro;
"""

_BUSINESS_SEED_SQL = r"""
INSERT INTO customers (name, country, created_at)
SELECT 'Customer ' || g,
       (ARRAY['RU', 'KZ', 'DE', 'BY'])[1 + (g % 4)],
       now() - (g || ' days')::interval
FROM generate_series(1, 20) g;

INSERT INTO campaigns (name, channel, started_at) VALUES
    ('Spring Sale', 'ads', DATE '2026-07-01'),
    ('Back to School', 'email', DATE '2026-08-15'),
    ('Autumn Promo', 'ads', DATE '2026-09-10'),
    ('Partner Week', 'partner', DATE '2026-09-20'),
    ('Black November', 'ads', DATE '2026-11-01'),
    ('Winter Warmup', 'email', DATE '2026-11-10');

INSERT INTO products (name, category, price)
SELECT 'Product ' || g,
       (ARRAY['electronics', 'home', 'sports', 'books'])[1 + (g % 4)],
       (100 + (g * 7 % 900))::numeric(12, 2)
FROM generate_series(1, 30) g;

INSERT INTO orders (customer_id, campaign_id, order_date, status, total)
SELECT 1 + (g % 20),
       CASE WHEN g % 12 = 0 THEN NULL ELSE 1 + (g % 6) END,
       DATE '2026-09-01' + (g % 75),
       (ARRAY['paid', 'shipped', 'cancelled'])[1 + (g % 3)],
       0
FROM generate_series(1, 400) g;

INSERT INTO order_items (order_id, product_id, quantity, unit_price)
SELECT o.order_id,
       1 + ((o.order_id * 2 + k) % 30),
       1 + ((o.order_id + k) % 3),
       (SELECT price FROM products WHERE product_id = 1 + ((o.order_id * 2 + k) % 30))
FROM orders o
CROSS JOIN generate_series(0, 3) k
WHERE k < 1 + (o.order_id % 4);

UPDATE orders o
SET total = agg.item_total
FROM (
    SELECT order_id, SUM(quantity * unit_price) AS item_total
    FROM order_items
    GROUP BY order_id
) agg
WHERE o.order_id = agg.order_id;

INSERT INTO employees (name, department, salary)
SELECT 'Employee ' || g,
       CASE WHEN g <= 5 THEN 'sales' WHEN g <= 9 THEN 'logistics' ELSE 'hr' END,
       (60000 + g * 1500)::numeric(12, 2)
FROM generate_series(1, 12) g;

INSERT INTO bonuses (employee_id, period, amount)
SELECT g, '2026-Q4', (5000 + g * 500)::numeric(12, 2)
FROM generate_series(1, 7) g;
"""

# RLS final state (0011): ровно одна политика на таблицу, fail-closed по GUC.
_RLS_SQL = r"""
ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON customers FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'customers' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));

ALTER TABLE campaigns ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON campaigns FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'campaigns' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));

ALTER TABLE products ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON products FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'products' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));

ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON orders FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'orders' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));

ALTER TABLE order_items ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON order_items FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'order_items' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));

ALTER TABLE employees ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON employees FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'employees' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));

ALTER TABLE bonuses ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_ro_allowed_tables ON bonuses FOR SELECT TO agent_ro
USING (current_setting('app.user_id', true) IS NOT NULL
       AND 'bonuses' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')));
"""

# 0012 в business-истории: agent_ro создан выше — явный отзыв сохраняется.
_REVOKE_SET_CONFIG_SQL = (
    "REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC, agent_ro"
)

_BUSINESS_TABLES = (
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
)


def _sql_literal(value: str) -> str:
    """Экранирование строкового литерала для SQL (пароль из .env)."""
    return sql_string_literal(value)


def _create_role_sql(role: str) -> str:
    """CREATE ROLE if absent + ALTER ROLE ... PASSWORD из env (fail-fast)."""
    env_var = _BUSINESS_ROLES[role]
    password = os.environ.get(env_var)
    if not password:
        raise RuntimeError(
            f"{env_var} не задан — скопируйте .env.example в .env "
            "(fail-fast: пароли ролей только из .env — S00 правило 4)."
        )
    literal = _sql_literal(password)
    body = (
        "BEGIN "
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN "
        f"CREATE ROLE {role} LOGIN PASSWORD {literal} NOSUPERUSER NOINHERIT; "
        f"ELSE ALTER ROLE {role} WITH LOGIN PASSWORD {literal}; "
        "END IF; END;"
    )
    return f"DO {dollar_quote(body)};"


def upgrade() -> None:
    for role in _BUSINESS_ROLES:
        op.execute(_create_role_sql(role))

    # Рубеж 5 (ADR-005 §4): read-only и timeout — настройки роли, идемпотентны.
    op.execute("ALTER ROLE agent_ro SET default_transaction_read_only = on")
    op.execute("ALTER ROLE agent_ro SET statement_timeout = '30s'")

    op.execute(_BUSINESS_DDL_SQL)
    op.execute(_BUSINESS_GRANTS_SQL)
    op.execute(_BUSINESS_SEED_SQL)
    op.execute(_RLS_SQL)
    op.execute(_REVOKE_SET_CONFIG_SQL)


def downgrade() -> None:
    for table in _BUSINESS_TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
