---
name: api-cost-guardrail
description: >
  Fail-closed cost guardrail for any project whose code path makes billable outbound API
  calls (LLM inference, data vendors, search, geocoding, SMS, payments, storage). Use this
  skill whenever an agent is about to RUN, TEST, DEBUG, ITERATE ON, or REFACTOR code that
  reaches a paid API; whenever a task involves loops, retries, batches, pagination, or
  concurrency over a paid endpoint; or whenever the user asks for call-count estimates,
  cost estimates, spend limits, budget alerts, or a local API monitoring dashboard.
  It combines static discovery of call sites with the `recost` Python SDK for runtime
  interception, then enforces a mandatory human confirmation gate, a runtime circuit
  breaker, and a local dashboard that opens after every run.
license: MIT
version: 1.0.0
---

# API Cost Guardrail

> **The rule:** no agent runs code that can reach a billable API until a human has seen a
> call-count and cost estimate and explicitly approved it — and no run finishes without a
> dashboard that shows what was actually spent.

This skill is stack-agnostic. The reference implementation is Python because `recost`
is a Python package, but the gate, the estimation math, and the dashboard work for any
language; §6 explains how to cover Node, JVM, Go, and shell entrypoints.

---

## 0. Why this exists

Agents iterate the way agents do: edit, run, read the output, edit again. When the path
being run reaches a billable API, every cycle re-bills every call — and nothing in the loop
says so. The dangerous version of this has a specific shape:

```
edit code  ->  run the full path  ->  read a log  ->  edit again  ->  run again
               ^ every cycle re-bills every call
```

Three properties make it invisible, and each one is addressed by this skill:

1. **Cost is not a number in the loop.** No estimate, no ceiling, no counter — so the loop
   has no brake.
2. **A "test run" is a production run.** The only path fast enough to validate a change is
   the one with real credentials and real billing.
3. **The blast radius is multiplicative.** Loops, retries and pagination turn a one-line
   change into thousands of calls, and the product is never written down.

Add a fourth factor that only exists in agent workflows: the loop runs far more often than
a human would run it, and each iteration is individually reasonable. Local decisions, global
cost. A per-run budget alone does not fix that — twenty small runs stay under twenty small
budgets. That is why this skill enforces **two** ceilings: one for the run, one for the day.

`references/00-failure-patterns.md` catalogues the recurring shapes in detail.

---

## 1. The seven laws

These are not suggestions. Violating any one of them invalidates the run.

| # | Law | What it forbids |
|---|---|---|
| 1 | **Discover before you run.** Static-scan the repository for outbound call sites before the first execution. | "I'll just run it and see." |
| 2 | **A price is never assumed.** A missing price blocks the run; it is never treated as `$0`. | Guessing a unit cost, or silently defaulting to zero. |
| 3 | **The estimate is an explicit arithmetic chain.** Every multiplier is named and sourced. | A single opaque "about $200" number. |
| 4 | **The numbers are shown before every run.** The agent prints the estimated call count and cost, waits for a go-ahead, then mints the approval itself — it never makes the user supply a budget, a cap, or a TTL. | Running without showing the estimate; or asking the user to do arithmetic or pick limits. |
| 5 | **Every run has a hard ceiling, and every endpoint has a daily one.** Cost and call ceilings are enforced in-process, before the HTTP request leaves the process. Daily allowances are shared across runs and reset at local midnight. | Soft warnings, post-hoc reporting, and "it's under budget" when it is the tenth run today. |
| 6 | **Every run ends with the dashboard.** Actual calls and actual cost are shown per endpoint. | "It probably worked." |
| 7 | **Re-confirm whenever scope changes.** New accounts, new endpoints, new model, new retry policy, new concurrency = new approval. | Reusing yesterday's approval for today's bigger run. |

Corollaries that agents get wrong most often:

- **Do not chain "just one more test run".** A second execution is a second billable event
  and requires a fresh estimate, even if the code change was one line. If the estimate is
  unchanged, say so explicitly and re-confirm; the approval token is bound to the plan
  hash, so editing the plan re-opens the gate.
- **Do not lower the ceiling to make a run pass.** Raising a ceiling is a user decision.
- **Do not raise a daily allowance to finish a batch.** That is the user's decision too;
  the correct move is to stop and ask, or to split the work across days.
