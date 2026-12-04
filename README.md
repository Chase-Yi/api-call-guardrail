# api-call-guardrail

<a href="https://skills.sh/Y-Chase/api-call-guardrail/api-call-guardrail"><img alt="skills.sh" src="https://img.shields.io/badge/skills.sh-api--call--guardrail-3c1f76"></a>

## Scope & compatibility — read this first

For **AI-agent-related codebases in Python or TypeScript/JavaScript**. Other languages are out of scope.

Requires a skills-capable coding agent — **Claude Code**, **Codex**, or **VS Code GitHub Copilot** — or any host with an interactive question tool.

**Full initialization** enforces the 100 API-call and 100 tool-call ceilings. **Policy-only** is advisory — no scan, ledger, dashboard, or runtime counter.

## User guide

The compact user guide (PDF, 12 pages) walks through both install modes step by step, every
question the agent asks, the dashboard views, and troubleshooting:

- **[User guide — api-call-guardrail-user-guide.pdf](user_guide/api-call-guardrail-user-guide.pdf)**
  — Flow A (full initialization + production key) and Flow B (policy-only + test key), the 15
  questions, the dashboard, the 100/100 ceilings, and a quick reference.

The guide is also in this repository at `user_guide/api-call-guardrail-user-guide.pdf`.

## One-line install

```bash
npx skills add https://github.com/Y-Chase/api-call-guardrail --skill api-call-guardrail
```

## Install modes — full initialization vs policy-only

After the skill files are downloaded and **before any initialization**, the agent asks one
blocking question through its question tool:

| Choice | Result |
|---|---|
| **A. Full initialization** | Writes the standing procedure to project agent memory, installs the pinned scan toolchain, runs the onboarding scan, creates `.api-guardrail/registry.json`, and enforces every scan/estimate/ledger/dashboard/tool-loop gate. |
| **B. Policy-only** | Copies the project standard from `references/api-call-and-tool-calling-policy.md` into an **existing** project agent markdown file (`AGENTS.md`, `.github/copilot-instructions.md`, `CLAUDE.md`, `GEMINI.md`, or `.cursor/rules/*.mdc`). That standard is the team's development and testing rules for billable API calls and LLM tool calling — the end-to-end development and testing workflow, hard ceilings, loop and retry bounds, tool-loop limits, waste prevention, test/fixture rules, secrets, prices, counting, a review checklist, and the documented-deviation gate — with no skill, script, scan, or dashboard instructions. No `.api-guardrail/`, scan toolchain, scans, ledgers, dashboard, or runtime counters are created. The policy is advisory. |

Policy-only is applied with:

```bash
python <skill-dir>/scripts/install_mode.py apply --root . --mode policy-only --json
```

The helper copies the marked block from `references/api-call-and-tool-calling-policy.md`,
preserves every unrelated line, is idempotent, and records `install_mode: policy-only`.
`install_mode.py show --mode policy-only` prints the exact text, and
`install_mode.py status --root . --json` is read-only and lists every candidate file: when more
than one exists, the agent asks which document to update and passes it as `--target`.
If no existing agent markdown file is found, the helper exits `3`; the agent must then offer
full initialization or ask for an explicit `--target <path>` instead of silently creating
`AGENTS.md`.

## Price lifecycle — asked once, stored locally, never searched

Each distinct API type's price is asked **once** during full onboarding and stored in the
project's local price book, `.api-guardrail/registry.json`:

```bash
python <skill-dir>/scripts/price_book.py set --root . --type vendor::order_detail \
    --amount 0.12 --unit CNY --json
python <skill-dir>/scripts/price_book.py set --root . --type llm::chat_completion \
    --mode llm_tokens --unit USD --input-per-million 0.50 \
    --output-per-million 1.50 --json
python <skill-dir>/scripts/price_book.py unknown --root . --type vendor::order_detail --json
```

The agent reads the stored price before later runs and **never asks again before every run**.
When the user supplies a new price, it merges it immediately, records `price_history`, and
refreshes the dashboard without rerunning the program. If the user answers `unknown`, the
agent records `price: null`, `price_known: false`, and recommends asking the project
manager/owner for the real price. Prices are never searched, browsed, or inferred by the agent.
A missing price never blocks a run; it is shown as `Unknown`.

## One-line prompt install

Paste this prompt into your coding agent; it installs the skill, asks whether to fully
initialize or write policy-only, and checks whether a newer release exists:

