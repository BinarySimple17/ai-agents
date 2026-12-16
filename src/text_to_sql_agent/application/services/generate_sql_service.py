"""Сервис узла generate_sql — наполнение JOIN-скелета моделью (feat-010, S10).

«Код строит джойны, модель пишет остальное» (hw-01 §2.1): скелет построен кодом
(domain/skeleton.py — FROM/JOIN/ON + обязательные предикаты), модель deepseek
(mid, матрица ADR-007 §4.2) вызывает тул ``fill_skeleton`` ровно один раз с
ЧЕТЫРЬМЯ полями — select_list/where/group_by/order_by (ruling R1 ARCH-GATE
S10); финальный SQL собирает КОД (``assemble_sql``) — модель физически не пишет
джойны, «галлюцинация связи» невозможна по построению.

Структурированный выход — тул (ADR-008 слой 2, прецеденты rank_paths S09 /
record_clarification S08); pydantic ниже — валидация СУЩНОСТИ наполнения.
Reasoning-only выход (D-021) тулом не является — парсер обязан упасть и уйти
в ретрай. Defense-in-depth поверх сборки кодом: наполнение, упоминающее таблицы
вне скелета (мир агента = права − таблицы плана), отклоняется парсером → ретрай
(ruling R5 ARCH-GATE: deny-by-default контракта 3; behavior feat-010 «выдуманные
таблицы невозможны»).

Retrieval-нога — через порт VectorStore (контекст БЗ по правам, паттерн S09/S08):
сбой → честный FAIL (генерация без контекста — SQL не по семантике реестра).
Ретраи M1 (D-016): попытка 1 — mid; попытка 2 — mid + текст ошибки (в контексте —
только последний выход и ошибка, не цепочка попыток, контракт 2 S00); попытка 3 —
strong (эскалация mid→strong) при остатке бюджета с резервом 0,6 ₽, иначе честный
отказ (не молчаливое продолжение на mid). FSM-ретраи через diagnose_error — S14:
стартовая роль/попытка и контекст последней ошибки приходят параметром (ruling
R7 ARCH-GATE).
"""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

import sqlglot
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlglot import exp as sql_exp
from sqlglot.errors import ParseError as SqlParseError
from sqlglot.errors import TokenError as SqlTokenError

from text_to_sql_agent.application.ports.llm_provider import (
    LLMProvider,
    LLMProviderError,
    LLMResponse,
    Role,
)
from text_to_sql_agent.application.ports.reranker import Reranker
from text_to_sql_agent.application.ports.vector_store import (
    DDL_SOURCE_REF_PREFIX,
    DocKind,
    VectorStore,
    VectorStoreError,
)
from text_to_sql_agent.application.services.m1_policy import (
    ESCALATION_ATTEMPT,
    ESCALATION_RESERVE_ROUBLES,
    MAX_ATTEMPTS,
    ROLE_UP,
    clamp_visit_limit,
    visit_limit_note,
)
from text_to_sql_agent.application.services.role_context import RoleContext, collect_role_context
from text_to_sql_agent.domain.entities import Assumption, RunContext
from text_to_sql_agent.domain.skeleton import Skeleton, assemble_sql

# --- Константы (AGENTS.md: магические числа — именованные, с «почему») ---

