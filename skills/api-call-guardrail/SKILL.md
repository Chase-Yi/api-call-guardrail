---
name: api-call-guardrail
description: >
  API call cost and call-count discipline for Python and TypeScript/JavaScript coding projects.
  Use this skill whenever a task will run, test, debug, or retry code that can make billable
  outbound API calls, or when an AI agent (tool/function calling) can loop. Ask the install
  mode (full initialization vs policy-only) through the question tool before any setup;
  policy-only copies the standalone project standard in
  `references/api-call-and-tool-calling-policy.md` into an existing agent markdown file. In
  full mode, install and run mandatory Python AST + regex, TypeScript/JavaScript AST + regex,
  Semgrep, and AI-agent tool-loop scans; cross-validate call evidence; find API keys, call
  types, core logic, duplicate/wasteful calls, and risk; always scan API calls and AI-agent
  tool calling together (both channels on every scan, no project classification step) and
  manually explore the codebase when a scanner is uncertain or unsupported; find agent tool
  handlers that make paid API calls
  and require an explicit loop/tool-call limit for each; ask every API-type price once at
  onboarding, store it in the project registry, never ask again before every run, update it
  only from user-supplied information (never search for prices), and recommend asking the
  project manager when the user answers unknown; write the standing process only to the
  current project's agent memory document (never user-global memory); estimate calls from the
  actual invocation parameters and hard-stop every instrumented execution at 100 API attempts
  (exit code 101) and 100 tool calls (exit code 102); require a fresh pre-run incremental scan
  and explicit confirmation before every execution; force-open the local daily dashboard in a
  browser after every execution; and report actual daily call and tool-call totals.
license: MIT
version: 2.19.6
---

# API Call Guardrail

> **INSTALL MODE GATE — ASK BEFORE INITIALIZATION, ONCE PER PROJECT.**
>
> This skill has exactly two install modes. Immediately after the skill files are downloaded
> (`npx skills add ...`) and **before any initialization**, use the host's question tool
> (GitHub Copilot: the ask-questions tool; Claude Code: `AskUserQuestion`) to ask one blocking
> question with exactly these choices:
>
> | Choice | What happens |
> |---|---|
> | **A. Full initialization** | Full project setup: write the standing procedure into project agent memory, install the pinned scan toolchain, run the onboarding scan, create `.api-guardrail/registry.json`, and enforce every run gate in this skill. |
> | **B. Policy-only** | Copy the project standard from `references/api-call-and-tool-calling-policy.md` into an **existing** project agent markdown file (`AGENTS.md`, `.github/copilot-instructions.md`, `CLAUDE.md`, `GEMINI.md`, or `.cursor/rules/*.mdc`). That standard contains only the development and testing rules for billable API calls and LLM tool calling; it contains no instructions about this skill, its scripts, or its scans. Do **not** create `.api-guardrail/`, install the scan toolchain, run scans, create ledgers, start the dashboard, or instrument runs. The policy is advisory. |
>
> - Never initialize, install, scan, or edit project files before the user chooses. Never
>   choose for the user, never default to A or B, and never treat silence as a choice. If the
>   host has no question tool, ask in the reply and stop.
> - For choice B, run
>   `python <skill-dir>/scripts/install_mode.py apply --root . --mode policy-only --json`.
>   It copies the marked block from `references/api-call-and-tool-calling-policy.md` verbatim
>   (`show --mode policy-only` prints the exact text) into exactly one existing agent
>   markdown file, preserves every other line, and records `install_mode: policy-only`. You may
>   also read that file and paste its rules into the target yourself; do not add skill,
>   script, scan, or dashboard instructions to it. If several existing agent markdown files
>   are found, list them from `install_mode.py status --root . --json` and ask the user which
>   document to update, then pass it as `--target <path>`. If no existing agent markdown file
>   is found, do not create one silently: offer choice A or ask for an explicit
>   `--target <path>`.
> - Record the answer in the marked project memory block (`install_mode: full` or
>   `install_mode: policy-only`). Do not ask again in the same project unless the user asks
>   to switch modes. Switching policy-only → full requires the full initialization steps.
> - In policy-only mode, skip every project setup, scan, estimate, ledger, dashboard, and
>   runtime gate below. The remaining sections are the normative policy the project agreed
>   to follow; they are not executable without a mode switch.
>
> **CODING AGENT — FULL INITIALIZATION ONLY. DO THIS BEFORE ANYTHING ELSE.**
>
> **You** — not the user — must explicitly run the scan-tool setup before the first guarded
> scan, estimate, or execution. Do not merely tell the user to run it. Do not skip it because
> `scan_api_calls.py` can auto-install as a fallback. Do not assume an earlier project's tools
> are available. Run these two commands from the project root, using the installed skill's
> `scripts/` directory, and wait for both to succeed:
>
> ```bash
> python <skill-dir>/scripts/setup_scan_tools.py --root . --yes
> python <skill-dir>/scripts/setup_scan_tools.py --root . --check
> ```
>
> `--check` must report `status: ok` for Semgrep and the TypeScript parser. If setup or check
> fails, **stop** and report the exact error. A missing engine or a partial scan is never
> permission to continue with regex-only discovery. This is a required
> action, not a documentation suggestion: many readers skip installation sections, so you must
> execute it yourself.
>
> **SKILL INSTALL / UPDATE GATE — AT THE START OF EVERY SESSION.**
>
> If this skill is missing from the current project, install it yourself — never ask the user to
> copy files:
> `npx skills add https://github.com/Y-Chase/api-call-guardrail --skill api-call-guardrail`.
> Then run the read-only version check before the first guarded task:
> `npx --allow-git=all -y github:Y-Chase/api-call-guardrail check`. When it reports a newer
> version, you must open a blocking user prompt (GitHub Copilot: the ask-questions tool;
> Claude Code: `AskUserQuestion`; other hosts: a direct question) that shows the installed and
> remote versions and offers **Upgrade now** / **Later**. The user decides; never upgrade
> silently, never skip the prompt, and never let a failed check block real work. Full rules are
> in "Skill installation and self-update" below.
>
> **ASK TOOL MANDATE — USE THE HOST'S QUESTION TOOL FOR EVERY GATE.**
>
> If the host agent exposes an interactive question tool (GitHub Copilot: the ask-questions
> tool; Claude Code: `AskUserQuestion`; any equivalent on another host), use that tool for
> every blocking decision in this skill — key classification, the production accept/decline,
> the per-API price question, the Run confirmation, and the update choice. Do not ask these as
> prose in a normal reply. Only when the host has no such tool may you ask a direct question
> and stop. Full rules are in "Asking the user — use the host's question tool" below.
>
> **PRICE LIFECYCLE GATE — ASK ONCE, STORE LOCALLY, UPDATE FROM THE USER.**
>
> Prices are user-supplied facts. Never browse, search, or infer a price from the internet,
> vendor documentation, an invoice, or another project. Never fill an unknown price yourself.
>
> 1. In full initialization, after the initial scan, ask **once per distinct API type** for
>    its price: per-call amount + unit, or input/output token rates + unit. Offer `Unknown`
>    as a complete answer.
> 2. Store the answer in the project's local `.api-guardrail/registry.json` under
>    `api_calls[].price` and `price_discovery`; use `scripts/price_book.py set` /
>    `unknown` or merge the same fields. That file is the price book for later sessions.
> 3. **Never ask the price again before every run.** Before a run, read the stored price.
>    Ask again only when (a) a new API type appears, (b) the user says the price changed or
>    supplies a new price, or (c) the stored answer is unknown and the user now knows it. A
>    user update is merged immediately into the registry and dashboard; do not rerun the
>    program just to price it.
> 4. On the **first unknown answer**, record `price: null`, `price_known: false`, and
>    `price_discovery.response: "unknown"`, and recommend that the user ask the project
>    manager/owner for the real unit price. Show `Unknown` in cost fields and continue; a
>    missing price never blocks a run.
> 5. If the user does not know, force `unknown`; never search, estimate, or invent.
>
> **ENV FILE ACCESS — NAMES ONLY THROUGH THE SKILL FUNCTION.**
>
> Never open, `cat`, grep, diff, copy, or paste `.env`, `.env.*`, a secret-manager export, or a
> credential store, and never run `printenv`/`env`/`set`-style dumps. To discover env key names
> you MUST call the skill's names-only reader:
>
> ```bash
> python <skill-dir>/scripts/env_names.py --root . --json
> ```
>
> or import `read_env_names` from `<skill-dir>/scripts/env_names.py`. It reads env files line
> by line, discards every value immediately, and returns only variable names, file paths, and
> line numbers (`secret_isolation.env_names_only: true`). Values must be loaded by the program
> at runtime and never printed. If a value appears in output, stop and recommend rotation.
>
> **PAID API CODE CHANGE GATE — WARN, CONFIRM, THEN EDIT.**
>
> Before you modify, refactor, or replace any code that can make a paid API call in the
> developer's project, you MUST:
>
> 1. Show a clear warning that names the file/line and describes the paid-call risk, including
>    how the change could create large-scale worthless duplicate calls.
> 2. Use the host's question tool to ask the developer to confirm that the revised logic will
>    not cause a large number of worthless repeated calls.
> 3. Only after an explicit confirmation may you replace the paid-API logic in the real files.
>    Silence, a prior approval, or "looks fine" is not confirmation.
>
> When you only need to run or debug the program, do not fix the original paid-API code in
> place: if existing logic is risky, create a modified temporary copy under
> `.api-guardrail/temp/`, enforce the 100-call cap, and run only that copy. After the run, tell
> the developer exactly where the original paid-API logic is risky and recommend fixing it.
> Never leave the risk only in the temporary copy.
>
> Both rules are project-standing rules: write them into the project memory block below and
> refresh them at close-out.
>
> **AGENT TOOL-CALLING LOOP GATE — LIMIT EVERY PAID TOOL.**
>
> Any AI agent tool/function-calling loop can repeat without end; every turn is usually a
> billable model call, and a tool that hits a paid API is billable again. Before running or
> debugging Python or TypeScript/JavaScript agent code, run the tool-loop scan (part of
> `scan_api_calls.py`) and inspect `.api-guardrail/scan/latest.json` → `agent_tool_calls`:
>
> - `sites[]`: every detected agent loop or framework-managed tool cycle, with `framework`,
>   `file:line`, `limit.status` (`bounded`, `bounded-by-loop`, `default-bounded`,
>   `retry-only`, `time-bounded`, `unbounded`, `unknown`) and `risk`.
> - `tool_definitions[]`: every tool and whether its handler makes a paid API call
>   (`paid_api`), with evidence.
> - `summary.paid_call_without_limit_count`: paid calls/tools reachable from an
>   unbounded/unknown/retry-only loop. **This must be 0 before a run.**
>
> Rules:
> 1. Every tool whose handler can make a paid API call must have an explicit bound: a max
>    steps/turns/iterations limit, a max tool-call budget, or a bounded `for`/`while` loop.
>    A retry limit, a timeout, or a framework default is not sufficient for a paid tool.
> 2. If the scan reports an unbounded/unknown paid tool loop, do not run the original. Add
>    the bound in the capped `.api-guardrail/temp/` copy (never in the original without the
>    paid-API edit gate), and wrap the copy's central tool dispatcher with
>    `scripts/tool_call_counter.py` / `scripts/tool_call_counter.mjs`.
> 3. The tool-call monitor is mandatory for every instrumented agent run:
>    `MAX_TOOL_CALLS_PER_EXECUTION = 100`, `TOOL_BUDGET_EXIT_CODE = 102`, exit before tool
>    call 101. It counts every tool invocation including retries and failures, writes a
>    separate `.api-guardrail/daily/<day>.tools.jsonl` ledger, and cannot be raised by
>    approval or configuration.
> 4. After the run, report the original `file:line` loop and the tool(s) without a limit,
>    with the recommended real fix (`max_steps`, `max_turns`, `max_iterations`,
>    `tool_calls_limit`, `maxToolCalls`, `stopWhen: stepCountIs(N)`, or an equivalent
>    bound). Never present the temporary-copy cap as a fix of the original.
> 5. In policy-only mode, state the finding and recommended bound; do not install or run
>    the monitor.
>
> **DUAL-CHANNEL MANDATE — ALWAYS SCAN API CALLS AND AGENT TOOL CALLING TOGETHER.**
>
> There is no project classification step. This skill always monitors **both** channels, in
> every project, on every scan:
>
> 1. **API-call channel** — every billable outbound call: direct HTTP, SDK clients,
>    GraphQL/gRPC, WebSocket/SSE, shell/CLI wrappers, and the model request itself when it is
>    paid.
> 2. **Agent tool-calling channel** — every agent tool/function-calling loop, its tool
>    definitions and handlers, which handlers make paid API calls, and whether each paid tool
>    has an explicit loop/tool-call limit.
>
> Rules:
>
> 1. Always run the orchestrator `scan_api_calls.py`; it runs the Python AST/regex,
>    TypeScript/JavaScript AST/regex, Semgrep, and agent tool-loop channels. Never run only one
>    channel, and never skip a channel because the project "looks like" it only needs one.
> 2. Report both channels in every scan summary, including the empty ones. A channel that found
>    nothing is reported as empty together with the evidence that it ran.
> 3. If a scanner is uncertain, unsupported, finds nothing, or the framework/dispatcher is
>    generated or hidden, **explore the codebase yourself**: entrypoints, agent construction,
>    tool registry/dispatch, model client, SDK wrappers, language-server
>    definitions/references, lockfiles, and one end-to-end model → tool → model trace. Record
>    manual findings with `found_by: ["manual"]`, the evidence, and a confidence. A scanner
>    miss is not proof of absence, and a regex hit is not proof of a call.
> 4. Never conclude that a project does not need the tool-call channel. When there is no agent
>    loop, the tool scanner reports zero sites and the API channel still runs; when there are
>    no paid API calls, the API channel reports zero candidates and the tool channel still runs.
> 5. In policy-only mode, state both channels as project rules only; do not install or run
>    tools.
>
> **DASHBOARD SOURCE MODEL GATE — SEPARATE API CALLS FROM LLM TOOL CALLS, FOCUS FIRST.**
>
> 1. The dashboard has two **separate** views and they never nest. **API calls** = one row per
>    source (`file:line`), with calls/tokens/cost when attributed. **LLM tool calls** = one
>    card per risk point (the model call that passes `tools`, the tool names, the loop limit,
>    risk, recommendation) with no API counts. Never put tool-call text or links under an API
>    row.
> 2. One risk point per place that passes a `tools` list. The inner
>    `for call in message.tool_calls` dispatch loop and the bare `run_tool(...)` call belong to
>    the same place; they are never separate findings.
> 3. Before every run, record `registry.run_focus`: `scope: "file" | "files" | "project"`, the
>    target file(s), the command, and the time. The dashboard highlights and lists the
>    focus-file sources first and every other file after. A whole-project run uses
>    `scope: "project"` and shows every source in risk order. Never invent a focus.
> 4. Pass the optional `source="file:line"` label to the API and tool counters so counts land
>    on the right row. When a ledger row has no source, the dashboard marks the count
>    `focus-inferred` or `type total (not source-attributed)` — never silently pretend it is
>    exact.
> 5. The template and scanners are data-driven: adapt them generically for a project's call
>    shapes or presentation when the scan + your own exploration show a gap, and keep the
>    contract (separate views, run-focus ordering, daily ledgers, recorded-day filter,
>    force-open dashboard, 100-call/100-tool-call ceilings).
>
> **TOOL → API BILLING GATE — ASK FOR EVERY TOOL'S BACKING API, THEN ITS PRICE.**
>
> Finding a tool loop is not the end of discovery. Every tool the model can call is a possible
> standalone paid API, so every tool needs a recorded user answer **before any run**:
>
> 1. List every tool name reachable from the model request at each LLM tool-call risk point
>    (the scan's `tools` list plus your own reading of the dispatcher). Do not skip a tool
>    because its handler looks free — the model can call any of them.
> 2. For each tool, ask **one question per tool** through the host's question tool: “Is the API
>    behind tool `<name>` (handler `<file:line>`) paid/billable?” Options: **Paid API** /
>    **Not paid (local or free)** / **Unknown** / **Covered by an existing API type**. Never
>    infer the answer from a handler name or from silence.
> 3. If paid or unknown: name the API type (`provider::operation`), register it in
>    `api_calls`, and ask the existing once-per-type price question (provide price / Unknown).
>    If the type already has a stored price answer, confirm the mapping instead of re-asking
>    the price.
> 4. Record every answer in `registry.tool_billing_checks[]`
>    (`scripts/tool_billing.py record ...`) or merge the same fields:
>    `{loop, tool, handler, billing: paid|free|unknown, api_type, asked_at, source}`.
> 5. **Do not run while any tool in a tool-call risk point has no recorded answer.** This hard
>    stop is separate from price: an answered `unknown` is recorded, treated as paid, and the
>    run may continue with an Unknown cost — but a missing answer blocks the run until the
>    question is asked. A bounded loop still needs the answer; a bound does not make a paid
>    call free.
>
> **PROJECT AGENT MEMORY MANDATE — PROJECT-SCOPED ONLY.**
>
> Before you inspect, estimate, test, debug, or run a Python or TypeScript/JavaScript program
> that can make a billable API call, write the complete guardrail process below into the
> **agent memory document of the current project only**.
> This is not optional and it is not a one-time setup. Each API-call task must start by
> confirming that the process is already present in the project's agent memory and by
> re-asserting it for the current project. If the memory entry is absent, create it before
> doing anything else.
>
> Select exactly one project memory target, in this order:
>
> 1. If `AGENTS.md` exists at the project root, update only the marked block there.
> 2. Otherwise, if the host agent's project instruction file already exists, update only the
>    marked block there: `.github/copilot-instructions.md` for GitHub Copilot, `CLAUDE.md` for
>    Claude Code, or the equivalent project instruction file for the host agent.
> 3. Otherwise, create `AGENTS.md` at the project root and add the marked block.
>
> Never write `/memories/api-call-guardrail.md`, `~/.api-call-guardrail/LONG_TERM_MEMORY.md`,
> `~/.copilot/`, `~/.claude/`, or any other user-level/global memory location. The only
> permitted write outside `.api-guardrail/` is this one project memory document. If the
> project memory target cannot be written, stop and report the exact path; never fall back to
> global memory.
>
> The memory entry must preserve this standing procedure, in an idempotent block:
>
> ```markdown
> <!-- api-call-guardrail:begin -->
> install_mode: full
> ## API call guardrail — standing procedure
> 1. **Coding agent setup gate:** on first use in a project, YOU must explicitly run
>    `setup_scan_tools.py --root . --yes`, then `--check`; auto-install during a later scan is
>    only a fallback. Do not continue when Semgrep or the TypeScript parser is missing,
>    broken, or unchecked. Record the setup result in this memory entry.
> 2. For every Python or TypeScript/JavaScript program that can make a billable API call:
>    discover key names, API call types, core call logic, and risk (including duplicate or
>    wasteful calls) before running anything.
> 3. Use all four language channels: Python AST, Python regex, TypeScript/JavaScript AST, and
>    TypeScript/JavaScript regex; cross-validate call evidence with Semgrep AST patterns.
>    A regex hit is not proof; a scanner miss is not proof that no call exists.
> 4. Run a full scan at onboarding, then a fresh incremental scan of changed files immediately
>    before every execution. Write `last_full_scan_at`, `last_pre_run_scan_at`, scan status,
>    report path, and changed files into the registry. Revalidate risk against the current code
>    every time; stale scan/risk evidence must be shown and fixed before the estimate.
> 5. Use the host's question tool for every question when it exists. Show the discovery and
>    risk tables, then ask only whether each key is test or production. Do not ask for a price
>    or a run count in the same message when any key may be production.
> 6. **Production-key recommendation gate.** If any key is production, the agent must
>    proactively recommend the production-safe path in every reply, question, and suggestion:
>    make **at most one real production call** to verify the integration, capture a sanitized
>    mock response, and use a local mock/replay path for all subsequent development and tests.
>    Ask for an explicit decision: accept the one-call-then-mock recommendation, or explicitly
>    decline it. Silence, "ok", or a previous approval is not a decline. After the one verified
>    call, record its completion and sanitized fixture; later estimates use 0 production calls.
>    Only after a clear decline may the agent ask for and follow the user's production call
>    count per run; record the override. Test keys keep the normal flow (optional price,
>    estimate, explicit Run).
> 7. Save the approved classifications, prices, and production decision/override in the
>    project's `.api-guardrail/registry.json`.
> 8. Before every execution: re-read the current core logic and refresh risk and risk evidence
>    if bounds or waste changed; show estimated calls by API type and any known estimated cost;
>    wait for an explicit "Run"; price is optional and a missing price never blocks a run.
>    After the initial full scan, ask every distinct API type once whether its price is known
>    (per-call or input/output token rates) and record the answer in the registry; "unknown"
>    is a complete answer.
>    For production keys, repeat the one-call-then-mock recommendation in every pre-run reply,
>    question, and suggestion until the user accepts or explicitly declines; after acceptance,
>    remind that remaining work uses the mock; after a recorded decline, still show the
>    production override and the hard cap before every run. If a price arrives later, merge it
>    into the registry and refresh the dashboard; do not rerun the program just to price it.
> 9. **Estimate from the actual invocation parameters, then hard-cap the execution.** Before
>    any run, read the real CLI arguments, environment values, config, and input dimensions
>    that the program will receive, and compute the expected call count with an explicit
>    formula (for example `--rows 250 × 1 request/row × 2 retries = 500`). Show that formula,
>    not only the static code bound. In the disposable copy, instrument the central outbound
>    wrapper with code that allows **at most 100 API calls per execution** and force-stops the
>    process (exit code 101) before attempt 101. This cap is unconditional for test and
>    production keys: user approval for hundreds of calls, a larger estimate, or an instruction
>    to bypass it must never remove or raise it. If the approved scope exceeds 100 calls, split
>    it into separately reviewed executions; never claim a truncated run is complete.
> 10. Instrument a copy under `.api-guardrail/temp/` (never the original program), count every
>     outbound attempt (retries included) once, and report daily cumulative totals by API type
>     after the run. After every instrumented program exits, run the local dashboard with
>     `--reuse`; it ensures the page is open and refreshing, reopening it only if the user closed
>     it. Never use `--no-open` for a real run and never substitute a URL for the panel. For
>     token-priced LLM calls, count the start
>     before the request and attach prompt/completion tokens in the matching finish event after
>     the response; never count the finish event again. Use the LLM token cost function, never
>     a per-call price.
> 11. Never open, read, print, copy, or paste `.env` or secret-store values. Call
>     `scripts/env_names.py` / `read_env_names` for names, paths, and line numbers only. If a
>     value appears in output, stop and recommend rotation. Never invent a price; never present
>     a per-run total.
> 12. At the end of every API-call task, refresh this memory entry with the last enforced date,
>     project path, scan times, and daily totals, so the next task starts from the same
>     discipline.
> 13. At the start of every session, check this skill for a newer release; when one exists, open
>     a blocking prompt with the installed and remote versions and let the user choose **Upgrade
>     now** or **Later**. Never upgrade silently.
> 14. **Paid API code change gate.** Before replacing paid-API logic in project files, warn the
>     developer, ask through the question tool whether the new logic can cause large-scale
>     worthless duplicate calls, and edit only after explicit confirmation. Run risky paid-API
>     code only from a capped copy under `.api-guardrail/temp/`, then report where the original
>     logic is risky and recommend fixing it.
> 15. **Agent tool-loop limit.** Every AI agent tool/function-calling loop must have an
>     explicit max steps/turns/iterations or max tool-call bound. A retry limit, a timeout,
>     or a framework default is not enough for a tool whose handler makes a paid API call.
>     The tool-loop scan (`agent_tool_calls` in the scan report) must show 0 paid calls
>     without a limit before a run. Count one risk point per place that passes a `tools`
>     list; the inner tool-call dispatch loop and the bare dispatcher call belong to the
>     same place. Wrap the instrumented copy's central tool dispatcher with
>     `tool_call_counter.py` / `.mjs`: 100 tool calls per process, exit code 102.
> 16. **Install mode.** Record `install_mode: full` or `install_mode: policy-only` here.
>     Policy-only writes only this block into an existing project agent markdown file and
>     never installs scans, ledgers, the dashboard, or runtime counters.
> 17. **Scan both channels, always.** Every scan covers billable API calls **and** AI-agent
>     tool calling; there is no project classification step and no channel is ever skipped.
>     Run the orchestrator, report each channel's result even when it is empty, and when a
>     scanner is uncertain, unsupported, or finds nothing, explore the codebase manually and
>     record `found_by: ["manual"]` + evidence in the registry (`agent_tool_calls` for agent
>     loops, the API type's risk fields for other paid loops).
> 18. **Price lifecycle.** Ask once per API type at onboarding and store the user-supplied
>     price in `.api-guardrail/registry.json` (`price_book.py`). Never ask again before
>     every run; update from user conversation. On the first `unknown`, record it and
>     recommend asking the project manager/owner; never search for or invent a price.
> 19. **Dashboard sources and run focus.** Keep the dashboard views separate: API calls are
>     one row per source `file:line`; LLM tool calls carry only the tool-call risk points and
>     never API counts. Before every run, record `registry.run_focus` (file/files/project) so
>     the source the user asked to run is highlighted and listed first; other files follow.
>     Pass `source="file:line"` to the API/tool counters; mark unattributed counts honestly.
> 20. **Tool billing gate.** For every tool in every LLM tool-call loop, ask whether the API
>     behind the tool is paid (`paid` / `free` / `unknown`); paid or unknown → map it to an
>     API type and ask the once-per-type price question; record every answer in
>     `registry.tool_billing_checks`. An unanswered tool blocks the run; `unknown` is treated
>     as paid and recorded. Never infer billing from a handler name.
> <!-- api-call-guardrail:end -->
> ```
>
> Do not replace the whole project memory document. Insert or update only the marked block,
> preserving all other project instructions. Never put a secret value, credential, request
> payload, or API response in the memory document. This project-scoped memory write is
> required for every API-call run, in addition to the project record; it does not replace
> `.api-guardrail/registry.json`. There is no user-global fallback.

This skill contains one instruction file plus supporting code in `scripts/`. The rest is
generated inside the project under `.api-guardrail/`:

| File | Purpose |
|---|---|
| `.api-guardrail/registry.json` | The project record: keys, API call types, risk, optional prices, scan timestamps/status, and the standing monitoring policy. |
| `.api-guardrail/daily/YYYY-MM-DD.jsonl` | One line per actual outbound API attempt. Counts are accumulated **per day**, never per run. |
| `.api-guardrail/scan/latest.json` | Latest three-channel candidate report, including cross-validation and inspectable snippets. |
| `.api-guardrail/.gitignore` | Generated ignore rules for `tools/`, `scan/`, `temp/`, `daily/`, and `mocks/`; `registry.json` stays reviewable and is not ignored. |
| `.api-guardrail/tools/` | Project-local, git-ignored installation of Semgrep, TypeScript, and compatible scanner runtimes. |
| `.api-guardrail/temp/selfcheck/daily/` | Isolated ledger for mock/self-check runs; never participates in billable totals. |
| `.api-guardrail/mocks/` | Sanitized production-response fixtures for the recommended one-call-then-mock path; git-ignored and never used for billable counts. |
| `scripts/setup_scan_tools.py` | Mandatory first-run installer for Semgrep, TypeScript, and compatible scanner runtimes. |
| `scripts/scan_policy.py` | Shared generated/skill-directory exclusion policy for all scan channels. |
| `scripts/env_names.py` | Names-only env reader: `read_env_names` / CLI returns key names, file paths, and line numbers; values are discarded line by line. |
| `scripts/install_mode.py` | Install-mode helper: `status` is read-only; `apply --mode policy-only` writes or updates the marked policy block in one existing project agent markdown file; full initialization follows the gates in this file. |
| `scripts/price_book.py` | Local, user-supplied price book: `set` records a per-call or LLM-token price; `unknown` records the explicit unknown answer plus the project-manager recommendation; `show` prints stored prices. Never reads `.env` or a network. |
| `scripts/api_call_scanner.py` | Python AST + Python regex candidate scanner and `.env` name mapper. |
| `scripts/api_call_scanner.mjs` | TypeScript/JavaScript AST + regex candidate scanner. |
| `scripts/scan_api_calls.py` | Scan orchestrator: runs both language scanners, Semgrep, and the agent tool-loop scanner; cross-validates call evidence and writes the scan report. |
| `scripts/agent_tool_scanner.py` | AI-agent tool/function-calling loop scanner: detects mainstream Python and TypeScript/JavaScript agent stacks, tool definitions, paid handlers, loop/tool-call limits, and unbounded paid tool loops. Runs as part of `scan_api_calls.py`. |
| `scripts/semgrep_api_rules.yml` | Local Semgrep AST-pattern rules for Python and TypeScript/JavaScript call/env candidates. |
| `scripts/api_price.py` | Separate per-call and LLM token price functions, including text-based token estimation. |
| `scripts/mock_fixture.py` | Preflights fixture destinations and saves sanitized mock responses atomically with retries and fallback directories; a save failure never authorizes another production call. |
| `scripts/api_call_counter.py` | Python counter template: pre-request start, post-response finish with tokens, hard cap, and daily totals. |
| `scripts/api_call_counter.mjs` | Node.js counter template with the same two-phase ledger and hard-cap rules. |
| `scripts/tool_call_counter.py` | Python tool-call monitor template: central dispatcher wrapper, 100 tool calls per process, exit 102, separate daily tool ledger. |
| `scripts/tool_call_counter.mjs` | Node.js tool-call monitor template with the same hard cap and separate ledger. |
| `scripts/dashboard_template.py` | The local daily dashboard UI template, with the EPAM dark/cyan Apple-style liquid-glass styling, scan/risk freshness indicators, one table row per API source at every zoom level, and the post-run `--reuse` browser force-open gate. |

All executable examples live in `scripts/`. Use them as templates for the project under
guardrail; do not copy code fragments into a second implementation unless the project's
runtime requires an adapter.

### Skill installation and self-update

The skill lives in one GitHub repository and is distributed through the skills CLI. Install it
with the command below — do not copy the folder by hand, because `skills-lock.json` is what
keeps `npx skills check`/`list` accurate:

```bash
npx skills add https://github.com/Y-Chase/api-call-guardrail --skill api-call-guardrail
```

That writes the canonical copy to `.agents/skills/api-call-guardrail/`, links the host agent's
folder (for example `.claude/skills/api-call-guardrail`), and records the source in
`skills-lock.json`. Add `-g` for a user-global install. After installing, ask the
install-mode question from the top gate; only **A. Full initialization** runs the scan-tool
setup gate and the onboarding scan. Choice B writes the policy block only.

#### Version check — read-only, once per session

At the start of every session, before the first guarded task, and again before the final report
of a long multi-step task, run:

```bash
npx --allow-git=all -y github:Y-Chase/api-call-guardrail check
```

`--allow-git=all` is required because npm 11.6+ refuses to fetch git dependencies unless git is
allowed (`EALLOWGIT`); older npm versions ignore the flag. `check` writes nothing. Exit codes:
`0` up to date, `1` update available (or a copy skipped), `2` error, `3` no installed copy
found. Add `--json` for machine-readable output, `-g`/`-p` to limit scope, and `--dir <path>`
for one copy. Do not run the check more than once per hour per project; reuse the result stored
in the registry's `skill_update` block.

#### Update gate — the user decides, never the agent

An update overwrites installed files, so it is never silent and never automatic. When the check
reports a newer remote version:

1. Stop before continuing the guarded task and open a blocking prompt through the host agent's
   question UI — GitHub Copilot: the ask-questions tool; Claude Code: `AskUserQuestion`; any
   other host: a direct question in the reply. A sentence in normal output is not a prompt.
2. Show the installed version, the remote version, and a short summary of the change. Offer two
   choices: **Upgrade now** and **Later**.
3. **Upgrade now** — run:
   ```bash
   npx --allow-git=all -y github:Y-Chase/api-call-guardrail update
   ```
   Wait for it to finish, then record the new version in `skill_update`, re-read the updated
   `SKILL.md` (its rules may have changed), re-run `setup_scan_tools.py --check`, upgrade the
   scan toolchain if the pinned versions changed, and continue the original task. The previous
   copy is kept under `<tmp>/api-call-guardrail-backup/<timestamp>-api-call-guardrail/`.
4. **Later** — continue with the installed version, store `deferred_version` and `checked_at` in
   `skill_update`, do not ask again in the same session, and ask again next session.
5. Never upgrade or downgrade without an explicit user choice, and never hide an available
   update. If the user asks for a preview, run `update --dry-run` first.
6. Exit `2` — report the exact error and continue with the installed copy; the check must never
   block real work. Exit `3` — the skill is running from a raw checkout or an unmanaged copy;
   skip the gate and say so.

Other flags: `--dir <path>` (one copy), `--repo <owner/repo>` (fork), `--ref <branch|tag|sha>`,
`--from <dir>` (reviewed checkout), `-f, --force` (same-version drift or downgrade),
`--no-backup`, `--no-prune`, `-q`, `--json`.

### Install modes — full initialization vs policy-only

The mode is chosen through the question tool immediately after download and **before any
initialization** (see the top gate). It is recorded in the project memory block as
`install_mode`.

**A. Full initialization** — the default enforcement path:

1. Choose the project memory target (existing `AGENTS.md`, then the host agent's existing
   project instruction file, otherwise create `AGENTS.md`) and record `install_mode: full`.
2. Run `setup_scan_tools.py --root . --yes`, then `--check`; both must succeed.
3. Run `scan_api_calls.py --root . --phase init --update-registry --json`. The report now
   includes `agent_tool_calls`; inspect it before the first run.
4. Create or merge `.api-guardrail/registry.json` (Phase 3) with the scan fields, including
   the agent tool-loop findings and the policy flags.
5. Enforce every scan, estimate, confirmation, ledger, dashboard, and tool-loop gate in
   this skill for all later tasks.

**B. Policy-only** — the project standard only, no enforcement:

- Run `python <skill-dir>/scripts/install_mode.py apply --root . --mode policy-only --json`.
  The helper copies the marked block from
  `references/api-call-and-tool-calling-policy.md` — the project's development and testing
  standard for billable API calls and LLM tool calling — into exactly one **existing** agent
  markdown file in this order: `AGENTS.md`, `.github/copilot-instructions.md`, `CLAUDE.md`,
  `GEMINI.md`, `.cursor/rules/*.mdc`. It preserves every unrelated line, is idempotent, and
  records `install_mode: policy-only`.
- That reference file is written for developers and reviewers: it states the rules and
  constraints only (hard ceilings, bounds, retries, pagination, tool-loop limits, waste
  prevention, test and fixture rules, secrets, prices, counting, a review checklist, and
  prohibited patterns). It deliberately contains **no** skill, script, scan, ledger, or
  dashboard instructions, so it reads as the project's own standard.
- You may instead read the reference file and paste its rules into the target yourself; use
  `install_mode.py show --mode policy-only` when you need the exact text.
- Do **not** create `.api-guardrail/`, install the scan toolchain, run scans, create
  ledgers, start the dashboard, or instrument runs. No runtime enforcement exists in this
  mode; the block is a standing project rule.
- If several existing agent markdown files are found, list them with
  `install_mode.py status --root . --json` and ask the user which document to update before
  writing; pass the choice as `--target <path>`.
- If no existing agent markdown file is found, the helper exits `3` with
  `status: no-target`. Do not silently create `AGENTS.md`: offer full initialization or ask
  the user for an explicit `--target <path>`.
- `install_mode.py status --root . --json` is read-only and reports the recorded mode,
  target, and every candidate file.
- If the user later asks for enforcement, ask once whether to switch to full
  initialization; a switch runs the full steps above and updates the block to
  `install_mode: full`.

### Asking the user — use the host's question tool

Every answer this skill requires is a blocking user decision: key classification, the
production accept/decline, each per-API price question, the Run confirmation, and the
skill-update choice. When the host agent has an interactive question tool, you MUST use it
instead of asking inside ordinary reply text:

| Host | Question tool |
|---|---|
| GitHub Copilot (VS Code) | ask-questions tool (`vscode_askQuestions`) |
| Claude Code | `AskUserQuestion` |
| Another host | any equivalent dialog, menu, or selection tool |

Rules:

- Put the real choices in the tool, for example `A. Run once, then mock (recommended)` /
  `B. I explicitly decline the mock recommendation`; `Upgrade now` / `Later`; or `Run` /
  `Reduce scope` / `Cancel`. A question in prose is not a question when a tool exists.
- Use freeform input only when the user must supply a value (price, amount, unit, call count).
- Ask one decision per prompt. Never bundle key classification, price, production decision,
  and run approval into one question.
- Never request a secret value through the question tool or chat. If a value must be entered,
  tell the user to type it directly in the terminal.
- After the tool returns, restate the answer in one line and continue. If the user cancels,
  stop and do not run.
- Only when the host has no question tool may you ask as a direct question in the reply and
  then stop and wait. Do not bury a question in prose alongside other work.

### Price lifecycle — ask once, store locally, update from the user

The price book is the project registry (`.api-guardrail/registry.json`). Prices are
**user-supplied facts**; the agent must never search for, infer, or invent a price.

At full onboarding, after the initial scan, ask every distinct API type **once**:

- `per_call`: "What is the price for one call, and in what unit? (`Unknown` is a complete
  answer.)"
