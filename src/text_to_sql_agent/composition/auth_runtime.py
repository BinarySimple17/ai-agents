"""Сборка процесса auth (S53/feat-030; рулинг R8 ARCH-GATE).

Settings → `AuthService` (проверка пароля, выдача JWT, JWKS, сид демо) + лимиты
входа. Здесь только инъекция зависимостей: цепочка `apps → composition →
infrastructure` (import-linter), `apps/auth_service.py` знает лишь этот класс.

Лимиты — два независимых экземпляра `UserRateLimiter` (R4): сначала по адресу
(отсекает перебор по многим именам), затем по логину. Бакет `/ask` из S51 не
делится: это другой процесс и другая квота.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from text_to_sql_agent.application.ports.admin import (
    AdminLastAdminError,
    AdminUnavailableError,
    AdminUser,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.frontend_runtime import is_loopback_host
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.auth.admin_service import AuthAdminService
from text_to_sql_agent.infrastructure.auth.jwt_auth import JwtAuthProvider
from text_to_sql_agent.infrastructure.auth.service import AuthService
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_JSON,
    configure_logging,
)
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory

_LOGGER = logging.getLogger("agent.events")

LOGIN_SUCCESS_REDIRECT = "/"
LOGIN_FAILED_REDIRECT = "/login?error=invalid"
# Потолок бакетов по логину: имя приходит из недоверенной формы, поэтому словарь
# ограничен и вытесняет старейшие ключи (I-3 ревью S53). 10 000 — с запасом выше
# реального числа демо/пользователей и ниже заметной по памяти величины.
LOGIN_BUCKET_CAPACITY = 10_000


@dataclass(frozen=True, slots=True)
class LoginResult:
    """Итог входа: токен | лимит (retry_after_s) | обычный отказ (оба None)."""

    token: str | None = None
    retry_after_s: int | None = None


@dataclass(slots=True)
class AuthRuntime:
    """Собранный процесс auth: настройки, сервис входа, два бакета попыток."""

    settings: Settings
    service: AuthService
    ip_limiter: UserRateLimiter
    login_limiter: UserRateLimiter
    # Админ-контур (S11026): проверка admin-JWT, членство и методы пользователей.
    provider: Any = None
    directory: Any = None
    admin_service: Any = None

    @classmethod
    def build(cls, settings: Settings | None = None) -> AuthRuntime:
        settings = settings or load_settings()
        if not is_loopback_host(settings.auth_host) and not settings.service_bind_private_net:
            raise ValueError(
                "сервис auth слушает только loopback "
                f"(получено {settings.auth_host!r}): наружу — только Envoy (S54); "
                "не-loopback допустим лишь флагом SERVICE_BIND_PRIVATE_NET=true "
                "внутри internal-сети compose (порт не публикуется)"
            )
        if not settings.auth_owner_password.get_secret_value():
            raise ValueError(
                "AUTH_OWNER_PASSWORD не задан — сервис auth не стартует "
                "(пароль роли — только из .env, S00 правило 4)"
            )
        private_key_path = settings.auth_jwt_private_key_path
        if private_key_path is None:
            raise ValueError(
                "AUTH_JWT_PRIVATE_KEY_PATH не задан — сервис auth не стартует "
                "(ключи создаются `make auth-keys`, R5 ARCH-GATE S53)"
            )
        try:
            private_key = Path(private_key_path).read_bytes()
        except OSError as exc:
            raise ValueError(f"приватный ключ JWT не прочитан: {private_key_path}") from exc
        public_key_path = settings.auth_jwt_public_key_path
        if public_key_path is None:
            raise ValueError(
                "AUTH_JWT_PUBLIC_KEY_PATH не задан — сервис auth не стартует "
                "(проверка admin-JWT публичным ключом; ключи создаются `make auth-keys`)"
            )
        provider = JwtAuthProvider.from_public_key_file(
            Path(public_key_path),
            algorithm=settings.auth_jwt_algorithm,
            issuer=settings.auth_jwt_issuer,
            audience=settings.auth_jwt_audience,
        )
        directory = PgAdminDirectory(settings.auth_owner_dsn)
        admin_service = AuthAdminService(dsn=settings.auth_owner_dsn)

        # Логи сервиса — тот же структурный JSON (observability §2.2).
        configure_logging(LOG_FORMAT_JSON)
        service = AuthService(
            dsn=settings.auth_owner_dsn,
            private_key_pem=private_key,
            kid=settings.auth_jwt_kid,
            issuer=settings.auth_jwt_issuer,
            audience=settings.auth_jwt_audience,
            algorithm=settings.auth_jwt_algorithm,
            token_ttl_s=settings.auth_token_ttl_s,
        )
        runtime = cls(
            settings=settings,
            service=service,
            ip_limiter=UserRateLimiter(per_minute=settings.auth_login_rate_per_min_ip),
            login_limiter=UserRateLimiter(
                per_minute=settings.auth_login_rate_per_min_login,
                max_buckets=LOGIN_BUCKET_CAPACITY,
            ),
            provider=provider,
            directory=directory,
            admin_service=admin_service,
        )
        service.seed_demo_users(settings.auth_demo_map)
        return runtime

    # --- шов для apps (без импорта infrastructure) ---

    def login(self, *, user_id: str, password: str, client_ip: str) -> LoginResult:
        """Попытка входа: сначала лимит по адресу, затем по логину (R4)."""
        retry_after = self.ip_limiter.acquire(client_ip)
        if retry_after is None:
            retry_after = self.login_limiter.acquire(user_id)
        if retry_after is not None:
            return LoginResult(retry_after_s=retry_after)
        return LoginResult(token=self.service.authenticate(user_id, password))

    def jwks(self) -> dict[str, Any]:
        return self.service.jwks()

    # --- админ-контур (S11026, ADR-015 v1.1) ---

    def verify(self, token: str) -> str:
        if self.provider is None:
            raise AuthenticationError("проверка токена недоступна — запрос отклонён")
        return self.provider.verify(token)

    def admin_is_admin(self, user_id: str) -> bool:
        if self.directory is None:
            raise AdminUnavailableError("админ-контур auth не собран")
        return self.directory.is_admin(user_id)

    def record_event(self, event: str, fields: dict[str, Any]) -> None:
        level = logging.INFO if event == "admin.mutation" else logging.WARNING
        _LOGGER.log(level, "auth event", extra={"event": event, "fields": fields})

    def _require_admin_service(self) -> Any:
        if self.admin_service is None:
            raise AdminUnavailableError("сервис админ-пользователей не собран")
        return self.admin_service

    def admin_list_users(self) -> list[AdminUser]:
        return self._require_admin_service().list_users()

    def admin_create_user(self, *, actor_user_id: str, user_id: str, password: str) -> AdminUser:
        return self._require_admin_service().create_user(
            actor_user_id=actor_user_id, user_id=user_id, password=password
        )

    def admin_set_password(self, *, actor_user_id: str, user_id: str, password: str) -> None:
        self._require_admin_service().set_password(
            actor_user_id=actor_user_id, user_id=user_id, password=password
        )

    def admin_set_active(self, *, actor_user_id: str, user_id: str, active: bool) -> AdminUser:
        return self._require_admin_service().set_active(
            actor_user_id=actor_user_id, user_id=user_id, active=active
        )


__all__ = [
    "LOGIN_BUCKET_CAPACITY",
    "LOGIN_FAILED_REDIRECT",
    "LOGIN_SUCCESS_REDIRECT",
    "AdminLastAdminError",
    "AuthRuntime",
    "LoginResult",
]
