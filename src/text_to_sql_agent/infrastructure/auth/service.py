"""Логика сервиса auth (S53/feat-030; рулинг R8 ARCH-GATE).

Один класс рядом с верификатором: проверка пароля (argon2id), выдача RS256-JWT,
публикация JWKS и идемпотентный сид демо-пользователей. Хэши не выходят за
пределы модуля — `application`/`domain` паролей не видят (ADR-005: агент не
прикасается к паролям).

Хранение — схема `auth` под ролью `auth_owner` (миграция 0014); у агентных
ролей грантов нет. Секреты — только из `Settings`/`.env` (S00 правило 4).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from cryptography.hazmat.primitives import serialization
from jwt.algorithms import RSAAlgorithm

# Аудит-событие входа (observability §2): только имя, без пароля и хэша.
EVENT_LOGIN_FAILED = "login_failed"

_TABLE = "auth.auth_users"
# Bounded connect: зависшая БД не держит threadpool запроса ~130 s (прецедент
# trace-писателя S49); вход честно откажет раньше.
_CONNECT_TIMEOUT_S = 2
# Тот же путь argon2 для несуществующего логина: время ответа не выдаёт наличие
# пользователя (ловушка 3 плана S53). Это фиксированная строка, не пароль.
_TIMING_EQUALIZER_SECRET = "timing-equalizer-not-a-password"

_LOGGER = logging.getLogger("agent.events")


class AuthService:
    """Проверка пары логин/пароль и выдача подписанного токена."""

    def __init__(
        self,
        *,
        dsn: str,
        private_key_pem: bytes,
        kid: str,
        issuer: str,
        audience: str,
        algorithm: str,
        token_ttl_s: int,
    ) -> None:
        self._dsn = dsn
        self._private_key = private_key_pem
        self._kid = kid
        self._issuer = issuer
        self._audience = audience
        self._algorithm = algorithm
        self._token_ttl_s = token_ttl_s
        self._hasher = PasswordHasher()
        self._timing_hash = self._hasher.hash(_TIMING_EQUALIZER_SECRET)
        self._jwks = self._build_jwks()

    # --- выдача токена ---

    def authenticate(self, user_id: str, password: str) -> str | None:
        """Верная пара активного пользователя → JWT; иначе `None` (одинаковый отказ)."""
        row = self._load(user_id)
        stored_hash = row[0] if row is not None else self._timing_hash
        try:
            verified = self._hasher.verify(stored_hash, password)
        except VerificationError:
            verified = False
        active = row is not None and bool(row[1])
        if not verified or not active:
            self._audit_login_failed(user_id)
            return None
        return self._issue(user_id)

    def jwks(self) -> dict[str, Any]:
        """Публичный ключ в формате JWKS (RFC 7517) для agent-api и Envoy."""
        return self._jwks

    # --- сид демо-пользователей ---

    def seed_demo_users(self, passwords: Mapping[str, str]) -> None:
        """Идемпотентный сид: новые — INSERT, существующие хэши не перезаписываются.

        Сбой БД — предупреждение, не падение сервиса: liveness auth не зависит
        от готовности сида, вход честно откажет при недоступной базе.
        """
        if not passwords:
            return
        try:
            with (
                psycopg.connect(self._dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn,
                conn.cursor() as cur,
            ):
                cur.execute(f"SELECT user_id FROM {_TABLE}")
                existing = {str(row[0]) for row in cur.fetchall()}
                for user_id, password in passwords.items():
                    if user_id in existing or not password:
                        continue
                    cur.execute(
                        f"INSERT INTO {_TABLE} (user_id, password_hash) VALUES (%s, %s) "
                        "ON CONFLICT (user_id) DO NOTHING",
                        (user_id, self._hasher.hash(password)),
                    )
        except psycopg.Error as exc:
            _LOGGER.warning("auth: сид демо-пользователей не выполнен (%s)", type(exc).__name__)

    # --- внутреннее ---

    def _load(self, user_id: str) -> tuple[str, bool] | None:
        with (
            psycopg.connect(self._dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn,
            conn.cursor() as cur,
        ):
            cur.execute(
                f"SELECT password_hash, is_active FROM {_TABLE} WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return str(row[0]), bool(row[1])

    def _issue(self, user_id: str) -> str:
        now = datetime.now(UTC)
        payload: dict[str, Any] = {
            "sub": user_id,
            "iss": self._issuer,
            "aud": self._audience,
            "iat": now,
            "exp": now + timedelta(seconds=self._token_ttl_s),
        }
        return jwt.encode(
            payload,
            self._private_key,
            algorithm=self._algorithm,
            headers={"kid": self._kid},
        )

    def _build_jwks(self) -> dict[str, Any]:
        private_key = serialization.load_pem_private_key(self._private_key, password=None)
        jwk = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
        jwk.update({"kid": self._kid, "use": "sig", "alg": self._algorithm})
        return {"keys": [jwk]}

    @staticmethod
    def _audit_login_failed(user_id: str) -> None:
        # JSON-форматтер (S18) вынесет поля верхним уровнем; пароль сюда не попадает.
        _LOGGER.warning(
            "вход отклонён",
            extra={"event": EVENT_LOGIN_FAILED, "fields": {"user_id": user_id}},
        )
