# Lantern-KB test suite

This document maps the automated checks to the parts of Lantern-KB they protect. The suite is deliberately offline-first: core tests use temporary folders, temporary SQLite databases, deterministic fake embedding endpoints, and mocked HTTP transports. They must not use the live Acer installation or its knowledge database.

## Run the complete Python suite

From the repository root on a machine with the development dependencies installed:

```powershell
uv sync --extra ocr
uv run python -m unittest discover -s tests -v
```

This discovers every `test_*.py` module under `tests/`. A focused test command uses the same runner with a filename pattern, for example:

```powershell
uv run python -m unittest discover -s tests -p "test_row_aware_chunking.py" -v
```

## Component coverage map

| Component | Main regression suites |
|---|---|
| Shared adapter registration and runtime contracts | `test_adapter_registration_contracts.py`, `test_adapter_response_contracts.py` |
| Chat providers and native Ollama protocol | `test_provider_adapters.py`, `test_native_pipeline_adapters.py`, `test_http_streaming.py` |
| Model discovery and catalogue fallback | `test_model_discovery_adapters.py`, `test_provider_combination_matrix.py`, `test_http_streaming.py` |
| Embedding providers and persistent identity | `test_native_pipeline_adapters.py`, `test_embedding_identity.py`, `test_provider_combination_matrix.py` |
| Reranking and reciprocal-rank fusion | `test_reranking_adapters.py`, `test_retrieval_fusion.py`, `test_hybrid_retrieval.py` |
| Retrieval ranking metrics and evaluation comparisons | `test_retrieval_evaluation.py`, `test_hybrid_retrieval.py`, `tools/retrieval_eval.py` |
| Semantic cache, chunk replacement and restart recovery | `test_cache_generation.py`, `test_retrieval_index.py`, `test_row_aware_chunking.py` |
| SQLite structural metadata and source provenance | `test_sqlite_structural_metadata.py`, `test_image_ingestion.py` |
| PDF OCR selection, fallback, duplicate suppression and local runtime safety | `test_pdf_ocr.py`, `test_pdf_ocr_runtime.py`, `test_ocr_model_bundle.py` |
| DOCX, HTML, EPUB, CSV, Markdown and PDF extraction | `test_structured_extraction.py`, `test_pdf_adapters.py` (includes benchmark-shaped 7x5 vector table), `test_document_ingestion.py`, `test_html_epub_ingestion.py`, `test_docx_archive_safety.py`, `test_pdf_safety.py`, `test_ingestion_baseline_characterization.py` |
| XLSX and ODS workbook extraction, positional cells, formula/cache metadata and ZIP/XML safety | `test_spreadsheet_extraction.py` |
| Original image assets and occurrence provenance | `test_image_ingestion.py`, `test_generic_client_extensions.py` |
| Authenticated document catalogue, metadata privacy and live reindex progress | `test_document_catalogue_and_reindex_progress.py` |
| Configuration, migrations, process locking, safe listener defaults and startup warnings | `test_configuration.py`, `test_cache_generation.py` |
| Scheduled scans, integrity checks and compaction | `test_automatic_maintenance.py` |
| HTTP authentication, request bounds and stream lifecycle | `test_authentication.py`, `test_request_size_limit.py`, `test_http_streaming.py` |
| Logging privacy and memory telemetry | `test_logging_security.py`, `test_memory_telemetry.py` |
| Acer host acceptance probe | `test_acer_acceptance_probe.py` |

The nine-case provider pairwise matrix is run together by the full Python suite. GitHub Actions also executes each selected matrix case as a separate job before the packaged Windows job.

The spreadsheet suite uses synthetic ZIP/XML fixtures and checks workbook/sheet order, position-preserving cells, cached formulas, date serials, merged cells, hidden sheets, repeated ODS rows/cells, malformed archives, duplicate members, path traversal, DTD/entity rejection and resource limits. The packaged ingestion smoke additionally verifies the XLSX and ODS data are retained in SQLite after source deletion and executable restart.

The document catalogue/progress suite uses a temporary SQLite database and a disposable source file. It verifies pagination/search bounds, source and extraction metadata, missing-document handling, private-path/content redaction, closure without a configured proxy key, Bearer authentication, and a live progress read while a reindex is paused inside source extraction. The tests do not access the Acer knowledge store.

## Windows executable gates

Source-mode unit tests do not certify the one-file executable. The Windows package workflow separately:

1. Builds `dist/LanternKB.exe` with PyInstaller.
2. Runs `tests/package_integration_smoke.py` against an isolated temporary work directory. This exercises process startup, health, controlled embeddings, PDF/DOCX import, active-request shutdown, SQLite integrity, backup, restore and restart.
3. Runs `tests/package_ingestion_smoke.py dist/LanternKB.exe`. This checks the frozen executable against PDF, DOCX, HTML, CSV, Markdown, EPUB, XLSX, ODS and image fixtures, including spreadsheet formula/cached-value content, source provenance and restart retention after the original test documents are deleted; the selectable native PDF layout adapter on a ruled three-column PDF; the legacy aligned-row fallback; row-aware DOCX chunks; and persisted image occurrences.
4. Runs `tests/package_ocr_smoke.py` against synthetic image-only and mixed PDFs. It verifies real OCR, native-text preservation, source-page provenance, no model-file extraction, executable cold start, per-page render/recognition timings, process working-set/private memory, and temporary runtime size.
5. Runs `tests/package_upgrade_safety_smoke.ps1` to verify that an executable update preserves user configuration, databases, sidecars, backups, source documents and logs.

