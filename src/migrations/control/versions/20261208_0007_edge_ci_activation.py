"""DB-защита активации рёбер `draft → active` (S84/BL-067 3.2–3.3).

Жизненный цикл ADR-006 §4.2: `draft → CI → active`, активация — только по
passing-отчёту `ci_report` (гейт S83 наполняет отчёт, статус не меняет).
Владелец реестра `registry_writer` пишет через ревью; SELECT на реестр у роли
нет (control baseline :296), поэтому отчёт читает и активирует функцию
`agent_activate_edge(edge_id)` под владельцем таблицы.

Рулинги ARCH-GATE S84 (ADR-013 §4a.10, DECISIONS D-056):

- R1 — механизм: SECURITY DEFINER функция, `EXECUTE` только `registry_writer`,
  `PUBLIC` отозван; `search_path` зафиксирован (pg_catalog, public), полные
  имена, динамического SQL нет; аргумент — только `edge_id` (отчёт читается
  функцией, клиент его не передаёт). Версия при активации не инкрементируется
  (W1: активация — не правка контракта; иначе `ci_report.edge_version ≠ version`).
- R2 — политика триггера: CHECK контракта v1 (`status <> 'active' OR
  join_operator = '='`, обещан ADR-006 §4.2/BL-050(c)); BEFORE INSERT OR UPDATE
  гейтит переход/вставку в `active` одинаково, исключений по роли нет (обход —
  только `ALTER TABLE … DISABLE TRIGGER` внутри миграции); сиды 0001 вставлены
  раньше этой ревизии, фикстуры создают `draft`.
- W5 — изменение `ci_report` не владельцем таблицы отклоняется: у
  `registry_writer` UPDATE на всю таблицу, без гейта отчёт подменяем в обход CI.
- W7 — правка проверяемых CI колонок у `active`-ребра допустима только с
  одновременным понижением в `draft`: иначе ребро остаётся «проверенным» при
  изменённой заявке.

Условие активации (единая функция `edge_activation_refusal`): отчёт v1,
`verdict='passing'`, `edge_version` = версии ребра, `snapshot_revision` = текущей
ревизии снимка источника (`agent_source_snapshots.is_current`). Свежесть
источника S82 перед вызовом проверяет composition активатора (R1).

Применённые миграции не правятся (D-028): новая ревизия поверх
`ctrl_0006_desc_seed`; downgrade снимает триггер, функции, CHECK.
"""

from alembic import op

revision = "ctrl_0007_edge_ci_activation"
down_revision = "ctrl_0006_desc_seed"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_agent_relationships_active_operator"
_GUARD_TRIGGER = "guard_edge_registry_before"

# Единое условие активации для триггера и SECURITY DEFINER функции (DRY, R2):
# возвращает код отказа или NULL. SECURITY DEFINER — чтобы триггер мог вызвать
# проверку и под ролью без SELECT на control-объекты (иначе — permission denied
# вместо кода причины); аргументы только скалярные, SQL динамический не строится.
_REFUSAL_FUNCTION_SQL = r"""
CREATE FUNCTION edge_activation_refusal(
    p_status text,
    p_version integer,
    p_join_operator text,
    p_report jsonb
) RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    current_rev text;
BEGIN
    IF p_status <> 'active' THEN
        RETURN NULL;  -- гейтится только переход/вставка в active
    END IF;
    IF p_join_operator <> '=' THEN
        RETURN 'operator_unsupported';  -- контракт v1, BL-050(c)
    END IF;
    IF p_report IS NULL THEN
        RETURN 'no_report';
    END IF;
    IF p_report->>'version' IS DISTINCT FROM '1' THEN
        RETURN 'report_version';
    END IF;
    IF p_report->>'verdict' IS DISTINCT FROM 'passing' THEN
        RETURN 'report_not_passing';
    END IF;
    -- Форма ключа: мусор в edge_version — отказ, не ошибка приведения типа.
    IF p_report->>'edge_version' IS NULL
       OR p_report->>'edge_version' !~ '^[0-9]+$'
       OR (p_report->>'edge_version')::integer <> p_version THEN
        RETURN 'edge_version_mismatch';
    END IF;
    -- Отчёт обязан быть построен по текущему снимку источника: более новый
    -- снимок (или его отсутствие) означает, что проверяли другую реальность.
    SELECT s.revision INTO current_rev
      FROM agent_source_snapshots AS s
     WHERE s.is_current
       AND s.ds_id = p_report->>'ds_id'
       AND s.schema_name = p_report->>'schema_name';
    IF current_rev IS NULL OR current_rev IS DISTINCT FROM p_report->>'snapshot_revision' THEN
        RETURN 'snapshot_stale';
    END IF;
    RETURN NULL;
END
$$;
"""

