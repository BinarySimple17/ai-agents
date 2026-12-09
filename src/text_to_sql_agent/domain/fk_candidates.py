"""Evidence и ранжирование очереди FK-кандидатов (S90/BL-105; ADR-006 §4.4).

Режим `--fk-candidates` обогащает очередь `agent_fk_candidates` измеренными
доказательствами тем же измеряющим шагом, что CI-гейт рёбер (value-overlap +
join-probe под ролью `agent_ci_probe`), и ранжирует её для владельца. Этот
модуль — **политика без IO** (R5 canon-check S90): контракт evidence
`fk_candidate_evidence` v1, детерминированный fingerprint и чистая
`rank_candidates`; SQL и запись — infrastructure, сборка — composition, флаг —
apps.

Отличия от `ci_report` (R3): у кандидата нет версии редакции ребра и нет
статуса `draft → active` — evidence ничего не активирует, а лишь фиксирует
«связь данными подтверждается/опровергнута/проверить нельзя». Порядок проверок
фиксирован: типы ключа (статика снимка), value-overlap, join-probe. Проверки
уникальности/fan-out/сирот сюда не входят: они отвечают на вопросы ребра, а не
кандидата, и удваивали бы стоимость прогона (R4).

PII-инвариант наследуется от проб: наружу уходят только агрегаты (пара
целых sampled/matched, булевы, счётчики), значения ключей не покидают источник.
"""

import json
from dataclasses import dataclass, field
from fractions import Fraction
from hashlib import sha256

from text_to_sql_agent.domain.edge_ci import (
    CHECK_JOIN_PROBE,
    CHECK_TYPES,
    CHECK_VALUE_OVERLAP,
    CODE_COLUMN_COUNT_MISMATCH,
    CODE_COLUMN_MISSING,
    CODE_NOT_APPLICABLE,
    CODE_PROBE_FAILED,
    CODE_TYPE_INCOMPATIBLE,
    CODE_TYPES_CAST_REQUIRED,
    CODE_TYPES_COMPATIBLE,
    CheckResult,
    CheckStatus,
    ProbeBundle,
    Verdict,
    check,
    decide_verdict,
    join_probe_check,
    types_compatible,
    value_overlap_check,
)

# Версия контракта evidence: мажорная правка формы — новая версия (S90/R3).
CANDIDATE_EVIDENCE_VERSION = 1

# Фиксированный порядок проверок кандидата (R3): типы → overlap → join-probe.
CANDIDATE_CHECK_ORDER: tuple[str, ...] = (
    CHECK_TYPES,
    CHECK_VALUE_OVERLAP,
    CHECK_JOIN_PROBE,
)


@dataclass(frozen=True, slots=True)
class FkCandidateRow:
    """Open-кандидат очереди: идентичность без имени ограничения (`ctrl_0005`)."""

    candidate_id: int
    ds_id: str
    schema_name: str
    left_table: str
    left_columns: tuple[str, ...]
    right_table: str
    right_columns: tuple[str, ...]

    def as_json(self) -> dict[str, object]:
        return {
            "candidate_id": self.candidate_id,
            "ds_id": self.ds_id,
            "schema_name": self.schema_name,
            "left_table": self.left_table,
            "left_columns": list(self.left_columns),
            "right_table": self.right_table,
            "right_columns": list(self.right_columns),
        }


def candidate_types_check(
    left_columns: tuple[str, ...],
    right_columns: tuple[str, ...],
    left_types: dict[str, str],
    right_types: dict[str, str],
) -> CheckResult:
    """Статика кандидата: колонки в снимке, длины ключа, семейства типов.

    Несовместимые типы — `failing` до проб (`int = date` данными не доказуем);
    cast-retry (`int ↔ text`) — законный `passing` с кодом `cast_required`
    (I-1, как у рёбер).
    """
    if not left_columns or not right_columns or len(left_columns) != len(right_columns):
        return check(
            CHECK_TYPES,
            CheckStatus.FAILING,
            CODE_COLUMN_COUNT_MISMATCH,
            evidence={"left_columns": len(left_columns), "right_columns": len(right_columns)},
        )
    missing = {
        "left": [name for name in left_columns if name not in left_types],
        "right": [name for name in right_columns if name not in right_types],
    }
    if missing["left"] or missing["right"]:
        return check(
            CHECK_TYPES,
            CheckStatus.FAILING,
            CODE_COLUMN_MISSING,
            evidence={"missing": missing},
        )
    pairs: list[dict[str, object]] = []
    incompatible = False
    cast_required = False
    for index, (left, right) in enumerate(zip(left_columns, right_columns, strict=True)):
        result = types_compatible(left_types[left], right_types[right])
        incompatible = incompatible or result == CODE_TYPE_INCOMPATIBLE
        cast_required = cast_required or result == CODE_TYPES_CAST_REQUIRED
        pairs.append(
            {
                "pair": index,
                "left": left_types[left],
                "right": right_types[right],
                "result": result,
            }
        )
    evidence = {"pairs": pairs}
    if incompatible:
        return check(CHECK_TYPES, CheckStatus.FAILING, CODE_TYPE_INCOMPATIBLE, evidence=evidence)
    code = CODE_TYPES_CAST_REQUIRED if cast_required else CODE_TYPES_COMPATIBLE
    return check(CHECK_TYPES, CheckStatus.PASSING, code, evidence=evidence)


