# **Multi-Modal Document ETL & Citation-Verified Q&A System**

## **Context & Problem Statement**

Organizations sit on thousands of complex, unstructured documents—annual financial filings, technical manuals, and compliance reports—containing dense prose, multi-page tables, charts, and scanned appendices. Users need to ask both **analytical/quantitative questions** (e.g., *"Compare R&D spending across 2021 and 2022 for these three companies"*) and **qualitative questions** (e.g., *"What supply chain risks were disclosed?"*)—and trust that every answer is strictly grounded in the source files.

Build a fault-tolerant document ingestion and Q&A platform that turns messy, multi-modal documents into a reliable, citation-verified knowledge system.

## **Core Functional Requirements**

1.  **Resilient Document Ingestion (ETL)**

- Support uploading large, multi-page PDFs containing mixed content: multi-column text, complex tables, embedded charts/figures, and occasional scanned pages.

- Ingestion must run asynchronously with clear stage tracking and **checkpointed recovery**: if processing fails partway through a 50-page document (e.g., due to an API rate limit or timeout), retrying must resume from the failed unit rather than restarting from page 1.

2.  **Data Modeling & Retrieval Strategy (Open Design)**

- Decide how extracted content—structured tables, prose, and visual elements—should be modeled, indexed, and queried in your database.

- *Design Challenge:* Should everything be chunked for semantic retrieval, parsed into relational tables for dynamic query generation (e.g., SQL), or handled through a hybrid approach? You must choose the strategy that best handles both exact numerical/tabular queries and open-ended narrative questions, and defend your choice.

3.  **Citation-Verified Q&A**

- Support natural-language queries across single or multiple uploaded documents.

- **Strict Grounding:** Every factual claim or number in a response must cite the exact source document, page number, and region/table.

- **Refusal Behavior:** If the uploaded documents do not contain enough information to answer a question, the system must explicitly state that it cannot answer rather than guessing.

4.  **Interactive Frontend**

- Document library showing ingestion status, page counts, extracted tables/entities, and failure/retry controls.

- Split-screen Q&A workspace: answers stream in alongside an embedded document viewer. Clicking any inline citation must jump directly to the cited page and highlight the supporting region or table.

## **Non-Functional & System Design Constraints**

- **Rate-Limit & Cost Awareness:** Design for free-tier AI APIs (Groq, OpenRouter, Gemini free tier, etc.) with strict RPM/TPM limits. Track token usage, processing time, and failure rates per document and per query.

- **No Silent Data Loss:** Tables split across page breaks, malformed OCR, or unparseable sections must be flagged in the UI/logs rather than silently dropped.

- **Scalability:** Your architecture should explain how ingestion workers scale horizontally and how query latency remains predictable as the document corpus grows.

## **Public Datasets (Resources)**

Select a realistic subset (e.g., 5–15 multi-page documents) from these public datasets:

- **SEC EDGAR 10-K Filings (Financial Reports & Tables):** https://huggingface.co/datasets/TeraflopAI/SEC-EDGAR (or https://huggingface.co/datasets/jlohding/sp500-edgar-10k)

- **PubTabNet (Document Images with Complex Tables):** https://huggingface.co/datasets/ajimeno/PubTabNet

- **DocVQA (Scanned Document Visual Q&A):** https://huggingface.co/datasets/nielsr/docvqa

## **Deliverables**

5.  **Working Application (Local & Optional Live Deployment):** Frontend, Backend, Database, and background worker pipeline runnable locally. You may also deploy the system for evaluation on Vercel, Netlify, Cloudflare, or similar free/basic hosting platforms (ensure multi-page ingestion and background jobs work reliably within your chosen platform's limits).

6.  **Architecture & Trade-off Document (\`ARCHITECTURE.md\`):**

- Justify your storage and retrieval design (e.g., relational/SQL vs. vector/chunking vs. hybrid) with concrete failure modes for each.

- Explain your checkpointing, retry, and citation-verification mechanisms.

7.  **Evaluation Suite:** A set of 10+ test questions (including quantitative table lookups, cross-document comparisons, and unanswerable "trap" questions) with automated pass/fail checks.
