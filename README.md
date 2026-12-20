# Lantern Knowledge Base — SQLite refactor

This version keeps Lantern's existing Python-proxy endpoints while replacing
the rebuildable `.npz` index with a durable SQLite database.

## Files

- `lantern_kb.py` — canonical API server, controlled importer, and SQLite-backed cache.
- `lantern_kbtry1.py` — earlier Job 1 development copy retained for comparison; do not use it as the launch target.
- `pyproject.toml` — project dependencies for `uv`.
- `docs/` — import folder. It is not the permanent store.
- `lantern_knowledge.sqlite3` — permanent knowledge database, created automatically.

## Install with uv

Open a terminal in this folder:

```powershell
uv sync
```

This creates/uses the local `.venv` and installs the packages declared in
`pyproject.toml`.

If you do not already have uv, install it using the official Windows
installation instructions at https://docs.astral.sh/uv/getting-started/installation/

## Run

```powershell
uv run python lantern_kb.py
```

The service listens on `0.0.0.0:8080`, as the previous proxy did.

Ollama must be running on `http://127.0.0.1:11434`, and the embedding model
must be available:

```powershell
ollama pull nomic-embed-text
```

The chat model should also be installed in Ollama. The default is
`huihui_ai/gemma-4-abliterated:E4b-qat`.

## Import and search

Put supported documents in `docs/`:

- `.txt`, `.md`, `.log`
- `.pdf`
- `.docx`
- `.csv`
- `.json`

The service does **not** scan or import documents at startup or during chat.
Startup loads the active embedding model's vectors from SQLite into a validated,
read-only in-memory cache. Ordinary chat embeds only the incoming query and
scores it against that cache.

New or changed files become searchable only after an explicit reindex:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8080/reindex
```

Force a re-check of all files:

```powershell
Invoke-RestMethod -Method Post "http://127.0.0.1:8080/reindex?force=true"
```

Check the service and database:

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
```

## Important storage behaviour

- Extracted text and embeddings are stored in SQLite. Chunk records store offsets into the one saved copy of each document's text, avoiding duplicated overlapping chunk text.
- After a successful import, the original file is not needed for searching.
- Removing a file from `docs/` does **not** delete its imported knowledge.
- Identical extracted text is stored only once, even if it is imported from
  differently named files.
- Explicit reindex verifies extracted content hashes even when a file's size
  and modification timestamp have not changed.
- If a file changes, the new content is imported. The previous imported
  content is retained in the database as an older record.
- Back up `lantern_knowledge.sqlite3`. It is now the durable knowledge store.
- The old `kb_index.npz` is not used or automatically deleted. Keep it until
  you have verified the SQLite database, then remove it manually if desired.

## Lantern compatibility

The service retains:

- `GET /v1/models`
- `POST /v1/chat/completions`
- `POST /reindex`

The proxy advertises ordinary upstream model IDs; clients do not need
knowledge-base-specific model names or client-side retrieval logic. The
`cached` and `loaded` availability fields are retained for clients that use
them to identify models the proxy can currently serve. Previously saved model
IDs ending in `-kb` are accepted as a temporary migration compatibility path,
but are never advertised for new selections.

Streaming remains enabled by default, and other chat request options are
passed through to Ollama. Image parts in multimodal messages are preserved.
Retrieved passages are supplied as a separate proxy-generated system message;
the client's original user message is not rewritten.

Direct Lantern-to-Ollama connections on port `11434` are unaffected.

## Upstream HTTP lifecycle (Job 2)

The proxy uses a lifespan-managed HTTPX async client for chat, query embeddings, and model discovery.
Streaming chat is forwarded asynchronously so cancellation of the downstream
Lantern request can cancel and close the upstream Ollama response. SSE lines,
blank event separators, and the upstream `[DONE]` marker are forwarded without
reconstructing or interpreting the event payloads.

