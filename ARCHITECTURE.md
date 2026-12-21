# Architecture and trade-offs

Status: **agreed design, 21 December 2026**. Built phase by phase; `docs/PLAN.md` shows progress. Measurements marked "measured" were taken that day on an 8 GB Apple M1 that was already short of memory, so treat them as a slow-side baseline, not server figures.

## Shape

```
browser -> api -> Redis queue -> ingestion workers -> Postgres, file storage, Qdrant
            |
            +--> ai (agent) -> mcp (tools) -> Postgres, file storage, Qdrant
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
| `embedding` | the shared embedding model | texts to embed |

**Why split it this way.** Parsing is heavy on CPU and memory, while chat mostly waits on the network. In one process a large upload would slow every conversation. Splitting further, for example a service each for chunking and embedding, adds network calls without a scaling benefit. Our own services live in one uv workspace and share a small package of Pydantic models.

**Scaling workers.** The API only enqueues work; it does not process it. More worker replicas take more jobs from the same queue, scaled on queue depth. Postgres holds the job state, so losing a worker or the queue loses no completed pages.

## 1. Parsing: Docling

| Option | Licence | Finding |
|---|---|---|
| **Docling 2.159** | MIT | Layout, table structure, OCR, chart extraction, page ranges and element positions in one library. **Chosen.** |
| LiteParse 2.26 | Apache-2.0 | Open source, fast, returns bounding boxes. Its README points complex documents to a heavier parser. |
| MinerU 4.4 | Apache-2.0 plus terms | Strong published scores. Needs visible attribution in online services, and a paid licence above 100M users or $20M monthly revenue. |
| PaddleOCR-VL | Apache-2.0 | Strong published scores. Best suited to GPU serving. |
| Unstructured 0.27 | Apache-2.0 | Broad file support. Not benchmarked here. |

**Async.** Docling's converter is a blocking, CPU-heavy call, so each worker process parses one batch at a time on its own thread. The API stays responsive because it only queues the work. `docling-serve` does offer async jobs with a Redis queue, but tracks jobs per conversion request. We need checkpoints per page, so we call the library directly with `page_range`.

**OCR.** Docling with RapidOCR on pages that lack usable text. Regions with low OCR confidence go to a vision model, keeping Docling's coordinates. If scanned volume grows, PaddleOCR-VL on a GPU worker is the next step.

**Speed and load.** Measured on Apple's 80-page 2022 10-K:

| Pages | Time per page |
|---|---|
| Digital, 8 pages in one call, CPU | 3.1 s |
| Digital, one page per call, CPU | 1 to 17 s, highest on dense tables |
| Scanned, with RapidOCR | 10 to 25 s |

- One worker needs roughly 4 to 5 minutes for a digital 80-page filing. Pages are independent, so more workers shorten this, as long as each has its own CPU cores.
- A worker used up to 1.9 GB of memory and took 7 to 27 s to load its models, so workers stay running and get about 2.5 GB each.
- The worker container peaked at 2.1 GB while parsing scans, HTML and digital pages, so it is limited to 3 GB. Its image is 3.7 GB.
- On an Apple laptop the Linux container is about three times slower than running the worker directly (88 s against 29 s for 16 digital pages) and uses about five times the CPU time. The likely cause is that Linux containers cannot use Apple's accelerated maths library.
- Two workers on an 8 GB laptop were no faster than one, because the machine ran out of memory. Scaling is measured in phase 10 on suitable hardware.
- Apple's GPU was no faster than the CPU in this test.
- Docling publishes 3.1 to 7.9 pages per second for digital PDFs on NVIDIA GPUs. GPU workers are the step after adding CPU workers.
- Pages are sent in small batches but saved individually, which keeps page-level recovery.

**Accuracy.** Checked on 38 random pages from OmniDocBench (seven document types) and PubTabNet, with 31 labelled tables. "Content" compares cell text, "structure" compares rows and columns; 1.0 is perfect.

| Input | Tables found | Content | Structure |
|---|---|---|---|
| Page images | 30 of 31 | 0.89 | 0.81 |
| The same kind of tables as digital PDF | 26 of 28 | 0.91 | 0.90 |
| Clean 200 dpi scan of that PDF | 27 of 28 | 0.93 | 0.90 |
| Small, low-resolution crops (about 500 px wide) | included above | 0.68 | 0.58 |

- 25 of the 28 full pages kept at least 95% of the labelled words.
- Docling's second table model (TableFormer V2) was worse on the digital set (0.77 and 0.71), so the default is kept.
- **Known weak spots:** very low-resolution images, where rows merge, and tables printed sideways on an upright page, where rows and columns are mixed up. Landscape pages stored with a rotation read correctly. Both weak spots need to be flagged, not trusted.

## 2. Checkpoints, retries and lost data

Stages: `validate -> parse -> stitch tables -> chunk -> embed -> index`. Parsing is tracked per page, embedding per batch.

- Each unit has a Postgres row with status, attempts, error, duration and tokens. Output is saved before the row is marked done.
- A worker claims a page by changing its status in one statement, so a job delivered twice does the work once. Saving a page replaces its content in one transaction.
- Rate limits and timeouts retry with backoff and respect `Retry-After`. Permanent errors fail that unit only, and the document becomes `completed_with_issues`.
- A periodic sweep requeues units whose worker died, 15 minutes after their last update. Pages that were running are retried one at a time, in case one of them caused the crash, and are given up after three attempts.
- The last page to finish completes the document. The check holds a lock on the document row, so it happens once.
- Deleting a document removes its rows first and its files second. The sweep removes files left behind if the second step fails.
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

1. **Parquet in file storage:** the exact cells, with parsed numbers, units, scale and cell positions.
2. **One shared Postgres catalog:** a row per table with owner, document, pages, columns, units and quality flags.
3. **A searchable card in Qdrant:** title, headers, row labels and units, with the `table_id`.

The agent finds the card, then queries the Parquet file by `table_id`. Markdown is generated only when the model needs to read a table.

**Figures** are stored as a cropped image with caption, description and extracted chart data where available. Values read from a chart are marked approximate.

| Approach alone | How it fails |
|---|---|
| Vector search only | Splits or misreads rows, picks the wrong year, and cannot calculate reliably |
| SQL only | Cannot answer narrative questions; filings have no common schema; a table per upload does not scale |
| Hybrid | More moving parts, and a poor table card can hide a good table. Measured with retrieval checks in the eval set |

## 5. Table analysis: SQL through DuckDB

DuckDB runs inside the `mcp` process. It is not a database server and holds nothing between requests: each query loads only the tables it needs, runs, and is discarded. Memory therefore follows the number of queries running at once, not the number of users or stored tables.

Measured with 2,000 generated tables of 8 to 60 rows:

| | Result |
|---|---|
| Storage | 2.8 KB per table, so about 2.8 GB per million tables |
| Memory of the whole process | 95 MB at 1 query at a time, 112 MB at 8, 199 MB at 32 |
| Latency p50 / p95 | 24 / 60 ms at 1, 88 / 236 ms at 8, 638 / 987 ms at 32 |

Latency rises once queries outnumber CPU cores, so each replica runs at most 8 at once and we add replicas for more. The timings include some interference from an install running at the same time.

**Controls**

- One read-only `SELECT` per call, 128 MB and one thread per query, and our own timeout.
- File and network access is disabled, and the settings locked, after the user's tables are loaded. In testing, reading a local file, writing a file and re-enabling access were all refused, and an oversized query failed with an error instead of taking more memory.
- DuckDB's limit does not cover every allocation, so the container also has a memory limit.

**Why not pandas.** SQL covers what this product needs: comparisons, growth, ratios, ranking, totals, joins across tables and basic statistics. Pandas needs generated Python, and running that safely needs an isolated sandbox. It is deferred until the eval set shows questions SQL cannot answer.

## 6. Qdrant

- One collection for all users. `user_id` is a keyword index with `is_tenant: true`, which stores each user's points together. Qdrant advises against one collection per tenant.
- `m: 0` and `payload_m: 16` build search graphs per user instead of one global graph, so search cost follows a user's own data more than total size.
- Dense search first. Sparse vectors are kept as an option for exact terms such as part numbers or clause references, with term statistics limited to the user's data through Qdrant's `idf` filter. They are **not** merged with equal weight by default, because that made results worse in our test (section 10). A reranker or lower sparse weight must beat dense-only search on the eval set first.
- Payload indexes on `document_id`, element type, and extracted metadata, stored as open name and value pairs rather than fields for one kind of document.
- `qdrant-client` directly instead of `langchain-qdrant`, because we need control of tenant indexes, term statistics and shard keys.

**Growth path:** one node, then more shards and replicas, then tiered multitenancy (Qdrant 1.16+), where a large user moves to a dedicated shard and small users share one.

**Benchmark:** p50 and p95 latency at 10k, 100k and 500k points, with one and many users, with and without the tenant index.

## 7. Queue, events and files

- **Taskiq with Redis** for jobs: async-native, and Redis is already needed for rate limits and events. Postgres remains the source of truth, and a sweep in the worker requeues anything stuck. This is needed: `taskiq-redis` 1.2 reclaims a dead worker's jobs only after another new job arrives, so on a quiet system they would wait indefinitely.
- **Redis Streams for SSE.** Events have ids, so a browser reconnecting with `Last-Event-ID` receives what it missed from any API replica.
- **SeaweedFS** (Apache-2.0, self-hosted, free) for uploaded files, page images and table files, through its own HTTP API. A plain folder would be simpler, but API and worker replicas on different machines could not share it, and Postgres would grow large and slow to back up.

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

Added in phase 8 of `docs/PLAN.md`; until then the agent calls the same tools as plain functions. Official `mcp` SDK 2.4 over Streamable HTTP, protocol version 2026-07-28.

- The MCP server only verifies tokens. A separate identity provider signs users in and issues them, as the specification and SDK expect.
- Tokens must be issued for this server (audience check). The user's API token is not passed through; `ai` obtains a separate one for the MCP server.
- The agent connects through LangChain's own MCP support. `langchain-mcp-adapters` still requires MCP SDK 1.x and would force a downgrade.
- Our own client is pre-registered. Client ID Metadata Documents are preferred for unknown clients; Dynamic Client Registration is deprecated.
- Roles: `user` can search and analyse their own documents, `admin` can also see operational data. Scopes are enforced per tool.
- **Keycloak** handles sign-in, roles and tokens. Its own MCP guide still marks resource indicators (RFC 8707) and Client ID Metadata Documents as experimental. We do not depend on either: our client is pre-registered, and a client scope with an audience mapper ties tokens to the MCP server. Third-party MCP clients would need those features enabled.

## 10. Models

**Embeddings: BGE-M3** (MIT, 1024 dimensions), self-hosted, 8-bit version.

Measured on the 150 open FinanceBench questions, searching their 168 evidence pages from real filings, with 8-bit models and text cut at 1,024 tokens:

| | BGE-M3 | Nomic v1.5 |
|---|---|---|
| Right page ranked first | 63% | 58% |
| Right page in top 5 | 95% | 96% |
| Mean reciprocal rank | 0.766 | 0.730 |
| Same, with equal-weight BM25 fusion | 0.671 | 0.621 |
| Pages embedded per second | 1.05 | 2.54 |
| Time per question | 52 ms | 25 ms |
| Peak memory | 1.4 GB | 0.75 GB |

BGE-M3 ranks slightly better, is multilingual, and can also produce its own sparse vectors. The quality gap is small and may be partly noise. Its extra cost is modest because parsing takes about 3 s per page and embedding about 1 s. Nomic remains the fallback if memory is the limit. The BM25 figures use untuned settings on whole pages, so sparse search is retested on real chunks.

Both workers and `mcp` need embeddings. They call one shared embedding service so the model is loaded once.

**LLM: GPT-6 Luna** ($0.10 in / $0.50 out per 1M tokens), which supports structured outputs, tools, streaming and image input. At an assumed 40K input and 2K output tokens, a question costs about $0.005.

The model name comes from settings and all calls pass through the shared rate limiter, with token budgets per user. The brief asks for a design that respects free-tier limits, and the same limiter and budgets provide that. Free tiers were considered and not chosen: Gemini Flash allows about 20 requests a day (third-party reading), and Groq's 8K tokens per minute is too small for document context.

## 11. Observability and evaluation

MLflow 3.19 with a Postgres backend. Traces cover ingestion and chat, grouped by conversation. Postgres holds per-document and per-query totals for the product UI.

Pass/fail checks are deterministic where possible: expected value, expected source page, refusal on unanswerable questions. Judges cover groundedness and completeness only.

## 12. Data

The linked datasets need some adaptation:

- **TeraflopAI/SEC-EDGAR** holds raw filings and extracted text, about 590 GB. **sp500-edgar-10k** holds plain text by section. Neither provides PDFs, so neither has page numbers to cite.
- **nielsr/docvqa** is not publicly accessible. `lmms-lab-encoder/DocVQA` is.

**Accepted uploads:** PDF, images and HTML. Every page of every type is stored as an image, and positions are fractions of that image, so one viewer serves all three.

**HTML is parsed directly.** Docling's default HTML reader is fast but returns no page numbers or positions, so citations could not point anywhere. With `render_page=True` it lays the page out in headless Chromium and returns both. Measured on a real 10-K from TeraflopAI/SEC-EDGAR:

| | Default | `render_page` |
|---|---|---|
| Time for the whole filing | 0.4 s | 7.2 s |
| Pages, with images | none | 24 |
| Tables with a position | 0 of 100 | 100 of 100 |
| Text items with a position | 0 of 428 | 444 of 445 |

Cells are read from the HTML itself, so there is no OCR or table-detection error. Consequences:

- Pages are equal-height slices of the rendered document, not SEC page numbers. The UI labels them that way.
- A slice can cut a table: 8 of 100 in this filing. The table data stays whole. Cells have their own positions, so its highlight is split across slices.
- Filings use empty spacer columns and separate `$` columns, which are cleaned up before a table is stored.
- An HTML file is one checkpoint unit rather than one per page, because it renders in seconds.
- Docling runs this browser offline with JavaScript disabled. Remote images stay off. Workers need Chromium installed.

**Test corpus.** 10 to 15 documents of at least five kinds: SEC filings, technical manuals, public-sector or compliance reports, research papers, scanned forms from DocVQA, and HTML pages. No kind exceeds 40%, and one kind is held out from tuning. PubTabNet samples test table extraction. This keeps the system from being shaped around filings.

## 13. Limits

Proposed defaults, all configurable: 50 MB and 300 pages per file, 20 documents per user, 500 new pages per user per day, 2 concurrent ingestions, 20 questions per hour.
