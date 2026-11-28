# 04 — Gate protocol

The approval token is the main artifact of this skill. It must be small, verifiable, and
impossible to reuse for a different run.

## 1. Artifacts

```
.api-guardrail/
  config.json                     project + policy
  pricing.json                    unit prices (see §4)
  inventory.json                  output of `scan`
  plans/<name>.json               scope of a run
  estimates/<name>.estimate.json  rendered estimate (informational only)
  approvals/<run_id>.json         THE token
  runs/<run_id>/
    plan.json            copy of the plan, immutable
    approval.json        copy of the approval token
    manifest.json        command, cwd, host, start time
    runtime_started.json written by guardrail_runtime.start()
    runtime.json         per-endpoint attempts, written at exit
    breach.json          written only when the ceiling was crossed
    actual.json          reconciliation, written by `run`
    report.md            human-readable summary, written by `report`
  runs/api_call_log.jsonl
    one line per run: run_id, the window the program occupied (started_at, ended_at,
    duration_s), predicted vs actual calls and USD, and per endpoint {calls, usd}.
  Rewritten from the run directories by `run` and `report`; printed by `log`.
```

## 2. Approval schema

How a plan becomes, or fails to become, a run:

```mermaid
stateDiagram-v2
    [*] --> Estimated
    Estimated --> Shown: estimate printed to the user
    Shown --> Approved: human says go
    Shown --> Reduced: reduce scope
    Shown --> Cancelled: human cancels
    Reduced --> Estimated: plan edited, re-estimated
    Approved --> Running: guardrail.py run
    Approved --> Void: plan or prices changed
    Running --> Reported: process exits
    Running --> Breached: run ceiling or daily cap crossed
    Breached --> Reported
    Reported --> [*]
    Cancelled --> [*]
    Void --> [*]
```

```json
{
  "version": 1,
  "run_id": "run-20261128101500",
  "created_at": "2026-11-28T10:15:00Z",
  "expires_at": "2026-12-05T10:15:00Z",
  "approved_by": "user",
  "confirmation_method": "typed-amount",
  "pricing_mode": "cost",
  "plan_path": ".api-guardrail/plans/nightly.json",
  "plan_sha256": "9f2c…",
  "prices_sha256": "31ab…",
  "scope": {
    "units": 4500,
    "calls": 4500,
    "usd_low": 432.00,
    "usd_expected": 540.00,
    "usd_high": 810.00,
    "currency": "USD",
    "endpoints": [{"provider": "vendor", "endpoint": "order_detail", "calls": 4500}]
  },
  "budget": {"max_calls": 4950, "max_usd": 810.00, "on_breach": "raise"},
  "nonce": "c0ffee…",
  "guardrail_version": "1.0.0"
}
```

`pricing_mode` is `"cost"` or `"count-only"`. A count-only approval has the same shape with
three differences: `usd_low`, `usd_expected`, `usd_high` are `null`; `scope.unpriced_endpoints`
lists the endpoints with no price; and `budget.max_usd` is `null` while `budget.max_calls` is
**the number the user chose** (`confirm --count-only` refuses to run without it).

**`run_id` is the moment of approval.** It is `run-YYYYMMDDHHMMSS`, so runs sort
chronologically by name. Uniqueness is enforced by claiming `.api-guardrail/runs/<run_id>/`
atomically: a second approval in the same second becomes `…-2`, then `…-3`. Because a run id
becomes a directory name, every command that accepts one (`--run-id`, the `run_id` inside an
approval) validates it — no separators, no `..`, no trailing dot and no Windows device names
(`CON`, `NUL`, `COM1`…), so a project keeps working when it is moved between Windows and macOS.

## 3. Verification rules

`guardrail.py run` refuses (exit code 2) when **any** of these hold:

| Check | Failure message |
|---|---|
| file exists and parses | `approval not found` |
| `now < expires_at` | `approval expired at …` |
| `sha256(plan) == plan_sha256` | `plan changed after approval` |
| `catalog_sha256 == prices_sha256` | `price catalog changed after approval` |
| `approved_by` is non-empty | `approval has no approved_by field` |
| the command was launched through `run` (env injected) | child refuses at `start()` |

Design notes:

- **The plan hash, not the plan path.** Reformatting the file is fine; changing a number
  is not.
- **The price catalog is hashed too, including its currency/unit.** Discovering that the
  vendor raised its price — or changing USD to CNY — invalidates yesterday's approval,
  correctly, because the money or its unit changed.
- **Expiry defaults to 7 days.** A week-old approval for a mutable plan is a liability.
- **The nonce** makes two structurally identical approvals distinguishable in audit logs.

## 4. Pricing schema

