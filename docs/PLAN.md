# Build plan

This is the order of work. `SPEC.md` says what the product must do, and `ARCHITECTURE.md` says how and why. This file says what is built in each phase and how we know it is finished.

Phases 1 to 6 form the **baseline**: upload a document, ask a question, get a verified and cited answer, and measure how often that works. Sign-in, MCP, charts and the frontend come after the baseline is proven.

| # | Phase | Result | Status |
|---|---|---|---|
| 1 | Foundation | A file can be uploaded, queued and inspected by a worker | Done |
| 2 | Parsing | Every page is parsed, tracked and retried on its own | Done |
| 3 | Tables and quality | Tables are queryable, problems are flagged, repeat work is skipped | Done |
| 4 | Retrieval | A question finds the right passages and tables | Done |
| 5 | Cited answers | Streaming, verified answers across documents, or a refusal | Done |
| 6 | Evaluation | Automated pass/fail report. **Baseline complete** | Done |
| 7 | Backend additions | Guardrail, charts, limits, better handling of poor scans and figures | Done |
| 8 | MCP and sign-in | Tools behind MCP, with Keycloak OAuth and roles | Done; evaluation not rerun behind MCP |
| 9 | Frontend | Document library and split-screen chat | Done |
| 10 | Scale and hosting | Measured scaling behaviour and a deployment | Not started; the application runs locally with Docker Compose |

## Rules for every phase

**Working order.** One phase at a time. A phase is finished when its "Done when" list has been run and observed, its failure cases included, and `ARCHITECTURE.md` matches what was built. Results that change the design are discussed before the next phase starts.

**Modular code**

- Each service has thin entry points (routes, tasks) that call plain functions holding the logic. Logic does not import FastAPI or Taskiq.
- `core` holds only what at least two services use. A service never imports another service.
- An interface is added when a second implementation exists, not before.
- Names of models, limits, sizes and addresses come from settings.
- Database changes are made only through Alembic migrations.

**Not tied to one kind of document**

- No code, prompt, schema, column or tool mentions a document domain, company, form type or section name.
- Metadata found in a document is stored as open name and value pairs with a page reference. There are no fixed fields such as "ticker" or "fiscal year".
- Table handling relies on structure (headers, spans, units, alignment), never on expected row labels.
- The test corpus covers at least five kinds of document, and no kind makes up more than 40% of it. SEC filings are one kind.
- One kind of document is held out: it is never used while tuning, and is reported separately.

**Tests**

- Unit tests cover logic with real branches. Integration tests use real Postgres, Redis and file storage, not mocks.
- LLM calls are replaced with recorded responses in tests. Live calls happen only in evaluation runs.

## Repository layout

Folders are created by the phase that first needs them.

```
packages/core/       settings, database models, migrations, storage, queue contract
services/api/        HTTP and SSE
services/worker/     ingestion
services/embedding/  embedding model          (phase 4)
services/ai/         agent and verification   (phase 5)
services/mcp/        tool server              (phase 8)
web/                 Next.js                  (phase 9)
evals/               datasets and checks      (phase 6)
compose.yaml
```

---

## Phase 1: Foundation

**Goal.** Prove the path every later phase depends on: API, database, file storage, queue and worker.

**Build**

1. uv workspace with one lockfile, Python 3.13, Ruff, mypy in strict mode and pytest.
2. `core`: typed settings, async SQLAlchemy sessions, file storage client, Taskiq broker on Redis Streams, and the names of queued tasks.
3. First migration: `documents` (id, owner, filename, media type, size, SHA-256, storage key, status, page count, error code and message, timestamps).
4. API:
   - `POST /documents` checks size and real file type, stores the file, records it and queues inspection
   - `GET /documents` (paged) and `GET /documents/{id}`
   - `GET /health/live` and `GET /health/ready`, where ready checks each dependency
5. Worker task `documents.inspect`: open the file, count pages, record the result or a specific error.
6. A periodic sweep that requeues documents whose job was lost or whose worker died, and gives up after a set number of attempts.
7. Compose: Postgres, Redis, SeaweedFS, a one-shot migration job, API and worker. Ports are bound to localhost only.

**Identity.** All code depends on one `current_user` function. Until phase 8 it read a development header; since phase 8 it reads the verified Keycloak token.

**Failure cases**

- File too large, empty, or an unsupported type with a misleading extension
- Corrupt or password-protected PDF
- Queue unavailable at upload: the upload is still accepted, and queued once the queue returns
- File storage unavailable: an upload is refused with a clear error and leaves no record; a job already running is retried
- The same task delivered twice
- One user requesting another user's document: 404, the same as a missing one

