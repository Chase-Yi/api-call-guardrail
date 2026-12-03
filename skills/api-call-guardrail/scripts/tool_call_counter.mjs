#!/usr/bin/env node
/**
 * Daily AI-agent tool-call counter and hard cap template (Node.js).
 *
 * Use this module only in the disposable instrumented copy. Wrap the central
 * tool dispatcher and call `recordToolCall("<tool-name>")` immediately before
 * executing every tool, including retries and failed executions.
 *
 * The module enforces an in-process ceiling:
 *   MAX_TOOL_CALLS_PER_EXECUTION = 100
 *   TOOL_BUDGET_EXIT_CODE = 102
 * and terminates the process before tool call 101. It also appends a row to
 * `<project>/.api-guardrail/daily/<day>.tools.jsonl` (or the isolated
 * self-test ledger under `temp/selfcheck/`), separate from the billable
 * API-call ledger.
 *
 * CLI:
 *   node scripts/tool_call_counter.mjs record --tool fetch_orders
 *   node scripts/tool_call_counter.mjs total --day 2026-12-02 --json
 */
import fs from "node:fs";
import path from "node:path";
import process from "node:process";
import { pathToFileURL } from "node:url";

const MAX_TOOL_NAME_LENGTH = 200;
const MAX_BATCH = 1_000_000;

export const MAX_TOOL_CALLS_PER_EXECUTION = 100;
export const TOOL_BUDGET_EXIT_CODE = 102;

let executionToolCalls = 0;

export function executionToolCallCount() {
  return executionToolCalls;
}

export function remainingToolBudget() {
  return Math.max(0, MAX_TOOL_CALLS_PER_EXECUTION - executionToolCalls);
}

function hardStop(attempted, toolName) {
  process.stderr.write(
    `API-GUARDRAIL TOOL HARD STOP: ${MAX_TOOL_CALLS_PER_EXECUTION}-tool-call ` +
    `execution budget reached; refusing tool call ${attempted} (${toolName}). ` +
    "The cap is fixed and cannot be raised by user approval or configuration. " +
    "Split the work into separately reviewed executions.\n",
  );
  process.exit(TOOL_BUDGET_EXIT_CODE);
}

function reserveToolBudget(count, toolName) {
  const nextTotal = executionToolCalls + count;
  if (nextTotal > MAX_TOOL_CALLS_PER_EXECUTION) hardStop(nextTotal, toolName);
  executionToolCalls = nextTotal;
}

export function projectRoot(root) {
  return path.resolve(root ?? process.env.API_GUARDRAIL_ROOT ?? ".");
}

export function selfTestEnabled() {
  const value = String(process.env.API_GUARDRAIL_SELF_TEST ?? "").trim().toLowerCase();
  return ["1", "true", "yes", "on"].includes(value);
}

function toolStateDir(root) {
  const base = projectRoot(root);
  return selfTestEnabled()
    ? path.join(base, ".api-guardrail", "temp", "selfcheck")
    : path.join(base, ".api-guardrail");
}

