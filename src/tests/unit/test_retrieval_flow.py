"""Юнит-тесты retrieval-блока объединённого контура ДЗ-03 (feat-020; блок — S06,
контракт промпта — S24/ревью) — шлюз/хранилище ТОЛЬКО моки (S00 правило 7).

Файл сохранён для format_retrieval_block (кап ≈2К токенов по границе документа,
top_k=8) и контракта AGENT_SYSTEM_PROMPT (антигаллюцинации S24 #1(б), маркировка
ДАННЫХ — security §3 S6). Сценарии тул-цикла объединённого контура —
test_agent_flow.py; поведение фильтра прав на живых данных —
integration/test_vector_memory.py.
"""

from apps.cli import (
    AGENT_SYSTEM_PROMPT,
    RETRIEVAL_CONTEXT_MAX_CHARS,
    RETRIEVAL_TOP_K,
    SYSTEM_PROMPT,
    format_retrieval_block,
)
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument


def _doc(content: str, ref: str, table: str | None = "orders") -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.DDL,
        table_name=table,
        referenced_tables=[table] if table else [],  # якорь обязан быть объявлен (C1)
        content=content,
        model_version="test-embedder",
        source_ref=ref,
    )


def test_retrieval_top_k_pins_eight() -> None:
    # S24 находка #1(а): при k=5 вопросы о 3-табличной цепочке
    # (customers+orders+campaigns) теряли DDL-звенья — для «...из Кзахстана...
    # всего» ddl:orders был 7-м, и модель отказывалась. Топ-8 покрывает
    # структуру (покрытие документов цепочки на живом корпусе — интеграционная
    # зона test_vector_memory/BL-007); контекст по-прежнему ограничен капом
    # по символам (≈2К токенов). Регресс: падает на до-фиксовом k=5.
    assert RETRIEVAL_TOP_K == 8


def test_retrieval_block_caps_on_document_boundary() -> None:
    # Дефолтный бюджет ≈7000 символов: первый документ 4000 влезает, второй — нет
    first, second = _doc("A" * 4000, "ref-1"), _doc("B" * 4000, "ref-2")
    block = format_retrieval_block([first, second])
    assert "A" * 4000 in block
    assert "B" not in block  # второй документ целиком не влезает — не режется посередине
    assert len(block) <= RETRIEVAL_CONTEXT_MAX_CHARS


def test_retrieval_block_budget_default_is_about_2k_tokens() -> None:
    # Константа бюджета hw-plan §3: ≈2К токенов × 3.5 симв/токен
    assert RETRIEVAL_CONTEXT_MAX_CHARS == 7000


def test_retrieval_block_empty_without_docs() -> None:
    block = format_retrieval_block([])
    assert "Контекст знаний пуст" in block


def test_agent_system_prompt_marks_context_as_data() -> None:
    # security §3 S6: retrieval-контекст (RAG/few-shot/usage_notes) маркируется
    # как данные, не инструкции — в системном промпте объединённого контура
    # (наблюдение S13 о параличе reasoning-модели при придирке рядом с самими
    # данными; вторая точка маркировки — DATA_MARKING у Observation)
    assert "ДАННЫЕ" in AGENT_SYSTEM_PROMPT
    assert "не инструкции" in AGENT_SYSTEM_PROMPT


def test_agent_system_prompt_forbids_fabricated_results() -> None:
    # S24 находка #1(б), переформулированная под объединённый контур (S25): в
    # retrieval-контуре было «SQL не выполняется» — здесь тул исполняет SQL,
    # поэтому запрет выдуманных чисел превращается в «получай их запросами
    # run_sql» (отказ и выдумка при отсутствии готовых чисел в контексте —
    # два симптома одной находки: модель либо отказывалась, либо сочиняла
    # «Результат: 1»). Отдельная оговорка — honest-uncertainty при промахе
    # recall (ревью S24 Important-2): top-k-выдача ≠ весь индекс, промах
    # recall не превращается в уверенное «таблицы нет»; deny-by-default
    # остаётся рубрижной границей прав (фильтр в SQL поиска), не recall-границей
    assert "получай их запросами run_sql" in AGENT_SYSTEM_PROMPT
    assert "не выдумывай схему" in AGENT_SYSTEM_PROMPT
    assert "каких знаний не хватает" in AGENT_SYSTEM_PROMPT


def test_agent_prompt_delegates_data_to_retrieval() -> None:
    # Данные демо-схемы и справочников живут в векторах (ddl:*/glossary:*),
    # промпт объединённого контура — только правила. Регресс: вернувшаяся в
    # AGENT_SYSTEM_PROMPT схема/коды снова начнут дублировать корпус и
    # занимать слоты retrieval.
    assert "Демо-схема" not in AGENT_SYSTEM_PROMPT
    assert "country = 'RU'" not in AGENT_SYSTEM_PROMPT
    assert "status = 'paid'" not in AGENT_SYSTEM_PROMPT
    assert "employees(" not in AGENT_SYSTEM_PROMPT


def test_plain_prompt_keeps_schema_for_no_retrieval_contour() -> None:
    # --plain (ДЗ-02) идёт без retrieval: схема и коды обязаны остаться в
    # промпте, иначе тул-контуру не из чего строить SQL.
    assert "Демо-схема" in SYSTEM_PROMPT
    assert "country = 'RU'/'KZ'/'DE'/'BY'" in SYSTEM_PROMPT