The upstream read timeout is an **idle-read timeout** (time allowed between
received data), not a maximum total generation time. The default is 180 seconds
to allow slow local models time to think before emitting another token. It is
configurable for the host's model and power behaviour.

Model discovery is cached for 10 seconds by default. If Ollama becomes
unavailable, the proxy serves the last known model list during the cache
backoff window, or the existing fallback list when no successful list exists.

Query embeddings now use the same cancellable async client. Synchronous Requests
sessions remain for document-embedding work during explicit reindexing; those
sessions are registered and closed during application shutdown.

Job 2 regression tests cover async retrieval, query-embedding cancellation, SSE
framing, upstream HTTP error conversion, model discovery caching and recovery,
API compatibility, and downstream cancellation closing the upstream response. They are offline tests;
they do not contact Ollama or the live knowledge database.

## Cache and reindex behaviour

- SQLite is the authoritative knowledge store; the in-memory vector cache is disposable and rebuilt from SQLite at startup.
- `/reindex` is the only route that scans `docs/`, imports changed files, or backfills missing embeddings.
- Concurrent `/reindex` requests are rejected with HTTP 409 rather than waiting behind another ingestion run.
- A replacement cache is published only after ingestion completes without partial failures and the complete replacement validates. A failed rebuild leaves the previous cache generation in service and reports it as dirty.
- `/health` keeps `status: ok` as the process-liveness signal and adds `readiness: ready|degraded`; `cache_ready` is false when the active cache is missing, uses the wrong model, or is dirty. It also reports generation, dimensions, row count, and cache errors.
- An imported non-empty document set with no stored chunks is treated as an indexing problem, not as a healthy empty cache. Run `/reindex` to repair it.

## Configuration (optional)

Environment variables:

- `OLLAMA_URL` (default `http://127.0.0.1:11434`)
- `EMBED_MODEL` (default `nomic-embed-text`)
- `DEFAULT_MODEL`
- `LANTERN_KB_DIR` (default: directory containing this script)
- `DOCS_DIR` (default: `<LANTERN_KB_DIR>/docs`)
- `KB_DATABASE` (default: `<LANTERN_KB_DIR>/lantern_knowledge.sqlite3`)
- `CHUNK_SIZE` (default `850`)
- `CHUNK_STEP` (default `700`)
- `MIN_SIMILARITY_SCORE` (default `0.42`)
- `TOP_K` (default `5`)
- `OLLAMA_CONNECT_TIMEOUT` (default `10` seconds)
- `OLLAMA_READ_TIMEOUT` (default `180` seconds between upstream data reads)
- `MODEL_LIST_CACHE_TTL` (default `10` seconds)
- `QUERY_EMBED_TIMEOUT` (default `60` seconds per query-embedding attempt)
- `QUERY_EMBED_TIMEOUT` (default `60` seconds per attempt)

## Regression tests

Run the offline cache lifecycle tests from the repository root:

```powershell
uv run python -m unittest discover -s tests -v
```

These tests use temporary SQLite databases and do not touch the live `C:\\LanternKB` database or require Ollama.

## First-run safety

Do not delete the old `.npz` index or original documents immediately.
Stop the proxy and make a verified SQLite backup before deploying a new version against the live database. Start the service, check `/health`, run an explicit `/reindex` if the cache reports missing chunks or dirty state, and test several known questions through Lantern. Do not delete source documents or the previous `.npz` index until the SQLite-backed retrieval has been verified.


### Synchronous reindex I/O and shutdown

Document-chunk embedding remains synchronous so explicit reindex preserves its
incremental SQLite transaction and batch-commit behaviour. Its Ollama request
uses a separate connect timeout and the configurable
`DOCUMENT_EMBED_READ_TIMEOUT` (default 120 seconds). Retry backoff is
interruptible. During application shutdown, the lifespan handler signals
synchronous workers; they stop before starting another embedding attempt,
chunk, or document. An already in-flight Requests call cannot be force-cancelled
from another thread, so shutdown may wait for its bounded read timeout.