```text
Install the api-call-guardrail skill into this project. After it is downloaded and before any setup, ask me through your question tool to choose A. Full initialization (scan toolchain, onboarding scan, registry, ledgers, dashboard, runtime gates) or B. Policy-only (copy the project standard from `references/api-call-and-tool-calling-policy.md` into an existing project agent markdown file; do not create .api-guardrail or run scans). Then follow the skill for my choice. If I choose A, run `python <installed-skill-dir>/scripts/setup_scan_tools.py --root . --yes` and `--check`, then `python <installed-skill-dir>/scripts/scan_api_calls.py --root . --phase init --update-registry`; read the report, manually explore the code if a scanner is uncertain or unsupported, and report both API-call and agent tool-loop findings. Ask each API type's price once, store it with `price_book.py` in `.api-guardrail/registry.json`, never ask again before every run, never search for a price, and on `unknown` recommend that I ask the project manager/owner. Finally run `npx --allow-git=all -y github:Y-Chase/api-call-guardrail check` and, if a newer version exists, show me the installed and remote versions, ask whether to upgrade now, and only run `update` after I approve. Report the installed version, install mode, setup/scan status, both channel results, price status, and update status.
```

## One-line update

Already installed? Upgrade in place — this checks GitHub, compares versions, and overwrites
only copies that are older (a timestamped backup is kept):

```bash
npx --allow-git=all -y github:Y-Chase/api-call-guardrail update
```

`--allow-git=all` is required because npm 11.6+ blocks git dependencies by default
(`EALLOWGIT`); npm versions that predate the setting ignore it. To drop the flag, run
`npm config set allow-git=all` once.

The coding agent never upgrades silently: inside a project it runs the read-only check at the
start of every session, and when a newer release exists it opens a prompt with the installed and
remote versions; `update` only runs after you choose **Upgrade now**.

`--check` reports whether an update exists without writing anything, `--dir <path>` targets one
specific copy, and `--help` lists every flag. It finds project installs
(`./.agents/skills/api-call-guardrail`), agent junctions (`./.claude/skills/api-call-guardrail`),
and global installs (`~/.agents/skills/api-call-guardrail`, `~/.claude/skills/api-call-guardrail`),
then refreshes `skills-lock.json` so `npx skills list/check` still treats the copy as unmodified.

## What the skill does — v2.19.6

A coding-agent skill for Python and TypeScript/JavaScript projects that makes billable API calls
visible before they cost money. After download and before any setup it asks one question: full
project initialization, or policy-only (copy the project standard from
`references/api-call-and-tool-calling-policy.md` into an existing agent markdown file). Full
mode installs a project-local scan toolchain and always runs both monitoring channels —
billable API calls and AI-agent tool calling — cross-checking call candidates with Python AST +
regex, TypeScript/JavaScript AST + regex, and Semgrep, re-running an incremental scan before
every execution, estimating calls from the actual invocation parameters, enforcing a fixed
100 API-call hard stop in every instrumented run, and requiring an explicit call-count
confirmation. It also scans
AI-agent tool/function-calling code (OpenAI Chat
Completions and Responses, Anthropic, LangChain/LangGraph, LlamaIndex, CrewAI, AutoGen,
Semantic Kernel, Pydantic AI, smolagents, OpenAI Agents SDK, Google GenAI, Genkit, Vercel AI
SDK, LangChain.js/LangGraph.js, Mastra, MCP, and hand-written dispatchers), resolves tool
handlers, marks handlers that make paid API calls, and requires an explicit loop/tool-call
limit for every paid tool. A separate runtime monitor caps an instrumented agent at 100 tool
calls per process and exits with code 102. For production keys, it proactively recommends one
real verification call followed by a sanitized mock/replay path; only an explicit decline
permits repeated production calls. Prices are user-supplied facts: each API type's price is
asked **once** at onboarding and stored in the local `.api-guardrail/registry.json` price book;
the agent never asks again before every run, never searches or browses for a price, updates a
price only from user-supplied information, and on the first `unknown` answer recommends asking
the project manager/owner. If the scanners are ambiguous or unsupported, the agent must explore
the codebase manually and record `found_by: ["manual"]` evidence. The standing procedure is
written only into the current project's agent memory document (`AGENTS.md` or the host agent's
existing project instruction file), never into user-global memory. The skill then counts every
outbound attempt in a daily ledger (and tool calls in a separate daily tool ledger) and reports
daily totals from a local dashboard that is force-opened in a browser after every instrumented
run. The dashboard keeps two separate views: **API calls** (one row per call source, `file:line`)
and **LLM tool calls** (one card per risk point — a model call that passes tools reaching a paid
API inside an agent loop with no explicit max steps/turns/tool-calls bound). Inner dispatch
loops belong to the same risk point and are never listed separately. For **every tool in every
tool loop** the agent asks whether the API behind the tool is paid (paid / free / unknown) and,
when paid or unknown, asks the once-per-type price question; every answer is recorded in
`registry.tool_billing_checks` with `scripts/tool_billing.py` (`record` / `list` / `gaps`), and a
tool with no recorded answer blocks the run (`tool_billing.py gaps` exits 1; a recorded
`unknown` is treated as paid and does not block). The agent records
`registry.run_focus` before every run, so the file the user asked to run is highlighted and
listed first while every other source follows; a whole-project run clears the focus and shows
every source in risk order. Tool-loop findings the agent found by hand in the registry are
labelled "manual code review", because a hand-written dispatcher can hide a loop from every
scanner. Other languages are out of scope for now.

