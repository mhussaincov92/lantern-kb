# Instructions for coding agents and future iterations

Before changing this repository, read this file and the current [README](README.md). For ingestion, tables, PDF, OCR, chunking, or portability work, read the complete [ROADMAP.md](ROADMAP.md) before proposing or editing code.

The roadmap is the agreed direction. It is not proof that planned features are implemented. Verify the current branch, commit, source code, tests, configuration, and packaging workflow before relying on any status written in historical planning documents.

## Project boundaries

- This repository is Lantern-KB, the local knowledge-base/proxy project. Do not confuse it with the separate Lantern Android application.
- Keep the current proxy/Ollama architecture and Lantern-compatible API intact unless the user explicitly approves a separate architectural change.
- SQLite is the one authoritative knowledge store. Do not introduce another database as a shortcut for extraction or OCR metadata.
- The in-memory semantic cache and lexical indexes are derived data. Preserve complete validation and atomic publication.
- Keep Ollama direct access on its existing endpoint and the LanternKB proxy on its configured endpoint.

## Data-preservation rules

- Never delete imported documents, historical content, source mappings, chunks, or embeddings because a source file/folder is missing, moved, disconnected, unreadable, or deleted.
- Never reset, truncate, replace, or experiment against the user's live Acer SQLite database.
- All automated tests and development experiments must use disposable temporary databases and test source folders.
- Extraction must be read-only: do not modify, rename, move, or delete the user's original source documents.
- A failed parser, OCR engine, reindex, chunk rebuild, embedding operation, or cache build must not destroy the previously imported knowledge or replace the last valid cache.
- Use additive, idempotent SQLite migrations. Preserve old data and test upgrades from a disposable copy of the old schema.
- Keep source-specific provenance distinct from deduplicated canonical document content where more than one source can map to the same document.

## Ingestion and retrieval rules

- Follow the exact eight-priority delivery order in ROADMAP.md Section 2.1. These names and their order are mandatory; the nine-step executive plan and ten-phase technical plan are supporting engineering guidance and must not override, rename, reorder, regroup, or redefine the eight priorities:
  1. Fix packaged hybrid retrieval test — COMPLETE on `feature/native-pipeline-adapters`.
  2. Finish structured extraction — COMPLETE on `feature/native-pipeline-adapters`.
  3. SQLite structural metadata — COMPLETE on `feature/native-pipeline-adapters`.
  4. Row-aware chunking — COMPLETE on `feature/native-pipeline-adapters` at `c057d4364940d16970ce8d46efe523e83f091396`; Windows run #454 passed 430 offline tests, all 9 provider-pairwise cases, and the packaged build/ingestion/restart/updater checks.
  5. Native PDF tables — IN PROGRESS at `b9a493a575607edc105de5bca65e8559dca44a0d` on `feature/native-pipeline-adapters`; the replaceable `pdfplumber` native-layout adapter, `pypdf_legacy` fallback, PDF-only profile selection, independent OCR registry/bridge, shared OCR duplicate suppression, ruled three-column fixtures and packaged smoke assertions are committed. Focused/full test and Windows package evidence for this implementation is pending; multi-page table continuity remains outstanding.
  6. OCR feasibility — NOT STARTED as a numbered priority; native-layout library licensing/packaging was evaluated as part of Priority 5.
  7. Local OCR — NOT STARTED on this branch; the independent OCR adapter registry and lazy RapidOCR bridge are plumbing only. No OCR engine/model is bundled or active here.
  8. Release certification.
