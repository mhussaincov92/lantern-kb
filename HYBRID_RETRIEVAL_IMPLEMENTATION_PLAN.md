# Hybrid retrieval and reranking — implementation plan

> **Status (2026-12-26):** Phase 0 benchmark harness is the first implementation task. FTS5, BM25, RRF and reranking are not yet implemented.
>
> **Working branch:** `feature/hybrid-retrieval`, created from `feature/automatic-corpus-maintenance` at `220d820d11325a8502dceac1b61d2aa28e2a96ea`.
>
> **Base verification:** Windows Python 3.11 tests and the Windows PyInstaller package smoke workflow passed on the base commit (Actions run 51941786104). This is a baseline, not a verification of hybrid retrieval.
>
> **Scope:** improve retrieval inside the Python proxy only. Keep SQLite as the permanent knowledge store, keep Ollama direct on `:11434`, keep the Lantern-compatible proxy on its configured port (normally `:8080`), and preserve the current HTTP API and Android client contract.
>
> **Safety boundary:** no connection to, migration of, or write access to the user's live Acer database during implementation or CI. All tests use disposable temporary databases and synthetic passages. No PR merge, release, or live-install replacement is part of this work.

---

## 1. What exists today — verified against the current feature branch

The work is an enhancement to the existing retrieval path, not a new RAG implementation.

| Area | Current implementation |
|---|---|
| Permanent store | SQLite stores imported document text, source-file metadata, chunks and embedding BLOBs. Missing source files do not delete the imported document text. |
| Tables | `documents`, `source_files` and `chunks`; chunk rows are unique by `(document_id, chunk_number, embedding_model)`. |
| Chunk text | The ordinary `chunks` table stores character offsets, not a duplicate chunk-text column. The final passage is read with SQLite `substr(extracted_text, start, length)`. |
| Embeddings | Each chunk row belongs to an embedding model. Multiple model-specific rows for the same logical passage can coexist. |
| Cache | Startup builds a validated, immutable, normalised float32 matrix from SQLite for the configured embedding model. Its parallel metadata contains chunk IDs, document IDs, chunk numbers and offsets. The cache is disposable and rebuildable. |
| Semantic ranking | `_search_cache()` computes cosine similarity using the matrix/query-vector dot product, selects the highest-scoring rows and applies `minimum_similarity`. |
| Async request path | `retrieve_async()` obtains a query embedding asynchronously, then runs local vector search off the event loop. |
| Context injection | Only the final selected excerpts are read from SQLite and formatted with source filename and section/chunk number. Existing context injection does not rewrite the user's original message. |
| API contract | `GET /v1/models`, `POST /v1/chat/completions`, `POST /reindex` and `GET /health`. Streaming, cancellation and multimodal request handling are already covered by tests. |
| Dependencies | FastAPI/Uvicorn, Requests, HTTPX, NumPy, pypdf and python-docx. No external search service or reranking dependency is present. |

There is currently no FTS5 index, BM25 lexical retrieval, semantic/lexical fusion, RRF stage, reranker, or labelled retrieval-quality benchmark.

### Source-level constraints carried into the design

1. `chunks.id` is model-row identity, not a model-independent logical passage ID. Do not assume that one logical passage has only one row in `chunks`.
2. The cache is built for one configured embedding model. Lexical rows must map to the same active passage spans, and multiple embedding models must not cause duplicate results.
3. The authoritative text is `documents.extracted_text`. FTS backfill must work if every original source document has been moved or deleted.
4. `_flush_chunk_batch()` upserts chunk rows in small transactions. `_prune_obsolete_chunks_if_complete()` removes obsolete rows only after a complete replacement set validates. Any FTS synchronisation must respect these write paths and be atomic with the corresponding chunk changes.
5. `minimum_similarity` is a cosine-similarity threshold. It must never be reused as a threshold against BM25 or an RRF score.
6. The existing final excerpt read is deliberately bounded. Hybrid retrieval must not start loading complete document text into Python for every chat query.
7. Query text is private. Logs may record timings, candidate counts, index state and score/rank diagnostics, but must not record raw user queries.

---

## 2. Target retrieval pipeline

For each incoming user query:

1. Apply the existing query clean-up and minimum-length validation once.
2. Start semantic candidate retrieval using the current configured Ollama embedding model and immutable vector cache.
3. Run lexical candidate retrieval against a local SQLite FTS5 index; rank lexical matches with SQLite BM25 (lower BM25 values are better).
4. Merge both ordered candidate lists using Reciprocal Rank Fusion (RRF), keyed by stable passage identity.
5. Select the final `top_k` passages.
6. Fetch only those passages from `documents.extracted_text` using the current offset-based `substr` query.
7. Preserve existing source attribution and context-injection behaviour.