The skill is **one instruction file plus runnable code in `scripts/`**. Its only install step is
the mandatory, project-local scan toolchain setup under `.api-guardrail/tools/`; discovery and
reporting do not call vendors or external services. Semgrep and the
TypeScript parser are pinned because a single parser miss must not silently hide a paid call.

Every blocking question — key classification, the production accept/decline, the per-API price
question, and the Run confirmation — goes through the host agent's interactive question tool
when one exists, not as prose in a reply. After the first full scan, each distinct API type is
asked once whether its price is known (per-call or input/output token rates); `unknown` is
recorded in the registry and never blocks a run. `.env` values stay outside the agent context:
the skill's `env_names.py` / `read_env_names` reader returns key names, paths, and line numbers
only, and the agent is forbidden to open, print, or paste env values.

The one-call-then-mock path preflights the fixture destination **before** the production call,
then saves the sanitized response with an atomic, retried write and fallback directories. A
save failure keeps the verification call recorded and is retried from the captured payload; it
never triggers another production call.

Before replacing paid-API logic in the developer's files, the agent must show a warning, use the
question tool to confirm the revised logic will not cause large-scale worthless duplicate calls,
and record the decision. Risky existing paid-API logic is run only from a capped
`.api-guardrail/temp/` copy; after the run, the agent reports the original `file:line` risk and
recommends the real fix.

Setup installs only pinned artifacts from PyPI, the npm registry, and `nodejs.org/dist`. The
portable Node archive is SHA-256 verified against the official `SHASUMS256.txt` values before
extraction, npm installs use `--ignore-scripts`, and every download stays inside
`.api-guardrail/tools/`.

## Hard execution ceilings — 100 API calls and 100 tool calls per run

Every guarded execution has an **unconditional 100-API-call ceiling**, even when the user
approves hundreds of calls or the per-call price is unknown:

- Before execution, the coding agent must estimate the actual call count from the **real
  invocation parameters** (CLI arguments, environment values, config, row/page counts,
  concurrency, retries) and show the formula, not just a static code bound.
- The disposable working copy must include a hard stop that allows **at most 100 outbound API
  attempts per process** and terminates the program with **exit code 101 before attempt 101**.
- The cap covers every API type in the process, including retries and failed attempts. It is a
  fixed constant, not a setting: user approval, a test key, a larger estimate, or a request to
  bypass it cannot raise or remove it.
- If more than 100 calls are needed, split the work into separately reviewed executions; each
  execution is capped independently. A run stopped at the ceiling is reported as **partial and
  truncated**, never as completed.
- The ledger records at most the 100 attempts that actually executed, so an unknown per-call
  price cannot silently turn a large run into a large bill.

Agent projects get a second, independent ceiling: **100 tool calls per process**. Wrap the
instrumented copy's central tool dispatcher with `tool_call_counter.py` / `.mjs`; tool call 101
is refused and the process exits **102** before the tool runs. Tool calls include retries and
failed tool executions, go to a **separate** `.api-guardrail/daily/<day>.tools.jsonl` ledger,
and are never added to API-call totals. The cap is fixed and cannot be raised by approval or
configuration. A run stopped at the tool ceiling is reported as partial.

## Scan toolchain — every tool and what it does

All engines are installed under the project's `.api-guardrail/tools/` directory and are
git-ignored. Semgrep and the TypeScript parser are mandatory: a scan is incomplete without
them.

