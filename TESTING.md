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
| Original image assets and occurrence provenance | `test_image_ingestion.py`, `test_generic_client_extensions.py` |
| Configuration, migrations and process locking | `test_configuration.py`, `test_cache_generation.py` |
| Scheduled scans, integrity checks and compaction | `test_automatic_maintenance.py` |
| HTTP authentication, request bounds and stream lifecycle | `test_authentication.py`, `test_request_size_limit.py`, `test_http_streaming.py` |
| Logging privacy and memory telemetry | `test_logging_security.py`, `test_memory_telemetry.py` |
| Acer host acceptance probe | `test_acer_acceptance_probe.py` |

The nine-case provider pairwise matrix is run together by the full Python suite. GitHub Actions also executes each selected matrix case as a separate job before the packaged Windows job.

## Storage scalability stress test

Run the synthetic 1,000-EPUB storage/source-loss test on Windows:

```powershell
uv run python tools/storage_scalability_stress.py --documents 1000
```

The test creates a disposable SQLite database and 1,000 distinct EPUBs. Every EPUB references the same embedded PNG, so it checks SHA-256 image-asset deduplication while retaining each chapter occurrence. It imports with embeddings disabled to isolate extraction storage, deletes all generated EPUB files, then re-enables deterministic fake embeddings and checks that chunks can be built from canonical SQLite text alone. It reports source bytes, main/WAL/SHM bytes, page/table size where SQLite `dbstat` is available, structural JSON bytes, image bytes, integrity and foreign-key results. It uses no Ollama server and never touches a configured user database.

**Windows run #581 result:** PASS for the 1,000-book scenario. It imported 1,000 documents / 10,000 source blocks, retained one shared image BLOB with 2,000 occurrence records, deleted all generated EPUBs, and rebuilt 5,000 chunks from SQLite. Integrity was `ok`, foreign-key errors were zero. On the approximately 1.90 MB test corpus, compact structural JSON was 2,805,000 bytes versus 5,103,000 bytes for equivalent expanded block JSON (45.03% reduction in that component only). This is a count/recovery fixture, not a 500 MB capacity reproduction or a predicted whole-database saving.

The same pull-request run passed the full 524-test Windows offline suite. The ARM64 one-file build completed, but the final bundled-OCR smoke found a missing raw text-block `location` provenance field; the fix was committed afterward and awaits the follow-up run. The x64 packaged PR job was skipped by workflow conditions, so packaged x64 acceptance is not claimed.

## Document-import stress tests

The storage stress runner uses generated EPUB files and a temporary SQLite database. It never touches the configured knowledge store or calls an embedding service.

The small corpus validates 1,000 distinct books, image deduplication, source-file deletion, SQLite-only recovery, and deterministic chunk rebuilding:

```powershell
uv run python tools/storage_scalability_stress.py --documents 1000
```

The byte-volume run adds deterministic, high-entropy chapter text so ZIP compression cannot make a large corpus look unrealistically small. CI runs a 1,000-book / roughly 32 MiB text case and records first-import and unchanged-rescan throughput:

```powershell
uv run python tools/storage_scalability_stress.py --documents 1000 --text-kib-per-document 32 --skip-chunk-recovery
```

For a heavier local benchmark approximating 500 MiB of chapter text, use:

```powershell
uv run python tools/storage_scalability_stress.py --documents 1000 --text-kib-per-document 512 --skip-chunk-recovery
```

This larger local command can use substantial disk space and time, so run it only with ample free space. All generated files and its database live in a disposable temporary folder. The runner measures import and unchanged-scan time separately; it does not claim a speed improvement by itself. Optimisations must be justified by those measurements and preserve the existing per-source transaction and recovery guarantees.

## Windows executable gates

Source-mode unit tests do not certify the one-file executable. The Windows package workflow separately:

1. Builds `dist/LanternKB.exe` with PyInstaller.
2. Runs `tests/package_integration_smoke.py` against an isolated temporary work directory. This exercises process startup, health, controlled embeddings, PDF/DOCX import, active-request shutdown, SQLite integrity, backup, restore and restart.
3. Runs `tests/package_ingestion_smoke.py dist/LanternKB.exe`. This checks the frozen executable against PDF, DOCX, HTML, CSV, Markdown, EPUB and image fixtures, including the selectable native PDF layout adapter on a ruled three-column PDF, the legacy aligned-row fallback, row-aware DOCX chunks, persisted source metadata and image occurrences.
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
