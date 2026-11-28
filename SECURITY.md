# Security

What this skill touches, why it touches it, and what it never does. Written so a reviewer —
human or automated — can check each claim against the code.

## What it changes, and with whose permission

| Action | Where | Consent |
|---|---|---|
| Appends one rule block to your agent's instruction file | `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md` or a rule file **inside your repository** | asked first, once; append-only; described in `SKILL.md` §"Remember this" |
| Creates `.api-guardrail/` and `logs/paid_api_runs/` | your project | part of running the tool you asked for |
| Seeds daily allowances and writes approvals | `.api-guardrail/` in your project | the approval is shown to you before it exists |
| Patches `urllib3` / `httpx` / `aiohttp` **inside your own process** | started by the two lines you added at your entrypoint | your edit, your process, nothing global |
| Opens a dashboard | `http://127.0.0.1:<port>` | local only; disable with `--no-open` |
| Runs a command | `guardrail.py run -- <your command>` | that is the whole purpose of the tool |

Configuration **outside** the project — `~/.claude/CLAUDE.md`, a user-scoped memory entry — is
written only when the user asks for it by name.

A `sitecustomize.py` hook is never installed automatically. `SKILL.md` requires the agent to
propose it, state its blast radius, and get explicit agreement first.

## What it never does

- **No telemetry, no analytics, no phone-home.** This skill sends nothing anywhere.
- **No network calls of its own** beyond `127.0.0.1`. The only outbound traffic is what your
  program already sends, plus an optional pricing-page lookup you explicitly asked for.
- **Never prints, logs, or copies a secret.** The scanner reports key *names* and locations
  (`declared at .env:2, read at src/client.py:6`), never values.
- **No `curl | bash`, no remote scripts, no post-install hooks.** The three scripts are
  standard-library Python; you can read every line of them.
- **No hidden state.** Approvals, the daily ledger and the run log are plain JSON/JSONL inside
  your project.
- **Never relaxes its own brakes.** It does not raise a ceiling, raise a daily cap, delete the
  ledger, or clear a paid cache to make a run pass.

## The one thing that looks alarming

The instruction block the agent offers to append is a persistent rule, and persistent rules are
what malicious skills use. The difference:

- it is **offered**, with the exact text and the exact file, and only written after you agree;
- it lands **inside your repository** by default, where it is a reviewable diff that travels
  with the code;
- it is **append-only** — one block, no other setting touched;
- it **adds** cost discipline; it never disables a safeguard, asks for credentials, or grants
  itself new tools;
- deleting the block removes the behaviour entirely.

## Dependencies

- Runtime interception uses [`recost`](https://pypi.org/project/recost/), a PyPI package, in
  **local file mode**: it writes NDJSON windows under `~/.recost/local-telemetry/` (or
  `$RECOST_LOCAL_DIR`) and uploads nothing. It is only active inside a process that called
  `guardrail_runtime.start()`.
- Everything else is the Python standard library.

## Reading the code

| File | What to look at |
|---|---|
| `skills/api-call-guardrail/scripts/guardrail.py` | CLI, static scanner, estimator, approval gate |
| `skills/api-call-guardrail/scripts/guardrail_runtime.py` | the in-process brakes — the only file that patches HTTP clients |
| `skills/api-call-guardrail/scripts/guardrail_dashboard.py` | the local HTTP server, bound to `127.0.0.1` |

## Reporting a problem

Open an issue at <https://github.com/Chase-Yi/api-cost-guardrail/issues>. Please do not include
live API keys in a report.