# Сниппет знания/примера: генератору нужны определения/usage_notes, не полные DDL.
# 600 — полный few-shot «выручка-по-кампаниям» (569 симв.): при 400 обрезался
# хвост комментария про LEFT JOIN/нулевые кампании, и q4 mini-eval нестабильно
# терял кампании с нулевой выручкой (S99041).
_SNIPPET_CHARS = 600
# Кап суммарного контекста БЗ: генерация — самый дорогой промпт узла, канон §6
# держит весь прогон ~6,6К токенов (скелет+вопрос уже занимают основную часть).
# 3000 — прежние 2000 + бюджет на полный few-shot и семантику ребра кампаний
# (q4: 5 документов ≈2,8К симв., без потери DDL; S99041).
_CONTEXT_MAX_CHARS = 3000
# DDL-бюджет — приоритетный и отдельный от знаний: схема таблиц скелета нужна
# модели целиком (колонки/типы) — срез DDL посреди строки теряет якорь-таблицу
# и смысл (ACCURACY §6.2). 1500 покрывает документированный максимум JoinPlan
# ≤ 4 таблиц (живая 4-табличная цепочка ≈1309 симв.); что не влезло —
# деградация в трейс («схема либо полна, либо помечена»)
_DDL_CONTEXT_MAX_CHARS = 1500
# Резерв под few-shot: формат «вопрос → SQL» — сильнейший сигнал генератору;
# без резерва знания вытесняют примеры полностью (C-1). Производный от
# сниппета: хотя бы один полный пример обязан влезать по построению
_EXAMPLE_CONTEXT_MAX_CHARS = _SNIPPET_CHARS + len(f"[{DocKind.FEW_SHOT}] ")

# Роль попытки 1 — матрица ADR-007 §4.2: generate_sql = deepseek mid («модель
# наполняет готовый скелет — средней достаточно, эскалация редка»)
_GENERATOR_ROLE_START: Role = "mid"

# ADR-008 слой 2: structured output — через тул (tool-based enforcement)
_FILL_TOOL_NAME = "fill_skeleton"
_FILL_TOOL_SPEC: dict[str, object] = {
    "type": "function",
    "function": {
        "name": _FILL_TOOL_NAME,
        "description": (
            "Наполнение готового скелета SQL-запроса. Вызывается ровно один раз: "
            "пять полей наполнения; FROM/JOIN/ON фиксированы скелетом и в поля "
            "не входят."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "select_list": {
                    "type": "string",
                    "description": (
                        "Выражения SELECT: столбцы и/или агрегаты через запятую (без слова SELECT)."
                    ),
                },
                "where": {
                    "type": "string",
                    "description": (
                        "Условия фильтрации вопроса (без слова WHERE; обязательные "
                        "предикаты скелета уже включены — не дублировать). Пусто/null — "
                        "фильтров нет."
                    ),
                },
                "group_by": {
                    "type": "string",
                    "description": "Столбцы группировки (без слов GROUP BY). Пусто/null — нет.",
                },
                "having": {
                    "type": "string",
                    "description": (
                        "Условие фильтрации агрегатов после группировки (без слова "
                        "HAVING). Фильтр по SUM/COUNT/AVG — здесь, не в where. "
                        "Пусто/null — нет."
                    ),
                },
                "order_by": {
                    "type": "string",
                    "description": ("Сортировка (без слов ORDER BY). Пусто/null — нет."),
                },
            },
            "required": ["select_list"],
        },
    },
}