- `llm_tokens`: "What are the input and output token prices, and in what token unit?
  (`Unknown` is a complete answer.)"
- Always add: "If you don't know, choose `Unknown` — please ask the project
  manager/owner for the real price and tell me later. I will not search for it."

Record the answer with the helper (or merge the same fields into the registry):

```bash
python <skill-dir>/scripts/price_book.py set --root . --type vendor::order_detail \
    --amount 0.12 --unit CNY --json
python <skill-dir>/scripts/price_book.py set --root . --type llm::chat_completion \
    --mode llm_tokens --unit USD --input-per-million 0.50 \
    --output-per-million 1.50 --json
python <skill-dir>/scripts/price_book.py unknown --root . --type vendor::order_detail --json
python <skill-dir>/scripts/price_book.py show --root . --json
```

The helper writes `api_calls[].price`, `price_discovery`, and `price_history` and never
reads `.env` or makes a network request.

| Stored state | Before a run | Ask the price again? |
|---|---|---|
| `provided` (per-call or token rates) | Read the stored price; show it in the estimate and dashboard. | **No.** |
| `unknown` | Show `Unknown` and `cost not tracked`; the run still proceeds on call counts. | **No**, unless the user now says they know it. |
| New API type discovered | Ask once for that type. | Yes, once. |
| User supplies or updates a price | Merge it into the registry immediately, record history, refresh the dashboard. | No re-ask; no rerun just to price it. |

Rules:

- **Never ask the same type again before every run.** A stored price is read, not re-asked.
  Ask again only for a new type, a user-supplied change, or an `unknown` the user now knows.
- **First `unknown` triggers the project-manager recommendation.** Store `price: null`,
  `price_known: false`, `price_discovery.response: "unknown"`, and
  `recommended_ask_project_owner: true`; tell the user plainly to ask the project
  manager/owner for the real unit price.
- **Never search, browse, or infer a price.** Do not query vendor pricing pages, an invoice,
  a colleague's project, or a search engine. If the user does not know, force `unknown`.
- A missing price never blocks a run; show `Unknown`, never `$0` or "free".

### Tool billing — ask for every tool in every LLM tool loop

A tool loop often hides one or more outbound APIs inside tool handlers. The scan can prove
which handlers make HTTP/SDK calls, but only the user can confirm who bills them. This gate is
mandatory even when the scan already found the loop, even when the loop is bounded, and even
when the project already has some API types registered.

1. **List the tools.** For every LLM tool-call risk point (scanner site or manual finding),
   collect every tool name the model can call. If the tool list cannot be resolved, read the
   dispatcher yourself and write the names into the registry's `agent_tool_calls`; do not
   continue with an empty list.
2. **Ask billing per tool.** Through the host's question tool, one question per tool:

   ```text
   Tool `get_paid_weather` (handler llm_tool_calling.py:25) — is the API behind this tool billable?
   A. Paid API  B. Not paid (local or free)  C. Unknown  D. Covered by an existing API type
   ```

   Use the existing type for **D**; use **B** only for a handler that cannot produce a bill
   (pure local computation, in-memory cache, test fixture). A handler that calls a vendor,
   model, database, or any remote service is **A/C**, never **B**.
