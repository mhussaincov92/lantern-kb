# Hybrid retrieval and reranking — implementation handoff

> **Status:** design/implementation plan only. No hybrid retrieval, FTS5 index, RRF fusion, or reranker is implemented by this document.
>
> **Code inspected:** `fix/warn-open-network-listener` at `6338fe3aef106ad4fe29f97e315ef1111872e3c5`.
>
> **Scope:** improve the proxy's document retrieval before changing the Android client or Lantern-facing API. Keep SQLite as the authoritative store and preserve the current Ollama/proxy arrangement.

## 1. Current implementation: what is already present

The repository already has a working semantic RAG pipeline. This is an enhancement to that pipeline, not a replacement or a rewrite.

| Capability | Current state |
|---|---|
| Permanent knowledge store | SQLite is authoritative for imported document text, chunk metadata and embeddings. Source-file absence does not delete imported knowledge. |
| Chunk metadata | `chunks` stores `document_id`, `chunk_number`, `start_offset`, `end_offset`, embedding BLOB and `embedding_model`. Chunk text is recovered from the document using offsets rather than duplicated in the ordinary chunks table. |
| Embeddings | Document chunks are embedded through the configured Ollama embedding model. The query is embedded for each retrieval request. |
| Vector cache | Startup loads model-specific vectors from SQLite into a validated, immutable, normalised float32 matrix, with parallel chunk/document/offset metadata. The cache is disposable and rebuildable from SQLite. |
| Semantic ranking | `_search_cache()` computes cosine similarity using the matrix/query-vector dot product, selects the highest-scoring rows and applies the configured `minimum_similarity` threshold. |
| Context construction | The final selected excerpts are fetched from SQLite with `substr(extracted_text, ...)`; the proxy adds source filename and section/chunk number to each passage. This avoids loading whole source documents for every result. |
| Async chat path | `retrieve_async()` uses cancellable async query embedding and runs local vector search off the event loop. Retrieved passages are injected as a separate proxy-generated system message; the client's original message is not rewritten. |
| Existing tests | The suite covers cache-generation validation/lifecycle, vector retrieval and bounded excerpt reads, document ingestion/persistence, API streaming and other proxy behaviour. |

### What is not present

The inspected branch has no:

- SQLite FTS5 virtual table or other persistent lexical/keyword index.
- BM25 or equivalent lexical ranking.
- Hybrid candidate merge between lexical and semantic results.
- Reciprocal Rank Fusion (RRF), weighted fusion or another score/rank normalisation stage.
- Second-stage cross-encoder or other dedicated reranker.
- Retrieval evaluation corpus/benchmark comparing semantic-only, lexical-only and hybrid results.

The schema initialisation creates the ordinary `documents`, `source_files` and `chunks` tables plus normal indexes. The Python source has no FTS5, `MATCH`, `bm25`, keyword-ranking or reranker path. The current retrieval defaults include `minimum_similarity = 0.42` and `top_k = 5`; they are semantic-only settings, not hybrid-ranking settings.

The project dependencies currently include FastAPI/Uvicorn, Requests, HTTPX, NumPy, pypdf and python-docx. No reranking library/model is currently part of the runtime. FTS5 is a SQLite capability rather than a Python package dependency, but the actual bundled/runtime SQLite build must be feature-probed because FTS5 can be omitted from a custom SQLite build.

## 2. Recommended target pipeline

For each user query:

1. Clean and validate the query once. Keep the current behaviour of not logging private query text.
2. Run **semantic candidate retrieval** against the existing immutable vector cache. Retrieve a configurable candidate pool, not just the final five passages.
3. Run **lexical candidate retrieval** against a new SQLite FTS5 index. Rank those candidates with BM25 (lower BM25 values are better in SQLite FTS5).
4. Merge the two ranked lists by stable chunk identity using **Reciprocal Rank Fusion (RRF)**. Do not add raw cosine scores to raw BM25 scores: they have different scales and meanings.
5. Optionally pass the fused shortlist through a local reranker.
6. Select the final configured number of passages, fetch only those excerpts from SQLite, and preserve the existing source filename/section attribution and context-injection contract.

Conceptual flow:

```text
                         query
                           |
                 +---------+---------+
                 |                   |
          query embedding        FTS5 MATCH
                 |                   |
          vector top-N           lexical top-N
                 |                   |
                 +---------+---------+
                           |
                     RRF fusion
                           |
                 optional local reranker
                           |
                  final top-K passages
                           |
             SQLite excerpt + source metadata
                           |
                existing chat context injection
```

The first release should make FTS5 + RRF useful without requiring a reranker. Treat reranking as a separately measurable, optional second stage.

## 3. Implementation order — one focused step at a time

