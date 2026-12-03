// Daily API-call counter and hard-cap template for the api-call-guardrail skill.
//
// Use this module only in the disposable instrumented copy, never in the
// user's original source tree. For ordinary per-call APIs, call
// `recordApiCall("<provider>::<operation>")` immediately before every outbound
// API attempt, including retries and failed attempts.
//
// For an LLM/token-priced call whose usage is known only after the response:
//   const id = beginApiCall("llm::chat_completion");
//   const response = await callVendor();
//   finishApiCall(id, { promptTokens, completionTokens, tokenSource: "actual" });
// The start event counts the attempt; the finish event attaches usage to the
// same attempt without counting it again. A failed request still calls
// finishApiCall(id, { status: "failed" }) and remains counted.
//
// The dashboard sums the daily ledger; this module never reports per-run
// totals. It writes only inside <project>/.api-guardrail/ (the daily ledger, or
// the isolated self-test ledger under temp/selfcheck/) and does not inspect
// request payloads or secrets.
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

import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import process from "node:process";

const MAX_TYPE_LENGTH = 200;
const MAX_BATCH = 1_000_000;
const MAX_TOKENS = 1_000_000_000;
const TOKEN_SOURCES = new Set(["actual", "estimated"]);
const DEFAULT_ROOT = process.env.API_GUARDRAIL_ROOT || ".";
const pendingAttempts = new Map();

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

function cleanAttemptId(value) {
  if (typeof value !== "string") return null;
  const attemptId = value.trim();
  if (!attemptId || attemptId.length > 100 || !/^[A-Za-z0-9_-]+$/.test(attemptId)) return null;
  return attemptId;
}

function cleanTokenFields(promptTokens, completionTokens, tokenSource) {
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
  return { prompt, completion, tokenSource };
}

function appendRow(file, row) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.appendFileSync(file, `${JSON.stringify(row)}\n`, "utf8");
  return file;
}

function newUsageItem() {
  return {
    calls: 0, prompt_tokens: 0, completion_tokens: 0, has_tokens: false,
    token_source: "", has_actual: false, has_estimated: false,
  };
}

function addTokens(item, row, count) {
  for (const field of ["prompt_tokens", "completion_tokens"]) {
    const raw = row[field];
    const tokens = cleanTokens(raw);
    if (raw !== undefined && raw !== null && tokens !== null) {
      // Token fields are per attempt; a batch row with n>1 totals n*x tokens.
      item[field] += tokens * count;
      item.has_tokens = true;
    }
  }
  if (TOKEN_SOURCES.has(row.token_source)) {
    item[`has_${row.token_source}`] = true;
    item.token_source = item.has_actual && item.has_estimated ? "mixed" : row.token_source;
  }
}

function cleanSource(source) {
  // Optional call-site label (llm_chat.ts:26). Attribution only: an invalid
  // label is dropped and never affects counting or the hard ceiling.
  if (typeof source !== "string") return null;
  const text = source.trim();
  if (!text || /[\r\n]/.test(text)) return null;
  return text.slice(0, 200);
}

export function recordApiCall(
  apiType,
  { n = 1, promptTokens, completionTokens, tokenSource, root, source } = {},
) {
  const type = cleanType(apiType);
  if (!type) throw new Error("apiType must be a non-empty, single-line string");
  const count = cleanCount(n);
  if (count === null) throw new Error("n must be an integer between 1 and 1000000");
  const fields = cleanTokenFields(promptTokens, completionTokens, tokenSource);

  // Reserve before touching the ledger: the request must be stopped here, before
  // any caller can send the 101st outbound attempt.
  reserveExecutionBudget(count);

  const day = localDay();
  const directory = ledgerDirectory(root);
  const file = path.join(directory, `${day}.jsonl`);
  const row = { ts: new Date().toISOString(), type, n: count };
  const cleanLabel = cleanSource(source);
  if (cleanLabel) row.source = cleanLabel;
  if (fields.prompt !== null) row.prompt_tokens = fields.prompt;
  if (fields.completion !== null) row.completion_tokens = fields.completion;
  if (fields.tokenSource) row.token_source = fields.tokenSource;
  return appendRow(file, row);
}

export function beginApiCall(apiType, { n = 1, root, source } = {}) {
  const type = cleanType(apiType);
  if (!type) throw new Error("apiType must be a non-empty, single-line string");
  const count = cleanCount(n);
  if (count === null) throw new Error("n must be an integer between 1 and 1000000");

  reserveExecutionBudget(count);
  const attemptId = randomUUID();
  const day = localDay();
  const file = path.join(ledgerDirectory(root), `${day}.jsonl`);
  const row = {
    ts: new Date().toISOString(),
    type,
    n: count,
    event: "start",
    attempt_id: attemptId,
  };
  const cleanLabel = cleanSource(source);
  if (cleanLabel) row.source = cleanLabel;
  appendRow(file, row);
  pendingAttempts.set(attemptId, { type, n: count, file });
  return attemptId;
}

export function finishApiCall(
  attemptId,
  { promptTokens, completionTokens, tokenSource, status = "ok" } = {},
) {
  const cleanId = cleanAttemptId(attemptId);
  if (!cleanId) throw new Error("attemptId must be a safe identifier");
  if (typeof status !== "string" || !status.trim() || status.length > 40 || /[\r\n]/.test(status)) {
    throw new Error("status must be a short single-line string");
  }
  const fields = cleanTokenFields(promptTokens, completionTokens, tokenSource);
  const pending = pendingAttempts.get(cleanId);
  if (!pending) {
    throw new Error("unknown attemptId; beginApiCall and finishApiCall must run in the same process");
  }
  const row = {
    ts: new Date().toISOString(),
    type: pending.type,
    attempt_id: cleanId,
    event: "finish",
    status: status.trim(),
  };
  if (fields.prompt !== null) row.prompt_tokens = fields.prompt;
  if (fields.completion !== null) row.completion_tokens = fields.completion;
  if (fields.tokenSource) row.token_source = fields.tokenSource;
  const result = appendRow(pending.file, row);
  pendingAttempts.delete(cleanId);
  return result;
}

export function readUsage(day = localDay(), { root } = {}) {
  if (!validDay(day)) throw new Error("day must be a real date in YYYY-MM-DD form");
  const file = path.join(ledgerDirectory(root), `${day}.jsonl`);
  const usage = {};
  const attempts = new Map();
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
    if (row.event === "finish") {
      const attemptId = cleanAttemptId(row.attempt_id);
      const started = attemptId ? attempts.get(attemptId) : null;
      if (!started) continue;
      if (!usage[started.type]) usage[started.type] = newUsageItem();
      addTokens(usage[started.type], row, started.n);
      continue;
    }
    const type = cleanType(row.type ?? row.api_type);
    const count = cleanCount(row.n ?? row.count ?? 1);
    if (!type || count === null) continue;
    if (!usage[type]) usage[type] = newUsageItem();
    usage[type].calls += count;
    if (row.event === "start") {
      const attemptId = cleanAttemptId(row.attempt_id);
      if (attemptId) attempts.set(attemptId, { type, n: count });
      continue;
    }
    // Legacy one-shot row: count and token usage have the same shape.
    addTokens(usage[type], row, count);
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
