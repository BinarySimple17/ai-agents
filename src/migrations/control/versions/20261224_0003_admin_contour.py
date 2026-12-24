"""Control-ревизия: админ-контур управления агентом (S11025, ADR-015).

Аддитивная миграция control-плоскости (business-история не меняется):

- `agent_admins` — платформенные администраторы (`platform_admin`, не бизнес-
  роль; seed демо-админа `u_admin` с `created_by='migration'`, бизнес-роли ему
  не назначаются);
- `agent_admin_audit_log` — append-only журнал административных действий;
  append-only держат гранты **и** триггер `agent_admin_audit_log_append_only`
  (у ingress-процесса `agent-api` есть сервисный `POSTGRES_DSN` — владелец
  таблицы, гранты его не останавливают);
- `agent_refresh_jobs` — фоновые refresh-задачи (единый full `refresh_schema`),
  частичный уникальный индекс — не более одного `running`-job, `rerun_requested`
  — мутация во время активного job ставит следующий прогон (без lost update);
- `agent_user_roles` — nullable `granted_by`/`granted_at` (BL-029, след выдачи);
- `agent_relationships` — CHECK `status <> 'active' OR join_operator = '='`
  (контракт v1, ADR-006 §4.2 / ADR-015 §4 п.8);
- гранты: расширение существующей `registry_writer` (без новой роли, без DELETE
  на реестре/заявках/аудите/refresh-jobs; `agent_edge_proposals` — SELECT/UPDATE,
  baseline-INSERT отзывается: заявки создаёт планировщик) и два точечных гранта
  `auth_owner` (USAGE public + SELECT `agent_admins` + INSERT
  `agent_admin_audit_log` + USAGE его sequence).

Downgrade снимает объекты и возвращает гранты к состоянию `ctrl_0002`.
Применённые миграции не правятся.
"""

from alembic import op

revision = "ctrl_0003_admin_contour"
down_revision = "ctrl_0002_schema_snapshot"
branch_labels = None
depends_on = None

_ADMIN_DDL_SQL = r"""
-- === Администраторы платформы (ADR-015 §4 п.1) ===
CREATE TABLE agent_admins (
    user_id    text PRIMARY KEY,
    role       text NOT NULL DEFAULT 'platform_admin'
               CHECK (role IN ('platform_admin')),
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO agent_admins (user_id, role, created_by)
VALUES ('u_admin', 'platform_admin', 'migration')
ON CONFLICT (user_id) DO NOTHING;

-- === Append-only аудит административных действий (ADR-015 §4 п.5) ===
CREATE TABLE agent_admin_audit_log (
    log_id        bigserial PRIMARY KEY,
    actor_user_id text NOT NULL,
    action        text NOT NULL,
    object_type   text NOT NULL,
    object_id     text,
    before        jsonb,
    after         jsonb,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ix_agent_admin_audit_log_created_at
    ON agent_admin_audit_log (created_at DESC);

CREATE FUNCTION forbid_admin_audit_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'agent_admin_audit_log append-only: % запрещён (ADR-015/security.md §2)', TG_OP;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER agent_admin_audit_log_append_only
BEFORE UPDATE OR DELETE ON agent_admin_audit_log
FOR EACH ROW EXECUTE FUNCTION forbid_admin_audit_mutation();

-- === Фоновые refresh-задачи: один running-job + rerun без lost update ===
CREATE TABLE agent_refresh_jobs (
    job_id          bigserial PRIMARY KEY,
    status          text NOT NULL CHECK (status IN ('running', 'done', 'failed')),
    steps           jsonb NOT NULL DEFAULT '[]',
    error           text,
    started_by      text NOT NULL,
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    rerun_requested boolean NOT NULL DEFAULT false
);

CREATE UNIQUE INDEX uq_agent_refresh_jobs_single_running
    ON agent_refresh_jobs (status) WHERE status = 'running';

-- === BL-029: след выдачи роли (nullable, существующие строки — NULL) ===
ALTER TABLE agent_user_roles
    ADD COLUMN granted_by text,
    ADD COLUMN granted_at timestamptz;

-- === Контракт v1 ребра: активное ребро — только с оператором '=' ===
ALTER TABLE agent_relationships
    ADD CONSTRAINT ck_agent_relationships_active_join_operator
    CHECK (status <> 'active' OR join_operator = '=');
"""

