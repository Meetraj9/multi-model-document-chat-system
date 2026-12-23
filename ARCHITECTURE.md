# Architecture and trade-offs

Status: **agreed design, 21 December 2026**. Built phase by phase; `docs/PLAN.md` shows progress. Measurements marked "measured" were taken that day on an 8 GB Apple M1 that was already short of memory, so treat them as a slow-side baseline, not server figures.

## Shape

```
browser -> site (Caddy) -> web (Next.js) -> api -> Redis queue -> ingestion workers -> Postgres, file storage, Qdrant
              |                               |
              +--> Keycloak sign-in pages     +--> ai (agent) -> mcp (tools) -> Postgres, file storage, Qdrant
                                                      |
                                                      +--> LLM provider

SSE: workers and ai write events to Redis Streams; api relays them.
MLflow receives traces from the workers and ai. Tool calls appear in ai's trace.
Keycloak signs users in and issues the tokens every service checks.
```

| Service | Owns | Scales on |
|---|---|---|
| `site` | one public address for the application and Keycloak's sign-in pages | connections |
| `web` | pages, sign-in sessions, passing calls to the API | connections |
| `api` | sign-in checks, uploads, library, chat endpoints, SSE relay | connections |
| `ai` | agent loop, guardrail, citation verification | concurrent runs (I/O bound) |
| `worker` | parsing, OCR, chunking, embedding | queue depth (CPU and memory bound) |
| `mcp` | retrieval, table and usage tools, and the data access behind them | tool calls |
| `embedding` | the shared embedding model | texts to embed |

**Why split it this way.** Parsing is heavy on CPU and memory, while chat mostly waits on the network. In one process a large upload would slow every conversation. Splitting further, for example a service each for chunking and embedding, adds network calls without a scaling benefit. Our own services live in one uv workspace and share a small package of Pydantic models.

**Scaling workers.** The API only enqueues work; it does not process it. More worker processes and replicas take more jobs from the same queue, scaled on queue depth; each user has only a few batches queued at once, so users take turns (section 7). Postgres holds the job state, so losing a worker or the queue loses no completed pages.

## 1. Parsing: Docling

| Option | Licence | Finding |
|---|---|---|
| **Docling 2.159** | MIT | Layout, table structure, OCR, chart extraction, page ranges and element positions in one library. **Chosen.** |
| LiteParse 2.26 | Apache-2.0 | Open source, fast, returns bounding boxes. Its README points complex documents to a heavier parser. |
| MinerU 4.4 | Apache-2.0 plus terms | Strong published scores. Needs visible attribution in online services, and a paid licence above 100M users or $20M monthly revenue. |
| PaddleOCR-VL | Apache-2.0 | Strong published scores. Too heavy for CPU-only workers. |
| Unstructured 0.27 | Apache-2.0 | Broad file support. Not benchmarked here. |

**Async.** Docling's converter is a blocking, CPU-heavy call, so each worker process parses one batch at a time on its own thread. The API stays responsive because it only queues the work. `docling-serve` does offer async jobs with a Redis queue, but tracks jobs per conversion request. We need checkpoints per page, so we call the library directly with `page_range`.

**OCR.** Docling with RapidOCR on pages that lack usable text. Text direction is judged for the whole page, not line by line: the line-by-line default read `-7` upside down, while the page-level check also reads scans turned by 90, 180 or 270 degrees. A page whose text is turned is turned upright and parsed again, so its reading order and tables come out right; citations point at the upright image, and the page records how far it was turned.

**Vision model, on request.** Reading a document never calls the vision model on its own. Three kinds of region are offered to it instead:

- figures, which would come back as a description and, for a chart, its values;
- text on pages read with low OCR confidence;
- tables on such pages, and tables whose layout the table checks doubt (values in the header, a missing row label, merged cells).

Each such region is an issue that names the elements the model would read, and the element is marked as offered. The user sees the issues with an estimate of the cost, and chooses to read all offered regions of a document or those of one issue. The estimate is the average cost per region of recent readings, or a set figure before there are any. Paying for every figure and doubtful table of every upload would cost money on documents nobody asks about; the parser's reading is usable for most questions, and the issue says what it may have missed.

When the user asks, the document goes to `reading_regions`: the worker sends crops of the stored page images to GPT-6 Luna (section 10) with structured output, then builds tables and passages again. Docling keeps the positions; the model replaces only the text or cells. Everything it read is marked as read by a model, and chart values as estimates. Both marks are stored with the element and go into the text that is searched and shown to the answering model, so an answer can say a value is approximate. A table the model read has no cell positions, so its citations show the whole table. If a call fails, the parser's reading is kept, the element is marked as failed and an issue says the user can ask again.

Pictures in HTML that point to other websites are not fetched, so there is nothing to read. Each is reported as a picture that was not loaded and is not offered to the model; before this, broken-image placeholders were sent to it and described.

Values on charts without printed labels are read from the axis at each labelled point. On one chart page tested, the description and 60 values came back in one call; they are estimates, not a substitute for the data behind the chart.

