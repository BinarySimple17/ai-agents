"""Доменные сущности и value objects — без IO, без LLM, без инфраструктурных
зависимостей (pydantic для VO — модель данных, не инфраструктура;
AGENTS.md Architecture Boundaries; S00 правило 6).
"""

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

from text_to_sql_agent.domain.solve import SolveState


class Trace(BaseModel):
    """Событие наблюдаемости узла/адаптера (FR-11, поля node_timings).

    VO без LLM-концепций: только имя события и метаданные; формат ответа LLM
    знает порт `LLMResponse`, не domain. Временную метку ставит трейсер при записи.
    """

    event: str
    payload: dict[str, Any] = Field(default_factory=dict)


class Assumption(BaseModel):
    """Допущение прогонa (ruling R5 ARCH-GATE S08): структура фиксирована,
    содержимое — короткий текст.

    «Структурированный список, не свободная проза» (Ловушка 4 S08): их сверяет
    кэш (S16 — ключ кэша с assumptions) и раскрывает interpret_result (S15).
    ``source`` — провенанс: ``classifier`` — допущение вердикта классификатора
    (закрытый набор схемы тула, валидирует код), ``user_answer`` — ответ
    пользователя на уточняющий вопрос (interrupt/resume — свободный текст по
    природе, структура даёт машиночитаемость).
    """

    model_config = {"frozen": True}

    source: Literal["classifier", "user_answer"]
    text: str

    @field_validator("text")
    @classmethod
    def _text_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Assumption.text обязано быть непустым (fail-closed)")
        return value


