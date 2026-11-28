# 05 — Dashboard spec

`scripts/guardrail_dashboard.py` is the reference implementation. This document specifies
it so it can be rebuilt, extended, or reimplemented in another language without losing
behaviour.

## 1. Requirements

| Requirement | Why |
|---|---|
| Runs offline on `127.0.0.1` | vendor and customer data must not leave the machine |
| No CDN, no external fonts, no analytics | must work on an air-gapped laptop |
| No dependency outside the standard library | `pip install` is not always possible |
| Auto-opens after a run | law 6: no dashboard, no "done" |
| Opens on **every** command that reports counts or cost (`run`, `report`, `daily`, `log`, `status`) | the user should never read numbers the agent alone can see |
| One panel per project, reused, outliving the command that started it | a new tab per command is noise; a tab that dies with the CLI is worse |
| Count-only runs hide **every** money field | a run without prices has no cost to show; showing `$0.00` would be a lie |
| Shows **calls** and **cost**, per endpoint | the only two numbers that matter |
| Prints the **user's price unit** before every cost | `CNY`, `credits`, or `$` must never be relabeled as USD |
| Shows the approved ceiling next to actual spend | turns "how much" into "how much of what we allowed" |
| Shows today's daily allowance per endpoint | turns "this run" into "this day", which is where re-runs accumulate |
| Refreshes live during a run | a runaway loop is visible while it is running |
| Survives a missing or corrupt artifact | the UI must never be the thing that fails |

## 2. Data sources

### 2.0 How the panel gets launched and kept alive

`guardrail.py` starts the panel through `ensure_dashboard()`:

1. read `.api-guardrail/runs/dashboard.json` → `{pid, port, url, run_id, started_at}`;
2. if `GET /api/state` on that port answers **and reports the same `root`**, reuse it and just
   open the browser;
3. otherwise spawn a windowless child (base interpreter's `pythonw`, `--no-open`, detached and
   on Windows breaking away from the parent's job object) — the child picks its own port and
   writes `dashboard.json` itself, so the CLI never guesses;
4. poll that file until the panel answers for this root, then open the browser.

The panel exits on its own:

- `POST /api/bye` (sent by `navigator.sendBeacon` when the page unloads) sets a 4-second grace
  deadline; any later request cancels it, so a reload keeps the panel alive;
- `--idle-timeout` (default 600 s) stops it when nothing has asked for state in that window;
- on the way out it deletes `dashboard.json`, so a stale pointer never survives.

Opt-outs: `--no-open` (panel keeps running, no browser), `GUARDRAIL_NO_DASHBOARD=1` and
`run --no-dashboard` (no panel at all).

When no `--run-id` is given, the panel focuses the **most recent run** so it shows real
numbers instead of an empty aggregate.

Exactly three data sources, all local:

### 2.1 recost local telemetry

`$RECOST_LOCAL_DIR/{project_id}.jsonl`, default `~/.recost/local-telemetry/{project_id}.jsonl`.
NDJSON, one `WindowSummary` per line, `protocolVersion: "1.0"`. Fields used:

```
environment                     -> "run:<run_id>" for run attribution
windowStart, windowEnd          -> timeline buckets
metrics[].provider, .endpoint
metrics[].requestCount          -> calls
metrics[].errorCount
metrics[].estimatedCostCents
metrics[].p95LatencyMs
```

Cost is **recomputed** as `requestCount × catalog_price` when `pricing.json` has a price,
otherwise `estimatedCostCents / 100` is used. This keeps the dashboard consistent with the
number the human approved. Each row carries a `usd_source` so the origin is visible.

### 2.2 Guardrail run artifacts

```
.api-guardrail/runs/<run_id>/approval.json   -> predicted scope + budget
.api-guardrail/runs/<run_id>/actual.json     -> reconciliation + child exit code
.api-guardrail/runs/<run_id>/manifest.json   -> command, start time
.api-guardrail/runs/<run_id>/runtime.json    -> per-endpoint attempts from the breaker
.api-guardrail/runs/<run_id>/breach.json     -> present only on a breach
```

`runtime.json` is also a **fallback**: a program that meters calls itself
(`guardrail.track`) leaves no recost windows behind, and the panel would otherwise show 0
calls while the CLI reports some. When the aggregated call count is 0 and `runtime.json`
exists, the panel builds `actual` from `attempts` / `usd` / `by_endpoint` exactly as
`guardrail.py run` does, tagged `telemetry_source: "runtime-guard"`.

`runtime.json` is the fallback when recost produced no telemetry (SDK missing, transport
not intercepted). The dashboard prefers NDJSON and falls back to runtime counters.

### 2.3 Price catalog

`.api-guardrail/pricing.json` — overrides, custom rules, and the currency. The panel passes
that currency through to the UI verbatim; an approval's `scope.currency` takes precedence
for a selected run, so a historical run keeps the unit that was confirmed.

### 2.4 Daily ledger

`.api-guardrail/ledger/daily-<YYYY-MM-DD>.jsonl` — one line per accepted call, replayed to
build today's per-endpoint usage. This is the only source for the daily-allowance panel; it
is not derived from recost telemetry, because the ledger must also count calls made through
`guardrail.track()` and must survive a process that died before flushing.

## 3. HTTP contract

| Route | Response |
|---|---|
| `GET /` | the single-page app (HTML embedded in the Python module) |
| `GET /api/state?run=<run_id>` | JSON snapshot, see §4 |
| `GET /api/runs` | `{"runs": [{run_id, started_at, breached, calls, usd, predicted_calls}]}` |
| `GET /api/code?file=<rel>&line=<n>` | the ±10 lines around one call site, `{file, line, start, end, lines:[{n,text}]}`; `{error}` otherwise |

`/api/code` is deliberately narrow: it reads **only** files the scanner listed in
`.api-guardrail/inventory.json`, only inside the project root, never a file over 2 MB, and
rejects `..`, absolute paths and drive letters. A query string must not turn the panel into
a file browser.

Bind to `127.0.0.1` only. No auth: a localhost-only dashboard with read-only JSON is the
correct trade-off for developer tooling; do not expose it on `0.0.0.0`.

Port: `8787` by default, incrementing up to 40 times if busy, so a second dashboard does
not fail. `guardrail.py run` picks a free port automatically.

## 4. `/api/state` payload

```json
{
  "generated_at": "2026-11-28T10:20:03Z",
  "project_id": "api-call-guardrail",
  "run_id": "run-20261128101500",
  "currency": "USD",
  "telemetry_dir": "C:/Users/x/.recost/local-telemetry",
  "actual": {
    "calls": 4500, "errors": 12, "usd": 540.00,
    "started_at": "...", "ended_at": "...",
    "by_endpoint": [
      {"provider":"vendor","endpoint":"order_detail","calls":4500,"errors":12,
       "usd":540.00,"p95_max":812.9,"avg_latency":301.4,"usd_source":"pricing.json"}
    ]
  },
  "predicted": {"calls": 4500, "usd_expected": 540.00, "usd_high": 810.00},
  "budget": {"max_calls": 4950, "max_usd": 810.00},
  "approval": {"approved_by":"user","confirmation_method":"typed-amount","expires_at":"..."},
  "breach": null,
  "unpriced_calls": 0,
  "runtime": {"attempts": 4500, "usd": 540.00, "recost_available": true},
  "child": {"exit_code": 0, "elapsed_s": 91.2},
  "timeline": [{"window_start":"...","window_end":"...","calls":100,"usd":12.0,"run_id":"..."}],
  "catalog": {"overrides": 1, "custom_rules": 1},
  "call_sites": {"vendor/order_detail": [{"file":"src/batch.py","line":9,"function":"refetch_all",
                                            "risk":"HIGH","reasons":["inside a loop"]}]},
  "call_site_meta": {"total": 2, "unmapped": 1, "generated_at": "2026-11-28T10:19:58Z"}
}
```

`call_sites` is the join between the two discovery methods: `provider/endpoint` from the
inventory's call sites, matched to what telemetry reports through the pricing rules'
`host_pattern` / `path_prefix`, and failing that through the endpoint name appearing in the
call's own text. `unmapped` counts call sites the join could not attribute — worth saying
out loud rather than hiding.

Every field is optional from the UI's point of view — the page degrades to "no telemetry
yet" rather than erroring.

## 5. UI requirements

1. **Header** — project, run, window count, start time, a live indicator.
2. **KPI cards** — calls (vs predicted), cost (vs predicted), errors (as % of calls), mean
   latency.
3. **Cost by endpoint** — `provider/endpoint`, calls, cost, share bar, errors, p95, and a
   **`code` button** at the end of every row. Sorted by cost descending: the expensive thing
   must be the first thing seen.
   - The button opens a modal listing every call site the scan attributed to that endpoint:
     `file:line`, enclosing function, risk pill, the ±10 lines of code with the call line
     highlighted, and the scanner's reasons ("inside a loop", "caller loops at depth 2").
   - No attribution? The modal says so and tells the user to run `guardrail.py scan`, or that
     the call is built at runtime and needs `guardrail.track()`.
   - The table is the *traffic* view and the modal is the *code* view of the same endpoint;
     that is the two-method rule made clickable. Keep them one click apart, never merged into
     one number.
4. **Budget panel** — spent vs ceiling in the user's configured unit (shown verbatim before
   each amount), calls vs ceiling, both as gauges that turn red when exceeded.
