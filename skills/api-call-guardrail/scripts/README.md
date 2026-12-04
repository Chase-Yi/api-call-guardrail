# Guardrail code templates

These templates target Python and TypeScript/JavaScript projects. Every
executable example for this skill lives in this folder. The agent should copy or
adapt these templates for the project under guardrail; it should not inline a
second implementation in `SKILL.md`.

## Install modes

Ask the developer through the host question tool before any setup:

- **A. Full initialization** — the scan toolchain, onboarding scan, registry,
  ledgers, dashboard, and runtime gates below.
- **B. Policy-only** — copy the project standard from
  `references/api-call-and-tool-calling-policy.md` into an existing agent markdown
  file:

  ```bash
  python scripts/install_mode.py apply --root . --mode policy-only --json
  python scripts/install_mode.py show --mode policy-only
  python scripts/install_mode.py status --root . --json
  ```

  Policy-only creates no `.api-guardrail/`, scans, ledgers, dashboard, or runtime
  counters. The helper preserves unrelated lines, is idempotent, and exits `3` when
  no existing agent markdown file is found; never create `AGENTS.md` silently.

## Mandatory 100-call execution ceiling

Before every run, estimate calls from the **actual invocation parameters** (CLI
arguments, env/config values, rows, pages, workers, retries) and show the
formula. Then instrument the disposable copy so it can make **at most 100
outbound API attempts in one process**:

- `api_call_counter.py` and `api_call_counter.mjs` reserve the attempt before
  writing the ledger.
- The 101st reservation writes `API-GUARDRAIL HARD STOP` to stderr and exits
  with `CALL_BUDGET_EXIT_CODE = 101`. Python uses `os._exit`; Node uses
  `process.exit`. Generated code cannot catch and continue.
- The budget covers every API type in the process and includes retries and
  failed attempts.
- User approval, a test key, a larger estimate, or a configuration change
  cannot raise it. Work above 100 calls must be split into separately reviewed
  executions; a stopped run is reported as partial/truncated.
- Call the one-shot recorder, or `beginApiCall` / `begin_api_call`, immediately
  **before** the request. Recording after the request is too late to prevent the
  spend. For token-priced calls, the post-response `finishApiCall` /
  `finish_api_call` attaches usage without consuming another budget slot. The
  `record` CLI is a one-shot diagnostic and does not maintain a cross-process
  budget; guarded programs must import the module functions.
- Pass the optional call-site label so the dashboard can put the count on the
  right source row (it never changes counting or the ceiling):
  `begin_api_call("llm::chat_completion", source="llm_chat.py:26")`,
  `beginApiCall("llm::chat_completion", { source: "llm_chat.ts:26" })`,
  `record_api_call("vendor::order_detail", source="src/vendor.py:42")`.

## Mandatory 100-tool-call execution ceiling

Agent tool/function-calling loops need a second budget. Wrap the instrumented
copy's central tool dispatcher with `tool_call_counter.py` or
`tool_call_counter.mjs` and record immediately before every tool execution,
retries included:

```python
from tool_call_counter import record_tool_call
record_tool_call("fetch_orders", source="src/agent.py:62")
```

```js
import { recordToolCall } from "./tool_call_counter.mjs";
recordToolCall("fetch_orders", 1, undefined, "src/agent.ts:62");
```

The 101st tool call writes `API-GUARDRAIL TOOL HARD STOP` and exits with
`TOOL_BUDGET_EXIT_CODE = 102` before the tool runs (`os._exit` / `process.exit`, so
it cannot be caught). Rows go to `.api-guardrail/daily/<day>.tools.jsonl` (or the
self-test ledger), never to the API-call ledger. The cap covers every tool,
retries and failures included, and cannot be raised by approval or configuration.

```bash
python scripts/tool_call_counter.py total --day 2026-12-02 --json
node scripts/tool_call_counter.mjs total --day 2026-12-02 --json
```

## Mandatory scan toolchain

Run once per project, from the project root, before the first guarded scan:

```bash
python scripts/setup_scan_tools.py --root . --yes
python scripts/setup_scan_tools.py --root . --check
```

The installer writes only under `.api-guardrail/tools/` (git-ignored), maintains
`.api-guardrail/.gitignore` for `tools/`, `scan/`, `temp/`, `daily/`, and `mocks/`,
and pins:

- Semgrep `1.187.0` in a project-local virtual environment;
- TypeScript `5.9.3` as the required AST parser for the TS/JS channel.

