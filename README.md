# Lantern Knowledge Base — SQLite refactor

This version keeps Lantern's existing Python-proxy endpoints and uses SQLite for imported document text, chunk metadata, and embeddings. SQLite is rebuildable from the configured source documents; the original documents remain the recovery source.

## Files

- `lantern_kb.py` — canonical API server, controlled importer, and SQLite-backed cache.
- `lantern_kb.json` — editable runtime configuration, including document and database paths.
- `lantern_knowledge.sqlite3` — rebuildable SQLite knowledge store, created automatically at the configured path.
- The document source folder — defaults to `docs/`, but can be set to any accessible folder in the JSON configuration.

Development-only files such as tests, `pyproject.toml`, and the retired comparison copy are not part of the three-file runtime.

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

## Optional Windows executable build (PyInstaller)

The normal development/runtime path remains the three-file arrangement:
`lantern_kb.py`, `lantern_kb.json`, and `lantern_knowledge.sqlite3`.
For a Windows one-file executable, build on Windows using the optional
PyInstaller dependency:

```powershell
uv sync --extra build
uv run pyinstaller --noconfirm --clean --onefile --name LanternKB lantern_kb.py
```

The executable is written to `dist\\LanternKB.exe`. Run it from the folder
where you want its external configuration and database to live. On first
launch it creates `lantern_kb.json` beside the executable; the configured
SQLite database is created at its independently configured path. The source
documents remain wherever `paths.documents_directory` points.

PyInstaller builds are platform-specific: create the Windows executable on
Windows. This is packaging preparation, not a release-certified binary yet.
Before distributing it, verify a clean-machine launch, first-run config
creation, custom document/database paths, PDF/DOCX imports, HTTP streaming,
and graceful shutdown. Keep the JSON and SQLite files outside the executable
so settings and imported data survive executable upgrades.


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
- The configured source documents are the recovery source. If the SQLite database is lost or deliberately recreated, run `/reindex` to re-import documents and rebuild embeddings.
- After a successful import, the original file is not needed for searching.
- Removing a file from `docs/` does **not** delete its imported knowledge.
- Identical extracted text is stored only once, even if it is imported from
  differently named files.
- Explicit reindex verifies extracted content hashes even when a file's size
  and modification timestamp have not changed.
- If a file changes, the new content is imported. The previous imported
  content is retained in the database as an older record.
- Backing up `lantern_knowledge.sqlite3` preserves the current index and avoids a lengthy rebuild, but it is recoverable from the original documents and a successful reindex.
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

## Configuration

Edit `lantern_kb.json`; restart LanternKB after changing it. Document and database paths are independent. For example:

```json
{
  "paths": {
    "documents_directory": "C:\\Users\\Majid\\Documents",
    "database_file": "C:\\LanternKB\\lantern_knowledge.sqlite3"
  }
}
```

Absolute Windows paths such as `C:\Docs`, `C:\Documents`, and `C:\Users\Majid\Docs` are supported. Relative paths are resolved from the application directory. Environment variables such as `%USERPROFILE%` and `~` are expanded. The existing environment-variable settings remain available as overrides for advanced use. Set `UPSTREAM_API_KEY` to send a Bearer token to the configured chat and model-list endpoints; the key is deliberately kept out of the JSON file.

Changing the document source directory never deletes previously imported SQLite records. The configured source documents remain the recovery source: if a database is lost, point `documents_directory` at the original documents and run `/reindex` to rebuild it. Changing `database_file` points the service at a different database; it does not move or copy the old database. The old database can be retained as a faster recovery option, but it is not the only copy of the knowledge.

The first run creates `lantern_kb.json` if it is missing. An existing configuration is never overwritten. A malformed configuration produces a clear startup error instead of silently resetting settings.

Important configuration fields:

- `paths.documents_directory` — folder scanned by explicit `/reindex`.
- `paths.database_file` — permanent SQLite database path.
- `server.host` and `server.port` — listener address and port (defaults `0.0.0.0:8080`).
- `upstream.ollama_url` — Ollama embedding endpoint (default `http://127.0.0.1:11434`).
- `upstream.chat_completions_url` — optional full `/v1/chat/completions` URL for another OpenAI-compatible chat server. Leave blank to use Ollama.
- `upstream.model_list_url` — optional full model-list URL for that chat server. It may return an OpenAI `data` array or an Ollama `models` array. Leave blank to use Ollama's `/api/tags`.
- `upstream.embedding_model` and `upstream.default_model` — embedding and default chat models.
- `retrieval` — chunking, similarity and result-count settings.
- `timeouts` — upstream connection, streaming and embedding timeouts.
- `logging.level` — log verbosity.

## Regression tests

Run the offline cache lifecycle tests from the repository root:

```powershell
uv run python -m unittest discover -s tests -v
```

These tests use temporary SQLite databases and do not touch the live `C:\\LanternKB` database or require Ollama.

## First-run safety

Keep the original source documents available. A SQLite backup is recommended because it avoids re-importing and re-embedding the entire collection, but the database can be recreated from those documents if necessary. For a clean rebuild, stop the proxy, preserve the existing database under a different filename if you want rollback, initialise a fresh database, and run an explicit `/reindex` against the configured source directory. Check `/health` and test representative questions before switching clients to the rebuilt instance.


### Synchronous reindex I/O and shutdown

Document-chunk embedding remains synchronous so explicit reindex preserves its
incremental SQLite transaction and batch-commit behaviour. Its Ollama request
uses a separate connect timeout and the configurable
`DOCUMENT_EMBED_READ_TIMEOUT` (default 120 seconds). Retry backoff is
interruptible. During application shutdown, the lifespan handler signals
synchronous workers; they stop before starting another embedding attempt,
chunk, or document. An already in-flight Requests call cannot be force-cancelled
from another thread, so shutdown may wait for its bounded read timeout.
