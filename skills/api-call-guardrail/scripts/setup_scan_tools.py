#!/usr/bin/env python3
"""Install the mandatory scan engines used by api-call-guardrail.

The skill intentionally keeps its toolchain project-local under
``.api-guardrail/tools``. This avoids changing the user's global Python or npm
environment and makes removal as simple as deleting that directory.

Installed tools:
  * Semgrep (inside a local virtual environment)
  * dependency-cruiser
  * TypeScript compiler (parser needed for the TS/JS AST pass)

Run once after installing the skill, or let the first guarded run invoke it.
Use ``--check`` for a read-only readiness check.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

TOOLS_RELATIVE = Path(".api-guardrail") / "tools"
SEMGREP_VERSION = "1.187.0"
DEPENDENCY_CRUISER_VERSION = "18.9.0"
TYPESCRIPT_VERSION = "5.9.3"


def log(message: str) -> None:
    print(f"[api-call-guardrail] {message}", file=sys.stderr, flush=True)


def run(command: Sequence[str], cwd: Optional[Path] = None) -> subprocess.CompletedProcess[str]:
    log("$ " + " ".join(command))
    return subprocess.run(
        list(command),
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        check=False,
    )


def fail_detail(result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    return detail[-2000:] if detail else f"exit code {result.returncode}"


def python_executable(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def semgrep_executable(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "semgrep.exe"
    return venv_dir / "bin" / "semgrep"


def node_bin(tools_dir: Path, name: str) -> Path:
    if os.name == "nt":
        return tools_dir / "node" / "node_modules" / ".bin" / f"{name}.cmd"
    return tools_dir / "node" / "node_modules" / ".bin" / name


def package_version(tools_dir: Path, package: str) -> Optional[str]:
    package_json = tools_dir / "node" / "node_modules" / package / "package.json"
    try:
        data = json.loads(package_json.read_text(encoding="utf-8"))
        return str(data.get("version") or "") or None
    except (OSError, json.JSONDecodeError):
        return None


def check_semgrep(tools_dir: Path) -> Dict[str, Any]:
    path = semgrep_executable(tools_dir / "venv")
    if not path.is_file():
        found = shutil.which("semgrep")
        if found:
            return {"status": "ok", "path": found, "source": "PATH"}
        return {"status": "missing", "path": str(path)}
    result = run([str(path), "--version"])
    if result.returncode == 0:
        return {"status": "ok", "path": str(path), "version": (result.stdout or "").strip()}
    return {"status": "broken", "path": str(path), "detail": fail_detail(result)}


def check_node_tools(tools_dir: Path) -> Dict[str, Any]:
    depcruise = node_bin(tools_dir, "depcruise")
    typescript_version = package_version(tools_dir, "typescript")
    if not depcruise.is_file() or not typescript_version:
        return {
            "status": "missing",
            "path": str(depcruise),
            "typescript_version": typescript_version,
        }
    result = run([str(depcruise), "--version"])
    if result.returncode == 0:
        return {
            "status": "ok",
            "path": str(depcruise),
            "version": (result.stdout or "").strip(),
            "typescript_version": typescript_version,
        }
    return {"status": "broken", "path": str(depcruise), "detail": fail_detail(result)}


def status_document(tools_dir: Path) -> Dict[str, Any]:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tools_dir": str(tools_dir),
        "semgrep": check_semgrep(tools_dir),
        "dependency_cruiser": check_node_tools(tools_dir),
    }


def install_semgrep(tools_dir: Path) -> Dict[str, Any]:
    existing = check_semgrep(tools_dir)
    if existing["status"] == "ok":
        log(f"Semgrep already available: {existing['path']}")
        return existing
    venv_dir = tools_dir / "venv"
    venv_python = python_executable(venv_dir)
    if not venv_python.is_file():
        result = run([sys.executable, "-m", "venv", str(venv_dir)])
        if result.returncode != 0:
            raise RuntimeError(f"cannot create Semgrep virtualenv: {fail_detail(result)}")
    result = run([
        str(venv_python), "-m", "pip", "install", "--disable-pip-version-check",
        f"semgrep=={SEMGREP_VERSION}",
    ])
    if result.returncode != 0:
        raise RuntimeError(
            "Semgrep installation failed. Semgrep may not support this Python version; "
            "install Semgrep 1.187.0 with a supported Python 3.10-3.13 interpreter.\n"
            + fail_detail(result)
        )
    status = check_semgrep(tools_dir)
    if status["status"] != "ok":
        raise RuntimeError(f"Semgrep installation did not produce a working binary: {status}")
    return status


def install_node_tools(tools_dir: Path) -> Dict[str, Any]:
    existing = check_node_tools(tools_dir)
    if existing["status"] == "ok":
        log(f"dependency-cruiser already available: {existing['path']}")
        return existing
    npm = shutil.which("npm")
    if not npm:
        raise RuntimeError("npm was not found on PATH; dependency-cruiser and the TypeScript parser are mandatory")
    node_dir = tools_dir / "node"
    node_dir.mkdir(parents=True, exist_ok=True)
    package_json = node_dir / "package.json"
    if not package_json.exists():
        package_json.write_text(json.dumps({
            "name": "api-call-guardrail-scan-tools",
            "private": True,
            "description": "Pinned scan engines for api-call-guardrail",
            "dependencies": {
                "dependency-cruiser": DEPENDENCY_CRUISER_VERSION,
                "typescript": TYPESCRIPT_VERSION,
            },
        }, indent=2) + "\n", encoding="utf-8")
    result = run([
        npm, "install", "--no-audit", "--no-fund", "--prefix", str(node_dir),
        f"dependency-cruiser@{DEPENDENCY_CRUISER_VERSION}",
        f"typescript@{TYPESCRIPT_VERSION}",
    ])
    if result.returncode != 0:
        raise RuntimeError(f"dependency-cruiser installation failed:\n{fail_detail(result)}")
    status = check_node_tools(tools_dir)
    if status["status"] != "ok":
        raise RuntimeError(f"dependency-cruiser installation did not produce a working binary: {status}")
    return status


def write_status(tools_dir: Path, status: Dict[str, Any]) -> None:
    tools_dir.mkdir(parents=True, exist_ok=True)
    target = tools_dir / "status.json"
    target.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    log(f"wrote {target}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Install mandatory api-call-guardrail scan engines")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--check", action="store_true", help="check only; never install")
    parser.add_argument("--yes", action="store_true", help="confirm network installation")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"setup_scan_tools: not a directory: {root}", file=sys.stderr)
        return 1
    tools_dir = root / TOOLS_RELATIVE
    if args.check:
        status = status_document(tools_dir)
        print(json.dumps(status, indent=2))
        ready = status["semgrep"]["status"] == "ok" and status["dependency_cruiser"]["status"] == "ok"
        return 0 if ready else 1
    if not args.yes:
        print(
            "Refusing to install without --yes. This installs Semgrep 1.187.0 and "
            "dependency-cruiser 18.9.0 + TypeScript 5.9.3 under .api-guardrail/tools.",
            file=sys.stderr,
        )
        return 2
    try:
        tools_dir.mkdir(parents=True, exist_ok=True)
        log("installing mandatory scan engines (project-local; network access required)")
        install_node_tools(tools_dir)
        install_semgrep(tools_dir)
        status = status_document(tools_dir)
        write_status(tools_dir, status)
        log("scan engines ready")
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        status = status_document(tools_dir)
        status["error"] = str(exc)
        write_status(tools_dir, status)
        print(f"setup_scan_tools: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