```text
                              user query
                                  |
                    +-------------+-------------+
                    |                           |
             async query embedding         SQLite FTS5 MATCH
                    |                           |
           semantic top-N candidates       BM25 lexical top-N
                    |                           |
                    +-------------+-------------+
                                  |
                         stable-identity merge
                                  |
                           RRF rank fusion
                                  |
                           final configured K
                                  |
                  bounded SQLite excerpt reads only
                                  |
                  existing Lantern context injection
```

The first useful delivery is **FTS5 + RRF**. A reranker is a later experiment, not a prerequisite.

---

## 3. Identity, schema and index design

### 3.1 Candidate identity

Use a stable logical passage key:

`(document_id, chunk_number, start_offset, end_offset)`

The semantic cache already carries these values (plus `chunk_id`). The lexical result must return enough metadata to map to the same passage. Use `chunk_id` as an efficient lookup only within the active embedding-model generation; do not make cross-model deduplication depend solely on it.

Fusion must:
- merge semantic and lexical hits for the same logical passage;
- retain a passage returned by only one retriever;
- emit a passage at most once;
- keep document ID, chunk number and offsets through the final excerpt read;
- use deterministic tie-breaking so repeat runs over the same DB return stable order.

### 3.2 FTS5 index strategy to prove before adoption

The recommended first implementation is an FTS5 virtual table containing one row per chunk row for the **currently configured embedding model**. Use the active model's `chunks.id` as the FTS rowid and include document/chunk/offset metadata as unindexed columns. This avoids indexing duplicate model-specific copies of the same passage and makes lexical candidates directly mappable to the current cache.

The table is derived, not authoritative. Its text is obtained from the existing SQLite `documents.extracted_text` using stored offsets. A sketch (final names and tokenizer options are settled in the implementation after tests):

```sql
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    chunk_text,
    document_id UNINDEXED,
    chunk_number UNINDEXED,
    start_offset UNINDEXED,
    end_offset UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);
```

The FTS rowid corresponds to `chunks.id` for the active model. The query must still validate/match the row against current chunk metadata before it becomes a retrieval candidate.

Why model-scoped first:
- the vector cache is model-scoped;
- the existing chunks table deliberately retains multiple models;
- indexing all model rows would duplicate passages and distort FTS document-frequency/BM25 statistics;
- a model switch can rebuild the derived FTS index from already stored chunk rows for the newly configured model, without re-importing source files or re-embedding.

**Before implementation:** audit every write/delete path for `chunks`, including any maintenance/recovery paths not listed above. FTS writes/deletes must occur in the same transaction as the corresponding chunk write whenever the active FTS index is ready. A change that bypasses those paths must either update the index or mark it dirty so the service safely falls back to semantic-only search until repaired.

### 3.3 Versioning, backfill and restart safety

Add explicit index-state metadata (schema/index version, active embedding model, status, progress cursor, last successful build time, and diagnostic error category). Do not infer readiness merely because a virtual table exists.

Backfill rules:
- probe FTS5 capability before creating the virtual table;
- build from current SQLite `documents` and active-model `chunks` rows only;
- use bounded keyset batches ordered by `chunks.id`;
- obtain chunk text with SQLite `substr`, not source-file reads;
- commit indexed rows and progress cursor atomically;
- on restart, resume or safely rebuild an incomplete derived index;
- verify indexed-row count and run an FTS integrity check before marking the index ready;
- never delete or recreate `documents`, `source_files`, `chunks`, imported text or embeddings to repair FTS;
- never call Ollama as part of FTS backfill.

During an initial build or model change, semantic retrieval remains available. Do not expose a partially populated FTS index as ready. Keep the index status visible in `/health` and startup diagnostics.

The build strategy must be measured against the existing Acer-sized corpus (previously reported at roughly 12,442 searchable chunks), but CI must use disposable databases only.

### 3.4 FTS maintenance and failure behaviour

FTS5 is a SQLite capability, not a new Python package dependency. The running SQLite library must be feature-probed; PyInstaller's Windows runtime must be tested too.

- If FTS5 is unavailable, malformed, or fails an integrity check, preserve the existing database and continue in semantic-only mode.
- Expose a clear degraded readiness/diagnostic state without returning exception details or absolute user paths to clients.
- Provide a controlled FTS rebuild operation/path from existing SQLite data.
- Run FTS optimise/rebuild work only under the database/ingestion coordination rules; do not run it on every query or every corpus scan.
- Measure database and WAL growth. The derived index must not cause unbounded query-time memory use.

---

## 4. Lexical query handling and technical identifiers

The evaluation set must include both ordinary prose and strings whose punctuation is meaningful:

- `X1P42100`
- `qcvss8380_pa.mbn`
- `17cb:1107`
- `qcom_q6v5_pas`
- `/v1/chat/completions`
- dotted package/module names, hyphenated terms, slash-separated paths, Unicode and accented words.

Do not assume that the default `unicode61` tokenizer preserves all such identifiers. Test tokenisation against the corpus before choosing tokenizer options. Candidate approaches include:
- standard `unicode61` tokenisation for natural language;
- a tested `tokenchars` configuration that preserves selected identifier punctuation;
- a separately normalised identifier field/index if a single tokenizer cannot serve both prose and exact technical strings.