| Tool or script | Pinned version | Function | Why the guardrail needs it |
|---|---|---|---|
| **Semgrep** | `1.187.0` | AST-pattern matcher for Python, TypeScript, and JavaScript; runs the local rules in `semgrep_api_rules.yml` (no Semgrep account or cloud project). | Independent semantic confirmation of call/env shapes; can surface a call that the hand-written AST pass missed. |
| **TypeScript compiler** | `5.9.3` | Parses `.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`, and `.cjs` into an AST for `api_call_scanner.mjs`; requires Node 22, 24, or >=26. | Required parser for the TS/JS AST channel. It is not installed as a general analysis framework. |
| **Python `ast` channel** (`api_call_scanner.py`) | Python stdlib | Walks imports, aliases, calls, env reads, function/class scopes, snippets, and a lightweight `caller_chain`. | Structural Python discovery that regex cannot reliably provide. |
| **Python regex channel** (`api_call_scanner.py`) | Python stdlib | Finds env names, HTTP verbs, URL/retry/pagination/fan-out signals, and dynamic strings. | Catches generated, dynamic, or multi-line shapes that the AST classifies poorly. |
| **TypeScript/JavaScript AST channel** (`api_call_scanner.mjs`) | TypeScript `5.9.3` | Walks `CallExpression`, `PropertyAccessExpression`, `ElementAccessExpression`, scopes, aliases, snippets, and `caller_chain`. | Structural TS/JS discovery without relying on a regex-only guess. |
| **TypeScript/JavaScript regex channel** (`api_call_scanner.mjs`) | Node.js | Finds dynamic calls, env names, URL patterns, retry settings, and loop/fan-out signals. | Complements the AST and keeps regex evidence visible as its own source. |
| **`setup_scan_tools.py`** | Skill script | Installs and verifies Semgrep and the TypeScript parser in the project-local tool directory, and writes `.api-guardrail/.gitignore` for generated tools/reports/copies/ledgers. | Makes the mandatory toolchain reproducible and surfaces install errors before a scan. |
| **`agent_tool_scanner.py`** | Skill script | Scans AI-agent tool/function-calling loops and tool definitions across the mainstream Python and TS/JS stacks; resolves handlers, marks paid handlers, and evaluates explicit loop/tool-call limits. | Detects unbounded paid tool loops before a run; runs inside `scan_api_calls.py` with no extra engine. |
| **`scan_api_calls.py`** | Skill script | Runs the Python and TS/JS AST+regex scanners, Semgrep, and the agent tool-loop scanner; merges evidence, cross-validates candidates, writes `.api-guardrail/scan/latest.json`, and updates registry timestamps. | The single scan gate the coding agent must run at onboarding and before every execution. |
| **`semgrep_api_rules.yml`** | Local rules | Defines the Semgrep AST patterns for Python and TypeScript/JavaScript call and env-read candidates. | Keeps Semgrep deterministic and project-independent; no remote rule registry is used. |

A candidate is marked `confirmed` only when at least two evidence sources agree on the same
file/line/symbol. Semgrep-only findings are retained and marked `semgrep-only`; AST/regex
candidates are never discarded just because one channel missed them.

> **Coding agent:** run the explicit setup commands yourself before the first scan, then run
> `--check`. Do not only tell the user about them, and do not rely on `scan_api_calls.py`'s
> auto-install fallback. If Semgrep or TypeScript cannot be verified,
> stop instead of claiming scan coverage.

## What the agent does

1. **Ask the install mode** through the question tool after download and before any setup:
   **A. Full initialization** or **B. Policy-only**. Never choose for the user. Record
   `install_mode` in the marked project memory block. Policy-only copies the project standard
   from `references/api-call-and-tool-calling-policy.md` into an existing agent markdown file
   and creates no `.api-guardrail/`, scans, ledgers, dashboard, or runtime counters.
2. **Persist the process** only in the current project's agent memory document before
   discovery, and refresh that entry after the run. The target is an existing `AGENTS.md`,
   then the host agent's existing project instruction file, otherwise a newly created
   `AGENTS.md`. The project registry is separate from project memory; user-global memory is
   never written.
3. **Install and run the mandatory scan toolchain**: Semgrep and the TypeScript parser in
   `.api-guardrail/tools/`. A missing engine or partial scan is a hard
   stop, never a reason to claim full coverage.
4. **Scan both channels, always**: the API-call channel and the agent tool-calling channel run
   on every scan — there is no project classification step and no channel is skipped. Run the
   orchestrator (all channels), report both results including empty ones, and manually explore
   entrypoints, agent construction, tool registry/dispatch, model client, SDK wrappers, LSP
   references, and one end-to-end model → tool → model trace when a scanner is uncertain,
   unsupported, or empty. Record the scan results and `found_by: ["manual"]` evidence.
5. **Discover** API key names, API call types, and the core call logic in Python and
   TypeScript/JavaScript code using a full scan (Python AST + regex,
   TypeScript/JavaScript AST + regex, Semgrep AST-pattern matches, and the agent tool-loop
   scanner), `.env` reverse mapping, call-graph tracing, and manual code exploration. Run
   a fresh incremental scan of changed files before every execution. For every AI-agent tool
   loop, show the framework, `file:line`, limit status, paid tools, and risk; a paid tool
   reachable from an unbounded/unknown loop is a hard stop until it is bounded.
4. **Show a table** of API types, call sites, risk level, duplicate/wasteful-call findings, and
   the related key names. Risk and scan freshness are re-read from the current code before
   every run, not reused from the initial onboarding record.
5. **Ask** whether each key is a test key or a production key. Test keys keep the original
   flow; production keys get the mandatory recommendation gate before any price or run-count
   question.
6. **Recommend one call then mock for production keys** in every relevant reply, question, and
   suggestion: verify authentication and response shape with at most one real production call,
   save a sanitized fixture under `.api-guardrail/mocks/`, and use local mock/replay with
   `API_GUARDRAIL_SELF_TEST=1` for later development. Record the completed verification and
   fixture in `production_decision`; later estimates allow 0 production calls. Repeated
   production calls are allowed only after an explicit decline such as "I decline the
   one-call/mock recommendation; run N production calls per run"; silence or "ok" is not a
   decline.