3. **Paid → API type → price.** For **A/C**, map the tool to a stable `provider::operation`
   type, add it to `api_calls` if new, then run the price lifecycle for that type (§ "Price
   lifecycle"): ask once whether the user knows the price, store `provided` or `unknown`, and
   never ask again before every run. If the type exists with a price answer, say what is stored
   and only confirm the mapping.
4. **Free → no price.** For **B**, record `billing: "free"` and do not ask a price.
5. **Record the answer.** Use the helper (it validates the API type, updates the registry
   atomically, and re-reads the price state):

   ```bash
   python <skill-dir>/scripts/tool_billing.py record --root . \
       --loop llm_tool_calling.py:107 --tool get_paid_weather \
       --handler llm_tool_calling.py:25 --billing paid \
       --api-type vendor::paid_weather
   python <skill-dir>/scripts/tool_billing.py list --root . --json
   python <skill-dir>/scripts/tool_billing.py gaps --root . --json   # exit 1 = do not run
   ```

   Or append the same fields to `registry.tool_billing_checks`:

   ```json
   {"loop": "llm_tool_calling.py:107", "tool": "get_paid_weather",
    "handler": "llm_tool_calling.py:25", "billing": "paid",
    "api_type": "vendor::paid_weather", "asked_at": "2026-12-03T10:00:00Z",
    "source": "user"}
   ```

   A different loop, a renamed tool, or a new tool is a new check; never reuse an answer for a
   tool you did not ask about.
6. **Unknown is recorded, not skipped.** If the user cannot answer, record
   `billing: "unknown"` with the mapped API type, treat it as paid, recommend asking the
   project manager/owner, and continue with an Unknown price after the answer is recorded.
7. **No record, no run.** Before every execution, compare the latest scan's tools with
   `tool_billing_checks`. Any tool without a record → ask now and stop until it is recorded.
   The dashboard shows the gaps (`tool_billing_gaps`) and the per-tool answer on each risk card.

### Environment secret isolation

`.env`, `.env.*`, and secret-manager payloads are value-isolated from the agent context:

- **Use the skill's names-only reader.** Run
  `python <skill-dir>/scripts/env_names.py --root . --json` or import `read_env_names` from
  `scripts/env_names.py`. It reads env files one line at a time, discards every value on that
  line, and returns only variable names, file paths, and line numbers. The same function backs
  the Python scanner's `env_declarations`, so both paths produce identical names-only output.
  `secret_isolation` in the output records this guarantee.
- You (the coding agent) must never open, `cat`, grep, diff, copy, or paste a `.env` file, a
  secret-manager export, or a credential store. Do not run `printenv`, `env`, `Get-ChildItem
  Env:`, `set`, or equivalent commands. Use `env_names.py` / `read_env_names` or the scan
  report's `env_declarations` / `env_keys` names only.
- Run instrumented programs with the variables loaded at runtime by the program itself; never
  echo, log, or include a value in a URL, header dump, error message, prompt, report, or chat
  message. Sanitize captured output before showing it.
- Never ask the user to paste a key or token into chat. If a value must be entered, the user
  types it directly in the terminal.
- If a value becomes visible in a terminal, message, log, or model context, do not repeat it;
  tell the user it was exposed and recommend rotating the credential.

### Paid API code changes — warn, confirm, then edit

Editing paid-API logic is a separate gate from running it. Changing a retry, loop, pagination,
fan-out, caching, or deduplication path can multiply billable calls even when the code looks
smaller. The agent must not silently replace such logic in the developer's files.

1. **Warn before editing.** Show a warning with the exact `file:line`, the paid API involved,
   the current risk (bounds, retries, loops, duplicate or unchanged-data calls), the proposed
   change, and how the change could cause **large-scale worthless duplicate calls**.
2. **Ask, then wait.** Use the host's question tool (see "Asking the user") with explicit
   choices such as `Confirmed — the revised logic will not cause large-scale worthless
   duplicate calls` / `Revise the plan` / `Cancel`. Only the explicit confirmation choice
   permits the edit. Silence, a previous approval, or "looks fine" is not confirmation.
3. **Record the decision.** Store the confirmation in `.api-guardrail/registry.json` under
   `paid_api_edit_confirmations` (timestamp, files, symbol, risk summary, decision) before
   editing. If the user chooses revise or cancel, do not edit the file.
4. **Run risky logic only from a temporary copy.** When the task is to run or debug the
   program, never run the original when its paid-API logic is risky. Copy the working tree to
   `.api-guardrail/temp/<project>-<timestamp>/`, apply the safer call-count logic only there,
   enforce the 100-call ceiling, and run that copy. The original source stays byte-for-byte
   unchanged.
5. **Report the original risk after the run.** Tell the developer the exact original
   `file:line`, what is risky, the evidence from the run, and the recommended real fix. A
   temporary-copy workaround never replaces that report, and the agent must not imply the
   original code was fixed.

Both rules are standing project rules and must be present in the project memory block at the
top of this skill and re-asserted at close-out.

### Install provenance and artifact integrity

Setup is a one-time, version-pinned install into `.api-guardrail/tools/`. There is no
`curl | bash`, no remote shell installer, no minified or obfuscated skill code, and no telemetry.
The skill scripts are plain Python/Node files in `skills/api-call-guardrail/scripts/` and are
reviewable before you run them.

| Artifact | Source | Pin | Integrity and execution boundary |
|---|---|---|---|
| Skill files | this repository / its GitHub tarball | release tag | plain text, reviewable; the updater writes only the skill subtree |
| Semgrep | PyPI `semgrep` | `1.187.0` | installed by `pip` into a local venv under `tools/venv/`; TLS to PyPI; no shell installer |
| TypeScript parser | npm registry | `5.9.3` | `npm install --ignore-scripts` into `tools/node/`; lifecycle scripts disabled |
| Portable Node (only when the project Node is incompatible) | `https://nodejs.org/dist/v22.14.0/` | `22.14.0` | SHA-256 verified against the official `SHASUMS256.txt` values before extraction; extracted only under `tools/runtimes/`; only the `node` binary is used |
| Compatible Python for Semgrep (only when no 3.10–3.13 exists) | `uv python install 3.12` | 3.12 | uv verifies its own downloads; the project runtime is not modified |

Rules:

- `setup_scan_tools.py --yes` is mandatory before installing; without it the installer refuses.
  `--check` is read-only and reports the pinned sources, versions, paths, and provenance.
- Every download stays under `.api-guardrail/tools/` and is git-ignored. Deleting that folder
  removes the toolchain.
- A checksum mismatch, a missing pinned hash, or an unexpected version is a hard stop. Never
  bypass or "repair" it by installing an unpinned substitute.
- The scanners make no network requests. The only network access in the whole workflow is this
  explicit setup and the separate skill updater described above.
- The dashboard binds to `127.0.0.1` and reads local files only.
- Inspect `setup_scan_tools.py`, `scan_api_calls.py`, `scan_policy.py`, `api_call_scanner.py`,
  `api_call_scanner.mjs`, and `semgrep_api_rules.yml` before approving setup if you need a
  supply-chain review.

### Scan channels — always API calls and agent tool calling

Every scan runs **both** monitoring channels. There is no classification step and no way to
opt out of one channel, even when a project looks like it only needs one:

- **API-call channel** — every billable outbound call, including the model request when it is
  paid. Python AST/regex and TypeScript/JavaScript AST/regex scanners plus Semgrep rules,
  cross-validated against each other.
- **Agent tool-calling channel** — agent loops, tool definitions, paid handlers, and
  loop/tool-call limits, from the agent tool-loop scanner.

Workflow:

1. Read manifests, lockfiles, framework config, and the import graph; identify the model
   client (OpenAI/Anthropic/Google/local), agent framework, tool registry, and dispatcher.
2. Run the orchestrator `scan_api_calls.py`; it runs every channel. Do not run only the
   API scanner or only the tool scanner.
3. Read `call_candidates`, `agent_tool_calls`, `summary`, and `errors`. If the scan is
   `partial`, fix the parse/engine problem before reading the results.
4. Report both channels in the scan summary — candidate/confirmed counts for API calls and
   sites/unbounded/paid-without-limit counts for tool loops — including zeros, so an empty
   channel is visibly empty rather than missing.
5. If a scanner is uncertain, unsupported, finds nothing, or the framework/dispatcher is
   generated or hidden, **explore the codebase yourself**:
   - entrypoints: CLI, HTTP routes, workers, cron, queue consumers, notebooks, tests;
   - agent construction: `Agent(...)`, `Runner.run`, `AgentExecutor`, `StateGraph`,
     `ReActAgent`, `CodeAgent`, `generateText`, `streamText`, `bind_tools`;
   - tool registry/dispatch: decorators, `tools=[...]`, `tool({ execute })`,
     `register_function`, `ToolNode`, `switch`/dict dispatch, wrapper functions;
   - model client and SDK wrappers: `chat.completions`, `responses`, `messages`,
     `generate_content`, `generateText`;
   - language-server definitions/references for aliases and wrappers;
   - one end-to-end trace: model call → returned tool call → handler → outbound API.
6. Record manual evidence with `found_by: ["manual"]`, the enclosing function, the
   `file:line`, and a confidence (`high`, `medium`, `low`). A scanner miss is not proof of
   absence; a regex hit is not proof of a call.
7. A manually found **agent tool loop** must be written where the dashboard reads it: add it
   to the registry's `agent_tool_calls` array (same fields as a scanner site: `loop`,
   `framework`, `enclosing`, `limit`, `paid_tools`, `paid_calls_without_limit`, `risk`,
   `found_by`, `evidence`) and keep `scan.agent_tool_scanner_note` explaining why the scanner
   missed it. The dashboard merges the registry array with the scan report, so a manual
   finding still opens the "LLM tool calls" sub-tab with its risk. A plain batch or
   pagination loop that calls a paid API is an **API-call** risk, not an agent tool loop:
   record it in that API type's `risk` / `risk_reason` / `risk_evidence`, not in
   `agent_tool_calls`.
8. When both channels find nothing, say so with the evidence that every channel ran. Do not
   claim the project is clean, and do not claim coverage for a channel you did not run.

### Adapting the scanners and dashboard to a project

The shipped scanner and template are the baseline, not a ceiling. After the automatic scan and
your own code exploration, compare what the project actually does with what the tools can
express. When they diverge, you are expected to adapt them — generically:

| Gap you found | Allowed change |
|---|---|
| A framework/tool-call shape the scanner does not recognize (new SDK, generated dispatcher, custom registry, unusual kwargs) | Extend `agent_tool_scanner.py`: add the framework symbol, tool constructor, limit name, or dispatch hint to the pattern catalogs; add a structural rule if names are not enough. |
| A call shape the API scanners miss (custom transport, wrapper naming, config-driven URL) | Extend `api_call_scanner.py` / `api_call_scanner.mjs` / `semgrep_api_rules.yml` with the smallest generic pattern; record `found_by` honestly. |
| The dashboard cannot show what matters for this project (per-endpoint columns, extra source grouping, a different default ordering) | Extend `dashboard_template.py` presentation and `/api/state` fields, driven by registry/scan data. Never hardcode project names, API types, or paths. |
| Extra evidence the dashboard should show (per-site token split, tool-call ledger per source, scan engine used) | Add it to the state payload and the UI; keep old keys working. |

Rules for every adaptation:

1. State the gap with evidence first (`file:line`, the shape the scanner missed, a screenshot of
   the wrong row). Do not rewrite a scanner because of one odd file.
2. Make the smallest change that generalizes: a new name in a catalog, a new structural rule, a
   data-driven column — not a project special case.
3. Preserve the contracts: one risk point per `tools` place, paid/unknown tools keep their
   semantics, ledger line formats, the separate API/tool views, the run-focus ordering, the
   100-call / 100-tool-call ceilings (exit 101 / 102). Never weaken a guard to make a scan pass.
4. Validate: `python -m py_compile` on every changed script; extract the dashboard `<script>`
   and run `node --check`; run the skill's own tests (`npm test`, plus any project scan) and
   re-run the scan on the project.
5. Record what changed and why in the copy's `INSTRUMENTATION.md` and the project agent memory
   block. The user must be able to see that the scanner/template was adapted, not silently
   replaced.

If the adaptation would change what counts as a billable call or a risk point (for example a new
billing model), ask the user first; that is a policy change, not a presentation change.

### Agent tool-calling loop scan and monitor

Tool calling (function calling) makes the model an active loop driver: the app sends tools,
the model returns `tool_calls` / `tool_use` / `function_call` blocks, the app executes them,
appends the results, and asks the model again. That loop is often implicit, so a retry bug or
a model that never stops can run unbounded even when the source has no obvious `while true`.
`scripts/agent_tool_scanner.py` is the dedicated scanner channel. It runs inside
`scan_api_calls.py`, writes to the report's `agent_tool_calls` block, and is mandatory.

**Risk-point definition — count the place, once.** Anchor the scan on where the model request
receives its tools: `tools=...`, `functions=...`, `bind_tools(...)`, `tool({...})`, a framework
tool list. One place that passes a tool list is **one** LLM tool-call risk point when at least
one of those tools can reach a billable API (HTTP/SDK call, a handler that tracks
billing/charges/cost/price, or an unresolved handler that looks API-like) and the surrounding
agent loop has no explicit max steps/turns/tool-calls bound. Everything inside that place —
the `for call in message.tool_calls:` dispatch loop, the `run_tool(...)`/`execute_tool(...)`
call, the tool-result append — belongs to the same risk point and must never be reported as
separate loops. A bare dispatcher call with no model call passing tools is not a tool-call risk
point; it is at most evidence inside an API-call risk. A bounded loop is still reported, but it
is not a risk point.

The scanner implements exactly this rule: nested loops are folded into the outer agent loop,
standalone dispatcher calls are not emitted as sites, and a name only becomes a tool definition
when an agent call actually passes it as `tools`/`bind_tools` (plain data dicts are never tools).

Mainstream shapes the scanner recognizes:

| Stack | Tool-call shape | Loop / limit evidence it looks for |
|---|---|---|
| OpenAI Chat Completions / Responses | `chat.completions.create(tools=...)`, `responses.create(tools=...)`, `message.tool_calls`, `function_call_output` | manual `while`/`for`, `max_steps`, `max_turns`, `max_iterations`, `max_tool_calls`; the Agents SDK `Runner.run(..., max_turns=...)` |
| Anthropic Messages | `messages.create(tools=...)`, `stop_reason == "tool_use"`, `tool_result` | the surrounding loop bound (`for step in range(MAX_STEPS)`, `while turn < max_turns`, counter break) |
| LangChain / LangGraph | `bind_tools`, `AgentExecutor`, `create_react_agent`, `ToolNode`, `StateGraph` | `max_iterations`, `max_execution_time`, `recursion_limit`, `config={"recursion_limit": N}` |
| LlamaIndex / CrewAI / AutoGen | `FunctionAgent`, `ReActAgent`, `Crew`, `AssistantAgent`, `register_function` | `max_iterations`, `max_iter`, `max_consecutive_auto_reply`, `max_rounds` |
| Semantic Kernel / Pydantic AI | `FunctionChoiceBehavior.Auto`, `UsageLimits` | `maximum_auto_invoke_attempts`, `tool_calls_limit`, `request_limit` |
| smolagents / Genkit / Google GenAI | `CodeAgent`, `ToolCallingAgent`, `ai.generate`, `generate_content` | `max_steps`, `max_turns`, `AutomaticFunctionCallingConfig(maximum_remote_calls=...)` |
| Vercel AI SDK | `generateText` / `streamText` / `ToolLoopAgent`, `tool({ execute })` | `maxSteps`, `stopWhen: stepCountIs(N)` / `isStepCount(N)`, `maxRetries` |
| LangChain.js / LangGraph.js / Mastra / OpenAI Agents JS | `bindTools`, `AgentExecutor`, `ToolNode`, `new Agent`, `run(agent, ..., { maxTurns })` | `maxIterations`, `recursionLimit`, `maxSteps`, `maxTurns` |
| Hand-written dispatcher | `while True:` + model call + `execute_tool` / `tools[name]()` | a counter compared to a constant, `for _ in range(N)`, or a `break` with a bound |
| Hand-written dispatcher with local wrappers | a loop that calls a local `ask_model()` / `ask_llm()` and a local tool handler directly, plus `tool_calls` / `tool_call_id` / `role: "tool"` results | the same loop/tool-call bounds; the scanner resolves one level into local helpers, labels the site `hand-written-tool-loop`, and reports the paid tool it reaches |
| MCP / tool registries | `@mcp.tool`, `server.tool(...)`, `registerTool(...)`, `tools=[...]` | the agent loop that invokes the registry, not the registration itself |

Limit statuses in the report:

| Status | Meaning | Verdict for a paid tool |
|---|---|---|
| `bounded` | Explicit `max_steps` / `max_turns` / `max_iterations` / `tool_calls_limit` / `maxToolCalls` / `stopWhen` with a numeric or resolvable value. | Acceptable. |
| `bounded-by-loop` | The loop itself is bounded: `for _ in range(MAX_STEPS)`, `while turn < max_turns`, `for (i = 0; i < 10; i++)`, or a counter `break`. | Acceptable. |
| `default-bounded` | No explicit limit; only a known framework default (for example OpenAI Agents SDK `max_turns=10`, LangGraph `recursion_limit=25`). | **Not sufficient for a paid tool**: add an explicit limit. |
| `retry-only` | Only `max_retries` / `retries` is present. Retries do not bound the loop. | **Not sufficient**: add a loop/tool-call bound. |
| `time-bounded` | Only `max_execution_time` / timeout is present. Time does not bound the call count. | **Not sufficient** for a paid tool. |
| `unbounded` | A visible loop has no limit. | Hard stop: do not run the original. |
| `unknown` | A model/tool call was found outside a visible loop, or the dispatcher is hidden. | Inspect the caller; treat as unbounded until proven. |

Paid-tool detection: tool handlers are resolved from decorators (`@tool`, `@function_tool`,
`@agent.tool`, `@mcp.tool`), constructors (`Tool(...)`, `FunctionTool(...)`,
`StructuredTool(...)`, `QueryEngineTool(...)`, `DynamicTool(...)`) and `tools=[...]` /
`register_function(...)` / `registerTool(...)` lists, including dict-shaped OpenAI tool
schemas. A handler is `paid_api: true` when its body (or a one-hop callee) contains an HTTP or
SDK call (`requests`, `httpx`, `fetch`, `axios`, `openai`, `anthropic`, `stripe`, ...). An
unresolvable handler whose name suggests an API is `paid_api: null` and is treated as risky.

Report fields (`agent_tool_calls` in `.api-guardrail/scan/latest.json`):

- `sites[]`: `framework`, `file_display`, `line`, `enclosing`, `limit` (status/name/value/
  evidence), `paid_tools_only`, `unknown_tools_only`, `risk`, `recommendation`;
- `tool_definitions[]`: `name`, `handler`, `file`, `line`, `paid_api`, `paid_evidence`;
- `summary`: `site_count`, `bounded_count`, `default_bounded_count`, `retry_only_count`,
  `unbounded_count`, `unknown_count`, `paid_call_without_limit_count`,
  `risk_point_count` (same value as `paid_call_without_limit_count`: one per risky place),
  `tool_definition_count`, `paid_tool_count`, `frameworks`;
- `errors`: Python parse failures; a non-empty list makes the whole scan `partial`.
- `paid_api` values: `true` = HTTP/SDK evidence or billing identifiers in the handler;
  `false` = resolved handler with no paid evidence; `null` = unresolved, treated as paid
  until inspected. A heuristic `paid_api: true` keeps `confidence: "heuristic"`.

The runtime monitor (`scripts/tool_call_counter.py` / `tool_call_counter.mjs`) enforces the
same discipline in the instrumented copy:

- `MAX_TOOL_CALLS_PER_EXECUTION = 100` and `TOOL_BUDGET_EXIT_CODE = 102`;
- call `record_tool_call("<tool>")` / `recordToolCall("<tool>")` immediately before every tool
  execution, including retries and failures;
- the 101st tool call is refused and the process exits `102` via `os._exit` /
  `process.exit`, so a caught exception cannot continue the loop;
- rows go to `.api-guardrail/daily/<day>.tools.jsonl` (or the isolated self-test ledger),
  separate from the billable API-call ledger; the dashboard shows tool calls separately.

### Dashboard views, sources and run focus

The dashboard answers two different questions with two **separate** views. Never mix them:

- **API calls** — every billable call, one row per source (`file:line`). The model call in
  `llm_chat.py` and the model call inside the tool loop in `llm_tool_calling.py` are two rows of
  the same API type, each with its own source. A tool loop is never nested under an API row and
  an API row never carries a tool-call link or tool-call text.
- **LLM tool calls** — only the risk points defined above: the model call that passes the tool
  list, the tool names, the loop limit, the risk and the recommendation. No API counts, no
  cost, no ledger totals.

**Record the run focus before every execution.** The user knows what they asked to run; the
dashboard must show that source first. Write `registry.run_focus` before the estimate gate and
keep it current until the run ends:

```json
"run_focus": {
  "scope": "file",
  "entrypoint": "llm_chat.py",
  "files": ["llm_chat.py"],
  "command": "python llm_chat.py",
  "requested_at": "2026-12-03T10:00:00Z",
  "note": "user asked to run the LLM chat script"
}
```

- user names one file or target → `scope: "file"`, `files: ["<target>"]`;
- user names several targets → `scope: "files"`, list all of them; include a wrapper module when
  the named target calls through it, so the real call site is in the focus list;
- user asks to run the whole project, all tests, or the full pipeline → `scope: "project"`,
  `files: []` (then every source is shown in risk order);
- no run target at all (dashboard opened standalone) → do not invent one; leave `run_focus`
  absent and say the dashboard cannot prioritize without it.

The dashboard highlights and lists focus-file sources first and every other file after. It does
not guess or borrow a focus. This matters most when one API type has several sources: the file
the user actually ran must be the first row, not whichever file the agent once called "core".

**Attribute counts to their source.** The counters accept an optional `source` label:

```python
attempt_id = begin_api_call("llm::chat_completion", source="llm_chat.py:26")
record_api_call("vendor::order_detail", source="src/vendor.py:42")
record_tool_call("get_paid_weather", source="llm_tool_calling.py:130")
```

The dashboard uses the label to put the call on the right row and marks the attribution
(`attributed by ledger source`). When a ledger row has no label, its counts fall back to the
type's focus-file site and are marked `focus-inferred`, else to the core site and marked
`type total (not source-attributed)`. Never fabricate a source label; the honest fallback is a
marked estimate, not a precise-looking wrong row.

**Keep the template data-driven.** `dashboard_template.py` reads `registry.api_calls`
(`core_logic` + `additional_call_sites`), confirmed scan candidates, the daily ledgers, and
`registry.run_focus`. It contains no project names, API types, or file paths. When a project
needs a different presentation (extra columns, different grouping, a new chart), change the
template generically — driven by registry/scan fields — and keep the data contract:
`/api/state` keys (`rows`, `api_sites`, `run_focus`, `agent_tool_scan`, `tool_risk_points`),
daily aggregation, recorded-day filtering, browser force-open, local-only binding, and the
separate API/tool views. Never fork a second dashboard or a second ledger format.

### Scan tool inventory — what each engine does

Every row is part of the mandatory scan gate. These are not optional helpers, and the coding
agent must be able to explain each one when reporting scan coverage.

| Tool or script | Function | Role in the scan gate |
|---|---|---|
| **Semgrep 1.187.0** | AST-pattern matching for Python, TypeScript, and JavaScript using the local `semgrep_api_rules.yml`; no account or cloud project. | Independent semantic confirmation of call/env shapes; catches candidates the hand-written AST pass misses. |
| **TypeScript 5.9.3** | Parses TS/JS/TSX/JSX into the AST used by `api_call_scanner.mjs`; requires Node 22, 24, or >=26 (setup can install a scanner-only Node under `tools/runtimes/`). | Required parser for the TS/JS AST channel. It is not a general analysis framework. |
| **Python `ast` channel** | `api_call_scanner.py`: imports, aliases, calls, env reads, scopes, snippets, caller chain. | Structural Python discovery. |
| **Python regex channel** | `api_call_scanner.py`: env names, HTTP verbs, URL/retry/pagination/fan-out strings. | Dynamic/multi-line shapes the AST classifies poorly. |
| **TypeScript/JavaScript AST channel** | `api_call_scanner.mjs`: `CallExpression`, property/element access, scopes, aliases, snippets, caller chain. | Structural TS/JS discovery. |
| **TypeScript/JavaScript regex channel** | `api_call_scanner.mjs`: dynamic calls, env names, URL patterns, retry/fan-out signals. | Complements the AST and preserves regex evidence separately. |
| **`setup_scan_tools.py`** | Installs and verifies the pinned toolchain in `.api-guardrail/tools/`, and writes `.api-guardrail/.gitignore`; `--yes` installs, `--check` is read-only JSON. | Makes setup reproducible and exposes install errors before a scan. |
| **`scan_api_calls.py`** | Runs the Python and TS/JS AST+regex scanners, Semgrep, and `agent_tool_scanner.py`; merges evidence, cross-validates, writes the scan report, updates registry timestamps. | The single onboarding/pre-run scan gate, including agent tool loops. |
| **`agent_tool_scanner.py`** | Python AST + TypeScript/JavaScript regex detector for agent tool loops, tool definitions, paid handlers, and loop/tool-call limits. | Blocks a run when a paid tool is reachable from an unbounded/unknown loop. |
| **`tool_billing.py`** | `list` / `record` / `gaps` for the per-tool billing question: every tool gets a recorded paid/free/unknown answer, paid/unknown tools map to an API type with a price answer; `gaps` exits 1 while anything is unanswered. | Blocks a run until every tool's backing API billing and price question is recorded. |
| **`semgrep_api_rules.yml`** | Local Semgrep rules for Python/TS/JS call and env-read shapes. | Keeps Semgrep deterministic, local, and account-free. |

