"""SQL скоупа привилегий источника — общий для capability-check и интроспектора.

`pg_catalog` не фильтруется привилегиями (research §7, S76/R6): любой запрос по
нему обязан быть ограничен allowlist'ом реестра (`agent_data_sources`), иначе
канал отдаёт метаданные чужих объектов (NFR-4, ACL-leak = 0). Идентификаторы —
только bind-параметры и `quote_ident`/`to_regclass`, не f-string: имя таблицы из
реестра не может инжектировать SQL.

`to_regclass` возвращает NULL для отсутствующего отношения — «нет таблицы» и
«нет SELECT» различаются флагом `present`: отсутствующее объявленное отношение —
тоже дрейф (R4), но не «лишнее».
"""

# allowlist — SQL-массив; таблица из реестра не может инжектировать SQL.
SELECT_PRIVILEGE_SQL = (
    "SELECT t.table_name, r.oid IS NOT NULL AS present, "
    "CASE WHEN r.oid IS NULL THEN false "
    "ELSE has_table_privilege(current_user, r.oid, 'SELECT') END AS can_select "
    "FROM unnest(%s::text[]) AS t(table_name) "
    "LEFT JOIN pg_class r "
    "ON r.oid = to_regclass(quote_ident(%s) || '.' || quote_ident(t.table_name)) "
    "ORDER BY t.table_name"
)

# Отношения схемы мира, видимые роли хотя бы на уровне колонки — база отчёта
# «лишних» на двух рубежах (capability-check S76/R6 и интроспектор S78/R4):
# одна семантика дрейфа, иначе рубежи разъедутся при правке. Исключения
# (контроль-объекты агента в single) — параметрами; пустые массивы = без исключений
# (`NOT LIKE ALL('{}')` и `<> ALL('{}')` истинны).
VISIBLE_RELATIONS_SQL = (
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
    "AND c.relname NOT LIKE ALL(%s) AND c.relname <> ALL(%s) "
    "AND (has_table_privilege(current_user, c.oid, 'SELECT') "
    "OR has_any_column_privilege(current_user, c.oid, 'SELECT')) ORDER BY c.relname"
)

__all__ = ["SELECT_PRIVILEGE_SQL", "VISIBLE_RELATIONS_SQL"]
