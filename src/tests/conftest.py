"""Общие fixtures тестов.

Правило из канона S00 (правило 7): тесты с PostgreSQL/Valkey скипаются с
понятной причиной, если инфра не поднята, — `./init.sh` остаётся зелёным
без Docker. Здесь только проверка TCP-доступности; тестовое чтение env —
допустимо (ограничение «env только через Settings» — для бизнес-кода).

.env подгружается в os.environ (setdefault — реальное окружение приоритетно):
пароли ролей и DSN'ы нужны integration-тестам (feat-002/013), Settings появится
в feat-003 (S03) — тогда чтение env в тестах переедет на неё.
"""

import os
import socket
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv() -> dict[str, str]:
    """`.env` → os.environ (setdefault); `DB_TOPOLOGY` не протекает в окружение.

    Топология из файла хранится отдельно: подпроцессы (регресс skip-гварда,
    тест-гейт) не должны принимать значение `.env` за ЯВНЫЙ запрос топологии.
    """
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return {}
    topology_from_file: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key == "DB_TOPOLOGY":
            topology_from_file[key] = value
            continue
        os.environ.setdefault(key, value)
    return topology_from_file


# Cutover S86/R1: строгий режим (недоступная БД = FAIL) — только при ЯВНОМ
# запросе топологии (переменная в окружении процесса до загрузки `.env`:
# check-topologies.sh, CI, smoke). Значение из `.env` — дефолт разработчика:
# без поднятой инфры он должен давать skip, иначе `./init.sh` краснеет без Docker
# (AGENTS.md, S86 Task 2). half-stand (control есть, business нет) — всегда FAIL.
_EXPLICIT_TOPOLOGY = os.environ.get("DB_TOPOLOGY")

_DOTENV_TOPOLOGY = _load_dotenv().get("DB_TOPOLOGY")

# Дефолт приложения после cutover (Settings.db_topology == "split").
_DEFAULT_TOPOLOGY = "split"


def _reachable(host: str, port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        try:
            sock.connect((host, port))
        except OSError:
            return False
    return True


def _topology() -> str:
    """Топология теста (S75, cutover S86): env > `.env` > split."""
    value = os.getenv("DB_TOPOLOGY") or _DOTENV_TOPOLOGY or _DEFAULT_TOPOLOGY
    return value.strip().lower()


def _topology_explicit() -> bool:
    """Топология запрошена явно (гейт/CI/smoke), а не пришла из `.env`."""
    return bool((_EXPLICIT_TOPOLOGY or "").strip())


@pytest.fixture(scope="session")
def topology() -> str:
    return _topology()


@pytest.fixture(scope="session")
def postgres_available(topology) -> bool:
    """Проба обеих БД (S75; S86/R1): control 5432 и, в split, business 5433.

    Инфры нет вовсе (control недоступен) — skip с причиной (canon S00-7,
    restartable `./init.sh`). Явный split-прогон (check-topologies/CI/smoke) при
    недоступном control — FAIL, не skip. Половина стенда (control есть, business
    нет) — FAIL всегда: зелёный прогон на половине маскировал бы регрессию
    (риск 3 плана §6).
    """
    host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    control_port = int(os.getenv("POSTGRES_PORT", "5432"))
    if not _reachable(host, control_port):
        if topology == "split" and _topology_explicit():
            pytest.fail(
                f"DB_TOPOLOGY=split: control-PG недоступен на {host}:{control_port} — "
                "поднимите стенд: make infra-split-up"
            )
        hint = (
            "make infra-split-up"
            if topology == "split"
            else "ENV_FILE=.env.single make infra-up (co-located профиль)"
        )
        pytest.skip(f"PostgreSQL недоступен на {host}:{control_port} — поднимите: {hint}")
    if topology == "split":
        business_port = int(os.getenv("BUSINESS_POSTGRES_PORT", "5433"))
        if not _reachable(host, business_port):
            pytest.fail(
                f"DB_TOPOLOGY=split: business-PG недоступен на {host}:{business_port} — "
                "поднимите стенд: make infra-split-up (молчаливый skip запрещён, R6)"
            )
    return True


@pytest.fixture(scope="session")
def valkey_available() -> bool:
    host = os.getenv("VALKEY_HOST", "127.0.0.1")
    port = int(os.getenv("VALKEY_PORT", "6379"))
    if not _reachable(host, port):
        pytest.skip(f"Valkey недоступен на {host}:{port} — поднимите инфраструктуру: make infra-up")
    return True


@pytest.fixture(scope="session")
def neo4j_available() -> bool:
    uri = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
    port = int(uri.rsplit(":", 1)[1]) if ":" in uri else 7687
    if not _reachable("127.0.0.1", port):
        pytest.skip(f"Neo4j недоступен на {uri} — поднимите инфраструктуру: make infra-up")
    return True