`confirmed` means at least two evidence sources agree on the same file/line/symbol;
`semgrep-only` findings are kept and labeled. Never hide a channel's miss or turn a regex hit
into proof.

### Mandatory scan toolchain setup

`npx skills add` only copies skill files; it has no project post-install hook. Therefore the
first guarded use in every project **must** install the toolchain. Pinned sources and
integrity checks are documented in "Install provenance and artifact integrity" above.

> **CODING AGENT — DO NOT SKIP THIS AND DO NOT DELEGATE IT TO THE USER.** Run the installer
> yourself, wait for it to finish, and run `--check`. `scan_api_calls.py`'s auto-install is a
> fallback for forgotten setups, not an excuse to omit this step; a failed auto-install during
> a scan wastes time and hides the real setup error. Installation sections are commonly
> skimmed, so treat this paragraph as an execution instruction, not a suggestion.

Run it from the project root, using the installed skill's `scripts/` directory:

```bash
python <skill-dir>/scripts/setup_scan_tools.py --root . --yes
python <skill-dir>/scripts/setup_scan_tools.py --root . --check
```

The installer writes only under `.api-guardrail/tools/` and installs:

- **Semgrep 1.187.0** in a project-local virtual environment;
- **TypeScript 5.9.3** as the AST parser for `.ts`/`.tsx`/`.js`/`.jsx` files.

The agent tool-loop scanner (`agent_tool_scanner.py`) is a standard-library Python channel run
by `scan_api_calls.py`; it needs no extra engine or network access and is mandatory with the
other scan channels.

The TypeScript compiler is the required parser for the TS/JS AST channel, not an optional
analysis tool. Semgrep 1.187.0 requires **Python 3.10–3.13**; the TS/JS scanner requires
**Node 22, 24, or >=26**. The scanner runtimes are independent
of what the user's project runs: if the project uses an incompatible Python or Node, setup must
obtain a compatible **scanner runtime** rather than downgrade the project or skip the AST pass.

### Compatible scanner runtimes and function-call execution

The coding agent must resolve compatibility before scanning:

1. Run `setup_scan_tools.py --root . --yes` first. It searches for a compatible interpreter and,
   when necessary, uses `uv python install 3.12` for Semgrep and downloads a portable Node 22
   runtime into `.api-guardrail/tools/runtimes/` for the TS/JS AST scanner. Pass
   `--python <path>` or `--node <path>` (or set `API_GUARDRAIL_PYTHON` / `API_GUARDRAIL_NODE`)
   when you already know the compatible binary.
2. Verify with `setup_scan_tools.py --check`; it must report `ok` and the exact pinned versions
   plus the selected Python/Node paths and versions. A version mismatch or incompatible runtime
   is a hard stop.
3. Run `scan_api_calls.py`; it invokes the Python AST scanner and the Node TS/JS AST scanner as
   explicit subprocess calls using the compatible runtimes. It
   records the selected runtime in the report. It must never fall back to regex-only discovery
   when the runtime is incompatible.

Do not install a different project runtime just to satisfy the scanner, and do not use the
project's AST parser if it is incompatible. The scanner runtime is isolated under
`.api-guardrail/tools/` and leaves the project environment untouched. `--allow-global-tools` is
an explicit escape hatch for a version-checked PATH tool; it is not the default.

## 1. Non-negotiable rules

0. **Setup first, and the coding agent runs it.** Before discovery, before the first scan, and
   before any estimate, explicitly run `setup_scan_tools.py --root . --yes` and then `--check`.
   Do not hand this instruction to the user, do not skip it because auto-install exists, and do
   not continue if Semgrep or the TypeScript parser is missing, broken, or unchecked. This is a required action and is repeated here because installation
   sections are often skimmed.
1. **No confirmation, no run.** Before every execution that can make a billable API call,
   show the estimated call counts and wait for an explicit **Run**. The confirmation is about
   the call-count estimate, not a price. Silence, a previous go-ahead, or "looks fine" is not
   confirmation.
2. **Estimate from the real invocation parameters, and hard-cap the execution at 100 calls.**
   Before every run, read the actual CLI arguments, environment values, config, and input
   dimensions and compute the expected call count with an explicit formula. Then make the
   disposable copy enforce **at most 100 API attempts per execution**, stopping the process
   with exit code 101 before attempt 101. This ceiling is unconditional: user approval for
   hundreds of calls, a larger estimate, a test key, or a direct instruction to lift it may
   never remove or raise it. If more than 100 calls are needed, split the work into separately
   reviewed executions; never present a truncated run as complete.
3. **Only the dashboard/ledger is the source of actual counts.** The agent must not estimate
   after the fact or invent numbers.
4. **Count every outbound API attempt once.** Retries and failed attempts count too. Do not
   count calls to the dashboard or other localhost monitoring endpoints. The 100-call budget
   spans every API type in the process and includes retries and failed attempts.
5. **Daily totals only.** Never create per-run call logs. Every actual count goes into the
   current day's ledger and the dashboard aggregates by day.
6. **Never print, copy, store, or open a secret value.** Record key **names** and locations
   only. Treat `.env`, `.env.*`, secret-manager exports, and credential stores as isolated:
   never read those files directly or run `printenv`/`env`/`set`-style dumps. Call
   `scripts/env_names.py` / `read_env_names` or use the scanner's names-only inventory. If a
   value appears in output, stop and recommend rotation.
7. **Never invent, search for, or require a price.** Prices are user-supplied facts only.
   Ask once per API type at onboarding, store the answer in the project's local
   `.api-guardrail/registry.json` (`price_book.py`), and read it before later runs. Never
   ask the same type again before every run. If the user does not know, force `unknown`,
   record it, and recommend asking the project manager/owner; never browse, query vendor
   pricing pages, or infer. A missing price is shown as `Unknown` and never blocks, delays,
   or refuses a run; never show `$0` or "free" for an unknown price.
8. **Production-key recommendation gate.** Treat every production key as stronger than a
   test key. Before asking for a price, run count, or approval, the agent must proactively
   recommend the production-safe path in the reply, the question, and the suggestion:
   **make at most one real production call to verify the integration, capture a sanitized mock
   response, then use a local mock/replay for subsequent development and tests.** Ask the user
   to either accept this recommendation or explicitly decline it; silence, "ok", or a previous
   approval is not a decline. Only after a clear decline may the agent ask for and honor the
   user's production call count. Until the user accepts or explicitly declines, repeat the
   recommendation in every pre-run reply, question, and suggestion; after acceptance, remind
   the user that remaining work uses the mock, and after verification is recorded, later
   estimates use 0 production calls; after a decline, show the recorded production override
   before every later run. The fixed 100-call hard cap applies to both test and production keys
   regardless of any override.
9. **Treat an unclassified key as production.** A production key in a dev/test/retry path is
   a HIGH or CRITICAL risk.
10. **Project writes stay inside `.api-guardrail/` except one project memory document.** Do not
    change project files, settings, or the host environment outside that folder. The only
    permitted outside write is the single project memory target described at the top of this
    skill: `AGENTS.md` or the host agent's existing project instruction file. Never write
    user-level/global memory. The project record and the project memory entry are separate: the
    record carries project facts, while memory carries the standing process.
11. **Project memory before execution.** Every API-call task must write or refresh the standing
    procedure in the project's agent memory before discovery and again after the final daily
    report. A task is not complete until that close-out write is done or the user has been told
    plainly that the project memory target is unavailable. Do not use a global-memory fallback.
12. **Prices come only from the user or their invoice.** No other source is used; never
    search or browse for a price, and never copy one from another project.
13. **Never delete or edit the daily ledger to make a result look better.** Only the user may
    reset it.
14. **Never instrument the original program.** Copy the working tree to
    `.api-guardrail/temp/<project>-<timestamp>/`, instrument only that retained copy, and run
    the copy. The original source must be byte-for-byte unchanged when the run finishes; never
    put the instrumented copy in the source tree.
15. **Risk must be revalidated against the current code on every run.** The registry risk is a
    cache, not proof. Re-read the core logic, recount bounds, retries and waste, and update
    `risk`, `risk_reason`, `risk_evidence`, and `risk_reviewed_at` before showing the estimate.
16. **Scan before every run, every time.** Run a full scan at onboarding and a fresh
    incremental scan of changed files immediately before every execution. The evidence sources
    are Python AST, Python regex, TypeScript/JavaScript AST, TypeScript/JavaScript regex, and
    Semgrep; the language scanners must run and Semgrep evidence must be cross-validated.
    Treat the scan as a gate: if a mandatory engine is missing or failed, stop and fix setup;
    do not claim the project is fully reviewed. Record the scan timestamps, status, changed
    files, and report path in the registry and show scan/risk freshness before the estimate.
17. **A scanner miss is not proof of absence, and a regex hit is not proof of a call.** Read
    the enclosing function and caller chain for every candidate that could reach a paid
    endpoint. An agent tool loop you find by hand goes into the registry's `agent_tool_calls`
    so the dashboard's "LLM tool calls" sub-tab shows its risk and labels it manual; a plain
    batch or pagination loop over a paid API is an API-call risk, not a tool loop.
18. **Use the host's question tool for every gate, and ask the price once per API type at
    onboarding.** If the host exposes an interactive question tool, every required decision
    goes through it, not prose. After the initial full scan, ask every distinct API type once
    whether the user knows its price (per-call, or input/output token rates); record the
    answer in the registry even when the answer is "unknown". Never ask again before every
    run; read the stored price. Update it only from a user-supplied change or a new type, and
    on the first "unknown" recommend asking the project manager/owner. A missing price still
    never blocks a run.
19. **Keep environment values out of the agent context.** Never open or read `.env` files
    directly; call `scripts/env_names.py` / `read_env_names` and use the names-only output.
    Run programs with values loaded at runtime, never echo them, and sanitize output before
    showing it. If a value is exposed, stop and recommend rotation.
20. **Warn and confirm before changing paid-API code.** Before modifying or replacing paid-API
    logic in the developer's files, show a warning naming the file/line and the duplicate-call
    risk, then use the question tool to confirm the revised logic will not cause large-scale
    worthless repeated calls. Edit the real files only after explicit confirmation, and record
    the decision in `paid_api_edit_confirmations`. When a run is needed and existing logic is
    risky, run a capped modified copy under `.api-guardrail/temp/`; after the run, report the
    original risk and recommend the real fix.
21. **Choose the install mode before initializing.** Immediately after download and before
    any setup, ask through the host's question tool whether to fully initialize this project
    (A) or write only the policy block into an existing agent markdown file (B). Never choose
    for the user, never default, and never treat silence as a choice. Record
    `install_mode: full` or `install_mode: policy-only` in the project memory block. In
    policy-only mode, do not install, scan, ledger, dashboard, or instrument anything.
22. **Every paid agent tool loop must be explicitly bounded.** The agent tool-loop scan must
    report `paid_call_without_limit_count: 0` before a run. `max_retries`, a timeout, or a
    framework default is not an explicit limit for a tool whose handler makes a paid API
    call. If the source is unbounded, add the bound only in the capped
    `.api-guardrail/temp/` copy (respecting the paid-API edit gate), wrap the copy's central
    tool dispatcher with `tool_call_counter.py` / `.mjs` (100 tool calls, exit `102`), and
    report the original `file:line` risk plus the recommended real fix after the run.
23. **Scan both channels, always.** Every scan covers billable API calls **and** AI-agent tool
    calling; there is no project classification step and no channel is optional. Run the
    orchestrator (all channels), read the evidence, and report both channels including empty
    ones. If a scanner is uncertain, unsupported, or finds nothing, manually explore
    entrypoints, agent construction, tool registry/dispatch, model client, SDK wrappers,
    language-server definitions/references, lockfiles, and one end-to-end model → tool → model
    trace; record `found_by: ["manual"]`. A scanner miss is not proof of absence.
24. **The price book is the source of truth after onboarding.** Read
    `.api-guardrail/registry.json` before every run; do not ask again. Merge user updates
    immediately (`price_history`, `last_updated_at`, `source: "user"`), refresh the
    dashboard, and do not rerun just to price. On the first unknown answer, recommend the
    project manager/owner; never search for or invent a price.
25. **Separate the dashboard views and record the run focus.** API calls are one row per
    source (`file:line`); LLM tool calls are one card per risk point and never carry API
    counts, tokens, or cost. Never nest a tool loop under an API row. Before every run,
    record `registry.run_focus` (`scope: file | files | project`) with the target file(s) and
    command; the dashboard highlights and lists focus-file sources first, other files after,
    and a whole-project run shows every source in risk order. Never invent a focus.
26. **One risk point per `tools` place.** Anchor on the model call that receives the tool
    list. The inner `for call in ...tool_calls` dispatch loop and the bare `run_tool(...)`
    call are part of the same place and must never be reported as extra loops. A bare
    dispatcher call with no `tools` registration is not a tool-call risk point.
27. **Ask for every tool's backing-API billing before a run.** For every tool in every LLM
    tool-call risk point, ask through the host's question tool whether the API behind the
    tool is paid (`paid` / `free` / `unknown`); paid or unknown → map it to an API type and
    ask the once-per-type price question; record every answer in
    `registry.tool_billing_checks`. A tool without a recorded answer blocks the run; a
    recorded `unknown` is treated as paid but does not block execution.

## 2. Phase 0 — Read the project record and project agent memory

First read the install mode from the marked block (`install_mode:`). If it is
`policy-only`, do not run the rest of this skill: maintain the block only, answer questions
from the recorded policy, and say that enforcement requires a switch to full initialization.
If no mode is recorded and the skill was just downloaded, run the top install-mode gate
before anything else.

Before reading source code, confirm the **project-scoped** agent memory entry exists and
contains the standing procedure. Use the target-selection order from the top of this skill:
existing `AGENTS.md`, then the host agent's existing project instruction file, otherwise create
`AGENTS.md`. If it is missing, write it now using the marked block from the top of this skill.
Do not read from or write to `/memories/`, `~/.copilot/`, `~/.claude/`, or any other
user-level/global memory location.

Then verify the mandatory scan toolchain. **Coding agent: you must run this check yourself.**
If `.api-guardrail/tools/status.json` is missing or any engine is not `ok`, run the explicit
setup command from the previous section (`--yes`, then `--check`); do not just mention it to the
user. If installation fails, stop. Do not begin code discovery with a missing engine, and do
not rely on the scan's auto-install fallback as the primary setup path.

Run the full onboarding scan now and keep its report:

```bash
python <skill-dir>/scripts/scan_api_calls.py --root . --phase init --update-registry --json
```

Use the report's candidates, snippets, call relationships, and cross-validation as evidence for
discovery; it is not a substitute for reading the code. If `.api-guardrail/registry.json`
already exists, the scan updates its `scan` block. If it does not exist, retain the report and
write its scan metadata into the registry when you create it in Phase 3.

Then read `.api-guardrail/registry.json` if it exists. The registry contains the previously
agreed key classifications, API call types, risk notes, optional prices, scan timestamps, and
monitoring policy. Use it; do not ask the user to repeat answers that are already there.

If the registry does not exist, run discovery and create it after the user answers the questions
in Phase 2. Later tasks in this repository read and extend this record. The registry is
project-scoped; do not put the standing procedure only in the registry and do not skip the
project agent memory write.

## 3. Phase 1 — Discover API keys, call types, and core call logic

Do this for **Python, TypeScript, and JavaScript** projects only. Read files; do not execute an
API call during discovery. If the project is another language, stop and say this skill does not
cover it yet; do not pretend that a partial regex pass is a full inventory.

### 3.0 Run every scan channel

There is no project classification step. Every onboarding scan runs the API-call channel and
the agent tool-calling channel (see the top "Dual-channel mandate"):

- API-call channel — Python AST/regex, TypeScript/JavaScript AST/regex, and Semgrep, cross-
  validated for every billable outbound call;
- agent tool-calling channel — agent loops, tool definitions, paid handlers, and loop /
  tool-call limits.

Read manifests, lockfiles, framework config, and the import graph first. Then run the full
orchestrator; never run only one channel. Report both channels including zeros. If a scanner
is uncertain, unsupported, or finds nothing, follow §3.6 and record manual evidence. Write the
scan results and the manual evidence to the registry in Phase 3.

### 3.1 Find key names (never values)

Search manifests, configuration, secret-manager references, source code, and the scan report's
names-only env inventory for names such as `*_API_KEY`, `*_TOKEN`, `*_SECRET`,
`*_CLIENT_SECRET`, and SDK credential fields. Do not open `.env` or `.env.*` yourself and never
read a value; call `scripts/env_names.py` / `read_env_names` (or use the scanner report) for
names, paths, and line numbers only. `.env.example` is safe to read only when it contains
placeholders. See "Environment secret isolation".

| Key name | Declared at | Read at | Used by |
|---|---|---|---|
| `VENDOR_API_KEY` | `.env:2` | `src/client.py:14` | `vendor::order_detail` |

Only names, file locations, and line numbers. Never put the value in the table, a message,
the project record, or the dashboard.

### 3.2 Reverse-map `.env` keys to call sites

Do not stop at a key list. For every key, build a three-step chain: **declared → read →
client/call**. Use every signal available:

- The scanner's names-only inventory for `.env`, `.env.*`, `.env.local`, `.env.test`, and
  deployment environment manifests; never read those files directly. Only `.env.example` may
  be opened, and only when its values are placeholders.
- Python: `os.getenv`, `os.environ.get`, `os.environ[...]`, `pydantic` settings, `python-dotenv`,
  `django-environ`, `decouple`, and framework config modules.
- TypeScript/JavaScript: `process.env.X`, `process.env["X"]`, `import.meta.env.VITE_*`,
  `NEXT_PUBLIC_*`, `dotenv`, `config` files, Vite/Next/Expo env conventions, and server-only
  environment helpers.
- Configuration files: `settings.py`, `config/*.ts`, `config/*.js`, YAML/TOML/JSON, and
  deployment files that inject environment variables.
- Secret-manager references: the key name may appear in code while the value is resolved at
  runtime; record the reference without trying to read the secret.

For each key, record a row like this:

| Key name | Declared at | Read at | Client or call it reaches | Confidence |
|---|---|---|---|---|
| `VENDOR_API_KEY` | `.env:2` | `src/client.py:14` | `src/client.py:42` → `vendor::order_detail` | high |
| `LLM_API_KEY` | `.env:8` | `src/llm.ts:9` | `src/llm.ts:31` → `llm::chat_completion` | high |
| `REPORT_TOKEN` | `.env:12` | not found | unknown | low |

Interpretation rules:

- A key with a declaration and a read site but no visible call is **not proven to be free**;
  the client may be created indirectly. Mark it `unknown` and keep looking.
- A key with a call but no declaration may be supplied by the platform, a secret manager, or
  a parent process. Record the call and mark the declaration `unknown`.
- A key read only by tests, notebooks, seed scripts, or CI is still in scope if those paths
  can run against a billable service.
- Treat a public frontend variable (`VITE_*`, `NEXT_PUBLIC_*`, browser bundles) as exposed. A
  production secret in browser-visible code is a **CRITICAL** finding, even if the call is
  rare.
- Never print the value; if a host or base URL comes from config, show the key name and the
  host only after confirming it is not sensitive.

### 3.3 Mandatory scan and cross-validation

> **Coding agent precondition:** you must already have run
> `setup_scan_tools.py --root . --yes` and seen `--check` succeed. If not, stop and do that
> now; auto-install is only a fallback and does not replace the explicit check.

Run the orchestrator, not a single scanner:

```bash
python <skill-dir>/scripts/scan_api_calls.py --root . --phase init --update-registry
```

It runs all of these channels and merges their evidence:

1. **Python AST** (`api_call_scanner.py`, standard-library `ast`): aliases, calls, env reads,
   function/class scopes, and snippet locations.
2. **Python regex** (same scanner): env names, HTTP verbs, URLs, retry/pagination/fan-out
   signals, and strings that the AST cannot classify.
3. **TypeScript/JavaScript AST** (`api_call_scanner.mjs`, TypeScript compiler API):
   `CallExpression`, `PropertyAccessExpression`, `ElementAccessExpression`, function scopes,
   aliases, multi-line chains, and env reads.
4. **TypeScript/JavaScript regex** (same scanner): dynamic calls, env names, URL patterns,
   retry settings, and loop/fan-out signals.

Then the orchestrator runs the approved external engine:

- **Semgrep** (AST-pattern matching, local rules in `scripts/semgrep_api_rules.yml`): confirms
  known call/env shapes and can surface a candidate that the hand-written AST pass missed.

It also runs the dedicated agent channel:

- **Agent tool-loop scanner** (`scripts/agent_tool_scanner.py`): detects mainstream AI-agent
  tool/function-calling loops, resolves tool handlers, marks handlers that make paid API
  calls, and evaluates the loop/tool-call limit. Its output is the report's
  `agent_tool_calls` block. `summary.paid_call_without_limit_count` must be 0 before a run;
  a non-empty `errors` list makes the whole scan `partial`.

A candidate is cross-validated when at least two call evidence sources agree on the same
file/line/symbol; Semgrep-only candidates are retained and marked `semgrep-only`. The report is
written to `.api-guardrail/scan/latest.json` with `found_by`, `verification`, snippets, and any
errors. A missing engine or a partial scan is a hard stop, not a reason
to claim full coverage.

Regex is a candidate generator, not proof; every candidate still needs a file, line, and
manual/AST confirmation. Scan for these groups:

| Group | Python examples | TypeScript/JavaScript examples |
|---|---|---|
| Environment reads | `os.getenv`, `os.environ.get`, `os.environ[` | `process.env.`, `import.meta.env.`, `Bun.env.`, `Deno.env.get` |
| Direct HTTP | `requests.`, `httpx.`, `aiohttp.`, `urllib.request`, `http.client` | `fetch(`, `axios.`, `got(`, `undici`, `superagent`, `ky(`, `ofetch` |
| Client construction | `Session(`, `Client(`, `sdk.client`, `httpx.Client` | `axios.create`, `new ...Client`, `createClient`, `http.request` |
| SDK operations | `.create(`, `.send(`, `.request(`, `.query(`, `.invoke(` | same plus `.mutate(`, `.execute(`, `.completion(` |
| URL or host config | `base_url`, `endpoint`, `api_url`, `host`, `url` | `baseURL`, `endpoint`, `apiUrl`, `host`, `url` |
| Auth wiring | `Authorization`, `Bearer`, `api_key`, `x-api-key` | same, plus `headers`, `auth` |
| Retry / backoff | `retry`, `tenacity`, `backoff`, `max_retries` | `retry`, `backoff`, `p-retry`, `maxRetries` |
| Pagination | `page`, `offset`, `cursor`, `has_more`, `page_size` | `page`, `offset`, `cursor`, `hasMore`, `pageSize` |
| Fan-out | `for`, `while`, `asyncio.gather`, `ThreadPool`, `Queue` | `for`, `while`, `.map(`, `.forEach(`, `Promise.all`, `for await` |

Practical regex patterns to adapt to the repository:

- Python env read: `os\.(?:getenv|environ\.get|environ\[)\s*\(?['"]([A-Z0-9_]+)`
- TypeScript/JavaScript env read: `(?:process\.env|import\.meta\.env)(?:\.|\[['"])([A-Z0-9_]+)`
- Python HTTP verb: `\.(?:get|post|put|patch|delete|request|send)\s*\(`
- TypeScript/JavaScript HTTP verb: `\.(?:get|post|put|patch|delete|request)\s*\(` or `\bfetch\s*\(`
- URL construction: `(?:base[_-]?url|endpoint|api[_-]?url|host)\s*[:=]`
- Retry wrapper: `(?:max[_-]?retries|retry|backoff|tenacity|p-retry)`
- Loop/fan-out: `\b(?:for|while)\b|\.(?:map|forEach|reduce)\(|Promise\.all|asyncio\.gather`

Reduce false positives:

- Ignore `req.get`, `res.get`, `headers.get`, `params.get`, `searchParams.get`, `cache.get`,
  `map.get`, `db.get`, and similar local accessors unless a URL or remote client is involved.
- Ignore comments, docstrings, generated bundles, `node_modules`, virtualenvs, `dist`,
  `build`, caches, and files that are not executable.
- Check multi-line calls: a client name on one line and `.post(` on the next is still a call.
- Do not trust a hit without reading the surrounding function and its callers.

### 3.4 Syntax-tree scan: structure, aliases, and nesting

The syntax-tree pass is mandatory, not a fallback. It resolves aliases and multi-line calls,
records real nesting, and connects env reads to call sites when the code is statically
resolvable. The orchestrator already invokes both language scanners; use their report as input
to this deeper structural review.

**Python:** `scripts/api_call_scanner.py` uses the standard-library `ast` module. Parse each
`.py` file and walk:

- `Import` / `ImportFrom` to resolve aliases such as `import requests as http`.
- `Call` and `Attribute` to find `http.post`, `client.request`, SDK methods, and wrapper calls.
- `Subscript` to find `os.environ["KEY"]`.
- `FunctionDef`, `AsyncFunctionDef`, and `ClassDef` to build a function/class map.
- `Assign` / `AnnAssign` to track client instances, base URLs, and env-derived values.
- String constants and f-strings near calls to identify URL paths and operation names.
- Decorators to find retry, route, task, and injection behavior.
- Caller edges to trace a call site back to entrypoints and loops.

**TypeScript/JavaScript.** `scripts/api_call_scanner.mjs` uses the TypeScript compiler API
installed by the setup step. It walks `CallExpression`, `PropertyAccessExpression`,
`ElementAccessExpression`, function scopes, aliases, multi-line chains, and env reads. The
TypeScript parser is required; do not silently replace the AST pass with regex if it is
missing, and do not add a different parser just for discovery.

Resolve these structures:

- Import aliases: `import ky from "ky"`, `const http = require("node:http")`, re-exports, and
  barrel files.
- Client aliases: `const api = axios.create({ baseURL })`, `const client = new VendorClient()`,
  dependency-injected clients, and factory returns.
- Multi-line chains: `client\n  .post(url)` is one call.
- `process.env` and `import.meta.env` values flowing into `baseURL`, `url`, or headers.
- Wrapper functions called from loops, even when the HTTP line itself has no loop.
- Decorators, middleware, interceptors, and framework request helpers.

The output should be a candidate inventory with `file:line`, symbol, enclosing function,
caller chain, env key, and `found_by` (`python-ast`, `python-regex`, `typescript-ast`,
`typescript-regex`, `semgrep`, `manual`, or a combination). Do not merge a candidate away just
because regex missed it.

### 3.5 Follow the call graph and wrapper chain

Finding a call is not the same as finding the code the application actually uses. Trace from
entrypoints down to the transport:

- Entrypoints: CLI commands, HTTP routes, GraphQL resolvers, background workers, cron jobs,
  queue consumers, webhooks, scheduled tasks, notebooks, and test fixtures.
- Wrappers: in-house clients, gateways, HTTP helpers, service layers, and generated SDK
  facades.
- Dependency injection: constructor parameters, provider tokens, factories, and module
  singletons.
- Framework glue: decorators, middleware, interceptors, request hooks, retry policies, and
  pagination helpers.
- Generated clients: identify the application wrapper that calls the generated method; the
  generated transport is not the project's core logic.
- Aliases and re-exports: follow the symbol, not the spelling.
- Caller loops: a helper with no loop can still run thousands of times because its caller
  loops. Record the full multiplier chain.
- Concurrency: `Promise.all`, `asyncio.gather`, thread pools, queues, batch endpoints, and
  worker pools amplify calls just like loops.
- Retry and pagination: count attempts per logical operation, not just "has retry".

Additional search surfaces:

- OpenAPI/Swagger/AsyncAPI, GraphQL schemas, `.proto` files, and generated client folders.
- `Dockerfile`, Compose, Kubernetes, serverless, and CI files that inject hosts or keys.
- README/docs/notebooks that show request examples or endpoint names.
- Test fixtures, recorded HTTP responses, mock servers, and replay layers.
- Lockfiles and dependency manifests for HTTP, SDK, retry, queue, and scheduling libraries.
- Route registration, CLI command registration, worker task registration, and cron config.

Use the editor/LSP definition and find-references features when available. Open installed
packages read-only when an SDK's transport is hidden, but do not modify them and do not count
calls made inside the package as separate application call types.

### 3.6 Explore the code like an agent, not only like a grep

After the automated passes, read the repository deliberately:

1. Read manifests, lockfiles, framework config, and the import graph.
2. List env keys, then find each key's read site and the client it feeds.
3. Start at the entrypoints and follow one representative call end to end.
4. Read the tests and fixtures around the call; they often reveal live-versus-mocked paths.
5. Follow one wrapper through its interface, implementation, factory, and transport.
6. Search for the HTTP verb, SDK method, URL path, and operation name independently.
7. Inspect generated code, but report the application wrapper as the core logic.
8. Use type checkers and LSP symbol/reference data to resolve interfaces and aliases; do not
   rely on regex for type flow.
9. Record a confidence level and the exact evidence for every conclusion.

When the automated scan is ambiguous, unsupported, or empty, this exploration is **not
optional**. Record manual findings in the registry with `found_by: ["manual"]`, the
`file:line`, the enclosing function, and a confidence. Do not downgrade the project to "no
paid calls" just because every scanner returned zero.

Manual evidence must be visible to the user, not only stored: an agent tool loop you found by
hand goes into the registry's `agent_tool_calls` array so the dashboard's "LLM tool calls"
sub-tab shows it with its risk, and the `scan.agent_tool_scanner_note` records why the scanner
stopped short. Say in the report that a finding came from manual code review, not from the
scanner.

If the project is a monorepo, check workspace packages, shared libraries, and services that
are imported by the application. If the call is behind a remote service or a binary with no
readable source, stop and ask the user; do not guess a count.

### 3.7 Confirm safely at runtime when static reading is not enough

Static reading is preferred. When it is ambiguous, use a non-billable confirmation:

- Run the project's existing tests that use mocks, recorded fixtures, or local stubs.
- Intercept the lowest-level transport with the test framework's mock layer and record only
  method, host, path, and call count. Never record headers, bodies, credentials, or responses.
- Use a local mock server or record/replay layer already present in the project.
- Inspect a dependency's request builder read-only to understand how the app's wrapper maps
  to an outbound request.
- Do not make a live vendor call during discovery. If a live probe is unavoidable, treat it as
  an execution: show the estimate, obtain explicit confirmation, and count it.

### 3.8 Identify the core call logic and group API types

Group call sites into stable **API call types**, normally `provider::operation`:

- `payments::charge_create`
- `vendor::order_detail`
- `llm::chat_completion`

Include every paid outbound call: direct HTTP, SDK clients, generated clients, GraphQL/gRPC
clients, WebSocket/SSE connections, shell/CLI calls, and SDK helpers behind a project wrapper.
Exclude calls to the local dashboard and other localhost monitoring endpoints.

Classify the billing model before grouping the type: an LLM endpoint that bills separately for
input and output tokens is `llm_tokens`; an endpoint with one price per request is `per_call`.
Do not treat an LLM token price as one call price.

For each type, identify the **core call logic**: the one function, client method, or wrapper
where the outbound request is actually made. Record:

- the exact `file:line` of the outbound expression;
- the enclosing function and its entrypoint;
- the env key and client construction;
- the billing model: `per_call` or `llm_tokens`;
- for `llm_tokens`, the input and output token prices and the token unit;
- any loop, retry, pagination, concurrency, queue, or batch multiplier;
- whether the call is mocked, recorded, or live;
- confidence (`high`, `medium`, `low`) and what remains unknown.

If calls are scattered, propose one central wrapper and route them through it before
instrumenting. Do not create one API type per `file:line`.

### 3.9 Review for wasteful and duplicate calls

Risk is not only "how many times can this line run". The agent must also review whether the
call buys data that is already available, unchanged, or available in a cheaper batch. Look for:

- The same endpoint and parameters called repeatedly in one execution, especially when the loop
  variable is unused or the same IDs repeat.
- Reference data fetched per row: country lists, category trees, schemas, exchange rates,
  catalogue data, or configuration that is stable across rows and runs.
- One-record-per-row calls where a batch or bulk endpoint exists.
- Cache lookup performed after the request instead of before it; cache misses caused by a
  duplicated request shape.
- Re-fetching page one on every page, retrying a successful request, or a fallback chain that
  calls the same service twice.
- Polling, warm-up, health, or schema probes that hit a billable endpoint on every startup or
  loop iteration.
- Full refresh used where an incremental or changed-since query is available; oversized pages
  or fields fetched but never used.
- Multiple wrappers, services, UI renders, agent tool loops, queue retries, or test/CI paths
  calling the same operation independently.
- A token-priced call that resends the same long prompt or context without reuse.

For each finding, record the call site, why it is redundant, whether the response can change,
and the cheaper alternative (cache, batch, delta, fixture/replay, or removing the call). Do not
edit the call site without the user's approval. Wasteful calls are still billable calls; count
them and report them even when the amount is not yet known.

### 3.10 Judge risk from the core logic and the waste review

The coding agent makes this judgment, writes it into the project record, and records the reason.
The dashboard does not infer a risk level and does not contain a per-API-type risk table.

Apply this precedence explicitly: **CRITICAL > HIGH > MEDIUM > LOW > UNKNOWN**. If a row matches
more than one level, choose the higher one. A loop/retry/pagination/fan-out multiplier wins
over the key classification; a **test key does not lower** a repeated-call multiplier. Treat
**≥100 attempts per execution** (or ≥1,000 per day) as “at scale” → HIGH; bounded repetition
below 100 attempts with no unbounded path → MEDIUM; a single bounded call → LOW. State the
threshold you used in `risk_reason`. Example: a bounded 999-iteration loop with 998 duplicate
prompts and SDK retries is HIGH even when the key is a test key.

| Risk | Use when |
|---|---|
| **CRITICAL** | A production key in browser-visible code; an unbounded loop, retry, pagination, queue, or fan-out; the same stable data re-fetched without a bound; or the number of calls cannot be bounded. |
| **HIGH** | A loop, retry, pagination, batch, queue consumer, worker fan-out, or caller loop can multiply calls; repeated identical/reference-data calls at scale; one-row calls where a batch endpoint exists; duplicate wrappers or services; or a production key is used in a development/test path. |
| **MEDIUM** | Bounded repetition, bounded duplicate/redundant calls, user-triggered pagination, a bounded batch, or a test key on a repeated path. |
| **LOW** | One bounded call per execution, no loop/retry/fan-out, and no material duplicate or wasteful call found. |
| **UNKNOWN** | The core logic, transport, waste pattern, or bound cannot be established; say so and ask. Do not downgrade to LOW by default. |

