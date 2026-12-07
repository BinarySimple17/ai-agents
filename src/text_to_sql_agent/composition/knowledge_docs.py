"""Фабрика документов знаний для офлайн-индексатора (S30 Task 2, canon-check F1/F5).

Сборка канонических документов (ADR-003 §4) и шумового корпуса живёт в composition:
`apps` не импортирует `infrastructure` напрямую (контракт import-linter «apps ->
infrastructure НАПРЯМУЮ», находка F1 ARCH-GATE S30 — аудит 2026-11-23 её не видел),
а сборка зависимостей и их источников — только здесь (AGENTS.md «Composition —
единственное место сборки»).

S80/BL-067 2.5: DDL-доки строятся из текущего снимка каталога источника
(`agent_source_*`, control plane), а не из файла миграции — на внешнем источнике
файла нет. Список таблиц — реестр `agent_data_sources` через `declared_scopes`
(других читателей реестра в этой функции нет); нет снимка — явная ошибка с
подсказкой `make ingest-source-catalog`, fallback снят (R5/R6 ARCH-GATE S80).
"""

from pathlib import Path

from text_to_sql_agent.application.ports.permission_store import DEFAULT_DS_ID
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.composition.container import Container
from text_to_sql_agent.composition.source_catalog import declared_scopes
from text_to_sql_agent.infrastructure.memory.knowledge_sources import (
    check_declared_references,
    markdown_documents,
    relationship_documents,
    snapshot_ddl_documents,
)
from text_to_sql_agent.infrastructure.memory.noise_corpus import generate_noise_corpus
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    PgSourceSnapshotReader,
    SourceSnapshotEmptyError,
    SourceSnapshotMissingError,
    SourceSnapshotReadError,
)

# Корень репо: composition/ на уровень глубже, чем apps/ (parents[3] против parents[2] — F5)
_REPO_ROOT = Path(__file__).resolve().parents[3]
_GLOSSARY_MD = _REPO_ROOT / "docs" / "glossary.md"
_FEWSHOT_MD = _REPO_ROOT / "docs" / "few_shot.md"


def build_documents(container: Container) -> list[KnowledgeDocument]:
    """Канонические документы (ADR-003 §4) + шумовой корпус (S26, D-026).

    Порядок — кураторские знания первыми, шум после (Task 4): неймспейсы одной
    replace-коллекции; шум участвует в ранжировании, в промпт не попадает.
    DDL — из текущего снимка; пост-условие R6: число DDL-доков = числу таблиц
    реестра («0 документов, всё ок» недостижимо).
    """
    model_version = container.settings.embedding_model
    service_dsn = container.settings.postgres_dsn.get_secret_value()
    scopes = declared_scopes(container.permission_store, container.settings)
    reader = PgSourceSnapshotReader(service_dsn)
    docs: list[KnowledgeDocument] = []
    business_tables = tuple(sorted({table for scope in scopes for table in scope.tables}))
    for scope in scopes:
        snapshot = reader.read_current(DEFAULT_DS_ID, scope.schema_name, scope.tables)
        scope_docs = snapshot_ddl_documents(
            snapshot, model_version=model_version, business_tables=sorted(scope.tables)
        )
        if {doc.table_name for doc in scope_docs} != set(scope.tables):
            raise SourceSnapshotEmptyError(
                f"снимок {snapshot.snapshot_id}: DDL-доков не совпадает с числом таблиц "
                f"реестра схемы {scope.schema_name!r} — дефект стыка (R6)"
            )
        docs += scope_docs
    docs += relationship_documents(service_dsn, model_version=model_version)
    docs += markdown_documents(
        _GLOSSARY_MD,
        doc_kind=DocKind.GLOSSARY,
        model_version=model_version,
        business_tables=business_tables,
    )
    docs += markdown_documents(
        _FEWSHOT_MD,
        doc_kind=DocKind.FEW_SHOT,
        model_version=model_version,
        business_tables=business_tables,
    )
    docs += generate_noise_corpus(business_tables, model_version=model_version)
    # guard прав (C1): содержимое ⊆ объявленные таблицы — универсален, шум
    # объявляет таблицы по упоминаниям (ruling N2 ARCH-GATE S26)
    check_declared_references(docs, business_tables=business_tables)
    return docs


# Ре-экспорт для точки входа (F1 S30): apps ловит ошибки снимка и печатает
# понятное сообщение вместо traceback, не импортируя infrastructure напрямую.
__all__ = [
    "SourceSnapshotEmptyError",
    "SourceSnapshotMissingError",
    "SourceSnapshotReadError",
    "build_documents",
]
