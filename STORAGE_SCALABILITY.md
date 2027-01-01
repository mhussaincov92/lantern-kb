# Storage efficiency and large-corpus scalability

**Status:** Compact structural persistence formats v2/v3, startup migration, and a read-only SQLite allocation/content report are implemented on branch `fix/storage-deduplicated-structure`, draft PR #4. The latest branch iteration adds canonical-range recovery for long image context text. CI run [#609](https://github.com/mhussaincov92/lantern-kb/actions/runs/53181188699) has passed the 1,000-EPUB source-loss/recovery test, the 32 MiB EPUB test with 768-dimensional vector and FTS recovery, all 9 provider pairwise cases, and the native Windows ARM64 one-file executable with bundled OCR smoke; its roughly 500 MiB EPUB run and final Windows regression suite were still in progress when the 20,000-document count test was added. An earlier large-byte run on the first reporter iteration generated 475.42 MiB of EPUB archives, used a 2,000,539,648-byte main SQLite file, and returned integrity `ok` with zero foreign-key errors, but the full suite then exposed four Windows cleanup errors in the reporter tests. Those tests have since been changed to close their SQLite connections. The new count workload has explicit file/database/disk ceilings and will be validated in the next automatic CI run. The PR remains draft and unmerged. No implementation or diagnostic has touched the user's live database.

## Implementation started

- New imports write compact text-block metadata (kind and optional trimmed whitespace) and reconstruct full text from canonical `documents.extracted_text` ranges.
- New table metadata stores row shape and structural/provenance attributes while restoring cell values from canonical serialized table ranges. The table chunk reader accepts both legacy full JSON and compact metadata.
- SQLite schema version 5 adds a per-source structural storage format marker. Legacy records are compacted one source per transaction only after their ranges and reconstructed structures validate; a failed validation leaves that entire source in legacy form for investigation.
- The compatibility loader reconstructs the prior expanded block-data shape from SQLite alone, without reopening original source files.
- A disposable Windows run with 1,000 distinct synthetic EPUBs passed on commit `38ef87e5d844cadaa20ea5506471c04d6565b107`: 1,000 documents, 10,000 source blocks, one deduplicated PNG asset, 2,000 image occurrences, and 5,000 chunks rebuilt from SQLite after all 1,000 EPUB files were deleted. SQLite integrity_check returned `ok`; foreign-key errors were zero.
- For that same lightweight corpus, compact structural JSON measured 2,805,000 bytes versus 5,103,000 bytes for the equivalent old expanded JSON: an estimated 2,298,000-byte / 45.03% reduction in the structural JSON component. This is not a 45% total-database reduction or a forecast for the user's library. The generated EPUBs totalled about 1.90 MB, so a separate byte-heavy test is still needed to model a roughly 500 MB source corpus.
- Health output now distinguishes main database bytes from WAL/SHM sidecars and reports their combined live-file footprint with a measurement timestamp.
- Long image-occurrence context now uses validated character ranges into canonical SQLite text when the exact labelled value is present. Existing occurrence and asset-metadata APIs reconstruct the original context; unmatched native-PDF page context stays inline. Historical rows migrate per source/document transaction and defer safely when free space is too low.
- Regression tests cover Unicode offsets, source deletion, low-space deferral and preservation of unmatched context. The 1,000-EPUB stress test now verifies occurrence-context recovery after all source EPUBs are deleted.

**Windows validation achieved:** focused SQLite structural tests (including migration with missing sources and low-free-space deferral), focused row-aware chunking, document extraction, OCR extraction/runtime tests, and the complete 524/524 offline regression suite passed in run #581. The 1,000-EPUB stress step passed as detailed above. The ARM64 build completed, but the first final bundled-OCR smoke failed because the compact text JSON omitted a short location provenance field that the package smoke reads directly. That field is now retained without copying the text body, and the follow-up run must pass before ARM64 package validation is considered complete. The x64 PyInstaller package job was skipped by the current pull-request workflow condition, so this is not yet packaged x64 acceptance.

**Measurement caveat:** the stress report still found 1,278,000 bytes of image-occurrence context metadata in the synthetic corpus, in addition to canonical prose and compact block metadata. ImageBlock text metadata and occurrence context can contain repeated nearby words. This is a remaining storage-efficiency lead; keep it visible for the next diagnostic rather than claiming every textual duplicate has been removed.

These results validate the source-independent persistence path and one 1,000-document workload. They do not yet quantify the exact composition of the user's 11 GB database, nor prove the same percentage saving for a 500 MB EPUB corpus.

## Larger byte-volume importer stress

The disposable stress runner now has three measured dimensions:

