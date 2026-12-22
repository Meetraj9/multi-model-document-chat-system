FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.13-slim-trixie AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
ARG PACKAGE
COPY pyproject.toml uv.lock ./
COPY packages/core/pyproject.toml packages/core/
COPY services/ai/pyproject.toml services/ai/
COPY services/api/pyproject.toml services/api/
COPY services/embedding/pyproject.toml services/embedding/
COPY services/mcp/pyproject.toml services/mcp/
COPY services/worker/pyproject.toml services/worker/
RUN uv sync --frozen --no-default-groups --no-install-workspace --package ${PACKAGE}
COPY packages packages
COPY services services
RUN uv sync --locked --no-default-groups --no-editable --package ${PACKAGE}

FROM python:3.13-slim-trixie AS service
RUN useradd --create-home --uid 1000 app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /home/app
USER app

FROM service AS worker
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers MODEL_DIR=/opt/models HF_HUB_DISABLE_TELEMETRY=1
# The browser lays out HTML documents. Its installer needs libatomic1.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && install --directory --owner app /opt/models
USER app

FROM service AS embedding
USER root
ENV EMBEDDING_MODEL_DIR=/opt/models HF_HUB_DISABLE_TELEMETRY=1
RUN install --directory --owner app /opt/models
USER app