The query builder must:
- use bound SQL parameters;
- safely quote/escape FTS syntax rather than treating raw user text as an FTS expression;
- have bounded query length and token count;
- handle quotes, parentheses, Boolean-looking terms, punctuation-only strings and malformed expressions;
- return a lexical miss cleanly for empty/stop-word-only queries;
- never let a lexical parse error suppress semantic retrieval;
- avoid logging query text.

The chosen parser must be covered by unit tests for both ordinary language and exact technical identifiers. Do not ship a tokenizer based solely on a few hand-picked happy-path examples.

---

## 5. Rank fusion and thresholds

Use standard RRF with one-based ranks:

`RRF(d) = sum_r 1 / (c + rank_r(d))`

Start with `c = 60` and equal retriever weights. Treat these as baseline settings to evaluate, not permanent constants. Do not add raw cosine similarity to raw BM25: they are not comparable scales.

Initial candidate-pool values to benchmark:
- semantic candidates: 30;
- lexical candidates: 30;
- fused shortlist: 20;
- final passages: existing `top_k` (currently 5).

Keep each pool bounded and validate configuration values. Deduplicate by the stable passage key before computing the final shortlist. Define deterministic tie-breaking.

Threshold rules:
- keep `minimum_similarity` solely for filtering semantic candidates, preserving the meaning of the existing configuration value;
- do not apply it to lexical hits;
- do not compare it with the fused RRF score;
- a lexical candidate with a weak semantic score must still be eligible for fusion;
- if lexical retrieval is unavailable, fall back to the current semantic-only ranking without changing its threshold semantics.

The first release should use equal weights. Add per-retriever weights only if the labelled benchmark shows a repeatable benefit.

---

## 6. Async, concurrency, cancellation and privacy

The query embedding already uses an async HTTP client and current vector scoring runs off the event loop. Hybrid work must preserve that shape.

- Run bounded lexical SQLite work off the event loop.
- Where practical, overlap lexical search with async query embedding.
- Use a short-lived read connection for each lexical search and close it reliably.
- Do not hold SQLite transactions open while waiting for Ollama.
- Preserve cancellation propagation to the async embedding request and upstream chat stream.
- A cancelled request must not publish/modify cache or index state.
- Any worker thread that cannot be force-cancelled must perform a bounded, read-only operation and close its connection.
- Bound candidate counts and avoid materialising the full corpus or complete documents during query processing.
- Do not add a mandatory network dependency or a cloud reranking service.
- Never log raw user query text, API credentials or retrieved passage content as part of retrieval diagnostics.

Failure policy:
- FTS unavailable or lexical query failure: continue with semantic-only if semantic search succeeded.
- embedding request failure with a healthy FTS index: allow a bounded lexical-only result where safe, and record a generic diagnostic without query text.
- both retrieval paths failing or producing no eligible candidates: return no RAG context, preserving current chat behaviour.
- downstream cancellation: propagate it; do not convert cancellation into a normal lexical fallback response.

---

## 7. Configuration and rollout

Add settings under the existing `retrieval` section so the current recursive config-default merge can add them without replacing existing user values. Candidate shape:

```json
{
  "retrieval": {
    "hybrid": {
      "enabled": false,
      "semantic_candidate_k": 30,
      "lexical_candidate_k": 30,
      "fused_candidate_k": 20,
      "rrf_constant": 60,
      "lexical_max_query_chars": 512,
      "lexical_max_tokens": 32
    }
  }
}
```

The exact nested name and validation limits are confirmed during Step 1. Keep the initial rollout opt-in (`enabled: false`) while benchmark, package and disposable-install acceptance are in progress. Once the measured quality and compatibility gates pass, decide whether a later release should enable it by default.

Compatibility:
- existing `lantern_kb.json` files continue to work without manual editing;
- config migration adds only missing defaults and preserves custom/unknown values;
- retain the existing pre-migration byte-for-byte backup behaviour;
- do not change `minimum_similarity` semantics;
- do not change Ollama's port, proxy port, API endpoints, request formats or Android client requirements.

---

## 8. Offline retrieval evaluation

### 8.1 Corpus and labels

Use a small, deterministic, synthetic corpus committed as test fixtures. Each passage has a stable label, synthetic text, and fixed vector. Each query has a synthetic query vector and one or more hand-labelled relevant passage IDs.

Include:
- conceptual prose questions about SQLite knowledge retention and source deletion;
- exact identifiers listed in Section 4;
- filename/path and endpoint lookups;
- punctuation, Unicode and ordinary sentence queries;
- queries where the relevant passage is intentionally not near the top of semantic-only ranking.

The fixtures must contain no content copied from the user's private knowledge base. Do not run evaluation against the live Acer database.

### 8.2 Metrics

For every retriever configuration, record:
- Recall@5 and Recall@10;
- Mean Reciprocal Rank (MRR);
- nDCG@5;
- p50 and p95 retrieval latency;
- semantic/lexical/fused candidate counts;
- index build duration and index/database size.