- The default 1,000-book run exercises source-independent persistence, image deduplication, SQLite integrity, deletion of every generated EPUB, and rebuilding chunks from SQLite.
- The 32 KiB/book workload provides a quick byte-volume baseline and records first-import and unchanged-scan throughput.
- The larger workflow workload requests 960 KiB of high-entropy chapter text per book and asserts that 1,000 generated EPUB archives exceed 650 MiB (target approximately 700 MiB).

The stress runner reports the source archive bytes, main/WAL/SHM sizes, import and unchanged-scan timings, and a read-only table/index storage breakdown. It uses a disposable temporary directory and SQLite database, never the configured knowledge store. The large CI stage has a 25-minute timeout. These are measurements, not evidence of a speed improvement; do not change import concurrency, transaction boundaries or commit batching until a reproducible bottleneck is measured and preservation/failure-path tests cover the proposed change.

Commands:

```powershell
uv run python tools/storage_scalability_stress.py --documents 1000
uv run python tools/storage_scalability_stress.py --documents 1000 --text-kib-per-document 32 --skip-chunk-recovery
uv run python tools/storage_scalability_stress.py --documents 1000 --text-kib-per-document 960 --skip-chunk-recovery --minimum-source-mib 650
```

## High-count mixed-format ingestion stress

The separate `tools/document_count_stress.py` workload exercises file-count pressure rather than large individual books. CI creates **20,000 unique documents** split evenly across TXT, Markdown, HTML, CSV, JSON, DOCX, PDF and EPUB. It then adds **1,000 byte-identical copies under different source paths** to check that duplicate source paths reuse canonical documents without losing source provenance. Three deliberately malformed EPUB/DOCX/PDF files are placed before a final valid document; the test checks that all three failures are isolated and that the later valid document still imports.

The test imports in 1,000-file batches and checks resource limits after each batch. Its hard ceilings are 384 MiB of generated source files and 2,048 MiB for the SQLite main/WAL/SHM files combined. It also requires at least 4 GiB of free disk space to remain throughout the workload. The input count is hard-limited to 20,000 unique documents, duplicate paths to 4,000, and each generated text body to 64 KiB. No embeddings or OCR services are invoked in this count test; those are exercised separately by the 768-dimensional chunk/FTS recovery and OCR package tests.

Run the CI workload manually only on a machine with ample disk space:

```powershell
uv run python tools/document_count_stress.py --documents 20000 --text-kib-per-document 8 --duplicate-sources 1000 --batch-size 1000 --max-source-mib 384 --max-database-mib 2048 --minimum-free-gib 4
```

The three stress dimensions are deliberately separate: 20,000 files for directory/import bookkeeping, about 500 MiB of EPUB archives for byte-volume and storage growth, and the smaller 1,000-book run for source deletion and SQLite-only recovery. This avoids multiplying document count and file size until the runner's disk is at risk.

## Read-only database storage report

The diagnostic tool `tools/sqlite_storage_report.py` opens an existing SQLite file with `mode=ro`, enables `query_only`, and performs its measurements inside one read transaction. It does not run migrations, integrity checks, checkpoints, `VACUUM`, or writes. It reports main/WAL/SHM file sizes, page and free-list accounting, actual table/index allocation through SQLite `dbstat` when available, and separate logical TEXT/BLOB payload counts. Special measurements cover canonical extracted text, `source_blocks.block_json` by block type, the largest block JSON record, image BLOBs and occurrence context, chunk embeddings/context, staged embeddings, and FTS text.

Run it only against a stopped database or a verified consistent backup/copy. Do not point it at a busy live Acer database: although the connection is read-only, a whole-corpus measurement can still perform substantial disk reads.

```powershell
uv run python tools/sqlite_storage_report.py "D:\path\to\knowledge.sqlite3"
uv run python tools/sqlite_storage_report.py "D:\path\to\knowledge.sqlite3" --json
```

If the SQLite build does not include `dbstat`, the report says so and retains logical payload estimates. Logical TEXT/BLOB bytes are content lengths, not allocated SQLite page sizes; use the `dbstat` figures for physical table/index allocation.

## Why this work is needed

A real-world EPUB-heavy import was reported to start with roughly 500 MB of source files. The SQLite database was reported at 7,470,108,672 bytes, with a further 335,054,912-byte WAL, and was later reported to have grown beyond 9 GB. At the earlier health snapshot there were 116 documents, but zero chunks, zero cached rows, a zero-byte cache matrix, and hybrid retrieval was disabled. The scan was still in progress.

These are user-reported field observations, not a controlled capacity benchmark. They establish a serious storage-growth problem, but they do not identify which SQLite table accounts for which share of the bytes. The database, WAL, source-block JSON and embedded image assets need to be measured separately before assigning percentages.

