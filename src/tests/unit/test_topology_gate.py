"""Гейт топологии в conftest (S86/R1): restartable без инфры, fail-closed явно.

Проверяем публичное поведение фикстуры на копии `conftest.py` в герметичном
temp-дереве: `.env` = split-карта, control-порт закрыт. Явный split (переменная
в окружении — check-topologies/CI/smoke) обязан падать; split из `.env` при
полном отсутствии инфры — skip (иначе `./init.sh` краснеет без Docker).
БД не нужна: обе ветки решаются до соединения (connect на порт 1).
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"
PROBE = """
def test_needs_postgres(postgres_available):
    assert postgres_available
"""

# Переменные, которые могли бы повлиять на фикстуру из окружения разработчика.
_STRIPPED = (
    "DB_TOPOLOGY",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "BUSINESS_POSTGRES_PORT",
    "PYTHONPATH",
)


def _run(tmp_path: Path, *, explicit: bool) -> subprocess.CompletedProcess[str]:
    tests = tmp_path / "src" / "tests"
    tests.mkdir(parents=True)
    shutil.copy(CONFTEST, tests / "conftest.py")
    (tests / "test_probe.py").write_text(PROBE, encoding="utf-8")
    (tmp_path / ".env").write_text(
        "DB_TOPOLOGY=split\nPOSTGRES_PORT=1\nBUSINESS_POSTGRES_PORT=5433\n",
        encoding="utf-8",
    )
    env = {key: value for key, value in os.environ.items() if key not in _STRIPPED}
    if explicit:
        env["DB_TOPOLOGY"] = "split"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(tests / "test_probe.py"),
        "-q",
        "-p",
        "no:cacheprovider",
    ]
    return subprocess.run(
        cmd,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_split_from_dotenv_without_infra_skips(tmp_path):
    """Инфры нет вовсе, split пришёл из `.env` — skip, не fail (restartable)."""
    result = _run(tmp_path, explicit=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 skipped" in result.stdout


def test_explicit_split_without_infra_fails(tmp_path):
    """Явный split-прогон при недоступном control-PG — FAIL (R6 S75)."""
    result = _run(tmp_path, explicit=True)
    assert result.returncode != 0
    assert "DB_TOPOLOGY=split" in result.stdout + result.stderr