_GENERATE_SQL_SYSTEM_PROMPT = (
    "Ты — генератор SQL для аналитического агента данных. Тебе дают ГОТОВЫЙ скелет "
    "запроса: FROM/JOIN/ON и обязательные предикаты построены кодом из реестра "
    "связей и ИЗМЕНЯТЬ ИХ НЕЛЬЗЯ. Вызови тул fill_skeleton ровно один раз: "
    "select_list — выражения SELECT; where — условия вопроса (обязательные "
    "предикаты уже включены, их не повторяй); group_by/having/order_by — при "
    "необходимости (фильтр по агрегату SUM/COUNT/AVG — в having, не в where: "
    "агрегаты в WHERE запрещены SQL). Если вопрос требует перечислить сущности "
    "(кампании, клиенты, товары) целиком, не отсекай строки в where условием "
    "метрики (например, статусом заказа для выручки): применяй условие внутри "
    "агрегата — SUM(CASE WHEN ... THEN ... ELSE 0 END), чтобы группы с нулевым "
    "вкладом остались в результате. Для выручки и других метрик с условием по "
    "статусу никогда не выноси условие в where: только SUM(CASE WHEN ... THEN ... "
    "ELSE 0 END), иначе группы с нулевой метрикой (кампании, клиенты, страны) "
    "исчезнут из результата. Не добавляй FROM/JOIN/ON/подзапросы; не упоминай таблицы, "
    "которых нет в скелете; не выдумывай колонки. "
    "Имена — только полные table.column: алиасы скелетом не объявлены, псевдоним "
    "(c.name) — ошибка. "
    "Диалект — PostgreSQL: даты через EXTRACT(YEAR FROM ...) и date_trunc(...); "
    "функций YEAR()/MONTH()/DATE() нет. "
    "Метрика меры позиций — агрегат колонок стороны «n» "
    "(SUM(позиция.количество * позиция.цена)); атрибут стороны «1» "
    "(SUM(родитель.сумма)) после JOIN 1:n даёт двойной счёт. "
    "Если контекст БЗ определяет метрику через сумму родителя, а скелет идёт "
    "через позиции (1:n), пересчитай её на уровне позиций тем же агрегатом "
    "стороны «n». "
    "PostgreSQL: если в select_list есть агрегат и неагрегированные колонки, "
    "все они обязаны быть в group_by — иначе запрос не выполнится. "
    "Если вопрос спрашивает про лидера («какая/какой», «больше всего»), топ-N "
    "или первые N, ограничь результат: допиши LIMIT N в конец order_by (для "
    "лидера — LIMIT 1); при равенстве значений сортируй по названию/имени по "
    "возрастанию. В select_list выводи только запрошенные атрибуты и метрику, "
    "без лишних идентификаторов и дублирующих колонок-подписей. "
    "Пример (роли, не ваши таблицы): скелет FROM родитель JOIN позиция ON … — "
    "select_list: родитель.категория, SUM(позиция.количество * позиция.цена); "
    "group_by: родитель.категория. Учитывай допущения, принятые ранее."
)

# Честный отказ с уточняющим вопросом (Task 3: исчерпание → fail-вердикт с
# вопросом, не выдуманный SQL) — шаблон кода
_FAIL_CLARIFY_QUESTION = (
    "Не удалось подготовить SQL по этому вопросу — переформулируйте его: какая "
    "метрика, за какой период и с какими фильтрами вас интересуют?"
)


class GenerateSqlOutcome(StrEnum):
    """Исход сервиса generate_sql: SQL или честный отказ (FSM-маршрут — routing)."""

    SQL = "sql"  # валидный по форме SELECT собран кодом — дальше validate_sql
    FAIL = "fail"  # ретраи исчерпаны / шлюз или retrieval недоступны — отказ узла


class GenerateFailKind(StrEnum):
    """Род отказа генератора — различение BL-016 (ruling R3 ARCH-GATE S14).

    ``GENERATION`` — битый выход модели (парсер/структура/чужие таблицы):
    ретрай оправдан — на FSM-ретрай-визите узел ведёт ребро
    generate_sql → retry_generate_sql → визит 3 (эскалация strong).
    ``UNAVAILABLE`` — шлюз/retrieval/бюджет: ретрай бессмыслен — degrade
    (ruling R2: носитель отказа при инфраструктуре/исчерпании — degrade).
    """

    GENERATION = "generation"
    UNAVAILABLE = "unavailable"


class FillFields(BaseModel):
    """Structured output генератора (ADR-008): 5 полей наполнения скелета
    (having добавлен S99041 для фильтра по агрегату).

    select_list обязателен и непуст (SQL без SELECT-списка бессмысленен);
    остальные поля опциональны (пусто = секции нет).
    """

    model_config = ConfigDict(frozen=True)

    select_list: str
    where: str | None = None
    group_by: str | None = None
    having: str | None = None
    order_by: str | None = None

    @field_validator("select_list")
    @classmethod
    def _select_non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("select_list пуст — наполнение без SELECT-списка бессмысленно")
        return value


