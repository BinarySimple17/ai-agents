"""Юнит-тесты `JwtAuthProvider` (S53/feat-030, feat-030: адаптер проверки).

Критерий BL-047 п.4: чужой ключ, истёкший срок, чужие `iss`/`aud`, `alg: none`
и иной алгоритм — отказ (`AuthenticationError`, fail-closed). Алгоритм берётся
только из настроек — заголовок токена его не подменяет.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.infrastructure.auth.jwt_auth import JwtAuthProvider

_ISSUER = "text-to-sql-auth"
_AUDIENCE = "agent-api"
_ALGORITHM = "RS256"
_USER = "u_analyst"


def _keypair() -> tuple[rsa.RSAPrivateKey, bytes]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_key, public_pem


def _provider(public_pem: bytes | None = None) -> JwtAuthProvider:
    _, default_pem = _keypair()
    return JwtAuthProvider(
        public_pem or default_pem,
        algorithm=_ALGORITHM,
        issuer=_ISSUER,
        audience=_AUDIENCE,
    )


def _claims(**overrides: object) -> dict[str, object]:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "sub": _USER,
        "iss": _ISSUER,
        "aud": _AUDIENCE,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    claims.update(overrides)
    return claims


def _token(private_key: rsa.RSAPrivateKey, **overrides: object) -> str:
    return jwt.encode(_claims(**overrides), private_key, algorithm=_ALGORITHM)


@pytest.fixture()
def keypair() -> tuple[rsa.RSAPrivateKey, bytes]:
    return _keypair()


@pytest.fixture()
def private_key(keypair: tuple[rsa.RSAPrivateKey, bytes]) -> rsa.RSAPrivateKey:
    return keypair[0]


@pytest.fixture()
def provider(keypair: tuple[rsa.RSAPrivateKey, bytes]) -> JwtAuthProvider:
    _, public_pem = keypair
    return JwtAuthProvider(public_pem, algorithm=_ALGORITHM, issuer=_ISSUER, audience=_AUDIENCE)


def test_valid_token_returns_subject(provider, private_key) -> None:
    assert provider.verify(_token(private_key)) == _USER


def test_empty_token_is_rejected(provider) -> None:
    for token in ("", "   "):
        with pytest.raises(AuthenticationError):
            provider.verify(token)


def test_foreign_key_is_rejected(provider) -> None:
    other_key, _ = _keypair()
    with pytest.raises(AuthenticationError):
        provider.verify(_token(other_key))


def test_expired_token_is_rejected(provider, private_key) -> None:
    past = datetime.now(UTC) - timedelta(hours=2)
    token = _token(private_key, exp=past, iat=past - timedelta(hours=1))
    with pytest.raises(AuthenticationError):
        provider.verify(token)


def test_wrong_issuer_is_rejected(provider, private_key) -> None:
    with pytest.raises(AuthenticationError):
        provider.verify(_token(private_key, iss="evil-issuer"))


def test_wrong_audience_is_rejected(provider, private_key) -> None:
    with pytest.raises(AuthenticationError):
        provider.verify(_token(private_key, aud="other-service"))


def test_missing_required_claims_are_rejected(provider, private_key) -> None:
    for claim in ("sub", "iss", "aud", "exp"):
        claims = _claims()
        claims.pop(claim)
        token = jwt.encode(claims, private_key, algorithm=_ALGORITHM)
        with pytest.raises(AuthenticationError):
            provider.verify(token)


def test_alg_none_is_rejected(provider, private_key) -> None:
    # Подпись отсутствует вовсе: доверие к alg из токена — классическая дыра.
    token = jwt.encode(_claims(), None, algorithm="none")
    with pytest.raises(AuthenticationError):
        provider.verify(token)


def test_other_algorithm_is_rejected(provider, private_key) -> None:
    token = jwt.encode(_claims(), "shared-secret", algorithm="HS256")
    with pytest.raises(AuthenticationError):
        provider.verify(token)


def test_public_key_file_missing_is_a_build_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="публичный ключ"):
        JwtAuthProvider.from_public_key_file(
            tmp_path / "absent.pem",
            algorithm=_ALGORITHM,
            issuer=_ISSUER,
            audience=_AUDIENCE,
        )