7. **Record the price book once**: ask each API type's price a single time at onboarding and
   store it in `.api-guardrail/registry.json` (`price` + `price_discovery` + `price_history`)
   with `price_book.py`. Never ask again before every run; merge a user-supplied update
   immediately and refresh the dashboard without rerunning. On the first `unknown`, record it
   and recommend that the user ask the project manager/owner; never search for a price.
8. **Save the answers** in `.api-guardrail/registry.json`, including the per-key
   `production_decision` (accepted or explicitly declined) and the standing policy. Later tasks
   read this record first.
9. **Scan before every run**: write a full scan at onboarding and an incremental changed-file
   scan immediately before each estimate; update `last_scan_at`, `last_pre_run_scan_at`, and
   the scan report, and stop on a partial scan.
10. **Estimate from the actual parameters**: read the real CLI arguments, environment values,
    config, and input dimensions; show the multiplication formula and the calls contributed by
    each parameter. For an accepted production decision the estimate is exactly one production
    call; for a test key or an explicit production override it is the user-requested count.
    Read the stored price; **never ask for a price again before a run**. Then show API type,
    risk, key environment, estimated calls, the fixed **100 API-call execution ceiling**, and
    optional estimated cost. Token-priced LLM calls use input/output token counts and a
    separate LLM cost function; ordinary calls use a per-call function. Wait for an explicit
    **Run**. A missing price never blocks the run, but the hard ceiling always applies.
10. **Hard-cap the instrumented copy**: add a guard at the central outbound wrapper that allows
    at most **100 API calls per execution** and terminates the process with exit code `101`
    before attempt 101. For an agent tool loop, also wrap the central tool dispatcher with
    `tool_call_counter.py` / `.mjs`: at most **100 tool calls**, exit code `102`, separate daily
    tool ledger. User approval for more calls must not remove or raise either guard; this is
    true for test and production keys.
11. **Count actual attempts** into a daily ledger, run once, and report **daily cumulative**
    totals by API type. Immediately after every instrumented program exits, run the local
    dashboard with `dashboard_template.py --root . --reuse`; the command reuses or starts the
    panel in the background and returns instead of blocking. The page refreshes itself every 3
    seconds; it is reopened only when the user closed it. Never use `--no-open` for a real run
    and never substitute a URL in text for the browser panel. Token-priced calls use a counted `start`
    event before the request and a matching `finish` event after the response, so provider
    token usage is attached without counting the call twice. There are no per-run call totals.
    A run stopped by the 100 API-call guard is reported as truncated and partial.

## Contents

```text
bin/cli.mjs                    updater CLI behind the one-line update command
lib/                           updater internals: download, tar reader, target detection,
                               skills-lock hash, in-place apply, version comparison
package.json                   npm metadata that makes `npx github:Y-Chase/api-call-guardrail` work
tests/updater.e2e.mjs          offline end-to-end tests for the updater (`npm test`)
tests/skill.e2e.py             offline skill-contract/scanner/counter tests (`npm test`)
tests/new_features.e2e.py      dedicated install-mode + agent tool-loop E2E (`npm run test:features`)
user_guide/
  api-call-guardrail-user-guide.pdf
                               compact user guide: both install modes, every question,
                               dashboard views, troubleshooting

skills/api-call-guardrail/
  SKILL.md                       the complete instructions for the coding agent
  references/
    api-call-and-tool-calling-policy.md
                                 the project standard copied into an existing agent markdown
                                 file for policy-only installs: ceilings, bounds, retries,
                                 pagination, tool-loop limits, waste, tests, secrets, prices,
                                 counting, review checklist, prohibited patterns
  scripts/
    README.md                    usage examples and the ledger contract
    setup_scan_tools.py          mandatory engines + compatible Python/Node runtime installer
    scan_policy.py               shared generated/skill-directory exclusion policy
    env_names.py                 names-only env reader (read_env_names)
    install_mode.py              install-mode status / policy-only block writer
    price_book.py                user-supplied price book (set / unknown / show)
    api_call_scanner.py          Python AST + Python regex scanner
    api_call_scanner.mjs         TypeScript/JavaScript AST + regex scanner
    agent_tool_scanner.py        AI-agent tool-call loop, tool handler, and limit scanner
    scan_api_calls.py            scan orchestrator and cross-validator
    semgrep_api_rules.yml        local Semgrep rules for Python/TS/JS call and env shapes
    api_price.py                 separate per-call and LLM token price functions
    api_call_counter.py          Python counter, daily totals, and fixed 100 API-call hard guard
    api_call_counter.mjs         Node.js counter with the same 100 API-call hard guard
    tool_call_counter.py         Python tool-call monitor: 100 calls, exit 102, tool ledger
    tool_call_counter.mjs        Node.js tool-call monitor with the same hard cap
    dashboard_template.py        EPAM-style liquid-glass daily dashboard with scan freshness
```

