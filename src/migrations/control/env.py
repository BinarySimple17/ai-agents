"""env.py истории control plane (S11002, ADR-013).

script_location: `src/migrations/control`; version_table (`alembic_version_control`)
и DSN — из `alembic.ini`/окружения (`ALEMBIC_DSN` или `POSTGRES_DSN`).
"""

import sys
from pathlib import Path

for _path in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from migrations.alembic_env import run_migrations  # noqa: E402

run_migrations("control", "POSTGRES_DSN")
