# Acer Host Acceptance Diagnostics

`lantern_kb_probe.py` is a small, read-only diagnostic probe for an **already-running** Lantern-KB proxy. It uses only Python's standard library.

It is **not** a full performance benchmark: it does not send chat prompts, measure retrieval accuracy or token throughput, start the proxy or Ollama, open SQLite databases, or call `POST /reindex`.

## Step 1: check Lantern-KB

Run the existing read-only Lantern-KB probe as described below. It checks
service readiness, process/system memory and repeated model-catalogue
stability. It does not send prompts or access SQLite directly.

## Step 2: check the local Ollama service

Run the additional standard-library-only probe:

```powershell
python tools/acer-acceptance/ollama_probe.py --base-url http://127.0.0.1:11434 --timeout 10
```

It performs exactly two GET requests:

- `GET /api/version` — confirms that Ollama responds with a version.
- `GET /api/tags` — lists the locally available model names.

It does not pull, load, run, delete, or modify models. A successful result
confirms service reachability and catalogue visibility only. It does **not**
prove that chat generation or embedding requests work; those require the
separate isolated end-to-end acceptance stage.

## What the Lantern-KB probe does

1. Calls `GET /health` once, records HTTP status and elapsed time (`elapsed_ms`), and copies only an explicit allowlist of readiness, count, cache, and process/system memory fields. Absolute database paths and raw `cache_error` text are excluded.
2. Calls `GET /v1/models` twice, records HTTP status and elapsed time for each call, and extracts the advertised model IDs and count.
3. Prints a structured JSON report to `stdout` (and optionally saves it to a file with `--output`).

All requests are strictly HTTP `GET`, and HTTP redirects are never followed.

## Report semantics and exit codes

The report separates **probe success** from **service readiness**:

- `probe_ok`: `true` when all three diagnostic `GET` requests (`GET /health` and both `GET /v1/models` calls) succeeded and returned valid expected JSON responses; otherwise `false`.
- `service_ready`: derived solely from `/health`'s `readiness` field:
  - `true` when `readiness` is `"ready"`.
  - `false` when `readiness` is `"degraded"`.
  - `null` (unknown) when `/health` failed or `readiness` is missing or unrecognised.

An HTTP `200` response does **not** imply the service is ready. Exit codes reflect `probe_ok`, not `service_ready`:

- `0` — `probe_ok` is `true` (even if `service_ready` is `false` or `null`).
- `1` — `probe_ok` is `false` (one or more diagnostic requests failed).
- `2` — invalid CLI configuration.

## Usage

Run against a local proxy on the default address (`http://127.0.0.1:8080`):

```powershell
python tools/acer-acceptance/lantern_kb_probe.py
```

Specify a custom base URL, timeout, and output file:

```powershell
python tools/acer-acceptance/lantern_kb_probe.py `
  --base-url http://127.0.0.1:8080 `
  --timeout 10 `
  --output probe-report.json
```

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
python -m unittest tests/test_ollama_acceptance_probe.py -v
```
