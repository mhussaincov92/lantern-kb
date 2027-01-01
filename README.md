# Lantern Knowledge Base — local SQLite document knowledge proxy

**First public Windows preview:** portable x64 and native ARM64 builds are being prepared. See [RELEASE_NOTES.md](RELEASE_NOTES.md) for scope and known limitations, and [WINDOWS_PORTABLE_QUICK_START.md](WINDOWS_PORTABLE_QUICK_START.md) for first-run instructions. Published binaries will appear on the [GitHub Releases page](https://github.com/mhussaincov92/lantern-kb/releases).

**License:** MIT. See [LICENSE](LICENSE). LanternKB is intended to be usable, modifiable, redistributable, and extensible, subject to the MIT copyright and permission notice.

Lantern-KB is a local, OpenAI-compatible proxy with its own intelligent knowledge engine. Its app-facing contract is generic: any client that speaks OpenAI Chat Completions can connect, and normal chat requests receive relevant retrieved context transparently. Lantern is one possible consumer, not a required part of the architecture. The proxy does not require a Lantern-specific SDK, header, endpoint, or model suffix.

SQLite is the authoritative knowledge store. Once documents have been imported, their extracted content, chunks, embeddings, and supported original image assets remain in SQLite independently of the original files. The source documents are an additional import/rebuild source while they remain available.

## Files

- `lantern_kb.py` — canonical API server, controlled importer, and SQLite-backed cache.
- `provider_adapters/` — modular chat-only provider registry, shared contract, and individual provider implementations.
- `embedding_adapters/` — independent vector-embedding provider registry and implementations.
- `lantern_kb.json` — editable runtime configuration, including document and database paths.
- `lantern_knowledge.sqlite3` — authoritative SQLite knowledge store, created automatically at the configured path.
- The document source folders — default to `docs/`, with one or more accessible folders configurable in the JSON file.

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

The dependency minimums are deliberate: FastAPI 0.165.1 requires Starlette
1.6.0 or newer, and Requests 2.33.0 includes the fix for CVE-2026-25645.

## Run

```powershell
uv run python lantern_kb.py
```

A fresh installation listens on `0.0.0.0:8080` (all IPv4 interfaces) so companion devices can connect on a trusted private LAN. This listener is unauthenticated unless `LANTERN_KB_API_KEY` is configured: any device that can reach port 8080 can use the proxy. Use only a trusted private network, restrict TCP 8080 to the Windows Firewall **Private** profile, and never expose the service to the public internet. For same-PC-only operation, set `server.host` to `127.0.0.1` and restart. A phone must use the PC's actual LAN IP address, not `0.0.0.0` or the PC's `127.0.0.1` address.

## OpenAI-compatible clients and optional capabilities

The primary client contract is the ordinary OpenAI-compatible API:

- `GET /v1/models`
- `POST /v1/chat/completions`

A client can use those routes without knowing that Lantern-KB performs retrieval. It does not need to call a Lantern-specific search endpoint, send a proprietary knowledge header, or choose a special model name. Retrieved text is added inside the proxy before the upstream request. Clients that do not understand the optional extensions continue using the same core API.

### Ollama reasoning and chat timeout defaults

For the `ollama` chat adapter, LanternKB sends `reasoning_effort: "none"` when a request does not provide either `reasoning_effort` or `reasoning`. This keeps thinking-capable local models from automatically spending time on a reasoning phase for ordinary questions. A client can opt in per request with a supported value such as `"low"`, `"medium"`, or `"high"`, or by supplying `reasoning.effort`. Ollama decides which named levels each model supports.

The `ollama_native` adapter uses the native `think: false` control by default. It honours an explicit `think` value and maps `reasoning_effort` or `reasoning.effort` to the native thinking control. The generic `openai_compatible` adapter does not inject Ollama-specific defaults.

The default upstream chat read timeout is **600 seconds**. Configure `timeouts.chat_read_seconds` in `lantern_kb.json`, or use the legacy-compatible `OLLAMA_READ_TIMEOUT` environment override. Existing configuration is preserved during upgrades: an existing `chat_read_seconds: 180` remains 180 until the user changes it to 600.

### Capability discovery

`GET /v1/capabilities` returns a small service-specific capability document. It describes the core API and reports which optional extensions are enabled. This endpoint is safe to query even when optional image features are disabled. Clients should treat unknown extension names as unsupported and ignore extensions they do not need.

### Authenticated document catalogue and reindex status

The read-only document inventory is available through two generic endpoints when the proxy has client authentication configured:

- `GET /v1/documents?limit=50&offset=0&q=report` — a bounded, paginated catalogue. The optional `q` filter searches the stored filename; `limit` is capped at 200 and the query is capped at 128 characters.
- `GET /v1/documents/{document_id}` — source-level inspection, including source filename, format, size and timestamps, page spans, block types/locations, and extraction warning codes/severities.

The catalogue reads from SQLite, not the original source folders. It therefore continues to describe indexed knowledge if a source file is moved, disconnected, or deleted. It is deliberately read-only: it does not delete, rename, repair, or re-import anything. It does not return absolute paths, document text, content hashes, raw extraction payloads, or warning message text.

**Security:** the document catalogue is closed unless `LANTERN_KB_API_KEY` is configured. Without a configured key, the routes return 404. Once configured, the existing proxy middleware requires `Authorization: Bearer <key>`. This is intentional because a LAN listener without client authentication must not disclose document filenames or inventory. `GET /v1/capabilities` reports the catalogue as unavailable until the key is configured.

### Live reindex progress

- `GET /reindex/status` — reports the active phase, trigger, timestamps, scan totals, and source/document counters, plus a safe summary of the previous completed scan.
- `/health` also reports the phase and numeric counters.

The status response never includes source or document names, local paths, or document contents. It is safe to poll on an unauthenticated listener because it only exposes service-level progress counters. When a proxy key is configured, normal proxy authentication protects it as well. The existing `POST /reindex` route and its response remain unchanged.

### Optional content-addressed image API

The generic asset extension provides three generic routes:

- `GET /v1/assets?limit=100&offset=0` — a bounded, paginated catalogue of asset IDs, media types, byte sizes, occurrence counts, and relative URLs. It does not load or return image BLOBs.
- `GET /v1/assets/{sha256}/metadata` — occurrence metadata such as document filename, chapter/member, section, alt text, caption, and nearby context. Local absolute source paths are not returned.
- `GET /v1/assets/{sha256}` — the original image bytes for a stored SHA-256 asset address, with its verified media type, an ETag, and immutable cache semantics.

Repeated occurrences of one image still share one underlying asset while keeping their separate provenance records. The entire asset extension is **disabled by default** because it exposes imported asset inventory and original image files to clients that can reach the service.

Enable it in `lantern_kb.json`:

```json
{
  "server": {
    "asset_api_enabled": true
  }
}
```

Or set `LANTERN_KB_ASSET_API_ENABLED=true`. When the extension is disabled, the asset route returns 404. Set `LANTERN_KB_API_KEY` when clients need a credential; clients send it as a Bearer token. The same proxy authentication middleware applies to the capability and asset routes as to the core API. Without a configured key, keep the service behind a trusted network boundary.

## Modular provider adapters

Chat transport behavior is kept in the `provider_adapters/` package, separate from the generic API and retrieval engine. A chat adapter owns only the chat endpoint, provider-specific authentication headers, request preparation, non-stream response normalization, stream translation, and multimodal image encoding. It does not parse model catalogues or construct model-list URLs. Model discovery has a separate registry and owns its parser, catalogue endpoint, base URL, and credential.

Built-in chat adapters are:

- `ollama` — OpenAI-compatible `/v1/chat/completions` against Ollama.
- `ollama_native` — Ollama's native `/api/chat` protocol. Its NDJSON stream is translated into downstream OpenAI-compatible SSE.
- `openai_compatible` — the standard `/v1/chat/completions` request contract.

Built-in model-discovery adapters are registered separately in `model_discovery_adapters/`:

- `ollama` and `ollama_native` — Ollama's `/api/tags` catalogue.
- `openai_compatible` — the standard `/v1/models` catalogue.

When `providers.model_discovery_adapter` is empty, it inherits `providers.adapter` for backwards compatibility. Set it explicitly to use a different catalogue protocol/provider. Its optional `providers.model_discovery_base_url` and `MODEL_DISCOVERY_API_KEY` are independent of the chat base URL and `UPSTREAM_API_KEY`. The older `upstream.model_list_url` remains a full-URL override, and the model-specific key falls back to `UPSTREAM_API_KEY` when unset.

Set the provider and its modules in `lantern_kb.json`:

```json
{
  "upstream": {
    "base_url": ""
  },
  "providers": {
    "adapter": "ollama_native",
    "model_discovery_adapter": "openai_compatible",
    "model_discovery_base_url": "https://models.example/v1",
    "modules": {
      "chat_requests": true,
      "model_discovery": true,
      "multimodal": true
    }
  }
}
```

The empty `upstream.base_url` preserves the legacy `upstream.ollama_url` as the default chat base. Set `providers.adapter` and `upstream.base_url` for chat; an API root ending in `/v1` is accepted. Model discovery inherits the chat adapter/base by default, or can be selected independently with `providers.model_discovery_adapter`, `providers.model_discovery_base_url`, `LANTERN_KB_MODEL_DISCOVERY_ADAPTER`, and `LANTERN_KB_MODEL_DISCOVERY_BASE_URL`. Explicit `upstream.chat_completions_url` and `upstream.model_list_url` values remain full-URL overrides. Set `UPSTREAM_API_KEY` for chat authentication and optionally `MODEL_DISCOVERY_API_KEY` for a different catalogue credential; the latter takes precedence for model discovery.

The three module switches are independent:

- `chat_requests` — enables the selected chat adapter's endpoint and request/response/stream translation. When off, chat uses the generic OpenAI-compatible pass-through adapter.
- `model_discovery` — enables the separately selected catalogue adapter. When off, discovery uses the generic `/v1/models` adapter.
- `multimodal` — enables the selected chat adapter's image-content encoding. When off, retrieved image bytes are not attached to chat requests; text retrieval and normal chat continue.

Each switch defaults to `true`. Environment overrides are `LANTERN_KB_PROVIDER_CHAT_REQUESTS_ENABLED`, `LANTERN_KB_PROVIDER_MODEL_DISCOVERY_ENABLED`, `LANTERN_KB_PROVIDER_MULTIMODAL_ENABLED`, `LANTERN_KB_PROVIDER_ADAPTER`, and `LANTERN_KB_MODEL_DISCOVERY_ADAPTER`. The separate model-discovery base URL can be supplied with `LANTERN_KB_MODEL_DISCOVERY_BASE_URL`. JSON values accept true/false (or the usual boolean strings). Changes require a service restart.

Chat adapters can be registered through `provider_adapters.register_adapter()`; catalogue adapters use the independent `model_discovery_adapters.register_adapter()` registry. An adapter for a different chat protocol must translate the full chat request, authentication headers, non-stream response, and streaming events; changing only the image field is not sufficient. Runtime boundaries also validate JSON objects, model ID lists, chat request/response envelopes, embedding payloads, and stream state/lines. Malformed extension-adapter output is rejected before it reaches a provider or client; discovery retains its stale-catalogue fallback, and streaming failures use a safe SSE error terminator. The proxy's own `LANTERN_KB_API_KEY` is never handed to an upstream adapter or forwarded upstream. Unknown adapter IDs fail at startup rather than silently selecting the wrong wire format. Configured and active chat/catalogue adapters and their module switches are reported by `GET /v1/capabilities`. Chat protocol reporting distinguishes the configured adapter from the effective adapter used on requests; when chat request translation is disabled, the capability response names the generic fallback rather than reporting the configured provider as active. `/health` reports the same configured/active distinction.

## Independent embedding and retrieval pipelines

Embeddings have their own adapter registry in `embedding_adapters/`. They are not tied to the chat provider, model, URL, or authentication key. Built-in embedding adapters are:

- `ollama_legacy` — preserves the existing `/api/embeddings` request shape (the compatibility default).
- `ollama_native` — uses Ollama's current `/api/embed` endpoint and its `input`/`embeddings` request/response shape.
- `openai_compatible` — uses `/v1/embeddings`.

Configure the embedding pipeline independently:

```json
{
  "embeddings": {
    "enabled": true,
    "adapter": "ollama_native",
    "base_url": "",
    "model": "nomic-embed-text",
    "indexing_enabled": true,
    "query_enabled": true
  },
  "retrieval": {
    "enabled": true
  }
}
```

An empty `embeddings.base_url` falls back to `upstream.ollama_url`, not the chat provider's `upstream.base_url`. This permits chat and embeddings to use separate services. The optional `embeddings.model` overrides the legacy `upstream.embedding_model`; existing `EMBED_MODEL` configuration remains supported. Set `EMBEDDING_API_KEY` in the process environment when the embedding provider needs a key. It is separate from `UPSTREAM_API_KEY` and the client-to-proxy `LANTERN_KB_API_KEY`.

**Default local Ollama prerequisite:** the default embedding model, `nomic-embed-text`, must be installed into Ollama by the user before document indexing or semantic retrieval can work:

```powershell
ollama pull nomic-embed-text
ollama list
```

The portable executable does not contain this model and never runs a model download automatically. It is independent of the chat model selected by a client; seeing a chat model in `/v1/models` does not prove that the embedding model is installed. The portable quick start puts this step before the first LanternKB launch.

The embedding switches are independent:

- `embeddings.enabled` — master switch for the embedding pipeline.
- `embeddings.indexing_enabled` — when off, source documents and extracted content are still imported into SQLite, but no new document vectors are generated. Existing vectors are retained.
- `embeddings.query_enabled` — when off, semantic query embeddings are not requested. If hybrid lexical retrieval is enabled, it can still supply text-only search results.
- `retrieval.enabled` — when off, the chat service bypasses knowledge retrieval entirely. Document ingestion and the ordinary chat API remain available.

Environment overrides are `LANTERN_KB_EMBEDDINGS_ENABLED`, `LANTERN_KB_EMBEDDING_INDEXING_ENABLED`, `LANTERN_KB_EMBEDDING_QUERY_ENABLED`, `LANTERN_KB_EMBEDDING_ADAPTER`, `LANTERN_KB_EMBEDDING_BASE_URL`, `LANTERN_KB_EMBEDDING_MODEL`, and `LANTERN_KB_RETRIEVAL_ENABLED`. The `retrieval.hybrid.enabled` setting continues to control the separate lexical/hybrid index. Changes require a service restart.

New embedding backends can be added independently by implementing `EmbeddingAdapter` in `embedding_adapters/base.py` and registering an instance through `embedding_adapters.register_adapter()`. Chat adapters and embedding adapters have separate registries: adding or disabling one does not force a matching adapter to be installed for the other pipeline. All four pipeline registries use the shared `adapter_contracts.py` lifecycle: built-ins are constructed through the same no-argument initialisation and validation path as extension adapters, and registration applies consistent ID, metadata, duplicate, and explicit-replacement rules. Each pipeline still validates its own required protocol hooks and endpoint paths.

### Independent reranking adapters

The reranking stage has its own registry in `reranking_adapters/`. Its contract receives the query plus independently ranked candidate sets and must return an ordered subset of those existing passage identities. The built-in `reciprocal_rank_fusion` adapter preserves the current deterministic semantic/lexical RRF behaviour.

Configure it independently of the chat, model-discovery, and embedding providers:

```json
{
  "reranking": {
    "enabled": true,
    "adapter": "reciprocal_rank_fusion"
  }
}
```

Use `LANTERN_KB_RERANKING_ENABLED` and `LANTERN_KB_RERANKING_ADAPTER` as environment overrides. When disabled, hybrid retrieval keeps semantic rank order without invoking a reranker. If a selected reranker fails or returns an invalid/invented/duplicate passage, Lantern-KB logs the failure and falls back to semantic candidates rather than breaking chat retrieval. Implement `RerankingAdapter` and register it with `reranking_adapters.register_adapter()` to add another reranking strategy. The active reranker and available adapters are reported by `GET /v1/capabilities` and `GET /health`.

These switches do not delete imported documents, image assets, existing embeddings, or SQLite knowledge. Turning a pipeline off pauses that work; turning it back on lets the normal scan/reindex process resume. Persisted vector rows are scoped by an embedding-space identity derived from the adapter, effective endpoint, and model. The historical `ollama_legacy` endpoint retains its existing model-only key for compatibility; selecting another adapter or endpoint creates a separate vector set and backfills from the SQLite document text. Older vectors are retained rather than overwritten or deleted.



### Optional multimodal retrieval

A client does not need to request images itself. When this feature is enabled, Lantern-KB can attach images belonging to retrieved passages to the last user message. The selected chat adapter chooses the upstream representation: OpenAI-compatible providers receive standard `image_url` data-URI parts; native Ollama receives base64 image strings in its message `images` array.

The setting is off by default. Enable it only when the upstream model is known to accept OpenAI-compatible image content, and list the exact upstream model IDs. The proxy does not infer vision support from model names:

```json
{
  "retrieval": {
    "images": {
      "enabled": true,
      "vision_models": ["your-exact-vision-model-id"],
      "max_per_request": 3,
      "max_total_bytes": 6291456
    }
  }
}
```

The per-request limits are bounded: one to eight images and at most 16 MiB of original image bytes in total. The default budget is three images and 6 MiB. Only assets whose SHA-256 markers occur in the retrieved text passages are eligible. Multimodal forwarding is conservatively limited to PNG, JPEG, and WebP; other formats remain available through the asset API and their extracted text metadata. The configured model allowlist controls which requests receive image parts; unlisted and text-only models keep their original text-only request shape. If optional image loading fails, the chat continues with retrieved text rather than failing the whole completion. This is retrieval-conditioned image context, not image-native search: the text query selects passages, and images associated with those passages may be attached. Incoming user images do not currently drive image-similarity retrieval.

These are generic service capabilities, not per-application switches. A client that needs none of them can ignore them entirely.

## Optional Windows executable build (PyInstaller)

The source-based runtime uses `lantern_kb.py` and the adjacent
`provider_adapters/` and `embedding_adapters/` packages, plus the external
`lantern_kb.json` configuration and `lantern_knowledge.sqlite3` database. A one-file Windows
executable bundles the Python modules, while keeping configuration and data
external.
For a Windows one-file executable, build on Windows using the optional
PyInstaller dependency:

```powershell
uv sync --extra build
uv run pyinstaller --noconfirm --clean --onefile --name LanternKB lantern_kb.py
```

The executable is written to `dist\\LanternKB.exe`. Run it from the folder
where you want its external configuration and database to live. On first
launch it creates `lantern_kb.json` beside the executable; the configured
SQLite database is created at its independently configured path. Source
documents remain in the folders listed by `paths.document_directories` (or the
legacy `paths.documents_directory` setting).

PyInstaller builds are platform-specific: create the Windows executable on
Windows. GitHub Actions runs the Windows Python regression suite and builds
the packaged executable on changes to the feature branch. The package smoke
checks cover seven document formats, embedded and standalone image persistence,
SQLite restart recovery, and the safe executable updater's preservation of configuration,
databases, source folders, logs and other user files. These are automated CI
checks, not release certification or a substitute for final host-specific
acceptance. See the dated verification record in
`JOB1_IMPLEMENTATION_PLAN.md`. Keep the JSON and SQLite files outside the
executable so settings and imported data survive executable upgrades.


Ollama must be running on `http://127.0.0.1:11434`, and the embedding model
must be available:

```powershell
ollama pull nomic-embed-text
```

The chat model should also be installed in Ollama. A fresh installation
leaves `upstream.default_model` blank rather than assuming a particular model.
Set it to a model installed in Ollama, or let each client choose an available
model from `/v1/models` and send that model ID with its chat request.

## Safe Windows executable updates

Use the repository's updater when replacing an existing Windows installation.
It is intentionally conservative: it refuses to proceed while the installed
`LanternKB.exe` is running, performs a dry-run with `-WhatIf`, backs up the
exact active JSON configuration and previous executable, and then replaces
only `LanternKB.exe`. The configuration stays byte-for-byte unchanged during
the file swap; LanternKB's tested startup migration merges any new defaults
while preserving the user's folder list, interval, model and other settings.

The updater hashes the installation tree, configured source folders, SQLite
database, adjacent SQLite sidecars/backups, and active configuration before
and after the replacement. If any protected file changes, it restores the
previous executable and reports the mismatch. It never creates missing
additional source folders, deletes source files, switches databases, or
replaces logs.

First preview, then run the same command without `-WhatIf` after stopping
LanternKB cleanly:

```powershell
.\tools\windows\Update-LanternKB.ps1 -InstallDirectory 'C:\LanternKB' -NewExecutable '.\dist\LanternKB.exe' -WhatIf

.\tools\windows\Update-LanternKB.ps1 -InstallDirectory 'C:\LanternKB' -NewExecutable '.\dist\LanternKB.exe'
```

Stop LanternKB with Ctrl+C in its console, or through its service manager. The
updater does not kill processes or force-close SQLite. Run it against a
disposable installation first; the Windows CI package suite includes a
preservation test for the updater. Keep the timestamped backups until the
updated service passes health and retrieval checks.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the native PDF
table adapter's direct and transitive dependency licence notices.

## Import and search

The default document source is `docs/`. Add further folders by listing them in
`paths.document_directories`; each source is scanned independently and a
missing extra folder does not stop healthy sources.

The automatic scanner uses this configuration:

```json
{
  "paths": {
    "document_directories": ["docs", "D:/Research", "E:/Reference"]
  },
  "ingestion": {
    "auto_scan": {
      "enabled": true,
      "interval_seconds": 300,
      "scan_on_startup": true
    }
  }
}
```

The interval is measured in whole seconds and accepts values from 1 through
2,147,483,647. The default is 300 seconds (five minutes). Disabling automatic
scanning leaves manual `POST /reindex` available. The historical flat settings
`ingestion.auto_scan_enabled` and `ingestion.scan_interval_seconds` remain
accepted and are migrated into the nested configuration when defaults are
merged. The running service watches these configuration values and applies changes to
`paths.document_directories` and `ingestion.auto_scan` without a restart.
Changes are detected within a few seconds. A change to the source-folder list
or automatic-scan enablement/interval resets the next scan time; disabling
automatic scanning leaves manual `POST /reindex` available. Changing
`scan_on_startup` takes effect on the next service start. Other application
settings retain their current restart-required behaviour.

Put supported documents in each configured source folder:

- `.txt`, `.log`, `.json`
- `.md` — Markdown text and pipe tables with a valid header-separator row; table-like text inside fenced code blocks is left alone
- `.pdf` — native text and page/resource image provenance, plus cell-aware extraction of ruled tables through the selectable `pdfplumber` layout adapter; `pypdf_legacy` remains available as a fallback/compatibility choice
- `.docx` — paragraphs, tables and embedded pictures; only explicitly marked table-header rows are treated as headers
- `.csv` — quoted records, embedded newlines, ragged rows and empty cells are retained positionally
- `.html`, `.htm` — readable text and semantic tables, including captions, explicit header rows, and row/column spans
- `.epub` — book metadata and chapter content in publication reading order, with referenced chapter images and figure captions
- `.xlsx`, `.ods` — workbook and worksheet order, position-preserving cell tables, formula text with any stored cached result, dates, merged-cell relationships and hidden-sheet warnings
- Standalone `.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`, `.tif`, `.tiff`, `.webp` and `.svg` image files

XLSX and ODS readers use Python's standard library only; they add no runtime
package dependency and run entirely on the local machine. Worksheet rows and
columns remain positional, so blank cells are not shifted and LanternKB does
not guess a header row. Formulas are recorded as formula text with the
workbook's stored cached value when one exists; LanternKB does not calculate
or refresh formulas. External workbook relationships are ignored, and macros
are never executed. Legacy binary `.xls` and macro-enabled `.xlsm` files are
not supported. Spreadsheet ZIP/XML input is bounded and checked for duplicate
members, unsafe member paths, suspicious compression ratios, oversized
archives, and DTD/entity declarations before extraction.

CSV has no standard marker that distinguishes a header record from a data record.
For that reason, LanternKB does **not** guess: the default
`ingestion.csv_header_mode` is `"none"`, so every CSV record is retained as
data and columns are called `Column 1`, `Column 2`, and so on. When a
particular CSV source is known to use its first record as a header, opt in
explicitly in `lantern_kb.json`:

```json
{
  "ingestion": {
    "csv_header_mode": "first_row"
  }
}
```

The equivalent environment override is `LANTERN_KB_CSV_HEADER_MODE=first_row`.
The equivalent environment override is `LANTERN_KB_CSV_HEADER_MODE=first_row`.
The accepted values are `none` and `first_row`.

### Native PDF layout and optional OCR

Native PDF table layout and OCR are separate, independently selectable stages.
The default `ingestion.pdf_layout_adapter` is `pdfplumber`, which uses the
PDF's drawn lines and rectangles to identify table cells. It preserves blank
cell positions and joins visual line wraps within a cell using spaces. Text
outside a detected table remains in page reading order. PDF table rows remain
positional: the adapter does not guess which row is a header.

The previous aligned-row detector remains selectable as
`ingestion.pdf_layout_adapter: "pypdf_legacy"`, or through
`LANTERN_KB_PDF_LAYOUT_ADAPTER=pypdf_legacy`. It also remains the automatic
per-page fallback when the default pdfplumber adapter detects no ruled table,
so unruled, positionally aligned native-text tables keep their previous
behaviour. If the selected layout adapter
cannot open a PDF or fails on a page, pypdf's native text path and its legacy
aligned-row heuristic remain available; the failure is recorded as a typed
extraction warning. The extraction-profile fingerprint records PDF layout
settings only for PDF sources, so changing the PDF adapter does not cause
unrelated DOCX, HTML, CSV, Markdown or text files to be re-extracted.

OCR is an independent optional stage, not a replacement for table layout.
It is disabled by default and runs locally; no page image or extracted text is
sent to a cloud OCR service. The optional `ocr` dependency extra provides
RapidOCR 3.10.1, ONNX Runtime 1.31.1, PDFium 5.16.1 and headless OpenCV 5.1.0.95.
A normal `uv sync` does not install this runtime. For editable Python testing,
install it with `uv sync --extra ocr`; an OCR-enabled Windows one-file build
uses `uv sync --extra build --extra ocr` and
`tools/build_windows_exe.ps1`.

The runtime is imported only when a PDF page actually needs OCR. The frozen
build verifies the three pinned ONNX model hashes and embeds compressed model
bytes inside the executable's Python archive. ONNX Runtime receives those
bytes directly; the model files are not extracted into the temporary
application directory. The OCR configuration remains disabled by default.

Example configuration for a build that includes the local OCR runtime:

```json
{
  "ingestion": {
    "pdf_layout_adapter": "pdfplumber",
    "pdf_ocr": {
      "enabled": true,
      "adapter": "rapidocr",
      "language": "en",
      "dpi": 220,
      "max_page_pixels": 12000000,
      "max_pages": 2000
    }
  }
}
```

The corresponding environment overrides are
`LANTERN_KB_PDF_LAYOUT_ADAPTER`,
`LANTERN_KB_PDF_OCR_ENABLED`,
`LANTERN_KB_PDF_OCR_ADAPTER`,
`LANTERN_KB_PDF_OCR_LANGUAGE`,
`LANTERN_KB_PDF_OCR_DPI`,
`LANTERN_KB_PDF_OCR_MAX_PAGE_PIXELS`, and
`LANTERN_KB_PDF_OCR_MAX_PAGES`. OCR page count, DPI and rendered-pixel
limits are validated before use. The shared pipeline suppresses reflowed or
near-identical OCR sentences already present in native text, while retaining
genuinely additional sentences and page/engine/confidence provenance.

For HTML, a `thead` section or `th` cells provide source-confirmed header
semantics. Markdown tables need the formal pipe-table separator row. DOCX
requires its explicit table-header marker. Native PDF layout can recover cell
boundaries and wrapped cell contents, but an ordinary PDF does not usually
mark which row is a header; PDF rows therefore remain positional rather than
having a guessed first row promoted to column names.

Every serializer retains empty cells and does not shift later values to fill
gaps. Merged HTML cells keep explicit empty continuation positions and report
their span geometry. Cell text is quoted unambiguously, so commas, quotes,
newlines and literal pipe characters do not become accidental delimiters.

The service starts a background corpus scan after loading the existing SQLite
cache. It monitors every configured source folder on the configured interval;
manual `/reindex` is also available for an immediate verification scan. The
scanner considers regular supported files under each configured root. Source
files default to a 64 MiB maximum, and extracted text from any one
document is separately limited to 64 MiB. The extracted-text budget is enforced
while processing PDF pages, EPUB chapters, DOCX paragraphs/tables, CSV rows and
HTML text; configure `ingestion.max_extracted_text_bytes` or
`LANTERN_KB_MAX_EXTRACTED_TEXT_BYTES` to choose a limit from 1 MiB to 256 MiB. It skips symbolic-link files, linked directories, Windows junctions and
other reparse points, and refuses paths that resolve outside the folder that
provided each source path.
Individual source files are limited to 64 MiB by default; oversized files are
counted as skipped rather than read or imported. Configure
`ingestion.max_file_bytes` or `LANTERN_KB_MAX_DOCUMENT_BYTES` to use a limit
from 1 MiB to 256 MiB. Before parsing a DOCX, LanternKB also checks its ZIP
metadata: no more than 10,000 members, 64 MiB per uncompressed member, 128 MiB
uncompressed in total, and a maximum 1,000:1 compression ratio. PDF extraction
also stops before page-text processing when a document exceeds 10,000 pages.
Startup loads the active embedding model's vectors from SQLite into a validated,
read-only in-memory cache. Ordinary chat embeds only the incoming query and
scores it against that cache.

New or changed files are picked up automatically by the background scanner.
Run an immediate manual scan at any time:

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

- Extracted text, embeddings and original image bytes are stored in SQLite. Chunk records store offsets into the one saved copy of each document's text, avoiding duplicated overlapping chunk text.
- Row-aware table chunking is implemented and verified on `feature/native-pipeline-adapters` (Windows run #454). For table passages, `chunks.start_offset` and `end_offset` still identify one real, contiguous slice of the canonical `documents.extracted_text`; repeated table headers, captions, section/page provenance and merged-cell context are stored separately in `chunks.chunk_context`. The combined passage used by embeddings and keyword search is the context, followed by two newline characters, followed by that canonical source slice. Plain prose retains character-window chunking.
- Chunk layout is explicitly versioned: version 1 is the existing character-window layout; version 2 is the row-aware table layout. Large tables are grouped by complete consecutive rows. An oversized individual row is kept intact rather than silently shortened. If safe limits or embedding validation prevent a complete replacement, the staged candidate is discarded and the previous chunk/embedding/keyword records are retained.
- When separate source files deduplicate to the same canonical document and table range, row-aware context keeps the distinct source filenames and their section/page details together. The full source paths and complete provenance remain in the separate Priority 3 source records in SQLite.
- Original image bytes are stored once in `image_assets`, keyed by their SHA-256 content hash. Each appearance is stored separately in `image_occurrences`, linked to the durable document and image asset with its source path/member, block position, serialized-text offsets, section, alt text, caption and nearby context.
- Repeated uses of the same binary image share one asset record but retain separate occurrence records. A reused EPUB illustration can therefore belong to more than one chapter without losing either chapter relationship.
- Images imported from DOCX retain paragraph/table-cell or header/footer provenance; EPUB images retain chapter and XHTML-member provenance; PDF images retain page and image-resource provenance. PDF association is page/resource-level rather than a guaranteed physical-coordinate or caption match.
- Each image is limited to 16 MiB, a document is limited to 64 MiB of unique stored image bytes and 5,000 image occurrences. Unsupported or over-limit images are reported as extraction warnings rather than causing text extraction to be discarded.
- The original image BLOB is preserved; the optional PDF OCR stage is separate from native table layout and remains disabled unless a local OCR runtime is installed and explicitly selected. Visual descriptions and vision-model embeddings remain separate capabilities. SVG is stored as an image asset, not executed as document code.
- SQLite retains the imported extracted text, image BLOBs, occurrence metadata, chunk metadata and embeddings. After a successful import, the original file is not needed for searching or retrieving an already-imported image; deleting or moving it does not remove that knowledge.
- If the SQLite database is lost while the original source documents are still available, point `document_directories` (or legacy `documents_directory`) at those files, initialise a fresh database, and run `/reindex` to rebuild the knowledge store and embeddings.
- If the original source documents are lost or erased, SQLite remains the source of truth for everything already imported. Do not clear, recreate, or overwrite the database merely because the source folder is missing.
- Removing a file from `docs/` does **not** delete its imported knowledge.
- Identical extracted text is stored only once, even if it is imported from
  differently named files.
- Explicit reindex verifies extracted content hashes even when a file's size
  and modification timestamp have not changed.
- If a file changes, the new content is imported. The previous imported
  content is retained in the database as an older record.
- Backing up `lantern_knowledge.sqlite3` is strongly recommended: it preserves the current index and avoids a lengthy re-embedding operation. If the original documents have also been lost, the database backup may be the only remaining copy of the imported knowledge. See [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md) for a verified Windows PowerShell backup, integrity-check, and restore procedure.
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

Model discovery has a configurable 10-second request timeout and is cached
for 10 seconds by default. Only model IDs returned by the configured upstream
are advertised. A successfully discovered empty catalogue remains empty.
If the upstream becomes unavailable, the proxy serves the last successfully
discovered catalogue during the cache backoff window; if no successful
catalogue exists, the endpoint returns HTTP 502 rather than inventing models.

Query embeddings now use the same cancellable async client. Synchronous Requests
sessions remain for document-embedding work during automatic scans and manual
reindexing; those
sessions are registered and closed during application shutdown.

Both embedding paths request identity-encoded responses and enforce a 1 MiB
response-body ceiling before JSON parsing. Embedding vectors are limited to
16,384 values, and oversized stored SQLite embedding BLOBs are rejected before
NumPy copies them. This prevents malformed upstream dimensions from creating
unexpectedly large per-vector allocations before the cache-generation budget
is checked.

Job 2 regression tests cover async retrieval, query-embedding cancellation, SSE
framing, upstream HTTP error conversion, model discovery caching and recovery,
API compatibility, and downstream cancellation closing the upstream response. They are offline tests;
they do not contact Ollama or the live knowledge database.

## Cache and reindex behaviour

- SQLite is the authoritative knowledge store; the in-memory vector cache is disposable and rebuilt from SQLite at startup.
- The background corpus scanner checks every configured `paths.document_directories` folder; explicit `POST /reindex` remains available for an immediate scan and content-hash verification.
- Automatic scans use file size and modification time to avoid reopening unchanged files. Changed/new files are checked for stability before extraction and checked again after extraction. An unstable file is deferred to a later scan instead of indexing a partial copy.
- Automatic scans and manual `/reindex` share the same non-blocking ingestion lock. If another scan is active, the new request is rejected with HTTP 409 or the scheduled scan is skipped until its next interval; overlapping ingestion/cache publication is not allowed.
- Automatic scans run promptly after startup, then schedule the next check after the prior scan has completed plus the configured interval. The default interval is 300 seconds (five minutes).
- Concurrent `/reindex` requests are rejected with HTTP 409 rather than waiting behind another ingestion run.
- Reindex API errors keep their HTTP status and JSON fields but return generic diagnostic text; detailed exception paths and source filenames remain in the local LanternKB server logs, not in the response sent over the network. The `database` field in reindex and health responses contains only the database filename, not its absolute path.
- A replacement cache is published only after ingestion completes without partial failures and the complete replacement validates. A failed rebuild leaves the previous cache generation in service and reports it as dirty.
- `/health` keeps `status: ok` as the process-liveness signal and adds `readiness: ready|degraded`; `cache_ready` is false when the active cache is missing, uses the wrong model, or is dirty. It also reports generation, dimensions, row count, and a generic cache-error indicator. The `database` field contains only the database filename, not its absolute path. Detailed cache exception text remains in the local server logs and is not returned by the health endpoint.
- An imported non-empty document set with no stored chunks is treated as an indexing problem, not as a healthy empty cache. Run `/reindex` to repair it.

## Configuration

Edit `lantern_kb.json`; changes to document source folders and `ingestion.auto_scan` are reloaded by the running service within a few seconds. Other application settings retain their restart-required behaviour. Document and database paths are independent. Multiple source folders can be configured:

```json
{
  "paths": {
    "document_directories": [
      "docs",
      "C:\\Users\\YourName\\Documents",
      "D:\\Research"
    ],
    "database_file": "C:\\LanternKB\\lantern_knowledge.sqlite3"
  },
  "ingestion": {
    "auto_scan": {
      "enabled": true,
      "interval_seconds": 300,
      "scan_on_startup": true
    },
    "file_stability_check_seconds": 0.5
  },
  "maintenance": {
    "enabled": true,
    "interval_seconds": 86400,
    "integrity_check_interval_seconds": 604800,
    "compact_min_free_mb": 128,
    "compact_min_free_ratio": 0.2
  }
}
```

`paths.document_directories` accepts one or more filesystem paths. The legacy `paths.documents_directory` string remains supported when the new array is absent. If both are configured, `document_directories` wins and LanternKB logs a compatibility warning; it does not silently combine the two lists. `DOCS_DIR` remains a single-folder environment override. Absolute Windows paths are supported; relative paths are resolved from the application directory. Environment variables such as `%USERPROFILE%` and `~` are expanded. A folder that is unavailable (for example, an unplugged drive or disconnected share) is skipped and reported while the other configured folders continue to be scanned. LanternKB creates its conventional default `docs` folder when needed, but it does not create missing additional folders: a typo or disconnected drive is reported instead of silently becoming an empty directory. Suspicious source names (missing or unsupported extensions, Windows-reserved names, invalid/control characters, trailing dots/spaces, and case-only sibling collisions) produce non-destructive warnings; LanternKB never renames or deletes source files. A missing or deleted source folder never deletes already imported SQLite knowledge.

The existing environment-variable settings remain available as overrides for advanced use. Set `UPSTREAM_API_KEY` to send a server-side Bearer token to the configured chat and model-list endpoints; the key is deliberately kept out of the JSON file. Set `LANTERN_KB_API_KEY` to require a Bearer token from every client calling the proxy's HTTP API. These are separate credentials: the proxy access key is never sent to an upstream provider, and `UPSTREAM_API_KEY` takes precedence for upstream requests.

Lantern already has an optional API-key field in its server settings. When `LANTERN_KB_API_KEY` is enabled, enter that key there and add the proxy manually; automatic network discovery does not authenticate probes. When proxy authentication is disabled, a client Bearer token may be forwarded to an explicitly configured compatible chat/model-list endpoint if no server-side upstream key is set. Client keys are never forwarded to the default local Ollama endpoints. Model discovery using individual client keys bypasses the shared model-list cache so one provider account's catalogue is not served to another. With neither key configured, the API has no client authentication. Fresh installations bind to `0.0.0.0` so trusted-LAN companion devices can connect; every device that can reach the listener can call the API. Keep this on a trusted private network, restrict Windows Firewall to the Private profile, configure `LANTERN_KB_API_KEY` when client authentication is required, and never expose the service directly to the public internet. Existing configuration files retain their saved `server.host` value during upgrades.

Bearer credentials sent over plain HTTP are visible to anyone able to observe that network traffic, so use a trusted network or protect remote access with HTTPS/a secure tunnel. Do not put either secret in the JSON configuration file or share them in logs. HTTPX and LanternKB diagnostic logs remove URL query strings and fragments, where providers sometimes place API credentials; the actual upstream request URL is unchanged.

Incoming `POST /v1/chat/completions` bodies are limited to 32 MiB by default. The proxy checks both a declared `Content-Length` and the actual streamed bytes before JSON parsing, returning HTTP 413 when the request is too large. This also bounds large multimodal/image requests without changing the message format or rewriting image content. Configure `server.max_chat_request_bytes` or set `LANTERN_KB_MAX_CHAT_REQUEST_BYTES` to choose a limit from 1 MiB to 256 MiB; restart LanternKB after changing it.

The proxy allows two concurrent chat requests by default. A slot is acquired before the request body is read and remains held until the non-streaming response finishes or the SSE stream completes/is cancelled. Additional chats wait without buffering their request bodies. Configure `server.max_concurrent_chats` or `LANTERN_KB_MAX_CONCURRENT_CHATS` to select 1–16 simultaneous chats. This is a proxy-side limit; it does not change the Lantern request format or the upstream streaming protocol. When an upstream chat request fails, both streaming and non-streaming paths return the HTTP status without downloading the upstream error body. Successful streaming and successful non-streaming JSON responses retain their existing behaviour. Model discovery reads at most 4 MiB of uncompressed upstream JSON; successful non-streaming chat responses read at most 16 MiB. Both request identity encoding and check actual streamed bytes as well as declared length before JSON parsing. The SSE streaming chat path remains streamed.

Changing the document source directories never deletes previously imported SQLite records. SQLite remains authoritative even when a configured folder is empty, moved, disconnected, or erased. If the database itself is lost but the original documents still exist, point `document_directories` at them and run `/reindex` to rebuild the database. Changing `database_file` points the service at a different database; it does not move or copy the old database. Treat that as selecting a different knowledge store, not as a routine path change.

### Automatic corpus scanning and maintenance

- `ingestion.auto_scan.enabled` enables the background scanner (default `true`). Set it to `false` to return to manual-only ingestion.
- `ingestion.auto_scan.interval_seconds` is the delay after a completed scan before the next scheduled scan (default `300`; minimum `1`; maximum `2147483647`). A one-second setting is accepted but does not interrupt an active scan; the next scan starts only after the previous one completes.
- `ingestion.auto_scan.scan_on_startup` controls whether the first scan runs immediately after startup (default `true`). When disabled, the first automatic scan is delayed until the configured interval.
- Historical `ingestion.auto_scan_enabled` and `ingestion.scan_interval_seconds` keys remain supported and are migrated into the nested schema.
- `ingestion.file_stability_check_seconds` is the one-time sampling window used to detect files that are still being copied (default `0.5`; range `0` to `30`). The scanner samples all discovered source files, waits once, then compares their size and modification time. It also checks each file again after extraction. Unstable files are deferred.
- Automatic scans use metadata to skip unchanged files quickly. Manual `/reindex` continues to extract and hash content even when size and modification time are unchanged, so it can detect a rewrite that preserved filesystem metadata.
- The console prints a startup summary and meaningful scan/cache/maintenance changes. Unchanged scheduled scans are logged at DEBUG level rather than filling the command window. Warnings and failures remain visible.
- `/health` reports scan start/completion/next-run times, source-folder availability from the last completed scan, last scan and filename-warning counters, configuration-recovery status, cache readiness/generation, SQLite and WAL sizes, journal mode, free-page ratio, last and next maintenance times, last integrity check, checkpoint information, and compaction history. Both the existing `*_source_directories` fields and the spec-aligned `*_document_directories` aliases are retained. It does not expose configured absolute source-folder paths or probe potentially disconnected shares while answering health requests.
- `maintenance.enabled` toggles SQLite maintenance (default `true`). `maintenance.interval_seconds` defaults to one day and has a minimum of 60 seconds. Maintenance has its own background schedule, independent of corpus scanning, so it still runs when automatic scanning is disabled or configured for a long interval. Each pass attempts a passive WAL checkpoint and runs `PRAGMA quick_check(1)` at the configured integrity interval (default seven days). If every WAL frame has been checkpointed and no reader is blocking it, the maintenance pass also truncates the now-redundant WAL sidecar to reclaim disk space; an active reader defers truncation until a later pass.
- SQLite `VACUUM` is only attempted when the free-page list contains at least `maintenance.compact_min_free_mb` MiB (default `128`) and at least `maintenance.compact_min_free_ratio` of the database pages (default `0.2`, or 20%). Maintenance runs while the ingestion lock is held, never during another ingestion/cache build. It is not run after every scan, and it is skipped if the integrity check fails. A checkpoint or compaction failure is reported but does not take the chat service offline.

At startup the command window reports the current corpus size, configured folder count, database and WAL sizes, embedding-cache readiness, scan interval, and maintenance policy. Folder availability is reported after the first scan. Each successful scan reports a single summary rather than emitting one INFO line per unchanged document. Scheduled maintenance reports checkpoint, integrity, free-page and compaction results only when a maintenance pass actually runs.

The first run creates `lantern_kb.json` if it is missing. The complete starter
file is prepared before being published, and the final create-if-absent step is
atomic: simultaneous first launches cannot overwrite one another's completed
configuration. Each startup emits a value-free migration report showing known
setting keys retained, migrated, defaulted and unresolved. The local report
contains key paths and counts only, never configured values; `/health` exposes
only aggregate counts. Unknown extension keys are preserved and counted
without disclosing their names.
When a later version introduces new settings, the service merges
only missing defaults into the existing JSON, preserving custom values and
unknown extension keys. Before any migration or safe-repair write, it saves the
exact previous bytes as `lantern_kb.json.pre-migration-<timestamp>.bak`.
Repairs are limited to comments and trailing commas outside quoted strings,
paired smart-quote delimiters outside valid JSON strings, case-only variants of
known keys, and a short allowlist of explicit aliases such as
`document_dirctories` and `intervel_seconds`. Known logging-level enum values
are normalised for case only; normal curly punctuation inside valid JSON strings
is preserved. If `lantern_kb.json` is
missing, the loader checks only documented case-only and small typo variants:
`Lantern_KB.JSON`, `lantern-kb.json`, `lanternkb.json`,
`lanter_kb.json`, and `lantern_kb.josn`. Exactly one valid candidate is
backed up and copied to the canonical name; multiple candidates or an invalid
candidate are left untouched and require an explicit `LANTERN_KB_CONFIG`
choice. An explicit environment override always wins. Duplicate or conflicting
keys, invalid values, and syntax that would require guessing are left untouched
and reported rather than replaced with defaults. The historical
`paths.documents_directory` value is migrated into a one-item
`paths.document_directories` list while preserving the original property.
Upstream URLs must be absolute HTTP(S) URLs with a hostname; embedded
URL credentials and fragments are rejected. Empty optional chat/model-list URLs
select the Ollama defaults. Invalid setting types, non-finite timeout values,
empty model names, and out-of-range retrieval settings fail at startup rather
than surfacing later as confusing request failures.

### One running LanternKB instance per database

Only one LanternKB service process may use a given configured SQLite database
at a time. At startup the service obtains an operating-system-managed lock next
to the database. If another LanternKB instance already owns that database, the
new instance stops with a clear error instead of starting with a separate,
potentially stale in-memory cache.

The small `.lantern-kb.lock` marker file beside the database may remain after
LanternKB shuts down. That is normal: the operating system releases the actual
lock automatically when the owning process exits, including after a crash.
The marker file is not the database, is not a backup, and should not be
manually deleted while LanternKB is running. To run a second instance, give it
a different `paths.database_file` value and therefore a separate knowledge
store.

Important configuration fields:

- `paths.document_directories` — one or more folders scanned automatically and by `/reindex`; legacy `paths.documents_directory` remains supported.
- `paths.database_file` — permanent SQLite database path.
- `server.host` and `server.port` — listener address and port (fresh-install default `0.0.0.0:8080` for trusted-LAN access; use `127.0.0.1` for same-PC-only operation).
- `server.max_chat_request_bytes` — maximum incoming chat request body size in bytes (default `33554432`, or 32 MiB; range 1 MiB to 256 MiB).
- `server.max_concurrent_chats` — maximum concurrent chat requests (default `2`; range 1–16).
- `ingestion.max_file_bytes` — maximum size of an individual source document (default `67108864`, or 64 MiB; range 1 MiB to 256 MiB).
- `ingestion.max_extracted_text_bytes` — maximum UTF-8 text retained from one document (default `67108864`, or 64 MiB; range 1 MiB to 256 MiB).
- `ingestion.auto_scan.enabled`, `ingestion.auto_scan.interval_seconds`, `ingestion.auto_scan.scan_on_startup`, and `ingestion.file_stability_check_seconds` — automatic scan toggle, interval in seconds, startup behaviour, and copy-stability sampling window.
- `maintenance.enabled`, `maintenance.interval_seconds`, `maintenance.integrity_check_interval_seconds`, `maintenance.compact_min_free_mb`, and `maintenance.compact_min_free_ratio` — guarded WAL/integrity/compaction policy.
- `upstream.ollama_url` — Ollama embedding endpoint (default `http://127.0.0.1:11434`).
- `upstream.chat_completions_url` — optional full `/v1/chat/completions` URL for another OpenAI-compatible chat server. Leave blank to use Ollama.
- `upstream.model_list_url` — optional full model-list URL for that chat server. It may return an OpenAI `data` array or an Ollama `models` array. Leave blank to use Ollama's `/api/tags`.
- `upstream.embedding_model` and `upstream.default_model` — embedding model and optional default chat model. A fresh configuration leaves `default_model` empty; OpenAI-compatible clients should send the selected model ID with each chat request unless you configure a default.
- `retrieval.chunk_size` — chunk length in characters (default 850; maximum 8,192).
- `retrieval.chunk_step` — distance between chunk starts (default 700; must be from 1 through `chunk_size`).
- Each document is limited to 100,000 chunks and a 4:1 maximum projected chunk-text expansion ratio. Pathological overlap settings are rejected before allocating the chunk list and its repeated text excerpts.
- `retrieval.max_cache_mb` — estimated in-memory cache generation budget (default 512 MiB; range 64–4096 MiB). The budget is checked before allocating the NumPy vector matrix. During a rebuild, the old and new generations can briefly coexist, so temporary cache memory can be higher than this per-generation budget. A second live check also requires the estimated new generation plus 256 MiB of free physical RAM according to the OS. This prevents a rebuild from starting when Windows/Linux reports too little available memory for both LanternKB and the other running workloads.
- `/health` reports `cache_matrix_bytes` and `cache_estimated_bytes` for the active vector cache. These are separate from actual process memory.
- On Windows, `/health` reports the LanternKB process working set and peak working set, private commit, and total/available physical system RAM. On Linux it reports process RSS/peak RSS, private resident pages when available, and total/available RAM from procfs.
- `process_rss_bytes` is the process's current resident memory; `system_ram_total_bytes` and `system_ram_available_bytes` describe the whole machine. `system_ram_used_percent` is derived from the OS-reported physical RAM figures. These values are observations at the time of the health request, not forecasts or Ollama-only memory estimates.
- The meaning of `process_private_bytes` is identified by `process_private_bytes_kind`: Windows reports private commit, while Linux reports private resident pages.
- Other `retrieval` settings control similarity, result count, retries and embedding commit batches.
- `timeouts` — upstream connection, model-discovery, streaming and embedding timeouts.
- `logging.level` — log verbosity.

Retrieval logs record cache generation and similarity threshold, but deliberately
do not include the user's search query text.

## Regression tests

See [TESTING.md](TESTING.md) for the component coverage map and the separate Python, provider-matrix, and packaged-Windows verification gates.

Run the complete offline regression suite from the repository root:

```powershell
uv run python -m unittest discover -s tests -v
```

These tests use temporary SQLite databases and do not touch the live `C:\\LanternKB` database or require Ollama.

## First-run safety

Keep the SQLite database safe: it is the authoritative source of truth for imported knowledge. Keep original source documents as an additional recovery route where possible. If the database is lost but source documents remain, it can be rebuilt by reindexing; if source documents are lost, the SQLite database (and its backups) preserve the imported knowledge. For a clean rebuild, stop the proxy, preserve the existing database under a different filename if you want rollback, initialise a fresh database, and run an explicit `/reindex` against the configured source directory. Check `/health` and test representative questions before switching clients to the rebuilt instance.


### Synchronous ingestion I/O and shutdown

Document-chunk embedding remains synchronous so automatic and explicit
reindex operations preserve incremental SQLite transactions and batch-commit
behaviour. Its Ollama request
uses a separate connect timeout and the configurable
`DOCUMENT_EMBED_READ_TIMEOUT` (default 120 seconds). Retry backoff is
interruptible. During application shutdown, the lifespan handler signals
synchronous workers; they stop before starting another embedding attempt,
chunk, or document. An already in-flight Requests call cannot be force-cancelled
from another thread, so shutdown may wait for its bounded read timeout.


### Provider-combination test matrix

The provider adapters are exercised with a nine-case pairwise matrix across chat,
model discovery, embedding and reranking. Every pair of choices across the three
adapter registries is represented, and each adapter choice is covered with
reranking both enabled and disabled. The GitHub Actions workflow runs one
offline matrix case per job before the Windows packaged integration job. The
matrix also has dedicated checks for separate chat/catalogue/embedding
credentials, disabled-module generic fallbacks, and stale model-catalogue
fallback behaviour. The normal Windows regression suite runs all nine cases
together as well.