Everything else is generated in the project under guardrail:

```text
.api-guardrail/
  .gitignore               generated ignore rules: tools/, scan/, temp/, daily/, mocks/
  registry.json            keys, call types, risk, optional prices, scan state, policy
  daily/YYYY-MM-DD.jsonl   actual API attempts, one JSON line per call (git-ignored)
  daily/YYYY-MM-DD.tools.jsonl  agent tool calls, separate from API totals (git-ignored)
  temp/selfcheck/daily/    isolated mock/self-test ledger (git-ignored, never billable)
  mocks/                   sanitized production-response fixtures for one-call-then-mock (git-ignored)
  scan/latest.json         scan report with runtime/version evidence (git-ignored)
  tools/                   pinned Semgrep, TypeScript, and compatible runtimes (git-ignored)
  temp/<project>-<time>/   retained instrumented copy for user review (git-ignored)
```

No secret values go into these files.

## Tests

```bash
npm test                    # offline updater (22) + skill contract/scanner/counter (401)
npm run test:features       # dedicated install-mode + tool-loop E2E (may install the toolchain)
```

The feature E2E covers both install modes, the real scan orchestrator, the unbounded
paid-tool fixture, the no-source-change pre-run preservation, the 250→100 tool-call hard stop
(exit 102), and the dashboard's tool-call/tool-loop state.

## Install

Obtain a reviewed copy of `skills/api-call-guardrail/` at a commit you have checked, then
copy the whole folder into the skills directory used by your agent:

- `~/.copilot/skills/`
- `~/.claude/skills/`
- `~/.agents/skills/`

Keep `SKILL.md` and the `scripts/` folder together. After `npx skills add`, ask the install-mode
question before any setup. Only full initialization runs the mandatory project-local toolchain
setup; run it explicitly to surface any install error early (the skills CLI copies files but
has no project post-install hook):

```bash
python <skill-dir>/scripts/setup_scan_tools.py --root . --yes
python <skill-dir>/scripts/setup_scan_tools.py --root . --check
```

Semgrep 1.187.0 requires **Python 3.10–3.13**. On a Python 3.14 default, pass a compatible
interpreter explicitly, for example:

```bash
python <skill-dir>/scripts/setup_scan_tools.py --root . \
  --python /path/to/python3.12 --yes
```

or set `API_GUARDRAIL_PYTHON`. The TS/JS AST scanner requires Node 22, 24, or >=26; setup downloads
a portable Node 22 runtime under `.api-guardrail/tools/runtimes/` when the project Node is
incompatible, or use `--node <path>` / `API_GUARDRAIL_NODE`. The `--check` output must show the
exact pinned versions and selected runtimes; a mismatch is a failure. PATH tools are not used
unless `--allow-global-tools` is explicitly passed (and even then their versions are checked).
The scanner invokes the AST channels as explicit runtime subprocess calls and never silently
falls back to regex-only discovery. The dashboard is a mandatory post-run step: the agent
force-opens it in a browser after every instrumented execution, and it is the reference UI for
daily totals and scan/risk freshness.

### Updating an installed copy

The updater is an npm package in this repository, so `npx` runs it straight from GitHub — it is
not fetched from an npm registry, and it installs nothing:

```bash
npx --allow-git=all -y github:Y-Chase/api-call-guardrail update
```

`--allow-git=all` is needed because npm 11.6 and newer refuse to fetch git dependencies unless
allowed (`npm error code EALLOWGIT`). npm releases before that setting simply ignore the flag.

What it does, in order:

1. Finds installed copies: an explicit `--dir`, `skills-lock.json` entries whose source is this
   repository, the conventional agent folders in every parent of the current directory, and the
   same folders under the home directory. Junctions/symlinks are resolved to one real folder.
2. Downloads the skill folder from the newest commit on `main` (codeload tarball, no API token,
   no `git` required) and reads its `version:` from `SKILL.md` frontmatter.
3. Compares versions. A newer remote version is written over the installed copy; files the new
   version no longer ships are removed; the previous folder is copied to
   `<tmp>/api-call-guardrail-backup/<timestamp>-api-call-guardrail/` first.
4. Recomputes the `skills-lock.json` `computedHash` (identical algorithm to `npx skills`) so the
   copy is not reported as locally modified.

