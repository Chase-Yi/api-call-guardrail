#!/usr/bin/env python3
"""Daily AI-agent tool-call counter and hard cap template.

Use this module only in the disposable instrumented copy, never in the user's
original source tree. Wrap the **central tool dispatcher** and call
``record_tool_call("<tool-name>")`` immediately before executing every tool,
including retries and failed tool executions.

An agent that calls tools in a loop is doing work twice per turn: the model
request is billable, and a tool that hits a paid API is billable again. A
model that never stops calling tools therefore keeps spending money even when
each individual tool is cheap. This module adds an in-process ceiling for the
whole tool loop:

* ``MAX_TOOL_CALLS_PER_EXECUTION = 100`` — fixed, not a setting;
* ``TOOL_BUDGET_EXIT_CODE = 102`` — the process is terminated before tool call
  101, via ``os._exit`` so a broad exception handler cannot continue;
* every tool call is recorded in ``.api-guardrail/daily/<day>.tools.jsonl``
  (or the isolated self-test ledger under ``temp/selfcheck/``), separate from
  the billable API-call ledger.

The tool-call ledger is cumulative per day, like the API ledger. The dashboard
shows tool calls separately and never adds them to API-call totals.

CLI examples:
    python scripts/tool_call_counter.py record --tool fetch_orders
    python scripts/tool_call_counter.py total
    python scripts/tool_call_counter.py total --day 2026-12-02 --json

The ``record`` CLI is a diagnostic one-shot; a guarded program must import
``record_tool_call`` so the in-process hard cap stays active.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

MAX_TOOL_NAME_LENGTH = 200
MAX_BATCH = 1_000_000

# Absolute execution ceiling for the agent tool loop. Deliberately a constant:
# a user approval for more tool calls, a bigger estimate, or a framework default
# must never raise it. Split the work into separately reviewed executions.
MAX_TOOL_CALLS_PER_EXECUTION = 100
TOOL_BUDGET_EXIT_CODE = 102

_TOOL_LOCK = threading.Lock()
_EXECUTION_TOOL_CALLS = 0


def execution_tool_call_count() -> int:
    """Return the number of tool calls reserved by this process."""
    with _TOOL_LOCK:
        return _EXECUTION_TOOL_CALLS


def remaining_tool_budget() -> int:
    """Return how many more tool calls this process may make."""
    with _TOOL_LOCK:
        return max(0, MAX_TOOL_CALLS_PER_EXECUTION - _EXECUTION_TOOL_CALLS)


def _hard_stop_for_tool_budget(attempted: int, tool_name: str) -> None:
    message = (
        f"API-GUARDRAIL TOOL HARD STOP: {MAX_TOOL_CALLS_PER_EXECUTION}-tool-call "
        f"execution budget reached; refusing tool call {attempted} "
        f"({tool_name}). The cap is fixed and cannot be raised by user approval "
        "or configuration. Split the work into separately reviewed executions.\n"
    )
    try:
        sys.stderr.write(message)
        sys.stderr.flush()
    finally:
        # os._exit is intentional: a broad ``except Exception`` in generated
        # code must not be able to continue an infinite tool loop.
        os._exit(TOOL_BUDGET_EXIT_CODE)


def _reserve_tool_budget(count: int, tool_name: str) -> None:
    global _EXECUTION_TOOL_CALLS
    with _TOOL_LOCK:
        next_total = _EXECUTION_TOOL_CALLS + count
        if next_total > MAX_TOOL_CALLS_PER_EXECUTION:
            _hard_stop_for_tool_budget(next_total, tool_name)
        _EXECUTION_TOOL_CALLS = next_total


def project_root(root: Optional[os.PathLike[str] | str] = None) -> Path:
    """Resolve the project root from an argument or API_GUARDRAIL_ROOT."""
    base = root if root is not None else os.environ.get("API_GUARDRAIL_ROOT", ".")
    return Path(base).resolve()


def self_test_enabled() -> bool:
    """Mock/local checks must never pollute the real daily ledger."""
    return os.environ.get("API_GUARDRAIL_SELF_TEST", "").strip().lower() in {"1", "true", "yes", "on"}


def tool_state_dir(root: Optional[os.PathLike[str] | str] = None) -> Path:
    base = project_root(root)
    if self_test_enabled():
        return base / ".api-guardrail" / "temp" / "selfcheck"
    return base / ".api-guardrail"


def local_day(when: Optional[datetime] = None) -> str:
    """Return the dashboard day key (local date, not UTC)."""
    return (when or datetime.now()).date().isoformat()


def valid_day(day: Any) -> bool:
    if not isinstance(day, str):
        return False
    try:
        parsed = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        return False
    return parsed.isoformat() == day


def tool_ledger_path(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> Path:
    return tool_state_dir(root) / "daily" / f"{day or local_day()}.tools.jsonl"


def _valid_tool_name(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > MAX_TOOL_NAME_LENGTH:
        return None
    if "\n" in name or "\r" in name:
        return None
    return name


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


def _append_row(path: Path, row: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
        handle.flush()
    return path


MAX_SOURCE_LENGTH = 200


def _valid_source(value: Any) -> Optional[str]:
    """Optional call-site label (``agent.py:62``); attribution only."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "\n" in text or "\r" in text:
        return None
    return text[:MAX_SOURCE_LENGTH]


