"""Генерация пары ключей JWT для сервиса auth (S53/feat-030, рулинг R5 ARCH-GATE).

Одна явная команда (`make auth-keys`), без автогенерации при старте сервиса:
ключи — операционный артефакт, а не побочный эффект запуска. Существующие файлы
не перезаписываются (защита от случайной смены ключа, ломающей выданные токены).

Пути по умолчанию — `.secrets/` (в `.gitignore`, правило «секреты вне git»).
Прод — Vault/секрет-стор (security.md §2.2); здесь — только локальный стенд.

Использование: `uv run python -m apps.generate_auth_keys [каталог]`
"""

import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

DEFAULT_DIR = Path(".secrets")
PRIVATE_KEY_FILE = "auth-jwt.pem"
PUBLIC_KEY_FILE = "auth-jwt.pub.pem"
# RS256: 2048 — минимальный размер для контура подписи (NIST); больше — медленнее
# подпись/проверка без выигрыша для демо-стенда.
KEY_SIZE = 2048
PUBLIC_EXPONENT = 65537


def main(argv: list[str]) -> int:
    target = Path(argv[1]) if len(argv) > 1 else DEFAULT_DIR
    private_path = target / PRIVATE_KEY_FILE
    public_path = target / PUBLIC_KEY_FILE
    existing = [path for path in (private_path, public_path) if path.exists()]
    if existing:
        print(f"ключи уже есть — не перезаписываю: {', '.join(str(p) for p in existing)}")
        return 1

    target.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=PUBLIC_EXPONENT, key_size=KEY_SIZE)
    private_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    # Права только владельцу (Unix); на Windows chmod — no-op.
    private_path.chmod(0o600)
    public_path.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    print(f"приватный ключ: {private_path}")
    print(f"публичный ключ: {public_path}")
    print("пути задаются в .env: AUTH_JWT_PRIVATE_KEY_PATH / AUTH_JWT_PUBLIC_KEY_PATH")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
