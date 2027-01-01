# Storage efficiency and large-corpus scalability

**Status:** Initial implementation in progress on branch `fix/storage-deduplicated-structure` (1 January 2027). The source-level duplication is confirmed; its share of the reported database growth is not yet measured. Changes are isolated from the development base and have not been merged or applied to the user's live database.

## Implementation started

- New imports write compact text-block metadata (kind and optional trimmed whitespace) and reconstruct full text from canonical `documents.extracted_text` ranges.
- New table metadata stores row shape and structural/provenance attributes while restoring cell values from canonical serialized table ranges. The table chunk reader accepts both legacy full JSON and compact metadata.
- SQLite schema version 5 adds a per-source structural storage format marker. Legacy records are compacted one source per transaction only after their ranges and reconstructed structures validate; a failed validation leaves that entire source in legacy form for investigation.
- The compatibility loader reconstructs the prior expanded block-data shape from SQLite alone, without reopening original source files.
- A dedicated disposable 1,000-EPUB stress runner generates unique books with a repeated shared image, imports them without external services, deletes every source EPUB, then rebuilds chunks from SQLite and checks image bytes/occurrences and database integrity. It is wired into the Windows CI job but has not yet been run.
- Health output now distinguishes main database bytes from WAL/SHM sidecars and reports their combined live-file footprint with a measurement timestamp.

These are implementation claims, not yet test-pass claims. They must be validated on Windows CI before the migration or storage format is treated as ready.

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
