# Windows portable quick start

LanternKB is a local OpenAI-compatible knowledge proxy. The Windows preview is a portable executable, not an installer. Extract the ZIP before running it.

## 1. Choose the correct download

- **Windows x64** is for ordinary Intel/AMD 64-bit Windows PCs.
- **Windows ARM64** is for ARM Windows PCs, including Snapdragon-based devices.

The 2.0.5 preview executables are not code-signed, so Windows may show a SmartScreen or first-run security prompt. Only run a build obtained from the official LanternKB repository or its linked Actions run.

Each build archive includes `BUILD_INFO.txt` and `SHA256SUMS.txt`. After extracting the archive, check the executable hash in PowerShell:

```powershell
Get-FileHash .\LanternKB.exe -Algorithm SHA256
```

Compare the displayed SHA-256 value with the `LanternKB.exe` entry in `SHA256SUMS.txt`. This detects download corruption; it is not a digital signature and does not independently prove who published the file.

Do not use the x64 executable on ARM64 just because Windows can emulate some x64 applications. The native ARM64 build is provided separately.

## 2. Extract and launch

1. Extract the complete ZIP to a permanent folder, for example C:/LanternKB.
2. Make sure Ollama is installed and running at http://127.0.0.1:11434.
3. Before starting LanternKB for the first time, install the required default embedding model yourself:

```powershell
ollama pull nomic-embed-text
ollama list
```

   Confirm that `nomic-embed-text` appears in the list. LanternKB does not bundle this model and will not download it automatically. It is separate from your chat model (for example, `qwen3.5:4b`).
4. Run LanternKB.exe from that folder.
5. Leave the console window open while LanternKB is running.
A fresh installation listens on `0.0.0.0:8080` (all IPv4 interfaces) so a phone or tablet on your trusted private Wi-Fi/Ethernet can connect. This default listener has no client authentication unless you configure `LANTERN_KB_API_KEY`; keep it on a trusted private network and do not expose it to the public internet. To use this PC only, change `server.host` to `127.0.0.1` and restart LanternKB.

On first launch, LanternKB creates its configuration file, lantern_kb.json, beside the executable. The default SQLite knowledge database is lantern_knowledge.sqlite3 in that same application folder. The default document source folder is docs. Keep these files and folders when updating the executable.

**Upgrading an existing installation:** LanternKB preserves your existing configuration; replacing the EXE does not reset it to the new first-run defaults. If your existing `server.host` is `127.0.0.1`, it stays local-only after this update; change it to `0.0.0.0` if you want LAN access. Existing `0.0.0.0` settings remain unchanged. Check that any configured default chat model is still installed, or clear it and let each client select a model through `/v1/models`. LanternKB logs a security warning when it starts on a non-loopback address.

Put the documents you want indexed into docs, or edit paths.document_directories in lantern_kb.json to point at other folders. The default background scan checks for new or changed files every five minutes. You can also request an immediate scan:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8080/reindex
```

## 3. Connect the local model

The default configuration expects a local Ollama service at http://127.0.0.1:11434. The required `nomic-embed-text` embedding model must already be installed as described in Step 2. This is separate from the chat model. If you use another embedding provider or model, install/configure that provider's model instead.

A fresh configuration does not assume a chat model. Either set upstream.default_model in lantern_kb.json to a chat model already installed in Ollama, or let your OpenAI-compatible client select a model from /v1/models and send that model ID with each chat request. If neither supplies a model, /v1/chat/completions returns a clear HTTP 400 error rather than guessing. Restart LanternKB after changing settings that require a restart.

### Thinking and long-running chat requests

With the `ollama` chat adapter, LanternKB now defaults to thinking off by sending `reasoning_effort: "none"` when the client does not supply a reasoning control. To enable thinking for one request, the client can send a supported `reasoning_effort` value such as `"low"`, `"medium"`, or `"high"`, or provide `reasoning.effort`. The model and Ollama version determine which effort levels are supported.

With the `ollama_native` adapter, thinking defaults to `think: false`; a client can explicitly send `think: true` or a supported thinking level. The generic `openai_compatible` adapter is not given Ollama-specific thinking defaults.

The default upstream chat read timeout is 600 seconds (10 minutes). It can be changed with `timeouts.chat_read_seconds` in `lantern_kb.json`; the `OLLAMA_READ_TIMEOUT` environment variable remains available as an override.

**Existing configuration is preserved.** An installation created by the earlier 2.0.5 preview may still contain `"chat_read_seconds": 180`. Replacing the EXE does not overwrite that saved value. To use the new ten-minute timeout on an existing installation, change it to `600` in the existing `timeouts` section and restart LanternKB.

The OpenAI-compatible API is available at:

- On the Acer itself: `http://127.0.0.1:8080/v1`
- From a phone/tablet: `http://<ACER-LAN-IP>:8080/v1` (use the PC's actual Wi-Fi/Ethernet address, not `0.0.0.0`)
- Models: GET /v1/models
- Chat: POST /v1/chat/completions

Check the service and its current database/cache state with:

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
```

## 4. Check network access before connecting clients

**The fresh-install default listens on 0.0.0.0:8080 without client authentication.** Any device that can reach the Acer on the network can call the proxy. Use this default only on a trusted private Wi-Fi/Ethernet network. If Windows displays a firewall access prompt, allow **Private networks only** and leave **Public networks** unchecked. If a firewall rule must be created manually, restrict inbound TCP port 8080 to the **Private** profile only; do not create a Public-profile rule.

To require client authentication, set a strong `LANTERN_KB_API_KEY` in the environment before launching LanternKB and configure each client to send it as a Bearer token. The current Android automatic discovery probes do not authenticate; with a key enabled, enter the server URL and key manually in Lantern Android.

The API uses HTTP by default, not HTTPS; Bearer credentials and prompts are not encrypted on the network. Do not use this listener on guest/untrusted Wi-Fi or expose it directly to the public internet. Use a properly secured HTTPS reverse proxy or private tunnel for remote access.

The optional image-asset API is disabled by default. The default local Ollama connection does not send source documents to a cloud OCR service. If you configure an external upstream provider for chat or embeddings, the data you send to that provider is governed by that provider's service and privacy terms.

## 5. OCR, backups and updates

- PDF OCR and standalone-image OCR are **disabled by default**. OCR is local and optional, but recognition accuracy is still experimental. Do not rely on OCR output for exact identifiers, measurements, or official records without checking it against the original.
- Keep the original documents where possible. SQLite is the authoritative store for imported knowledge and survives the disappearance of a source folder.
- Stop LanternKB cleanly before making a simple offline copy of its database. For verified online backup and restore procedures, see BACKUP_AND_RESTORE.md. Never copy only the main SQLite file while the service is running; SQLite may have committed data in its WAL sidecar.
- When updating, stop LanternKB, preserve lantern_kb.json, the database, source folders and backups, then replace only LanternKB.exe. TESTING.md describes the updater-preservation checks.

See RELEASE_NOTES.md for the preview's scope and known limitations.
