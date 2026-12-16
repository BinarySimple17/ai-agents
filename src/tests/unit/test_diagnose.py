"""Юнит-тесты diagnose_error (feat-014, S14 Task 1/3): сервис + узел FSM.

LLM в тестах — только моки (S00 правило 7): скриптованный двойник шлюза
(тул-выходы/сбои) + RecordingTracer. Бюджетный шов эскалации — инъекция
(ruling Q7 ARCH-GATE S09, прецедент generate_sql).
"""

import json

import pytest

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.llm_provider import (
    LLMProviderError,
    LLMResponse,
    ToolCall,
    Usage,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.services.degrade_node import make_degrade_node
from text_to_sql_agent.application.services.degrade_service import DegradeResult
from text_to_sql_agent.application.services.diagnose_error_node import (
    GENERATE_SQL_FAILED_FLAG,
    RETRY_GENERATE_SQL_FLAG,
    RETRY_TARGET_FLAG,
    RETRY_TARGET_GENERATE_SQL,
    make_diagnose_error_node,
)
from text_to_sql_agent.application.services.diagnose_error_service import (
    DiagnoseClass,
    DiagnoseService,
)
from text_to_sql_agent.application.services.generate_sql_node import (
    make_generate_sql_node,
)
from text_to_sql_agent.application.services.generate_sql_service import (
    GenerateSqlOutcome,
    GenerateSqlResult,
)

_DIAG_TOOL = "report_diagnosis"


class ScriptedLLM:
    """Двойник LLMProvider: очередь ответов/сбоев + счётчик вызовов по ролям."""

    def __init__(self, script: list[LLMResponse | Exception]) -> None:
        self.script = list(script)
        self.calls: list[tuple[str, object]] = []

    def complete(self, role, messages, *, tools=None):
        self.calls.append((role, messages))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def embed(self, texts):
        return [[0.0]] * len(texts)

    def reset_request_budget(self) -> None:
        return None

    @property
    def exhausted(self) -> bool:
        return not self.script


def _tool_response(error_class: str, hint: str = "исправь условие фильтра") -> LLMResponse:
    arguments = json.dumps({"error_class": error_class, "regeneration_hint": hint})
    return LLMResponse(
        tool_calls=[ToolCall(id="t1", name=_DIAG_TOOL, arguments=arguments)],
        usage=Usage(tokens_in=10, tokens_out=5),
        model="qwen-fake",
    )


def _base_state(**overrides):
    state = {
        "user_id": "u1",
        "trace_id": "tr-1",
        "error": {"class": "timeout", "message": "выполнение превысило лимит времени"},
        "sql": "SELECT count(*) FROM orders JOIN customers ON orders.customer_id = customers.id",
        "validation": None,
        "retry_count": 0,
        "route_flags": {},
        "budget_used": {"llm_calls": 0, "rub": 0.0},
        "diagnosis": None,
    }
    state.update(overrides)
    return state


# --- Сервис: детерминированная пред-классфикация (без LLM) ---


@pytest.mark.parametrize(
    ("raw_class", "expected"),
    [
        ("permission_denied", DiagnoseClass.PERMISSIONS),
        ("read_only", DiagnoseClass.PERMISSIONS),
        ("acl_denied", DiagnoseClass.PERMISSIONS),
        ("connection", DiagnoseClass.CONNECTION),
    ],
)
def test_futile_classes_skip_llm(raw_class: str, expected: DiagnoseClass) -> None:
    """Права/инфраструктура — повтор бессмыслен: ретрай LLM не тратится (ADR-005, S00-8)."""
    llm = ScriptedLLM([])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(error_class=raw_class, error_message="отказ")
    assert result.verdict is not None
    assert result.verdict.error_class is expected
    assert result.verdict.retry_futile is True
    assert result.llm_calls == 0
    assert llm.calls == []


def test_unknown_class_falls_back_to_service_llm() -> None:
    llm = ScriptedLLM([_tool_response("syntax")])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(error_class="unknown", error_message="что-то сломалось")
    assert result.verdict is not None
    assert result.verdict.error_class is DiagnoseClass.SYNTAX
    assert result.verdict.retry_futile is False


# --- Сервис: LLM-разбор через тул (ADR-008) ---


def test_llm_diagnosis_parses_tool_output() -> None:
    # S33: LLM-контур — прочий syntax/timeout/empty; validate_hallucination
    # ушёл в код-подсказку (semantics без LLM) — тест см. test_semantics_hint_*
    llm = ScriptedLLM([_tool_response("timeout", "ужать выборку периодом")])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(
        error_class="timeout",
        error_message="запрос превысил лимит времени",
        sql="SELECT * FROM orders",
    )
    assert result.verdict is not None
    assert result.verdict.error_class is DiagnoseClass.TIMEOUT
    assert result.verdict.retry_futile is False  # A3: вердикт модели ретрабелен по построению
    assert result.llm_calls == 1
    # Контекст ретрая (D-016): последний SQL + ошибка в промпте
    role, messages = llm.calls[0]
    assert role == "cheap"
    prompt = messages[-1]["content"]
    assert "SELECT * FROM orders" in prompt
    assert "превысил лимит времени" in prompt


def test_semantics_hint_built_from_db_detail_and_catalog_no_llm() -> None:
    """S33 A4: «объекта нет» с уровня БД → класс semantics, LLM не вызывается
    (шпион), подсказка кода несёт фактические колонки (ловушка 2: модель не
    видела реальных имён — при temperature 0 она повторяла бы тот же SQL)."""
    llm = ScriptedLLM([])  # шпион: ни одного вызова быть не должно
    service = DiagnoseService(
        llm=llm,
        columns_catalog=lambda tables: {"orders": ("order_id", "customer_id", "total")},
    )
    result = service.diagnose(
        error_class="semantics",
        error_message="по этому вопросу данных не нашлось — проверим условия выборки и повторим",
        error_detail="column orders.client_id does not exist",
        plan_tables=frozenset({"orders", "customers"}),
        permissions={"orders": ["*"], "customers": ["*"]},
        sql="SELECT orders.client_id FROM orders",
    )
    assert result.verdict is not None
    assert result.verdict.error_class is DiagnoseClass.SEMANTICS
    assert result.verdict.retry_futile is False  # регенерация оправдана
    assert result.llm_calls == 0
    assert llm.calls == []  # LLM не тратится (аудит A4)
    hint = result.verdict.regeneration_hint
    assert "client_id" in hint  # сырой текст БД — фактическое имя
    assert "customer_id" in hint  # доступные колонки из каталога (мир пользователя)


def test_semantics_hint_respects_column_grant_no_leak() -> None:
    """Ревью S33 I-1 (ловушка 1): раздел «доступные колонки» строится из ГРАНТОВ,
    не из сырого каталога — при явном списке колонок имена вне гранта (в т.ч.
    PII) во внешний LLM не отдаются. Bite: на до-фиксовом коде 00fc386 тест
    падает TypeError (нет permissions-параметра); PII-утверждения кусают
    частичный фикс «сигнатура есть, фильтр снят» — hint содержит client_id/
    email из каталога (воспроизведено мутацией ревьюера)."""
    llm = ScriptedLLM([])
    service = DiagnoseService(
        llm=llm,
        columns_catalog=lambda tables: {"orders": ("id", "total", "client_id", "email")},
    )
    result = service.diagnose(
        error_class="semantics",
        error_message="фиксированный текст",
        error_detail="column orders.region does not exist",
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["id", "total"]},  # явный список: client_id/email вне гранта
    )
    hint = result.verdict.regeneration_hint
    assert "client_id" not in hint
    assert "email" not in hint
    assert "total" in hint  # грант виден
    assert "region" in hint  # сырой текст БД — имя из SQL самого пользователя
    assert result.llm_calls == 0