`--yes` is required because setup uses network access. The installer records a `provenance`
block in `tools/status.json` (PyPI, npm, nodejs.org), disables npm lifecycle scripts with
`--ignore-scripts`, and verifies the portable Node archive against the official pinned SHA-256
before extraction; a mismatch is a hard stop. `scan_api_calls.py` runs the same installer
automatically on first use; pass `--no-auto-setup` to fail closed instead. Scans fail closed
when an engine is missing, broken, or version-mismatched. `--check` is read-only and prints the
status JSON.

Env files are value-isolated: `env_names.py` is the approved names-only reader. Run
`python scripts/env_names.py --root . --json` or import `read_env_names`; it reads each env
file line by line, discards the value on that line, and returns only names, paths, and line
numbers. `api_call_scanner.py` uses the same function for its `env_declarations`, and the scan
report includes a `secret_isolation` block (`env_values_emitted: false`, `env_names_only: true`)
and never contains `.env` contents. The coding agent must use this reader (or the scan report's
names-only inventory) instead of opening `.env`. Semgrep 1.187.0 requires Python 3.10–3.13: pass `--python <path>` (or
set `API_GUARDRAIL_PYTHON`) when the default interpreter is newer. The TS/JS AST scanner
requires Node 22, 24, or >=26: pass `--node <path>` / `API_GUARDRAIL_NODE`, or let setup
download portable Node 22 under `.api-guardrail/tools/runtimes/`. The orchestrator invokes the
Python AST and Node AST scanners as explicit runtime subprocess calls
using those compatible binaries; it never falls back to regex-only scanning. PATH tools are
rejected unless `--allow-global-tools` is explicitly provided.

## Both channels, every scan

There is no project classification step. Every scan covers the **API-call channel** (Python
AST/regex, TypeScript/JavaScript AST/regex, Semgrep — cross-validated) and the **agent
tool-calling channel** (agent loops, tool definitions, paid handlers, loop limits). Always run
the orchestrator (`scan_api_calls.py`) so every channel runs, and report both results including
empty ones. If a scanner is uncertain, unsupported, or returns no findings, explore the codebase
manually (entrypoints, agent construction, tool registry and dispatcher, model client, SDK
wrappers, LSP references, lockfiles, one end-to-end model → tool → model trace). Record manual
evidence with `found_by: ["manual"]` and a confidence: agent loops go into the registry's
`agent_tool_calls` array, other paid loops into the API type's risk fields. A scanner miss is not
proof of absence.

## Policy-only install

`install_mode.py apply --mode policy-only` copies the marked block from
`references/api-call-and-tool-calling-policy.md` — the project's development and testing
standard for billable API calls and LLM tool calling (workflow, ceilings, bounds, tool billing,
waste prevention, tests, secrets, prices, counting, review checklist, deviation gate) — into one
existing agent markdown file. `install_mode.py show --mode policy-only` prints the exact text.
That reference contains no skill, script, scan, ledger, or dashboard instructions on purpose.

## Price book — user-supplied, asked once

```bash
python scripts/price_book.py set --root . --type vendor::order_detail \
    --amount 0.12 --unit CNY --json
python scripts/price_book.py set --root . --type llm::chat_completion \
    --mode llm_tokens --unit USD --input-per-million 0.50 \
    --output-per-million 1.50 --json
python scripts/price_book.py unknown --root . --type vendor::order_detail --json
python scripts/price_book.py show --root . --json
```

The helper stores `api_calls[].price`, `price_discovery`, and `price_history` in
`.api-guardrail/registry.json`. Ask every API type once at onboarding; never ask again before
every run. If the user updates a price, merge it immediately and refresh the dashboard without
a rerun. If the user answers `unknown`, record it and recommend that they ask the project
manager/owner for the real price. Never browse or search for a price, and never invent one.
A missing price never blocks a run; show `Unknown`.

## Names-only env reader

```bash
python scripts/env_names.py --root . --json
```