| Flag | Effect |
|---|---|
| `--check` | Report only; exit `1` when an update exists, `0` when up to date |
| `-d, --dir <path>` | Skill folder or project root to update; skips discovery |
| `--repo <owner/repo>` | Different source repository (for a fork) |
| `-r, --ref <ref>` | Branch, tag, or commit instead of `main` |
| `--from <dir>` | Use a reviewed local checkout instead of downloading |
| `-n, --dry-run` | Show what would change; write nothing |
| `-f, --force` | Overwrite even when the remote is not newer (downgrade or same-version drift) |
| `--no-backup` / `--no-prune` | Skip the backup copy / keep files the new version dropped |
| `-g, --global` / `-p, --project` | Limit the scope |
| `--json` | Machine-readable result for scripts and CI |

Exit codes: `0` ok, `1` update available (with `--check`) or a copy skipped (drift/local-newer),
`2` error, `3` no installed copy found. `update` never prompts: an older copy is replaced
directly, and the backup path is printed so the change can be reverted.

If `SKILL.md` has no `version:` field (installs made before 2.13.x), the copy is treated as
older and updated. A same-version copy whose content differs — upstream changed without a bump,
or the file was edited locally — is reported as **content drift** and left alone unless
`--force` is passed. A copy newer than the source is never downgraded without `--force`.

## Dashboard — mandatory and browser-opened after every run

From the project root, immediately after every instrumented program exits (success or failure):

```bash
python skills/api-call-guardrail/scripts/dashboard_template.py --root . --reuse
```

`--reuse` always returns: it reuses the running dashboard, or starts a detached background
process, waits for the local health endpoint, opens the browser when needed, prints the URL and
log path, and exits 0. The real dashboard listens on `8787`, the self-test dashboard on `8788`;
the actual port is recorded in `.api-guardrail/temp/dashboard.json` (real) or
`dashboard-self-test.json` (self-test) and reused after a restart.
The page auto-refreshes every 3 seconds, so `--reuse` does not open another tab while a page is
connected; if the user closed the page, the next run opens it again. On Windows the background
server runs under `pythonw.exe` with `CREATE_NO_WINDOW` and a hidden startup window, so no
console window is shown. On macOS/Linux it uses a new session via `start_new_session=True` with
redirected stdio, so no terminal window is created and closing the parent shell does not stop
it. It must never be left running in a foreground terminal; `--stop` terminates the dashboard
for the project when it is no longer needed. The default browser action creates a new
window/tab at `http://127.0.0.1:8787/` (or the next free local port). `--no-open` is rejected
outside explicit test mode (`--self-test` or `API_GUARDRAIL_TEST_MODE=1`); it is never valid for
a guarded run. If the OS browser cannot open, the agent must open the printed URL with its
browser tool and say so; giving the user a URL without a panel is not sufficient.

It binds to `127.0.0.1`, reads the project record and the selected day's API and tool ledgers,
and displays two **separate** views. **API calls** lists one row per call source
(`file:line`) with its own calls/tokens/cost when the ledger carries a `source` label, plus the
risk, key/environment, price and scan evidence; the row from the run-focus file is highlighted
and listed first, other files follow. **LLM tool calls** lists one card per risk point: the
model call that passes `tools`, the tool names (paid/unknown marked), the loop limit, risk and
recommendation — never API counts, tokens or cost. The tool view only exists for projects where
the scan found a loop, the runtime monitor recorded tool calls, or the agent recorded a loop by
hand in the registry after manual code review; manual findings are labelled so the user can
tell them from scanner findings. The dashboard uses only the Python standard
library and sends nothing off the machine. Price and cost fields are always visible: an unknown price is shown as `Unknown`,
never as zero or omitted. Add `--self-test` (or set `API_GUARDRAIL_SELF_TEST=1` for the
counters) to read/write the isolated `.api-guardrail/temp/selfcheck/` ledger for mock and
self-check runs; mock traffic must never enter the real daily billable ledger. A supplied price
is shown in the user's own unit (`CNY`, `USD`, etc.). The dashboard rereads the registry and
daily ledger on every refresh, so a later price update is reflected without rerunning the
program. The **Recorded day** control is a dropdown populated only with calendar days that
contain at least one recorded API or tool call in this project's ledgers (or the self-test
ledger under `--self-test`); it defaults to the latest recorded day and never offers empty
dates.

The API view is **always a horizontal table with one row per API source** — at every viewport
width and every browser zoom level it stays a table and never collapses into stacked cards.
When the available width is smaller than the table, the table wrapper scrolls horizontally
inside the panel, so the page itself never overflows. The table uses fixed column widths and
wrapped text, with `min-width:0` and wrapped values so no field is squeezed or overlapped. The
LLM tool-call risk view remains a set of cards, one per risk point. The EPAM dark/cyan
liquid-glass template can be adapted for a project (driven by registry/scan data, never by
hardcoded project names), but the daily aggregation, always-table per-source layout, separate
tool-risk view, run-focus ordering, local-only binding, browser force-open gate, and registry
fields must remain.

## Core guarantees

