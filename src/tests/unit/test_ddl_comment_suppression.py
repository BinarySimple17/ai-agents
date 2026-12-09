"""Unit-тесты политики подавления source-комментариев (S90/BL-101).

Проверяют рендер: подавляется ровно помеченный комментарий (адрес + sha256),
кураторские описания не подавляются, guard `check_declared_references` остаётся
fail-closed по умолчанию.
"""

import pytest

from text_to_sql_agent.infrastructure.memory.knowledge_sources import (
    DdlRenderStats,
    check_declared_references,
    comment_sha256,
    snapshot_ddl_documents,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceTable,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    SourceDescription,
    SourceSnapshot,
    SourceSuppression,
)


def _snapshot(
    *,
    comment: str | None = None,
    column_comment: str | None = None,
    descriptions: tuple[SourceDescription, ...] = (),
    suppressions: tuple[SourceSuppression, ...] = (),
) -> SourceSnapshot:
    table = SourceTable(
        name="orders",
        comment=comment,
        columns=(
            SourceColumn(
                name="status",
                ordinal_position=1,
                data_type="text",
                is_nullable=False,
                column_default=None,
                comment=column_comment,
            ),
        ),
        constraints=(),
    )
    return SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=1,
        revision="v2:" + "0" * 64,
        tables=(table,),
        descriptions=descriptions,
        suppressions=suppressions,
    )


def _ddl(snapshot: SourceSnapshot, stats: DdlRenderStats) -> str:
    (doc,) = snapshot_ddl_documents(
        snapshot,
        model_version="m",
        business_tables=("orders",),
        stats=stats,
    )
    return doc.content


def test_table_comment_is_suppressed_by_exact_digest() -> None:
    text = "Связь с bonuses подтверждена"
    suppression = SourceSuppression(
        table_name="orders",
        column_name=None,
        kind="table_comment",
        content_sha256=comment_sha256(text),
    )
    stats = DdlRenderStats()
    content = _ddl(_snapshot(comment=text, suppressions=(suppression,)), stats)
    assert "Связь с bonuses" not in content
    assert stats.suppressed == 1


def test_column_comment_is_suppressed_independently() -> None:
    table_text = "Комментарий таблицы"
    column_text = "см. bonuses"
    suppressions = (
        SourceSuppression(
            table_name="orders",
            column_name="status",
            kind="column_comment",
            content_sha256=comment_sha256(column_text),
        ),
    )
    stats = DdlRenderStats()
    content = _ddl(
        _snapshot(comment=table_text, column_comment=column_text, suppressions=suppressions),
        stats,
    )
    assert table_text in content
    assert column_text not in content
    assert stats.suppressed == 1


def test_changed_comment_text_keeps_fail_closed_guard() -> None:
    suppression = SourceSuppression(
        table_name="orders",
        column_name=None,
        kind="table_comment",
        content_sha256=comment_sha256("старый текст"),
    )
    stats = DdlRenderStats()
    content = _ddl(_snapshot(comment="теперь см. bonuses", suppressions=(suppression,)), stats)
    assert "теперь см. bonuses" in content
    assert stats.suppressed == 0
    (doc,) = snapshot_ddl_documents(
        _snapshot(comment="теперь см. bonuses", suppressions=(suppression,)),
        model_version="m",
        business_tables=("orders",),
    )
    with pytest.raises(ValueError, match="bonuses"):
        check_declared_references([doc], business_tables=("orders", "bonuses"))


def test_curator_description_is_not_suppressible() -> None:
    text = "Комментарий источника"
    descriptions = (
        SourceDescription(table_name="orders", column_name=None, description="Описание куратора"),
    )
    suppression = SourceSuppression(
        table_name="orders",
        column_name=None,
        kind="table_comment",
        content_sha256=comment_sha256(text),
    )
    stats = DdlRenderStats()
    content = _ddl(
        _snapshot(comment=text, descriptions=descriptions, suppressions=(suppression,)),
        stats,
    )
    assert "Описание куратора" in content
    assert text not in content
    assert stats.suppressed == 1


def test_suppression_makes_indexing_pass_for_foreign_table_mention() -> None:
    text = "см. таблицу bonuses"
    snapshot = _snapshot(
        comment=text,
        suppressions=(
            SourceSuppression(
                table_name="orders",
                column_name=None,
                kind="table_comment",
                content_sha256=comment_sha256(text),
            ),
        ),
    )
    (doc,) = snapshot_ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    check_declared_references([doc], business_tables=("orders", "bonuses"))
