"""Контрольная baseline-ревизия business plane (S73/BL-067 1.3, ADR-013 §4a.2).

Снимок final-state бизнес-объектов legacy-цепочки 0001–0015 (применённые файлы
не правятся — D-028; план §9):

- 0001 — 7 бизнес-таблиц демо-схемы (витрина заказов + HR-домен);
- 0002 — бизнес-гранты: ``agent_ro`` (read-only whitelist) и ``agent_planner``
  (SELECT для скелета/каталога колонок);
- 0003 — демо-данные (детерминированные; ловушки INNER/LEFT JOIN);
- 0004 → 0011 — RLS: final state без промежуточной политики 0004 (ровно одна
  политика ``agent_ro_allowed_tables`` на таблицу — PERMISSIVE складываются
  через ИЛИ, вторая рядом расширила бы доступ);
- 0012 — ``REVOKE set_config`` (роль-хардненинг per-БД; здесь — FROM PUBLIC,
  agent_ro: бизнес-история создаёт эту роль).

Роли — кластерные объекты: create-if-absent (ruling R2). ``agent_planner``
создаётся здесь временно — до 2.6 он нужен каталогу колонок на data plane
(``columns_catalog``); в co-located single роль уже создана control-историей.
Пароли — из ``.env`` (fail-fast: секретов-дефолтов в коде нет — S00 правило 4).

Downgrade снимает только объекты плоскости; роли не удаляются — они общие для
обеих историй одного кластера.
"""

import os

from alembic import op

revision = "biz_0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

# Роль → переменная пароля в .env (business plane).
_BUSINESS_ROLES = {
    "agent_ro": "AGENT_RO_PASSWORD",
    # До 2.6: каталог колонок читается под planner-ролью на data plane (R2/ADR-013 §4a.2).
    "agent_planner": "AGENT_PLANNER_PASSWORD",
}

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

_BUSINESS_GRANTS_SQL = r"""
GRANT USAGE ON SCHEMA public TO agent_ro, agent_planner;

-- Исполнитель: read-only whitelist (read-only — настройка роли, миграция 0002)
GRANT SELECT ON customers, campaigns, orders, order_items, products, employees, bonuses
    TO agent_ro;
-- Планировщик: скелет строится по фактическим объектам БД (ADR-006; до 2.6)
GRANT SELECT ON customers, campaigns, orders, order_items, products, employees, bonuses
    TO agent_planner;
"""

# Демо-данные (0003, бизнес-часть): тот же детерминированный набор.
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

-- 400 заказов; каждая 12-я — вне кампаний (campaign_id NULL ≥ 30 строк: ловушка);
-- total заполняется агрегатом по позициям ниже
INSERT INTO orders (customer_id, campaign_id, order_date, status, total)
SELECT 1 + (g % 20),
       CASE WHEN g % 12 = 0 THEN NULL ELSE 1 + (g % 6) END,
       DATE '2026-09-01' + (g % 75),
       (ARRAY['paid', 'shipped', 'cancelled'])[1 + (g % 3)],
       0
FROM generate_series(1, 400) g;

-- 1–4 позиции на заказ (детерминированно; сумма по заказам = 1000)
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

-- HR: 12 сотрудников, salary — PII; премии только у 7 (ловушка LEFT JOIN … IS NULL)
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

# 0012 в business-истории: agent_ro создан выше — явный отзыв сохраняется (S35 C1).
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
    """Экранирование строкового литерала (пароли приходят из .env)."""
    return "'" + value.replace("'", "''") + "'"


def _create_role_sql(role: str) -> str:
    """CREATE ROLE if absent (ruling R2: без ALTER — атрибуты не перетираются)."""
    env_var = _BUSINESS_ROLES[role]
    password = os.environ.get(env_var)
    if not password:
        raise RuntimeError(
            f"{env_var} не задан — скопируйте .env.example в .env "
            "(fail-fast: пароли ролей только из .env — S00 правило 4)."
        )
    return (
        "DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN "
        f"CREATE ROLE {role} LOGIN PASSWORD {_sql_literal(password)} NOSUPERUSER NOINHERIT; "
        "END IF; END $$;"
    )


def upgrade() -> None:
    # Роли — кластерные: create-if-absent, чтобы co-located single не конфликтовал.
    for role in _BUSINESS_ROLES:
        op.execute(_create_role_sql(role))

    # Рубеж 5 (0002, ADR-005 §4): read-only и timeout — настройки роли, не атрибут
    # создания; идемпотентны, обязательны на каждом инстансе data plane.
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
    # Роли не удаляются: общие для обеих историй одного кластера (см. docstring).
