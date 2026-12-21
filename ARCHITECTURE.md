# Architecture and trade-offs

Status: **proposed, 21 December 2026**. Nothing here is implemented or benchmarked yet. Decisions marked OPEN need the owner's answer. Versions and limits were checked on that date.

## Shape

```
browser -> api -> Redis queue -> ingestion workers -> Postgres, object storage, Qdrant
            |
            +--> ai (agent) -> mcp (tools) -> Postgres, object storage, Qdrant
                    |
                    +--> LLM provider

SSE: workers and ai write events to Redis Streams; api relays them.
MLflow receives traces from the workers, ai and mcp.
```

| Service | Owns | Scales on |
|---|---|---|
| `api` | sign-in checks, uploads, library, chat endpoints, SSE relay | connections |
| `ai` | agent loop, guardrail, citation verification | concurrent runs (I/O bound) |
| `worker` | parsing, OCR, chunking, embedding | queue depth (CPU and memory bound) |
| `mcp` | retrieval and table tools | tool calls |

**Why split it this way.** Parsing is heavy on CPU and memory, while chat mostly waits on the network. In one process a large upload would slow every conversation. Splitting further, for example a service each for chunking and embedding, adds network calls without a scaling benefit. All four live in one uv workspace and share a small package of Pydantic models.

**Scaling workers.** The API only enqueues work; it does not process it. More worker replicas take more jobs from the same queue, scaled on queue depth. Postgres holds the job state, so losing a worker or the queue loses no completed pages.

## 1. Parsing: Docling

| Option | Licence | Finding |
|---|---|---|
| **Docling 2.159** | MIT | Layout, table structure, OCR, chart extraction, page ranges and element positions in one library. **Chosen.** |
| LiteParse 2.26 | Apache-2.0 | Open source, fast, returns bounding boxes. Its README points complex documents to a heavier parser. |
| MinerU 4.4 | Apache-2.0 plus terms | Strong published scores. Needs visible attribution in online services, and a paid licence above 100M users or $20M monthly revenue. |
| PaddleOCR-VL | Apache-2.0 | Strong published scores. Best suited to GPU serving. |
| Unstructured 0.27 | Apache-2.0 | Broad file support. Not benchmarked here. |

MinIO is object storage, not a parser; see section 7.

**Async.** Docling's converter is a blocking, CPU-heavy call, so workers run it in separate processes. `docling-serve` does offer async jobs with a Redis queue, but tracks jobs per conversion request. We need checkpoints per page, so we call the library directly with `page_range`.

**OCR.** Docling with RapidOCR on pages that lack usable text. Regions with low OCR confidence go to a vision model, keeping Docling's coordinates. If scanned volume grows, PaddleOCR-VL on a GPU worker is the next step.

**Check before committing.** Run Docling on a sample of PubTabNet tables, 10-K pages and scans. If table accuracy is poor, compare MinerU on the same sample.

## 2. Checkpoints, retries and lost data

Stages: `validate -> parse -> stitch tables -> chunk -> embed -> index`. Parsing is tracked per page, embedding per batch.

- Each unit has a Postgres row with status, attempts, error, duration and tokens. Output is saved before the row is marked done.
- Units are idempotent through content-derived ids, so running one twice is safe.
- Rate limits and timeouts retry with backoff and respect `Retry-After`. Permanent errors fail that unit only, and the document becomes `completed_with_issues`.
- A periodic sweep requeues units whose worker died.
- A shared Redis limiter enforces each provider's request and token limits across all workers.

**Split tables.** After parsing, a table at the foot of one page is compared with one at the top of the next, using columns, headers and position. A confident match is joined and keeps both page regions. An uncertain match stays separate and is flagged.

**Validation before parsing.** File signature, size, page count, encryption, whether the PDF opens, and blank-page detection.

## 3. Reusing work

| Level | Key | Saves |
|---|---|---|
| Document | SHA-256 of the file | everything |
| Page | SHA-256 of the rendered pixels and text, plus parser version | parsing, OCR, vision calls |
| Chunk | SHA-256 of the embedded text, plus embedding model | embedding |

