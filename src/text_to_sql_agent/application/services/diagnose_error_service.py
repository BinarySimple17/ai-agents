"""Сервис diagnose_error — разбор ошибки + подсказка регенерации (feat-014, S14).

Вход ретрай-цикла M1 (D-016, ADR-007 §4.1) на FSM-визитах: после SQL-ошибки
(S13), вердикта валидатора (S11 «галлюцинация») или probe-подозрения на
потерянный джойн разбирает сбой и даёт ПОДСКАЗКУ регенерации — она уходит в
retry-контекст generate_sql (вместе с последним SQL), не «патч» SQL: SQL пишет
только генератор (Ловушка 5 плана S14).

Три контура классификации (S33, аудит A3/A4 — решение о ретрае ТОЛЬКО КОД):
- **Futile (код, без LLM)** — классы, при которых регенерация БЕСПОЛЕЗНА:
  права (permission_denied/read_only/acl_denied — ADR-005: модель не
  «уговаривает» валидатор/RLS) и недоступное хранилище (connection — S00-8).
  Решение «повтор бессмыслен» — КОДА, не поле модели: security-исход не
  делегируется LLM (fail-closed).
- **Semantics (код, без LLM, S33 A4)** — «объекта не существует» (колонка/
  таблица/функция; класс SQLFailureClass.SEMANTICS с уровня БД и
  validate_hallucination): причина известна коду — подсказку строит код из
  фактов (тексты БД из error["detail"], нарушения валидатора, каталог колонок
  таблиц плана). LLM-подсказка при temperature 0 без новых имён повторяла бы
  тот же SQL детерминированно (hw-05: три одинаковые диагностики).
- **LLM-разбор (qwen, cheap — ADR-007 §4.2)** — прочий syntax/таймаут/пустой
  результат: модель возвращает класс + короткую подсказку одним абзацем
  (structured output через тул — ADR-008 слой 2). Enum тула НЕ СОДЕРЖИТ
  futile-классов: модель не может задать бесполезный класс — приёмка отклоняет
  такой выход как невалидный (M1-ретрай), ``retry_futile`` для LLM-верdicta
  всегда False по построению (A3: решение принадлежит коду, не модели).

Ретраи M1 (невалидный выход тулa → повтор): попытка 1–2 — cheap, попытка 3 —
эскалация cheap→mid при остатке бюджета выше резерва (шов ruling Q7 ARCH-GATE
S09 — тот же, что plan_joins/clarify/generate_sql). Шлюз недоступен — честный
«разбор не удался» (узел не назначит ретрай: деградация — валидный исход).
"""