def test_node_semantics_hint_hides_tables_outside_permissions() -> None:
    """Ревью S33 I-1 (node-уровень): таблица в skeleton вне прав пользователя —
    её колонки в hint не попадают (defense-in-depth против дрейфа skeleton).
    На до-фиксовом коде hint содержит колонки secrets (bite)."""
    llm = ScriptedLLM([])
    service = DiagnoseService(
        llm=llm,
        columns_catalog=lambda tables: {
            "orders": ("id", "total"),
            "secrets": ("salary", "ssn"),
        },
    )
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            error={
                "class": "semantics",
                "message": "по этому вопросу данных не нашлось",
                "detail": "column orders.region does not exist",
            },
            skeleton={"tables": ["orders", "secrets"]},
            permissions={"orders": ["*"]},
        )
    )
    hint = updated["diagnosis"]["hint"]
    assert "salary" not in hint
    assert "ssn" not in hint
    assert "secrets" not in hint
    assert "total" in hint  # грант '*' — каталог видимой таблицы
    assert llm.calls == []  # semantics — код-контур, LLM не тратится


def test_semantics_hint_from_validator_issues_only() -> None:
    """validate_hallucination: факты валидатора уже несут реальные имена —
    каталог не читается даже при наличии plan_tables (специфичность источников,
    ревью S33 I-1), LLM не тратится (контур 2, S33)."""
    llm = ScriptedLLM([])
    catalog_calls: list[frozenset[str]] = []

    def _catalog(tables: frozenset[str]) -> dict[str, frozenset[str]]:
        catalog_calls.append(tables)
        return {}

    service = DiagnoseService(llm=llm, columns_catalog=_catalog)
    result = service.diagnose(
        error_class="validate_hallucination",
        error_message="часть данных по этому вопросу вам недоступна — повторите позже",
        validation_issues=(
            "колонка client_id отсутствует в мире агента — у orders доступные: id, total",
        ),
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"]},
    )
    assert result.verdict is not None
    assert result.verdict.error_class is DiagnoseClass.SEMANTICS
    assert result.llm_calls == 0
    assert catalog_calls == []  # факты валидатора достаточны — шов не читается
    assert "client_id" in result.verdict.regeneration_hint