class GenerateSqlResult(BaseModel):
    """Результат узла generate_sql: SQL (собран кодом) или вердикт отказа.

    ``llm_calls`` — учёт прогона для state.budget_used (гвард капов ≤ 10 —
    routing.llm_guard; ₽-аккумулятор — резидент адаптера, в state — S15);
    ``escalated`` — фактическая эскалация на strong (пейлоад трейса, ruling R6).
    """

    model_config = ConfigDict(frozen=True)

    outcome: GenerateSqlOutcome
    sql: str | None = None
    error: str | None = None  # причина отказа — в трейс, не пользователю (S9)
    fail_kind: GenerateFailKind = GenerateFailKind.UNAVAILABLE  # BL-016/ruling R3 S14
    clarifying_question: str | None = None  # честный отказ — вопрос переформулировки
    llm_calls: int = Field(ge=0, default=0)
    escalated: bool = False
    # Причины деградации retrieval-ноги (реранк/DDL/бюджет) — для agent.degrade
    # в узле: fail-open без наблюдаемости был бы «тихим no-op» (D-026 доп. 6)
    degradations: tuple[str, ...] = ()


def _parse_fill(response: LLMResponse) -> FillFields:
    """Тул-вызов → поля наполнения; любые отклонения — ValueError (текст для ретрая M1).

    Reasoning-only текст без тул-вызова (D-021) — ValueError, не «понимание»
    текста (Ловушка 3 S08: структурный парсер обязан падать).
    """
    calls = [tc for tc in response.tool_calls if tc.name == _FILL_TOOL_NAME]
    if not calls:
        raise ValueError(
            "выход шлюза без вызова тула fill_skeleton"
            + (" (текст — вероятно reasoning, D-021)" if response.text else "")
        )
    if len(calls) > 1:
        raise ValueError(f"ожидался один вызов тула {_FILL_TOOL_NAME}, получено {len(calls)}")
    try:
        arguments = json.loads(calls[0].arguments)
    except json.JSONDecodeError as exc:
        raise ValueError(f"аргументы тула не JSON: {exc}") from None
    if not isinstance(arguments, dict):
        raise ValueError("аргументы тула — не JSON-объект")
    try:
        return FillFields.model_validate(arguments)
    except ValidationError as exc:
        raise ValueError(f"наполнение не прошло схему: {exc}") from None


def _ensure_tables_from_skeleton(
    fields: FillFields, *, skeleton_tables: Sequence[str], world_tables: set[str]
) -> None:
    """Defense-in-depth (ruling R5): наполнение не упоминает таблицы вне скелета.

    world_tables — права пользователя (мир агента, S00 контракт 3): таблица из
    прав, но не из плана, в наполнении — выдуманная для этого запроса → ретрай
    (таблицы вне прав и так не существуют в мире агента). Структурную
    невозможность чужого FROM/JOIN даёт _validate_fill_structure (ревью C1) —
    эта проверка ловит упоминания ИЗВЕСТНЫХ агенту таблиц мимо плана.
    """
    foreign = sorted(world_tables - set(skeleton_tables))
    if not foreign:
        return
    blob = " ".join(
        part
        for part in (
            fields.select_list,
            fields.where or "",
            fields.group_by or "",
            fields.having or "",
            fields.order_by or "",
        )
        if part
    )
    for table in foreign:
        if re.search(rf"\b{re.escape(table)}\b", blob):
            raise ValueError(
                f"наполнение упоминает таблицу {table}, которой нет в скелете — "
                "модель не выбирает таблицы (только SELECT/WHERE/GROUP BY/HAVING/ORDER BY)"
            )