- **Do not disable the runtime** (`GUARDRAIL_DISABLE=1`, deleting `guardrail_runtime`
  calls, setting `enabled: false`) to get past an error. That is the exact bypass the
  skill exists to prevent.

---

## 2. When this skill applies

**Engage the guardrail when any of these is true:**

- The repository contains an HTTP client call, an LLM SDK call, or a vendor SDK call
  (`requests`, `httpx`, `aiohttp`, `urllib3`, `openai`, `anthropic`, `boto3`,
  `google.genai`, `fetch`/`axios`, `RestTemplate`, `HttpClient`, `curl`, …).
- The task says *run*, *execute*, *e2e*, *integration test*, *smoke test*, *regression*,
  *batch*, *backfill*, *refresh*, *re-run*, *reproduce*, or *loop over*.
- The endpoint charges per request, per token, per record, per page, or per call.
- The user mentions cost, budget, quota, balance, billing, "how many calls", or rate limits.

**Do not engage it for:** pure refactors with no execution, unit tests that stub every
adapter, documentation-only changes, or repositories with no outbound network calls.
When unsure, **engage it** — law 1 is cheap, law 5 is not.

> Determining cost is a *runtime* question, but discovering *where* cost comes from is a
> *static* question. Do both. Static analysis finds the call sites; the runtime proves
> what actually fired.

---

## 3. Mental model

```
                    ┌──────────────────────────── static ────────────────────────────┐
                    │  guardrail.py scan    -> inventory.json (call sites + loops)    │
                    │  guardrail.py price   -> pricing.json  (USD per call)           │
                    │  guardrail.py limits  -> config.json   (daily caps per API)     │
                    │  guardrail.py estimate-> calls x unit price = money             │
                    └──────────────────────────────┬─────────────────────────────────┘
                                                   │  human confirms
                                                   ▼
                    ┌──────────────────────────── runtime ───────────────────────────┐
                    │  guardrail_runtime.start()                                      │
                    │    ├── recost.init()      -> telemetry (NDJSON, per run)        │
                    │    ├── daily ledger       -> today's calls per endpoint         │
                    │    ├── price guard        -> blocks request N+1 past this run's │
                    │    │                         ceiling OR past today's allowance  │
                    │    └── breach.json        -> hard stop, exit code 4             │
                    └──────────────────────────────┬─────────────────────────────────┘
                                                   ▼
                    ┌──────────────────────────── evidence ──────────────────────────┐
                    │  guardrail_dashboard  -> calls + cost + budget + daily usage    │
                    │  actual.json / report.md -> predicted vs actual                 │
                    └────────────────────────────────────────────────────────────────┘
```

**The cost equation this skill enforces:**

$$
\text{calls} = \prod_{i} \text{dimension}_i \times \text{calls per unit}
\qquad
\text{cost} = \sum_{e} \text{calls}_e \times \text{price}_e
$$

Every failure in this domain is a $\prod$ with at least one factor nobody measured, and an
accumulator nobody watched. Estimating the *first* factor only, on a single run only, is
how a routine-looking iteration turns a small per-call price into an unbounded total.

---

## 4. The protocol

| Phase | Command | Artifact | Gate |
|---|---|---|---|
| 1. Discover | `guardrail.py scan` | `.api-guardrail/inventory.json` | you know every call site and every loop around it |
| 2. Price | `guardrail.py price --set …` | `.api-guardrail/pricing.json` | zero unpriced endpoints on the run path |
| 2b. Allowance | `guardrail.py limits --set …` | `.api-guardrail/config.json` → `daily_limits` | every billable endpoint has a daily cap |
| 3. Estimate | `guardrail.py estimate --plan …` | `.api-guardrail/estimates/*.json` | exit code 0 (not 3), no daily-cap warnings |
| 4. Confirm | `guardrail.py confirm --plan …` | `.api-guardrail/approvals/<run_id>.json` | human typed/approved the number |
| 5. Run | `guardrail.py run --approval … -- <cmd>` | `logs/paid_api_runs/<run_id>/*` | exit code ≠ 4, dashboard opened |
| 6. Report | `guardrail.py report --run-id …` | `report.md` | predicted vs actual explained |

All commands are run from the repository root. Add `--root <path>` if the guardrail
scripts live outside the project (they usually do — see §5.1).

### Phase 1 — Discover

```bash
python scripts/guardrail.py init           # once per repository
python scripts/guardrail.py scan --top 40
```