def test_semantics_hint_survives_catalog_failure() -> None:
    """Сбой шва каталога не роняет разбор: подсказка без раздела «доступные
    колонки», факты из detail остаются (честный fallback, R2 S33)."""
    llm = ScriptedLLM([])

    def boom(tables: frozenset[str]) -> dict[str, frozenset[str]]:
        raise RightsUnavailableError("db down")

    service = DiagnoseService(llm=llm, columns_catalog=boom)
    result = service.diagnose(
        error_class="semantics",
        error_message="фиксированный текст",
        error_detail="column orders.client_id does not exist",
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"]},
    )
    assert result.verdict is not None
    hint = result.verdict.regeneration_hint
    assert "client_id" in hint
    assert "доступные колонки" not in hint


def test_probe_context_flows_into_prompt() -> None:
    """Факты COUNT-пробы (error["probe"], ревью Important-1) — в контексте разбора."""
    llm = ScriptedLLM([_tool_response("empty", "проверь условия джойна и фильтры")])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(
        error_class="empty",
        error_message="по этому вопросу данных не нашлось — проверим условия выборки и повторим",
        sql="SELECT orders.order_id FROM orders JOIN order_items ON ...",
        probe_context="проба COUNT по таблицам плана — orders: 400, order_items: 1000",
    )
    assert result.verdict is not None
    assert result.verdict.error_class is DiagnoseClass.EMPTY
    _, messages = llm.calls[0]
    prompt = messages[-1]["content"]
    assert "orders: 400" in prompt  # факты пробы видны диагносту
    assert "проба COUNT" in prompt


def test_db_detail_flows_into_prompt_for_llm_classes() -> None:
    """S33: сырой текст БД (error["detail"]) — в промпте LLM-классов: модель
    видит фактические имена (фиксированный message их больше не несёт)."""
    llm = ScriptedLLM([_tool_response("timeout", "ужать")])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(
        error_class="timeout",
        error_message="запрос оказался слишком тяжёлым — попробуйте сузить вопрос",
        error_detail="canceling statement due to statement timeout",
    )
    assert result.verdict is not None
    _, messages = llm.calls[0]
    prompt = messages[-1]["content"]
    assert "canceling statement due to statement timeout" in prompt


def test_retry_futile_is_code_decision_not_model() -> None:
    """Регрессия A3 (падает на до-фиксовом коде): модель возвращает класс
    «permissions» — до фикса ретрай снимался выходом модели (retry_futile=True
    от класса LLM); после — класс вне enum тула отклоняется приёмкой (M1),
    futile-вердикт может дать только детерминированная карта по классу ошибки.
    """

    class FutileTool:
        def complete(self, role, messages, *, tools=None):
            return _tool_response("permissions", "вне прав")

        def embed(self, texts):
            return [[0.0]]

        def reset_request_budget(self) -> None:
            return None

    service = DiagnoseService(llm=FutileTool())
    result = service.diagnose(error_class="timeout", error_message="таймаут")
    # Верdict модели с классом permissions НЕ принимается: M1 исчерпан — честный
    # «разбор не удался», ретрай не назначается (деградация — валидный исход),
    # а не futile-вердикт от поля модели
    assert result.verdict is None
    assert result.llm_calls == 3  # все попытки M1 ушли на отклонённые выходы


@pytest.mark.parametrize(
    "bad_response",
    [
        LLMResponse(text="просто текст без тула", model="qwen-fake"),  # reasoning-only (D-021)
        _tool_response("not_a_class"),  # класс вне enum
        _tool_response("syntax", "   "),  # пустая подсказка
    ],
)
def test_invalid_llm_output_retries_m1(bad_response: LLMResponse) -> None:
    """Невалидный выход → ретрай M1: попытка 2 — та же роль + текст ошибки (D-016)."""
    llm = ScriptedLLM([bad_response, _tool_response("syntax", "убери лишнюю скобку")])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(error_class="syntax", error_message="битый SQL")
    assert result.verdict is not None
    assert result.verdict.error_class is DiagnoseClass.SYNTAX
    assert result.llm_calls == 2
    assert len(llm.calls) == 2
    _, second_messages = llm.calls[1]
    assert "Ошибка предыдущей попытки" in second_messages[-1]["content"]


def test_m1_exhaustion_is_honest_unavailable() -> None:
    """Исчерпание M1 на невалидных выходах — разбор не удался, вердикта нет (S00-8)."""
    llm = ScriptedLLM([LLMResponse(text="мусор", model="m")] * 3)
    service = DiagnoseService(llm=llm)
    result = service.diagnose(error_class="syntax", error_message="битый SQL")
    assert result.verdict is None
    assert result.error is not None
    assert result.llm_calls == 3


