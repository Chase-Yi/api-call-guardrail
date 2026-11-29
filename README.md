# api-call-guardrail

## One-line install

```bash
npx skills add https://github.com/Chase-Yi/api-call-guardrail --skill api-call-guardrail
```

A coding-agent skill for Python and TypeScript/JavaScript projects that makes billable API calls
visible before they cost money. It installs a project-local scan toolchain, cross-checks every
candidate with Python AST + regex, TypeScript/JavaScript AST + regex, Semgrep, and
dependency-cruiser, re-runs an incremental scan before every execution, and requires an explicit
call-count confirmation. It then counts every outbound attempt in a daily ledger and reports
daily totals from a local dashboard. Other languages are out of scope for now.

The skill is **one instruction file plus runnable code in `scripts/`**. Its only install step is
the mandatory, project-local scan toolchain setup under `.api-guardrail/tools/`; discovery and
reporting do not call vendors or external services. Semgrep, dependency-cruiser, and the
TypeScript parser are pinned because a single parser miss must not silently hide a paid call.

## What the agent does

1. **Persist the process** in its own long-term memory document before discovery, and refresh
   that entry after the run. The project registry is separate from long-term memory.
2. **Install and run the mandatory scan toolchain**: Semgrep, dependency-cruiser, and the
   TypeScript parser in `.api-guardrail/tools/`. A missing engine or partial scan is a hard
   stop, never a reason to claim full coverage.
3. **Discover** API key names, API call types, and the core call logic in Python and
   TypeScript/JavaScript code using a full four-channel scan (Python AST + regex,
   TypeScript/JavaScript AST + regex), Semgrep AST-pattern matches, dependency-cruiser module
   relationships, `.env` reverse mapping, call-graph tracing, and manual code exploration. Run
   a fresh incremental scan of changed files before every execution.
4. **Show a table** of API types, call sites, risk level, duplicate/wasteful-call findings, and
   the related key names. Risk and scan freshness are re-read from the current code before
   every run, not reused from the initial onboarding record.
5. **Ask** whether each key is a test key or a production key, and optionally ask for a
   per-call price and unit.
6. **Save the answers** in `.api-guardrail/registry.json`, a project-level record that later
   tasks read first. The standing guardrail rules and `scan` timestamps/status are stored there.
7. **Scan before every run**: write a full scan at onboarding and an incremental changed-file
   scan immediately before each estimate; update `last_scan_at`, `last_pre_run_scan_at`, and
   the scan report, and stop on a partial scan.
8. **Estimate before every run**: show API type, risk, key environment, and estimated calls,
   plus optional estimated cost if a price is known. Token-priced LLM calls use input/output
   token counts and a separate LLM cost function; ordinary calls use a per-call function. Wait
   for an explicit **Run**. A missing price never blocks the run.
9. **Count actual attempts** into a daily ledger, start the local dashboard, run once, and
   report **daily cumulative** totals by API type. There are no per-run call totals.

## Contents

```text
skills/api-call-guardrail/
  SKILL.md                       the complete instructions for the coding agent
  scripts/
    README.md                    usage examples and the ledger contract
    setup_scan_tools.py          mandatory Semgrep + dependency-cruiser + TypeScript installer
    api_call_scanner.py          Python AST + Python regex scanner
    api_call_scanner.mjs         TypeScript/JavaScript AST + regex scanner
    scan_api_calls.py            four-channel orchestrator and cross-validator
    semgrep_api_rules.yml        local Semgrep rules for Python/TS/JS call and env shapes
    api_price.py                 separate per-call and LLM token price functions
    api_call_counter.py          Python counter and daily-total template
    api_call_counter.mjs         Node.js counter and daily-total template
    dashboard_template.py        EPAM-style liquid-glass daily dashboard with scan freshness
```

Everything else is generated in the project under guardrail:

```text
.api-guardrail/
  registry.json            keys, call types, risk, optional prices, scan state, policy
  daily/YYYY-MM-DD.jsonl   actual attempts, one JSON line per call
  scan/latest.json         four-channel scan report with cross-validation
  tools/                   pinned Semgrep, dependency-cruiser, and TypeScript (git-ignored)
  temp/<project>-<time>/   retained instrumented copy for user review (git-ignored)
```

No secret values go into these files.

## Install

Obtain a reviewed copy of `skills/api-call-guardrail/` at a commit you have checked, then
copy the whole folder into the skills directory used by your agent:

- `~/.copilot/skills/`
- `~/.claude/skills/`
- `~/.agents/skills/`

Keep `SKILL.md` and the `scripts/` folder together. After `npx skills add`, the first guarded
scan auto-installs the mandatory project-local toolchain; run the setup explicitly to surface
any install error early (the skills CLI copies files but has no project post-install hook):

```bash
python <skill-dir>/scripts/setup_scan_tools.py --root . --yes
python <skill-dir>/scripts/setup_scan_tools.py --root . --check
```

The dashboard is optional to run, but it is the reference UI for daily totals and scan/risk
freshness.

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
  refreshed after the run, including the scan gate and scan times.
- A full four-channel scan runs at onboarding; a fresh incremental scan runs before every
  execution. Python AST/regex, TypeScript/JavaScript AST/regex, Semgrep, and dependency-cruiser
  evidence is cross-validated; missing engines and partial scans are hard stops.
- Production keys are called out; unknown key environment is treated as production.
- Risk and scan freshness are revalidated on every run; source changed after either shows a
  stale warning in the dashboard.
- Every outbound attempt is counted once; retries count.
- Actual reporting is daily, never per-run.
- The original source is never instrumented: a copy is created under `.api-guardrail/temp/`,
  run, and retained for inspection. It is ignored by git and can be deleted by the user.
- Project writes stay inside `.api-guardrail/`; the only outside write is the agent's memory
  document.
- No external price lookup, no remote scripts, no telemetry.

See [SECURITY.md](SECURITY.md) for the side-effect boundary.
