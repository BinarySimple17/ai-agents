"""CI-гейт активации рёбер: контракт отчёта и чистая политика вердикта (S83/BL-067 3.1).

ADR-006 §4.2 задаёт жизненный цикл `draft → CI → active`: активация — только по
протоколу проверок «по факту» (колонки/типы из снимка каталога, уникальность,
сироты, измеренный fan-out против заявленной `cardinality`, поддержанный
оператор, связность данными). Этот модуль — **политика без IO**: имена и порядок
проверок, коды причин, форма `ci_report` (контракт БД для S84) и чистые решения
(`decide_verdict`, `types_compatible`, `fanout_matches`, `orphans_required`,
`unique_sides`). SQL-пробы и чтение реестра/снимка — infrastructure
(`pg_edge_ci_probe.py`), сборка — composition (`edge_ci.py`), CLI — apps.

Рулинги ARCH-GATE S83 (ADR-013 §4a.9): R5 — версионированный контракт с
`edge_version` (passing-отчёт активирует именно ту редакцию ребра, которую
проверяли); R7 — `failing` = проверка выполнена и опровергла заявку, `error` =
проверить нельзя (fail-closed, не «ок»); R8 — уникальность доказывается PK/UNIQUE
снимка или полным COUNT, выборочная проверка → `error`; R9 — наружу только
агрегаты (доли парами целых, счётчики, булевы), значения ключей не покидают
источник.

`probed_at` и времена — вне детерминированной части отчёта: повторный прогон на
тех же данных даёт тот же fingerprint (R6), а идемпотентность записи не двигает
`settings_version.relationships` (триггер реестра) зря.
"""

import json
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256

# Версия контракта `ci_report`: мажорная правка формы — новая версия (S84 строит
# DB-защиту активации поверх этого JSON; потребитель обязан знать форму).
REPORT_VERSION = 1

# Контракт v1 ребра: только '=' (BL-050(c), D-041). Иной оператор активации не
# подлежит — проверка `operator` фиксирует отказ до проб.
SUPPORTED_JOIN_OPERATOR = "="

# Роль канала CI-проб (R3): проба обязана исполняться именно ею — канал с правами
# владельца/другой роли не является границей RBAC/RLS и отвергается до измерений.
PROBE_ROLE = "agent_ci_probe"

# --- Имена проверок и их фиксированный порядок (R5) ---

CHECK_SNAPSHOT_FRESHNESS = "snapshot_freshness"
CHECK_ALLOWLIST = "allowlist"
CHECK_OPERATOR = "operator"
CHECK_COLUMNS = "columns"
CHECK_TYPES = "types"
CHECK_KEY_DECLARED = "key_declared"
CHECK_UNIQUENESS = "uniqueness"
CHECK_ORPHANS = "orphans"
CHECK_FANOUT = "fanout"
CHECK_VALUE_OVERLAP = "value_overlap"
CHECK_JOIN_PROBE = "join_probe"

CHECK_ORDER: tuple[str, ...] = (
    CHECK_SNAPSHOT_FRESHNESS,
    CHECK_ALLOWLIST,
    CHECK_OPERATOR,
    CHECK_COLUMNS,
    CHECK_TYPES,
    CHECK_KEY_DECLARED,
    CHECK_UNIQUENESS,
    CHECK_ORPHANS,
    CHECK_FANOUT,
    CHECK_VALUE_OVERLAP,
    CHECK_JOIN_PROBE,
)

# --- Коды причин (контракт для S84: активация смотрит verdict, оператор — code) ---

