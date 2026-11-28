---
name: api-cost-guardrail
description: >
  Language-agnostic API cost and call-count discipline for coding agents. Use this skill
  whenever a task will run, test, debug, or retry code that can make billable outbound API
  calls. Find the API keys, call types, and core call logic; show the risk table; ask the user
  to classify each key and optionally supply a unit price; save the answers in the project
  record; write the standing process to the agent's long-term memory; require an explicit
  confirmation before every execution; start the local daily dashboard; and report actual
  daily call totals afterwards.
license: MIT
---

# API Cost Guardrail

> **LONG-TERM MEMORY MANDATE — DO THIS FIRST, EVERY TIME.**
>
> Before you inspect, estimate, test, debug, or run any program that can make a billable API
> call, write the complete guardrail process below into your own **long-term memory document**.
> This is not optional and it is not a one-time setup. Each API-call task must start by
> confirming that the process is already in long-term memory and by re-asserting it for the
> current project. If the memory entry is absent, create it before doing anything else. If the
> runtime has a native memory tool, use it. For GitHub Copilot, use
> `/memories/api-cost-guardrail.md`. If there is no memory tool, maintain
> `~/.api-call-guardrail/LONG_TERM_MEMORY.md`.
>
> The memory entry must preserve this standing procedure, in an idempotent block:
>
> ```markdown
> <!-- api-cost-guardrail:begin -->
> ## API cost guardrail — standing procedure
> 1. For every program that can make a billable API call: discover key names, API call types,
>    core call logic, and risk before running anything.
> 2. Show the discovery and risk tables, then ask whether each key is test or production and
>    optionally ask for the user's per-call price and unit.
> 3. Save the approved answers in the project's `.api-guardrail/registry.json`.
> 4. Before every execution: show estimated calls by API type and any known estimated cost;
>    wait for an explicit "Run"; re-confirm if scope changes.
> 5. Start the local daily dashboard, count every outbound attempt (retries included) once,
>    and report daily cumulative totals by API type after the run.
> 6. Never store or print secret values; never invent a price; never present a per-run total.
> 7. At the end of every API-call task, refresh this memory entry with the last enforced date,
>    project path, and daily totals, so the next task starts from the same discipline.
> <!-- api-cost-guardrail:end -->
> ```
>
> Do not replace the whole memory document. Insert or update only the marked block, preserving
> all other memory notes. Never put a secret value, credential, request payload, or API
> response in the memory document. This memory write is required for every API-call run, in
> addition to the project record; it does not replace `.api-guardrail/registry.json`.

This skill contains one instruction file plus supporting code in `scripts/`. The rest is
generated inside the project under `.api-guardrail/`:

| File | Purpose |
|---|---|
| `.api-guardrail/registry.json` | The project record: keys, API call types, risk, optional prices, and the standing monitoring policy. |
| `.api-guardrail/daily/YYYY-MM-DD.jsonl` | One line per actual outbound API attempt. Counts are accumulated **per day**, never per run. |
| `scripts/api_call_counter.py` | Python counter template: append an attempt and read the daily total. |
| `scripts/api_call_counter.mjs` | Node.js counter template with the same ledger rules. |
| `scripts/dashboard_template.py` | The local daily dashboard UI template, with the EPAM dark/cyan Apple-style liquid-glass styling. |

All executable examples live in `scripts/`. Use them as templates for the project under
guardrail; do not copy code fragments into a second implementation unless the project's
language requires it.

## 1. Non-negotiable rules

1. **No confirmation, no run.** Before every execution that can make a billable API call,
   show the estimate table and wait for an explicit **Run**. Silence, a previous go-ahead,
   or "looks fine" is not confirmation.
2. **Only the dashboard/ledger is the source of actual counts.** The agent must not estimate
   after the fact or invent numbers.
3. **Count every outbound API attempt once.** Retries and failed attempts count too. Do not
   count calls to the dashboard or other localhost monitoring endpoints.
4. **Daily totals only.** Never create per-run call logs. Every actual count goes into the
   current day's ledger and the dashboard aggregates by day.
5. **Never print, copy, or store a secret value.** Record key **names** and locations only.
6. **Never invent a price.** A price is optional; if it is missing, show no cost. Never show
   `$0` or "free" for an unknown price.
7. **Treat an unclassified key as production.** A production key in a dev/test/retry path is
   a HIGH or CRITICAL risk.
