#!/usr/bin/env python3
"""Orchestrate the mandatory api-call scans and cross-validate their evidence.

Channels:
  * Python ``ast`` + Python regex (``api_call_scanner.py``)
  * TypeScript/JavaScript AST + regex (``api_call_scanner.mjs``)
  * Semgrep AST-pattern matches (local rules)

The output is a candidate inventory, not proof that a call is billable. The
agent must still read the enclosing function and caller chain and assign
vendor/API types in the registry. The scan also ensures
``.api-guardrail/.gitignore`` exists so generated tools/reports/copies/ledgers
are not committed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from scan_policy import (
    EXCLUDED_DIR_NAMES,
    SEMGREP_EXCLUDES,
    canonical_path,
    is_excluded_path,
)
from setup_scan_tools import (
    SEMGREP_VERSION,
    TYPESCRIPT_VERSION,
    ensure_guardrail_ignore,
    find_compatible_node,
    node_version,
)

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = Path(".api-guardrail") / "scan" / "latest.json"
TOOLS_DIR = Path(".api-guardrail") / "tools"
SOURCE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"}


class RegistryUpdateError(RuntimeError):
    """A registry exists but cannot be read or updated safely."""
SECRET_LIKE_RE = re.compile(
    r"(?i)(?:sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{12,}|\b[A-Fa-f0-9]{32,}\b"
)
LONG_STRING_RE = re.compile(r"(['\"])(?:(?!\1).){24,}\1")
SECRET_ISOLATION = {
    "env_values_emitted": False,
    "env_names_only": True,
    "env_file_contents_in_report": False,
    "snippets_redacted": True,
    "scan_network_access": False,
}


def log(message: str) -> None:
    print(f"[api-call-guardrail] {message}", flush=True)


def run(command: Sequence[str], cwd: Path, *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=check,
    )


def tail(result: subprocess.CompletedProcess[str], limit: int = 3000) -> str:
    text = (result.stderr or result.stdout or "").strip()
    return text[-limit:]


def redact(text: str) -> str:
    cleaned = SECRET_LIKE_RE.sub("<redacted>", text or "")
    cleaned = LONG_STRING_RE.sub(r"\1<redacted>\1", cleaned)
    return cleaned[:800]


def rel(root: Path, value: str) -> str:
    """Return a stable POSIX-style display path, resolving junctions/symlinks."""
    try:
        return canonical_path(value).relative_to(canonical_path(root)).as_posix()
    except (OSError, ValueError):
        return Path(value).as_posix()


def registry_scan_time(root: Path) -> Optional[str]:
    path = root / ".api-guardrail" / "registry.json"
    if not path.is_file():
        return None
    try:
        registry = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegistryUpdateError(f"cannot read registry.json: {exc}") from exc
    scan = registry.get("scan") if isinstance(registry, dict) else None
    if scan is not None and not isinstance(scan, dict):
        raise RegistryUpdateError("registry.json scan must be an object")
    return str((scan or {}).get("last_scan_at") or "") or None


def changed_files(root: Path) -> Optional[List[Path]]:
    """Return project files changed since the last recorded scan, or None for a full scan."""
    if not (root / ".git").exists():
        return None
    paths: set[Path] = set()
    status = run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], root)
    if status.returncode != 0:
        return None
    entries = status.stdout.split("\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4:
            continue
        code = entry[:2]
        path_value = entry[3:]
        if code[0] in {"R", "C"} and index < len(entries):
            # In ``git status --porcelain=v1 -z`` a rename/copy entry is
            # "XY new-path\0old-path\0"; the first path is the one to scan.
            index += 1
        candidate = canonical_path(root / path_value)
        if is_excluded_path(candidate, root):
            continue
        if candidate.is_file():
            paths.add(candidate)
    last_scan = registry_scan_time(root)
    if last_scan:
        commits = run(["git", "log", f"--since={last_scan}", "--name-only", "--pretty=format:"], root)
        if commits.returncode == 0:
            for line in commits.stdout.splitlines():
                candidate = canonical_path(root / line.strip())
                if is_excluded_path(candidate, root):
                    continue
                if candidate.is_file():
                    paths.add(candidate)
    return [candidate for candidate in sorted(paths) if not is_excluded_path(candidate, root)]


def find_semgrep(root: Path, allow_global: bool = False) -> Optional[str]:
    local = root / TOOLS_DIR / "venv" / ("Scripts/semgrep.exe" if os.name == "nt" else "bin/semgrep")
    if local.is_file():
        return str(local)
    if allow_global:
        found = shutil.which("semgrep")
        if found:
            return found
    return None


def find_typescript(root: Path) -> Optional[str]:
    package = root / TOOLS_DIR / "node" / "node_modules" / "typescript" / "package.json"
    if not package.is_file():
        return None
    try:
        data = json.loads(package.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    return str(package) if str(data.get("version") or "") == TYPESCRIPT_VERSION else None


def tool_source(root: Path, path: str) -> str:
    try:
        canonical_path(path).relative_to(canonical_path(root))
        return "local"
    except ValueError:
        return "PATH"


def tool_version(path: str, root: Path) -> Optional[str]:
    result = run([path, "--version"], root)
    if result.returncode != 0:
        return None
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    return lines[-1].split()[0] if lines else None


def run_json_script(command: Sequence[str], root: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    result = run(command, root)
    if result.returncode != 0:
        return None, f"{' '.join(command[:2])}: {tail(result)}"
    try:
        return json.loads(result.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"{' '.join(command[:2])}: invalid JSON ({exc})"


def run_semgrep(root: Path, semgrep: str, paths: Optional[Iterable[Path]] = None) -> Dict[str, Any]:
    targets = [rel(root, str(path)) for path in paths] if paths is not None else ["."]
    command = [
        semgrep,
        "--config", str(SCRIPT_DIR / "semgrep_api_rules.yml"),
        "--json", "--quiet", "--metrics", "off",
        *[item for directory in SEMGREP_EXCLUDES for item in ("--exclude", directory)],
        *targets,
    ]
    result = run(command, root)
    if result.returncode not in (0, 1):
        return {"status": "error", "detail": tail(result), "matches": []}
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return {"status": "error", "detail": f"invalid Semgrep JSON: {exc}", "matches": []}
    matches: List[Dict[str, Any]] = []
    for item in payload.get("results", []):
        start = item.get("start") or {}
        extra = item.get("extra") or {}
        path = item.get("path") or ""
        matches.append({
            "file": str(canonical_path(root / path)),
            "line": int(start.get("line") or 0),
            "end_line": int((item.get("end") or {}).get("line") or start.get("line") or 0),
            "rule": item.get("check_id") or "",
            "message": (extra.get("message") or "").split("\n")[0][:300],
            "snippet": redact(extra.get("lines") or ""),
            "metadata": extra.get("metadata") or {},
        })
    return {"status": "ok", "matches": matches, "version": (run([semgrep, "--version"], root).stdout or "").strip()}


def candidate_key(item: Dict[str, Any]) -> Tuple[str, int, str]:
    return (str(canonical_path(str(item.get("file") or ""))), int(item.get("line") or 0), str(item.get("symbol") or ""))


def merge_core(py: Dict[str, Any], node: Dict[str, Any]) -> List[Dict[str, Any]]:
    merged: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    for source in (py.get("call_candidates") or [], node.get("call_candidates") or []):
        for item in source:
            item = dict(item)
            item["file"] = str(canonical_path(str(item.get("file") or "")))
            key = candidate_key(item)
            existing = merged.get(key)
            if existing is None:
                merged[key] = dict(item)
                continue
            found_by = existing.get("found_by") or []
            if isinstance(found_by, str):
                found_by = [found_by]
            for evidence in item.get("found_by") or []:
                if evidence not in found_by:
                    found_by.append(evidence)
            existing["found_by"] = found_by
            if not existing.get("snippet") and item.get("snippet"):
                existing["snippet"] = item["snippet"]
            if not existing.get("caller_chain") and item.get("caller_chain"):
                existing["caller_chain"] = item["caller_chain"]
    return sorted(merged.values(), key=lambda item: (item["file"], item["line"], item["symbol"]))


def attach_evidence(calls: List[Dict[str, Any]], semgrep: Dict[str, Any], root: Path) -> List[Dict[str, Any]]:
    semgrep_matches = semgrep.get("matches") or []
    for call in calls:
        found_by = call.get("found_by") or []
        if isinstance(found_by, str):
            found_by = [found_by]
        file = str(canonical_path(str(call.get("file") or "")))
        call["file"] = file
        line = int(call.get("line") or 0)
        matched = [
            match for match in semgrep_matches
            if match.get("file") == file
            and abs(int(match.get("line") or 0) - line) <= 1
            and str((match.get("metadata") or {}).get("category") or "") != "env-read"
        ]
        if matched:
            found_by.append("semgrep")
            if not call.get("snippet"):
                call["snippet"] = matched[0].get("snippet") or ""
            call["semgrep_rules"] = sorted({match.get("rule") for match in matched if match.get("rule")})
        call["found_by"] = sorted(set(found_by))
        call["verification"] = (
            "confirmed" if len(call["found_by"]) >= 2 else "single-source"
        )
        call["file_display"] = rel(root, file)
        call["snippet"] = redact(call.get("snippet") or "")
    return calls


def semgrep_only_candidates(calls: List[Dict[str, Any]], semgrep: Dict[str, Any], root: Path) -> List[Dict[str, Any]]:
    """Include Semgrep-only findings when they are genuinely new locations."""
    known: Dict[Tuple[str, int], List[Tuple[str, int, str]]] = {}
    for call in calls:
        known.setdefault((candidate_key(call)[0], int(call.get("line") or 0)), []).append(candidate_key(call))
    additions: List[Dict[str, Any]] = []
    for match in semgrep.get("matches") or []:
        metadata = match.get("metadata") or {}
        if str(metadata.get("category") or "") == "env-read":
            continue
        file = str(canonical_path(str(match.get("file") or "")))
        line = int(match.get("line") or 0)
        if any(abs(line - int(key[1])) <= 1 for key in known.get((file, line), [])):
            continue
        additions.append({
            "symbol": f"semgrep:{match.get('rule') or 'match'}",
            "file": file,
            "file_display": rel(root, file),
            "line": line,
            "enclosing": "<semgrep-only; inspect call site>",
            "has_string_arg": False,
            "confidence": "medium",
            "found_by": ["semgrep"],
            "semgrep_rules": [match.get("rule") or ""],
            "snippet": redact(match.get("snippet") or ""),
            "verification": "semgrep-only",
        })
    return additions


def update_registry(root: Path, report: Dict[str, Any], phase: str) -> Optional[str]:
    path = root / ".api-guardrail" / "registry.json"
    if not path.is_file():
        return None
    try:
        registry = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegistryUpdateError(f"cannot read registry.json: {exc}") from exc
    if not isinstance(registry, dict):
        raise RegistryUpdateError("registry.json must contain a JSON object")
    scan = registry.get("scan")
    if scan is None:
        scan = {}
        registry["scan"] = scan
    elif not isinstance(scan, dict):
        log("registry scan was not an object; replacing it with a fresh object")
        scan = {}
        registry["scan"] = scan
    now = report["generated_at"]
    scan["last_scan_at"] = now
    if phase == "init":
        scan["last_full_scan_at"] = now
    else:
        scan["last_pre_run_scan_at"] = now
    scan["status"] = report["status"]
    scan["report"] = rel(root, str(report["report_path"]))
    scan["files_scanned"] = report["summary"]["files_scanned"]
    scan["candidate_count"] = report["summary"]["candidate_count"]
    scan["confirmed_count"] = report["summary"]["confirmed_count"]
    scan["incremental"] = bool(report.get("incremental"))
    scan["changed_files"] = report.get("changed_files") or []
    agent_tools = report.get("agent_tool_calls") or {}
    agent_summary = agent_tools.get("summary") or {}
    engines = scan.get("engines")
    if not isinstance(engines, dict):
        engines = {}
    engines.update({
        "python_ast_regex": "ok",
        "typescript_ast_regex": report["summary"]["typescript_ast"],
        "semgrep": report["tools"]["semgrep"]["status"],
        "node_runtime": (report.get("tools", {}).get("node") or {}).get("version"),
    })
    # A scan that read zero source files (no changes, or only non-source files
    # such as AGENTS.md changed) must not erase the last scan's agent
    # tool-loop findings.
    no_source_files = int(report["summary"].get("files_scanned") or 0) == 0
    if no_source_files and scan.get("agent_tool_status") and not agent_summary.get("site_count"):
        pass
    else:
        engines["agent_tool_scanner"] = agent_tools.get("status") or "not-run"
        scan["agent_tool_status"] = agent_tools.get("status") or "not-run"
        scan["agent_tool_sites"] = agent_summary.get("site_count", 0)
        scan["agent_tool_unbounded"] = agent_summary.get("unbounded_count", 0)
        scan["agent_tool_paid_without_limit"] = agent_summary.get("paid_call_without_limit_count", 0)
        scan["agent_tool_definitions"] = agent_summary.get("tool_definition_count", 0)
        scan["agent_tool_paid_definitions"] = agent_summary.get("paid_tool_count", 0)
    scan["engines"] = engines
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise RegistryUpdateError(f"cannot write registry.json: {exc}") from exc
    return str(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run all api-call scan channels and cross-validate")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="report path relative to root")
    parser.add_argument("--phase", choices=["init", "pre-run"], default="pre-run")
    parser.add_argument("--incremental", action="store_true", help="scan files changed since the last recorded scan; used by pre-run")
    parser.add_argument("--update-registry", action="store_true", help="write scan timestamps into registry.json")
    parser.add_argument("--no-auto-setup", action="store_true", help="fail instead of installing missing scan engines")
    parser.add_argument("--node", default=None, help="compatible Node 22/24/26 binary for TS/JS AST scans")
    parser.add_argument("--allow-global-tools", action="store_true", help="allow explicitly verified PATH tools when local pinned tools are absent")
    parser.add_argument("--summary", action="store_true", help="print a short human summary instead of full JSON")
    parser.add_argument("--json", action="store_true", help="print the report JSON")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"scan_api_calls: not a directory: {root}", file=sys.stderr)
        return 1
    try:
        ensure_guardrail_ignore(root)
    except OSError as exc:
        print(f"scan_api_calls: cannot write .api-guardrail/.gitignore: {exc}", file=sys.stderr)
        return 2
    semgrep = find_semgrep(root, args.allow_global_tools)
    typescript = find_typescript(root)
    node = find_compatible_node(root / TOOLS_DIR, args.node, args.allow_global_tools)
    if semgrep and tool_version(semgrep, root) != SEMGREP_VERSION:
        semgrep = None
    if not semgrep or not typescript or not node:
        missing = []
        if not semgrep:
            missing.append("Semgrep")
        if not typescript:
            missing.append("TypeScript parser")
        if not node:
            missing.append("compatible Node 22/24/26 runtime")
        if args.no_auto_setup:
            print(
                "scan_api_calls: mandatory scan engines are missing: " + ", ".join(missing) +
                ". Run: python scripts/setup_scan_tools.py --yes",
                file=sys.stderr,
            )
            return 2
        print(
            "scan_api_calls: mandatory scan engines are missing: " + ", ".join(missing) +
            "; installing the project-local toolchain now",
            file=sys.stderr,
        )
        setup = run([sys.executable, str(SCRIPT_DIR / "setup_scan_tools.py"), "--root", str(root), "--yes"], root)
        if setup.returncode != 0:
            print(tail(setup), file=sys.stderr)
            print("scan_api_calls: toolchain setup failed; refusing a partial scan", file=sys.stderr)
            return 2
        semgrep = find_semgrep(root, args.allow_global_tools)
        typescript = find_typescript(root)
        node = find_compatible_node(root / TOOLS_DIR, args.node, args.allow_global_tools)
        if semgrep and tool_version(semgrep, root) != SEMGREP_VERSION:
            semgrep = None
        if not semgrep or not typescript or not node:
            print("scan_api_calls: toolchain setup completed but pinned engines or a compatible Node runtime are missing/version-mismatched", file=sys.stderr)
            return 2
    try:
        only = changed_files(root) if (args.incremental or args.phase == "pre-run") else None
    except RegistryUpdateError as exc:
        print(f"scan_api_calls: {exc}", file=sys.stderr)
        return 2
    changed_all = list(only) if only is not None else None
    if only is not None:
        # A changed agent markdown/config file is not a scan source. Do not run
        # the source scanners with an empty set and overwrite the last report's
        # findings just because a non-source file changed.
        only = [path for path in only if path.suffix.lower() in SOURCE_SUFFIXES]
    if only is not None and not only:
        # No source file changed: keep the previous agent tool-loop findings in
        # the report so the dashboard does not lose the site list.
        carried_agent: Dict[str, Any] = {}
        previous_path = root / args.output
        if previous_path.is_file():
            try:
                previous = json.loads(previous_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                previous = {}
            block = previous.get("agent_tool_calls") if isinstance(previous, dict) else None
            if isinstance(block, dict) and block.get("sites"):
                carried_agent = dict(block)
                carried_agent["carried_forward"] = True
        carried_summary = carried_agent.get("summary") if isinstance(carried_agent.get("summary"), dict) else {}
        empty_report: Dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "root": str(root),
            "phase": args.phase,
            "incremental": True,
            "changed_files": [rel(root, str(path)) for path in (changed_all or [])],
            "status": "ok",
            "files_scanned": 0,
            "summary": {
                "files_scanned": 0, "candidate_count": 0, "confirmed_count": 0,
                "semgrep_only_count": 0, "typescript_ast": "not-run", "python_ast": "not-run",
                "env_key_count": 0, "parse_failures": 0, "file_scans": 0,
                "agent_tool_sites": carried_summary.get("site_count", 0),
                "agent_tool_unbounded": carried_summary.get("unbounded_count", 0),
                "agent_tool_paid_without_limit": carried_summary.get("paid_call_without_limit_count", 0),
                "agent_tool_definitions": carried_summary.get("tool_definition_count", 0),
                "agent_tool_paid_definitions": carried_summary.get("paid_tool_count", 0),
                "agent_tool_status": carried_agent.get("status") or "not-run",
            },
            "agent_tool_calls": carried_agent or {
                "status": "not-run", "summary": {}, "sites": [],
                "tool_definitions": [], "limits": [], "errors": [],
            },
            "tools": {
                "semgrep": {"status": "not-run", "matches": 0},
                "typescript": {"status": "not-run", "parser": "typescript"},
                "node": {"status": "not-run"},
            },
            "call_candidates": [],
            "env_keys": [],
            "secret_isolation": dict(SECRET_ISOLATION),
            "errors": [],
        }
        output_path = root / args.output
        output_path.parent.mkdir(parents=True, exist_ok=True)
        empty_report["report_path"] = str(output_path)
        registry_failed = False
        if args.update_registry:
            try:
                update_registry(root, empty_report, args.phase)
            except RegistryUpdateError as exc:
                registry_failed = True
                empty_report["status"] = "partial"
                empty_report["errors"].append(str(exc))
                print(f"scan_api_calls: {exc}", file=sys.stderr)
        output_path.write_text(json.dumps(empty_report, indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(empty_report, indent=2))
        else:
            print(f"scan status: {empty_report['status']} (incremental; no changed source files since the last scan)")
        return 0 if not registry_failed else 1
    file_args = [] if only is None else ["--files", *[rel(root, str(path)) for path in only]]
    python_result, python_error = run_json_script(
        [sys.executable, str(SCRIPT_DIR / "api_call_scanner.py"), "--root", str(root), "--json", *file_args],
        root,
    )
    node_result, node_error = run_json_script(
        [node, str(SCRIPT_DIR / "api_call_scanner.mjs"), "--root", str(root), "--json", *file_args],
        root,
    )
    tool_result, tool_error = run_json_script(
        [sys.executable, str(SCRIPT_DIR / "agent_tool_scanner.py"), "--root", str(root), "--json", *file_args],
        root,
    )
    errors = [error for error in (python_error, node_error, tool_error) if error]
    py = python_result or {"call_candidates": [], "files_scanned": 0, "files": [], "env_keys": [], "parse_failures": []}
    ts = node_result or {"call_candidates": [], "files_scanned": 0, "files": [], "env_keys": [], "parse_failures": []}
    tool = tool_result or {
        "status": "partial", "sites": [], "tool_definitions": [], "limits": [],
        "summary": {}, "errors": [],
    }
    parse_failures = list(py.get("parse_failures") or []) + list(ts.get("parse_failures") or [])
    errors.extend(parse_failures)
    tool_errors = list(tool.get("errors") or [])
    errors.extend(tool_errors)
    calls = merge_core(py, ts)
    semgrep_result = run_semgrep(root, semgrep, only)
    calls = attach_evidence(calls, semgrep_result, root)
    calls.extend(semgrep_only_candidates(calls, semgrep_result, root))
    calls.sort(key=lambda item: (item.get("file_display", ""), int(item.get("line") or 0), item.get("symbol", "")))
    status = "ok"
    if errors or semgrep_result.get("status") != "ok" or tool.get("status") != "ok":
        status = "partial"
    scanned_files = {
        str(canonical_path(path))
        for path in (*(py.get("files") or []), *(ts.get("files") or []))
    }
    file_scans = int(py.get("files_scanned") or 0) + int(ts.get("files_scanned") or 0)
    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "phase": args.phase,
        "incremental": only is not None,
        "changed_files": [rel(root, str(path)) for path in (only or [])],
        "runtime": {
            "python": sys.executable,
            "python_version": f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}",
            "node": node,
            "node_version": (
                ".".join(str(part) for part in node_version(node)) if node and node_version(node) else None
            ),
        },
        "status": status,
        "files_scanned": len(scanned_files),
        "summary": {
            "files_scanned": len(scanned_files),
            "file_scans": file_scans,
            "candidate_count": len(calls),
            "confirmed_count": sum(1 for call in calls if call.get("verification") == "confirmed"),
            "semgrep_only_count": sum(1 for call in calls if call.get("verification") == "semgrep-only"),
            "typescript_ast": "ok" if node_result else "error",
            "python_ast": "ok" if python_result else "error",
            "env_key_count": len(py.get("env_keys") or []) + len(ts.get("env_keys") or []),
            "parse_failures": len(parse_failures),
            "agent_tool_sites": (tool.get("summary") or {}).get("site_count", 0),
            "agent_tool_unbounded": (tool.get("summary") or {}).get("unbounded_count", 0),
            "agent_tool_paid_without_limit": (tool.get("summary") or {}).get("paid_call_without_limit_count", 0),
            "agent_tool_definitions": (tool.get("summary") or {}).get("tool_definition_count", 0),
            "agent_tool_paid_definitions": (tool.get("summary") or {}).get("paid_tool_count", 0),
            "agent_tool_status": tool.get("status") or "partial",
        },
        "tools": {
            "semgrep": {
                "status": semgrep_result.get("status"),
                "matches": len(semgrep_result.get("matches") or []),
                "version": semgrep_result.get("version"),
                "source": tool_source(root, semgrep),
            },
            "typescript": {
                "status": "ok" if typescript else "missing",
                "parser": "typescript",
                "version": TYPESCRIPT_VERSION,
            },
            "node": {
                "status": "ok" if node else "missing",
                "path": node,
                "version": (
                    ".".join(str(part) for part in node_version(node)) if node and node_version(node) else None
                ),
            },
        },
        "call_candidates": calls,
        "agent_tool_calls": {
            "status": tool.get("status") or "partial",
            "summary": tool.get("summary") or {},
            "sites": tool.get("sites") or [],
            "tool_definitions": tool.get("tool_definitions") or [],
            "limits": tool.get("limits") or [],
            "errors": tool_errors,
        },
        "scanned_files": sorted(scanned_files),
        "env_keys": (py.get("env_keys") or []) + (ts.get("env_keys") or []),
        "secret_isolation": dict(SECRET_ISOLATION),
        "errors": errors + [
            item for item in [
                semgrep_result.get("detail") if semgrep_result.get("status") != "ok" else None,
            ] if item
        ],
    }
    output_path = root / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report["report_path"] = str(output_path)
    registry_failed = False
    if args.update_registry:
        try:
            update_registry(root, report, args.phase)
        except RegistryUpdateError as exc:
            registry_failed = True
            status = "partial"
            report["status"] = status
            report["errors"].append(str(exc))
            print(f"scan_api_calls: {exc}", file=sys.stderr)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.summary:
        print(f"scan status: {report['status']}")
        print(f"files scanned: {report['summary']['files_scanned']} unique; "
              f"file-scans: {report['summary'].get('file_scans', report['summary']['files_scanned'])}")
        print(f"call candidates: {report['summary']['candidate_count']} "
              f"({report['summary']['confirmed_count']} cross-validated)")
        print(f"semgrep: {report['tools']['semgrep']['status']} "
              f"({report['tools']['semgrep']['matches']} matches)")
        print(f"agent tool loops: {report['summary']['agent_tool_sites']} "
              f"({report['summary']['agent_tool_unbounded']} unbounded, "
              f"{report['summary']['agent_tool_paid_without_limit']} paid tools without a limit)")
        if report["errors"]:
            print("errors: " + " | ".join(report["errors"]))
    else:
        print(f"scan status: {report['status']}")
        print(f"files scanned: {report['summary']['files_scanned']}")
        print(f"call candidates: {report['summary']['candidate_count']} "
              f"({report['summary']['confirmed_count']} cross-validated)")
        print(f"semgrep: {report['tools']['semgrep']['status']} "
              f"({report['tools']['semgrep']['matches']} matches)")
        print(f"agent tool loops: {report['summary']['agent_tool_sites']} "
              f"({report['summary']['agent_tool_unbounded']} unbounded, "
              f"{report['summary']['agent_tool_paid_without_limit']} paid tools without a limit)")
        for call in calls:
            print(f"  {call.get('file_display')}:{call.get('line')}\t{call.get('symbol')}\t"
                  f"{','.join(call.get('found_by') or [])}\t{call.get('enclosing')}")
        if report["errors"]:
            print("\nerrors:")
            for error in report["errors"]:
                print(f"  {error}")
        print(f"\nreport: {output_path}")
        if status != "ok":
            print("Scan was partial; do not claim the project is fully reviewed until errors are fixed.")
    return 0 if status == "ok" and not registry_failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