The page key uses rendered content because signing or re-saving a PDF can change file bytes without changing what a page shows. A changed page can also affect a table that continues onto its neighbours, so stitching reruns for those.

Matching is exact on purpose. Near-duplicate matching could treat two pages that differ by one number as the same. A new scan of the same paper is therefore processed again.

Parsed output is shared internally, but each user gets their own document record and Qdrant points, copied from stored vectors without recomputing. This keeps filtering and deletion simple. The UI must not reveal that another user already uploaded a file.

## 4. Chunking and storage: hybrid

**Chunks** follow document structure and never cross a page, so each has one precise citation. Each carries its heading path, page, element regions and neighbour ids. Whole-page chunks would mix topics and blur citations.

**Tables** are stored once and used three ways:

1. **Parquet in object storage:** the exact cells, with parsed numbers, units, scale and cell positions.
2. **One shared Postgres catalog:** a row per table with owner, document, pages, columns, units and quality flags.
3. **A searchable card in Qdrant:** title, headers, row labels and units, with the `table_id`.

The agent finds the card, then queries the Parquet file by `table_id`. Markdown is generated only when the model needs to read a table.

**Figures** are stored as a cropped image with caption, description and extracted chart data where available. Values read from a chart are marked approximate.

| Approach alone | How it fails |
|---|---|
| Vector search only | Splits or misreads rows, picks the wrong year, and cannot calculate reliably |
| SQL only | Cannot answer narrative questions; filings have no common schema; a table per upload does not scale |
| Hybrid | More moving parts, and a poor table card can hide a good table. Measured with retrieval checks in the eval set |

## 5. Table analysis

- **Default: read-only SQL through DuckDB** on the selected Parquet files, with file and network access disabled. It is short, checkable, and results can be traced to source cells.
- **Python/pandas in a sandbox** for work SQL cannot express. **OPEN:** first version or later. It must run in an isolated container with no network, no credentials, and CPU, memory and time limits.

## 6. Qdrant

- One collection for all users. `user_id` is a keyword index with `is_tenant: true`, which stores each user's points together. Qdrant advises against one collection per tenant.
- `m: 0` and `payload_m: 16` build search graphs per user instead of one global graph, so search cost follows a user's own data more than total size.
- Dense and BM25 sparse vectors, merged with reciprocal rank fusion, then reranked. Sparse search helps with exact terms such as "ASC 842". BM25 term statistics are limited to the user's data with Qdrant's `idf` filter.
- Payload indexes on `document_id`, element type, and extracted metadata such as company and fiscal year.
- `qdrant-client` directly instead of `langchain-qdrant`, because we need control of tenant indexes, term statistics and shard keys.

**Growth path:** one node, then more shards and replicas, then tiered multitenancy (Qdrant 1.16+), where a large user moves to a dedicated shard and small users share one.

**Benchmark:** p50 and p95 latency at 10k, 100k and 500k points, with one and many users, with and without the tenant index.

## 7. Queue, events and files

- **Taskiq with Redis** for jobs: async-native, and Redis is already needed for rate limits and events. Postgres remains the source of truth.
- **Redis Streams for SSE.** Events have ids, so a browser reconnecting with `Last-Event-ID` receives what it missed from any API replica.
- **SeaweedFS** for files, through the S3 API. MinIO's community repository was archived in April 2026, so security fixes are no longer assured. Using only S3 calls keeps a move to S3 or R2 to a settings change.

## 8. Agent, citations and guardrails

LangChain `create_agent` on LangGraph, with `AsyncPostgresSaver`, conversation summarisation and a cap on model calls per turn. `ai` holds no conversation in memory, so any replica can serve any chat. One run at a time per conversation.

Tools: search documents, get page, find tables, query tables, create chart.

**Citation verification**

1. The model returns structured claims, each with source ids and, where relevant, a quote or table result.
2. Code checks that each source was retrieved in this conversation and belongs to the user.
3. Quotes must appear in the source. Numbers must match a cited cell or a recorded calculation.
4. A failed claim gets one repair attempt, then is removed. If nothing useful remains, the system refuses.