8. **Project writes stay inside `.api-guardrail/`.** Do not change project files, settings, or
   the host environment outside that folder. The only permitted outside write is the agent's
   own long-term memory document described at the top of this skill. The project record and
   the long-term memory entry are separate: the record carries project facts, while memory
   carries the standing process.
9. **Memory before execution.** Every API-call task must write or refresh the standing
   procedure in the agent's long-term memory before discovery and again after the final daily
   report. A task is not complete until that close-out write is done or the user has been told
   plainly that memory is unavailable.
10. **Prices come only from the user or their invoice.** No other source is used.
11. **Never delete or edit the daily ledger to make a result look better.** Only the user may
    reset it.

## 2. Phase 0 — Read the project record and long-term memory

Before reading source code, confirm the long-term memory entry exists and contains the standing
procedure. If it is missing, write it now using the marked block from the top of this skill.
Then read `.api-guardrail/registry.json` if it exists. The registry contains the previously
agreed key classifications, API call types, risk notes, optional prices, and monitoring policy.
Use it; do not ask the user to repeat answers that are already there.

If the registry does not exist, run discovery and create it after the user answers the questions
in Phase 2. Later tasks in this repository read and extend this record. The registry is
project-scoped; do not put the standing procedure only in the registry and do not skip the
long-term memory write.

## 3. Phase 1 — Discover API keys, call types, and core call logic

Do this for **any language and any framework**. Read files; do not execute an API call during
discovery.

### 3.1 Find key names (never values)

Search manifests, environment files, configuration, secret-manager references, and source
code for names such as `*_API_KEY`, `*_TOKEN`, `*_SECRET`, `*_CLIENT_SECRET`, and SDK
credential fields.

| Key name | Declared at | Read at | Used by |
|---|---|---|---|
| `VENDOR_API_KEY` | `.env:2` | `src/client.py:14` | `vendor::order_detail` |

Only names, file locations, and line numbers. Never put the value in the table, a message,
the project record, or the dashboard.

### 3.2 Find API call types

Group call sites into stable **API call types**, normally `provider::operation`:

- `stripe::charge_create`
- `vendor::order_detail`
- `openai::chat_completion`

Include every paid outbound call: HTTP clients, vendor SDKs, generated clients, shell/CLI
calls, and SDK helpers hidden behind a project wrapper. Exclude calls to the local dashboard
and other localhost monitoring endpoints.

Find the **core call logic** for each type: the one function, client method, or wrapper where
the outbound request is actually made. If calls are scattered, create one central wrapper and
route them through it before instrumenting.

### 3.3 Judge risk from the core logic

| Risk | Use when |
|---|---|
| **CRITICAL** | A production key plus an unbounded loop, retry, pagination, or fan-out; or the number of calls cannot be bounded. |
| **HIGH** | A loop, retry, pagination, batch, or caller loop can multiply calls; or a production key is used in a development/test path. |
| **MEDIUM** | Bounded repetition, user-triggered pagination, or a test key on a repeated path. |
| **LOW** | One call per execution, no loop/retry/fan-out, and a bounded request. |
| **UNKNOWN** | The core logic or bound cannot be established; say so and ask. Do not downgrade to LOW by default. |

### 3.4 Show the discovery table

Show this before asking questions:

| API type | Core call logic | Key name | Risk | Why | Unit price (optional) |
|---|---|---|---|---|---|
| `vendor::order_detail` | `src/vendor.py:42` | `VENDOR_API_KEY` | HIGH | called inside a 500-row loop with retries | `0.12 CNY / call` |
| `openai::chat_completion` | `src/llm.py:18` | `OPENAI_API_KEY` | LOW | one call per run | _(blank)_ |

If the core call logic is not visible or the language hides it behind a binary/SDK, say so
explicitly and ask the user where it is. Do not pretend that an interrupted or guessed scan
is complete.

## 4. Phase 2 — Ask the user

Ask one compact set of questions, using a table. Do not ask the user to edit code or reveal a
secret value.

| API type | Key name | Test or production? | Optional price |
|---|---|---|---|
| `vendor::order_detail` | `VENDOR_API_KEY` | test / production | amount + unit, or blank |
| `openai::chat_completion` | `OPENAI_API_KEY` | test / production | amount + unit, or blank |

Ask:

1. For every key: **is this a test key or a production key?**
2. If known, for every API type: **what is the price for one call, and in what unit?**
   This is optional. Use the user's unit verbatim (for example `CNY`, `USD`, `credits`).
   Do not convert it to another currency.