```json
{
  "version": 1,
  "currency": "USD",
  "unpriced_policy": "block",
  "overrides": {
    "openai::chat_completions": {
      "usd_per_call": 0.043,
      "source": "user-provided: OpenAI price sheet 2026-11",
      "note": "gpt-5.1, 3.1k in / 0.9k out",
      "set_at": "2026-11-28T09:00:00Z"
    }
  },
  "custom_rules": [
    {
      "host_pattern": "api.example-vendor.com",
      "path_prefix": "/v2/orders/detail",
      "provider": "vendor",
      "endpoint": "order_detail",
      "usd_per_call": 0.12,
      "source": "user-provided: invoice 2026-11",
      "set_at": "2026-11-28T09:00:00Z"
    }
  ]
}
```

`currency` is the user's unit for every amount in this file (USD, CNY, credits, `¥`, ...).
It is set with `price --currency <unit>` and the dashboard prints it verbatim; the legacy
field name `usd_per_call` does not mean the amount was converted to USD.

`custom_rules` are also forwarded to recost as `ProviderDef(…, cost_per_request_cents =
usd_per_call × 100)`, so recost's telemetry and the guardrail agree on the provider name,
the endpoint category, and the price.

Resolution order: `overrides` → `custom_rules` → recost built-ins → **blocked**.

### Where prices are allowed to come from

| Acceptable | Not acceptable |
|---|---|
| An invoice or price sheet the user supplies | A number the agent remembers |
| The user's stated per-record price | "roughly like OpenAI" |
| A dated invoice line item | A generous round number |
| recost built-in (clearly labelled *rough*) for relative comparison only | recost built-in used as a budget figure |

Anything flagged `recost:builtin` must be shown to the user as low-confidence.

## 5. Confirmation methods

| Method | When | How it is recorded |
|---|---|---|
| `agent-delegated` **(default)** | the agent has shown the table and the user answered go | `confirm` runs non-interactively; `approved_by` defaults to `agent` |
| `typed-amount` | `--strict-human` on a TTY | the human typed the expected total |
| `ci-policy` | automated pipeline | a policy file pins the ceiling; `approved_by` = the policy id |

`confirm` takes **no limit arguments** in the normal path. It derives the ceiling (high
band), derives missing daily caps (2× this plan), and mints the token. If the agent can
pass a budget, it can also pass a bad one — so the tool does not expose that knob to it.
`--budget-usd` exists for a human tightening a ceiling, not for the agent loosening one.

The obligation that remains is conversational, not programmatic: the agent must have shown
the user the estimated calls, the estimated cost, the ceiling and the seeded daily cap, and
must have received a go-ahead. That is what `SKILL.md` §4 Phase 4 and §6.2 enforce.

## 6. Budget semantics

```json
"budget": {"max_calls": 4950, "max_usd": 810.00, "on_breach": "raise"}
```

- Defaults: `max_calls = expected × 1.1`, `max_usd = usd_high`.
- Count-only runs: `max_usd` is `null` and `max_calls` is whatever the user typed — there is
  no price to derive a cost ceiling from, so the call ceiling is the only brake.
- Checked **before** each request is sent, using the catalog price for that URL.
- The call that would cross a ceiling is blocked **and not counted**: the counters, the daily
  ledger and the run log only contain calls that were actually allowed out.
- Breach ⇒ `BudgetExceeded` raised, or `os._exit(4)` when `on_breach: "exit"`.
- `breach.json` records the reason, the counters, and the per-endpoint tally.

`on_breach` choice:

| Value | Use for | Behaviour |
|---|---|---|
| `raise` | libraries, services, tests | exception propagates; caller decides |
| `exit` | batch CLI jobs, notebooks | process terminates immediately with code 4 |

A retry decorator that catches broad exceptions can swallow `BudgetExceeded` and loop.
That is why `exit` exists — use it for any unattended batch job. The breaker also latches:
once tripped, every subsequent request raises without counting.

## 6b. Daily allowances

The run budget protects one execution. A daily allowance protects the *day*, which is a
different threat: an agent that re-runs successfully twenty times never trips a per-run
ceiling.

```json
"daily_limits": {
  "enabled": true,
  "default":  {"max_calls": 5000, "max_usd": 50.0},
  "per_endpoint": {
    "vendor::order_detail": {"max_calls": 2000, "max_usd": 240.0}
  },
  "global":   {"max_calls": 8000, "max_usd": 200.0}
}
```

| Rule | Applies to | Precedence |
|---|---|---|
| `per_endpoint["provider::endpoint"]` | exactly that endpoint | highest; replaces `default` entirely |
| `default` | any endpoint without its own rule | middle |
| `global` | all endpoints combined | always evaluated in addition |

Semantics:

- **Key format** is `provider::endpoint` — the same key used by `pricing.json` overrides.
- **Reset** is local midnight. The date string is `datetime.now().date().isoformat()`.
- **Storage** is `.api-guardrail/ledger/daily-<date>.jsonl`, append-only, one line per
  accepted call: `{"t":"…","k":"provider::endpoint","u":0.12,"r":"run-…"}`.
  Append-only means no locking, crash-safe, and shared by every process on the machine.