CODE_OK = "ok"
CODE_DRY_RUN = "dry_run"
CODE_NOT_APPLICABLE = "not_applicable"
CODE_SNAPSHOT_STALE = "snapshot_stale"
CODE_SNAPSHOT_INCOMPLETE = "snapshot_incomplete"
CODE_SNAPSHOT_MISSING = "snapshot_missing"
CODE_SNAPSHOT_UNAVAILABLE = "snapshot_unavailable"
CODE_SNAPSHOT_UNKNOWN = "snapshot_unknown"
CODE_TABLE_NOT_ALLOWLISTED = "table_not_allowlisted"
CODE_EDGE_MULTI_SOURCE = "edge_multi_source"
CODE_SCHEMA_MISMATCH = "schema_mismatch"
CODE_RIGHTS_UNAVAILABLE = "rights_unavailable"
CODE_OPERATOR_UNSUPPORTED = "operator_unsupported"
CODE_COLUMN_MISSING = "column_missing"
CODE_COLUMN_COUNT_MISMATCH = "column_count_mismatch"
CODE_TYPES_COMPATIBLE = "compatible"
CODE_TYPES_CAST_REQUIRED = "cast_required"
CODE_TYPE_INCOMPATIBLE = "type_incompatible"
CODE_UNIQUE_DECLARED = "unique_declared"
CODE_UNIQUE_NOT_DECLARED = "unique_not_declared"
CODE_KEY_NOT_UNIQUE = "key_not_unique"
CODE_NO_ROWS = "no_rows"
CODE_ORPHANS_PRESENT = "orphans_present"
CODE_FANOUT_MISMATCH = "fanout_mismatch"
CODE_CARDINALITY_UNKNOWN = "cardinality_unknown"
CODE_VALUE_OVERLAP_ZERO = "value_overlap_zero"
CODE_JOIN_NO_ROWS = "join_no_rows"
CODE_JOIN_CAST_FAILED = "join_cast_failed"
CODE_COST_GUARD = "cost_guard_refused"
CODE_PROBE_FAILED = "probe_failed"
CODE_PROBE_ROLE_MISMATCH = "probe_role_mismatch"

# --- Активация `draft → active` (S84/BL-067 3.2–3.3; ADR-013 §4a.10) ---
# Префиксы исключений DB-гейта (`ctrl_0007`) — стабильный контракт: CLI разбирает
# код причины после префикса; SQL-текст исключения оператору не печатается.
ACTIVATION_REFUSED_PREFIX = "edge_activation_refused: "
GUARD_REFUSED_PREFIX = "edge_guard_refused: "
# Код, если сработал защитный триггер вне активатора (W5/W7): машинного кода у
# этих отказов нет, текст — человеческий.
CODE_GUARD_REFUSED = "guard_refused"
# Ожидаемая роль канала записи (R3): composition сверяет учётку DSN до соединения,
# адаптер — `current_user` (DSN могли подменить после валидатора Settings).
REGISTRY_WRITER_ROLE = "registry_writer"
# Код отказа по свежести источника до вызова функции активации (R1): причина —
# статус пробы S82, активация требует `ok` (fail-closed, в отличие от рантайма).
CODE_FRESHNESS_PREFIX = "freshness_"


class CheckStatus(StrEnum):
    """Статус одной проверки: passing | failing | error | skipped.

    `skipped` — проверка **не применима**: статика уже опровергла заявку
    (оператор/колонки/allowlist), и её измерение ничего не добавит. Вердикт
    `skipped` не двигает — иначе `operator != '='` давал бы `error` вместо
    честного `failing` (R7), а S84 ждёт `failing` на опровергнутой заявке.
    """

    PASSING = "passing"
    FAILING = "failing"
    ERROR = "error"
    SKIPPED = "skipped"


