"""Адаптер `AuthProvider` — проверка JWT публичным ключом сервиса auth (S53/feat-030).

Production-проверка (BL-047 п.4): подпись, срок, `iss`, `aud`, обязательный `sub`.
Алгоритм берётся строго из конфигурации (`algorithms=[...]`) — не из заголовка
токена: атака `alg: none` и подмена алгоритма отклоняются (ловушка 1 плана).

Токен выпускает только сервис auth приватным ключом; гейтвей и `agent-api`
могут его лишь проверить (BL-047: «ни гейтвей, ни агент не могут выпускать
токены сами»). Адаптер получает строку токена — transport-детали (Bearer/cookie)
остаются в точке входа (рулинг R3 ARCH-GATE S53).
"""

from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization

from text_to_sql_agent.application.ports.auth_provider import AuthenticationError

# Обязательные claims: без них токен не identity (BL-047 п.4).
_REQUIRED_CLAIMS = ("exp", "iss", "aud", "sub")


class JwtAuthProvider:
    """`verify(token) → user_id`; любой дефект токена — `AuthenticationError`."""

    def __init__(
        self,
        public_key_pem: bytes,
        *,
        algorithm: str,
        issuer: str,
        audience: str,
    ) -> None:
        self._key = serialization.load_pem_public_key(public_key_pem)
        self._algorithm = algorithm
        self._issuer = issuer
        self._audience = audience

    @classmethod
    def from_public_key_file(
        cls,
        path: Path,
        *,
        algorithm: str,
        issuer: str,
        audience: str,
    ) -> "JwtAuthProvider":
        """Публичный ключ из файла; отсутствие/битый файл — отказ сборки."""
        try:
            pem = Path(path).read_bytes()
        except OSError as exc:
            raise ValueError(f"публичный ключ JWT не прочитан: {path}") from exc
        return cls(pem, algorithm=algorithm, issuer=issuer, audience=audience)

    def verify(self, token: str) -> str:
        """Проверить токен, вернуть `sub`; любая ошибка — `AuthenticationError`."""
        if not token or not token.strip():
            raise AuthenticationError("токен не передан — запрос отклонён (fail-closed)")
        try:
            payload = jwt.decode(
                token,
                self._key,
                algorithms=[self._algorithm],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": list(_REQUIRED_CLAIMS)},
            )
        except jwt.InvalidTokenError as exc:
            # Детали (срок/подпись/iss) не раскрываем: текст отказа одинаков.
            raise AuthenticationError("токен не проверен — запрос отклонён (fail-closed)") from exc
        user_id = payload.get("sub")
        if not isinstance(user_id, str) or not user_id.strip():
            raise AuthenticationError("токен без identity — запрос отклонён (fail-closed)")
        return user_id