def _validate_fill_structure(field: str, text: str) -> None:
    """Структурная проверка поля наполнения sqlglot-ом (ревью S10 C1).

    Текст модели — НЕ доверенный: парсим поле в контексте пробного SELECT
    (диалект postgres) и отклоняем → ретрай M1: ошибки парсинга, JOIN,
    подзапросы, UNION/INTERSECT/EXCEPT/INTO (модель не пишет структуры SQL —
    только содержимое 5 секций; INTO — DDL-класс, re-review I-r1). Лексический
    барьер (комментарии/«;»/скобки) — ``domain.skeleton.validate_fill_text``,
    вызывается assemble_sql; здесь — структурный уровень, полная валидация — S11.
    """
    if not text.strip():
        return
    probes = {
        "select_list": f"SELECT {text}",
        "where": f"SELECT 1 WHERE {text}",
        "group_by": f"SELECT 1 GROUP BY {text}",
        "having": f"SELECT 1 HAVING {text}",
        "order_by": f"SELECT 1 ORDER BY {text}",
    }
    try:
        tree = sqlglot.parse_one(probes[field], read="postgres")
    except (SqlParseError, SqlTokenError) as exc:
        # TokenError — токенизатор шлюза sqlglot (незакрытый «/*»): не наследует
        # ParseError, но тот же исход — отклонение поля (ревью C1-регресс)
        raise ValueError(f"поле {field} — не валидный SQL-фрагмент: {exc}") from None
    nested = [node for node in tree.find_all(sql_exp.Select) if node is not tree]
    # Into — DDL-класс SELECT … INTO (ревью S10 re-review I-r1): модель пишет
    # только содержимое секций, создавать таблицы тем более не может
    forbidden = [
        node.sql()
        for node in tree.find_all(
            sql_exp.Join,
            sql_exp.Subquery,
            sql_exp.Union,
            sql_exp.Intersect,
            sql_exp.Except,
            sql_exp.Into,
        )
    ]
    if nested or forbidden:
        raise ValueError(
            f"поле {field} содержит структуру SQL (подзапрос/JOIN/UNION/INTO) — "
            "модель наполняет только содержимое секций; FROM/JOIN/ON фиксированы скелетом"
        )


def _last_output_text(response: LLMResponse) -> str:
    """Последний выход шлюза для M1-контекста ретрая (D-016: не цепочка попыток)."""
    if response.tool_calls:
        return "; ".join(tc.arguments for tc in response.tool_calls)
    return response.text or ""


@dataclass(frozen=True)
class _ContextAssembly:
    """Промпт-блок контекста + потери схемы (деградация — в трейс узла)."""

    text: str
    missing_ddl: tuple[str, ...] = ()
    dropped_ddl: tuple[str, ...] = ()


def _assemble_context(
    role_context: RoleContext, *, skeleton_tables: Sequence[str]
) -> _ContextAssembly:
    """Ролевой бюджет промпт-блока: DDL скелета целиком, знания/примеры — остаток.

    Плоский общий бюджет вытеснял схему знаниями: пять сниппетов ролей
    исчерпывали кап, и ``break`` отрубал DDL и примеры (ревью C-1). Здесь DDL
    таблиц скелета имеет приоритетный бюджет и идёт полным текстом (срез
    посреди DDL теряет якорь-таблицу), порядок — по ``skeleton.tables`` плана;
    DDL вне плана не грузится вовсе — модель наполняет только таблицы скелета.
    Недостача/вытеснение DDL возвращаются наружу: «схема либо полна, либо
    помечена» (канон D-026 доп. 6; деградацию эмитит узел).
    """
    by_ref = {doc.source_ref: doc for doc in role_context.ddl_docs}
    missing: list[str] = []
    dropped: list[str] = []
    ddl_parts: list[str] = []
    ddl_used = 0
    for table in dict.fromkeys(skeleton_tables):
        doc = by_ref.get(f"{DDL_SOURCE_REF_PREFIX}{table}")
        if doc is None:
            missing.append(table)
            continue
        snippet = f"[{doc.doc_kind}] {doc.content}"
        if ddl_used + len(snippet) > _DDL_CONTEXT_MAX_CHARS:
            dropped.append(doc.source_ref)
            continue
        ddl_parts.append(snippet)
        ddl_used += len(snippet)

    remaining = _CONTEXT_MAX_CHARS - ddl_used
    examples = [
        doc
        for doc in role_context.docs
        if doc.doc_kind is DocKind.FEW_SHOT  # DDL собран по плану; шум в промпт не идёт
    ]
    knowledge = [
        doc
        for doc in role_context.docs
        if doc.doc_kind not in (DocKind.FEW_SHOT, DocKind.DDL, DocKind.NOISE)
    ]

    # Примеры — с резервом от остатка: few-shot задаёт формат ответа, иначе
    # пять сниппетов знаний съедают остаток и примеры не доходят никогда (C-1)
    example_parts: list[str] = []
    example_used = 0
    for doc in examples:
        snippet = f"[{doc.doc_kind}] {doc.content[:_SNIPPET_CHARS]}"
        if example_used + len(snippet) > _EXAMPLE_CONTEXT_MAX_CHARS or len(snippet) > remaining:
            continue
        example_parts.append(snippet)
        example_used += len(snippet)
    remaining -= example_used

    knowledge_parts: list[str] = []
    for doc in knowledge:
        snippet = f"[{doc.doc_kind}] {doc.content[:_SNIPPET_CHARS]}"
        if len(snippet) > remaining:
            continue  # короткие документы из остатка ролей могут ещё влезть
        knowledge_parts.append(snippet)
        remaining -= len(snippet)
    parts = [*knowledge_parts, *ddl_parts, *example_parts]
    return _ContextAssembly(
        text="\n---\n".join(parts),
        missing_ddl=tuple(missing),
        dropped_ddl=tuple(dropped),
    )