def test_call_limit_cuts_retries_and_names_cap() -> None:
    """D-053: лимит визита из остатка капа — один вызов разбора, причина в тексте."""
    llm = ScriptedLLM([LLMResponse(text="мусор", model="m")])
    result = DiagnoseService(llm=llm).diagnose(
        error_class="syntax", error_message="битый SQL", max_llm_calls=1
    )
    assert result.verdict is None
    assert result.llm_calls == 1
    assert "1 из 3" in (result.error or "")
    assert "остаток глобального капа" in (result.error or "")


def test_escalation_attempt3_checks_budget_seam() -> None:
    """Попытка 3 — уровень вверх (cheap→mid) только при остатке выше резерва 0,6 ₽."""

    class RoleSpy(ScriptedLLM):
        def __init__(self, script) -> None:
            super().__init__(script)
            self.seen_roles: list[str] = []

        def complete(self, role, messages, *, tools=None):
            self.seen_roles.append(role)
            return super().complete(role, messages, tools=tools)

    llm = RoleSpy(
        [
            LLMResponse(text="мусор", model="m"),
            LLMResponse(text="мусор", model="m"),
            _tool_response("timeout", "эскалация сработала"),  # S33: enum тула без semantics
        ]
    )
    service = DiagnoseService(llm=llm, budget_remaining_roubles=lambda: 1.5)
    result = service.diagnose(error_class="syntax", error_message="битый SQL")
    assert result.verdict is not None
    assert llm.seen_roles == ["cheap", "cheap", "mid"]


def test_escalation_rejected_when_budget_below_reserve() -> None:
    """Резерв 0,6 ₽ не покрывается — честный отказ без эскалации (ADR-007 §4.3)."""
    llm = ScriptedLLM(
        [
            LLMResponse(text="мусор", model="m"),
            LLMResponse(text="мусор", model="m"),
        ]
    )
    service = DiagnoseService(llm=llm, budget_remaining_roubles=lambda: 0.4)
    result = service.diagnose(error_class="syntax", error_message="битый SQL")
    assert result.verdict is None
    assert len(llm.calls) == 2  # попытка 3 не тратится


def test_llm_unavailable_is_not_crash() -> None:
    llm = ScriptedLLM([LLMProviderError("шлюз недоступен")])
    service = DiagnoseService(llm=llm)
    result = service.diagnose(error_class="timeout", error_message="таймаут")
    assert result.verdict is None
    assert "шлюз недоступен" in (result.error or "")


# --- Узел FSM: флаги ретрая, diagnosis в state, трейс ---


def test_node_sets_retry_flag_for_retryable_class() -> None:
    service = DiagnoseService(llm=ScriptedLLM([_tool_response("timeout", "ужать выборку")]))
    tracer = RecordingTracer()
    node = make_diagnose_error_node(service, tracer=tracer)
    updated = node(_base_state())
    assert updated["route_flags"]["retry_generate_sql"] is True
    assert updated["diagnosis"]["error_class"] == "timeout"
    assert "ужать выборку" in updated["diagnosis"]["hint"]
    assert updated["diagnosis"]["retry_futile"] is False
    assert updated["budget_used"]["llm_calls"] == 1
    assert "diagnose.verdict" in tracer.names()


def test_node_no_retry_flag_when_futile() -> None:
    service = DiagnoseService(llm=ScriptedLLM([]))
    node = make_diagnose_error_node(service)
    updated = node(_base_state(error={"class": "permission_denied", "message": "RLS"}))
    assert "retry_generate_sql" not in updated["route_flags"]
    assert updated["diagnosis"]["retry_futile"] is True
    assert updated["budget_used"]["llm_calls"] == 0


def test_node_no_retry_flag_when_attempts_exhausted() -> None:
    """Fuse ≤ 3 на узел: ретрай-визит 3 исчерпан — флага нет → degrade (routing)."""
    service = DiagnoseService(llm=ScriptedLLM([_tool_response("timeout", "подсказка")]))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},  # гейт уже дважды провёл ретрай
        )
    )
    assert "retry_generate_sql" not in updated["route_flags"]


def test_node_marks_generator_exhaustion_for_degrade_cause() -> None:
    """S62 (BL-086): fuse исчерпан — носитель cause generator в degrade (R2).

    Флаг ретрая не назначается; вместо TECHNICAL degrade_node обязан увидеть
    детерминированное исчерпание генератора (generate_sql_failed).
    """
    service = DiagnoseService(llm=ScriptedLLM([_tool_response("timeout", "подсказка")]))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},  # гейт уже дважды провёл ретрай
        )
    )
    assert "retry_generate_sql" not in updated["route_flags"]
    assert updated["route_flags"][GENERATE_SQL_FAILED_FLAG] is True


