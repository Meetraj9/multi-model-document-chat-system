# Multi Model Document Chat System

Upload complex documents (prose, tables, charts, scans) and ask questions about them. Every claim in an answer links to the exact page and region that supports it.

- [Original requirements](docs/requirements.md)
- [Product and engineering spec](docs/SPEC.md)
- [Build plan](docs/PLAN.md)
- [Architecture and trade-offs](ARCHITECTURE.md)

## Run it

Requires Docker with at least 6 GB of memory and about 10 GB of free disk. The first start downloads the parsing models (about 600 MB) and the embedding model (about 570 MB).

```sh
cp .env.example .env
docker compose up --build
```

The API is at http://localhost:8000, with its documentation at `/docs`. Until sign-in is added, requests identify the user with an `X-User-Id` header. Do not expose it beyond your own machine.

## Develop

Requires [uv](https://docs.astral.sh/uv/).

```sh
docker compose up -d --wait postgres redis storage qdrant
uv sync
uv run docling-tools models download --output-dir data/models layout tableformer rapidocr
PLAYWRIGHT_BROWSERS_PATH=data/browsers uv run playwright install --only-shell chromium
uv run python -m docchat_core.migrate

# Each in its own terminal. The first start of the embedding service downloads its model.
uv run uvicorn --factory docchat_embedding.main:create_app --port 58001
uv run uvicorn --factory docchat_api.main:create_app
PLAYWRIGHT_BROWSERS_PATH=data/browsers uv run taskiq worker docchat_worker.main:broker --workers 1 --max-async-tasks 1

uv run ruff check && uv run mypy && uv run pytest
```

Integration tests need the API, worker and embedding service running.

To measure search quality, put the files listed in [evals/retrieval/documents.json](evals/retrieval/documents.json) into one folder and run `uv run python evals/retrieval/run.py FOLDER`. The questions and their expected pages are in the same place. [evals/answers/questions.json](evals/answers/questions.json) adds questions that need several years of reports, with their expected answers.