### Step 0 — establish a retrieval baseline

Before changing results, add a small deterministic offline evaluation harness.

- Create a labelled set of representative questions and relevant source/chunk identities from a disposable test database. Include both conceptual questions and exact-identifier questions.
- Include realistic technical strings and punctuation, for example `X1P42100`, `qcvss8380_pa.mbn`, `17cb:1107` and `qcom_q6v5_pas`, as well as ordinary prose queries.
- Record the current semantic-only result order and baseline metrics. Useful metrics are Recall@5/10, MRR and nDCG@5, plus retrieval latency.
- Keep the tests offline: use synthetic vectors or mocked embedding responses and temporary SQLite databases. Do not contact the live Acer database or Ollama in unit tests.

**Exit condition:** there is a repeatable baseline that demonstrates the kinds of queries semantic-only retrieval gets wrong and can be used to judge whether the new stages improve them.

### Step 1 — add a derived FTS5 index in SQLite

- Add a versioned, non-destructive schema migration that creates an FTS5 virtual table for chunk text.
- Use the existing chunk offsets to derive the indexed text from `documents.extracted_text`. The normal `chunks` table does not currently hold a chunk-text column.
- Associate each FTS row with its stable `chunks.id` (for example, as the FTS rowid) and retain enough unindexed metadata to restrict results to the active embedding-model generation and recover source/chunk identity.
- Account for the fact that the same logical passage can have multiple rows in `chunks` when embeddings are stored for different models. Search only the active model's matching chunk rows, or adopt a separate model-independent passage identity; do not return duplicate passages just because more than one embedding model has been used.
- Backfill the lexical index from the **existing SQLite documents and chunks**. Do not require original source files, document re-import or embedding regeneration to create the FTS index.
- Make backfill idempotent and restart-safe. Use bounded batches and transactions so a failed migration can resume without losing the existing database.
- Keep FTS synchronised with new/rebuilt chunk rows during explicit `/reindex`. Any updates/deletes to indexed chunk rows must update the derived index in the same transaction, or through a clearly tested transactional maintenance path.
- Probe FTS5 availability. If the running SQLite build lacks it, report a clear capability/readiness diagnostic and preserve the existing semantic-only path rather than crashing or damaging the knowledge database.

**Important storage rule:** SQLite remains authoritative for imported text, chunks and embeddings. FTS5 is a derived search index that can be rebuilt from those records. Never clear or recreate the knowledge database merely to introduce or repair FTS.

### Step 2 — implement lexical retrieval

- Add a small, isolated FTS search function that returns chunk IDs/ranks and the metadata needed for fusion.
- Use bound SQL parameters and safely construct FTS query expressions. Parameter binding prevents SQL injection, but FTS itself has query syntax; malformed punctuation, quotes and operator-like user input must be handled without turning an ordinary question into a query error.
- Design/test tokenisation for technical identifiers containing punctuation such as dots, colons, underscores, slashes and hyphens. The default tokenizer may split some identifiers; verify the chosen FTS5 tokenizer/options against the evaluation examples rather than assuming exact identifiers will work.
- Return no results cleanly for empty, very short, stop-word-only or malformed lexical queries. A lexical miss must not suppress semantic retrieval.
- Keep lexical candidate limits bounded and make database access safe under concurrent chat requests.

**Exit condition:** exact terms and technical identifiers can retrieve their matching chunks even when their embedding similarity is weak, with no regression to ordinary prose retrieval.

### Step 3 — fuse lexical and semantic rankings with RRF

- Retrieve separate configurable candidate pools from semantic search and FTS5. Initial values such as 20–30 candidates per retriever are starting points for measurement, not fixed requirements.
- Merge on stable passage/chunk identity and de-duplicate overlaps.
- Implement standard RRF, for example `score(d) = sum(1 / (k + rank_i(d)))`, with a configurable RRF constant and optional retriever weights only if evaluation justifies them.
- Keep cosine similarity and BM25 as diagnostics; do not compare or directly sum their raw scores.
- Do not apply the existing `minimum_similarity` value to the fused RRF score. It is a cosine threshold and RRF is a rank-fusion score. Define clearly whether it filters semantic candidates, is retained for semantic-only fallback, or is replaced by independently named settings.
- Make final `top_k`, semantic candidate count, lexical candidate count and fused candidate count explicit configuration values with validation and safe defaults.
- Preserve chunk IDs, document IDs, offsets, filename and section number through every ranking stage so final excerpts and source labels remain correct.

Where practical, start lexical search and query embedding concurrently in the async retrieval path. Keep blocking SQLite/NumPy work off the event loop, preserve downstream cancellation behaviour, and keep candidate memory bounded.

