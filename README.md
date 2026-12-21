# Multi Model Document Chat System

Upload complex documents (prose, tables, charts, scans) and ask questions about them. Every claim in an answer links to the exact page and region that supports it.

- [Original requirements](docs/requirements.md)
- [Product and engineering spec](docs/SPEC.md)
- [Build plan](docs/PLAN.md)
- [Architecture and trade-offs](ARCHITECTURE.md)

## Run it

Requires Docker with at least 3 GB of memory and about 10 GB of free disk. The first start downloads the parsing models (about 600 MB).

```sh
cp .env.example .env
docker compose up --build
```

The API is at http://localhost:8000, with its documentation at `/docs`. Until sign-in is added, requests identify the user with an `X-User-Id` header. Do not expose it beyond your own machine.

## Develop

Requires [uv](https://docs.astral.sh/uv/).

```sh
docker compose up -d --wait postgres redis storage
uv sync
uv run docling-tools models download --output-dir data/models layout tableformer rapidocr
PLAYWRIGHT_BROWSERS_PATH=data/browsers uv run playwright install --only-shell chromium
uv run python -m docchat_core.migrate
uv run uvicorn --factory docchat_api.main:create_app
export PLAYWRIGHT_BROWSERS_PATH=data/browsers
uv run taskiq worker docchat_worker.main:broker --workers 1 --max-async-tasks 1    # in a second terminal

uv run ruff check && uv run mypy && uv run pytest
```

Integration tests need the API and worker running.