5. **Calls per window** — inline bar chart (a div per window, height ∝ calls), with a
   tooltip showing timestamp, calls, and cost. No charting library.
6. **Daily allowance** — one row per endpoint from the ledger: calls today, cap, remaining,
   spent today, cap, remaining, and a usage bar that turns red at the cap. Header states the
   day and the local-midnight reset.
7. **Banners** — a breach banner (reason, timestamp, counters, and whether it was a run
   budget or a daily allowance), an unpriced-calls banner, and an empty-telemetry hint that
   names the three things to check.
8. **Run selector** — "all runs" plus each `run_id`, marking breached runs.
9. **Auto-refresh** every 3 s while the page is open.

## 6. Extending

- **New provider** — nothing to change here; add a `custom_rules` entry to `pricing.json`.
- **Currency** — the dashboard prints `$`. For another currency, format from
  `pricing.json.currency` and pre-convert prices in that file; do not convert at display
  time, or the number stops matching the approval.
- **Persistent history** — the NDJSON files are the history. To keep more than one
  project, point `RECOST_LOCAL_DIR` at a shared directory and use distinct `project_id`s.
- **Alerting** — read `breach.json` from your CI/agent loop; do not add network calls to
  the dashboard.

## 7. Rebuilding it from scratch

If the dashboard is lost and must be regenerated, the minimum viable version is:

1. `http.server.ThreadingHTTPServer` on `127.0.0.1`.
2. Read every `*.jsonl` under `recost_local_dir()`, parse, filter by
   `environment == "run:<id>"`.
3. Sum `requestCount` and `requestCount × price` per `(provider, endpoint)`.
4. Serve one HTML page that `fetch`es `/api/state` every 3 s and renders a table.
5. `webbrowser.open(...)` on start.

Everything else — gauges, sparkline, banners — is presentation. The two non-negotiables are
**calls** and **cost**, per endpoint, compared against the approved ceiling.