def _retrieval_degradations(
    role_context: RoleContext, assembly: _ContextAssembly
) -> tuple[str, ...]:
    """Причины деградации retrieval-ноги в словарь agent.degrade (реестр V3)."""
    reasons: list[str] = []
    if role_context.rerank_failed:
        reasons.append("реранкер недоступен — сохранён порядок поиска")
    if role_context.ddl_error is not None:
        reasons.append(f"схема без DDL: kind-fetch недоступен — {role_context.ddl_error}")
    elif not role_context.ddl_docs:
        reasons.append("схема без DDL: доступных DDL-документов нет")
    if assembly.missing_ddl:
        reasons.append(f"схема без DDL: не найдено для таблиц {list(assembly.missing_ddl)}")
    if assembly.dropped_ddl:
        reasons.append(f"DDL не влез в бюджет контекста: {list(assembly.dropped_ddl)}")
    return tuple(reasons)


class GenerateSqlService:
    """Узел generate_sql: retrieval-нога + наполнение скелета с ретраями M1."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        vector_store: VectorStore,
        budget_remaining_roubles: Callable[[], float] | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        # budget_remaining_roubles — шов бюджета (ruling Q7 ARCH-GATE S09):
        # composition подключает к резидентному аккумулятору адаптера; None =
        # бюджетный контур ещё не подключён — эскалация без проверки
        # (документированный fallback до S15 BudgetGuard, прецедент plan_joins)
        self._llm = llm
        self._vector_store = vector_store
        self._budget_remaining_roubles = budget_remaining_roubles
        self._reranker = reranker

    def generate(
        self,
        *,
        skeleton: Skeleton,
        question: str,
        ctx: RunContext,
        assumptions: Sequence[Assumption] = (),
        permissions: Mapping[str, Sequence[str]] | None = None,
        last_sql: str | None = None,
        last_error: str | None = None,
        start_role: Role = _GENERATOR_ROLE_START,
        start_attempt: int = 1,
        max_llm_calls: int = MAX_ATTEMPTS,
    ) -> GenerateSqlResult:
        """Наполнить скелет: SQL поверх фиксированных джойнов или честный отказ.

        ``last_sql``/``last_error`` — вход FSM-ретрая (diagnose_error, S14):
        в контексте только последняя попытка + текст ошибки (контракт 2 S00);
        ``start_role``/``start_attempt`` — сеются узлом из ``attempts_used``
        (ruling R7 ARCH-GATE: S14 подключит ребро, сервису знать state не нужно).
        ``max_llm_calls`` — потолок LLM-вызовов этого визита (остаток глобального
        капа, D-050): M1-цикл обрывается, не исчерпав кап прогона; это лимит
        вызовов, а не номер попытки (``start_attempt`` живёт отдельно).
        ``permissions`` — мир агента (S00 контракт 3) для defense-in-depth
        парсера (ruling R5).
        """
        if not question.strip():
            return self._fail("вопрос пуст — наполнение скелета невозможно")
        if start_attempt > MAX_ATTEMPTS:
            return self._fail(
                f"попытки исчерпаны (старт с попытки {start_attempt} > {MAX_ATTEMPTS})",
                clarifying_question=_FAIL_CLARIFY_QUESTION,
            )

        # --- Нога 1: retrieval (контекст БЗ; сбой → FAIL: генерация без
        # контекста даёт SQL не по семантике реестра, S00 правило 8) ---
        try:
            role_context = collect_role_context(
                question,
                llm=self._llm,
                vector_store=self._vector_store,
                reranker=self._reranker,
                ctx=ctx,
            )
        except (LLMProviderError, VectorStoreError) as exc:
            return self._fail(f"retrieval недоступен: {exc}")
        assembly = _assemble_context(role_context, skeleton_tables=skeleton.tables)
        degradations = _retrieval_degradations(role_context, assembly)
        context = assembly.text

        # --- Наполнение: ретраи M1 (попытка 1 — mid; 2 — mid + ошибка;
        # 3 — strong при достатке бюджета с резервом) ---
        # Ревью S10 re-review I-r3: внутренний цикл — только на первом визите
        # (попытки 1→2→3 внутри); FSM-ретрай визит (start_attempt > 1, S14)
        # = РОВНО ОДНА попытка — иначе attempt 3 исполняется дважды (визит 2
        # вгоняет 2 и 3, визит 3 — 3 снова) и кап «≤ 3 на узел» ломается
        world_tables = set(permissions or {})
        role: Role = start_role
        error_text: str | None = last_error
        last_output: str | None = last_sql
        calls = 0
        escalated = False
        # Потолок вызовов визита: не больше M1 и не больше остатка капа (D-050).
        call_limit = clamp_visit_limit(max_llm_calls)
        first_visit = max(start_attempt, 1) == 1
        if first_visit:
            attempt_numbers = range(1, MAX_ATTEMPTS + 1)
        else:
            attempt_numbers = (max(start_attempt, 1),)  # ровно одна попытка визита
        for attempt in attempt_numbers:
            if calls >= call_limit:
                break  # остаток глобального капа исчерпан — без лишнего вызова
            if attempt == ESCALATION_ATTEMPT and role != ROLE_UP[role]:
                # Эскалация — только вверх и только при остатке бюджета с
                # резервом (ADR-007 §4.3); не хватает — честный отказ
                if (
                    self._budget_remaining_roubles is not None
                    and self._budget_remaining_roubles() <= ESCALATION_RESERVE_ROUBLES
                ):
                    return self._fail(
                        f"эскалация попытки {ESCALATION_ATTEMPT} отклонена: остаток "
                        f"бюджета не покрывает резерв {ESCALATION_RESERVE_ROUBLES} ₽ "
                        "(ADR-007 §4.3) — ретраи исчерпаны",
                        llm_calls=calls,
                        clarifying_question=_FAIL_CLARIFY_QUESTION,
                        degradations=degradations,
                    )
                role = ROLE_UP[role]
                escalated = True
            messages = self._messages(
                skeleton=skeleton,
                question=question,
                assumptions=assumptions,
                context=context,
                error_text=error_text,
                last_output=last_output,
            )
            try:
                response = self._llm.complete(role, messages, tools=[_FILL_TOOL_SPEC])
            except LLMProviderError as exc:
                # Политика провайдера исчерпана (backoff/breaker/бюджет) — ретрай
                # M1 поверх неё бессмыслен: честный отказ (S00 правило 8)
                return self._fail(
                    f"шлюз недоступен: {exc}", llm_calls=calls + 1, degradations=degradations
                )
            calls += 1
            try:
                fields = _parse_fill(response)
                _validate_fill_structure("select_list", fields.select_list)
                for optional_field in ("where", "group_by", "having", "order_by"):
                    _validate_fill_structure(optional_field, getattr(fields, optional_field) or "")
                _ensure_tables_from_skeleton(
                    fields,
                    skeleton_tables=skeleton.tables,
                    world_tables=world_tables,
                )
                sql = assemble_sql(
                    skeleton,
                    select_list=fields.select_list,
                    where=fields.where,
                    group_by=fields.group_by,
                    having=fields.having,
                    order_by=fields.order_by,
                )
            except ValueError as exc:
                # Сюда же попадает лексический барьер assemble_sql (ревью C1:
                # комментарии/«;»/скобки — assemble «заряжен» ни для кого)
                error_text = str(exc)
                last_output = _last_output_text(response)
                continue
            return GenerateSqlResult(
                outcome=GenerateSqlOutcome.SQL,
                sql=sql,
                llm_calls=calls,
                escalated=escalated,
                degradations=degradations,
            )
        # Исчерпание цикла — выходы модели не разобрались (kind GENERATION):
        # на FSM-ретрай-визите узел ведёт ребро эскалации (ruling R3/BL-016);
        # на первом визите узел видит on_fsm_retry=False → degrade как раньше.
        # Число вызовов в тексте — фактическое (calls). Причина: ретрай-визит
        # делает ровно одну попытку по политике (даже если остаток капа 2) —
        # она и называется; срез остатком капа — только на первом визите.
        if not first_visit:
            limit_note = " — визит FSM-ретрая: одна попытка"
        elif call_limit < MAX_ATTEMPTS:
            limit_note = visit_limit_note(call_limit)
        else:
            limit_note = ""
        return self._fail(
            f"наполнение скелета не удалось: исчерпан лимит вызовов визита "
            f"(M1, {calls} из {MAX_ATTEMPTS}{limit_note}): "
            f"последняя ошибка: {error_text}",
            kind=GenerateFailKind.GENERATION,
            llm_calls=calls,
            clarifying_question=_FAIL_CLARIFY_QUESTION,
            degradations=degradations,
        )

    def _messages(
        self,
        *,
        skeleton: Skeleton,
        question: str,
        assumptions: Sequence[Assumption],
        context: str,
        error_text: str | None,
        last_output: str | None,
    ) -> list[dict[str, str]]:
        """M1-контекст ретрая: последний выход + текст ошибки, не цепочка попыток (D-016)."""
        skeleton_text = "\n".join([f"FROM {skeleton.from_table}", *skeleton.join_sections])
        predicates = (
            "; ".join(skeleton.mandatory_predicates) if skeleton.mandatory_predicates else "(нет)"
        )
        assumption_text = "; ".join(a.text for a in assumptions) if assumptions else "(нет)"
        messages = [
            {"role": "system", "content": _GENERATE_SQL_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Вопрос: {question}\n\n"
                    f"Принятые допущения: {assumption_text}\n\n"
                    f"Скелет запроса (ИЗМЕНЯТЬ ЗАПРЕЩЕНО):\n{skeleton_text}\n\n"
                    f"Обязательные предикаты (уже в WHERE, не дублируй): {predicates}\n\n"
                    f"Контекст базы знаний:\n{context or '(релевантных документов не нашлось)'}"
                ),
            },
        ]
        if error_text is not None:
            # Пустой assistant-ход часть шлюзов отвергает (ревью S10 minor) —
            # добавляем только непустой последний выход
            if last_output:
                messages.append({"role": "assistant", "content": last_output})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Ошибка предыдущей попытки: {error_text}. Вызови тул "
                        f"{_FILL_TOOL_NAME} повторно, строго по схеме."
                    ),
                }
            )
        return messages

    @staticmethod
    def _fail(
        error: str,
        *,
        kind: GenerateFailKind = GenerateFailKind.UNAVAILABLE,
        llm_calls: int = 0,
        clarifying_question: str | None = None,
        degradations: tuple[str, ...] = (),
    ) -> GenerateSqlResult:
        return GenerateSqlResult(
            outcome=GenerateSqlOutcome.FAIL,
            error=error,
            fail_kind=kind,
            llm_calls=llm_calls,
            clarifying_question=clarifying_question,
            degradations=degradations,
        )