`scan` returns three things, in this order of importance.

**1. A config → code map.** Every `.env*`, `*.yaml|yml|toml|ini|cfg|properties` and
settings file is indexed for URL-ish keys and endpoint names, then searched for the code
that *reads* each one. This is how a host that never appears as a literal in the source is
still traced to a line of code:

```
config key        host                      value                  defined at   read at
VENDOR_BASE_URL   api.example-vendor.com    https://api.…         .env:1       src/client.py:5
VENDOR_API_KEY    -                         ***redacted***         .env:2       src/client.py:6
billing_url       billing.example-vendor…   https://billing.…      settings.yaml:4   -
never read in code: billing_url
```

- Secrets (`*_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`) are detected but **never printed**.
- A key that is declared and never read is reported: dead config, or a code path you have
  not found yet. Both are worth telling the user.
- A URL literal in code and a key in `.env` that resolve to the same host are linked, so a
  misconfigured environment is visible before it is billed.

**2. A dangerous-code list.** Every call site gets a blast-radius score with reasons:

| Risk | Assigned when |
|---|---|
| `CRITICAL` | ≥2 nested loops, or loop + retry wrapper, or a helper called from loop depth ≥2 |
| `HIGH` | inside 1 loop, or under a retry wrapper |
| `MEDIUM` | ≥3 fan-out signals in the same file |
| `LOW` | none of the above |

Call-graph amplification is the part that catches people out: a call site with **no loop of
its own** is still `CRITICAL` when the function containing it is invoked from inside three
loops. The scanner follows that one hop, which is exactly where "but the call isn't in a
loop" surprises live.

**3. The raw inventory** (`inventory.json`) with enclosing loops, retry hints, URL literals
and fan-out signals (`--accounts`, `--limit`, `--batch`, `range(1000)`, `MAX_*`).

**Show the user the danger list before anything else.** It is the part of the report that
changes decisions. Then answer these four questions in writing before you estimate:

1. Which call sites are on the path I am about to run?
2. Which of them sit inside a loop, a retry wrapper, or a concurrency pool?
3. What are the *numeric* bounds of each loop, and where does each number come from
   (a flag, a config file, a row count, a constant)?
4. Which of those calls are billable, and which are free/internal? Internal and
   `localhost` calls are excluded by the runtime; billable ones are not.

If the scanner misses a call site — dynamic dispatch, a vendored SDK, a host assembled at
runtime from three config keys — add it manually to the plan and note the file and line.
**The inventory is evidence, not an oracle.** Report what it found and what it could not
prove.

### Phase 2 — Price

Price resolution order (highest authority first):

1. `.api-guardrail/pricing.json` → `overrides` (`provider::endpoint` → USD/call)
2. `.api-guardrail/pricing.json` → `custom_rules` (host + path prefix → provider/endpoint/price)
3. `recost`'s built-in registry — rough averages shipped with the SDK
4. **nothing → the endpoint is unpriced and the run is blocked**

recost's built-in numbers are *relative* estimates (e.g. "OpenAI chat ≈ 2¢/request"),
not that vendor's real price list. Treat anything sourced as `recost:builtin` as
**low-confidence**. When real money is at stake, replace it.

When a price is missing, **stop and ask the user**. Use this exact shape:

```
I cannot price these endpoints, so I cannot estimate this run:

  vendor::drug_detail        (host: api.example-vendor.com, path: /v2/drugs/detail)
  vendor::clinical_trials    (host: api.example-vendor.com, path: /v2/trials)

For each one, what is the real unit price in USD per request?
(If the vendor bills per record, per token, or per page instead, give me the
 unit and the average units per request and I will convert it.)

If you do not know, I will treat the run as blocked rather than assume zero.
```

Then record exactly what the user said:

```bash
python scripts/guardrail.py price --set "vendor::drug_detail=0.12" \
    --source "user-provided: vendor invoice 2026-11" --note "tier 2, 0.12 USD/record"
```

Never invent a price. Never round a price up "to be safe" and present it as fact —
state the band instead. Never let an unpriced endpoint reach `confirm`: `estimate`
returns exit code `3` and `confirm` refuses to run.

### Phase 2b — Set daily allowances

A run budget answers *"how much may this execution spend"*. A **daily allowance** answers
*"how much may this endpoint spend today, across every execution"*. The second one is what
stops an agent that re-runs the same command twenty times: each run stays under its own
ceiling, but the day does not.

