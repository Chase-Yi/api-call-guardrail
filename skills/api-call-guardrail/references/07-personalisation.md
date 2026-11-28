# 07 — Personalising the guardrail for one project

The published skill is deliberately generic: it does not know your client wrapper, your
vendor's host names, what "one call" means in your contract, or which tenants have which
budget. A real repository needs all four. This document is the contract for adapting the
guardrail — **in the order that keeps the safety properties intact.**

## 1. The four layers

| Layer | What changes | Survives `skills update` | Review |
|---|---|---|---|
| **L0 — config** | `.api-guardrail/pricing.json` and `config.json`: `custom_rules`, `overrides`, `scan.extra_call_patterns`, `exclude_hosts`, `daily_limits` | yes | read the diff |
| **L1 — project adapter** | a small file **in your repository** that starts the runtime with your numbers, or wraps an opaque client with `guardrail.track()` | yes | code review |
| **L2 — vendored copy** | `tools/api-cost-guardrail/` — a copy of the skill's `scripts/` that the project owns and may patch | yes (it is yours) | full diff, §5 |
| **L3 — editing the installed skill** | `~/.claude/skills/…` or `.github/skills/…` | **no** | **never** |

**L3 is never allowed.** `npx skills update` overwrites the installed folder, the published
hash stops matching what the audit page describes, and the next reader inherits an
unreviewed change in a directory they believe is upstream. If a change is worth keeping,
it is worth vendoring.

Do L0 first. Most "the scanner missed our client" problems are one regex, and most "that
host is ours" problems are one exclusion.

## 2. L0 — teach it without writing code

**A client the scanner does not know.** `config.json`:

```json
"scan": {
  "extra_call_patterns": [
    {"regex": "\\bmyvendor\\.[a-z_]+\\(", "kind": "my-vendor"}
  ]
}
```

Each entry is `{regex, kind}`, applied per line, case-insensitively, exactly like the
built-in patterns. The inventory records how many were applied and which were rejected
(`scan_patterns`), so a typo is visible instead of silent. `scan --extra-pattern '<regex>'`
does the same for one run.

**A host the catalog does not know.** `price --add-custom host=… path=… provider=…
endpoint=… usd=…`, or a `custom_rules` entry. A host is priced once, and both the runtime
and the dashboard agree from then on.

**A host that is not billable** (your own gateway, a staging mirror): `config.exclude_hosts`
or `exclude_patterns`. Say so out loud — an excluded host is neither counted nor capped,
so excluding the wrong pattern makes spend invisible.

## 3. L1 — an adapter, not a fork

Most project-specific behaviour is one of these two, and both belong in **your** repo.

```python
# guardrail_boot.py — the entrypoint imports this instead of calling start() directly
import os
import guardrail_runtime as guardrail

TENANT_CEILINGS_USD = {"acme": 20.0, "globex": 8.0}
tenant = os.environ.get("TENANT", "default")

guardrail.start(max_usd=TENANT_CEILINGS_USD.get(tenant, 5.0), require_approval=True)
```

The runtime still applies the approval's own ceiling — `start(max_usd=…)` can only tighten
it, never replace the approved number, and the same daily ledger and dashboard apply.

```python
# opaque transports: gRPC, a CLI you shell out to, a queue worker
import guardrail_runtime as guardrail

def fetch_via_sdk(order_id):
    guardrail.track("vendor::order_detail", n=1)   # priced, capped, ledgered
    return sdk.get_order(order_id)                 # invisible to the interceptor
```

## 4. L2 — vendoring, when the shape itself must change

Some things genuinely are not configuration: the scanner's risk thresholds, a bespoke
report column, a different definition of "call". Then:

```bash
mkdir -p tools/api-cost-guardrail
cp -r <skills-dir>/api-cost-guardrail/scripts tools/api-cost-guardrail/
```

Record provenance next to it, `tools/api-cost-guardrail/LOCAL-CHANGES.md`:

```markdown
upstream: Chase-Yi/api-cost-guardrail @ 1.10.0 (commit 8ce26ea)
copied:   2026-11-28
why:      this project bills per record; the scanner must treat the SDK's batch call as N
```

From that moment the project's copy is the one that runs, and `skills update` can move the
upstream without touching it. When upstream changes, diff before merging — do not re-copy
over your patch.

## 5. Rules for a patch

Apply to every hunk of an L2 change:

1. **Smallest diff.** One reason per hunk. No reformatting alongside a behaviour change.
2. **Mark it.** Every edited line carries `# local: <project> — <why>`, so the next reader
   can find your changes with one grep.
3. **Keep the contract.** Same commands, same flags, same exit codes
   (`0` ok, `2` gate, `3` unpriced, `4` breach, `5` unprotected, `64` usage), same artifact
   keys (`approval.json`, `breach.json`, `actual.json`, the run-log line, `/api/state`).
4. **Never weaken a brake.** Not one of these is a valid local change:
   raising or removing a ceiling, skipping the approval, silencing unpriced endpoints,
   disabling the daily ledger, hiding cost in the panel, defaulting `max_usd` to `None`,
   making `run` accept an uninstrumented program silently.
5. **If the meaning of cost changes, say so.** A per-record price, a batch multiplier, a
   currency conversion — put it in the report and in `LOCAL-CHANGES.md`.
6. **Prove it still works**: `--version`, `check`, `scan`, `estimate`,
   `confirm --count-only --budget-calls 5`, then `run` a 1-call fixture under the approval.
7. **Hand the user a diff table** — file:line, what changed, why, and what it affects — and
   let them approve it before it is used on a paid path.

## 6. Recipes

| Symptom | Layer | Move |
|---|---|---|
| The scanner does not see our internal client | L0 | `scan.extra_call_patterns` with the client's call shape |
| Our SDK hides the URL (it builds it internally) | L0 + L1 | `custom_rules` for the host, `track()` at the boundary |
| One call bills for N records | L0 | price per record × `calls_per_unit`, and say the conversion in the plan |
| Every tenant needs its own ceiling | L1 | adapter passing `max_usd` per tenant |
| Tests must not touch the network | L0 + fixture | record once, replay (see `02-discovery-playbook.md` §4d) |
| The risk model is too noisy for this repo | L2 | change the scoring thresholds — and document that `CRITICAL` now means something different |
| The panel needs a project-specific column | L2 | edit the vendored dashboard; keep `/api/state` keys additive |

## 7. After any local change

- [ ] `guardrail.py --version` prints the version you think it prints
- [ ] `guardrail.py check` still exits 0 (or 5, with a reason you can name)
- [ ] a 1-call fixture still runs under the approval and lands in the dashboard
- [ ] `LOCAL-CHANGES.md` lists every hunk with its reason
- [ ] the user has seen the diff table and agreed
- [ ] no brake was weakened to make the change convenient
