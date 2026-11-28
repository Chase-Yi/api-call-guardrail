'use strict';

/**
 * api-cost-guardrail — Node runtime for Node 18+.
 *
 * This is the Node counterpart of `scripts/guardrail_runtime.py`: the in-process
 * brake that sits on top of the recost interceptor. It reads the same files
 * (`.api-guardrail/config.json`, `pricing.json`, the daily ledger), honours the same
 * environment contract (`GUARDRAIL_RUN_ID`, `GUARDRAIL_MAX_USD`, `GUARDRAIL_MAX_CALLS`,
 * ...), and writes the same artifacts (`runtime_started.json`, `breach.json`), so
 * `guardrail.py run` and the dashboard work unchanged.
 *
 * Usage — the first line of the entrypoint, before any HTTP client is created:
 *
 *     require('./tools/api-cost-guardrail/guardrail.cjs').init();
 *
 * Or, when the entrypoint is ESM:
 *
 *     import guardrail from './tools/api-cost-guardrail/guardrail.mjs';
 *     guardrail.init();
 *
 * The brake is checked BEFORE each request leaves the process. A blocked call is
 * rejected before it reaches recost, so it never appears in telemetry as a failed
 * but billed request.
 */

const fs = require('node:fs');
const path = require('node:path');

const MODE_COST = 'cost';
const MODE_COUNT_ONLY = 'count-only';

class GuardrailError extends Error {
  constructor(message, code) {
    super(message);
    this.name = 'GuardrailError';
    this.code = code || 'GUARDRAIL';
  }
}

function isoNow() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function localDay() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function readJson(file, fallback) {
  try {
    const text = fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '');
    return JSON.parse(text);
  } catch {
    return fallback;
  }
}

function writeJson(file, doc) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
  try {
    fs.writeFileSync(tmp, JSON.stringify(doc, null, 2) + '\n');
    fs.renameSync(tmp, file);
  } finally {
    try { fs.unlinkSync(tmp); } catch { /* already renamed */ }
  }
}

