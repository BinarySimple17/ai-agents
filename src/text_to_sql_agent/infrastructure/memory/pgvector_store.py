"""Адаптер `VectorStore` на pgvector (psycopg 3) — гибридная память знаний (S26, feat-021).

Каналы (ruling W1 ARCH-GATE S06): поиск — DSN роли `agent_planner` (c4-l2 v1.8:
«пул agent_planner: retrieval, настройки, EXPLAIN»; гранты — миграции 0002/0005);
запись (upsert) — только офлайн-индексация `make index-knowledge` под сервисным
DSN (`write_dsn`; тот же уровень доверия, что миграции/сиды) — runtime-роли
пишут в память знаний не могут (ревью S06 Important-2: дефолтный контейнер
собирается без write_dsn, writer — явный флаг).

Поиск — гибрид dense+FTS (канон D-026 с дополнениями, BL-007; S26 Task 3):
(A) dense — cosine `<=>` по HNSW-индексу; (B) нога идентификаторов — PostgreSQL
FTS, ts_rank по generated-колонке content_tsv (миграция 0010) с GIN. tsquery
строится по нормализованному тексту запроса: если в нём есть латинский токен
(имя таблицы/колонки — ровно слабое место dense, ради которого нога
добавлялась), то `(OR латинских лексем) & (OR всех лексем)` — документ обязан
совпасть хотя бы с одним идентификатором, а русские слова вопроса дают буст
релевантным кураторским документам. Чисто русский вопрос остаётся на
plainto-AND: OR для него приносил шум в позиции 2–5 и менял ответы CLI
(отчёт docs/retrieval-fusion-investigation.md, §11.1). AND-склейка plainto для
вопросов с идентификатором непригодна: «Что такое unit_price?» требует в
документе и «так», и «unit», и «price» — на живом корпусе нога возвращала
0 строк для 10 из 14 вопросов бенча (§3). Слияние — взвешенный RRF:

    score = α_dense/(RRF_K + rank_dense) + (1−α_dense)/(RRF_K + rank_fts)

α_dense = 0.5: при α=0.9 документ, найденный только FTS-ногой, не может войти
в top-8 ни при каком k (0.1/(k+1) < 0.9/(k+8)) — нога была мертва без
rescue-квоты. Замер свипа α (0.4–1.0) на 30 вопросах с идентификаторами:
α=0.5 даёт 16/16 hit@5, MRR@8 0.797, nDCG@8 0.840 (α=0.9 + квота: 14/16,
0.614, 0.669); core-14 не меняется (14/14, MRR 0.827, nDCG 0.853). Порог
входа FTS-only документа в top-8 — α < (RRF_K+8)/(2·RRF_K+9) ≈ 0.527, поэтому
0.5 — минимальный вес, при котором сильная FTS-нога работает сама.
Каждая нога берёт LIMIT MAX_LEG_DEPTH, срез top_k — ПОСЛЕ слияния (ruling N3
ARCH-GATE S26: RRF-ранги считаются по глубине ноги, короткие ноги ломают
ранжирование).

Фильтр прав — deny-by-default (ADR-005 «граница знаний = граница прав», NFR-4
ACL-leak = 0): **джойн в самом SQL ОБЕИХ ног ДО слияния** (D-026/Ловушки-2:
слияние с нелегальными документами + пост-фильтр = дыра), не пост-фильтрация;
инвариант — по всем `referenced_tables` документа (ревью S06 Critical-1).
Недоступный документ не участвует в поиске вообще («не существует в мире
агента»). Смена эмбеддера — фильтр по model_version до пересборки (BL-009 M3,
ruling Task 5 S26): строки чужого векторного пространства не смешиваются с
текущим (expected_model_version; None — фильтра нет, sythetic-корпуса тестов).

Запись — replace-семантика полной коллекции (BL-009 M3, ruling N1 ARCH-GATE
S26): upsert всех переданных + транзакционное удаление устаревших source_ref
в ТОЙ ЖЕ транзакции. Удаление скоупится неймспейсами (префикс source_ref до
':') переданной коллекции: переиндексация источников куратора чистит их
устаревшие ref'ы, а живой корпус (кураторские + шум) и сиды integration-тестов
(it-vector:) в одной таблице не затирают друг друга — полный «стёр всех
чужих» сделал бы тестовый сид оружием массовой очистки. Контент нормализуется
при записи (снятие U+0301, ё→е — text_normalizer, D-026 доп. 1(2)): generated-
колонка content_tsv берёт content как есть (конфиг литералом, immutable —
Ловушки-3), нормализация возможна только до INSERT.

Соединение — на вызов (MVP без пула, как у postgres_executor); таймаут запроса —
`SET LOCAL statement_timeout` канонного значения канала исполнения. Сбой
хранилища — типизированный `VectorStoreError` (прецедент SQLExecutionError),
не сырой psycopg.Error.

Нога C — лексика по глоссарию (S61/BL-085): вопрос, называющий бизнес-сущность
(«единицы товаров»), обязан поднять её glossary-документ, даже когда dense/FTS
не вывели его в top-8. Термин и необязательные `Синонимы:` — кураторские данные
в `agent_knowledge` (ADR-003 §4), сравнение с вопросом — детерминированное
(lexical_entities; без LLM). Права/модель фильтруются тем же SQL ДО слияния
(ruling R1 canon-check S61): карта сущностей не может существовать в коде —
иначе она обходила бы права и становилась оракулом чужих таблиц. Совпавшие
лексически документы идут в выдаче первыми (литеральное имя сущности — самый
сильный сигнал), остаток top_k добирается RRF-слиянием ног A/B.
"""