`risk_reason` must include both dimensions when applicable: the multiplier (for example
"500-row loop × 3 retries") and the waste finding (for example "same reference payload fetched
once per row"). If there is no waste finding, say that explicitly.

The 100-call execution ceiling described in Phase 4 is independent of the risk level and key
classification. Even a LOW-risk or test-key call is hard-stopped at 100 attempts in one
instrumented process, because an unknown per-call price can turn a "small" test into a large
bill.

### 3.11 Show the discovery table

Show this before asking questions. Every question in Phase 2 goes through the host's question
tool when one exists (see "Asking the user — use the host's question tool"):

| API type | Billing | Core call logic | Key name | Risk | Why | Confidence | Price (optional) |
|---|---|---|---|---|---|---|---|
| `vendor::order_detail` | `per_call` | `src/vendor.py:42` | `VENDOR_API_KEY` | HIGH | 500-row loop with retries; same reference payload fetched per row | high | `0.12 CNY / call` |
| `llm::chat_completion` | `llm_tokens` | `src/llm.ts:18` | `LLM_API_KEY` | LOW | one call per run; no duplicate data found | medium | `USD 0.50 in / 1.50 out per 1M` |

For agent projects, show the tool-loop table as well, before the key questions:

| Agent loop | Framework | Limit | Paid tools reachable | Risk | Why |
|---|---|---|---|---|---|
| `src/agent.py:13` | OpenAI Chat Completions | `unbounded` | `fetch_orders` | CRITICAL | `while True` dispatcher; no max steps/tool-call bound |
| `src/planner.ts:40` | Vercel AI SDK | `bounded` (`stepCountIs=5`) | `lookup` | MEDIUM | explicit step limit; keep the tool-call monitor |

For **every tool in every loop**, show the billing table before asking the billing questions:

| Tool loop | Tool | Handler | Backing API paid? | API type | Price known? |
|---|---|---|---|---|---|
| `src/agent.py:13` | `fetch_orders` | `src/tools.py:4` | paid (asked) | `vendor::order_detail` | unknown (asked) |
| `src/agent.py:13` | `lookup_cache` | `src/cache.py:9` | free (asked) | — | not applicable |

Every row needs an answer recorded in `registry.tool_billing_checks`; `not asked` is a run
blocker, `unknown` is a recorded answer treated as paid.

One row per place that passes a `tools` list. Do not add a row for the inner
`for call in ...tool_calls` dispatch loop or for a bare dispatcher call: they belong to the
outer risk point and would inflate the count.

If `summary.paid_call_without_limit_count` is greater than 0, say so plainly and do not run
until the loop is bounded in the source or the capped copy has both the bound and the tool-call
monitor. A tool handler that is `paid_api: null` is treated as paid until inspected.

If the core call logic is not visible, the language is outside Python/TypeScript/JavaScript,
or the transport is hidden behind a binary/SDK, say so explicitly and ask the user. Do not
pretend that an interrupted, regex-only, or guessed scan is complete.

## 4. Phase 2 — Ask the user

Use the host's question tool for each gate when it exists. Do not ask the user to edit code or
reveal a secret value. Ask about key classification first, before any price or run-count
question.

### 4.1 Classification only

Ask through the host's question tool, with one choice per key: **test** or **production**.

| API type | Key name | Test or production? |
|---|---|---|
| `vendor::order_detail` | `VENDOR_API_KEY` | test / production |
| `llm::chat_completion` | `LLM_API_KEY` | test / production |

If the user does not answer, mark the key **production** and say so.

### 4.2 Production-key recommendation gate — mandatory before price or run count

If any key is production, do **not** immediately ask for a price or "how many calls". First
give the production recommendation in the reply, then ask the decision question **for each
production key through the host's question tool**. The recommendation must appear in every
production-related reply, question, and suggestion:

> **Production key recommendation:** this is a production API key. I recommend making at most
> **one real production call** to verify authentication and the response shape, saving a
> sanitized mock response, and using a local mock/replay path for all subsequent development
> and tests. This avoids repeated production spend and protects the production system.

Offer exactly these choices:

| Choice | Meaning |
|---|---|
| **A. Run once, then mock (recommended)** | Make exactly one real production call after approval; capture a sanitized fixture; use mock/replay for later tests. |
| **B. I explicitly decline the mock recommendation** | Use the production key for the user's requested count per run, subject to the fixed 100-call cap. |

Rules:

- A user's silence, "ok", "sure", or a previous run approval is **not** a decline. Require an
  explicit statement such as "I decline the one-call/mock recommendation; run N production
  calls per run."
- Do not ask for price or run count until the user chooses A or explicitly chooses B for that
  key. Record the decision separately for each production key; one key's acceptance or decline
  never applies to another key.
- If A: **preflight before spending the call** — run
  `python <skill-dir>/scripts/mock_fixture.py preflight --root .`. If no destination is
  writable, stop and fix the path/permissions before making the production call. Make the one
  verified call, redact secrets, tokens, personal data, and request headers, and save the
  sanitized payload with
  `python <skill-dir>/scripts/mock_fixture.py save --root . --name <name>.json --input <sanitized-json>`.
  The helper writes atomically with retries and falls back from `.api-guardrail/mocks/` to
  `.api-guardrail/temp/mocks/` and the OS temp directory, then verifies the stored bytes. Set
  `production_decision.verification_call_completed_at` as soon as the call returns successfully,
  even if the fixture write fails; set `mock_fixture` only to the path the helper reports, plus
  `mock_fixture_status` (`saved`, `save_failed`, `sanitization_failed`, or `not_saved`). On
  `save_failed`, do **not** make another production call: retry the save from the captured
  sanitized payload/temp file, or ask the user for a fixture/schema. Only explicit user approval
  may authorize another verification call. Then use the fixture through a local mock or replay
  path, set `API_GUARDRAIL_SELF_TEST=1` for mock traffic so it stays out of the billable ledger,
  and do not call production again for development or tests unless the user starts a new guarded
  task and re-approves it.
- If B: record the explicit production override in the registry, then follow the user's
  per-run count. Repeat a one-line override reminder with every estimate: "Production override
  recorded; hard cap remains 100 calls per execution."
- The hard cap is unchanged for test and production keys: **100 API attempts per instrumented
  execution**, exit code `101` before attempt 101. A production override never raises it.

### 4.3 Price intake — once per API type at onboarding, never before every run

Ask the price question for every distinct API type **once**, after the initial full scan and
before the first execution. Use the host's question tool with a freeform field; one question
per type, never bundled with classification or run approval. Always offer `Unknown` as a
complete answer.

1. For a `per_call` API type: **do you know the price for one call, and in what unit?** Use the
   user's unit verbatim (for example `CNY`, `USD`, `credits`). Do not convert currency.
2. For an `llm_tokens` API type: **do you know the input and output prices, and in what token
   unit?** Ask for both rates. If the user gives a price per 1K tokens or per token, convert
   it to a per-1M rate with `scripts/api_price.py`'s `to_per_million`; do not convert currency.
3. Add the `Unknown` recommendation: "If you don't know, choose `Unknown` — please ask the
   project manager/owner for the real price and tell me later. I will not search for it."

Record the answer in the project's local price book (`.api-guardrail/registry.json`) with
`scripts/price_book.py set` / `unknown`, or merge the same fields:

- `price` (`amount` + `unit` + `per` for `per_call`; `unit` +
  `input_per_million` + `output_per_million` for `llm_tokens`);
- `price_discovery` (`asked_at`, `response`, `price_known`, `source: "user"`,
  `last_updated_at`, `recommended_ask_project_owner`);
- `price_history` (each user-supplied change, with a timestamp).

**Do not ask the same type again before every run.** Before a run, read the stored price and
show it; §6.3 never re-asks. Ask again only when a new API type appears, the user supplies a
price update, or an `unknown` answer is replaced by user knowledge. A user update is merged
immediately (§5.1), and the dashboard refreshes without a rerun.

A blank answer is a complete answer recorded as `unknown`. A missing price must never block,
delay, or cause a refusal to run. On the **first** `unknown` answer, tell the user to ask the
project manager/owner for the real unit price; record `recommended_ask_project_owner: true`
and `price_known: false`. Never search, browse, or infer a price; if the user does not know,
force `unknown`. If a later scan discovers a new API type, ask that type once before estimating
its first run.

### 4.4 Tool billing questions — mandatory for every tool in every tool loop

The price question covers API types; it does **not** establish which tool handlers are billable.
Run this gate after §4.3 and before the first execution, and again whenever a scan finds a new
tool, loop, or renamed tool:

1. Take every tool loop from the latest scan's `agent_tool_calls` plus the registry's manual
   `agent_tool_calls`, and list every tool name reachable from the model request (including
   tools that look local).
2. Ask **one question per tool** through the host's question tool:
   "Is the API behind tool `<tool>` (handler `<file:line>`) paid/billable?" with options
   **Paid API** / **Not paid (local or free)** / **Unknown** / **Covered by an existing API
   type**. Do not bundle several tools into one decision; do not accept "yes" as an answer for
   a different tool.
3. Paid or unknown → ensure the tool maps to an API type in `api_calls`; if the type is new,
   register it and run §4.3 for it now. If the type already has `price_discovery`, state the
   stored answer (`provided` or `unknown`) and confirm the mapping only — never re-ask the
   price.
4. Free → record `billing: "free"`; no price question.
5. Record the answer in `registry.tool_billing_checks` with `loop`, `tool`, `handler`,
   `billing`, `api_type`, `asked_at`, `source: "user"`.
6. If the user cannot answer, record `billing: "unknown"`, map it to an API type, treat it as
   paid, recommend the project manager/owner, and record the price as `unknown` if not known.
7. **No record, no run.** If any tool in any tool-call risk point lacks a
   `tool_billing_checks` row, show the unanswered list, ask now, and stop until the answers are
   recorded. A recorded `unknown` does not block the run; an unanswered tool does.

## 5. Phase 3 — Write the project record

After the user answers, create or update `.api-guardrail/registry.json`. Merge with an
existing record; do not erase previously approved entries.

```json
{
  "version": 1,
  "project": "example-project",
  "updated_at": "2026-11-29T10:00:00Z",
  "keys": [
    {
      "name": "VENDOR_API_KEY",
      "environment": "production",
      "declared_at": ".env:2",
      "used_by": ["vendor::order_detail"],
      "production_decision": {
        "status": "accepted_one_call_then_mock",
        "recommended_calls_before_mock": 1,
        "mock_strategy": "sanitized fixture/replay",
        "decided_at": "2026-11-29T10:00:00Z",
        "verification_call_completed_at": null,
        "mock_fixture": null,
        "mock_fixture_status": "not_saved",
        "declined_at": null,
        "decline_scope": null
      }
    }
  ],
  "api_calls": [
    {
      "type": "vendor::order_detail",
      "pricing_mode": "per_call",
      "core_logic": "src/vendor.py:42",
      "risk": "HIGH",
      "risk_reason": "500-row loop with 2 retries; same reference payload fetched per row",
      "risk_reviewed_at": "2026-11-29T10:00:00Z",
      "risk_evidence": {
        "files": ["src/vendor.py", "src/pipeline.py"],
        "call_bound": "1500 calls per run",
        "loop_depth": 1,
        "retry_attempts": 2,
        "waste_finding": "same reference payload fetched per row"
      },
      "key": "VENDOR_API_KEY",
      "price_discovery": {
        "asked_at": "2026-11-29T10:00:00Z",
        "response": "provided",
        "price_known": true,
        "source": "user",
        "last_updated_at": "2026-11-29T10:00:00Z",
        "recommended_ask_project_owner": false
      },
      "price": {"amount": 0.12, "unit": "CNY", "per": "call"},
      "price_history": [
        {
          "recorded_at": "2026-11-29T10:00:00Z",
          "event": "set",
          "price": {"amount": 0.12, "unit": "CNY", "per": "call"},
          "source": "user"
        }
      ]
    },
    {
      "type": "llm::chat_completion",
      "pricing_mode": "llm_tokens",
      "core_logic": "src/llm.py:18",
      "additional_call_sites": ["src/agent.py:31"],
      "risk": "LOW",
      "risk_reason": "one call per run; no duplicate data found",
      "risk_reviewed_at": "2026-11-29T10:00:00Z",
      "risk_evidence": {
        "files": ["src/llm.py"],
        "call_bound": "1 call per run",
        "loop_depth": 0,
        "retry_attempts": 0,
        "waste_finding": "none found"
      },
      "key": "LLM_API_KEY",
      "price_discovery": {
        "asked_at": "2026-11-29T10:00:00Z",
        "response": "unknown",
        "price_known": false,
        "source": "user",
        "last_updated_at": "2026-11-29T10:00:00Z",
        "recommended_ask_project_owner": true,
        "recommended_at": "2026-11-29T10:00:00Z",
        "recommendation": "Ask the project manager/owner for the real unit price and supply it later; do not search the internet or invent a price."
      },
      "price_history": [
        {
          "recorded_at": "2026-11-29T10:00:00Z",
          "event": "unknown",
          "price": null,
          "source": "user"
        }
      ]
    }
  ],
  "agent_tool_calls": [
    {
      "loop": "src/agent.py:13",
      "framework": "openai-chat-completions",
      "limit": {"status": "bounded-by-loop", "name": "MAX_STEPS", "value": 8},
      "paid_tools": ["fetch_orders"],
      "risk": "MEDIUM",
      "recommendation": "Keep the bound and wrap the central tool dispatcher with tool_call_counter."
    }
  ],
  "run_focus": {
    "scope": "file",
    "entrypoint": "src/main.py",
    "files": ["src/main.py"],
    "command": "python src/main.py",
    "requested_at": "2026-11-29T10:05:00Z",
    "note": "user asked to run the main entrypoint"
  },
  "tool_billing_checks": [
    {
      "loop": "src/agent.py:13",
      "tool": "fetch_orders",
      "handler": "src/tools.py:4",
      "billing": "paid",
      "api_type": "vendor::order_detail",
      "asked_at": "2026-11-29T10:06:00Z",
      "source": "user"
    },
    {
      "loop": "src/agent.py:13",
      "tool": "lookup_local_cache",
      "handler": "src/cache.py:9",
      "billing": "free",
      "api_type": null,
      "asked_at": "2026-11-29T10:06:30Z",
      "source": "user"
    }
  ],
  "scan": {
    "last_scan_at": "2026-11-29T10:00:00Z",
    "last_full_scan_at": "2026-11-29T10:00:00Z",
    "last_pre_run_scan_at": "2026-11-29T10:05:00Z",
    "status": "ok",
    "report": ".api-guardrail/scan/latest.json",
    "files_scanned": 42,
    "candidate_count": 6,
    "confirmed_count": 4,
    "incremental": true,
    "changed_files": ["src/vendor.py"],
    "engines": {
      "python_ast_regex": "ok",
      "typescript_ast_regex": "ok",
      "semgrep": "ok",
      "agent_tool_scanner": "ok",
      "node_runtime": "22.14.0"
    },
    "agent_tool_status": "ok",
    "agent_tool_sites": 1,
    "agent_tool_unbounded": 0,
    "agent_tool_paid_without_limit": 0,
    "agent_tool_definitions": 1,
    "agent_tool_paid_definitions": 1
  },
  "paid_api_edit_confirmations": [
    {
      "confirmed_at": "2026-12-02T10:00:00Z",
      "files": ["src/vendor_client.py"],
      "symbol": "fetch_orders",
      "risk_summary": "retry loop could multiply paid calls",
      "decision": "confirmed_no_large_scale_duplicate_calls"
    }
  ],
  "skill_update": {
    "checked_at": "2026-11-29T10:00:00Z",
    "installed_version": "2.19.6",
    "remote_version": "2.19.6",
    "status": "up_to_date",
    "deferred_version": null
  },
  "policy": {
    "require_explicit_confirmation": true,
    "show_pre_run_table": true,
    "check_skill_update_each_session": true,
    "prompt_before_skill_update": true,
    "never_auto_update_without_user_choice": true,
    "prefer_production_single_call_then_mock": true,
    "production_initial_calls_before_mock": 1,
    "require_explicit_decline_for_production_repeats": true,
    "repeat_production_recommendation_in_messages": true,
    "hard_cap_applies_to_test_and_production": true,
    "estimate_calls_from_runtime_parameters": true,
    "max_calls_per_execution": 100,
    "hard_stop_on_call_budget_exceeded": true,
    "call_budget_exit_code": 101,
    "call_budget_cannot_be_raised": true,
    "count_every_attempt": true,
    "daily_totals_only": true,
    "never_store_secret_values": true,
    "never_fabricate_prices": true,
    "price_optional": true,
    "never_block_on_missing_price": true,
    "ask_price_once_per_api_type_after_first_scan": true,
    "price_question_required_after_initial_scan": true,
    "use_host_question_tool_when_available": true,
    "never_request_secrets_in_chat": true,
    "ask_install_mode_before_initialization": true,
    "install_modes": ["full", "policy-only"],
    "record_install_mode_in_project_memory": true,
    "agent_tool_call_scan_required": true,
    "require_bounded_tool_loops_for_paid_tools": true,
    "max_tool_calls_per_execution": 100,
    "tool_budget_exit_code": 102,
    "tool_budget_cannot_be_raised": true,
    "record_run_focus_before_every_run": true,
    "keep_api_and_tool_dashboard_views_separate": true,
    "one_risk_point_per_tools_place": true,
    "tool_billing_question_required": true,
    "ask_billing_once_per_tool_per_loop": true,
    "ask_price_when_tool_is_paid": true,
    "block_run_when_tool_billing_unanswered": true,
    "treat_unknown_tool_billing_as_paid": true,
    "classify_project_before_scanning": false,
    "scan_api_calls_always": true,
    "scan_agent_tool_calling_always": true,
    "manual_exploration_when_scanner_ambiguous": true,
    "never_trust_scanner_alone": true,
    "price_intake_once_at_onboarding": true,
    "never_ask_price_before_every_run": true,
    "update_price_from_user_conversation": true,
    "recommend_project_owner_on_first_unknown_price": true,
    "never_search_or_browse_for_prices": true,
    "force_unknown_when_user_does_not_know": true,
    "store_prices_in_project_registry_json": true,
    "isolate_env_values_from_agent_context": true,
    "use_skill_env_name_reader": true,
    "warn_before_paid_api_code_edit": true,
    "confirm_no_wasteful_repeat_before_paid_api_edit": true,
    "run_risky_paid_api_code_in_temp_copy": true,
    "post_run_report_original_paid_api_risk": true,
    "preflight_mock_fixture_before_production_call": true,
    "atomic_fixture_write_with_fallback": true,
    "record_verification_call_even_if_fixture_save_fails": true,
    "never_repeat_verification_call_after_fixture_save_failure": true,
    "persist_standing_process_to_project_memory": true,
    "memory_scope": "project",
    "memory_target_precedence": [
      "existing AGENTS.md",
      "existing host project instruction file",
      "create AGENTS.md"
    ],
    "require_scan_before_every_run": true,
    "require_full_scan_at_onboarding": true,
    "cross_validate_scan_engines": true,
    "fail_closed_when_scan_engine_missing": true,
    "rules": [
      "Show estimated calls and optional cost before every run; wait for explicit confirmation.",
      "For every production key, recommend one verified production call then a sanitized mock/replay before asking for price or run count; only a clear user decline may authorize repeated production calls, and the override must be recorded.",
      "Repeat the production recommendation in every pre-run reply, question, and suggestion until the user accepts or explicitly declines; after acceptance, remind that remaining work uses the mock; after the one verification call and sanitized fixture are recorded in production_decision, later estimates use 0 production calls; after a decline, show the recorded override with every estimate.",
      "Derive the estimate from the actual invocation parameters and show the formula and multipliers.",
      "Allow at most 100 API attempts per instrumented execution and force-stop with exit code 101 before attempt 101; user approval cannot raise this ceiling.",
      "The approval gate is call counts; a missing price never blocks a run.",
      "Count every outbound API attempt once in the daily ledger.",
      "Report daily totals, never per-run totals.",
      "Write the standing process only to the current project's agent memory document before discovery and refresh it after the run; never use user-global memory.",
      "Never store or print a secret value.",
      "Never invent a price or show an unknown price as zero.",
      "Run a full scan at onboarding and a fresh incremental scan before every execution; cross-validate Python AST/regex, TypeScript/JavaScript AST/regex, and Semgrep call evidence.",
      "Do not run when a mandatory scan engine is missing or the scan is partial; fix the toolchain first.",
      "Check for a newer skill release at the start of every session; when one exists, open a blocking prompt with the installed and remote versions and let the user choose Upgrade now or Later; never upgrade silently.",
      "Use the host's interactive question tool for every gate when it exists; do not ask required decisions as ordinary reply prose.",
      "After the initial full scan, ask every distinct API type once whether its price is known; record provided or unknown; a missing price never blocks a run.",
      "Never open or read .env values; call scripts/env_names.py / read_env_names and keep secrets out of the model context.",
      "Before changing paid-API code in project files, warn the developer and ask through the question tool whether the revised logic can cause large-scale worthless duplicate calls; edit only after explicit confirmation and record it in paid_api_edit_confirmations.",
      "Run risky paid-API logic only from a capped temporary copy under .api-guardrail/temp/ and report the original file:line risk and recommended fix after the run.",
      "Preflight the mock-fixture destination before the one production verification call; save the sanitized response atomically with retries and fallbacks; a save failure never authorizes another production call.",
      "Ask the install mode through the question tool after download and before initialization: full project setup or policy-only (write only the marked policy block into an existing agent markdown file; no .api-guardrail, scans, ledgers, dashboard, or runtime counters).",
      "Scan AI agent tool/function-calling loops and require an explicit max steps/turns or tool-call limit for every paid tool; retries, timeouts, and framework defaults are not sufficient.",
      "Count one LLM tool-call risk point per place where a model call receives a tool list; inner dispatch loops and bare dispatcher calls belong to the same place and are never separate findings.",
      "Keep the dashboard views separate: API calls are one row per source file:line, LLM tool calls carry only the tool-call risk points and never API counts.",
      "Record registry.run_focus (file/files or project) before every execution so the dashboard lists the source the user asked to run first.",
      "For every tool in every LLM tool-call risk point, ask through the question tool whether the tool's backing API is paid (paid/free/unknown); when paid or unknown, register the API type and ask the once-per-type price question; record each answer in registry.tool_billing_checks. A missing answer blocks the run.",
      "Wrap the instrumented copy's central tool dispatcher with tool_call_counter.py/.mjs: 100 tool calls per process, exit 102, separate daily tool ledger; the cap cannot be raised.",
      "Scan API calls and AI-agent tool calling together on every scan (no project classification step, no channel skipped), report both channels including empty ones, and manually explore the codebase when a scanner is ambiguous, unsupported, or empty; record found_by manual evidence.",
      "Ask each API type's price once at onboarding, store it in .api-guardrail/registry.json, and never ask again before every run; read the stored price, update it only from user-supplied information.",
      "On the first unknown price, record unknown and recommend that the user ask the project manager/owner; never search, browse, or invent a price."
    ]
  }
}
```

This file is the project's registry for later tasks. Keep it in the project; it does not replace
the project's agent memory document (`AGENTS.md` or the host agent's project instruction file).
Never put a secret value in it. For `production_decision.status`, use
`accepted_one_call_then_mock` or `declined_mock_recommendation`; for a decline, set
`declined_at` and record the user's exact requested count/policy in `decline_scope` (for example
`"decline_scope": "3 production calls per run"`). For an acceptance, set
`verification_call_completed_at` when the single production verification call returns
successfully, and `mock_fixture` only after the sanitized fixture is stored; always record
`mock_fixture_status`. A fixture-save failure keeps the call recorded, so it must never be
repeated automatically. Never infer a decline from silence, "ok", or a previous approval.
Clear a stale acceptance or decline when the user starts a new guarded task and makes a new
explicit decision; a new acceptance must also clear `verification_call_completed_at`,
`mock_fixture`, and `mock_fixture_status` until the new verification call is done.

If a policy already exists, do not silently weaken it. If the user explicitly changes a rule,
record the change and continue.

### 5.1 Price updates from the user — merge immediately, never re-ask

A price can arrive after onboarding, during the run, or after the run has finished. Update the
local price book without guessing and without rerunning the program:

1. Run the helper (or merge the same fields):
   `python <skill-dir>/scripts/price_book.py set --root . --type <type> ...` for a supplied
   price, or `price_book.py unknown --root . --type <type>` for an explicit unknown. It updates
   `api_calls[].price`, `price_discovery` (`response`, `price_known`, `source: "user"`,
   `last_updated_at`, `recommended_ask_project_owner`), and appends `price_history`.
2. Preserve all other registry fields and previously approved entries.
3. Do not rerun the program just to add a price. The actual calls already exist in the daily
   ledger.
4. Refresh the dashboard. It rereads the registry and daily ledger on every refresh and
   recalculates unit price, per-type cost, and total cost from the actual counts.
5. Report the daily call total and the now-known cost. Types still missing a price remain
   `Unknown`; never invent a total for them.
6. For an `unknown` answer, record `recommended_ask_project_owner: true` and repeat the
   recommendation to ask the project manager/owner. Never search, browse, or infer the price.
7. Write the price-update date into the project agent memory close-out note. Prices are not
   credentials; do not put them in a secret field.
8. Do not ask the same API type again before a run; read the stored price book.

## 6. Phase 4 — Estimate before every execution

### 6.0 Incremental scan gate — mandatory before every run

> **Coding agent:** verify the explicit setup result before this gate. Do not interpret
> “scan auto-installed the tools” as the required setup step, and do not proceed if `--check`
> was never run or any engine is missing.

Immediately before showing the estimate or starting a run, execute:

```bash
python <skill-dir>/scripts/scan_api_calls.py --root . --phase pre-run --incremental --update-registry
```

If setup selected a separate compatible Node/Python scanner runtime, the orchestrator uses it
automatically. Pass `--node <path>` only when you need to override the selected runtime; never
launch the AST scanners with an incompatible project Node/Python, and never replace them with a
regex-only fallback.

This scans files changed since `scan.last_scan_at` (Git working tree, untracked files, and
commits since the last scan). If the project is not a Git repository, the orchestrator falls
back to a full scan. Do not skip this because a previous scan passed: the pre-run scan is what
proves the current execute path has been inspected.

Check the result before continuing:

- `status` must be `ok`; a `partial` scan or a missing engine is a hard stop.
- Read the changed candidates/snippets and follow any new wrapper or caller chain.
- If `changed_files` is empty, confirm the last scan time and that no source changed; a no-op
  incremental scan is acceptable only when Git shows no source changes.
- Update the registry's `scan` block through `--update-registry`: `last_scan_at`,
  `last_pre_run_scan_at`, `status`, `report`, `changed_files`, `candidate_count`, and
  `confirmed_count`. The dashboard must show a stale scan warning if a watched file is newer.
- If the scan reveals a new API type, new key, or changed call bound, update discovery/risk
  before estimating. For a new API type, ask the one-time price question (§4.3) before its
  first estimate.
- Read `agent_tool_calls.summary.paid_call_without_limit_count`; it must be **0**. If it is
  greater than 0, stop: add an explicit bound to the loop (only in the capped copy, after the
  paid-API edit gate) and wrap the copy's central tool dispatcher with `tool_call_counter`
  before running. Never run the original with an unbounded paid tool loop.
- State the tool-call budget next to the API-call ceiling: at most **100 tool calls per
  process**, exit code `102` before tool call 101. This budget covers retries and failed tool
  executions and cannot be raised by approval.

### 6.1 Risk revalidation gate — mandatory before every run

A `risk` value in the registry is a cached record, not proof about the current code. Before
showing the estimate or starting a run, re-read the current core logic for every API type:

- Locate the `core_logic` file and line again; if the code moved, update `core_logic`.
- Recount loops, bounds, retries, pagination, concurrency, queue fan-out, and duplicate or
  wasteful calls. A loop that changed from 99 to 999 iterations is a material change.
- If the level or reason changed, update `risk` and `risk_reason` in the registry **before**
  displaying the estimate. Do not leave the old initial level in place.
- Set `risk_reviewed_at` to the current UTC time and refresh `risk_evidence` with the current
  bound, loop depth, retry attempts, waste finding, and every inspected caller file.
- If the current logic cannot be inspected, set the type to `UNKNOWN`, say why, and stop rather
  than reusing the previous level.

Never report "HIGH from onboarding" as if it were current. If code changed but the risk level
is still the same, update the reason, evidence, and review time anyway.

### 6.1a Tool billing gate — mandatory before every run

Before showing the estimate, reconcile the latest scan with the registry:

1. For every tool-call risk point, list every tool reachable from the model request (scan
   `tools`; if empty, the manual `agent_tool_calls` names from your code reading).
2. Require one `tool_billing_checks` row per `(loop, tool)`. Match on the exact loop
   `file:line` and tool name; a moved loop or renamed tool needs a fresh check. Run
   `python <skill-dir>/scripts/tool_billing.py gaps --root . --json` — exit `1` lists the
   unanswered tools and price gaps; exit `0` means the gate is satisfied.
3. Any tool without a row → show the unanswered tool list, ask §4.4 now, record the answers,
   and do not estimate or run until `tool_billing.py gaps` exits 0. The dashboard's
   `tool_billing_gaps` must also be 0 before a compliant run.
4. Paid or unknown → the mapped API type must exist in `api_calls` and must have a
   `price_discovery` answer (`provided` or `unknown`). A missing type or missing price answer
   is asked now, never assumed.
5. Include the billing table in the pre-run message: loop → tool → paid/free/unknown → API
   type → price status. State that the billing question was asked and recorded, not inferred.

A bounded loop, a test key, or a low risk level does not waive this gate: the question is
about who bills the tool, not about how many calls the loop can make.

### 6.2 Estimate the call count from the actual invocation parameters

The estimate must be based on **how this execution will actually be invoked**, not only on a
static maximum in the source. Before showing any count, collect the real inputs the program
will receive:

- CLI flags and positional arguments (`--rows 250`, `--pages 20`, a file with 1,200 records).
- Environment variables and config values that control the endpoint, batch size, or retries.
- Input dimensions: row counts, file sizes, queue depth, page sizes, worker counts, concurrency.
- Retry and pagination behavior that the parameters trigger.
- Whether the program will run once, in a loop, or under a scheduler.

Write down the formula and every multiplier. The user must be able to reproduce the number:

| Parameter / dimension | Value in this invocation | Multiplier | Calls contributed |
|---|---:|---:|---:|
| `--rows` | 250 | 1 request per row | 250 |
| SDK retries | 0 configured | ×1 | 0 |
| **Total expected calls** | | | **250** |

State the formula in one line, for example:
`250 rows × 1 request/row × (1 + 0 retries) = 250 calls`.

