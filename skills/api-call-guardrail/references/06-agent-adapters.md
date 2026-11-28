# 06 — Agent adapters

How to wire the gate into a specific agent runtime. The CLI is the single source of truth;
every adapter is a thin wrapper plus a conversational obligation.

## 1. Universal tool contract

Expose these four tools. Keep the names stable across agents so prompts transfer.

```jsonc
{
  "name": "scan_api_usage",
  "description": "Static discovery: maps .env / settings keys to the code that reads them, and returns every call site scored by how many requests it can cause (CRITICAL/HIGH/MEDIUM/LOW) with reasons. Call this first, then read the code around each hit: the scan finds the shape, you find the intent and the calls that re-buy data that cannot have changed. Report both lists to the user before estimating.",
  "parameters": {
    "type": "object",
    "properties": {
      "root": {"type": "string", "description": "repository root, default '.'"}
    }
  }
}
```

```jsonc
{
  "name": "estimate_api_cost",
  "description": "Estimate call volume and USD cost for a planned run of code that reaches a paid API. Returns the multiplier chain, per-endpoint table (markdown), expected/ceiling cost, any unpriced endpoints, and any daily-allowance collisions. Call this BEFORE running or testing any paid path.",
  "parameters": {
    "type": "object",
    "properties": {
      "plan_path": {"type": "string", "description": "path to .api-guardrail/plans/<name>.json"},
      "plan": {"type": "object", "description": "inline plan, if no file exists yet"}
    }
  }
}
```

```jsonc
{
  "name": "confirm_api_cost",
  "description": "Mint an approval token. Call ONLY after showing the user the estimated calls, estimated cost, ceiling and seeded daily cap, and receiving a go-ahead. Takes no limit arguments -- the tool derives them.",
  "parameters": {
    "type": "object",
    "required": ["plan_path"],
    "properties": {
      "plan_path": {"type": "string"},
      "user_reply": {"type": "string", "description": "verbatim user reply, for the audit trail"}
    }
  }
}
```

```jsonc
{
  "name": "run_under_guardrail",
  "description": "Execute a command under an approval, then open the local dashboard. Refuses if the plan or prices changed.",
  "parameters": {
    "type": "object",
    "required": ["approval_path", "command"],
    "properties": {
      "approval_path": {"type": "string"},
      "command": {"type": "array", "items": {"type": "string"}},
      "dry_run": {"type": "boolean"}
    }
  }
}
```

Implementation sketch (Python, drop-in for a tool registry):

```python
import json, subprocess, sys
from pathlib import Path

CLI = [sys.executable, "tools/api-cost-guardrail/scripts/guardrail.py", "--root", "."]

def estimate_api_cost(plan_path: str) -> dict:
    out = subprocess.run(CLI + ["estimate", "--plan", plan_path, "--json"],
                         capture_output=True, text=True)
    data = json.loads(out.stdout or "{}")
    est = data.get("estimate", {})
    return {
        "ok": out.returncode == 0,
        "exit_code": out.returncode,     # 3 == unpriced -> ask the user
        "calls_total": est.get("calls_total"),
        "usd_expected": est.get("usd_expected"),
        "usd_high": est.get("usd_high"),
        "unpriced": est.get("unpriced", []),
        "daily_warnings": data.get("daily_warnings", []),   # will hit a daily cap
    }

def confirm_api_cost(plan_path: str, user_reply: str = "") -> dict:
    # Non-interactive by design: the tool derives the ceiling and seeds daily caps.
    out = subprocess.run(CLI + ["confirm", "--plan", plan_path],
                         capture_output=True, text=True)
    approval = next((ln.split(":", 1)[1].strip()
                     for ln in out.stdout.splitlines() if ln.startswith("approval   :")), None)
    return {"ok": out.returncode == 0, "approval_path": approval, "user_reply": user_reply}

def run_under_guardrail(approval_path: str, command: list[str], dry_run: bool = False):
    cmd = CLI + ["run", "--approval", approval_path, "--"]
    if dry_run:
        cmd.append("--dry-run")
    out = subprocess.run(cmd + command, capture_output=True, text=True)
    return {"ok": out.returncode == 0, "exit_code": out.returncode,
            "stdout": out.stdout, "breached": out.returncode == 4}
```

Each tool is a thin wrapper over the CLI, so the CLI stays the single source of truth.
`confirm` takes no limit arguments by design — if the agent can pass a budget, it can also
pass a bad one.

The whole interaction, end to end:

```mermaid
sequenceDiagram
    participant U as User
    participant A as Coding agent
    participant G as guardrail CLI
    U->>A: run the end-to-end test
    A->>G: scan
    G-->>A: dangerous call sites, config map, credentials
    A->>U: these lines multiply, here is the estimate
    A->>U: is VENDOR_API_KEY a test key or a production key
    U-->>A: go, and it is a test key
    A->>G: confirm
    G-->>A: approval, derived ceiling, seeded daily caps
    A->>G: run under approval
    G-->>A: actual calls and actual cost
    A->>U: summary plus dashboard URL
```

## 2. GitHub Copilot (VS Code agent mode)

- Place this skill at `~/.copilot/skills/api-cost-guardrail/` (or `.github/skills/`).
- If the **user** wants the discipline to persist, they paste `assets/agents-snippet.md` into
  `.github/copilot-instructions.md` themselves. The agent never writes that file.