from collections.abc import Collection

import psycopg
from psycopg.rows import dict_row

from text_to_sql_agent.application.ports.sql_executor import (
    CONNECT_TIMEOUT_S,
    STATEMENT_TIMEOUT_S,
)
from text_to_sql_agent.application.ports.vector_store import (
    EMBEDDING_DIM,
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.memory.lexical_entities import matches_glossary_content
from text_to_sql_agent.infrastructure.memory.text_normalizer import normalize_text

# --- Числа-якоря взвешенного RRF (Ловушки-6: именованные, не в SQL) ---
# α_dense: вес dense-ноги. 0.5 — по замеру свипа на 30 вопросах (core-14 +
# identifier-16): при 0.9 FTS-only документ не входит в top-8 ни при каком k, и
# нога жила только rescue-квотой; при 0.5 сильная FTS-нога работает сама, а
# identifier-16 даёт 16/16, MRR@8 0.797, nDCG@8 0.840 (α=0.9 + квота: 14/16,
# 0.614, 0.669). Порог входа FTS-only в top-8 — α < (RRF_K+8)/(2·RRF_K+9) ≈ 0.527.
RRF_ALPHA_DENSE = 0.5
# RRF_K: каноническая константа Reciprocal Rank Fusion (Cormack et al., 2009).
RRF_K = 60
# Глубина ноги: сколько строк берёт каждая нога до слияния. На ~350 документах не
# срабатывает (корпус меньше), страхует рост: длинный запрос одним термом без капа
# затаскивает тысячи документов в ранжирование; ≥ top_k (8, S24).
MAX_LEG_DEPTH = 50

# Оценка лексической ноги: сравнение идёт по порядку, но KnowledgeDocument.score —
# число; 1.0 гарантированно выше RRF-оценок ног A/B (≈1/(K+rank) ≤ 0.017), т.е.
# документ с названной в вопросе сущностью не перебивается дистрактором.
_LEXICAL_LEG_SCORE = 1.0

# Права — по всем таблицам документа (NFR-4, ревью S06 Critical-1): NOT EXISTS
# (... NOT EXISTS ...) = «нет ни одной таблицы без прав». Внутренний EXISTS — джойн
# с настройками прав (agent_user_roles → agent_permissions), deny-by-default для
# неизвестных user_id. ОБЩИЙ SQL-фрагмент ОБЕИХ ног (Task 3: вынести — DRY):
# слияние с нелегальным документом + пост-фильтр = дыра, фильтр ДО слияния.
_RIGHTS_FILTER_SQL = """(
       referenced_tables = '{}'
    OR NOT EXISTS (
        SELECT 1
        FROM unnest(referenced_tables) AS t
        WHERE NOT EXISTS (
            SELECT 1
            FROM agent_user_roles ur
            JOIN agent_permissions p ON p.role = ur.role
            WHERE ur.user_id = %s AND p.table_name = t
        )
    )
)"""

# Фильтр model_version (BL-009 M3): строки чужого векторного пространства
# (смена эмбеддера до пересборки) не смешиваются с текущим. Встраивается ВНУТРИ
# шаблона ноги (до ORDER BY/LIMIT), не доклейкой
_MODEL_FILTER_SQL = "\n    AND model_version = %s"

# Фильтр вида документа (D-026 доп. 6): ролевые запросы (глоссарий/связи/примеры)
# отдают только свой вид — шум и DDL не участвуют в семантической лотерее
# ролей. В ОБЕИХ ногах ДО слияния: фильтр после RRF пропустил бы чужие виды в
# ранги и сдвинул бы порядок. Пустой фильтр — ValueError (см. `_kind_values`),
# `None` — без фильтра (глобальный поиск plan_joins и bench).
_KIND_FILTER_SQL = "\n    AND doc_kind = ANY(%s)"

# Нога A — dense (pgvector cosine); LIMIT MAX_LEG_DEPTH — ранги RRF по глубине ноги
_DENSE_LEG_SQL_TEMPLATE = """
SELECT id, doc_kind, table_name, referenced_tables, content, model_version, source_ref,
       1 - (embedding <=> %s::vector) AS leg_score
FROM agent_knowledge
WHERE {rights}{model}{kinds}
ORDER BY embedding <=> %s::vector, id
LIMIT {depth}
"""

# Нога B — FTS (ts_rank по content_tsv, миграция 0010): tsquery считается один раз
# в CTE (SELECT и WHERE используют один и тот же лексический разбор); текст запроса
# нормализуется ДО to_tsvector (text_normalizer: U+0301 режет термы пополам).
#
# Гейт по идентификатору (ревизия D-026 по отчёту retrieval-fusion): OR по лексемам
# включается, только если в запросе есть ЛАТИНСКИЙ токен — нога добавлена ради
# имён таблиц/колонок (D-026 Context), а не ради русских слов. Чисто русский
# вопрос остаётся на plainto-AND — прежнее поведение dense-ведомого контура
# (русские вопросы бенча dense закрывает сам; OR для них приносил шум и менял
# ответы CLI, отчёт §11.1). Гейт — в SQL (COALESCE), чтобы не зависеть от того,
# совпадает ли Python-регекс с разбором to_tsvector. Лексема идентификатора
# начинается с латинской БУКВЫ: числовой токен («2024») — не имя таблицы/колонки
# и не должен включать OR (иначе «выручка за 2024» уходил бы в OR-ветку).
# Вынесено отдельной константой: integration-тест исполняет ЭТОТ ЖЕ tsquery,
# чтобы числовой гейт проверялся поведением, а не совпадением строки SQL.
_FTS_TSQUERY_SQL = """COALESCE(
        (SELECT to_tsquery('russian',
            '(' || string_agg(DISTINCT quote_literal(lexeme), ' | ')
                  FILTER (WHERE lexeme ~ '^[a-z][a-z0-9-]*$')
            || ') & (' || string_agg(DISTINCT quote_literal(lexeme), ' | ') || ')')
         FROM unnest(to_tsvector('russian', %s)) AS lexeme),
        plainto_tsquery('russian', %s))"""
_FTS_LEG_SQL_TEMPLATE = """
WITH q AS (
    SELECT {tsquery} AS tsq
)
SELECT k.id, k.doc_kind, k.table_name, k.referenced_tables, k.content, k.model_version,
       k.source_ref, ts_rank(k.content_tsv, q.tsq) AS leg_score
FROM agent_knowledge k, q
WHERE k.content_tsv @@ q.tsq
  AND {rights}{model}{kinds}
ORDER BY leg_score DESC, k.id
LIMIT {depth}
"""

# Kind-fetch (D-026 доп. 6): детерминированная выборка ВСЕХ доступных документов вида
# (DDL-схема контекста) — без эмбеддинга и score, порядок по source_ref.
# ACL и model_version — в SQL, не пост-фильтр: `ddl:<table>` без предиката прав
# был бы обходом NFR-4 (та же граница прав, что у search).
_KIND_FETCH_SQL_TEMPLATE = """
SELECT id, doc_kind, table_name, referenced_tables, content, model_version, source_ref
FROM agent_knowledge
WHERE doc_kind = %s
  AND {rights}{model}
ORDER BY source_ref
"""

# Замена устаревших source_ref (BL-009 M3, ruling N1): только неймспейсы
# (префикс source_ref до ':') переиндексируемой коллекции и только ref'ы,
# отсутствующие в ней — см. докстринг модуля
_DELETE_STALE_SQL = """
DELETE FROM agent_knowledge
WHERE split_part(source_ref, ':', 1) = ANY(%s)
  AND source_ref <> ALL(%s)
"""

# Нога C — лексика по глоссарию (S61/BL-085): отбирает glossary-документы под
# правами/моделью; совпадение термина/синонимов с вопросом считается в Python
# (lexical_entities), потому что словоформы режутся префиксом, а не SQL-оператором.
# Лимита нет: глоссарий куратора — десятки строк, а LIMIT по id молча терял бы
# синонимы при росте (ревью S61 Important-3; MAX_LEG_DEPTH — глубина RRF-рангов,
# не фильтр полноты). ORDER BY id — детерминизм; все совпадения идут в выдачу.
_LEXICAL_LEG_SQL_TEMPLATE = """
SELECT id, doc_kind, table_name, referenced_tables, content, model_version, source_ref,
       %s::double precision AS leg_score
FROM agent_knowledge
WHERE doc_kind = %s
  AND {rights}{model}
ORDER BY id
"""

# Replace-идемпотентность — по source_ref (unique index миграции 0005): повторная
# индексация обновляет содержимое, вектор и список таблиц, не дублирует документ.
_UPSERT_SQL = """
INSERT INTO agent_knowledge
    (doc_kind, table_name, referenced_tables, content, embedding, model_version, source_ref)
VALUES (%s, %s, %s, %s, %s::vector, %s, %s)
ON CONFLICT (source_ref) DO UPDATE
SET doc_kind = EXCLUDED.doc_kind,
    table_name = EXCLUDED.table_name,
    referenced_tables = EXCLUDED.referenced_tables,
    content = EXCLUDED.content,
    embedding = EXCLUDED.embedding,
    model_version = EXCLUDED.model_version,
    updated_at = now()
"""


def _dense_leg_sql(*, model_filter: bool, kind_filter: bool) -> str:
    return _DENSE_LEG_SQL_TEMPLATE.format(
        rights=_RIGHTS_FILTER_SQL,
        model=_MODEL_FILTER_SQL if model_filter else "",
        kinds=_KIND_FILTER_SQL if kind_filter else "",
        depth=MAX_LEG_DEPTH,
    )


def _fts_leg_sql(*, model_filter: bool, kind_filter: bool) -> str:
    # Права-фрагмент квалифицируется алиасом k (запрос FTS-ноги алиасит
    # agent_knowledge): resolve без двусмысленностей с agent_permissions.table_name
    rights = _RIGHTS_FILTER_SQL.replace("referenced_tables", "k.referenced_tables")
    model = _MODEL_FILTER_SQL.replace("model_version", "k.model_version") if model_filter else ""
    kinds = _KIND_FILTER_SQL.replace("doc_kind", "k.doc_kind") if kind_filter else ""
    return _FTS_LEG_SQL_TEMPLATE.format(
        tsquery=_FTS_TSQUERY_SQL, rights=rights, model=model, kinds=kinds, depth=MAX_LEG_DEPTH
    )


def _kind_fetch_sql(*, model_filter: bool) -> str:
    """SQL kind-fetch: вид + ACL + (опц.) model_version + детерминированный порядок."""
    return _KIND_FETCH_SQL_TEMPLATE.format(
        rights=_RIGHTS_FILTER_SQL,
        model=_MODEL_FILTER_SQL if model_filter else "",
    )


def _kind_values(doc_kinds: Collection[DocKind] | None) -> list[str] | None:
    """Фильтр видов → значения для SQL; `None` — без фильтра.

    Пустая коллекция — ValueError, а не «без фильтра»: забытый фильтр не должен
    молча расширять выдачу до всего корпуса (fail-closed, прецедент top_k/query).
    """
    if doc_kinds is None:
        return None
    values = list(doc_kinds)
    if not values:
        raise ValueError("doc_kinds пуст — пустой фильтр видов бессмысленен; None = без фильтра")
    if any(not isinstance(kind, DocKind) for kind in values):
        raise ValueError(f"doc_kinds принимает DocKind, получено {values!r}")
    return [kind.value for kind in values]


def _lexical_leg_sql(*, model_filter: bool) -> str:
    return _LEXICAL_LEG_SQL_TEMPLATE.format(
        rights=_RIGHTS_FILTER_SQL,
        model=_MODEL_FILTER_SQL if model_filter else "",
    )


def _rrf_merge(
    dense_docs: list[KnowledgeDocument],
    fts_docs: list[KnowledgeDocument],
    *,
    alpha_dense: float,
) -> list[KnowledgeDocument]:
    """Взвешенный RRF (D-026 доп. 6(в)) — чистая функция, тестируется без БД.

    Ранги 1-based по каждой ноге; нога, не нашедшая документ, не вносит вклад
    (документ «найден только одной ногой»). Итоговый score — RRF-оценка, она
    же пишется в KnowledgeDocument.score. При равных score — детерминированный
    tie-break по source_ref (ранжирование не зависит от порядка ног).
    """
    scores: dict[str, float] = {}
    by_ref: dict[str, KnowledgeDocument] = {}
    for rank, doc in enumerate(dense_docs, start=1):
        scores[doc.source_ref] = scores.get(doc.source_ref, 0.0) + alpha_dense / (RRF_K + rank)
        by_ref.setdefault(doc.source_ref, doc)
    for rank, doc in enumerate(fts_docs, start=1):
        weight = 1.0 - alpha_dense
        scores[doc.source_ref] = scores.get(doc.source_ref, 0.0) + weight / (RRF_K + rank)
        by_ref.setdefault(doc.source_ref, doc)
    merged = [doc.model_copy(update={"score": scores[doc.source_ref]}) for doc in by_ref.values()]
    merged.sort(key=lambda doc: (-(doc.score or 0.0), doc.source_ref))
    return merged


def _to_pgvector(vector: list[float]) -> str:
    """Вектор → литерал pgvector '[0.1,-0.2]'; repr(float) сохраняет точность."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def _check_dim(vector: list[float], *, what: str) -> None:
    if len(vector) != EMBEDDING_DIM:
        raise ValueError(
            f"{what}: размерность {len(vector)} ≠ EMBEDDING_DIM={EMBEDDING_DIM} — "
            "смена эмбеддера = переиндексация (model-card §1)"
        )


def _doc_from_row(row: dict) -> KnowledgeDocument:
    # score есть только у поисковых ног (leg_score); kind-fetch — не ранжирование
    score = row.get("leg_score")
    return KnowledgeDocument(
        doc_kind=row["doc_kind"],
        table_name=row["table_name"],
        referenced_tables=list(row["referenced_tables"]),
        content=row["content"],
        model_version=row["model_version"],
        source_ref=row["source_ref"],
        score=float(score) if score is not None else None,
    )


class PgVectorStore:
    """Реализация `VectorStore`: гибридный поиск (dense+FTS, взвешенный RRF)
    с фильтром прав в обеих ногах + replace-идемпотентный upsert."""

    def __init__(
        self,
        search_dsn: str,
        *,
        write_dsn: str | None = None,
        expected_model_version: str | None = None,
        rrf_alpha_dense: float = RRF_ALPHA_DENSE,
    ) -> None:
        if not 0.0 <= rrf_alpha_dense <= 1.0:
            raise ValueError(
                f"rrf_alpha_dense={rrf_alpha_dense} вне [0, 1] — вес dense-ноги RRF "
                "(0 — только FTS, 1 — только dense; канон D-026 доп. 6: 0.5)"
            )
        self._search_dsn = search_dsn
        self._write_dsn = write_dsn
        self._expected_model_version = expected_model_version
        self._rrf_alpha_dense = rrf_alpha_dense

    def search(
        self,
        query: str,
        query_embedding: list[float],
        *,
        ctx: RunContext,
        top_k: int,
        doc_kinds: Collection[DocKind] | None = None,
    ) -> list[KnowledgeDocument]:
        _check_dim(query_embedding, what="вектор запроса")
        if top_k <= 0:
            raise ValueError(f"top_k должен быть положительным, получен {top_k}")
        if not query.strip():
            raise ValueError(
                "query пуст — гибридному поиску нужен текст запроса FTS-ноги "
                "(сигнатура S26: search(query, query_embedding, *, ctx, top_k))"
            )
        kind_values = _kind_values(doc_kinds)
        normalized_query = normalize_text(query)
        vector_literal = _to_pgvector(query_embedding)
        model_filter = self._expected_model_version is not None
        model_param = [self._expected_model_version] if model_filter else []
        # doc_kinds — ОДИН bind-параметр-массив (`= ANY(%s)`), не набор скаляров:
        # вставляем списком, чтобы `*kind_param` не развернул значения по местам
        kind_param = [kind_values] if kind_values is not None else []
        try:
            with psycopg.connect(
                self._search_dsn,
                row_factory=dict_row,
                connect_timeout=CONNECT_TIMEOUT_S,
            ) as conn:
                conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")
                # Три ноги — одна транзакция одного соединения: окно рассогласования
                # между ногами минимально (READ COMMITTED: снапшот на statement)
                # Порядок bind-параметров = порядок плейсхолдеров шаблона:
                # rights.user_id → model_version → doc_kinds (D-026 доп. 6).
                dense_params = [
                    vector_literal,
                    ctx.user_id,
                    *model_param,
                    *kind_param,
                    vector_literal,
                ]
                # Без prepare=True: соединение одноразовое, Parse не переиспользуется;
                # SQL — статические шаблоны, multi-command стеки невозможны (в отличие
                # от postgres_executor, где prepare — защита C1)
                dense_rows = conn.execute(
                    _dense_leg_sql(model_filter=model_filter, kind_filter=kind_values is not None),
                    dense_params,
                ).fetchall()
                # Текст запроса — дважды: гейт-ветка (латинские + все лексемы) и
                # fallback plainto-AND для чисто русских вопросов
                fts_params = [
                    normalized_query,
                    normalized_query,
                    ctx.user_id,
                    *model_param,
                    *kind_param,
                ]
                fts_rows = conn.execute(
                    _fts_leg_sql(model_filter=model_filter, kind_filter=kind_values is not None),
                    fts_params,
                ).fetchall()
                # Лексическая нога: тот же фильтр прав/модели ДО сравнения — документ
                # вне прав пользователя в выдачу не попадает (оракула нет, R1 S61).
                # Вид-фильтр ролей применяется и к ней: если запрошены только
                # не-глоссарийные виды — нога не идёт в БД (D-026 доп. 6).
                lexical_rows = []
                if kind_values is None or DocKind.GLOSSARY.value in kind_values:
                    lexical_params = [
                        _LEXICAL_LEG_SCORE,
                        DocKind.GLOSSARY.value,
                        ctx.user_id,
                        *model_param,
                    ]
                    lexical_rows = conn.execute(
                        _lexical_leg_sql(model_filter=model_filter), lexical_params
                    ).fetchall()
        except psycopg.Error as exc:
            raise VectorStoreError(
                f"векторная память недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        dense_docs = [_doc_from_row(row) for row in dense_rows]
        fts_docs = [_doc_from_row(row) for row in fts_rows]
        merged = _rrf_merge(dense_docs, fts_docs, alpha_dense=self._rrf_alpha_dense)
        # Лексика идёт первой: литеральное имя сущности в вопросе сильнее RRF-рангов;
        # дубль из A/B не повторяется (source_ref — ключ replace-идемпотентности)
        lexical_docs = [
            _doc_from_row(row)
            for row in lexical_rows
            if matches_glossary_content(row["content"], query)
        ]
        lexical_refs = {doc.source_ref for doc in lexical_docs}
        return [*lexical_docs, *(doc for doc in merged if doc.source_ref not in lexical_refs)][
            :top_k
        ]

    def get_by_kind(self, doc_kind: DocKind, *, ctx: RunContext) -> list[KnowledgeDocument]:
        """Все доступные документы вида, детерминированно (по source_ref).

        DDL-схема ролевой сборки (D-026 доп. 6): без эмбеддинга и score, ACL и
        model_version — в SQL (общие фрагменты с search), не пост-фильтром:
        `ddl:<table>` для недоступной таблицы не существует в мире агента
        (NFR-4 ACL-leak = 0). Полнота важнее порядка — LIMIT нет (DDL-доков
        единицы; statement_timeout страхует).
        """
        if not isinstance(doc_kind, DocKind):
            raise ValueError(f"doc_kind должен быть DocKind, получено {doc_kind!r}")
        model_filter = self._expected_model_version is not None
        model_param = [self._expected_model_version] if model_filter else []
        params = [doc_kind.value, ctx.user_id, *model_param]
        try:
            with psycopg.connect(
                self._search_dsn,
                row_factory=dict_row,
                connect_timeout=CONNECT_TIMEOUT_S,
            ) as conn:
                conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")
                rows = conn.execute(_kind_fetch_sql(model_filter=model_filter), params).fetchall()
        except psycopg.Error as exc:
            raise VectorStoreError(
                f"векторная память недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        return [_doc_from_row(row) for row in rows]

    def upsert(self, documents: list[KnowledgeDocument], embeddings: list[list[float]]) -> int:
        if len(documents) != len(embeddings):
            raise ValueError(
                f"documents ({len(documents)}) и embeddings ({len(embeddings)}) — "
                "параллельные списки одной длины"
            )
        for i, vector in enumerate(embeddings):
            _check_dim(vector, what=f"embeddings[{i}]")
        if not documents:
            raise ValueError(
                "upsert пустой коллекции при replace-семантике стёр бы неймспейсы — "
                "передавайте полную коллекцию (ruling N1 ARCH-GATE S26)"
            )
        if self._write_dsn is None:
            raise RuntimeError(
                "upsert требует write_dsn: запись — только офлайн-индексация "
                "(make index-knowledge), runtime-роли в память знаний не пишут (ruling W1)"
            )
        params = [
            (
                doc.doc_kind.value,
                doc.table_name,
                list(doc.referenced_tables),
                # Нормализация ДО записи: generated-колонка content_tsv берёт
                # content как есть (D-026 доп. 1(2), Ловушки-3)
                normalize_text(doc.content),
                _to_pgvector(vector),
                doc.model_version,
                doc.source_ref,
            )
            for doc, vector in zip(documents, embeddings, strict=True)
        ]
        source_refs = [doc.source_ref for doc in documents]
        namespaces = sorted({ref.split(":", 1)[0] for ref in source_refs})
        if "" in namespaces:
            raise ValueError(
                "source_ref без неймспейса (нет ':' или пустой префикс) — DELETE-скоуп "
                "replace-семантики стал бы непредсказуемым; именуйте ref как 'ns:…'"
            )
        try:
            with psycopg.connect(
                self._write_dsn,
                row_factory=dict_row,
                connect_timeout=CONNECT_TIMEOUT_S,
            ) as conn:
                conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")
                with conn.cursor() as cursor:
                    cursor.executemany(_UPSERT_SQL, params)
                    # Устаревшие ref'ы переиндексируемых неймспейсов — той же
                    # транзакцией (BL-009 M3); psycopg 3: одним conn — одна
                    # транзакция, COMMIT при выходе из with
                    cursor.execute(_DELETE_STALE_SQL, (namespaces, source_refs))
        except psycopg.Error as exc:
            raise VectorStoreError(
                f"запись в векторную память не удалась: {shorten_error_message(str(exc))}"
            ) from exc
        return len(documents)
