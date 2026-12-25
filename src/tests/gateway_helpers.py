"""Общие хелперы живых тестов двери Envoy (BL-124, S11032).

Скип-условия, адрес двери и docker-compose-вызовы — в одном месте, чтобы
`test_gateway.py` и `test_admin_e2e.py` не расходились по таймаутам/тексту skip.
"""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COOKIE_NAME = os.getenv("AUTH_COOKIE_NAME", "auth_token")


def reachable(host: str, port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        try:
            sock.connect((host, port))
        except OSError:
            return False
    return True


def require_gateway_url() -> str:
    host = os.getenv("GATEWAY_HOST", "127.0.0.1")
    port = int(os.getenv("GATEWAY_PORT", "8088"))
    if not reachable(host, port):
        pytest.skip(f"дверь недоступна на {host}:{port} — make infra-gateway-up")
    return f"http://{host}:{port}"


def compose(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def compose_output(*args: str, timeout: int = 120) -> str:
    result = compose(*args, timeout=timeout)
    return (result.stdout or "") + (result.stderr or "")
