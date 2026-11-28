# Paid API cost guardrail (paste into AGENTS.md / copilot-instructions.md)

> This repository can spend real money. Read this before running anything.

## The loop, for every paid run

```bash
# 1. Discover: what can spend money, and which lines are dangerous?
python tools/api-cost-guardrail/scripts/guardrail.py --root . scan --top 40

# 2. Price what the catalog does not know (ask the user — this is data, not a setting)
python tools/api-cost-guardrail/scripts/guardrail.py --root . price --set "provider::endpoint=<USD>" --source "<where it came from>"

# 3. What will this run cost?
python tools/api-cost-guardrail/scripts/guardrail.py --root . estimate --plan .api-guardrail/plans/<plan>.json

# 4. Show the user the numbers, then mint the approval (no prompts, no parameters)
python tools/api-cost-guardrail/scripts/guardrail.py --root . confirm --plan .api-guardrail/plans/<plan>.json

# 5. Run once under the approval; the dashboard opens afterwards
python tools/api-cost-guardrail/scripts/guardrail.py --root . run \
    --approval .api-guardrail/approvals/<run_id>.json -- <your command>
```

## What you must show the user

**Before the run** — the scan's dangerous-code list first, then this table:

- the multiplier chain (`3 × 500 × 3 = 4,500 units`)
- **expected calls** and **expected cost**
- the hard ceiling the tool derived
- the daily cap that was seeded
- a reduced-scope alternative (1 account / 1 payload)

Then wait for a go-ahead. Do not make the user compute anything or choose a limit: the tool
derives every limit and you show the result. Asking for a **price** is fine — only the user
knows it. Asking for a **budget** is not.

**After the run** — actual calls, actual cost, delta vs the estimate, remaining daily
allowance, and the dashboard URL. "It passed" is not a report.

## Never

- Never run a paid path "to see if it works". Scan and estimate first, always.
- Never treat a missing price as `$0`. Ask; if there is no answer, the run is blocked.
- Never ask the user to pick a ceiling, budget, cap, or TTL — derive and show them.
- Never run before the user has seen the numbers in this conversation.
- Never edit `.api-guardrail/plans/*.json` after it was approved (the approval dies).
- Never raise `max_usd`, raise a daily cap, or reset the daily ledger to finish a run.
- Never remove `guardrail.start()`, set `GUARDRAIL_DISABLE=1`, or bypass the runtime.
- Never clear a paid cache "for a clean run".
- Never report "the test passed" without the cost numbers.

## Daily allowances

Every billable endpoint has a hard cap per calendar day, shared across all runs and reset at
local midnight. `confirm` seeds one (2× the plan) for any endpoint that has none, and never
lowers an existing one. Check what is left with:

```bash
python tools/api-cost-guardrail/scripts/guardrail.py --root . daily
```

When a daily cap is reached the program stops making calls. The only legitimate responses
are: stop, reduce scope, or ask the user whether to raise the cap.

## Good default behaviours

- Prefer a 1-account / 1-payload smoke run, priced and approved, before the full batch.
- If the paid path has no record/replay test fixture, propose adding one — it removes the
  recurring cost entirely.
- If the estimate is large, name the dominant multiplier and say what happens if it doubles.
- Keep `.api-guardrail/pricing.json` and the plans committed so the next run is fast.
