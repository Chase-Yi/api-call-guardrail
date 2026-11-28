// Daily API-call counter template for the api-call-guardrail skill.
//
// Use this module only in the disposable instrumented copy, never in the
// user's original source tree. Import and call
// `recordApiCall("<provider>::<operation>")` immediately before every outbound
// API attempt, including retries and failed attempts. The dashboard sums the
// daily ledger; this module never reports per-run totals. It writes only inside
// <project>/.api-guardrail/daily/ and does not inspect request payloads or
// secrets.
//
// Usage:
//   import { recordApiCall, totalCalls } from "./scripts/api_call_counter.mjs";
//   recordApiCall("vendor::order_detail");
//   console.log(totalCalls());

import fs from "node:fs";
import path from "node:path";
import process from "node:process";

const MAX_TYPE_LENGTH = 200;
const MAX_BATCH = 1_000_000;
const DEFAULT_ROOT = process.env.API_GUARDRAIL_ROOT || ".";

export function projectRoot(root) {
  return path.resolve(root ?? DEFAULT_ROOT);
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

export function recordApiCall(apiType, { n = 1, root } = {}) {
  const type = cleanType(apiType);
  if (!type) throw new Error("apiType must be a non-empty, single-line string");
  const count = cleanCount(n);
  if (count === null) throw new Error("n must be an integer between 1 and 1000000");

  const day = localDay();
  const directory = path.join(projectRoot(root), ".api-guardrail", "daily");
  const file = path.join(directory, `${day}.jsonl`);
  fs.mkdirSync(directory, { recursive: true });
  const row = { ts: new Date().toISOString(), type, n: count };
  fs.appendFileSync(file, `${JSON.stringify(row)}\n`, "utf8");
  return file;
}

export function readDay(day = localDay(), { root } = {}) {
  if (!validDay(day)) throw new Error("day must be a real date in YYYY-MM-DD form");
  const file = path.join(projectRoot(root), ".api-guardrail", "daily", `${day}.jsonl`);
  const counts = {};
  if (!fs.existsSync(file)) return counts;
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
    counts[type] = (counts[type] || 0) + count;
  }
  return counts;
}

export function totalCalls(day = localDay(), { root } = {}) {
  return Object.values(readDay(day, { root })).reduce((sum, count) => sum + count, 0);
}
