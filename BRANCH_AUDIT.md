# Repository branch and unfinished-work audit

**Audit date:** 26 December 2026  
**Active implementation base:** `feature/hybrid-retrieval` at `a66f4bb17f34b63d1eb7b56a18d9157b5e09dbaf`

This is a point-in-time branch audit, not a direction to merge or delete branches. Re-run comparisons before acting on any branch.

## Summary

The current hybrid-retrieval branch is the most complete working line inspected for the ingestion roadmap. It is 190 commits ahead of `main` and has no corresponding integration PR to `main` at the time of this audit. It contains the automatic-corpus-maintenance work as an ancestor, as well as the current hybrid retrieval implementation and the later runtime, safety, and package-test work.

Do not merge old branches wholesale just because they still exist. Most are historical steps or ancestors of the hybrid branch. Inspect the individual requirement and current source before deciding whether anything needs to be recovered.

## Branches whose work is already represented in the active hybrid line

- `feature/automatic-corpus-maintenance` is an ancestor of `feature/hybrid-retrieval`; the hybrid head is 21 commits ahead of it. Its multi-folder scanner, automatic scanning, guarded SQLite maintenance, configuration handling, and updater work are already carried forward.
- The inspected memory/resource, import-boundary, PDF/DOCX safety, cache validation, HTTP response, logging-redaction, and retrieval-excerpt fix branches are ancestors of the hybrid line. They are not outstanding code changes merely because their branch names remain.
- The older `job1-cache-refactor`, `job2-http-lifecycle`, and `feature/transparent-proxy-api` histories diverge from the current line. They are historical development paths, not safe merge bases. The current hybrid branch contains later combined application work; recover a specific missing requirement with a focused test rather than merging these histories.

## Items that need a deliberate follow-up decision

### 1. Embedding-provider abstraction — parked, not integrated

Branch: `feature/embedding-provider-abstraction`

The branch has four commits not contained in the hybrid branch. It adds an `EmbeddingProvider` protocol, an Ollama adapter, a shared provider-selection boundary, and offline provider-injection tests. The active hybrid source still calls the Ollama embedding implementation directly and does not contain that abstraction.

This is a real parked code feature, not proof that another embedding provider is supported. The inspected branch contains the Ollama implementation and test doubles; it does not establish a complete configured alternate-provider product path. Keep it separate from table-aware ingestion. Revisit only when another embedding backend is an agreed requirement, and first review storage identity, model-switch/backfill, dimension validation, cache generation, and upgrade compatibility.

### 2. Bounded model-catalogue response tests — targeted test follow-up

Branch: `fix/bound-model-catalogue-response`

The active hybrid source already has a 4 MiB model-catalogue response bound and a bounded streaming JSON reader. The other branch adds focused follow-up commits and tests, including a test that rejects an oversized declared response before reading its body and verifies the previous model catalogue remains available. That exact regression test is absent from the active hybrid test file.

Do not cherry-pick the branch wholesale. Port the missing test(s) after reviewing the branch diff and verify whether any header-forwarding changes are already present in the active source. This is a small HTTP hardening/test task, not part of the ingestion roadmap.

### 3. Dependency lockfile — review for reproducible CI

Branch: `fix/reindex-cache-readiness`

This branch has one commit not present in the hybrid branch: it adds `uv.lock`. The current workflow runs `uv sync` without a committed lockfile, so dependency resolution can change as package releases appear.

Review the lockfile against the current `pyproject.toml`, supported Python versions, and Windows x64/ARM64 wheels before adopting it. Do not copy a stale lockfile blindly. Once refreshed and verified, consider requiring locked installs in CI for repeatable builds.

### 4. Hybrid retrieval plan documentation

Branch: `fix/warn-open-network-listener`

The only unique change identified against the hybrid line is an update to `HYBRID_RETRIEVAL_IMPLEMENTATION_PLAN.md`. Review for useful rollout/evaluation notes if that historical plan remains maintained. It is not a missing runtime feature.

## Open pull requests and integration state

- Draft PR #2, `docs: define ingestion quality and portability roadmap`, targets `feature/hybrid-retrieval`. It remains unmerged. It carries `ROADMAP.md` and `AGENTS.md` plus README links.
- Draft PR #1, `Draft: Harden LanternKB startup and database ownership`, targets `main` from the older `fix/reindex-cache-readiness` branch. Its code lineage is superseded by the later active hybrid line; the lockfile is the one small item identified for review. Do not merge the old PR as a shortcut for integrating current work.
- The active hybrid branch itself has no open PR to `main` in this snapshot. Decide on an integration/release strategy separately; this ingestion branch must not merge anything.

## CI findings

The existing workflow has a useful foundation:
- Windows Python 3.11 offline regression suite;
- Windows one-file PyInstaller build;
- packaged PDF/DOCX ingestion and SQLite restart/recovery tests;
- executable updater preservation smoke test;
- uploaded executable smoke artifact.

Two workflow filters needed adjustment for this work:
- pull-request testing only targeted `main`, so a PR whose base is `feature/hybrid-retrieval` would not run automatically;
- the package job's branch condition did not include a dedicated `feature/table-aware-ingestion` push.

This branch updates those filters. The Python suite will run on push to this `feature/**` branch; the package job will also run here. A PR targeting `feature/hybrid-retrieval` will run both jobs.

## Safety and status

No old branch has been deleted, force-updated, or merged. No live SQLite database or source folder was accessed. No production source code or runtime behaviour was changed by this audit baseline.
