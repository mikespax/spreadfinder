FROM python:3.12.11-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

RUN groupadd --system --gid 10001 spreadfinder \
    && useradd --system --uid 10001 --gid spreadfinder --home /app spreadfinder \
    && python -m pip install --no-cache-dir "uv==0.8.14"

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY migrations ./migrations
COPY strategies ./strategies
COPY fixtures ./fixtures
COPY alembic.ini ./
RUN uv sync --frozen --no-dev \
    && chown -R spreadfinder:spreadfinder /app

USER 10001:10001
ENTRYPOINT ["/app/.venv/bin/spreadfinder"]
CMD ["config-check"]
