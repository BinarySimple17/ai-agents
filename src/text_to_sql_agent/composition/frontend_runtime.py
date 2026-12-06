"""Сборка сервиса frontend (S52/feat-029; canon-check R1/R3/R5; S54 — прокси снят).

Composition — единственное место сборки (AGENTS.md Boundaries): presentation
(`apps/frontend.py`) видит только этот объект и сторонние библиотеки. С S54
(ADR-012 v1.3 §3.6) серверного HTTP-клиента к agent-api нет: `/api/*` маршрутизирует
Envoy, identity — cookie `auth_token`, которую проверяет agent-api.

Сессия страницы (R3): cookie — непрозрачный случайный id, токен — только
в серверном хранилище в памяти с TTL. В режиме `auth` (S53) сессия создаётся
лениво на `/` при наличии identity (`auth_token`): в ней живут только настройки
отображения страницы (S58), токен не сохраняется — identity идёт cookie-пасс-тру.
`app.storage.user` не используется: второй механизм состояния потребовал бы
`storage_secret` (ADR-012 §3.6, ruling Q3 S58).

Fail-closed (R3): режим `dev` на не-loopback-хосте — отказ сборки; пустой
`AGENT_DEV_TOKENS` — вход невозможен, пользователя по умолчанию нет; режим
`auth` (S53) не откатывается в `dev`.
"""

from __future__ import annotations

import ipaddress
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_JSON,
    configure_logging,
    resolve_log_format,
)

LOGIN_MODE_DEV = "dev"
LOGIN_MODE_AUTH = "auth"

_LOOPBACK_NAMES = frozenset({"localhost"})


def is_loopback_host(host: str) -> bool:
    """Loopback ли bind-хост: dev-вход снаружи — запрещён (R3 fail-closed)."""
    normalized = host.strip().lower().strip("[]")
    if normalized in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class FrontendSession:
    """Серверная сессия: кто вошёл, каким токеном ходить и настройки страницы.

    `settings` — переключатели отображения живого прогона (S58): живут в
    серверной сессии, а не в localStorage, и переживают перезагрузку в пределах
    TTL. Токен в auth-режиме пустой: сессия создаётся только под настройки.
    """

    user_id: str
    token: str
    expires_at: float
    settings: dict[str, bool] = field(default_factory=dict)


class SessionStore:
    """Серверные сессии страницы: sid → сессия, TTL 8 ч (R3).

    В памяти процесса: один worker (R5). Перезапуск процесса = повторный вход —
    честное поведение для dev-режима и этапа без общего хранилища.
    """

    def __init__(
        self,
        ttl_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s = ttl_s
        self._clock = clock
        self._sessions: dict[str, FrontendSession] = {}

    def create(
        self,
        *,
        user_id: str,
        token: str,
        settings: dict[str, bool] | None = None,
    ) -> str:
        """Создать сессию и вернуть непрозрачный id для cookie."""
        self.sweep()
        sid = secrets.token_urlsafe(32)
        self._sessions[sid] = FrontendSession(
            user_id=user_id,
            token=token,
            expires_at=self._clock() + self._ttl_s,
            settings=dict(settings or {}),
        )
        return sid

    def get(self, sid: str | None) -> FrontendSession | None:
        if not sid:
            return None
        session = self._sessions.get(sid)
        if session is None:
            return None
        if session.expires_at <= self._clock():
            self._sessions.pop(sid, None)
            return None
        return session

    def settings_for(self, sid: str | None) -> dict[str, bool]:
        """Сохранённые переключатели страницы; истёкшая/чужая сессия — пусто."""
        session = self.get(sid)
        return dict(session.settings) if session is not None else {}

    def set_setting(self, sid: str | None, key: str, value: bool) -> None:
        """Запомнить один переключатель (набор ключей задаёт страница)."""
        session = self.get(sid)
        if session is not None:
            session.settings[key] = bool(value)

    def revoke(self, sid: str | None) -> None:
        if sid:
            self._sessions.pop(sid, None)

    def sweep(self) -> None:
        now = self._clock()
        expired = [sid for sid, s in self._sessions.items() if s.expires_at <= now]
        for sid in expired:
            self._sessions.pop(sid, None)


@dataclass(slots=True)
class FrontendRuntime:
    """Собранный процесс frontend: настройки и серверные сессии dev-режима."""

    settings: Settings
    sessions: SessionStore

    @classmethod
    def build(cls, settings: Settings | None = None) -> FrontendRuntime:
        settings = settings or load_settings()
        if settings.frontend_login_mode == LOGIN_MODE_DEV and not is_loopback_host(
            settings.frontend_host
        ):
            raise ValueError(
                "frontend_login_mode=dev допустим только на loopback-хосте "
                f"(получено {settings.frontend_host!r}): dev-вход не публикуется наружу (R3)"
            )
        if settings.frontend_login_mode == LOGIN_MODE_AUTH and settings.auth_provider == "dev":
            # Иначе каждый запрос получил бы 401 на agent-api: пользователь вошёл
            # через auth, а проверка осталась на dev-токенах (S53, контракт R3).
            raise ValueError(
                "frontend_login_mode=auth требует auth_provider=jwt: "
                "cookie сервиса auth проверяется подписью, не dev-токенами"
            )
        # Логи сервиса — структурный JSON в stdout (observability §2.2, S68):
        # `auto` у долгоживущего процесса резолвится в json; явный console — уважаем.
        # Вызывается после fail-closed проверок: отказ сборки не трогает logging.
        configure_logging(resolve_log_format(settings.log_format, default=LOG_FORMAT_JSON))
        return cls(
            settings=settings,
            sessions=SessionStore(ttl_s=settings.frontend_session_ttl_s),
        )

    @classmethod
    def from_parts(
        cls,
        settings: Settings,
        *,
        sessions: SessionStore | None = None,
    ) -> FrontendRuntime:
        """Тестовая сборка: сессии с часами без инфры (прецедент S50)."""
        return cls(
            settings=settings,
            sessions=sessions or SessionStore(ttl_s=settings.frontend_session_ttl_s),
        )

    # --- вход (R3) ---

    @property
    def login_mode(self) -> str:
        return self.settings.frontend_login_mode

    @property
    def dev_users(self) -> list[str]:
        """Пользователи dev-входа: имена из AGENT_DEV_TOKENS, без пользователя по умолчанию."""
        return sorted(self.settings.dev_token_map)

    def create_dev_session(self, user_id: str) -> str | None:
        """Dev-вход: только в режиме `dev`; неизвестный пользователь — отказ (None)."""
        if self.login_mode != LOGIN_MODE_DEV:
            return None
        token = self.settings.dev_token_map.get(user_id)
        if token is None:
            return None
        return self.sessions.create(user_id=user_id, token=token)

    def identity_token(self, *, session_id: str | None, auth_cookie: str | None) -> str | None:
        """Токен для Bearer в agent-api по режиму входа (R3).

        dev — токен из серверной сессии; auth — cookie `auth_token` пасс-тру
        (подпись проверит agent-api; S53).
        """
        if self.login_mode == LOGIN_MODE_AUTH:
            if auth_cookie is None:
                return None
            return auth_cookie.strip() or None
        session = self.sessions.get(session_id)
        return session.token if session is not None else None

    def session_user(self, session_id: str | None) -> str | None:
        session = self.sessions.get(session_id)
        return session.user_id if session is not None else None

    def revoke_session(self, session_id: str | None) -> None:
        self.sessions.revoke(session_id)
