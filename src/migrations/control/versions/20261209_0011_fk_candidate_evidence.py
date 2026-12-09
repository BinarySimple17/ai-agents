"""Evidence CI-проб очереди FK-кандидатов (S90/BL-105; ADR-006 §4.4).

Очередь `agent_fk_candidates` (`ctrl_0005`) несёт только идентичность кандидата
и решение владельца; измеренных доказательств у неё не было. Режим
`--fk-candidates` (S90) обогащает очередь пробами value-overlap/join-probe тем же
адаптером, что CI-гейт рёбер (`agent_ci_probe`), и пишет evidence отдельной
**append-only** таблицей:

- `candidate_id` — FK на очередь (`ON DELETE NO ACTION`: история проверок не
  исчезает вместе со строкой очереди; денормализации идентичности нет — R1);
- `snapshot_revision` + `fingerprint` — идемпотентность (R2): повторный прогон
  на том же снимке и тех же данных даёт тот же fingerprint, `ON CONFLICT DO
  NOTHING` не плодит строк; смена данных/снимка — новая строка (история);
- `verdict`/`checks`/`cost`/`errors` — контракт `fk_candidate_evidence` v1 (R3):
  проверки фиксированного порядка, только агрегаты без PII и без значений ключей;
- `status` очереди/ребра не меняется: evidence физически не активирует ребро.

Писатель — сервисный `POSTGRES_DSN` (владелец control-объектов), грантов
агентным ролям нет; append-only держит триггер (страховка от грантов, прецедент
`ctrl_0001`). Downgrade снимает объект целиком.
"""

from alembic import op

revision = "ctrl_0011_fk_candidate_evidence"
down_revision = "ctrl_0010_source_identity_pair"
branch_labels = None
depends_on = None

_CREATE_SQL = r"""
CREATE TABLE agent_fk_candidate_evidence (
    evidence_id       bigserial PRIMARY KEY,
    candidate_id      bigint NOT NULL
                      REFERENCES agent_fk_candidates (candidate_id) ON DELETE NO ACTION,
    snapshot_revision text NOT NULL,
    fingerprint       text NOT NULL,
    verdict           text NOT NULL,
    checks            jsonb NOT NULL,
    cost              jsonb NOT NULL DEFAULT '{}'::jsonb,
    errors            jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_agent_fk_candidate_evidence_identity UNIQUE (
        candidate_id, snapshot_revision, fingerprint
    ),
    CONSTRAINT ck_agent_fk_candidate_evidence_revision CHECK (
        snapshot_revision ~ '^v[0-9]+:[0-9a-f]{64}$'
    ),
    CONSTRAINT ck_agent_fk_candidate_evidence_fingerprint CHECK (
        fingerprint ~ '^[0-9a-f]{64}$'
    ),
    CONSTRAINT ck_agent_fk_candidate_evidence_verdict CHECK (
        verdict IN ('passing', 'failing', 'error')
    ),
    CONSTRAINT ck_agent_fk_candidate_evidence_checks CHECK (
        jsonb_typeof(checks) = 'array'
    ),
    CONSTRAINT ck_agent_fk_candidate_evidence_cost CHECK (
        jsonb_typeof(cost) = 'object'
    ),
    CONSTRAINT ck_agent_fk_candidate_evidence_errors CHECK (
        jsonb_typeof(errors) = 'array'
    )
);

-- «Последняя проверка кандидата» на текущей ревизии — решение владельца.
CREATE INDEX ix_agent_fk_candidate_evidence_latest
    ON agent_fk_candidate_evidence (candidate_id, created_at DESC);

-- Append-only физически: писатель — owner-DSN, триггер — страховка от грантов.
CREATE FUNCTION forbid_fk_candidate_evidence_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'agent_fk_candidate_evidence append-only: % запрещён (ADR-006 §4.4)', TG_OP;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER fk_candidate_evidence_append_only
BEFORE UPDATE OR DELETE ON agent_fk_candidate_evidence
FOR EACH ROW EXECUTE FUNCTION forbid_fk_candidate_evidence_mutation();
"""

_DROP_SQL = r"""
DROP TRIGGER IF EXISTS fk_candidate_evidence_append_only ON agent_fk_candidate_evidence;
DROP FUNCTION IF EXISTS forbid_fk_candidate_evidence_mutation();
DROP TABLE IF EXISTS agent_fk_candidate_evidence;
"""

_COMMENT_SQL = r"""
COMMENT ON TABLE agent_fk_candidate_evidence IS
    'Evidence CI-проб FK-кандидата (BL-105): append-only, status очереди не меняет';
COMMENT ON COLUMN agent_fk_candidate_evidence.snapshot_revision IS
    'Ревизия снимка, на которой измерен кандидат (v2:sha256)';
COMMENT ON COLUMN agent_fk_candidate_evidence.fingerprint IS
    'sha256 детерминированной части evidence: повторный прогон не плодит строк';
"""


def upgrade() -> None:
    op.execute(_CREATE_SQL)
    op.execute(_COMMENT_SQL)


def downgrade() -> None:
    op.execute(_DROP_SQL)
