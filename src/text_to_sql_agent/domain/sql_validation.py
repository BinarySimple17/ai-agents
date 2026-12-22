"""Валидатор SQL — доменная логика вердикта над нейтральным IR (feat-011, S11).

Главный рубеж безопасности (hw-01 §3.2, ADR-005 v1.2) между валидированным SQL
и исполнением (в целевом контуре — ReAct-инструменты `validate_sql`/`execute_query`).
Валидатор — ЧИСТАЯ функция над (IR, скелет, права): без IO и LLM;
sqlglot-парсинг и обход AST живут в сервисе (ruling R4 ARCH-GATE S11: services
парсят → нейтральный IR → domain решает вердикт; whitelist типов узлов —
fail-closed в обходе services). Три исхода (ADR-005 §4): ``ok`` → `check_cost`;
``hallucination`` («не существует в мире агента») → наблюдение/ремонт ReAct,
retry оправдан; ``denied`` («существует, но вне прав») → degrade БЕЗ retry — модель
не должна «уговорить» валидатор.

Реализация по задачам плана S11 (сессия ◐, инкременты одной сессии):
- Task 1 — форма AST: одна инструкция, корень SELECT, allow-list
  функций (план правило 2: «функции из allow-list; всё новое — отказ»), внешний
  LIMIT (ruling R1 ARCH-GATE: SQL от assemble_sql всегда БЕЗ LIMIT — валидатор
  добавляет/клампит до ROW_LIMIT);
- Task 2 (реализовано, a62b882) — ACL: deny-list схем (мир агента — public),
  таблицы/колонки ∈ permissions + каталог мира (data_catalog — классификация
  «несуществующее» vs «вне прав», план правило 4), разворот ``*`` в разрешённые
  колонки (ADR-005 §4 п.2, ruling R2); контракт прав BL-014 — значения строго
  «список колонок», CSV-строка → ValueError (свой CSV-парсер валидатор не заводит);
- Task 3 (реализовано, 71506a2) — скелет: skeleton_hash (state ↔ VO), структура
  джойнов = JoinPlan (тип/таблица/пары ON/порядок), mandatory_predicates в WHERE
  внешнего запроса (S11019/BL-113: якоря nullable-стороны left-ребра — в ON
  своего JOIN); корневая структура (FROM/JOIN) фиксирована скелетом —
  CTE/UNION/LATERAL в корне = изменённый скелет (вложенные — тело проверяется
  теми же правилами).

Wiring (S11013): доменный валидатор подключён как ReAct-инструмент
``validate_sql`` (``react_tool_handlers``); whole-row/звёзды в выражениях (C1),
лексическая видимость CTE (C2), фиксированный пользовательский текст отказов (I1).
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.skeleton import Skeleton, normalize_sql_fragment

# Allow-list функций (план S11 правило 2): аналитический минимум демо-корпуса —
# агрегаты, строки, даты, приведение типов. Опасные функции (dblink, pg_read_file,
# pg_sleep, lo_import, …) отсутствуют ПО ПОСТРОЕНИЮ — deny-by-default превращает
# неполноту списка из молчаливой утечки в явный отказ (ADR-005 §4 п.1). Имена —
# канонические sqlglot (date_trunc парсится в timestamp_trunc). Расширение списка —
# осознанное решение с тестом, не «поймали отказ — добавили».
ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "coalesce",
        "nullif",
        "lower",
        "upper",
        "length",
        "abs",
        "round",
        "cast",
        "extract",
        "date_trunc",
        "timestamp_trunc",
        "current_date",
        "current_timestamp",
        # квантор сравнения ALL (зеркало ANY-узла exp.Any); sqlglot 30.31 парсит
        # «x = ALL(ARRAY[...])» как Anonymous('all') — ревью S11 M4, решение
        # «расширение — с тестом» выполнено
        "all",
    }
)

# Подсказки PostgreSQL для диалектных форм, которые sqlglot-парсер (read="postgres")
# принимает, а PostgreSQL не исполняет (S62, BL-086: YEAR(...) в q09). Сообщение
# actionable: модель чинит SQL по нему в retry, а не угадывает (ruling R1).
# Имена — канонические sqlglot (lowercase) из SqlAudit.functions.
DIALECT_FUNCTION_HINTS: dict[str, str] = {
    "year": "EXTRACT(YEAR FROM <дата>)",
    "month": "EXTRACT(MONTH FROM <дата>)",
    "day": "EXTRACT(DAY FROM <дата>)",
    "hour": "EXTRACT(HOUR FROM <время>)",
    "minute": "EXTRACT(MINUTE FROM <время>)",
    "second": "EXTRACT(SECOND FROM <время>)",
    "week": "EXTRACT(WEEK FROM <дата>)",
    "quarter": "EXTRACT(QUARTER FROM <дата>)",
    "date": "CAST(<значение> AS date)",
}

# Мир агента — публичная схема (ADR-005 рубеж 3: pg_catalog/information_schema/
# agent_* и прочие — «не существуют для агента»; deny-by-default: квалификация
# любой другой схемой — отказ, один SELECT не утаскивает топологию БД).
PUBLIC_SCHEMA = "public"

# Служебные таблицы агента (agent_permissions, agent_query_trace, …) — сборка
# префиксом: инфраструктура существует, но вне мира аналитики (ADR-005 рубеж 3) —
# deny, degrade без retry (не «не существует»: она существует, просто не для SQL)
AGENT_TABLE_PREFIX = "agent_"

# Fan-out guard (feat-023, ruling R2 ARCH-GATE S32) — чувствительность агрегата
# над колонкой стороны «1» ребра плана с fanout_guard=true. Математика двойного
# счёта: orders JOIN order_items (1:n) размножает строку заказа N_i раз, и ключ
# в GROUP BY группу до зерна заказа коллапсирует, но N_i копий total в группе
# НЕ убирает — SUM = N_i×total всегда. Отсюда строгий v1′:
#   SUM, COUNT без DISTINCT — отклоняются ВСЕГДА (ключ GROUP BY не спасает;
#   SUM(DISTINCT …) — тоже: ruling R2 предписывает «SUM всегда», консервативно);
#   AVG — математически корректен при GROUP BY по ключу стороны «1» (среднее
#   N одинаковых = само значение), без ключа взвешен кратностью позиций —
#   отклоняется при отсутствии ЛЮБОЙ колонки составного ключа (код требует
#   присутствия ВСЕХ — _group_key_present);
#   COUNT(DISTINCT …), MIN/MAX, агрегаты стороны «n», агрегат в подзапросе,
#   план без guard-рёбер — проходят; COUNT(*) — вне правила (нет колонки
#   стороны «1» под агрегатом, ловушка 3 плана).
_FANOUT_REJECTED_ALWAYS = frozenset({"sum", "count"})
_FANOUT_CONDITIONAL = "avg"
# сентинелы чувствительности _fanout_sensitivity (ревью S32 M-4: один литерал —
# одна именованная константа)
_FANOUT_SENSITIVITY_ALWAYS = "always"
_FANOUT_SENSITIVITY_AVG = "avg"


class ValidationOutcome(StrEnum):
    """Исход валидации — носитель маршрута (routing.route_validate_sql)."""

    OK = "ok"
    HALLUCINATION = "hallucination"
    DENIED = "denied"


class ColumnsCatalogMissError(ValueError):
    """Дефект стыка/грантов (ruling R1 S33): '*'-право без записи в каталоге
    колонок — GRANT-дрейф, fail-closed.

    Выделенный подкласс ValueError: узел маршрутизирует его отдельным классом
    дефекта (columns_catalog_miss), не смешивая с нарушением контракта прав
    BL-014 (permissions_contract) — триаж по классу оператору.
    """


def has_star_grant(permissions: Mapping[str, Sequence[str]], table: str) -> bool:
    """Единственный предикат «таблица разрешена целиком» (ревью S33 re-M-4:
    одна семантика гранта в одном месте — узел validate_sql и подсказка
    semantics диагностики читают его, а не дублируют inline-проверку).

    Отсутствие таблицы в правах и None-значение — не '*'-грант (fail-closed).
    """
    grant = permissions.get(table)
    return grant is not None and "*" in grant


class SqlSource(BaseModel):
    """Источник скоупа в IR: bare-имя сущности + природа источника.

    ``table`` — реальная таблица мира (единственный носитель прав — ACL-проверка);
    ``cte``/``sub`` — производный источник (CTE/подзапрос/LATERAL): права на него
    не назначаются — его тело уже проверено на собственном скоупе теми же
    правилами, наружу он отдаёт только свою проверенную проекцию.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    kind: Literal["table", "cte", "sub"]