**Done when**

- `docker compose up` starts everything from a clean checkout
- A PDF, an image and an HTML file each go from upload to inspected
- Each failure case above has a passing test
- Restarting the worker loses no queued document

**Finished 21 December 2026.** `docker compose up` was run from a clean export, and all 38 tests passed against it: 23 unit tests and 15 against real Postgres, Redis and SeaweedFS. Stopping the worker, killing it mid-job, stopping Redis during an upload and stopping file storage during a job were each tried by hand, and every accepted document completed. The five containers used about 400 MB of memory at rest.

---

## Phase 2: Parsing

**Goal.** Turn any accepted file into stored page content with positions, and survive failures partway through.

**Build**

1. Tables:
   - `pages`: document, number, status, attempts, method (`digital`, `ocr`, `html`, `blank`), size, OCR confidence, error, duration
   - `elements`: page, order, kind (heading, text, list, table, figure, caption and others), heading level, text, table cells, position. The heading path is built in phase 4, because it depends on earlier pages and pages are parsed independently.
2. Page triage before heavy work: blank, has usable text, or needs OCR.
3. A `Parser` that takes a file and page range and returns our own Pydantic page model. Docling types stay inside this module.
4. Docling for PDFs and images, with RapidOCR where needed; Docling's HTML reader with `render_page` for HTML.
5. Pages queued in small batches, saved individually. When the last page finishes, the document moves on. That check is made under a row lock so it happens once.
6. Retry policy: work interrupted by a crash or an outage is retried by the sweep up to a limit; a page the parser cannot read fails on its own. If a batch fails, its pages are retried one at a time to isolate the bad one.
7. The phase 1 sweep extended to pages, and to files whose document no longer exists.
8. Progress events in Redis Streams, and `GET /documents/{id}/events` over SSE, with `Last-Event-ID` replay.
9. `POST /documents/{id}/retry` for failed pages only, and `DELETE /documents/{id}`.
10. Page images, for the viewer and for HTML pages.

**Before building the rest,** check Docling on about 30 varied samples: complex tables from PubTabNet, multi-column pages, poor scans, manuals. Record table accuracy and OCR errors. If it is weak, compare MinerU on the same samples and decide together.

**Failure cases**

- Worker killed halfway through a 50-page document
- One page that always fails, among good ones
- Two workers finishing the last two pages together
- Rotated pages, mixed page sizes, a page with only an image
- Browser reconnecting in the middle of processing

**Done when**

- Killing the worker partway and restarting finishes the document, and page records prove that completed pages were not parsed again
- A document with one bad page ends as `completed_with_issues`, with that page named
- Retry processes only that page
- Text and table positions, drawn on page images, line up for one digital, one scanned and one HTML document
- Two workers finish a long document faster than one, where the machine has the capacity

---

## Phase 3: Tables and quality

**Goal.** Make tables usable for exact answers, make problems visible, and avoid repeated work.

**Build**

1. Table normalisation: header rows and spans, empty spacer columns, split currency symbols, parenthesised negatives, percentages, footnote markers, units and scale. The original cell text is always kept beside the parsed value.
2. Column types are inferred from content. A column that does not parse cleanly stays text and is flagged.
3. Tables continuing across pages are joined when columns, headers and position agree. Uncertain matches stay separate and are flagged.
4. Storage: one Parquet file per table, and a `tables` catalog (title, columns, units, pages, regions, row count, flags).
5. `issues`: document, page, region, kind, severity, message. Kinds include low OCR confidence, low image resolution, a table printed sideways, a turned page, failed page, uncertain table join, unparsed numbers and empty region.
6. Reuse at file and page level, keyed as described in `ARCHITECTURE.md` section 3, including the parser version. A new parser version processes pages again.
7. `GET /documents/{id}/tables`, `/tables/{id}` and `/documents/{id}/issues`.

**Failure cases**

- A table across three pages, with and without repeated headers
- Two unrelated tables with the same columns on neighbouring pages
- Numbers using `1.234,56` and `1,234.56`: ambiguous values are flagged, not guessed
- Merged header cells, nested headers, a table with no header
- The same file from two users; a file with one changed page; deletion by one of two users who share content

**Done when**

- On a hand-checked set of at least 20 tables from several kinds of document, cell accuracy is measured and reported
- Every dropped or doubtful region has an issue record; none are found by manual comparison without one
- Uploading a copy with one page changed parses only that page, plus tables touching it
- Deleting one user's copy leaves the other user's intact

---

## Phase 4: Retrieval

