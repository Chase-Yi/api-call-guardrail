# Security

What this skill touches, why it touches it, and what it never does. Written so a reviewer —
human or automated — can check each claim against the code.

## What it changes, and with whose permission

| Action | Where | Consent |
|---|---|---|
| Creates one folder, `.api-guardrail/` (and nothing else in your project) | your project | part of running the tool you asked for |
| Seeds daily allowances and writes approvals | `.api-guardrail/` in your project | the approval is shown to you before it exists |
| Patches `urllib3` / `httpx` / `aiohttp` **inside your own process** | started by the two lines you added at your entrypoint | your edit, your process, nothing global |
| Opens a dashboard | `http://127.0.0.1:<port>` | local only; disable with `--no-open` |
| Runs a command | `guardrail.py run -- <your command>` | that is the whole purpose of the tool |

## What it never writes

- **Nothing outside `.api-guardrail/` in your project.** A program that cannot be edited is
  wrapped by an explicit launcher script inside that folder
  (`python .api-guardrail/boot.py <entrypoint>`), which affects exactly one command line.
- **No host or agent environment changes.** The skill does not modify files or settings
  outside the project, and does not install or fetch remote content during a task.
- **No CI or ignore-file edits** unless you asked for that specific change.

## What it never does

- **No telemetry, no analytics, no phone-home.** This skill sends nothing anywhere.
- **No network calls of its own** beyond `127.0.0.1`. The only outbound traffic is what your
  program already sends; the skill does not browse or fetch external content.
- **Never prints, logs, or copies a secret.** The scanner reports key *names* and locations
  (`declared at .env:2, read at src/client.py:6`), never values.
- **No `curl | bash`, no remote scripts, no install-time code.** The three scripts are
  standard-library Python and the Node runtime is dependency-free JavaScript; you can read
  every line of them.
- **No hidden state.** Approvals, the daily ledger and the run log are plain JSON/JSONL inside
  your project.
- **Never relaxes its own brakes.** It does not raise a ceiling, raise a daily cap, delete the
  ledger, or clear a paid cache to make a run pass.

## Side-effect boundary

The skill is deliberately boring about side effects:

- everything it writes stays **inside one folder in your project** (`.api-guardrail/`), where
  it is a reviewable diff that travels with the code;
- it **adds** cost discipline; it never disables a safeguard, asks for credentials, or grants
  itself new tools;
- deleting `.api-guardrail/` and the two entrypoint lines removes the behaviour entirely.

## Dependencies

- Runtime interception uses [`recost`](https://pypi.org/project/recost/) (Python) or
  `@recost-dev/node` (Node), both in **local file mode**: they write NDJSON windows under
  `~/.recost/local-telemetry/` (or `$RECOST_LOCAL_DIR`) and upload nothing. They are only
  active inside a process that started the guardrail runtime.
- The Node brake, `assets/node/guardrail.cjs`, has no dependencies of its own; it uses only
  `node:fs` and `node:path`.
- Everything else is the Python standard library.

## Reading the code

| File | What to look at |
|---|---|
| `skills/api-call-guardrail/scripts/guardrail.py` | CLI, static scanner, estimator, approval gate |
| `skills/api-call-guardrail/scripts/guardrail_runtime.py` | the Python brakes — patches the HTTP clients inside the process |
| `skills/api-call-guardrail/assets/node/guardrail.cjs` | the Node brakes — patches `fetch`/`http`/`https`, same limits and files |
| `skills/api-call-guardrail/scripts/guardrail_dashboard.py` | the local HTTP server, bound to `127.0.0.1` |

## Reporting a problem

Open an issue at <https://github.com/Chase-Yi/api-cost-guardrail/issues>. Please do not include
live API keys in a report.
