# 01 — recost SDK facts

Verified against **recost 0.1.3** (PyPI sdist, `recost/_*.py`). Re-verify after upgrades;
everything below is behaviour that the guardrail depends on.

Upstream: `recost-dev/middleware-python` · docs: recost.dev · Node twin: `@recost-dev/node`.

## What it is

A zero-dependency (core) Python SDK that monkey-patches outbound HTTP libraries, matches
each request against a provider registry, aggregates events into time-windowed summaries,
and ships those summaries to a cloud API, to the VS Code extension, or — the default in
local mode — to an NDJSON file on disk.

> **recost is runtime-only.** It exposes no codebase scanner and no syntax-tree API. Version
> 0.1.3 ships `init`, `install`, `uninstall`, `is_installed`, `ProviderRegistry`,
> `ProviderDef`, `Aggregator`, `WindowSummary`, `MetricEntry`, `RawEvent`, `MatchResult`,
> `BUILTIN_PROVIDERS` and the transport types — nothing that reads a source file. All code
> scanning in this skill is `guardrail.py scan` (a regex pass, a Python `ast` pass and a
> TypeScript/JavaScript structural pass). Do not go looking for a recost scan command; there
> is none.

Requires Python ≥ 3.9. Extras: `recost[fastapi]`, `recost[flask]`, `recost[local]`,
`recost[all]`.

```mermaid
flowchart LR
    A["your code<br/>requests / httpx / aiohttp"] --> B["recost patches<br/>4 HTTP symbols"]
    B --> C["RawEvent<br/>metadata only, no headers or bodies"]
    C --> D["ProviderRegistry<br/>host + path to provider, endpoint, price"]
    D --> E["Aggregator<br/>time-window buckets"]
    E --> F["local NDJSON<br/>~/.recost/local-telemetry"]
    E --> G["cloud API<br/>api.recost.dev"]
```

## Exactly what is intercepted

| Library | Patched symbol |
|---|---|
| urllib3 (and therefore `requests`) | `urllib3.HTTPConnectionPool.urlopen` |
| httpx (sync) | `httpx.Client.send` |
| httpx (async) | `httpx.AsyncClient.send` |
| aiohttp | `aiohttp.ClientSession._request` |

**Not intercepted:** `urllib.request.urlopen`, raw sockets, gRPC, `subprocess` calls to
vendor CLIs, database drivers, message queues, browser/mobile clients, and any SDK with a
custom transport that bypasses the four symbols above. Use `guardrail_runtime.track()` for
those.

Only metadata is captured — method, URL (**query string stripped**), host, path, status,
latency, request/response byte sizes, matched provider. Headers and bodies are never read.

## The Node SDK (`@recost-dev/node`)

Verified against **0.1.4** (npm tarball, `dist/types/index.d.ts`). It is the same product in
JavaScript: it patches `fetch`, `http.request` and `https.request`, aggregates into the same
`WindowSummary` frames and, without an `apiKey`, writes them to
`${localDir}/${projectId}.jsonl` (`localDir` defaults to `~/.recost/local-telemetry`, or
`RECOST_LOCAL_DIR`).

| Option we use | Value | Why |
|---|---|---|
| `projectId` | `config.json → project_id` | the NDJSON filename the dashboard reads |
| `environment` | `run:<run_id>` | per-run attribution; the report filters on it |
| `localTransport` | `"file"` | no WebSocket/extension required |
| `flushIntervalMs` | `1000` | fresh telemetry during short runs |
| `excludePatterns` | `exclude_hosts` + `exclude_patterns` | exact hosts or URL prefixes |
| `customProviders` | `{hostPattern, pathPrefix, provider, endpointCategory, costPerRequestCents}` | project pricing for hosts recost does not know |

`init()` returns a handle with awaited `flush()` and `dispose()`. Worker threads need their own
`init()` — the main thread's patch does not reach them. Not intercepted: `http2`, gRPC,
WebSockets, native add-ons and browser `fetch`.

**The brake is ours, not the SDK's.** `assets/node/guardrail.cjs` calls `init()` first, then
wraps `fetch` / `http` / `https` so the ceiling and the daily allowance are checked before
the interceptor sees the request. It writes the same `runtime_started.json`, `breach.json` and
daily ledger as `guardrail_runtime.py`. `check` only counts a Node project as wired when a
TS/JS file contains both `@recost-dev/node` and the brake's `GUARDRAIL_MAX_CALLS` contract.

## Configuration (`RecostConfig`)

| Field | Default | Notes relevant to the guardrail |
|---|---|---|
| `api_key` | `None` | `None` ⇒ local mode. If set, must start with `rc-` or `init()` raises. |
| `project_id` | `None` | Becomes the NDJSON filename. Empty ⇒ `default.jsonl`. |
| `environment` | `"development"` | **We use `run:<run_id>` for per-run attribution.** |
| `flush_interval_ms` | `30000` | We set `1000` so the dashboard is fresh during short runs. |
| `max_batch_size` | `100` | Early flush once this many events are buffered. |
| `max_buckets` | `2000` | Early flush when unique `(provider, endpoint, method)` triplets overflow. |
| `local_transport` | `"file"` | `"ws"` exists but no server hosts it (`extension#91`). |
| `local_port` | `9847` | Only meaningful for `"ws"`. |
| `custom_providers` | `[]` | **Pre-pended**, so they win over built-ins. This is how vendor prices enter recost. |
| `exclude_hosts` | `[]` | Exact host match. |
| `exclude_patterns` | `[]` | Substring match on URL **and** host. `*` raises `ValueError`. |
| `enabled` | `True` | Master kill switch. |
| `debug` | `False` | Prints every captured event to stderr. Very useful when telemetry is empty. |
| `auto_shutdown_handlers` | `True` | Registers `atexit` → final flush. |
| `on_error` | `None` | Called for SDK-internal errors (auth, rate limit, disk). |

