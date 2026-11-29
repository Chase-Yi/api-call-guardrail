// Daily API-call counter and hard-cap template for the api-call-guardrail skill.
//
// Use this module only in the disposable instrumented copy, never in the
// user's original source tree. Import and call
// `recordApiCall("<provider>::<operation>")` immediately before every outbound
// API attempt, including retries and failed attempts. The dashboard sums the
// daily ledger; this module never reports per-run totals. It writes only inside
// <project>/.api-guardrail/ (the daily ledger, or the isolated self-test ledger
// under temp/selfcheck/) and does not inspect request payloads or secrets.
//
// Every instrumented process has an unconditional 100-call execution budget.
// The 101st attempt is refused before the ledger is written and the process
// exits with CALL_BUDGET_EXIT_CODE. User approval, configuration, or a larger
// estimate cannot raise it. The cap is shared across all API types in the
// process and includes retries and failed attempts.
//
// Usage:
//   import { recordApiCall, totalCalls } from "./scripts/api_call_counter.mjs";
//   recordApiCall("vendor::order_detail");
//   recordApiCall("llm::chat_completion", {
//     promptTokens: 1200, completionTokens: 300, tokenSource: "actual",
//   });
//   console.log(totalCalls());

import fs from "node:fs";
import path from "node:path";
import process from "node:process";

const MAX_TYPE_LENGTH = 200;
const MAX_BATCH = 1_000_000;
const MAX_TOKENS = 1_000_000_000;
const TOKEN_SOURCES = new Set(["actual", "estimated"]);
const DEFAULT_ROOT = process.env.API_GUARDRAIL_ROOT || ".";

// Absolute execution ceiling. This is deliberately a constant, not a setting.
export const MAX_CALLS_PER_EXECUTION = 100;
export const CALL_BUDGET_EXIT_CODE = 101;
let executionCalls = 0;

export function executionCallCount() {
  return executionCalls;
}

export function remainingCallBudget() {
  return Math.max(0, MAX_CALLS_PER_EXECUTION - executionCalls);
}

function hardStopForBudget(attempted) {
  const message =
    `API-GUARDRAIL HARD STOP: ${MAX_CALLS_PER_EXECUTION}-call execution budget reached; ` +
    `refusing attempt ${attempted}. The cap is fixed and cannot be raised by user ` +
    "approval or configuration. Split the work into separately reviewed executions.\n";
  try {
    process.stderr.write(message);
  } finally {
    // process.exit is intentional: a broad catch block in generated code must not
    // be able to continue past the paid-call ceiling.
    process.exit(CALL_BUDGET_EXIT_CODE);
  }
}

function reserveExecutionBudget(count) {
  const nextTotal = executionCalls + count;
  if (nextTotal > MAX_CALLS_PER_EXECUTION) hardStopForBudget(nextTotal);
  executionCalls = nextTotal;
}

export function projectRoot(root) {
  return path.resolve(root ?? DEFAULT_ROOT);
}

export function selfTestEnabled() {
  return ["1", "true", "yes", "on"].includes(String(process.env.API_GUARDRAIL_SELF_TEST || "").toLowerCase());
}

export function ledgerDirectory(root) {
  const base = projectRoot(root);
  return selfTestEnabled()
    ? path.join(base, ".api-guardrail", "temp", "selfcheck", "daily")
    : path.join(base, ".api-guardrail", "daily");
}

export function localDay(when = new Date()) {
  return [
    when.getFullYear(),
    String(when.getMonth() + 1).padStart(2, "0"),
    String(when.getDate()).padStart(2, "0"),
  ].join("-");
}