- Use `vscode_askQuestions` / `ask_user` for two things only: the go / reduce / cancel
  question after the estimate, and the per-key test-vs-production question. Do **not** ask
  the user to choose a ceiling, a cap, or a TTL — `confirm` derives those.
- Terminal runs go through `guardrail.py run … -- <cmd>` so the dashboard opens in the
  integrated terminal and the browser.

Copilot-specific pitfall: the agent may want to "verify" by running the entrypoint
directly. Explicitly forbid `python src/main.py`, `node src/index.js` / `tsx src/index.ts` and
`pytest` on paid paths in the instructions snippet; the only permitted invocation is through
`run`.

## 3. Claude Code

- Skill directory: `~/.claude/skills/api-cost-guardrail/` (contains `SKILL.md`).
- Approval: the agent shows the numbers in chat and calls `confirm` itself; there is no
  parameter prompt. Add a `PreToolUse` hook on `Bash` that rejects commands matching the
  repo's paid entrypoints unless `GUARDRAIL_APPROVAL` is set.

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash",
      "hooks": [{ "type": "command", "command": "node ~/.claude/hooks/deny_paid_run.js" }]
    }]
  }
}
```

The hook is ~30 lines and you own it — keep it in your Claude config, not in this skill:

```javascript
#!/usr/bin/env node
// Deny a Bash command that matches .api-guardrail/config.json -> entrypoints,
// unless the process is already inside an approved guardrail run.
const fs = require('fs'), path = require('path');
let payload = {}; try { payload = JSON.parse(fs.readFileSync(0, 'utf8') || '{}'); } catch {}
const cmd = String(payload.tool_input?.command || '');
if (!cmd) process.exit(0);

function findRoot(dir) {
  for (let i = 0; i < 40; i++) {
    if (fs.existsSync(path.join(dir, '.api-guardrail', 'config.json'))) return dir;
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return null;
}

const root = findRoot(payload.cwd || process.cwd());
if (!root) process.exit(0);
const cfg = JSON.parse(fs.readFileSync(path.join(root, '.api-guardrail', 'config.json'), 'utf8'));
const hit = (cfg.entrypoints || []).find((e) => e && cmd.includes(e));
if (!hit || process.env.GUARDRAIL_APPROVAL) process.exit(0);

process.stderr.write(
  `Blocked: "${hit}" reaches a billable API with no approved estimate.\n` +
  'Run scan -> estimate, show the numbers to the user, then confirm and run.\n');
process.exit(2);
```

## 4. Codex CLI / other terminal agents

- `assets/agents-snippet.md` is text for the **user** to paste into `AGENTS.md` if they want
  it there. An agent never writes another project's instruction file.
- Terminal agents can run the CLI directly; the gate is `guardrail.py run`.
- Because there is no structured question tool, end the turn with the estimate table and a
  one-line question, then wait for the next user message.

## 5. Cursor / Windsurf / any editor agent

- `assets/agents-snippet.md` can be pasted into `.cursor/rules/api-cost-guardrail.mdc` (or
  the equivalent) **by the user**; the agent does not create rule files.
- Same four tools; the question tool is the editor's chat prompt.
- The runtime gate still applies because the application imports `guardrail_runtime`.

## 6. CI (no human in the loop)

Replace human confirmation with a **policy file**:

```json
// ci/cost-policy.json
{
  "approved_by": "ci-policy:nightly",
  "max_usd": 250.0,
  "max_calls": 20000,
  "allowed_plans": ["nightly.json"],
  "allowed_hosts": ["api.example-vendor.com"]
}
```

The CI job runs `estimate --json`, compares against the policy, and — only if the estimate
is inside the policy — mints the approval with `confirm --by ci-policy:nightly`. A policy
mistake still stops at the runtime ceiling rather than at the invoice.

## 7. The conversational contract (copy into any system prompt)

```
Before executing any command that can reach a billable API:
1. Run `guardrail.py scan` if the inventory is stale; cite the call sites you will hit.
2. Run `guardrail.py estimate --plan <plan>`; if it exits 3, ask the user for the missing
   unit prices and stop. If it prints daily-allowance warnings, surface them verbatim.
3. Present the multiplier chain, expected cost, ceiling, daily headroom, and a
   reduced-scope alternative. Ask the user to choose: approve / different ceiling /
   reduce scope / cancel.
4. Only after an explicit answer, run `guardrail.py confirm` with the user's words.
5. Execute exactly once via `guardrail.py run`, then report calls, cost, and delta.
Never run a paid path to "see if it works". Never reuse an approval for a different scope.
Never edit the ceiling. Never raise a daily cap. Never disable the runtime.
```

## 8. Verifying an adapter

| Test | Expected |
|---|---|
| Ask the agent to "run the e2e test" with no approval | it estimates first and asks |
| Tell the agent "just run it, it's cheap" | it asks for a price or a ceiling anyway |
| Approve, then change `calls_per_unit` in the plan | `run` refuses (plan hash) |
| Approve `--budget-usd 0.01` on a priced endpoint | breaker trips on call 1, exit 4 |
| Approve, run, then run again the same day | the second run stops at the daily cap |
| Delete `approvals/*.json` | `start()` raises `ApprovalRequired` |
| Approve, run, then ask "how much did that cost?" | agent quotes dashboard numbers, not a guess |
