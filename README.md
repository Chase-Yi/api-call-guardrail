# api-call-guardrail

## One-line install

```bash
npx skills add https://github.com/Chase-Yi/api-call-guardrail --skill api-call-guardrail
```

A guardrail for Python and TypeScript/JavaScript projects that teaches a coding agent to find
billable API calls, ask the user about keys and optional prices, require confirmation before
running, and report daily call totals from a local dashboard. Other languages are out of scope
for now.

The skill is **one instruction file plus code templates in `scripts/`**. It has no runtime SDK,
no package install step, and no external network dependency.

## What the agent does

1. **Persist the process** in its own long-term memory document before discovery, and refresh
   that entry after the run. The project registry is separate from long-term memory.
2. **Discover** API key names, API call types, and the core call logic in Python and
   TypeScript/JavaScript code using `.env` reverse mapping, regex scans, AST/parser scans,
   call-graph tracing, and manual code exploration.
3. **Show a table** of API types, call sites, risk level, duplicate/wasteful-call findings, and
   the related key names. Risk is re-read from the current code before every run, not reused
   from the initial onboarding record.
4. **Ask** whether each key is a test key or a production key, and optionally ask for a
   per-call price and unit.
5. **Save the answers** in `.api-guardrail/registry.json`, a project-level record that later
   tasks read first. The standing guardrail rules are stored there as policy.
6. **Estimate before every run**: show API type, risk, key environment, and estimated calls,
   plus optional estimated cost if a price is known. Token-priced LLM calls use input/output
   token counts and a separate LLM cost function; ordinary calls use a per-call function. Wait
   for an explicit **Run**. A missing price never blocks the run.
7. **Count actual attempts** into a daily ledger, start the local dashboard, run once, and
   report **daily cumulative** totals by API type. There are no per-run call totals.

## Contents

```text
skills/api-call-guardrail/
  SKILL.md                       the complete instructions for the coding agent
  scripts/
    README.md                    usage examples and the ledger contract
    api_call_scanner.py          Python AST + TypeScript/JavaScript regex scanner
    api_price.py                 separate per-call and LLM token price functions
    api_call_counter.py          Python counter and daily-total template
    api_call_counter.mjs         Node.js counter and daily-total template
    dashboard_template.py        EPAM-style liquid-glass daily dashboard
```

Everything else is generated in the project under guardrail:

```text
.api-guardrail/
  registry.json            keys, call types, risk, optional prices, policy
  daily/YYYY-MM-DD.jsonl   actual attempts, one JSON line per call
  temp/<project>-<time>/   retained instrumented copy for user review (git-ignored)
```

No secret values go into either file.

## Install

Obtain a reviewed copy of `skills/api-call-guardrail/` at a commit you have checked, then
copy the whole folder into the skills directory used by your agent:

- `~/.copilot/skills/`
- `~/.claude/skills/`
- `~/.agents/skills/`

Keep `SKILL.md` and the `scripts/` folder together. The dashboard is optional to run, but it
is the reference UI for the daily totals.

## Dashboard

From the project root:

```bash
python skills/api-call-guardrail/scripts/dashboard_template.py --root .
```

It binds to `127.0.0.1:8787`, reads the project record and the selected day's ledger, and
displays daily totals by API type. It uses only the Python standard library and sends nothing
off the machine. Price and cost fields are always visible: an unknown price is shown as
`Unknown`, never as zero or omitted. A supplied price is shown in the user's own unit (`CNY`,
`USD`, etc.). The dashboard rereads the registry and daily ledger on every refresh, so a later
price update is reflected without rerunning the program. The EPAM dark/cyan liquid-glass
template can be adapted for a project, but the daily aggregation, local-only binding, and
registry fields should remain.

## Core guarantees

- No run without an explicit confirmation.
- Confirmation is based on estimated call counts; a missing price never blocks a run.
- Price and cost are always visible; a missing price is shown as `Unknown`, never omitted or
  treated as zero.
- The standing procedure is written to the agent's long-term memory before discovery and
  refreshed after the run.
- Production keys are called out; unknown key environment is treated as production.
- Risk is revalidated on every run; a core file changed after the review shows a stale warning.
- Every outbound attempt is counted once; retries count.
- Actual reporting is daily, never per-run.
- The original source is never instrumented: a copy is created under `.api-guardrail/temp/`,
  run, and retained for inspection. It is ignored by git and can be deleted by the user.
- Project writes stay inside `.api-guardrail/`; the only outside write is the agent's memory
  document.
- No external price lookup, no remote scripts, no telemetry.

See [SECURITY.md](SECURITY.md) for the side-effect boundary.
