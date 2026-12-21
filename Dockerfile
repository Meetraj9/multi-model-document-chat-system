FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.13-slim-trixie AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
ARG PACKAGE
COPY pyproject.toml uv.lock ./
COPY packages/core/pyproject.toml packages/core/
COPY services/api/pyproject.toml services/api/
COPY services/worker/pyproject.toml services/worker/
RUN uv sync --frozen --no-dev --no-install-workspace --package ${PACKAGE}
COPY packages packages
COPY services services
RUN uv sync --locked --no-dev --no-editable --package ${PACKAGE}

FROM python:3.13-slim-trixie
RUN useradd --create-home --uid 1000 app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /home/app
USER app