Every billable endpoint on an active path needs a daily cap. Set it with the user — it is a
business decision, not a technical one:

```bash
python scripts/guardrail.py limits \
    --set "vendor::drug_detail=2000" \
    --set-usd "vendor::drug_detail=240" \
    --default-calls 5000 \
    --global-usd 250
```

Semantics:

| Field | Meaning |
|---|---|
| `per_endpoint["provider::endpoint"]` | cap for that endpoint only; overrides `default` entirely |
| `default` | cap applied to any endpoint without its own rule |
| `global` | cap across all endpoints combined |
| `max_calls` | hard call count for the local calendar day |
| `max_usd` | hard spend for the local calendar day |

- Counters reset at **local midnight**.
- Usage is recorded in an append-only journal,
  `.api-guardrail/ledger/daily-<YYYY-MM-DD>.jsonl`, so it is shared by every process and
  survives a crash.
- Enforcement happens **before** the request is sent. Crossing a cap raises
  `DailyLimitExceeded` (a subclass of `BudgetExceeded`) and **latches**: every subsequent
  call in that process raises immediately, so the program stops instead of limping on.
- `estimate` and `confirm` warn when a planned run would exhaust today's remaining
  allowance, so the human sees the collision before approving it.

Inspect what is left:

```bash
python scripts/guardrail.py limits      # configuration
python scripts/guardrail.py daily       # today's usage per endpoint vs cap
```

If a run is blocked by a daily cap, the only legitimate responses are: stop, reduce scope,
or ask the user to raise the cap. Never edit the ledger by hand and never raise the cap
unilaterally.

### Phase 3 — Estimate

Write a **plan file** (JSON). The plan is the single source of truth for scope; its hash
is bound into the approval.

```json
{
  "version": 1,
  "name": "nightly full refresh",
  "entrypoint": "src/run_batch.py --input payloads.json",
  "currency": "USD",
  "notes": "full refresh of all accounts after the vendor schema change",
  "dimensions": [
    {"name": "accounts",   "count": 3,   "source": "--accounts / config.yaml accounts[]"},
    {"name": "payloads",   "count": 500, "source": "payloads.json (500 lines)"},
    {"name": "retries",    "count": 3,   "source": "tenacity stop_after_attempt(3)"},
    {"name": "dimensions", "count": 1,   "source": "src/graph.py: DIMS loop (1 item today)"}
  ],
  "endpoints": [
    {"provider": "vendor", "endpoint": "drug_detail", "calls_per_unit": 1}
  ],
  "contingency_pct": 20
}
```

Rules for `dimensions`:

- **One entry per independent multiplier.** If two loops nest, they multiply.
- **`source` is mandatory.** A number without provenance is a guess.
- **Retries are a dimension.** If a 5% failure rate triggers a second attempt, the
  expected call count is `1.05 ×`, and the worst case is `× attempts`.
- **Pagination is a dimension.** `pages_per_record` is usually the factor that turns a
  "small" backfill into a five-figure invoice.
- **Concurrency is not a dimension** for call count, but it is for blast radius — a
  runaway loop at `--max-concurrent 8` burns 8× faster. Say so in `notes`.

Then:

```bash
python scripts/guardrail.py estimate --plan .api-guardrail/plans/nightly.json
```

The command prints the chain and the per-endpoint table and fails with exit code `3`
if anything is unpriced. Show the rendered table to the user **verbatim** — do not
summarise it into a sentence.

Expect to iterate on the plan with the user. Each iteration is cheap; each unapproved
run is not.

### Phase 4 — Show the numbers, then mint the approval

**The agent is the operator.** It does not ask the user for a budget, a ceiling, a daily
cap, a TTL, or any other parameter. It derives all of them, mints the approval itself, and
shows the user exactly two things: *what this run will cost* and *what it is allowed to
cost*. The user's only job is to say go or no-go.

`confirm` is therefore non-interactive by default. One call does all of this:

- re-computes the estimate (never trusts a stale file),
- sets the hard ceiling to the high band (expected × 1.5, or × 1.2 if that is higher),
- **seeds a daily cap of 2× this plan for every endpoint that has none** — it never lowers
  or replaces an existing cap,