def test_node_futile_at_exhaustion_does_not_mark_generator() -> None:
    """S62 (BL-086): futile-класс (хранилище недоступно) — не отказ генератора.

    При исчерпанном fuse флаг generate_sql_failed НЕ ставится: «переформулируйте»
    было бы ложью, сбой инфраструктурный (S00-8).
    """
    service = DiagnoseService(llm=ScriptedLLM([]))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            error={"class": "connection", "message": "хранилище недоступно"},
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},
        )
    )
    assert updated["diagnosis"]["retry_futile"] is True
    assert GENERATE_SQL_FAILED_FLAG not in updated["route_flags"]


class _DegradeStub:
    """Двойник DegradeService: запоминает вердикт-причину, LLM не нужен."""

    def __init__(self) -> None:
        self.case = None

    def formulate(self, *, case):
        self.case = case
        return DegradeResult(text="ok", used_llm=False, llm_calls=0, error=None)


def _merge(state: dict, updated: dict) -> dict:
    """FSM доносит частичный апдейт узла до следующего — сливаем с входом."""
    return {**state, **updated}


def test_node_futile_at_exhaustion_drops_stale_retry_flag() -> None:
    """S62 I-1: стейл retry-флаг прошлого визита не даёт ложный cause generator.

    На входе — реальный повторный визит: гейт уже дважды провёл ретрай и оставил
    решенческий флаг True. Futile-разбор ретрай не назначает — узел обязан
    погасить флаг, иначе degrade отнесёт инфраструктурный сбой к генератору.
    """
    from text_to_sql_agent.orchestration.routing import route_diagnose_error

    service = DiagnoseService(llm=ScriptedLLM([]))
    state = _base_state(
        error={"class": "connection", "message": "хранилище недоступно"},
        retry_count=2,
        route_flags={
            RETRY_GENERATE_SQL_FLAG: True,
            RETRY_TARGET_FLAG: RETRY_TARGET_GENERATE_SQL,
        },
    )
    updated = make_diagnose_error_node(service)(state)
    assert RETRY_GENERATE_SQL_FLAG not in updated["route_flags"]
    assert GENERATE_SQL_FAILED_FLAG not in updated["route_flags"]

    merged = _merge(state, updated)
    assert route_diagnose_error(merged) == "degrade"
    degrade = _DegradeStub()
    make_degrade_node(degrade)(merged)
    assert degrade.case.cause.value == "technical"


def test_node_futile_before_exhaustion_drops_stale_retry_flag() -> None:
    """S62 I-1: futile-класс не ретраится даже при стейл-флаге и attempts < MAX.

    Повтор визита на попытке 2: провал должен уйти в degrade, а не в лишний
    дорогой вызов генератора (ADR-005/S00-8).
    """
    from text_to_sql_agent.orchestration.routing import route_diagnose_error

    service = DiagnoseService(llm=ScriptedLLM([]))
    state = _base_state(
        error={"class": "connection", "message": "хранилище недоступно"},
        retry_count=1,
        route_flags={
            RETRY_GENERATE_SQL_FLAG: True,
            RETRY_TARGET_FLAG: RETRY_TARGET_GENERATE_SQL,
        },
    )
    updated = make_diagnose_error_node(service)(state)
    assert RETRY_GENERATE_SQL_FLAG not in updated["route_flags"]
    assert route_diagnose_error(_merge(state, updated)) == "degrade"


def test_node_retry_target_counter_reset_via_other_target() -> None:
    """Чужой счётчик (ретраился другой узел) не ограничивает генератор — попытка 2."""
    service = DiagnoseService(llm=ScriptedLLM([_tool_response("timeout", "подсказка")]))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            retry_count=2,
            route_flags={"retry_target": "plan_joins"},
        )
    )
    assert updated["route_flags"]["retry_generate_sql"] is True


def test_node_unavailable_does_not_set_retry_flag() -> None:
    """Разбор не удался (шлюз недоступен) — ретрай не назначается: degrade (S00-8)."""
    service = DiagnoseService(llm=ScriptedLLM([LLMProviderError("шлюз недоступен")]))
    tracer = RecordingTracer()
    node = make_diagnose_error_node(service, tracer=tracer)
    updated = node(_base_state())
    assert "retry_generate_sql" not in updated["route_flags"]
    assert "diagnose.unavailable" in tracer.names()


def test_node_missing_error_is_fail_closed_defect() -> None:
    """diagnose_error без state.error — подмена каркаса: без флага ретрая (degrade-ветка)."""
    service = DiagnoseService(llm=ScriptedLLM([]))
    tracer = RecordingTracer()
    node = make_diagnose_error_node(service, tracer=tracer)
    updated = node(_base_state(error=None))
    assert "retry_generate_sql" not in updated["route_flags"]
    assert "diagnose.unavailable" in tracer.names()


