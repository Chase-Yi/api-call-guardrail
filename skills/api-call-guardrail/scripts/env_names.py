#!/usr/bin/env python3
"""Names-only environment file reader for api-call-guardrail.

This is the only approved way for the coding agent to inspect env files. It
reads each file line by line, discards every value on the same line, and
returns only variable names, file paths, and line numbers. Values never enter
the result, stdout, stderr, logs, or an exception message.

Usage:
    python scripts/env_names.py --root . --json
    python scripts/env_names.py --root . --files .env .env.local --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from scan_policy import EXCLUDED_DIR_NAMES, canonical_path, is_excluded_path

MAX_ENV_FILE_BYTES = 2 * 1024 * 1024
ENV_DECL_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
SECRET_ISOLATION = {
    "env_values_emitted": False,
    "env_names_only": True,
    "env_files_read_line_by_line": True,
    "env_file_contents_in_report": False,
    "scan_network_access": False,
}


def iter_env_files(root: Path) -> Tuple[List[Path], List[str]]:
    """Find project env files without reading any of their contents."""
    env_files: List[Path] = []
    notes: List[str] = []
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name for name in dirnames
            if name not in EXCLUDED_DIR_NAMES
            and not is_excluded_path(Path(current) / name, root)
        ]
        for filename in filenames:
            if not filename.startswith(".env"):
                continue
            path = Path(current) / filename
            if is_excluded_path(path, root):
                continue
            try:
                if path.stat().st_size > MAX_ENV_FILE_BYTES:
                    notes.append(f"skipped large env file: {path}")
                    continue
            except OSError:
                continue
            env_files.append(path)
    return env_files, notes


def read_env_declarations(paths: Sequence[Path]) -> List[Dict[str, Any]]:
    """Return declaration names and locations only; values are discarded."""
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
    declarations.sort(key=lambda item: (item["file"], item["line"], item["name"]))
    return declarations


def read_env_names(root: Path, files: Optional[Sequence[Path]] = None) -> Dict[str, Any]:
    """Read env files and return key names only.

    Call this function instead of opening ``.env`` files directly. The return
    value is safe to print, store, or send to the model: it contains names,
    paths, and line numbers, but no values.
    """
    root = Path(root).resolve()
    notes: List[str] = []
    if files is None:
        env_files, notes = iter_env_files(root)
    else:
        env_files = []
        for item in files:
            path = Path(item)
            if not path.is_absolute():
                path = root / path
            path = canonical_path(path)
            if (
                path.name.startswith(".env")
                and path.is_file()
                and not is_excluded_path(path, root)
            ):
                env_files.append(path)
    return {
        "root": str(root),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "env_files_scanned": len(env_files),
        "env_declarations": read_env_declarations(env_files),
        "secret_isolation": dict(SECRET_ISOLATION),
        "notes": notes,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read env files as key names only")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--files", nargs="*", default=None, help="read only these env files")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"env_names: not a directory: {root}", file=sys.stderr)
        return 1
    result = read_env_names(root, args.files)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"env files scanned: {result['env_files_scanned']} (names only; values never read into output)")
    if not result["env_declarations"]:
        print("  none found")
    for item in result["env_declarations"]:
        print(f"  {item['name']}\t{item['file']}:{item['line']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
