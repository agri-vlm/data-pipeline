# Builder installs locked dependencies with uv; runtime gets the venv and starts the app through uv, as locally.
FROM python:3.12-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
# --locked fails the build when uv.lock is stale; the cache mount reuses downloads across builds.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim-bookworm AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /usr/local/bin/uv
RUN useradd --create-home --uid 1000 app
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY pyproject.toml uv.lock ./
COPY src ./src
COPY configs ./configs
# The builder already synced the venv, so uv run must not sync again at start-up.
ENV UV_NO_SYNC=1 UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
USER app
# Mount data/ at run time; it is never baked into the image.
EXPOSE 8000
CMD ["uv", "run", "uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
