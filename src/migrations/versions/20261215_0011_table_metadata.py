"""Метаданные сущностей каталога agent_data_sources (S99042).

Расширяет существующий каталог источников (ADR-011) без новой таблицы:
display_name, description, aliases — для детерминированного EntityResolver
в plan_joins (S99042). Алиасы — нормализованные основы (lowercase, ё→е),
seed демо-таблиц; обновление применённой 0001/0003 запрещено (D-028) —
аддитивная миграция новым файлом.

Грант agent_planner на agent_data_sources табличный (миграция 0002) — новые
колонки покрыты, отдельный grant не нужен. Downgrade удаляет только добавленные
колонки (данные каталога и его строки не трогаются).
"""

from alembic import op

revision = "s99042_0011_table_metadata"
down_revision = "s26_0010_hybrid_memory_fts"
branch_labels = None
depends_on = None

SCHEMA_SQL = r"""
-- === Метаданные сущностей каталога agent_data_sources (S99042) ===

ALTER TABLE agent_data_sources
    ADD COLUMN display_name text,
    ADD COLUMN description text,
    ADD COLUMN aliases text[] NOT NULL DEFAULT '{}';

-- Seed демо-таблиц: display_name/description для человека, aliases — нормализованные
-- основы под русские окончания (lowercase, ё→е). Основы не дублируются между
-- таблицами (seed-guard тест интеграции).
UPDATE agent_data_sources AS s
SET display_name = v.display_name,
    description = v.description,
    aliases = v.aliases
FROM (
    VALUES
        ('customers', 'Клиенты', 'Покупатели и их страны регистрации',
         ARRAY['клиент', 'покупател']::text[]),
        ('campaigns', 'Кампании', 'Маркетинговые кампании и каналы',
         ARRAY['кампани']::text[]),
        ('products', 'Товары', 'Каталог продаваемых товаров',
         ARRAY['товар', 'продукт']::text[]),
        ('orders', 'Заказы', 'Заказы клиентов со статусом и суммой',
         ARRAY['заказ']::text[]),
        ('order_items', 'Позиции заказов', 'Строки заказов: товар, количество, цена',
         ARRAY['позици']::text[]),
        ('employees', 'Сотрудники', 'Сотрудники компании и подразделения',
         ARRAY['сотрудник']::text[]),
        ('bonuses', 'Премии', 'Начисленные сотрудникам премии',
         ARRAY['преми', 'бонус']::text[])
) AS v(table_name, display_name, description, aliases)
WHERE s.table_name = v.table_name;
"""

DOWNGRADE_SQL = r"""
ALTER TABLE agent_data_sources
    DROP COLUMN aliases,
    DROP COLUMN description,
    DROP COLUMN display_name;
"""


def upgrade() -> None:
    op.execute(SCHEMA_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
