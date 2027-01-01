# LanternKB 2.0.5 — first public preview

**Status:** updated first public Windows preview candidate. Run [#563](https://github.com/mhussaincov92/lantern-kb/actions/runs/53051666857) passed all 12 CI/package jobs on 31 December 2026, and the x64 and native ARM64 artifacts were downloaded and checksum-verified. The bundled quick-start explains the user-installed `nomic-embed-text` prerequisite. This remains a preview, not a stable or security-certified release; the Actions artifacts are not yet a published GitHub Release.

LanternKB is a local-first, OpenAI-compatible proxy that imports documents into its own SQLite knowledge store and adds retrieved context to ordinary chat-completion requests. It is designed to work with existing OpenAI-compatible clients; a Lantern-specific client or protocol is not required.

## Included in this preview

- A persistent SQLite knowledge store for extracted text, document structure, chunks, embeddings, source provenance, and supported original image assets.
- Structured ingestion for text, Markdown, log, PDF, DOCX, CSV, JSON, HTML, and EPUB documents.
- Native PDF text and ruled-table extraction, preserving row and cell positions and page provenance.
- Row-aware chunking and staged chunk replacement, with the previous searchable generation retained until a complete replacement is validated.
- Modular chat-provider and embedding-provider adapters.
- No personal or preselected chat model is assumed in a fresh configuration; clients select a model or the user may configure an optional default.
- An OpenAI-compatible /v1/models and /v1/chat/completions API.
- Optional hybrid lexical retrieval (SQLite FTS5) alongside semantic retrieval; hybrid retrieval is not enabled in the default configuration.
- A Windows one-file executable for x64 and a separate native ARM64 build. The preview is portable; it does not include an installer.
- Ollama chat thinking is disabled by default for ordinary requests, with explicit per-request opt-in.
- The default upstream chat read timeout is 600 seconds (10 minutes).

## Chat reasoning and timeout behaviour

The `ollama` OpenAI-compatible adapter supplies `reasoning_effort: "none"` only when the client has not supplied `reasoning_effort` or `reasoning`. Clients may explicitly request a supported reasoning level per request. The `ollama_native` adapter defaults to `think: false`, while preserving explicit native `think` controls and mapping the common `reasoning_effort` fields. Generic OpenAI-compatible providers are not given Ollama-specific defaults.

The upstream chat read timeout defaults to 600 seconds. Configure `timeouts.chat_read_seconds` in `lantern_kb.json` or override it with `OLLAMA_READ_TIMEOUT`. Existing configurations are preserved: an installation with a saved value of 180 seconds remains at 180 until the user changes it to 600.

### Validation record — 1 January 2027

Actions run [#565](https://github.com/mhussaincov92/lantern-kb/actions/runs/53062738282) passed all 12 jobs for this follow-up: 539/539 Windows Python 3.11 tests, 9/9 provider combinations, native Windows ARM64 OCR/package smoke, and Windows x64 packaged integration/build checks. Tested code commit: `df860a96e5c817391cc652784c3ea1da129f173a`.

The x64 and ARM64 executables passed their hosted package checks. Their SHA-256 values are recorded in the project roadmap. The generated files are CI smoke artifacts, not a published release. A fresh Acer/local-Ollama acceptance test remains required before replacing the earlier preview executable or publishing a release.

## Development-branch addition — authenticated document catalogue and reindex progress

The separate `feature/document-catalogue-reindex-progress` branch adds a read-only SQLite-backed document catalogue (`GET /v1/documents` and `GET /v1/documents/{document_id}`) and live reindex counters (`GET /reindex/status`). The catalogue exposes filenames and structural metadata only to clients that configure and present `LANTERN_KB_API_KEY`; it is closed with 404 when no proxy key is configured. The status endpoint reports phase and numeric counters only, never active filenames or local paths. The feature has no delete/rename API and does not alter the source-preservation rule.

**Validation — GitHub Actions run [#568](https://github.com/mhussaincov92/lantern-kb/actions/runs/53065019016), 1 January 2027:** all **12/12 jobs passed** on exact tested source commit `befa42ca8745f555c2ddb3f19a4ed967a51aa301`. The Windows Python 3.11 suite passed **547/547 tests**, the provider pairwise matrix passed **9/9**, and the native Windows ARM64 executable/OCR smoke and Windows x64 packaged integration jobs passed. The eight new catalogue/progress tests cover pagination and search bounds, source metadata, missing documents, text/path/hash redaction, unauthenticated closure, Bearer authentication, and live progress during a paused reindex.

The x64 packaged checks also passed forced-stop/WAL/FTS recovery, recovery of indexed knowledge after source-file deletion, PDF/DOCX ingestion, backup/restore, active-request shutdown, bundled OCR, the official Parkgate native PDF tables, and updater preservation of configuration, database, backups, source folders, logs and user files. The ARM64 package built natively and passed its bundled OCR smoke.

The 32-page OCR V2 regression benchmark remained consistent with the previous baseline: page routes **32/32**, required markers **225/239**, critical pairs **36/41**, character error rate **42.47%**, word error rate **51.52%**, expected-page top-five **32/32**, strict answer-and-page top-five **21/32**, 70 chunks, and 84.097 seconds reported reindex time. The benchmark measures SQLite FTS5 candidate ranking; it does not measure semantic ranking or LLM answer quality. OCR remains experimental and disabled by default.

CI smoke artifacts (not public release archives): x64 artifact ID `18371387950`, ZIP digest `02fa617d703b58e51a83a8eb595b802bd8a9276d4561f66bc9a683f8fea6b6be`, executable SHA-256 `7c5fe637daa620f3e8fed3ea34e7fa11f0165f48c4b0739f98e9a5f1627e5959`; ARM64 artifact ID `18371273339`, ZIP digest `5b8508c9f8df1cb335701799aeea3cf46e837a5bd07399a880dbe58bd2b8fbfe`, executable SHA-256 `bb0f3664e4c52679b13b3139ae185900c588448bb3571f35d3c38891cad3fb37`; OCR benchmark artifact ID `18370249359`, digest `1a3a9c1b51da4d64e31950deee2b901d63e605183ff84c0d7ceea16654f29983`. These artifacts are short-retention smoke outputs, not an updated 2.0.5 preview release. The separate complete-release-content check was skipped on this feature branch.

**Still required before any replacement release:** perform read-only acceptance on the Acer against its real local Ollama setup, configure an API key and verify authenticated catalogue access, verify that progress counters update during a real reindex, and review client/NVDA-facing presentation. No Acer installation, user configuration, document source, or live SQLite database was changed during CI. No merge, PR, tag, or release was created.

## Development-branch addition — offline XLSX and ODS ingestion

The separate `feature/spreadsheet-ingestion` branch adds support for `.xlsx`
and `.ods` workbooks using Python's standard library only. It preserves
workbook/worksheet order, positional cells and blank positions, saved formula
text and cached values, dates, merged-cell ranges and hidden sheets (with a
typed warning). It does not infer headers or calculate formulas. It ignores
external workbook relationships, never executes macros, and does not support
legacy `.xls` or macro-enabled `.xlsm`.

The package readers preflight ZIP members and enforce limits for member count,
uncompressed size, member size, compression ratio, sheets, rows, columns,
cells and shared strings. Duplicate/unsafe archive member paths, encrypted
members, DTD/entity declarations and invalid archives are rejected. No new
runtime dependency or schema migration was introduced. The spreadsheet
extraction fingerprint is format-scoped, so a spreadsheet parser update does
not trigger unrelated PDF, DOCX, HTML, CSV, Markdown or text re-extraction.

**Validation — GitHub Actions run [#569](https://github.com/mhussaincov92/lantern-kb/actions/runs/53067096432), 1 January 2027:** all **12/12 jobs passed** on exact source commit `989461102845ea4008c9e3d813756a219f999b2b`. The Windows Python 3.11 suite passed **561/561 tests**, the provider pairwise matrix passed **9/9**, the native Windows ARM64 executable/OCR smoke passed, and the Windows x64 packaged integration passed. The 14 spreadsheet-specific tests cover both formats, archive safety, formulas/caches, dates, merges, repeated cells/rows, hidden sheets, source provenance and fingerprint isolation. The packaged x64 test ingested XLSX and ODS through the one-file executable, checked workbook data in SQLite, deleted the original fixtures and confirmed all nine test documents and structural extraction records survived a restart.

The existing V2 OCR benchmark also passed without changing OCR behaviour: 32/32 page routes, 225/239 required markers, 36/41 critical pairs, CER 42.47%, WER 51.52%, expected-page top-five 32/32 and strict answer-plus-page top-five 21/32. The benchmark is synthetic and uses SQLite FTS5 candidate ranking; it does not measure semantic ranking or LLM answer quality. Reindex time was 85.713 seconds in this run.

CI smoke artifacts (not public release archives): x64 artifact ID `18372611405`, ZIP digest `e59f15f23156c7131cefd0b29a763cf6603129c380ff5ef98e7608278569a12f`, executable SHA-256 `13e559cf41a68f28cf85e55e3da98a9f1341b0e07b341123a6e4bb73fc407253`; ARM64 artifact ID `18371793063`, ZIP digest `221201dd11e2c370fcd837fcaa80772252cd149ffbdcad65fdf1df16455911fc`, executable SHA-256 `2af61ade7e21b207a1be5e07194ca8657848ab8650c767012895f596d0e41cd9`; benchmark artifact ID `18372391838`, ZIP digest `71606181487166b50057f4dccd7dcb06fce8723f2b7db148971469a7b453608b`. The full release-content check was skipped on this feature branch. These are smoke outputs only and do not replace the 2.0.5 preview release.

**Still required:** real-world workbook fixtures and user acceptance for unusual Excel/LibreOffice export variants, plus Acer host acceptance of the candidate build and NVDA review of the consuming client's catalogue/progress presentation. No Acer data or installation was changed. No PR, merge, tag or release was created.

## Required local embedding model

With the default local Ollama embedding configuration, users must install `nomic-embed-text` into Ollama themselves before indexing documents or using semantic retrieval:

```powershell
ollama pull nomic-embed-text
ollama list
```

This model is separate from the chat model selected by the client. It is not included in either Windows executable and LanternKB does not download it automatically. The service may start without it, but embedding/indexing and semantic retrieval will not be fully usable until the configured embedding model is available. See `WINDOWS_PORTABLE_QUICK_START.md` for the first-run sequence.

## LAN-first preview change

The fresh-install listener default is changed from loopback-only to `0.0.0.0:8080` so Lantern Android and other trusted-LAN clients can connect without first editing the configuration. This does not add automatic pairing, one-time setup, TLS, or per-device authentication. Those remain follow-up work. Existing user configuration is preserved during upgrades; existing loopback-only installations remain loopback-only.

## OCR status

The Windows portable archives include the application quick start, backup guide, project licence, third-party notices and the referenced licence texts. The Windows executables bundle the optional local RapidOCR runtime and its verified model files, but PDF OCR and standalone-image OCR remain **disabled by default**. They are experimental. When either OCR option is enabled, LanternKB prints a prominent startup warning and continues to label OCR-derived extraction warnings. OCR may misread letters, digits, punctuation, units, table cells, and reading order. Always verify extracted identifiers, dates, quantities, and official records against the original document before acting on them.

The pinned 32-page synthetic V2 benchmark confirms correct routing of all 32 pages and a useful improvement to multi-column reading order. It still shows substantial full-text errors (42.47% character error rate and 51.52% word error rate), and page 11 remains a difficult rotated-register example. These figures are not an accuracy guarantee for arbitrary documents. The benchmark also measures the SQLite lexical candidate set; it does not measure end-to-end semantic ranking or LLM answer quality.

The page-3 identifier 06-I8 versus 06-18 and the page-30 identifier AC-0030 versus ADC-030 remain unresolved OCR recognition errors. The rotated-crop geometry follow-up passed its automated and packaged checks but did not materially change page 11's benchmark result. No global DPI increase or page-number-specific correction has been applied.

## Reliability and recovery

The preview includes tested candidate staging, transactional chunk/FTS replacement, SQLite WAL recovery, cache reconstruction from SQLite, graceful shutdown handling, backup/restore, and updater data-preservation checks. Automated crash tests also forcibly terminate a source-mode process after candidate batches have been committed and inside the final chunk/FTS transaction. The previous live chunk and FTS generations survive those simulated process deaths.

The packaged Windows integration tests separately exercise actual EXE document ingestion, graceful shutdown during an in-flight embedding request, SQLite integrity, backup/restore/restart, and active chat-stream shutdown. The package-level forced-stop test is a separate release gate and must pass before the preview is published.

## Important LAN and security defaults

**A fresh installation listens on `0.0.0.0:8080` (all IPv4 interfaces) by default.** This is intentional for plug-and-play connections from Lantern Android and other clients on the same trusted private network. It also means the proxy is reachable from any network interface where routing and firewall policy allow access.

**The default LAN listener has no client authentication.** Any device that can reach TCP port 8080 can call the proxy. This preview is intended for a trusted home/private LAN only:

- When Windows asks whether to allow LanternKB through Firewall, select **Private networks only**. Leave **Public networks** unchecked.
- If a firewall rule must be created manually, restrict inbound TCP port 8080 to the **Private** profile. Do not create a Public-profile rule.
- Do not use this default on guest Wi-Fi, an untrusted network, or a network where unknown devices can connect. Never expose the service directly to the public internet.
- The API uses plain HTTP by default; prompts and other traffic are not encrypted in transit. Use a properly secured HTTPS reverse proxy or private tunnel for remote access.
- Set `LANTERN_KB_API_KEY` when client authentication is required. Upstream provider credentials and the proxy's client API key are separate; do not put secrets in the JSON configuration file or share them in logs.

For same-PC-only operation, set `server.host` to `127.0.0.1` in `lantern_kb.json` and restart LanternKB. A phone must connect using the PC's actual LAN IP address, not `0.0.0.0` or `127.0.0.1`.

**Upgrades preserve existing configuration.** Replacing the executable does not rewrite an existing `server.host`: an installation that was already set to `127.0.0.1` remains local-only until the user deliberately changes it. Only a fresh configuration receives the new `0.0.0.0` default.

By default, the service uses local Ollama at 127.0.0.1:11434. If you configure an external chat or embedding provider, the data sent to that provider is subject to its own terms and privacy policy.

## Not included / still being evaluated

- Native Ollama embedding batches are not enabled in this preview. Their throughput, memory use, and effect on simultaneous chat have not yet been certified on the target Acer hardware.
- There is no MSI installer or code-signing certificate in this preview.
- OCR is not certified for operational or high-stakes records.
- An approved, signed stable release has not yet been published.

## Before updating or testing

Keep lantern_kb.json, the SQLite database, source documents, and backups outside your replacement workflow. Stop the service cleanly before making an offline database copy. Read WINDOWS_PORTABLE_QUICK_START.md and BACKUP_AND_RESTORE.md before first use.