**Speed and load.** Measured on Apple's 80-page 2022 10-K:

| Pages | Time per page |
|---|---|
| Digital, 8 pages in one call, CPU | 3.1 s |
| Digital, one page per call, CPU | 1 to 17 s, highest on dense tables |
| Scanned, with RapidOCR | 10 to 25 s |

- One worker needs roughly 4 to 5 minutes for a digital 80-page filing. Pages are independent, so more processes shorten this, as long as each has its own CPU cores.
- A worker used up to 1.9 GB of memory and took 7 to 27 s to load its models, so workers stay running and get about 2 GB per parser process.
- **Where the time goes.** On 16 table-heavy pages of an annual report, rebuilding table structure took about 95% of the time, page layout most of the rest. The table model reads a table cell by cell, so one process stops gaining at 2 threads: 9.0 s per page with 1 thread, 4.9 with 2, 4.8 with 4. More cores are used by more processes (`PARSER_PROCESSES`, `PARSER_THREADS`), not more threads. Docling's fast table mode was only 13% faster, so the accurate one is kept. Fetching the original again for each batch takes 14 to 36 ms.
- **Apple laptops.** On an 8 GB M1, two processes of two threads read the 80-page filing in 6 min 29 s, against 5 min 50 s for one process: each batch ran about twice as slowly. One process is the default; server sizing is measured in phase 10.
- **Turns between users.** While that filing was being read, a 3-page document uploaded by another user 20 s later was ready after 114 s. Before turns were added it waited behind all 20 batches.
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
- **Known weak spots:** very low-resolution images, where rows merge, and tables printed sideways on an upright page, where rows and columns are mixed up. Landscape pages stored with a rotation read correctly, and so do scans that are themselves turned (a sideways scan of a manual page gave its 5 × 12 table correctly after turning). The weak spots are flagged (section 4); the doubtful tables among them are offered to the vision model.

## 2. Checkpoints, retries and lost data

Stages: `validate -> parse -> build tables -> index`, where indexing chunks, embeds and stores. Parsing is tracked per page, indexing per batch. Building tables covers the whole document in one step, because it needs neighbouring pages and takes little time, so it is simply run again after a failure. Indexing resumes by itself: passages that already have a vector are not embedded again. Pages are embedded while later pages are still parsed: after each batch, the run of parsed pages from the first is split and embedded, with tables left for the end because they may continue on pages not read yet. Those points are hidden from search. Indexing the document then finds their vectors by content and removes the hidden points, so a long document spends little time in indexing after parsing ends. Only a run from the first page is used, because a passage carries the headings above it.

- Each unit has a Postgres row with status, attempts, error, duration and tokens. Output is saved before the row is marked done.
- A worker claims a page by changing its status in one statement, so a job delivered twice does the work once. Saving a page replaces its content in one transaction.
- Rate limits and timeouts retry with backoff and respect `Retry-After`. Permanent errors fail that unit only, and the document becomes `completed_with_issues`.
- A periodic sweep requeues units whose worker died, 15 minutes after their last update. Pages that were running are retried one at a time, in case one of them caused the crash, and are given up after three attempts.
- The last page to finish completes the document. The check holds a lock on the document row, so it happens once.
- Deleting a document removes its rows first, its search points second and its files last. The sweep looks for files without a row, so an interrupted deletion is finished later.
- If the embedding service is down, an upload waits in the indexing stage and is taken up again by the same sweep. After three attempts, at least 45 minutes, the document is marked failed. Search answers with "try again shortly".
- A shared Redis limiter enforces each provider's request and token limits across all workers.

**Split tables.** After parsing, the last table of a page is compared with the first of the next, using columns, headers, position and any text between them. A confident match is joined and keeps every page region. An uncertain match stays separate and is flagged. Tables on turned pages are never joined.

**Validation before parsing.** File signature, size, page count, encryption, whether the PDF opens, and blank-page detection.

## 3. Reusing work

| Level | Key | Saves |
|---|---|---|
| Document | SHA-256 of the file | parsing, OCR, vision calls |
| Page | SHA-256 of the rendered pixels and text, plus parser version | parsing, OCR, vision calls |
| Chunk | SHA-256 of the embedded text, within the model's collection | embedding |

The page key uses rendered content because signing or re-saving a PDF can change file bytes without changing what a page shows. A changed page can also affect a table that continues onto its neighbours, so tables are always built again from the parsed pages, without parsing them again.

Matching is exact on purpose. Near-duplicate matching could treat two pages that differ by one number as the same. A new scan of the same paper is therefore processed again.

Reused pages are **copied**, not shared: each document owns its rows, page images and table files, and later its Qdrant points. The cost is storage for repeated uploads. In return, filtering and deletion stay simple, and deleting one user's document cannot affect another's.

Measured on a 16-page document: 31.6 s for the first upload, 0.4 s for the same file from another user, and 2.8 s for a copy with one page changed. That difference in time could tell a user that someone else has uploaded the same file. The API does not report reuse, but it does not hide the timing.

## 4. Chunking and storage: hybrid

