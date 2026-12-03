# Security

## What this skill does

The skill is instructions for a coding agent plus local code templates in `scripts/`, currently
for Python and TypeScript/JavaScript projects. It reads the project's source and configuration
to identify API key **names**, call types, core call locations, and AI-agent tool/function-calling
loops. It always scans both channels (billable API calls and agent tool calling); there is no
project classification step. Project data is written only inside `.api-guardrail/`.
Prices are user-supplied facts stored in the project registry; the agent never searches,
browses, or infers a price, and never asks for the same price again before every run. The agent also writes the standing
procedure to the **current project's** agent memory document, as required by the skill; it never
writes user-global memory. Before any setup, the agent asks whether to fully initialize the
project or to run **policy-only**; policy-only copies the project standard from
`references/api-call-and-tool-calling-policy.md` into one existing agent markdown file and
creates no `.api-guardrail/`, toolchain, scans, ledgers, dashboard, or runtime counters. That
standard contains development and testing rules only — no skill, script, scan, or dashboard
instructions.

## What it never does

- It does not call vendors during discovery, scanning, or reporting. The dashboard binds to
  `127.0.0.1` and reads local files. The only network access is the one-time project-local
  toolchain setup invoked by the first guarded scan or by the explicit setup command; it
  installs pinned packages from PyPI and npm into `.api-guardrail/tools/`.
- Prices come from the user or their invoice; no other source is used. The agent must never
  search or browse for a price, and never invents one. The local price book
  (`.api-guardrail/registry.json` via `price_book.py`) stores the user's per-call or token
  rates and an explicit `unknown` answer; a missing price is shown as `Unknown` and never
  blocks a run.
- No secret values are printed, copied, logged, or stored. Only key names and file locations.
  The approved reader is `env_names.py` / `read_env_names`: it reads each `.env` file one line at
  a time, discards the value on that line, and returns variable names, file paths, and line
  numbers only. The scanner uses the same function. The coding agent is instructed never to
  open or print a `.env` file and never to request a secret in chat; the reader and scan report
  carry a `secret_isolation` block recording that no values are emitted. Scan
  snippets redact token-like strings, but they still contain source text; the scan report is
  local and git-ignored. Do not share it without reviewing it.
- No credentials are requested by the skill.
- No counter injection or source edits in the original project. Counting and the hard guard
  happen only in a copy retained under `.api-guardrail/temp/`; the original source remains
  unchanged. Paid-API logic is never replaced silently: the agent must warn, ask through the
  question tool whether the revision can cause large-scale worthless duplicate calls, record
  the explicit confirmation in `paid_api_edit_confirmations`, and edit only after that. Risky
  existing logic is run only from the capped temporary copy, followed by a report of the
  original `file:line` risk and the recommended fix.
- For production keys, the agent recommends one real verification call followed by a sanitized
  mock/replay path before discussing run counts. The fixture destination is preflighted before
  the call, and the sanitized response is saved with `mock_fixture.py` using an atomic,
  retried write plus fallback directories. After that call, the registry records
  `verification_call_completed_at` and, once saved, `mock_fixture` / `mock_fixture_status`;
  later estimates allow 0 production calls and use the fixture. A save failure keeps the call
  recorded and never authorizes another production call; the save is retried from the captured
  payload or the user is asked for a fixture/schema. Repeated production calls run only after
  the user explicitly declines the recommendation; the override is recorded in
  `.api-guardrail/registry.json` and repeated in estimates. A sanitized fixture is written under
  `.api-guardrail/mocks/` and must never contain credentials, tokens, request headers, or
  personal data. The 100-call cap is unchanged for production and test keys.
- No execution can exceed **100 outbound API attempts** through the provided counter/guard.
  Attempt 101 exits the instrumented process with code `101` before the ledger write and before
  the request. The ceiling is fixed; user approval, a test key, or a larger estimate cannot
  raise it. Work above 100 calls must be split into separately reviewed executions.
- No agent execution can exceed **100 tool calls** through the provided tool-call monitor.
  Tool call 101 exits the instrumented process with code `102` before the tool executes. The
  counter records every tool invocation (retries and failures included) in a separate
  `.api-guardrail/daily/<day>.tools.jsonl` ledger, never in the API totals. The cap is fixed and
  cannot be raised by approval or configuration.