- The install mode (full initialization or policy-only) is chosen through the question tool
  after download and before any setup; policy-only creates no `.api-guardrail/`, scans,
  ledgers, dashboard, or runtime counters.
- The API-call channel and the agent tool-calling channel both run on every scan; there is no
  project classification step and no channel is skipped or disabled. Both results are
  reported, including an empty channel. When a scanner is ambiguous, unsupported, or empty,
  the agent manually explores the codebase and records `found_by: ["manual"]` evidence. A
  scanner miss is not proof of absence.
- Prices are asked once per API type at onboarding and stored in the local registry price
  book; the agent never asks again before every run, never searches or browses for a price,
  updates only from user-supplied information, and recommends the project manager/owner on the
  first `unknown` answer.
- Every AI-agent tool/function-calling loop is scanned. Every paid tool needs an explicit max
  steps/turns or tool-call limit; retries, timeouts, and framework defaults are not sufficient.
- The instrumented copy's tool dispatcher is hard-capped at **100 tool calls** and exits with
  code `102`; tool calls are stored in a separate daily ledger and never added to API totals.
- No run without an explicit confirmation.
- The pre-run estimate is derived from the actual invocation parameters and shows the
  parameter → multiplier → call-count formula.
- Every instrumented execution is hard-capped at **100 API attempts** and exits with code
  `101` before attempt 101. Approval for hundreds of calls cannot raise the cap; split work
  into separately reviewed executions instead. A truncated run is reported as partial. The
  cap applies to test and production keys.
- Production keys get a mandatory one-call-then-mock recommendation before any run-count
  discussion. Only an explicit decline permits repeated production calls; the override is
  recorded in the registry and repeated before every estimate. On acceptance, exactly one
  production call runs, its sanitized fixture is stored under `.api-guardrail/mocks/`, and
  `verification_call_completed_at`/`mock_fixture` are recorded; later estimates use 0
  production calls, and subsequent development/tests use local mock/replay with
  `API_GUARDRAIL_SELF_TEST=1`.
- Confirmation is based on estimated call counts; a missing price never blocks a run.
- Price and cost are always visible; a missing price is shown as `Unknown`, never omitted or
  treated as zero.
- The standing procedure is written to the **current project's** agent memory document
  (`AGENTS.md`, or the host agent's existing project instruction file) before discovery and
  refreshed after the run, including the scan gate and scan times. User-global memory is never
  written.
- `.env` values are never read into the agent context: `scripts/env_names.py` /
  `read_env_names` returns key names, paths, and line numbers only.
- Before any paid-API code replacement, a warning and an explicit no-large-scale-duplicate-call
  confirmation are recorded; risky existing logic runs only from a capped temporary copy, and
  the original risk is reported afterward.
- A full scan runs at onboarding; a fresh incremental scan runs before every
  execution. Python AST/regex, TypeScript/JavaScript AST/regex, and Semgrep call evidence is
  cross-validated; missing
  engines and partial scans are hard stops.
- Production keys are called out; unknown key environment is treated as production.
- Risk and scan freshness are revalidated on every run; source changed after either shows a
  stale warning in the dashboard.
- Every outbound attempt is counted once; retries count. The 100 API-call ceiling spans all API
  types and includes retries and failed attempts.
- Token-priced calls count a `start` event before the request and attach provider usage in a
  matching `finish` event after the response; the finish event never increments the count.
- Actual reporting is daily, never per-run.
- Every tool in every LLM tool-call loop has a recorded billing answer (`paid` / `free` /
  `unknown`) in `registry.tool_billing_checks`; paid/unknown tools map to an API type with a
  recorded price answer. `scripts/tool_billing.py gaps` exits 1 while any tool is unanswered or
  a paid tool lacks an API type/price answer, so the run is blocked; an answered `unknown` is
  treated as paid and does not block. The dashboard shows the answer per tool and the gap count.
- After every instrumented program exits, the agent runs the dashboard with `--reuse` and
  ensures its page is open and refreshing (reopening it only if the user closed it). `--no-open`
  is reserved for automated tests, and a URL in text is not a substitute for the panel.
- The dashboard shows one table row per API source (file:line) at every zoom level and
  viewport width; the table wrapper scrolls horizontally instead of collapsing into cards, so
  fixed columns and wrapped values keep text readable and the page itself never overflows. The
  LLM tool-call risk lives in its own tab, one card per risk point, with no API counts.
- The original source is never instrumented: a copy is created under `.api-guardrail/temp/`,
  run, and retained for inspection. It is ignored by git and can be deleted by the user.
- Project writes stay inside `.api-guardrail/`; the only outside write is the single
  project-scoped agent memory document described above. No user-global memory, no global agent
  configuration, and no fallback to `~/.api-call-guardrail/`.
- No external price lookup, no remote scripts, no telemetry.

See [SECURITY.md](SECURITY.md) for the side-effect boundary.
