# Acer Acceptance Probe (Step 1)

`lantern_kb_probe.py` is a small, read-only diagnostic probe for an **already-running** Lantern-KB proxy. It uses only Python's standard library.

It is **not** a full performance benchmark: it does not send chat prompts, measure retrieval accuracy or token throughput, start the proxy or Ollama, install/download a model, open SQLite databases, or call `POST /reindex`.

## What it does

1. Calls `GET /health` once, records HTTP status and elapsed time (`elapsed_ms`), and copies only an explicit allowlist of readiness, count, cache, and process/system memory fields. Absolute database paths and raw `cache_error` text are excluded.
2. Calls `GET /v1/models` twice, records HTTP status and elapsed time for each call, and extracts the advertised chat-model IDs and count.
3. When `/health` identifies the built-in Ollama embedding adapter, calls `GET /api/tags` once and checks whether the configured embedding model is installed. It does not install the model; a missing model is reported with the user-run command `ollama pull <model>`.
4. Prints a structured JSON report to `stdout` (and optionally saves it to a file with `--output`).

All requests are strictly HTTP `GET`, and HTTP redirects are never followed. The optional Ollama catalogue request carries no LanternKB Bearer token.

## Report semantics and exit codes

The report separates **probe success** from **service readiness**:

- `probe_ok`: `true` when all required diagnostic requests succeeded and returned valid expected JSON. For a built-in Ollama embedding adapter, this includes the `/api/tags` check and requires the configured embedding model to be installed.
- `service_ready`: derived from `/health`'s `readiness` field and the Ollama embedding prerequisite:
  - `true` when `readiness` is `"ready"` and the configured Ollama embedding model is installed (or the embedding check is not applicable).
  - `false` when `readiness` is `"degraded"`, or the configured Ollama embedding model is missing/unreachable.
  - `null` (unknown) when `/health` failed or `readiness` is missing or unrecognised.

An HTTP `200` response does **not** imply the service is ready. A missing model is reported with an install command but is never downloaded by the probe. Exit codes reflect `probe_ok`:

- `0` — `probe_ok` is `true` (even if `service_ready` is `false` or `null`).
- `1` — `probe_ok` is `false` (one or more diagnostic requests failed).
- `2` — invalid CLI configuration.

## Usage

Run against a local proxy on the default address (`http://127.0.0.1:8080`):

```powershell
python tools/acer-acceptance/lantern_kb_probe.py
```

Specify custom proxy/Ollama base URLs, a timeout, and an output file:

```powershell
python tools/acer-acceptance/lantern_kb_probe.py `
  --base-url http://127.0.0.1:8080 `
  --ollama-url http://127.0.0.1:11434 `
  --timeout 10 `
  --output probe-report.json
```

The Ollama URL defaults to `http://127.0.0.1:11434`. Change it when your configured Ollama embedding service uses another address.

### Optional Bearer authentication

Set the token in an environment variable (default: `LANTERN_KB_API_KEY`). The token is never printed or written into the report.

```powershell
$env:LANTERN_KB_API_KEY = "<your-token>"
python tools/acer-acceptance/lantern_kb_probe.py --base-url http://127.0.0.1:8080
```

To read from a different environment variable name, pass `--api-key-env MY_TOKEN_VAR`.

## Running the offline tests

```powershell
python -m unittest tests/test_acer_acceptance_probe.py -v
```
