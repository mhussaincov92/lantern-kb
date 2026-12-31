# LanternKB 2.0.5 — first public preview

**Status:** preview release candidate. The first public Windows preview is planned for 4 January 2027, subject to the final release gates and approval.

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

## OCR status

The Windows portable archives include the application quick start, backup guide, project licence, third-party notices and the referenced licence texts. The Windows executables bundle the optional local RapidOCR runtime and its verified model files, but PDF OCR and standalone-image OCR remain **disabled by default**. They are experimental. When either OCR option is enabled, LanternKB prints a prominent startup warning and continues to label OCR-derived extraction warnings. OCR may misread letters, digits, punctuation, units, table cells, and reading order. Always verify extracted identifiers, dates, quantities, and official records against the original document before acting on them.

The pinned 32-page synthetic V2 benchmark confirms correct routing of all 32 pages and a useful improvement to multi-column reading order. It still shows substantial full-text errors (42.47% character error rate and 51.52% word error rate), and page 11 remains a difficult rotated-register example. These figures are not an accuracy guarantee for arbitrary documents. The benchmark also measures the SQLite lexical candidate set; it does not measure end-to-end semantic ranking or LLM answer quality.

The page-3 identifier 06-I8 versus 06-18 and the page-30 identifier AC-0030 versus ADC-030 remain unresolved OCR recognition errors. The rotated-crop geometry follow-up passed its automated and packaged checks but did not materially change page 11's benchmark result. No global DPI increase or page-number-specific correction has been applied.

## Reliability and recovery

The preview includes tested candidate staging, transactional chunk/FTS replacement, SQLite WAL recovery, cache reconstruction from SQLite, graceful shutdown handling, backup/restore, and updater data-preservation checks. Automated crash tests also forcibly terminate a source-mode process after candidate batches have been committed and inside the final chunk/FTS transaction. The previous live chunk and FTS generations survive those simulated process deaths.

The packaged Windows integration tests separately exercise actual EXE document ingestion, graceful shutdown during an in-flight embedding request, SQLite integrity, backup/restore/restart, and active chat-stream shutdown. The package-level forced-stop test is a separate release gate and must pass before the preview is published.

## Important security defaults

A fresh installation binds to 127.0.0.1:8080 and is reachable only from the local PC. Client authentication is not required for loopback-only use.

For deliberate trusted-LAN use, set server.host to 0.0.0.0, configure a strong LANTERN_KB_API_KEY before launching, and restrict network access with Windows Firewall. LanternKB prints a startup warning whenever it listens on a non-loopback address; without a proxy key, the warning explicitly states that the API is unauthenticated. The API uses plain HTTP by default, so Bearer credentials are not encrypted against network observers. Do not expose the service directly to the public internet. Use a secured HTTPS reverse proxy or private tunnel for remote access. Upstream provider credentials and the proxy's client API key are separate settings; do not put secrets in the JSON configuration file or share them in logs.

By default, the service uses local Ollama at 127.0.0.1:11434. If you configure an external chat or embedding provider, the data sent to that provider is subject to its own terms and privacy policy.

## Not included / still being evaluated

- Native Ollama embedding batches are not enabled in this preview. Their throughput, memory use, and effect on simultaneous chat have not yet been certified on the target Acer hardware.
- There is no MSI installer or code-signing certificate in this preview.
- OCR is not certified for operational or high-stakes records.
- An approved, signed stable release has not yet been published.

## Before updating or testing

Keep lantern_kb.json, the SQLite database, source documents, and backups outside your replacement workflow. Stop the service cleanly before making an offline database copy. Read WINDOWS_PORTABLE_QUICK_START.md and BACKUP_AND_RESTORE.md before first use.