def record_tool_call(
    tool_name: str,
    n: int = 1,
    root: Optional[os.PathLike[str] | str] = None,
    source: Optional[str] = None,
) -> Path:
    """Append one tool-call line and return the daily tools ledger path.

    The call is refused and the process exits with ``TOOL_BUDGET_EXIT_CODE``
    (102) when it would exceed ``MAX_TOOL_CALLS_PER_EXECUTION`` (100) tool
    calls in this process. Call this function before executing the tool.
    ``source`` is the optional call-site label used by the dashboard.
    """
    clean_name = _valid_tool_name(tool_name)
    if clean_name is None:
        raise ValueError("tool_name must be a non-empty, single-line string")
    count = _valid_count(n)
    if count is None:
        raise ValueError("n must be an integer between 1 and 1000000")

    # Reserve before touching the ledger: the tool must be stopped here.
    _reserve_tool_budget(count, clean_name)

    row: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": "tool",
        "event": "tool",
        "tool": clean_name,
        "n": count,
    }
    clean_source = _valid_source(source)
    if clean_source:
        row["source"] = clean_source
    return _append_row(tool_ledger_path(None, root), row)


def read_tool_day(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, int]:
    """Sum this day's tool calls by tool name; malformed rows are ignored."""
    if day is not None and not valid_day(day):
        return {}
    path = tool_ledger_path(day, root)
    counts: Dict[str, int] = {}
    if not path.is_file():
        return counts
    try:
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
                tool = _valid_tool_name(row.get("tool"))
                if tool is None:
                    continue
                count = _valid_count(row.get("n", 1))
                if count is None:
                    continue
                counts[tool] = counts.get(tool, 0) + count
    except OSError:
        return counts
    return counts


def total_tool_calls(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> int:
    return sum(read_tool_day(day, root).values())


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Daily AI-agent tool-call counter template")
    sub = parser.add_subparsers(dest="command", required=True)
    record = sub.add_parser("record", help="append one diagnostic tool-call row")
    record.add_argument("--tool", required=True)
    record.add_argument("--n", type=int, default=1)
    record.add_argument("--root", default=".")
    total = sub.add_parser("total", help="print tool calls for one day")
    total.add_argument("--day", default=None)
    total.add_argument("--root", default=".")
    total.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "record":
        try:
            path = record_tool_call(args.tool, args.n, args.root)
        except ValueError as exc:
            print(f"tool_call_counter: {exc}", file=sys.stderr)
            return 2
        print(str(path))
        return 0

    if args.day is not None and not valid_day(args.day):
        print("tool_call_counter: --day must be YYYY-MM-DD", file=sys.stderr)
        return 2
    day = args.day or local_day()
    counts = read_tool_day(day, args.root)
    if args.json:
        print(json.dumps({
            "day": day,
            "total": sum(counts.values()),
            "tools": counts,
            "self_test": self_test_enabled(),
            "max_tool_calls_per_execution": MAX_TOOL_CALLS_PER_EXECUTION,
            "tool_budget_exit_code": TOOL_BUDGET_EXIT_CODE,
        }, indent=2, sort_keys=True))
    else:
        print(f"day: {day}")
        print(f"tool calls: {sum(counts.values())}")
        for name, count in sorted(counts.items()):
            print(f"  {name}\t{count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