- records `approved_by`, the method, the plan hash, the price-catalog hash, and an expiry,
- writes `.api-guardrail/approvals/<run_id>.json`.

```bash
python scripts/guardrail.py confirm --plan .api-guardrail/plans/nightly.json
```

Present this to the user, verbatim (it is what `estimate` prints, plus the ceiling):

```
## Paid API run — confirmation

| | |
|---|---|
| what will run | `src/run_batch.py --input payloads.json` |
| endpoints | `vendor/drug_detail` @ $0.12/call |
| multiplier chain | accounts 3 × payloads 500 × retries 3 = 4,500 units |
| **expected calls** | **4,500** |
| **expected cost** | **$540.00** |
| band | $432.00 – $810.00 |
| hard ceiling | $810.00 / 4,500 calls |
| daily cap | vendor::drug_detail 9,000 calls / $1,080.00 (seeded, resets at midnight) |
| prices from | user-provided invoice 2026-11 |
| dangerous code (from scan) | `src/client.py:10` — helper called from loop depth 3 |

Proceed? (yes / reduce scope / cancel)
```

Then stop and wait. **Do not run until the user answers.** On "reduce scope", edit the plan,
re-run `estimate`, and present the new table — the plan hash changes, so the old approval
dies automatically. On "cancel", delete the approval.

`--strict-human` exists for teams that want a human to type the amount on a TTY. It is not
the default and an agent should not request it.

Never ask the user to:
- choose or confirm a ceiling, budget, cap, or TTL — derive them and show them;
- do arithmetic on your behalf — the table must already contain the totals;
- re-supply a price you already recorded — read it back out of `pricing.json`.

Asking for a **price** the catalog does not contain is different and expected: that is data
only the user has. Asking for a **limit** is not.

### Phase 5 — Run, then report

```bash
python scripts/guardrail.py run \
    --approval .api-guardrail/approvals/run-20261128-101500-ab12.json \
    -- python src/run_batch.py --input payloads.json
```

`run` validates the approval against the *current* plan and price catalog, injects the
budget into the child environment, executes it, then:

1. writes `logs/paid_api_runs/<run_id>/actual.json`,
2. prints predicted vs actual per endpoint,
3. **opens the local dashboard in the browser.**

Report to the user with the actual numbers, not a stack trace. Use
`guardrail.py report --run-id …` to produce the markdown artifact.

If the child must be launched some other way (a test runner, an IDE, a container),
export the environment instead and run normally:

```bash
# prints GUARDRAIL_RUN_ID=... GUARDRAIL_APPROVAL=... GUARDRAIL_MAX_USD=...
eval "$(python scripts/guardrail.py run --approval .api-guardrail/approvals/run-….json --export-env)"
python -m pytest tests/e2e -k paid
python scripts/guardrail.py report --run-id "$GUARDRAIL_RUN_ID"
```

(On PowerShell, pipe the same output through `ForEach-Object { $k,$v = $_ -split '=',2; Set-Item "env:$k" $v }`.)

---

## 5. Instrumentation

### 5.1 Where the guardrail lives

Keep the guardrail scripts in a neutral place so several repositories can share them:

```
<repo>/                       <- project under guardrail
  .api-guardrail/             <- config, pricing, inventory, plans, approvals
  logs/paid_api_runs/         <- one directory per run
  tools/api-cost-guardrail/   <- this skill (vendored or submodule)
```

Run `python tools/api-cost-guardrail/scripts/guardrail.py --root . <command>`, or copy
`scripts/` into `scripts/` for a single-repo setup (the commands in this document assume
that).

### 5.2 Python — the application under test

Add one import at the entrypoint, before any HTTP client is constructed:

```python
# src/run_batch.py (top of file)
import guardrail_runtime as guardrail
guardrail.start()
```

`sys.path` note: either install the skill's `scripts/` directory on `PYTHONPATH`, or add:

```python
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools/api-cost-guardrail/scripts"))
import guardrail_runtime as guardrail
guardrail.start()
```

What `start()` does:

- loads `.api-guardrail/{config,pricing}.json`,
- **refuses to start** when `require_approval` is on and no approval exists,
- calls `recost.init(...)` in local file mode with `environment="run:<run_id>"`, so every
  telemetry window is attributable to this run,
- wraps `urllib3`, `httpx`, and `aiohttp` **in front of** recost's own patches,
- prices each request before it is sent and raises `BudgetExceeded` when the ceiling is
  crossed,