## Confirmed implementation findings

The current implementation on `feature/native-pipeline-adapters` has more than one storage path for extracted content:

1. **Canonical text is already content-deduplicated.** The `documents` table stores `extracted_text` and has a unique `content_hash`. When another source produces the same canonical content hash, the importer reuses the existing document instead of inserting a second canonical text row. See [the documents schema](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L2749-L2755) and [the insert/reuse path](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L5939-L5952).

2. **Structural block JSON stores the full block payload again.** The source-block writer builds `payload = {"type": block_type, **asdict(block)}` and serializes it into `source_blocks.block_json`. A `TextBlock` therefore includes its full `text`; a `TableBlock` includes its cell values, headers and other strings. Those same words/cells have already been serialized into `documents.extracted_text`. The source-block table also stores canonical text offsets, so the duplicated content is not required merely to locate the block. See [the source-block schema](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L2864-L2881) and [the full-payload writer](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L3530-L3565).

3. **Structural records are keyed by source path, not shared by canonical document identity.** `source_blocks` uses `(source_path, block_index)` as its primary key and references the per-source extraction record. This preserves provenance, but it also means a second path that maps to an already-deduplicated canonical document can store another copy of the text-bearing block JSON. See the [source-block table definition](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L2864-L2881) and [source extraction insertion](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L3490-L3558).

4. **The duplication affects EPUB prose directly.** EPUB extraction assembles chapter blocks into the extraction result; the chapter prose is consequently represented both in canonical serialized text and in the persisted text-block JSON. The EPUB path is separate from PDF OCR. See [the EPUB extraction path](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L3044-L3235).