**Chunks** follow document structure and never cross a page, so each has one precise citation. Each holds up to 512 tokens and carries its heading path, page and element regions. Its neighbours are the chunks at the next positions in the document. Whole-page chunks would mix topics and blur citations.

- A heading starts a new chunk only once the current one has 128 tokens, so short sections stay together.
- Text is cut between sentences. A single sentence above the limit is cut evenly; nothing is dropped.
- Running headers and footers are not searchable, because they would match on every page. They remain in the page content.
- The text lives in Postgres. Qdrant holds only vectors and the fields needed for filtering.

**Tables** are stored once and used three ways:

1. **Parquet in file storage:** one file per table and one row per cell, holding the original text, the parsed number, unit, section, page and position. One row per cell gives every table the same schema and lets each value be cited on its own; queries turn it into columns.
2. **One shared Postgres catalog:** a row per table with document, title, pages, columns, units, scale and quality flags.
3. **A searchable card in Qdrant:** title, headers, units, row labels and worded cells, with the `table_id`. Numbers are left out, because they are queried, not searched for. A long table gets several cards, each repeating its title and headers.

The agent finds the card, then queries the Parquet file by `table_id`. Markdown is generated only when the model needs to read a table.

**Numbers are read, not guessed.** `(1,234)` becomes a negative, and `$` and `%` become units. Whether a comma or a point marks decimals is decided from evidence in the table, then in the document. Without evidence, `1,234` keeps its text, gets no value and is flagged. A scale such as "in millions" is recorded beside the table and never multiplied into the values.

**Problems are recorded, not hidden.** Each issue names the page, region, kind and severity:

| Severity | Kinds |
|---|---|
| Error: content is missing | failed page, no content, text missing, unread text, empty table |
| Warning: content may be wrong | low OCR confidence, low resolution, turned page, sideways table, merged cells, missing label, values in header, mixed column, ambiguous numbers, uncertain join |
| Info: not covered yet | figure not read |

**Table accuracy.** 28 tables with published labels (PubTabNet and OmniDocBench samples), set again as clean PDF pages and compared cell by cell after our own processing. Clean pages are easier than the originals, whose results are in section 1.

| Input | Cells correct | Cells with digits | Tables with an error | Of those, flagged |
|---|---|---|---|---|
| Digital PDF | 99.7% | 877 of 877 | 1 of 28 | 0 |
| 200 dpi scan of the same PDF | 93.4% | 811 of 877 | 5 of 28 | 4 |

- The same tables were used to improve the checks, so expect lower figures on unseen documents. Phase 6 measures those on a held-out split.
- The unflagged table is the same one in both rows: a blank form with labels and no values. It is kept as text, not as a table.
- Most scan errors come from one table where neighbouring columns were read as one.
- 27 tables from two filings (PDF and HTML), a paper, a manual and scans were also compared by eye. 22 matched and all 5 with an error were flagged.
- **Known limits:** a wrong character inside a word (`AK003232` read as `AKoo3232`) cannot be detected. A dash that OCR misses looks like an empty cell. Scale words are recognised in English only.
- A flag does not always mean an error: some correct tables are flagged because a cell really holds several values.

**Figures** are stored as a cropped image with caption, description and extracted chart data where available. Values read from a chart are marked approximate.

| Approach alone | How it fails |
|---|---|
| Vector search only | Splits or misreads rows, picks the wrong year, and cannot calculate reliably |
| SQL only | Cannot answer narrative questions; filings have no common schema; a table per upload does not scale |
| Hybrid | More moving parts, and a poor table card can hide a good table. Measured with retrieval checks in the eval set |

## 5. Table analysis: SQL through DuckDB

DuckDB runs inside `mcp`, the process that holds the tools. It is not a database server and holds nothing between requests: each query loads only the tables it needs, runs, and is discarded. Memory therefore follows the number of queries running at once, not the number of users or stored tables.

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
- Numbers typed into a statement are read from its parsed form and need a source like any other number (section 8). This also lets the agent calculate with values that are only in prose, without a table.

**Why not pandas.** SQL covers what this product needs: comparisons, growth, ratios, ranking, totals, joins across tables and basic statistics. Pandas needs generated Python, and running that safely needs an isolated sandbox. It is deferred until the eval set shows questions SQL cannot answer.

## 6. Qdrant

- One collection for all users. `user_id` is a keyword index with `is_tenant: true`, which stores each user's points together. Qdrant advises against one collection per tenant.
- `m: 0` and `payload_m: 16` build search graphs per user instead of one global graph, so search cost follows a user's own data more than total size.
- Search combines meaning (BGE-M3 vectors) and keywords (BM25, computed inside Qdrant, so no extra service). Each search supplies 50 candidates, merged by reciprocal rank fusion with keywords at half weight. How rare a word is counts only within the user's own passages.
- The collection is named after the embedding model that filled it, so vectors of two models never mix. To change the model, a second embedding service runs beside the first, `python -m docchat_worker.reindex` fills the new collection from stored text, and then the API and workers are pointed at it.
- Ownership is checked twice: as a filter in Qdrant, and again in Postgres when the passages are loaded.
- Payload indexes on `document_id`, `kind` (text, table or figure) and `content_key`, which finds the stored vector of an equal text.
- `qdrant-client` directly instead of `langchain-qdrant`, because we need control of tenant indexes, term statistics and shard keys.