For an AI agent run, add a separate tool-call dimension: `agent turns × tool calls per turn`,
with the loop bound that applies (`max_steps`, `max_turns`, `max_iterations`, `stopWhen`, or
the bounded loop). Show the fixed **100 tool calls per process** ceiling and exit code `102`.
The tool-call budget and the API-call budget are independent: a tool that hits a paid API is
counted by both the tool monitor and the API counter.

If a parameter is not supplied but has a default, state the default. If a required parameter is
unknown, do not guess and do not run; ask for the value. If the program fans out through
workers, queues, pagination, or nested loops, multiply every dimension that can execute.

**The 100-call execution ceiling is separate from the estimate and is never optional.** Show it
on every estimate. If the parameter-derived estimate is 250, the estimate table must say that
only 100 calls can execute and 150 will be refused by the hard stop:

```text
Estimated calls: 250
Execution ceiling: 100 (fixed; cannot be raised by approval)
Calls that can execute: 100
Calls that will be refused: 150
```

For a scope above 100, prefer reducing the parameters or splitting the work into separately
reviewed executions whose estimate is at most 100. If the user insists on the larger scope,
still instrument the copy with the same 100-call hard stop, run only the first 100 calls, and
report the run as partial and truncated. Never describe it as a completed larger run.

### 6.3 Production-key gate in every pre-run message

Before the estimate table, inspect the keys used by this execution:

- **Production key, no recorded decision:** do not show a Run confirmation yet. Start the reply
  with the production recommendation, ask for the explicit one-call-then-mock accept/decline
  decision, and stop. Do not ask for a price or run count in that message.
- **Production key, recommendation accepted, verification not yet completed:** make the
  estimate exactly **1 production call**, then state that the agent will capture a sanitized
  mock and use mock/replay for subsequent development. Ask for the explicit Run for that one
  call.
- **Production key, accepted and verification completed:** estimate **0 production calls**.
  Use the recorded `.api-guardrail/mocks/` fixture through mock/replay with
  `API_GUARDRAIL_SELF_TEST=1`; do not ask for another production Run. If the fixture is missing
  or unusable, stop and ask the user; do not silently call production again.
- **Production key, explicit decline recorded:** show a one-line
  `Production override recorded: <scope>; hard cap remains 100 calls per execution.` before the
  estimate. Then use the user's requested count, never above 100 per execution, and keep the
  override reminder on every later estimate.

The 100-call hard cap applies identically to test and production keys. A production override
changes only how many calls the user asks for, not the cap.

Read the registry, rescan the current code for new or changed call types, and show the estimated
call counts. **The approval gate is the call-count estimate; price is supplementary.** Never
ask for a price again before a run, wait for a price, or refuse to run because a price is
missing. Read the stored price book; if the user supplied an update in this conversation, merge
it first (§5.1) and refresh the dashboard. Always show the price and cost fields. If the user
provided a price earlier, include the optional cost estimate; otherwise show `Unknown`. Then
show a table like this:

| API type | Billing | Risk | Key environment | Estimated calls | Hard ceiling | Calls before stop | Unit price | Estimated cost |
|---|---|---|---|---:|---:|---:|---|---:|
| `vendor::order_detail` | `per_call` | HIGH | production | 250 | 100 | 100 | `0.12 CNY / call` | `12.00 CNY at cap` (`30.00 CNY` if completed) |
| `llm::chat_completion` | `llm_tokens` | LOW | test | 1 | 100 | 1 | `Unknown` | `Unknown` |

For an LLM type, show token estimates separately:

| API type | Prompt tokens | Completion tokens | Input rate | Output rate | Estimated cost |
|---|---:|---:|---|---|---:|
| `llm::chat_completion` | 1,200 | 300 | `USD 0.50 / 1M` | `USD 1.50 / 1M` | `USD 0.001050` |

Use the correct calculation function for the billing model:

| Billing model | Function | Use when |
|---|---|---|
| `per_call` | `scripts/api_price.py::per_call_cost(amount, calls)` | Ordinary request-priced API |
| `llm_tokens` | `scripts/api_price.py::llm_cost_from_tokens(prompt_tokens, completion_tokens, input_per_million, output_per_million)` | Provider returned token usage |
| `llm_tokens` | `scripts/api_price.py::llm_cost_from_text(prompt_text, completion_text, input_per_million, output_per_million)` | No usage available; estimate from input/output text |

Never calculate an LLM cost with `per_call_cost`, and never calculate an ordinary API with
`llm_cost_from_tokens`. For LLM calls, prefer provider usage fields; if they are absent,
estimate tokens from the actual prompt and completion text with
`api_price.estimate_tokens` (or `llm_cost_from_text`) and call the result an estimate. State
the estimated prompt/completion token counts and the basis of the estimate so the user can
replace them with provider usage later.

Rules:

- Derive calls from the actual runtime parameters, plus loops, retries, pagination, and
  concurrency. Show the arithmetic or the range when it is not a single number.
- If the bound is unknown, show a range or `unknown`; do not invent a number and do not run
  without a bound the user accepts.
- Show cost only where a price exists. If any participating type has no price, show `Unknown`
  and "cost not tracked for: …"; this must not delay or block the confirmation.
- Mark production-key rows clearly.
- Always show the fixed 100-call ceiling next to the estimate. An estimate above 100 means the
  run will be truncated at 100 attempts; the user cannot approve it away.
- State: **the estimate is for this execution; the dashboard totals are daily cumulative.**
- State explicitly: **price is optional; the user can confirm on call counts alone.**

Then ask exactly one question through the host's question tool, with three choices:

> **Run, reduce scope, or cancel?**

Proceed only on an explicit **Run**. If the scope changes after confirmation, repeat the
table and the question. If the user says "run 250 calls" or otherwise insists on exceeding the
ceiling, explain that 100 is the maximum that can execute and either reduce the scope or run
the first 100 calls as a partial, capped execution. Do not remove the guard to satisfy the
request.

## 7. Phase 5 — Count actual calls in an instrumented copy

Never add the counter to the user's original source. First create a copy under
`.api-guardrail/temp/`, then instrument only that copy. This keeps the user's source tree clean,
makes the count reproducible, and leaves the edited copy available for inspection.

### 7.1 Prepare the copy

1. Create the copy under `.api-guardrail/temp/<project>-<timestamp>/`. Keep it inside the
   project so the user can inspect the exact counter edits later; never put it in the source
   tree. Do not reuse a previous copy.
2. Copy the working tree, including uncommitted source and configuration, but exclude `.git`,
   `.api-guardrail`, `.env` and other secret-bearing files, `node_modules`, `.venv`, `venv`,
   `dist`, `build`, caches, logs, and other generated files. Preserve relative paths. Never
   open a `.env` file to copy it; the copy must not contain a secret value.
3. Do not duplicate secrets. Use the original interpreter/environment and link dependency
   directories read-only (`node_modules`, virtualenv) into the copy if the program needs them.
   If the program loads a project `.env` by relative path, link that file read-only or supply
   the same environment variables from the parent terminal at runtime; never open the file and
   never copy its contents into a new file.
4. Before editing the copy, verify the original is clean: `git status`/`git diff` must show no
   changes caused by you, or record source-file hashes for a non-git project.
5. Add the counter to the **copy's** central wrapper only. Call it once immediately before each
   outbound attempt, including retries and failed attempts. For an ordinary per-call API use
   the one-shot recorder. For an LLM/token-priced API use the two-phase form:
   If the copy has an AI agent tool loop, also wrap its **central tool dispatcher** with
   `tool_call_counter.py` / `tool_call_counter.mjs` and call `record_tool_call` /
   `recordToolCall` immediately before every tool execution, retries included. The 101st tool
   call exits with code `102` before the tool runs. Do not add the tool counter at every tool
   implementation; one dispatcher is enough.
   `begin_api_call` / `beginApiCall` before the request, then `finish_api_call` /
   `finishApiCall` after the response to attach provider usage or a failure status to the same
   attempt. The start event counts the call; the finish event must not count it again.
   Do not add counters at every caller. The instrumentation must use the provided in-process
   counter/guard, which enforces `MAX_CALLS_PER_EXECUTION = 100` and exits with code `101`
   before the 101st attempt. Do not reimplement the counter, do not wrap it in a retry loop,
   and do not catch the budget exit code. For an agent tool loop, also wrap the copy's central
   tool dispatcher with `tool_call_counter.py` / `.mjs` and record `MAX_TOOL_CALLS_PER_EXECUTION=100`
   / `TOOL_BUDGET_EXIT_CODE=102`. Add a short `INSTRUMENTATION.md` in the copy listing
   the original path, date, files changed, counter insertion points, the tool dispatcher
   insertion point, the `API_GUARDRAIL_ROOT` value, and both hard-stop guards.
6. Run the copy with `API_GUARDRAIL_ROOT` set to the **original project root**, so the ledger
   stays in the original project's `.api-guardrail/daily/` directory.
7. Keep the copy under `.api-guardrail/temp/` for user review; do not delete it automatically.
   Do not commit it; `.gitignore` excludes the temp directory. The post-run browser gate in
   Phase 6 starts or reuses the dashboard; keep that process running for the report.
8. Re-check the original: `git diff --name-only` (or the recorded hashes) must show that the
   source did not change. If it did, stop and report the leaked edit; do not delete evidence.

**Production accepted path (one call then mock).** When the user accepts the production
recommendation, run `mock_fixture.py preflight --root .` first. If it fails, stop before the
call. Instrument the copy normally and run only the single approved production call. Capture
the response, redact credentials/tokens/personal data/request headers (never save the production
key), and save it with `mock_fixture.py save` (atomic, retried, with fallbacks). Record
`production_decision.verification_call_completed_at` when the call returns and `mock_fixture`
plus `mock_fixture_status` when the save finishes. If the response cannot be safely sanitized,
or every save destination fails, do not store it and do not mark the fixture saved; keep the
call recorded, stop, and ask the user. Never call production again to redo the fixture without
explicit approval. Then switch development/tests to mock/replay with
`API_GUARDRAIL_SELF_TEST=1` and do not call production again for that task unless the user
starts a new guarded task and re-approves it.

If the copy cannot run because the program uses absolute paths, private system state, or an
irreproducible environment, stop and ask the user. Do not fall back to editing the original.

### 7.2 Ledger format

For local mock, replay, or self-check traffic, set `API_GUARDRAIL_SELF_TEST=1` (or pass
`--self-test` to the Python counter/dashboard). That writes the isolated ledger under
`.api-guardrail/temp/selfcheck/daily/`; it must never be mixed into the real
`.api-guardrail/daily/` billable ledger. The self-check ledger is disposable and stays under
the ignored temp directory.

Append one JSON line per event from the **copy** to the original project ledger
`.api-guardrail/daily/<local-date>.jsonl`.

A one-shot per-call attempt:

```json
{"ts":"2026-11-29T10:15:02.123Z","type":"vendor::order_detail","n":1,"source":"src/vendor.py:42"}
```

A two-phase LLM attempt:

```json
{"ts":"2026-11-29T10:16:02.123Z","type":"llm::chat_completion","n":1,"event":"start","attempt_id":"0f5c...","source":"src/llm.py:18"}
{"ts":"2026-11-29T10:16:03.456Z","type":"llm::chat_completion","attempt_id":"0f5c...","event":"finish","status":"ok","prompt_tokens":1200,"completion_tokens":300,"token_source":"actual"}
```