# Триггер реестра: переход/вставка в active — единое условие; подмена отчёта
# не владельцем — отказ; правка проверяемых колонок active-ребра — только с
# понижением в draft. Владелец таблицы определяется по TG_RELID, имя роли в
# коде не хардкодится.
_GUARD_TRIGGER_SQL = r"""
CREATE FUNCTION guard_edge_registry() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    code text;
    table_owner text;
BEGIN
    table_owner := pg_get_userbyid((SELECT relowner FROM pg_class WHERE oid = TG_RELID));

    IF TG_OP = 'UPDATE'
       AND NEW.ci_report IS DISTINCT FROM OLD.ci_report
       AND current_user <> table_owner THEN
        RAISE EXCEPTION 'edge_guard_refused: ci_report меняет только владелец таблицы'
            USING ERRCODE = 'P0001';
    END IF;

    IF TG_OP = 'UPDATE'
       AND OLD.status = 'active'
       AND NEW.status = 'active'
       AND (NEW.left_table IS DISTINCT FROM OLD.left_table
            OR NEW.left_columns IS DISTINCT FROM OLD.left_columns
            OR NEW.right_table IS DISTINCT FROM OLD.right_table
            OR NEW.right_columns IS DISTINCT FROM OLD.right_columns
            OR NEW.join_type IS DISTINCT FROM OLD.join_type
            OR NEW.join_operator IS DISTINCT FROM OLD.join_operator
            OR NEW.cardinality IS DISTINCT FROM OLD.cardinality
            OR NEW.fanout_guard IS DISTINCT FROM OLD.fanout_guard) THEN
        RAISE EXCEPTION 'edge_guard_refused: правка проверяемых CI колонок active-ребра '
                        'допустима только с понижением в draft'
            USING ERRCODE = 'P0001';
    END IF;

    IF NEW.status = 'active'
       AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM 'active') THEN
        code := edge_activation_refusal(
            NEW.status, NEW.version, NEW.join_operator, NEW.ci_report
        );
        IF code IS NOT NULL THEN
            RAISE EXCEPTION 'edge_activation_refused: %', code
                USING ERRCODE = 'P0001';
        END IF;
    END IF;

    RETURN NEW;
END
$$;

CREATE TRIGGER guard_edge_registry_before
BEFORE INSERT OR UPDATE ON agent_relationships
FOR EACH ROW EXECUTE FUNCTION guard_edge_registry();
"""

# Активатор: одна транзакция, SELECT … FOR UPDATE, проверки до UPDATE (no-op
# UPDATE запрещён — statement-триггер реестра двигает graph_version, ADR-013
# §4a.9/R6). Возврат — jsonb факта активации для операторского вывода.
_ACTIVATOR_SQL = r"""
CREATE FUNCTION agent_activate_edge(p_edge_id text) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    edge agent_relationships%ROWTYPE;
    code text;
    reviewed timestamptz := now();
BEGIN
    SELECT * INTO edge
      FROM agent_relationships
     WHERE edge_id = p_edge_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'edge_activation_refused: not_found' USING ERRCODE = 'P0001';
    END IF;
    IF edge.status <> 'draft' THEN
        RAISE EXCEPTION 'edge_activation_refused: not_draft' USING ERRCODE = 'P0001';
    END IF;
    code := edge_activation_refusal(
        'active', edge.version, edge.join_operator, edge.ci_report
    );
    IF code IS NOT NULL THEN
        RAISE EXCEPTION 'edge_activation_refused: %', code USING ERRCODE = 'P0001';
    END IF;

    UPDATE agent_relationships
       SET status = 'active',
           reviewed_at = reviewed
     WHERE edge_id = p_edge_id;

    RETURN jsonb_build_object(
        'edge_id', p_edge_id,
        'status', 'active',
        'version', edge.version,
        'reviewed_at', reviewed,
        'snapshot_revision', edge.ci_report->>'snapshot_revision'
    );
END
$$;

REVOKE ALL ON FUNCTION agent_activate_edge(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent_activate_edge(text) TO registry_writer;
REVOKE ALL ON FUNCTION edge_activation_refusal(text, integer, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION edge_activation_refusal(text, integer, text, jsonb) TO registry_writer;
"""

_DROP_SQL = r"""
DROP TRIGGER guard_edge_registry_before ON agent_relationships;
DROP FUNCTION guard_edge_registry();
DROP FUNCTION agent_activate_edge(text);
DROP FUNCTION edge_activation_refusal(text, integer, text, jsonb);
ALTER TABLE agent_relationships DROP CONSTRAINT ck_agent_relationships_active_operator;
"""


def upgrade() -> None:
    op.execute(
        "ALTER TABLE agent_relationships ADD CONSTRAINT ck_agent_relationships_active_operator "
        "CHECK (status <> 'active' OR join_operator = '=')"
    )
    op.execute(_REFUSAL_FUNCTION_SQL)
    op.execute(_GUARD_TRIGGER_SQL)
    op.execute(_ACTIVATOR_SQL)


def downgrade() -> None:
    op.execute(_DROP_SQL)