class SqlColumn(BaseModel):
    """Ссылка на колонку с кандидатами-источниками (резолюция алиасов — services).

    ``candidates`` — источники скоупа. Квалифицированная колонка — один
    кандидат; unqualified — все источники скоупа (Ловушка 5: вне прав/неоднозначно
    у любого кандидата-таблицы → отказ, не «повезёт с дефолтом»).
    ``whole_row`` — unqualified-ссылка, совпавшая с алиасом источника скоупа
    (PostgreSQL: колонки с таким именем нет → вся строка, ревью S11 C1):
    права проверяются как у литеральной звезды — '*' на каждой таблице-кандидате.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    candidates: tuple[SqlSource, ...] = Field(min_length=1)
    whole_row: bool = False


class SqlOnFilter(BaseModel):
    """Доп. конъюнкт ON джойна (D-077/R-ON): нейтральные факты для domain.

    ``sources`` — bare-имена источников колонок фильтра (квалификаторы
    резолвнуты services); флаги фиксируют формы, запрещённые политикой ON:
    вложенный запрос/CTE/LATERAL, агрегат/окно, звезда, неквалифицированная
    колонка. ``text`` — нормализованный текст конъюнкта с резолвнутыми
    алиасами (та же нормализация, что у ``where_conjuncts``; S11019/BL-113 —
    сверка обязательных ON-якорей nullable-сторон). Решение «только колонки
    присоединяемой таблицы» — в domain ``_check_skeleton`` (R-ON1).
    """

    model_config = ConfigDict(frozen=True)

    sources: tuple[str, ...] = ()
    has_subquery: bool = False
    has_aggregate: bool = False
    has_window: bool = False
    has_unqualified: bool = False
    has_star: bool = False
    text: str = ""


class SqlJoin(BaseModel):
    """Джойн внешнего запроса в порядке появления (сверка со скелетом — Task 3).

    ``join_type`` — нормализованный токен (inner/left/comma/...); ``on_pairs`` —
    канонизированные пары колонок ON (каждая пара отсортирована — направление
    равенства не семантично; общий порядок — по парам). Параметризованные
    фильтры ON (например, фильтр по периоду присоединяемой таблицы) сюда НЕ попадают —
    они извлекаются в ``on_filters`` и проверяются политикой ``to_table``
    отдельно (D-077).
    """

    model_config = ConfigDict(frozen=True)

    join_type: str = Field(min_length=1)
    table: str = Field(min_length=1)
    on_pairs: tuple[tuple[str, str], ...] = ()
    on_filters: tuple[SqlOnFilter, ...] = ()


class SqlAggregate(BaseModel):
    """Агрегат корневого скоупа в IR (feat-023, S32): функция + колонки аргумента.

    ``columns`` — колонки аргумента агрегата с кандидатами-источниками (та же
    резолюция, что у ``columns``; рекурсивно сквозь выражения — CASE/fen —
    ruling R2 ARCH-GATE S32; скоупы подзапросов не входят — «агрегат целиком
    внутри подзапроса» остаётся заботой своего скоупа и политикой fan-out не
    проверяется). ``measure_columns`` — только колонки-меры (THEN/ELSE CASE, а
    не условие WHEN): fan-out guard смотрит на них, чтобы
    ``SUM(CASE WHEN orders.status ... THEN order_items.quantity END)`` не
    считался агрегатом стороны «1»; ``None`` — совпадает с ``columns``
    (обычный агрегат без CASE-предиката). ``distinct`` — аргумент дистинктен (COUNT(DISTINCT …)/
    SUM(DISTINCT …)). Пустой ``columns`` = агрегат без колонки (COUNT(*),
    ловушка 3 плана S32 — вне правила fan-out).
    ``window`` — агрегат является функцией окна (непосредственно обёрнут
    ``exp.Window``; вложенный обычный агрегат ``SUM(SUM(x)) OVER`` — не оконный,
    S65/BL-089, ревью I-1): правило полноты GROUP BY смотрит только не-оконные
    агрегаты; чисто оконный запрос GROUP BY не требует. Fan-out guard
    продолжает видеть все агрегаты — поведение не меняется.
    """

    model_config = ConfigDict(frozen=True)

    func: str = Field(min_length=1)
    columns: tuple[SqlColumn, ...] = ()
    measure_columns: tuple[SqlColumn, ...] | None = None
    distinct: bool = False
    window: bool = False
    # S11020: агрегат с условным фильтром строк внутри CASE (SUM(CASE WHEN …))
    # — метрика «только часть строк»; признак для адвайзори-подсказки
    # согласованности фильтров метрик (соседство с нефильтрованным COUNT(*) —
    # возможное смешение баз строк, а не твёрдый запрет: «всего + подмножество»
    # в одной разбивке — валидная аналитика).
    conditional: bool = False
    # S11020: агрегат лежит в корневой проекции (SELECT), а не только в
    # HAVING/ORDER BY; подсказка о смешении метрик относится к метрикам
    # результата, а не к предикату/сортировке. Дефолт True сохраняет
    # прежние конструкторы IR (проекция — основной случай).
    in_projection: bool = True


class SqlAudit(BaseModel):
    """Нейтральный IR запроса (ruling R4 ARCH-GATE): построен services из sqlglot.

    ``tables`` — все relation-ссылки как написано (``schema.table``/``table``,
    включая тела CTE; ссылки на CTE-имена — не таблицы и не входят).
    ``where_conjuncts`` — конъюнкты WHERE внешнего запроса, нормализованные
    тексты с квалификаторами, переписанными на реальные имена источников
    (единый источник нормализации — ``normalize_sql_fragment`` S10).
    """

    model_config = ConfigDict(frozen=True)

    from_table: str = ""  # bare-имя источника FROM внешнего запроса ("" у set-операций)
    tables: tuple[str, ...] = ()
    columns: tuple[SqlColumn, ...] = ()
    joins: tuple[SqlJoin, ...] = ()
    where_conjuncts: tuple[str, ...] = ()
    outer_limit: int | None = None
    functions: tuple[str, ...] = ()
    # источники скоупа на каждую литеральную «*» проекции (COUNT(*) — не проекция)
    star_sources: tuple[tuple[SqlSource, ...], ...] = ()
    # BL-055: признак SELECT … INTO (детекция — services: arg «into» корня или
    # узел exp.Into в любом скоупе); решение принимает domain (_check_into)
    has_into: bool = False
    # feat-023 (S32, ruling R2 ARCH-GATE): агрегаты корневого скоупа — проекция/
    # HAVING/ORDER BY, включая оконные формы (SUM(…) OVER — узел агрегата под
    # exp.Window); и колонки GROUP BY корневого скоупа (только голые колонки —
    # позиционные/выражения не собираются, R4). Носитель политики fan-out guard
    # (_check_fanout); извлечение — services (ruling R4, прецедент has_into)
    aggregates: tuple[SqlAggregate, ...] = ()
    group_columns: tuple[SqlColumn, ...] = ()
    # BL-089 (S65): колонки корневой проекции ВНЕ поддеревьев не-оконных
    # агрегатов (рекурсивно сквозь CASE/выражения; звёзды и вложенные скоупы
    # исключены; колонки оконной формы собираются — при не-оконном агрегате они
    # тоже обязаны входить в GROUP BY, ревью I-1) и признак «GROUP BY
    # отсутствует или состоит только из голых колонок» (выражения/позиции →
    # False: правило полноты fail-open — отказ PostgreSQL лучше ложного отказа
    # валидатора, ruling R2 canon-check). Извлечение — services (ruling R4),
    # политика — domain (_check_group_by_completeness).
    projection_columns: tuple[SqlColumn, ...] = ()
    group_by_bare_only: bool = False


def has_mixed_metric_filters(audit: SqlAudit) -> bool:
    """Возможное смешение баз строк в метриках результата (S11020, адвайзори).

    Эвристика класса ошибок «выручка считается по отфильтрованным строкам, а
    число строк — по всем»: в корневой проекции есть условный агрегат
    (``conditional``: фильтр строк внутри CASE) и нефильтрованный ``COUNT``
    (``conditional=False``). Только не-оконные агрегаты — оконные формы
    считают по своему окну, политика к ним неприменима.

    Это НЕ отказ валидатора/гейта: «всего + подмножество» в одной разбивке —
    валидная аналитика, поэтому признак лишь даёт наблюдению `execute_query`
    безопасную подсказку модели (проверить согласованность фильтров), не
    блокируя корректные запросы. Чистая функция без IO.
    """
    result_metrics = [agg for agg in audit.aggregates if not agg.window and agg.in_projection]
    conditional = any(agg.conditional for agg in result_metrics)
    unfiltered_count = any(agg.func == "count" and not agg.conditional for agg in result_metrics)
    return conditional and unfiltered_count


class ValidationVerdict(BaseModel):
    """Вердикт валидатора: исход + человекочитаемые нарушения + исполненный LIMIT.

    ``issues`` — вход ретрая M1 (D-016: «попытка 2 — та же модель + текст ошибки»)
    и diagnose_error (S14); порядок: denied-нарушения первыми (сигнал безопасности).
    ``enforced_limit`` — внешний LIMIT итогового SQL: добавлен/скламплен/сохранён
    (ruling R1); подстановки текста выполняет services на AST.
    """

    model_config = ConfigDict(frozen=True)

    outcome: ValidationOutcome
    issues: tuple[str, ...] = ()
    enforced_limit: int


def validate_sql(
    audit: SqlAudit,
    *,
    skeleton: Skeleton,
    join_plan: JoinPlan,
    skeleton_hash: str,
    permissions: Mapping[str, Sequence[str]],
    data_catalog: frozenset[str] | set[str],
    row_limit: int,
    columns_catalog: Mapping[str, Sequence[str]] | None = None,
) -> ValidationVerdict:
    """Вердикт над IR (чистая функция; все входы обязательны — fail-closed wiring).

    Task 1: allow-list функций; внешний LIMIT (ruling R1).
    Task 2 (реализовано): ACL — схемы/таблицы/колонки/литеральные звёзды/
    whole-row; классификация «несуществующее» vs «вне прав» по каталогу мира
    (план правило 4); контракт прав BL-014 (str-value → ValueError).
    Task 3 (реализовано): «скелет не изменён» — skeleton_hash (state ↔ VO),
    структура джойнов = рёбра JoinPlan (ключевые пары/тип/порядок), безопасные
    доп. фильтры ON только по to_table (D-077), mandatory_predicates в WHERE
    (S11019/BL-113: якоря nullable-стороны left-ребра — в ON своего JOIN).
    Wiring (S11013): инструмент ``validate_sql`` в ReAct solve до
    ``execute_query``.
    BL-055 (S42): deny SELECT … INTO — запись/DDL-класс (Postgres переписывает
    в CREATE TABLE AS), сигнал безопасности (denied, degrade без retry);
    детекция — services (``has_into``), решение — здесь.
    feat-023 (S32): fan-out guard — двойной счёт при агрегации поверх рёбра
    плана с fanout_guard=true (инвариант ADR-006 §4.6/ADR-004, prd §6 «0
    случаев»); детекция — services (``aggregates``/``group_columns``), решение
    — здесь (``_check_fanout``), исход — hallucination (retry оправдан).
    BL-089 (S65): полнота GROUP BY — не-оконный агрегат + неагрегированная
    колонка проекции вне GROUP BY → hallucination до execute
    (``_check_group_by_completeness``).
    S33 (аудит A5): ``columns_catalog`` — фактические колонки мира
    (information_schema под agent_planner, параметром — domain без IO, ruling
    R2 S33): '*' больше не пропускает несуществующую колонку (hallucination с
    фактическим списком); '*'-таблица без записи каталога — ValueError (R1,
    fail-closed wiring).
    """
    if row_limit <= 0:
        raise ValueError(f"row_limit должен быть положительным, получен {row_limit}")
    _check_permissions_contract(permissions)
    issues_denied: list[str] = []
    issues_hallucination: list[str] = []
    _check_into(audit, issues_denied)
    _check_functions(audit, issues_hallucination)
    _check_tables(audit, permissions, data_catalog, issues_denied, issues_hallucination)
    _check_columns(
        audit, permissions, data_catalog, issues_denied, issues_hallucination, columns_catalog
    )
    _check_stars(audit, permissions, issues_denied)
    _check_skeleton(audit, skeleton, join_plan, skeleton_hash, issues_hallucination)
    _check_fanout(audit, join_plan, issues_hallucination)
    # BL-089 (S65): полнота GROUP BY — после fan-out (ruling R5: отказы аддитивны,
    # fan-out первым; _check_fanout не трогается и оконные агрегаты не фильтрует)
    _check_group_by_completeness(audit, issues_hallucination)
    enforced = _enforced_limit(audit.outer_limit, row_limit)
    return ValidationVerdict(
        outcome=_merge_outcome(issues_denied, issues_hallucination),
        issues=tuple(issues_denied + issues_hallucination),
        enforced_limit=enforced,
    )


def validate_sql_access(
    audit: SqlAudit,
    *,
    permissions: Mapping[str, Sequence[str]],
    data_catalog: frozenset[str] | set[str],
    row_limit: int,
    columns_catalog: Mapping[str, Sequence[str]] | None = None,
) -> ValidationVerdict:
    """Не-скелетная часть рубежа: функции/ACL/запись/GROUP BY до плана (S11005).

    Нужна код-сборке `JoinPlan` в solve: таблицы/колонки/права проверяются ДО
    построения плана, чтобы ACL-отказ (`denied`) не маскировался «нет пути в
    графе» и чтобы план не собирался для запроса вне мира агента (ruling R1
    canon-check S11005). Скелет и fan-out — в полном `validate_sql` с планом.
    """
    if row_limit <= 0:
        raise ValueError(f"row_limit должен быть положительным, получен {row_limit}")
    _check_permissions_contract(permissions)
    issues_denied: list[str] = []
    issues_hallucination: list[str] = []
    _check_into(audit, issues_denied)
    _check_functions(audit, issues_hallucination)
    _check_tables(audit, permissions, data_catalog, issues_denied, issues_hallucination)
    _check_columns(
        audit, permissions, data_catalog, issues_denied, issues_hallucination, columns_catalog
    )
    _check_stars(audit, permissions, issues_denied)
    _check_group_by_completeness(audit, issues_hallucination)
    return ValidationVerdict(
        outcome=_merge_outcome(issues_denied, issues_hallucination),
        issues=tuple(issues_denied + issues_hallucination),
        enforced_limit=_enforced_limit(audit.outer_limit, row_limit),
    )


def _check_into(audit: SqlAudit, issues_denied: list[str]) -> None:
    """Гейт «запись/DDL вне контура чтения» (BL-055): SELECT … INTO — denied.

    sqlglot парсит INTO как arg ``into`` у ``exp.Select`` — корень легально
    проходит гейты формы (корень ∈ Select/Union), отдельной DML-инструкции класс
    не образует. Детекция —
    services (ruling R4: механика AST там), политика ЗДЕСЬ: write-попытка —
    сигнал безопасности (не «несуществующий синтаксис», retry не оправдан) —
    denied, degrade без retry (канон ADR-005 §4: «существует, но вне прав →
    degrade»; прецедент классового denied — служебные схемы/agent_*).
    """
    if audit.has_into:
        issues_denied.append(
            "SELECT … INTO — запись/DDL-класс (Postgres переписывает в "
            "CREATE TABLE AS), вне контура чтения"
        )


def _check_functions(audit: SqlAudit, issues: list[str]) -> None:
    """Allow-list функций (план правило 2): неизвестная — отказ, не «пропустили».

    S62 (BL-086): для известных не-Postgres форм (YEAR/MONTH/DATE(...)) сообщение
    actionable — называет эквивалент PostgreSQL (EXTRACT/CAST), иначе retry
    детерминированно повторяет ту же ошибку (ruling R1 ARCH-GATE S62).
    """
    for name in audit.functions:
        if name in ALLOWED_FUNCTIONS:
            continue
        hint = DIALECT_FUNCTION_HINTS.get(name)
        if hint is not None:
            issues.append(f"функция {name}(…) не поддерживается PostgreSQL — используйте {hint}")
        else:
            issues.append(
                f"функция {name} вне allow-list — разрешены только аналитические "
                "функции из фиксированного списка"
            )


def _check_permissions_contract(permissions: Mapping[str, Sequence[str]]) -> None:
    """Контракт стыка прав (BL-014): значения — списки колонок, не CSV-строки.

    Нормализация «id,total» → [id, total] — зона границы адаптера
    (PgPermissionStore, fail-closed S05); валидатор свой CSV-парсер не заводит —
    строка в правах означает разъезд стыка, честный ValueError, не тихое сужение.
    """
    for table, columns in permissions.items():
        if isinstance(columns, str) or not isinstance(columns, Sequence):
            raise ValueError(
                f"права {table!r}: ожидается список колонок, получено "
                f"{type(columns).__name__} — CSV-строки валидатор не парсит (BL-014)"
            )


def _check_tables(
    audit: SqlAudit,
    permissions: Mapping[str, Sequence[str]],
    data_catalog: frozenset[str] | set[str],
    issues_denied: list[str],
    issues_hallucination: list[str],
) -> None:
    """ACL таблиц (план правило 4, ADR-005 §4): схема → служебные → мир → права.

    Схема вне public и служебные agent_* — denied (инфраструктура существует, но
    вне мира аналитики). Таблица вне каталога — hallucination («не существует в
    мире агента», retry оправдан); в каталоге, но вне прав — denied («существует,
    но вне прав», degrade без retry). Каталог — SoT существования: права, ссылающиеся
    на отсутствующую в мире таблицу, существующей её не делают.
    """
    for qualified in audit.tables:
        schema: str | None = None
        name = qualified
        if "." in qualified:
            schema, name = qualified.split(".", 1)
        if name.startswith(AGENT_TABLE_PREFIX):
            issues_denied.append(
                f"таблица {qualified} — служебная инфраструктура агента (agent_*), "
                "вне мира аналитики"
            )
            continue
        if schema is not None and schema != PUBLIC_SCHEMA:
            issues_denied.append(
                f"таблица {qualified} вне схемы {PUBLIC_SCHEMA} — "
                "мир агента ограничен публичной схемой"
            )
            continue
        if name not in data_catalog:
            issues_hallucination.append(
                f"таблица {name} не существует в мире агента (каталог agent_data_sources)"
            )
        elif name not in permissions:
            issues_denied.append(
                f"таблица {name} существует, но вне прав (agent_permissions) — degrade без retry"
            )


def _check_columns(
    audit: SqlAudit,
    permissions: Mapping[str, Sequence[str]],
    data_catalog: frozenset[str] | set[str],
    issues_denied: list[str],
    issues_hallucination: list[str],
    columns_catalog: Mapping[str, Sequence[str]] | None = None,
) -> None:
    """ACL колонок (Ловушка 5): решают кандидаты-таблицы мира, остальные — нет.

    Whole-row-ссылки (``whole_row``, ревью S11 C1) проверяются как литеральная
    звезда: '*' на каждой таблице-кандидате. Кандидаты cte/sub пропускаются:
    права назначаются таблицам мира, тело производного источника уже проверено
    на своём скоупе. Таблицы вне каталога тоже не участвуют: несуществующая
    таблица уже дала hallucination на уровне таблиц — её колонка не превращается
    в ложное «вне прав» (degrade без retry). Неоднозначность вычисляется по
    разрешённым кандидатам (схемы БД у валидатора нет — «колонка существует»
    проксируется правами): ≥2 разрешённых → hallucination («квалифицируйте
    алиасом», retry оправдан), ровно 1 → resolved, 0 → denied.

    Каталог колонок (S33, аудит A5): '*'-право больше не пропускает любую
    колонку — существование именованной колонки сверяется с фактическим
    каталогом (information_schema, приходит параметром — domain без IO):
    колонка в каталоге → разрешена; колонки нет → hallucination «колонка X
    отсутствует у T — доступные: …» (retry оправдан: с '*' пользователь имеет
    все реальные колонки таблицы, отсутствие колонки в видимой части — факт
    несуществования в мире пользователя). Консервативное смешение: есть
    неопровергнутый кандидат (явный список/вне прав) → denied, не
    hallucination — колонка может существовать там, где прав не хватает
    (не «несуществует» — не зацикливать retry ложным «перепиши»). Явный список
    каталогу не сверяется (список уже сужение — несуществующее имя в нём
    отказывается как «вне прав», отложено аудитором вне S33). '*'-кандидат
    без записи в каталоге — ColumnsCatalogMissError (дефект стыка/грантов,
    R1 S33: fail-closed, не hallucination-цикл и не «вне прав»).
    """
    for column in audit.columns:
        if column.whole_row:
            # ревью S11 C1: whole-row-ссылка — семантика литеральной звезды;
            # явный список колонок её не покрывает — '*' на КАЖДОЙ таблице-
            # кандидате (неоднозначные multiple-кандидаты fail-closed); CTE/sub
            # безопасны — их тело уже проверено на собственном скоупе. Именованной
            # колонки нет — каталог существования не сверяется (COUNT(*) не
            # называет колонку; состав строки — истина БД)
            for c in column.candidates:
                if c.kind != "table":
                    continue
                if not has_star_grant(permissions, c.name):
                    issues_denied.append(
                        f"вся строка {c.name} требует '*' в правах — явный список "
                        "колонок не покрывает whole-row-ссылку"
                    )
            continue
        table_candidates = [
            c for c in column.candidates if c.kind == "table" and c.name in data_catalog
        ]
        if not table_candidates:
            continue
        permitted_in: list = []
        refuted: dict[str, Sequence[str]] = {}  # '*'-таблица: колонки нет в каталоге
        for c in table_candidates:
            permitted = permissions.get(c.name) or ()
            if has_star_grant(permissions, c.name):
                available = (columns_catalog or {}).get(c.name)
                if not available:
                    raise ColumnsCatalogMissError(
                        f"каталог колонок не покрывает таблицу {c.name} ('*'-право) — "
                        "дефект стыка/грантов, fail-closed (ruling R1 S33)"
                    )
                if column.name in available:
                    permitted_in.append(c)
                else:
                    refuted[c.name] = available
            elif column.name in permitted:
                permitted_in.append(c)
        if len(permitted_in) >= 2:
            issues_hallucination.append(
                f"колонка {column.name} неоднозначна — разрешена таблицам "
                f"{', '.join(c.name for c in permitted_in)}; квалифицируйте алиасом"
            )
        elif permitted_in:
            continue
        elif refuted and all(c.name in refuted for c in table_candidates):
            # Все кандидаты — '*'-таблицы, каталог опроверг каждую: колонки нет
            # ни в одной видимой пользователю таблице — «не существует» (retry
            # оправдан, подсказка называет фактические колонки — Task 3 S33)
            detail = "; ".join(
                f"у {table} доступные: {', '.join(sorted(cols))}" for table, cols in refuted.items()
            )
            issues_hallucination.append(
                f"колонка {column.name} отсутствует в мире агента — {detail}"
            )
        else:
            issues_denied.append(
                f"колонка {column.name} вне прав — таблицы запроса: "
                f"{', '.join(c.name for c in table_candidates)}"
            )


def _check_stars(
    audit: SqlAudit,
    permissions: Mapping[str, Sequence[str]],
    issues_denied: list[str],
) -> None:
    """ACL литеральных звёзд проекции (ruling R2 ARCH-GATE, ADR-005 §4 п.2).

    Звезда НЕ отклоняется — разворачивается в разрешённые колонки (подстановку
    в текст выполняет services: ``star_expansion_columns`` + механика AST).
    Отказ — только звезда над таблицей без разрешённых колонок: литеральная
    '*' у БД вернула бы весь набор (ACL-байпас). Звёзды над CTE/подзапросами
    безопасны — тело проверено, звезда открывает лишь его собственную проекцию.
    """
    for sources in audit.star_sources:
        for source in sources:
            if source.kind != "table":
                continue
            if not permissions.get(source.name):
                issues_denied.append(
                    f"звезда '*' над {source.name} — нет разрешённых колонок, "
                    "литеральная звезда открыла бы весь набор"
                )


def star_expansion_columns(
    source_name: str,
    source_kind: str,
    permissions: Mapping[str, Sequence[str]],
) -> tuple[str, ...] | None:
    """Политика разворота звезды — парная к ``_check_stars`` (ruling R2).

    Возвращает колонки подстановки или None — звезда остаётся литералом:
    CTE/производный источник — None (его тело уже проверено); '*'-разрешённая
    таблица — None (права и так открывают все колонки — суб-звезда ``ref.*``
    безопасна); явный список — сам список (подстановка в текст закрывает
    ACL-байпас литеральной звезды). Таблица вне прав → None — ветка
    недостижима при ok-вердикте (``_check_stars`` уже дал denied).
    """
    if source_kind != "table":
        return None
    permitted = permissions.get(source_name)
    if permitted is None or "*" in permitted:
        return None
    return tuple(permitted)


def _check_skeleton(
    audit: SqlAudit,
    skeleton: Skeleton,
    join_plan: JoinPlan,
    skeleton_hash: str,
    issues: list[str],
) -> None:
    """«Скелет не изменён» (hw-01 §2.1, Task 3 плана): нарушения — hallucination.

    Модель, переписавшая структуру (тип джойна, лишняя/переставленная таблица,
    выкинутый mandatory_predicate), — не «вне прав», а выдумка: diagnose_error
    с ретраем оправдан. Корневая структура (FROM/джойны) фиксирована скелетом —
    CTE/UNION/LATERAL в корне assemble_sql не производит (модель наполняет только
    4 поля, ruling R1 S10). skeleton_hash — defense-in-depth: state (чекпоинт)
    обязан соответствовать VO, собранному из того же плана; расхождение —
    подмена чекпоинта, дальнейшая сверка лишена основания (ранний выход).
    mandatory_predicates (WHERE-якоря) сверяются нормализованным вхождением
    (единый источник нормализации — ``normalize_sql_fragment`` S10; алиасы SQL
    резолвятся services к реальным именам — скелет рендерит предикаты именами
    таблиц). D-077/R-ON: доп. фильтры ON проверяются отдельно ``_check_on_filter``
    только по колонкам присоединяемой таблицы; ключевые пары сверяются точно.
    S11019/BL-113 (R1–R3): якоря таблицы, введённой ребром left, обязаны
    входить в ON своего JOIN (``skeleton.on_predicates``) и не требуются в
    WHERE; копия такого не-IS-NULL якоря в WHERE при anti-join-маркере
    ``T.<to_key> IS NULL`` — hallucination (отсекла бы NULL-строки).
    """
    if skeleton_hash != skeleton.skeleton_hash:
        issues.append(
            "skeleton_hash в state не соответствует скелету плана — сверка структуры "
            "на подменённом чекпоинте невозможна"
        )
        return
    if audit.from_table != skeleton.from_table:
        issues.append(
            f"FROM-источник {audit.from_table or '«нет»'} не соответствует скелету "
            f"(ожидался {skeleton.from_table}) — структура запроса изменена"
        )
    if not _joins_match_plan(audit.joins, join_plan):
        issues.append(
            "структура джойнов не соответствует плану (тип/таблица/пары ON/порядок) — "
            f"ожидается: {_join_hint(join_plan)}"
        )
    else:
        expected_joins = _expected_joins(join_plan)
        for actual, expected, edge in zip(
            audit.joins, expected_joins, join_plan.edges, strict=True
        ):
            for on_filter in actual.on_filters:
                _check_on_filter(on_filter, expected.table, issues)
            _check_on_anchors(audit, actual, edge, skeleton, issues)
    # BL-051(a) (решение владельца 2026-11-26, D-041): «все таблицы запроса ⊆
    # план». Вложенные тела (CTE, подзапросы FROM/WHERE, LATERAL) проверены
    # ACL'ом, но таблица вне плана во вложенном теле — та же выдумка, что и
    # лишний JOIN: модель читает данные, которых план не касается. audit.tables
    # собирает все relation-ссылки, включая тела CTE (ссылки на CTE-имена — не
    # таблицы, _collect_tables их отсекает); квалификация схемой срезается —
    # план несёт bare-имена. Residual после правила — условия связи между
    # таблицами самого плана во вложенных телах (pin «known residual» снят;
    # revisit — вариант (b) BL-051 при первом кейсе злоупотребления формой).
    plan_tables = {table.split(".", 1)[-1] for table in join_plan.tables}
    for table in audit.tables:
        if table.split(".", 1)[-1] not in plan_tables:
            issues.append(
                f"таблица {table} вне плана — разрешены только таблицы плана "
                "(«таблицы ⊆ план»; ретрай оправдан)"
            )
    conjuncts = set(audit.where_conjuncts)
    for predicate in skeleton.mandatory_predicates:
        if normalize_sql_fragment(predicate) not in conjuncts:
            issues.append(f"обязательный предикат ребра отсутствует в WHERE: {predicate}")


def _joins_match_plan(actual: tuple[SqlJoin, ...], plan: JoinPlan) -> bool:
    """Ключевая структура JOIN = план: тип, таблица, порядок и пары ON.

    Доп. ``on_filters`` не входят в сравнение — их политика отдельна
    (``_check_on_filter``), иначе любое параметризованное условие снова
    ломало бы сверку (D-077).
    """
    expected = _expected_joins(plan)
    if len(actual) != len(expected):
        return False
    return all(
        observed.join_type == target.join_type
        and observed.table == target.table
        and observed.on_pairs == target.on_pairs
        for observed, target in zip(actual, expected, strict=True)
    )


def _check_on_anchors(
    audit: SqlAudit,
    actual_join: SqlJoin,
    edge: JoinPlanEdge,
    skeleton: Skeleton,
    issues: list[str],
) -> None:
    """Якоря nullable-стороны в ON ребра left (S11019/BL-113, ruling R3).

    R3(2): каждый ON-якорь (``Skeleton.on_predicates``) обязан войти в
    ``on_filters`` своего джойна (сверка нормализованным ``text``). R3(3):
    копия ON-якоря (не ``IS NULL``) в WHERE при anti-join-маркере
    ``T.<to_key> IS NULL`` — hallucination: WHERE отсекает NULL-расширенные
    строки и превращает LEFT JOIN в INNER. Вне anti-join копия в WHERE
    допустима (R1). Ключи ребра — ``edge.to_columns`` (ключ присоединяемой
    таблицы); маркер ищется в нормализованных ``where_conjuncts``.
    """
    required = [predicate for rel_id, predicate in skeleton.on_predicates if rel_id == edge.rel_id]
    if not required:
        return
    observed = {normalize_sql_fragment(on_filter.text) for on_filter in actual_join.on_filters}
    where_conjuncts = set(audit.where_conjuncts)
    anti_join_marker = any(
        normalize_sql_fragment(f"{edge.to_table}.{column} IS NULL") in where_conjuncts
        for column in edge.to_columns
    )
    for predicate in required:
        normalized = normalize_sql_fragment(predicate)
        if normalized not in observed:
            issues.append(
                f"обязательный предикат ребра отсутствует в ON: {predicate} — "
                "добавьте его в ON этого JOIN (в WHERE он отсечёт NULL-строки)"
            )
        elif (
            anti_join_marker
            and not normalized.endswith(" is null")
            and normalized in where_conjuncts
        ):
            issues.append(
                f"обязательный предикат ребра продублирован в WHERE при anti-join: "
                f"{predicate} — уберите копию из WHERE"
            )


def _check_on_filter(on_filter: SqlOnFilter, to_table: str, issues: list[str]) -> None:
    """Политика доп. предикатов ON (R-ON): только колонки присоединяемой таблицы.

    Ключевые пары уже сверены отдельно; фильтр ON не должен содержать
    вложенных запросов/агрегатов/окон/звёзд/неквалифицированных колонок и
    ссылок на другие таблицы плана. Сообщение не называет таблицы/колонки
    (безопасный текст наблюдения, R2).
    """
    if on_filter.has_subquery:
        issues.append("доп. условие ON не допускает подзапросы/CTE/LATERAL")
    elif on_filter.has_aggregate or on_filter.has_window:
        issues.append("доп. условие ON не допускает агрегаты/оконные функции")
    elif on_filter.has_star:
        issues.append("доп. условие ON не допускает '*'")
    elif on_filter.has_unqualified:
        issues.append("доп. условие ON требует квалифицированные колонки присоединяемой таблицы")
    elif any(source != to_table for source in on_filter.sources):
        issues.append(
            "доп. условие ON допустимо только по колонкам присоединяемой таблицы — "
            "условия по другим таблицам перенесите в WHERE"
        )


def _join_hint(plan: JoinPlan) -> str:
    """Человекочитаемый JOIN плана для наблюдения-подсказки модели (S11012).

    Явно называет FROM/JOIN/ON-пары в порядке рёбер — модель может исправить
    структуру SQL за один ремонт, не угадывая скелет по монолитному issue.
    """
    parts = [f"FROM {plan.tables[0]}"]
    for edge in plan.edges:
        kind = "LEFT JOIN" if edge.join_type == "left" else "INNER JOIN"
        pairs = " AND ".join(
            f"{edge.from_table}.{from_col} {edge.join_operator} {edge.to_table}.{to_col}"
            for from_col, to_col in zip(edge.from_columns, edge.to_columns, strict=True)
        )
        parts.append(f"{kind} {edge.to_table} ON {pairs}")
    return " ".join(parts)


def _expected_joins(plan: JoinPlan) -> tuple[SqlJoin, ...]:
    """Эталон джойнов из рёбер плана: порядок = порядок рёбер (скелет рендерит
    рёбра по цепочке); пары ON — реальными именами таблиц, каждая пара
    отсортирована (направление равенства не семантично) — тот же канон, что
    в извлечении IR (services._parse_on); доп. фильтры ON в эталоне пусты и
    проверяются политикой ``_check_on_filter`` (D-077)."""

    def edge_pairs(edge: JoinPlanEdge) -> tuple[tuple[str, str], ...]:
        return tuple(
            sorted(
                tuple(sorted((f"{edge.from_table}.{fc}", f"{edge.to_table}.{tc}")))
                for fc, tc in zip(edge.from_columns, edge.to_columns, strict=True)
            )
        )

    return tuple(
        SqlJoin(join_type=edge.join_type, table=edge.to_table, on_pairs=edge_pairs(edge))
        for edge in plan.edges
    )


def _check_fanout(
    audit: SqlAudit,
    join_plan: JoinPlan,
    issues: list[str],
) -> None:
    """Fan-out guard (feat-023, ruling R2 ARCH-GATE S32): агрегация поверх
    ребра плана с fanout_guard=true без предагрегации — двойной счёт, самый
    частый класс тихих ошибок Text-to-SQL (ADR-006 §4.6, ADR-004, prd §6
    «0 случаев»). Инвариант принят каноном без реализации (аудит 2026-11-23,
    E3a: fanout_guard читался адаптером, но ни один узел его не использовал).

    Исход — hallucination, НЕ denied: ошибка содержания SQL (выдумка модели
    поверх корректных прав), прецедент ``_check_skeleton`` — «не вне прав,
    а выдумка»; retry оправдан, подсказка детерминированная и ТОЛЬКО
    выразимая (корень фиксирован скелетом — «предагрегация в CTE» модели
    недоступна, ловушка 1 плана): подзапрос-предагрегация в проекции или
    GROUP BY по ключу (для AVG). Классификация чувствительности —
    ``_fanout_sensitivity``; мэтчинг ключа GROUP BY — ``_group_key_present``
    (ruling R4: имя == ключевой колонке И one_side ∈ кандидаты).

    Нарушенный инвариант ребра (fanout_one_side вне {from_table, to_table})
    невозможен для планов кода (``validate_join_plan`` проверяет на
    плане-времени), но чекпойнт-дрейф fail-closed: чувствительность
    невычислима — reject при любом чувствительном агрегате корня.
    """
    seen: set[str] = set()
    for edge in join_plan.edges:
        if not edge.fanout_guard:
            continue
        # ревью S32 M-6: bare-нормализация стороны «1» — та же идиома, что в
        # _check_skeleton; план несёт bare-имена, но квалифицированное имя
        # не должно делать guard молчаливым no-op («читается, но не работает»)
        one_side = edge.fanout_one_side.split(".", 1)[-1]
        key_columns = _fanout_edge_key(edge)
        if key_columns is None:
            # Битый инвариант ребра: сторона «1» не резолвится — матчить
            # агрегаты по fanout_one_side нельзя (молчаливый проход был бы
            # потерей проверки). Fail-closed: ЛЮБОЙ чувствительный агрегат
            # корня → reject (нечувствительные агрегаты не трогаются).
            for aggregate in audit.aggregates:
                if _fanout_sensitivity(aggregate) is None:
                    continue
                column = aggregate.columns[0].name if aggregate.columns else "*"
                message = (
                    f"агрегат {aggregate.func}({column}) при ребре "
                    f"{edge.rel_id} с fanout_guard: fanout_one_side не указывает на "
                    "таблицу ребра — план дефектен, чувствительность невычислима"
                )
                if message not in seen:
                    seen.add(message)
                    issues.append(message)
            continue
        for aggregate in audit.aggregates:
            measure_columns = (
                aggregate.columns
                if aggregate.measure_columns is None
                else aggregate.measure_columns
            )
            one_side_column = next(
                (
                    column
                    for column in measure_columns
                    if any(c.kind == "table" and c.name == one_side for c in column.candidates)
                ),
                None,
            )
            if one_side_column is None:
                continue
            sensitivity = _fanout_sensitivity(aggregate)
            if sensitivity is None:
                continue
            if sensitivity == _FANOUT_SENSITIVITY_AVG and _group_key_present(
                audit.group_columns, one_side, key_columns
            ):
                continue  # AVG с GROUP BY по ключу стороны «1» — корректен (R2)
            if sensitivity == _FANOUT_SENSITIVITY_AVG:
                # ревью S32 I-1: подсказка обязана называть ВСЕ колонки
                # составного ключа (_group_key_present требует все) — частичная
                # подсказка даёт детерминированный dead-end retry (ловушка 6)
                key_list = ", ".join(f"{one_side}.{k}" for k in key_columns)
                message = (
                    f"агрегат avg({one_side_column.name}) над {one_side} — "
                    f"стороной «1» fan-out ребра {edge.rel_id} — взвешен кратностью "
                    "строк другой стороны: сгруппируй по ключу джойна "
                    f"{key_list} или посчитай агрегат "
                    "в подзапросе до джойна (предагрегация)"
                )
            else:
                message = (
                    f"агрегат {aggregate.func}({one_side_column.name}) над "
                    f"{one_side} — стороной «1» fan-out ребра "
                    f"{edge.rel_id} — размножает строки джойна (×N строк другой "
                    "стороны, GROUP BY по ключу не спасает): посчитай агрегат "
                    "в подзапросе до джойна (предагрегация); если вопрос про "
                    "отдельные значения — верни колонку и ключ без агрегации, "
                    "GROUP BY не нужен; если вопрос про меру позиций — агрегируй "
                    "колонки стороны «n» (количество × цену позиции), а не "
                    "атрибут стороны «1»"
                )
            if message not in seen:
                seen.add(message)
                issues.append(message)


def _fanout_edge_key(edge: JoinPlanEdge) -> tuple[str, ...] | None:
    """Ключ джойна стороны «1» (fanout_one_side); None — инвариант R3 нарушен.

    Ключи следуют своей таблице (ruling Q2 S09): from_columns принадлежат
    from_table, to_columns — to_table; сторона «1» — одна из таблиц ребра.
    """
    # ревью S32 M-6/M(re)-2: bare-сравнение ОБЕИХ сторон (идиома
    # _check_skeleton — нормализуются и plan_tables, и table): асимметрия
    # «one_side нормализован, from/to — нет» при гипотетической квалификации
    # таблиц плана уводила бы guard в fail-closed на каждом ребре (глобальный
    # ложный reject, инвариант validate_join_plan сырым сравнением не ловит)
    one_side = edge.fanout_one_side.split(".", 1)[-1]
    if one_side == edge.from_table.split(".", 1)[-1]:
        return edge.from_columns
    if one_side == edge.to_table.split(".", 1)[-1]:
        return edge.to_columns
    return None


def _fanout_sensitivity(aggregate: SqlAggregate) -> str | None:
    """Чувствительность агрегата над стороной «1» (ruling R2, строгий v1′):
    _FANOUT_SENSITIVITY_ALWAYS (SUM; COUNT без DISTINCT) |
    _FANOUT_SENSITIVITY_AVG (ключ в GROUP BY спасает) |
    None (MIN/MAX/COUNT(DISTINCT)/без колонок). COUNT(*) — колонок нет —
    None (ловушка 3: без колонки стороны «1» под агрегатом кратность строк
    не переносится на агрегат)."""
    if aggregate.func == _FANOUT_CONDITIONAL:
        return _FANOUT_SENSITIVITY_AVG
    if aggregate.func in _FANOUT_REJECTED_ALWAYS and not (
        aggregate.func == "count" and aggregate.distinct
    ):
        return _FANOUT_SENSITIVITY_ALWAYS
    return None


def _group_key_present(
    group_columns: tuple[SqlColumn, ...], one_side: str, key_columns: tuple[str, ...]
) -> bool:
    """Все колонки составного ключа стороны «1» присутствуют в GROUP BY
    (ruling R4): имя == ключевой колонке И one_side ∈ кандидаты-таблицы.
    Unqualified-ссылка с обоими источниками в кандидатах матчится lenient —
    обход не открывает: неоднозначность уронит PostgreSQL, а 'always'-класс
    от мэтчинга не зависит. Позиционные/выражения GROUP BY не собираются
    (ruling R4) — ключ «не найден» → консервативный reject (retry с
    подсказкой «группируй по ключу явно» — выразимый фикс)."""
    for key in key_columns:
        if not any(
            column.name == key
            and any(c.kind == "table" and c.name == one_side for c in column.candidates)
            for column in group_columns
        ):
            return False
    return True


def _check_group_by_completeness(audit: SqlAudit, issues: list[str]) -> None:
    """BL-089 (S65): полнота GROUP BY — базовый инвариант PostgreSQL.

    Агрегат + неагрегированная колонка проекции без GROUP BY — SQL, который
    PostgreSQL отвергает на execute (`column must appear in the GROUP BY
    clause`); валидатор пропускал его, и невалидный SQL жёг попытки retry
    (живой q09/q16). Исход — hallucination: ошибка содержания SQL,
    retry оправдан (прецедент `_check_fanout`/`_check_skeleton`).

    Правило применяется только когда GROUP BY отсутствует или состоит из
    голых колонок (`group_by_bare_only`): выражения/позиции `group_columns`
    не видит, наивная проверка отвергла бы валидный SQL — fail-open residual
    (ruling R2 canon-check: status quo = отказ PostgreSQL, не тихая ошибка).
    Триггер — не-оконный агрегат: чисто оконный запрос GROUP BY не требует;
    при наличии не-оконного агрегата колонки оконной формы (аргумент/PARTITION
    BY/ORDER BY) тоже обязаны входить в GROUP BY (ревью I-1: PostgreSQL
    отвергает `COUNT(*) OVER (PARTITION BY c.region)` рядом с `COUNT(*)`, если
    region не сгруппирован); вложенный обычный агрегат `SUM(SUM(x)) OVER`
    агрегирует x — для x группа не нужна.

    Матчинг — lenient: имя + ПЕРЕСЕЧЕНИЕ кандидатов (ruling R9, прецедент
    `_group_key_present`): точное равенство множеств ложно отвергло бы
    валидные unqualified-формы (`SELECT region … GROUP BY c.region`);
    неоднозначность unqualified уже ловит ACL (`_check_columns`).

    Подсказка — только выразимый фикс «добавьте в GROUP BY» (ruling R3:
    «оберни агрегатом» отброшено — `MAX(category)` даёт одну строку и тихо
    неверный ответ). Колонка вне прав даёт denied раньше (ACL доминирует),
    пользовательский текст фиксирован — фильтр по permissions не нужен
    (ruling R6). Residual: FD-от-PK (GROUP BY по PK + выбор не-PK колонки —
    ложный отказ, фикс выразим, ruling R7) и output-алиас в GROUP BY
    (pre-existing, уже отвергается ACL, ruling R8).
    """
    if not audit.group_by_bare_only:
        return
    if not any(not aggregate.window for aggregate in audit.aggregates):
        return
    reported: set[str] = set()
    for column in audit.projection_columns:
        if _group_column_covered(audit.group_columns, column):
            continue
        label = _projection_column_label(column)
        if label in reported:
            continue
        reported.add(label)
        issues.append(
            f"колонка {label} в проекции не входит в GROUP BY при агрегате — добавьте её в GROUP BY"
        )


def _group_column_covered(group_columns: tuple[SqlColumn, ...], column: SqlColumn) -> bool:
    """Колонка проекции покрыта GROUP BY (ruling R9): имя и общий кандидат-
    источник. Пересечение, не равенство множеств: unqualified-проекция несёт
    всех источников скоупа, квалифицированный GROUP BY — одного; PG читает
    единственную таблицу с такой колонкой — это валидный SQL."""
    candidates = {source.name for source in column.candidates}
    return any(
        grouped.name == column.name and candidates & {source.name for source in grouped.candidates}
        for grouped in group_columns
    )


def _projection_column_label(column: SqlColumn) -> str:
    """``table.column`` для квалифицированной ссылки, иначе имя колонки."""
    if len(column.candidates) == 1:
        return f"{column.candidates[0].name}.{column.name}"
    return column.name


def _enforced_limit(original: int | None, row_limit: int) -> int:
    """Внешний LIMIT итогового SQL (ruling R1 ARCH-GATE).

    SQL от assemble_sql всегда без LIMIT (S10 skeleton.py:157 «LIMIT добавляет
    validate_sql») — отсутствие НЕ отказ: подставляется ROW_LIMIT канала
    исполнения; явный лимит больше капа клампится, меньший сохраняется
    (внутренние LIMIT подзапросов не проверяются — кап канала у исполнителя S13).
    """
    if original is None:
        return row_limit
    return min(original, row_limit)


def _merge_outcome(denied: list[str], hallucination: list[str]) -> ValidationOutcome:
    """Слияние исходов: denied доминирует (degrade без retry — сигнал безопасности)."""
    if denied:
        return ValidationOutcome.DENIED
    if hallucination:
        return ValidationOutcome.HALLUCINATION
    return ValidationOutcome.OK
