# Product and engineering spec

This records what the system must do. `ARCHITECTURE.md` records how. Items marked **[brief]** come from `requirements.md`; the rest are additions by the project owner.

## Goal

A user uploads complex documents, watches them being processed, then asks questions in a multi-turn chat. Answers may combine prose, tables, figures and scanned pages from several documents. Each claim is cited to a page and region, and the system says so when the documents do not contain the answer.

## 1. Ingestion

- PDFs with multi-column text, complex tables, charts and scanned pages. **[brief]**
- Asynchronous, with visible stages and checkpoints. A retry resumes at the failed page, not page 1. **[brief]**
- Nothing is dropped silently: split tables, bad OCR and unparseable regions are flagged in the UI and logs. **[brief]**
- Uploads are PDFs and images. HTML filings for the test corpus are converted to PDF beforehand.
- Open-source parser, with a specialised path only where one parser is not good enough.
- Reject corrupt or encrypted files and skip blank pages before expensive work.
- Reuse earlier work at document, page and chunk level, across users. If one page changes, such as a signature page, only that page is processed again.
- Configurable upload limits per user.

## 2. Retrieval and tables

- Handle both exact numeric lookups and open-ended questions. **[brief]**
- Tables are stored once in a queryable form, without creating database tables per user or document.
- Table metadata is searchable, so the agent can find a table and then analyse it with SQL tools. Python analysis comes later, if evaluation shows a need.
- Qdrant is the vector store, with per-user filtering, metadata filtering and sparse vectors where they help.
- Show how latency behaves as data grows, and how the collection is sharded.

## 3. Question answering

- One or many documents per question. **[brief]**
- Every fact or number cites document, page and region or table. **[brief]**
- Explicit refusal when evidence is insufficient. **[brief]**
- An agent chooses its next step from the available tools.
- Conversation state persists through the LangGraph Postgres checkpointer.
- Unrelated questions are declined by a guardrail.
- Charts appear in the answer when the analysis benefits from one.

## 4. Services

- Dockerised services: an API service that clients talk to, an AI service behind it, and ingestion workers that scale independently.
- An MCP server exposes the analysis tools, with Keycloak for sign-in, OAuth and role-based access.
- SSE reports progress for both ingestion and answering.
- Many users can chat at the same time.
- APIs documented with OpenAPI.

## 5. Observability and evaluation

- Track tokens, processing time and failure rate per document and per query. **[brief]**
- Stay within free-tier request and token limits. **[brief]**
- MLflow holds traces, conversation sessions, eval datasets and judge results.
- At least 10 automated pass/fail questions: table lookups, cross-document comparisons and unanswerable questions. **[brief]**

## 6. Frontend (after the backend)

- Next.js, talking only to the API service.
- Document library with status, page counts, extracted tables and entities, failures and retry. **[brief]**
- Split-screen chat and document viewer. Clicking a citation opens the page and highlights the region. **[brief]**

## 7. Data

- SEC 10-K filings as the main corpus, plus scanned pages and complex table images. **[brief]**

## Delivery order

1. **Foundation:** uv workspace, Compose, settings, database schema, sign-in.
2. **Ingestion:** validation, page checkpoints, parsing, table stitching, flags, deduplication, SSE progress.
3. **Retrieval:** chunking, embeddings, Qdrant hybrid search, table catalog, latency benchmark.
4. **Answering:** MCP tools, agent, citation verification, refusal, guardrail, charts, SSE.
5. **Evaluation:** datasets, deterministic checks, judges, MLflow reports.
6. **Frontend**, then **hosting**.

A stage is finished when its behaviour has been run end to end, including its failure cases.
