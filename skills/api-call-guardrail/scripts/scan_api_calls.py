#!/usr/bin/env python3
"""Orchestrate the mandatory api-call scans and cross-validate their evidence.

Channels:
  * Python ``ast`` + Python regex (``api_call_scanner.py``)
  * TypeScript/JavaScript AST + regex (``api_call_scanner.mjs``)
  * Semgrep AST-pattern matches (local rules)
  * dependency-cruiser module graph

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

from setup_scan_tools import ensure_guardrail_ignore

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = Path(".api-guardrail") / "scan" / "latest.json"
TOOLS_DIR = Path(".api-guardrail") / "tools"
SECRET_LIKE_RE = re.compile(
    r"(?i)(?:sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{12,}|\b[A-Fa-f0-9]{32,}\b"
)
LONG_STRING_RE = re.compile(r"(['\"])(?:(?!\1).){24,}\1")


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
    try:
        return str(Path(value).resolve().relative_to(root.resolve()))
    except (OSError, ValueError):
        return value


def registry_scan_time(root: Path) -> Optional[str]:
    path = root / ".api-guardrail" / "registry.json"
    try:
        return str((json.loads(path.read_text(encoding="utf-8")).get("scan") or {}).get("last_scan_at") or "") or None
    except (OSError, json.JSONDecodeError):
        return None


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
        candidate = (root / path_value).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if candidate.is_file():
            paths.add(candidate)
    last_scan = registry_scan_time(root)
    if last_scan:
        commits = run(["git", "log", f"--since={last_scan}", "--name-only", "--pretty=format:"], root)
        if commits.returncode == 0:
            for line in commits.stdout.splitlines():
                candidate = (root / line.strip()).resolve()
                try:
                    candidate.relative_to(root)
                except ValueError:
                    continue
                if candidate.is_file():
                    paths.add(candidate)
    excluded = {".git", ".api-guardrail", "node_modules", "dist", "build", "vendor", "coverage", ".venv", "venv", "__pycache__"}
    result = []
    for candidate in sorted(paths):
        if any(part in excluded for part in candidate.relative_to(root).parts):
            continue
        result.append(candidate)
    return result


def find_semgrep(root: Path) -> Optional[str]:
    candidates = [
        root / TOOLS_DIR / "venv" / ("Scripts/semgrep.exe" if os.name == "nt" else "bin/semgrep"),
        Path(shutil.which("semgrep") or ""),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def find_depcruise(root: Path) -> Optional[str]:
    candidates = [
        root / TOOLS_DIR / "node" / "node_modules" / "dependency-cruiser" / "bin" / "dependency-cruiser.mjs",
        root / TOOLS_DIR / "node" / "node_modules" / ".bin" / ("depcruise.cmd" if os.name == "nt" else "depcruise"),
        Path(shutil.which("depcruise") or ""),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def find_typescript(root: Path) -> Optional[str]:
    package = root / TOOLS_DIR / "node" / "node_modules" / "typescript" / "package.json"
    return str(package) if package.is_file() else None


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
        "--exclude", ".api-guardrail", "--exclude", "node_modules",
        "--exclude", "dist", "--exclude", "build", "--exclude", "vendor",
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
            "file": str((root / path).resolve()),
            "line": int(start.get("line") or 0),
            "end_line": int((item.get("end") or {}).get("line") or start.get("line") or 0),
            "rule": item.get("check_id") or "",
            "message": (extra.get("message") or "").split("\n")[0][:300],
            "snippet": redact(extra.get("lines") or ""),
            "metadata": extra.get("metadata") or {},
        })
    return {"status": "ok", "matches": matches, "version": (run([semgrep, "--version"], root).stdout or "").strip()}


def run_depcruise(root: Path, depcruise: str, paths: Optional[Iterable[Path]] = None) -> Dict[str, Any]:
    node = shutil.which("node")
    if depcruise.endswith(".mjs") and not node:
        return {"status": "error", "detail": "node is required to run dependency-cruiser", "modules": [], "edges": 0}
    command = (
        [node, depcruise] if depcruise.endswith(".mjs") and node else [depcruise]
    ) + [
        "--output-type", "json", "--no-config",
        "--exclude", "node_modules|dist|build|vendor|\\.api-guardrail",
        *([rel(root, str(path)) for path in paths] if paths is not None else ["."]),
    ]
    result = run(command, root)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        detail = tail(result)
        return {"status": "error", "detail": f"invalid dependency-cruiser JSON: {exc}; {detail}", "modules": [], "edges": 0}
    if result.returncode != 0 and not payload.get("modules"):
        return {"status": "error", "detail": tail(result), "modules": [], "edges": 0}
    modules = payload.get("modules") or []
    edges = sum(len(module.get("dependencies") or []) for module in modules)
    normalized = []
    for module in modules:
        source = module.get("source") or ""
        normalized.append({
            "source": str((root / source).resolve()) if source else "",
            "dependencies": [dep.get("resolved") or dep.get("module") or "" for dep in (module.get("dependencies") or [])],
        })
    return {"status": "ok", "modules": normalized, "edges": edges, "module_count": len(modules)}


def candidate_key(item: Dict[str, Any]) -> Tuple[str, int, str]:
    return (str(item.get("file") or ""), int(item.get("line") or 0), str(item.get("symbol") or ""))


def merge_core(py: Dict[str, Any], node: Dict[str, Any]) -> List[Dict[str, Any]]:
    merged: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    for source in (py.get("call_candidates") or [], node.get("call_candidates") or []):
        for item in source:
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


def attach_evidence(calls: List[Dict[str, Any]], semgrep: Dict[str, Any], depcruise: Dict[str, Any], root: Path) -> List[Dict[str, Any]]:
    semgrep_matches = semgrep.get("matches") or []
    module_map = {module["source"]: module for module in (depcruise.get("modules") or [])}
    for call in calls:
        found_by = call.get("found_by") or []
        if isinstance(found_by, str):
            found_by = [found_by]
        file = str(call.get("file") or "")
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
        module = module_map.get(file)
        if module:
            deps = [rel(root, dep) for dep in module.get("dependencies") or [] if dep]
            call["module_dependencies"] = deps[:20]
            call["module_dependency_count"] = len(deps)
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
        known.setdefault((str(call.get("file")), int(call.get("line") or 0)), []).append(candidate_key(call))
    additions: List[Dict[str, Any]] = []
    for match in semgrep.get("matches") or []:
        metadata = match.get("metadata") or {}
        if str(metadata.get("category") or "") == "env-read":
            continue
        file = str(match.get("file") or "")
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
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(f"cannot update registry: {exc}")
        return None
    now = report["generated_at"]
    scan = registry.setdefault("scan", {})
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
    scan["engines"] = {
        "python_ast_regex": "ok",
        "typescript_ast_regex": report["summary"]["typescript_ast"],
        "semgrep": report["tools"]["semgrep"]["status"],
        "dependency_cruiser": report["tools"]["dependency_cruiser"]["status"],
    }
    path.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
    return str(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run all api-call scan channels and cross-validate")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="report path relative to root")
    parser.add_argument("--phase", choices=["init", "pre-run"], default="pre-run")
    parser.add_argument("--incremental", action="store_true", help="scan files changed since the last recorded scan; used by pre-run")
    parser.add_argument("--update-registry", action="store_true", help="write scan timestamps into registry.json")
    parser.add_argument("--no-auto-setup", action="store_true", help="fail instead of installing missing scan engines")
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
    semgrep = find_semgrep(root)
    depcruise = find_depcruise(root)
    typescript = find_typescript(root)
    if not semgrep or not depcruise or not typescript:
        missing = []
        if not semgrep:
            missing.append("Semgrep")
        if not depcruise:
            missing.append("dependency-cruiser")
        if not typescript:
            missing.append("TypeScript parser")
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
        semgrep = find_semgrep(root)
        depcruise = find_depcruise(root)
        typescript = find_typescript(root)
        if not semgrep or not depcruise or not typescript:
            print("scan_api_calls: toolchain setup completed but engines are still missing", file=sys.stderr)
            return 2
    only = changed_files(root) if (args.incremental or args.phase == "pre-run") else None
    if only is not None and not only:
        empty_report: Dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "root": str(root),
            "phase": args.phase,
            "incremental": True,
            "changed_files": [],
            "status": "ok",
            "files_scanned": 0,
            "summary": {
                "files_scanned": 0, "candidate_count": 0, "confirmed_count": 0,
                "semgrep_only_count": 0, "typescript_ast": "not-run", "python_ast": "not-run",
                "env_key_count": 0, "parse_failures": 0,
            },
            "tools": {
                "semgrep": {"status": "not-run", "matches": 0},
                "dependency_cruiser": {"status": "not-run", "modules": 0, "edges": 0},
                "typescript": {"status": "not-run", "parser": "typescript"},
            },
            "call_candidates": [],
            "env_keys": [],
            "errors": [],
        }
        output_path = root / args.output
        output_path.parent.mkdir(parents=True, exist_ok=True)
        empty_report["report_path"] = str(output_path)
        output_path.write_text(json.dumps(empty_report, indent=2) + "\n", encoding="utf-8")
        if args.update_registry:
            update_registry(root, empty_report, args.phase)
        if args.json:
            print(json.dumps(empty_report, indent=2))
        else:
            print("scan status: ok (incremental; no changed source files since the last scan)")
        return 0
    file_args = [] if only is None else ["--files", *[rel(root, str(path)) for path in only]]
    python_result, python_error = run_json_script(
        [sys.executable, str(SCRIPT_DIR / "api_call_scanner.py"), "--root", str(root), "--json", *file_args],
        root,
    )
    node = shutil.which("node")
    if not node:
        print("scan_api_calls: node is required for the TypeScript/JavaScript AST pass", file=sys.stderr)
        return 2
    node_result, node_error = run_json_script(
        [node, str(SCRIPT_DIR / "api_call_scanner.mjs"), "--root", str(root), "--json", *file_args],
        root,
    )
    errors = [error for error in (python_error, node_error) if error]
    py = python_result or {"call_candidates": [], "files_scanned": 0, "env_keys": [], "parse_failures": []}
    ts = node_result or {"call_candidates": [], "files_scanned": 0, "env_keys": [], "parse_failures": []}
    parse_failures = list(py.get("parse_failures") or []) + list(ts.get("parse_failures") or [])
    errors.extend(parse_failures)
    calls = merge_core(py, ts)
    semgrep_result = run_semgrep(root, semgrep, only)
    depcruise_result = run_depcruise(root, depcruise, only)
    calls = attach_evidence(calls, semgrep_result, depcruise_result, root)
    calls.extend(semgrep_only_candidates(calls, semgrep_result, root))
    calls.sort(key=lambda item: (item.get("file_display", ""), int(item.get("line") or 0), item.get("symbol", "")))
    status = "ok"
    if errors or semgrep_result.get("status") != "ok" or depcruise_result.get("status") != "ok":
        status = "partial"
    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "phase": args.phase,
        "incremental": only is not None,
        "changed_files": [rel(root, str(path)) for path in (only or [])],
        "status": status,
        "files_scanned": int(py.get("files_scanned") or 0) + int(ts.get("files_scanned") or 0),
        "summary": {
            "files_scanned": int(py.get("files_scanned") or 0) + int(ts.get("files_scanned") or 0),
            "candidate_count": len(calls),
            "confirmed_count": sum(1 for call in calls if call.get("verification") == "confirmed"),
            "semgrep_only_count": sum(1 for call in calls if call.get("verification") == "semgrep-only"),
            "typescript_ast": "ok" if node_result else "error",
            "python_ast": "ok" if python_result else "error",
            "env_key_count": len(py.get("env_keys") or []) + len(ts.get("env_keys") or []),
            "parse_failures": len(parse_failures),
        },
        "tools": {
            "semgrep": {"status": semgrep_result.get("status"), "matches": len(semgrep_result.get("matches") or []), "version": semgrep_result.get("version")},
            "dependency_cruiser": {
                "status": depcruise_result.get("status"),
                "modules": depcruise_result.get("module_count", 0),
                "edges": depcruise_result.get("edges", 0),
            },
            "typescript": {
                "status": "ok" if typescript else "missing",
                "parser": "typescript",
            },
        },
        "call_candidates": calls,
        "env_keys": (py.get("env_keys") or []) + (ts.get("env_keys") or []),
        "errors": errors + [
            item for item in [
                semgrep_result.get("detail") if semgrep_result.get("status") != "ok" else None,
                depcruise_result.get("detail") if depcruise_result.get("status") != "ok" else None,
            ] if item
        ],
    }
    output_path = root / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    report["report_path"] = str(output_path)
    if args.update_registry:
        update_registry(root, report, args.phase)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"scan status: {report['status']}")
        print(f"files scanned: {report['summary']['files_scanned']}")
        print(f"call candidates: {report['summary']['candidate_count']} "
              f"({report['summary']['confirmed_count']} cross-validated)")
        print(f"semgrep: {report['tools']['semgrep']['status']} "
              f"({report['tools']['semgrep']['matches']} matches)")
        print(f"dependency-cruiser: {report['tools']['dependency_cruiser']['status']} "
              f"({report['tools']['dependency_cruiser']['modules']} modules, "
              f"{report['tools']['dependency_cruiser']['edges']} edges)")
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
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