class Verdict(StrEnum):
    """Итог по ребру: любая error → error, иначе любая failing → failing."""

    PASSING = "passing"
    FAILING = "failing"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Одна проверка протокола: факт, причина, доказательство (только агрегаты).

    `evidence` — детерминированная часть (строки/булевы/счётчики, без времени и
    значений ключей); `measured`/`declared` — сопоставимые пары «измерили/заявлено»
    (S84 и оператор видят расхождение без чтения evidence).
    """

    name: str
    status: CheckStatus
    code: str
    evidence: dict[str, object] = field(default_factory=dict)
    measured: dict[str, int] = field(default_factory=dict)
    declared: dict[str, object] = field(default_factory=dict)

    def as_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status.value,
            "code": self.code,
            "evidence": dict(self.evidence),
            "measured": dict(self.measured),
            "declared": dict(self.declared),
        }


@dataclass(frozen=True, slots=True)
class CiReport:
    """Протокол прогона CI-гейта по одному ребру (контракт `ci_report`).

    `cost` — целые счётчики (строки/пределы), `elapsed_ms` — единственное
    недетерминированное поле внутри cost: fingerprint его исключает.
    `errors[]` несёт `check/code/sqlstate` — текст исключений не сохраняется.
    """

    edge_id: str
    edge_version: int
    verdict: Verdict
    checks: tuple[CheckResult, ...]
    snapshot_revision: str | None
    ds_id: str
    schema_name: str
    conn_ref: str
    probe_role: str
    cost: dict[str, int]
    errors: tuple[dict[str, str], ...]
    probed_at: str

    def deterministic_part(self) -> dict[str, object]:
        """Часть отчёта, обязанная совпасть при повторном прогоне (R6).

        Время исполнения и оценки `reltuples` (план/статистика, не данные) в
        fingerprint не входят: autovacuum-анализ не должен «мигать» отчётом.
        """
        cost = {
            key: value
            for key, value in self.cost.items()
            if key != "elapsed_ms" and not key.startswith("estimated_")
        }
        return {
            "version": REPORT_VERSION,
            "edge_id": self.edge_id,
            "edge_version": self.edge_version,
            "verdict": self.verdict.value,
            "checks": [check.as_json() for check in self.checks],
            "snapshot_revision": self.snapshot_revision,
            "ds_id": self.ds_id,
            "schema_name": self.schema_name,
            "conn_ref": self.conn_ref,
            "probe_role": self.probe_role,
            "cost": cost,
            "errors": [dict(error) for error in self.errors],
        }

    def fingerprint(self) -> str:
        """sha256 канонического JSON детерминированной части (идемпотентность)."""
        canonical = json.dumps(self.deterministic_part(), sort_keys=True, ensure_ascii=False)
        return sha256(canonical.encode("utf-8")).hexdigest()

    def as_json(self) -> dict[str, object]:
        payload = self.deterministic_part()
        payload["cost"] = dict(self.cost)
        payload["probed_at"] = self.probed_at
        payload["fingerprint"] = self.fingerprint()
        return payload


def decide_verdict(checks: tuple[CheckResult, ...]) -> Verdict:
    """Итог: error главнее failing; `skipped` не двигает вердикт (не применима).

    Пустой список — error (не «ок»). Если после отбрасывания `skipped` не
    осталось ни одной выполненной проверки — тоже error: «проверять было
    нечего» не равно «проверено и сходится».
    """
    if not checks:
        return Verdict.ERROR
    statuses = {check.status for check in checks}
    if CheckStatus.ERROR in statuses:
        return Verdict.ERROR
    if CheckStatus.FAILING in statuses:
        return Verdict.FAILING
    if statuses == {CheckStatus.SKIPPED}:
        return Verdict.ERROR
    return Verdict.PASSING


def check(name: str, status: CheckStatus, code: str, **kwargs: object) -> CheckResult:
    """Короткая фабрика CheckResult (порядок и имена — из CHECK_ORDER)."""
    evidence = kwargs.get("evidence")
    measured = kwargs.get("measured")
    declared = kwargs.get("declared")
    return CheckResult(
        name=name,
        status=status,
        code=code,
        evidence=dict(evidence) if isinstance(evidence, dict) else {},
        measured=dict(measured) if isinstance(measured, dict) else {},
        declared=dict(declared) if isinstance(declared, dict) else {},
    )


# --- Совместимость типов (Task 2; правило — домен) ---

# Семейства типов `information_schema.columns.data_type`: сравнение по семейству,
# а не по строке — `character varying`/`text` одинаковы по смыслу, `numeric`/
# `integer` совместимы неявным приведением. Неизвестный тип — своё «семейство»
# (совместим только сам с собой): fail-closed без угадывания.
_INT_TYPES = frozenset({"smallint", "integer", "bigint"})
_NUMERIC_TYPES = frozenset({"numeric", "decimal", "real", "double precision", "money"})
_TEXT_TYPES = frozenset({"text", "character varying", "character", "citext", "name"})
_TEMPORAL_TYPES = frozenset(
    {
        "date",
        "timestamp without time zone",
        "timestamp with time zone",
        "time without time zone",
        "time with time zone",
        "interval",
    }
)

_FAMILY_INT = "int"
_FAMILY_NUMERIC = "numeric"
_FAMILY_TEXT = "text"
_FAMILY_UUID = "uuid"
_FAMILY_BOOL = "bool"
_FAMILY_TEMPORAL = "temporal"
_FAMILY_JSON = "json"
_FAMILY_BYTEA = "bytea"
_FAMILY_UNKNOWN = "unknown"

# Семейства, которые приводятся к тексту осмысленно (cast-retry join-probe):
# json/bytea не включаем — текстовое сравнение их представлений не доказывает
# связь и раздувает FALSE-пересечения.
_TEXT_CASTABLE = frozenset(
    {_FAMILY_INT, _FAMILY_NUMERIC, _FAMILY_TEXT, _FAMILY_UUID, _FAMILY_BOOL, _FAMILY_TEMPORAL}
)


def type_family(data_type: str) -> str:
    """`information_schema.data_type`/`udt_name` → семейство для правила совместимости."""
    normalized = data_type.strip().lower()
    if normalized in _INT_TYPES:
        return _FAMILY_INT
    if normalized in _NUMERIC_TYPES:
        return _FAMILY_NUMERIC
    if normalized in _TEXT_TYPES:
        return _FAMILY_TEXT
    if normalized in _TEMPORAL_TYPES:
        return _FAMILY_TEMPORAL
    if normalized == _FAMILY_UUID:
        return _FAMILY_UUID
    if normalized in {"boolean", "bool"}:
        return _FAMILY_BOOL
    if normalized in {_FAMILY_JSON, "jsonb"}:
        return _FAMILY_JSON
    return normalized if normalized in {_FAMILY_BYTEA} else _FAMILY_UNKNOWN


def types_compatible(left_type: str, right_type: str) -> str:
    """Пара типов ключа → CODE_TYPES_COMPATIBLE / CAST_REQUIRED / TYPE_INCOMPATIBLE.

    Правило v1: одно семейство — совместимо; int↔numeric — совместимо (неявное
    приведение); скаляр↔text — cast-retry (join-probe подтвердит данными);
    остальное — несовместимо. Несовместимость — `failing` статики: проба
    источником не может доказать заявку о связи разных по смыслу типов.
    """
    left_family = type_family(left_type)
    right_family = type_family(right_type)
    if left_family == right_family:
        return CODE_TYPES_COMPATIBLE
    pair = {left_family, right_family}
    if pair == {_FAMILY_INT, _FAMILY_NUMERIC}:
        return CODE_TYPES_COMPATIBLE
    # Cast-retry — только когда одна сторона текст: `::text` осмыслен для
    # скаляра, но uuid↔int и json↔text текстовым сравнением связь не докажут.
    if left_family == _FAMILY_TEXT or right_family == _FAMILY_TEXT:
        other = right_family if left_family == _FAMILY_TEXT else left_family
        if other in _TEXT_CASTABLE:
            return CODE_TYPES_CAST_REQUIRED
    return CODE_TYPE_INCOMPATIBLE


# --- Кардинальность: какие стороны обязаны быть уникальны, где искать сирот ---

_CARDINALITY_SHAPES = {
    "1:n": (True, False),
    "n:1": (False, True),
    "1:1": (True, True),
    "n:m": (False, False),
}

# «Много»-сторона ребра: там живут повторные строки и сироты (ADR-006 §4.2/§4.7).
_MANY_SIDES = {
    "1:n": ("right",),
    "n:1": ("left",),
    "1:1": ("left", "right"),
    "n:m": ("left", "right"),
}


def parse_cardinality(cardinality: str) -> str | None:
    """Нормализованная кардинальность из ребра; неизвестная форма — None (error)."""
    normalized = "".join(cardinality.strip().lower().split())
    return normalized if normalized in _CARDINALITY_SHAPES else None


def unique_sides(cardinality: str) -> tuple[str, ...]:
    """Стороны, ключ которых обязан быть уникален (сторона «1»)."""
    normalized = parse_cardinality(cardinality)
    if normalized is None:
        return ()
    left_unique, right_unique = _CARDINALITY_SHAPES[normalized]
    sides: list[str] = []
    if left_unique:
        sides.append("left")
    if right_unique:
        sides.append("right")
    return tuple(sides)


def orphans_required(cardinality: str) -> tuple[str, ...]:
    """Стороны, где сироты ломают заявку: «много»-сторона (потомки без родителя)."""
    normalized = parse_cardinality(cardinality)
    return _MANY_SIDES.get(normalized or "", ())


def fanout_matches(
    cardinality: str, left_max_per_key: int, right_max_per_key: int
) -> tuple[bool, dict[str, object]]:
    """Сверка измеренного fan-out с заявленной формой **в обе стороны** (Task 3).

    Возврат — (совпало, ожидание): для `1:n` левый ключ уникален и справа есть
    повторы; `n:1` — зеркально; `1:1` — обе стороны уникальны; `n:m` — повторы
    с обеих сторон. Заявленная `1:n` при измеренной `1:1` — расхождение (дрейф
    схемы/данных виден, ловушка S83-3).
    """
    normalized = parse_cardinality(cardinality)
    if normalized is None:
        return False, {"expected": "unknown", "cardinality": cardinality}
    left_unique, right_unique = _CARDINALITY_SHAPES[normalized]
    left_ok = left_max_per_key == 1 if left_unique else left_max_per_key > 1
    right_ok = right_max_per_key == 1 if right_unique else right_max_per_key > 1
    return left_ok and right_ok, {
        "expected": normalized,
        "left": "unique" if left_unique else "many",
        "right": "unique" if right_unique else "many",
    }


# --- Входы политики: факты ребра, снимка и проб (DTO, без IO) ---


@dataclass(frozen=True, slots=True)
class EdgeDefinition:
    """Строка реестра `agent_relationships` в форме, нужной проверкам."""

    edge_id: str
    version: int
    status: str
    left_table: str
    left_columns: tuple[str, ...]
    right_table: str
    right_columns: tuple[str, ...]
    join_operator: str
    join_type: str
    cardinality: str


@dataclass(frozen=True, slots=True)
class TableFacts:
    """Метаданные таблицы из текущего снимка: колонки→типы и объявленные ключи."""

    table: str
    columns: dict[str, str]
    unique_keys: tuple[tuple[str, ...], ...] = ()

    def has_columns(self, names: tuple[str, ...]) -> bool:
        return all(name in self.columns for name in names)

    def unique_key_exact(self, names: tuple[str, ...]) -> bool:
        """UNIQUE/PK ровно по этим колонкам (порядок не значим, надмножество не считается)."""
        target = set(names)
        return any(set(key) == target for key in self.unique_keys)


@dataclass(frozen=True, slots=True)
class SideMeasurement:
    """Измерение стороны на источнике: строки и максимум строк на значение ключа."""

    table: str
    rows: int
    max_per_key: int


@dataclass(frozen=True, slots=True)
class OrphanMeasurement:
    """Сироты стороны: строки без пары в другой таблице по ключу ребра."""

    table: str
    rows: int
    orphans: int


@dataclass(frozen=True, slots=True)
class OverlapMeasurement:
    """Value-overlap по детерминированной выборке ключа: покрыто matched из sampled.

    `cast_retry` — сравнение шло через `::text` (несовместимые типы): доля
    считается по текстовым представлениям, как и join-probe с retry.
    """

    sampled: int
    matched: int
    cast_retry: bool = False


@dataclass(frozen=True, slots=True)
class JoinProbeMeasurement:
    """Join-probe: вернулась ли строка и потребовался ли cast-retry (`::text`)."""

    found: bool
    cast_retry: bool


def _side_facts(
    edge: EdgeDefinition, facts: dict[str, TableFacts]
) -> tuple[TableFacts, TableFacts]:
    return facts[edge.left_table], facts[edge.right_table]


def operator_check(edge: EdgeDefinition) -> CheckResult:
    """`join_operator = '='` — контракт v1 (BL-050(c)); иной оператор не активируется."""
    if edge.join_operator.strip() == SUPPORTED_JOIN_OPERATOR:
        return check(CHECK_OPERATOR, CheckStatus.PASSING, CODE_OK)
    return check(
        CHECK_OPERATOR,
        CheckStatus.FAILING,
        CODE_OPERATOR_UNSUPPORTED,
        declared={"join_operator": edge.join_operator},
    )


def columns_check(edge: EdgeDefinition, facts: dict[str, TableFacts]) -> CheckResult:
    """Колонки ключа существуют в снимке обеих таблиц (Task 2).

    Сначала форма ключа: обе стороны непусты и длины массивов совпадают. Иначе
    `zip` в проверках типов/пробах сравнил бы только первые `min(len)` пар, и
    заявка «равенство по N колонкам» получила бы `passing` без проверки хвоста
    (Critical ревью S83).
    """
    if (
        not edge.left_columns
        or not edge.right_columns
        or len(edge.left_columns) != len(edge.right_columns)
    ):
        return check(
            CHECK_COLUMNS,
            CheckStatus.FAILING,
            CODE_COLUMN_COUNT_MISMATCH,
            evidence={
                "left_columns": len(edge.left_columns),
                "right_columns": len(edge.right_columns),
            },
        )
    missing: dict[str, list[str]] = {}
    for side, table, columns in (
        ("left", edge.left_table, edge.left_columns),
        ("right", edge.right_table, edge.right_columns),
    ):
        table_facts = facts.get(table)
        absent = (
            list(columns)
            if table_facts is None
            else [name for name in columns if name not in table_facts.columns]
        )
        if absent:
            missing[side] = absent
    if not missing:
        return check(CHECK_COLUMNS, CheckStatus.PASSING, CODE_OK)
    return check(
        CHECK_COLUMNS,
        CheckStatus.FAILING,
        CODE_COLUMN_MISSING,
        evidence={"missing": missing},
    )


def types_check(edge: EdgeDefinition, facts: dict[str, TableFacts]) -> CheckResult:
    """Совместимость типов пар ключа; cast-required — passing с явной пометкой.

    Несовпадение длин ключей — `failing` и здесь (defense in depth): проверка типов
    не имеет права молча сравнивать только префикс пар.
    """
    if (
        not edge.left_columns
        or not edge.right_columns
        or len(edge.left_columns) != len(edge.right_columns)
    ):
        return check(
            CHECK_TYPES,
            CheckStatus.FAILING,
            CODE_COLUMN_COUNT_MISMATCH,
            evidence={
                "left_columns": len(edge.left_columns),
                "right_columns": len(edge.right_columns),
            },
        )
    left_facts, right_facts = _side_facts(edge, facts)
    pairs: list[dict[str, object]] = []
    incompatible = False
    cast_required = False
    for index, (left_column, right_column) in enumerate(
        zip(edge.left_columns, edge.right_columns, strict=True)
    ):
        left_type = left_facts.columns.get(left_column, "")
        right_type = right_facts.columns.get(right_column, "")
        result = types_compatible(left_type, right_type)
        incompatible = incompatible or result == CODE_TYPE_INCOMPATIBLE
        cast_required = cast_required or result == CODE_TYPES_CAST_REQUIRED
        pairs.append(
            {
                "pair": index,
                "left": left_type,
                "right": right_type,
                "result": result,
            }
        )
    evidence = {"pairs": pairs}
    if incompatible:
        return check(CHECK_TYPES, CheckStatus.FAILING, CODE_TYPE_INCOMPATIBLE, evidence=evidence)
    code = CODE_TYPES_CAST_REQUIRED if cast_required else CODE_TYPES_COMPATIBLE
    return check(CHECK_TYPES, CheckStatus.PASSING, code, evidence=evidence)


def key_declared_check(
    edge: EdgeDefinition, facts: dict[str, TableFacts], *, side: str
) -> tuple[bool, CheckResult]:
    """Объявлен ли на стороне «1» PK/UNIQUE ровно по ключу ребра (иначе — измеряем).

    Возврат — (объявлено, результат для `key_declared`). Объявленный ключ —
    единственная законная замена полному COUNT для уникальности (R8).
    """
    table, columns = (
        (edge.left_table, edge.left_columns)
        if side == "left"
        else (edge.right_table, edge.right_columns)
    )
    table_facts = facts[table]
    declared = table_facts.unique_key_exact(columns)
    declared_payload = {"side": side, "columns": list(columns), "columns_known": True}
    measured: dict[str, int] = {}
    if declared:
        return True, check(
            CHECK_KEY_DECLARED,
            CheckStatus.PASSING,
            CODE_UNIQUE_DECLARED,
            evidence={"declared": [side]},
            declared=declared_payload,
        )
    return False, check(
        CHECK_KEY_DECLARED,
        CheckStatus.PASSING,
        CODE_UNIQUE_NOT_DECLARED,
        evidence={"declared": []},
        measured=measured,
        declared=declared_payload,
    )


def declared_keys_check(
    edge: EdgeDefinition, facts: dict[str, TableFacts]
) -> tuple[CheckResult, dict[str, bool]]:
    """Единая проверка `key_declared` по сторонам «1» и карта сторон (R2/DRY).

    Composition только вызывает — агрегация сторон живёт в domain, иначе unit-тесты
    бьют по функции, которой production не пользуется (Important ревью S83).
    """
    sides = unique_sides(edge.cardinality)
    if not sides:
        return check(CHECK_KEY_DECLARED, CheckStatus.PASSING, CODE_OK), {}
    declared: dict[str, bool] = {}
    for side in sides:
        declared[side] = key_declared_check(edge, facts, side=side)[0]
    declared_sides = [side for side, value in declared.items() if value]
    code = CODE_UNIQUE_DECLARED if len(declared_sides) == len(sides) else CODE_UNIQUE_NOT_DECLARED
    return (
        check(
            CHECK_KEY_DECLARED,
            CheckStatus.PASSING,
            code,
            evidence={"declared": declared_sides},
            declared={"cardinality": edge.cardinality, "unique_sides": list(sides)},
        ),
        declared,
    )


def uniqueness_check(
    cardinality: str,
    measurements: dict[str, SideMeasurement],
    declared_unique: dict[str, bool],
) -> CheckResult:
    """Уникальность ключа стороны «1»: PK/UNIQUE снимка или полный COUNT (R8)."""
    sides = unique_sides(cardinality)
    if not sides:
        return check(CHECK_UNIQUENESS, CheckStatus.PASSING, CODE_OK, evidence={"sides": []})
    evidence: dict[str, object] = {}
    measured: dict[str, int] = {}
    for side in sides:
        if declared_unique.get(side):
            evidence[f"{side}_source"] = "snapshot"
            continue
        measurement = measurements.get(side)
        if measurement is None:
            return check(
                CHECK_UNIQUENESS,
                CheckStatus.ERROR,
                CODE_PROBE_FAILED,
                evidence={"side": side},
            )
        if measurement.rows == 0:
            return check(
                CHECK_UNIQUENESS,
                CheckStatus.ERROR,
                CODE_NO_ROWS,
                evidence={"side": side},
            )
        measured[f"{side}_max_per_key"] = measurement.max_per_key
        evidence[f"{side}_source"] = "count"
        if measurement.max_per_key > 1:
            evidence["duplicate_side"] = side
            return check(
                CHECK_UNIQUENESS,
                CheckStatus.FAILING,
                CODE_KEY_NOT_UNIQUE,
                evidence=evidence,
                measured=measured,
                declared={"cardinality": cardinality, "unique_sides": list(sides)},
            )
    return check(
        CHECK_UNIQUENESS,
        CheckStatus.PASSING,
        CODE_OK,
        evidence=evidence,
        measured=measured,
        declared={"cardinality": cardinality, "unique_sides": list(sides)},
    )


def orphans_check(
    cardinality: str,
    measurements: dict[str, OrphanMeasurement],
    declared_unique: dict[str, bool],
) -> CheckResult:
    """Доля сирот стороны «многих»: сирота ломает inner-связь заявки (Task 3)."""
    sides = orphans_required(cardinality)
    if not sides:
        return check(CHECK_ORPHANS, CheckStatus.PASSING, CODE_OK)
    evidence: dict[str, object] = {}
    measured: dict[str, int] = {}
    failing_side: str | None = None
    for side in sides:
        measurement = measurements.get(side)
        if measurement is None:
            return check(
                CHECK_ORPHANS,
                CheckStatus.ERROR,
                CODE_PROBE_FAILED,
                evidence={"side": side},
            )
        if measurement.rows == 0:
            return check(CHECK_ORPHANS, CheckStatus.ERROR, CODE_NO_ROWS, evidence={"side": side})
        measured[f"{side}_rows"] = measurement.rows
        measured[f"{side}_orphans"] = measurement.orphans
        evidence[f"{side}_orphans"] = measurement.orphans
        evidence[f"{side}_rows"] = measurement.rows
        if measurement.orphans > 0:
            failing_side = side
    declared = {"cardinality": cardinality, "many_sides": list(sides)}
    if failing_side is not None:
        evidence["orphan_side"] = failing_side
        return check(
            CHECK_ORPHANS,
            CheckStatus.FAILING,
            CODE_ORPHANS_PRESENT,
            evidence=evidence,
            measured=measured,
            declared=declared,
        )
    return check(
        CHECK_ORPHANS,
        CheckStatus.PASSING,
        CODE_OK,
        evidence=evidence,
        measured=measured,
        declared=declared,
    )


def fanout_check(cardinality: str, measurements: dict[str, SideMeasurement]) -> CheckResult:
    """Измеренный fan-out против `cardinality` в обе стороны (Task 3)."""
    left = measurements.get("left")
    right = measurements.get("right")
    if left is None or right is None:
        return check(CHECK_FANOUT, CheckStatus.ERROR, CODE_PROBE_FAILED)
    if left.rows == 0 or right.rows == 0:
        return check(CHECK_FANOUT, CheckStatus.ERROR, CODE_NO_ROWS)
    matches, declared = fanout_matches(cardinality, left.max_per_key, right.max_per_key)
    measured = {
        "left_max_per_key": left.max_per_key,
        "right_max_per_key": right.max_per_key,
    }
    if declared.get("expected") == "unknown":
        return check(
            CHECK_FANOUT,
            CheckStatus.ERROR,
            CODE_CARDINALITY_UNKNOWN,
            measured=measured,
            declared=declared,
        )
    if not matches:
        return check(
            CHECK_FANOUT,
            CheckStatus.FAILING,
            CODE_FANOUT_MISMATCH,
            measured=measured,
            declared=declared,
        )
    return check(
        CHECK_FANOUT,
        CheckStatus.PASSING,
        CODE_OK,
        measured=measured,
        declared=declared,
    )


def value_overlap_check(measurement: OverlapMeasurement | None) -> CheckResult:
    """Связность данными: нулевое покрытие ключа — `failing` (I-1, Task 4)."""
    if measurement is None:
        return check(CHECK_VALUE_OVERLAP, CheckStatus.ERROR, CODE_PROBE_FAILED)
    measured = {"sampled": measurement.sampled, "matched": measurement.matched}
    evidence = {"cast_retry": measurement.cast_retry}
    if measurement.sampled == 0:
        return check(CHECK_VALUE_OVERLAP, CheckStatus.ERROR, CODE_NO_ROWS, measured=measured)
    if measurement.matched == 0:
        return check(
            CHECK_VALUE_OVERLAP,
            CheckStatus.FAILING,
            CODE_VALUE_OVERLAP_ZERO,
            evidence=evidence,
            measured=measured,
        )
    return check(
        CHECK_VALUE_OVERLAP, CheckStatus.PASSING, CODE_OK, evidence=evidence, measured=measured
    )


def join_probe_check(measurement: JoinProbeMeasurement | None) -> CheckResult:
    """Join-probe: связь подтверждена строкой; cast-retry — допустимый успех (I-1)."""
    if measurement is None:
        return check(CHECK_JOIN_PROBE, CheckStatus.ERROR, CODE_PROBE_FAILED)
    evidence = {"cast_retry": measurement.cast_retry}
    if not measurement.found:
        return check(CHECK_JOIN_PROBE, CheckStatus.FAILING, CODE_JOIN_NO_ROWS, evidence=evidence)
    return check(CHECK_JOIN_PROBE, CheckStatus.PASSING, CODE_OK, evidence=evidence)


@dataclass(frozen=True, slots=True)
class ProbeBundle:
    """Итог проб одного ребра: измерения, безопасные ошибки, счётчики стоимости.

    `errors` — `{check, code, sqlstate}` без текстов исключений (R5); отсутствие
    измерения при наличии ошибки — зависимые проверки станут `error` (R7).
    `cost` — целые: строки, пределы, счётчики операторов; `elapsed_ms` и оценки
    `estimated_*` вне fingerprint (R6).
    """

    sides: dict[str, SideMeasurement] = field(default_factory=dict)
    orphans: dict[str, OrphanMeasurement] = field(default_factory=dict)
    overlap: OverlapMeasurement | None = None
    join_probe: JoinProbeMeasurement | None = None
    errors: tuple[dict[str, str], ...] = ()
    cost: dict[str, int] = field(default_factory=dict)
    role: str = ""
    cast_required: bool = False