Use the same labelled query set and corpus for semantic-only, lexical-only and hybrid comparisons. Report per-query rankings as well as aggregate metrics so a global average cannot hide a regression on exact-identifier or conceptual queries.

Latency numbers from small CI fixtures are comparative diagnostics, not a promise about the Acer. Use a separate disposable-copy acceptance run for device measurements.

### 8.3 Baseline and quality gate

Step 0 must first run the existing `_search_cache()` against the deterministic fixture, with no Ollama calls. It records the semantic-only result order and metrics.

The fixture is designed to expose the known weakness: exact identifier queries can have a low or opposite synthetic embedding similarity even when the matching text is present. The baseline must report that miss rather than hide it by selecting an artificially large `top_k`.

After FTS5 + RRF is implemented, run the exact same cases:
- exact-identifier Recall@5 must materially improve;
- conceptual nDCG@5 must not materially regress;
- no duplicate passage may appear;
- source/chunk attribution must remain exact.

Set numeric acceptance deltas only after the first baseline output has been reviewed. Do not claim a quality improvement merely because the FTS query returns a hit.

---

## 9. Implementation sequence — one focused step at a time

### Step 0 — deterministic semantic-only baseline

**First task on this branch.**

- Add a small synthetic passage/query fixture.
- Add pure metric helpers with unit tests for Recall@K, MRR and nDCG@K.
- Build a temporary SQLite database and deterministic embedding cache.
- Call the existing semantic retriever directly with synthetic query vectors; do not call Ollama.
- Record stable passage rankings and baseline metrics.
- Verify at least one conceptual case is retrieved while deliberately mismatched exact-identifier cases are not in the top five.

**Exit:** offline baseline is repeatable, CI-safe and contains no live corpus access.

### Step 1 — FTS5 capability and non-destructive schema migration

- Audit all chunk insert/update/delete code paths.
- Probe FTS5 support before creating any virtual table.
- Add index-state/version metadata and a model-aware FTS5 schema.
- Add bounded, restart-safe backfill from SQLite document text and active-model chunk offsets.
- Validate completion, count and FTS integrity before marking ready.
- Preserve semantic-only retrieval while FTS is not ready.
- Add migration, backup/restart and no-reimport/no-reembedding tests.

**Exit:** an existing disposable database acquires a complete FTS index from SQLite alone, with its original document/chunk/embedding records unchanged.

### Step 2 — lexical search and identifier tokenisation

- Implement a bounded lexical candidate function returning stable passage identities and BM25 rank.
- Test tokenizer alternatives with all identifiers in Section 4.
- Implement safe FTS query construction and malformed-query handling.
- Add tests for punctuation, quoting, Unicode, stop-word-only input, no hits, injection-like input and result limits.
- Ensure a lexical failure cannot disable semantic retrieval.

**Exit:** exact identifiers retrieve their labelled passages and ordinary-language lexical queries behave predictably.

### Step 3 — RRF fusion

- Retrieve separate bounded semantic and lexical candidate pools.
- Deduplicate by stable identity.
- Implement standard RRF with deterministic ties.
- Preserve semantic threshold semantics and keep raw cosine/BM25 values as diagnostics only.
- Select the final top K and retain source metadata/offsets.
- Keep hybrid mode opt-in until the evaluation gate passes.

**Exit:** the benchmark shows improved exact-identifier retrieval without material conceptual regression or duplicate passages.

### Step 4 — async and operational hardening

- Overlap the lexical query with async embedding where practical.
- Test cancellation, concurrent chat requests, busy SQLite, reader snapshots and shutdown.
- Test FTS rebuild while a query is in flight.
- Test FTS5-unavailable and corrupted-index fallback.
- Add index state, hit/miss counters, durations and generic failure category to `/health`/diagnostics.
- Measure memory, database size and WAL growth on larger synthetic fixtures.

**Exit:** request cancellation, existing stream behaviour and SQLite durability remain intact under fault injection.

### Step 5 — Windows package and disposable-install acceptance

- Extend Windows CI to check FTS5 support inside the packaged executable.
- Build the one-file executable and test FTS creation, backfill, retrieval, restart and persistence.
- Test migration against a copy of an existing database containing multiple embedding models and deleted source paths.
- Verify updater preserves the SQLite DB, WAL/SHM sidecars, source folders and user's config.
- Run the Acer acceptance probe against a stopped-service verified disposable copy, never the only live database.
- Record startup/backfill time, query p50/p95, RAM, database/WAL size and sample quality.

**Exit:** package and disposable-copy tests pass; no destructive or live-database migration.

### Step 6 — optional local reranker (separate decision)

Only after Step 5:
- benchmark a small local cross-encoder on the fused shortlist;
- keep it disabled by default initially;
- require no network, cloud API or model download at startup;
- make failure/timeouts fall back to RRF;
- measure end-to-end quality, latency and RAM on the Acer;
- keep it only when quality gains justify the resource cost.