- writes `runtime.json` at exit.

Zero-touch option for code you cannot edit — drop a `sitecustomize.py` in the repository
root and launch with `PYTHONPATH=.`:

```python
# sitecustomize.py  (only active when the repo root is on PYTHONPATH)
import os
if os.environ.get("GUARDRAIL_AUTOINSTRUMENT") == "1":
    try:
        import guardrail_runtime as guardrail
        guardrail.start()
    except Exception as exc:      # never break the host program on a guardrail bug
        print(f"[guardrail] auto-instrument skipped: {exc}")
```

### 5.3 Calls the interceptor cannot see

Some traffic never reaches `urllib3`/`httpx`/`aiohttp`:

- SDKs using a custom transport (gRPC, HTTP/2-only, native extensions)
- vendor CLIs shelled out via `subprocess`
- message queues that fan out to workers in another process
- browser or mobile clients

For these, meter explicitly at the boundary:

```python
import guardrail_runtime as guardrail

for drug in drugs:
    guardrail.track("vendor::drug_detail", n=1)     # priced + ceiling-enforced
    result = legacy_vendor_client(drug)             # opaque transport
```

`track()` uses the same price catalog and the same ceiling, so it fails closed in the
same way. A subprocess that performs paid work must start its own guardrail (export the
same `GUARDRAIL_RUN_ID` and `GUARDRAIL_APPROVAL` to it).

### 5.4 Non-Python stacks

The gate, the plan format, the SQL-free JSON artifacts, and the dashboard are
language-neutral. Only the interception layer changes:

| Stack | Runtime interception |
|---|---|
| Node / TypeScript | `@recost-dev/node` — `init()` patches `fetch`/`http`/`https`; mirror `environment = "run:<run_id>"` and write to the same NDJSON shape |
| JVM | wrap the shared `RestTemplate`/`HttpClient` bean in an interceptor that calls the same ceiling logic |
| Go | wrap `http.RoundTripper` |
| Anything with a gateway | price at the gateway, then reconcile with `guardrail.py report` |

If no SDK exists, you still **must** run Phases 1–4 and 6. Between the approval and the
report, add a counter: the smallest honest thing is a single function that increments a
per-endpoint counter, compares it with the approved ceiling, and raises.

---

## 6. Agent integration contract

Any coding agent — Copilot, Claude Code, Codex, Cursor, an in-house loop — must implement
these three operations and nothing more.

### 6.1 Tool definitions

```jsonc
// 1. Discover: where can this repository spend money, and what is dangerous?
scan_api_usage({
  "root": "."
}) -> {
  "dangerous": [{"risk": "CRITICAL", "id": "API-0003", "location": "src/client.py:10",
                 "host_or_config": "VENDOR_BASE_URL -> api.example-vendor.com",
                 "why": ["3 nested loops in caller", "retry wrapper"]}],
  "config_map": [{"key": "VENDOR_BASE_URL", "host": "api.example-vendor.com",
                  "defined_at": ".env:1", "read_at": ["src/client.py:5"]}],
  "unread_config_keys": ["billing_url"]
}

// 2. Estimate: what will this run cost, and will a daily cap stop it?
estimate_api_cost({
  "plan": "<path to plan.json or inline plan object>"
}) -> {
  "calls_total": 4500,
  "usd_expected": 540.00,
  "usd_high": 810.00,
  "unpriced": [{"provider": "...", "endpoint": "..."}],
  "daily_warnings": ["vendor::drug_detail: today's allowance has 120 of 2000 calls left"],
  "table_markdown": "| ... |"        // show verbatim
}

// 3. Mint: non-interactive. Call it after showing the table and getting a go-ahead.
//    No limits are passed in -- the tool derives the ceiling and seeds missing daily caps.
confirm_api_cost({
  "plan": "<same plan>",
  "user_reply": "<the user's exact words, for the audit trail>"
}) -> { "approval_path": ".api-guardrail/approvals/run-….json", "run_id": "run-…",
        "max_usd": 810.00, "max_calls": 4950, "seeded_daily_caps": ["vendor::drug_detail"] }

// 4. Execute once under the approval, then surface the dashboard.
run_under_guardrail({
  "approval_path": ".api-guardrail/approvals/run-….json",
  "command": ["python", "src/run_batch.py", "--input", "payloads.json"]
}) -> { "exit_code": 0, "calls": 4500, "usd": 540.00, "breached": false,
        "daily": {"vendor::drug_detail": {"calls": 4500, "cap": 9000}},
        "dashboard_url": "http://127.0.0.1:8787/" }
```