- **Check order** in the runtime is: priced? → daily allowance? → count the call → run
  ceiling. A call rejected by the daily rule is never counted and never sent.
- **Latching**: crossing any cap sets `DailyLimitExceeded` and blocks *all* further calls in
  that process, including endpoints with remaining allowance. Failing loudly and early is
  the point; a partially-permitted batch is worse than a stopped one.
- **Exit code 4** and a `breach.json` with `"kind": "daily_limit"`.

CLI:

```bash
python scripts/guardrail.py limits --set "vendor::order_detail=2000"
python scripts/guardrail.py limits --set-usd "vendor::order_detail=240"
python scripts/guardrail.py limits --default-calls 5000 --global-usd 250
python scripts/guardrail.py limits --clear "vendor::order_detail"
python scripts/guardrail.py limits --disable      # emergency only, user decision
python scripts/guardrail.py daily                 # today's usage vs caps
```

`estimate` and `confirm` both print a warning when a plan would exhaust the remaining
daily allowance, so the collision surfaces before the run rather than at call 9,000.

### Choosing a cap

A useful starting point is `2 × the largest legitimate daily volume` for that endpoint.
Caps are a business decision: present the measured daily volume from `guardrail.py daily`
and let the user pick. Never invent one, and never raise one on your own initiative.

## 6c. Protection is verified, not assumed

An approval only matters if something inside the process enforces it. `guardrail.py check`
verifies that, and answers one question: *will this program actually be limited?*

| Check | Fails when |
|---|---|
| config | `.api-guardrail/config.json` is missing |
| runtime wired | no application file both imports `guardrail_runtime` and calls `start()`; for Node, no file references `guardrail.cjs`/`guardrail.mjs` and calls `init()` |
| recost installed | `recost` is not importable in this interpreter |
| http client | none of `requests`/`urllib3`/`httpx`/`aiohttp` is installed |
| prices recorded | no endpoint has a real price |
| daily caps | no daily rule is configured and no default is set |

Exit codes that back it up:

- `run` exits `5` **before executing** when the program never imports the runtime and calls
  `start()`/`init()` (a comment or a telemetry-only SDK import does not count).
- `run` exits `5` **afterwards** when the child never wrote `runtime_started.json`, and it
  marks the run `"protected": false` in `actual.json`. A zero-call run still writes that
  file, so its absence always means `start()` never ran.
- `run` exits `2` before executing when the approval's budget or expiry is malformed; both
  runtimes repeat that validation when they are launched from an exported environment.

`--allow-uninstrumented` exists for a deliberate, non-billable check. It does not make the
run protected; it only skips the refusal.

## 7. Multi-run and CI usage

**Several runs, one plan.** Each `confirm` mints a new `run_id`. Never reuse an
`approval.json` across executions; the run directory would overwrite its own evidence.

**Parallel workers.** Export the same approval to each worker — the ceiling is *global to
the budget*, but each process holds its own counter, so a 4-worker fan-out can spend 4×
the ceiling before any single worker trips. For fan-out jobs either:

- set each worker's `GUARDRAIL_MAX_USD` to `ceiling / workers`, or
- route all workers through one gateway that enforces the shared ceiling.

The daily journal is append-only and shared, but there is **no cross-process lock**: each
worker reads the day's ledger when it starts, so workers launched together can each see the
same remaining allowance and collectively overshoot a daily cap. Treat the daily cap as an
upper bound for one process at a time; budget fan-out per worker, or use a gateway.

**CI.** Commit `pricing.json` and the plan; run `estimate` as a required check with a hard
budget for the repo; fail the job when the estimate exceeds the policy ceiling. Example:

```yaml
- name: Cost gate
  run: |
    python tools/api-cost-guardrail/scripts/guardrail.py --root . estimate --plan ci/plan.json --json > est.json
    python - <<'PY'
    import json, sys
    est = json.load(open("est.json"))["estimate"]
    limit = 250.0
    if est["usd_high"] > limit:
        sys.exit(f"estimate {est['usd_high']:.2f} exceeds CI ceiling {limit:.2f}")
    PY
```

## 8. Audit and revocation

- Every artifact is JSON with an ISO timestamp; `.api-guardrail/runs/` is the audit log.
- To revoke: delete or move `approvals/<run_id>.json`, or edit the plan (hash changes).
- `build_approval` records `guardrail_version`; after upgrading the skill, old approvals
  remain valid for their plan but should be re-minted if the schema changed.

## 9. Threat model (what this does and does not stop)

**Stops:** an agent re-running an expensive path; an honest underestimate; a price that
changed; a plan edited after approval; runaway retries; unpriced endpoints silently
costing money.

**Does not stop:** a malicious developer (they can edit code); a vendor that bills
asynchronously beyond the request count (e.g. per-record storage); an endpoint whose true
cost depends on response content (LLM output length beyond the p90 you assumed); traffic
that bypasses all four patched HTTP symbols without `track()`.

Say this out loud when you present the gate. It is a guardrail, not a guarantee.