This is the approved way to inspect env files. It reads line by line, discards every value, and
returns only variable names, file paths, and line numbers. The Python API is
`from env_names import read_env_names`; `api_call_scanner.py` uses the same function. Never open
`.env` directly or print a value.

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
4. Agent tool/function-calling loops (`agent_tool_scanner.py`): frameworks, tool
   definitions, paid handlers, and explicit loop/tool-call limits. A loop that
   calls local wrappers (`ask_model()`, `fetch_order()`) instead of framework
   symbols is still detected when the body carries tool-call signals
   (`tool_calls`, `tool_call_id`, `role: "tool"`) and reaches a paid call; one
   level of local helper resolution is used and the site is labelled
   `hand-written-tool-loop`. A paginated paid batch loop without tool-call
   signals is not reported as an agent loop.

   **One risk point per `tools` place.** Anchor on the model call that receives
   the tool list (`tools=`, `bind_tools(...)`, a positional list passed to a
   local model helper). The inner `for call in ...tool_calls` dispatch loop and
   a bare `run_tool(...)`/`execute_tool(...)` call belong to the same place and
   are folded into the outer loop — never reported as extra sites. A name only
   becomes a tool definition when an agent call actually passes it as a tool
   list; plain data dicts are never tools. A handler is paid when it makes an
   HTTP/SDK call **or** tracks billing/charges/cost/price identifiers, so a
   local mock vendor still counts as a paid API tool.

   **Ask for every tool's backing API billing.** A loop finding is not complete
   until every tool reachable from the model has a recorded answer in
   `registry.tool_billing_checks` (`loop`, `tool`, `handler`, `billing` =
   paid/free/unknown, `api_type`, `asked_at`). Paid or unknown tools map to an
   API type and get the once-per-type price question. An unanswered tool blocks
   the run; a recorded `unknown` is treated as paid but does not block. The
   dashboard shows the answer per tool and warns with `tool_billing_gaps`.
   `tool_billing.py` automates the checklist:

   ```bash
   python scripts/tool_billing.py list --root . --json
   python scripts/tool_billing.py record --root . \
       --loop llm_tool_calling.py:107 --tool get_paid_weather \
       --handler llm_tool_calling.py:25 --billing paid \
       --api-type vendor::paid_weather
   python scripts/tool_billing.py gaps --root . --json   # exit 1 = do not run
   ```

It writes `.api-guardrail/scan/latest.json` with `found_by`, `verification`,
redacted snippets, enclosing functions, runtime paths and
versions, and errors. The `agent_tool_calls` block reports each loop's
`limit.status` (`bounded`, `bounded-by-loop`, `default-bounded`, `retry-only`,
`time-bounded`, `unbounded`, `unknown`), `risk`, and reachable paid tools;
`summary.paid_call_without_limit_count` must be 0 before a run. A candidate is `confirmed` when at least two call evidence
sources agree on the same file/line/symbol; Semgrep-only candidates are retained
and marked. `--summary` prints a short report; `--node` selects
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

## Dashboard — mandatory after every execution

```bash
python scripts/dashboard_template.py --root . --reuse
```

Run this immediately after every instrumented program exits, including failures and hard-stop
exits. `--reuse` always returns: it reuses an already-running dashboard for this project, or
starts one as a detached background process, waits for its health endpoint, opens the browser,
prints the URL and log path, and exits 0. The real dashboard uses port `8787`, the self-test
dashboard uses `8788`; the actual port is stored in `.api-guardrail/temp/dashboard.json`
(real) or `dashboard-self-test.json` (self-test) and reused after a restart. The page refreshes itself every 3 seconds, so `--reuse` does not open
another tab while a page is connected; if the page was closed, the next run reopens it. On
Windows the detached server uses `pythonw.exe` with `CREATE_NO_WINDOW`, so no console window
appears, and `SO_REUSEADDR` is disabled so two processes cannot bind the same port. On
macOS/Linux it uses `start_new_session=True` with redirected stdio, so no terminal window
appears and the parent shell can close safely. Do not leave it in a foreground terminal; use
`--stop` to terminate the dashboard when it is no longer needed. The default action opens a new
browser window/tab on the local URL. **Do not use `--no-open` for a guarded run**; it exists only
for automated tests and is rejected unless `--self-test` is active or
`API_GUARDRAIL_TEST_MODE=1` is explicitly set. If the OS browser cannot launch, open the printed
URL with the host agent's browser and say so. A URL in text is not a substitute for the panel.