Implement them as thin wrappers over `guardrail.py scan|estimate|confirm|run` so the CLI
stays the single source of truth. `confirm` takes no limit arguments by design — if the
agent can pass a budget, it can also pass a bad one.

### 6.2 Conversation protocol

1. **Announce the gate.** "This path calls a paid API. I'll measure it before executing anything."
   Never run first and estimate afterwards.
2. **Lead with the dangerous code.** The scan output (file:line, risk, why) is the part
   that changes the user's mind; put it before the price table.
3. **Ask only for prices you do not have**, using the wording in Phase 2. Never ask for a
   ceiling, a cap, a budget, or a TTL — derive them and show them.
4. **Show the table verbatim** (Phase 4), with the totals already computed. If the user
   would have to add or multiply anything, the table is wrong.
5. **Wait.** Do not continue on silence, on a previous approval, or on an unrelated
   "looks good".
6. **Mint the approval yourself** (`confirm`, non-interactive) and run exactly once. One
   approval = one execution; a second execution needs a second showing.
7. **Report the outcome with numbers.** Calls, cost, delta vs estimate, remaining daily
   allowance, and the dashboard URL. "It passed" is not a report.

### 6.3 Anti-patterns (each one is a policy violation)

| Anti-pattern | Why it is wrong |
|---|---|
| "It's only a test, I'll estimate after" | The test is the bill. |
| `--yes` or any flag used to avoid showing the estimate | The showing is the gate. |
| Asking the user "what budget should I set?" | The agent derives it from the estimate. |
| Treating an unpriced endpoint as free | Law 2. It is blocked, not free. |
| Removing `guardrail.start()` to clear an error | That is the bypass this skill exists to prevent. |
| Raising `max_usd` to finish a run | Only the human may change the ceiling. |
| Raising a daily cap, or deleting the ledger, to finish a run | The day is the budget; only the human may change it. |
| Reporting "the run succeeded" | Report calls, cost, and delta. Success is a cost statement. |
| Running a batch at `--max-concurrent 8` to "save time" | Multiplies spend rate; needs explicit approval. |
| Editing the plan after approval | The plan hash voids the approval — by design. |

---

## 7. Runtime behaviour reference

| Condition | Behaviour |
|---|---|
| No approval, `require_approval: true` | `ApprovalRequired` at `start()`; process never reaches the API |
| Approval present but plan edited | `run` refuses (`plan_sha256 mismatch`), exit code 2 |
| Approval present but prices changed | `run` refuses (`prices_sha256 mismatch`), exit code 2 |
| Approval expired | `run` refuses, exit code 2 |
| Cost crosses `max_usd` | request blocked, `budget_exceeded`, `breach.json` written, exit 4 |
| Calls cross `max_calls` | same as above |
| Per-endpoint daily cap reached | `DailyLimitExceeded`, every later call blocked (latched), `breach.json` with `kind: "daily_limit"`, exit 4 |
| Global daily cap reached | same as above, across all endpoints |
| Endpoint has no price, `block_unpriced: true` | `UnpricedCall` on the first attempt |
| `GUARDRAIL_ALLOW_UNPRICED=1` | unpriced calls counted as $0 with one loud warning |
| `GUARDRAIL_DISABLE=1` | fully inert — a deliberate, audited choice only |
| `on_breach: "exit"` | `os._exit(4)` after writing the snapshot (batch jobs) |

Exit codes:

| Code | Meaning |
|---|---|
| `0` | clean |
| `2` | gate blocked (no/invalid approval) |
| `3` | unpriced endpoint |
| `4` | budget, call, or daily allowance ceiling breached |
| other | the child process's own exit code |

---

## 8. Dashboard

`guardrail.py run` opens it; `guardrail.py dashboard --run-id …` re-opens it later.

It reads three things and nothing else:

- recost local telemetry — `$RECOST_LOCAL_DIR/*.jsonl`, default `~/.recost/local-telemetry/`
- `logs/paid_api_runs/<run_id>/{approval,actual,manifest,runtime,breach}.json`
- `.api-guardrail/pricing.json`

