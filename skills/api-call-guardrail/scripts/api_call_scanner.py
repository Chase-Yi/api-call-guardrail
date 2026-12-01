#!/usr/bin/env python3
"""Python AST + regex candidate scanner for Python projects.

This is one mandatory channel, not a complete inventory. It combines:

* a Python ``ast`` pass for aliases, calls, env reads, and scopes;
* a Python regex pass for env names and HTTP-like calls that the AST
  cannot classify;
* TypeScript/JavaScript regex compatibility output for callers that still
  invoke this script without the Node AST scanner;
* a small set of exclusions for generated/vendor directories.

Every hit is a candidate. Read the enclosing function, follow its callers, and
confirm the transport before calling it an API call. The scanner never prints
or exports secret values, never prints source lines, and never makes a network
request.

Usage:
    python scripts/api_call_scanner.py --root .
    python scripts/api_call_scanner.py --root . --json
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from scan_policy import EXCLUDED_DIR_NAMES, canonical_path, is_excluded_path

MAX_FILE_BYTES = 2 * 1024 * 1024
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"}
EXCLUDED_DIRS = EXCLUDED_DIR_NAMES
LOCAL_ACCESSOR_NAMES = {"json", "text", "content", "status_code", "headers", "raise_for_status"}
HTTP_LIBRARIES = {"requests", "httpx", "aiohttp", "urllib", "urllib3", "http", "axios",
                  "got", "undici", "ky", "superagent", "ofetch", "fetch"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "request",
                "send", "query", "mutate", "execute", "create", "invoke", "complete",
                "generate", "upload", "download"}
CLIENT_HINTS = {"client", "session", "api", "http", "sdk", "service", "gateway", "transport"}
ENV_CALL_NAMES = {"os.getenv", "os.environ.get", "dotenv.get"}
ENV_SUBSCRIPT_ROOT = "os.environ"
ENV_DECL_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
PY_ENV_RE = re.compile(
    r"os\.(?:getenv|environ\.get|environ\[)\s*\(?['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]"
)
PY_HTTP_RE = re.compile(
    r"\b(?:requests|httpx|aiohttp|urllib|http|session|client|api|sdk)"
    r"\.(?:get|post|put|patch|delete|head|options|request|send|query|invoke)\s*\(",
    re.I,
)
TS_ENV_RE = re.compile(
    r"(?:process\.env|import\.meta\.env|Bun\.env|Deno\.env\.get)"
    r"(?:\.([A-Za-z_][A-Za-z0-9_]*)|\[\s*['\"]([^'\"]+)['\"]\s*\])"
)
TS_HTTP_RE = re.compile(
    r"\b(?:fetch|axios(?:\.\w+)?|got|undici|superagent|ky|ofetch)\s*\("
    r"|\b(?:new\s+[A-Za-z_$][\w$]*Client|createClient|axios\.create)\s*\("
    r"|\.(?:get|post|put|patch|delete|head|options|request|send|query|mutate|execute|create|invoke|complete|generate|upload|download)\s*\("
)
TS_CLIENT_LINE_RE = re.compile(r"\b(?:client|session|api|http|sdk|service|gateway|transport)\b", re.I)
TS_FUNCTION_RE = re.compile(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(")
SECRET_LIKE_RE = re.compile(
    r"(?i)(?:sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{12,}|\b[A-Fa-f0-9]{32,}\b"
)


def redact_snippet(text: str, limit: int = 600) -> str:
    text = SECRET_LIKE_RE.sub("<redacted>", text or "")
    text = re.sub(r"(['\"])(?:(?!\1).){16,}\1", r"\1<redacted>\1", text)
    return text[:limit]


def dotted_name(node: ast.AST) -> Optional[str]:
    parts: List[str] = []
    current: Optional[ast.AST] = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def call_name(node: ast.Call) -> Optional[str]:
    name = dotted_name(node.func)
    if name:
        return name
    # Catch chains such as ``requests.Session().get(...)``.
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
        inner = dotted_name(node.func.value.func)
        if inner:
            return f"{inner}.{node.func.attr}"
    return None


def first_string_arg(node: ast.Call) -> bool:
    for arg in node.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.strip():
            return True
    for keyword in node.keywords:
        if isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
            return True
    return False


def looks_like_http_call(name: str) -> Tuple[bool, str]:
    parts = name.split(".")
    if not parts:
        return False, "low"
    root = parts[0]
    leaf = parts[-1]
    roots = {part for part in parts[:-1]}
    has_client_hint = bool(roots & CLIENT_HINTS)
    if leaf in LOCAL_ACCESSOR_NAMES and root in HTTP_LIBRARIES:
        return False, "low"
    if root in HTTP_LIBRARIES or leaf in HTTP_LIBRARIES:
        return True, "high"
    if leaf in HTTP_METHODS and has_client_hint:
        return True, "medium"
    return False, "low"


class PythonVisitor(ast.NodeVisitor):
    def __init__(self, path: Path, text: str = "") -> None:
        self.path = path
        self.text = text
        self.scope: List[str] = []
        self.env_keys: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []
        self.function_calls: Dict[str, set[str]] = defaultdict(set)

    def _scope_name(self) -> str:
        return ".".join(self.scope) if self.scope else "<module>"

    def _add_env(self, name: Optional[str], line: int) -> None:
        if name:
            self.env_keys.append({
                "name": name,
                "file": str(self.path),
                "line": line,
                "enclosing": self._scope_name(),
                "found_by": "python-ast",
            })

    def _add_call(self, name: str, line: int, node: ast.Call) -> None:
        is_http, confidence = looks_like_http_call(name)
        if not is_http:
            return
        self.calls.append({
            "symbol": name,
            "file": str(self.path),
            "line": line,
            "enclosing": self._scope_name(),
            "has_string_arg": first_string_arg(node),
            "confidence": confidence,
            "found_by": "python-ast",
            "snippet": redact_snippet(ast.get_source_segment(self.text, node) or ""),
        })

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_Call(self, node: ast.Call) -> None:
        name = call_name(node)
        if name in ENV_CALL_NAMES and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                self._add_env(arg.value, node.lineno)
        if name:
            self._add_call(name, node.lineno, node)
            scope_name = self._scope_name()
            if scope_name != "<module>":
                self.function_calls[scope_name].add(name.split(".")[0])
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if dotted_name(node.value) == ENV_SUBSCRIPT_ROOT:
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                self._add_env(node.slice.value, node.lineno)
        self.generic_visit(node)


def scan_python(path: Path, text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return [], [], f"{path}: syntax error at line {exc.lineno}"
    visitor = PythonVisitor(path, text)
    visitor.visit(tree)
    reverse: Dict[str, set[str]] = defaultdict(set)
    for caller, callees in visitor.function_calls.items():
        for callee in callees:
            reverse[callee].add(caller)
    for call in visitor.calls:
        chain: List[str] = []
        frontier = list(reverse.get(call.get("enclosing") or "", set()))
        while frontier and len(chain) < 8:
            caller = frontier.pop(0)
            if caller in chain:
                continue
            chain.append(caller)
            frontier.extend(reverse.get(caller, set()) - set(chain))
        call["caller_chain"] = chain
    return visitor.env_keys, visitor.calls, None


def scan_python_regex(path: Path, text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    env_keys: List[Dict[str, Any]] = []
    calls: List[Dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for match in PY_ENV_RE.finditer(line):
            env_keys.append({
                "name": match.group(1),
                "file": str(path),
                "line": line_no,
                "enclosing": "<module>",
                "found_by": "python-regex",
            })
        for match in PY_HTTP_RE.finditer(line):
            calls.append({
                "symbol": match.group(0).rstrip("(").strip(),
                "file": str(path),
                "line": line_no,
                "enclosing": "<module>",
                "has_string_arg": bool(re.search(r"['\"`]", line)),
                "confidence": "medium",
                "found_by": "python-regex",
                "snippet": redact_snippet(line.strip()),
            })
    return env_keys, calls


def scan_typescript(path: Path, text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
    env_keys: List[Dict[str, Any]] = []
    calls: List[Dict[str, Any]] = []
    current_scope = "<module>"
    for line_no, line in enumerate(text.splitlines(), 1):
        match = TS_FUNCTION_RE.search(line)
        if match:
            current_scope = match.group(1) or match.group(2) or current_scope
        for env_match in TS_ENV_RE.finditer(line):
            name = env_match.group(1) or env_match.group(2)
            if name:
                env_keys.append({
                    "name": name,
                    "file": str(path),
                    "line": line_no,
                    "enclosing": current_scope,
                    "found_by": "typescript-regex",
                })
        for call_match in TS_HTTP_RE.finditer(line):
            symbol = call_match.group(0).strip().rstrip("(").strip()
            if not symbol:
                continue
            confidence = "high" if re.search(r"\b(?:fetch|axios|got|undici|ky|superagent|ofetch|createClient)\b", symbol) else "medium"
            if confidence == "medium" and not TS_CLIENT_LINE_RE.search(line):
                continue
            calls.append({
                "symbol": symbol,
                "file": str(path),
                "line": line_no,
                "enclosing": current_scope,
                "has_string_arg": bool(re.search(r"['\"`]", line)),
                "confidence": confidence,
                "found_by": "typescript-regex",
            })
    return env_keys, calls, None


def iter_files(root: Path, only: Optional[Sequence[Path]] = None) -> Tuple[List[Path], List[str]]:
    files: List[Path] = []
    notes: List[str] = []
    seen: set[str] = set()
    if only is not None:
        for path in only:
            if path.suffix.lower() not in TEXT_SUFFIXES or is_excluded_path(path, root):
                continue
            identity = str(canonical_path(path))
            if identity in seen:
                continue
            seen.add(identity)
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    notes.append(f"skipped large file: {path}")
                    continue
            except OSError:
                continue
            files.append(path)
        return files, notes
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name for name in dirnames
            if name not in EXCLUDED_DIRS and not is_excluded_path(Path(current) / name, root)
        ]
        for filename in filenames:
            path = Path(current) / filename
            if path.suffix.lower() not in TEXT_SUFFIXES or is_excluded_path(path, root):
                continue
            identity = str(canonical_path(path))
            if identity in seen:
                continue
            seen.add(identity)
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    notes.append(f"skipped large file: {path}")
                    continue
            except OSError:
                continue
            files.append(path)
    return files, notes


def iter_env_files(root: Path) -> Tuple[List[Path], List[str]]:
    """Find .env-style files; only key names are read, never values."""
    env_files: List[Path] = []
    notes: List[str] = []
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name for name in dirnames
            if name not in EXCLUDED_DIRS and not is_excluded_path(Path(current) / name, root)
        ]
        for filename in filenames:
            if not filename.startswith(".env"):
                continue
            path = Path(current) / filename
            if is_excluded_path(path, root):
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    notes.append(f"skipped large env file: {path}")
                    continue
            except OSError:
                continue
            env_files.append(path)
    return env_files, notes


def scan_env_declarations(paths: Sequence[Path]) -> List[Dict[str, Any]]:
    """Extract declaration names only, never values.

    Env files are read one line at a time and the right-hand side is discarded
    immediately; no value ever enters the report, a log, or stdout.
    """
    declarations: List[Dict[str, Any]] = []
    for path in paths:
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
                for line_no, line in enumerate(handle, 1):
                    match = ENV_DECL_RE.match(line)
                    if not match:
                        continue
                    declarations.append({
                        "name": match.group(1),
                        "file": str(path),
                        "line": line_no,
                    })
        except OSError:
            continue
    return declarations


def scan(root: Path, only: Optional[Sequence[Path]] = None) -> Dict[str, Any]:
    files, notes = iter_files(root, only)
    env_files, env_notes = (iter_env_files(root) if only is None else ([], []))
    notes.extend(env_notes)
    env_keys: List[Dict[str, Any]] = []
    calls: List[Dict[str, Any]] = []
    parse_failures: List[str] = []
    for path in files:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            notes.append(f"cannot read {path}: {exc}")
            continue
        if b"\x00" in raw:
            notes.append(f"skipped binary-looking file: {path}")
            continue
        text = raw.decode("utf-8-sig", errors="replace")
        if path.suffix.lower() == ".py":
            env, found, error = scan_python(path, text)
            regex_env, regex_calls = scan_python_regex(path, text)
            env = env + regex_env
            found = found + regex_calls
        else:
            env, found, error = scan_typescript(path, text)
        if error:
            notes.append(error)
            parse_failures.append(error)
        env_keys.extend(env)
        calls.extend(found)
    # Merge duplicate file/line/symbol candidates and preserve every evidence source.
    merged_calls: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    for item in calls:
        key = (item.get("file", ""), int(item.get("line", 0)), item.get("symbol", ""))
        existing = merged_calls.get(key)
        if existing is None:
            merged_calls[key] = dict(item)
        else:
            sources = existing.get("found_by", "")
            if not isinstance(sources, list):
                sources = [sources] if sources else []
            new_source = item.get("found_by", "")
            if isinstance(new_source, str) and new_source not in sources:
                sources.append(new_source)
            existing["found_by"] = sources
    env_keys.sort(key=lambda item: (item["file"], item["line"], item["name"]))
    calls = sorted(merged_calls.values(), key=lambda item: (item["file"], item["line"], item["symbol"]))
    reads_by_name: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for item in env_keys:
        reads_by_name[item["name"]].append({
            "file": item["file"],
            "line": item["line"],
            "enclosing": item["enclosing"],
        })
    declarations = scan_env_declarations(env_files)
    for item in declarations:
        item["read_at"] = reads_by_name.get(item["name"], [])
    return {
        "root": str(root),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "files_scanned": len(files),
        "files": [str(path) for path in files],
        "env_files_scanned": len(env_files),
        "env_declarations": declarations,
        "env_keys": env_keys,
        "secret_isolation": {
            "env_values_emitted": False,
            "env_names_only": True,
            "env_files_read_line_by_line": True,
            "scan_network_access": False,
        },
        "call_candidates": calls,
        "parse_failures": parse_failures,
        "notes": notes,
    }


def print_text(result: Dict[str, Any]) -> None:
    print(f"root: {result['root']}")
    print(f"files scanned: {result['files_scanned']} | env files scanned: {result['env_files_scanned']}")
    print("\nENV DECLARATIONS (names only; values never printed)")
    if not result["env_declarations"]:
        print("  none found")
    for item in result["env_declarations"]:
        reads = ", ".join(f"{read['file']}:{read['line']}" for read in item["read_at"])
        print(f"  {item['name']}\t{item['file']}:{item['line']}\t{reads or 'UNREAD'}")
    print("\nENV READS (names only; values never printed)")
    if not result["env_keys"]:
        print("  none found")
    for item in result["env_keys"]:
        print(f"  {item['name']}\t{item['file']}:{item['line']}\t{item['enclosing']}")
    print("\nCALL CANDIDATES (verify the enclosing function and caller chain)")
    if not result["call_candidates"]:
        print("  none found; this does not prove the project has no API calls")
    for item in result["call_candidates"]:
        print(f"  {item['file']}:{item['line']}\t{item['symbol']}\t{item['confidence']}\t{item['enclosing']}")
    if result["notes"]:
        print("\nNOTES")
        for note in result["notes"]:
            print(f"  {note}")
    unread = [item["name"] for item in result["env_declarations"] if not item["read_at"]]
    if unread:
        print(f"\nUNREAD ENV NAMES: {', '.join(sorted(set(unread)))}")
        print("Unread does not mean unused: the value may be injected or read by code outside this scan.")
    print("\nThis is a candidate list, not a complete inventory. Follow wrappers and callers manually.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Scan Python and TypeScript/JavaScript API-call candidates")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--files", nargs="*", default=None, help="scan only these project-relative files")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"api_call_scanner: not a directory: {root}", file=sys.stderr)
        return 1
    only = None
    if args.files:
        only = []
        for value in args.files:
            candidate = (root / value).resolve() if not Path(value).is_absolute() else Path(value).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                print(f"api_call_scanner: file is outside root: {candidate}", file=sys.stderr)
                return 1
            if candidate.is_file():
                only.append(candidate)
    result = scan(root, only)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_text(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