**Growth path:** one node, then more shards and replicas, then tiered multitenancy (Qdrant 1.16+), where a large user moves to a dedicated shard and small users share one.

**How the setup was chosen.** 69 questions with known pages over six documents (499 pages, 1,456 chunks): a company filing, a web page, public guidance, a technical handbook, a research paper and scanned forms. The 17 questions on scanned forms were held out from tuning. A further 40 searches were for codes, such as part and section numbers, picked from the documents by pattern. Figures are the share with a right page in the top 1, 5 and 10.

| Setup | Tuning (52) | Held out (17) | Codes (40) |
|---|---|---|---|
| Meaning only | 79 / 100 / 100% | 88 / 94 / 94% | 25 / 45 / 47% |
| BM25 only | 60 / 87 / 90% | 88 / 88 / 88% | 65 / 88 / 93% |
| BGE-M3's own sparse vectors only | 63 / 87 / 94% | 53 / 71 / 71% | not run |
| **Meaning with BM25 at half weight** | 81 / 100 / 100% | 88 / 100 / 100% | 35 / 88 / 93% |

- On ordinary questions the keyword half changes little. It earns its place on exact codes, where meaning alone misses more than half.
- **No reranker.** `bge-reranker-v2-m3` (8-bit), reordering the top 10 of the meaning-only search, moved the tuning questions from 79 to 83% at rank 1 and from 100 to 98% in the top 5, and left the held-out ones unchanged. It took 3.5 s per search (p95 4.5 s) and 1.1 GB of memory on the CPU. The agent reads several passages, so the first rank matters less than the top 5.
- Through the running API the chosen setup gave 77 / 100 / 100% on the tuning questions and 88 / 100 / 100% on the held-out ones, with p50 40 ms and p95 105 ms including embedding the question. `evals/retrieval/run.py` repeats this.
- **Several years of one company are harder.** Three more annual reports were added (nine documents, 805 pages) without changing any setting. The questions above kept 100% in the top 5; rank 1 on the tuning questions went from 77 to 75%, partly because some were reworded to name their year. Of 24 new questions on several years, searched as one query, 75% had all their evidence in the top 5 and 88% in the top 10.
- The misses have one cause: the reports are nearly the same text, and one query cannot ask for several facts from several files. In a check of 14 such facts, naming the year in the query put 9 in the top 5; searching only that year's document put all 14 there. The agent therefore searches once per fact and picks the document first (section 8).
- The sets are small: one question is 2 points on the tuning set and 6 on the held-out one, so small differences between setups are noise.
- **Known limits:** the keyword half reduces words to their stem by English rules, so other languages rely more on meaning. A heading that the parser misses leaves the previous heading on the passages that follow.

**Speed.** The application's own search query, with generated vectors and real text, against one Qdrant limited to 512 MB on the 8 GB laptop. Embedding the question is not included. The index returned the same top 10 as an exact search in every case.

| Passages | Users | p50 / p95, one at a time | p50 / p95, 10 at once |
|---|---|---|---|
| 10,000 | 10 | 11 / 13 ms | 48 / 68 ms |
| 100,000 | 100 | 12 / 19 ms | 54 / 88 ms |
| 100,000, with one graph over all users as well | 100 | 12 / 18 ms | 54 / 88 ms |
| 100,000 | 1 | 17 / 20 ms | 71 / 102 ms |

- With 1,000 passages per user, per-user graphs were no faster than adding a global one. Qdrant used 202 MB instead of 323 MB afterwards.
- 512 MB is not enough for 500,000 passages: Qdrant ran out of memory during the bulk load. Search speed at that size was not measured, and neither was the memory it needs. Raise the limit before growing past 100,000.

## 7. Queue, events and files

- **Taskiq with Redis** for jobs: async-native, and Redis is already needed for rate limits and events. Postgres remains the source of truth, and a sweep in the worker requeues anything stuck. This is needed: `taskiq-redis` 1.2 reclaims a dead worker's jobs only after another new job arrives, so on a quiet system they would wait indefinitely.
- **Users take turns.** A document's pages are not all queued at once. Each user has at most `MAX_QUEUED_PAGES_PER_USER` pages queued or being parsed; each finished batch queues the next. A large upload therefore holds a few places in the queue, and another user's document waits behind a few batches rather than behind all of its pages. The limit must be at least the batch size times the parser processes, or one user alone leaves processes idle. Before this, an 80-page document put 20 batches ahead of everyone.
- **What the sweep requeues.** A page being parsed for longer than `STALE_AFTER` (15 minutes) belonged to a worker that stopped. A page waiting in the queue is left alone for `REQUEUE_AFTER` (an hour), because with the turns above a long wait means its message was lost, not that it is slow; requeueing every waiting page after 15 minutes would add copies to a long queue on every sweep. The stream keeps 10,000 messages, far more than the queued batches of all users.
- **Redis Streams for SSE.** Events have ids, so a browser reconnecting with `Last-Event-ID` receives what it missed from any API replica. Ingestion and answers use the same mechanism. Events expire after a day; a finished answer is then replayed from Postgres.
- **HTTP connections** between services are given up after 2 idle seconds. Our servers and httpx both use 5, so a request could be sent on a connection that was just closing. In a test aimed at that moment, 55 of 1,500 requests were lost, and none after the change.
- **SeaweedFS** (Apache-2.0, self-hosted, free) for uploaded files, page images and table files, through its own HTTP API. A plain folder would be simpler, but API and worker replicas on different machines could not share it, and Postgres would grow large and slow to back up.