The dashboard binds to `127.0.0.1`, reads `.api-guardrail/registry.json` and the selected day's
API and tool ledgers, and keeps the EPAM dark/cyan liquid-glass presentation. It has two
**separate** views: **API calls** (one row per source `file:line`, with calls/tokens/cost when
attributed) and **LLM tool calls** (one card per risk point: the model call that passes
`tools`, the tool names with paid/unknown marks, each tool's recorded billing answer and
price state, the loop limit, risk and recommendation; no API counts). A tool loop is never
nested under an API row. `registry.run_focus` highlights and
lists the target the user asked to run first, and other files follow; a `scope: "project"`
run shows every source in risk order. Ledger rows carrying `source` attribute exactly; rows
without it are marked `focus-inferred` or `type total (not source-attributed)`. The tool view
merges the scan report with the registry's `agent_tool_calls` array, so a loop the agent found
by hand still appears, labelled "manual code review"; a manual entry inside a scanner-found
loop range is folded into that finding. It displays **one table row per API source at every zoom level and viewport width**; the table
wrapper scrolls horizontally instead of collapsing into cards, so the page itself never
overflows. The table uses fixed columns and wrapped text. Test every change at multiple
viewport widths and zoom levels: no horizontal page overflow, squeezed text, or overlapping
fields is acceptable. The **Recorded day** dropdown contains only
dates with at least one recorded API call in this project and defaults to the latest recorded
date. Use `--self-test` to read/write the isolated `.api-guardrail/temp/selfcheck/` ledger for
mock/self-check runs. Price and cost fields are always visible; an unknown price is shown as
`Unknown`, never as zero or omitted. Prices use the user's supplied unit (`CNY`, `USD`, etc.)
without conversion. The dashboard rereads the registry on every refresh, so a price added later
updates the cost without rerunning the program.

## Mock fixtures — preflight, atomic save, fallback

```bash
python scripts/mock_fixture.py preflight --root .
python scripts/mock_fixture.py save --root . --name chat-verification.json \
    --input .api-guardrail/temp/verification-response.json --sanitize --json
```

Run `preflight` **before** the single production verification call. It creates and fsyncs a
probe file in `.api-guardrail/mocks/`, `.api-guardrail/temp/mocks/`, and the OS temp fallback;
if none is writable it exits `2` and the production call must not start. `save` writes a temp
file, fsyncs, atomically replaces the target, verifies the read-back hash and JSON, retries with
backoff, and falls back to the temp and OS directories. The `--sanitize` pass redacts sensitive
keys/headers and secret-like strings but preserves usage fields such as `prompt_tokens` and
`completion_tokens`; review the result before relying on it. If every destination fails, keep
the captured payload and retry the save. Never make a second production call to redo a fixture.

## Production keys: one call, then mock

For every production key, recommend and request an explicit choice before asking
for a price or run count:

1. **Accept (recommended):** make exactly one real production call after the
   explicit Run confirmation, verify authentication and the response shape, sanitize
   the response, save it under `.api-guardrail/mocks/` (git-ignored), record
   `verification_call_completed_at` and `mock_fixture` in `production_decision`, and
   switch development/tests to a local mock or replay path with
   `API_GUARDRAIL_SELF_TEST=1`. Later estimates use 0 production calls. Do not call
   production again for that task.
2. **Explicitly decline:** only a statement such as "I decline the one-call/mock
   recommendation; run N production calls per run" authorizes repeated production
   calls. Record `production_decision` in `.api-guardrail/registry.json`, and repeat
   `Production override recorded; hard cap remains 100 calls per execution.` before
   every estimate. Silence, "ok", or a previous approval is not a decline.

Sanitize fixtures before writing them: remove credentials, tokens, request
headers, personal data, and any production secrets. If the response cannot be
safely sanitized, do not store it; ask the user. Mock attempts must not enter the
real daily ledger. The 100-call hard stop applies to both test and production
keys, including a production override.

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

## Python counter and hard guard

Copy `api_call_counter.py` into the instrumented copy under
`.api-guardrail/temp/<project>-<time>/`, never into the user's original source tree.
For an ordinary per-call API, record immediately before the request:

```python
from api_call_counter import MAX_CALLS_PER_EXECUTION, record_api_call

record_api_call("vendor::order_detail")
response = client.get(...)
```

For an LLM/token-priced call, token usage is only known after the response. Use
the two-phase form so the attempt is counted before the request and the usage is
attached to the same attempt afterwards:

```python
from api_call_counter import begin_api_call, finish_api_call

attempt_id = begin_api_call("llm::chat_completion")
try:
    response = llm_client.chat.completions.create(...)
    usage = response.usage
    finish_api_call(
        attempt_id,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        token_source="actual",
    )
except Exception:
    finish_api_call(attempt_id, status="failed")
    raise
```