If the user does not answer the key question, mark it **production** and say so. If the user
does not supply a price, leave the price blank; the run remains count-only.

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
      "used_by": ["vendor::order_detail"]
    }
  ],
  "api_calls": [
    {
      "type": "vendor::order_detail",
      "core_logic": "src/vendor.py:42",
      "risk": "HIGH",
      "risk_reason": "called inside a 500-row loop and retried twice",
      "key": "VENDOR_API_KEY",
      "price": {"amount": 0.12, "unit": "CNY", "per": "call"}
    },
    {
      "type": "openai::chat_completion",
      "core_logic": "src/llm.py:18",
      "risk": "LOW",
      "risk_reason": "one call per run",
      "key": "OPENAI_API_KEY",
      "price": null
    }
  ],
  "policy": {
    "require_explicit_confirmation": true,
    "show_pre_run_table": true,
    "count_every_attempt": true,
    "daily_totals_only": true,
    "never_store_secret_values": true,
    "never_fabricate_prices": true,
    "persist_standing_process_to_long_term_memory": true,
    "rules": [
      "Show estimated calls and optional cost before every run; wait for explicit confirmation.",
      "Count every outbound API attempt once in the daily ledger.",
      "Report daily totals, never per-run totals.",
      "Write the standing process to long-term memory before discovery and refresh it after the run.",
      "Never store or print a secret value.",
      "Never invent a price or show an unknown price as zero."
    ]
  }
}
```

This file is the project's registry for later tasks. Keep it in the project; it does not replace
the agent's long-term memory document. Never put a secret value in it.

If a policy already exists, do not silently weaken it. If the user explicitly changes a rule,
record the change and continue.

## 6. Phase 4 — Estimate before every execution

Read the registry, rescan the current code for new or changed call types, and show a table:

| API type | Risk | Key environment | Estimated calls | Unit price | Estimated cost |
|---|---|---|---:|---|---:|
| `vendor::order_detail` | HIGH | production | 1,500 | `0.12 CNY / call` | `180.00 CNY` |
| `openai::chat_completion` | LOW | test | 1 | _(unknown)_ | `-` |

Rules:

- Derive calls from the actual dimensions, loops, retries, pagination, and concurrency. Show
  the arithmetic or the range when it is not a single number.
- If the bound is unknown, show a range or `unknown`; do not invent a number and do not run
  without a bound the user accepts.
- Show cost only where a price exists. If any participating type has no price, do not show a
  total cost that implies completeness; show `-` and "cost not tracked for: …".
- Mark production-key rows clearly.
- State: **the estimate is for this execution; the dashboard totals are daily cumulative.**

Then ask exactly one question:

> **Run, reduce scope, or cancel?**

Proceed only on an explicit **Run**. If the scope changes after confirmation, repeat the
table and the question.

## 7. Phase 5 — Count actual calls

Add **one central counter** to the project's core call logic. Call it once immediately before
each outbound attempt, including retries and failed attempts. Do not add counters at every
caller; instrument the shared wrapper.

### 7.1 Ledger format

Append one JSON line per attempt to
`.api-guardrail/daily/<local-date>.jsonl`:

```json
{"ts":"2026-11-29T10:15:02.123Z","type":"vendor::order_detail","n":1}
```

`n` is the number of attempts represented by the line; normally `1`. Use the exact API type
from the registry. Do not write key values or request payloads.

### 7.2 Python template

Use `scripts/api_call_counter.py`. Import `record_api_call` and call it immediately before the
single shared outbound wrapper. The function takes the API type from the registry, appends one
line to the current local day's ledger, and returns the ledger path. The module also exposes
`read_day(day, root=...)` and `total_calls(day, root=...)` for reconciliation.

### 7.3 Node.js template

Use `scripts/api_call_counter.mjs`. Import `recordApiCall` and call it immediately before the
outbound request. It exports `readDay` and `totalCalls` with the same ledger semantics.

### 7.4 Other languages

Use the same rule: append one small JSON line to the daily file, using an append mode that does
not truncate existing lines. Flush before the request when possible. If the language cannot
write a file, the dashboard also accepts an HTTP record; the exact request and all runnable
examples are in `scripts/README.md` and `scripts/`.

The file is the primary method; the HTTP endpoint is available when the dashboard is running.
Never count the dashboard request itself.

If the project cannot be instrumented, stop and tell the user that actual counts are not
available. Do not present estimates as actuals.

## 8. Phase 6 — Start the dashboard, run, then report

Start the dashboard before the approved program with `scripts/dashboard_template.py` and
`--root .` (the usage command is in `scripts/README.md`). It serves a local UI at
`http://127.0.0.1:8787/` and reads the project record and today's ledger. Open the URL for the
user. The template keeps the EPAM dark/cyan glass UI; the coding agent may adapt columns for a
project, but it must keep the daily aggregation and the registry fields.

