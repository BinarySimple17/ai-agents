"""Каталог инструментов solve-фазы и whitelist (ADR-014 §4.3; S11004/S11009).

Единый реестр именованных инструментов с описанием схемы аргументов:
- точный whitelist базовых имён (`inspect_schema`, `search_knowledge`,
  `find_join_paths`, `validate_sql`, `check_cost`, `execute_query`,
  `ask_clarification`, `finish`); неизвестный инструмент, дубликат или пустой
  whitelist — отказ (`ToolCatalogError`);
- `ask_clarification` — восьмой инструмент (S11009): структурированный
  бизнес-вопрос + допущения с лимитами; обработчик валидирует текст и
  возвращает типизированный `ClarifyRequest` (без SQL/LLM);
- схемы аргументов — pydantic-модели с `extra="forbid"` (новая зависимость
  `jsonschema` не нужна; архитектор R7): недостающие/лишние/невалидные поля
  отклоняются до обработчика;
- OpenAI-совместимые tool specs для узла `reason` строятся строго из каталога
  (`ToolSpec` порта `LLMProvider`): к схеме аргументов каждого инструмента
  добавляется общее поле `reason`, `additionalProperties=false`.

Каталог не расширяется «на лету»: `add_tool` принимает только имя из whitelist
и только один раз; `openai_tool_specs()` каждый раз отдаёт свежие копии, так что
мутация результата вызывающим не меняет каталог.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from text_to_sql_agent.application.ports.llm_provider import ToolSpec
from text_to_sql_agent.application.ports.tool import ToolDefinition, ToolHandler
from text_to_sql_agent.domain.result_compact import MAX_COMPACT_ROWS
from text_to_sql_agent.domain.solve import (
    MAX_CLARIFY_ASSUMPTION_CHARS,
    MAX_CLARIFY_ASSUMPTIONS,
    MAX_CLARIFY_QUESTION_CHARS,
    MAX_REASON_CHARS,
    MAX_SOLVE_SQL_CHARS,
    MAX_SOLVE_SUMMARY_CHARS,
    REASON_FIELD,
)

# --- Базовый whitelist батча 2 + check_cost батча 3 (ADR-014 §4.3; S11004/S11008) ---
INSPECT_SCHEMA = "inspect_schema"
SEARCH_KNOWLEDGE = "search_knowledge"
FIND_JOIN_PATHS = "find_join_paths"
VALIDATE_SQL = "validate_sql"
CHECK_COST = "check_cost"
EXECUTE_QUERY = "execute_query"
ASK_CLARIFICATION = "ask_clarification"
FINISH = "finish"

BASE_SOLVE_TOOLS: tuple[str, ...] = (
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    FIND_JOIN_PATHS,
    VALIDATE_SQL,
    CHECK_COST,
    EXECUTE_QUERY,
    ASK_CLARIFICATION,
    FINISH,
)

# SQL-инструменты: общий код-контур артефакта/ремонта (D-068 R2/R3).
SQL_TOOLS: tuple[str, ...] = (VALIDATE_SQL, CHECK_COST, EXECUTE_QUERY)

# --- Пределы аргументов (именованные константы: «почему такие») ---
# Мир агента мал (бизнес-схема split-стенда — 7 таблиц); 20 — с запасом на
# расширение, но защищает от раздутого вызова «дай все таблицы списком».
MAX_TABLES_PER_CALL = 20
# Имя таблицы — bare-идентификатор из мира агента; 64 — предел PostgreSQL.
MAX_TABLE_NAME_CHARS = 64
# Поисковый запрос — фраза/термин; 500 символов не раздувают эмбеддинг и промпт.
MAX_QUERY_CHARS = 500
# top_k поиска знаний: дефолт 8 (баланс полноты/шума, как у ролей retrieval),
# максимум 10 — потолок «не превращать наблюдение в дамп знаний».
DEFAULT_SEARCH_TOP_K = 8
MAX_SEARCH_TOP_K = 10
# Опциональный фильтр видов документов search_knowledge (S11007/D-067): шум
# (`noise`) моделью не запрашивается никогда — он дистрактор замера (D-026/D-040),
# в наблюдение модели не попадает (post-filter), но retrieval не подменяется.
SearchDocKind = Literal["ddl", "relationship", "glossary", "few_shot"]
MAX_SEARCH_DOC_KINDS = 4

# Символы в именах таблиц, которые не являются bare-идентификатором без схемы:
# схема (`public.orders`), разделитель инструкций (`;`) и пробелы не должны
# проходить как имя таблицы мира агента — сверка прав идёт по bare-имени.
_BARE_IDENTIFIER_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"

TableName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_TABLE_NAME_CHARS,
        pattern=_BARE_IDENTIFIER_PATTERN,
    ),
]


class ToolCatalogError(Exception):
    """Ошибка каталога инструментов (неизвестный/дубликат/вне whitelist)."""


class UnknownToolError(ToolCatalogError):
    """Инструмент отсутствует в каталоге/whitelist."""


class ToolArgumentsError(ToolCatalogError):
    """Аргументы инструмента не прошли схему (без сырых значений)."""


class _ToolArgs(BaseModel):
    """База схем аргументов: лишние поля отклоняются (fail-closed)."""

    model_config = ConfigDict(extra="forbid")


class InspectSchemaArgs(_ToolArgs):
    """Аргументы inspect_schema: список таблиц (пусто — обзор доступных)."""

    tables: list[TableName] = Field(default_factory=list, max_length=MAX_TABLES_PER_CALL)


class SearchKnowledgeArgs(_ToolArgs):
    """Аргументы search_knowledge: запрос, потолок выдачи и фильтр видов."""

    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUERY_CHARS),
    ] = Field(description="Бизнес-термин или короткая фраза; не повторяй один и тот же поиск.")
    top_k: int = Field(default=DEFAULT_SEARCH_TOP_K, ge=1, le=MAX_SEARCH_TOP_K)
    doc_kinds: list[SearchDocKind] | None = Field(
        default=None, min_length=1, max_length=MAX_SEARCH_DOC_KINDS
    )


class FindJoinPathsArgs(_ToolArgs):
    """Аргументы find_join_paths: таблицы, между которыми ищем кандидатов путей."""

    tables: list[TableName] = Field(min_length=1, max_length=MAX_TABLES_PER_CALL)


class ValidateSqlArgs(_ToolArgs):
    """Аргументы validate_sql: SQL-текст модели для AST-валидации (без исполнения)."""

    sql: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SOLVE_SQL_CHARS),
    ]


class CheckCostArgs(ValidateSqlArgs):
    """Аргументы check_cost: SQL SELECT для EXPLAIN-оценки (без исполнения)."""


SqlExecutionMode = Literal["probe", "final"]


class ExecuteQueryArgs(_ToolArgs):
    """Аргументы execute_query: SQL-текст и режим пробы/финала (S11008/D-068 R2)."""

    sql: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SOLVE_SQL_CHARS),
    ] = Field(description="SELECT по таблицам мира пользователя, только запрошенные колонки.")
    # Дефолт final сохраняет прежние вызовы (артефакт с execution для finish);
    # probe — сэмпл строк и validation-only артефакт (не finishable).
    mode: SqlExecutionMode = Field(
        default="final",
        description=(
            "probe — сэмпл строк для просмотра значений (не финал; обязателен до final, "
            "если ответ называет названия/категории/построчные значения; для ответа из "
            "одной строки/числа не нужен); final — результат для finish (компакт без "
            "сырых строк, только агрегаты); после final probe сбрасывает исполнение."
        ),
    )


ClarifyAssumptionText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_CLARIFY_ASSUMPTION_CHARS,
    ),
]


class ClarifyArgs(_ToolArgs):
    """Аргументы ask_clarification: один бизнес-вопрос + допущения (S11009).

    Лимиты схемы проверяют сырой ввод ДО санитайзера (fail-closed на раздутый
    ввод); очищенный бизнес-текст и schema-mentions дополнительно проверяет
    обработчик. ``assumptions`` — до ``MAX_CLARIFY_ASSUMPTIONS`` коротких строк.
    """

    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=MAX_CLARIFY_QUESTION_CHARS,
        ),
    ]
    assumptions: list[ClarifyAssumptionText] = Field(
        default_factory=list, max_length=MAX_CLARIFY_ASSUMPTIONS
    )


class FinishArgs(_ToolArgs):
    """Аргументы finish: краткое резюме и (опционально) текущий SQL."""

    summary: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SOLVE_SUMMARY_CHARS),
    ] = Field(
        description=(
            "Готовый ответ пользователю на языке бизнеса с конкретными числами/названиями "
            "из наблюдений; для группировок/топ-N/разбивок перечисли все строки из "
            "наблюдения probe (название + число), не заменяя их минимумом/максимумом/"
            "средним и не отсылая к результату; без имён таблиц, колонок, инструментов "
            "и служебных маркеров."
        )
    )
    sql: str = Field(
        default="",
        max_length=MAX_SOLVE_SQL_CHARS,
        description=(
            "Оставь пустым (SQL берётся из артефакта); если указан — должен дословно "
            "совпадать с SQL из наблюдения execute_query."
        ),
    )


def base_tool_definitions() -> tuple[ToolDefinition, ...]:
    """Определения базовых инструментов solve-фазы (S11004)."""
    return (
        ToolDefinition(
            name=INSPECT_SCHEMA,
            description=(
                "Вернуть таблицы, колонки, типы и описания из текущего снимка схемы "
                "в пределах прав пользователя. Пустой tables — обзор доступных таблиц; "
                "одного вызова для нужных таблиц достаточно."
            ),
            args_model=InspectSchemaArgs,
        ),
        ToolDefinition(
            name=SEARCH_KNOWLEDGE,
            description=(
                "Найти бизнес-термины, описания связей и DDL по запросу в знаниях "
                "в пределах прав пользователя. Вызывай не более одного раза на вопрос и "
                "только для незнакомых бизнес-терминов; не повторяй похожие запросы; "
                "doc_kinds фильтрует виды документов (ddl/relationship/glossary/few_shot; "
                "шумовой корпус в наблюдение не выдаётся)."
            ),
            args_model=SearchKnowledgeArgs,
        ),
        ToolDefinition(
            name=FIND_JOIN_PATHS,
            description=(
                "Код-кандидаты плана (связи активного графа и однотабличные варианты) "
                "для таблиц из мира пользователя: пути ориентированы по реестру и "
                "учитывают явные сущности вопроса; связи не выдумываются. Вызывай один "
                "раз, только если нужны две и более таблицы и уже собраны нужные значения "
                "(probe значений и уточнение — до него); после него разведочные SQL "
                "запрещены, SQL обязан соответствовать одному из plans. В plans — "
                "join_edges (join_type, таблицы и пары ON в порядке цепочки) и "
                "mandatory_predicates: готовые SQL-предикаты рёбер (таблица.колонка = "
                "литерал) — включи их в WHERE буквально, не переписывая; предикаты, "
                "перечисленные в on_predicates ребра left, — только в ON этого JOIN, "
                "без копии в WHERE (в WHERE они отсекут NULL-строки и превратят левое "
                "соединение во внутреннее). Если "
                "достаточно одной таблицы, передавай только её — вернётся "
                "однотабличный план; корневой SELECT плана не оборачивай в CTE."
            ),
            args_model=FindJoinPathsArgs,
        ),
        ToolDefinition(
            name=VALIDATE_SQL,
            description=(
                "Проверить SQL AST-валидатором без исполнения: синтаксис, допустимость "
                "таблиц/колонок, ACL, запрет DDL/DML и EXPLAIN ANALYZE. Необязателен и "
                "обычно не нужен: execute_query повторно валидирует SQL перед исполнением."
            ),
            args_model=ValidateSqlArgs,
        ),
        ToolDefinition(
            name=CHECK_COST,
            description=(
                "Оценить стоимость SELECT через EXPLAIN (FORMAT JSON) без ANALYZE и "
                "без исполнения запроса после валидации/ACL; вернуть компактную сводку. "
                "Необязателен и обычно не нужен: вызывай только при явном сомнении в стоимости."
            ),
            args_model=CheckCostArgs,
        ),
        ToolDefinition(
            name=EXECUTE_QUERY,
            description=(
                "Выполнить SELECT под read-only ролью с LIMIT и таймаутом после "
                "повторной проверки валидации/прав. mode=probe — сэмпл строк до "
                f"{MAX_COMPACT_ROWS} для "
                "просмотра значений (не финал; после final probe сбрасывает исполнение; "
                "пробу значений для фильтра делай до find_join_paths; обязателен до final, "
                "если ответ называет названия/категории/месяцы или другие построчные "
                "значения; если ответ — одна строка с одной метрикой, probe не нужен), "
                "mode=final — результат для finish (в наблюдении компакт без сырых строк: "
                "только агрегаты). Не повторяй probe и execute_query с тем же SQL."
            ),
            args_model=ExecuteQueryArgs,
        ),
        ToolDefinition(
            name=ASK_CLARIFICATION,
            description=(
                "Задать пользователю один бизнес-уточняющий вопрос (без имён таблиц, "
                "колонок и служебных маркеров) с краткими допущениями/сущностями; "
                "не исполняет SQL/LLM, переводит solve в ожидание ответа. Вызывай до "
                "SQL, если формулировка неоднозначна: неясно, какая именно сущность, "
                "категория, канал или тип имеется в виду; неясно, нужна ли разбивка "
                "или итог; неясно, что считать метрикой — не угадывай трактовку."
            ),
            args_model=ClarifyArgs,
        ),
        ToolDefinition(
            name=FINISH,
            description=(
                "Сдать типизированный финал solve: summary — готовый ответ пользователю "
                "на языке бизнеса с конкретными числами/названиями из наблюдений, без имён "
                "таблиц/колонок и служебных маркеров; если ответ содержит группировку/"
                "топ-N/разбивку, перечисли все строки из наблюдения probe с названиями и "
                "числами (наблюдение final строк не содержит); sql обычно оставляй "
                "пустым — гейт берёт SQL из артефакта. Кодовый гейт проверит артефакт до "
                "перехода в interpret."
            ),
            args_model=FinishArgs,
        ),
    )


# Схема общего поля `reason` в OpenAI tool-spec каждого инструмента (ADR-014 §4.2 п.2).
_REASON_PROPERTY: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": MAX_REASON_CHARS,
    "description": ("Краткая фраза: что и зачем делаем следующим шагом (не рассуждение вслух)."),
}


def _safe_validation_summary(error: ValidationError) -> str:
    """Сводка ошибок схемы без сырых значений (имена полей + тип нарушения)."""
    parts: list[str] = []
    for item in error.errors(include_url=False):
        location = ".".join(str(part) for part in item.get("loc", ())) or "arguments"
        parts.append(f"{location}: {item.get('type', 'invalid')}")
    return "; ".join(parts)


class ToolCatalog:
    """Реестр инструментов solve: определения + обработчики, whitelist-контроль."""

    def __init__(
        self,
        *,
        allowed_tools: Collection[str] = BASE_SOLVE_TOOLS,
        definitions: Sequence[ToolDefinition] | None = None,
    ) -> None:
        self._allowed: frozenset[str] = frozenset(allowed_tools)
        if not self._allowed:
            raise ToolCatalogError("whitelist инструментов пуст — deny-by-default")
        self._definitions: dict[str, ToolDefinition] = {}
        self._handlers: dict[str, ToolHandler] = {}
        for definition in definitions if definitions is not None else base_tool_definitions():
            self.add_tool(definition)

    def add_tool(self, definition: ToolDefinition) -> None:
        """Добавить инструмент: имя только из whitelist и без дубликатов."""
        if definition.name not in self._allowed:
            raise ToolCatalogError(
                f"инструмент вне whitelist каталога: {definition.name!r} "
                "(расширение набора — отдельное архитектурное решение)"
            )
        if definition.name in self._definitions:
            raise ToolCatalogError(f"дубликат инструмента в каталоге: {definition.name!r}")
        if REASON_FIELD in definition.args_model.model_fields:
            raise ToolCatalogError(
                f"инструмент {definition.name!r}: поле {REASON_FIELD!r} зарезервировано "
                "конвертом действия (reason + аргументы инструмента)"
            )
        self._definitions[definition.name] = definition

    def bind_handler(self, name: str, handler: ToolHandler) -> None:
        """Привязать обработчик к инструменту каталога (повторная привязка запрещена)."""
        if name not in self._definitions:
            raise UnknownToolError(f"инструмент не найден в каталоге: {name!r}")
        if name in self._handlers:
            raise ToolCatalogError(f"обработчик инструмента уже привязан: {name!r}")
        self._handlers[name] = handler

    def has(self, name: str) -> bool:
        """Есть ли инструмент в каталоге (whitelist)."""
        return name in self._definitions

    def get(self, name: str) -> ToolDefinition | None:
        """Определение инструмента или None (неизвестное имя)."""
        return self._definitions.get(name)

    def handler(self, name: str) -> ToolHandler | None:
        """Обработчик инструмента или None (реализация ещё не привязана)."""
        return self._handlers.get(name)

    def names(self) -> tuple[str, ...]:
        """Имена инструментов в порядке регистрации (для трассы/тестов)."""
        return tuple(self._definitions)

    def validate_arguments(self, name: str, arguments: Mapping[str, Any]) -> BaseModel:
        """Провалидировать аргументы инструмента по pydantic-схеме (extra=forbid)."""
        definition = self._definitions.get(name)
        if definition is None:
            raise UnknownToolError(f"инструмент не найден в каталоге: {name!r}")
        if not isinstance(arguments, Mapping):
            raise ToolArgumentsError("аргументы инструмента обязаны быть JSON-объектом")
        try:
            return definition.args_model.model_validate(dict(arguments))
        except ValidationError as exc:
            raise ToolArgumentsError(
                f"аргументы не соответствуют схеме {name}: {_safe_validation_summary(exc)}"
            ) from None

    def openai_tool_specs(self) -> list[ToolSpec]:
        """OpenAI-совместимые tool specs для узла `reason` строго из каталога."""
        specs: list[ToolSpec] = []
        for definition in self._definitions.values():
            schema = dict(definition.args_model.model_json_schema())
            schema.pop("title", None)
            properties = {REASON_FIELD: dict(_REASON_PROPERTY)}
            properties.update(schema.get("properties", {}))
            required = [REASON_FIELD, *schema.get("required", [])]
            parameters: dict[str, Any] = {
                **schema,
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            }
            specs.append(
                {
                    "type": "function",
                    "function": {
                        "name": definition.name,
                        "description": definition.description,
                        "parameters": parameters,
                    },
                }
            )
        return specs


def create_base_tool_catalog() -> ToolCatalog:
    """Каталог с базовым whitelist и описаниями восьми инструментов solve."""
    return ToolCatalog()