def test_node_missing_identity_is_fail_closed() -> None:
    service = DiagnoseService(llm=ScriptedLLM([]))
    node = make_diagnose_error_node(service)
    updated = node(_base_state(user_id=""))
    assert "retry_generate_sql" not in updated["route_flags"]


def test_node_missing_identity_drops_stale_retry_flag() -> None:
    """S62 re-review: дефект каркаса — fail-closed без ретрая даже при стейл-флаге.

    ``_unavailable`` не назначает ретрай; оставленный True флаг прошлого визита
    увёл бы route_diagnose_error в повтор вопреки контракту узла.
    """
    from text_to_sql_agent.orchestration.routing import route_diagnose_error

    service = DiagnoseService(llm=ScriptedLLM([]))
    node = make_diagnose_error_node(service)
    state = _base_state(
        user_id="",
        retry_count=1,
        route_flags={
            RETRY_GENERATE_SQL_FLAG: True,
            RETRY_TARGET_FLAG: RETRY_TARGET_GENERATE_SQL,
        },
    )
    updated = node(state)
    assert RETRY_GENERATE_SQL_FLAG not in updated["route_flags"]
    assert route_diagnose_error(_merge(state, updated)) == "degrade"


def test_node_probe_empty_class_diagnosed_with_hint() -> None:
    """Проба (0 строк, потерянный джойн): класс empty — ретрай с подсказкой (state-agent v1.5)."""
    service = DiagnoseService(llm=ScriptedLLM([_tool_response("empty", "проверь условие джойна")]))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            error={"class": "empty", "message": "проба: строки есть во всех таблицах, джойн пуст"},
            validation=None,
        )
    )
    assert updated["route_flags"]["retry_generate_sql"] is True
    assert updated["diagnosis"]["error_class"] == "empty"


# --- Parity флагов: application не импортирует orchestration (прецедент S11) ---


def test_flag_names_parity_with_routing() -> None:
    from text_to_sql_agent.orchestration.routing import (  # noqa: PLC0415 — только тест
        FLAG_GENERATE_SQL_FAILED,
        FLAG_RETRY_GENERATE_SQL,
        FLAG_RETRY_TARGET,
    )

    assert RETRY_GENERATE_SQL_FLAG == FLAG_RETRY_GENERATE_SQL
    assert RETRY_TARGET_FLAG == FLAG_RETRY_TARGET
    assert RETRY_TARGET_GENERATE_SQL == "generate_sql"
    assert GENERATE_SQL_FAILED_FLAG == FLAG_GENERATE_SQL_FAILED


# --- Подсказка доходит до retry-контекста generate_sql (Task 1) ---


class RecordingGenerateService:
    """Двойник генератора: фиксирует kwargs вызова generate()."""

    def __init__(self) -> None:
        self.kwargs: dict | None = None

    def generate(self, **kwargs):
        self.kwargs = kwargs
        return GenerateSqlResult(outcome=GenerateSqlOutcome.SQL, sql="SELECT 1", llm_calls=1)


def test_hint_flows_into_generate_retry_context() -> None:
    """D-016: в контекст ретрая — последний SQL + разбор ошибки (raw + подсказка)."""
    gen_service = RecordingGenerateService()
    node = make_generate_sql_node(gen_service)
    state = {
        "user_id": "u1",
        "question": "Сколько заказов?",
        "skeleton": {
            "tables": ("orders", "customers"),
            "from_table": "orders",
            "join_sections": ("JOIN customers ON orders.customer_id = customers.id",),
            "mandatory_predicates": (),
            "skeleton_hash": "h",
        },
        "assumptions": [],
        "permissions": {"orders": ["id"], "customers": ["id"]},
        "sql": "SELECT bad FROM orders",
        "error": {"class": "timeout", "message": "выполнение превысило лимит времени"},
        "diagnosis": {
            "error_class": "timeout",
            "hint": "ужать выборку периодом",
            "retry_futile": False,
        },
        "retry_count": 1,
        "route_flags": {"retry_target": "generate_sql"},
        "budget_used": {"llm_calls": 0, "rub": 0.0},
        "trace_id": "tr-1",
    }
    node(state)
    assert gen_service.kwargs is not None
    assert gen_service.kwargs["last_sql"] == "SELECT bad FROM orders"
    last_error = gen_service.kwargs["last_error"]
    assert last_error is not None
    assert "выполнение превысило лимит времени" in last_error
    assert "ужать выборку периодом" in last_error


