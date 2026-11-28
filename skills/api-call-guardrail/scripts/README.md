# Guardrail code templates

These templates target Python and TypeScript/JavaScript projects. Every
executable example for this skill lives in this folder. The agent should copy or
adapt these templates for the project under guardrail; it should not inline a
second implementation in `SKILL.md`.

## Discovery scanner

```bash
python scripts/api_call_scanner.py --root .
python scripts/api_call_scanner.py --root . --json
```

The scanner combines a Python `ast` pass with a TypeScript/JavaScript regex pass.
It reports env key names, candidate HTTP/SDK calls, enclosing functions, and
confidence. It also lists `.env` names with their read sites, or `UNREAD` when
no source read was found. It never prints or exports secret values and never
prints source lines.

Its output is only a candidate list. Read the enclosing function, follow its
callers, and confirm the transport before grouping an API type or estimating
calls. `UNREAD` does not prove a key is unused.

## Dashboard

```bash
python scripts/dashboard_template.py --root . --port 8787
```

The dashboard binds to `127.0.0.1`, reads `.api-guardrail/registry.json` and the
selected day's ledger, and keeps the EPAM dark/cyan liquid-glass presentation.
Use `--no-open` when the coding agent will give the URL to the user instead of
launching a browser. Price and cost fields are always visible; an unknown price is
shown as `Unknown`, never as zero or omitted. Prices use the user's supplied unit
(`CNY`, `USD`, etc.) without conversion. The dashboard rereads the registry on
every refresh, so a price added later updates the cost without rerunning the program.

## Python counter

Copy `api_call_counter.py` into the instrumented copy under
`.api-guardrail/temp/<project>-<time>/`, never into the user's original source tree.
Call the recorder in the one wrapper that actually sends the request:

```python
from api_call_counter import record_api_call

record_api_call("vendor::order_detail")
response = client.post(url, json=payload)
```

Read the daily total for reconciliation:

```python
from api_call_counter import read_day, total_calls

counts = read_day()          # {api_type: actual_calls} for local today
total = total_calls()        # integer total across all types
```

Command line:

```bash
python scripts/api_call_counter.py record --type vendor::order_detail
python scripts/api_call_counter.py total --json
```

## Node.js counter

Use the ESM template directly:

```js
import { recordApiCall, totalCalls } from "./scripts/api_call_counter.mjs";

recordApiCall("vendor::order_detail");
const total = totalCalls();
```

`readDay()` returns the per-type object and `totalCalls()` returns the daily
total. Both use the same ledger rules as the Python template.

## HTTP fallback

When the project cannot append a local file, the running dashboard accepts one
record at a time:

```http
POST http://127.0.0.1:8787/api/record
Content-Type: application/json

{"type":"vendor::order_detail","n":1}
```

The file ledger remains the primary method. The dashboard request itself is not
an API call and must not be counted.

## Ledger contract

Each line is one JSON object in `.api-guardrail/daily/YYYY-MM-DD.jsonl`:

```json
{"ts":"2026-11-29T10:15:02.123Z","type":"vendor::order_detail","n":1}
```

- Use the exact API type from `.api-guardrail/registry.json`.
- Call the recorder immediately before each outbound attempt.
- Retries and failed attempts count once each.
- `n` is normally `1`; it exists only for an already-performed batch write.
- Never write a secret value, request payload, or response body.
- Daily files accumulate; do not create per-run files.