---

## 10. Required regression matrix

| Area | Required test |
|---|---|
| Baseline | Synthetic corpus; semantic rankings stable; metrics correct. |
| Migration | Legacy DB with existing documents/chunks; no row loss or re-embedding. |
| Missing sources | Delete/move source files before FTS backfill; index still builds from SQLite. |
| Restart | Interrupt backfill between batches; restart and complete without duplicate rows. |
| Model changes | Multiple embedding models stored; only active model's passages appear once. |
| Chunk changes | Reindex changed text/offsets; old FTS rows removed and new rows committed consistently. |
| Tokenizer | Exact identifiers, dots, colons, underscores, slashes, hyphens, quotes and Unicode. |
| FTS parser | Empty, punctuation-only, malformed and operator-like input. |
| Fusion | RRF arithmetic, one-based ranks, single-retriever hits, duplicates, ties and bounded pools. |
| Threshold | Low semantic score does not remove a lexical match; cosine threshold is not applied to RRF. |
| Excerpts | Correct filename/section; only selected SQLite excerpts are read. |
| Privacy | Query strings and retrieved passage bodies are absent from logs. |
| Capability | FTS5 missing: semantic-only continues; no database damage. |
| Integrity | FTS corruption detected; safe rebuild from SQLite. |
| Concurrency | Simultaneous chat/lexical requests and ingestion; no leaked connections or unbounded waits. |
| Cancellation | Downstream disconnect cancels embedding and chat; lexical worker is bounded/read-only. |
| Persistence | WAL, online backup, restart and package upgrade preserve FTS and authoritative knowledge. |
| Packaging | Windows PyInstaller runtime has working FTS5 support and passes the same offline tests. |

---

## 11. Non-negotiable invariants

- SQLite remains the authoritative store for imported text, metadata, chunks and embeddings.
- FTS5 is derived and rebuildable; deleting or repairing it must never delete knowledge.
- No full re-import or embedding regeneration just to build/repair FTS.
- Missing source files never delete SQLite knowledge or prevent FTS backfill.
- Keep Ollama direct on `:11434`; keep proxy port/configuration unchanged.
- Keep `/v1/models`, `/v1/chat/completions`, `/reindex`, streaming and cancellation contracts.
- Keep the Android app untouched.
- Keep raw user query text out of logs.
- No mandatory cloud retrieval/reranking service.
- No live Acer database writes in CI or during implementation.
- Work remains on `feature/hybrid-retrieval`; do not merge `main`, open/merge a PR, publish a release or replace the user's installed executable without explicit approval.

**Immediate next action:** complete Step 0's deterministic fixture and baseline test, review its metrics, then audit every chunk write path before implementing the FTS5 migration.


---

## 12. Implementation progress — 2026-12-26

### Phase 0 baseline — implemented and Windows CI verified

- Added `tools/retrieval_eval.py` and `tests/test_retrieval_evaluation.py`.
- The runner creates a fresh temporary SQLite database and uses six synthetic documents with fixed four-dimensional vectors. It calls the current production `_search_cache()` ranking function directly.
- It does not read `DATABASE_FILE` from the user's installation, does not contact Ollama, and restores the module globals it temporarily substitutes.
- The six labelled queries cover one conceptual retention question and the five exact identifiers `17cb:1107`, `qcvss8380_pa.mbn`, `qcom_q6v5_pas`, `X1P42100` and `/v1/chat/completions`.
- Metric helper tests cover Recall@K, reciprocal rank and binary nDCG@K.
- The benchmark intentionally fixes vectors so the conceptual case ranks first and the five exact-identifier cases rank sixth. This is a controlled baseline fixture, not a prediction of real Ollama retrieval behaviour.

**Expected and asserted baseline:**

| Metric | Semantic-only result |
|---|---:|
| Recall@5 | 0.1667 (1/6) |
| Recall@10 | 1.0000 |
| MRR | 0.3056 (11/36) |
| nDCG@5 | 0.1667 |
| Exact-identifier Recall@5 | 0.0000 |

Windows GitHub Actions run **#214**, run ID `51942779803`, completed successfully on commit `bbf37462b8950fe5f89a87d866d4f75468fba545`. The Windows Python 3.11 job ran **215 tests and passed** in 18.821 seconds. The package-build job was skipped by the workflow's branch filter; no hybrid/FTS package test has run yet.

- Detailed plan commit: `0ed947f2669f8b1b009df0d08c19fe1b96062f17`.
- Baseline harness commit: `bbf37462b8950fe5f89a87d866d4f75468fba545`.
- No production retrieval code has changed. No FTS5, BM25, RRF or reranker is implemented yet.
- Source audit of the current `lantern_kb.py` found two production SQL chunk-mutation paths: `_flush_chunk_batch()` performs the UPSERT; `_prune_obsolete_chunks_if_complete()` performs guarded deletion. Step 1 must update/mark dirty the derived index in both paths and preserve their existing transaction semantics.