## 8. Agent, citations and guardrails

LangChain `create_agent` on LangGraph. The API stores a question and hands it to `ai`, which answers in the background and publishes events. One run at a time per conversation, enforced by a unique index.

**Two graphs.** An outer graph holds the conversation in Postgres through `AsyncPostgresSaver`; an inner agent is created for each question and discarded. Only questions and verified answers are kept, never the text the tools returned. This keeps later turns small, and a deleted document does not live on in a checkpoint. The cost is that a follow-up question searches again. Older turns are summarised beyond a set size.

**Tools**: list documents, search documents, get page, describe table, query tables. They are served by `mcp` (section 9). The user id comes from the verified token and is not an argument. The model sees short ids (D1, S3, T4, Q2) that are valid for one question, so it cannot name a source it was not given. A question about several documents or periods is split into one search per fact, each limited to the document that holds it (measured in section 6).

A run has a fixed number of model calls, and on the last one the model must answer with what it has.

**Citation verification**

1. The model returns structured claims, each with source ids and, for text, an exact quote.
2. Each source must have been returned by a tool for this question.
3. Quotes must appear in the source. Every number in a claim must be in a cited source, allowing for rounding and for the scale of the table.
4. Numbers typed into a query must be in a cited source as well, or the calculation would prove nothing. Small whole numbers and powers of ten are allowed, as constants of a formula.
5. A failed claim gets one repair attempt, then is removed and logged. If nothing remains, the system refuses.

A citation opens the smallest region that holds the evidence: the quoted element, or the cells a value or calculation came from. An answer that covers only part of a question is marked `partly_answered` and names what is missing. If a document is still being processed, the answer says so instead of calling the information absent.

Claims are streamed **after** each one passes. Streaming raw tokens would show unverified numbers. The cost is a later first line, covered by progress events.

**What the checks do not prove**

- That prose was interpreted correctly, or that a correct number was given the right label: a real value from the wrong year passes if its source is cited. An MLflow judge measures this in phase 6.
- Scale, where a table does not state one. Then only the digits are compared.
- Numbers written as words, and scale words in languages other than English.

**Failures.** `ai` updates a heartbeat while it works. If it stops, another replica ends the question with an error after a minute, and the user can ask again. The same heartbeat notices a cancelled question. A failed or cancelled question leaves nothing in the conversation.

**Usage** is stored for each question: calls, tokens, cost and time. The daily limits read a separate table, so deleting a conversation does not reset them. Reading documents calls the paid model only for a document's details and for the regions a user asks for (section 1). Each of those runs is stored with its document and user: calls, tokens, cost and time. The document page shows the total, and the administrators' usage report adds it up per user. The rows keep the user when the document is deleted. The time of each page is stored, and the time of each stage is in its trace.

**Live results** on the 28 questions about several years of reports, GPT-6 Luna, 21 December 2026, last run:

| | Development (15) | Held out (13) |
|---|---|---|
| Right values, or a right refusal | 14 | 12 |

- The development miss gives a share of 7% as printed in the report, where the key expects 6.8%.
- The held-out miss should be a refusal. It is marked partly answered instead: it gives a related total and says the requested figure is not there.
- Results vary between runs. An earlier run missed a held-out question because values found in prose could not be calculated with. The tool was changed for that reason, so this question is no longer strictly held out.
- All 28 cost about $0.024. The median answer took 9 to 11 s with ten questions at a time, and longer when the machine was busy.

On 15 questions about other kinds of document, 14 cited the expected page. The other did not name a company, and the answer came from a different document that fits it.

**Coverage.** The answer states whether it covers all, part or none of the question. Facts that are only related to a missing answer do not make it partly answered: the system refuses instead, and names what is missing. "Partly answered" means some part of what was asked is answered.

**Quotes.** A quote may join exact parts of one source with an ellipsis; each part must be in the source. A quote that falls inside a table is cited as the cells of the numbers it states, in the quoted rows, so the reader sees the row and column a value came from. A number cannot be proven by the opening words of a document, or by its details: it must be cited to the page that prints it.