- The hard cap is enforced in the instrumented process. HTTP ledger accounting alone does not
  enforce it, so a program using the HTTP fallback must still run a local guard or must not
  start. Tool calls have no HTTP fallback; the instrumented copy must import the local tool
  counter.
- No changes to project files, settings, or the host outside `.api-guardrail/` except the one
  project-scoped memory document described next. The scan toolchain is project-local under
  `.api-guardrail/tools/` and git-ignored.
- Outside writes are limited to one project-scoped agent memory document: existing `AGENTS.md`,
  the host agent's existing project instruction file, or a newly created `AGENTS.md`. The skill
  never writes `/memories/`, `~/.copilot/`, `~/.claude/`, `~/.api-call-guardrail/`, or any other
  user-global memory. The instrumented copy stays under `.api-guardrail/temp/`, is git-ignored,
  and can be deleted by the user. Project memory contains process notes, dates, project paths,
  API types, price-update notes, and daily totals, never secrets or payloads.
- No hidden state: the project record and daily ledger are plain JSON/JSONL.
- No deletion or editing of daily counts by the agent to make a result look better.

## Install-time supply chain

`skills.sh` installation only copies skill files. The first guarded scan (or the explicit setup
command) performs one project-local install. Review these exact actions before approving it:

| Step | Source | Pinned version | Destination |
|---|---|---|---|
| Semgrep venv | PyPI `semgrep` | `1.187.0` (requires Python 3.10–3.13; setup may use `uv python install 3.12`) | `.api-guardrail/tools/venv/` |
| TypeScript parser | npm | `5.9.3` (requires Node 22, 24, or >=26 for the scanner) | `.api-guardrail/tools/node/node_modules/` |
| Portable Node runtime (only when project Node is incompatible) | nodejs.org official distribution | `22.14.0` | `.api-guardrail/tools/runtimes/` |

The portable Node download is a scanner-only runtime; the project's own Node/Python environment
is not modified. Its archive is checked against a pinned SHA-256 value taken from the official
`https://nodejs.org/dist/v22.14.0/SHASUMS256.txt` before extraction; a missing hash or a
mismatch is a hard stop. npm installs use `--ignore-scripts`, so dependency lifecycle scripts do
not run. The scanner invokes the AST channels as explicit subprocess/function calls with the
selected compatible runtimes.

No remote shell installer is executed. `setup_scan_tools.py --check` verifies the pinned
versions without installing anything. `--allow-global-tools` is an explicit opt-in for a
version-checked PATH fallback; it is not the default. `npx skills add` may show a Snyk score
based on the skill's documented network-install behavior; this is an install-time assessment,
not evidence of vendor calls or telemetry. To audit offline, inspect `setup_scan_tools.py`,
`scan_api_calls.py`, `agent_tool_scanner.py`, `tool_call_counter.py`, `tool_call_counter.mjs`,
`install_mode.py`, `price_book.py`, `semgrep_api_rules.yml`, and the generated
`.api-guardrail/tools/status.json` before running the scan. Mock/self-check traffic uses `API_GUARDRAIL_SELF_TEST=1` and writes
under `.api-guardrail/temp/selfcheck/`, never the real daily ledger.

## Updater supply chain

The update command is a separate tool that only replaces skill files; it is not part of the
skill's runtime and it installs nothing:

```bash
npx --allow-git=all -y github:Y-Chase/api-call-guardrail update
```

`--allow-git=all` is required because npm 11.6+ blocks git dependencies by default; it only
permits this one fetch and does not install a package into any project.