- Do not jump straight to OCR or rewrite all parsers in one large change.
- Table extraction must preserve original reading order, row and column positions, empty cells, real headers, table captions, and section context. Never invent a source header or silently shift values left by dropping blank cells.
- A retrieved table row must carry enough context to be understood when retrieved by itself.
- Keep the canonical searchable text in the existing documents.extracted_text model. Chunk offsets must point into that exact text; do not introduce duplicated canonical chunk-text storage. Row-aware table context lives in chunks.chunk_context and is outside start_offset/end_offset. The same context-plus-canonical-slice passage must be used by both semantic embeddings and FTS keyword indexing. FTS index builds must validate the combined passage length separately from canonical offsets; incremental FTS updates must integrity-check before commit.
- Use chunks.chunk_layout_version to identify the logical chunk representation. Increment ROW_AWARE_CHUNK_LAYOUT_VERSION whenever row grouping or repeated table-context rules change. Do not silently reinterpret old chunk rows.
- Persist generic ordered blocks and source-specific extraction provenance in the existing SQLite database so structure remains available after restart and source-file deletion. Keep per-source structure distinct even when source files share one deduplicated canonical document.
- The current Priority 3 schema is SQLite user_version 3, with `source_extractions` and `source_blocks`; preserve additive/idempotent migration behaviour and never erase existing documents, chunks, embeddings, or image records during an upgrade.
- Any output-affecting parser or serializer change not already captured by dependency/configuration versions must be represented in the extraction profile. The fingerprint is source-extension-aware: PDF layout adapter ID/version, PDF layout-profile revision and OCR selection/settings belong only to `.pdf` sources, so PDF changes do not reprocess DOCX/HTML/CSV/Markdown/text. Increment the PDF-specific profile revision when PDF pipeline code changes; increment `EXTRACTION_PROFILE_REVISION` only for shared or non-PDF extraction changes. Automatic scanning must not skip an unchanged size/mtime source when its recorded profile differs.
- Keep canonical block offsets aligned with the existing `documents.extracted_text`. Priority 3 did not alter character-window chunking; row-aware chunking belongs only to Priority 4.
- Do not confuse a source-file profile change with permission to discard previous document versions.
- Chunk layout changes must be versioned and validated. Re-embed affected passages, rebuild derived indexes, and prune old chunk rows only after the complete replacement set passes validation. Keep candidate chunks and embeddings in chunk_rebuild_staging until every row, offset, context, layout version and vector is validated; then replace live chunk rows and matching FTS entries in one SQLite transaction. A failed candidate or FTS update must roll back without deleting the old rows.
- Keep semantic and lexical retrieval aligned to the same logical chunk spans. Preserve current feature flags/defaults until evaluation justifies a separate rollout decision.
- The PDF pipeline has two independent adapter registries in `pdf_adapters/`: native layout/table extraction and OCR. The default layout adapter is `pdfplumber`; `pypdf_legacy` preserves the previous aligned-row heuristic. The lazy `rapidocr` bridge targets the separately developed `pdf_ocr.PdfOcrSession` contract but does not import or bundle an OCR runtime while OCR is disabled.
- pdfplumber's `extract_text_lines(return_chars=True)` omits spaces from its character arrays even though the accompanying line text includes them. When filtering table-region characters, preserve word separators by aligning line text with the character sequence (with a geometry-based fallback); do not concatenate raw glyphs directly. Keep a regression test for uncollapsed native prose around a detected table.
- Keep OCR duplicate suppression in the shared PDF pipeline. OCR adapters return recognised text; the shared Unicode-aware deduplicator compares it with native page text before creating page-provenanced OCR blocks. Do not let a future OCR implementation serialise complete native passages a second time.
- Preserve the pypdf fallback when the layout adapter cannot open a PDF, fails on a page, or cannot be reconciled with native page coordinates. Never drop page text because table detection failed. The current adapter handles page-local tables; multi-page table continuation remains a separate acceptance gap.
- Native PDF text/table extraction comes before OCR. OCR should be selective, local, bounded, provenance-aware, and explicit about failures/uncertainty.
- Never fetch remote page images or send user documents/text to a cloud OCR service.

## Windows executable and portability are product requirements

The Windows one-file LanternKB.exe is a required deliverable for releasable changes. Do not describe it as an optional afterthought.

- A feature is not complete for Windows until it works in the packaged executable, not only in source-mode Python tests.
- Do not require end users to install Python, uv, Tesseract, Ghostscript, a PDF renderer, or developer-only tools separately for functionality advertised in the standard executable.
- Bundle required binaries, DLLs, trained language data, hooks, and other runtime resources through the packaging configuration.
- Test the executable from paths containing spaces and non-ASCII characters.
- Keep persistent JSON configuration, SQLite databases, backups, logs, and source folders outside the PyInstaller temporary extraction directory.
- Preserve independent configuration/database/source paths and current path-resolution behaviour.
- Verify every supported Windows architecture. An x64 build does not by itself prove native ARM64 support. The user's Snapdragon Windows machine is an important ARM64 acceptance target; state limitations truthfully.
- For additional operating systems or architectures, build and test separate artifacts. Never claim one Windows EXE is cross-platform.
- Evaluate exact licences for Python packages, native binaries, transitive libraries, language data, and fonts before bundling them. Do not add a dependency with incompatible distribution obligations without an explicit decision.
- Measure package size, startup time, extraction/OCR time, peak memory, and temporary disk usage when adding native components.