@dataclass(frozen=True, slots=True)
class CandidateEvidence:
    """Evidence одного кандидата: контракт `fk_candidate_evidence` v1 (R3)."""

    candidate: FkCandidateRow
    snapshot_revision: str
    verdict: Verdict
    checks: tuple[CheckResult, ...]
    cost: dict[str, int] = field(default_factory=dict)
    errors: tuple[dict[str, str], ...] = ()

    def deterministic_part(self) -> dict[str, object]:
        """Часть, обязанная совпасть при повторе (R2): без времени/оценок."""
        cost = {
            key: value
            for key, value in self.cost.items()
            if key != "elapsed_ms" and not key.startswith("estimated_")
        }
        return {
            "version": CANDIDATE_EVIDENCE_VERSION,
            "candidate_id": self.candidate.candidate_id,
            "snapshot_revision": self.snapshot_revision,
            "verdict": self.verdict.value,
            "checks": [item.as_json() for item in self.checks],
            "cost": cost,
            "errors": [dict(error) for error in self.errors],
        }

    def fingerprint(self) -> str:
        canonical = json.dumps(self.deterministic_part(), sort_keys=True, ensure_ascii=False)
        return sha256(canonical.encode("utf-8")).hexdigest()

    def as_json(self) -> dict[str, object]:
        payload = self.deterministic_part()
        payload["candidate"] = self.candidate.as_json()
        payload["cost"] = dict(self.cost)
        payload["fingerprint"] = self.fingerprint()
        return payload

    def db_payload(self) -> dict[str, object]:
        """Колонки записи evidence (без идентичности: она живёт в очереди, R1)."""
        return {
            "candidate_id": self.candidate.candidate_id,
            "snapshot_revision": self.snapshot_revision,
            "fingerprint": self.fingerprint(),
            "verdict": self.verdict.value,
            "checks": [item.as_json() for item in self.checks],
            "cost": {
                key: value
                for key, value in self.cost.items()
                if key != "elapsed_ms" and not key.startswith("estimated_")
            },
            "errors": [dict(error) for error in self.errors],
        }


def build_candidate_evidence(
    candidate: FkCandidateRow,
    snapshot_revision: str,
    *,
    types_check: CheckResult,
    bundle: ProbeBundle | None,
    probe_error: str = CODE_PROBE_FAILED,
) -> CandidateEvidence:
    """Собрать evidence: статика, затем измеренные проверки (или их ошибки).

    `bundle=None` — проба не выполнена/упала: измеренные проверки получают
    `error` с кодом причины (fail-closed, не «ок»). `types_check.failing` —
    проба не применима: overlap/join `skipped` (вердикт даёт `failing`).
    """
    checks: dict[str, CheckResult] = {CHECK_TYPES: types_check}
    cost: dict[str, int] = {}
    errors: tuple[dict[str, str], ...] = ()
    if types_check.status is CheckStatus.FAILING:
        skipped = (
            check(CHECK_VALUE_OVERLAP, CheckStatus.SKIPPED, CODE_NOT_APPLICABLE),
            check(CHECK_JOIN_PROBE, CheckStatus.SKIPPED, CODE_NOT_APPLICABLE),
        )
        checks[CHECK_VALUE_OVERLAP], checks[CHECK_JOIN_PROBE] = skipped
    elif bundle is None:
        checks[CHECK_VALUE_OVERLAP] = check(CHECK_VALUE_OVERLAP, CheckStatus.ERROR, probe_error)
        checks[CHECK_JOIN_PROBE] = check(CHECK_JOIN_PROBE, CheckStatus.ERROR, probe_error)
    else:
        checks[CHECK_VALUE_OVERLAP] = value_overlap_check(bundle.overlap)
        checks[CHECK_JOIN_PROBE] = join_probe_check(bundle.join_probe)
        cost = dict(bundle.cost)
        errors = bundle.errors
    ordered = tuple(checks[name] for name in CANDIDATE_CHECK_ORDER)
    return CandidateEvidence(
        candidate=candidate,
        snapshot_revision=snapshot_revision,
        verdict=decide_verdict(ordered),
        checks=ordered,
        cost=cost,
        errors=errors,
    )


