#!/usr/bin/env python3
"""Daily API-call counter template for the api-call-guardrail skill.

Use this module only in the disposable instrumented copy, never in the user's
original source tree. Call ``record_api_call("<provider>::<operation>")``
immediately before every outbound API attempt, including retries and failed
attempts. The dashboard sums the resulting daily ledger and never reports
per-run totals.

The module uses only the Python standard library and writes only inside
``<project>/.api-guardrail/daily/``. Never pass a request payload or a secret
value to this module.

CLI examples:
    python scripts/api_call_counter.py record --type vendor::order_detail
    python scripts/api_call_counter.py total
    python scripts/api_call_counter.py total --day 2026-11-29 --json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

MAX_TYPE_LENGTH = 200
MAX_BATCH = 1_000_000


def project_root(root: Optional[os.PathLike[str] | str] = None) -> Path:
    """Resolve the project root from an argument or API_GUARDRAIL_ROOT."""
    base = root if root is not None else os.environ.get("API_GUARDRAIL_ROOT", ".")
    return Path(base).resolve()


def local_day(when: Optional[datetime] = None) -> str:
    """Return the dashboard day key (local date, not UTC)."""
    return (when or datetime.now()).date().isoformat()


def valid_day(day: Any) -> bool:
    """Accept only a real calendar date in YYYY-MM-DD form."""
    if not isinstance(day, str):
        return False
    try:
        parsed = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        return False
    return parsed.isoformat() == day


def _valid_type(api_type: Any) -> Optional[str]:
    if not isinstance(api_type, str):
        return None
    api_type = api_type.strip()
    if not api_type or len(api_type) > MAX_TYPE_LENGTH:
        return None
    if "\n" in api_type or "\r" in api_type:
        return None
    return api_type


def _valid_count(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        count = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        count = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        count = int(value.strip())
    else:
        return None
    if count < 1 or count > MAX_BATCH:
        return None
    return count


def record_api_call(
    api_type: str,
    n: int = 1,
    root: Optional[os.PathLike[str] | str] = None,
) -> Path:
    """Append one daily-ledger line and return the ledger path.

    ``n`` is normally 1. Use a larger value only when one already-performed
    batch is recorded as a single write; every attempt still counts once.
    """
    clean_type = _valid_type(api_type)
    if clean_type is None:
        raise ValueError("api_type must be a non-empty, single-line string")
    count = _valid_count(n)
    if count is None:
        raise ValueError("n must be an integer between 1 and 1000000")

    day = local_day()
    path = project_root(root) / ".api-guardrail" / "daily" / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": clean_type,
        "n": count,
    }
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
        handle.flush()
    return path


def read_day(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, int]:
    """Return ``{api_type: actual_calls}`` for one local day."""
    day = day or local_day()
    if not valid_day(day):
        raise ValueError("day must be a real date in YYYY-MM-DD form")
    path = project_root(root) / ".api-guardrail" / "daily" / f"{day}.jsonl"
    counts: Dict[str, int] = {}
    if not path.is_file():
        return counts
    with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except (TypeError, ValueError):
                continue
            if not isinstance(row, dict):
                continue
            api_type = _valid_type(row.get("type", row.get("api_type")))
            if api_type is None:
                continue
            count = _valid_count(row.get("n", row.get("count", 1)))
            if count is None:
                continue
            counts[api_type] = counts.get(api_type, 0) + count
    return counts


def total_calls(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> int:
    """Return the actual call total for one day across every API type."""
    return sum(read_day(day=day, root=root).values())


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Daily API-call counter template")
    parser.add_argument("--root", default=None, help="project root (default: API_GUARDRAIL_ROOT or .)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    record_parser = subparsers.add_parser("record", help="append one attempt")
    record_parser.add_argument("--type", required=True, help="registered API type")
    record_parser.add_argument("--n", type=int, default=1, help="attempts represented (default: 1)")

    total_parser = subparsers.add_parser("total", help="print daily totals")
    total_parser.add_argument("--day", default=None, help="YYYY-MM-DD (default: local today)")
    total_parser.add_argument("--json", action="store_true", help="print per-type JSON")

    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            path = record_api_call(args.type, args.n, root=args.root)
            print(path)
            return 0
        day = args.day or local_day()
        counts = read_day(day=day, root=args.root)
        if args.json:
            print(json.dumps({"day": day, "counts": counts, "total": sum(counts.values())},
                             ensure_ascii=False, indent=2))
        else:
            print(f"{day}: {sum(counts.values())}")
            for api_type in sorted(counts):
                print(f"  {api_type}\t{counts[api_type]}")
        return 0
    except (OSError, ValueError) as exc:
        print(f"api_call_counter: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