The executable updater must remain conservative and preserve the active configuration, SQLite database and sidecars, database backups, source files/folders, logs, and other user data. New bundled resources must not weaken updater protections.

## Test and review rules

- Run the relevant existing offline tests plus focused new tests. Use the repository's documented unittest command unless the current project has deliberately changed it.
- Keep core unit tests deterministic and network-free. Use an OCR adapter/mock for timeout/error/disabled/language cases; separately test the actual bundled OCR engine in package integration.
- Add fixture assertions for structure, exact row/cell position, block order, canonical text, offsets, and warnings. “Some text was extracted” is not an adequate table test.
- Test source-profile reprocessing when bytes, size, and modification time are unchanged.
- Test missing sources, failed extraction, restart, old-schema migration, backup/restore, cache rollback, and executable update preservation.
- Test the Windows one-file executable when changing ingestion/runtime dependencies. Report source-mode test results separately from packaged-executable results.
- Never claim ARM64, offline OCR, or portable deployment without an actual test on the claimed target/runtime.
- Record meaningful evidence: commit SHA, exact test command, result, workflow run/artifact, architecture, and known limitations.
- Keep changes small and reviewable. Prefer one phase and one primary concern per branch/PR.
- Do not merge pull requests, publish releases, replace the user's live executable, or perform write-capable live Acer acceptance without explicit user approval.
- Do not commit or push unrelated work or another iteration's changes. Inspect the branch and working tree first.
- If a test or package fails, fix or report the failure honestly; do not weaken tests merely to obtain a green run.

## GitHub Actions runner-allocation diagnosis