import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from text_to_sql_agent.application.ports.llm_provider import (
    LLMProvider,
    LLMProviderError,
    LLMResponse,
    Role,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.services.m1_policy import (
    ESCALATION_ATTEMPT,
    ESCALATION_RESERVE_ROUBLES,
    MAX_ATTEMPTS,
    ROLE_UP,
    clamp_visit_limit,
    visit_limit_note,
)
from text_to_sql_agent.domain.sql_validation import has_star_grant

# --- Классы разбора (домен диагностики; имя SQLFailureClass сохраняется) ---


class DiagnoseClass(StrEnum):
    """Класс сбоя для ретрай-политики: ретрабельные vs бесполезные повторы."""

    SYNTAX = "syntax"  # разбор/синтаксис — ретрай оправдан
    SEMANTICS = "semantics"  # не существует/неверная колонка — переписать выборку
    TIMEOUT = "timeout"  # тяжёлый запрос — ужать
    EMPTY = "empty"  # пустой результат/потерянный джойн — проверить фильтры/связь
    PERMISSIONS = "permissions"  # права/RLS — регенерация бессмысленна (ADR-005)
    CONNECTION = "connection"  # хранилище недоступно — регенерация бессмысленна


# Классы, при которых ретрай генерации не назначается — решение КОДА.
# permissions — ADR-005 («модель не уговорит валидатор»); connection — S00-8
# (инфраструктурный сбой чинится не переписыванием SQL).
_FUTILE_CLASSES: frozenset[DiagnoseClass] = frozenset(
    {DiagnoseClass.PERMISSIONS, DiagnoseClass.CONNECTION}
)

# Классы, доступные модели в туле report_diagnosis (A3/S33): enum тула БЕЗ
# futile-классов — модель не может задать бесполезный класс; SEMANTICS тоже
# вне тула (подсказку строит код из фактов — контур 2). Приёмка отклоняет
# выход с классом вне множества (M1-ретрай) — enforcement в коде, не в схеме.
_LLM_TOOL_CLASSES: frozenset[DiagnoseClass] = frozenset(
    {DiagnoseClass.SYNTAX, DiagnoseClass.TIMEOUT, DiagnoseClass.EMPTY}
)

# Пред-классфикация сырья: класс ошибки state.error (SQLFailureClass S13,
# вердикт валидатора S11, «empty» — probe S14) → домен диагностики.
# «validate_hallucination» — семантика (модель назвала несуществующее);
# «empty» — пустой результат (LLM-разбор: фильтры или связь);
# «generation» — битый выход генератора (ruling R3 ARCH-GATE: до diagnose не
# доходит — ребро generate_sql → retry_generate_sql, но карта полная).
_DETERMINISTIC_MAP: dict[str, DiagnoseClass] = {
    "permission_denied": DiagnoseClass.PERMISSIONS,
    "read_only": DiagnoseClass.PERMISSIONS,
    "acl_denied": DiagnoseClass.PERMISSIONS,
    "connection": DiagnoseClass.CONNECTION,
    "validate_hallucination": DiagnoseClass.SEMANTICS,
    "syntax": DiagnoseClass.SYNTAX,
    # «Объекта нет» с уровня БД (A4/S33): регенерация оправдана, но подсказку
    # строит код из фактических колонок мира (Task 3) — не температура модели
    "semantics": DiagnoseClass.SEMANTICS,
    "timeout": DiagnoseClass.TIMEOUT,
    "empty": DiagnoseClass.EMPTY,
    "generation": DiagnoseClass.SEMANTICS,
}

# Механические подсказки futile-классов (LLM не тратится): текст для трейса/
# диагностического поля, не патч SQL
_PERMISSIONS_HINT = (
    "часть данных недоступна по правам — регенерация SQL не изменит вердикт (ADR-005)"
)
_CONNECTION_HINT = "хранилище недоступно — регенерация не поможет, повторите запрос позже (S00-8)"

# Подсказка semantics — КОД из фактов (A4/S33): модель не видела фактических
# имён — при temperature 0 она детерминированно повторяет тот же SQL (hw-05:
# три одинаковые диагностики 614→167 токенов); факты несут то, чего модель
# не видела (реальные имена/колонки)
_SEMANTICS_HINT_TEMPLATE = (
    "объект, названный в запросе, не существует в доступных данных — "
    "перепиши выборку по фактическим именам: {facts}"
)


class _ColumnsCatalogCallable(Protocol):
    """Шов каталога колонок (S33 A4/R2): bound-метод PermissionStore.columns_catalog."""

    def __call__(self, tables: frozenset[str]) -> Mapping[str, Collection[str]]: ...


def _granted_columns(
    permissions: Mapping[str, Sequence[str]],
    table: str,
    catalog: Mapping[str, Collection[str]],
) -> tuple[str, ...]:
    """Колонки таблицы, видимые ЭТОМУ пользователю (ревью S33 I-1, ловушка 1).

    '*' → каталог (пользователь видит таблицу целиком); явный список → сам
    список (уже сужение гранта, каталог не читается); таблицы нет в правах →
    пусто — имена за пределами гранта во внешний LLM не отдаются
    (defense-in-depth против дрейфа skeleton). Предикат гранта — доменный
    has_star_grant (ревью re-M-4: одна семантика в одном месте).
    """
    if table not in permissions:
        return ()
    if has_star_grant(permissions, table):
        return tuple(catalog.get(table) or ())
    return tuple(permissions[table])


def _semantics_hint(
    validation_issues: tuple[str, ...] | list[str],
    error_detail: str | None,
    plan_tables: frozenset[str] | None,
    columns_catalog: _ColumnsCatalogCallable | None,
    permissions: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Подсказка semantics — КОД из фактов (A4/S33, ловушка 2: подсказка несёт
    то, чего модель не видела).

    Источники фактов по убыванию специфичности (ревью S33 I-1): нарушения
    валидатора (уже содержат фактические колонки мира — каталог при их
    построении читал validate_sql) подавляют ВСЕ остальные источники — при
    непустых issues фактов больше не нужно и шов каталога не читается; при
    пустых issues сырой текст БД (error["detail"] — реальные имена из
    сообщения СУБД) и раздел «доступные колонки» дополняют друг друга —
    каталог колонок таблиц плана (R2 S33 — тот же стык, что у validate_sql)
    читается только по '*'-таблицам, сбой чтения не роняет разбор (подсказка
    без раздела, честный fallback). Имена — ТОЛЬКО из мира пользователя
    (ловушка 1, ревью I-1): раздел строится из прав — '*' показывает каталог,
    явный список показывает сам себя, таблицы вне прав не показываются вовсе.
    """
    parts: list[str] = []
    parts.extend(str(issue) for issue in validation_issues)
    if not validation_issues:
        # Специфичность: issues уже несут имена мира — остальные источники
        # избыточны, шов не читается (одно соединение меньше, ревью I-1)
        if error_detail:
            parts.append(f"текст БД: {error_detail}")
        if plan_tables and permissions is not None:
            star_tables = frozenset(t for t in plan_tables if has_star_grant(permissions, t))
            catalog: Mapping[str, Collection[str]] = {}
            if star_tables and columns_catalog is not None:
                try:
                    catalog = columns_catalog(star_tables)
                except RightsUnavailableError:
                    catalog = {}
            listed = "; ".join(
                f"{table}: {', '.join(sorted(_granted_columns(permissions, table, catalog)))}"
                for table in sorted(plan_tables)
                if _granted_columns(permissions, table, catalog)
            )
            if listed:
                parts.append(f"доступные колонки таблиц плана — {listed}")
    return _SEMANTICS_HINT_TEMPLATE.format(facts="; ".join(parts) or "уточните имена объектов")


# --- Правило v1 перепланирования (S34, ADR-002 v1.8): ребро diagnose_error → plan_joins ---

# Решение о перепланировании — КОД: модель имя узла не возвращает (ADR-002);
# флаг ставит узел diagnose_error только в детерминированном контуре semantics
# при исчерпании fuse генератора (ruling R2 ARCH-GATE S34).

# Подсказка планёру на повторном входе (S34 Task 3) — имена ТОЛЬКО из мира
# пользователя (replan = объект существует в правах/каталоге — S9-инвариант
# соблюдён по построению)
_REPLAN_HINT_COLUMN = (
    "в плане нет таблицы с колонкой {name} — объект есть среди доступных данных "
    "вне плана; построй план заново, включив нужные данные"
)
_REPLAN_HINT_TABLE = (
    "в плане нет таблицы {name} — объект есть среди доступных данных вне плана; "
    "построй план заново, включив нужные данные"
)

# Парсер «отсутствующего объекта» (ruling R2 ARCH-GATE S34): детерминированный,
# не LLM. Источники по убыванию специфичности (прецедент _semantics_hint):
# нарушения валидатора (нормализованный текст — sql_validation) подавляют сырой
# текст СУБД (error["detail"] — execute_sql, psycopg):
#   «таблица X вне плана — …» (_check_skeleton: таблица мира вне скелета);
#   «колонка X отсутствует в мире агента — …» (_check_columns: все '*'-кандидаты
#     запроса опровергнуты каталогом — X может жить в таблице вне плана);
#   `relation "X" does not exist` / `column "Y" does not exist` (текст СУБД).
_VALIDATOR_TABLE_OUTSIDE_PLAN_RE = re.compile(r"таблица\s+(\S+)\s+вне плана")
_VALIDATOR_COLUMN_MISSING_RE = re.compile(r"колонка\s+(\S+)\s+отсутствует в мире агента")
_PG_RELATION_MISSING_RE = re.compile(r'relation\s+"?([A-Za-z_][\w.]*)"?\s+does not exist')
_PG_COLUMN_MISSING_RE = re.compile(
    r'column\s+"?([A-Za-z_][\w.]*)"?\s+'
    r'(?:of relation\s+"?[A-Za-z_][\w.]*"?\s+)?'
    r"does not exist"
)


class ReplanDecision(BaseModel):
    """Вердикт правила v1 перепланирования (S34): флаг ставит КОД, не модель.

    ``replan`` — только «объект есть в мире пользователя, но не в таблицах
    плана» (план не может дать нужное); остальные исходы — False с reason для
    трейса (S9: оператору, не пользователю).
    """

    model_config = ConfigDict(frozen=True)

    replan: bool = False
    object_kind: str | None = None  # "table" | "column"
    missing_object: str | None = None
    reason: str = ""


def bare_name(name: str) -> str:
    """Bare-имя объекта: квалификатор схемы/алиаса срезается (план несёт bare-имена —
    единая нормализация с валидатором: sql_validation._check_skeleton). Публичная:
    ту же нормализацию применяет узел (`_plan_tables`, BL-066.1) — один источник."""
    return name.split(".")[-1].strip().lower()


def extract_missing_object(
    error_detail: str | None, validation_issues: Sequence[str]
) -> tuple[str, str] | None:
    """Отсутствующий объект из фактов: (kind, имя как в источнике) или None.

    kind — "table" | "column". Неопознанная фактура — None: перепланирование
    не назначается (fail-closed, честный degrade по текущим рёбрам).
    """
    for issue in validation_issues:
        match = _VALIDATOR_TABLE_OUTSIDE_PLAN_RE.search(issue)
        if match:
            return "table", match.group(1)
        match = _VALIDATOR_COLUMN_MISSING_RE.search(issue)
        if match:
            return "column", match.group(1)
    if error_detail:
        # Колонка проверяется ПЕРВОЙ (BL-066.2): PG-форма `column "x" of
        # relation "y" does not exist` содержит и relation-фразу — relation-
        # правило, будучи первым, вернуло бы таблицу и потеряло объект-колонку.
        match = _PG_COLUMN_MISSING_RE.search(error_detail)
        if match:
            return "column", match.group(1)
        match = _PG_RELATION_MISSING_RE.search(error_detail)
        if match:
            return "table", match.group(1)
    return None


def _column_in_tables(
    column: str,
    qualifier: str | None,
    tables: Collection[str],
    permissions: Mapping[str, Sequence[str]],
    catalog: Mapping[str, Collection[str]],
) -> bool:
    """Колонка входит в granted-колонки хоть одной из таблиц (S9: имена из мира).

    Квалификатор «таблица.колонка» — подсказка таблицы; если под ней колонка
    не нашлась, квалификатор мог быть алиасом генератора — bare-поиск по всем
    таблицам (алиасы SQL резолвятся к реальным именам — S10).
    """
    scoped = [t for t in tables if qualifier is None or bare_name(t) == qualifier]
    if scoped and any(column in _granted_columns(permissions, t, catalog) for t in scoped):
        return True
    if qualifier is None:
        return False
    return any(column in _granted_columns(permissions, t, catalog) for t in tables)


def _classify_missing_object(
    kind: str,
    name: str,
    plan_tables: frozenset[str],
    permissions: Mapping[str, Sequence[str]],
    catalog: Mapping[str, Collection[str]],
) -> ReplanDecision:
    """Правило v1 (S34): объект в мире, но вне таблиц плана → перепланирование.

    «В мире» — права пользователя (S00 контракт 3, deny-by-default) + каталог
    по '*'-таблицам; «в плане» — таблицы скелета. Объект в таблицах плана —
    ошибка генератора (перепланирование не назначается: попытки исчерпаны,
    исход прежний); объекта нет нигде — галлюцинация (как прежде).
    """
    bare = bare_name(name)
    qualifier = name.split(".")[0].strip().lower() if "." in name else None
    world_tables = tuple(permissions)
    if kind == "table":
        in_plan = bare in plan_tables
        in_world = any(bare_name(t) == bare for t in world_tables)
    else:
        in_plan = _column_in_tables(bare, qualifier, plan_tables, permissions, catalog)
        in_world = _column_in_tables(bare, qualifier, world_tables, permissions, catalog)
    if in_world and not in_plan:
        return ReplanDecision(
            replan=True,
            object_kind=kind,
            missing_object=bare,
            reason="объект вне таблиц плана, но в мире пользователя — план не может дать нужное",
        )
    if in_plan:
        return ReplanDecision(
            object_kind=kind,
            missing_object=bare,
            reason="объект в таблицах плана — перепланирование не назначается (исход прежний)",
        )
    return ReplanDecision(
        object_kind=kind,
        missing_object=bare,
        reason="объекта нет в мире пользователя — галлюцинация (как сейчас)",
    )


def replan_hint(decision: ReplanDecision) -> str:
    """Подсказка планёру на повторном входе (S34 Task 3) — из вердикта правила v1."""
    if decision.object_kind == "table":
        return _REPLAN_HINT_TABLE.format(name=decision.missing_object)
    return _REPLAN_HINT_COLUMN.format(name=decision.missing_object)


# --- Тул structured output (ADR-008 слой 2) ---

_DIAG_TOOL_NAME = "report_diagnosis"
_DIAG_TOOL_SPEC: dict[str, object] = {
    "type": "function",
    "function": {
        "name": _DIAG_TOOL_NAME,
        "description": (
            "Разбор ошибки выполнения SQL. Вызывается ровно один раз: класс ошибки "
            "и короткая подсказка регенерации (что исправить при переписывании "
            "запроса, одним абзацем)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "error_class": {
                    "type": "string",
                    # A3/S33: enum без futile-классов и без semantics — модель
                    # не влияет на решение о ретрае; невалидный класс отклоняет
                    # приёмка (ValueError → M1-ретрай), не поле модели
                    "enum": sorted(item.value for item in _LLM_TOOL_CLASSES),
                    "description": "Класс ошибки: синтаксис/таймаут/пустой результат.",
                },
                "regeneration_hint": {
                    "type": "string",
                    "description": "Подсказка регенерации одним абзацем: что исправить в запросе.",
                },
            },
            "required": ["error_class", "regeneration_hint"],
        },
    },
}

_DIAG_SYSTEM_PROMPT = (
    "Ты — диагност SQL-ошибок аналитического агента данных. Тебе дают SQL, текст "
    "ошибки и (если есть) нарушения валидатора или данные пробы COUNT. Вызови тул "
    "report_diagnosis ровно один раз: классифицируй ошибку и дай короткую "
    "подсказку регенерации — что конкретно исправить при переписывании запроса "
    "(условие фильтра, имя колонки, агрегат). Не пиши SQL сам, не предлагай "
    "таблицы вне упомянутых в контексте."
)

# Роль разбора — матрица ADR-007 §4.2: разбор ошибки — cheap (qwen)
_DIAG_ROLE_START: Role = "cheap"


class DiagnoseVerdict(BaseModel):
    """Pydantic-выход разбора (Task 1): класс + подсказка + флаг «повтор бессмыслен»."""

    model_config = ConfigDict(frozen=True)

    error_class: DiagnoseClass
    regeneration_hint: str
    retry_futile: bool = False  # КОД по _FUTILE_CLASSES — не поле модели (ADR-005)

    @field_validator("regeneration_hint")
    @classmethod
    def _hint_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("подсказка регенерации пуста — разбор бессодержателен")
        return value


class DiagnoseResult(BaseModel):
    """Результат узла diagnose_error: вердикт или честный «разбор не удался».

    ``verdict is None`` — шлюз недоступен/невалидные выходы M1 исчерпаны: узел
    НЕ назначает ретрай (деградация — валидный исход, S00-8), деталь — S9-трейс.
    ``llm_calls`` — учёт прогона для state.budget_used (гвард капов ≤ 10 —
    routing.llm_guard; единый источник расхода, как в generate_sql_service).
    """

    model_config = ConfigDict(frozen=True)

    verdict: DiagnoseVerdict | None = None
    error: str | None = None  # причина сбоя разбора — оператору в трейс (S9)
    llm_calls: int = Field(ge=0, default=0)


def _parse_diagnosis(response: LLMResponse) -> tuple[DiagnoseClass, str]:
    """Тул-выход → (класс, подсказка); отклонения — ValueError (текст для ретрая M1).

    Reasoning-only текст без тул-вызова (D-021) — ValueError, не «понимание»
    текста (Ловушка 3 S08: структурный парсер обязан падать).
    """
    calls = [tc for tc in response.tool_calls if tc.name == _DIAG_TOOL_NAME]
    if not calls:
        raise ValueError(
            "выход шлюза без вызова тула report_diagnosis"
            + (" (текст — вероятно reasoning, D-021)" if response.text else "")
        )
    if len(calls) > 1:
        raise ValueError(f"ожидался один вызов тула {_DIAG_TOOL_NAME}, получено {len(calls)}")
    try:
        arguments = json.loads(calls[0].arguments)
    except json.JSONDecodeError as exc:
        raise ValueError(f"аргументы тула не JSON: {exc}") from None
    if not isinstance(arguments, dict):
        raise ValueError("аргументы тула — не JSON-объект")
    raw_class = arguments.get("error_class")
    hint = arguments.get("regeneration_hint")
    try:
        error_class = DiagnoseClass(raw_class)
    except ValueError:
        raise ValueError(f"класс ошибки вне домена диагностики: {raw_class!r}") from None
    if error_class not in _LLM_TOOL_CLASSES:
        # A3/S33: бесполезные/детерминированные классы ставит только карта по
        # классу ошибки — выход модели с таким классом невалиден (M1-ретрай);
        # enforcement в КОДЕ приёмки, не в схеме тула (N3 canon-check S33)
        raise ValueError(
            f"класс {error_class.value} не входит в тул report_diagnosis — "
            "его ставит только детерминированная карта по классу ошибки"
        )
    # Валидация подсказки тем же правилом, что в VO (пустая → ретрай M1)
    DiagnoseVerdict(
        error_class=error_class, regeneration_hint=hint if isinstance(hint, str) else ""
    )
    return error_class, (hint if isinstance(hint, str) else "")


class DiagnoseService:
    """Разбор ошибки + подсказка регенерации: futile/semantics — код, остальное — cheap-LLM."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        budget_remaining_roubles: Callable[[], float] | None = None,
        columns_catalog: _ColumnsCatalogCallable | None = None,
    ) -> None:
        # budget_remaining_roubles — шов бюджета (ruling Q7 ARCH-GATE S09):
        # None = бюджетный контур не подключён — эскалация без проверки
        # (документированный fallback до S15 BudgetGuard, прецедент generate_sql)
        # columns_catalog — шов каталога колонок (S33 R2: тот же PermissionStore):
        # None = подсказка semantics без раздела «доступные колонки» (честный
        # fallback — facts из detail/issues остаются)
        self._llm = llm
        self._budget_remaining_roubles = budget_remaining_roubles
        self._columns_catalog = columns_catalog

    def diagnose(
        self,
        *,
        error_class: str,
        error_message: str,
        sql: str | None = None,
        validation_issues: tuple[str, ...] | list[str] = (),
        probe_context: str | None = None,
        error_detail: str | None = None,
        plan_tables: frozenset[str] | None = None,
        permissions: Mapping[str, Sequence[str]] | None = None,
        max_llm_calls: int = MAX_ATTEMPTS,
    ) -> DiagnoseResult:
        """Разобрать сбой: futile/semantics — без LLM, иначе cheap-LLM с ретраями M1.

        ``error_class`` — сырой класс из state.error (SQLFailureClass/вердикт
        валидатора/«empty» пробы); ``sql`` — последняя попытка (D-016: в контексте
        только она); ``validation_issues`` — внутренний контекст валидатора (S11);
        ``probe_context`` — факты COUNT-пробы из error["probe"] (execute_sql, S14 —
        S9: пользовательский message фиксированный, факты — внутренний канал);
        ``error_detail`` — сырой текст БД из error["detail"] (S33: внутренний
        канал execute_sql, модель видит фактические имена); ``plan_tables`` —
        таблицы плана (skeleton) для раздела «доступные колонки» подсказки;
        ``permissions`` — права пользователя (гранты таблицы → колонки, ревью
        S33 I-1: раздел «доступные колонки» строится только из грантов —
        ловушка 1, колонки вне гранта во внешний LLM не отдаются).
        ``max_llm_calls`` — потолок LLM-вызовов этого визита (остаток глобального
        капа, D-053); futile-классы его не расходуют.
        """
        mapped = _DETERMINISTIC_MAP.get(error_class)
        if mapped in _FUTILE_CLASSES:
            hint = _PERMISSIONS_HINT if mapped is DiagnoseClass.PERMISSIONS else _CONNECTION_HINT
            return DiagnoseResult(
                verdict=DiagnoseVerdict(
                    error_class=mapped,
                    regeneration_hint=hint,
                    retry_futile=True,
                )
            )
        if mapped is DiagnoseClass.SEMANTICS:
            # A4/S33: причина известна коду — LLM не тратится, подсказка из фактов
            return DiagnoseResult(
                verdict=DiagnoseVerdict(
                    error_class=mapped,
                    regeneration_hint=_semantics_hint(
                        validation_issues,
                        error_detail,
                        plan_tables,
                        self._columns_catalog,
                        permissions,
                    ),
                    retry_futile=False,  # ретрай оправдан: переписать по фактическим именам
                )
            )

        if mapped is None:
            # Неизвестный класс — разбор всё равно LLM-ом (модель может уточнить),
            # ретрай оправдан по умолчанию: класс вернёт тул
            mapped = DiagnoseClass.SYNTAX

        role: Role = _DIAG_ROLE_START
        error_text: str | None = error_message
        calls = 0
        call_limit = clamp_visit_limit(max_llm_calls)
        for attempt in range(1, call_limit + 1):
            if attempt == ESCALATION_ATTEMPT and role != ROLE_UP[role]:
                if (
                    self._budget_remaining_roubles is not None
                    and self._budget_remaining_roubles() <= ESCALATION_RESERVE_ROUBLES
                ):
                    return DiagnoseResult(
                        error=(
                            f"эскалация разбора отклонена: остаток бюджета не покрывает "
                            f"резерв {ESCALATION_RESERVE_ROUBLES} ₽ (ADR-007 §4.3)"
                        ),
                        llm_calls=calls,
                    )
                role = ROLE_UP[role]
            try:
                response = self._llm.complete(
                    role,
                    self._messages(
                        error_class=mapped,
                        error_message=error_message,
                        sql=sql,
                        validation_issues=validation_issues,
                        probe_context=probe_context,
                        error_detail=error_detail,
                        error_text=error_text,
                    ),
                    tools=[_DIAG_TOOL_SPEC],
                )
            except LLMProviderError as exc:
                # Политика провайдера исчерпана — ретрай M1 поверх бессмыслен
                return DiagnoseResult(error=f"шлюз недоступен: {exc}", llm_calls=calls)
            calls += 1
            try:
                llm_class, hint = _parse_diagnosis(response)
            except ValueError as exc:
                error_text = str(exc)
                continue
            return DiagnoseResult(
                verdict=DiagnoseVerdict(
                    error_class=llm_class,
                    regeneration_hint=hint,
                    # A3/S33: enum тула без futile-классов — вердикт модели по
                    # построению ретрабелен; решение о futile принадлежит коду
                    retry_futile=False,
                ),
                llm_calls=calls,
            )
        # Срез остатком капа называем явно (D-053): «N из 3» — факт лимита визита
        return DiagnoseResult(
            error=(
                "разбор не удался: исчерпан лимит вызовов визита "
                f"(M1, {call_limit} из {MAX_ATTEMPTS}{visit_limit_note(call_limit)}): "
                f"последняя ошибка: {error_text}"
            ),
            llm_calls=calls,
        )

    def replan_decision(
        self,
        *,
        plan_tables: frozenset[str] | None,
        permissions: Mapping[str, Sequence[str]] | None,
        error_detail: str | None,
        validation_issues: tuple[str, ...] | list[str],
    ) -> ReplanDecision:
        """Правило v1 (S34): перепланировать ли прогон через plan_joins.

        Узел вызывает ТОЛЬКО в детерминированном контуре semantics при
        исчерпании fuse генератора (решение о ретрае — код; LLM-вердикт не
        перепланирует — A3/S33). Каталог колонок читается по ВСЕМ грантованным
        '*'-таблицам мира (ruling R2 ARCH-GATE S34 — классификация «в мире»
        шире таблиц плана); сбой чтения — fail-closed без перепланирования.
        """
        found = extract_missing_object(error_detail, validation_issues)
        if found is None:
            return ReplanDecision(reason="отсутствующий объект не распознан по detail/issues")
        if plan_tables is None or not permissions:
            return ReplanDecision(
                reason="план/права отсутствуют в state — перепланирование не назначается"
            )
        kind, name = found
        star_tables = frozenset(t for t in permissions if has_star_grant(permissions, t))
        catalog: Mapping[str, Collection[str]] = {}
        if star_tables and self._columns_catalog is not None:
            try:
                catalog = self._columns_catalog(star_tables)
            except RightsUnavailableError:
                return ReplanDecision(
                    object_kind=kind,
                    missing_object=bare_name(name),
                    reason="каталог колонок недоступен — fail-closed без перепланирования",
                )
        return _classify_missing_object(kind, name, plan_tables, permissions, catalog)

    def _messages(
        self,
        *,
        error_class: DiagnoseClass,
        error_message: str,
        sql: str | None,
        validation_issues: tuple[str, ...] | list[str],
        probe_context: str | None,
        error_detail: str | None,
        error_text: str | None,
    ) -> list[dict[str, str]]:
        """Промпт разбора: SQL + ошибка + контекст источника (D-016: не цепочка попыток)."""
        issues = "; ".join(validation_issues) if validation_issues else "(нет)"
        parts = [
            f"Класс ошибки (предварительно): {error_class.value}",
            f"Текст ошибки: {error_message}",
            f"SQL последней попытки: {sql or '(не сохранён)'}",
            f"Нарушения валидатора: {issues}",
            f"Данные пробы COUNT: {probe_context or '(не было)'}",
        ]
        if error_detail and error_detail != error_message:
            # S33: сырой текст БД — внутренний канал; модель видит фактические
            # имена из него (пользовательский message фиксированный — S9)
            parts.append(f"Сырой текст БД: {error_detail}")
        messages = [
            {"role": "system", "content": _DIAG_SYSTEM_PROMPT},
            {"role": "user", "content": "\n".join(parts)},
        ]
        if error_text is not None and error_text != error_message:
            # Ретрай M1: текст ошибки предыдущего парсинга (невалидный выход тулa)
            messages.append({"role": "assistant", "content": "(выход без тула)"})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Ошибка предыдущей попытки: {error_text}. Вызови тул "
                        f"{_DIAG_TOOL_NAME} повторно, строго по схеме."
                    ),
                }
            )
        return messages
