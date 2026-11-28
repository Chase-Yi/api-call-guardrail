# api-cost-guardrail

<a href="https://skills.sh/Chase-Yi/api-cost-guardrail/api-cost-guardrail"><img alt="skills.sh" src="https://img.shields.io/badge/skills.sh-api--cost--guardrail-3c1f76"></a>

<!--
Why a shields badge and not the official one: https://skills.sh/b/chase-yi/api-cost-guardrail
renders "resource not found" until the skill has at least one recorded install. Once the
install count registers, swap the line above for:

<a href="https://skills.sh/chase-yi/api-cost-guardrail/api-cost-guardrail"><img alt="skills.sh" src="https://skills.sh/b/chase-yi/api-cost-guardrail" height="28"></a>
-->

**A skill that teaches a coding agent to prove what a program will cost before it runs — and what it actually cost afterwards.**

Built on **three discovery methods that check each other** — a per-line regex scan, a syntax-tree scan for **both** stacks (Python's `ast`, and a structural parser for TypeScript/JavaScript), and the coding agent's own reading of your code — plus the [`recost`](https://pypi.org/project/recost/) and `@recost-dev/node` SDKs for runtime evidence, wrapped in a two-level spend brake, a parameter-free approval flow, and a local dashboard that opens after every run.

## Which projects this is for

Two stacks, and only these two:

| Stack | What you actually get |
|---|---|
| **Python 3.9+** | The whole thing. Regex scan + syntax-tree scan, in-process brakes on `requests` / `urllib3` / `httpx` / `aiohttp`, approvals, daily allowance, dashboard, and `.env` → call-site provenance. |
| **TypeScript / JavaScript on Node.js 18+** | Regex scan **and syntax-tree scan** (client aliases, multi-line calls, real loop nesting, `process.env` → call site), price / estimate / approval, the same dashboard from `@recost-dev/node` telemetry, and the in-process brake in `assets/node/`. |

If your project is not one of these, this skill is not the right tool for it — the scanner is
built for these two stacks, and we neither claim nor test anything else.

**A mixed repository is still one project.** Frontend TypeScript/JavaScript plus a Python
backend gets one inventory — the scanner reads both — one price plan, one approval and one
dashboard. The agent states which side owns the paid call (`python`, `ts/js`, or `both`), wires
that entrypoint (or both), and prices a browser-side call even though a browser cannot be
instrumented. `guardrail.py check` then shows a runtime row for each side.

## What it teaches an agent

| # | Teach the agent to… | What that looks like in practice |
|---|---|---|
| 1 | **Refuse to re-run a paid loop on autopilot** | When your request means running a billable program again — fix and re-run, retry, "just once more" — the agent stops, loads this skill, and tells you what the repetition will cost before anything runs. It does not obey its way into a large bill. |
| 2 | **Watch every paid API call** | Every request is counted and priced. Each run ends with calls and cost per endpoint, and the day's total is tracked against a per-endpoint allowance. |
| 3 | **Spot dangerous code** | The agent scores every call site and names the ones that can multiply: nested loops, retry wrappers, and helpers that are themselves called from inside a loop. |
| 4 | **Show the numbers before spending** | The agent prints the estimated call count and cost, waits for a go-ahead, then runs under a hard ceiling and a daily allowance. |
| 5 | **Treat every API key as a risk** | For each key it finds, the agent asks: **test key or production key?** For a production key it warns you, recommends revoking and rotating it, and suggests a mock API for development and tests. |
| 6 | **Stop paying for the same data twice** | A call that re-fetches data which cannot have changed — a reference table, one detail record fished out per row — is named with its `file:line` and the cost of the repetition, plus the record-once-and-replay alternative for you to review. |

```mermaid
flowchart LR
    S["you ask for a run,<br/>or for another run"] --> G{"does that path<br/>reach a paid API?"}
    G -- no --> X["run it, nothing is billed"]
    G -- yes --> A["find the calls, three ways<br/>regex + syntax tree + reading the code"]
    A --> B["price one call<br/>your number, or the vendor page"]
    B --> C["estimate<br/>calls x price"]
    C --> D["show you the numbers<br/>you say go"]
    D --> E["run with limits<br/>ceiling + daily allowance"]
    E --> F["report actuals<br/>calls and cost per endpoint"]
```

## The problem it solves

A coding agent works in a loop: change the code, run it, read the output, change it again.
That is exactly what makes it useful — and it is also what makes a paid API expensive.

Every time the loop runs, the program pays again for every API call it makes. Four things
make the bill grow faster than anyone expects:

1. **The cost is never written down.** No estimate before the run, no counter during it, no
   total afterwards, so nothing can stop the loop.
2. **The test path is the production path.** The quickest way to check a change is to run the
   real code with the real credentials.
3. **One line of code can mean thousands of requests.** Nested loops, retries and pagination
   multiply the call count, and that product never appears in the diff.
4. **The multiplication often happens somewhere else.** A small, harmless-looking helper is
   called from inside three loops, so the line containing the HTTP call shows no loop at all.

A limit on a single run cannot fix this: twenty runs that each stay under the limit still add
up. This skill therefore enforces **two** brakes — a ceiling per run, and a daily allowance
per endpoint.

## Three ways to find a call, and none of them alone

Nothing here trusts a single source of truth. A paid call has to be found by the scanner
**twice** — the per-line regex and the syntax tree for its language — and then understood by
the agent; only the runtime can say it actually fired. The answers have to agree.

| Discovery method | What it contributes | Where it stops |
|---|---|---|
| **Regex scan** (`guardrail.py scan`) | every line that matches a known call shape — `requests`, `httpx`, `fetch`/`axios`, `curl` — with calls per file, indentation-based loop depth, config keys by proximity, and the credential list (names only) | blind to aliases, wrappers and anything the pattern does not spell out |
| **Syntax-tree scan** (`ast` for Python; a structural parser for TypeScript/JavaScript) | real structure: `self.session.get(...)` and `this.http.get(...)`, multi-line calls, true loop nesting and `.forEach`/`.map` callbacks, client aliases (`session = requests.Session()`, `const api = axios.create()`), helpers called from a loop, and **env → call-site provenance** (`BASE = os.getenv("VENDOR_BASE_URL")`, `const BASE = process.env.VENDOR_BASE_URL` → `f"{BASE}/v2/..."`, `` `${BASE}/v2/...` ``) | still code, not traffic; no type inference, no dynamic dispatch |
| **Coding-agent exploration** | intent: what a loop is a batch of, which fetch re-buys data that never changes, which branch is dead, what the numbers mean | no counts, no cost |
| **`recost` runtime interception** | the traffic itself: requests that actually left the process, per endpoint, per run, with errors and latency | sees traffic, not code; no line, no intent, no forecast |

Every call site in `.api-guardrail/inventory.json` records **which method saw it**
(`found_by: ["regex", "ast"]`), so the report can say how solid each row is. The agent is
instructed to cross-check them: an endpoint in telemetry with no call site in the inventory is
drift to chase; a call count the code cannot explain is a loop nobody has found yet. What
comes back is a row per call site — `file:line → endpoint → calls → cost` — not a total that
hides where the money went.

### The repetition worth catching first

The most expensive shape is not a nested loop. It is a correct-looking call that fetches data
which never changes — a country list, a product dictionary, one detail record per row — bought
again on every execution. The agent is told to name those sites with their `file:line`, put
the cost of the repetition beside them (`4,400 calls, $44 per run, 12 distinct payloads`), and
recommend the cheap version: keep exactly one real response on disk, replay it in development
and tests, and re-record only when the payload is supposed to change. It proposes; you decide.

## What the agent does, and what you do

The skill is written for the agent. You answer two questions and then read the result.

| The agent | You |
|---|---|
| Notices when your request is really "run it again", and says what the repetition costs before touching the code | Decides: mock, smaller scope, or run |
| Detects your stack, prints the one runtime-SDK install command, and runs it only after your yes | Says yes, or chooses count-only |
| Puts the program under the runtime, then verifies the brakes are actually wired | — |
| Scans the repository: which config keys reach which code, which call sites can multiply, which API keys exist | Reads the danger list; says test or production for each key |
| Names the call sites that buy the same payload over and over, with the line and the cost | Reviews them, and decides whether to switch that path to a recorded fixture |
| Works out the real cost of one API call — asks you, or looks it up on the vendor's pricing page | Gives a price, or tells it to look one up |
| Multiplies the call count and shows the estimate, the ceiling and the daily allowance | Says go, reduce scope, or cancel |
| Runs once under those limits, then opens the dashboard | Reads calls, cost and the delta |
| Tells you every API key that looks like production, and what to do about it | Decides |

You are never asked to choose a budget, a ceiling, a cap or an expiry — the agent derives
them and shows them. You are never asked to do arithmetic: the table already contains the
totals. The only thing you are expected to know is the price, which is the one fact the agent
cannot obtain on its own.

## Core capabilities

- **Three-method discovery.** A per-line regex scan lists every outbound call site with the
  loops and retry wrappers around it; a syntax-tree pass in each stack — Python's `ast` and a
  TypeScript/JavaScript structural parser — finds what a regex cannot (client aliases,
  multi-line calls, real loop nesting, `.env` / `process.env` → call-site provenance); and the
  agent reads the same code for intent — what the loop is a batch of, which fetch is repeated,
  which branch is dead. All three answers are cross-checked against the runtime before anything
  runs.
- **Personalisation without a fork.** A project can teach the scanner its own client shape
  (`scan.extra_call_patterns`), price its own hosts, or wrap an opaque client — all in its
  own config and code. A genuine change of shape goes into a **vendored** copy under
  `tools/api-cost-guardrail/`, never into the installed skill, and never at the cost of a
  brake. The protocol is in `references/07-personalisation.md`.
- **Config reverse-mapping.** `.env`, YAML, TOML, INI and properties keys are traced to the
  code that reads them, so a host that never appears in the source is still found. Secret
  values are never printed.
- **Danger scoring.** Each call site is rated by how many requests it can cause, including
  the case where the multiplication happens in the caller rather than at the call site.
- **Repeat-fetch detection.** A call that re-fetches data which cannot have changed is
  reported with its `file:line` and the cost of the repetition, plus the record-once-and-
  replay alternative to put in front of you.
- **Credential triage.** Every key-like setting is listed with where it is declared and read,
  so the agent can ask about each one and warn on production keys.
- **Price catalog with provenance.** Every price carries where it came from: your invoice, a
  vendor page with a date, or a rough built-in average that is clearly labelled as such.
- **Explicit estimation.** A named multiplier chain with a source on every factor, and
  low / expected / high bands. Nothing is a single opaque number. When no price can be
  found, the run continues in **count-only** mode: calls estimated and capped, cost shown
  as not tracked rather than as zero.
- **Approval bound to the plan.** Editing the plan or the prices voids the approval.
- **Two brakes.** A ceiling per run and a per-endpoint daily allowance, both checked before
  the request leaves the process, both shared across runs, both latched once crossed.
- **Local dashboard.** Calls, cost, errors and latency per endpoint, budget gauges and today's
  remaining allowance, in a dark liquid-glass UI (EPAM palette). Count-only runs show counts
  and hide every money field. Every endpoint row carries a **`code` button**: it opens the
  `file:line` and the surrounding lines of each call site behind that endpoint, so the traffic
  view and the code view are one click apart. It opens itself whenever the agent reports
  counts or cost — run, report, daily, log, status — runs windowless (no console flash), is
  reused across commands, and closes itself when you close the tab. Localhost only, offline,
  no external assets.
- **A run log you can audit.** Every run writes one line — the window it occupied, the calls
  and the cost of each endpoint inside that window — so "what did this program cost us, run
  by run" has an answer that does not depend on anyone's memory.
- **Reconciliation.** Every run ends with predicted versus actual, and a report you can keep.

## Is the limit real?

Yes, and the skill is built so you can check it rather than trust it:

- The limits live **inside the program**, installed by a two-line change at its entrypoint.
- The agent can run a self-check that answers one question — *will this program actually be
  limited?* — and it fails until every part is in place.
- The harness **refuses to start** a program that never references the runtime.
- If the program exits without ever starting the runtime, the run is marked **unprotected**
  and reported as a failure, not as a success.
- The program itself refuses to start when there is no approval, so bypassing the harness does
  not bypass the gate.

## Requirements

The gate itself is a standard-library Python 3.9+ program — copying this skill installs
nothing. The runtime interceptor is a separate package, and **the agent installs the right
one for your stack, with your permission, as part of its first-time setup in the repository**:

| Your stack | What it installs | The command it shows you first |
|---|---|---|
| **Python 3.9+** | [`recost`](https://pypi.org/project/recost/) into the project's own environment | `pip install recost` — or `uv add` / `poetry add` if that is what the repo uses |
| **TypeScript / JavaScript, Node 18+** | `@recost-dev/node` into the project's dependencies | `npm install @recost-dev/node` — or `pnpm add` / `yarn add` / `bun add`, whichever lockfile is present |

The agent never installs silently. It reads the stack from the manifest and the lockfile,
prints the exact command, and runs it only after you say yes — into the project's own
environment, never global, never as root, never `curl | bash`. If you decline, the protocol
continues **count-only** (calls counted and capped, cost not tracked) or with explicit
`guardrail.track()` calls, and on Python `guardrail.py check` keeps failing its `recost
installed` row so nobody mistakes the run for protected.

**Windows, macOS and Linux are supported equally.** The CLI is standard-library Python
3.9+ with `pathlib` paths throughout; the dashboard detaches with `DETACHED_PROCESS` on
Windows and `start_new_session` elsewhere; the Node brake uses only `node:fs` / `node:path`
and the same environment contract. Use `python3` instead of `python` on macOS/Linux when
that is the interpreter on `PATH`. Whichever OS you use, the skill creates exactly one
folder in your project — `.api-guardrail/` — and every plan, approval, ledger entry, run
artifact and dashboard state file lives inside it.

For a Node project the SDK is only telemetry; **the brake is the runtime this skill ships**.
Copy `assets/node/guardrail.cjs` (and `guardrail.mjs` for ESM) into the project — typically
`tools/api-cost-guardrail/` — and require it on the first line of every entrypoint that can
spend money. It enforces the same ceiling, the same daily ledger and the same `breach.json`
as the Python runtime, so one `guardrail.py run` protects either stack.

Python also needs an HTTP client recost can patch: `requests`/`urllib3`, `httpx` or `aiohttp`.
A call no interceptor can see is metered explicitly by the application.

## Design principles

1. **Fail closed on the money, never on the work.** A missing price is never `$0`: the agent
   switches to count-only mode, says so, asks you for a call ceiling, and reports calls only.
   A missing approval raises instead of proceeding. An unprotected run is reported as a
   failure.
2. **The estimate is an audit trail.** Every multiplier carries a source; every price carries
   provenance. A rough built-in average is labelled as one.
3. **Danger before cost.** "This line can run 40,000 times" changes a decision faster than
   "this line costs $540".
4. **Bind the money to the scope.** Editing the plan or the price catalog voids the approval.
5. **Stop before, not after.** Both brakes are checked before the request is sent, so a
   blocked call costs nothing.
6. **The agent cannot change the limits.** It derives and shows them; only you may raise one.
7. **Evidence, not vibes.** A run ends with per-endpoint calls and cost, not "it passed".
8. **Credentials come first.** A production key inside a development loop is how a test run
   becomes an invoice — and how a secret becomes public.
9. **Nothing is configured behind your back.** The skill writes exactly one folder inside
   your project — `.api-guardrail/` — and nothing else. It will not touch `AGENTS.md`, `CLAUDE.md`,
   `copilot-instructions.md`, Cursor rules, memory entries or startup hooks — the snippet in
   `assets/` is there for **you** to paste. Projects from older versions are migrated: the
   former `logs/paid_api_runs/` tree is merged into `.api-guardrail/runs/` and the empty
   `logs/` folder is removed. See `SECURITY.md`.

## What's inside

```
skills/api-call-guardrail/
    SKILL.md                 the instructions the agent follows, including the exact
                             commands it runs and the files it must never write
    references/              eight failure patterns, recost internals, discovery and
                             credential triage, estimation math, gate protocol,
                             dashboard spec, agent adapters, personalisation
    scripts/                 the command-line tool, the in-process runtime that holds
                             the brakes, and the local dashboard
    assets/                  config, pricing and plan templates, a price snapshot,
                             a snippet to paste into your agent's instructions, and
                             the Node runtime (`node/guardrail.cjs` + `.mjs`)
.claude-plugin/
    marketplace.json         the Claude Code plugin marketplace entry
SECURITY.md                  what the skill touches, with whose permission, and what it
                             never does
```

The repository is laid out as `skills/<name>/SKILL.md`. That is the layout the public skills
index (skills.sh) and the Claude Code plugin marketplace both scan, which is why the skill is
discoverable and installable without you copying files by hand.

## Install

**The short version: paste a prompt, and your agent installs it.**

Give the block below to any coding agent — Claude Code, GitHub Copilot in VS Code, Codex,
Cursor — and it does the whole installation itself:

> Install the skill `api-cost-guardrail` from `https://github.com/Chase-Yi/api-cost-guardrail`.
>
> Copy the folder `skills/api-call-guardrail/` from that repository into your skills directory:
> Claude Code `~/.claude/skills/`, GitHub Copilot `~/.copilot/skills/`, Codex / Cursor / other
> agents `~/.agents/skills/`. The result must be
> `<skills-dir>/api-cost-guardrail/SKILL.md`, with `references/`, `scripts/` and `assets/` next
> to it.
>
> Then read that `SKILL.md` from top to bottom and run its `check` command against this
> repository. Report which checks fail, and do not modify any instruction file, memory entry,
> or agent configuration — if you think one should change, tell me and let me decide.

Keep the folder intact. The scripts load `assets/` from the directory above themselves, so a
`SKILL.md` copied on its own is not an installation — the agent will notice and say so.

**Verify what you install.** Every route here copies files from a GitHub repository into your
agent's skills directory, so read `skills/api-call-guardrail/scripts/` once before you install.
There are three standard-library Python files and two dependency-free Node files, no build
step, no post-install hook and no network code beyond `127.0.0.1`. For byte-for-byte
reproducibility, clone the repository and check out a specific commit before copying.

### Other install routes

The skill's page on [skills.sh](https://skills.sh/Chase-Yi/api-cost-guardrail) lists the
current one-line install command for each agent, and the Claude Code marketplace entry is
`api-cost-guardrail` (repository `Chase-Yi/api-cost-guardrail`). Both copy the same folder;
the plain-git route below is the one you can verify line by line.

### If you would rather install it yourself

Clone the repository, then copy `skills/api-call-guardrail/` into the skills directory for
your agent. Nothing is executed and no dependency is installed by the copy.

### Where the folder goes

| Agent | Skills directory |
|---|---|
| GitHub Copilot (VS Code, CLI) | `~/.copilot/skills/` |
| Claude Code | `~/.claude/skills/` |
| Codex, Cursor, and other agents that read `AGENTS.md` | `~/.agents/skills/` |

For an agent that reads `AGENTS.md` but has no skills directory, point it at `SKILL.md` and
paste `assets/agents-snippet.md` into `AGENTS.md` yourself — the skill will not add it for
you, and will show you the text instead.

## What it does not do

The skill leaves your agent configuration alone: no `AGENTS.md`, no `CLAUDE.md`, no
`copilot-instructions.md`, no Cursor rules, no memory entry, no process-wide startup hook —
not on its own, and not after asking. Persistence is your edit, not the agent's.

It also does not stop a determined developer, it does not price asynchronous billing (per-record
storage, or output tokens beyond the p90 you assumed), and it cannot see traffic that bypasses
every patched symbol — `requests`/`urllib3`/`httpx`/`aiohttp` on Python, `fetch`/`http`/`https`
on Node — unless the application meters it explicitly. The static scan is heuristic: it finds
the shapes that matter, not every possible one. Both stacks get an in-process brake, but a Node
program that never requires `assets/node/guardrail.cjs` is not protected — `check` says so
rather than pretending.

It is a guardrail, not a guarantee.

## License

MIT — © 2026 Chase Chen