**Guardrail.** A relevance check runs before the agent, with low reasoning effort and structured output. It sees each document's details and first words, the passages a search for the question returns, and the conversation, so a follow-up is judged with its context. Documents' first words alone were not enough: two questions about facts deep inside a report were wrongly declined until the search passages were added. When in doubt it lets the question through, because a wrong refusal is worse than an answer that finds nothing. A declined question gets the status `declined` and a fixed reply. Measured over three runs of the evaluation set, it wrongly declined none of the 67 related questions and let none of the 7 unrelated ones through. It adds one model call per question. Tools are read-only, which limits the effect of instructions hidden in documents.

**Charts.** The model proposes a chart only as a choice: which query result, which kind (bar, stacked bar when a series column is given, grouped bar, line, area, point or donut) and which columns. Code builds the Vega-Lite specification from the stored rows, so the chart cannot show a value that is not in the cited data. It is refused if the result is not cited by a verified claim, was cut short, has too few rows to compare or too many to show, or names a missing or non-numeric column. The specification is stored with the answer and sent as its own event; the browser renders it. No generated code runs, and no image model is needed.

## 9. MCP and authorization

Official `mcp` SDK 2.4 over Streamable HTTP. Keycloak 26 signs users in and issues tokens; the API and the MCP server only verify them, against Keycloak's published keys.

```
web --token for docchat-api--> api --same token--> ai --token exchange--> Keycloak
                                                       |
                                                       +--token for docchat-mcp--> mcp
```

**Sign-in pages.** The realm uses the login theme in `keycloak/themes/docchat`, which extends Keycloak's own theme with a stylesheet only, so Keycloak upgrades keep their page templates. It carries the application's colours and its font files, served by Keycloak itself.

**Realm.** `keycloak/docchat-realm.json` is imported at start. Secrets and URLs in it are `${...}` placeholders filled from `.env`. Clients:

| Client | Kind | Used for |
|---|---|---|
| `docchat-web` | confidential, PKCE | browser sign-in through the web server (section 14) |
| `docchat-ai` | confidential | exchanging a user's token for an MCP token |
| `docchat-evaluation` | confidential, service account | the evaluation runners |

Roles: `user` (given to everyone by default) and `admin`. The API refuses a token without `user`.

**Audiences.** A token for the API carries the audience `docchat-api`, and also `docchat-ai`, because Keycloak only lets a client exchange a token issued for it. The MCP server accepts only `docchat-mcp`, so an API token sent to it is refused, and an MCP token cannot call the API.

**Token exchange.** `ai` receives the user's token from the API with each run, exchanges it once (Keycloak's standard token exchange, RFC 8693) for a token with audience `docchat-mcp`, and keeps one MCP session for the run. The user's token is never sent to the MCP server. Before using the new token, `ai` checks that its subject is the owner of the question; a token for another user ends the run with `sign_in_expired`.

**Scopes and roles per tool.**

| Tool | Needs |
|---|---|
| list documents, search, get page, get table, query tables | scope `documents:read` |
| usage report | scope `usage:read` and role `admin` |

`usage:read` is mapped to the `admin` role in Keycloak, so a user's exchanged token never contains it; the server also checks the role. Every tool reads the user id from the verified token and filters by it.

**Token lifetime.** An exchanged token never outlives the token it came from, and the SDK gives the client no readable reason when a call is refused mid-run. So tokens last 15 minutes, the API refuses a question with `sign_in_expiring` when the token has less than `QUESTION_TOKEN_SECONDS` (330 s) left, and `ai` refuses a run whose MCP token would expire before the run timeout. A token never expires during an answer.

**Failures.**

| Case | Result |
|---|---|
| no token, expired, wrong issuer, wrong audience, bad signature | 401 with a `WWW-Authenticate` challenge |
| valid token without the `user` role | 403 from the API |
| tool called without its scope or role | tool error, nothing returned |
| Keycloak cannot be reached | 503 from the API and the MCP server when checking a token; a run that cannot exchange its token fails with `sign_in_unavailable` |
| exchange refused | run fails with `sign_in_expired` |
| MCP server unreachable | run fails with `search_unavailable` |

Signing keys are cached; an unknown key id triggers at most one fetch per `AUTH_KEYS_REFRESH_SECONDS`, so forged tokens cannot make the service call Keycloak on every request.

**MCP server details.** Stateless HTTP with JSON responses, so any replica can serve any call. The server publishes its protected-resource metadata and checks that each token was issued for its own URL (`PUBLIC_URL`). Host headers are checked against `ALLOWED_HOSTS`. Tool results are typed models returned as structured content.

**Why these choices.**

- The agent connects through LangChain's own MCP support (`langchain[mcp]`, which uses FastMCP's client). It is marked beta. `langchain-mcp-adapters` still requires MCP SDK 1.x and would force a downgrade.
- Keycloak's MCP guide still marks resource indicators (RFC 8707) and Client ID Metadata Documents as experimental. We use neither: our clients are pre-registered, and an audience mapper ties tokens to the MCP server. Third-party MCP clients would need those features enabled.
- Token exchange instead of client credentials: an MCP token obtained by `ai` for itself would not name the user, and the user id would have to be passed as an argument the model could change.
- Integration tests create real users in Keycloak as service-account clients through its admin API, so every failure case runs against the real server.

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