**Goal.** Given a question and a user, return the right passages and tables, quickly, and never another user's.

**Build**

1. Embedding service with BGE-M3: embeds texts in batches and counts their tokens. Model name from settings.
2. Chunking by structure within a page, with a token limit, heading path and position, so neighbours can be found. Table cards and figure captions are separate points.
3. Reuse at chunk level for unchanged text.
4. Qdrant collection as in `ARCHITECTURE.md` section 6: tenant index, per-user graphs, payload indexes for document and element kind.
5. Deterministic point ids, so indexing twice does not duplicate.
6. A search function where the user id is a required argument supplied by the caller's identity.
7. `POST /search`, for testing and evaluation.
8. A set of at least 40 questions with the expected page, across all kinds of document.

**Compare on that set, and keep what wins:** dense only; dense with sparse at several weights; each with and without a reranker. Record quality, latency and memory.

**Failure cases**

- A user with no documents, or a filter naming someone else's document
- Embedding service down during ingestion and during a search
- Changing the embedding model: a new collection is filled, then switched to
- Very short and very long passages

**Done when**

- The comparison is written up and the chosen setup justified by numbers
- A test shows that no query returns another user's content
- p50 and p95 latency are recorded at 10k and 100k points. Larger sizes are measured in phase 10

---

## Phase 5: Cited answers

**Goal.** Multi-turn answers that use text and tables from one or many documents, with every claim checked.

**Build**

1. `ai` service: LangChain `create_agent`, Postgres checkpointer, conversation summarisation, a cap on model calls per turn.
2. Tools, as plain typed functions so phase 8 can expose them through MCP unchanged:
   - `list_documents`: the user's documents with title and pages, so the right one can be chosen
   - `search_documents`: passages and table cards, optionally only in chosen documents
   - `get_page`: a page's content
   - `describe_table`: columns, units, sample rows
   - `query_tables`: one read-only SQL statement on named tables, through DuckDB
3. The controls on DuckDB listed in `ARCHITECTURE.md` section 5. Each result is stored with its SQL and source cells.
4. Structured answer: claims, each with source ids and a quote or query result; or a refusal with its reason.
5. Verification as in `ARCHITECTURE.md` section 8, before a claim is streamed.
6. `conversations`, `messages`, `citations`, and usage per query: tokens, cost, duration, outcome.
7. API: create and list conversations, send a message, stream events (`status`, `claim`, `refusal`, `done`, `error`), cancel, reconnect.
8. A shared rate limiter for model calls, and token budgets.
9. MLflow tracing of the agent, its tools and ingestion, grouped by conversation or document.

**Prompt rules.** Instructions describe behaviour in general terms. They contain no sample questions from the test set, no expected answers and no domain vocabulary.

**Failure cases**

- Question the documents cannot answer; partly answerable question
- Sources that contradict each other: both are reported and cited
- Values in different units or scales across documents
- Model returns invalid structure, a source id that does not exist, or a changed number
- SQL that is invalid, too slow, or tries to read files
- Instructions hidden in a document
- Rate limit in the middle of an answer; user disconnects; two messages at once in one conversation

**Done when**

- Text, table and cross-document questions are answered with citations that open the right region
- A deliberately altered number or source is caught and not shown
- Several users chat at once without mixing state, and restarting `ai` keeps conversations
- Tokens, cost and time are recorded for every question and document

---

## Phase 6: Evaluation

**Goal.** Know how good the baseline is, repeatably.

**Build**

1. Corpus of 10 to 15 documents. Candidate kinds: company filings, technical manuals, public-sector or compliance reports, research papers, scanned forms (DocVQA), and HTML pages. Sources and licences are listed. The four annual reports of one company from different years, plus the HTML filing, count as filings, so the corpus needs at least 13 documents to keep that kind within 40%.
2. At least 30 questions, more than the 10 required: exact table values, calculations, cross-document comparison, narrative, multi-turn follow-ups, and unanswerable. Split into development and held-out. `evals/answers/questions.json` already holds 28 on several years of one company, with expected values and source pages; the rest cover the other kinds of document.
3. Deterministic checks: expected value within tolerance, expected page cited, refusal when expected, no refusal when not.
4. Judges for groundedness and completeness only, spot-checked against a person's reading.
5. MLflow dataset and runs, one command to run, non-zero exit code on failure.
6. Failures grouped by cause: parsing, table, retrieval, reasoning or verification.

**Done when**

- One command produces the report, with development and held-out results shown separately and by kind of document
- Repeat runs show how much results vary
- The main causes of failure are listed, and general fixes agreed
- **The baseline is reviewed together before phase 7**

---

