#!/usr/bin/env node
/**
 * TypeScript/JavaScript AST + regex candidate scanner.
 *
 * The TypeScript compiler is used only as the language parser. It is installed
 * by scripts/setup_scan_tools.py together with dependency-cruiser because
 * dependency-cruiser does not ship a TypeScript parser of its own.
 *
 * Output intentionally contains candidate locations and redacted snippets, not
 * secret values. The scanner never makes a network request.
 *
 * Usage:
 *   node scripts/api_call_scanner.mjs --root . --json
 */
import fs from "node:fs";
import path from "node:path";
import process from "node:process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const TEXT_SUFFIXES = new Set([".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"]);
const EXCLUDED_DIRS = new Set([
  ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "dist", "build",
  "coverage", ".next", ".nuxt", ".cache", "__pycache__", ".pytest_cache", ".mypy_cache",
  ".ruff_cache", "target", "vendor", ".api-guardrail", ".agents", ".claude",
]);
const SKILL_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function isWithin(child, parent) {
  const relative = path.relative(parent, child);
  return relative !== "" && !relative.startsWith("..") && !path.isAbsolute(relative);
}

function realPath(value) {
  try {
    return fs.realpathSync.native(value);
  } catch {
    return path.resolve(value);
  }
}

function isExcluded(file, root) {
  const real = realPath(file);
  const realRoot = realPath(root);
  if (!isWithin(real, realRoot)) return true;
  const parts = path.relative(realRoot, real).split(path.sep);
  if (parts.some((part) => EXCLUDED_DIRS.has(part))) return true;
  const realSkill = realPath(SKILL_ROOT);
  return realSkill !== realRoot && isWithin(real, realSkill);
}
const HTTP_LIBRARIES = new Set([
  "fetch", "axios", "got", "undici", "ky", "superagent", "ofetch", "request",
]);
const HTTP_METHODS = new Set([
  "get", "post", "put", "patch", "delete", "head", "options", "request", "send",
  "query", "mutate", "execute", "create", "invoke", "complete", "generate", "upload",
  "download",
]);
const CLIENT_HINTS = new Set([
  "client", "session", "api", "http", "sdk", "service", "gateway", "transport",
]);
const ENV_TS_RE = /(?:process\.env|import\.meta\.env|Bun\.env|Deno\.env\.get)(?:\.([A-Za-z_$][\w$]*)|\[\s*['"]([^'"]+)['"]\s*\])/g;
const TS_HTTP_RE = /\b(?:fetch|axios(?:\.\w+)?|got|undici|superagent|ky|ofetch)\s*\(|\b(?:new\s+[A-Za-z_$][\w$]*Client|createClient|axios\.create)\s*\(|\.(?:get|post|put|patch|delete|head|options|request|send|query|mutate|execute|create|invoke|complete|generate|upload|download)\s*\(/g;
const TS_CLIENT_LINE_RE = /\b(?:client|session|api|http|sdk|service|gateway|transport)\b/i;

function parseArgs(argv) {
  const args = { root: process.cwd(), json: false, files: null };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--root" && argv[i + 1]) args.root = argv[++i];
    else if (argv[i] === "--json") args.json = true;
    else if (argv[i] === "--files") {
      args.files = [];
      while (argv[i + 1] && !argv[i + 1].startsWith("--")) args.files.push(argv[++i]);
    }
  }
  return args;
}

function loadTypeScript(root) {
  const requireFromRoot = createRequire(path.join(root, "package.json"));
  const candidates = [
    () => requireFromRoot(path.join(root, ".api-guardrail", "tools", "node", "node_modules", "typescript")),
    () => requireFromRoot("typescript"),
    () => requireFromRoot(path.join(process.cwd(), "node_modules", "typescript")),
  ];
  for (const load of candidates) {
    try {
      return load();
    } catch {
      // Try the next location.
    }
  }
  throw new Error(
    "typescript parser is required; run: python scripts/setup_scan_tools.py --yes",
  );
}

function iterFiles(root, only = null) {
  const files = [];
  const notes = [];
  const seen = new Set();
  if (only !== null) {
    for (const value of only) {
      const file = path.isAbsolute(value) ? path.resolve(value) : path.resolve(root, value);
      if (isExcluded(file, root)) {
        notes.push(`skipped excluded file: ${file}`);
        continue;
      }
      if (!TEXT_SUFFIXES.has(path.extname(file).toLowerCase())) continue;
      const identity = realPath(file);
      if (seen.has(identity)) continue;
      seen.add(identity);
      try {
        if (fs.statSync(file).size > 2 * 1024 * 1024) {
          notes.push(`skipped large file: ${file}`);
          continue;
        }
      } catch {
        continue;
      }
      files.push(file);
    }
    return { files, notes };
  }
  const walk = (dir) => {
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch (error) {
      notes.push(`cannot read ${dir}: ${error.message}`);
      return;
    }
    for (const entry of entries) {
      if (entry.isDirectory()) {
        if (!EXCLUDED_DIRS.has(entry.name) && !entry.isSymbolicLink()) walk(path.join(dir, entry.name));
        continue;
      }
      if (!entry.isFile()) continue;
      if (!TEXT_SUFFIXES.has(path.extname(entry.name).toLowerCase())) continue;
      const file = path.join(dir, entry.name);
      if (isExcluded(file, root)) continue;
      const identity = realPath(file);
      if (seen.has(identity)) continue;
      seen.add(identity);
      try {
        if (fs.statSync(file).size > 2 * 1024 * 1024) {
          notes.push(`skipped large file: ${file}`);
          continue;
        }
      } catch {
        continue;
      }
      files.push(file);
    }
  };
  walk(root);
  return { files, notes };
}

function calleeText(ts, node) {
  if (ts.isIdentifier(node)) return node.text;
  if (ts.isPropertyAccessExpression(node)) {
    const base = calleeText(ts, node.expression);
    return base ? `${base}.${node.name.text}` : node.name.text;
  }
  if (ts.isElementAccessExpression(node)) {
    const base = calleeText(ts, node.expression);
    const arg = node.argumentExpression;
    if (arg && ts.isStringLiteralLike(arg)) return base ? `${base}.${arg.text}` : arg.text;
    return base;
  }
  if (ts.isCallExpression(node)) {
    const base = calleeText(ts, node.expression);
    return base ? `${base}()` : "call()";
  }
  return "";
}

function looksLikeHttp(symbol) {
  const parts = symbol.split(".").filter(Boolean);
  const root = parts[0]?.toLowerCase() ?? "";
  const leaf = parts.at(-1)?.toLowerCase() ?? "";
  const roots = new Set(parts.slice(0, -1).map((part) => part.toLowerCase()));
  if (HTTP_LIBRARIES.has(root) || HTTP_LIBRARIES.has(leaf)) return { http: true, confidence: "high" };
  if (HTTP_METHODS.has(leaf) && [...roots].some((part) => CLIENT_HINTS.has(part))) {
    return { http: true, confidence: "medium" };
  }
  return { http: false, confidence: "low" };
}

function hasStringArg(ts, node) {
  return node.arguments.some((arg) =>
    ts.isStringLiteralLike(arg) || ts.isTemplateExpression(arg) || ts.isNoSubstitutionTemplateLiteral(arg)
  );
}

function redactSnippet(text) {
  return text
    .replace(/(["'])(?:(?!\1).){16,}\1/g, "$1<redacted>$1")
    .replace(/\b(?:sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{12,}\b/g, "<redacted-token>")
    .slice(0, 600);
}

function functionName(ts, node) {
  if (node.name && ts.isIdentifier(node.name)) return node.name.text;
  const parent = node.parent;
  if (parent && ts.isVariableDeclaration(parent) && ts.isIdentifier(parent.name)) {
    return parent.name.text;
  }
  if (parent && ts.isPropertyAssignment(parent)) {
    const name = parent.name;
    if (ts.isIdentifier(name) || ts.isStringLiteralLike(name)) return name.text;
  }
  return "";
}

function scanAst(ts, file, text) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  if (source.parseDiagnostics && source.parseDiagnostics.length) {
    const diagnostic = source.parseDiagnostics[0];
    const start = typeof diagnostic.start === "number" ? diagnostic.start : 0;
    const line = source.getLineAndCharacterOfPosition(start).line + 1;
    const message = ts.flattenDiagnosticMessageText(diagnostic.messageText, " ");
    throw new Error(`parse diagnostics at line ${line}: ${message}`);
  }
  const envKeys = [];
  const calls = [];
  const functionCalls = new Map();

  const visit = (node, scope) => {
    let nextScope = scope;
    if (
      ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node) ||
      ts.isArrowFunction(node) || ts.isMethodDeclaration(node) ||
      ts.isGetAccessorDeclaration(node) || ts.isSetAccessorDeclaration(node)
    ) {
      const name = functionName(ts, node);
      if (name) nextScope = scope === "<module>" ? name : `${scope}.${name}`;
    }

    if (ts.isPropertyAccessExpression(node)) {
      const textValue = node.getText(source);
      if (/^(process|import\.meta|Bun)\.env\./.test(textValue)) {
        envKeys.push({
          name: node.name.text,
          file,
          line: source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
          enclosing: nextScope,
          found_by: "typescript-ast",
        });
      }
    }
    if (ts.isElementAccessExpression(node)) {
      const textValue = node.expression.getText(source);
      if (/^(process\.env|import\.meta\.env|Bun\.env|Deno\.env)$/.test(textValue)) {
        const arg = node.argumentExpression;
        if (arg && ts.isStringLiteralLike(arg)) {
          envKeys.push({
            name: arg.text,
            file,
            line: source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
            enclosing: nextScope,
            found_by: "typescript-ast",
          });
        }
      }
    }
    if (ts.isCallExpression(node)) {
      const symbol = calleeText(ts, node.expression);
      const { http, confidence } = looksLikeHttp(symbol);
      if (http) {
        const start = node.getStart(source);
        const end = node.getEnd();
        calls.push({
          symbol,
          file,
          line: source.getLineAndCharacterOfPosition(start).line + 1,
          enclosing: nextScope,
          has_string_arg: hasStringArg(ts, node),
          confidence,
          found_by: "typescript-ast",
          snippet: redactSnippet(text.slice(start, end)),
        });
      }
      if (nextScope !== "<module>" && symbol) {
        const root = symbol.split(".")[0];
        if (!functionCalls.has(nextScope)) functionCalls.set(nextScope, new Set());
        functionCalls.get(nextScope).add(root);
      }
    }
    ts.forEachChild(node, (child) => visit(child, nextScope));
  };

  visit(source, "<module>");
  const reverse = new Map();
  for (const [caller, callees] of functionCalls) {
    for (const callee of callees) {
      if (!reverse.has(callee)) reverse.set(callee, new Set());
      reverse.get(callee).add(caller);
    }
  }
  for (const call of calls) {
    const chain = [];
    const frontier = [...(reverse.get(call.enclosing) || [])];
    while (frontier.length && chain.length < 8) {
      const caller = frontier.shift();
      if (chain.includes(caller)) continue;
      chain.push(caller);
      for (const next of reverse.get(caller) || []) {
        if (!chain.includes(next)) frontier.push(next);
      }
    }
    call.caller_chain = chain;
  }
  return { envKeys, calls };
}

function scanRegex(file, text) {
  const envKeys = [];
  const calls = [];
  let scope = "<module>";
  const functionRe = /\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(/;
  for (const [index, line] of text.split(/\r?\n/).entries()) {
    const fn = functionRe.exec(line);
    if (fn) scope = fn[1] || fn[2] || scope;
    ENV_TS_RE.lastIndex = 0;
    for (const match of line.matchAll(ENV_TS_RE)) {
      const name = match[1] || match[2];
      if (name) {
        envKeys.push({ name, file, line: index + 1, enclosing: scope, found_by: "typescript-regex" });
      }
    }
    TS_HTTP_RE.lastIndex = 0;
    for (const match of line.matchAll(TS_HTTP_RE)) {
      const symbol = match[0].replace(/\($/, "").trim();
      if (!symbol) continue;
      const high = /\b(?:fetch|axios|got|undici|ky|superagent|ofetch|createClient)\b/.test(symbol);
      if (!high && !TS_CLIENT_LINE_RE.test(line)) continue;
      calls.push({
        symbol,
        file,
        line: index + 1,
        enclosing: scope,
        has_string_arg: /['"`]/.test(line),
        confidence: high ? "high" : "medium",
        found_by: "typescript-regex",
        snippet: redactSnippet(line.trim()),
      });
    }
  }
  return { envKeys, calls };
}

function mergeCandidates(calls) {
  const merged = new Map();
  for (const item of calls) {
    const key = `${item.file}\u0000${item.line}\u0000${item.symbol}`;
    const existing = merged.get(key);
    if (!existing) {
      merged.set(key, { ...item, found_by: [item.found_by] });
      continue;
    }
    if (!existing.found_by.includes(item.found_by)) existing.found_by.push(item.found_by);
    if (!existing.snippet && item.snippet) existing.snippet = item.snippet;
  }
  return [...merged.values()].sort((a, b) =>
    a.file.localeCompare(b.file) || a.line - b.line || a.symbol.localeCompare(b.symbol)
  );
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const root = path.resolve(args.root);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    console.error(`api_call_scanner.mjs: not a directory: ${root}`);
    process.exit(1);
  }
  let ts;
  try {
    ts = loadTypeScript(root);
  } catch (error) {
    console.error(`api_call_scanner.mjs: ${error.message}`);
    process.exit(2);
  }
  const { files, notes } = iterFiles(root, args.files);
  const envKeys = [];
  const calls = [];
  const parseFailures = [];
  for (const file of files) {
    let text;
    try {
      text = fs.readFileSync(file, "utf8").replace(/^\uFEFF/, "");
    } catch (error) {
      notes.push(`cannot read ${file}: ${error.message}`);
      continue;
    }
    if (text.includes("\u0000")) {
      notes.push(`skipped binary-looking file: ${file}`);
      continue;
    }
    try {
      const ast = scanAst(ts, file, text);
      envKeys.push(...ast.envKeys);
      calls.push(...ast.calls);
    } catch (error) {
      const detail = `${file}: AST parse failed: ${error.message}`;
      notes.push(detail);
      parseFailures.push(detail);
    }
    const regex = scanRegex(file, text);
    envKeys.push(...regex.envKeys);
    calls.push(...regex.calls);
  }
  const result = {
    root,
    generated_at: new Date().toISOString(),
    files_scanned: files.length,
    files: files.map((file) => realPath(file)),
    env_keys: envKeys.sort((a, b) => a.file.localeCompare(b.file) || a.line - b.line),
    secret_isolation: {
      env_values_emitted: false,
      env_names_only: true,
      scan_network_access: false,
    },
    call_candidates: mergeCandidates(calls),
    parse_failures: parseFailures,
    notes,
    parser: "typescript",
  };
  if (args.json) process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
  else {
    console.log(`root: ${root}`);
    console.log(`files scanned: ${files.length}`);
    for (const item of result.call_candidates) {
      console.log(`${item.file}:${item.line}\t${item.symbol}\t${item.confidence}\t${item.enclosing}`);
    }
  }
}

main();