def test_hint_ignored_outside_fsm_retry() -> None:
    """Затерявшаяся diagnosis без активного ретрая не превращается в контекст (прецедент S10)."""
    gen_service = RecordingGenerateService()
    node = make_generate_sql_node(gen_service)
    state = {
        "user_id": "u1",
        "question": "Сколько заказов?",
        "skeleton": {
            "tables": ("orders", "customers"),
            "from_table": "orders",
            "join_sections": ("JOIN customers ON orders.customer_id = customers.id",),
            "mandatory_predicates": (),
            "skeleton_hash": "h",
        },
        "assumptions": [],
        "permissions": {"orders": ["id"], "customers": ["id"]},
        "sql": "SELECT bad FROM orders",
        "error": {"class": "timeout", "message": "ошибка"},
        "diagnosis": {"error_class": "timeout", "hint": "подсказка", "retry_futile": False},
        "retry_count": 0,
        "route_flags": {},
        "budget_used": {"llm_calls": 0, "rub": 0.0},
        "trace_id": "tr-1",
    }
    node(state)
    assert gen_service.kwargs is not None
    assert gen_service.kwargs["last_sql"] is None
    assert gen_service.kwargs["last_error"] is None


# --- Правило v1 перепланирования (S34): парсер, классификация, узел ---


def test_extract_missing_object_from_validator_issues() -> None:
    from text_to_sql_agent.application.services.diagnose_error_service import (
        extract_missing_object,
    )

    # «таблица X вне плана» (_check_skeleton: таблица мира вне скелета)
    assert extract_missing_object(
        None, ("таблица revenue вне плана — разрешены только таблицы плана («таблицы ⊆ план»)",)
    ) == ("table", "revenue")
    # «колонка X отсутствует в мире агента — …» (_check_columns)
    assert extract_missing_object(
        None,
        ("колонка bonus_amount отсутствует в мире агента — у orders доступные: id, total",),
    ) == ("column", "bonus_amount")


def test_extract_missing_object_from_pg_detail() -> None:
    from text_to_sql_agent.application.services.diagnose_error_service import (
        extract_missing_object,
    )

    # Сырой текст СУБД (error["detail"] — execute_sql): relation/column does not exist
    assert extract_missing_object('relation "campaigns" does not exist', ()) == (
        "table",
        "campaigns",
    )
    assert extract_missing_object('column "name" does not exist', ()) == ("column", "name")
    assert extract_missing_object("column customers.name does not exist", ()) == (
        "column",
        "customers.name",
    )
    # BL-066.2: типовая PG-форма с `of relation` — распознаётся как колонка
    # (до фикса regex требовал `does not exist` сразу после имени)
    assert extract_missing_object('column "name" of relation "customers" does not exist', ()) == (
        "column",
        "name",
    )
    assert extract_missing_object("column name of relation customers does not exist", ()) == (
        "column",
        "name",
    )


def test_extract_missing_object_unrecognized_is_none() -> None:
    from text_to_sql_agent.application.services.diagnose_error_service import (
        extract_missing_object,
    )

    assert extract_missing_object("истёк statement_timeout", ()) is None
    assert extract_missing_object(None, ()) is None
    # issues валидатора подавляют сырой текст БД (специфичность — S33-прецедент)
    assert extract_missing_object(
        'relation "x" does not exist', ("таблица revenue вне плана — …",)
    ) == ("table", "revenue")


def _replan_service(catalog: dict[str, frozenset[str]] | None = None) -> DiagnoseService:
    """Реальный сервис с швом каталога (semantics-контур — LLM не зовётся)."""

    def _catalog(tables: frozenset[str]) -> dict[str, frozenset[str]]:
        if catalog is None:
            raise RightsUnavailableError("каталог недоступен")
        return {t: catalog.get(t, frozenset()) for t in tables}

    return DiagnoseService(llm=ScriptedLLM([]), columns_catalog=_catalog)


def _catalog_of(tables: frozenset[str]) -> dict[str, frozenset[str]]:
    # Мир пользователя: колонки фактического стенда (a4-сид-аналог в юните)
    world = {
        "orders": {"order_id", "customer_id", "total"},
        "customers": {"id", "name", "city"},
    }
    return {t: frozenset(world.get(t, set())) for t in tables}


def test_replan_decision_object_in_world_not_in_plan() -> None:
    """Правило v1: колонка вне таблиц плана, но в мире пользователя → перепланирование."""
    service = _replan_service(_catalog_of(frozenset({"orders", "customers"})))
    decision = service.replan_decision(
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"], "customers": ["*"]},
        error_detail='column "name" does not exist',
        validation_issues=(),
    )
    assert decision.replan is True
    assert decision.object_kind == "column"
    assert decision.missing_object == "name"


def test_replan_decision_table_in_world_not_in_plan() -> None:
    service = _replan_service({"orders": frozenset({"order_id"})})
    decision = service.replan_decision(
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"], "campaigns": ["*"]},
        error_detail='relation "campaigns" does not exist',
        validation_issues=(),
    )
    assert decision.replan is True
    assert decision.object_kind == "table"
    assert decision.missing_object == "campaigns"


def test_replan_decision_object_in_plan_is_generator_error() -> None:
    """Объект есть в таблице плана: ретрай/перепланирование не назначаются (исход прежний)."""
    service = _replan_service({"orders": frozenset({"order_id", "customer_id", "total"})})
    decision = service.replan_decision(
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"]},
        error_detail='column "total" does not exist',
        validation_issues=(),
    )
    assert decision.replan is False