export function localDay(when = new Date()) {
  const date = when instanceof Date ? when : new Date(when);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function validDay(day) {
  if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
  const parsed = new Date(`${day}T00:00:00`);
  return !Number.isNaN(parsed.getTime()) && localDay(parsed) === day;
}

export function toolLedgerPath(day, root) {
  return path.join(toolStateDir(root), "daily", `${day || localDay()}.tools.jsonl`);
}

function validToolName(value) {
  if (typeof value !== "string") return null;
  const name = value.trim();
  if (!name || name.length > MAX_TOOL_NAME_LENGTH) return null;
  if (name.includes("\n") || name.includes("\r")) return null;
  return name;
}

function validCount(value) {
  if (typeof value === "boolean") return null;
  let count;
  if (typeof value === "number" && Number.isFinite(value) && Number.isInteger(value)) {
    count = value;
  } else if (typeof value === "string" && /^\d+$/.test(value.trim())) {
    count = Number(value.trim());
  } else {
    return null;
  }
  if (count < 1 || count > MAX_BATCH) return null;
  return count;
}

export function recordToolCall(toolName, n = 1, root = undefined, source = undefined) {
  const cleanName = validToolName(toolName);
  if (!cleanName) throw new Error("tool_name must be a non-empty, single-line string");
  const count = validCount(n);
  if (count === null) throw new Error("n must be an integer between 1 and 1000000");

  reserveToolBudget(count, cleanName);

  const file = toolLedgerPath(null, root);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const row = {
    ts: new Date().toISOString(),
    kind: "tool",
    event: "tool",
    tool: cleanName,
    n: count,
  };
  // Optional call-site label (agent.ts:62); attribution only.
  if (typeof source === "string") {
    const label = source.trim();
    if (label && !/[\r\n]/.test(label)) row.source = label.slice(0, 200);
  }
  fs.appendFileSync(file, `${JSON.stringify(row)}\n`, { encoding: "utf8" });
  return file;
}

export function readToolDay(day = undefined, root = undefined) {
  const selected = day || localDay();
  if (!validDay(selected)) return {};
  const file = toolLedgerPath(selected, root);
  if (!fs.existsSync(file)) return {};
  const counts = {};
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    return counts;
  }
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) continue;
    let row;
    try {
      row = JSON.parse(line);
    } catch {
      continue;
    }
    if (!row || typeof row !== "object") continue;
    const name = validToolName(row.tool);
    const count = validCount(row.n ?? 1);
    if (!name || count === null) continue;
    counts[name] = (counts[name] || 0) + count;
  }
  return counts;
}

export function totalToolCalls(day = undefined, root = undefined) {
  return Object.values(readToolDay(day, root)).reduce((sum, value) => sum + value, 0);
}

function parseArgs(argv) {
  const args = { command: null, tool: null, n: 1, day: null, root: ".", json: false };
  args.command = argv[0] || null;
  for (let index = 1; index < argv.length; index += 1) {
    const value = argv[index];
    if (value === "--tool" && argv[index + 1]) args.tool = argv[++index];
    else if (value === "--n" && argv[index + 1]) args.n = Number(argv[++index]);
    else if (value === "--day" && argv[index + 1]) args.day = argv[++index];
    else if (value === "--root" && argv[index + 1]) args.root = argv[++index];
    else if (value === "--json") args.json = true;
  }
  return args;
}

function cli(argv) {
  const args = parseArgs(argv);
  if (args.command === "record") {
    if (!args.tool) {
      process.stderr.write("tool_call_counter: --tool is required\n");
      return 2;
    }
    try {
      const file = recordToolCall(args.tool, args.n, args.root);
      process.stdout.write(`${file}\n`);
      return 0;
    } catch (error) {
      process.stderr.write(`tool_call_counter: ${error.message}\n`);
      return 2;
    }
  }
  if (args.command === "total") {
    if (args.day && !validDay(args.day)) {
      process.stderr.write("tool_call_counter: --day must be YYYY-MM-DD\n");
      return 2;
    }
    const day = args.day || localDay();
    const counts = readToolDay(day, args.root);
    const total = Object.values(counts).reduce((sum, value) => sum + value, 0);
    if (args.json) {
      process.stdout.write(`${JSON.stringify({
        day,
        total,
        tools: counts,
        self_test: selfTestEnabled(),
        max_tool_calls_per_execution: MAX_TOOL_CALLS_PER_EXECUTION,
        tool_budget_exit_code: TOOL_BUDGET_EXIT_CODE,
      }, null, 2)}\n`);
    } else {
      process.stdout.write(`day: ${day}\ntool calls: ${total}\n`);
      for (const [name, count] of Object.entries(counts).sort()) {
        process.stdout.write(`  ${name}\t${count}\n`);
      }
    }
    return 0;
  }
  process.stderr.write("usage: tool_call_counter.mjs record --tool NAME | total [--day YYYY-MM-DD]\n");
  return 2;
}

const invokedDirectly = process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;
if (invokedDirectly) {
  process.exitCode = cli(process.argv.slice(2));
}