_ADMIN_GRANTS_SQL = r"""
-- Единая роль записи control-плоскости (новая роль admin_writer не вводится).
GRANT SELECT, INSERT, UPDATE, DELETE ON agent_permissions, agent_user_roles, agent_data_sources
    TO registry_writer;

-- Реестр рёбер: правка = INSERT новой версии + UPDATE старой, без DELETE.
GRANT SELECT ON agent_relationships TO registry_writer;

-- Заявки: dismiss = UPDATE status; INSERT остаётся планировщику (agent_planner).
GRANT SELECT ON agent_edge_proposals TO registry_writer;
REVOKE INSERT ON agent_edge_proposals FROM registry_writer;

-- Чтение справочников и запись фоновых задач/аудита без DELETE.
GRANT SELECT ON agent_admins, settings_version TO registry_writer;
GRANT SELECT, INSERT, UPDATE ON agent_refresh_jobs TO registry_writer;
GRANT USAGE ON SEQUENCE agent_refresh_jobs_job_id_seq TO registry_writer;
GRANT SELECT, INSERT ON agent_admin_audit_log TO registry_writer;
GRANT USAGE ON SEQUENCE agent_admin_audit_log_log_id_seq TO registry_writer;

-- Сервис auth (владелец схемы auth): ровно USAGE public + SELECT agent_admins +
-- INSERT agent_admin_audit_log (+ sequence). Остальные control-таблицы закрыты.
GRANT USAGE ON SCHEMA public TO auth_owner;
GRANT SELECT ON agent_admins TO auth_owner;
GRANT INSERT ON agent_admin_audit_log TO auth_owner;
GRANT USAGE ON SEQUENCE agent_admin_audit_log_log_id_seq TO auth_owner;
"""

_DOWNGRADE_SQL = r"""
REVOKE ALL ON agent_admin_audit_log FROM registry_writer;
REVOKE ALL ON agent_admin_audit_log FROM auth_owner;
REVOKE ALL ON SEQUENCE agent_admin_audit_log_log_id_seq FROM registry_writer;
REVOKE ALL ON SEQUENCE agent_admin_audit_log_log_id_seq FROM auth_owner;
REVOKE ALL ON agent_refresh_jobs FROM registry_writer;
REVOKE ALL ON SEQUENCE agent_refresh_jobs_job_id_seq FROM registry_writer;
REVOKE ALL ON agent_admins FROM registry_writer;
REVOKE ALL ON agent_admins FROM auth_owner;
REVOKE USAGE ON SCHEMA public FROM auth_owner;

REVOKE SELECT, INSERT, UPDATE, DELETE ON agent_permissions, agent_user_roles, agent_data_sources
    FROM registry_writer;
REVOKE SELECT ON agent_relationships FROM registry_writer;
REVOKE SELECT ON agent_edge_proposals FROM registry_writer;
REVOKE SELECT ON settings_version FROM registry_writer;
-- Возврат baseline-гранта ctrl_0001 (INSERT, UPDATE ON agent_edge_proposals).
GRANT INSERT ON agent_edge_proposals TO registry_writer;

ALTER TABLE agent_relationships
    DROP CONSTRAINT IF EXISTS ck_agent_relationships_active_join_operator;
ALTER TABLE agent_user_roles
    DROP COLUMN IF EXISTS granted_by,
    DROP COLUMN IF EXISTS granted_at;
DROP INDEX IF EXISTS uq_agent_refresh_jobs_single_running;
DROP TABLE IF EXISTS agent_refresh_jobs;
DROP TRIGGER IF EXISTS agent_admin_audit_log_append_only ON agent_admin_audit_log;
DROP FUNCTION IF EXISTS forbid_admin_audit_mutation();
DROP TABLE IF EXISTS agent_admin_audit_log;
DROP TABLE IF EXISTS agent_admins;
"""


def upgrade() -> None:
    op.execute(_ADMIN_DDL_SQL)
    op.execute(_ADMIN_GRANTS_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