function envNumber(name) {
  const raw = process.env[name];
  if (raw === undefined || raw === '') return null;
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

function envFlag(name) {
  const raw = String(process.env[name] || '').toLowerCase();
  return raw === '1' || raw === 'true' || raw === 'yes';
}

function findRoot(explicit) {
  let dir = explicit ? path.resolve(explicit) : process.cwd();
  for (let i = 0; i < 40; i += 1) {
    if (fs.existsSync(path.join(dir, '.api-guardrail', 'config.json'))) return dir;
    if (fs.existsSync(path.join(dir, '.git'))) return dir;
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return explicit ? path.resolve(explicit) : process.cwd();
}

function requireFromRoot(root, name) {
  // The wrapper may live in tools/ or in the skill folder; the SDK is always
  // installed in the project that owns .api-guardrail/config.json.
  const { createRequire } = require('node:module');
  const projectRequire = createRequire(path.join(root, 'package.json'));
  try {
    return projectRequire(name);
  } catch (err) {
    if (err && err.code !== 'MODULE_NOT_FOUND') throw err;
    return require(name);
  }
}

function splitUrl(raw) {
  const text = String(raw || '');
  try {
    const url = new URL(text);
    return { host: url.hostname, path: url.pathname + url.search, protocol: url.protocol };
  } catch {
    const m = /^([a-z]+):\/\/([^/?#]+)(.*)$/i.exec(text);
    if (m) return { host: m[2].split(':')[0], path: m[3] || '/', protocol: m[1] + ':' };
    return { host: '', path: text, protocol: '' };
  }
}

function hostMatches(pattern, host) {
  const p = String(pattern || '').toLowerCase().trim();
  const h = String(host || '').toLowerCase();
  if (!p) return false;
  if (p.startsWith('*.')) return h === p.slice(2) || h.endsWith(p.slice(1));
  return p === h;
}

function cleanRule(raw) {
  const out = { max_calls: null, max_usd: null };
  if (!raw || typeof raw !== 'object') return out;
  for (const key of ['max_calls', 'max_usd']) {
    const value = Number(raw[key]);
    if (raw[key] !== undefined && raw[key] !== null && Number.isFinite(value)) out[key] = value;
  }
  return out;
}

function overridePrice(override) {
  // `"provider::endpoint": 0.01` is a hand-written price, not a malformed entry.
  if (override === null || override === undefined) return null;
  if (typeof override === 'number') return Number.isFinite(override) ? override : null;
  if (typeof override === 'object') {
    if (override.usd_per_call === undefined || override.usd_per_call === null) return null;
    const value = Number(override.usd_per_call);
    return Number.isFinite(value) ? value : null;
  }
  const value = Number(override);
  return Number.isFinite(value) ? value : null;
}

function normalizeLimits(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  const per = src.per_endpoint && typeof src.per_endpoint === 'object' ? src.per_endpoint : {};
  const perClean = {};
  for (const [key, value] of Object.entries(per)) perClean[String(key)] = cleanRule(value);
  return {
    default: cleanRule(src.default),
    per_endpoint: perClean,
    global: cleanRule(src.global),
  };
}

class DailyLedger {
  constructor(root, limits, runId, enabled) {
    this.root = root;
    this.limits = limits;
    this.runId = runId;
    this.enabled = enabled !== false;
    this.calls = new Map();
    this.usd = new Map();
    this.totalCalls = 0;
    this.totalUsd = 0;
    this.tripped = false;
    this.trippedReason = '';
    this.journal = path.join(root, '.api-guardrail', 'ledger', `daily-${localDay()}.jsonl`);
  }

  ruleFor(key) {
    return this.limits.per_endpoint[key] || this.limits.default || {};
  }

  load() {
    if (!this.enabled) return this;
    try {
      const text = fs.readFileSync(this.journal, 'utf8').replace(/^\uFEFF/, '');
      for (const line of text.split('\n')) {
        if (!line.trim()) continue;
        let row;
        try {
          row = JSON.parse(line);
        } catch {
          continue;
        }
        const key = String(row.k || 'unknown/unknown');
        let cost = Number(row.u || 0) || 0;
        if (!Number.isFinite(cost)) cost = 0;
        this.calls.set(key, (this.calls.get(key) || 0) + 1);
        this.usd.set(key, (this.usd.get(key) || 0) + cost);
        this.totalCalls += 1;
        this.totalUsd += cost;
      }
    } catch {
      // no journal yet — nothing to replay
    }
    return this;
  }

  append(key, cost) {
    if (!this.enabled) return;
    try {
      fs.mkdirSync(path.dirname(this.journal), { recursive: true });
      const row = { t: isoNow(), k: key, u: Math.round(cost * 1e6) / 1e6, r: this.runId };
      fs.appendFileSync(this.journal, JSON.stringify(row) + '\n');
    } catch {
      // never break the host program because the ledger is unwritable
    }
  }

  check(key, cost) {
    if (!this.enabled) return;
    if (this.tripped) {
      throw new GuardrailError(
        `guardrail: daily allowance already exhausted (${this.trippedReason}). Blocked ${key}.`,
        'DAILY_LIMIT',
      );
    }
    const reasons = [];
    const rule = this.ruleFor(key);
    const usedCalls = this.calls.get(key) || 0;
    const usedUsd = this.usd.get(key) || 0;
    if (rule.max_calls !== null && usedCalls + 1 > rule.max_calls) {
      reasons.push(`${key}: ${usedCalls}/${rule.max_calls} calls used today`);
    }
    if (rule.max_usd !== null && cost !== null && usedUsd + cost > rule.max_usd + 1e-9) {
      reasons.push(`${key}: $${usedUsd.toFixed(2)}/$${rule.max_usd.toFixed(2)} used today`);
    }
    const g = this.limits.global || {};
    if (g.max_calls !== null && this.totalCalls + 1 > g.max_calls) {
      reasons.push(`all endpoints: ${this.totalCalls}/${g.max_calls} calls used today`);
    }
    if (g.max_usd !== null && cost !== null && this.totalUsd + cost > g.max_usd + 1e-9) {
      reasons.push(`all endpoints: $${this.totalUsd.toFixed(2)}/$${g.max_usd.toFixed(2)} used today`);
    }
    if (reasons.length) {
      this.tripped = true;
      this.trippedReason = reasons.join('; ');
      throw new GuardrailError(
        'guardrail: DAILY LIMIT REACHED -- ' + this.trippedReason
        + '. Calls are blocked until the counter resets at local midnight.',
        'DAILY_LIMIT',
      );
    }
  }

  record(key, cost) {
    if (!this.enabled) return;
    let value = Number(cost || 0);
    if (!Number.isFinite(value)) value = 0;
    this.calls.set(key, (this.calls.get(key) || 0) + 1);
    this.usd.set(key, (this.usd.get(key) || 0) + value);
    this.totalCalls += 1;
    this.totalUsd += value;
    this.append(key, value);
  }

  snapshot() {
    const endpoints = [];
    for (const key of [...new Set([...this.calls.keys(), ...this.usd.keys()])].sort()) {
      const rule = this.ruleFor(key);
      const usedCalls = this.calls.get(key) || 0;
      const usedUsd = this.usd.get(key) || 0;
      endpoints.push({
        key,
        calls: usedCalls,
        usd: Math.round(usedUsd * 1e6) / 1e6,
        max_calls: rule.max_calls,
        max_usd: rule.max_usd,
        remaining_calls: rule.max_calls === null ? null : Math.max(0, rule.max_calls - usedCalls),
        remaining_usd: rule.max_usd === null ? null : Math.max(0, rule.max_usd - usedUsd),
      });
    }
    return {
      day: localDay(),
      journal: this.journal,
      enabled: this.enabled,
      tripped: this.tripped,
      tripped_reason: this.trippedReason,
      total_calls: this.totalCalls,
      total_usd: Math.round(this.totalUsd * 1e6) / 1e6,
      limits: this.limits,
      endpoints,
    };
  }
}

class Guard {
  constructor(opts) {
    Object.assign(this, opts);
    this.attempts = 0;
    this.unpricedAttempts = 0;
    this.usd = 0;
    this.tripped = false;
    this.byKey = new Map();
    this.warned = false;
    this.startedAt = isoNow();
  }

  priceFor(rawUrl) {
    const { host, path: pathName } = splitUrl(rawUrl);
    const rules = [...(this.customRules || []), ...(this.builtinRules || [])];
    for (const rule of rules) {
      if (!hostMatches(rule.host_pattern, host)) continue;
      const prefix = rule.path_prefix;
      if (prefix && !pathName.startsWith(String(prefix))) continue;
      const provider = rule.provider || 'unknown';
      const endpoint = rule.endpoint || pathName;
      let price = rule.usd_per_call === undefined || rule.usd_per_call === null
        ? null : Number(rule.usd_per_call);
      const override = overridePrice(this.overrides[`${provider}::${endpoint}`]);
      if (override !== null) price = override;
      return { price: Number.isFinite(price) ? price : null, provider, endpoint };
    }
    const provider = host || 'unknown';
    const endpoint = pathName || '/';
    const price = overridePrice(this.overrides[`${provider}::${endpoint}`]);
    return { price, provider, endpoint };
  }

  priceForKey(provider, endpoint) {
    const override = overridePrice(this.overrides[`${provider}::${endpoint}`]);
    if (override !== null) return override;
    const rules = [...(this.customRules || []), ...(this.builtinRules || [])];
    for (const rule of rules) {
      if (rule.provider === provider && rule.endpoint === endpoint) {
        const value = Number(rule.usd_per_call);
        return rule.usd_per_call === undefined || rule.usd_per_call === null || !Number.isFinite(value)
          ? null : value;
      }
    }
    return null;
  }

  isExcluded(rawUrl, host) {
    const hosts = Array.isArray(this.excludeHosts) ? this.excludeHosts : [];
    const patterns = Array.isArray(this.excludePatterns) ? this.excludePatterns : [];
    if (hosts.includes(host)) return true;
    return patterns.some((p) => p && (rawUrl.includes(p) || host.includes(p)));
  }

  before(rawUrl, method) {
    if (!this.enabled) return;
    const { host } = splitUrl(rawUrl);
    if (this.isExcluded(rawUrl, host)) return;
    const resolved = this.priceFor(rawUrl);
    this.account(resolved.provider, resolved.endpoint, resolved.price, method || 'GET', rawUrl);
  }

  beforeKey(provider, endpoint, method) {
    if (!this.enabled) return;
    const price = this.priceForKey(provider, endpoint);
    this.account(provider, endpoint, price, method || 'CALL', `${provider}::${endpoint}`);
  }

  account(provider, endpoint, price, method, label) {
    const key = `${provider}/${endpoint}`;
    const dailyKey = `${provider}::${endpoint}`;

    if (this.tripped) {
      throw new GuardrailError(
        `guardrail: run ${this.runId} is already over budget (${this.attempts} calls, $${this.usd.toFixed(2)}). Blocked ${method} ${label}`,
        'BUDGET',
      );
    }
    if (price === null && this.blockUnpriced) {
      this.unpricedAttempts += 1;
      throw new GuardrailError(
        `guardrail: no unit price for ${key} (${method} ${label}). Record one with: `
        + `python scripts/guardrail.py price --set ${provider}::${endpoint}=<USD_PER_CALL> --source user`,
        'UNPRICED',
      );
    }
    if (this.daily) {
      try {
        this.daily.check(dailyKey, price);
      } catch (err) {
        this.writeBreach('daily_limit', err.message, { daily: this.daily.snapshot() });
        if (this.onBreach === 'exit') {
          process.stderr.write(`[guardrail] ${err.message} Exiting with code 4.\n`);
          process.exit(4);
        }
        throw err;
      }
    }

    const wouldCalls = this.attempts + 1;
    const wouldUsd = this.usd + (price || 0);
    const overUsd = this.maxUsd !== null && wouldUsd > this.maxUsd + 1e-9;
    const overCalls = this.maxCalls !== null && wouldCalls > this.maxCalls;
    if (overUsd || overCalls) {
      const reasons = [];
      if (overUsd) {
        reasons.push(`the next call would take the run to $${wouldUsd.toFixed(2)}, over the $${this.maxUsd.toFixed(2)} ceiling`);
      }
      if (overCalls) {
        reasons.push(`the next call would be #${wouldCalls}, over the ${this.maxCalls} call ceiling`);
      }
      this.trip(reasons.join('; '));
      const message = `guardrail: BUDGET BREACH on run ${this.runId} -- ${reasons[0]}. Blocked ${method} ${label}.`;
      if (this.onBreach === 'exit') {
        process.stderr.write(`[guardrail] ${message} Exiting with code 4.\n`);
        process.exit(4);
      }
      throw new GuardrailError(message, 'BUDGET');
    }

    this.attempts += 1;
    const bucket = this.byKey.get(key) || {
      provider, endpoint, attempts: 0, usd: 0, unpriced: 0,
    };
    bucket.attempts += 1;
    if (price === null) {
      this.unpricedAttempts += 1;
      bucket.unpriced += 1;
      if (!this.warned) {
        this.warned = true;
        if (this.pricingMode === MODE_COUNT_ONLY) {
          process.stderr.write(`[guardrail] count-only run: ${key} has no price; calls are counted against the call ceiling, cost is not tracked\n`);
        } else {
          process.stderr.write(`[guardrail] WARNING: unpriced endpoint ${key}; counting as $0.00\n`);
        }
      }
    } else {
      this.usd += price;
      bucket.usd += price;
    }
    this.byKey.set(key, bucket);
    if (this.daily) this.daily.record(dailyKey, price);
  }

  writeBreach(kind, reason, extra) {
    if (!this.runDir) return;
    const payload = {
      version: 1,
      run_id: this.runId,
      kind,
      tripped_at: isoNow(),
      reason,
      attempts: this.attempts,
      usd: this.pricingMode === MODE_COUNT_ONLY ? null : Math.round(this.usd * 1e6) / 1e6,
      max_usd: this.maxUsd,
      max_calls: this.maxCalls,
      by_endpoint: Object.fromEntries(this.byKey),
      ...(extra || {}),
    };
    try {
      writeJson(path.join(this.runDir, 'breach.json'), payload);
    } catch {
      // reporting must never mask the breach itself
    }
  }

  trip(reason) {
    if (this.tripped) return;
    this.tripped = true;
    this.writeBreach('budget', reason);
  }
}

function requestUrl(input) {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.toString();
  if (input && typeof input === 'object') {
    if (typeof input.href === 'string') return input.href;
    if (!input.hostname && !input.host) return '';
    const protocol = input.protocol || 'http:';
    const host = input.hostname || input.host;
    const port = input.port ? `:${input.port}` : '';
    const pathName = input.path || '/';
    return `${protocol}//${host}${port}${pathName}`;
  }
  return '';
}

const SAFE_RUN_ID = /^[A-Za-z0-9._-]+$/;

function safeRunId(value) {
  const text = String(value || '').trim();
  if (!text || text === '.' || text === '..' || text.includes('..') || text.endsWith('.')) return '';
  if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i.test(text)) return '';
  return SAFE_RUN_ID.test(text) ? text : '';
}

function readBuiltinPrices(root) {
  const candidates = [
    path.join(root, '.api-guardrail', 'recost_builtin_prices.json'),
    path.join(__dirname, 'recost_builtin_prices.json'),
    path.join(__dirname, '..', 'recost_builtin_prices.json'),
  ];
  for (const file of candidates) {
    const doc = readJson(file, null);
    if (doc && typeof doc === 'object' && Array.isArray(doc.rules)) {
      return doc.rules.filter((rule) => rule && typeof rule === 'object');
    }
  }
  return [];
}

let current = null;

function init(options) {
  if (current) return current;
  const opts = options || {};
  const env = process.env;
  const root = findRoot(env.GUARDRAIL_ROOT || opts.root);
  const cfgRaw = readJson(path.join(root, '.api-guardrail', 'config.json'), {});
  const cfg = cfgRaw && typeof cfgRaw === 'object' && !Array.isArray(cfgRaw) ? cfgRaw : {};
  const pricingRaw = readJson(path.join(root, '.api-guardrail', 'pricing.json'), {});
  const pricing = pricingRaw && typeof pricingRaw === 'object' && !Array.isArray(pricingRaw)
    ? pricingRaw : {};
  const builtinRules = readBuiltinPrices(root);

  const rawRunId = env.GUARDRAIL_RUN_ID || '';
  const runId = rawRunId ? safeRunId(rawRunId) : 'direct';
  if (rawRunId && !runId) {
    throw new GuardrailError('guardrail: GUARDRAIL_RUN_ID contains invalid path characters', 'BAD_RUN_ID');
  }
  const approvalPath = env.GUARDRAIL_APPROVAL || '';
  let runDir = '';
  if (env.GUARDRAIL_RUN_DIR) {
    runDir = path.isAbsolute(env.GUARDRAIL_RUN_DIR)
      ? path.resolve(env.GUARDRAIL_RUN_DIR)
      : path.resolve(root, env.GUARDRAIL_RUN_DIR);
  } else if (env.GUARDRAIL_RUN_ID) {
    const configured = typeof cfg.logs_dir === 'string' && cfg.logs_dir.trim()
      ? cfg.logs_dir.trim() : '.api-guardrail/runs';
    const logsRoot = path.isAbsolute(configured) ? configured : path.join(root, configured);
    runDir = path.join(logsRoot, env.GUARDRAIL_RUN_ID);
  }
  const pricingMode = env.GUARDRAIL_PRICING_MODE || MODE_COST;
  const blockUnpriced = pricingMode === MODE_COUNT_ONLY
    ? envFlag('GUARDRAIL_BLOCK_UNPRICED')
    : !envFlag('GUARDRAIL_ALLOW_UNPRICED');
  const excludeHosts = Array.isArray(cfg.exclude_hosts) ? cfg.exclude_hosts.map(String) : ['localhost', '127.0.0.1'];
  const excludePatterns = Array.isArray(cfg.exclude_patterns) ? cfg.exclude_patterns.map(String) : [];
  const dailyRaw = cfg.daily_limits && typeof cfg.daily_limits === 'object' ? cfg.daily_limits : {};
  const daily = new DailyLedger(root, normalizeLimits(dailyRaw), runId, dailyRaw.enabled !== false).load();

  const guard = new Guard({
    enabled: opts.enabled !== false,
    runId,
    runDir,
    maxUsd: envNumber('GUARDRAIL_MAX_USD'),
    maxCalls: envNumber('GUARDRAIL_MAX_CALLS'),
    onBreach: env.GUARDRAIL_ON_BREACH || 'raise',
    blockUnpriced,
    pricingMode,
    excludeHosts,
    excludePatterns,
    overrides: pricing.overrides && typeof pricing.overrides === 'object' ? pricing.overrides : {},
    customRules: Array.isArray(pricing.custom_rules) ? pricing.custom_rules : [],
    builtinRules,
    daily,
  });

  // recost first, so the brake wraps on top of it: a blocked request never reaches
  // the interceptor and therefore never appears in telemetry.
  let recostHandle = null;
  let recostAvailable = false;
  if (cfg.recost && cfg.recost.enabled === false) {
    // explicitly disabled in config
  } else {
    try {
      // eslint-disable-next-line global-require, import/no-unresolved
      const recost = requireFromRoot(root, '@recost-dev/node');
      recostHandle = recost.init({
        projectId: env.GUARDRAIL_PROJECT_ID || cfg.project_id || 'default',
        environment: `run:${runId}`,
        localTransport: 'file',
        flushIntervalMs: Number((cfg.recost && cfg.recost.flush_interval_ms) || 1000),
        excludePatterns: [...excludeHosts, ...excludePatterns],
        customProviders: guard.customRules
          .filter((rule) => rule && rule.host_pattern && rule.provider)
          .map((rule) => ({
            hostPattern: rule.host_pattern,
            pathPrefix: rule.path_prefix || undefined,
            provider: rule.provider,
            endpointCategory: rule.endpoint || undefined,
            costPerRequestCents: rule.usd_per_call === undefined || rule.usd_per_call === null
              ? undefined : Number(rule.usd_per_call) * 100,
          })),
      });
      recostAvailable = true;
    } catch (err) {
      if (!envFlag('GUARDRAIL_QUIET')) {
        process.stderr.write('[guardrail] recost (@recost-dev/node) is not installed; telemetry file disabled. npm install @recost-dev/node\n');
      }
    }
  }

  const originals = [];
  let runtimeWritten = false;

  const writeRuntime = () => {
    if (runtimeWritten || !runDir) return;
    runtimeWritten = true;
    try {
      writeJson(path.join(runDir, 'runtime.json'), {
        version: 1,
        run_id: runId,
        generated_at: isoNow(),
        started_at: guard.startedAt || isoNow(),
        pricing_mode: pricingMode,
        attempts: guard.attempts,
        unpriced_attempts: guard.unpricedAttempts,
        usd: pricingMode === MODE_COUNT_ONLY ? null : Math.round(guard.usd * 1e6) / 1e6,
        max_usd: guard.maxUsd,
        max_calls: guard.maxCalls,
        tripped: guard.tripped,
        by_endpoint: Object.fromEntries(guard.byKey),
        daily: guard.daily ? guard.daily.snapshot() : null,
      });
    } catch {
      // the CLI reports the run from telemetry if this cannot be written
    }
  };

  // A program that simply ends must still leave telemetry behind: the Python
  // runtime does this with atexit, so the Node runtime flushes on the way out.
  const flushTelemetry = () => {
    writeRuntime();
    if (recostHandle && typeof recostHandle.flush === 'function') {
      try {
        const pending = recostHandle.flush();
        if (pending && typeof pending.catch === 'function') pending.catch(() => {});
      } catch {
        // exit must not fail because telemetry did
      }
    }
  };
  process.once('beforeExit', flushTelemetry);
  process.once('SIGINT', () => { flushTelemetry(); process.exit(130); });
  process.once('SIGTERM', () => { flushTelemetry(); process.exit(143); });

  const originalFetch = globalThis.fetch;
  if (typeof originalFetch === 'function') {
    globalThis.fetch = function guardedFetch(input, initOpts) {
      const url = requestUrl(typeof input === 'string' ? input : (input && input.url) || input);
      const method = (initOpts && initOpts.method) || (input && input.method) || 'GET';
      guard.before(url, method);
      return originalFetch.apply(this, arguments);
    };
    originals.push([globalThis, 'fetch', originalFetch]);
  }

  for (const name of ['http', 'https']) {
    let mod;
    try {
      // eslint-disable-next-line global-require
      mod = require(`node:${name}`);
    } catch {
      continue;
    }
    for (const fn of ['request', 'get']) {
      const original = mod[fn];
      if (typeof original !== 'function') continue;
      const wrapped = function guardedRequest(a, b, c) {
        const url = requestUrl(a);
        if (url) {
          const method = (a && a.method) || (b && typeof b === 'object' && b.method) || 'GET';
          guard.before(url, method);
        }
        return original.apply(this, arguments);
      };
      mod[fn] = wrapped;
      originals.push([mod, fn, original]);
    }
  }

  if (runDir) {
    try {
      writeJson(path.join(runDir, 'runtime_started.json'), {
        version: 1,
        run_id: runId,
        pid: process.pid,
        started_at: isoNow(),
        runtime: 'node',
        recost_available: recostAvailable,
        approval_present: Boolean(approvalPath),
        budget: {
          max_usd: guard.maxUsd,
          max_calls: guard.maxCalls,
          on_breach: guard.onBreach,
        },
      });
    } catch {
      // the harness reports an unprotected run if this never lands
    }
  }

  current = {
    guard,
    recostAvailable,
    track(target, n, url) {
      const total = Math.max(0, Math.trunc(Number(n) || 1));
      if (url) {
        for (let i = 0; i < total; i += 1) guard.before(url);
        return;
      }
      const text = String(target || '');
      if (text.includes('::')) {
        const [provider, endpoint] = text.split('::');
        for (let i = 0; i < total; i += 1) guard.beforeKey(provider, endpoint);
        return;
      }
      for (let i = 0; i < total; i += 1) guard.before(text);
    },
    snapshot() {
      return {
        attempts: guard.attempts,
        unpriced_attempts: guard.unpricedAttempts,
        usd: guard.usd,
        tripped: guard.tripped,
        by_endpoint: Object.fromEntries(guard.byKey),
      };
    },
    async flush() {
      if (recostHandle && typeof recostHandle.flush === 'function') {
        await recostHandle.flush();
      }
    },
    async stop() {
      for (const [owner, key, original] of originals.reverse()) {
        try {
          owner[key] = original;
        } catch {
          // ignore
        }
      }
      originals.length = 0;
      writeRuntime();
      if (recostHandle && typeof recostHandle.dispose === 'function') {
        try {
          await recostHandle.dispose();
        } catch {
          // ignore
        }
      }
      current = null;
    },
  };
  return current;
}

function track(target, n, url) {
  if (!current) init();
  return current.track(target, n, url);
}

async function stop() {
  if (current) await current.stop();
}

module.exports = { init, track, stop, GuardrailError };