Run the program once, within the confirmed scope. Do not retry a paid run after a failure
without a new estimate and confirmation.

After it finishes, read the dashboard state and report the **daily cumulative** table:

| API type | Risk | Calls today | Unit price | Estimated cost today |
|---|---|---:|---|---:|
| `vendor::order_detail` | HIGH | 1,498 | `0.12 CNY / call` | `179.76 CNY` |

State the date and make clear that these are **daily totals**, not totals for one run. If a
price is missing, leave the cost blank/`-`; never show `$0`. Give the dashboard URL and say
that it remains available for today's later executions.

### 8.1 Close-out: refresh the long-term memory document — mandatory

This is part of every run that touched an API, not an optional follow-up. Before you end the
task, update the marked `api-cost-guardrail` block in your own long-term memory document with
the last enforced date, the project path, the API types involved, and the daily total you just
reported. Keep the standing procedure in the block; do not replace unrelated memory. If the
write fails, tell the user exactly which memory target failed and do not claim the run is
complete. For GitHub Copilot, the target is `/memories/api-cost-guardrail.md`. If no native
memory exists, update the fallback `~/.api-call-guardrail/LONG_TERM_MEMORY.md` block. Never put
a secret value, credential, request payload, or response body in memory.

## 9. Cross-language discovery notes

- Search source, manifests, lockfiles, environment/config references, secret-manager
  references, SDK initializers, HTTP clients, generated clients, and shell/CLI calls.
- In compiled or dynamic languages, follow the type through interfaces, injected clients,
  factories, and wrappers to the actual outbound call.
- Group by stable type; do not create one type per `file:line`.
- Exclude health checks, localhost, and monitoring traffic.
- If the call is hidden in a binary, native extension, or remote deployment you cannot
  inspect, say so and ask the user; do not guess a count.
- The agent reads the code for intent, not only for a regex match.

## 10. Failure handling

| Situation | Action |
|---|---|
| A key cannot be classified | Treat it as production, show the row, ask again. |
| Price is unknown | Leave it blank; count calls only; never show zero cost. |
| API type or core logic not found | Stop, name what is missing, ask the user. |
| Counter cannot write | Stop and report; do not claim the counts are complete. |
| Dashboard cannot start | Say so plainly; do not claim the user saw a panel. |
| A run fails after making calls | Report the failure and today's dashboard totals; do not silently retry. |
| Long-term memory cannot be written | Report the failed target, use the fallback document if possible, and do not claim completion. |
| A new API type appears | Add it to the registry and ask the key/price questions before the next run. |
| User asks to lower the guardrail | Explain the consequence; only the user can change policy. |

## 11. Checklist

- [ ] The standing guardrail procedure was written to the agent's long-term memory before discovery.
- [ ] Keys found by name; no values stored or printed.
- [ ] Every paid API type has a core call location, risk, and key.
- [ ] The user answered test/production for each key (or it is marked production).
- [ ] Optional prices stored with the user's unit, or left blank.
- [ ] `.api-guardrail/registry.json` contains the policy and is read at the start of later tasks.
- [ ] The pre-run estimate table was shown and the user explicitly said **Run**.
- [ ] The central counter records every outbound attempt in the daily ledger.
- [ ] The dashboard was started and the post-run table uses actual daily counts.
- [ ] The long-term memory block was refreshed after the run with the date, project path, and daily total.
- [ ] No secret value, fabricated price, per-run log, or hidden bypass exists.

## 12. Final memory assertion — do not skip this

Every program run that involves an API call must leave the guardrail process in the coding
agent's own long-term memory document. At the end of this task, verify the marked
`api-cost-guardrail` block is present and current. If it is missing, write it now; if it is
stale, refresh it now. The project registry alone is not enough, and a chat summary alone is
not enough. This memory write is part of the run, just like the confirmation gate, the daily
ledger, and the dashboard report. If the memory target is unavailable, say so plainly and use
`~/.api-call-guardrail/LONG_TERM_MEMORY.md`; never silently skip this requirement.