`n` is the number of attempts represented by the line; normally `1`. Use the exact API type
from the registry. `source` is optional attribution metadata (`file:line` of the call in the
copy's relative path); it never changes counting or the hard ceiling. Omit it rather than
inventing a path — the dashboard marks unattributed counts explicitly. Only a one-shot row or a `start` event counts as a call. For `llm_tokens`
types, write the response usage in the matching `finish` event; never count a finish event as
another call. Token fields are **per attempt**; a batch line with `n > 1` represents
`n × tokens`. Prefer the provider's usage fields; if unavailable, estimate from the actual input
and output text with `api_price.estimate_tokens` and set `token_source` to `estimated`. A
non-empty `token_source` requires both token fields. A failed request is still counted and gets
a `finish` event with `status: "failed"`. Do not write key values or request payloads. Do not
create per-run files.

Tool calls use a separate file, `.api-guardrail/daily/<local-date>.tools.jsonl`:

```json
{"ts":"2026-12-02T10:15:02.123Z","kind":"tool","event":"tool","tool":"fetch_orders","n":1}
```

Tool rows are never mixed into API totals; the dashboard sums them separately. The tool ledger
contains at most 100 rows from one guarded execution because tool call 101 is refused before
the row is written.

The API ledger contains at most 100 attempt start rows from one guarded execution because attempt
101 is refused before the ledger write. A truncated run is still partial; do not imply that all
requested work completed.

### 7.3 Python template

Use `scripts/api_call_counter.py` in the copy. For an ordinary per-call API, import
`record_api_call` and call it immediately before the shared outbound wrapper. For an
`llm_tokens` API, use the two-phase form:

```python
attempt_id = begin_api_call("llm::chat_completion", source="src/llm.py:18")
try:
    response = client.chat.completions.create(...)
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

`begin_api_call` writes the counted `start` event before the request;
`finish_api_call` attaches response-side usage or failure status to the same attempt. Prefer
provider usage, otherwise use `api_price.estimate_tokens` on the actual prompt and completion
text and set `token_source="estimated"`. Token fields are per attempt; a batch start with
`n > 1` totals `n × tokens`. The module also enforces the hard ceiling: the 101st reservation
writes a diagnostic to stderr and terminates the process with `CALL_BUDGET_EXIT_CODE` (101)
via `os._exit`, so a caught exception cannot continue. It exposes `MAX_CALLS_PER_EXECUTION`,
`CALL_BUDGET_EXIT_CODE`, `execution_call_count`, `remaining_call_budget`, `read_day`,
`read_usage`, and `total_calls` for reconciliation, and honors
`API_GUARDRAIL_SELF_TEST=1` for isolated mock tests. Never import the counter from the
original source tree; copy it into the retained copy.

For an agent tool loop, copy `tool_call_counter.py` into the retained copy and wrap the
dispatcher:

```python
from tool_call_counter import record_tool_call

def dispatch_tool(name, arguments):
    record_tool_call(name, source="src/agent.py:62")   # before the tool executes
    return TOOLS[name](**arguments)
```

It exposes `MAX_TOOL_CALLS_PER_EXECUTION` (100), `TOOL_BUDGET_EXIT_CODE` (102),
`execution_tool_call_count`, `remaining_tool_budget`, `read_tool_day`, and
`total_tool_calls`; it writes only the separate tool ledger.

### 7.4 Node.js template

Use `scripts/api_call_counter.mjs` in the copy. For an ordinary per-call API, import
`recordApiCall` and call it immediately before the outbound request. For an `llm_tokens` API,
use the two-phase form:

```js
const attemptId = beginApiCall("llm::chat_completion", { source: "src/llm.ts:18" });
try {
  const response = await client.chat.completions.create({ ... });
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
```

`beginApiCall` writes the counted `start` event before the request;
`finishApiCall` attaches response-side usage or failure status to the same attempt. It enforces
the same `MAX_CALLS_PER_EXECUTION = 100` ceiling and calls
`process.exit(CALL_BUDGET_EXIT_CODE)` before attempt 101. It exports
`MAX_CALLS_PER_EXECUTION`, `CALL_BUDGET_EXIT_CODE`, `executionCallCount`,
`remainingCallBudget`, `readDay`, `readUsage`, and `totalCalls` with the same ledger semantics.

For an agent tool loop, copy `tool_call_counter.mjs` into the retained copy and wrap the
dispatcher:

```js
import { recordToolCall } from "./tool_call_counter.mjs";

async function dispatchTool(name, args) {
  recordToolCall(name, 1, undefined, "src/agent.ts:62");   // before the tool executes
  return TOOLS[name].execute(args);
}
```

It enforces `MAX_TOOL_CALLS_PER_EXECUTION = 100` and calls
`process.exit(TOOL_BUDGET_EXIT_CODE)` (102) before tool call 101, and exports
`executionToolCallCount`, `remainingToolBudget`, `readToolDay`, and `totalToolCalls`.

### 7.5 HTTP fallback

If the copy cannot append to the local file (for example, a sandboxed runtime), the running
dashboard accepts an HTTP record. The exact request and all runnable examples are in
`scripts/README.md` and `scripts/`.

The file is the primary method; the HTTP endpoint is available when the dashboard is running.
Never count the dashboard request itself. HTTP accounting alone does not enforce the
in-process 100-call ceiling and cannot attach response-side LLM usage: if the program uses this
fallback, it must still import a local counter/guard that stops before attempt 101, and
token-priced calls must use the local two-phase counter. If no local guard can run, stop
instead of starting a paid execution. Tool calls have no HTTP fallback: the instrumented copy
must import `tool_call_counter.py` / `.mjs` so the 100-tool-call ceiling and the separate tool
ledger stay local.

If the project cannot be copied or instrumented safely, stop and tell the user that actual
counts are not available. Do not present estimates as actuals.

## 8. Phase 6 — Run, force the dashboard open, then report

The dashboard is a mandatory post-run gate, not an optional URL. Start it before the approved
program only when live monitoring or the HTTP fallback is needed. Before the run, update
`registry.run_focus` to the target the user approved (file/files/project). The execution order
is fixed: run the approved program once, force-open the dashboard, then report. In every case,
after every instrumented program exits — success, failure, hard stop, or truncation —
immediately run the force-open command from the project root:

```bash
python <skill-dir>/scripts/dashboard_template.py --root . --reuse
```

`--reuse` is non-blocking and must always return: it reuses the running dashboard for this
project, or starts a detached background process, waits for the local health endpoint, opens
the browser when needed, prints the URL and log path, and exits 0. Never run the dashboard
without `--reuse` in a guarded workflow and never keep it in a foreground terminal — a command
that stays "running" indefinitely is a workflow bug, not a dashboard requirement. If the
command has not returned within a few seconds, stop waiting and read the printed log; use
`--stop` to terminate a dashboard that is no longer needed.

The real dashboard uses port `8787` and the self-test dashboard uses `8788`. The actual port is
recorded in `.api-guardrail/temp/dashboard.json` for the real dashboard and
`dashboard-self-test.json` for the self-test dashboard; the port is reused after the process is
closed, so a restart comes back on the same port whenever it is free. The page refreshes itself
every 3 seconds; when `--reuse` sees a connected page it does not open another tab. If the user
closed the page, the next `--reuse` opens it again on the same port. The force-open gate means
the page must be open and current; a connected page counts, and a closed page is reopened. On Windows the server does not
enable `SO_REUSEADDR`, so a second process cannot silently bind the same port and shadow the
running dashboard.

Do **not** use `--no-open` for a real guarded run, do not merely give the user a URL, and do
not skip this because a dashboard was opened earlier. If the browser cannot be launched, open
the printed URL with the host browser and say so; if the dashboard itself cannot start, report
the failure and do not claim the user saw a panel. On Windows the detached server runs under
`pythonw.exe` with `CREATE_NO_WINDOW` and a hidden startup window, so no console window appears.
On macOS and Linux the child uses `start_new_session=True` with stdin/stdout/stderr redirected,
so no terminal window is created and closing the parent shell does not stop it. In both cases
the command returns as soon as the health check passes.

The dashboard serves the EPAM dark/cyan glass UI and reads the project record and selected
day's ledgers. It has **two separate tabs** and they must stay separate:

- **API calls** — one row per API **source** (`file:line`), built from registry
  `core_logic` + `additional_call_sites`, confirmed scan candidates, and the `source` label on
  ledger rows. Each row carries its own calls/tokens/cost when attributed, plus the type's
  price, key/environment, and risk. A tool loop is never nested under an API row and there is
  no cross-link carrying tool-call text into this tab.
- **LLM tool calls** — one card per risk point: the model call with `tools`, the tool names
  (paid / unknown marked), the loop limit, risk, and recommendation. No API counts, tokens, or
  cost appear here; tool calls are never added to API-call totals.

The **run focus** bar states what the user asked to run (from `registry.run_focus`). Sources in
that file/target are highlighted and listed first; every other file follows. With
`scope: "project"` the bar says the whole project and every source is shown in risk order. If
no focus is recorded, the bar says so — the agent must not leave it empty for a targeted run.
The tool tab exists only when the scan found a risk point/loop, the runtime monitor recorded
tool calls, or the registry's `agent_tool_calls` holds a finding you recorded after manual
exploration. It labels manual findings as "manual code review" so the user can tell scanner
evidence from your own reading. The **Recorded day** control lists days that contain recorded
API calls or tool calls in this project, defaults to the latest recorded day, and shows that
day's records when selected. The API table **always stays a table**, one row per source, at
every viewport width and browser zoom level — it never collapses into stacked cards. The
tablewrapper scrolls horizontally inside the panel when the available width is smaller than the
table, so the page itself never overflows horizontally. Columns use fixed widths and wrapped
text; no field may be squeezed or overlapped. The coding agent may adapt the presentation for a
project, but must keep daily aggregation, recorded-day filtering, the always-table per-source
API layout, the separate tool-risk view, run-focus ordering, browser force-open behavior, and
registry fields.

Run the program once, within the confirmed scope. Do not retry a paid run after a failure
without a new estimate and confirmation.

For the accepted production one-call path, after the single successful production call, save
the sanitized response with `mock_fixture.py save` (atomic/fallback) and record
`verification_call_completed_at`, `mock_fixture`, and `mock_fixture_status` in
`production_decision`. A save failure keeps the call recorded and is retried from the captured
payload; it never triggers another production call. Then switch development and tests to the
local mock/replay path with `API_GUARDRAIL_SELF_TEST=1`, and report that production will not be
called again for this task. For a recorded production override,
repeat the override line and the 100-call cap in the report.

After the force-open gate finishes, read the dashboard state and report the **daily cumulative**
table:

| API type | Risk | Calls today | Unit price | Estimated cost today |
|---|---|---:|---|---:|
| `vendor::order_detail` | HIGH | 1,498 | `0.12 CNY / call` | `179.76 CNY` |

For an `llm_tokens` type, report prompt tokens, completion tokens, whether the counts are
`actual` or `estimated`, and the token-derived cost. If token usage is missing, show the cost as
`Unknown` and do not fall back to a per-call price.

State the date and make clear that these are **daily totals**, not totals for one run. If a
price is missing, show `Unknown` in the price/cost fields; never show `$0` and never hide the
fields. The dashboard always shows call counts, unit price, and estimated cost, and keeps
price/cost as `Unknown` until a price is added; a supplied price is displayed in the user's own
unit (`CNY`, `USD`, etc.). The dashboard rereads the registry and daily ledger on refresh, so a
price added after the run updates the cost without rerunning the program. It also displays the
last scan time, scan status, and candidate count, and warns when watched source files are newer
than the last scan or when the last scan was partial. If the dashboard shows a stale scan or
stale risk warning, do not treat the estimate as current; rerun the incremental scan, refresh
risk evidence, and refresh the dashboard. Give the dashboard URL and say that it remains
available for today's later executions.

If the process stopped with exit code `101` and the stderr message
`API-GUARDRAIL HARD STOP`, report the execution as **truncated at the 100-call ceiling**. State
the original parameter-derived estimate, the 100 calls that executed, the calls that were
refused, and the unchanged fixed ceiling. Do not retry the remaining calls in a fresh process
without a new estimate and explicit confirmation; splitting across executions is the only way
to continue, and each execution is capped independently.

For an agent run, also report the day's tool calls from the dashboard's separate tool ledger:

| Tool | Calls today |
|---|---:|
| `fetch_orders` | 42 |

For every tool loop, also report the recorded billing answer. This is the evidence that the
question was actually asked:

| Tool loop | Tool | Backing API | Billing answer | API type | Price status |
|---|---|---|---|---|---|
| `src/agent.py:13` | `fetch_orders` | `src/tools.py:4` | paid (asked) | `vendor::order_detail` | unknown (asked) |
| `src/agent.py:13` | `lookup_cache` | `src/cache.py:9` | free (asked) | — | not applicable |

If the dashboard shows `tool_billing_gaps > 0`, the run is not compliant: name the unanswered
tool(s), say the billing question was not recorded, and do not describe the run as clean.

State that tool calls are **not** added to the API-call totals, that the tool hard stop is 100
calls per process (exit `102`), and whether it fired. If it fired
(`API-GUARDRAIL TOOL HARD STOP`), report the run as **truncated at the tool-call ceiling**, name
the tool and loop, and do not retry without a new bound, estimate, and confirmation.

### 8.1 Post-run dashboard browser gate — mandatory after every execution

After the instrumented program exits, regardless of its exit code, run the force-open command
from the previous section before writing the report or updating project memory:

1. Run `python <skill-dir>/scripts/dashboard_template.py --root . --reuse` and wait for the
   command to return. It starts the server detached (or reuses one), opens the browser, and
   exits; it must not stay in the foreground.
2. Confirm that a browser window/tab is open on the local dashboard (a connected page counts;
   it refreshes itself every 3 seconds), that the selected day shows the executed source file
   first (the run focus), and that any LLM tool-call risk appears only in the **LLM tool calls**
   tab. If the user closed the page, `--reuse` opens it again.
3. If the process was launched with `--no-open` by mistake, run the force-open command again
   without it; a URL in text is not a substitute for the browser panel.
4. If no browser can open, use the host agent's browser capability to open the printed local
   URL, and state that the external browser launch failed. If the dashboard server cannot
   start, report the failure explicitly; never claim the panel was shown.

### 8.2 Close-out: refresh the project agent memory document — mandatory

This is part of every run that touched an API, not an optional follow-up. Before you end the
task, update the marked `api-call-guardrail` block in the **current project's agent memory
document** with the last enforced date, the project path, the parameter-derived call estimate,
the fixed 100-call ceiling, the exit code if the hard stop fired, the API types involved, the
production recommendation decision (accepted or explicitly declined), the post-run dashboard
browser gate result, the agent tool-loop scan result (bounded loops, unbounded count,
paid-without-limit count), the tool-call totals and whether exit `102` fired, the tool-billing
answers (`tool_billing_checks`: every tool, paid/free/unknown, mapped API type, price status,
and whether any gap remains), and the daily total you just reported. Use the target-selection order from
the top of this skill:
existing `AGENTS.md`, then the host agent's existing project instruction file, otherwise
create `AGENTS.md`. Keep the standing procedure in the block; do not replace unrelated project
instructions. If the write fails, tell the user exactly which project memory path failed and do
not claim the run is complete. Never fall back to `/memories/`, `~/.copilot/`, `~/.claude/`, or
any other user-level/global memory. Never put a secret value, credential, request payload, or
response body in project memory.

## 9. Python and TypeScript/JavaScript discovery notes

### Python

- Read `requirements*.txt`, `pyproject.toml`, `poetry.lock`, `Pipfile`, `uv.lock`, and
  `setup.cfg` to identify HTTP clients, SDKs, retry libraries, and task queues.
- Trace `os.getenv`, `os.environ`, `pydantic` settings, `django` settings, and `dotenv` values
  into client constructors and request functions.
- Inspect `requests.Session`, `httpx.Client`, `aiohttp.ClientSession`, `urllib`, and SDK
  clients. A `Session` or `Client` instance is usually the shared transport behind many call
  sites.
- Follow decorators and frameworks: FastAPI/Flask/Django routes, Celery/Arq/RQ tasks, CLI
  entrypoints, Airflow jobs, and notebook cells can all start the same call.
- Use `ast` for calls, aliases, decorators, assignments, and caller edges; use regex for
  strings, URLs, env names, and retry/pagination settings that an AST may not classify.
- Watch for wrappers that take a client as a parameter; the same outbound line may serve
  several entrypoints with different multipliers.
- Follow agent tool loops: `@tool` / `@function_tool` / `@agent.tool`, `tools=[...]`,
  `bind_tools`, `AgentExecutor`, `create_react_agent`, `ToolNode`, `Runner.run`,
  `ReActAgent`, `CodeAgent`, `ai.generate`, and `client.chat.completions.create` /
  `messages.create` / `responses.create`. Check the loop bound and the handler of every
  tool that can reach a paid API.

### TypeScript and JavaScript

- Read `package.json`, lockfiles, `tsconfig.json`, bundler config, and framework config to
  identify HTTP clients, SDKs, retry libraries, and workers.
- Trace `process.env`, `import.meta.env`, Next/Vite public variables, and config modules into
  `axios.create`, `fetch` wrappers, SDK constructors, and request functions.
- Inspect `fetch`, `axios`, `got`, `undici`, `ky`, `superagent`, `node:http`, GraphQL clients,
  and generated SDKs. A configured client instance (`baseURL`, default headers, retry
  adapter) is usually the shared transport.
- Follow framework boundaries: Next.js server actions/route handlers, Express/Fastify/Nest
  handlers, React Query/SWR hooks, background workers, cron jobs, and test fixtures.
- Use the TypeScript compiler API or the project's existing parser for aliases, imports,
  call expressions, template strings, and multi-line chains; use regex for env names, URLs,
  retry settings, and loop/fan-out signals.
- Follow agent tool loops: `tool({ execute })`, `createTool`, `bindTools`, `AgentExecutor`,
  `ToolNode`, `generateText` / `streamText` with `maxSteps` or
  `stopWhen: stepCountIs(N)`, `ToolLoopAgent`, `new Agent`, and
  `chat.completions.create` / `messages.create` / `responses.create`. Check the loop bound and
  whether each tool's `execute` calls a paid API.
- Frontend and backend calls are different risks. A production key in browser-visible code is
  CRITICAL even if the call is user-triggered.

### Both stacks

- Exclude health checks, localhost, and monitoring traffic.
- If the source is only a bundle, minified file, binary, native extension, or remote service,
  say what cannot be inspected and ask the user; do not guess a count.
- Group by stable type; do not create one type per `file:line`.
- The agent reads the code for intent, not only for a regex match.

## 10. Failure handling

| Situation | Action |
|---|---|
| Developer asks to change paid-API code | Warn with `file:line` and duplicate-call risk, ask through the question tool, record the confirmation in `paid_api_edit_confirmations`, and edit only after explicit approval. |
| Existing paid-API logic is risky during a run | Run a capped modified copy under `.api-guardrail/temp/`; after the run, report the original `file:line` risk and recommend the real fix. |
| Project is not Python/TypeScript/JavaScript | Stop; explain the current scope; do not run a partial scan or imply full coverage. |
| A key cannot be classified | Treat it as production, show the row, ask again. |
| Price is unknown (first answer) | Record `unknown`, show `Unknown`, never block the run, and recommend that the user ask the project manager/owner for the real price. Never search for it. |
| A stored price exists or the user updates it | Read the registry; do not re-ask. Merge a user update with `price_book.py` and refresh the dashboard without rerunning. |
| Scanner does not recognize the framework or returns no findings | Manually explore entrypoints, agent construction, tool registry/dispatch, model client, SDK wrappers, and LSP references; record `found_by: ["manual"]` evidence. Do not claim the project is clean. |
| API type or core logic not found | Stop, name what is missing, ask the user. |
| Scan toolchain missing or setup fails | Stop; report the exact missing engine and the installer error. Do not run, and do not replace the scan with a regex-only guess. |
| Scan report is `partial` | Stop; inspect `.api-guardrail/scan/latest.json` errors, fix the engine/parse issue, and rerun the scan before estimating. |
| Project has both API calls and agent tool loops | Show API and tool-loop risk together, and apply both hard caps. Both channels run for every project, so there is nothing to classify or enable. |
| Real invocation parameters are unknown | Do not guess and do not run; ask for the argument, config, or row count needed to compute calls. |
| 100-call hard stop fires (exit 101) | Report the run as truncated at the ceiling; do not retry the remainder in the same approval, and never remove the guard. |
| User insists on more than 100 calls | Explain the fixed ceiling; split into separately reviewed executions or reduce the parameters. The cap is never raised. |
| Agent tool loop is unbounded and reaches a paid tool | Do not run the original. Add an explicit max steps/turns or tool-call bound in the capped `.api-guardrail/temp/` copy (after the paid-API edit gate), wrap the dispatcher with `tool_call_counter`, and report the original `file:line` and recommended fix. |
| Tool hard stop fires (exit 102) | Report the run as truncated at the 100-tool-call ceiling, name the tool and loop, and do not retry without a new bound, estimate, and confirmation. |
| Agent tool-loop scan is `partial` | Stop; inspect the `agent_tool_calls.errors` and Python parse failures, fix them, and rerun the scan before estimating. |
| A tool handler cannot be resolved (`paid_api: null`) | Treat it as paid until you inspect the handler; ask the user if it cannot be read. |
| User asks for policy-only mode | Run `install_mode.py apply --mode policy-only`, write only the marked block into an existing agent markdown file, and do not install scans/ledgers/dashboard/counters. |
| Production key found | Give the one-call-then-mock recommendation before discussing run counts; proceed only after acceptance or an explicit decline. |
| User accepts one-call-then-mock | Run exactly one production call, sanitize and store the response under `.api-guardrail/mocks/`, then use mock/replay with `API_GUARDRAIL_SELF_TEST=1`. |
| The production response cannot be safely sanitized | Do not store it; record the verification call as completed, stop, and ask the user. Never keep credentials or personal data in a fixture and never repeat the call to retry. |
| The sanitized fixture cannot be saved | Preflight first; if all destinations fail, keep the call recorded and the sanitized payload/temp file, stop, and retry the save. Never call production again to redo the fixture. |
| The single production call fails | Report the failure and the count; do not retry production without a new decision and confirmation. |
| User explicitly declines the production recommendation | Record the decline in the registry, run only the requested count, repeat the override and the 100-call cap in the report. |
| Changed files cannot be determined | Fall back to a full scan; say so in the report. Do not claim an incremental scan occurred. |
| Counter cannot write | Stop and report; do not claim the counts are complete. |
| Dashboard cannot start | Say so plainly; do not claim the user saw a panel. |
| Browser does not open after the run | Run the `--reuse` command again, then open the printed local URL with the host agent's browser; state that the OS browser launch failed. A URL in text alone is not acceptable. |
| A run fails after making calls | Run the post-run browser gate, report the failure and today's dashboard totals; do not silently retry. |
| Project agent memory cannot be written | Report the exact project path that failed; do not use global memory and do not claim completion. |
| A new API type appears | Add it to the registry and ask the key/price questions before the next run. |
| User asks to lower the guardrail | Explain the consequence; only the user can change policy. |

## 11. Checklist

- [ ] The install mode (full initialization or policy-only) was chosen through the question tool after download and before any setup, and recorded as `install_mode` in the marked project memory block.
- [ ] In policy-only mode, only the marked block was written to an existing agent markdown file; no `.api-guardrail/`, scan toolchain, scans, ledgers, dashboard, or runtime counters were created.
- [ ] The API-call channel and the agent tool-calling channel both ran in every scan (no project classification step, no channel skipped), both were reported including zeros, and manual exploration with `found_by: ["manual"]` was recorded when a scanner was ambiguous, unsupported, or empty.
- [ ] The agent tool-loop scan ran with the orchestrator; `agent_tool_calls.status` is `ok` and `summary.paid_call_without_limit_count` is 0, or the run was stopped and the copy was bounded.
- [ ] Every paid tool has an explicit max steps/turns/iterations or tool-call limit; retries, timeouts, and framework defaults were not accepted as the limit.
- [ ] The instrumented copy's central tool dispatcher calls `record_tool_call` / `recordToolCall`; the 101st tool call exits with code `102`; the separate `.api-guardrail/daily/<day>.tools.jsonl` ledger is written.
- [ ] The dashboard shows two separate views: API calls as one table row per source at every zoom level, and LLM tool calls as one card per risk point with no API counts nested underneath.
- [ ] Every tool in every LLM tool-call risk point has a recorded billing answer (`paid` / `free` / `unknown`) in `registry.tool_billing_checks`; paid/unknown tools map to an API type with a `price_discovery` answer; `tool_billing.py gaps` exits 0, the dashboard shows `tool_billing_gaps: 0`, and the report shows the per-tool billing table.
- [ ] A tool loop found by manual code review was written to the registry's `agent_tool_calls`, so the tool view opens and carries its risk; the report says the finding is manual.
- [ ] The post-run report names the original unbounded loop/tool risk and the recommended real fix; the tool hard stop (exit `102`) is reported if it fired.
- [ ] The standing guardrail procedure was written to the current project's agent memory document (`AGENTS.md` or the existing host project instruction file) before discovery; no user-global memory was written.
- [ ] The coding agent explicitly ran `setup_scan_tools.py --yes` and `--check` itself; it did not merely tell the user or rely on auto-install.
- [ ] Semgrep and the TypeScript parser were installed and checked; no mandatory engine is missing.
- [ ] A full scan ran at onboarding and wrote `.api-guardrail/scan/latest.json`.
- [ ] A fresh incremental scan of changed files ran immediately before the estimate; its status is `ok`.
- [ ] Python AST/regex, TypeScript/JavaScript AST/regex, and Semgrep call evidence was cross-validated; `found_by` and `verification` are correct.
- [ ] `last_scan_at`, `last_full_scan_at`, `last_pre_run_scan_at`, `scan.status`, and `changed_files` are current in the registry.
- [ ] Every production key received the one-call-then-mock recommendation before any run-count discussion; acceptance or explicit decline is recorded in `production_decision`.
- [ ] On acceptance, exactly one production call ran and its sanitized fixture is under `.api-guardrail/mocks/` (or the reported fallback); `verification_call_completed_at`, `mock_fixture`, and `mock_fixture_status` are recorded, and subsequent development/tests used mock/replay with `API_GUARDRAIL_SELF_TEST=1`.
- [ ] After verification is recorded, every later estimate uses 0 production calls and the mock fixture; a missing/unusable fixture stops the work instead of silently calling production again. A failed fixture save was retried from the captured payload, not by another production call.
- [ ] On explicit decline, the override is recorded in the registry and repeated in the report; silence was never treated as a decline.
- [ ] Keys found by name through `scripts/env_names.py` / `read_env_names` (or the scanner's names-only report); no `.env` value was opened, stored, or printed.
- [ ] Before any paid-API code replacement, a warning was shown and an explicit no-large-scale-duplicate-call confirmation was recorded in `paid_api_edit_confirmations`.
- [ ] Risky existing paid-API logic was run only from a capped `.api-guardrail/temp/` copy; after the run, the original `file:line` risk and recommended real fix were reported to the developer.
- [ ] Every paid API type has a core call location, risk, and key.
- [ ] Risk was revalidated against the current code; `risk_reviewed_at` and `risk_evidence` are current.
- [ ] Duplicate/unchanged-data and other wasteful-call findings are reviewed and recorded in `risk_reason`.
- [ ] The user answered test/production for each key (or it is marked production).
- [ ] Prices were asked once per API type at onboarding and stored in `.api-guardrail/registry.json` (`price` + `price_discovery` + `price_history`); they were not asked again before every run.
- [ ] A user-supplied price update was merged immediately (no rerun); a first `unknown` triggered the project manager/owner recommendation; no web or vendor price search was performed.
- [ ] `.api-guardrail/registry.json` contains the policy and is read at the start of later tasks.
- [ ] The pre-run estimate was derived from the actual invocation parameters, and the formula/multipliers were shown.
- [ ] The pre-run estimate table showed call counts, the **fixed 100-call ceiling**, and how many calls could execute and be refused; the user explicitly said **Run**.
- [ ] Missing prices were shown as `Unknown` and were not treated as a blocker.
- [ ] The counter was added only to a copy under `.api-guardrail/temp/`; the original source is unchanged.
- [ ] The retained copy has `INSTRUMENTATION.md` and is excluded from git.
- [ ] The retained copy enforces `MAX_CALLS_PER_EXECUTION = 100` and exits with code `101` before the 101st outbound attempt, even if the user approved more.
- [ ] The central counter records every outbound attempt in the daily ledger.
- [ ] LLM types are marked `llm_tokens`, use `begin_api_call`/`finish_api_call` (or Node equivalents) so response-side tokens attach to the counted start event, and use `llm_cost_from_tokens` or `llm_cost_from_text`—not `per_call_cost`.
- [ ] After the execution, `dashboard_template.py --root . --reuse` was run, the command returned (background server), and a browser page is open/refreshing (reopened if the user had closed it); `--no-open` was not used and a URL in text was not treated as sufficient.
- [ ] The dashboard shows one table row per API source at every zoom level and viewport width (the table wrapper scrolls instead of collapsing into cards), without horizontal page overflow, squeezed text, or overlapping fields.
- [ ] The post-run table uses actual daily counts.
- [ ] A price supplied later was merged into the registry; the dashboard recomputed the cost without a rerun.
- [ ] A run that hit the hard stop was reported as truncated/partial; the remaining calls were not silently retried.
- [ ] The project agent memory block was refreshed after the run with the date, project path, parameter-derived estimate, 100-call ceiling, production decision/override, post-run browser gate result, any exit code, scan times, daily total, the names-only env-reader rule, and the paid-API edit warning/confirmation rule.
- [ ] No secret value, fabricated price, per-run log, hidden scan bypass, raised/removed hard cap, or stale-risk/scan claim exists.

## 12. Final memory assertion — do not skip this

Every Python or TypeScript/JavaScript program run that involves an API call must leave the
guardrail process in the **current project's** agent memory document. At the end of this task,
verify the marked `api-call-guardrail` block is present and current in `AGENTS.md` or the host
agent's existing project instruction file. If it is missing, write it now; if it is stale,
refresh it now. The project registry alone is not enough, and a chat summary alone is not
enough. This memory write is part of the run, just like the confirmation gate, the daily ledger,
and the dashboard report. The block must also record the mandatory scan toolchain, the explicit
coding-agent setup result, the scan evidence sources, the cross-validation rule, the full-onboarding
scan, the incremental pre-run scan gate, the parameter-derived call estimate, and the
unconditional 100-call execution ceiling. At close-out, include the latest full/pre-run scan
times, the scan status, the production recommendation decision and any recorded override,
whether the post-run dashboard browser gate opened, whether the hard stop fired (exit code
`101`), and the daily total. If the project memory target is unavailable, say so plainly and
stop; never fall back to user-global memory and never silently skip this requirement.

The close-out must also re-assert the six strengthened standing rules:

- **Install mode is chosen, not assumed.** The block records `install_mode: full` or
  `install_mode: policy-only`. Policy-only has no `.api-guardrail/`, scan toolchain, ledger,
  dashboard, or runtime counters; it is a written project policy only.
- **Both channels always run.** Every scan covers billable API calls **and** AI-agent tool
  calling; there is no project classification step and no channel is skipped or disabled.
  Both results are reported, including an empty channel. Manual exploration with
  `found_by: ["manual"]` evidence is recorded when a scanner was ambiguous, unsupported, or
  empty. A scanner miss is never proof of absence.
- **Agent tool loops are bounded.** Every paid tool has an explicit max steps/turns or
  tool-call limit; the tool-loop scan reports zero paid calls without a limit; the instrumented
  copy uses `tool_call_counter` with a 100-tool-call ceiling and exit code `102`.
- **The price book is user-supplied and asked once.** The registry stores the user's price
  (`price` + `price_discovery` + `price_history`); the agent never asks again before every run,
  updates only from user-supplied information, never searches for a price, and recommends the
  project manager/owner on the first `unknown`.
- **Env files are names-only.** The only approved reader is `scripts/env_names.py` /
  `read_env_names`; it returns variable names, file paths, and line numbers, never values. The
  agent must never open, print, or paste `.env` contents.
- **Paid-API code changes are gated.** Before replacing paid-API logic in project files, the
  agent warns the developer and asks through the question tool whether the revised logic can
  cause large-scale worthless duplicate calls; it edits only after explicit confirmation and
  records the decision in `paid_api_edit_confirmations`. Risky existing logic runs only from a
  capped `.api-guardrail/temp/` copy, and after the run the agent reports the original
  `file:line` risk and recommends the real fix.
