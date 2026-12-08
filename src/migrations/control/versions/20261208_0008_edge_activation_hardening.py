"""Харденинг DB-гейта активации: `search_path` без `public` (S84/fix-волна ревью).

Critical ревью S84: функции `ctrl_0007` исполнялись с `SET search_path =
pg_catalog, public` и неквалифицированными именами отношений. `pg_temp`
просматривается раньше постоянных схем, поэтому роль с `CREATE TEMP`
(`registry_writer` имеет его по умолчанию) могла подменить `pg_class` /
`agent_source_snapshots` временными таблицами: `guard_edge_registry` признал бы
её владельцем таблицы (обход W5 — подмена `ci_report`), а
`edge_activation_refusal` — увидел бы «свежий» снимок (обход `snapshot_stale`).
Это тот же класс, что hardening `bump_settings_version` (S02/S35, «temp-двойник
раньше public»).

Применённая `ctrl_0007` не правится (D-028) — харденинг отдельной ревизией:
`SET search_path = pg_catalog` и полная квалификация `public.*` /
`pg_catalog.*`. `CREATE OR REPLACE` сохраняет привязку триггера и ACL; гранты
переустанавливаются явно. Downgrade возвращает определения `ctrl_0007`
(точный предыдущий текст — ревизия обратима).
"""

from alembic import op

revision = "ctrl_0008_edge_activation_hard"  # ≤32: varchar alembic_version
down_revision = "ctrl_0007_edge_ci_activation"
branch_labels = None
depends_on = None

# Условие активации: только pg_catalog в search_path; таблицы — public.*.
_REFUSAL_FUNCTION_SQL = r"""
CREATE OR REPLACE FUNCTION edge_activation_refusal(
    p_status text,
    p_version integer,
    p_join_operator text,
    p_report jsonb
) RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_rev text;
BEGIN
    IF p_status <> 'active' THEN
        RETURN NULL;
    END IF;
    IF p_join_operator <> '=' THEN
        RETURN 'operator_unsupported';
    END IF;
    IF p_report IS NULL THEN
        RETURN 'no_report';
    END IF;
    -- Связь с REPORT_VERSION в domain/edge_ci.py: v2 контракта потребует новой
    -- ревизии (применённые миграции не правятся, D-028).
    IF p_report->>'version' IS DISTINCT FROM '1' THEN
        RETURN 'report_version';
    END IF;
    IF p_report->>'verdict' IS DISTINCT FROM 'passing' THEN
        RETURN 'report_not_passing';
    END IF;
    IF p_report->>'edge_version' IS NULL
       OR p_report->>'edge_version' !~ '^[0-9]+$'
       OR (p_report->>'edge_version')::integer <> p_version THEN
        RETURN 'edge_version_mismatch';
    END IF;
    SELECT s.revision INTO current_rev
      FROM public.agent_source_snapshots AS s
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

_GUARD_TRIGGER_SQL = r"""
CREATE OR REPLACE FUNCTION guard_edge_registry() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    code text;
    table_owner text;
BEGIN
    table_owner := pg_catalog.pg_get_userbyid(
        (SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID)
    );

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
        code := public.edge_activation_refusal(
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
"""

_ACTIVATOR_SQL = r"""
CREATE OR REPLACE FUNCTION agent_activate_edge(p_edge_id text) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    edge public.agent_relationships%ROWTYPE;
    code text;
    reviewed timestamptz := pg_catalog.now();
BEGIN
    SELECT * INTO edge
      FROM public.agent_relationships
     WHERE edge_id = p_edge_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'edge_activation_refused: not_found' USING ERRCODE = 'P0001';
    END IF;
    IF edge.status <> 'draft' THEN
        RAISE EXCEPTION 'edge_activation_refused: not_draft' USING ERRCODE = 'P0001';
    END IF;
    code := public.edge_activation_refusal(
        'active', edge.version, edge.join_operator, edge.ci_report
    );
    IF code IS NOT NULL THEN
        RAISE EXCEPTION 'edge_activation_refused: %', code USING ERRCODE = 'P0001';
    END IF;

    UPDATE public.agent_relationships
       SET status = 'active',
           reviewed_at = reviewed
     WHERE edge_id = p_edge_id;

    RETURN pg_catalog.jsonb_build_object(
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

# Точные определения ctrl_0007 — для обратимого downgrade (ревизия откатывается
# целиком, включая харденинг).
_LEGACY_REFUSAL_SQL = r"""
CREATE OR REPLACE FUNCTION edge_activation_refusal(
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
        RETURN NULL;
    END IF;
    IF p_join_operator <> '=' THEN
        RETURN 'operator_unsupported';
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
    IF p_report->>'edge_version' IS NULL
       OR p_report->>'edge_version' !~ '^[0-9]+$'
       OR (p_report->>'edge_version')::integer <> p_version THEN
        RETURN 'edge_version_mismatch';
    END IF;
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

_LEGACY_GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION guard_edge_registry() RETURNS trigger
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
"""

_LEGACY_ACTIVATOR_SQL = r"""
CREATE OR REPLACE FUNCTION agent_activate_edge(p_edge_id text) RETURNS jsonb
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
"""


def upgrade() -> None:
    op.execute(_REFUSAL_FUNCTION_SQL)
    op.execute(_GUARD_TRIGGER_SQL)
    op.execute(_ACTIVATOR_SQL)


def downgrade() -> None:
    op.execute(_LEGACY_REFUSAL_SQL)
    op.execute(_LEGACY_GUARD_SQL)
    op.execute(_LEGACY_ACTIVATOR_SQL)
