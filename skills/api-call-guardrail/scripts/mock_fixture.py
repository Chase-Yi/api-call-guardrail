#!/usr/bin/env python3
"""Preflight and atomically store sanitized mock fixtures.

The production-key recommendation is "one real call, then mock". A failed
fixture write must never force a second production call, so this helper:

  * preflights the fixture destinations before the verification call;
  * writes a temp file, fsyncs it, and atomically replaces the target;
  * retries with backoff and falls back to ``.api-guardrail/temp/mocks`` and
    then the OS temp directory;
  * verifies the bytes read back and parses the stored JSON;
  * optionally applies a generic sanitizer (sensitive headers/tokens and
    secret-like strings) while preserving token-usage fields such as
    ``prompt_tokens`` / ``completion_tokens``.

Usage:

  python scripts/mock_fixture.py preflight --root .
  python scripts/mock_fixture.py save --root . --name chat-verification.json \
      --input .api-guardrail/temp/verification-response.json --sanitize --json

Exit codes: 0 saved/ready, 2 invalid input or no writable destination.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_STRING_CHARS = 20_000
MAX_LIST_ITEMS = 10_000
REDACTED = "<redacted>"

# Match sensitive key names without destroying usage fields such as
# prompt_tokens / completion_tokens / total_tokens.
SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|[-_])(?:authorization|proxy[-_]?authorization|cookie|set[-_]?cookie|"
    r"api[-_]?key|apikey|client[-_]?secret|secret|password|passwd|credential|"
    r"private[-_]?key|access[-_]?token|refresh[-_]?token|id[-_]?token|auth[-_]?token|"
    r"session[-_]?id)(?:$|[-_])"
)
SECRET_VALUE_RE = re.compile(
    r"(?i)(?:sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{12,}|\b[A-Fa-f0-9]{32,}\b"
)
BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")


def log(message: str) -> None:
    print(f"[api-call-guardrail] {message}", file=sys.stderr, flush=True)


def sanitize(value: Any, depth: int = 0) -> Any:
    """Best-effort redaction; the response must still be reviewed by the user."""
    if depth > 20:
        return "<truncated-depth>"
    if isinstance(value, dict):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and SENSITIVE_KEY_RE.search(key):
                result[key] = REDACTED
            else:
                result[key] = sanitize(item, depth + 1)
        return result
    if isinstance(value, list):
        return [sanitize(item, depth + 1) for item in value[:MAX_LIST_ITEMS]]
    if isinstance(value, str):
        text = SECRET_VALUE_RE.sub(REDACTED, value)
        text = BEARER_RE.sub("Bearer " + REDACTED, text)
        return text[:MAX_STRING_CHARS]
    return value


def candidate_dirs(root: Path) -> List[Path]:
    return [
        root / ".api-guardrail" / "mocks",
        root / ".api-guardrail" / "temp" / "mocks",
        Path(tempfile.gettempdir()) / "api-call-guardrail-mocks",
    ]


def valid_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValueError("fixture name must not be empty")
    if len(cleaned) > 120:
        raise ValueError("fixture name is too long")
    if cleaned != Path(cleaned).name or cleaned in {".", ".."} or ".." in cleaned:
        raise ValueError("fixture name must be a plain file name without directories")
    if not cleaned.lower().endswith(".json"):
        cleaned += ".json"
    return cleaned


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write(target: Path, data: bytes, retries: int = 3) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    last: Optional[OSError] = None
    for attempt in range(retries):
        temporary = target.with_name(f".{target.name}.{os.getpid()}.{attempt}.tmp")
        try:
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            if os.name != "nt":
                try:
                    directory_fd = os.open(str(target.parent), os.O_RDONLY)
                except OSError:
                    directory_fd = -1
                if directory_fd >= 0:
                    try:
                        # Best-effort only: some filesystems (including some
                        # macOS/Linux configurations) reject fsync on a directory.
                        try:
                            os.fsync(directory_fd)
                        except OSError:
                            pass
                    finally:
                        os.close(directory_fd)
            return
        except OSError as exc:
            last = exc
            try:
                temporary.unlink()
            except OSError:
                pass
            time.sleep(0.1 * (2 ** attempt))
    raise last if last is not None else OSError("cannot write fixture")


def verify_stored(target: Path, expected: bytes) -> None:
    stored = target.read_bytes()
    if sha256(stored) != sha256(expected):
        raise OSError(f"fixture read-back hash mismatch: {target}")
    json.loads(stored.decode("utf-8-sig"))


def preflight(root: Path) -> int:
    results: List[Dict[str, Any]] = []
    for directory in candidate_dirs(root):
        probe = directory / f".preflight-{os.getpid()}.tmp"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with probe.open("wb") as handle:
                handle.write(b"ok")
                handle.flush()
                os.fsync(handle.fileno())
            probe.unlink()
            results.append({"dir": str(directory), "ok": True})
        except OSError as exc:
            results.append({"dir": str(directory), "ok": False, "error": str(exc)})
            try:
                probe.unlink()
            except OSError:
                pass
    writable = [item for item in results if item["ok"]]
    payload = {
        "status": "ok" if writable else "failed",
        "primary": results[0],
        "writable": writable,
        "destinations": results,
    }
    print(json.dumps(payload, indent=2))
    if not writable:
        log("no writable mock-fixture destination; do not start the production call")
        return 2
    if not results[0]["ok"]:
        log("primary mocks directory is not writable; a fallback will be used")
    return 0


def save(root: Path, name: str, input_path: Path, do_sanitize: bool) -> int:
    try:
        file_name = valid_name(name)
    except ValueError as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
        return 2
    try:
        raw = input_path.read_bytes()
    except OSError as exc:
        print(json.dumps({"status": "failed", "error": f"cannot read input: {exc}"}, indent=2))
        return 2
    if len(raw) > MAX_INPUT_BYTES:
        print(json.dumps({"status": "failed", "error": "input exceeds 8 MB"}, indent=2))
        return 2
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "failed", "error": f"input is not JSON: {exc}"}, indent=2))
        return 2
    if do_sanitize:
        payload = sanitize(payload)
    data = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"

    attempts: List[Dict[str, Any]] = []
    for index, directory in enumerate(candidate_dirs(root)):
        target = directory / file_name
        try:
            atomic_write(target, data)
            verify_stored(target, data)
            result = {
                "status": "saved",
                "path": str(target),
                "fallback": index > 0,
                "sanitized": bool(do_sanitize),
                "bytes": len(data),
                "sha256": sha256(data),
                "attempts": attempts,
            }
            print(json.dumps(result, indent=2))
            log(f"saved mock fixture: {target}")
            return 0
        except OSError as exc:
            attempts.append({"dir": str(directory), "error": str(exc)})
            log(f"cannot save fixture in {directory}: {exc}")

    print(json.dumps({"status": "failed", "error": "all destinations failed", "attempts": attempts}, indent=2))
    log("fixture save failed; keep the sanitized payload/temp file and retry. Do not call production again.")
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Preflight and save sanitized mock fixtures")
    parser.add_argument("command", choices=["preflight", "save"])
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--name", default="verification-fixture.json", help="fixture file name")
    parser.add_argument("--input", default=None, help="sanitized JSON file to store (save only)")
    parser.add_argument("--sanitize", action="store_true", help="apply generic redaction before saving")
    parser.add_argument("--json", action="store_true", help="accepted for compatibility; output is JSON")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(json.dumps({"status": "failed", "error": f"not a directory: {root}"}, indent=2))
        return 2
    if args.command == "preflight":
        return preflight(root)
    if not args.input:
        print(json.dumps({"status": "failed", "error": "--input is required for save"}, indent=2))
        return 2
    return save(root, args.name, Path(args.input), args.sanitize)


if __name__ == "__main__":
    raise SystemExit(main())