Claims are streamed **after** each one passes. Streaming raw tokens would show unverified numbers. The cost is a slightly later first line, covered by progress events.

These checks prove that a source exists and its values match, not that prose was interpreted correctly. An MLflow judge measures that on the eval set.

**Guardrails.** A structured relevance check runs before the agent. Follow-up questions are judged with their conversation. Tools are read-only, which limits the effect of instructions hidden in documents.

**Charts.** The model produces a validated Vega-Lite specification and the browser renders it. It refers to a stored query result instead of retyping values, so the chart matches the cited data. This runs no generated code in the browser and needs no image model, so it works on free tiers.

## 9. MCP and authorization

Official `mcp` SDK 2.4 over Streamable HTTP, protocol version 2026-07-28.

- The MCP server only verifies tokens. A separate identity provider signs users in and issues them, as the specification and SDK expect.
- Tokens must be issued for this server (audience check). The user's API token is not passed through; `ai` obtains a separate one for the MCP server.
- Our own client is pre-registered. Client ID Metadata Documents are preferred for unknown clients; Dynamic Client Registration is deprecated.
- Roles: `user` can search and analyse their own documents, `admin` can also see operational data. Scopes are enforced per tool.
- Identity provider: **OPEN**. Proposed: Keycloak.

## 10. Models

**Embeddings:** self-hosted through FastEmbed. Start with `nomic-embed-text-v1.5-Q` (Apache-2.0, 768 dimensions, about 130 MB). Compare against Qwen3-Embedding-0.6B (Apache-2.0) on our own eval set. Self-hosting keeps ingestion off API quotas.

**LLM: OPEN.**

| Option | Limits or price | Fit |
|---|---|---|
| Gemini 3.8 / 3.6 Flash, free | about 5 requests/min, 20/day* | A handful of questions a day |
| Gemini 3.5 Flash-Lite, free | about 15/min, 500/day* | About 100 questions a day at 5 calls each. Usable for development |
| Groq gpt-oss-120b, free | 10/min, 100/day, 8K tokens/min | Token limit too small for document context |
| **GPT-6 Luna, paid** | $0.10 in / $0.50 out per 1M tokens | Structured outputs, tools, streaming and image input. Proposed default |

*Google shows exact limits only in AI Studio; these are third-party readings.

At an assumed 40K input and 2K output tokens, a question on Luna costs about $0.005. Models are chosen in settings, and the shared rate limiter applies to all of them, so the system can run entirely on a free tier at lower volume.

## 11. Observability and evaluation

MLflow 3.19 with a Postgres backend. Traces cover ingestion and chat, grouped by conversation. Postgres holds per-document and per-query totals for the product UI.

Pass/fail checks are deterministic where possible: expected value, expected source page, refusal on unanswerable questions. Judges cover groundedness and completeness only.

## 12. Data

The linked datasets need some adaptation:

- **TeraflopAI/SEC-EDGAR** holds raw filings and extracted text, about 590 GB. **sp500-edgar-10k** holds plain text by section. Neither provides PDFs, so neither has page numbers to cite.
- **nielsr/docvqa** is not publicly accessible. `lmms-lab-encoder/DocVQA` is.

Plan: take 10-K filings for three companies across fiscal years 2021 and 2022, render the original HTML to PDF, and rasterise some pages to act as scans. Add samples from DocVQA and PubTabNet.

## 13. Limits

Proposed defaults, all configurable: 50 MB and 300 pages per file, 20 documents per user, 500 new pages per user per day, 2 concurrent ingestions, 20 questions per hour.

## 14. Development machine

The current machine is an M1 with 8 GB of memory. The full stack with Docling models will be tight. Compose profiles let us run ingestion or chat separately, and the worker can run outside Docker during development.

## Open decisions

1. LLM provider and budget
2. "OpenAI API schema": OpenAPI documentation, or endpoints compatible with OpenAI clients
3. Identity provider
4. File types in the first version
5. Python sandbox in the first version or later
