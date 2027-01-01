# Lantern-KB roadmap: trustworthy document ingestion and portable delivery

> **Status:** Active roadmap. Priorities 1–6 are complete on `feature/native-pipeline-adapters`. Priority 6 proves OCR feasibility and local-runtime packaging only; it does not make OCR a supported product feature. Priority 7 (local OCR product rollout) remains not started pending quality, language/scan, and host acceptance; Priority 8 (release certification) remains partial.
>
> **Status date:** 2026-12-31.
>
> **Last verified Priority 5 implementation:** `feature/native-pipeline-adapters`, commit `dba49305d5e45b312f9660bf4cc37567e0e14bf5`; Windows run #492 passed the complete unit, provider, packaged-executable and real-PDF gates.
>
> **Latest successful native-branch CI:** run [#527](https://github.com/mhussaincov92/lantern-kb/actions/runs/52762828688) passed 520 Windows Python 3.11 offline tests, all 9 provider-pairwise cases, the x64 packaged PDF/DOCX ingestion and restart checks, bundled OCR and Parkgate PDF smokes, updater data preservation, native Windows ARM64 OCR-package smoke, and the full pinned V2 OCR benchmark.
>
> **Latest successful preview-candidate CI:** run [#559](https://github.com/mhussaincov92/lantern-kb/actions/runs/53046984573) passed all 12 jobs on tested release candidate commit `023fbc75389f079b86a940d749e3e27d859270e6`: 532 Windows Python 3.11 tests, all 9 provider-pairwise cases, the native Windows ARM64 executable/OCR package smoke, and the x64 PyInstaller package/integration checks including packaged forced-stop recovery, SQLite WAL/FTS preservation, restart/reindex recovery, PDF/DOCX ingestion, bundled OCR, both Parkgate native PDF checks, updater data preservation, package contents and the full V2 OCR benchmark. Both checksum-bearing architecture artifacts were downloaded and independently verified. The artifacts identify run #559 and the exact tested source commit; their archive and executable SHA-256 values are recorded in the 31 December verification ledger below.
>
> **LAN-first 2.0.5 preview candidate update (31 December 2026):** fresh installations now default to `0.0.0.0:8080`; same-PC-only users can set `server.host` to `127.0.0.1`; existing saved host values remain unchanged on upgrade. README, portable quick start, release notes, startup warning, sample JSON and package-content gates disclose the unauthenticated listener and require Windows Firewall Private-profile restriction. The updated candidate passed run #559. Do not publish the earlier #553 artifacts: use the checksum-verified artifacts from run #559 and tag their exact tested commit `023fbc75389f079b86a940d749e3e27d859270e6`. This remains a preview, not a stable/security-certified release.
>
> **V2 OCR benchmark (same candidate):** the 32-page synthetic fixture routed OCR correctly on 32/32 pages, passed 225/239 required text markers and 36/41 critical pairs, and measured 42.47% CER / 51.52% WER. FTS5 candidate retrieval returned the expected page in top five for 32/32 cases, but the strict expected-answer-plus-page top-five check passed 21/32; semantic vector ranking and LLM answer quality are not measured by this benchmark. Page 11 remains a severe rotated-register recognition weakness; OCR remains disabled by default and experimental.
>
> **Remaining release acceptance:** the complete automated CI/package gates and archive integrity checks are green. A fresh, isolated host smoke against the user's actual local Ollama installation and Acer hardware has **not** yet been performed and remains outstanding before publication. Do not test against or modify an existing live database/config. The GitHub Releases page was still empty after run #559; create the public pre-release/tag only after host acceptance, targeting the exact tested commit `023fbc75389f079b86a940d749e3e27d859270e6` rather than a later documentation-only branch tip.
>
> **Planning baseline:** branch `feature/hybrid-retrieval`, commit `a66f4bb17f34b63d1eb7b56a18d9157b5e09dbaf` (historical baseline; not the current implementation state).
>
> **Purpose:** make sure future coding iterations improve what LanternKB can understand without weakening data preservation, retrieval correctness, local operation, or the Windows executable requirement.

This is the forward-looking engineering plan for structured document extraction, tables, native PDF tables, OCR, and portability. The original extraction observations below are a historical baseline, not a description of the current branch. Current implementation facts and evidence are recorded in Section 3.3, the eight-priority tracker, and the dated progress ledger. A planned capability must not be marked complete merely because a module or test file exists.

## Public-preview outreach and proving ground (applies across iterations)

This is a supplemental delivery and feedback track for every LanternKB iteration: implementation, reliability, packaging, OCR, and release work. It does **not** add to, reorder, replace, or block the agreed eight engineering priorities. A lack of community responses must never pause engineering or be treated as evidence that the project should stop.

> **Mastodon is an opportunity, not a dependency. We own the roadmap, the testing strategy and the decision about when LanternKB is ready.**

### 1. First public preview

- Share the 2.0.5 first public preview transparently. Describe it as a preview, not as a finished, prime-time/stable product.
- Invite interested people to try representative documents and report what works, what fails, what is confusing, and what they would need.
- Be candid about known limitations, security defaults, recovery behaviour, and the experimental status of OCR. Do not overstate accuracy or imply that a preview build is certified for high-stakes use.
- Keep the planned stable release separate from the preview. Core reliability and user-facing defects take priority; OCR earns a separate support/quality gate.

### 2. If people respond

- Treat real-world reports as valuable leads, then reproduce and verify them before changing behaviour.
- Where a report reveals a repeatable defect or extraction limitation, turn it into an anonymised or synthetic, reproducible regression fixture where possible.
- Never commit another person's confidential, personal, business-sensitive, or otherwise private source documents to the repository. Obtain permission where needed and prefer sanitised/synthetic fixtures that preserve the technical failure.
- Record the affected format, expected behaviour, observed behaviour, relevant logs, and the regression test that prevents recurrence.
- Community comments and external technical reviews are advisory evidence, not automatic design decisions or release approval.

### 3. If nobody responds

- Continue independently with GitHub Actions, automated regression and package tests, emulator/compatibility coverage where applicable, and controlled testing on the user's own Acer machine.
- Continue testing document ingestion, retrieval quality, data preservation, interrupted-operation recovery, security, packaging, and upgrades.
- Do not wait for community attention, postpone fixes, or change the roadmap merely because a post receives no replies. The project remains responsible for its own evidence and release gates.

### 4. Early community interest recorded on 30 December 2026

Jeremy Burgess (`@Goldfigure`, `Goldfigure@mastodonapp.uk`) bookmarked LanternKB for a post-holiday read. He said his business has developed its own "engines", saw a possible fit with the knowledge-engine idea, and offered to discuss proxy design. He said he would get in touch in about a week. He also offered to help review the project and emphasised reviewing every line of AI-generated code before release.

Treat Jeremy as a potential early reader/reviewer, not as an endorsement, committed tester, product partner, or release dependency. He was shown an earlier executable and configuration before the subsequent reliability, packaging, and other release-candidate changes. Feedback on that earlier snapshot must not be represented as validation of the current candidate. When following up, clearly identify which build and commit are being discussed.

The general code-quality rule remains: generated code is still project code; review it carefully, line by line, and do not treat passing tests as a substitute for code review.



## 1. The product goal

LanternKB should be able to turn ordinary reference material into reliable searchable knowledge, including material whose meaning depends on table structure or whose pages are scans rather than selectable text.

A user should be able to import a report, handbook, form, statement, timetable, manual, spreadsheet-like CSV, or scanned PDF and later ask a question that depends on the relationship between a value and its heading, row, column, page, date, period, or section.

The goal is not merely to extract more characters. The goal is to preserve enough structure and context that retrieval can return the correct fact with the information needed to interpret it.

This capability must remain local-first and portable. The Windows one-file **LanternKB.exe is a required product deliverable**. It is not an optional developer convenience. A new extraction library, renderer, OCR engine, or language pack must not quietly turn the end-user installation into a manual Python/dependency setup exercise.

## 2. Executive decisions

The recommended order is:

1. Establish deterministic fixtures and tests that expose today's extraction gaps.
2. Introduce a structured extraction result and deterministic text serializer while retaining the current canonical text interface.
3. Preserve table semantics for DOCX, HTML, CSV, and Markdown.
4. Persist enough extraction and block metadata in the existing SQLite database to make the result reproducible and chunkable.
5. Add row-aware chunking without abandoning offsets into the canonical extracted text.
6. Add native PDF table extraction after evaluating accuracy, performance, licensing, and Windows packaging.
7. Add selective, local/offline OCR for scanned PDFs and standalone images.
8. Extend OCR to mixed pages and image regions only after the simpler OCR path is stable.
9. Certify the packaged executable and upgrade path with the same fixtures used by the Python tests.

Do table-aware extraction before OCR. OCR is a separate, later workstream. Do not combine the entire programme into one large rewrite.

## 2.1 Eight-priority delivery order

The agreed eight-priority delivery order is authoritative. The original nine-step executive decision plan in Section 2 and the ten-phase technical plan later in this document are retained as supporting engineering guidance; they must not rename, reorder, regroup, or redefine these eight priorities.

1. **Fix packaged hybrid retrieval test — COMPLETE on `feature/native-pipeline-adapters`.** The packaged Hybrid RRF regression was fixed during adapter-development Stage 6 (`cc88a59c444a3bd964d6d044c16cfb2e14e52cb3`) and is covered by successful Windows CI run #384. Adapter modularity itself is a separate supporting milestone, not a numbered priority.
2. **Finish structured extraction — COMPLETE on `feature/native-pipeline-adapters`.** The common in-memory result/block contract, source identity/hash and contract versions, available page/section provenance, consistent warnings, and format-specific structural acceptance work are complete and verified by Windows run #389. See Section 3.3.
3. **SQLite structural metadata — COMPLETE on `feature/native-pipeline-adapters`.** Additive SQLite schema version 3 persists ordered source-specific blocks, extraction provenance, warnings and page spans; profile fingerprints drive automatic reprocessing. See Section 3.3 and the Priority 3 ledger entry. Image-specific asset/occurrence records already exist.
4. **Row-aware chunking — COMPLETE on `feature/native-pipeline-adapters`.** Schema version 4, canonical-range chunk specifications, repeated table context, complete-row grouping, and staged replacements passed the full 430-test Windows offline suite, all 9 provider-pairwise cases, and the Windows packaged gates in run #454. See the Priority 4 progress record below.
5. **Native PDF tables — COMPLETE on `feature/native-pipeline-adapters`.** Native ruled-table layout, wrapped bullet-cell repair, guarded cross-page continuation and per-row page provenance passed packaged and regression acceptance in run #492. See Section 3.3 and the Priority 5 ledger.
6. **OCR feasibility — COMPLETE on `feature/native-pipeline-adapters`.** Optional local RapidOCR runtime, SHA-256-verified in-memory model embedding, x64/ARM64 one-file builds, real packaged OCR smokes, benchmark instrumentation and offline tests passed run #501. OCR remains disabled by default; this is a feasibility/package proof, not a default-on product rollout. See the Priority 6 ledger below.
7. **Local OCR — NOT STARTED as a product rollout.** The Priority 6 throwaway runtime is disabled by default and is not a released or default-on feature. Any later rollout still requires quality review, language/scan acceptance, and native ARM64/host testing.
8. **Release certification — PARTIAL.** Windows CI build, packaged ingestion/restart, and updater-preservation checks passed again in Priority 3 run #405. Native ARM64 certification, controlled host acceptance, full release gates, and an approved release remain outstanding.

Priority status is evidence-based and branch-specific. Priorities 1–6 are COMPLETE on this development branch. Priority 5 was verified by run #492: 449/449 Windows offline tests, 9/9 provider combinations, packaged two-page native table continuation and SQLite row/page provenance, both Parkgate policy checks, updater preservation, and artifact upload. This is a scoped native ruled-table continuation heuristic, not universal table-identity recognition. Priority 6 was verified by run #501: 472/472 Windows offline tests, 9/9 provider combinations, x64 and native Windows ARM64 one-file builds, actual image-only/mixed-PDF OCR smoke on both architectures, packaged persistence checks, Parkgate fixtures, updater preservation, and both artifact uploads.

## 3. Verified current baseline

The following observations were checked against the planning baseline above. They are a historical starting snapshot, not the current state of the development branch. Section 3.3 records the later verified implementation state.

### 3.1 Historical extraction behaviour at roadmap creation

- The supported extension set includes TXT, Markdown, log, PDF, DOCX, CSV, JSON, HTML/HTM, and EPUB. Standalone image extensions are not currently in the supported set.
- The extraction entry point returns one plain string. It does not return a typed sequence of paragraphs, headings, tables, rows, images, pages, warnings, or provenance.
- TXT, Markdown, and log files are read as text. Markdown is not currently converted into a structured block model.
- The HTML parser inserts text separators around block-like tags, including table tags, but does not retain table boundaries, header-to-cell relationships, column positions, captions, or image alt text as structured data.
- PDF extraction uses pypdf page text extraction. It does not currently provide OCR or a dedicated table-detection stage.
- DOCX extraction reads document paragraphs and then tables. This does not preserve the original interleaved order of paragraphs and tables. Empty cells are filtered from each row, which can remove column positions. Header/value relationships are not retained.
- CSV is parsed with the standard CSV reader, but emitted as comma-joined text rows. It does not explicitly label values with column headings.
- Generic chunking uses character offsets and fixed character windows. It does not know that a group of characters represents one indivisible table row.
- The source importer stores canonical extracted text in SQLite. Chunk records point to character offsets in that text rather than storing duplicate chunk text.
- Automatic corpus scanning uses file metadata to skip unchanged files. The current README documents a size-and-modification-time fast path.
- The current project has Windows PyInstaller build and package-smoke infrastructure. Its existing package checks cover document ingestion, SQLite persistence/recovery, and updater data preservation. The workflow currently builds a one-file Windows executable on a Windows runner.

### 3.2 Existing architectural strengths to preserve

- SQLite is the authoritative, permanent knowledge store.
- Imported extracted text, source-file records, chunk metadata, and embeddings must survive independently of the original source files.
- A missing, moved, disconnected, or deleted source file must never be interpreted as permission to delete imported knowledge.
- The in-memory semantic cache is derived from SQLite and is disposable.
- Cache replacement is validated and published as a complete generation. A failed rebuild must not replace the last known-good active generation.
- Chunk records store offsets into one canonical copy of extracted text. Do not reintroduce duplicated chunk-text storage without a separately reviewed reason.
- The hybrid lexical index is derived from the stored corpus/chunks; it must remain consistent with the same canonical text and passage boundaries.
- Existing Lantern-compatible HTTP endpoints and client behaviour must remain stable.
- Ollama remains the separate local model service. Do not redesign the proxy, Ollama integration, or Android client as part of this ingestion programme.
- Tests and package smoke runs use disposable temporary databases and fixtures, never the user's live Acer database.

### 3.3 Current implementation snapshot on `feature/native-pipeline-adapters` (26 December 2026)

This snapshot was checked against Priority 3 final implementation and verification commit `7d6554000adcf86a889363a8bf4cf1d8b7e09130`. It supersedes the pre-implementation observations in Section 3.1 and the Priority 2-only snapshot below where they conflict.

#### Structured extraction foundation already present

- `structured_extraction.py` is imported by the main application and used by `extract_file_result()`; the importer serializes the result before storing canonical text. The deterministic canonical serializer and its output have been kept stable through Priority 2.
- The shared immutable in-memory model consists of `ExtractionResult`, `TextBlock`, `TableBlock`, `ImageBlock`, `ImageAsset`, `ExtractionWarning`, `PageSpan`, and serialized image-occurrence offsets. Text, table, and image blocks expose consistent optional one-based `page_number`, hierarchical `section_path`, and source `location` fields. Result block order is the authoritative source reading order. Results validate blocks/provenance, normalise legacy string warnings, and deduplicate content-addressed image assets.
- Each result returned by the main extraction entry point carries source identity, a SHA-256 digest of the source bytes, block-schema version, and canonical-serializer version. The digest is streamed in bounded chunks. Priority 3 now persists these values per source in `source_extractions`; a separate extraction-profile fingerprint controls reprocessing.
- `ExtractionWarning` provides a stable code, readable message, `warning`/`error` severity, and source location. DOCX image relationship/part/format failures, HTML unresolved images and unclosed tables, CSV ragged records, PDF image enumeration/extraction failures, image size/occurrence limits, and unavailable source hashes have typed diagnostics. Older warning strings are normalised to `extraction.general_warning`.
- `PageSpan` maps one-based source pages to character offsets in canonical text. It is in-memory provenance only. Text-only PDFs still serialize as the same combined text with the same single newline between non-empty pages; page spans describe those unchanged offsets. Native-PDF text/table/image blocks carry page numbers where the extractor returns individual blocks.
- DOCX extraction preserves body paragraph/table order and heading hierarchy. Empty cells remain in their original grid positions. Horizontal/vertical merged cells retain their value once, leave covered positions empty, and expose merge geometry. Only rows explicitly marked by Word are treated as headers. Nested tables are retained as separate blocks with their parent table/row/column location and source-confirmed headers. A warning explicitly records that exact interleaving with paragraphs inside the same parent cell is approximate. Embedded images retain alt text, captions, section and context; unusable image parts produce typed warnings.
- HTML keeps its original text-block grouping, so heading metadata does not introduce new canonical-text separators. It attaches hierarchical heading paths and source locations to text, tables and images; tables retain captions, header relationships, empty/ragged positions and rowspan/colspan geometry. Local image resolution failures and unclosed tables produce typed warnings. Script/style/navigation content remains excluded and remote images are not fetched.
- CSV preserves logical records, quoted commas/newlines, ragged rows and empty positions. Short records are padded without shifting columns and emit `csv.ragged_rows`. Header inference remains disabled unless explicitly configured.
- Markdown retains GFM pipe-table recognition, alignment, escaped pipes, inline-code handling and fenced-code exclusions. Text/table blocks now include source line ranges and section paths without changing the existing canonical table serialization.
- EPUB chapters continue through the shared HTML extractor, preserving chapter order and chapter/image context.
- PDF extraction retains the pypdf native-text path and conservative aligned-row heuristic as a fallback. The replaceable `pdfplumber` native-layout adapter recognises ruled cell boundaries and wrapped cell content while preserving surrounding prose in page reading order; it does not guess headers. Layout and OCR use independent adapter registries, and the lazy RapidOCR bridge targets the separate local OCR session contract. Wrapped bullet-table lines are rejoined without swallowing new bullet entries. Cross-page continuation now joins adjacent, aligned ruled tables only when the previous grid reaches a page's bottom band and the next begins in the following page's top band. It records `source_pages` and per-row `row_page_numbers`; temporary geometry is not persisted. Run #492 passed full and packaged verification. The PDF-only extraction profile revision is now 3, so existing PDFs are reprocessed without changing non-PDF profiles. OCR remains off by default. The optional RapidOCR runtime is included in the OCR build extra and is covered by actual image-only/mixed-page recognition and one-file package smokes on hosted Windows x64 and native Windows ARM64 (run #501). The proof remains opt-in; standalone-image OCR and a default-on rollout belong to Priority 7.
- Standalone image formats continue to retain original image bytes and source-linked occurrences. Image OCR and visual interpretation are not implemented.
- SQLite remains the single authoritative knowledge store. Schema version 3 adds per-source `source_extractions` and ordered `source_blocks` alongside the existing documents, source files, chunks, embeddings, and image asset/occurrence tables. Source identity, raw-source SHA-256, profile fingerprint, block/serializer versions, warnings, page spans, block JSON, locations, section paths, and canonical-text offsets survive restarts and source-file deletion. Priority 4 row-aware chunking is complete and verified by run #454.

#### Priority 2 — Finish structured extraction

**Status: COMPLETE on `feature/native-pipeline-adapters` (26 December 2026).** The common in-memory extraction contract, source identity/hash and contract versions, available page/section provenance, parser warning model, and format-specific acceptance work have been implemented and verified by Windows run [#389](https://github.com/mhussaincov92/lantern-kb/actions/runs/52020812868).

Completed work:

1. `ExtractionResult` and text/table/image blocks now have a consistent immutable contract, with source locations, one-based page numbers where available, and hierarchical section paths. The result carries in-memory source identity, source SHA-256, block-schema version, and canonical-serializer version. Source hashing is streamed to avoid loading the complete input into memory.
2. Warnings now have stable codes, messages, severity and locations. Older plain-string warnings are normalised, preserving compatibility with callers that still construct a result with strings.
3. DOCX preserves body reading order, heading hierarchy, empty cells, explicitly marked header rows, horizontal/vertical merge geometry, nested tables, image alt text, captions and context. Nested-table order inside the parent cell is explicitly identified as approximate by a warning rather than represented as exact.
4. HTML keeps its pre-existing text-block grouping and canonical output while adding heading paths, table/image locations, captions, source-confirmed headers, spans, and warnings for unavailable images or unclosed tables.
5. CSV preserves quoted logical records and column positions. Ragged rows are padded without shifting cells and produce a stable warning; first-row header handling remains explicit.
6. Markdown blocks record source line ranges and heading paths while existing GFM table recognition and serialization behaviour remain stable. EPUB continues to use the shared HTML path and retains chapter context.
7. Native PDF blocks expose page numbers where available. Text-only PDF output keeps the legacy combined text and page separator; in-memory `PageSpan` offsets map source pages back into that same canonical text. The existing aligned-row table heuristic remains limited in scope.
8. Focused tests cover shared block/result validation, source hash/version metadata, DOCX heading paths and merged/nested tables, HTML heading/table/image/malformed-input cases, CSV ragged rows, Markdown line/section provenance, PDF page spans, Unicode image offsets, and provenance propagation through the importer image-limit pass.

Known limitations (not represented as completed features):

- Nested DOCX tables are emitted as located blocks after the enclosing table block. Their exact interleaving with paragraphs inside that parent cell is approximate and is flagged by a warning.
- HTML table images retain alt text and row/column location, but their separate image occurrence objects are grouped with the table rather than interleaved as top-level blocks between individual cell contents.
- Text-only PDF page spans are in-memory only. The native PDF table recogniser remains a conservative heuristic and does not provide cross-page continuity or a dedicated PDF table engine.
- List structure is not yet a separate block type; where formats expose headings, section paths preserve hierarchy while canonical text grouping is retained for compatibility.
- At the Priority 2 implementation baseline, source identity, source hash, block-schema version and serializer version were in-memory only. Priority 3 subsequently made this provenance durable and introduced profile-aware reprocessing.
- Priority 2 itself added no generic SQLite structural metadata, schema migration, row-aware chunking, OCR engine, or visual image interpretation. The separate Priority 3 work below adds the first two; row-aware chunking remains Priority 4.

At the Priority 2 completion point, Priority 3 was outside that task's authorisation. It was subsequently authorised and completed as a separate delivery. The Priority 2 implementation itself did not change the SQLite schema, authoritative stored documents/embeddings, public API, or retrieval/chunking algorithms.

#### Priority 3 — SQLite structural metadata

**Status: COMPLETE on `feature/native-pipeline-adapters` (26 December 2026).** Final implementation and verification are at `7d6554000adcf86a889363a8bf4cf1d8b7e09130`; see the dated Priority 3 ledger entry in Section 19.

Completed work:

1. **Additive SQLite migration, schema version 3.** The existing database remains the only permanent store. The migration adds `source_files.extraction_profile`, `source_extractions`, and `source_blocks`, plus an offset index. It is additive and repeatable: existing documents, source mappings, canonical text, chunks, embedding blobs, image assets, and image occurrences are not rewritten or discarded. The migration is transactional and does not downgrade a database whose `user_version` is already higher than 3.
2. **Source-specific extraction records.** `source_extractions` is keyed by the original resolved source path, not by the deduplicated document ID. It stores the source identity and raw-byte SHA-256, profile fingerprint, block-schema and serializer versions, page spans, warnings, and the associated document ID. Thus two files can point to one canonical document while still retaining their own source hash and metadata.
3. **Ordered persisted blocks.** `source_blocks` stores each non-empty TextBlock, TableBlock, and ImageBlock in source reading order, including its original block index, location, section path, optional one-based page number, JSON block data, and start/end character offsets into the existing canonical `documents.extracted_text`. The block serializer returns those offsets using the same serialization rules as the prior image-occurrence serializer; canonical text and the existing character-based chunker/offset strategy are unchanged.
4. **Restart/source-independence.** `load_source_extraction(path)` reads stored extraction metadata and blocks from SQLite and returns them in block-index order. The original file is not needed to inspect the stored structure after import.
5. **Extraction-profile fingerprint.** The importer now uses a deterministic SHA-256 profile fingerprint, covering the profile format, manual parser implementation revision, structured block and serializer versions, Python major/minor, pypdf and python-docx versions, and output-affecting extraction settings/limits (CSV header mode, text and PDF limits, all four DOCX archive safety limits—member count, total bytes, per-member bytes, and compression ratio—and image-extension/size/occurrence limits). When parser changes are not represented by a versioned dependency/configuration input, increment `EXTRACTION_PROFILE_REVISION`. The old `source_files.extraction_version` column remains only for additive compatibility; the fingerprint in `extraction_profile` is now the authoritative scan marker.
6. **Profile-aware automatic scanning.** An unchanged size/mtime source is skipped only when its stored profile equals the current fingerprint. A profile mismatch forces extraction again even when source bytes, size, modification time, and canonical text remain unchanged. Existing rows receive an empty profile during migration, so the next eligible scan refreshes their structure.
7. **Safe reprocessing and failure preservation.** Extraction completes before a source's update transaction begins. The source mapping, structural record, and source-specific image occurrences/assets are updated together in a SQLite transaction; a failure during those database writes rolls the current source update back. A parser failure leaves its old stored source record intact. A failed embedding attempt does not prune the previously imported document or its existing chunk/embedding rows; the failure is reported, and any previous indexed knowledge remains stored. The new document version is not treated as successfully embedded merely because extraction succeeded.
8. **Compatibility boundaries.** No API route, Ollama/proxy endpoint, separate database, character chunking rule, chunk-offset meaning, dedicated PDF table engine, or OCR code was introduced. Priority 4 is the next delivery and is currently in progress; its implementation and CI evidence are recorded below. It is not complete until the required gates pass.

#### Focused and full test evidence

- New focused suite: `uv run python -m unittest discover -s tests -p "test_sqlite_structural_metadata.py" -v` — **7/7 passed**, including direct checks that each DOCX archive safety limit changes the fingerprint. It covers old-schema migration and repeated migration, preservation of documents/chunks/embedding/image data, ordered block offsets, restart/source deletion, same-document/different-source provenance, unchanged-file profile reprocessing, and extraction/database/embedding failure preservation.
- Existing focused suites remained green: structured extraction (36), HTML/EPUB (10), DOCX archive safety (8), PDF safety (3), image ingestion (13), and document ingestion (9) — **79/79**. Together with the new Priority 3 suite: **86 focused tests passed**.
- The complete Windows Python 3.11 regression command `uv run python -m unittest discover -s tests -v` passed **408/408 tests** in GitHub Actions run [#405](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218).
- All **9/9 provider-combination jobs** passed in the same run. The Windows one-file PyInstaller build and executable verification passed; packaged PDF/DOCX ingestion, persisted structure after app restart and original-source deletion, packaged persistence checks, and safe-updater data-preservation checks all passed.
- The run uploaded [LanternKB-windows-smoke-build](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218/artifacts/17941712265), **40,802,709 bytes**. This is a CI smoke-build artifact, not a product release or ARM64 certification.

#### Failed runs and corrections (all retained)

- Run [#394](https://github.com/mhussaincov92/lantern-kb/actions/runs/52022919478): the new focused tests exposed a Windows text-line-ending expectation and a test database connection that was not explicitly closed. The test now hashes the file's actual bytes and closes the disposable connection explicitly.
- Run [#397](https://github.com/mhussaincov92/lantern-kb/actions/runs/52023244496): after closing the hand-built legacy database fixture, the test had not committed its seeded records. The fixture now commits before closing; this was a test-fixture correction, not a migration data-loss issue.
- Run [#398](https://github.com/mhussaincov92/lantern-kb/actions/runs/52023397624): an existing image-ingestion test expected schema version 2. It was updated to verify schema version 3 and the new profile/structure tables.
- Run [#399](https://github.com/mhussaincov92/lantern-kb/actions/runs/52023634778): the same legacy test still referenced the removed `IMAGE_EXTRACTION_VERSION` symbol. It now verifies the actual 64-character current extraction-profile fingerprint.
- Run #400 was cancelled when a newer commit superseded it; no test or package conclusion is claimed for that run.
- Run [#401](https://github.com/mhussaincov92/lantern-kb/actions/runs/52023924183): the stronger deduplicated-source test revealed that source block payloads intentionally retain source line endings while canonical searchable text is normalised. The assertions now test source block content separately from the canonical deduplicated document.
- Run #402 was cancelled when the final source-line-ending test correction superseded it. Run #403 passed the corrected tests and packaged gates at the 407-test stage. Run #404 was cancelled when a follow-up test commit added direct assertions for the newly fingerprinted DOCX archive safety limits. Final run #405 passed the 408-test regression, seven-test structural suite, provider matrix, and packaged executable gates.

All tests and package checks used disposable temporary documents, folders, and databases. The user's live Acer database was not accessed. Native Windows ARM64 and host-specific Acer acceptance were not performed. No merge to `main` or release was made.

#### Priority 4 — Row-aware chunking

**Status: IN PROGRESS; NOT VERIFIED (27 December 2026).** Latest implementation correction commit: `15cc9fb8f96addd5f99110897d3a1085ea78d312` (base Priority 4 implementation: `b9be85b05aeff88a7d0c9ee6d1119ebac27dbaea`). Corrected tests and package gates remain pending. README offset/context handover: `3fd1be267862aa6341935204c483306fefa284d7`. Do not mark Priority 4 complete until all focused, regression, provider and packaged gates pass.

**Representation decision — canonical offsets remain unchanged.** Each stored chunk has a contiguous start_offset/end_offset range into the original documents.extracted_text. Repeated information is stored separately in chunks.chunk_context. The passage given to both semantic embeddings and FTS keyword indexing is the chunk context, followed by two newline characters, followed by the canonical source slice. When context is empty, the passage is only the canonical text slice. No repeated header or caption is inserted into canonical extracted text, and no offset is invented for context.

**Implemented code and migration:**

1. structured_extraction.serialize_table_for_chunking() returns exact character spans for each serialized data-row line. The existing table serializer delegates to the same function, keeping canonical table serialization stable.
2. SQLite schema version 4 additively adds chunks.chunk_context (empty for older rows), chunks.chunk_layout_version (version 1 for older character chunks), and chunk_rebuild_staging. The Priority 3 source block/extraction tables are reused; no new database is introduced.
3. The planner reads table blocks from source_blocks joined with source_extractions. Prose outside a table keeps the existing character-window chunker. Small tables remain one contiguous source range. Large tables are grouped into consecutive, complete data rows. Each large-table group carries the original caption, genuine source header or explicit headerless/column-position notice, section/page/location, blank-cell guidance and merged-cell context.
4. A merged-cell row group also repeats the originating merged-cell value and the merge's row/column span, so a later row does not lose the value from a cell spanning multiple rows. Merge coordinates are interpreted against the original header-plus-data grid, even though header rows are stored separately from data rows. Small merged tables also retain the originating value in their separate chunk context. Blank cells and positional labels remain in serialized row data. No source header is inferred for a headerless table.
5. An individual row larger than the configured chunk target is kept whole; values are not truncated. Table-context length, total chunk expansion and per-document chunk count have explicit bounds. If a bound or metadata-validation check fails, the candidate rebuild is rejected and previous chunks remain.
6. Chunk layout is versioned: version 1 is legacy/plain character-window content; version 2 is the row-aware table layout. Increment ROW_AWARE_CHUNK_LAYOUT_VERSION whenever row grouping or table-context materialisation rules change.
7. Embeddings are generated from the complete materialised context-plus-source passage. The FTS full-index builder and atomic in-place FTS update use the same materialisation rule; the full builder validates combined passage length separately from canonical offsets, and the incremental update runs an FTS integrity-check before commit. The FTS physical schema version remains 2: pre-existing FTS rows remain valid for legacy chunks whose context is empty; updated documents' FTS rows are changed in the same transaction as their chunk rows.
8. Replacement chunks and embedding blobs are first written to chunk_rebuild_staging. The complete candidate is checked for row count, order, canonical offsets, context/layout metadata, embedding dimensions and vector validity. Only then are live chunk rows and ready FTS rows replaced together in a SQLite transaction. A failed embedding or FTS write rolls that transaction back. Abandoned staging rows are non-authoritative and cleared during database initialisation.
9. The cache stores per-chunk context beside each embedding vector and validates the current row-aware chunk plan before publication. Cache publication remains atomic; a failed cache build does not replace the currently published generation. During a dirty rebuild, the existing semantic generation remains available as the last-known-good fallback, while hybrid lexical candidates are withheld to avoid mixing different chunk sets.

**Focused test suite:** tests/test_row_aware_chunking.py now contains 14 test methods: the original 12 cases plus explicit embedded-cell-newline handling and safe fallback for a legacy table whose source file is missing. The exact serializer test checks actual newline separators, each complete row's canonical text and exact start/end offsets, and excludes separator fragments. Merged-cell assertions use the original full-grid coordinate contract (row 2, column 1 for ROW-001; row 3, column 2 for ROW-002). tests/test_sqlite_structural_metadata.py retains 7 test methods; it now expects serializer version 2, verifies serializer-version profile changes cause automatic reprocessing with unchanged size/mtime, and compares prior documents, chunks and embedding BLOBs after injected failures. Existing migration/cache tests remain on schema version 4 and row-aware layout version 2. The Windows packaged smoke fixture contains a source-marked 24-row DOCX table and checks row grouping, provenance, offsets and persistence after restart and source-file deletion. These are test definitions, not passing results.

**Required Windows workflow commands/gates:** the workflow includes uv run python -m unittest discover -s tests -p "test_row_aware_chunking.py" -v, existing focused document/extraction tests, uv run python -m unittest discover -s tests -v, all nine provider-pairwise jobs, and the Windows PyInstaller packaged ingestion/restart/update checks. No Priority 4 GitHub Actions test or package step has executed because the jobs failed before runner/step allocation. The independent Test Bench's pre-correction result is recorded in the dated correction entry below; rerunning on the correction commit remains pending.

**GitHub Actions execution blocker (recorded honestly):**

- Run [#425](https://github.com/mhussaincov92/lantern-kb/actions/runs/52037280754), workflow commit c350d50c76eaca4596d9824e9dc680c7a95c0cb8: Windows and provider jobs concluded failure with no step records/logs; package job skipped.
- Run [#437](https://github.com/mhussaincov92/lantern-kb/actions/runs/52038321504), commit 0b7224c8efd340e3a884e5e91ff980dc09520b28: same no-step failure; the Windows job was manually rerun and again produced no steps/logs.
- Run [#438](https://github.com/mhussaincov92/lantern-kb/actions/runs/52038809573), commit 32de52f4c18f5f2241372bc0f9ccc24a0dfa76c2: Windows and nine provider jobs again failed without step records/logs; the Windows job was manually rerun with the same result; package job skipped.
- Run [#440](https://github.com/mhussaincov92/lantern-kb/actions/runs/52039243562), commit 30f7559874f64aea1e6e5ef9498672a2b91f8b71: same no-step failure pattern; package job skipped.
- Run [#442](https://github.com/mhussaincov92/lantern-kb/actions/runs/52040074282), commit 914741d667bc08e01339e5746a407d38dd88bd4a: same no-step failure across Windows/provider jobs; package job skipped.
- Run [#445](https://github.com/mhussaincov92/lantern-kb/actions/runs/52040410361), commit f94f7487f652600cec9c65632df2fc337b92ed63: same no-step failure across Windows/provider jobs; package job skipped.
- Run [#447](https://github.com/mhussaincov92/lantern-kb/actions/runs/52040712055), commit d6f66a9589096d8717ccb3a1f516284df7430d92: Windows and all nine provider jobs failed without recorded steps; the package job was skipped.
- Run [#448](https://github.com/mhussaincov92/lantern-kb/actions/runs/52040767223), commit b9be85b05aeff88a7d0c9ee6d1119ebac27dbaea: original attempt and its manual Windows retry failed before recording steps; provider jobs also had no allocated runners; package job skipped.
- A further controlled retry of only the Windows test job was accepted as run #448 attempt 3 at 2026-12-27 04:12 UTC. New job `160955353769` failed within about two seconds with `runner_id: 0`, an empty runner name, no steps, and a log-download `404 BlobNotFound`. The package job was skipped. The provider jobs were not rerun in attempt 3.
- Comparison with successful run [#405](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218): the workflow file used by #405 (blob `2a4210fab4ab45a60d021d9a3ee44545f261b0c1`) and the current workflow (blob `7bce68039caaeb54621a832933e1ec7718d22b6d`) have the same runner labels, concurrency configuration, permissions and action setup. The relevant workflow addition is the Priority 4 focused-test step, which runs only after a runner has started. No repository YAML defect explaining pre-step failures was identified, so no workflow workaround was made.
- GitHub's public [status page](https://www.githubstatus.com/) reported all systems operational and no incident on 27 December 2026. This does not exclude an account-specific or isolated runner-provisioning problem.
- The connected GitHub interface does not expose the account's Actions billing/usage and spending-limit settings, repository/account Actions policy settings, internal runner scheduler diagnostics, or a useful failure annotation for these jobs. The log endpoint returns `404 BlobNotFound`; it does not provide the runner-side rejection reason. Therefore it is not possible to distinguish an account/usage/policy restriction from a GitHub-hosted runner provisioning fault using the available evidence.
- Evidence needed to finish diagnosis: the repository owner should check account **Settings → Billing & licensing → Usage** for Actions minutes/spending limits and repository **Settings → Actions → General** for Actions/hosted-runner policy restrictions. A minimal no-checkout `echo` probe using `ubuntu-latest` and `windows-latest` would establish whether standard hosted jobs can start independently of this workflow. If those probes also show runner ID zero/no steps, provide the run IDs, job IDs, runner labels and UTC timestamps to GitHub Support for internal scheduler investigation.
- Do not repeatedly rerun jobs or modify Python/chunking code to address this signature. The one targeted retry has been recorded; wait for the account/policy check or a genuine runner recovery before the next controlled test execution. Priority 4 remains unverified until its focused suite, full Windows regression, all provider jobs and packaged executable gates execute and pass.

**Priority 4 implementation commits (chronological; follow-up review fixes included):**

- f80ed473ca76cac83f0c1668c7aa6cdf9a75374a — expose canonical table-row spans.
- 0a0ef65b5a65453c61b05fc8704cac1bcfb191a2 — add schema version 4 chunk context and rebuild staging.
- 0ec362ff76eccb9fd88d80521c794ac0a6be9441 — add canonical-range chunk specifications and cache context.
- 901bdebdb2d98aa8e8039f27be4a094fc0aede7c — plan row-aware chunks from Priority 3 source blocks.
- 8b7e8d61bb75ffd0dc05a3ac6809bde28e372ac7 — validate and cache chunk specs/context.
- 80c860c5fc5bd229e1ce846e1a48a8a2c282539e and f8be897c8af80cb6709ee33aca56aec54f9eb3df — align FTS, semantic and hybrid result materialisation.
- 916d932b8019240adc44dea26c36c099e558d89a and 9f1c3b297ecdbfd3fcf9e1b1253abc82c5d6e222 — add transaction-safe FTS updates and complete-set staging/validation.
- 184846e2b9c3ba79462ac6ab7c8e24469d971d3e — correct FTS newline materialisation.
- f25e445c2acf761d51cb075ae5356496e0f43405, d36393508ea2c2bf0aedc2e8d194d19d3baa9334, 9dbdac3d8aa26c0efe0d2fc8431bbe71d31c2f39 and ddc4692831847f294aec668db3de8a0bd16589e7 — update migration, retrieval tests, cache query checks and lexical-only compatibility.
- fb56ad5b4a4ab512fb3b97dff98bd5f04c591843, 4acd413d38789adbb95dfc0351dd653eeee03bec, 061502c7d3f39ff277a64257f238dc26a9e98d1d and 0b7224c8efd340e3a884e5e91ff980dc09520b28 — add and correct focused row-aware tests for headerless positions and exact canonical row spans.
- ebe7746a6b4a21cfc5b5a2ff9a354e9042fc3d68, c350d50c76eaca4596d9824e9dc680c7a95c0cb8, 9679b22d205bf6cf2bc274ff367b70b52f660bd6 and 7b4743876b43d03534c2c376882581cab0666eb5 — migration regression, Windows focused-test workflow step, and packaged 24-row DOCX acceptance fixture/corrections.
- 3a17ef9b5cc3b286d4d6b2813cb7a2e542e7ad68 and d88fe9067b4065e940bcaa84f0ffbc7c12107c21 — table-metadata preference/shutdown handling and FTS replacement row-count validation.
- 7fa183693c6c6f4f3f1f2b3787eac2ff27f2c — experimental FTS version bump; reverted by 32de52f4c18f5f2241372bc0f9ccc24a0dfa76c2 after confirming the physical FTS schema is unchanged and legacy empty-context rows remain valid.
- 6a2fe693a07db0322b2cc5bc958862803f371baf, 7ba6cd339ea4be97c01da8635dcfc29cbf779142, d698b8d98fd69563860a25859714619642937b83 and c4a22030c85c94c772887a90b55e0afa5caf577c — update interrupted-rebuild, migration-preservation and row-group fixtures.
- 75982ff2e944134d89bb2c4f2fa7b296b83d571e, 849faff174f896472c706e8a48f23fc5dcfe732d and cdebb8b6659188d358188c7d687ea7bfc1b4e8b2 — bound repeated context, keep untrusted/overlapping table ranges indivisible, and account for cached context memory.
- 56423a68f0bb91f4b87d3ca2b4f9e3ff63ec5df2 and 30f7559874f64aea1e6e5ef9498672a2b91f8b71 — repeat merged-cell source values in row contexts and assert that the value survives into later row chunks.
- c2ce068c0be824c8c2ea527fd6b78dfda4f7cf71 and 914741d667bc08e01339e5746a407d38dd88bd4a — preserve and test distinct source filename/section/page context when multiple original files share a deduplicated canonical table.
- bb36a47e840d0c44a8c51e989e4a21ddd17b5110 — validate full FTS passage length using separate context and canonical offset lengths.
- b5e97fa7fe9a142d209f7538e1fabe467216937e and f94f7487f652600cec9c65632df2fc337b92ed63 — carry merged-cell source values into small-table context and test the small merged-table case.
- 4c92e56c3d6dfeeccdb02d54bb583c3ff15ac2f8 and d6f66a9589096d8717ccb3a1f516284df7430d92 — resolve merged-cell values against original header-plus-data row coordinates and align the source-grid fixtures.
- b9be85b05aeff88a7d0c9ee6d1119ebac27dbaea — run the FTS5 integrity-check during atomic in-place replacement before the surrounding transaction commits.
- 3fd1be267862aa6341935204c483306fefa284d7 — document deduplicated source labels and section/page context in README.
- f2635df015b6bd9471e1b55beff3980b7415571f — document the canonical range plus separate context contract in README.

**Boundaries:** all fixtures and package checks are designed for disposable documents and SQLite databases; the live Acer database was not accessed. No separate database, native PDF table engine, OCR feasibility work, local OCR, main merge or release is included. Priority 5 remains not started and requires the user's next instruction.

#### Focused test evidence

- Priority 2's six extraction-related Windows test groups passed: structured extraction (36), HTML/EPUB ingestion (10), DOCX archive safety (8), PDF safety (3), image ingestion (13), and document ingestion (9), for **79 tests**. Priority 3 added a focused seven-test structural-metadata suite, making **86 focused tests** in the final Windows run.
- The exact focused and full regression commands are run by the Windows workflow in this order:

```text
uv run python -m unittest discover -s tests -p "test_structured_extraction.py" -v
uv run python -m unittest discover -s tests -p "test_html_epub_ingestion.py" -v
uv run python -m unittest discover -s tests -p "test_docx_archive_safety.py" -v
uv run python -m unittest discover -s tests -p "test_pdf_safety.py" -v
uv run python -m unittest discover -s tests -p "test_image_ingestion.py" -v
uv run python -m unittest discover -s tests -p "test_document_ingestion.py" -v
uv run python -m unittest discover -s tests -p "test_sqlite_structural_metadata.py" -v
uv run python -m unittest discover -s tests -p "test_row_aware_chunking.py" -v
uv run python -m unittest discover -s tests -v
```

- Priority 2's original verification remains recorded in run [#389](https://github.com/mhussaincov92/lantern-kb/actions/runs/52020812868): 401/401 Windows tests, 9/9 provider jobs, and packaged executable checks. Priority 3's final verification is run [#405](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218): 408/408 Windows Python 3.11 regression tests, 9/9 provider jobs, 86/86 focused tests across the seven focused suites, and all packaged executable checks.
- Run #405 passed the Windows one-file PyInstaller build and executable verification, packaged PDF/DOCX ingestion, source-specific structural metadata persistence across restart and original-source deletion, and safe-update data-preservation check. The [LanternKB-windows-smoke-build artifact](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218/artifacts/17941712265) is 40,802,709 bytes. This is CI smoke evidence, not a product release or ARM64 certification.
- Failed test runs are retained here. Run [#385](https://github.com/mhussaincov92/lantern-kb/actions/runs/52018506365) found a DOCX merged-cell identity bug caused by temporary Python wrapper IDs; commit `5ebf67f735690a208fae457785eac4667d37ad40` changed the lookup to use the underlying XML cell object. Run [#388](https://github.com/mhussaincov92/lantern-kb/actions/runs/52020265388) found that a test expected Windows' short temporary path spelling rather than `Path.resolve()`'s canonical path; commit `b5ff42e843bb39585244597e4651602c8cd7518b` corrected the expectation. Run #389 passed the corrected code and tests.
- Intermediate successful evidence is also retained: run [#386](https://github.com/mhussaincov92/lantern-kb/actions/runs/52018719438) passed 396 tests after the DOCX fix; run [#387](https://github.com/mhussaincov92/lantern-kb/actions/runs/52019275553) passed 397 tests after nested DOCX tables were added.
- All automated tests and package checks used disposable temporary documents, folders, and databases. The user's live Acer database was not accessed. Native Windows ARM64, host-specific Acer acceptance, dedicated PDF table extraction, OCR, and a release remain unverified or out of scope.

### Priority 4 serializer and merged-cell correction — 27 December 2026

**Branch:** feature/native-pipeline-adapters. **Implementation/test commit:** 15cc9fb8f96addd5f99110897d3a1085ea78d312. **Base:** d80e6fd902c90bed76e6a58c17efe9859d4c4927. **Status:** implementation committed; verification pending.

**Original serializer regression:** the Priority 4 row-span refactor (f80ed473ca76cac83f0c1668c7aa6cdf9a75374a) unintentionally changed the original canonical table separator from an actual newline to the two literal characters backslash-plus-n. The row-span cursor still advanced by one character per separator. The resulting row ranges drifted and could include separator fragments or omit row characters. Because the same serializer feeds canonical extracted text, stored block spans, chunk planning, embeddings and FTS materialisation, this was a canonical-output and retrieval correctness defect, not merely a test-helper issue.

**Corrections committed:**
- serialize_table_for_chunking() now uses one shared line_separator = newline for prefix, suffix and full table text. Cursor advancement and row-start calculation use len(line_separator). The previous canonical line-break format is restored; no other table serialisation format rule was intentionally changed.
- CANONICAL_TEXT_SERIALIZER_VERSION is now 2. EXTRACTION_PROFILE_REVISION remains 1, EXTRACTION_BLOCK_SCHEMA_VERSION remains 1, and ROW_AWARE_CHUNK_LAYOUT_VERSION remains 2. The serializer version is already part of the SHA-256 extraction profile fingerprint and the persisted source extraction record.
- The two stale merged-cell assertions now describe row 2, column 1 for ROW-001. The larger fixture additionally proves row 3, column 2 resolves to ROW-002. The implementation continues to use 0-based coordinates in the original header-plus-data source grid and one-based human-readable descriptions.
- The focused serializer tests assert actual line separators, exact canonical row text, exact start/end offsets, complete rows with no separator fragments, and preservation of embedded newlines inside JSON-quoted cell values.
- The structural metadata tests assert serializer version 2; show that the serializer-version change changes the extraction-profile fingerprint and causes automatic scanning to reprocess an unchanged available source with its size and mtime held constant; and compare prior canonical documents, chunks and embedding BLOBs after injected extraction, metadata-write or indexing failures.
- A disposable regression represents a legacy literal-separator table whose source is missing. The existing conservative mismatch fallback keeps the whole stored canonical range indivisible. The test asserts the canonical text is unchanged; it is not rewritten to the new serializer format.

**Data preservation and reprocessing:** no SQLite schema migration is introduced. For an available source, the changed serializer version changes the extraction-profile fingerprint, so the normal automatic scanner re-extracts it even when size and mtime are unchanged. Changed canonical content receives the existing non-destructive document deduplication/history treatment, and chunk replacement continues to use the existing staged validation, atomic chunk/FTS transaction and cache publication safeguards. Existing imported rows are not directly rewritten or discarded. If a legacy table's source is unavailable, the stored canonical text remains authoritative; the safe fallback may leave that old table as one indivisible (potentially oversized) chunk rather than guessing row offsets.

**Test evidence and verification state:**
- On the base commit, the independent Windows 11 ARM64 Acer Test Bench used x64 Python 3.11.18 under emulation and reported 12 focused row-aware tests executed: 6 passed, 6 failed, 0 errors, 0 skipped. The four serializer/row-span failures and two stale merged-cell expectations are the issues addressed here.
- After this correction, the row-aware test file contains 14 test methods and the structural metadata test file contains 7. These corrected tests have NOT been executed by this implementation iteration; GitHub-only source editing cannot produce local Acer results.
- The exact focused commands for the independent Test Bench are:
  - uv run python -m unittest discover -s tests -p test_row_aware_chunking.py -v
  - uv run python -m unittest discover -s tests -p test_sqlite_structural_metadata.py -v
- The full Windows regression, nine provider-combination checks and packaged executable tests also remain to be run by the independent Test Bench.
- GitHub Actions was deliberately not dispatched or triggered. The implementation commit includes the documented [skip ci] push marker because the account Actions budget is exhausted. The workflow YAML was not changed.

**Files changed in the implementation commit:** structured_extraction.py, tests/test_row_aware_chunking.py, and tests/test_sqlite_structural_metadata.py. The present roadmap entry is a separate documentation-only follow-up. No README, workflow, runtime configuration, live installation, live SQLite database or user document was changed. No merge to main, PR merge, release or Priority 5 work is included.

**Remaining limitations:** corrected tests, the full regression suite, all nine provider combinations, packaged executable checks and Acer acceptance remain unverified. A legacy table with no surviving source remains safe but may use the indivisible fallback rather than row-aware splitting. Priority 4 remains IN PROGRESS and NOT VERIFIED.

## 4. Non-negotiable engineering rules

These rules apply to every phase and every coding iteration.

### 4.1 Knowledge preservation

1. Never delete SQLite documents, source-file mappings, chunks, embeddings, or historical imported content merely because an original file or folder is missing.
2. Never recreate, truncate, replace, or migrate the live Acer database as part of development or CI.
3. Never treat the source folder as the permanent knowledge store. SQLite remains authoritative after import.
4. Keep source files untouched. Extraction is read-only. Do not rename, rewrite, optimise, or move originals.
5. Do not add a second knowledge database. New metadata belongs in the existing SQLite database, using additive, reviewed migrations.
6. Keep a recoverable previous cache generation available until a complete replacement has passed validation and is published.

### 4.2 Compatibility

1. Preserve the existing API contract, including model discovery, chat completions, reindexing, health/readiness, streaming, cancellation, and multimodal request pass-through.
2. Keep direct Ollama access on its existing port and keep the Python proxy on its configured port.
3. Do not make the Lantern client responsible for table parsing, OCR, or retrieval-specific request rewriting.
4. Keep retrieval behaviour behind existing configuration/feature gates where appropriate. Do not enable a new retrieval mode by default merely because its implementation exists.
5. Do not change the meaning of existing chunk offsets: they continue to refer to the canonical text stored for that document.

### 4.3 Portability and the executable

1. A releasable Windows build must include a working one-file LanternKB.exe. A source checkout that only works through uv or a developer's Python environment is not a complete Windows delivery.
2. New runtime capabilities must work from the packaged executable, not only from the Python source tree.
3. End users must not be required to install Python, uv, Tesseract, Ghostscript, a PDF renderer, or another development tool separately for a feature advertised as included in the standard executable.
4. Bundle every required native binary, runtime library, trained OCR language file, and data file through the packaging configuration when that capability is included in the standard executable.
5. Do not store persistent configuration, source documents, logs, backups, or the SQLite database inside PyInstaller's temporary extraction directory. Temporary bundled resources may be resolved from the executable's runtime bundle location; user data must remain external and durable.
6. Keep configuration and database paths independently configurable. Preserve relative-path rules and multi-directory source configuration.
7. Build and test for the actual supported Windows architectures. Do not assume that an x64 executable is a native ARM64 executable, or that one binary runs on every operating system. Where more than one architecture is supported, publish separately built and tested artifacts.
8. The user's Snapdragon-based Windows laptop makes Windows ARM64 behaviour an important acceptance target. Verify native ARM64 support or clearly identify and test any emulation fallback. Do not silently claim ARM64 support based on an x64 CI run.
9. Keep the application code and extraction contract operating-system-neutral where practical. Package per operating system and architecture rather than hard-coding a developer machine's paths or tools.
10. The executable updater must continue to replace only the executable and preserve the active configuration, SQLite database and sidecars, database backups, configured source folders, logs, and other user files. New OCR assets must be included in the executable or otherwise handled by a specifically tested, user-safe packaging design.
11. Track executable size, cold-start time, extraction latency, and peak memory as new native dependencies are introduced. Portability includes a package that remains practical to download, update, and run.

### 4.4 Offline operation and privacy

- OCR and table extraction must run locally. Do not upload documents, page images, extracted text, or OCR output to cloud services.
- Do not fetch remote images, stylesheets, or page resources during HTML ingestion. An HTML file is input data, not permission to browse the network.
- Preserve useful local image alt text where it is part of the source document.
- Do not log raw document contents, OCR text, or user search queries.
- Keep diagnostics useful but bounded and privacy-conscious.

### 4.5 Resource and file safety

Apply explicit limits before and during work, not after a large allocation has already happened. Reuse the existing source-file, extracted-text, archive, PDF-page, chunk-count, cache-memory, and HTTP response limits where applicable.

New image/PDF/OCR paths must also bound:
- source file bytes;
- archive members and decompressed bytes;
- PDF page count;
- image width, height, total pixels, colour depth, and decoded memory;
- render DPI and maximum rendered pixels;
- per-page and per-document OCR time;
- OCR concurrency and working memory;
- output text bytes and block counts;
- number of OCR languages and bundled trained-data footprint.

Process large PDFs and images incrementally. Prefer one page or one bounded region at a time. Do not hold every rendered page image in RAM. A timeout or failure on one page must become a clear warning or controlled document failure, not an infinite retry or unbounded memory use.

## 5. Target extraction architecture

### 5.1 Introduce a structured extraction result

The first architectural improvement should be an internal extraction model. It should describe the order and meaning of extracted content before that content is flattened into the canonical searchable string.

A conceptual shape is:

- **ExtractionResult**
  - ordered blocks;
  - extraction profile/version;
  - source identity and optional source-file hash;
  - per-document warnings;
  - a concise extraction summary;
  - aggregate provenance.
- **ExtractionBlock**
  - block kind, such as heading, paragraph, list item, table, table row, figure/alt text, or page boundary;
  - stable reading order;
  - text and/or structured child data;
  - section path and page number when known;
  - format-specific metadata needed to preserve meaning.
- **TableBlock**
  - caption or nearby table title, if present;
  - source order and section path;
  - column definitions where the source actually supplies them;
  - rows in source order;
  - original cell positions, including empty cells;
  - header-row identity and any source-provided row/column span information.
- **ExtractionWarning**
  - stable warning code;
  - severity;
  - affected page/block where known;
  - safe human-readable explanation.

Names may change during implementation. The contract must not.

The extraction result should be deterministic: the same file, extractor profile, and dependency versions should produce the same canonical text and block boundaries, apart from explicitly documented nondeterministic metadata such as timestamps.

### 5.2 Keep the canonical text contract

Do not replace the existing canonical text store with an entirely new content system.

The structured result must be serialised into one deterministic, searchable text representation. The existing documents table remains the source of truth for that canonical text. Existing chunk offsets continue to refer to character positions in this string.

The structured model is additional meaning around the canonical text, not a second competing copy of the document.

### 5.3 Persist structural boundaries in the existing SQLite database

A structure-aware chunker must still work if the original file has disappeared. It cannot depend on reopening the DOCX, PDF, CSV, or HTML file to rediscover where rows began.

Plan an additive schema migration for block metadata in the current SQLite database. The precise schema must be designed and reviewed before implementation. A likely design is a document-block table containing:

- document ID;
- stable block order;
- block type;
- start and end offsets into documents.extracted_text;
- optional compact metadata JSON for heading path, table ID, row number, column labels, page number, and source origin;
- schema/serializer version.

Source-file-specific metadata belongs with the source-file mapping (or another explicitly source-keyed record), because two different files may deduplicate to the same extracted document text while having different extraction histories.

Do not store entire original PDFs or image binaries in SQLite by default. Store the canonical extracted text, structural offsets, and provenance needed for search and diagnosis. An archive of original files is a separate, explicitly configured feature and is not a prerequisite for this roadmap.

### 5.4 Deterministic text serialisation

Every table row must remain interpretable when retrieved without the surrounding page.

Prefer self-contained row serialisation. A conceptual example:

    Section: Annual account summary
    Table: Return dates
    Year: 2024 | Period: Final quarter | Return date: 31 December 2024

The actual column labels must come from the source. The example is illustrative only.

Repeat relevant table and section context with each row when needed so a chunk containing one row still tells the model what the values mean. Do not invent a header when the source has none. If a table has no reliable header, retain positional labels such as Column 1, Column 2 only as neutral placeholders and explicitly record that the source supplied no header.

Preserve:
- every cell position, including empty cells;
- values exactly enough to distinguish punctuation, signs, decimal separators, date formats, identifiers, and units;
- source row order;
- source column order;
- headings/captions that identify the table;
- merged-cell and row/column-span information where the source provides it;
- page boundaries where they help a user verify the source.

Do not silently turn a blank cell into the previous row's value. Do not guess that a repeated value is a merged-cell continuation unless the source format explicitly provides that relationship.

## 6. Table-aware extraction by format

### 6.1 DOCX

This is a priority format because the current implementation already reads tables but loses important meaning.

Required work:
1. Iterate the DOCX document body in original reading order, emitting paragraphs, tables, and supported block types in the sequence in which they appear.
2. Retain paragraph/table interleaving. Do not collect every paragraph first and append every table afterwards.
3. Preserve each row's full cell positions. Empty cells must not be filtered out.
4. Identify header rows using source structure/style where reliable. Preserve uncertainty instead of inventing headers.
5. Retain table captions or immediately related headings.
6. Handle merged cells without accidentally duplicating or shifting values.
7. Define and test nested-table behaviour.
8. Preserve document headings and section paths so table rows keep their topic context.
9. Keep existing DOCX archive-expansion and decompression safety checks. New parsing must not bypass them.

Acceptance fixtures must include:
- a paragraph, table, paragraph sequence;
- multi-row and multi-column tables;
- blank cells in the first, middle, and last columns;
- explicit header rows;
- tables without headers;
- merged cells;
- nested tables if supported;
- a table split across pages if the source library exposes that information;
- a value whose meaning depends on both its column heading and a section heading.

### 6.2 HTML and HTM

Retain the existing safe, no-network HTML extraction behaviour.

Required work:
1. Track headings, paragraphs, lists, table captions, table sections, header cells, and data cells as structured blocks.
2. Preserve the order of all readable elements.
3. Distinguish TH and TD cells and retain scope/association metadata where supplied.
4. Retain THEAD/TBODY/TFOOT boundaries when useful.
5. Preserve row and column spans where feasible; do not flatten them by dropping positions.
6. Preserve image alt text as text metadata. Do not download external image URLs.
7. Keep scripts, styles, navigation, forms, and other deliberately ignored content excluded as the existing policy requires.
8. Handle malformed but common real-world HTML deterministically and within current text limits.

Acceptance fixtures must include a captioned table, multi-level headers, blank cells, row/column spans, a table between headings and paragraphs, malformed table markup, and an image with useful alt text.

### 6.3 CSV

CSV is already parsed with Python's CSV reader. Improve the semantics, not the underlying security boundary.

Required work:
1. Preserve logical records, not physical lines; quoted cells may contain commas and newlines.
2. Preserve the original column positions and empty fields.
3. Support common delimiters and quoted-field rules. Delimiter detection must be bounded and deterministic; do not let an unreliable sniffer silently reinterpret data.
4. Treat the first row as a header only when a documented, defensible rule or explicit setting says it is a header.
5. Do not invent column names.
6. Repeat real header labels with each serialized data row so a retrieved chunk is self-contained.
7. Record encoding/dialect assumptions and warnings where the input required a fallback.
8. Preserve row order and important numeric/date characters.

Acceptance fixtures must include comma, semicolon, and tab delimiters; quoted commas; quoted newlines; empty fields; header and headerless files; UTF-8 BOM; non-ASCII text; numbers with leading zeroes; and date-like strings.

### 6.4 Markdown

Keep the original source file unchanged.

Required work:
1. Recognise headings and preserve their hierarchy as section context.
2. Recognise GitHub-Flavoured Markdown pipe tables, including the delimiter row and alignment markers.
3. Convert table rows into the same structured table model used by other formats.
4. Preserve code fences as code rather than interpreting pipe characters inside code as tables.
5. Preserve ordinary prose, lists, links, and inline code without destructive rewriting.
6. Support embedded raw HTML tables through the same safe HTML table path where practical.
7. Record malformed table syntax as text or a warning instead of silently discarding it.

Acceptance fixtures must contain multiple tables under different headings, escaped pipe characters, code blocks containing pipes, empty cells, and headerless/malformed table examples.

### 6.5 EPUB, TXT, LOG, and JSON regression

These formats are not the primary table workstream, but a shared extraction refactor must not regress them.

- EPUB reading order and chapter boundaries must remain intact. HTML extraction improvements must not scramble chapters.
- TXT and LOG remain faithful text extraction paths.
- JSON remains valid text with its original key/value structure. A future JSON-aware serializer may be evaluated separately; do not pretty-print or normalise it in this work without a demonstrated benefit.
- All formats continue to obey the existing input and output size limits.

## 7. PDF extraction: native tables first

PDF must be treated as two separate problems:

1. machine-generated PDFs with selectable text and possibly native table geometry;
2. scanned/image PDFs that need OCR.

Do not use OCR as the first answer to every PDF. Native extraction is cheaper, typically more accurate for selectable text, and preserves original digits better.

### 7.1 Native PDF text and table stage

Retain the current pypdf text extraction as the known baseline. Evaluate dedicated table/layout libraries against a representative fixture set before selecting one.

The evaluation must measure:
- cell/row/column correctness;
- header association;
- reading order;
- multi-page table continuity;
- merged cells and repeated headers;
- page coordinates/provenance where available;
- numeric, date, and identifier accuracy;
- CPU and peak memory;
- behaviour on Windows;
- PyInstaller one-file compatibility;
- package size;
- licence and redistribution obligations.

Do not select a library only because it makes a visually convincing DataFrame. It must produce stable, testable content that can be serialised into the canonical text and represented by offsets.

### 7.2 PDF page ordering

Keep extracted content in page order. Retain page boundaries and page numbers in metadata. When a table continues across pages, preserve a stable table identity or continuation relationship if detection can establish it reliably.

Repeated page headers/footers should be handled conservatively. Do not remove repeated text when it may be meaningful table content.

### 7.3 Library selection and licensing gate

No PDF/OCR dependency is pre-approved by this roadmap.

Before adoption, review the exact version, transitive dependencies, platform wheels, native binaries, licence terms, and whether bundling it inside a distributed MIT-licensed executable creates obligations incompatible with the project's intended distribution.

In particular:
- compare lighter permissively licensed options against their extraction accuracy and Windows packaging effort;
- review any AGPL or dual-licensed option with particular care and obtain an explicit project decision before adding it;
- verify the licences for native engines, runtime DLLs, language data, and fonts, not only the Python wrapper;
- pin the selected dependency set and retain a licence inventory for the shipped package.

A library that performs well on Linux but cannot be bundled and tested on the required Windows target is not a suitable final choice by itself.

## 8. OCR roadmap: local, selective, and bounded

### 8.1 OCR scope

The planned OCR scope is:
1. scanned PDFs where a page contains no usable native text;
2. standalone image documents such as PNG, JPEG, TIFF, BMP, or WebP, after each extension is explicitly added to the supported set and tested;
3. later, mixed PDF pages that contain both native text and image-only regions;
4. later, image-based content already present in a local source file, with alt text retained alongside OCR where applicable.

Do not fetch remote images referenced by HTML. Local OCR must not become a network crawler.

### 8.2 Native-first page pipeline

For each PDF page:
1. Attempt native text extraction.
2. Evaluate whether the result contains usable text under documented heuristics.
3. If native text is usable, keep it and do not OCR the entire page by default.
4. If native text is empty or clearly unusable and OCR is enabled, render that page at a bounded DPI/pixel size and run local OCR.
5. Retain the page number, extraction origin, OCR engine/profile, and any warning.
6. Continue in original page order.
7. If OCR fails on one page, record the failure and continue where safe; never silently pretend the page was successfully read.

Start with whole-page OCR fallback for image-only pages. Mixed-page region OCR is a later enhancement, because detecting and merging image regions with native text has a higher complexity and ordering risk.

### 8.3 Standalone images

For a supported local image:
- validate format and dimensions before decoding;
- apply a bounded orientation correction only where reliable metadata exists;
- cap decoded pixel count and OCR time;
- preserve the original file;
- record OCR provenance and warnings;
- produce a deterministic searchable text result.

Do not upscale without a measured reason. Do not assume that larger DPI or more preprocessing always improves recognition.

### 8.4 OCR accuracy and uncertainty

OCR output is an interpretation, not guaranteed source truth. Dates, times, decimal points, minus signs, currency symbols, reference numbers, postcodes, and leading zeroes are high-risk tokens.

The system should:
- retain the raw OCR text returned by the engine as part of the canonical extraction output;
- record engine confidence summaries where provided, while not treating confidence as proof of correctness;
- report page-level warnings for low-confidence or failed OCR;
- preserve page numbers and text origin so a user can check the original;
- avoid silently normalising uncertain dates, amounts, or identifiers;
- avoid hallucinating or autocorrecting missing digits;
- keep OCR-derived passages distinguishable from native-text passages in provenance/diagnostics.

An OCR result should never be described as fully verified merely because the engine returned text.

### 8.5 Optional configuration

OCR should be explicitly configurable and disabled by default until its resource cost and package behaviour are proven.

The eventual configuration design should consider:
- enabled/disabled;
- selected languages;
- page-level fallback policy;
- maximum DPI/pixels;
- per-page timeout;
- maximum OCR pages per document;
- resource/concurrency limits;
- a clear report of unavailable language data or engine failures.

Configuration names and defaults must be designed with the existing migration and unknown-key-preservation behaviour. Do not overwrite user configuration when adding OCR settings.

### 8.6 Packaging requirement for OCR

When OCR is advertised as part of the standard Windows executable, the OCR engine and required trained language data must be available from the packaged application without the user installing Tesseract or another external tool.

The implementation must prove:
- the engine can be located in the PyInstaller one-file runtime;
- native DLLs and helper executables are included;
- trained-data files are included for the languages the application claims to support;
- temporary extraction paths are used only for temporary runtime assets;
- the executable can OCR a test fixture on a clean Windows runner without a separately installed OCR engine;
- the same operation works on every architecture claimed as supported;
- executable size and cold-start effects are measured and acceptable.

If a library cannot be packaged safely, do not ship a half-working feature that depends on an undocumented external install. Reconsider the library or propose a separately approved, still-portable packaging design.

## 9. Extraction profiles and automatic reprocessing

This is a mandatory migration requirement, not an optional optimisation.

The automatic scanner currently has a size/mtime fast path for unchanged files. That is useful for routine scans but creates a problem when extraction code changes: a file can be unchanged on disk while the correct extracted representation has changed.

### 9.1 Profile fingerprint

Introduce an explicit extraction-profile/version fingerprint. It should change when any output-affecting component changes, including as applicable:
- canonical serializer version;
- format parser version;
- table-normalisation rules;
- PDF extraction/table engine and version;
- OCR enabled state and policy;
- OCR engine/version;
- OCR language and trained-data version;
- relevant preprocessing settings.

Do not include irrelevant runtime details that would trigger unnecessary reprocessing.

### 9.2 Fast-path behaviour

The automatic unchanged-file skip must require all relevant conditions to match:
- source size;
- source modification time;
- applicable source identity/hash policy;
- current extraction-profile fingerprint;
- any required parser/serializer version.

A mismatch in extraction profile must bypass the fast path even when size and modification time are identical.

The first release containing the fingerprint should safely cause available older sources with no recorded profile to be reprocessed. Missing sources must remain untouched in SQLite and must not be treated as failed deletions.

### 9.3 Source hash and provenance

Record a cryptographic source-file hash when a file is actually read/re-extracted, so the import record can distinguish:
- file identity and path;
- filesystem metadata;
- the exact source bytes processed;
- extraction profile and parser versions;
- extraction warnings and provenance.

Keep source-specific provenance separate from canonical document deduplication. Two source files may yield identical canonical text but have different paths, source hashes, OCR usage, or extraction warnings.

### 9.4 Content history and failure behaviour

If a new extraction produces changed canonical text, follow the existing non-destructive content-history/deduplication behaviour. Do not replace or delete the old imported knowledge merely to make the new format look cleaner.

If extraction fails:
- retain the previous imported document and active cache;
- record the failure against the source scan;
- report that the source was not successfully refreshed;
- permit a later retry;
- never publish a partial document as if complete.

## 10. Structure-aware chunking

### 10.1 Purpose

The current chunker works with generic character windows. That is suitable for ordinary prose but can separate table values from their labels.

A table-aware chunker should use persisted block boundaries to create passages that preserve semantic units.

### 10.2 Required behaviour

- Do not split a normal table row across chunks.
- Keep the table title and relevant section path with its rows.
- Repeat real column headers or self-contained row labels when a table continues into another chunk.
- Keep page and table identity in metadata.
- Keep ordinary prose chunking behaviour stable unless a regression test demonstrates a necessary change.
- Maintain exact start/end offsets into documents.extracted_text.
- Keep chunk ordering deterministic.
- Keep configured chunk count, text expansion, and cache-memory bounds.

### 10.3 Oversized rows

A single row can exceed the configured target chunk size. Do not silently truncate it or allow unlimited chunk growth.

Design and test a deterministic policy:
1. keep a row intact when it is within the existing hard extraction/chunk safety limits, even if it is larger than the preferred chunk target;
2. for an exceptionally large row, split only at explicitly defined cell/content boundaries, retaining the table context and relevant column label in every fragment;
3. record a warning and stable fragment identity;
4. never discard cells or characters to meet a target size.

The final policy must fit the existing maximum chunk-count and expansion-ratio protections.

### 10.4 Chunk layout versioning

A change to chunk boundaries changes embeddings and the derived lexical index. Give the chunk layout a version/profile identity.

When that identity changes:
- calculate the full expected new span layout;
- validate it before destructive pruning;
- re-embed all affected passages under the active embedding model;
- keep previous rows until the new set is complete and validated;
- rebuild the relevant lexical index from the same logical passage set;
- publish a new cache generation only when the complete generation validates.

Do not mix old chunk offsets with new block metadata. A failed re-chunk or re-embedding run must leave the previous valid cache generation available.

## 11. SQLite, hybrid retrieval, and cache integration

All new information remains in the existing LanternKB SQLite file.

The target relationship is:

- canonical extracted text remains in documents.extracted_text;
- source-specific import/extraction fingerprint and provenance remain associated with source_files;
- optional block metadata is stored in an additive SQLite table keyed to the document;
- chunk rows continue to use offsets into canonical extracted text;
- embeddings remain attached to the relevant chunk/model identity;
- the lexical FTS/BM25 index remains a derived index over the same logical chunk spans;
- the vector cache remains a disposable validated generation.

A second database, a new vector database service, a new proxy, or an external document service is outside this roadmap.

The exact additive schema must be proposed and reviewed before code changes. Migrations must:
- be idempotent;
- preserve every existing row;
- tolerate the database being opened by the current version before upgrade;
- avoid requiring source files to be present;
- preserve WAL/backup/restore correctness;
- be covered by disposable old-schema and new-schema fixtures.

Do not re-embed the whole library when only provenance metadata changes. Re-embedding is required when the canonical text, chunk offsets, chunk layout, or embedding model requires new vectors.

Hybrid retrieval must continue to map lexical results and semantic results to the same logical passage identity. Table normalisation should improve both search paths, not create a separate table-only index with inconsistent passage boundaries.

## 12. Test and evaluation programme

All tests must be deterministic, local, and isolated from the user's live installation.

### 12.1 Unit tests per format

Build small checked-in fixtures covering the cases in Sections 6–8. Assert the structured blocks, their order, exact cell positions, canonical serialized text, offsets, warnings, and provenance. Merely asserting that some text was extracted is not sufficient for a table feature.

### 12.2 Chunk-boundary tests

For each table fixture, assert:
- no ordinary row is split;
- the header/context is repeated when a table spans multiple chunks;
- blank cells remain in their original columns;
- offsets recover exactly the expected substring from documents.extracted_text;
- the first, middle, and last rows can be retrieved independently with their meaning intact;
- oversized rows follow the documented policy;
- output remains within existing resource limits.

### 12.3 Automatic-scan migration tests

A required regression scenario:

1. Import a source file using extraction profile A.
2. Keep the same file bytes, size, and modification time.
3. change the configured/current extraction profile to B;
4. run the automatic scanner;
5. prove that the metadata fast path does not skip the file;
6. prove that new extraction is recorded;
7. prove old imported knowledge remains preserved;
8. prove cache replacement is complete and valid, or the old cache remains active if the rebuild fails.

Also test a missing source file during this migration. Its imported SQLite knowledge must remain unchanged.

### 12.4 Retrieval-quality tests

Use a small, explicitly labelled, synthetic corpus where the correct answer depends on a table row and its context.

Example test shape:
- a table has Year, Period, Return date, and Status columns;
- a question asks for the return date for one specific year/period;
- another row contains a similar date from a different period;
- the expected passage must include both the requested date and its row labels.

Measure retrieval on:
- semantic-only mode;
- the existing hybrid mode;
- table-aware canonical text/chunk boundaries;
- exact identifiers, dates, amounts, and period labels.

Track Recall@k and MRR, plus a direct assertion that the returned excerpt contains enough context to identify the value. Do not claim a large real-world accuracy improvement from a tiny synthetic fixture.

### 12.5 OCR tests

Use generated, checked-in, or deterministically produced local fixtures. Core unit tests must not require a network service or a machine-specific OCR install.

Use a mocked OCR adapter for:
- native text preferred over OCR;
- OCR invoked for image-only pages;
- OCR disabled;
- language unavailable;
- page timeout;
- OCR engine crash/error;
- low-confidence warnings;
- mixed successful/failed pages;
- provenance and page order.

Keep a separate integration test that invokes the actual bundled OCR engine and language data in the packaged Windows executable. This is the proof that the real deliverable works, not a substitute for deterministic unit tests.

Include numeric-heavy test images with decimal points, minus signs, leading zeroes, dates, times, currency symbols, and reference identifiers. Assert exact expected output for the fixture, and report any OCR limitations rather than normalising a wrong result.

### 12.6 Safety and resource tests

Test oversized and malicious inputs:
- huge images and decompression bombs;
- PDFs exceeding page limits;
- corrupt/truncated PDFs;
- pathological image dimensions;
- malformed DOCX ZIPs;
- extreme table spans/nesting;
- extremely wide or tall tables;
- huge cells and rows;
- OCR timeouts and cancellation;
- invalid encodings;
- paths that are symlinks, junctions, reparse points, or escape configured source roots.

A resource-limit test must demonstrate that the parser rejects or bounds the input before exhausting memory.

### 12.7 Packaging and upgrade tests

The same representative fixtures must be exercised through the one-file executable.

The Windows package suite must prove:
- clean first launch creates the expected external configuration/database;
- native text extraction works;
- table extraction works;
- scanned PDF and standalone-image OCR work when included;
- OCR works without a separately installed Tesseract;
- OCR language data is found from the packaged runtime;
- reindex, restart, and retrieval preserve SQLite knowledge;
- the executable works from a path containing spaces and non-ASCII characters;
- configured document directories and database paths can live outside the executable folder;
- source deletion after successful import does not remove SQLite knowledge;
- updating the executable preserves configuration, SQLite database and sidecars, backups, source folders, logs, and user settings;
- a failed update restores the previous executable and leaves protected data unchanged.

Do not call a Python unit-test pass a packaged-executable pass. Report them separately.

### 12.8 Performance and memory

Record before/after:
- extraction time by format and page count;
- table extraction time;
- OCR time per page;
- executable size;
- cold startup time;
- peak process working set/private commit where supported;
- temporary disk usage for PyInstaller extraction and rendered pages;
- memory during cache rebuild and re-embedding.

Test with multi-page documents and large but permitted inputs. Process pages and OCR work incrementally. Do not solve accuracy by making memory usage unbounded.

## 13. Phased implementation plan

Each phase should be a small, reviewable branch/PR with tests. Do not start a later phase merely because the prior code compiles; meet its exit criteria first.

### Phase 0 — Baseline fixtures and evidence

**Goal:** establish what the current code does and lock down examples before changing it.

Tasks:
- add small HTML, DOCX, CSV, Markdown, and native-text PDF fixtures;
- add scanned-PDF and image fixtures for later OCR work;
- write tests that demonstrate current table loss/order/cell-position gaps;
- document current extraction and retrieval outputs;
- record current Windows package smoke behaviour and executable architecture;
- make sure all fixtures use temporary folders/databases.

Exit criteria:
- gaps are reproducible in tests;
- tests do not touch the live Acer database;
- existing regression suite remains green;
- baseline package size and supported architecture are recorded.

### Phase 1 — Structured extraction contract

**Goal:** add an internal ExtractionResult/ExtractionBlock model and deterministic serializer.

Tasks:
- define typed blocks, tables, rows, provenance, and warnings;
- add a compatibility adapter that still returns canonical text to current consumers;
- retain current format behaviour initially where practical;
- test deterministic serialization and exact offset generation;
- do not add OCR dependencies;
- do not alter production SQLite schema in this phase unless a separately reviewed requirement makes it unavoidable.

Exit criteria:
- existing formats still import as before;
- canonical text and offsets are deterministic;
- there is no second copy of full chunk text;
- current one-file package still builds and passes smoke tests.

### Phase 2 — DOCX, HTML, CSV, and Markdown tables

**Goal:** preserve table semantics in the common text/document formats.

Recommended order:
1. DOCX reading order and complete cell positions;
2. HTML table semantics;
3. CSV header/column association;
4. Markdown pipe tables;
5. shared edge cases and cross-format parity.

Tasks:
- use one shared table block model;
- serialize every row with the context needed to interpret it;
- preserve empty values and original order;
- add fixtures for malformed/ambiguous inputs;
- prove no input files are modified.

Exit criteria:
- per-format structural assertions pass;
- old non-table ingestion tests pass;
- canonical text is useful when a single row is retrieved by itself;
- Windows executable still packages and imports the supported documents.

### Phase 3 — Extraction profile and persisted block metadata

**Goal:** make structure survive restarts and source-file disappearance, and ensure upgraded extraction runs actually execute.

Tasks:
- design additive SQLite schema changes;
- add schema/version migration tests using copies or temporary old-schema fixtures;
- persist block offsets/metadata;
- persist source-specific extraction profile/fingerprint and source hash;
- bypass automatic size/mtime fast path when profile fingerprints differ;
- preserve previous imported content and no-delete semantics;
- document the upgrade/backfill behaviour.

Exit criteria:
- unchanged source metadata plus new profile triggers re-extraction;
- missing sources never delete imported knowledge;
- restart reconstructs structure without reopening source files;
- rollback/failed migration does not destroy the previous database;
- existing backup/restore and updater safety tests pass.

### Phase 4 — Structure-aware chunking

**Goal:** align chunks with table rows and other meaningful block boundaries.

Tasks:
- add row-aware boundaries based on persisted block metadata;
- repeat table/section context across chunk splits;
- version chunk layout;
- safely re-embed affected passages;
- rebuild the derived lexical index from the same spans;
- validate complete cache generation before publication;
- add oversized-row policy and tests.

Exit criteria:
- no normal table row is split;
- every chunk offset resolves to its exact canonical-text excerpt;
- reindex, restart, model switch, and failed rebuild scenarios pass;
- previous active cache remains usable until successful publication;
- hybrid and semantic retrieval both return enough table context.

### Phase 5 — Native PDF tables

**Goal:** extract selectable PDF text and table structure without OCR.

Tasks:
- benchmark candidate PDF table/layout libraries;
- check license and transitive dependencies;
- measure cell, header, row, and page-continuation accuracy;
- implement a narrow adapter behind the structured extraction contract;
- retain a safe fallback to current native text extraction when table detection fails;
- add PDF table fixtures and package smoke coverage.

Exit criteria:
- representative PDFs preserve table relationships;
- no PDF page is silently lost when table detection fails;
- resource bounds hold;
- Windows one-file executable includes all required components;
- all licence obligations are documented.

### Phase 6 — OCR feasibility and packaging spike

**Status: COMPLETE on `feature/native-pipeline-adapters` — 29 December 2026.**
Verified by GitHub Actions run [#501](https://github.com/mhussaincov92/lantern-kb/actions/runs/52535689367), commit `686534274c03c439dcccae1d5ffc96ef089233ae`.

The selected feasibility stack is RapidOCR 3.10.1 with ONNX Runtime 1.31.1
(CPU provider), pypdfium2/PDFium 5.16.1 for page rendering, and
opencv-python-headless 5.1.0.95. The four Python distributions are pinned in
the optional `ocr` extra; normal `uv sync` does not install them, and OCR
remains disabled by default. Three model files are SHA-256 verified and
embedded into the PyInstaller Python archive as compressed Python data, then
passed as bytes to ONNX Runtime. The runtime does not download models or send
documents/pages/text to a cloud OCR service.

The model and component licences, attribution and notices are recorded in
`OCR_MODEL_NOTICES.md`, `licenses/RapidOCR-APACHE-2.0.txt` and
`THIRD_PARTY_NOTICES.md`. The package smoke asserts that model files are
not extracted to disk, and records executable size, cold start, per-page
render/inference time, process-tree working set/private memory and temporary
runtime footprint.

**Architecture result:** PyPI does not publish a Windows ARM64 wheel for
RapidOCR's `pyclipper` dependency. The native `windows-11-arm` workflow
successfully built it from source with ARM64 MSVC, imported the complete OCR
stack, ran the OCR test group, built a native ARM64 one-file executable, and
passed the actual packaged image-only/mixed-PDF OCR smoke. The x64 package
also passed the same OCR smoke. This establishes hosted Windows x64 and
native Windows ARM64 package feasibility; it is not a test on the user's
specific Acer, which remains a separate host acceptance item.

**Run #501 results:**
- Windows Python 3.11 full regression: **472/472 tests passed**.
- Provider matrix: **9/9 combinations passed**.
- Windows x64 one-file executable: **144.49 MiB**; cold start **4.65 s**.
  Three rendered OCR pages took **1.57 s, 1.57 s and 1.59 s** total each
  (recognition 1.54–1.57 s/page). At the measurement point, both executable
  processes together used **697.3 MiB working set**; summed per-process peak
  working set was **826.0 MiB**.
- Native Windows ARM64 one-file executable: **106.8 MiB**; cold start
  **5.43 s**. Three OCR pages took **1.21 s, 1.10 s and 0.74 s** total each
  (recognition 1.19 s, 1.09 s and 0.72 s). At the measurement point, both
  executable processes together used **725.9 MiB working set**; summed
  per-process peak working set was **826.6 MiB**.
- Both packaged OCR smokes recovered text from image-only pages, preserved
  native text in a mixed PDF, persisted source-page provenance, ran from a
  Unicode/space-containing path, and confirmed the ONNX model files were not
  extracted into the temporary runtime directory.
- The x64 package also passed packaged PDF/DOCX ingestion and restart
  persistence, the Parkgate native-table fixtures, and the safe updater
  preservation test. Both architecture artifacts were uploaded.

Artifacts (short-lived CI smoke-build outputs, not releases):
- [Windows x64 smoke build](https://github.com/mhussaincov92/lantern-kb/actions/runs/52535689367/artifacts/18149479346).
- [Windows ARM64 OCR smoke build](https://github.com/mhussaincov92/lantern-kb/actions/runs/52535689367/artifacts/18150787221).

The measured process memory is significant: approximately 0.7 GiB working
set at the sampled point on each architecture. This is a feasibility
measurement, not a performance or resource-budget sign-off for every host.

**Exit criteria met:** engine/licence choice documented; one-file bundles
contain the engine and model data; actual OCR passes in clean x64 and native
ARM64 CI packages; no architecture claim is inferred from x64 alone. This
completes Priority 6 only. Priority 7 remains responsible for product-level
OCR behaviour, standalone-image support, quality/language policy and any
decision to change the default from off.

### Phase 7 — Local OCR for image-only PDFs and standalone images

**Goal:** add bounded, native-first OCR.

Tasks:
- add the OCR configuration with safe defaults and migration tests;
- OCR only pages that lack usable native text;
- add standalone image support with explicit extension allowlisting;
- process one page/image at a time;
- record engine, language, page, profile, confidence summary, and warnings;
- keep OCR disabled by default until quality and package gates are met;
- exercise actual bundled OCR in Windows package smoke tests.

Exit criteria:
- native text is preferred when usable;
- image-only pages are OCRed when enabled;
- disabled OCR does not invoke the engine;
- errors are reported without losing previous SQLite knowledge;
- package has no hidden external OCR requirement.

### Phase 8 — Mixed pages and OCR quality refinement

**Goal:** improve documents containing both native text and image-only regions.

Tasks:
- detect image regions without duplicating native text;
- preserve reading order between text and OCR blocks;
- evaluate preprocessing only against real fixtures;
- add numeric-heavy and low-quality scan tests;
- expose page-level uncertainty clearly;
- tune languages and performance from measured data.

Exit criteria:
- no systematic duplicate text or reordered content;
- improved coverage is demonstrated on labelled fixtures;
- numeric errors remain visible as uncertainty/warnings;
- CPU, memory, and package size remain within agreed budgets.

### Phase 9 — Release certification and documentation

**Goal:** deliver a portable, supportable Windows product.

Tasks:
- run the full offline regression suite;
- build the one-file executable on the supported Windows architectures;
- run package ingestion, OCR, restart, backup, and updater tests;
- perform controlled host-specific acceptance only after a verified stopped-service database backup and explicit approval;
- update README, configuration documentation, release notes, and licence inventory;
- publish the executable artifact with architecture and SHA-256 clearly identified.

Exit criteria:
- all tests pass;
- executable package tests pass separately from Python tests;
- actual target hardware acceptance passes;
- no live data was changed during CI;
- update preserves all protected user data;
- the release contains the required executable and clear setup instructions.

## 14. Recommended branch and review strategy

Do not implement table extraction directly on the hybrid-retrieval branch. Keep retrieval work and extraction work independently reviewable.

Recommended sequence:
- this documentation-only branch records the agreed roadmap and agent rules;
- after review, create a dedicated table-ingestion feature branch from the latest tested hybrid-retrieval head;
- complete Phases 0–4 there;
- treat native PDF table support as Phase 5 within that workstream if it remains bounded;
- create a separate local-OCR feature branch for Phases 6–8;
- combine into a release branch only after both feature lines pass tests and package validation.

Always inspect the actual branch head and working-tree changes before creating or switching branches. A branch name or old plan entry is not proof of its current contents.

No merge, release, live executable replacement, or live Acer database test is authorised by this roadmap.

## 15. First concrete implementation task (historical recommendation at roadmap creation)

> This section records the original first-task recommendation. Phase 0 fixtures and a structured-extraction foundation now exist; do not interpret this historical instruction as the current next task. Use Priority 2 in Section 2.1 and the remaining-work list in Section 3.3 for the current scope.

The safest starting point is not to install OCR or immediately rewrite every parser.

Start with **Phase 0: baseline fixtures and evidence**.

The first code PR should add representative, small fixtures and regression tests that explicitly show:
- DOCX table rows keep empty columns and remain in document order;
- HTML headers stay associated with their data cells;
- CSV fields remain associated with the correct header, including quoted commas/newlines;
- Markdown tables are distinguishable from pipe characters inside code;
- a table's context survives when a single row becomes a retrieved passage;
- current native PDF text extraction remains unchanged.

Then introduce the structured extraction result as a small adapter layer. This separates the new internal representation from the existing SQLite, chunk, embedding, retrieval, and API contracts.

Do not begin OCR until the structured block model, extraction-profile migration, row-aware chunker, and Windows package path are understood and tested.

## 16. Decisions that must remain open until evidence exists

Do not prematurely lock in:
- the PDF table extraction library;
- the PDF renderer;
- the OCR engine and Python wrapper;
- the default OCR language set;
- the final OCR enablement default;
- whether OCR binaries and trained data fit acceptably inside the one-file executable;
- exact x64/ARM64 support commitments;
- exact block-metadata table schema;
- the policy for pathological rows larger than the normal chunk target;
- OCR confidence thresholds or any automatic text correction.

For each decision, record candidate options, licensing, packaging evidence, memory/time measurements, failure modes, and the reason for the selected choice.

## 17. Definition of done for the whole programme

The programme is complete only when all of the following are true:

- Tables from supported formats retain row/column meaning, source order, empty positions, and relevant headings.
- A retrieved row remains understandable without needing adjacent rows that were not retrieved.
- Native PDF text and native tables are extracted before OCR is considered.
- Scanned PDFs and supported standalone images can be OCRed locally when enabled.
- OCR origin, page, language, engine/profile, and warnings can be diagnosed.
- Extraction-profile changes reprocess unchanged available source files.
- Previously imported knowledge survives missing sources, failed extraction, failed reindex, restart, and executable update.
- SQLite remains the only authoritative knowledge store.
- Canonical text and chunk offsets remain consistent.
- The lexical index and semantic cache describe the same current chunk spans.
- Cache generations remain atomic and validated.
- The full Windows one-file executable contains every dependency required for advertised functionality.
- A clean supported Windows machine does not need a separate Python, uv, or OCR-engine installation.
- Supported Windows architectures are explicitly tested and accurately advertised.
- The updater preserves configuration, databases, sidecars, backups, source files, logs, and settings.
- All offline tests pass, package tests pass, and host acceptance is completed with explicit permission and a verified backup.

## 18. Useful technical references

These are starting points for evaluation, not pre-approval of a dependency:

- [pdfplumber documentation and source](https://github.com/jsvine/pdfplumber)
- [PyMuPDF table and text extraction documentation](https://pymupdf.readthedocs.io/)
- [PyMuPDF OCR documentation](https://pymupdf.readthedocs.io/en/latest/recipes-ocr.html)
- [PyMuPDF licence information](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)
- [Tesseract OCR source](https://github.com/tesseract-ocr/tesseract)
- [Tesseract documentation](https://tesseract-ocr.github.io/)
- [pytesseract wrapper documentation](https://github.com/madmaze/pytesseract)
- [PyInstaller documentation](https://pyinstaller.org/en/stable/)

Re-check current versions and exact licence terms before selecting or bundling anything.

## 19. Progress ledger

This is the ongoing record for every implementation, fix, test result, and completed task. Update it in the same reviewable change as the work it describes. Include the branch, commit, exact tests and result, CI run/link, packaged-check status, and known limitations. Do not change a status to complete because a plan was written or a branch was created. Priority 1's packaged hybrid-retrieval fix is recorded below; the separate adapter-modularity supporting milestone and its seven-stage evidence are expanded in Section 20.

| Item | Current status on `feature/native-pipeline-adapters` |
|---|---|
| Current extraction baseline reviewed | Complete (historical baseline retained in Section 3.1) |
| Table-aware extraction gap documented | Complete |
| OCR scope and safe order documented | Complete |
| Extractor-profile migration requirement documented | Complete as a design requirement; implementation remains outstanding |
| Windows one-file executable requirement documented | Complete |
| Portable packaging and architecture gates documented | Complete as requirements; all target architectures are not yet certified |
| Priority 1 — Fix packaged hybrid retrieval test | **COMPLETE on this branch**; the Stage 6 packaged Hybrid RRF regression fix is commit `cc88a59c444a3bd964d6d044c16cfb2e14e52cb3`; run #384 passed the 385-test Windows suite and packaged integration |
| Phase 0 — baseline fixtures/evidence | Foundation present and exercised in CI; retain/add fixtures as remaining gaps are found |
| Priority 2 — Finish structured extraction | **COMPLETE on this branch** at `b5ff42e843bb39585244597e4651602c8cd7518b`; run #389 passed 401 Windows tests, 9/9 provider jobs, and packaged integration/persistence/update checks |
| Priority 3 — SQLite structural metadata | **COMPLETE on this branch** at `7d6554000adcf86a889363a8bf4cf1d8b7e09130`; schema v3, source-specific ordered blocks/provenance, full profile fingerprint and safe reprocessing verified in run #405 |
| Priority 4 — Row-aware chunking | **COMPLETE** at `c057d4364940d16970ce8d46efe523e83f091396`; Windows run #454 passed 430 offline tests, all 9 provider-pairwise cases, PyInstaller build, packaged ingestion/restart and updater preservation |
| Priority 5 — Native PDF tables | **COMPLETE on this branch** at `dba49305d5e45b312f9660bf4cc37567e0e14bf5`. Native ruled-table layout, five-column torture-shaped fixture, wrapped bullet-cell repair, guarded cross-page continuation with per-row page provenance, and PDF-only profile revision 3 passed run #492: 449 offline tests, 9/9 provider cases, packaged two-page continuation persisted in SQLite, both Parkgate policies, updater preservation and artifact upload. Known scope: page-edge continuation is limited to adjacent aligned ruled grids; the pypdf unruled fallback is retained but is not cross-page merged. OCR remains a separate later priority. |
| Priority 6 — OCR feasibility | **COMPLETE** on this branch at run #501 / commit `686534274c03c439dcccae1d5ffc96ef089233ae`; 472 Windows tests, 9/9 provider matrix, x64 and native ARM64 builds and real packaged OCR smokes passed. Optional/off by default. See the detailed Priority 6 ledger above. |
| Priority 7 — Local OCR | Not started as a default/product rollout; the Priority 6 proof runtime remains disabled by default and is not yet a release feature |
| Priority 8 — Release certification | Partial; Windows x64 and native ARM64 hosted package gates pass, but Acer host acceptance, the remaining release gates, and an approved release remain outstanding |
| Supporting milestone — adapter modularity and independent pipeline contracts | **Complete on this branch only**; seven stages, 385 Windows tests, 9/9 matrix jobs and packaged integration all passed in run #384. Not a numbered delivery priority |
| Release/main integration | Not merged into `main`; no release has been made |

### Priority 2 implementation and verification record — 26 December 2026

**Branch:** `feature/native-pipeline-adapters`. **Final implementation commit:** `b5ff42e843bb39585244597e4651602c8cd7518b`.

**Implementation commits (in order):**
- `a54b7f030af801f3f6b6d5ea25df201528844784` — common extraction result/block metadata and typed warnings, format handling, focused tests, and focused extraction tests in the Windows workflow.
- `5ebf67f735690a208fae457785eac4667d37ad40` — DOCX merged-cell identity fix, using the underlying XML cell object rather than a temporary wrapper ID.
- `7b3f38b768c127660632c45086f786295ac44cc6` — nested DOCX table extraction, parent-cell location and ordering warning, and regression coverage.
- `526f04649ce3e6deb5dbe3a6dc3287241ddcb533` — in-memory source identity/SHA-256 and block-schema/serializer-version metadata; importer propagation and tests.
- `b5ff42e843bb39585244597e4651602c8cd7518b` — corrected the Windows path-normalisation test expectation.

**Files changed:** `structured_extraction.py`, `lantern_kb.py`, `tests/test_structured_extraction.py`, `tests/test_image_ingestion.py`, and `.github/workflows/tests.yml`.

**Exact verification:** the six focused commands are listed in Section 3.3; they passed 36 + 10 + 8 + 3 + 13 + 9 = **79 focused tests**. The full command `uv run python -m unittest discover -s tests -v` passed **401/401 tests** on Windows Python 3.11. GitHub Actions run [#389](https://github.com/mhussaincov92/lantern-kb/actions/runs/52020812868) also passed all **9/9 provider pairwise jobs**.

**Package verification in run #389:** Windows one-file PyInstaller build, executable production check, packaged PDF/DOCX ingestion and SQLite restart recovery, packaged persistence exercise, updater user-data preservation, and artifact upload all passed. Artifact: [LanternKB-windows-smoke-build](https://github.com/mhussaincov92/lantern-kb/actions/runs/52020812868/artifacts/17940855993), 40,799,154 bytes.

**Failures and corrections:** run #385 exposed a DOCX merged-cell key bug; fixed in `5ebf67f735690a208fae457785eac4667d37ad40`. Run #388 exposed a Windows path spelling expectation in `test_unavailable_source_hash_is_reported_without_losing_result`; fixed in `b5ff42e843bb39585244597e4651602c8cd7518b`. Neither failure was hidden or resolved by weakening tests. Run #389 verified the corrected code and tests.

**Scope and safety (Priority 2 only):** all tests and package jobs used disposable temporary files/databases; the live Acer database was not accessed. The Priority 2 implementation itself did not include generic persistent block tables, SQLite migration, persistent extraction-profile fingerprint, row-aware chunker, dedicated PDF table engine, OCR, API route changes, a `main` merge, or a release. Priority 3 was subsequently delivered in the separate record below.

### Priority 3 implementation and verification record — 26 December 2026

**Branch:** `feature/native-pipeline-adapters`. **Implementation/verification head:** `7d6554000adcf86a889363a8bf4cf1d8b7e09130`. **Base:** Priority 2 documentation commit `4015416184514afcd37f504d3fbce4b062cdf997`.

**Files changed:** `lantern_kb.py`, `structured_extraction.py`, `tests/test_sqlite_structural_metadata.py`, `tests/test_image_ingestion.py`, `tests/package_ingestion_smoke.py`, and `.github/workflows/tests.yml`.

**Implementation summary:** introduced additive SQLite schema version 3 with `source_extractions` and `source_blocks`; persisted ordered source-specific text/table/image blocks and canonical character spans; persisted source identity/raw-source SHA-256, block/serializer versions, warnings, page spans and profile fingerprint; provided a loader that reads stored structure without reopening source documents; and made automatic scans refresh sources whose extraction-profile fingerprint changes. Source-specific rows remain distinct when different source files share one deduplicated canonical document. The old integer extraction-version column remains only for compatibility. Source mapping, structure, and image occurrences update atomically; previous document/chunk/embedding rows are retained through failed parsing, metadata writes, and embedding operations. Existing character-window chunking and offsets are unchanged.

**Implementation and test commands:** the Windows workflow ran:
- `uv run python -m unittest discover -s tests -p "test_sqlite_structural_metadata.py" -v` — 7/7.
- `uv run python -m unittest discover -s tests -p "test_structured_extraction.py" -v` — 36/36.
- `uv run python -m unittest discover -s tests -p "test_html_epub_ingestion.py" -v` — 10/10.
- `uv run python -m unittest discover -s tests -p "test_docx_archive_safety.py" -v` — 8/8.
- `uv run python -m unittest discover -s tests -p "test_pdf_safety.py" -v` — 3/3.
- `uv run python -m unittest discover -s tests -p "test_image_ingestion.py" -v` — 13/13.
- `uv run python -m unittest discover -s tests -p "test_document_ingestion.py" -v` — 9/9.
- `uv run python -m unittest discover -s tests -v` — **408/408**.

**CI:** [GitHub Actions run #405](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218), triggered by commit `7d6554000adcf86a889363a8bf4cf1d8b7e09130`, passed the Windows regression job, all 9 provider pairwise jobs, and Windows PyInstaller package smoke job. The package job built and verified the one-file executable, passed packaged PDF/DOCX ingestion and SQLite recovery, passed the structural metadata persistence/restart/source-deletion check, passed safe-update preservation, and uploaded [LanternKB-windows-smoke-build](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218/artifacts/17941712265), 40,802,709 bytes.

**Failures/corrections:** see the dated Priority 3 section in Section 3.3 for each failed or cancelled run (#394, #397–#404), what it exposed, and the correction. No failure was hidden or worked around by weakening assertions.

**Limitations and boundaries:** no dedicated PDF table engine, OCR, row-aware chunking, change to character chunking/offsets, new database, API route, `main` merge, release, or live Acer database experiment. Native ARM64 and host-specific Acer acceptance remain unverified. Priority 4 is now in progress and is documented in its separate section below; its implementation and required CI verification remain incomplete.

---


---

## 20. Completed supporting milestone — adapter modularity handover

**Scope:** `feature/native-pipeline-adapters` only.  
**Verified final commit:** `2ae145699e6aa8dbf68d3390f11d82aa641e7637`.  
**Latest successful workflow:** [GitHub Actions run #384](https://github.com/mhussaincov92/lantern-kb/actions/runs/52003788260).

The seven requested adapter stages are complete:

| Stage | Completed work | Implementation commit(s) |
|---|---|---|
| 1. Persistent embedding identity | Separated the raw upstream embedding model from the persistent embedding-space identity. The identity distinguishes adapter, effective endpoint, and model; the historical default Ollama identity remains compatible and old vectors are retained. | `9080ffbfa8723da1d266e634613e7d341fd8fa04` |
| 2. Adapter initialisation and registration | Standardised built-in initialisation and extension registration, common ID/metadata/path checks, duplicate and explicit replacement rules, and pipeline-specific hook validation. | `2c7dfd377748ee7749b12d2d5bdb2f95ee19c94d` |
| 3. Request/response contracts | Added shared runtime checks for JSON objects, model IDs, chat requests/responses, embedding payloads, stream state, and translated stream lines. | `061b1c2010ba24f7d01cd9343a01371f8a6618b5` |
| 4. Health and capability reporting | Distinguished configured and active adapters/protocols, including the generic fallback when a module is disabled. | `ba1fc47c797329218e05d6c7eaa87952ea51222c` |
| 5. Protocol responsibility separation | Removed model-catalogue URL and parser responsibilities from chat adapters; model discovery remains independently selectable. The registry syntax correction is included. | `0dc0cdf85a8fad4193066058e1e47698ac21fa65`, `506ade11b3965eef9c53638edecc409da5c923cb`, `9fa3a3c9f95b291fd1d7f7e539b7b483e67ccf06` |
| 6. Packaged integration regression | Preserved the stable `Hybrid RRF` diagnostic label for the built-in reciprocal-rank-fusion adapter and added the packaged-regression test. This Stage 6 fix is the work that satisfies delivery Priority 1, **Fix packaged hybrid retrieval test**; adapter modularity itself remains a separate supporting milestone. | `cc88a59c444a3bd964d6d044c16cfb2e14e52cb3` |
| 7. Provider-combination matrix and CI | Added a nine-row pairwise matrix across chat, model discovery, embeddings, and reranking; included dedicated auth-boundary, disabled-module/fallback, and stale-catalogue fallback checks; made packaging depend on the matrix. A fixture correction brought candidate identity into line with the real passage contract. | `e58d33d8175ed167df21ba32529989d6255fe083`, `2ae145699e6aa8dbf68d3390f11d82aa641e7637` |

### Final verification evidence

Run #384 completed successfully on 26 December 2026:

- **385/385** Windows Python 3.11 regression tests passed.
- **9/9** provider pairwise matrix jobs passed.
- Windows PyInstaller one-file executable build and executable verification passed.
- Packaged PDF/DOCX ingestion and SQLite restart recovery passed.
- Packaged ingestion and persistence across restart passed.
- Safe executable update preservation checks passed.
- The workflow's Windows package job uploaded its smoke-build artifact.

Run URL: <https://github.com/mhussaincov92/lantern-kb/actions/runs/52003788260>

These checks establish the tested Windows CI path only. They do not by themselves certify native Windows ARM64, prove host-specific acceptance on the user's Acer, or constitute a product release.

### Branch and release status

The adapter-modularity supporting milestone is complete on `feature/native-pipeline-adapters`. It has **not** been merged into `main`; no pull request has been merged and no release has been published. Keep the implementation branch intact while the user-authorised Priority 4 (Row-aware chunking) delivery is completed as a separate, reviewable stage. This supporting-milestone entry does not start another numbered priority.

---

**The guiding principle:** improve extraction without sacrificing the thing that makes LanternKB trustworthy: the imported knowledge already in SQLite must remain safe, the application must remain local and portable, and the Windows executable must remain a real deliverable rather than an afterthought.

**Development-branch boundary:** the adapter milestone and its test evidence above are not a merge into `main` or a release. Continue to record implementation and validation on the branch where they actually occur.


### Priority 4 local full-suite run and test-harness corrections — 27 December 2026

**Branch and tested commit:** `feature/native-pipeline-adapters`, `f17c72d524c7ad4376d338ea87b0c7f7e2f06602`. **Environment:** Acer Windows 11 ARM64 host, isolated x64 Python 3.11.18 environment under emulation; no live `C:\\LanternKB` data or service was used.

**Exact command:** `Invoke-LanternKBTestBench.ps1 -Stage All -Architecture x64 -IncludeBuildExtras` (run ID `20261227T084047Z-all`). Preflight and dependency preparation passed. Focused stages passed: row-aware chunking 14/14, SQLite structural metadata 7/7, and extraction tests 80/80 (37 structured extraction, 10 HTML/EPUB, 8 DOCX safety, 3 PDF safety, 13 image ingestion, 9 document ingestion). The complete unittest regression then ran 423 tests: 420 passed and 3 failed. Aggregate across the staged suites: 524 ran, 521 passed, 3 failed. The source checkout remained clean. Provider and package stages were not run because the Test Bench correctly stops after a failed stage.

**Failure analysis and corrections prepared in this follow-up:**
1. `test_scheduler_shutdown_waits_for_inflight_worker_to_finish` did not explicitly enable `AUTO_SCAN_ON_STARTUP`; it therefore depended on the runtime default and could wait for the 3600-second interval while expecting a worker within one second. The test now explicitly enables startup scanning, allows a two-second bounded start, and releases both stop/worker events in `finally` so an assertion cannot leak a blocked worker.
2. `test_restart_discards_incomplete_staging_and_preserves_active_chunk_set` expected the obsolete error phrase `no stored chunks`. The current cache validator detects the first missing canonical chunk and correctly reports `missing stored chunk 1`; the test now asserts that more precise diagnostic while retaining the no-cache-publication and later-repair assertions.
3. `test_document_embedding_uses_separate_connect_and_read_timeouts` hard-coded the default Ollama embedding URL. The isolated Test Bench deliberately configures the embedding endpoint as `127.0.0.1:9` to prevent tests from reaching a live service. The assertion now derives the expected URL from `EMBEDDING_ADAPTER.embedding_url(EMBEDDING_BASE_URL)`, preserving the network-isolation boundary while testing the effective configured endpoint.

**Verification status:** these test corrections have not yet been run on the Acer. The local full regression is therefore still recorded as 420/423, not as a pass. The three fixes are test-only; no production behaviour was changed in this follow-up. GitHub Actions and hosted runners were not invoked. The implementation remains unverified for provider matrix and packaged executable gates, so Priority 4 remains IN PROGRESS.


### Priority 4 packaged smoke-test environment isolation correction — 27 December 2026

**Branch and correction commit:** `feature/native-pipeline-adapters`, `0c92240251b2606a016adc0fc45c5d861a2c9454`. **Base:** `46ef8017aadfc5fae6e8a4b2c5fe8f231615442a`.

**Exact local run:** `Invoke-LanternKBTestBench.ps1 -Stage All -Architecture x64 -IncludeBuildExtras`, run ID `20261227T085255Z-all`, on the Acer Windows 11 ARM64 host with isolated x64 Python 3.11.18 emulation. The focused stages passed: row-aware chunking 14/14, SQLite metadata 7/7, extraction 80/80, full regression 423/423, and the nine-case provider matrix 54/54. Aggregate automated tests: **578/578 passed**. PyInstaller also built and verified the disposable one-file executable (41,389,068 bytes).

**Packaging failure and diagnosis:** the subsequent `package_integration_smoke` did not become healthy. The test selected a free `app_port`, but the packaged process log showed Uvicorn listening on `127.0.0.1:18080`; the health check continued polling the selected free port and received Windows `WinError 10061`. The configured packaged launch inherited the Test Bench process environment without explicitly passing its test-owned host/port. Lantern-KB intentionally gives environment overrides precedence over JSON configuration, so a caller's inherited application settings could override the disposable config. The Report stage was skipped after this package-stage failure. No unittest failed; this was a separate packaging-harness failure.

**Correction in `tests/package_integration_smoke.py`:** added a controlled child-process environment helper. It clears inherited `LANTERN_KB_*` settings and known legacy application override variables (including database, document-folder, upstream URL/model, timeout, and API-key overrides), then supplies the test-owned loopback host and selected port. The configured packaged launch explicitly selects its disposable `lantern_kb.json`; the default-config launch receives a clean environment without a config-path override. No production application code was changed.

**Verification status and limits:** the correction is committed but has **not yet been run on the Acer**. Rerun the local `Package` stage first, then the full `All` stage if packaging passes. The result is x64 emulation on Windows ARM64, not native ARM64 certification. The Test Bench's updater-safety PowerShell smoke test remains deliberately excluded. No GitHub Actions workflows or hosted runners were invoked. Priority 4 remains **IN PROGRESS**; no merge to `main` or release has occurred.


### Priority 4 package smoke-test row-aware count correction — 27 December 2026

**Branch and correction commit:** `feature/native-pipeline-adapters`, `a7fbd0f2d4373eb491fa7dc26b9c85c90a6b1c79`. **Base:** `dc9de846b44879bfe1dc2e5a529d3d45bd2d7bcb`.

**Exact local run:** `Invoke-LanternKBTestBench.ps1 -Stage Package -Architecture x64 -IncludeBuildExtras`, run ID `20261227T091210Z-package`, using the isolated x64 Python 3.11.18 environment on Windows ARM64. The disposable executable built and was verified (41,385,423 bytes). The default packaged launch became healthy on its assigned random port and shut down cleanly. The configured packaged launch also became healthy on its assigned random port, accepted `POST /reindex`, imported the PDF and DOCX successfully, and published a ready embedding cache and FTS5 index. The Test Bench source checkout remained clean.

**Failure diagnosis:** the smoke test expected two searchable chunks after importing two files. The actual and correct result was three: one PDF prose chunk, plus a DOCX paragraph chunk and a row-aware DOCX table chunk. The response reported two documents, three searchable chunks, a ready cache, and three indexed FTS rows. This is expected Priority 4 behaviour, not a production defect.

**Correction in `tests/package_integration_smoke.py`:** updated initial reindex, cache, and FTS5 expectations from two to three rows. After the test adds its separate shutdown-reference text file, updated durable SQLite/FTS, backup, and restart assertions to expect four chunks/rows while retaining three documents. Also passed the same isolated runtime environment to the later packaged restart process; otherwise inherited environment overrides could have reintroduced the port/config mismatch during recovery testing.

**Verification status and limits:** these changes are committed but have **not yet been run on the Acer**. Rerun the local `Package` stage. The x64 executable is still being exercised under emulation on Windows ARM64; native ARM64 certification is not established. The Test Bench's updater-safety PowerShell smoke test remains deliberately excluded. No GitHub Actions workflows or hosted runners were invoked. Priority 4 remains **IN PROGRESS**; no merge to `main` or release has occurred.


### Broad component regression audit and test-harness hardening — 28 December 2026

**Branch:** `feature/native-pipeline-adapters`. **Implementation commit:** `702790abd1ef999ed2e30e4db26aefd95d12c69b`. **Base:** `344ba96fb11b079601295a1c8915c199c2c042f9`.

**Coverage inventory:** before this sweep, the current `tests/test_*.py` files contained 423 test methods across 31 modules. The new source adds six row-aware chunking regressions and one adapter-response contract regression, bringing the statically inventoried count to 430 test methods. This is a source inventory, not a passing test result.

**Findings and corrections:**
1. Run #452 built the 41,153,192-byte Windows executable, passed the Windows Python suite, all nine provider matrix jobs, and the first packaged integration smoke test. The second package test failed at `row["chunk_layout_version"]`: its SQLite connection returned tuples, while the assertions used named columns. `tests/package_ingestion_smoke.py` now sets `db.row_factory = sqlite3.Row` before executing the relevant queries.
2. `_source_table_chunk_descriptors` previously converted stored offsets and decoded section-path JSON outside the metadata error boundary. Invalid metadata could raise before the safe fallback was returned. It now validates offsets, section-path shape, and positive page numbers inside a guarded block; malformed values trigger an indivisible canonical-document fallback.
3. `tests/test_row_aware_chunking.py` now covers non-integer offsets, malformed section JSON, overlapping source table blocks, repeated-context size limits, repeated-context expansion limits, and maximum row-aware chunk count. The suite now contains 20 test methods.
4. `adapter_validation.validate_chat_response_payload` now rejects empty choice arrays and non-object tool-call entries. A new contract test covers invalid empty/malformed responses and confirms a valid function tool-call response remains accepted; the suite now contains eight test methods.
5. Added root-level `TESTING.md` with the component-to-suite map, offline Python command, separate Windows package gates, and data-isolation rules. README's Regression tests section links to it.

**Verification status:** no local or hosted test command has been run on commit `702790abd1ef999ed2e30e4db26aefd95d12c69b`. The six row-aware and one adapter-response additions have not yet been executed. Run #452 is prior evidence only and must not be reported as verification of these changes. No Actions run was dispatched by this sweep; the implementation commit includes `[skip ci]`. Priority 4 remains IN PROGRESS, and Priority 5–8 work was not started. No live Acer database or installation was accessed; no merge to `main` or release was made.


### Priority 5 torture-test follow-up — 28 December 2026

The uploaded `LanternKB_OCR_Torture_Test_v1_BUNDLE.zip` was inspected. Its integrity manifest matches the PDF member inside the ZIP; an initially reported mismatch was caused by two separately mounted same-name PDF snapshots and was corrected before testing. The bundle separates native selectable text, native vector table geometry, raster/OCR pages, and layout/retrieval expectations. The seven-row, five-column native vector table is suitable for the ruled-table regression fixture; raster/OCR cases remain reserved for the OCR priority.

The PDF text adapter was corrected after bundle inspection showed that pdfplumber's line text preserves whitespace but `chars` omits whitespace character objects. The adapter now carries a per-character `space_before` flag, and focused tests verify the native prose is not concatenated.

Windows run [#485](https://github.com/mhussaincov92/lantern-kb/actions/runs/52367558494) passed 443 offline tests, including 13 PDF adapter tests, and all 9 provider cases. Windows run [#486](https://github.com/mhussaincov92/lantern-kb/actions/runs/52367952057) repeated those gates successfully and built the executable, but its packaged ingestion gate exposed one compatibility regression: the page-local vector adapter bypassed the legacy aligned-row detector on pages where pdfplumber found no ruled table. The synthetic packaged PDF therefore kept `Apples 12 / Pears 8 / Plums 5` as prose rather than a structured table. This is not a Parkgate table failure; the public Parkgate package smoke was skipped because the earlier package test stopped the job.

**Correction:** when pdfplumber detects one or more ruled tables, use its character-coordinate extraction for those page regions; when it detects no ruled table, continue to run the existing pypdf aligned-row heuristic. A new unit test covers a two-column, unruled, text-aligned table and verifies the old output contract. The rule preserves both types of table without weakening tests.

**Run #486 packaged result:** the PyInstaller build and its initial integration/restart smoke passed. The next packaged ingestion smoke failed because the simple unruled text table on page 1 (`Apples 12 / Pears 8 / Plums 5`) was emitted as prose; page 2's ruled three-column table was correctly extracted. The public Parkgate PDF step, updater preservation check and artifact upload were consequently skipped. This identified a hybrid-dispatch regression: if pdfplumber returns no ruled table regions, the pypdf aligned-row detector must still run. Follow-up patch now dispatches per page (pdfplumber for ruled tables, pypdf legacy for pages without ruled regions) and adds a deterministic unruled-table regression. Next automatic run must verify this fix and then execute the public Parkgate acceptance script.

**Run #488 closed the remaining initial native-PDF acceptance gates:** the legacy packaged-ingestion smoke passed, both official Parkgate policies passed, the updater preserved all user data, and the Windows executable artifact uploaded successfully. Priority 5 remains in progress only for the outstanding cross-page table-continuation work. The OCR torture PDF's raster pages have not been processed by the LanternKB OCR runtime in this native branch; no OCR accuracy claim is made.

### Priority 5 cross-page native ruled-table continuation — 29 December 2026

**Branch:** `feature/native-pipeline-adapters`. **Verified implementation:** `dba49305d5e45b312f9660bf4cc37567e0e14bf5`. The continuation implementation was developed in commits `2751c210653ccf6d7fa52fa5b40d691dad62b559` and `afe126b5ae863bd5e1d037296a3d9e2714dd186e`, with the geometry-constructor correction in `ad00f55efe068a1f1a567463903af3f37f239c47`.

**Continuation rule:** the extractor merges only immediately adjacent table blocks on consecutive PDF pages when both are geometry-backed ruled tables, their column counts and header metadata agree, their normalised horizontal bounds align, and the earlier/later table segments touch the bottom/top page bands. A text, image or OCR block between the tables prevents merging. Repeated source rows are retained; the code does not invent or discard header rows. Geometry is used only during extraction and cleared before the result is returned.

**Provenance and compatibility:** the merged `TableBlock` retains its first `page_number`, stores the complete `source_pages` list, and stores a `row_page_numbers` entry for every data row. These fields are included in the existing `source_blocks.block_json`; no SQLite schema migration was needed. The PDF layout profile revision was incremented from 2 to 3 so pre-existing PDFs are eligible for re-extraction. A regression proves that changing this revision changes the PDF profile but leaves TXT and DOCX profile fingerprints unchanged.

**Adversarial tests:** a three-page synthetic ruled table verifies a bottom/middle/top continuation chain and all row-page mappings. Negative fixtures verify that different horizontal grid alignment is not merged, and that prose between tables prevents merging. A packaged four-page PDF adds a real Windows-executable integration test: its table continues across pages 3–4 and the test checks both canonical output and the persisted SQLite row/page provenance.

**Run [#491](https://github.com/mhussaincov92/lantern-kb/actions/runs/52420549321) — SUCCESS:** 448/448 Windows offline tests, all nine provider combinations, Windows executable build, packaged ingestion/restart, both Parkgate policies, updater preservation, and artifact upload. This run verified the first continuation implementation and its unit tests.

**Run [#492](https://github.com/mhussaincov92/lantern-kb/actions/runs/52421165549) — SUCCESS:**
- Windows Python 3.11 offline regression: **449/449 tests passed**.
- Provider pairwise matrix: **9/9 passed**.
- Windows one-file executable built and verified.
- Packaged PDF/DOCX ingestion, SQLite restart and backup recovery passed.
- The packaged four-page PDF test confirmed that pages 3–4 were combined as one table and that the SQLite block persisted `source_pages=[3,4]`, with four rows attributed to page 3 and four rows to page 4.
- Both official Parkgate PDF checks passed.
- Updater safety passed: dry-run made no changes; only `LanternKB.exe` was replaced; configuration, database, SQLite backup, source folders, logs and user files were preserved.
- Artifact `LanternKB-windows-smoke-build` uploaded successfully (57,045,395 bytes; SHA-256 `68fbad2802a651c2fe14be5f5191c44da53138118a51e742ca12a4b345d951da`).

**Known limitations:** the continuation rule is deliberately conservative and applies to adjacent, geometrically aligned *ruled* tables touching page edges. It can still join two unrelated tables if they coincidentally have the same aligned grid at those edges with no separating content. Tables handled only by the legacy unruled pypdf heuristic are not cross-page merged. The OCR branch/runtime was not changed; OCR remains disabled by default and the torture bundle's raster pages have not been processed by this native branch. This was hosted Windows CI, not Acer or native ARM64 acceptance. No merge to `main` or release was made.

### Priority 5 wrapped-cell correction and full native-PDF acceptance — 28 December 2026

**Branch:** `feature/native-pipeline-adapters`. **Verified implementation commit:** `2a6b6d296c6b608132550c7760e626b1652bc4f2`.

Run [#487](https://github.com/mhussaincov92/lantern-kb/actions/runs/52372907297) passed the 443-test offline regression and all nine provider combinations. The executable built and the packaged PDF/DOCX ingestion/restart gates passed, but the public Teaching and Learning policy check found that its three wrapped column headings were split into separate physical table rows. Inspection of the original page confirmed that each pair of lines belongs to one logical heading within its column.

**Correction:** commit `2a6b6d296c6b608132550c7760e626b1652bc4f2` added guarded wrapped-cell coalescing for bullet-list tables. Lowercase continuation lines are rejoined in the same column; hyphenated wraps are retained correctly; new bullet entries remain separate. The synthetic PDF fixture now splits its three headings across physical rows, and a focused regression covers heading and body continuations without shifting columns.

**Run [#488](https://github.com/mhussaincov92/lantern-kb/actions/runs/52374532624) — SUCCESS:**
- Windows Python 3.11 offline regression: **445/445 tests passed**.
- Provider pairwise matrix: **9/9 passed**.
- One-file Windows executable built and packaged.
- Both packaged PDF/DOCX ingestion and SQLite restart-persistence checks passed.
- Both official Parkgate PDFs passed the packaged acceptance test. The PSHE unique marker occurred exactly once; the Teaching and Learning policy retained its two distinct page-one tables and all three correct column relationships.
- Updater safety passed: only `LanternKB.exe` was replaced; configuration, database, SQLite backup, source folders, logs and user files were preserved.
- Artifact `LanternKB-windows-smoke-build` uploaded successfully (57,040,325 bytes; SHA-256 `1e2fa0b91acc643ff6717204858bd5dab01de0637ca127a0fd220439b573f19f`).

**Status at the time of run #488:** cross-page table continuation was still outstanding. That work was subsequently implemented and verified in run #492. OCR remained disabled for the native-table acceptance; the torture bundle's raster/OCR pages have not been processed by LanternKB's OCR runtime. This was hosted Windows CI only: no Acer installation, live database, or native ARM64 certification was tested. No merge to `main` or release was made.

### Priority 5 initial implementation — 28 December 2026

**Branch:** `feature/native-pipeline-adapters`.  
**Implementation commit:** `b9a493a575607edc105de5bca65e8559dca44a0d`.  
**Base:** verified Priority 4 commit `c057d4364940d16970ce8d46efe523e83f091396`.

**Implementation scope:** added the pinned `pdfplumber==0.11.11` native-layout adapter, an explicit `pypdf_legacy` layout adapter, shared PDF layout/OCR contracts and separate registries, a lazy RapidOCR bridge to the separately developed `pdf_ocr.PdfOcrSession` interface, and Unicode-aware shared OCR duplicate suppression. The PDF extractor now interleaves page-local table regions with pypdf text, preserves blank cell positions, joins visual line wraps within cells, keeps PDF rows positional without inventing headers, and falls back to the prior pypdf text/aligned-row path when layout extraction fails or native coordinates are unavailable. PDF image context remains in structured/source-specific metadata but is not serialised again beside already represented native page text.

**Profile and compatibility boundary:** PDF layout/OCR settings and PDF-specific implementation revisions are included only in `.pdf` extraction profiles. The shared/non-PDF extraction profile revision remains unchanged, so changing the PDF layout adapter does not trigger re-extraction of DOCX, HTML, CSV, Markdown or text sources. Canonical text, SQLite schema and row-aware chunk offsets are unchanged.

**Fixtures and packaging changes:** added deterministic ruled three-column unit fixtures, wrapped-header and reading-order assertions, empty-cell/fallback/adapter-switch/OCR-dedup tests, and a second ruled three-column PDF page to the frozen-executable ingestion smoke. Added the focused PDF test to the Windows workflow, PyInstaller collection/metadata flags for pdfplumber/pdfminer, and the direct/transitive licence notices.

**Follow-up correction, 28 December 2026:** torture-test inspection exposed that pdfplumber's `extract_text_lines(return_chars=True)` provides spaces in the line string but omits whitespace characters from the character array. The layout adapter now aligns both representations and preserves `space_before` when carrying positioned fragments. An independent prototype reconstructed all 26 outside-table text lines on benchmark pages 1 and 6 without a mismatch. A deterministic 7-row x 5-column fixture mirrors the bundle's native vector table. The public packaged smoke now exercises the PSHE duplicate marker and the Teaching and Learning page-one two-/three-column tables. These are source/fixture probes only; the committed Python integration and Windows package gates remain pending. The only layout evidence before commit was a separate local synthetic-fixture probe using the environment's pdfplumber 0.11.9; it found one six-row, three-column table and recovered the wrapped middle heading. This is not evidence for the pinned 0.11.11 runtime or the committed LanternKB integration. No GitHub Actions run was manually dispatched; the implementation commit carries `[skip ci]`. The prior successful #454 run verifies only the parent commit and Priority 4. Native ARM64 and multi-page table continuation remain unverified. No live Acer database, installation, source documents, merge to `main`, or release were used.

**Next gate:** run the focused PDF adapter and structured-extraction suites, then the full offline Windows suite, all nine provider-pairwise cases, and the packaged Windows ingestion/restart/updater checks. Retain the real Parkgate PDF acceptance as an integration gate. Do not mark Priority 5 complete until these results are recorded.

 
### V2 OCR Torture Test readiness — 30 December 2026

The dedicated 32-page V2 challenge PDF has been recovered from the Library and independently checked against the benchmark runner's pinned SHA-256:

- LanternKB_OCR_Torture_Test_v2.pdf — 6,332,102 bytes, 32 pages, SHA-256 9fbe39e3e86a46f4eaf6425f0e7d6ee8664c3981c326eea96bcd1eb36b1f5b83.
- Expected page routing is 27 OCR pages (26 image-only plus hybrid page 5), four native/selectable pages (1, 7, 10, 22), and intentional blank page 28.
- The answer key and ground truth remain outside the PDF-only ingestion corpus.

**Evaluator integrity correction:** commit [04d4b39](https://github.com/mhussaincov92/lantern-kb/commit/04d4b39888af11a49b27b64f8a1c11e8a4d74c02) updates the standalone V2 scoring helper to split continued native tables by the extractor's existing per-row source-page provenance. It does not change extraction or SQLite storage. Commit [ade7740](https://github.com/mhussaincov92/lantern-kb/commit/ade7740a7c27c3791c8235fda376ddeead892b49) adds a dedicated two-page continued-table evaluator regression.

**Run [#514](https://github.com/mhussaincov92/lantern-kb/actions/runs/52710119401) — SUCCESS:** 511/511 Windows Python tests; 9/9 provider combinations; native Windows ARM64 one-file build and OCR smoke; Windows x64 one-file build, PDF/DOCX ingestion and SQLite restart/backup recovery, OCR smoke, both Parkgate native-PDF acceptance checks, and updater data-preservation check. The updater replaced only the executable and preserved config, databases, backup, source folders, logs, and user files.

**Full V2 limitation:** the workflow's packaged baseline is already wired to run tests/package_ocr_benchmark.py, including all 32 R01–R32 probes against LanternKB's own disposable SQLite FTS5 BM25 retrieval path. Its condition requires the challenge PDF at tests/fixtures/ocr-v2/LanternKB_OCR_Torture_Test_v2.pdf. The PDF is not currently committed at that path, so the V2 step and evidence upload were skipped in run #514. The local Library copy was not copied to the public repository. Do not report the smoke tests or the external Tesseract reference as a LanternKB V2 result.

**Performance observation:** run #514's four-page packaged OCR smoke showed roughly 1.9 GiB process-tree private usage on both Windows x64 and ARM64, higher than the roughly 1.0 GiB readings from run #504. This is not full-V2 throughput or a memory peak. Investigate the changed smoke path, OCR session/thread settings, and memory sampling before changing runtime defaults.

**Run [#515](https://github.com/mhussaincov92/lantern-kb/actions/runs/52710931269) — SUCCESS:** the continued-table evaluator regression passed; Windows Python 3.11 offline suite **512/512**, provider pairwise matrix **9/9**, native Windows ARM64 packaged OCR smoke, Windows x64 packaged ingestion/restart recovery and OCR smoke, both Parkgate native-PDF checks, and updater data preservation all passed. The full V2 RapidOCR step and its evidence upload were skipped because the challenge PDF is absent from the required repository fixture path. The native ARM64 build artifact was downloaded and assembled into a separate private test kit; it was not added to the public repository. The remaining gate is the real 32-page RapidOCR and R01–R32 app-database run, using the local kit on the Acer or another controlled Windows ARM64 host. Priority 7 (a default-on local OCR product rollout) remains separate and is not marked complete by this benchmark work.

### V2 packaged benchmark execution update — 30 December 2026

The V2 PDF fixture is now committed at the required path. Upload commit [1e98274](https://github.com/mhussaincov92/lantern-kb/commit/1e982747767e35d2779c41187ea7f80422d01ed1) adds only `tests/fixtures/ocr-v2/LanternKB_OCR_Torture_Test_v2.pdf`; the answer key and ground truth remain evaluator-only.

**Run [#516](https://github.com/mhussaincov92/lantern-kb/actions/runs/52715275727) — PARTIAL PASS / V2 GATE FAILED:** Windows Python regression tests, provider matrix (9/9), native ARM64 packaging/OCR smoke, and the Windows x64 packaged build, PDF/DOCX ingestion/restart, OCR smoke, Parkgate PDF acceptance and updater data-preservation checks passed. The V2 runner reached the packaged app's `POST /reindex` and received an import result reporting one new document with no source or indexing failures. It then stopped before page evidence validation and R01–R32 scoring because the result had no `retrieval_index` status. Therefore no LanternKB V2 OCR accuracy or retrieval score is claimed from run #516.

**Root cause and correction:** the disposable app config in `tests/package_ocr_benchmark.py` omitted `retrieval.hybrid.enabled`. Hybrid retrieval defaults to disabled, so the app intentionally omitted the SQLite lexical-index status that the benchmark requires. This is a benchmark-harness configuration defect; it is not evidence that OCR extraction failed. Commit [4c06501](https://github.com/mhussaincov92/lantern-kb/commit/4c06501bf9472fa1d2e17d2aa438f6763e467dbd) explicitly enables hybrid retrieval in the V2 benchmark's disposable configuration.

**Next gate:** Actions run [#517](https://github.com/mhussaincov92/lantern-kb/actions/runs/52717484475) is queued for the harness correction. Confirm that the disposable SQLite FTS5 index reports ready, inspect per-page OCR evidence, and only then score all 32 R01–R32 retrieval questions. Do not mark the V2 benchmark complete until the report and evidence artifact are produced.

### V2 packaged OCR benchmark — first full application result — 30 December 2026

**Run [#517](https://github.com/mhussaincov92/lantern-kb/actions/runs/52717484475) — SUCCESS.** The benchmark-harness correction in [4c06501](https://github.com/mhussaincov92/lantern-kb/commit/4c06501bf9472fa1d2e17d2aa438f6763e467dbd) explicitly enables `retrieval.hybrid` in the disposable benchmark app configuration. The real packaged app then imported the pinned 32-page PDF successfully, built its own SQLite FTS5 index, and completed all 32 retrieval probes.

**Regression/build gates:** Windows Python 3.11 offline suite **512/512**; provider-pairwise matrix **9/9**; native Windows ARM64 one-file build and bundled OCR smoke passed; Windows x64 one-file build, PDF/DOCX ingestion and SQLite restart/backup recovery passed; packaged OCR smoke passed; both official Parkgate PDFs passed; updater safety preserved config, database, backup, source folders, logs and user files. The V2 evidence artifact was uploaded successfully.

**V2 corpus and import integrity:** exact pinned PDF checksum verified; 32 pages; correct routing **32/32** (27 OCR pages, four native/selectable pages, one intentional blank separator); one PDF only in the source folder; one document imported; 27 image assets and occurrences stored; 70 searchable chunks; SQLite lexical index **ready, 70/70 rows**; no source failures or indexing failures. One non-fatal warning remains: pdfplumber layout extraction raised ValueError on native page 22, and the importer fell back to native pypdf extraction.

**Recognition results (RapidOCR, packaged x64 executable):**
- Required markers: **225/239 (94.1%)**.
- Critical near-collision pairs: **36/41 (87.8%)**.
- OCR routing: **32/32 (100%)**.
- Aggregate character error rate (CER): **53.4%**; word error rate (WER): **65.5%**. These full-text metrics are still poor despite the stronger targeted marker/pair scores; do not label the OCR quality as release-ready from marker accuracy alone.
- The worst standout is the dense A3 landscape matrix on page 30: CER **190.4%**, WER **228.9%**, despite six of seven markers and both critical pairs. Other weak layouts include page 11's rotated register (CER 90.5%) and multi-column/scanned content on pages 3–4. These are concrete layout/reading-order targets for the next work.
- One page 22 native-layout adapter warning was recorded. Native fallback preserved text, but the warning should be investigated separately rather than hidden.

**Real application lexical retrieval (SQLite FTS5 BM25; semantic ranking and LLM answer generation are explicitly not measured):**
- Strict answer text plus correct source page in the same top-five candidate set: **20/32 (62.5%)**.
- Expected source page in top five: **32/32 (100%)**.
- Expected source page at rank one: **30/32 (93.75%)**.
- Expected answer text in top five: **22/32 (68.75%)**.
This demonstrates dependable page recall in the lexical candidate set, but only 20/32 strict answer-and-page hits. Inspect chunk boundaries/context and exact-answer ranking before tuning weights; do not present this lexical-only score as end-to-end semantic/chat quality.

**Performance observations (controlled CI environment, not Acer measurements):** x64 packaged executable 151,524,364 bytes; cold start 5.142 s; full one-PDF import/reindex 80.798 s; 27 OCR pages; mean OCR page total approximately 2.53 s (median 2.37 s, maximum 4.80 s). V2 process-tree private usage sample was approximately 2.59 GB and working set approximately 1.77 GB; treat as a measured sample, not a proven peak. The four-page x64 smoke likewise sampled approximately 2.01 GB private usage. Native ARM64 four-page smoke passed, with approximately 2.02 GB process-tree private usage and a 112,008,452-byte executable. Investigate memory sampling/session/thread behaviour before changing defaults; no default changes were made from these runs.

**Evidence:** artifact [LanternKB-OCR-V2-Benchmark](https://github.com/mhussaincov92/lantern-kb/actions/runs/52717484475/artifacts/18226887443), containing `report.json`, `page_scores.csv`, `retrieval_scores.csv`, and the packaged-app log. Retention expires 6 January 2027.

**Next priorities:** (1) inspect and improve page 30 A3 table reading order; (2) improve page 11 rotated-region handling and pages 3–4 multi-column reading order; (3) investigate page 22 pdfplumber ValueError/native fallback; (4) inspect the 12 strict retrieval misses and improve chunk answer locality/ranking while preserving page provenance; (5) measure memory more carefully on another controlled run. Keep the benchmark/evaluator corrections separate from runtime defaults, and do not merge to `main` or release without approval.

### OCR reading-order investigation and first correction — 30 December 2026

The first packaged V2 report and visual inspection of pages 3, 4, 11 and 30 show that the poor full-text CER/WER is not attributable to the pdfplumber native-layout adapter alone. Pages 3–4 are multi-column scans, page 11 has a 90-degree rotated table image, and page 30 is a dense A3 table. The saved OCR text contains many correct phrases and markers, but its sequence often interleaves columns or scrambles row cells. CER/WER are sequence-sensitive, so reading-order defects inflate these scores. There are also real recognition misses (for example, a near-collision identifier on page 30 and a letter/digit distinction on page 3); the OCR model still needs work beyond layout reordering.

The `RapidOcrAdapter` is a thin bridge into `pdf_ocr.py`; it passes OCR results through. The separate pdfplumber native PDF layout adapter raised one `ValueError` on native page 22 and fell back to pypdf. That is a distinct native-page warning, not the cause of the main scanned-page failures.

**First reading-order correction:** commit [a8f51c2](https://github.com/mhussaincov92/lantern-kb/commit/a8f51c2d46062097c8ee0cb904f90684151fe1d6) changes `pdf_ocr.py` to group nearly level OCR boxes into table rows and, when the geometry and text density strongly resemble two/three prose columns, read down each column before moving right. Short dashboard tiles remain row-oriented. Four deterministic tests were added for column order, dense table rows, short tiles, and missing/mismatched boxes. The focused OCR test step passed in Actions run [#518](https://github.com/mhussaincov92/lantern-kb/actions/runs/52743130989); the full offline suite and packaged V2 accuracy run are still pending. No improved CER/WER claim is made until the V2 run finishes.

**Next review:** check the full V2 per-page score changes against run #517, especially pages 3, 4 and 30, and check for regressions on other layouts. Then investigate page 11 orientation separately; do not increase DPI or change RapidOCR models globally until measured evidence shows which pages benefit. Preserve the current V2 run #517 artifact as the comparison baseline. This work remains on the feature branch; no merge or release.

### 2026-12-30 — V2 page-level accuracy review after run #518

**Evidence reviewed:** the complete `LanternKB-OCR-V2-Benchmark` artifacts from Actions runs [#517](https://github.com/mhussaincov92/lantern-kb/actions/runs/52717484475) and [#518](https://github.com/mhussaincov92/lantern-kb/actions/runs/52743130989), including `page_scores.csv` and `report.json`. Run #518 passed the 516-test Windows suite, provider matrix, and packaged x64/ARM64 checks. The full V2 benchmark completed and uploaded successfully.

**Pages 3 and 4 remain reading-order defects, not completed fixes.** The ground truth requires logical column/region order. Both run #517 and #518 still emit body text in a row-interleaved sequence. Page 3 remains at 6/7 required markers and 0/1 critical pairs; the distinction between `06-18` and `06-I8` is not preserved. From #517 to #518, page 3 CER moved from 74.74% to 75.45% (slightly worse), while WER moved from 89.89% to 88.76% (slightly better). Do not describe this page as fixed.

Page 4 headings are in the expected left-to-right order in #518, but the body paragraphs are still interleaved across the three columns instead of being emitted one complete column at a time. Its required markers remain 9/9 and critical pairs 3/3, but CER is 81.72% and WER 100.71%. The small metric change from #517 (81.91% CER; 101.79% WER) does not resolve the structural reading-order requirement. The next OCR investigation should examine OCR text-box geometry/region grouping on pages 3 and 4 and add deterministic regression fixtures before changing the heuristic. Do not introduce page-number-specific rules.

**Page 30 has a meaningful structural improvement.** Run #517 emitted much of the dense A3 register in column-oriented order; #518 emits the rows in the expected sequence, keeping each room record together. CER improved from 190.43% to 187.18% and WER from 228.95% to 227.19%, but the marker `AC-0030` is still recognised as `ADC-030`. The two critical pairs pass (2/2). Keep the row-order correction; investigate the remaining identifier recognition separately rather than changing global DPI/model defaults.

**Decision:** keep the PDF adapter interfaces and native extraction regressions unchanged while the remaining OCR geometry issue is isolated. Preserve run #517 as the comparison baseline and run #518 as the current baseline. Do not claim full multi-column OCR acceptance until pages 3 and 4 meet their logical reading-order requirements and page 30's remaining identifier issue has been assessed.

### 2026-12-30 — OCR column grouping follow-up to V2 pages 3 and 4

**Baseline reviewed:** packaged V2 run [#518](https://github.com/mhussaincov92/lantern-kb/actions/runs/52743130989). The per-page evidence shows page 3 text still interleaved across the article column and sidebar, while page 4 headings are ordered but body paragraphs remain interleaved across three panels. Page 30 is now row-oriented; its remaining `AC-0030` versus `ADC-030` recognition error is separate from ordering.

**Focused hypothesis:** OCR sometimes emits a numbered/bullet marker at a slightly different left coordinate from the indented paragraph belonging to it. The previous column grouping tolerance could split these into separate left-edge groups, preventing a complete column-major order.

**Change under test:** commit [`9c80f81`](https://github.com/mhussaincov92/lantern-kb/commit/9c80f814c5e10dfd0dda1e2099ea9cefcdbc4a61) widens the within-column left-edge tolerance from 1.5 to 2.5 median text-line heights, still bounded well below the expected gap between separate columns. Two new deterministic tests cover three panels with indented bullet markers and two article columns plus a separate sidebar. Existing multi-column, dense-table row-order, short-tile, and malformed-box regressions remain in place.

Commit [`026cb26`](https://github.com/mhussaincov92/lantern-kb/commit/026cb26602ba28f768a05b7628c582d991e8df3d) increments `PDF_OCR_PROFILE_REVISION` from 2 to 3 so previously indexed PDFs are reprocessed under the revised OCR ordering logic. The native PDF layout revision remains 3; no PDF adapter interface or native table extraction code changed.

**Automated evidence so far:** Actions run [#521](https://github.com/mhussaincov92/lantern-kb/actions/runs/52758299090) has passed all 518 Windows offline tests, all 9 provider-pairwise cases, both focused OCR tests and regressions, the packaged OCR smoke, Parkgate native PDF checks, and updater-preservation checks. Native Windows ARM64 build and OCR package smoke passed. The x64 executable build and packaged PDF/DOCX/restart/OCR checks passed. The full 32-page V2 benchmark is the final active step; do not mark this follow-up as successful until its uploaded per-page report confirms whether pages 3 and 4 now meet the reading-order requirement. Page 30 must remain row-oriented and its identifier error must be checked independently.

No global DPI/model changes, no page-number-specific rules, no adapter-interface changes, no merge and no release.

### 2026-12-30 — V2 run #524 geometry diagnosis and detached-fragment refinement

**Run [#524](https://github.com/mhussaincov92/lantern-kb/actions/runs/52761116324)** passed 519/519 Windows tests, 9/9 provider cases, native ARM64 build/OCR smoke, x64 packaged PDF/DOCX/restart tests, packaged OCR smoke, both Parkgate native PDF checks, updater preservation, and the full V2 benchmark. Overall V2 scores remained unchanged from #518/#521: CER 50.2245%, WER 62.3158%, required markers 225/239, critical pairs 36/41, routes 32/32, strict retrieval answer+page top-five 20/32. Thus lowering the median-text gate alone did not improve actual pages 3 or 4.

**The added geometry diagnostics identified the actual rejection condition:**
- Page 3: 43 boxes, four left-edge groups of sizes `17, 13, 12, 1`, median alphanumeric text length 29. There are three substantial groups and one isolated fragment; strict group-count checking rejected column-major order.
- Page 4: 58 boxes, four groups of sizes `22, 17, 18, 1`, median alphanumeric text length 26. Again, three substantial columns plus one singleton caused the rejection.
- Page 30: 196 boxes, 11 groups of sizes `24, 19, 19, 19, 19, 19, 19, 19, 19, 19, 1`, median length 4. This remains an intentionally row-oriented dense table, not a two/three-column prose page.

**Current follow-up under test:** commit [`0e0dd3f`](https://github.com/mhussaincov92/lantern-kb/commit/0e0dd3f4577117af3da27d64e850a8c381ae5fb3) changes the classifier to recognise two or three substantial groups (at least five boxes each) while tolerating at most two detached groups smaller than five boxes. Each detached group is assigned to its nearest substantial column and sorted vertically within that column. Dense layouts with many substantial groups (such as page 30) remain on row-major ordering. The extraction profile is now OCR revision 5 so indexed PDFs are reprocessed.

A deterministic regression, `test_three_columns_tolerate_one_detached_ocr_fragment`, represents three substantial columns plus a detached short marker. Actions run #525/#526 are the validation gates; **do not claim a V2 accuracy improvement until the next packaged 32-page report shows the actual page 3/4 outputs and confirms page 30 stays row-oriented.**

### 2026-12-30 — V2 acceptance of detached-fragment column ordering (run #527)

**Status: packaged V2 accuracy improvement verified.** Actions [#527](https://github.com/mhussaincov92/lantern-kb/actions/runs/52762828688) passed the 520/520 Windows offline suite, 9/9 provider combinations, native Windows ARM64 OCR executable build/smoke, and the x64 packaged PDF/DOCX ingestion/restart, OCR smoke, Parkgate native PDF and updater-preservation gates. The full V2 benchmark and evidence upload also completed successfully.

The count-only geometry diagnostics confirm the intended page classification:
- Page 3: 43 boxes; raw left-edge groups `17, 13, 12, 1`; three substantial groups and one detached singleton; `column_major=True`; final correction `reading_order_columns_3`.
- Page 4: 58 boxes; raw groups `22, 17, 18, 1`; three substantial groups and one detached singleton; `column_major=True`; final correction `reading_order_columns_3`.
- Page 30: 196 boxes; 11 raw groups, ten substantial table-column groups plus one singleton; `column_major=False`. It correctly retains row-major table ordering.

**Per-page accuracy comparison with run #518:**

| Page | #518 CER / WER | #527 CER / WER | #518 markers / critical | #527 markers / critical |
|---|---:|---:|---:|---:|
| 3 | 75.45% / 88.76% | **21.93% / 23.60%** | 6/7 · 0/1 | 6/7 · 0/1 |
| 4 | 81.72% / 100.71% | **17.97% / 19.29%** | 9/9 · 3/3 | 9/9 · 3/3 |
| 30 | 187.18% / 227.19% | 187.18% / 227.19% | 6/7 · 2/2 | 6/7 · 2/2 |

Page 4 now reads each of its three audience panels completely before moving to the next and retains every required marker and critical pair. Page 3 now reads its substantial text regions in column order and its CER/WER improve sharply, but the required `06-I8` marker is still recognised as `06-18`; its one critical pair therefore remains unresolved. Page 30's row-oriented table remains stable, but `AC-0030` is still recognised as `ADC-030`. Treat the two remaining issues as glyph/identifier recognition work, not reading-order defects.

**Overall V2 comparison:** CER improved from 50.22% to **42.47%**; WER from 62.32% to **51.52%**. Required markers remain 225/239, critical pairs 36/41 and routes 32/32. SQLite FTS5 strict answer+page top-five improved from 20/32 to 21/32; expected page top-five remains 32/32. The reported full-corpus reindex time was 40.043 seconds in #527 versus 70.25 seconds in #518; treat this as an observed run-to-run difference, not a claimed concurrency or algorithmic speedup.

**Next OCR work:** preserve this accepted detached-group rule and its geometry diagnostics. Investigate the two remaining confusable identifiers separately, with page-specific deterministic fixtures and no global DPI/model changes or page-number-specific heuristics. No PDF adapter interfaces or native table extraction code were changed; no merge or release has been made.

### 2026-12-30 — hard-stop chunk-rebuild recovery validation

Added \`test_hard_process_exit_during_chunk_rebuild_recovers_previous_generation\`
on \`reliability/hard-stop-reindex-recovery\`. It terminates a child process with
\`os._exit\` after a candidate chunk batch has been committed by the real
chunk-rebuild coordinator. The test verifies SQLite integrity after the
process dies, preserves the previous live chunk generation, confirms startup
removes abandoned staging rows without deleting authoritative chunks, and
successfully rebuilds from canonical text held in SQLite when the source folder
is unavailable.

Actions run [#530](https://github.com/mhussaincov92/lantern-kb/actions/runs/52858283544)
passed 521/521 Windows tests, all 9 provider-pairwise cases, x64 packaged
ingestion/restart/backup/restore/upgrade-preservation checks, native Windows
ARM64 packaged OCR smoke, and the full 32-page V2 benchmark.

**Scope boundary:** this proves hard-stop recovery between committed candidate
batches in the source-mode coordinator. It does not claim that a forced kill
of the frozen executable during the final live-chunk/FTS transaction has
already been exercised. The existing packaged test continues to validate
graceful active-reindex shutdown and restore from a verified backup. Keep the
remaining hard-stop transaction test visible as a separate release-hardening
item. No live Acer data was accessed; no merge or release was made.



### 2026-12-30 — preserve existing retrieval after an interrupted new-document import

The first packaged hard-stop experiment showed that SQLite and the old FTS
rows survived a forced EXE termination, but startup rejected the entire
semantic cache because a newly imported document had canonical text and no
committed chunks. That hid older, valid searchable documents until re-indexing.

The recovery path now distinguishes a completely unindexed new document from
a partial/stale chunk set. When at least one complete active-model chunk set
exists, startup publishes a cache from those committed chunks, logs the deferred
document count, reports \`documents_without_chunks\`, and marks overall health
\`degraded\` until re-index completes. Any document with some but invalid/incomplete
rows remains a hard cache-validation failure. A database with no committed
chunks also remains degraded rather than claiming search is ready.

A new source-mode regression verifies that previous retrieval stays available
during recovery and becomes fully ready after the missing document is indexed.
The packaged hard-stop harness asserts the same behaviour in the actual
Windows EXE: existing FTS/semantic retrieval remains usable after restart,
and /reindex completes the interrupted new document. This change does not
delete source files, documents, or existing chunks.
## 2026-12-31 — 2.0.5 preview release-readiness hardening

- Changed the fresh-install and fallback listener to `127.0.0.1`; trusted-LAN access now requires deliberate configuration. Non-loopback listeners emit a startup security warning, with distinct wording for authenticated and unauthenticated HTTP.
- Removed the developer-specific Ollama chat model from the fresh configuration. `upstream.default_model` is optional; clients must send a model ID when no default is configured. Existing user-selected values remain preserved by configuration migration.
- Added startup warnings whenever PDF OCR or standalone-image OCR is explicitly enabled. Both OCR switches remain disabled by default and the preview continues to describe OCR as experimental.
- Updated the checked-in sample `lantern_kb.json`, README, Windows quick start, release notes and testing coverage to match the safe defaults. The sample configuration now has a regression test.
- Windows run [#542](https://github.com/mhussaincov92/lantern-kb/actions/runs/52868781837) passed 529/529 tests, all 9 provider combinations, x64 and native ARM64 package gates. Run [#543](https://github.com/mhussaincov92/lantern-kb/actions/runs/52869913268) passed 530/530 tests, all 9 provider combinations, x64 and native ARM64 package gates.
- The package gate includes hard-process-stop recovery between committed embedding batches, previous-generation/FTS preservation, SQLite backup/restore, active request shutdown, original-source deletion recovery, Parkgate native PDF tables, updater data preservation, and local OCR smoke tests.
- Remaining before public handoff: final checksum-bearing artifact build, read-only/local Acer connectivity acceptance, and explicit publication approval. OCR accuracy, real Acer embedding throughput, dependency locking and full third-party licence inventory remain separate certification/follow-up items.
### 2026-12-31 — package licence-link correction

- The first checksum-bearing x64/ARM64 preview artifacts were built by run [#544](https://github.com/mhussaincov92/lantern-kb/actions/runs/52871037340), which passed all 12 jobs: 530/530 Python tests, 9/9 provider combinations, both executable package/integration lanes, checksums/build metadata and the full OCR benchmark.
- Final archive inspection found that THIRD_PARTY_NOTICES.md used relative links into `licenses/`, while the build copied only the RapidOCR licence to the archive root. The build now copies the complete `licenses/` directory and fails if one of the four referenced licence files is absent; both architecture upload manifests include that directory.
- A fresh full build must pass after this packaging correction. The dependency-wide licence inventory remains a stable-release certification task; the four explicitly linked PDF/OCR notices are included in the preview archive.
### 2026-12-31 — final archive inspection and upload-manifest fix

- Run [#545](https://github.com/mhussaincov92/lantern-kb/actions/runs/52872353878) passed all jobs: 530/530 Windows tests, 9/9 provider combinations, x64 and native ARM64 packaged gates, and full OCR benchmark. The packaged build now verifies and copies all four licence texts referenced by THIRD_PARTY_NOTICES.md.
- Direct inspection of the actual ARM64 ZIP confirmed the executable SHA-256 matches SHA256SUMS.txt, BUILD_INFO.txt identifies source commit/run/ARM64, and all release guides and licence files are present.
- Direct inspection of the x64 ZIP exposed a workflow upload-manifest omission: the build generated the handoff files but only four files were uploaded. Both architecture artifact uploads now take the complete prepared `dist/` directory (`dist/**`) to prevent further manifest drift. A fresh run must verify both archives end-to-end.


### 2026-12-31 — LAN-first 2.0.5 preview candidate verified (run #559)

### 2026-12-31 — explicit Ollama embedding-model prerequisite

The user acceptance run exposed a first-run documentation/diagnostic gap: the default `nomic-embed-text` embedding model is a separate Ollama model and must be installed by the user; it is not bundled in the portable EXE and is not downloaded automatically. The Windows quick start now puts `ollama pull nomic-embed-text` and `ollama list` before the first LanternKB launch. README and preview release notes explain that the embedding model is independent of the client-selected chat model.

The Acer read-only acceptance probe now checks Ollama's `GET /api/tags` when the health response identifies one of the built-in Ollama embedding adapters. It reports whether the configured model is installed and, when missing, prints the exact user-run `ollama pull <model>` command. It never installs the model, makes only GET requests, and does not forward the LanternKB API key to Ollama. Non-Ollama embedding adapters skip this local Ollama check.

**Final updated preview verification: run [#563](https://github.com/mhussaincov92/lantern-kb/actions/runs/53051666857) passed all 12 jobs on exact source commit `99e771d08e710f55084bab573feb6be4baffd93f`: 535/535 Windows Python 3.11 tests (including all three new Ollama embedding-model probe tests), 9/9 provider-pairwise cases, native Windows ARM64 build/OCR/package checks, and the x64 PyInstaller integration/package checks. The x64 package lane also passed crash-recovery, SQLite WAL/FTS, restart/reindex, PDF/DOCX ingestion, backup/restore, bundled OCR, Parkgate PDF, updater-preservation, V2 OCR benchmark and upload checks. Both package-content gates require the new `ollama pull nomic-embed-text` instruction in the packaged quick-start.

**Downloaded final package identity and integrity (run #563):**
- x64 ZIP artifact `LanternKB-2.0.5-preview-windows-x64` (artifact ID `18365881030`); archive SHA-256 `ccc12af3ff06f1405ca79652be93cab01b7c58e3f872272ad620554380425488`; EXE SHA-256 `b1c8e9842be5e5a6d7dabe008eb165b05a15ba1a48676e835fe5293842b5640b`; PE machine AMD64.
- ARM64 ZIP artifact `LanternKB-2.0.5-preview-windows-arm64` (artifact ID `18365497356`); archive SHA-256 `a9ad21a1009b4ffe58fd60cd987cd877da44c22859e44e6ba280ac0bcd9a5fa9`; EXE SHA-256 `801b4c47d740b5ee8a1064151d61fd286149d04d81414325f7678b44939191c1`; PE machine ARM64.
- Both ZIPs were downloaded and inspected. Their `BUILD_INFO.txt` identifies version 2.0.5, run 53051666857 and this exact source commit. Each embedded EXE hash matches its `SHA256SUMS.txt`; both packaged quick-start and release notes include the embedding-model prerequisite.

**Acer read-only acceptance:** the updated probe reported service readiness and confirmed that `nomic-embed-text` is already installed in the user's Ollama service; no model download or live configuration/database change was required. This is a read-only host probe, not a full content-ingestion or retrieval-quality test.

**Publication status:** these are verified Actions artifacts, not a published GitHub Release. Publish only with these exact run #563 packages and tag the exact tested source commit above. The earlier run #559 artifacts are superseded.



**Automated candidate status: all green.** Push-triggered Actions run [#559](https://github.com/mhussaincov92/lantern-kb/actions/runs/53046984573) completed successfully on source commit `023fbc75389f079b86a940d749e3e27d859270e6` (12/12 jobs): 532/532 Windows Python 3.11 tests, 9/9 provider-pairwise cases, native Windows ARM64 OCR build/package smoke, and x64 PyInstaller package/integration smoke.

The x64 packaged integration log explicitly records PASS for: forcibly stopping the frozen executable between committed embedding batches; SQLite WAL recovery retaining the previous live chunks and FTS index; restart removing only abandoned candidate rows; and `/reindex` recovering the interrupted document from canonical text in SQLite after its source file was deleted. The same job passed packaged PDF/DOCX ingestion, graceful active-request shutdown, backup/restore, active chat-stream shutdown, bundled OCR, both Parkgate PDF fixtures, and updater preservation. The deliberate hard kill also produces a connection-reset diagnostic in the mock embedding server; the subsequent explicit PASS records confirm the intended crash-recovery result.

**Downloaded package identity and integrity:**
- x64 artifact `LanternKB-2.0.5-preview-windows-x64.zip`; archive SHA-256: `a6b0e00f3b6a488629a08d84be9c5ab5953227e97fd84d84a32c3be4d19f62ed`; executable SHA-256: `2b65a991a40ab8678c90eef1f8b6d0844d2b5e516f7ab399ceba6017946543f8`; PE machine: AMD64.
- ARM64 artifact `LanternKB-2.0.5-preview-windows-arm64.zip`; archive SHA-256: `26a228861be2899bc826601709240cf52c8498ff771d68d2416c5f8a7feb493f`; executable SHA-256: `603ceedf4b5c27a7e6e9edd438217a1534706d85c95a610ed0f23ec418089581`; PE machine: ARM64.
- Both archive digests match GitHub's published artifact digests; both embedded executable hashes match their packaged `SHA256SUMS.txt`; both `BUILD_INFO.txt` files identify version 2.0.5, commit `023fbc75389f079b86a940d749e3e27d859270e6`, and run 53046984573. The archives contain all required release guides and four referenced PDF/OCR licence texts.

**V2 synthetic OCR diagnostic:** 32/32 page routes were correct; required markers 225/239; critical pairs 36/41; CER 42.47%; WER 51.52%; expected page top-five 32/32; strict answer-plus-page top-five 21/32. One native PDF layout-adapter warning on page 22 fell back to pypdf. The release notes disclose these OCR limitations; OCR remains disabled by default and experimental. The benchmark does not measure end-to-end semantic ranking or LLM answer quality.

**LAN/security handoff:** fresh installs bind to all IPv4 interfaces on port 8080 without client authentication, so this preview is for a trusted private LAN only; Windows Firewall must be Private-profile-only, and the public internet/guest networks must not be exposed. Existing configurations set to `127.0.0.1` stay loopback-only after an executable replacement. HTTP traffic is unencrypted by default. The original verified #563 preview packages do not contain the follow-up Ollama thinking-off default or 600-second chat timeout. Those changes are tracked separately on `fix/ollama-thinking-timeout` and must pass their own CI/package and Acer acceptance checks before any replacement package is used.

**Not yet published:** the repository Releases page was empty at this verification. The isolated Acer/local-Ollama host acceptance remains outstanding. When approved, create the preview tag/release against exact tested commit `023fbc75389f079b86a940d749e3e27d859270e6`; do not point the tag at a later documentation-only branch tip or substitute artifacts from earlier runs.


## 2027-01-01 — Ollama thinking and chat-timeout follow-up

- Fix branch: `fix/ollama-thinking-timeout`, based on the verified 2.0.5 preview branch.
- The OpenAI-compatible Ollama adapter now defaults to `reasoning_effort: "none"` only when the request omits both reasoning controls. Explicit request-level reasoning remains available.
- The native Ollama adapter now defaults to `think: false`, accepts explicit native `think` values, and maps the common `reasoning_effort` / `reasoning.effort` controls.
- The fresh-install upstream chat read timeout is increased from 180 to 600 seconds. Existing saved values remain preserved and must be changed deliberately by users who want the new timeout.
- Added focused regression coverage for both Ollama adapters, generic-provider isolation, timeout defaults, and preservation of existing configuration.
- Automatic Actions run [#565](https://github.com/mhussaincov92/lantern-kb/actions/runs/53062738282) passed **all 12 jobs** on 1 January 2027. The Windows Python 3.11 suite passed **539/539 tests**, the provider pairwise matrix passed **9/9**, and both the native Windows ARM64 OCR/package smoke and Windows x64 packaged integration/build jobs passed.
- Exact tested source commit: `df860a96e5c817391cc652784c3ea1da129f173a`. Later commit `52e50e7d154542755e81cc429da2a21afd6d0e02` only updates this roadmap record; it does not change the tested code.
- The x64 package integration retained the passing forced-stop/WAL recovery, PDF/DOCX ingestion, SQLite backup/restore, graceful shutdown, bundled OCR, Parkgate PDF and updater data-preservation checks. The native ARM64 package smoke passed.
- CI smoke artifact IDs: x64 `18370656868`; ARM64 `18370068974`; V2 OCR benchmark `18371060948`. These are Actions artifacts, not a published GitHub Release.
- Executable SHA-256 values: x64 `131e92c5c130b0afe1807008fceadc1c57cb3fd958a41e2d94260e0dda87e84f`; ARM64 `e36b22d9ce041e21401b96c27e5b8198e453546b7ceee7ad7aefeff0ef435b7a`.
- **Remaining gate:** run the updated ARM64 executable against the Acer's real Ollama/Qwen setup and verify that ordinary chat arrives without reasoning output, the request timeout is 600 seconds after the existing config is deliberately changed, and retrieval remains correct. Do not replace the existing preview or publish a release until that host acceptance passes.


## 2027-01-01 — authenticated document catalogue and live reindex progress

- Implementation branch: `feature/document-catalogue-reindex-progress`, based on `fix/ollama-thinking-timeout`.
- Exact tested source commit: `befa42ca8745f555c2ddb3f19a4ed967a51aa301`. The later documentation commit `1e444b1c4557e586259626de4a186244c25890c2` records the API description and test map; it does not change the tested application code.
- Added read-only `GET /v1/documents` with bounded pagination and filename search, plus `GET /v1/documents/{document_id}` for source metadata, page spans, structural blocks and safe extraction warning codes. It reads the canonical SQLite store, so its inventory remains available when original source files are missing.
- The catalogue returns basenames and structural metadata only. It never returns absolute paths, extracted document text, content hashes, raw extraction JSON, image BLOBs or warning messages. Per-document source detail is capped at 200 sources. No delete, rename, repair or re-import operation was added; indexed knowledge is not removed when a source disappears.
- Catalogue security is opt-in: `LANTERN_KB_API_KEY` must be configured, then callers must use the existing Bearer-token authentication. Without a configured proxy key, catalogue routes return 404. This is necessary because the preview listener may be reachable over a private LAN without default authentication.
- Added `GET /reindex/status` with current phase, trigger, timestamps and source-root/source/document counters; `/health` exposes the phase and numeric counters too. The status and health responses intentionally omit live source/document names and local paths. Existing `POST /reindex` behaviour is unchanged. Progress state is in memory only; no schema migration was required.
- Added eight focused regression tests in `tests/test_document_catalogue_and_reindex_progress.py`, including a real paused-reindex test on a temporary SQLite database and disposable source file. Added the feature branch to the automatic full CI/provider/package workflow.
- GitHub Actions run [#568](https://github.com/mhussaincov92/lantern-kb/actions/runs/53065019016) completed **successfully, 12/12 jobs**, against the exact source commit above: **547/547 Windows Python 3.11 tests**, **9/9 provider combinations**, native Windows ARM64 package/OCR smoke, Windows x64 packaged integration, and the full 32-page OCR V2 benchmark.
- x64 package integration passed process hard-stop/WAL/FTS recovery, missing-source SQLite recovery, PDF/DOCX import, restart persistence, backup/restore, active request and chat-stream shutdown, bundled OCR, official Parkgate native PDF tables, and updater data preservation. Native ARM64 packaged OCR smoke also passed.
- OCR V2 benchmark: 32/32 page routes; 225/239 required markers; 36/41 critical pairs; CER 42.47%; WER 51.52%; expected page top-five 32/32; strict answer+page top-five 21/32; 70 chunks; reindex 84.097 seconds. The retrieval metric is SQLite FTS5 candidate ranking, not semantic/LLM answer quality. OCR is still experimental and disabled by default.
- CI smoke artifacts: x64 ID `18371387950` (ZIP SHA-256 `02fa617d703b58e51a83a8eb595b802bd8a9276d4561f66bc9a683f8fea6b6be`; EXE SHA-256 `7c5fe637daa620f3e8fed3ea34e7fa11f0165f48c4b0739f98e9a5f1627e5959`); ARM64 ID `18371273339` (ZIP SHA-256 `5b8508c9f8df1cb335701799aeea3cf46e837a5bd07399a880dbe58bd2b8fbfe`; EXE SHA-256 `bb0f3664e4c52679b13b3139ae185900c588448bb3571f35d3c38891cad3fb37`); benchmark ID `18370249359`. These are non-release smoke artifacts; complete release archive verification was skipped for this feature branch.
- **Remaining acceptance:** run the exact candidate on the Acer, verify real local-Ollama chat/retrieval, set up a proxy key and verify the new authenticated catalogue, and confirm status counters during a real reindex. Review the consuming client's accessibility/NVDA presentation. Do not replace the current preview or publish a release until that acceptance and explicit approval. No user database/config/source documents were touched; no PR, merge, tag or release was created.


## 2027-01-01 — local spreadsheet ingestion (XLSX and ODS)

- Implementation branch: `feature/spreadsheet-ingestion`, based on `feature/document-catalogue-reindex-progress`.
- Exact tested source commit: `989461102845ea4008c9e3d813756a219f999b2b`. The subsequent documentation commit records support boundaries and CI evidence; it does not alter application code.
- Added standard-library-only XLSX and ODS readers. They preserve workbook/worksheet order, cell positions and blanks, formula text with saved cached values, dates, merged-cell metadata and hidden-sheet warnings. No header-row guessing, formula calculation or macro execution.
- External workbook relationships are ignored. Legacy `.xls` and macro-enabled `.xlsm` are deliberately unsupported. ZIP/XML input has bounded member count, size, compression ratio, workbook dimensions and cell count; duplicate member names, unsafe archive paths, encrypted members, DTD/entity declarations and invalid archives are rejected.
- Parser identity/version/settings are included only in XLSX/ODS extraction fingerprints, so parser updates do not cause unrelated formats to be re-extracted. No new runtime dependency and no database schema migration.
- Added 14 focused parser/import tests and extended the x64 packaged ingestion smoke to import XLSX/ODS, verify formulas/cached results and sheet metadata in SQLite, delete source files and confirm the nine-document corpus and structural metadata survive executable restart.
- GitHub Actions run [#569](https://github.com/mhussaincov92/lantern-kb/actions/runs/53067096432) completed successfully: **12/12 jobs**, **561/561 Windows Python 3.11 tests**, **9/9 provider combinations**, native ARM64 executable/OCR smoke, and x64 packaged integration including spreadsheet ingestion and restart retention.
- The 32-page synthetic V2 OCR benchmark remained consistent: page routes 32/32, markers 225/239, critical pairs 36/41, CER 42.47%, WER 51.52%, expected-page top-five 32/32, strict answer+page top-five 21/32; reindex 85.713 seconds. The retrieval metric is FTS5 candidate ranking only, not semantic/LLM answer quality.
- Smoke artifacts: x64 ID `18372611405` (ZIP SHA-256 `e59f15f23156c7131cefd0b29a763cf6603129c380ff5ef98e7608278569a12f`; EXE SHA-256 `13e559cf41a68f28cf85e55e3da98a9f1341b0e07b341123a6e4bb73fc407253`); ARM64 ID `18371793063` (ZIP SHA-256 `221201dd11e2c370fcd837fcaa80772252cd149ffbdcad65fdf1df16455911fc`; EXE SHA-256 `2af61ade7e21b207a1be5e07194ca8657848ab8650c767012895f596d0e41cd9`); benchmark ID `18372391838` (ZIP SHA-256 `71606181487166b50057f4dccd7dcb06fce8723f2b7db148971469a7b453608b`). These are CI smoke artifacts, not a public preview or release.
- **Remaining acceptance:** test representative real XLSX/ODS files (including LibreOffice exports and non-English/large workbook edge cases) and run Acer local-host/Ollama plus NVDA consumer acceptance. No user files, database or Acer installation were changed. No merge, PR, tag or release was created.