5. **Embedded images are another potentially material storage contributor, but are already content-addressed.** The `image_assets` table stores binary BLOBs under a unique SHA-256 content hash, so identical binary images share one asset. `image_occurrences` separately preserves each appearance and its source path/member, position and nearby context. Current limits are 16 MiB per asset, 64 MiB of unique image bytes per document, and 5,000 occurrences per document. Across 116 documents, the per-document image allowance has a theoretical ceiling of 7.25 GiB before cross-document image deduplication; this is an upper bound, not a measurement of the reported corpus. See [the asset and occurrence schema](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L2780-L2806) and [the limits](https://github.com/mhussaincov92/lantern-kb/blob/feature/native-pipeline-adapters/lantern_kb.py#L3411-L3416).

6. **There is no configured aggregate corpus/database-size ceiling in the inspected ingestion settings.** Per-file, per-document text, archive and image limits exist, but a library containing many individually valid documents can still grow without an overall budget.

## Physical database shrink after compaction

The legacy migration replaces large JSON payloads with compact records, but ordinary SQLite `UPDATE` operations make the freed pages reusable; they do not automatically reduce the operating-system file size. SQLite documents that deleted content is placed on its freelist for reuse, and a `VACUUM` rebuild is needed to return that space to the filesystem. A normal `VACUUM` may need free disk space approaching twice the current database size while it runs ([SQLite VACUUM documentation](https://www.sqlite.org/lang_vacuum.html)). With an 11 GB database, that can mean roughly 22 GB of temporary free space, plus a safety margin.

The maintenance path now checks free space on the database volume before `VACUUM`. It requires at least twice the main database-file size plus 64 MiB. If the check fails or cannot be read, it skips physical compaction and leaves the freed SQLite pages available for reuse. It does not delete or replace the database to try to force a shrink. The compacted records remain valid even when physical shrinking is deferred.

## What is and is not implicated

- **Confirmed design inefficiency:** full text-bearing block payloads are persisted in `source_blocks.block_json` as well as canonical document text. This is a real implementation-level duplication problem and should be fixed.
- **Potential additional contributor:** unique embedded image BLOBs are intentionally retained for later reference. Identical images are deduplicated, but a collection with many distinct images can still consume substantial space. Measure `image_assets` before deciding whether its limits or retention policy need changes.
- **Not the explanation for the earlier zero-chunk snapshot:** chunk embeddings and the active vector cache were absent in that health response. They may add storage later, but they cannot account for the bulk already present at that exact snapshot.
- **Not the EPUB OCR path:** EPUBs use their own extraction branch; PDF OCR is not run for EPUB chapter text. Standalone-image OCR is a separate path.
- **Not reranking:** reranking/fusion is performed during retrieval, not as a document-ingestion storage stage. Hybrid retrieval was disabled in the reported snapshot.
- **Not yet quantified:** the relative contribution of `source_blocks`, `image_assets`, `image_occurrences`, canonical text, indexes, embeddings, and WAL growth. A table/index byte report is required.

## Recommended target design

The fix should remove repeated content without sacrificing structure, provenance, offline operation, or the ability to recover knowledge after source files are moved or deleted.

1. **Keep one canonical text copy per document content identity.** Continue using content hashes for canonical document deduplication.
2. **Make text blocks metadata-only.** Persist block type, order, canonical start/end offsets, page/section/location and other non-text metadata. Do not copy `TextBlock.text` into JSON when the canonical range already contains it.
3. **Represent tables by structure and ranges, not a second copy of every cell string.** Preserve row/column positions, header-row identity, merged-cell information, captions and per-row/page provenance. Store cell/row offsets into canonical text and reconstruct cell values from those ranges when needed. Do not silently flatten tables or lose empty-cell positions.
4. **Separate shared extraction structure from source-specific provenance.** Where canonical content, extraction-profile fingerprint, block schema and serializer version prove the structural result is identical, share the compact structure. Keep each source path, source identity, filename and source-specific provenance in a lightweight per-source mapping. Do not merge records based on text hash alone if their structural/provenance meaning differs.
5. **Retain content-addressed image assets.** Keep the existing SHA-256 binary deduplication and occurrence links. First measure actual image BLOB usage; change image retention limits only with explicit tests and a clear user-facing policy.
6. **Add aggregate storage protection.** Introduce a configurable corpus/database budget with clear warnings, free-space checks and safe ingestion back-pressure. Hitting a limit must stop or defer new work cleanly; it must never silently discard previously imported text, images or metadata.
7. **Use a versioned, recoverable migration.** Existing databases may contain large amounts of block JSON. Any compact representation needs an explicit schema/version migration, a verified backup and restore path, interruption recovery, and a way to retain the old database until validation succeeds. Do not perform a destructive rewrite automatically against a live user database.

## Investigation and implementation sequence

### Stage 0 — measure before changing the schema

- Build a read-only diagnostic that reports database bytes by table and index, row counts, BLOB bytes, and WAL/SHM sizes separately. Prefer SQLite `dbstat` where available, with a documented fallback when it is not.
- Report the largest `source_blocks.block_json` payloads and aggregate bytes; distinguish `text`, `table` and `image` block types.
- Report unique `image_assets.data` bytes, occurrence count and `context_text` bytes.
- Measure canonical text bytes, chunk/embedding bytes, FTS bytes, free pages and database page count.
- Run diagnostics only on a consistent backup or disposable copy of a stopped test database. Do not perform a heavy full-table scan against the user's live database.

### Stage 1 — compact structural persistence

- Add deterministic serializers for metadata-only text blocks and range-based table structures.
- Reconstruct table semantics from canonical ranges; compare the reconstructed result with the current `TableBlock` behaviour for headers, empty cells, merged cells, reading order, and row-aware chunking.
- Add safe sharing/deduplication for identical compact structures while preserving source-specific provenance.
- Version the storage representation and migrate old records without losing the ability to retrieve them.

### Stage 2 — prove large-corpus behaviour

- Add synthetic EPUB-heavy corpora at 100, 1,000 and several-thousand-document scales, with both unique documents and repeated content under different filenames/paths.
- Include image-heavy EPUBs, repeated image assets across documents, table-heavy sources and long chapter prose.
- Record per-table/per-index database growth, import time, memory, WAL peak, checkpoint behaviour and restart/reindex recovery.
- Ensure growth follows unique content and genuinely required assets, rather than multiplying full prose by the number of block rows or duplicate source paths.

### Stage 3 — aggregate guardrails and release gates

- Test configurable storage budgets, low-disk warnings, safe pause/stop behaviour and restart after a limit is reached.
- Run migration, backup/restore, interruption and integrity tests using disposable databases.
- Run the full offline Windows suite and packaged x64/ARM64 ingestion/restart checks. Do not use the live Acer database for capacity experiments.

## Acceptance criteria

- A prose-only source's full text is stored once; its structural rows contain offsets and compact metadata, not another copy of the prose.
- Table values remain recoverable from canonical text ranges, with row/column/header/merged-cell semantics and source provenance unchanged.
- Two paths with identical content do not create another full copy of the structural text; both source identities and provenance remain available.
- Identical image binaries still share one BLOB, and every image occurrence retains its correct document/chapter/member relationship.
- Diagnostics show per-table and per-index bytes so storage growth can be explained rather than guessed.
- Aggregate storage limits stop new ingestion safely and never delete existing knowledge.
- Existing databases can be backed up, migrated, validated and restored without data loss.

## Safety note

The reported local database is valuable user data. Do not delete its database, WAL or SHM files, do not force-stop an active import as a first response, and do not test schema changes against it. Keep investigation read-only until a separate, verified backup/copy and a recovery plan exist.
