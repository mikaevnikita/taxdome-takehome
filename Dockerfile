# Firm Payments. Python is pinned by the base image (CLAUDE.md rule 5, PROJECT.md Approved stack).
# Targets:
#   runtime - the service (no dev tools), started by Uvicorn
#   dev     - runtime deps + dev tools (pytest, ruff, mypy, ...); the repository is bind-mounted
#   load    - runtime deps + Locust, for the load-test topology
FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONPATH=/app/src

RUN pip install "uv==0.13.12"

WORKDIR /app
COPY pyproject.toml uv.lock ./


FROM base AS runtime
RUN uv sync --locked --no-default-groups
COPY src ./src
COPY migrations ./migrations
COPY scripts ./scripts
RUN useradd --system --no-create-home --uid 10001 service
USER service
EXPOSE 8000
CMD ["uvicorn", "--factory", "firm_payments.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]


FROM base AS dev
RUN uv sync --locked
# The repository is bind-mounted at /app by docker-compose.yml; these copies make the image
# usable on its own as well.
COPY . .


FROM base AS load
RUN uv sync --locked --no-default-groups --group load
COPY loadtests ./loadtests