## Phase 7: Backend additions

- **Guardrail:** a relevance check before the agent, judged with conversation context. Measured for wrongly blocked questions as well as missed ones.
- **Charts:** a validated Vega-Lite specification that refers to a stored query result.
- **Limits:** files, pages, active ingestions and questions per user, with clear messages about what was reached and when it resets.
- **Turned scans:** the page is turned upright before parsing, so that its tables come out right. Until then they are flagged.
- **Poor scans and figures:** regions with low OCR confidence, and figures, are sent to the vision model. Results are marked as model-read, and values read from charts as approximate.
- **Generic metadata:** document title, type, dates, organisations and other named entities, stored as name and value pairs with their page.
- **Pandas sandbox:** only if phase 6 shows questions SQL cannot answer.

Fixes agreed from the phase 6 baseline:

- **Refusals:** an answer is "partly answered" only when some part of what was asked is answered. Related facts around a missing answer make it a refusal.
- **Citations of numbers:** a number must be cited to a page or a region of one. A citation of a whole document cannot support a number.
- **Quotes inside tables:** a quote that falls in a table is cited as its cells, with their row and column labels, so the reader sees which column a value came from.
- **Misaligned table headers:** tables whose header does not line up with their columns are flagged and sent to the vision model with poor scans.
- **Calculations:** the calculation is shown with its claim, and the groundedness judge checks that its operation matches the claim.

**Done when** each addition improves or does not harm the phase 6 report, and limits hold under simultaneous requests.

---

## Phase 8: MCP and sign-in

- Keycloak in Compose, with a realm file in the repository, and `user` and `admin` roles.
- API verifies access tokens. `current_user` reads the verified token, and the development header is removed.
- MCP server exposing the phase 5 tools, using the official SDK, with scopes checked per tool.
- `ai` calls tools through MCP with a token issued for that server; the user's API token is not forwarded.
- Client library: LangChain's own MCP support. The separate `langchain-mcp-adapters` package still requires MCP SDK version 1.

**Failure cases:** expired token, wrong audience, missing scope, Keycloak unavailable, one user's token used for another's documents.

**Done when** each failure case has a test, and the phase 6 report is unchanged with tools behind MCP.

---

## Phase 9: Frontend

- Next.js, with types generated from the API's OpenAPI schema. Sign-in through Keycloak.
- Library: upload, live progress, page counts, tables and entities, issues, retry, delete.
- Workspace: streaming chat beside the viewer. Clicking a citation opens the page and highlights the region.
- Viewer: PDF rendering for PDFs, page images for HTML.
- Charts, refusals, partial failures, limits and reconnecting all have designed states.
- Keyboard use, readable contrast and small screens are checked.
- Added after review: the vision model reads regions only when the user asks, with the cost shown first and recorded after; users take turns in the parsing queue; a parser process uses two threads and more processes can be added; pages are embedded while later pages are parsed.

**Done when** the full journey is run in a real browser for a PDF, a scan and an HTML file, including a failed page and a refused question.

---

## Phase 10: Scale and hosting

- Load tests: ingestion speed with 1, 2 and 4 workers; answer latency with many users; search latency as data grows. Run on a machine with enough capacity, and say which.
- Failure tests: stop each service during use and record what users see.
- Access control on file storage, which until then relies on being reachable only from inside the Docker network and this machine.
- Health checks, resource limits, backups, and deletion of all of a user's data.
- Hosting is chosen then, based on measured memory and CPU needs.
- README with setup steps tested on a clean machine, and a final check of `ARCHITECTURE.md` against the code.

**Done when** scaling claims in `ARCHITECTURE.md` are backed by measurements.

---

## Where each requirement is met

| Requirement from the brief | Phase |
|---|---|
| Large PDFs with columns, tables, charts and scans | 2, 3, 7 |
| Asynchronous ingestion with visible stages | 1, 2 |
| Resume from the failed unit | 2 |
| Hybrid modelling of text, tables and figures | 3, 4, 5 |
| Questions across one or many documents | 5 |
| Citation to document, page and region | 2, 5 |
| Refusal when evidence is missing | 5, 6 |
| Library with status, counts, tables, entities and retry | 2, 3, 7, 9 |
| Split screen, streaming, click to highlight | 5, 9 |
| Rate limits; tokens, time and failures tracked | 2, 5, 7 |
| No silent data loss | 2, 3, 9 |
| Workers scale out, search latency stays predictable | 2, 4, 10 |
| Runs locally | 1, 10 |
| `ARCHITECTURE.md` with failure modes | every phase |
| 10 or more automated questions, including traps | 6 |
