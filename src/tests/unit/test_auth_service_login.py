"""Юнит-тесты логики входа `AuthService` (S53/feat-030; I-4 ревью).

Ветки, которые HTTP-тесты подменяют стабом: неверный пароль, неизвестное имя
(тот же путь argon2 — без тайминг-оракула), отключённый пользователь; плюс
сквозная связка «выданный токен проверяется ключом из опубликованного JWKS»
(I-5 ревью). БД не нужна: `_load` подменяется, хэш — реальный argon2.
"""

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from text_to_sql_agent.infrastructure.auth.jwt_auth import JwtAuthProvider
from text_to_sql_agent.infrastructure.auth.service import AuthService

_ISSUER = "text-to-sql-auth"
_AUDIENCE = "agent-api"
_ALGORITHM = "RS256"
_KID = "auth-1"


def _service() -> AuthService:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return AuthService(
        dsn="postgresql://unused:pw@127.0.0.1:1/none",
        private_key_pem=private_pem,
        kid=_KID,
        issuer=_ISSUER,
        audience=_AUDIENCE,
        algorithm=_ALGORITHM,
        token_ttl_s=60,
    )


def _stored_hash(service: AuthService, password: str) -> str:
    return service._hasher.hash(password)  # noqa: SLF001 — тест логики входа


def test_wrong_password_returns_none(monkeypatch) -> None:
    service = _service()
    stored = _stored_hash(service, "right-password")
    monkeypatch.setattr(service, "_load", lambda user_id: (stored, True))
    assert service.authenticate("u_analyst", "wrong-password") is None


def test_unknown_user_runs_the_same_hash_path(monkeypatch) -> None:
    """Ловушка 3 плана: для несуществующего имени argon2 всё равно вызывается."""
    from argon2 import PasswordHasher

    service = _service()
    monkeypatch.setattr(service, "_load", lambda user_id: None)
    seen: list[str] = []
    original_verify = PasswordHasher.verify

    def spy(self: PasswordHasher, hashed: str, password: str) -> bool:
        seen.append(hashed)
        return original_verify(self, hashed, password)

    # Патч класса: verify у PasswordHasher — read-only атрибут экземпляра.
    monkeypatch.setattr(PasswordHasher, "verify", spy)
    assert service.authenticate("u_nobody", "any-password") is None
    assert seen == [service._timing_hash]  # noqa: SLF001


def test_inactive_user_returns_none(monkeypatch) -> None:
    service = _service()
    stored = _stored_hash(service, "right-password")
    monkeypatch.setattr(service, "_load", lambda user_id: (stored, False))
    assert service.authenticate("u_analyst", "right-password") is None


def test_issued_token_verifies_with_published_jwks(monkeypatch) -> None:
    service = _service()
    stored = _stored_hash(service, "right-password")
    monkeypatch.setattr(service, "_load", lambda user_id: (stored, True))

    token = service.authenticate("u_analyst", "right-password")
    assert token is not None

    public_key = RSAAlgorithm.from_jwk(service.jwks()["keys"][0])
    public_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    provider = JwtAuthProvider(public_pem, algorithm=_ALGORITHM, issuer=_ISSUER, audience=_AUDIENCE)
    assert provider.verify(token) == "u_analyst"