BGE-M3 ranks slightly better, is multilingual, and can also produce its own sparse vectors. The quality gap is small and may be partly noise. Its extra cost is modest because parsing takes about 3 s per page and embedding about 1 s. Nomic remains the fallback if memory is the limit. The BM25 figures here use untuned settings on whole pages; section 6 has the comparison on real chunks.

Workers and everything that searches need embeddings. They call one shared embedding service, so the model is loaded once. It also counts tokens, so only this service knows the model. A text above its limit is refused instead of being cut silently.

**LLM: GPT-6 Luna** ($0.10 in / $0.50 out per 1M tokens), which supports structured outputs, tools, streaming and image input. Measured on the questions in section 8, one costs about $0.001, because most input is repeated between calls and billed at the cached price of $0.01.

Luna accepts tools together with reasoning only through the Responses API. We send `store=false`, so no conversation is stored there for later calls, and pass its encrypted reasoning back between calls. Questions and what the tools return for them (passages, pages, table rows) are sent to OpenAI. So are, from the worker, the text of each document's first pages, from which its details are read, and crops of page images when a user asks for regions to be read (section 1).

**Document details.** The worker reads the facts that identify a document from the text of its first pages: title, kind of document, dates and period, organisations, people, places and identifiers. They are stored as name and value pairs with their page. A value is kept only if its words appear in that order on the page given; figure descriptions, which the model wrote, are not part of that text. The agent sees the details when it lists documents, which helps it choose between, for example, several years of the same report; the guardrail sees them too. They are read once per document, also when its pages are reused, because one call on a few pages costs little (about 3,000 tokens in and a few hundred out). They are not read again when tables are rebuilt after a reading of regions. They are kept in Postgres only: they describe a whole document, which helps choose between documents but not find a passage, and the pages they come from are already searchable.

The model name comes from settings. All calls, from `ai` and from the workers, pass through one limiter in Redis that every replica shares; it lives in the core package for that reason. Its defaults, 300 requests and 400K tokens a minute, are deliberately low: set them to the limits of the account, because about ten questions at once already wait for them. The brief asks for a design that respects free-tier limits, and the same limiter and budgets provide that. Free tiers were considered and not chosen: Gemini Flash allows about 20 requests a day (third-party reading), and Groq's 8K tokens per minute is too small for document context.

## 11. Observability and evaluation

MLflow 3.19 with its own database in Postgres. Traces cover ingestion, grouped by document, and answers, grouped by conversation, with every model and tool call. They start in `worker` and `ai`; the API does no work worth tracing. Tracing never stops the product: without MLflow, answers continue untraced. Traces contain questions and document text, so MLflow must stay as private as the database. Its background job workers are off, which halves its memory to about 390 MB. Postgres holds per-document and per-query totals for the product UI.

Each answer trace records `pages_seen`: the pages whose content a tool returned. It separates "search never found the page" from "the page was found but misread".

### Evaluation

`uv run python -m evals.answers.run FOLDER --repeat N` uploads the corpus (checked by SHA-256), asks every question through the running API as a dedicated evaluation user, scores the answers with `mlflow.genai.evaluate`, logs a run and a Markdown report per repeat, and exits non-zero if any question fails. Questions are an MLflow dataset named by the hash of the question file, so a changed question set is a new dataset. MLflow sits in its own dependency group, kept out of the service images.

- **Corpus.** 13 documents in `evals/retrieval/documents.json`, with source, licence and hash: company filings (5, 38%), research papers, public guidance, a technical handbook, government statistics, scanned forms and a web page. The files are not in the repository.
- **Questions.** 74 in `evals/answers/questions.json`: lookups, calculations, comparisons across years and documents, trends, narrative, multi-turn follow-ups (earlier turns are asked first in the same conversation), false premises, unanswerable, and 7 that have nothing to do with the documents, which the guardrail must decline. 36 are held out and reported separately; scanned forms are held out entirely. Every question is tagged with its kind of document, and results are reported by split and by kind.
- **Deterministic checks decide pass or fail.** Each expected value must be stated within its tolerance; a number printed with a scale word ("97.0 billion") may be rounded to its printed precision. Each evidence group must be cited on at least one of its pages; a group lists every page that states the fact, so a correct citation from another document is accepted. Unanswerable questions must be refused, answerable ones must not be, and only unrelated ones may be declined.
- **Judges** report groundedness and completeness but do not decide pass or fail. Groundedness sees each claim with its cited evidence as the reader would: file and page, quote, table title, scale and cells, and any calculation. Completeness sees the question and the facts expected. The judge is the same model as the one answering, which may share its blind spots; the reports show each rationale so a person can check a sample. On the baseline, a person agreed with two of three sampled "not grounded" verdicts; the third asked a quote to repeat a year that its document gives in its own context.
- **Cause of failure** is assigned by rule, in order: a service error; a related question declined or an unrelated one answered (`guardrail`); claims removed by verification (`verification`); an expected value missing from the parsed text of its pages (`table` if those pages have tables, else `parsing`); an expected page never returned to the model (`retrieval`); otherwise `reasoning`. The rule is a first sort; table header errors show up as `reasoning` because the wrong value is in the parsed text.
- **Variance.** `--repeat` runs the set again and lists the questions whose outcome changed between runs.
- **Cost.** One run uses about 1.5 million model tokens, mostly cached, and costs about $0.06, so the evaluation user needs higher `DAILY_TOKENS_PER_USER` and `DAILY_QUESTIONS_PER_USER`.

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

