# api-cost-guardrail

**A skill that teaches any coding agent to prove what a program will cost before it runs it — and to prove what it did cost afterwards.**

Built on the [`recost`](https://pypi.org/project/recost/) Python SDK for runtime interception, wrapped in a two-level spend brake, a parameter-free approval flow, and a local dashboard that opens after every run.

```mermaid
flowchart LR
    A["scan<br/>config to code, danger score, keys"] --> B["price<br/>USD for one API call"]
    B --> C["estimate<br/>calls x price"]
    C --> D["show<br/>human says go"]
    D --> E["run<br/>run ceiling + daily cap"]
    E --> F["dashboard<br/>actual calls and cost"]
```

---

## The problem

An agent iterates the way agents do: edit → run → read logs → edit → run. When that path
hits a billable API, every cycle re-bills every call, invisibly. Four properties make it
expensive:

1. **Cost is not a number in the loop.** No estimate, no ceiling, no counter.
2. **A "test run" is a production run.** The fastest way to validate a change is the path
   with real credentials and real billing.
3. **The blast radius is multiplicative.** Loops, retries and pagination turn a one-line
   change into thousands of calls — and the product is never written down.
4. **The multiplier is often not where the call is.** A harmless-looking helper is invoked
   from inside three nested loops, so the call site itself shows no loop at all.

A per-run budget alone does not fix it: twenty small runs each stay under their own ceiling
while the day's total grows without bound. That is why this skill enforces **two** brakes —
a ceiling per run, and a daily allowance per endpoint.

## What the agent must do

This skill is written **for the coding agent**, not for the user. The agent does the work
and the user only says go or no-go.

| Step | The agent does | The user does |
|---|---|---|
| Discover | `scan` → config-to-code map, dangerous-code list, **credentials list** | reads the danger list; answers test-vs-production for each key |
| Price | fills the catalog with the **real cost of one call** — asks the user, or searches the vendor's pricing page | supplies a price, or says "look it up" |
| Estimate | writes the multiplier chain, computes calls and cost | — |
| Show | prints calls, cost, ceiling, seeded daily cap | **yes / reduce scope / cancel** |
| Run | `confirm` (no prompts) then `run` once | — |
| Report | actual calls, actual cost, delta, remaining allowance | reads it |

The user is never asked to choose a budget, a ceiling, a cap, or a TTL. Those are derived
and shown. The user is never asked to do arithmetic: the table already contains the totals.

## Quick start

```bash
# 1. scaffold the guardrail state in your repository
python scripts/guardrail.py init

# 2. discover: config keys -> code, and every call site scored by blast radius
python scripts/guardrail.py scan --top 40

# 3. price anything recost does not know about (it tells you exactly what to ask for)
python scripts/guardrail.py price --set "vendor::drug_detail=0.12" --source "invoice 2026-11"

# 4. write the multiplier chain and estimate
python scripts/guardrail.py estimate --plan .api-guardrail/plans/nightly.json

# 5. show the user the numbers, then mint the approval (non-interactive, no parameters)
python scripts/guardrail.py confirm --plan .api-guardrail/plans/nightly.json

# 6. run once under the approval; the dashboard opens afterwards
python scripts/guardrail.py run --approval .api-guardrail/approvals/run-….json \
    -- python src/run_batch.py --input payloads.json
```

In the application entrypoint, one line puts the process under the runtime:

```python
import guardrail_runtime as guardrail
guardrail.start()          # refuses to start without an approval when require_approval is on
```

## What you get

| Capability | Where |
|---|---|
| Static discovery of call sites, enclosing loops, retry wrappers, fan-out flags | `scripts/guardrail.py scan` |
| **Config reverse-mapping**: `.env` / YAML / TOML / properties keys → the code that reads them, with secrets redacted | `scripts/guardrail.py scan` |
| **Credential triage**: every API key is listed with its location, so the agent can ask test-vs-production and recommend revoking production keys | `scripts/guardrail.py scan` |
| **Dangerous-code scoring**: every call site rated CRITICAL/HIGH/MEDIUM/LOW with reasons, including helpers called from loop depth ≥2 | `scripts/guardrail.py scan` |
| Price catalog: recost built-ins + your overrides + custom vendor rules | `.api-guardrail/pricing.json` |
| Explicit multiplier-chain estimation with low/expected/high bands | `scripts/guardrail.py estimate` |
| Approval bound to `sha256(plan)` and `sha256(prices)`, with expiry; limits derived, not requested | `scripts/guardrail.py confirm` |
| Per-endpoint **daily** allowances with an append-only usage journal and midnight reset | `scripts/guardrail.py limits` / `daily` |
| Runtime telemetry via recost, attributed per run (`environment = "run:<id>"`) | `scripts/guardrail_runtime.py` |
| Pre-request brakes: the call that would cross the run ceiling or the daily cap is never sent | `scripts/guardrail_runtime.py` |
| Local dashboard: calls, cost, share, errors, p95, budget gauges, daily usage, breach banner | `scripts/guardrail_dashboard.py` |
| Predicted-vs-actual reconciliation report | `scripts/guardrail.py report` |
| Agent adapters (Copilot, Claude Code, Codex, Cursor, CI) | [`references/06-agent-adapters.md`](references/06-agent-adapters.md) |

## Requirements

- Python **3.9+**
- [`recost`](https://pypi.org/project/recost/) for runtime interception (`pip install recost`)
- an HTTP client recost can patch: `requests`/`urllib3`, `httpx`, or `aiohttp`

The CLI, the gate and the dashboard are **stdlib only** and work without recost installed —
recost is only needed to *observe* traffic. Calls that no interceptor can see are metered
explicitly with `guardrail.track("provider::endpoint", n=1)`.

## Design principles

1. **Fail closed.** A missing price blocks the run; it is never `$0`. A missing approval
   raises instead of proceeding.
2. **The estimate is an audit trail.** Every multiplier carries a `source`; every price
   carries provenance. `recost:builtin` is labelled low-confidence on purpose.
3. **Danger before cost.** "This line runs 40,000 times" changes a decision faster than
   "this line costs $540".
4. **Bind the money to the scope.** Editing the plan or the price catalog voids the approval.
5. **Stop before, not after.** Both brakes are checked before the HTTP request is sent, so a
   blocked call costs nothing.
6. **No knobs for the agent to turn.** `confirm` takes no budget, no cap, no TTL — if the
   agent can pass a limit, it can also pass a bad one.
7. **Evidence, not vibes.** A run ends with per-endpoint calls and cost, not "it passed".
8. **Credentials come first.** A production key inside a development loop is how a test run
   becomes an invoice — and how a secret becomes public. Every key gets classified before
   the first call.

## Repository layout

```
SKILL.md                     the skill itself (agent-facing instructions)
references/                  failure patterns, recost internals, discovery, estimation
                             math, gate protocol, dashboard, agent adapters
scripts/
  guardrail.py               CLI: init | scan | price | limits | estimate | confirm |
                             run | report | daily | dashboard | status
  guardrail_runtime.py       in-app bootstrap: recost + both brakes
  guardrail_dashboard.py     local monitoring dashboard (127.0.0.1, stdlib, offline)
assets/                      config / pricing / plan templates, price snapshot, AGENTS.md snippet
```

## Installing as an agent skill

Copy or clone this repository into your agent's skill directory:

| Agent | Path |
|---|---|
| GitHub Copilot (VS Code) | `~/.copilot/skills/api-cost-guardrail/` |
| Claude Code | `~/.claude/skills/api-cost-guardrail/` |
| Any agent reading `AGENTS.md` | paste [`assets/agents-snippet.md`](assets/agents-snippet.md) |

## What this does *not* do

It does not stop a determined developer, it does not price asynchronous billing (per-record
storage, per-token output beyond your p90 assumption), and it cannot see traffic that
bypasses all four patched HTTP symbols without `track()`. The static scan is heuristic: it
finds the shapes that matter, not every possible one. It is a guardrail, not a guarantee —
see [`references/04-gate-protocol.md`](references/04-gate-protocol.md#9-threat-model-what-this-does-and-does-not-stop).

## License

MIT
