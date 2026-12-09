"""env.py истории business plane (S73/BL-067 1.3, ADR-013 §4a.2).

script_location: `src/migrations/business`; version_table
(`alembic_version_business`) и DSN — из `alembic-business.ini` / окружения,
общая механика — `migrations.alembic_env`.
"""

import sys
from pathlib import Path

for _path in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from migrations.alembic_env import run_migrations  # noqa: E402

run_migrations()