The `begin_api_call` event is the counted attempt. `finish_api_call` never
increments the count again; it attaches response-side tokens or a failure
status. If usage is unavailable, estimate tokens from the actual prompt and
completion text and pass `token_source="estimated"`.

`MAX_CALLS_PER_EXECUTION` is `100`. The 101st call is refused and the process
exits with `CALL_BUDGET_EXIT_CODE` (`101`); no caller can catch the exit and
continue to the vendor. Do not edit the constant or wrap it in a retry helper.

Read the daily total and budget state for reconciliation:

```python
from api_call_counter import read_day, total_calls, execution_call_count, remaining_call_budget

counts = read_day()                 # {api_type: actual_calls} for local today
total = total_calls()               # integer total across all types
used = execution_call_count()       # attempts reserved by this process
left = remaining_call_budget()      # 0..100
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

## Node.js counter and hard guard

Use the ESM template directly:

```js
import {
  MAX_CALLS_PER_EXECUTION,
  CALL_BUDGET_EXIT_CODE,
  recordApiCall,
  beginApiCall,
  finishApiCall,
  totalCalls,
  executionCallCount,
  remainingCallBudget,
} from "./scripts/api_call_counter.mjs";

recordApiCall("vendor::order_detail");

const attemptId = beginApiCall("llm::chat_completion");
try {
  const response = await llmClient.chat.completions.create({ ... });
  const usage = response.usage;
  finishApiCall(attemptId, {
    promptTokens: usage.prompt_tokens,
    completionTokens: usage.completion_tokens,
    tokenSource: "actual",
  });
} catch (error) {
  finishApiCall(attemptId, { status: "failed" });
  throw error;
}
const total = totalCalls();
```

`MAX_CALLS_PER_EXECUTION` is `100`; attempt 101 exits with
`CALL_BUDGET_EXIT_CODE` (`101`) before the ledger write. A `beginApiCall` start
event counts once; `finishApiCall` attaches post-response usage or failure
status without counting again. `readDay()` returns the per-type object and
`totalCalls()` returns the daily total. `executionCallCount()` and
`remainingCallBudget()` expose the per-process guard state. Both counters use the
same ledger and hard-cap rules as the Python template.

## HTTP fallback

When the project cannot append a local file, the running dashboard accepts one
record at a time:

```http
POST http://127.0.0.1:8787/api/record
Content-Type: application/json

{"type":"vendor::order_detail","n":1}
```

The file ledger remains the primary method. The dashboard request itself is not
an API call and must not be counted. HTTP accounting does **not** enforce the
100-call process ceiling and cannot attach response-side LLM usage; a program
using it must still run a local guard that stops before attempt 101, and
token-priced calls must use the local two-phase counter, or it must not start.

## Ledger contract

Each line is one JSON object in `.api-guardrail/daily/YYYY-MM-DD.jsonl`.

A one-shot per-call attempt:

```json
{"ts":"2026-11-29T10:15:02.123Z","type":"vendor::order_detail","n":1}
```

A two-phase LLM attempt, with the response usage attached after the request:

```json
{"ts":"2026-11-29T10:16:02.123Z","type":"llm::chat_completion","n":1,"event":"start","attempt_id":"0f5c..."}
{"ts":"2026-11-29T10:16:03.456Z","type":"llm::chat_completion","attempt_id":"0f5c...","event":"finish","status":"ok","prompt_tokens":1200,"completion_tokens":300,"token_source":"actual"}
```

- Use the exact API type from `.api-guardrail/registry.json`.
- Only a one-shot row or a `start` event counts as a call; a `finish` event
  attaches response-side usage and must not increment the count.
- `llm_tokens` calls use `beginApiCall`/`begin_api_call` before the request and
  `finishApiCall`/`finish_api_call` after the response. Use provider usage when
  available, otherwise estimate from the actual text and mark the source
  `estimated`. A failed request still gets a `finish` event with
  `status: "failed"`.
- Retries and failed attempts count once each.
- One instrumented process may write at most 100 attempt start rows; attempt 101 is refused and
  the process exits with code `101`.
- `n` is normally `1`; it exists only for a batch write. Token fields are per attempt, so a
  batch line with `n > 1` represents `n × tokens`.
- A non-empty `token_source` requires both prompt and completion token fields.
- The HTTP fallback records only one-shot rows; it cannot attach response-side
  LLM token usage. Use the file counter for token-priced calls.
- Never write a secret value, request payload, or response body.
- Daily files accumulate; do not create per-run files.