@dataclass(frozen=True, slots=True)
class CandidateRank:
    """Позиция кандидата в очереди владельцу: подтверждённые выше, по доле overlap."""

    rank: int
    candidate_id: int
    verdict: str | None
    overlap_matched: int
    overlap_sampled: int

    def as_json(self) -> dict[str, object]:
        return {
            "rank": self.rank,
            "candidate_id": self.candidate_id,
            "verdict": self.verdict,
            "overlap_matched": self.overlap_matched,
            "overlap_sampled": self.overlap_sampled,
        }


def _overlap(evidence: CandidateEvidence) -> tuple[int, int]:
    for item in evidence.checks:
        if item.name == CHECK_VALUE_OVERLAP:
            sampled = int(item.measured.get("sampled", 0))
            matched = int(item.measured.get("matched", 0))
            return matched, sampled
    return 0, 0


def _rank_key(evidence: CandidateEvidence) -> tuple[int, Fraction, int]:
    """Порядок R5: error — по `candidate_id`, измеренные — по доле overlap."""
    order = {Verdict.PASSING: 0, Verdict.FAILING: 1, Verdict.ERROR: 2}
    candidate_id = evidence.candidate.candidate_id
    if evidence.verdict is Verdict.ERROR:
        # Доля overlap у error-кандидата может быть измерена (упал join-probe),
        # но сравнение по ней вводило бы в заблуждение: порядок — по id (R5).
        return (order[Verdict.ERROR], Fraction(0), candidate_id)
    matched, sampled = _overlap(evidence)
    share = Fraction(matched, sampled) if sampled else Fraction(0)
    return (order.get(evidence.verdict, 2), -share, candidate_id)


def rank_candidates(
    evidence: dict[int, CandidateEvidence],
    open_candidate_ids: tuple[int, ...],
) -> tuple[CandidateRank, ...]:
    """Детерминированный рейтинг open-кандидатов (R5): без IO, без float.

    Группы: `passing` → `failing` → `error` → неизмеренные; внутри `passing` и
    `failing` — убывание доли overlap (дробь целых, не float: повтор даёт тот же
    порядок), затем `candidate_id`; `error` и неизмеренные — только по
    `candidate_id`.
    """
    entries: list[tuple[CandidateRank, tuple[int, Fraction, int]]] = []
    for candidate_id in open_candidate_ids:
        found = evidence.get(candidate_id)
        if found is None:
            matched, sampled = 0, 0
            key = (3, Fraction(0), candidate_id)
            verdict = None
        else:
            matched, sampled = _overlap(found)
            key = _rank_key(found)
            verdict = found.verdict.value
        entries.append(
            (
                CandidateRank(
                    rank=0,
                    candidate_id=candidate_id,
                    verdict=verdict,
                    overlap_matched=matched,
                    overlap_sampled=sampled,
                ),
                key,
            )
        )
    entries.sort(key=lambda item: item[1])
    return tuple(
        CandidateRank(
            rank=index,
            candidate_id=item.candidate_id,
            verdict=item.verdict,
            overlap_matched=item.overlap_matched,
            overlap_sampled=item.overlap_sampled,
        )
        for index, (item, _) in enumerate(entries, start=1)
    )


@dataclass(frozen=True, slots=True)
class FkCandidateRunReport:
    """Итог режима `--fk-candidates`: evidence, ranking, стоимость, ошибки."""

    snapshot_revision: str | None
    verdict: Verdict
    evidence: tuple[CandidateEvidence, ...]
    ranking: tuple[CandidateRank, ...]
    cost: dict[str, int] = field(default_factory=dict)
    errors: tuple[dict[str, str], ...] = ()
    writes: dict[str, int] = field(default_factory=dict)

    def as_json(self) -> dict[str, object]:
        return {
            "version": CANDIDATE_EVIDENCE_VERSION,
            "mode": "fk_candidates",
            "snapshot_revision": self.snapshot_revision,
            "verdict": self.verdict.value,
            "candidates": [item.as_json() for item in self.evidence],
            "ranking": [item.as_json() for item in self.ranking],
            "cost": dict(self.cost),
            "writes": dict(self.writes),
            "errors": [dict(error) for error in self.errors],
        }


__all__ = [
    "CANDIDATE_CHECK_ORDER",
    "CANDIDATE_EVIDENCE_VERSION",
    "CandidateEvidence",
    "CandidateRank",
    "FkCandidateRow",
    "FkCandidateRunReport",
    "build_candidate_evidence",
    "candidate_types_check",
    "rank_candidates",
]