**Exit condition:** hybrid retrieval improves the labelled evaluation set, especially exact-identifier queries, without losing semantic results or producing duplicate passages.

### Step 4 — evaluate and tune the hybrid stage

Compare semantic-only, lexical-only and RRF on the same labelled queries. Record Recall@5/10, MRR, nDCG@5, p50/p95 retrieval latency, candidate counts and memory. Tune candidate-pool sizes and RRF settings from measured results rather than intuition.

Add regression coverage for:

- Existing SQLite database migration with previously imported records.
- FTS backfill after source files have moved or been deleted.
- Restart part-way through FTS backfill and successful continuation.
- Explicit reindex adding/changing chunks and keeping FTS in sync.
- Embedding-model changes and multiple model-specific chunk rows without duplicates.
- Exact technical identifiers, punctuation, Unicode and ordinary natural-language questions.
- Empty/malformed lexical queries and lexical no-hit fallback.
- Concurrent requests, bounded result counts, cancellation and source excerpt attribution.
- FTS5-unavailable behaviour and semantic-only fallback.
- Query privacy: do not log raw user query text.

### Step 5 — add an optional local reranker only if the hybrid benchmark warrants it

- Prefer a small local cross-encoder/reranker that scores each query-passage pair. It should reorder the fused shortlist, not scan the full database.
- Keep the reranker optional and disabled by default until the target Acer/Windows host has been measured for RAM use and latency.
- Do not make an online API, cloud service, model download at startup, or generative chat-model call a requirement for normal retrieval.
- Define a provider interface/configuration so the reranker can be swapped without changing Lantern's API or the FTS/vector stores.
- If the configured reranker is unavailable, times out or fails, fall back to the valid RRF ranking and report the failure diagnostically. A reranker failure must not make all knowledge retrieval unavailable.
- Benchmark the end-to-end cost and quality against RRF alone. Keep it only if its quality improvement justifies its resource cost.

**Exit condition:** the optional stage demonstrably improves ranking quality on the labelled set while staying inside an agreed memory/latency budget.

## 4. Compatibility and non-negotiable constraints

- Keep Ollama directly available on `127.0.0.1:11434`; keep the Python proxy on its configured port (normally `:8080`).
- Do not change the Lantern-facing `GET /v1/models`, `POST /v1/chat/completions` or `POST /reindex` contracts for this work.
- Do not add client-side retrieval requirements to the Android app. Hybrid retrieval belongs inside the proxy.
- Preserve streaming, upstream cancellation, request options, multimodal message parts and current context injection behaviour.
- Preserve SQLite as the permanent store. Never delete imported knowledge when source files disappear.
- Do not require a complete re-import or re-embedding just to build/repair the lexical index.
- Keep database migration non-destructive, transactional, bounded and covered by offline tests.
- Keep current source citations (filename and section/chunk) attached through fusion and reranking.
- Keep raw query text out of logs.
- Do not make reranking a mandatory memory/latency burden on a 16 GB host.

## 5. Suggested configuration shape

Names are illustrative; settle them during implementation and document defaults/validation:

```json
{
  "retrieval": {
    "top_k": 5,
    "semantic_candidate_k": 30,
    "lexical_candidate_k": 30,
    "hybrid_candidate_k": 20,
    "rrf_constant": 60,
    "semantic_weight": 1.0,
    "lexical_weight": 1.0,
    "reranker": {
      "enabled": false,
      "provider": "local",
      "model": ""
    }
  }
}
```

Existing configuration files must continue to work without manually adding these fields. Defaults and validation belong in the current config-loading/merge path. Do not silently reinterpret the existing `minimum_similarity` value as an RRF threshold.

## 6. Completion criteria

The first meaningful delivery is **FTS5 + RRF**, not the reranker. It is complete when:

1. Existing SQLite databases acquire a working FTS index from their existing stored chunks without source re-import or re-embedding.
2. New and changed chunks remain synchronised with the FTS index through explicit reindex.
3. Semantic and lexical candidates are fused by RRF with bounded memory and stable de-duplication.
4. The labelled offline benchmark shows a measurable improvement over semantic-only retrieval, including exact-identifier questions, without unacceptable regression on conceptual questions.
5. Existing Lantern API, streaming, cancellation, source attribution and SQLite durability tests still pass.
6. FTS capability failures degrade safely to semantic-only retrieval and are visible in diagnostics.
7. Documentation explains the derived index, migration/rebuild behaviour and configuration.

Only after those criteria pass should the next task evaluate a local reranker.

---

**Recommended immediate next task:** implement Step 0 (the offline retrieval evaluation harness) and review the FTS5 schema/backfill design before changing the live retrieval path. Do not combine all phases into one large change.
