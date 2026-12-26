# Phase 0 ingestion baseline

**Snapshot:** 26 December 2026  
**Branch:** `feature/table-aware-ingestion`  
**Base:** `feature/hybrid-retrieval` at `a66f4bb17f34b63d1eb7b56a18d9157b5e09dbaf`

This note records observable pre-change behaviour before structured extraction or table-aware parsing is implemented. It is intentionally separate from the runtime `docs/` folder, which is also a configured document-ingestion location.

## Test command

```powershell
uv run python -m unittest tests.test_ingestion_baseline_characterization -v
```

The fixtures are generated in a temporary directory at test time. They do not use the live Acer document folders, database, Ollama server, or network.

## Current behaviour captured

| Format | Characterized behaviour | Gap for the later implementation |
|---|---|---|
| DOCX | Paragraphs are emitted before all tables, even where a table appears between paragraphs in the source. | Preserve actual document reading order. |
| DOCX | Empty table cells are filtered out before joining cell text. | Preserve cell positions, including blanks, so values cannot shift columns. |
| HTML | Table headers and values are flattened into a whitespace-separated text sequence. | Preserve table boundaries, real headers, row/cell positions and caption/section context. |
| CSV | CSV quoting is parsed, but cells are flattened with the same comma separator. | Preserve row and column identity; quoted commas/newlines must not become ambiguous. |
| Markdown | Markdown is returned as raw source text. | Recognize pipe tables without mistaking code blocks or ordinary pipe characters for tables. |
| PDF | Native selectable text is extracted through pypdf. | Keep this path working when native PDF table extraction is later added; OCR is not part of this phase. |

These are characterization tests: they assert the current limitations so they are visible and reproducible. They are not approval to preserve those limitations. When the relevant parser is improved, replace the negative assertion with a positive contract test and retain coverage for the original failure mode.

## Phase 0 exit evidence

- [x] Deterministic local fixtures reproduce the main DOCX/HTML/CSV/Markdown gaps.
- [x] Native-text PDF extraction has a regression fixture.
- [x] Tests are isolated in temporary folders and require no database, Ollama, OCR engine, or network.
- [ ] Full repository regression suite passes on GitHub Actions Windows.
- [ ] Windows one-file executable package smoke passes on this branch.
- [ ] Record actual runner architecture, executable size, and package smoke result after CI completes.

## Next implementation step

After this baseline is green, begin Phase 1 with a small internal extraction-result model and deterministic serializer. Do not add OCR dependencies, alter the SQLite schema, or change cache/chunk semantics in the baseline task.

A later phase must add positive expected-output tests for row/header meaning, preserved reading order, blank cells, canonical-text offsets, and self-contained row context.
