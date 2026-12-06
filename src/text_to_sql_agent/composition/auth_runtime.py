"""Сборка процесса auth (S53/feat-030; рулинг R8 ARCH-GATE).

Settings → `AuthService` (проверка пароля, выдача JWT, JWKS, сид демо) + лимиты
входа. Здесь только инъекция зависимостей: цепочка `apps → composition →
infrastructure` (import-linter), `apps/auth_service.py` знает лишь этот класс.

Лимиты — два независимых экземпляра `UserRateLimiter` (R4): сначала по адресу
(отсекает перебор по многим именам), затем по логину. Бакет `/ask` из S51 не
делится: это другой процесс и другая квота.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from text_to_sql_agent.composition.frontend_runtime import is_loopback_host
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.auth.service import AuthService
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_JSON,
    configure_logging,
)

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
        if not settings.auth_owner_dsn.get_secret_value().strip():
            raise ValueError(
                "AUTH_OWNER_DSN не задан — сервис auth не стартует "
                "(DSN роли-владельца схемы auth — только из .env, S00 правило 4)"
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

        # Логи сервиса — тот же структурный JSON (observability §2.2).
        configure_logging(LOG_FORMAT_JSON)
        service = AuthService(
            dsn=settings.auth_owner_dsn.get_secret_value(),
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
