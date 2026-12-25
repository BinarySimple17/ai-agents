# Единая сборка трёх сервисов контура входа (S54/feat-031): frontend, auth,
# agent-api. Отличаются только `command` в docker-compose (профиль gateway).
#
# База зафиксирована точным тегом (правило 10 S00): uv 0.11.24 + Python 3.13
# (Debian trixie-slim). Linux-колёса берутся из uv.lock (`--frozen`) — сборка
# воспроизводима; зависимости ставятся до COPY src, чтобы слой кэшировался.
FROM ghcr.io/astral-sh/uv:0.11.24-python3.13-trixie-slim

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Зависимости — отдельным слоем (кэш переживает правки исходников).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
# Кураторские источники знаний для refresh-job (index_knowledge читает
# docs/glossary.md и docs/few_shot.md; остальные docs в образ не входят — S11031).
COPY docs/glossary.md docs/few_shot.md ./docs/
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:${PATH}"

# По умолчанию — agent-api; compose переопределяет command для frontend/auth.
CMD ["python", "-m", "apps.agent_api"]