It shows: total calls and cost vs the approved ceiling, per-endpoint calls/cost/share/
errors/p95, a per-window call histogram, today's daily allowance per endpoint (used, cap,
remaining, usage bar), and a breach banner when one fired. It binds to `127.0.0.1` only and
makes no outbound requests of its own.

If the telemetry is empty after a run, in this order:

1. did the entrypoint import `guardrail_runtime` and call `start()`?
2. did the program actually make an outbound call (not a cached/fixture path)?
3. is the client one of `requests`/`httpx`/`aiohttp`? if not, use `guardrail.track()`;
4. is the host excluded by `exclude_hosts` / `exclude_patterns`?
5. is `project_id` in `config.json` the same one the runtime used (it is the NDJSON filename)?

---

## 9. Checklists

### Before the first run

- [ ] `guardrail.py init` executed; `config.json` has the right `project_id` and `logs_dir`
- [ ] `guardrail.py scan` executed; config → code map reviewed; every `CRITICAL`/`HIGH`
      call site reported to the user with file:line and reason
- [ ] every billable endpoint on the run path has a price with a `source`
- [ ] `estimate` exits `0`, not `3`, and prints no daily-allowance warnings
- [ ] the plan's `dimensions` each carry a `source`
- [ ] the user was shown the confirmation table (expected calls, expected cost, ceiling,
      daily cap) and answered go / reduce / cancel
- [ ] `confirm` minted an approval; daily caps were seeded for endpoints that had none
- [ ] the application imports `guardrail_runtime` and calls `start()`
- [ ] a deliberately tiny scope (1 account / 1 payload) was offered as the alternative

### After every run

- [ ] dashboard opened and read
- [ ] actual calls vs predicted calls explained (delta > 30% needs a reason)
- [ ] actual cost vs approved ceiling stated
- [ ] today's daily usage vs daily caps stated (`guardrail.py daily`)
- [ ] any `breach.json` surfaced to the user, not buried
- [ ] unpriced endpoints reported, with a request for their price
- [ ] `report.md` written for any run that cost more than a trivial amount
- [ ] if the run will repeat, the plan and prices are committed so the next approval is fast

### Acceptance criteria for "the guardrail is installed"

1. Deleting the approval makes the program refuse to start.
2. Editing one line of the plan voids the approval.
3. Setting `--budget-usd 0.01` on a priced endpoint trips the breaker on the first call.
4. Setting `limits --set "provider::endpoint=3"` stops the fourth call of the day, even
   across separate processes.
5. The dashboard shows per-endpoint counts that match the vendor's own usage report.
6. `scan` finds every billable call site that the runtime later records (catch drift).

---

## 10. Reference map

| File | Read it when |
|---|---|
| `references/00-failure-patterns.md` | you need to explain to a human why this gate exists |
| `references/01-recost-sdk-facts.md` | wiring `recost`, debugging empty telemetry, checking what is intercepted |
| `references/02-discovery-playbook.md` | designing the static scan for an unfamiliar stack |
| `references/03-estimation-math.md` | building a multiplier chain for a complex pipeline |
| `references/04-gate-protocol.md` | implementing the approval / hash / expiry rules |
| `references/05-dashboard-spec.md` | extending or rebuilding the dashboard |
| `references/06-agent-adapters.md` | wiring this into Copilot, Claude Code, Codex, Cursor, CI |
| `assets/config.template.json` | scaffolding `.api-guardrail/config.json` |
| `assets/pricing.template.json` | scaffolding `.api-guardrail/pricing.json` |
| `assets/plan.template.json` | starting a run plan |
| `assets/agents-snippet.md` | pasting the rules into `AGENTS.md` / `copilot-instructions.md` |

---

## 11. One-paragraph summary for a human

> Before any code that can reach a billable API is executed, the agent scans the
> repository for call sites, prices every endpoint involved (asking you for any price it
> does not have), multiplies out the loop structure into an explicit call count, and shows
> you the arithmetic and the money. You approve a ceiling. The program then runs with two
> brakes: the request that would cross this run's ceiling is refused, and the request that
> would cross today's per-endpoint allowance is refused too — so twenty small re-runs
> cannot add up to one large bill. When it finishes a local dashboard opens showing exactly
> how many calls each endpoint received, what they cost, and how much of today's allowance
> is left. No approval, no run. No dashboard, no "done".