**Next:** complete the transaction/index-state design and FTS5 tokenizer capability probes, then implement Step 1 as its own commit with migration, failure-injection and no-reembedding tests. Keep the package workflow disabled for this branch until the FTS5 package checks are ready; then enable it and verify the bundled Windows SQLite runtime.


### Step 1 design refinement — ingestion and index consistency audit

The current ingestion lifecycle was inspected after the initial plan was committed:

- `import_documents()` creates content-addressed `documents` rows. When a source file changes, a new document row is inserted; the old immutable extracted text is not overwritten. The `source_files` mapping is then updated to the new document ID.
- The active model's chunk rows are created/repaired through `_flush_chunk_batch()` and obsolete rows are deleted through `_prune_obsolete_chunks_if_complete()`.
- `_execute_reindex()` owns the non-blocking `_ingest_lock` across ingestion, cache repair/publication and subsequent maintenance. Startup loads the existing cache before launching the automatic scan loop.
- These facts make the correct first implementation a **ready/dirty derived-index lifecycle**, not an FTS table that is assumed valid merely because it exists.

The implementation must therefore:

1. Create/feature-probe the derived FTS schema and state metadata without changing authoritative rows.
2. Mark the FTS state dirty in the same SQLite transaction as any active-model chunk upsert or obsolete-row deletion. An interrupted transaction must not be able to commit a chunk change while leaving the state falsely marked ready.
3. Leave the FTS index unavailable to lexical search while its state is `dirty` or `building`.
4. After a complete successful ingestion pass, rebuild/backfill in bounded batches from `documents.extracted_text` joined to the active embedding model's `chunks`; do not use the source folders and do not call Ollama.
5. Mark the index ready only after the completed row count and integrity validation match the expected active-model chunk set.
6. If ingestion was partial, FTS creation/backfill failed, or FTS5 is unavailable, keep the index degraded and retain the existing semantic retrieval path. Do not fail chat startup solely because the derived lexical index is unavailable.
7. Keep all build and mutation work under the existing ingestion exclusion guard. Do not hold a read transaction open while waiting for embeddings.

This also means Step 1 can test schema/backfill and transactional invalidation independently of the later lexical query and RRF stages. The index is not considered query-enabled until the later retrieval integration commit.


### Step 1 foundation — implemented; Windows Python suite verified

The first FTS5 foundation is integrated into `lantern_kb.py` through the separate `retrieval_index.py` module.

- Added nested `retrieval.hybrid` defaults. The opt-in switch is `enabled: false`; candidate-pool, RRF and lexical-query bounds are staged in configuration but not consumed until the retrieval/fusion phases.
- The SQLite `retrieval_index_state` table is initialised alongside the authoritative schema. It records index version, active embedding model, state, resumable chunk cursor, expected/indexed row counts and generic error category.
- FTS5 is feature-probed against the actual SQLite runtime before creating the permanent virtual table.
- The derived `chunks_fts` index contains only rows for the selected embedding model. Its rowid maps to `chunks.id`; its text is reconstructed with SQLite `substr(documents.extracted_text, start_offset, length)`.
- Backfill uses bounded transactions, a keyset cursor and an idempotent row insert strategy. It can resume after a committed batch and only reaches `ready` after row-count checks and the FTS5 integrity-check command.
- Chunk upserts and guarded obsolete-chunk deletions mark a matching ready/building lexical index `dirty` in the same transaction. That prevents the status from falsely remaining ready if the associated chunk write rolls back or commits.
- Startup can build the index when the opt-in setting is enabled. A completed successful manual/automatic reindex refreshes a dirty index under the existing ingestion lock. Partial ingestion leaves the index unavailable. An FTS failure is diagnostic/degraded and does not take down the semantic retriever.
- The authoritative documents, source-file mappings, chunk rows and embedding blobs are not deleted/recreated to build or repair FTS. No Ollama calls are made by FTS backfill.
- No lexical query path, BM25 candidate retrieval or RRF fusion has been enabled yet. Responses still use the pre-existing semantic retriever.

**New regression coverage:** nine FTS/index tests cover SQLite-only backfill, active-model filtering, ready-state idempotence, bounded restart/resume, model switching, transaction rollback/commit invalidation, unsupported FTS5, bad offset degradation without knowledge loss, and LanternKB's real schema/upsert integration.

Windows GitHub Actions run **#218**, run ID `51943751047`, passed **224 tests** in 20.099 seconds. Before the workflow update below, the PyInstaller package job was skipped on this branch. Package-build verification is now enabled for `feature/hybrid-retrieval` and must pass before this phase is considered fully accepted.

**Next:** verify the feature branch's one-file Windows package; add a packaged-runtime FTS5 capability/index test; then proceed to tokenizer experiments and bounded lexical candidate retrieval (Step 2).


### Windows frozen-executable acceptance — passed

GitHub Actions run **#220**, ID `51944228708`, on commit `fb767f5473c717d4a0ad634ea2a525436f35c548`, completed successfully:

- Windows Python 3.11 suite: **224 tests passed**.
- PyInstaller one-file `LanternKB.exe` build: passed.
- Packaged integration test: passed, including first-launch JSON values, opt-in FTS5 creation, index population, reindex during graceful shutdown, SQLite integrity, backup and restart after deleting source files.
- Packaged PDF/DOCX ingestion and restart-persistence smoke: passed.
- Safe executable-update preservation smoke: passed.
- Windows EXE artifact uploaded as `LanternKB-windows-smoke-build` (artifact ID `17910810992`).

The package integration test now checks that first launch writes all new `retrieval.hybrid` defaults with `enabled: false`. Its separate disposable test installation enables hybrid indexing, checks that the packaged EXE builds and searches its FTS5 index, verifies three indexed passages after a reindex/shutdown sequence, then backs up the database and confirms that the FTS index and metadata survive restart with the original source documents deleted.

This is a CI package artifact, not a release and not intended for the user's installation. It confirms the packaged SQLite runtime supports FTS5.

### Step 2 tokenizer experiment — measured result

A local SQLite 3.46.1 FTS5 experiment compared default `unicode61 remove_diacritics 2` with the same tokenizer configured with punctuation token characters `._:/-`.

- Default tokenisation splits `qcvss8380_pa.mbn` into `qcvss8380`, `pa`, `mbn`; `17cb:1107` into two tokens; and `/v1/chat/completions` into three.
- With `tokenchars '_:/-'`, underscores, colons, slashes and hyphens remain inside tokens. Dots are deliberately **not** token characters: dotted identifiers such as `qcvss8380_pa.mbn` and `com.localchat.app` are represented as quoted adjacent-token phrases. This avoids attaching a sentence-ending full stop to the last identifier token.
- Unicode accent removal remains enabled; e.g. `café` matches a query using the same accented spelling and the underlying tokenizer normalises it for matching.
- A controlled synthetic BM25 experiment using quoted-token OR queries ranked each relevant identifier passage first for the five hardware/API identifier cases, the dotted package case, and the conceptual SQLite-retention query. This is an initial fixture result, not a measured user-corpus quality claim.

The implementation advances the FTS index schema version to **2** for the punctuation-tokenizer change. On a ready v1 index it rebuilds only the derived FTS index from existing SQLite chunks; it does not touch authoritative rows or re-embed. Windows regression tests cover the sentence-ending-dot case and a simulated v1-to-v2 rebuild.


### Step 2 lexical candidate search — implementation added

The FTS module now has a bounded query builder and BM25 candidate retrieval:

- `build_match_expression()` tokenises natural-language words and technical identifiers, de-duplicates tokens, bounds query characters/tokens, and wraps each token in a quoted FTS term joined with OR. The resulting MATCH expression is always supplied as a bound SQL parameter; raw user input is never interpolated into SQL or logged.
- The query tokenizer preserves leading slash paths and identifier punctuation in the query text. Dotted identifier queries are quoted phrases, matching the index tokenizer's dot-as-separator behaviour.
- `search_lexical_candidates()` only searches an index whose version, active embedding model and `ready` state match. It joins FTS rowids back to the current `chunks` table and validates document ID, chunk number and offsets before returning any candidate.
- Candidates are ranked by SQLite BM25 (ascending score), bounded to at most 256 rows, and keyed by `(document_id, chunk_number, start_offset, end_offset)`.
- Empty/punctuation-only, overlong, and over-token-limit queries return an empty lexical result without affecting semantic retrieval. A missing/broken FTS table returns a generic degraded status, never a traceback or raw query.
- The helper accepts a short-lived connection factory; service integration will use a read-only SQLite connection so lexical queries cannot mutate the knowledge DB.

New unit tests exercise prose plus seven exact identifier lookups, token/character bounds, operator-like input, index-not-ready/model mismatch, deterministic BM25 rank, and graceful failure when the derived virtual table is missing. This commit is still a standalone lexical search layer; chat responses have not yet been switched to hybrid mode.


### Step 3 — optional hybrid retrieval path integrated

Production retrieval now uses FTS5/BM25 plus RRF when retrieval.hybrid.enabled is true. Numeric settings are validated and the default remains enabled=false, so older installations continue through the unchanged semantic-only path until explicitly opted in.

Semantic candidates come from the immutable vector cache. The existing minimum_similarity setting applies only to semantic candidates; it does not filter lexical matches. Chat-time FTS retrieval uses a short-lived SQLite read-only connection and starts in a worker thread before asynchronous query embedding, allowing both retrieval paths to overlap.

Candidate lists are merged by stable (document_id, chunk_number, start_offset, end_offset) identity. Raw cosine and BM25 scores are never added together. Only the final top-K excerpts are fetched from documents.extracted_text using SQLite substr. Existing source labels, HTTP routes and Android-facing API behaviour are retained.