class RunContext(BaseModel):
    """Контекст исполнения запроса (ADR-011 §4.2 v1.2; ruling ARCH-GATE S13 Q1).

    Кто и зачем исполняет: trace_id — сквозная корреляция (ADR-010), user_id —
    владелец scope: канал исполнения выставляет его в `SET LOCAL app.user_id`
    (рубеж 5 — ADR-005 §4), token_ref — ссылка на токен внешнего источника
    (SAP — ADR-011; PG-каналом не используется), scope — карта прав: узел
    исполнения кладёт проверенные права в `{"tables": [...]}`, а канал
    сериализует их в `app.allowed_tables` — RLS отдаёт строки только этим
    таблицам (0011/S35; не из текста SQL — граница RLS совпадает с границей
    прав, ADR-005 §4). user_id fail-closed непустое: пустая строка прошла бы
    `IS NOT NULL` RLS-tripwire'а и открыла бы чувствительные таблицы молча.
    """

    trace_id: str
    user_id: str
    token_ref: str | None = None
    scope: dict[str, Any] | None = None

    @field_validator("trace_id", "user_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("RunContext.trace_id/user_id обязаны быть непустыми (fail-closed)")
        return value


# --- Терминальные исходы FSM (state-agent v1.5; S00 стык 1) ---
# Все — валидные done-состояния протокола, не исключения (ADR-002 §4: «исчерпание
# любого уровня — отказ с уточняющим вопросом, не исключение наверх»). done —
# полный ответ после interpret_result; degrade — отказ/доступный вариант по правам
# (маркером после узла degrade); clarification — уточняющий вопрос (interrupt()
# с Checkpointer — S08, в каркасе S04 — терминал по флагу); rejected — identity
# не проверена (fail-closed); fail — отказ + уточняющий вопрос после исчерпания
# попыток; degraded_out — T2-исход async/отказ с рекомендацией; short_circuit —
# «данных нет» (пустой key-set шага, hw-01 §3.5.4); overflow — кап кардинальности
# key-set превышен; budget_stop — глобальная капа прогона (≤ 10 вызовов / ≤ 90 s /
# ≤ 2 ₽) или превышение стоимости на плановой точке check_cost.
TerminalOutcome = Literal[
    "done",
    "degrade",
    "short_circuit",
    "overflow",
    "fail",
    "rejected",
    "degraded_out",
    "budget_stop",
    "clarification",
]

TERMINAL_OUTCOMES: tuple[TerminalOutcome, ...] = (
    "done",
    "degrade",
    "short_circuit",
    "overflow",
    "fail",
    "rejected",
    "degraded_out",
    "budget_stop",
    "clarification",
)


class AgentState(TypedDict, total=False):
    """State между узлами FSM — контракт стыка 1 (S00; решение D-004, ADR-002).

    Стандартный ``typing.TypedDict``: LangGraph потребляет его нативно (канон S00
    «typed dict LangGraph»), при этом domain остаётся без инфраструктурных
    зависимостей (импорт langgraph сюда запрещён; ARCH-GATE S04, вопрос Q1).

    Целевой runtime (S11005–S11013, ADR-014) — ReAct-контур
    ``resolve_access → clarify? → solve(reason ⇄ act) → interpret``; его
    типизированное состояние живёт в ``solve: SolveState`` (наблюдения,
    pending_action, счётчики, артефакт, финал). Поля вне ``solve`` — контракт
    стыка 1 и обвязки; часть — исторические поля V5 (помечены), runtime их не
    пишет и не читает, значения переживают чекпоинты.

    Инвариант «узел читает только свои поля и пишет только свои» (S00 стык 1) —
    карта владения полей:

    ================  ==========================================================
    Поле              Владелец (пишет) / назначение
    ================  ==========================================================
    question          точка входа (не узел); узлы только читают
    user_id           точка входа (AuthProvider.verify ДО прогона — ruling R4
                      S05: identity только из проверенного токена, сырой user_id
                      verify не обходит); resolve_access читает, fail-closed на
                      пустом
    rewritten_question  clarify (S11009): дописывает "; уточнение: <ответ>" к
                      question/предыдущему значению; act читает его как вопрос
                      ToolContext (контекст инструментов); целевой runtime пишет
                      и читает это поле
    assumptions       clarify (S11009; list[Assumption] — ruling R5 ARCH-GATE
                      S08): целевой clarify добавляет Assumption(user_answer);
                      interpret отдаёт их в final_answer
    clarify_question  вопрос пользователю, ожидающий ответа (interrupt-механика,
                      ruling R1/R2 ARCH-GATE S08): целевой act
                      (`ask_clarification`) пишет вопрос; читают clarify-узел
                      (interrupt-gate) и контур паузы/раннера (`FSMResult`);
                      маршрут читает только флаг clarification_needed
    clarify_rounds    завершённые раунды уточнения (D-049): растёт вместе с
                      принятым ответом, гвард узла читает до вопроса; restart-safe
                      (0 — уточнений не было)
    permissions       resolve_access
    graph_version     resolve_access (0 = снапшот не загружен — ADR-006 §4.3)
    join_plan         историческое V5 (целевой план — в SolveState/SolveArtifact)
    skeleton          историческое V5
    skeleton_hash     историческое V5
    sql               историческое V5 (целевой SQL — в SolveState/SolveArtifact)
    validation        историческое V5
    rows/row_count    историческое V5
    compact           историческое V5
    final_answer      interpret/degrade: финальный payload исхода —
                      {text, sql, assumptions, usage_notes, row_count, truncated,
                      approximate, incomplete, cost_rub}; degrade добавляет cause/
                      has_variant (и пишет sql=None — SQL недоступной выборки не
                      показывается, S9); читают CLI / HTTP-контур (FSMResult.answer)
    error             узлы, поймавшие сбой, и терминалы: {class, message};
                      пользовательский message фиксированный (S9), внутренние
                      детали — только в отдельных внутренних ключах
    diagnosis         историческое V5 (внутренний контекст ретрая M1)
    retry_count       код-обвязка (историческое V5-поле ретраев; в целевом ReAct
                      номер попытки считает m1_policy.failed_attempts, маршрут
                      solve retry_count не читает)
    budget_used       код-обвязка (учёт вызовов/стоимости; гвард капов живой)
    route_flags       ТОЛЬКО код (S00 стык 1): каждый флаг — своего узла/ребра
    truncated         флаг неполноты результата (контракт ответа)
    approximate       флаг приближённости (контракт ответа)
    incomplete        неполное не выдаётся за полное — контракт budget_stop
    ------ обвязка orchestration (не содержательные узлы; синк S00 стык 1) ----
    visited_nodes     обвязка graph.py (порядок обхода узлов — трейс и CLI)
    outcome           терминальный маркер graph.py (различимый payload исхода)
    deadline_at       оркестратор-раннер (monotonic-дедлайн прогона, кап 90 s;
                      при resume перевзводится раннером — ruling R6 ARCH-GATE S08)
    trace_id          оркестратор-раннер (uuid прогона — сквозная корреляция
                      RunContext/трейса, ADR-010; ставится на старте прогона)
    interrupted       оркестратор-раннер (маркер приостановки GraphInterrupt:
                      прогон не завершён — ожидает resume, ruling R3 ARCH-GATE
                      S08; False = исходный маркер)
    solve             узлы ReAct solve (S11005, ADR-014): вложенное типизированное
                      состояние SolveState — история наблюдений, pending_action,
                      счётчики ReactBudget, артефакт (валидированный SQL + JoinPlan
                      + исполнение), финал; статус/переходы решает код
    ================  ==========================================================

    ``retry_count`` — один int: счётчик ретраев УЗЛА, который сейчас ретраится
    (политика M1, D-016: попытка 2 — та же модель + текст ошибки, попытка 3 —
    уровень вверх). Инкремент — кодом ребра ретрая (гейт-узел в orchestration,
    Task 3 S04: «инкремент — кодом ребра»), сброс — при смене ретраируемого узла
    (гейт читает ``route_flags[FLAG_RETRY_TARGET]``). В целевом ReAct номер
    попытки рассчитывает ``m1_policy.failed_attempts`` по счётчикам solve.

    ``route_flags`` — словарь кодовых решений маршрута; состав флагов — константы
    ``FLAG_*`` в orchestration/routing.py (единственный источник имён). Пишут
    только узлы/обвязка кодом, модель не возвращает имя узла (ADR-002: карта
    решений). Маршрут читает исключительно кодовые поля (``route_flags``,
    ``solve.status``/``pending_action``); LLM-текст живёт только в
    содержательных полях (``solve``) и маршрута не определяет.
    """

    # Контракт стыка 1, S00 дословно
    question: str
    user_id: str  # verified identity (R4 S05) — точка входа, узел resolve_access читает
    rewritten_question: str | None
    assumptions: list[Assumption]  # ruling R5 ARCH-GATE S08: VO с провенансом
    clarify_question: (
        str | None
    )  # вопрос пользователю — interrupt-механика (S08, R1/R2; target S11009)
    clarify_rounds: int  # завершённые раунды уточнения — гвард D-049 (target S11009)
    # permissions: плоская карта {table: [columns]} (так пишет resolve_access; ToolContext
    # принимает и обёртку {"tables": {...}} — permissions_table_map, S11005)
    permissions: dict[str, Any]
    graph_version: int | None  # пин снапшота реестра на прогон (ADR-006 §4.3)
    join_plan: dict[str, Any] | None
    skeleton: dict[str, Any] | None
    skeleton_hash: str | None
    sql: str | None
    validation: dict[str, Any] | None
    rows: list[Any] | None
    row_count: int | None
    compact: dict[str, Any] | None  # ResultCompact (pydantic — S15/ADR-008)
    final_answer: dict[str, Any] | None  # {text, sql, assumptions, usage_notes, флаги, cost} — S15
    error: dict[str, Any] | None  # {class, message; probe?/detail? — внутренние каналы (S9/S33)}
    diagnosis: dict[str, Any] | None  # {error_class, hint, retry_futile} — S14
    retry_count: int
    budget_used: dict[str, Any] | None  # {llm_calls: int, rub: float}
    route_flags: dict[str, Any]
    truncated: bool
    approximate: bool
    incomplete: bool
    # Обвязка orchestration (синк S00 стык 1 — тем же коммитом; ARCH-GATE R3/R4)
    visited_nodes: list[str]
    outcome: TerminalOutcome | None
    deadline_at: float | None  # time.monotonic() дедлайн прогона (кап 90 s)
    trace_id: str | None  # uuid прогона (корреляция RunContext/трейса — ADR-010)
    interrupted: bool  # прогон приостановлен GraphInterrupt — ждёт resume (R3 S08)
    # Целевой ReAct-контур (S11005, ADR-014): одно вложенное поле состояния solve
    solve: SolveState
