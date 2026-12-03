"""Сборка сервиса frontend (S52/feat-029; canon-check R1/R3/R5).

Composition — единственное место сборки (AGENTS.md Boundaries): presentation
(`apps/frontend.py`) видит только этот объект и сторонние библиотеки; HTTP-клиент
upstream — адаптер в `infrastructure/agent_api/`. Protocol стыка живёт здесь (R1):
у `application/` нет потребителя этого шва, а тестовый шов — `from_parts` с фейком
(прецедент `AppRuntime.from_parts`, S50).

Сессия страницы (R3): cookie — непрозрачный случайный id, токен — только в
серверном хранилище в памяти с TTL. Подписи cookie не нужно: угадать id нельзя,
а украденный id живёт не дольше TTL. В браузере токена нет вовсе.

Fail-closed (R3): режим `dev` на не-loopback-хосте — отказ сборки; пустой
`AGENT_DEV_TOKENS` — вход невозможен, пользователя по умолчанию нет; режим
`auth` (S53) не откатывается в `dev`.
"""

from __future__ import annotations

import ipaddress
import secrets
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

import httpx

from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.agent_api.client import HttpAgentApiClient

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


class AgentApiStream(Protocol):
    """Открытый поток upstream: код/заголовки известны до чтения тела (R4)."""

    status_code: int
    headers: Mapping[str, str]

    def aiter_raw(self) -> AsyncIterator[bytes]: ...

    async def aclose(self) -> None: ...


class AgentApiClient(Protocol):
    """Стык frontend → agent-api (реализация — адаптер `infrastructure/`)."""

    async def open_ask(self, question: str, *, token: str) -> AgentApiStream: ...

    async def open_resume(self, thread_id: str, answer: str, *, token: str) -> AgentApiStream: ...

    async def aclose(self) -> None: ...


class AgentApiUnavailable(RuntimeError):
    """Upstream не открылся (connect/timeout): прокси отдаёт 502 без деталей.

    Обрыв уже открытого потока — другая ситуация: он обрабатывается в релее
    (`apps/frontend.py`), статус ответа к этому моменту уже отправлен.
    """


@dataclass(frozen=True, slots=True)
class FrontendSession:
    """Серверная сессия: кто вошёл и каким токеном ходить в agent-api."""

    user_id: str
    token: str
    expires_at: float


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

    def create(self, *, user_id: str, token: str) -> str:
        """Создать сессию и вернуть непрозрачный id для cookie."""
        self.sweep()
        sid = secrets.token_urlsafe(32)
        self._sessions[sid] = FrontendSession(
            user_id=user_id,
            token=token,
            expires_at=self._clock() + self._ttl_s,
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
    """Собранный процесс frontend: настройки, клиент upstream, серверные сессии."""

    settings: Settings
    client: AgentApiClient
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
        return cls(
            settings=settings,
            client=HttpAgentApiClient(
                settings.agent_api_base_url,
                heartbeat_s=settings.api_sse_heartbeat_s,
            ),
            sessions=SessionStore(ttl_s=settings.frontend_session_ttl_s),
        )

    @classmethod
    def from_parts(
        cls,
        settings: Settings,
        client: AgentApiClient,
        *,
        sessions: SessionStore | None = None,
    ) -> FrontendRuntime:
        """Тестовая сборка: фейк upstream и часы без инфры (прецедент S50)."""
        return cls(
            settings=settings,
            client=client,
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
            return auth_cookie.strip() or None
        session = self.sessions.get(session_id)
        return session.token if session is not None else None

    def session_user(self, session_id: str | None) -> str | None:
        session = self.sessions.get(session_id)
        return session.user_id if session is not None else None

    def revoke_session(self, session_id: str | None) -> None:
        self.sessions.revoke(session_id)

    # --- прокси upstream (R4) ---

    async def open_ask(self, question: str, *, token: str) -> AgentApiStream:
        try:
            return await self.client.open_ask(question, token=token)
        except httpx.HTTPError as exc:
            raise AgentApiUnavailable(type(exc).__name__) from exc

    async def open_resume(self, thread_id: str, answer: str, *, token: str) -> AgentApiStream:
        try:
            return await self.client.open_resume(thread_id, answer, token=token)
        except httpx.HTTPError as exc:
            raise AgentApiUnavailable(type(exc).__name__) from exc

    async def aclose(self) -> None:
        await self.client.aclose()