def test_replan_decision_object_nowhere_is_hallucination() -> None:
    """Объекта нет нигде в мире — галлюцинация, «как сейчас» (без перепланирования)."""
    service = _replan_service({"orders": frozenset({"order_id"})})
    decision = service.replan_decision(
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"]},
        error_detail='column "wizards" does not exist',
        validation_issues=(),
    )
    assert decision.replan is False


def test_replan_decision_fail_closed_on_catalog_failure() -> None:
    """Каталог недоступен (RightsUnavailableError) — fail-closed без перепланирования."""
    service = _replan_service(None)  # каталог бросает RightsUnavailableError
    decision = service.replan_decision(
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"], "customers": ["*"]},
        error_detail='column "name" does not exist',
        validation_issues=(),
    )
    assert decision.replan is False


def test_replan_decision_unrecognized_object_no_replan() -> None:
    service = _replan_service({})
    decision = service.replan_decision(
        plan_tables=frozenset({"orders"}),
        permissions={"orders": ["*"]},
        error_detail="истёк statement_timeout",
        validation_issues=(),
    )
    assert decision.replan is False


def test_node_sets_replan_flag_when_generator_exhausted_and_object_outside_plan() -> None:
    """S34: генератор исчерпан + объект в мире вне плана → флаг перепланирования."""
    service = _replan_service(_catalog_of(frozenset({"orders", "customers"})))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            error={
                "class": "semantics",
                "message": "ошибка выполнения",
                "detail": 'column "name" does not exist',
            },
            skeleton={"tables": ["orders"]},
            permissions={"orders": ["*"], "customers": ["*"]},
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},  # гейт дважды провёл ретрай
        )
    )
    assert updated["route_flags"].get("retry_plan_joins") is True
    assert "retry_generate_sql" not in updated["route_flags"]
    # Подсказка планёра: провалившийся план не покрывает объект (S34 Task 3)
    assert "в плане нет таблицы с колонкой name" in updated["diagnosis"]["hint"]
    assert updated["diagnosis"]["error_class"] == "semantics"


def test_node_schema_qualified_plan_table_is_not_outside_plan() -> None:
    """BL-066.1: schema-qualified таблица плана нормализуется — ложного replan нет."""
    service = _replan_service(_catalog_of(frozenset({"orders", "customers"})))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            error={
                "class": "semantics",
                "message": "ошибка выполнения",
                "detail": 'relation "orders" does not exist',
            },
            skeleton={"tables": ["public.orders"]},
            permissions={"orders": ["*"], "customers": ["*"]},
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},
        )
    )
    # orders — таблица плана (bare-нормализация): replan не назначается,
    # исход прежний — отказ генератора
    assert "retry_plan_joins" not in updated["route_flags"]
    assert updated["route_flags"].get("generate_sql_failed") is True


def test_node_no_replan_flag_when_object_inside_plan() -> None:
    service = _replan_service({"orders": frozenset({"order_id", "customer_id", "total"})})
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            error={
                "class": "semantics",
                "message": "ошибка выполнения",
                "detail": 'column "total" does not exist',
            },
            skeleton={"tables": ["orders"]},
            permissions={"orders": ["*"]},
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},
        )
    )
    assert "retry_plan_joins" not in updated["route_flags"]


def test_node_no_replan_flag_for_llm_verdict_classes() -> None:
    """LLM-вердикт (не semantics-контур) перепланирование не назначает — A3/S33."""
    service = DiagnoseService(llm=ScriptedLLM([_tool_response("timeout", "ужать")]))
    node = make_diagnose_error_node(service)
    updated = node(
        _base_state(
            retry_count=2,
            route_flags={"retry_target": "generate_sql"},
        )
    )
    assert "retry_plan_joins" not in updated["route_flags"]


def test_replan_hint_names_only_from_user_world() -> None:
    """S9-инвариант подсказки: имена — из мира пользователя (replan-условие)."""
    from text_to_sql_agent.application.services.diagnose_error_service import (
        ReplanDecision,
        replan_hint,
    )

    column_hint = replan_hint(
        ReplanDecision(replan=True, object_kind="column", missing_object="name")
    )
    table_hint = replan_hint(
        ReplanDecision(replan=True, object_kind="table", missing_object="campaigns")
    )
    assert "name" in column_hint
    assert "campaigns" in table_hint


def test_flag_names_parity_replan_with_routing() -> None:
    """S34: узел дублирует имя флага routing литералом — parity-гвард."""
    from text_to_sql_agent.application.services.diagnose_error_node import RETRY_PLAN_JOINS_FLAG
    from text_to_sql_agent.orchestration.routing import FLAG_RETRY_PLAN_JOINS

    assert RETRY_PLAN_JOINS_FLAG == FLAG_RETRY_PLAN_JOINS