All configurable. A limit that is reached returns HTTP 429 with a code, a message and, for the daily limits, when it resets.

| Limit | Default | Checked by |
|---|---|---|
| File size | 50 MB | API, while the upload streams |
| Documents per user | 200 | API |
| Documents being processed per user | 5 | API |
| Pages per user, all documents together | 10,000 | worker, once the page count is known |
| Questions per user in 24 hours | 300 | API |
| Model tokens per user in 24 hours | 2 million | API, from stored usage |
| Model requests and tokens per minute, whole account | 300 and 400K | shared limiter (section 10) |

- The daily limits are rolling 24-hour windows. The reset time given is when enough of the questions or tokens in the window have left it, so it is exact rather than midnight.
- Checks and writes for one user run under a Postgres advisory lock on the user id, held for the transaction. Without it, simultaneous uploads or questions could all pass the check before any of them is written. Tests send requests at once and confirm that exactly the allowed number succeed.
- A question reserves its usage row in the same transaction as the check, so it counts before it is answered. A question that cannot be queued gives the row back.
- A document is counted against the page limit when the worker has counted its pages. An HTML file counts as one page until it is rendered, because its page count is not known before. A document over the limit fails with `page_limit_reached`, and its pages are not parsed.
- The per-user token limit counts answering only. Reading documents (vision and details) is not charged to the user; the account-wide limiter covers it.

## 14. Web application

Next.js 16 (App Router) with shadcn/ui on Base UI, TanStack Query for server state, react-pdf for PDFs and Vega-Lite for charts.

**Sign-in through the web server.** The browser never holds a token. The `docchat-web` client is confidential: the web server runs the authorization-code flow with PKCE, keeps the tokens in Redis (database 1, key = hash of a random cookie id, for `SESSION_SECONDS`) and gives the browser only an httpOnly cookie. Every API call goes through `/api/...` on the web server, which adds the token and streams the request and response, uploads and SSE included. A script running in the page has no token to read, and the API checks tokens exactly as before.

- Tokens are refreshed when less than `REFRESH_BEFORE_SECONDS` (420 s) remain, which is longer than the 330 s the API needs before it accepts a question (section 9). Concurrent requests share one refresh.
- A refresh that Keycloak refuses ends the session; the API call then returns 401 `signed_out` and the page sends the user to sign in again.
- Sign-out is a POST that removes the session and ends the Keycloak session.
- Libraries checked: `openid-client` 6 is maintained and certified; Auth.js v5 was still beta, and would have put tokens in an encrypted cookie that grows with each token.

**One address.** Caddy (`site`) serves the application and Keycloak's `/realms` and `/resources` paths at `SITE_URL`, so tokens name one issuer for the browser, the API and the MCP server, and one certificate covers both. Keycloak reaches services inside Docker by its internal name (`KC_HOSTNAME_BACKCHANNEL_DYNAMIC`), and its admin console is published only on this machine. Changing `SITE_URL` changes the redirect addresses in the realm, so the realm must be imported again.

**Types from the API.** The API's OpenAPI schema is committed as `web/openapi.json`, and `openapi-typescript` generates `web/lib/api/schema.d.ts` from it. FastAPI does not describe what an SSE stream sends, so the API adds a schema for each stream: a list of event names, each with the model its data holds. The web app maps those names to handlers, and a missing name fails the type check. A test fails when the committed schema differs from the API's.

**Progress.** A document's page streams its events over SSE and resumes with `Last-Event-ID`. The library does not open a stream per document: browsers allow six HTTP/1.1 connections per address, and a library with several documents being read would use them all. It reloads the list every `NEXT_PUBLIC_LIBRARY_REFRESH_MS` while any document is being read.

**Viewer.** PDFs are drawn by react-pdf from the original file; HTML and image files show the page images made while reading them. Regions are fractions of the upright page, so the viewer turns a PDF page by its own rotation plus the turn the worker applied before reading, and highlights land on the same place.

**Reading regions.** The Issues tab shows how many regions the vision model could read and what that would cost, with one button for all of them and one on each issue that names regions. Both ask for confirmation, saying what is sent to the provider and that the document cannot be asked about until it is rebuilt. The cost of the model's work on a document is shown beside its size and date.

**States.** Every stage, refusal, partial answer, failed page, limit (with its reset time), lost connection and sign-in expiry has its own message. The chat sits beside the viewer on wide screens; on narrow screens conversations and sources open as sheets.