### The localhost trap

In **local mode** (no `api_key`), `init()` unconditionally adds `localhost` and
`127.0.0.1` to `exclude_hosts`, plus `:<local_port>` to `exclude_patterns`. A local fake
vendor server will therefore produce **zero telemetry**. Test fixtures must either be
counted with `guardrail.track()` or run through the guardrail's own accounting rather than
recost's.

## Telemetry wire format

One JSON object per line, `json.dumps(WindowSummary.to_dict())`:

```json
{
  "protocolVersion": "1.0",
  "environment": "run:run-20261128-101500-ab12",
  "sdkLanguage": "python",
  "sdkVersion": "0.1.3",
  "windowStart": "2026-11-28T10:15:00.123Z",
  "windowEnd": "2026-11-28T10:15:01.456Z",
  "metrics": [
    {
      "provider": "openai",
      "endpoint": "chat_completions",
      "method": "POST",
      "requestCount": 12,
      "errorCount": 0,
      "totalLatencyMs": 4210.5,
      "p50LatencyMs": 310.2,
      "p95LatencyMs": 812.9,
      "totalRequestBytes": 51200,
      "totalResponseBytes": 88000,
      "estimatedCostCents": 24.0
    }
  ]
}
```

`project_id` is **not** on the wire — it is the filename.

Location: `$RECOST_LOCAL_DIR/{project_id}.jsonl`, else
`~/.recost/local-telemetry/{project_id}.jsonl`. The file is append-only; the SDK never
reads it back.

`metrics[].endpoint` is the *endpoint category* when a registry rule matched, otherwise the
URL path. That is why custom rules should always set both `endpoint_category` and a price.

## Provider registry

34 built-in rules, first match wins, custom rules prepended. Rough per-request cents:

| Provider | Endpoint(s) | Cents/call |
|---|---|---|
| openai | `/v1/chat/completions` | 2.0 |
| openai | `/v1/embeddings` | 0.01 |
| openai | `/v1/images/generations` | 4.0 |
| openai | `/v1/audio/transcriptions` | 0.6 |
| openai | `/v1/audio/speech` | 1.5 |
| openai | host fallback | 1.0 |
| anthropic | `/v1/messages` | 1.5 |
| anthropic | host fallback | 1.0 |
| stripe | charges / payment_intents / customers / subscriptions | 0 |
| twilio | `/Messages` → sms | 0.79 |
| twilio | `/Calls` → voice_calls | 1.3 |
| sendgrid | `/v3/mail/send` | 0.1 |
| pinecone | `/vectors/upsert`, `/query` | 0.08 |
| aws / gcp | `*.amazonaws.com` / `*.googleapis.com` | 0 |
| github / coingecko / hackernews / wttr / zenquotes / ip-api | various | 0 |

Unmatched hosts appear as `provider: "unknown"` and `endpoint: <path>` with cost 0.

**These are relative estimates, not price lists.** `openai` chat at 2¢ is a rough average;
a reasoning-model call with 40k input tokens is orders of magnitude more. Override every
endpoint that matters in `.api-guardrail/pricing.json`.

## Lifecycle facts

- `init()` **disposes any previous handle** — calling it twice is safe but the first
  transport is torn down.
- `install(callback)` is a **no-op when already installed**. There is exactly one global
  callback; `init()` owns it. You cannot add a second tap via `install()`.
- Exceptions raised inside the interception callback are **swallowed** by the SDK. You
  cannot abort a run by raising from an event callback — you must guard *before* the
  request, which is what `guardrail_runtime` does by wrapping on top of recost's patches.
- `handle.flush_blocking(timeout_s)` runs a final flush and blocks; `handle.dispose()`
  stops the timer, flushes, uninstalls patches and closes the transport. `atexit` is
  registered automatically when `auto_shutdown_handlers=True`.
- Fork-safe: `os.register_at_fork` rebuilds the timer/transport in children, with a PID
  backstop on first event.
- Cloud transport suspends after `max_consecutive_auth_failures` 401s.

## Public API surface worth reusing

```python
from recost import (
    init, RecostHandle, RecostConfig, ProviderDef,
    ProviderRegistry, MatchResult, BUILTIN_PROVIDERS,
    Aggregator, WindowSummary, MetricEntry, RawEvent,
    install, uninstall, is_installed,
)
```

`ProviderRegistry(custom).match(url) -> MatchResult | None` and
`Aggregator(...).ingest(event, cost)` / `.flush() -> WindowSummary` are pure and stable —
the guardrail uses `BUILTIN_PROVIDERS` directly to build its price catalog even when
recost's runtime is not installed.

## Debugging checklist for empty telemetry

1. `RecostConfig(debug=True)` — do events appear on stderr at all?
2. Is the host excluded (localhost/127.0.0.1 are freebies in local mode)?
3. Is the client one of `requests` / `httpx` / `aiohttp`?
4. Does `recost.is_installed()` return `True` inside the running process?
5. Is `project_id` the same string the dashboard is reading?
6. Did the process exit hard (`os._exit`, SIGKILL) before the final flush?
