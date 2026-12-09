"""Инициализация/эволюция схемы: две истории Alembic (S73/BL-067 1.3).

Единая механика `make infra-migrate` (через `scripts/migrate.sh`):

- **legacy-том** (есть `alembic_version` на terminal-ревизии 0001–0015 и нет
  таблиц версий новых историй) → ``stamp`` baseline каждой истории без DDL;
- **свежий/частично-сконвертированный том** → ``upgrade head`` обеих историй
  в порядке control → business;
- повторный запуск — no-op (Alembic идемпотентен по таблице версий).

Рулинги ARCH-GATE S73: R4 — ``stamp`` только при ``version_num ==
s55_0015_eval_views`` (отставший legacy-том иначе был бы помечен head без
объектов 0006–0015); каждая история обрабатывается независимо (сбой между
двумя stamp не уводит в «already exists»); ``stamp`` — по ID baseline, не по
head (будущие ревизии идут обычным ``upgrade``), затем ``upgrade head``.
Решение о шагах — чистая функция ``plan_steps`` (unit-тест), исполнение
отделено. R5 — догон отставшего тома: ``make infra-migrate-legacy``.

DSN: явный аргумент (тесты) → ``ALEMBIC_DSN`` →
``POSTGRES_DSN``. В лог DSN и пароли не попадают.

``DB_TOPOLOGY=split`` — отказ (S75/R5): эта механика применяет обе истории к
ОДНОМУ DSN; в split плоскости живут на разных инстансах, вход —
``scripts/migrate-split.sh``. Иначе business-история молча легла бы на control-PG.
S86/R4: плоскость определяется и по фактической карте DSN (``POSTGRES_DSN`` vs
``AGENT_RO_DSN``) — при отсутствии переменной молчаливое co-located-применение
в split-карте запрещено, иначе fail-open зависел бы от env-дефолта.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

REPO_ROOT = Path(__file__).resolve().parents[2]
# Дефолтный порт endpoint-ключа (ADR-013 §4a.1). Копия `config.settings.DEFAULT_POSTGRES_PORT`:
# контракт слоёв (S30) запрещает apps импортировать config напрямую — менять вместе.
_DEFAULT_POSTGRES_PORT = 5432
# Дублирует _DSN_ENV_VARS в src/migrations/alembic_env.py: apps не импортирует
# migrations (namespace-пакет без собственного API; смысл контракта — направление
# зависимости), а migrations не должен зависеть от apps. Порядок источников и
# текст ошибки синхронизированы вручную — менять оба места (review M-6); равенство
# пинит unit-тест `test_dsn_env_vars_match_alembic_env` (BL-095(5)).
_DSN_ENV_VARS = ("ALEMBIC_DSN", "POSTGRES_DSN")

# Terminal-ревизия замороженной legacy-цепочки (alembic-legacy.ini, R5).
LEGACY_VERSION_TABLE = "alembic_version"
LEGACY_REVISION = "s55_0015_eval_views"

STAMP_OPERATION = "stamp"
UPGRADE_OPERATION = "upgrade"


@dataclass(frozen=True)
class History:
    """История Alembic: имя для логов и её ini-конфиг (version_table — в ini)."""

    name: str
    config_file: str


@dataclass(frozen=True)
class Step:
    """Один шаг плана: какую историю и каким действием двигать."""

    history: str
    operation: str


HISTORIES = (
    History("control", "alembic.ini"),
    History("business", "alembic-business.ini"),
)


class LegacyRevisionMismatch(RuntimeError):
    """Legacy-том не на terminal-ревизии — stamp запрещён (fail-closed, R4)."""

    def __init__(self, revision: str | None) -> None:
        super().__init__(revision)
        self.revision = revision


class SplitTopologyMismatch(RuntimeError):
    """``DB_TOPOLOGY=split``: единый вход двух историй на один DSN запрещён (S75/R5)."""


def _config(history: History, dsn: str | None = None) -> Config:
    config = Config(str(REPO_ROOT / history.config_file))
    if dsn is not None:
        # ConfigParser интерполирует %: percent-encoded пароли экранируются.
        config.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))
    return config


def version_table(history: History) -> str:
    """Имя таблицы версий — из ini (ruling R1: единственный источник)."""
    table = _config(history).get_main_option("version_table")
    if not table:
        raise RuntimeError(f"{history.config_file}: не задан [alembic] version_table")
    return table


def resolve_dsn(explicit: str | None = None) -> str:
    dsn = explicit
    if not dsn:
        for env_var in _DSN_ENV_VARS:
            dsn = os.environ.get(env_var)
            if dsn:
                break
    if not dsn:
        raise RuntimeError(
            "DSN не задан — нужен ALEMBIC_DSN или POSTGRES_DSN (скопируйте "
            ".env.example в .env; fail-fast: секретов-дефолтов в коде нет — S00 правило 4)."
        )
    return dsn


def dsn_map_is_split() -> bool:
    """Плоскость по карте DSN (S86/R4): data-канал на другом endpoint'е, чем control.

    Источник истины — значения, а не переменная топологии: без ``DB_TOPOLOGY``
    (дефолт split) co-located-механика не должна молча применить business-историю
    на control-PG. Порт входит в ключ (ADR-013 §4a.1), как в Settings.
    """
    control = os.environ.get("POSTGRES_DSN", "").strip()
    data = os.environ.get("AGENT_RO_DSN", "").strip()
    if not control or not data:
        return False

    def endpoint(raw: str) -> tuple[str, int, str]:
        parts = urlsplit(raw)
        port = parts.port or _DEFAULT_POSTGRES_PORT
        return (parts.hostname or "", port, parts.path.lstrip("/"))

    return endpoint(control) != endpoint(data)


def plan_steps(legacy_revision: str | None, present: Mapping[str, bool]) -> list[Step]:
    """Чистое решение «stamp или upgrade» по состоянию тома (ruling R4).

    ``legacy_revision`` — содержимое legacy ``alembic_version`` (None — таблицы
    нет); ``present`` — есть ли у истории своя таблица версий.
    """
    if legacy_revision is not None and legacy_revision != LEGACY_REVISION:
        raise LegacyRevisionMismatch(legacy_revision)

    steps: list[Step] = []
    for history in HISTORIES:
        # Каждая история — независимо: недоделанный stamp другой истории не
        # уводит эту в upgrade (иначе «already exists» на живой схеме).
        if legacy_revision is not None and not present[history.name]:
            steps.append(Step(history.name, STAMP_OPERATION))
        steps.append(Step(history.name, UPGRADE_OPERATION))
    return steps


def _relation_exists(conn: psycopg.Connection, table: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",)).fetchone()
    return bool(row and row[0])


def probe_schema(dsn: str) -> tuple[bool, str | None, dict[str, bool]]:
    """Состояние тома: есть ли legacy-маркер, его ревизия, таблицы версий историй."""
    with psycopg.connect(dsn) as conn:
        legacy_present = _relation_exists(conn, LEGACY_VERSION_TABLE)
        legacy_revision: str | None = None
        if legacy_present:
            # Имя таблицы — константа, не пользовательский ввод (SQL-инъекции нет).
            row = conn.execute(f"SELECT version_num FROM {LEGACY_VERSION_TABLE}").fetchone()
            legacy_revision = row[0] if row else None
        present = {
            history.name: _relation_exists(conn, version_table(history)) for history in HISTORIES
        }
    return legacy_present, legacy_revision, present


def _baseline_revision(config: Config) -> str:
    """ID baseline-ревизии истории (stamp по ID, не по head — ruling R4)."""
    bases = ScriptDirectory.from_config(config).get_bases()
    if len(bases) != 1:
        raise RuntimeError(
            f"Ожидалась одна baseline-ревизия истории, найдено: {sorted(bases)} — "
            "stamp неоднозначен (S73 ruling R4)."
        )
    return bases[0]


def apply_steps(steps: list[Step], dsn: str) -> None:
    configs = {history.name: _config(history, dsn) for history in HISTORIES}
    for step in steps:
        config = configs[step.history]
        if step.operation == STAMP_OPERATION:
            baseline = _baseline_revision(config)
            print(f"[migrate] {step.history}: stamp {baseline} (DSN не печатается)")
            command.stamp(config, baseline)
        else:
            print(f"[migrate] {step.history}: upgrade head")
            command.upgrade(config, "head")


def migrate(dsn: str | None = None) -> None:
    """Привести схему к head обеих историй (stamp legacy-тома или upgrade)."""
    # R5 S75 + R4 S86: явный split — отказ; split-карта окружения без переменной —
    # тоже отказ, но только для штатного входа (dsn=None). Явный DSN (тесты,
    # скретч-базы) — намерение вызывающего, карта окружения его не отменяет.
    if os.environ.get("DB_TOPOLOGY", "").strip().lower() == "split":
        raise SplitTopologyMismatch
    if dsn is None and dsn_map_is_split():
        raise SplitTopologyMismatch
    resolved = resolve_dsn(dsn)
    legacy_present, legacy_revision, present = probe_schema(resolved)
    if legacy_present and legacy_revision is None:
        # Пустая таблица версий — неоднозначный маркер: не «свежий том» и не
        # известная ревизия; DDL поверх возможных объектов дал бы «already exists».
        raise LegacyRevisionMismatch(None)
    steps = plan_steps(legacy_revision, present)
    if legacy_revision is not None:
        print(f"[migrate] legacy-том: alembic_version = {legacy_revision}")
    for step in steps:
        print(f"[migrate] план: {step.history} → {step.operation}")
    apply_steps(steps, resolved)


def main() -> int:
    try:
        migrate()
    except SplitTopologyMismatch:
        print(
            "[migrate] ОТКАЗ: split-топология (DB_TOPOLOGY=split или split-карта DSN) — "
            "обе истории нельзя на один DSN. Используйте make infra-split-migrate "
            "(scripts/migrate-split.sh).",
            file=sys.stderr,
        )
        return 2
    except LegacyRevisionMismatch as exc:
        if exc.revision is None:
            detail = "таблица alembic_version пуста (неоднозначный legacy-маркер)"
            # BL-095(7): подсказка «догон» верна только для пустого тома — при живых
            # объектах 0001–0015 legacy-upgrade упадёт на CREATE TABLE.
            hint = (
                "Догон legacy-цепочкой (make infra-migrate-legacy) — только на пустом "
                "томе; при живых объектах 0001–0015 восстановите ревизию stamp'ом "
                "по фактической схеме."
            )
        else:
            detail = (
                f"legacy alembic_version = {exc.revision!r}, ожидается {LEGACY_REVISION!r} — "
                "stamp пометил бы head без объектов 0006–0015"
            )
            hint = "Догон: make infra-migrate-legacy, затем make infra-migrate."
        print(f"[migrate] ОТКАЗ: {detail}. {hint}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
