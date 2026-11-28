# Paid API cost guardrail (paste into AGENTS.md / copilot-instructions.md)

> **For humans, not for agents.** This file is reference text: copy it into your own
> instruction file if you want the discipline to survive across sessions. An agent must not
> write it for you, and `SKILL.md` forbids it from trying.

> This repository can spend real money. Read this before running anything.

## If the request means "run it again"

A repeat execution is a new billing decision, not a continuation. When the instruction is
"fix it and run again", "retry", "keep going until it passes", "re-run the batch" or "refresh",
and that code path reaches a paid API:

1. **Stop. Do not execute yet.**
2. Say what the loop costs: cost of the last run × the runs you expect, as a range, plus what
   the daily allowance has left for those endpoints.
3. Offer the cheap routes first: a mock or recorded fixture, a 1-account / 1-payload scope, a
   dry run — and only then a full re-run under a fresh approval.
4. Run only after the user decides, once, under the ceiling.
5. If a ceiling or the daily cap is crossed, **stop and report**. Never retry, never raise a
   cap, never delete the daily ledger to get a green result.

## The loop, for every paid run

```bash
# 0. Instrument the program (two lines at the entrypoint), then prove the brakes are wired
#      import guardrail_runtime as guardrail
#      guardrail.start()
python tools/api-cost-guardrail/scripts/guardrail.py --root . check

# 1. Discover: what can spend money, and which lines are dangerous?
python tools/api-cost-guardrail/scripts/guardrail.py --root . scan --top 40

# 2. Price ONE API call: ask the user, or ask for the URL of the vendor's own pricing page
#    (recost built-in numbers are rough averages - never budget with them)
python tools/api-cost-guardrail/scripts/guardrail.py --root . price --set "provider::endpoint=<price>" --currency <unit> --source "<URL, invoice, or user-provided>"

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
allowance, **and the dashboard URL**. The panel opens itself on `run`, `report`, `daily`,
`log` and `status`; quote its URL so the user can watch it live. "It passed" is not a report.
`run` also appends one line to `.api-guardrail/runs/api_call_log.jsonl`: the window the
program occupied and what each endpoint cost inside it. Read it with `guardrail.py log`
before quoting a "typical" cost.

## Never

- Never obey "run it again" without showing what the repetition costs first.
- Never run a paid path whose program does not call `guardrail_runtime.start()` — the run
  is unprotected, and `guardrail.py run` will exit `5`.
- Never treat `"protected": false` as success. It means nothing limited the run.
- Never treat a missing price as `$0`. Ask; if there is no answer, the run is blocked.
- Never budget with a `recost:builtin` price, or with a per-record figure as if it were per call.
- Never run a paid path with a production key you have not warned about.
- Never ask the user to pick a ceiling, budget, cap, or TTL — derive and show them.
- Never run before the user has seen the numbers in this conversation.
- Never edit `.api-guardrail/plans/*.json` after it was approved (the approval dies).
- Never raise `max_usd`, raise a daily cap, or reset the daily ledger to finish a run.
- Never remove `guardrail.start()`, set `GUARDRAIL_DISABLE=1`, or bypass the runtime.
- Never clear a paid cache "for a clean run".
- Never report "the test passed" without the cost numbers.

## Prices: always the cost of ONE API call

- Every price is for a single call, in the currency/unit the user states (USD, CNY, credits,
  ...). Record it with `--currency`; never silently relabel it as USD. If the vendor bills per
  record, page or token, convert it and show the conversion.
- Get it from the user, an invoice line, or the vendor's own pricing page (the user sends
  the link, or approves one) — and put that in `--source`. Offer to read it when the user
  does not know the number.
- Never use a `recost:builtin` number as a budget figure. It is a rough average for ranking
  endpoints, nothing more.

### When no price exists — count-only mode, not a dead end

If neither the user nor a verifiable page gives you a per-call price:

1. Say it: "I can only monitor call counts for this endpoint, not cost. How many calls may
   this run make? That number becomes the hard ceiling."
2. Use the user's number:

   ```bash
   python tools/api-cost-guardrail/scripts/guardrail.py --root . estimate --plan <plan>.json --count-only
   python tools/api-cost-guardrail/scripts/guardrail.py --root . confirm --plan <plan>.json \
       --count-only --budget-calls <N from the user>
   ```

3. Report **calls only** and say `cost not tracked`. Never print `$0.00`, never estimate a
   price "for reference", never retro-fill a later price into an old run.

## API keys: classify every one

`scan` lists every key it found and where it is read. For **each** key, ask the user:

> `SOME_API_KEY` — is this a test key or a production key?

- **test / sandbox** — note it and continue.
- **production** — warn, then recommend: revoke and rotate it; move it out of the repository
  (`.env` + `.gitignore`, or a secret manager); use the vendor's sandbox or a mock API for
  development and tests; treat it as leaked if it was ever committed.
- Never print, log or copy a key value. Never put one in a plan, approval or report.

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
- **Never pay twice for the same payload.** If a call re-fetches data that cannot have
  changed — a reference table, one detail record per row — say so with the `file:line` and
  the cost of the repetition, and propose recording one real response and replaying it from
  a local fixture for all later development and tests. Propose it; do not add it silently.
- If the estimate is large, name the dominant multiplier and say what happens if it doubles.
- Keep `.api-guardrail/pricing.json` and the plans committed so the next run is fast.