export function validDay(day) {
  if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
  const parsed = new Date(`${day}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === day;
}

function cleanType(value) {
  if (typeof value !== "string") return null;
  const apiType = value.trim();
  if (!apiType || apiType.length > MAX_TYPE_LENGTH || /[\r\n]/.test(apiType)) return null;
  return apiType;
}

function cleanCount(value) {
  if (typeof value === "boolean" || value === null || value === undefined || value === "") return null;
  const count = Number(value);
  if (!Number.isFinite(count) || !Number.isInteger(count) || count < 1 || count > MAX_BATCH) return null;
  return count;
}

function cleanTokens(value) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "boolean") return null;
  const count = Number(value);
  if (!Number.isFinite(count) || !Number.isInteger(count) || count < 0 || count > MAX_TOKENS) return null;
  return count;
}

export function recordApiCall(
  apiType,
  { n = 1, promptTokens, completionTokens, tokenSource, root } = {},
) {
  const type = cleanType(apiType);
  if (!type) throw new Error("apiType must be a non-empty, single-line string");
  const count = cleanCount(n);
  if (count === null) throw new Error("n must be an integer between 1 and 1000000");
  const prompt = cleanTokens(promptTokens);
  const completion = cleanTokens(completionTokens);
  if (promptTokens !== undefined && promptTokens !== null && prompt === null) {
    throw new Error("promptTokens must be a non-negative integer");
  }
  if (completionTokens !== undefined && completionTokens !== null && completion === null) {
    throw new Error("completionTokens must be a non-negative integer");
  }
  if (tokenSource !== undefined && tokenSource !== null && !TOKEN_SOURCES.has(tokenSource)) {
    throw new Error("tokenSource must be actual or estimated");
  }
  if (tokenSource && (prompt === null || completion === null)) {
    throw new Error("tokenSource requires both promptTokens and completionTokens");
  }

  // Reserve before touching the ledger: the request must be stopped here, before
  // any caller can send the 101st outbound attempt.
  reserveExecutionBudget(count);

  const day = localDay();
  const directory = ledgerDirectory(root);
  const file = path.join(directory, `${day}.jsonl`);
  fs.mkdirSync(directory, { recursive: true });
  const row = { ts: new Date().toISOString(), type, n: count };
  if (prompt !== null) row.prompt_tokens = prompt;
  if (completion !== null) row.completion_tokens = completion;
  if (tokenSource) row.token_source = tokenSource;
  fs.appendFileSync(file, `${JSON.stringify(row)}\n`, "utf8");
  return file;
}

export function readUsage(day = localDay(), { root } = {}) {
  if (!validDay(day)) throw new Error("day must be a real date in YYYY-MM-DD form");
  const file = path.join(ledgerDirectory(root), `${day}.jsonl`);
  const usage = {};
  if (!fs.existsSync(file)) return usage;
  const text = fs.readFileSync(file, "utf8").replace(/^\uFEFF/, "");
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) continue;
    let row;
    try {
      row = JSON.parse(line);
    } catch {
      continue;
    }
    if (!row || typeof row !== "object" || Array.isArray(row)) continue;
    const type = cleanType(row.type ?? row.api_type);
    const count = cleanCount(row.n ?? row.count ?? 1);
    if (!type || count === null) continue;
    if (!usage[type]) {
      usage[type] = {
        calls: 0, prompt_tokens: 0, completion_tokens: 0, has_tokens: false,
        token_source: "", has_actual: false, has_estimated: false,
      };
    }
    usage[type].calls += count;
    for (const field of ["prompt_tokens", "completion_tokens"]) {
      const raw = row[field];
      const tokens = cleanTokens(raw);
      if (raw !== undefined && raw !== null && tokens !== null) {
        // Token fields are per attempt; a batch row with n>1 totals n*x tokens.
        usage[type][field] += tokens * count;
        usage[type].has_tokens = true;
      }
    }
    if (TOKEN_SOURCES.has(row.token_source)) {
      usage[type][`has_${row.token_source}`] = true;
      usage[type].token_source = usage[type].has_actual && usage[type].has_estimated
        ? "mixed" : row.token_source;
    }
  }
  return usage;
}

export function readDay(day = localDay(), { root } = {}) {
  const usage = readUsage(day, { root });
  return Object.fromEntries(Object.entries(usage).map(([type, item]) => [type, item.calls]));
}

export function totalCalls(day = localDay(), { root } = {}) {
  return Object.values(readDay(day, { root })).reduce((sum, count) => sum + count, 0);
}
