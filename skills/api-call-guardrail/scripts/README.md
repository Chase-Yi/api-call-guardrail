# Guardrail code templates

These templates target Python and TypeScript/JavaScript projects. Every
executable example for this skill lives in this folder. The agent should copy or
adapt these templates for the project under guardrail; it should not inline a
second implementation in `SKILL.md`.

## Mandatory scan toolchain

Run once per project, from the project root, before the first guarded scan:

```bash
python scripts/setup_scan_tools.py --root . --yes
python scripts/setup_scan_tools.py --root . --check
```

The installer writes only under `.api-guardrail/tools/` (git-ignored) and pins:

- Semgrep `1.187.0` in a project-local virtual environment;
- dependency-cruiser `18.9.0`;
- TypeScript `5.9.3` as the required AST parser (dependency-cruiser itself has
  no TypeScript parser).

`--yes` is required because setup uses network access. `scan_api_calls.py` runs the same
installer automatically on first use; pass `--no-auto-setup` to fail closed instead. Scans fail
closed when an engine is missing, broken, or version-mismatched. `--check` is read-only and
prints the status JSON. Semgrep 1.187.0 requires Python 3.10–3.13: pass `--python <path>` (or
set `API_GUARDRAIL_PYTHON`) when the default interpreter is newer. dependency-cruiser 18.9.0
requires Node 22, 24, or >=26: pass `--node <path>` / `API_GUARDRAIL_NODE`, or let setup
download portable Node 22 under `.api-guardrail/tools/runtimes/`. The orchestrator invokes the
Python AST, Node AST, and dependency-cruiser channels as explicit runtime subprocess calls
using those compatible binaries; it never falls back to regex-only scanning. PATH tools are
rejected unless `--allow-global-tools` is explicitly provided.

## Discovery scanner

Full onboarding scan:

```bash
python scripts/scan_api_calls.py --root . --phase init --update-registry
```

Incremental pre-run gate (changed files, untracked files, and commits since the
last recorded scan):

```bash
python scripts/scan_api_calls.py --root . --phase pre-run --incremental --update-registry
```

The orchestrator runs and merges four local channels:

1. Python `ast` + Python regex (`api_call_scanner.py`).
2. TypeScript/JavaScript AST via the TypeScript compiler + regex
   (`api_call_scanner.mjs`).
3. Semgrep AST-pattern matching (`semgrep_api_rules.yml`).
4. dependency-cruiser module/import graph.

It writes `.api-guardrail/scan/latest.json` with `found_by`, `verification`,
redacted snippets, enclosing functions, `module_dependencies`, runtime paths and
versions, and errors. A candidate is `confirmed` when at least two call evidence
sources agree on the same file/line/symbol; Semgrep-only candidates are retained
and marked. dependency-cruiser contributes module context only and is not a
call-level `found_by` value. `--summary` prints a short report; `--node` selects
the compatible Node scanner runtime; `--allow-global-tools` is an explicit
version-checked PATH escape hatch. A missing engine, incompatible runtime, or
`partial` scan is a hard stop.

Use the language scanners directly only for diagnosis:

```bash
python scripts/api_call_scanner.py --root . --json
node scripts/api_call_scanner.mjs --root . --json
```

They report env key names, candidate HTTP/SDK calls, enclosing functions, and
confidence. The output is only a candidate list. Read the enclosing function,
follow its callers, and confirm the transport before grouping an API type or
estimating calls. `UNREAD` does not prove a key is unused.

## Dashboard

```bash
python scripts/dashboard_template.py --root . --port 8787
```

The dashboard binds to `127.0.0.1`, reads `.api-guardrail/registry.json` and the
selected day's ledger, and keeps the EPAM dark/cyan liquid-glass presentation.
Use `--no-open` when the coding agent will give the URL to the user instead of
launching a browser. Use `--self-test` to read/write the isolated
`.api-guardrail/temp/selfcheck/` ledger for mock/self-check runs. Price and cost fields are always visible; an unknown price is
shown as `Unknown`, never as zero or omitted. Prices use the user's supplied unit
(`CNY`, `USD`, etc.) without conversion. The dashboard rereads the registry on
every refresh, so a price added later updates the cost without rerunning the program.

## Price calculation

`api_price.py` contains two deliberately separate calculation paths.

Ordinary request-priced APIs:

```python
from api_price import per_call_cost

cost = per_call_cost(0.12, 1500)  # 180.0
```

Token-priced LLM APIs:

```python
from api_price import llm_cost_from_tokens, llm_cost_from_text, estimate_tokens, to_per_million

# Prefer usage returned by the provider.
cost = llm_cost_from_tokens(1200, 300, 0.50, 1.50)

# If usage is unavailable, estimate from the actual prompt and completion text.
cost = llm_cost_from_text("the prompt text", "the completion text", 0.50, 1.50)

# Convert a user's per-1K or per-token price to a per-1M rate first.
input_per_million = to_per_million(0.0005, "1K")
```

Never call `per_call_cost` for an LLM token price, and never call
`llm_cost_from_tokens` for an ordinary per-request API.

## Python counter

Copy `api_call_counter.py` into the instrumented copy under
`.api-guardrail/temp/<project>-<time>/`, never into the user's original source tree.
Call the recorder in the one wrapper that actually sends the request:

```python
from api_call_counter import record_api_call

record_api_call("vendor::order_detail")

response = llm_client.chat.completions.create(...)
usage = response.usage
record_api_call(
    "llm::chat_completion",
    prompt_tokens=usage.prompt_tokens,
    completion_tokens=usage.completion_tokens,
    token_source="actual",
)
```

Read the daily total for reconciliation:

```python
from api_call_counter import read_day, total_calls

counts = read_day()          # {api_type: actual_calls} for local today
total = total_calls()        # integer total across all types
```

For local mock/replay/self-check runs, set `API_GUARDRAIL_SELF_TEST=1` (or pass
`--self-test` to the counter/dashboard). The counter writes and reads
`.api-guardrail/temp/selfcheck/daily/` instead of the real billable daily ledger; the dashboard
with `--self-test` reads the same sandbox. Never put mock rows into the real ledger.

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
recordApiCall("llm::chat_completion", {
  promptTokens: 1200,
  completionTokens: 300,
  tokenSource: "actual",
});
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
{"ts":"2026-11-29T10:16:02.123Z","type":"llm::chat_completion","n":1,"prompt_tokens":1200,"completion_tokens":300,"token_source":"actual"}
```

- Use the exact API type from `.api-guardrail/registry.json`.
- `llm_tokens` rows must record prompt and completion tokens; use provider usage when available,
  otherwise estimate from the actual text and mark the source `estimated`.
- Call the recorder immediately before each outbound attempt.
- Retries and failed attempts count once each.
- `n` is normally `1`; it exists only for an already-performed batch write. Token fields are
  per attempt, so a batch line with `n > 1` represents `n × tokens`.
- A non-empty `token_source` requires both prompt and completion token fields.
- Never write a secret value, request payload, or response body.
- Daily files accumulate; do not create per-run files.
