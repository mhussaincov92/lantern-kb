# Windows portable quick start

LanternKB is a local OpenAI-compatible knowledge proxy. The Windows preview is a portable executable, not an installer. Extract the ZIP before running it.

## 1. Choose the correct download

- **Windows x64** is for ordinary Intel/AMD 64-bit Windows PCs.
- **Windows ARM64** is for ARM Windows PCs, including Snapdragon-based devices.

Do not use the x64 executable on ARM64 just because Windows can emulate some x64 applications. The native ARM64 build is provided separately.

## 2. Extract and launch

1. Extract the complete ZIP to a permanent folder, for example C:/LanternKB.
2. Run LanternKB.exe from that folder.
3. Leave the console window open while LanternKB is running.

On first launch, LanternKB creates its configuration file, lantern_kb.json, beside the executable. The default SQLite knowledge database is lantern_knowledge.sqlite3 in that same application folder. The default document source folder is docs. Keep these files and folders when updating the executable.

Put the documents you want indexed into docs, or edit paths.document_directories in lantern_kb.json to point at other folders. The default background scan checks for new or changed files every five minutes. You can also request an immediate scan:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8080/reindex
```

## 3. Connect the local model

The default configuration expects a local Ollama service at http://127.0.0.1:11434. Make sure Ollama is running and that the configured embedding model is installed. The default embedding model is nomic-embed-text:

```powershell
ollama pull nomic-embed-text
```

Set upstream.default_model in lantern_kb.json to the chat model you have installed in Ollama. Restart LanternKB after changing settings that require a restart.

The OpenAI-compatible API is available at:

- Base URL: http://127.0.0.1:8080/v1
- Models: GET /v1/models
- Chat: POST /v1/chat/completions

Check the service and its current database/cache state with:

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
```

## 4. Check network access before connecting clients

**Important: the default server listens on all network interfaces (0.0.0.0:8080) and does not require client authentication unless you configure it.** Other devices that can reach this computer may therefore be able to use the API.

For use only on this computer, change server.host in lantern_kb.json to 127.0.0.1 and restart the service.

For use by other devices on a trusted LAN, set the LANTERN_KB_API_KEY environment variable before launching LanternKB and configure the clients to send that value as a Bearer token. Keep the key private. The API uses HTTP by default, not HTTPS; Bearer credentials are not encrypted on the network. Do not expose this service directly to the public internet. Use a properly secured HTTPS reverse proxy or private tunnel for remote access.

The optional image-asset API is disabled by default. The default local Ollama connection does not send source documents to a cloud OCR service. If you configure an external upstream provider for chat or embeddings, the data you send to that provider is governed by that provider's service and privacy terms.

## 5. OCR, backups and updates

- PDF OCR and standalone-image OCR are **disabled by default**. OCR is local and optional, but recognition accuracy is still experimental. Do not rely on OCR output for exact identifiers, measurements, or official records without checking it against the original.
- Keep the original documents where possible. SQLite is the authoritative store for imported knowledge and survives the disappearance of a source folder.
- Stop LanternKB cleanly before making a simple offline copy of its database. For verified online backup and restore procedures, see BACKUP_AND_RESTORE.md. Never copy only the main SQLite file while the service is running; SQLite may have committed data in its WAL sidecar.
- When updating, stop LanternKB, preserve lantern_kb.json, the database, source folders and backups, then replace only LanternKB.exe. TESTING.md describes the updater-preservation checks.

See RELEASE_NOTES.md for the preview's scope and known limitations.
