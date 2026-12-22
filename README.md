# Multi Model Document Chat System

Upload complex documents (prose, tables, charts, scans) and ask questions about them. Every claim in an answer links to the exact page and region that supports it.

- [Original requirements](docs/requirements.md)
- [Product and engineering spec](docs/SPEC.md)
- [Build plan](docs/PLAN.md)
- [Architecture and trade-offs](ARCHITECTURE.md)

## Run it

Requires Docker with at least 6 GB of memory and about 10 GB of free disk. The first start downloads the parsing models (about 600 MB) and the embedding model (about 570 MB).

```sh
cp .env.example .env    # then set OPENAI_API_KEY
docker compose up --build
```

Answers use an OpenAI model: each question, and the text and table rows found for it, are sent to OpenAI. The worker also sends the text of each document's first pages, to read its details. Figures, poorly scanned text and doubtful tables are listed as issues, and crops of them are sent only when you ask for them to be read; the cost is shown before you confirm and recorded after. Everything else runs on your machine. The rate limits in `.env` are low by default; raise them to those of your account. On a machine with more cores, raise `PARSER_PROCESSES` in `.env`, with 2 GB of `WORKER_MEMORY` for each.

Open http://localhost:58000 and sign in. Accounts are created in Keycloak's admin console (Users, then Add user, then Credentials). To reach the application from another device, point a tunnel or proxy at port 58000, set `SITE_URL` to its address and import the realm again (see section 14 of the architecture).

The API is at http://localhost:8000, with its documentation at `/docs`. MLflow shows how each answer was made at http://localhost:55000.

Every API request needs a Keycloak access token (`Authorization: Bearer ...`); the web application adds it for signed-in users. Keycloak runs the `docchat` realm from [keycloak/docchat-realm.json](keycloak/docchat-realm.json). Its admin console, at http://localhost:58080, signs in as `admin` with `KEYCLOAK_ADMIN_PASSWORD`. Users signing in through the browser get the `user` role; give `admin` to see usage. Scripts can sign in as the `docchat-evaluation` client:

```sh
curl -s http://localhost:58080/realms/docchat/protocol/openid-connect/token \
  -d grant_type=client_credentials -d client_id=docchat-evaluation \
  -d client_secret="$KEYCLOAK_EVALUATION_SECRET" | jq -r .access_token
```

The MCP server is at http://localhost:58003/mcp. It accepts only tokens issued for it, which the `ai` service obtains for each question.

## Develop

Requires [uv](https://docs.astral.sh/uv/).

```sh
docker compose up -d --wait postgres redis storage qdrant mlflow keycloak
uv sync
uv run docling-tools models download --output-dir data/models layout tableformer rapidocr
PLAYWRIGHT_BROWSERS_PATH=data/browsers uv run playwright install --only-shell chromium
uv run python -m docchat_core.migrate

# Each in its own terminal. The first start of the embedding service downloads its model.
uv run uvicorn --factory docchat_embedding.main:create_app --port 58001
uv run uvicorn --factory docchat_mcp.main:create_app --port 58003
uv run uvicorn --factory docchat_ai.main:create_app --port 58002
uv run uvicorn --factory docchat_api.main:create_app
PLAYWRIGHT_BROWSERS_PATH=data/browsers uv run taskiq worker docchat_worker.main:broker --workers 1 --max-async-tasks 1

uv run ruff check && uv run mypy && uv run pytest
```

Integration tests need the API, worker and embedding service running. They use a scripted model, so they cost nothing and need no key.

The web application needs Node 24. Put the variables read in [web/lib/server/settings.ts](web/lib/server/settings.ts) in `web/.env.local`, pointing at the services on this machine (API on port 8000, Keycloak discovery on port 58080, Redis database 1), start the site proxy with `WEB_UPSTREAM=host.docker.internal:3000 docker compose up -d site`, and open http://localhost:58000:

```sh
cd web
npm ci
npm run dev
npm run typecheck && npm run lint
```

When the API changes, run `uv run python -m docchat_api.openapi > web/openapi.json` and `npm run api:types`. A test fails while they differ.

To measure quality, put the files listed in [evals/retrieval/documents.json](evals/retrieval/documents.json) into one folder; the list gives each file's source, licence and checksum. With the services running:

```sh
uv run python -m evals.retrieval.run FOLDER                    # does search find the right pages
uv run python -m evals.answers.run FOLDER --repeat 3   # are the answers right
```

The second command asks the questions in [evals/answers/questions.json](evals/answers/questions.json) through the API, checks values, cited pages and refusals, and asks two judges for groundedness and completeness. Results go to MLflow and to `data/evaluation/reports`. It exits with 1 if any question fails. One run asks 74 questions and uses about 1.5 million model tokens, so raise `DAILY_TOKENS_PER_USER` and `DAILY_QUESTIONS_PER_USER` before repeating it.
