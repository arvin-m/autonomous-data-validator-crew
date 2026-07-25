FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY src ./src
COPY README.md ./
COPY alembic.ini ./
COPY alembic ./alembic
RUN uv sync --frozen

ENV PATH="/app/.venv/bin:$PATH"
