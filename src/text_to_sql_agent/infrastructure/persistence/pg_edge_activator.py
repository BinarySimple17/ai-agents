"""Активация ребра `draft → active` под ролью `registry_writer` (S84/BL-067 3.2).

DB-гейт — `ctrl_0007_edge_ci_activation` (ADR-013 §4a.10): SECURITY DEFINER
функция `agent_activate_edge(edge_id)` под владельцем таблицы читает `ci_report`
(у `registry_writer` SELECT на реестр нет — only INSERT/UPDATE по control
baseline), проверяет условие активации и переводит строку в `active` в одной
транзакции. Клиент передаёт **только** `edge_id`: отчёт не принимается
аргументом, поэтому подмена проверяемых данных через CLI невозможна.

Ошибки разделены по смыслу (оператору — код, не SQL-текст): отказ гейта —
`EdgeActivationRefused` (exit 1), сбой канала/роли — `EdgeActivationError`
(exit 2). Причина исключения БД не пересказывается целиком: только код после
стабильного префикса из domain (текст может содержать детали схемы).
"""

from __future__ import annotations

import psycopg
from psycopg import sql as pgsql

from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.domain.edge_ci import (
    ACTIVATION_REFUSED_PREFIX,
    CODE_GUARD_REFUSED,
    GUARD_REFUSED_PREFIX,
    REGISTRY_WRITER_ROLE,
)

_ACTIVATE_SQL = "SELECT agent_activate_edge(%s)"
_ROLE_SQL = "SELECT current_user"
# Ожидание строковой блокировки `SELECT … FOR UPDATE` внутри функции: зависшая
# owner-транзакция по тому же edge_id не должна вешать операторскую команду
# (connect_timeout покрывает только соединение) — прецедент записи отчёта S83.
_LOCK_TIMEOUT_MS = 5_000


class EdgeActivationError(RuntimeError):
    """Сбой канала активации (соединение, роль, исполнение) — безопасный текст."""


class EdgeActivationRoleError(EdgeActivationError):
    """Канал активации работает не под ролью `registry_writer` (R3)."""


class EdgeActivationRefused(EdgeActivationError):
    """DB-гейт отказал в активации: `code` — машинная причина, не текст БД."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"активация отклонена: {code}")


def _refusal_code(message: str) -> str:
    """Код причины из текста `RAISE` гейта; неизвестный формат — `guard_refused`."""
    message = message.strip().splitlines()[0] if message.strip() else ""
    for prefix in (ACTIVATION_REFUSED_PREFIX, GUARD_REFUSED_PREFIX):
        if message.startswith(prefix):
            token = message[len(prefix) :].strip()
            # Машинный код — латиница/цифры/подчёркивание; человеческий текст
            # (W5/W7) наружу как код не отдаём — для оператора есть guard_refused.
            if token and all(char.isascii() and (char.isalnum() or char in "_") for char in token):
                return token
            return CODE_GUARD_REFUSED
    return CODE_GUARD_REFUSED


class PgEdgeActivator:
    """Вызов `agent_activate_edge` каналом владельца реестра (одна транзакция)."""

    def __init__(self, dsn: str, *, connect_timeout_s: float = CONNECT_TIMEOUT_S) -> None:
        self._dsn = dsn
        self._connect_timeout_s = connect_timeout_s

    def activate(self, edge_id: str) -> dict[str, object]:
        """Активировать ребро; возврат — запись функции (edge_id/version/reviewed_at)."""
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                # Роль сверяется по факту соединения: DSN мог быть подменён после
                # валидатора Settings (та же дисциплина, что у проб S83/R3).
                row = conn.execute(_ROLE_SQL).fetchone()
                role = str(row[0]) if row else ""
                if role != REGISTRY_WRITER_ROLE:
                    raise EdgeActivationRoleError(
                        f"канал активации работает под ролью {role!r}, а не "
                        f"{REGISTRY_WRITER_ROLE!r} — проверьте REGISTRY_WRITER_DSN"
                    )
                conn.execute(
                    pgsql.SQL("SET LOCAL lock_timeout = {}").format(
                        pgsql.Literal(f"{_LOCK_TIMEOUT_MS}ms")
                    )
                )
                record = conn.execute(_ACTIVATE_SQL, (edge_id,)).fetchone()
        except psycopg.errors.RaiseException as exc:
            # Только primary-текст: `str(exc)` дописывает CONTEXT с строкой тела
            # функции — разбор кода причины должен видеть сам RAISE.
            raise EdgeActivationRefused(
                _refusal_code(exc.diag.message_primary or str(exc))
            ) from None
        except psycopg.Error as exc:
            raise EdgeActivationError(f"канал активации недоступен ({type(exc).__name__})") from exc
        if record is None or not isinstance(record[0], dict):
            raise EdgeActivationError("функция активации не вернула запись ребра")
        return dict(record[0])
