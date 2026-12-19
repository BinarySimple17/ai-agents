"""Типизированные контракты ReAct solve-фазы (ADR-014 §4.2–4.4; S11004).

Домен без IO, без LLM, без конфига и без знания о LangGraph/OpenAI-разметке:
value objects действия модели (`SolveAction`), наблюдения инструмента
(`ToolObservation`) и типизированного финала solve (`SolveFinal`), отдельного
от `final_answer` интерпретатора. Парсинг ответа LLM и валидация аргументов —
application-слой (`solve_action_parser.py`, `tool_catalog.py`).

Наблюдение — недоверенные данные: payload ограничен по размеру и обрезается
рекурсивно (JSON-структура остаётся валидной), сообщение и класс ошибки —
ограниченной длины. Ошибки инструмента типизированы: политический/ACL-отказ
(`ToolPolicyDeniedError`) неретраибелен, прочие — ретраибельное наблюдение.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from text_to_sql_agent.domain.join_plan import JoinPlan
from text_to_sql_agent.domain.query_plan import QueryPlan
from text_to_sql_agent.domain.result_compact import ResultCompact

# Краткий план действия модели (ADR-014 §4.2 п.2: «не рассуждение вслух»):
# 500 символов — 2–3 предложения; длинный текст — не управляющий сигнал,
# а попытка протащить свободную прозу в трассу. Превышение — ошибка действия (M1).
MAX_REASON_CHARS = 500
# Имя инструмента — идентификатор из каталога; 64 — с запасом длиннее любого
# базового имени, но не даёт модели неограниченный произвол в поле.
MAX_TOOL_NAME_CHARS = 64
# Безопасный предел сериализованного payload наблюдения для модели/трассы:
# наблюдение — недоверенные данные и не должно раздувать контекст/трейс.
MAX_OBSERVATION_PAYLOAD_CHARS = 4000
# Предел сообщения об ошибке наблюдения (одна короткая фраза, без деталей стека).
MAX_OBSERVATION_MESSAGE_CHARS = 300
# Предел summary типизированного финала solve.
MAX_SOLVE_SUMMARY_CHARS = 1000
# S11009/ask_clarification: один бизнес-вопрос пользователю (короткая фраза,
# ≤500 символов) + до 5 допущений (как у V5 clarify; D-049), каждое ≤300 —
# наблюдение/чекпоинт/CLI не раздуваются свободным текстом модели.
MAX_CLARIFY_QUESTION_CHARS = 500
MAX_CLARIFY_ASSUMPTIONS = 5
MAX_CLARIFY_ASSUMPTION_CHARS = 300
# Предел SQL-текста в контрактах solve (аргументы инструментов и SolveFinal):
# 20 000 символов — щедро для аналитического SELECT, но не позволяет
# неограниченному тексту раздувать состояние/трассу.
MAX_SOLVE_SQL_CHARS = 20_000
# Глубина истории наблюдений ReAct в state/промпте reason (S11005): старые
# наблюдения уже учтены в SQL/действиях; 12 — достаточно для длинного ремонта,
# но не даёт истории расти неограниченно в чекпоинте и промпте.
MAX_SOLVE_HISTORY = 12

# Минимальный остаток бюджета для попытки ужать вложенное значение: меньше 8
# символов — в JSON влезает только «{}»/«[]»/пара кавычек (бесполезный огрызок),
# поэтому элемент/ключ отбрасывается целиком, а структура остаётся валидной.
_MIN_TRUNCATED_ITEM_BUDGET = 8
# JSON-строка добавляет 2 кавычки; многоточие — один символ (U+2026).
_JSON_STRING_QUOTES = 2
_ELLIPSIS = "…"
# Минимальный валидный JSON-скаляр (например, `0`) — один символ.
_MIN_JSON_SCALAR_CHARS = 1

# Имя поля действия в JSON-аргументах tool call модели: краткий план шага.
# Единый источник для генерации tool-spec каталога и парсера действия.
REASON_FIELD = "reason"


class ToolError(Exception):
    """Базовая ошибка инструмента solve-фазы (домен; без деталей инфраструктуры)."""


class ToolPolicyDeniedError(ToolError):
    """ACL/политический отказ инструмента: неретраибельное наблюдение → degrade."""


class SolveAction(BaseModel):
    """Действие модели на шаге ReAct: reason + инструмент + аргументы."""

    model_config = ConfigDict(frozen=True)

    reason: str
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("reason")
    @classmethod
    def _reason_bounded(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("SolveAction.reason обязан быть непустым (fail-closed)")
        if len(value) > MAX_REASON_CHARS:
            raise ValueError(
                f"SolveAction.reason длиннее предела {MAX_REASON_CHARS} символов — "
                "краткий план действия, не рассуждение вслух"
            )
        return value

    @field_validator("tool")
    @classmethod
    def _tool_bounded(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("SolveAction.tool обязан быть непустым (fail-closed)")
        if len(value) > MAX_TOOL_NAME_CHARS:
            raise ValueError(f"SolveAction.tool длиннее предела {MAX_TOOL_NAME_CHARS} символов")
        return value


class ClarifyRequest(BaseModel):
    """Типизированный запрос уточнения от успешного `ask_clarification` (S11009).

    Внутренний VO (exclude-канал `ToolObservation.clarify_request`): в state
    попадает только вопрос (`AgentState.clarify_question`), сам VO в
    чекпоинт/трассу не сериализуется. Допущения — короткие бизнес-строки,
    не имена схемы (бизнес-гвард — в обработчике).
    """

    model_config = ConfigDict(frozen=True)

    question: str
    assumptions: tuple[str, ...] = ()

    @field_validator("question")
    @classmethod
    def _question_bounded(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("ClarifyRequest.question обязан быть непустым (fail-closed)")
        if len(value) > MAX_CLARIFY_QUESTION_CHARS:
            raise ValueError(
                f"ClarifyRequest.question длиннее предела {MAX_CLARIFY_QUESTION_CHARS} символов"
            )
        return value

    @field_validator("assumptions")
    @classmethod
    def _assumptions_bounded(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_CLARIFY_ASSUMPTIONS:
            raise ValueError(
                f"ClarifyRequest.assumptions: не более {MAX_CLARIFY_ASSUMPTIONS} допущений"
            )
        cleaned: list[str] = []
        for item in value:
            text = item.strip()
            if not text:
                raise ValueError("ClarifyRequest.assumptions не может содержать пустые строки")
            if len(text) > MAX_CLARIFY_ASSUMPTION_CHARS:
                raise ValueError(
                    "ClarifyRequest.assumption длиннее предела "
                    f"{MAX_CLARIFY_ASSUMPTION_CHARS} символов"
                )
            cleaned.append(text)
        return tuple(cleaned)


def _json_text(value: Any) -> str:
    """Компактная JSON-сериализация для измерения размера наблюдения."""
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def bound_json_value(value: Any, max_chars: int) -> tuple[Any, bool]:
    """Ужать JSON-значение под `max_chars`, не разрывая структуру.

    Возвращает `(значение, truncated)`: результат валиден как JSON и его
    компактная сериализация не длиннее `max_chars`. Строки режутся, словари и
    списки сохраняют структуру (часть элементов/ключей может отбрасываться),
    скаляры заменяются строковым представлением. failsafe для `max_chars <= 0`.
    """
    if max_chars <= 0:
        return "", True
    if len(_json_text(value)) <= max_chars:
        return value, False
    if isinstance(value, str):
        if max_chars < _JSON_STRING_QUOTES + len(_ELLIPSIS):
            # В бюджет меньше 3 символов валидная JSON-строка не помещается:
            # отдаём минимальный валидный скаляр (1 символ) при max_chars >= 1.
            return (0, True) if max_chars >= _MIN_JSON_SCALAR_CHARS else ("", True)
        cut = value[: max_chars - _JSON_STRING_QUOTES - len(_ELLIPSIS)] + _ELLIPSIS
        while cut and len(_json_text(cut)) > max_chars:
            cut = cut[: -len(_ELLIPSIS) - 1] + _ELLIPSIS if len(cut) > len(_ELLIPSIS) else ""
        return cut, True
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        truncated = False
        for key, item in value.items():
            key_str = str(key)
            if len(_json_text({**result, key_str: item})) <= max_chars:
                result[key_str] = item
                continue
            truncated = True
            remaining = max_chars - len(_json_text({**result, key_str: ""}))
            if remaining >= _MIN_TRUNCATED_ITEM_BUDGET:
                bounded_item, _ = bound_json_value(item, remaining)
                if len(_json_text({**result, key_str: bounded_item})) <= max_chars:
                    result[key_str] = bounded_item
        return result, truncated
    if isinstance(value, list):
        result_list: list[Any] = []
        truncated = False
        for item in value:
            if len(_json_text([*result_list, item])) <= max_chars:
                result_list.append(item)
                continue
            truncated = True
            remaining = max_chars - len(_json_text(result_list)) - 1
            if remaining >= _MIN_TRUNCATED_ITEM_BUDGET:
                bounded_item, _ = bound_json_value(item, remaining)
                if len(_json_text([*result_list, bounded_item])) <= max_chars:
                    result_list.append(bounded_item)
            break
        return result_list, truncated
    fallback = _json_text(value)
    return bound_json_value(fallback, max_chars)


class ToolObservation(BaseModel):
    """Типизированное наблюдение инструмента (результат или ошибка).

    `payload` — компактная структура для модели (не сырые данные без нужды);
    `error_class`/`message` — безопасная сводка ошибки (без деталей
    инфраструктуры); `retryable` — можно повторить шаг в рамках M1;
    `policy_denied` — ACL/политический отказ (немедленный degrade без ретрая);
    `truncated` — payload/сообщение были обрезаны по безопасному лимиту.
    """

    model_config = ConfigDict(frozen=True)

    ok: bool
    tool: str
    payload: dict[str, Any] | None = None
    error_class: str | None = None
    message: str | None = None
    retryable: bool = False
    policy_denied: bool = False
    truncated: bool = False
    # Внутренний типизированный канал артефакта/финала (fix S11005): payload
    # обрезается по MAX_OBSERVATION_PAYLOAD_CHARS (4000), а SQL бывает до
    # 20 000 символов — реконструкция из обрезанного payload теряла SQL/план.
    # Поля исключены из сериализации/prompt/трассы; act читает их напрямую и
    # санитизирует историю (model_copy) перед сохранением в state.
    artifact: SolveArtifact | None = Field(default=None, exclude=True)
    final: SolveFinal | None = Field(default=None, exclude=True)
    # S11007/R1: типизированные кандидаты плана из `find_join_paths`
    # (внутренний канал; act переносит в `SolveState.plan_candidates` и
    # санитизирует историю).
    query_plans: tuple[QueryPlan, ...] | None = Field(default=None, exclude=True)
    # S11009: типизированный запрос уточнения от ask_clarification (внутренний
    # exclude-канал; в state уходит только AgentState.clarify_question).
    clarify_request: ClarifyRequest | None = Field(default=None, exclude=True)

    @field_validator("tool")
    @classmethod
    def _tool_bounded(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("ToolObservation.tool обязан быть непустым (fail-closed)")
        if len(value) > MAX_TOOL_NAME_CHARS:
            raise ValueError(f"ToolObservation.tool длиннее предела {MAX_TOOL_NAME_CHARS} символов")
        return value

    @field_validator("error_class")
    @classmethod
    def _error_class_bounded(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("ToolObservation.error_class не может быть пустым при указании")
        if len(value) > MAX_TOOL_NAME_CHARS:
            raise ValueError(
                f"ToolObservation.error_class длиннее предела {MAX_TOOL_NAME_CHARS} символов"
            )
        return value

    @field_validator("message")
    @classmethod
    def _message_bounded(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(value.split())
        if len(normalized) > MAX_OBSERVATION_MESSAGE_CHARS:
            return normalized[: MAX_OBSERVATION_MESSAGE_CHARS - 1] + "…"
        return normalized

    @model_validator(mode="before")
    @classmethod
    def _message_truncation(cls, data: Any) -> Any:
        """Обрезка message выставляет truncated=true — факт наблюдаемости не лжёт."""
        if not isinstance(data, dict):
            return data
        message = data.get("message")
        if not isinstance(message, str):
            return data
        normalized = " ".join(message.split())
        if len(normalized) > MAX_OBSERVATION_MESSAGE_CHARS:
            return {
                **data,
                "message": normalized[: MAX_OBSERVATION_MESSAGE_CHARS - 1] + _ELLIPSIS,
                "truncated": True,
            }
        if normalized != message:
            return {**data, "message": normalized}
        return data

    @model_validator(mode="before")
    @classmethod
    def _payload_bounded(cls, data: Any) -> Any:
        """Гарантировать безопасный предел payload на любой конструкции наблюдения."""
        if not isinstance(data, dict):
            return data
        payload = data.get("payload")
        if payload is None:
            return data
        if not isinstance(payload, dict):
            payload = {"value": payload}
        if len(_json_text(payload)) > MAX_OBSERVATION_PAYLOAD_CHARS:
            bounded, _ = bound_json_value(payload, MAX_OBSERVATION_PAYLOAD_CHARS)
            payload = bounded if isinstance(bounded, dict) else {"value": bounded}
            return {**data, "payload": payload, "truncated": True}
        if payload is not data.get("payload"):
            return {**data, "payload": payload}
        return data

    @classmethod
    def success(
        cls,
        tool: str,
        payload: dict[str, Any] | None = None,
        *,
        artifact: SolveArtifact | None = None,
        final: SolveFinal | None = None,
        query_plans: tuple[QueryPlan, ...] | None = None,
        clarify_request: ClarifyRequest | None = None,
    ) -> ToolObservation:
        """Успешное наблюдение инструмента (артефакт/финал/планы/уточнение — внутренний канал)."""
        return cls(
            ok=True,
            tool=tool,
            payload=payload,
            artifact=artifact,
            final=final,
            query_plans=query_plans,
            clarify_request=clarify_request,
        )

    @classmethod
    def failure(
        cls,
        tool: str,
        *,
        error_class: str,
        message: str | None = None,
        retryable: bool = False,
        policy_denied: bool = False,
    ) -> ToolObservation:
        """Наблюдение-отказ (ошибка инструмента/шлюза), не падение прогона."""
        return cls(
            ok=False,
            tool=tool,
            error_class=error_class,
            message=message,
            retryable=retryable,
            policy_denied=policy_denied,
        )


class SolveFinal(BaseModel):
    """Типизированный финал solve (артефакт `finish`), отдельный от `final_answer`.

    Содержит только факты завершения solve: краткое резюме и (опционально)
    SQL/число строк/флаги неполноты. Текст для пользователя и `final_answer`
    формирует interpret-контур; модель не пишет `final_answer` напрямую.
    """

    model_config = ConfigDict(frozen=True)

    summary: str
    sql: str | None = None
    row_count: int | None = Field(default=None, ge=0)
    truncated: bool = False
    incomplete: bool = False

    @field_validator("summary")
    @classmethod
    def _summary_bounded(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("SolveFinal.summary обязан быть непустым (fail-closed)")
        if len(value) > MAX_SOLVE_SUMMARY_CHARS:
            raise ValueError(
                f"SolveFinal.summary длиннее предела {MAX_SOLVE_SUMMARY_CHARS} символов"
            )
        return value

    @field_validator("sql")
    @classmethod
    def _sql_normalized(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if len(value) > MAX_SOLVE_SQL_CHARS:
            raise ValueError(f"SolveFinal.sql длиннее предела {MAX_SOLVE_SQL_CHARS} символов")
        return value

    @model_validator(mode="after")
    def _flags_consistent(self) -> SolveFinal:
        """BL-103: truncated/incomplete имеют смысл только с SQL и результатом.

        Флаги неполноты — факты исполненного запроса (S11005): без SQL и
        row_count они вводят интерпретатор в заблуждение; гейт finish
        гарантирует их из SolveExecution.
        """
        if self.truncated and (self.sql is None or self.row_count is None):
            raise ValueError("SolveFinal.truncated требует sql и row_count исполненного запроса")
        if self.incomplete and (self.sql is None or self.row_count is None):
            raise ValueError("SolveFinal.incomplete требует sql и row_count исполненного запроса")
        return self


class SolveExecution(BaseModel):
    """Факт исполнения валидированного SQL (артефакт `execute_query`, S11005).

    ``sql`` — исполненный проверенный текст (после переписей валидатора);
    ``row_count``/``truncated`` — компактные факты результата канала;
    ``compact`` — типизированный компакт результата для интерпретации
    (S11010): только агрегаты/флаги/счётчик, без ``sample`` — сырые строки
    не попадают в state/чекпоинт/промпт и не раздувают их.
    """

    model_config = ConfigDict(frozen=True)

    sql: str = Field(min_length=1, max_length=MAX_SOLVE_SQL_CHARS)
    row_count: int = Field(ge=0)
    truncated: bool = False
    compact: ResultCompact | None = None

    @model_validator(mode="after")
    def _compact_consistent(self) -> SolveExecution:
        if self.compact is not None:
            if self.compact.sample:
                raise ValueError(
                    "SolveExecution.compact не хранит sample — сырые строки не в state"
                )
            if self.compact.row_count != self.row_count or self.compact.truncated != self.truncated:
                raise ValueError("SolveExecution.compact не согласован с фактами исполнения")
        return self


class SolveArtifact(BaseModel):
    """Проверенный артефакт solve: валидированный SQL + QueryPlan + исполнение.

    Согласованность держит модель: ``execution`` допустимо только поверх
    того же ``validated_sql``; ``validated_sql`` без код-собранного
    ``query_plan`` не является валидированным артефактом (ADR-014 §4.3).
    ``query_plan`` — единственный план артефакта (S11007/R1): обёртка
    ``JoinPlan`` + обязательные таблицы планирования; ``join_plan`` оставлен
    совместимым свойством (старые чтения/конструкторы ``join_plan=`` работают).
    """

    model_config = ConfigDict(frozen=True)

    validated_sql: str | None = Field(default=None, max_length=MAX_SOLVE_SQL_CHARS)
    query_plan: QueryPlan | None = None
    execution: SolveExecution | None = None

    @model_validator(mode="before")
    @classmethod
    def _legacy_join_plan(cls, data: Any) -> Any:
        """Совместимость S11005: конструктор ``join_plan=`` оборачивается в QueryPlan."""
        if not isinstance(data, dict) or "join_plan" not in data:
            return data
        payload = dict(data)
        join_plan = payload.pop("join_plan")
        required = payload.pop("required_tables", None) or ()
        if "query_plan" not in payload and join_plan is not None:
            if isinstance(join_plan, QueryPlan):
                payload["query_plan"] = (
                    join_plan
                    if not required
                    else join_plan.model_copy(update={"required_tables": tuple(required)})
                )
            else:
                payload["query_plan"] = QueryPlan(
                    join_plan=JoinPlan.model_validate(join_plan),
                    required_tables=tuple(required),
                )
        return payload

    @property
    def join_plan(self) -> JoinPlan | None:
        """Совместимое чтение S11005: план из ``query_plan``."""
        return self.query_plan.join_plan if self.query_plan is not None else None

    @model_validator(mode="after")
    def _consistent(self) -> SolveArtifact:
        if self.validated_sql is not None and self.query_plan is None:
            raise ValueError("validated_sql без query_plan — артефакт не валидирован")
        if self.execution is not None:
            if self.validated_sql is None:
                raise ValueError("execution без validated_sql — результат не привязан к SQL")
            if self.execution.sql != self.validated_sql:
                raise ValueError(
                    "execution.sql не совпадает с validated_sql — устаревший результат"
                )
        return self

    def with_validation(
        self,
        validated_sql: str,
        join_plan: JoinPlan | None = None,
        *,
        query_plan: QueryPlan | None = None,
        required_tables: Sequence[str] = (),
    ) -> SolveArtifact:
        """Новая валидация: исполнение прошлого SQL больше не актуально."""
        effective_plan = query_plan
        if effective_plan is None:
            if join_plan is None:
                raise ValueError("with_validation требует join_plan или query_plan")
            effective_plan = QueryPlan(join_plan=join_plan, required_tables=tuple(required_tables))
        return SolveArtifact(validated_sql=validated_sql, query_plan=effective_plan, execution=None)

    def with_execution(
        self,
        validated_sql: str,
        join_plan: JoinPlan | None = None,
        *,
        row_count: int,
        truncated: bool,
        query_plan: QueryPlan | None = None,
        required_tables: Sequence[str] = (),
        compact: ResultCompact | None = None,
    ) -> SolveArtifact:
        """Успешное исполнение проверенного SQL (перепроверка — в execute_query)."""
        effective_plan = query_plan
        if effective_plan is None:
            if join_plan is None:
                raise ValueError("with_execution требует join_plan или query_plan")
            effective_plan = QueryPlan(join_plan=join_plan, required_tables=tuple(required_tables))
        return SolveArtifact(
            validated_sql=validated_sql,
            query_plan=effective_plan,
            execution=SolveExecution(
                sql=validated_sql,
                row_count=row_count,
                truncated=truncated,
                compact=compact,
            ),
        )

    def without_execution(self) -> SolveArtifact:
        """Сбросить факт исполнения (уточнение изменило контекст — нужен новый SQL)."""
        return self.model_copy(update={"execution": None})


def final_matches_artifact(
    final: SolveFinal | None,
    artifact: SolveArtifact | None,
    *,
    require_compact: bool = False,
) -> bool:
    """Сверка типизированного finish-финала с артефактом исполнения (S11010).

    Факты (SQL/row_count/truncated/incomplete) обязаны совпадать с исполнением
    и (если передан) компактом; ``require_compact`` — для interpret, которому
    нужен типизированный компакт фактического результата.
    """
    if final is None or artifact is None:
        return False
    if artifact.validated_sql is None or artifact.query_plan is None or artifact.execution is None:
        return False
    execution = artifact.execution
    if execution.sql != artifact.validated_sql or final.sql != execution.sql:
        return False
    if final.row_count != execution.row_count:
        return False
    if final.truncated != execution.truncated or final.incomplete != execution.truncated:
        return False
    compact = execution.compact
    if require_compact and compact is None:
        return False
    if compact is not None and (
        compact.row_count != final.row_count or compact.truncated != final.truncated
    ):
        return False
    return True


class SolveStatus(StrEnum):
    """Кодовый исход ReAct-эпизода solve (переход макро-FSM решает код)."""

    FINISH = "finish"
    DEGRADE = "degrade"
    BUDGET_STOP = "budget_stop"
    # S11009: успешный ask_clarification — макро-маршрут solve → clarify;
    # после resume clarify-узел сбрасывает статус и solve продолжает reason.
    CLARIFY = "clarify"


class SolveCounters(BaseModel):
    """Сериализуемый снимок счётчиков ReAct в state (S11005; ruling R2 canon-check).

    Восстанавливается в `ReactBudget` на каждом узле; сырые счётчики, не
    `snapshot()`: `elapsed_s` нужен для restore дедлайна (started_at).
    """

    model_config = ConfigDict(frozen=True)

    steps: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    m1_failures: int = Field(default=0, ge=0)
    # S11008/R3: последовательные неудачные SQL-попытки (ремонт SQL).
    sql_failures: int = Field(default=0, ge=0)
    elapsed_s: float = Field(default=0.0, ge=0.0)


class SolveState(BaseModel):
    """Состояние ReAct-эпизода solve (вложенное поле `AgentState.solve`).

    Владелец — узлы reason/act; наружу решает код по `status`/`final`.
    История наблюдений обрезается по числу записей (само наблюдение ограничено
    `ToolObservation`). `pending_action` — разобранное действие для узла act.
    """

    model_config = ConfigDict(frozen=True)

    history: list[ToolObservation] = Field(default_factory=list)
    pending_action: SolveAction | None = None
    counters: SolveCounters = Field(default_factory=SolveCounters)
    artifact: SolveArtifact | None = None
    final: SolveFinal | None = None
    status: SolveStatus | None = None
    # S11007/R1: типизированные кандидаты плана из `find_join_paths`
    # (код-собранные `QueryPlan`; SQL-план сверяется с ними в validate_sql).
    plan_candidates: tuple[QueryPlan, ...] = ()

    def with_history_item(self, observation: ToolObservation) -> SolveState:
        """Добавить наблюдение, сохранив последние MAX_SOLVE_HISTORY записей."""
        history = [*self.history, observation]
        if len(history) > MAX_SOLVE_HISTORY:
            history = history[-MAX_SOLVE_HISTORY:]
        return self.model_copy(update={"history": history})


# Forward refs ToolObservation → SolveArtifact/SolveFinal (типизированный
# внутренний канал наблюдения; model_rebuild после определения всех VO).
ToolObservation.model_rebuild()
SolveArtifact.model_rebuild()
SolveState.model_rebuild()
