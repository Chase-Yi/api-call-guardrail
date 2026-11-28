#!/usr/bin/env python3
"""Candidate scanner for Python and TypeScript/JavaScript API calls.

This is a starting point, not a complete inventory. It combines:

* a Python ``ast`` pass for aliases, calls, and env reads;
* a regex pass for TypeScript/JavaScript env reads and HTTP-like calls;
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

MAX_FILE_BYTES = 2 * 1024 * 1024
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"}
EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "dist", "build",
    "coverage", ".next", ".nuxt", ".cache", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "target", "vendor",
}
HTTP_LIBRARIES = {"requests", "httpx", "aiohttp", "urllib", "urllib3", "http", "axios",
                  "got", "undici", "ky", "superagent", "ofetch", "fetch"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "request",
                "send", "query", "mutate", "execute", "create", "invoke", "complete",
                "generate", "upload", "download"}
CLIENT_HINTS = {"client", "session", "api", "http", "sdk", "service", "gateway", "transport"}
ENV_CALL_NAMES = {"os.getenv", "os.environ.get", "dotenv.get"}
ENV_SUBSCRIPT_ROOT = "os.environ"
ENV_DECL_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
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
    if root in HTTP_LIBRARIES or leaf in HTTP_LIBRARIES:
        return True, "high"
    if leaf in HTTP_METHODS and has_client_hint:
        return True, "medium"
    return False, "low"


class PythonVisitor(ast.NodeVisitor):
    def __init__(self, path: Path) -> None:
        self.path = path
        self.scope: List[str] = []
        self.env_keys: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []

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
    visitor = PythonVisitor(path)
    visitor.visit(tree)
    return visitor.env_keys, visitor.calls, None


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


def iter_files(root: Path) -> Tuple[List[Path], List[str]]:
    files: List[Path] = []
    notes: List[str] = []
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in EXCLUDED_DIRS]
        for filename in filenames:
            path = Path(current) / filename
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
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
        dirnames[:] = [name for name in dirnames if name not in EXCLUDED_DIRS]
        for filename in filenames:
            if not filename.startswith(".env"):
                continue
            path = Path(current) / filename
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    notes.append(f"skipped large env file: {path}")
                    continue
            except OSError:
                continue
            env_files.append(path)
    return env_files, notes


def scan_env_declarations(paths: Sequence[Path]) -> List[Dict[str, Any]]:
    declarations: List[Dict[str, Any]] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            match = ENV_DECL_RE.match(line)
            if not match:
                continue
            declarations.append({
                "name": match.group(1),
                "file": str(path),
                "line": line_no,
            })
    return declarations


def scan(root: Path) -> Dict[str, Any]:
    files, notes = iter_files(root)
    env_files, env_notes = iter_env_files(root)
    notes.extend(env_notes)
    env_keys: List[Dict[str, Any]] = []
    calls: List[Dict[str, Any]] = []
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
        else:
            env, found, error = scan_typescript(path, text)
        if error:
            notes.append(error)
        env_keys.extend(env)
        calls.extend(found)
    env_keys.sort(key=lambda item: (item["file"], item["line"], item["name"]))
    calls.sort(key=lambda item: (item["file"], item["line"], item["symbol"]))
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
        "env_files_scanned": len(env_files),
        "env_declarations": declarations,
        "env_keys": env_keys,
        "call_candidates": calls,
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
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"api_call_scanner: not a directory: {root}", file=sys.stderr)
        return 1
    result = scan(root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_text(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