The package tests must use disposable temporary directories and databases. Never point them at the user's configured knowledge store. The workflow uses a native `windows-11-arm` runner to install the OCR extras (including source-building `pyclipper`), run the OCR tests, build an ARM64 one-file executable and exercise packaged OCR. A green ARM64 job is native runner evidence; the user's Acer acceptance is still a separate host check.

Focused PDF adapter tests can be run independently:

```powershell
uv run python -m unittest discover -s tests -p "test_pdf_adapters.py" -v
uv run python -m unittest discover -s tests -p "test_structured_extraction.py" -v
```

The PDF adapter suite exercises the native `pdfplumber` layout path, the
selectable `pypdf_legacy` path, table-cell normalization, reading order,
failure fallback, independent layout/OCR registries, the RapidOCR session
bridge, and shared native/OCR duplicate suppression. The optional OCR extra
is required to run the OmegaConf-to-ONNX session injection test rather than
skip it. The packaged
ingestion smoke includes a deterministic ruled three-column PDF fixture so
the PyInstaller build is tested independently of the public Parkgate URLs.

## Isolation and reporting rules

- Keep ordinary unit tests deterministic and network-free. Tests that need HTTP should use `httpx.MockTransport`, a local loopback stub, or another controlled fixture.
- Use a disposable SQLite database for every persistence, migration, backup, cache and chunk-rebuild test.
- Keep missing-source and failed-ingestion tests focused on the preservation invariant: already imported knowledge must remain available.
- Report Python unit tests, provider matrix jobs and packaged-executable gates separately. Do not infer a package pass from green unit tests.
- Do not rerun or dispatch GitHub Actions merely to gather another result without the repository owner's explicit instruction.

## Hard-stop recovery coverage

The test \`test_hard_process_exit_during_chunk_rebuild_recovers_previous_generation\`
runs the real chunk-rebuild coordinator in a child process and terminates it
with \`os._exit\` after a candidate batch has been committed. This bypasses
Python cleanup handlers and exercises SQLite/WAL recovery after an abrupt
process death. The parent verifies database integrity, that the previous live
chunk generation remains intact, that startup removes only abandoned staging
rows, and that re-indexing can reconstruct chunks from the canonical text in
SQLite when the original source is unavailable.

The test uses a disposable temporary database. It does not terminate the
running service or touch a user database. This is source-mode coordinator
coverage; the packaged-executable integration test separately covers graceful
active-reindex shutdown, restart, SQLite integrity, and backup/restore. A
forced termination of the frozen executable during its final live-chunk/FTS
swap remains a distinct release-hardening test, not a claim made by this test.

**Verified evidence:** Actions run
[#530](https://github.com/mhussaincov92/lantern-kb/actions/runs/52858283544)
passed 521/521 Windows Python tests, all 9 provider-pairwise cases, the x64
one-file package and ingestion/restart/backup/updater checks, native Windows
ARM64 one-file build and OCR smoke, and the full 32-page packaged OCR V2
benchmark.

### Hard-stop inside the atomic chunk/FTS replacement

The test \`test_hard_process_exit_inside_atomic_chunk_and_fts_swap_rolls_back\`
starts with a ready SQLite FTS5 index, then runs the real row-aware chunk
replacement in a child process. It allows the production FTS updater to
replace the candidate keyword rows inside the same SQLite transaction as the
live chunks, then calls \`os._exit\` before the transaction can commit.

After process death, the parent requires \`PRAGMA integrity_check = ok\`, the
original live chunk rows and FTS rows to match byte-for-byte/field-for-field,
and the original ready-index metadata to be unchanged. It then simulates a
fresh application initialisation, confirms abandoned candidate staging is
removed, rebuilds the in-memory cache, and confirms the lexical index remains
ready. The test uses a disposable database and deliberately bypasses Python
cleanup handlers.

**Verified:** the complete Windows offline suite passed **522/522** on Actions
run [#532](https://github.com/mhussaincov92/lantern-kb/actions/runs/52859692614),
including this test and the preceding hard-stop-between-batches test. The full
provider, x64 package and ARM64 package gates are being run for this same
commit; their final result is recorded with the run.



## Interrupted document recovery while preserving existing retrieval

When a new document's canonical text has reached SQLite but its first complete
chunk set has not been committed, a restart now keeps previously committed
documents searchable if at least one complete chunk generation exists.
Startup reports the number of non-empty documents with no committed chunks as
\`documents_without_chunks\` and marks overall readiness \`degraded\` until a
re-index completes. It does not publish a partial chunk set: documents with
some but incomplete/stale chunk rows, corrupt vectors, or orphaned chunks
still make cache validation fail. If the database contains no committed
chunks at all, it remains degraded until its documents are indexed.

The source-mode regression
\`test_unindexed_new_document_does_not_hide_existing_searchable_cache\`
checks that a valid old generation remains active during this state and that
re-indexing the pending document returns health to ready.

The packaged hard-stop test
\`hard_stop_packaged_reindex_smoke\` forcibly terminates the actual Windows
one-file executable during its second embedding request, after the first
candidate batch is committed. It then verifies SQLite integrity, preservation
of the old live chunks and FTS rows, restart with the old cache available but
readiness explicitly degraded, cleanup of abandoned staging rows, and
successful packaged \`/reindex\` recovery. All data is held in a disposable
test directory.
