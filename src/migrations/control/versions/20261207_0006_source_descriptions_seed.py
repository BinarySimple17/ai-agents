"""Сид кураторских описаний источника (S80/BL-067 2.5, ADR-013 §4a.6).

Data-only миграция control-истории: `agent_source_descriptions` — кураторский
слой вне снимка (R3 ctrl_0003), переживает ingest и аддитивен к комментариям
источника. Заполняет знания, которые были inline-комментариями файла миграции
0001, но в PG-каталог не попадают (и потому отсутствуют в снимке):

- PII-пометки (`customers.name`, `employees.name`, `employees.salary`);
- допустимые значения CHECK-предикатов (`campaigns.channel`, `orders.status`,
  `employees.department`) — предикаты в снимке не хранятся (ctrl_0003);
- формат периода `bonuses.period` (`'2026-Q4'`);
- смысл NULL у `orders.campaign_id` (ловушка INNER JOIN, ADR-006);
- денежный тип `numeric(12,2)` (typmod в снимке теряется, R1 ARCH-GATE S80).

Текст описаний не упоминает таблиц вне своей: guard `check_declared_references`
падает на индексации, если кураторский текст пронесёт чужое имя в контекст.
Downgrade удаляет ровно засеянные ключи (описания владельца с теми же ключами
перезаписываются — сид идемпотентен через `ON CONFLICT DO NOTHING`).
"""

from alembic import op

revision = "ctrl_0006_desc_seed"
down_revision = "ctrl_0005_fk_candidates"
branch_labels = None
depends_on = None

_SEED_SQL = r"""
INSERT INTO agent_source_descriptions (ds_id, schema_name, table_name, column_name, description)
VALUES
    ('pg', 'public', 'customers', 'name',
     'PII: персональные данные; синтетика v1'),
    ('pg', 'public', 'employees', 'name',
     'PII: персональные данные; синтетика v1'),
    ('pg', 'public', 'employees', 'salary',
     'PII-колонка: доступ вне прав, кроме hr_viewer; numeric(12,2)'),
    ('pg', 'public', 'employees', 'department',
     'Допустимые значения: sales, logistics, hr'),
    ('pg', 'public', 'campaigns', 'channel',
     'Допустимые значения: ads, email, partner'),
    ('pg', 'public', 'orders', 'status',
     'Допустимые значения: paid, shipped, cancelled'),
    ('pg', 'public', 'orders', 'campaign_id',
     'NULL = заказ вне кампаний (ловушка INNER JOIN)'),
    ('pg', 'public', 'orders', 'total',
     'Денежная сумма, numeric(12,2)'),
    ('pg', 'public', 'products', 'price',
     'Денежная сумма, numeric(12,2)'),
    ('pg', 'public', 'order_items', 'unit_price',
     'Денежная сумма, numeric(12,2)'),
    ('pg', 'public', 'bonuses', 'period',
     'Формат периода: ''YYYY-QN'', например ''2026-Q4'''),
    ('pg', 'public', 'bonuses', 'amount',
     'Денежная сумма, numeric(12,2)')
ON CONFLICT DO NOTHING;
"""

_DELETE_SQL = r"""
DELETE FROM agent_source_descriptions
WHERE ds_id = 'pg' AND schema_name = 'public' AND (table_name, column_name) IN (
    ('customers', 'name'),
    ('employees', 'name'),
    ('employees', 'salary'),
    ('employees', 'department'),
    ('campaigns', 'channel'),
    ('orders', 'status'),
    ('orders', 'campaign_id'),
    ('orders', 'total'),
    ('products', 'price'),
    ('order_items', 'unit_price'),
    ('bonuses', 'period'),
    ('bonuses', 'amount')
);
"""


def upgrade() -> None:
    op.execute(_SEED_SQL)


def downgrade() -> None:
    op.execute(_DELETE_SQL)