If FTS is unavailable, not ready or fails, the original semantic-only retriever is used. If embedding fails while FTS is healthy, a bounded lexical-only context can still be returned. Cancellation propagates; an already-started lexical worker is read-only and candidate-bounded. The synchronous retrieve() compatibility path also supports hybrid retrieval.

The /health endpoint now reports hybrid enabled state, FTS status, indexed/expected row counts and generic error category without exposing the database path or user query.

Measured synthetic offline comparison: on the same six labelled queries and six synthetic passages, semantic-only Recall@5 was 1/6, BM25-only Recall@5 was 6/6, and hybrid RRF Recall@5 was 6/6. All five exact-identifier queries were recovered within the hybrid top five. This is an intentionally adversarial small fixture with fixed synthetic vectors; it is a regression test, not a prediction of recall on the actual knowledge base.

Windows verification: Actions run #226 verified the three-way comparison (237 Windows Python tests passed). Run #227 on commit 547a9c20184e4d657347b063687806c37e7c70af passed 244 Windows Python tests and the full Windows PyInstaller package smoke job. The package built the one-file executable and passed packaged FTS5, PDF/DOCX ingestion, SQLite backup/restart and updater-preservation checks. The packaged integration harness already sends a real proxied streaming chat request through the frozen EXE after restoring from a separate SQLite backup with the original source files deleted. Its hybrid setting is explicitly enabled and the test verifies imported text is injected into the upstream system context. This follow-up strengthens the proof by asserting hybrid index readiness in /health before and after restart and requiring a Hybrid RRF retrieval log entry for the packaged chat.

Next: add health endpoint tests and a packaged chat-request test that verifies hybrid context injection end-to-end. Then benchmark candidate-pool sizes and p50/p95 latency on a larger disposable synthetic corpus before deciding whether a local reranker is justified.


### Packaged hybrid-chat verification strengthened

Actions run #228 passed 245 Windows Python tests, including the health-state and query-path regression tests, plus the Windows PyInstaller package smoke job. The existing packaged harness exercises the actual streaming chat path after a SQLite backup/restart with hybrid enabled. The latest test change adds explicit assertions that the packaged service reports the FTS index ready before and after restart, and that the restarted chat request emits a Hybrid RRF retrieval log entry. This distinguishes an actual fused retrieval request from merely proving that an FTS table exists. The strengthened package assertion is awaiting its own CI run.


### End-to-end Windows package verification — complete

GitHub Actions run #229, ID 51947626764, on commit d9323a3dcb1c684091cce74d830cc6061ed0655b, completed successfully:

- Windows Python 3.11 suite: 245 tests passed.
- Windows PyInstaller one-file EXE build: passed.
- Packaged integration: first-launch hybrid defaults persisted; with hybrid explicitly enabled the packaged EXE created a ready FTS index, and /health reported enabled/ready state and correct indexed/expected row counts.
- After shutdown, a separate SQLite backup was created and the original source files were deleted. The packaged EXE restarted against the backup; /health again reported a ready hybrid index.
- A proxied streaming chat request then ran through the restored packaged EXE. The smoke test verified the upstream system context contained imported SQLite knowledge and that the restarted app log contained a Hybrid RRF retrieval entry.
- Packaged PDF/DOCX ingestion, SQLite integrity/restart, in-flight request shutdown, and updater-preservation tests all passed.
- CI smoke-build artifact: LanternKB-windows-smoke-build, artifact ID 17911244947, SHA-256 6d96c13b8119e14954cf605758679d43146dcadd5f33f14e4734a24ccd6b0590. This is a test artifact, not a signed public release.

### Current rollout boundary and next acceptance work

The hybrid chat path is implemented and package-tested, but it remains opt-in. The generated defaults add retrieval.hybrid.enabled=false; changing it to true is an explicit user decision, followed by application restart and a derived FTS5 index build. No existing user installation or database has been migrated as part of this work.

Before enabling hybrid in the user's normal Acer installation:

1. Make a stopped-service, verified SQLite backup and test only against a disposable installation copy. Confirm the config migration has added the nested hybrid defaults while preserving all existing settings.
2. Enable hybrid only in that disposable copy. Confirm /health reports hybrid_retrieval_enabled=true, hybrid_retrieval_index_status=ready and indexed_rows=expected_rows.
3. Compare a labelled sample of the user's own questions against semantic-only and hybrid retrieval using the copy. Include exact hardware/firmware identifiers, filenames, endpoints, conceptual questions and multi-document queries; review source attribution and excerpt correctness.
4. Record index build duration, DB/WAL growth, retrieval p50/p95, memory use and quality metrics. Check the actual SQLite sidecar suffix before making any judgement about WAL size; never manually remove sidecars.
5. Only after those results are reviewed should hybrid be enabled in the normal install. Keep the original DB and configuration backups until the user accepts the result.

No default-on change, main merge, PR merge, release, or live-install update is authorised or included. The optional local reranker remains deferred until the larger, device-representative benchmark shows a worthwhile quality gain within Acer latency/RAM limits.