- A workflow job marked `failure` is not necessarily a failed test. Before treating it as a code defect, inspect the attempt-specific job metadata, runner ID/name, step list and downloadable logs.
- Historical runner-allocation failures during Priority 4 affected runs #425, #437, #438, #440, #441, #442, #444, #445, #447 and #448. The issue was subsequently cleared: Windows run [#454](https://github.com/mhussaincov92/lantern-kb/actions/runs/52245552049) allocated runners and passed the complete 430-test offline suite, all 9 provider combinations and the Windows packaged checks.
- The known-good comparison is [run #405](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218), where the same workflow runner labels and setup structure allocated real runners and executed all steps. The only relevant workflow change since then is the added Priority 4 focused-test step, which is reached after runner allocation. Do not edit Python code or weaken tests to address a failure that occurs before steps.
- Check the public [GitHub Status](https://www.githubstatus.com/) page for a relevant incident. A green global status does not rule out an account-specific or isolated runner problem.
- Before another retry, the repository owner should inspect account **Settings → Billing & licensing → Usage** for Actions minutes/spending limits and repository **Settings → Actions → General** for Actions/hosted-runner policy restrictions. A minimal no-checkout `echo` diagnostic using each required hosted label (`ubuntu-latest` and `windows-latest`) can distinguish a general hosted-runner startup problem from this project's workflow.
- Do not perform repeated blind retries. Make one controlled retry only after recording the attempt metadata and checking for a plausible transient recovery. If the control jobs still have runner ID zero, empty steps and no logs, retain the run/job IDs, labels and UTC times and escalate to GitHub Support for internal runner-scheduler diagnostics. The connected GitHub interface may not expose billing, account policy, repository Actions settings or the internal reason a runner was not assigned; state that limitation rather than guessing.

## Documentation and handover

- The root-level ROADMAP.md is the canonical future plan for structured extraction, table handling, PDF tables, OCR, portability, and the ordered eight-priority delivery tracker.
- Keep implementation status factual. Update the roadmap progress ledger only when the corresponding code and evidence exist.
- ROADMAP.md is the ongoing project record, not a one-time planning note. Every future implementation, bug fix, documentation milestone, test result, CI result, package result, and completed task must be recorded there in a dated entry or progress-ledger update.
- Each implementation record must identify the branch and commit, what changed, the exact focused/full test command and result, test count where available, the CI workflow/run URL, packaged-executable results, and any limitations or unverified targets. Record failures as well as passes; never hide a failed stage behind a later green run.
- Historical plan documents may contain old status snapshots. Prefer current code, tests, README, and dated evidence over stale headings.
- The repository's docs/ directory is also a configurable runtime ingestion source. **Do not place engineering plans, agent instructions, test fixtures, or project documentation in docs/** unless the user explicitly wants those files indexed as knowledge. Keep repository engineering documentation at the root or in a clearly separate developer-only folder.
- When changing a contract, update the roadmap/README and relevant tests so the next iteration does not need to infer intent from code.
- When handing work to another iteration, state the exact branch and base commit, files changed, tests run, results, pending risks, and the single next task.
- Do not mark a roadmap priority complete because a module or test file exists. Completion requires implementation evidence and the relevant tests/package gates specified by ROADMAP.md.
- Adapter modularity is a completed supporting engineering milestone, separate from the numbered eight-priority checklist. It was delivered only on `feature/native-pipeline-adapters`, implementation commit `2ae145699e6aa8dbf68d3390f11d82aa641e7637`; GitHub Actions run [#384](https://github.com/mhussaincov92/lantern-kb/actions/runs/52003788260) passed 385 Windows tests, all 9 pairwise provider jobs, the Windows executable build, packaged ingestion/restart recovery, and safe-update preservation. Stage 6 (`cc88a59c444a3bd964d6d044c16cfb2e14e52cb3`) also contains the fix that completes Priority 1, **Fix packaged hybrid retrieval test**. Adapter modularity itself is not Priority 1. This work is not merged into `main` and is not released.
- Priority 2, **Finish structured extraction**, is complete on `feature/native-pipeline-adapters` at commit `b5ff42e843bb39585244597e4651602c8cd7518b`. The common in-memory result/block contract, source identity/SHA-256 and contract versions, available page/section/location metadata, typed warnings, DOCX nested/merged tables, HTML/CSV/Markdown/PDF acceptance tests, and canonical offset-preservation tests passed 401 Windows Python 3.11 tests, all 9 provider jobs, and the packaged Windows executable gates in GitHub Actions run [#389](https://github.com/mhussaincov92/lantern-kb/actions/runs/52020812868). The initial DOCX failure (run #385) and later Windows path-test failure (run #388), plus their fixes, are documented in ROADMAP.md Section 19. Generic persistent block metadata, database migrations, and durable extraction-profile fingerprints remain Priority 3; row-aware chunking remains Priority 4.
- Priority 3, **SQLite structural metadata**, is complete on `feature/native-pipeline-adapters` at final implementation/verification commit `7d6554000adcf86a889363a8bf4cf1d8b7e09130`. SQLite schema version 3, source-specific ordered block metadata, source SHA-256/profile fingerprints, restart/source-deletion persistence, and profile-aware reprocessing passed 408 Windows Python 3.11 tests, all 9 provider jobs, and the Windows one-file executable/package smoke gates in GitHub Actions run [#405](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218). The new focused structural suite passed 7/7, and the seven focused test groups totalled 86/86. The uploaded [LanternKB-windows-smoke-build artifact](https://github.com/mhussaincov92/lantern-kb/actions/runs/52024861218/artifacts/17941712265) is CI evidence, not a release. All development tests used disposable data; the live Acer database was not accessed. Native ARM64 and host-specific Acer acceptance remain unverified. No merge to `main` or release was made.
- Priority 4, **Row-aware chunking**, is in progress on `feature/native-pipeline-adapters`, latest code commit `b9be85b05aeff88a7d0c9ee6d1119ebac27dbaea`. The planner uses Priority 3 source blocks; canonical offsets remain contiguous; table context is stored separately and shared by semantic/keyword retrieval; complete rows remain whole; merged values and multiple source contexts are retained; and full chunk replacements are staged before atomic chunk/FTS swap. The focused suite now contains 12 tests, and the packaged fixture contains a source-marked 24-row DOCX table. Required CI has not executed: runs #425, #437, #438, #440, #442, #445 and #448 ended without runner/step/log data. A manual rerun of the Windows job in #448 also failed before steps. These are not passing tests and not assertion results. Do not mark Priority 4 complete until the focused suite, full Windows regression, all provider jobs and packaged executable gates pass.
- Priority 5, **Native PDF tables**, has NOT been started and is outside the present authorisation. Do not begin Priority 5, OCR feasibility, local OCR, merge to `main`, or release work without the user's next explicit instruction.
