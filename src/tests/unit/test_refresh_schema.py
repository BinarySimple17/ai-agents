"""Unit-тесты операторской цепочки refresh-schema и подсказки ingest (S11014).

Проверяются без эмбеддера: Makefile объявляет `.NOTPARALLEL` и цель
`refresh-schema: ingest-schema index-knowledge sync-graph` без рекурсивного
`$(MAKE)` (Windows), а CLI ingest печатает подсказку о следующем шаге.
"""

from __future__ import annotations

from pathlib import Path

from apps import ingest_schema as cli
from text_to_sql_agent.composition.schema_ingest import IngestReport

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_makefile_refresh_schema_is_serial_phony_and_ordered() -> None:
    makefile = (_REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert ".NOTPARALLEL:" in makefile
    phony = next(line for line in makefile.splitlines() if line.startswith(".PHONY:"))
    assert "refresh-schema" in phony.split()
    assert "refresh-schema: ingest-schema index-knowledge sync-graph" in makefile


def test_ingest_cli_prints_next_step_hint(monkeypatch, capsys) -> None:
    report = IngestReport(
        source_key="pg",
        schema_name="public",
        revision_hash="a" * 64,
        tables_count=7,
        columns_count=31,
        changed=True,
    )
    monkeypatch.setattr(cli, "ingest_schema_snapshot", lambda: report)

    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "revision_hash=" in output
    assert "make refresh-schema" in output
    assert cli._NEXT_STEP_HINT in output