| Step | Source | Result |
|---|---|---|
| Resolve the package | `github:Y-Chase/api-call-guardrail` (npm git install of the default branch) | `bin/cli.mjs` runs from a cached clone; no npm registry package is used |
| Download the new skill | `https://codeload.github.com/Y-Chase/api-call-guardrail/tar.gz/<ref>` | the `skills/api-call-guardrail/` subtree only; the rest of the tarball is discarded |
| Resolve the commit (optional) | `git ls-remote` if a `git` binary exists, otherwise `https://api.github.com/repos/.../commits/<ref>` | recorded in `skills-lock.json`; failure is non-fatal |
| Write | the detected installed folders | files overwritten in place; files the new version no longer ships are removed |
| Back up | `<os tmp>/api-call-guardrail-backup/<timestamp>-api-call-guardrail/` | a full copy of the previous folder; disable with `--no-backup` |
| Lock refresh | `skills-lock.json` next to the project install | only `commit` and `computedHash` (the v3 global `~/.agents/.skill-lock.json` is left to the skills CLI) |

No credentials are used, no environment is modified, and no telemetry is sent. Archive size is
capped at 64 MB and extraction accepts only relative paths under the skill folder. Pin the
content by reviewing a checkout and passing `--from <dir>`, or by passing `--ref <tag>`; `--check`
performs the same download and comparison without writing anything.

## Files written

| File | Contents |
|---|---|
| `.api-guardrail/registry.json` | API types, key names, test/production classification, production decision and verification/fixture state, risk, the user-supplied price book (`price`, `price_discovery`, `price_history`), agent tool loops (including loops the agent found by hand after manual code review), and standing policy. |
| `.api-guardrail/.gitignore` | Generated rules keeping `tools/`, `scan/`, `temp/`, `daily/`, and `mocks/` out of the project's Git history; `registry.json` stays reviewable. |
| `.api-guardrail/daily/YYYY-MM-DD.jsonl` | Actual outbound attempts: timestamp, API type, and count, plus optional `start`/`finish` events that attach response-side token usage without recounting. A guarded execution writes at most 100 attempt start rows. No payloads or secrets. |
| `.api-guardrail/daily/YYYY-MM-DD.tools.jsonl` | Agent tool calls: timestamp, tool name, and count. Kept separate from API-call totals; a guarded execution writes at most 100 tool rows. No payloads or secrets. |
| `.api-guardrail/temp/selfcheck/daily/YYYY-MM-DD.jsonl` | Isolated mock/self-test ledger; ignored and never part of billable totals. |
| `.api-guardrail/mocks/` | Sanitized production response fixtures used for the recommended one-call-then-mock path. Local and git-ignored; the user should still review a fixture before sharing it. |
| `.api-guardrail/scan/latest.json` | Scan report: paths, lines, symbols, redacted snippets, evidence sources, and tool status. Local and git-ignored. |
| Project agent memory | The marked standing procedure plus last-enforced date, project path, scan times, API types, production decision/override, and daily total. Target: existing `AGENTS.md`, the host agent's existing project instruction file, or a newly created `AGENTS.md`. This is project-scoped; there is no user-global fallback. |
| `.api-guardrail/tools/` | Pinned Semgrep and TypeScript installation; local and git-ignored. |
| `.api-guardrail/temp/<project>-<time>/` | A retained instrumented copy used only for counting. The original source must remain unchanged; the temp directory is git-ignored and the user can delete it. |
| `scripts/dashboard_template.py` | The reviewed dashboard UI, including the separate tool-call card and agent tool-loop scan panel; the agent may adapt its presentation if needed. |

Deleting the project's `.api-guardrail/` folder removes the skill's project-level record and
daily counts. It does not remove the project agent memory block (`AGENTS.md` or the host
agent's project instruction file); the user can edit that block at any time.

## Audit-friendly boundaries

- The only local network surface is `127.0.0.1`, used to display the dashboard and optionally
  accept a local call record. After each instrumented run the agent opens that local URL in a
  browser window/tab; no external service receives the data.
- The dashboard has no authentication because it is localhost-only and read-mostly; do not
  expose it on a public interface. The test-only `--no-open` flag is rejected unless
  `--self-test` or `API_GUARDRAIL_TEST_MODE=1` is active, so a guarded run cannot silently
  suppress the browser panel.
- If the user does not provide a price, the report shows no cost rather than a guessed one.
- The memory update is a narrow, marked block; the skill instructs the agent not to replace
  unrelated memory content.

## Reporting a problem

Include the API type, the file and line, and the observed behavior. Never include a live API
key in a report.
