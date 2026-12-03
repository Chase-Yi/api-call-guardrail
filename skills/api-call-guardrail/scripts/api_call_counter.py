#!/usr/bin/env python3
"""Daily API-call counter and hard-cap template for the api-call-guardrail skill.

Use this module only in the disposable instrumented copy, never in the user's
original source tree. For an ordinary per-call API, call
``record_api_call("<provider>::<operation>")`` immediately before every
outbound attempt, including retries and failed attempts.

For an LLM/token-priced call whose usage is known only after the response, use
``begin_api_call("<provider>::<operation>")`` before the request and
``finish_api_call(attempt_id, prompt_tokens=..., completion_tokens=...,
token_source="actual")`` after the response. The start event counts the
attempt; the finish event attaches response usage to the same row without
counting it again. A failed request still calls ``finish_api_call`` with
``status="failed"`` and remains counted.

The dashboard sums the resulting daily ledger and never reports per-run
totals.

Every instrumented process also gets an **unconditional 100-call execution
budget**. The 101st attempt is refused before the ledger is written and the
process is terminated with ``CALL_BUDGET_EXIT_CODE``. This ceiling is a safety
floor for unknown prices: user approval, configuration, or a larger estimate
cannot raise it. A program that needs more than 100 calls must be split into
separately reviewed executions; the instrumented execution still stops at 100.
The cap is shared by every API type in the process and includes retries and
failed attempts.

The module uses only the Python standard library and writes only inside
``<project>/.api-guardrail/`` (the daily ledger, or the isolated self-test
ledger under ``temp/selfcheck/``). Never pass a request payload or a secret
value to this module.

CLI examples:
    python scripts/api_call_counter.py record --type vendor::order_detail
    python scripts/api_call_counter.py record --type llm::chat_completion \
        --prompt-tokens 1200 --completion-tokens 300 --token-source actual
    python scripts/api_call_counter.py total
    python scripts/api_call_counter.py total --day 2026-11-29 --json

The ``record`` CLI is a diagnostic one-shot; a guarded program must import
``record_api_call`` so the in-process 100-call budget stays active.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

MAX_TYPE_LENGTH = 200
MAX_BATCH = 1_000_000
MAX_TOKENS = 1_000_000_000
TOKEN_SOURCES = {"actual", "estimated"}

# Absolute execution ceiling. This is deliberately a constant, not a setting:
# approval for "a few hundred calls" must never lift the cap for an execution
# whose per-call price is unknown.
MAX_CALLS_PER_EXECUTION = 100
CALL_BUDGET_EXIT_CODE = 101

_BUDGET_LOCK = threading.Lock()
_EXECUTION_CALLS = 0
_PENDING_LOCK = threading.Lock()
_PENDING_ATTEMPTS: Dict[str, Dict[str, Any]] = {}


def execution_call_count() -> int:
    """Return the number of API attempts reserved by this process."""
    with _BUDGET_LOCK:
        return _EXECUTION_CALLS


def remaining_call_budget() -> int:
    """Return how many more attempts this process may make before the hard stop."""
    with _BUDGET_LOCK:
        return max(0, MAX_CALLS_PER_EXECUTION - _EXECUTION_CALLS)


def _hard_stop_for_budget(attempted: int) -> None:
    """Terminate the process before the request that would exceed the cap."""
    message = (
        f"API-GUARDRAIL HARD STOP: {MAX_CALLS_PER_EXECUTION}-call execution budget reached; "
        f"refusing attempt {attempted}. The cap is fixed and cannot be raised by user "
        "approval or configuration. Split the work into separately reviewed executions.\n"
    )
    try:
        sys.stderr.write(message)
        sys.stderr.flush()
    finally:
        # os._exit is intentional: a broad ``except Exception`` or ``except BaseException``
        # in generated code must not be able to continue past the paid-call ceiling.
        os._exit(CALL_BUDGET_EXIT_CODE)


def _reserve_execution_budget(count: int) -> None:
    """Reserve attempts or terminate before the request that breaks the ceiling."""
    global _EXECUTION_CALLS
    with _BUDGET_LOCK:
        next_total = _EXECUTION_CALLS + count
        if next_total > MAX_CALLS_PER_EXECUTION:
            _hard_stop_for_budget(next_total)
        _EXECUTION_CALLS = next_total


def project_root(root: Optional[os.PathLike[str] | str] = None) -> Path:
    """Resolve the project root from an argument or API_GUARDRAIL_ROOT."""
    base = root if root is not None else os.environ.get("API_GUARDRAIL_ROOT", ".")
    return Path(base).resolve()


def self_test_enabled() -> bool:
    """Mock/local checks must never pollute the real daily billable ledger."""
    return os.environ.get("API_GUARDRAIL_SELF_TEST", "").strip().lower() in {"1", "true", "yes", "on"}


def state_dir(root: Optional[os.PathLike[str] | str] = None) -> Path:
    base = project_root(root)
    if self_test_enabled():
        return base / ".api-guardrail" / "temp" / "selfcheck"
    return base / ".api-guardrail"


def ledger_path(day: Optional[str] = None, root: Optional[os.PathLike[str] | str] = None) -> Path:
    return state_dir(root) / "daily" / f"{day or local_day()}.jsonl"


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


def _valid_tokens(value: Any) -> Optional[int]:
    if value is None:
        return None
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
    if count < 0 or count > MAX_TOKENS:
        return None
    return count


def _valid_attempt_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    attempt_id = value.strip()
    if not attempt_id or len(attempt_id) > 100:
        return None
    if any(not (char.isalnum() or char in "-_") for char in attempt_id):
        return None
    return attempt_id


def _append_row(path: Path, row: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
        handle.flush()
    return path


MAX_SOURCE_LENGTH = 200


def _valid_source(source: Optional[str]) -> Optional[str]:
    """Normalize an optional call-site label such as ``llm_chat.py:26``.

    The label is attribution metadata only (never a secret and never a price).
    Invalid values are dropped so counting and the hard ceiling never depend on
    it; a long label is truncated instead of losing the call row.
    """
    if source is None:
        return None
    if not isinstance(source, str):
        return None
    text = source.strip()
    if not text or "\n" in text or "\r" in text:
        return None
    return text[:MAX_SOURCE_LENGTH]


def _valid_token_fields(
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    token_source: Optional[str],
) -> tuple[Optional[int], Optional[int], Optional[str]]:
    prompt = _valid_tokens(prompt_tokens)
    completion = _valid_tokens(completion_tokens)
    if prompt_tokens is not None and prompt is None:
        raise ValueError("prompt_tokens must be a non-negative integer")
    if completion_tokens is not None and completion is None:
        raise ValueError("completion_tokens must be a non-negative integer")
    if token_source is not None and token_source not in TOKEN_SOURCES:
        raise ValueError("token_source must be actual or estimated")
    if token_source is not None and (prompt is None or completion is None):
        raise ValueError("token_source requires both prompt_tokens and completion_tokens")
    return prompt, completion, token_source


def record_api_call(
    api_type: str,
    n: int = 1,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    token_source: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
    source: Optional[str] = None,
) -> Path:
    """Append one daily-ledger line and return the ledger path.

    ``n`` is normally 1. Use a larger value only when one batch is recorded as
    a single write; every attempt still counts once. For LLM calls whose usage
    is only known after the response, use ``begin_api_call`` before the request
    and ``finish_api_call`` after it instead of this one-shot helper.

    ``source`` is the optional call-site label (``llm_chat.py:26``). The
    dashboard uses it to show which file produced the count; it never changes
    how the call is counted or how the hard ceiling is enforced.

    The call is refused and the process exits with ``CALL_BUDGET_EXIT_CODE``
    when it would exceed ``MAX_CALLS_PER_EXECUTION`` (100) attempts in this
    process. Call this function before sending the request, never after.
    """
    clean_type = _valid_type(api_type)
    if clean_type is None:
        raise ValueError("api_type must be a non-empty, single-line string")
    count = _valid_count(n)
    if count is None:
        raise ValueError("n must be an integer between 1 and 1000000")
    prompt, completion, token_source = _valid_token_fields(
        prompt_tokens, completion_tokens, token_source
    )

    # Reserve before touching the ledger: the request must be stopped here, before
    # any caller can send the 101st outbound attempt.
    _reserve_execution_budget(count)

    day = local_day()
    path = ledger_path(day, root)
    row: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": clean_type,
        "n": count,
    }
    clean_source = _valid_source(source)
    if clean_source:
        row["source"] = clean_source
    if prompt is not None:
        row["prompt_tokens"] = prompt
    if completion is not None:
        row["completion_tokens"] = completion
    if token_source is not None:
        row["token_source"] = token_source
    return _append_row(path, row)


def begin_api_call(
    api_type: str,
    n: int = 1,
    root: Optional[os.PathLike[str] | str] = None,
    source: Optional[str] = None,
) -> str:
    """Reserve and count one attempt before an outbound request.

    Returns an ``attempt_id`` that must be passed to ``finish_api_call`` after
    the response (or failure) so token usage can be attached to the same
    attempt without counting it twice. The 100-call execution ceiling applies
    here, before the request is sent. ``source`` is the optional call-site
    label (``llm_chat.py:26``) used by the dashboard for attribution.
    """
    clean_type = _valid_type(api_type)
    if clean_type is None:
        raise ValueError("api_type must be a non-empty, single-line string")
    count = _valid_count(n)
    if count is None:
        raise ValueError("n must be an integer between 1 and 1000000")

    _reserve_execution_budget(count)
    attempt_id = uuid.uuid4().hex
    path = ledger_path(local_day(), root)
    row: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": clean_type,
        "n": count,
        "event": "start",
        "attempt_id": attempt_id,
    }
    clean_source = _valid_source(source)
    if clean_source:
        row["source"] = clean_source
    _append_row(path, row)
    with _PENDING_LOCK:
        _PENDING_ATTEMPTS[attempt_id] = {
            "type": clean_type,
            "n": count,
            "path": path,
        }
    return attempt_id


def finish_api_call(
    attempt_id: str,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    token_source: Optional[str] = None,
    status: str = "ok",
) -> Path:
    """Attach response-side usage or failure status to a started attempt.

    This appends a ``finish`` event; it never increments the call count again.
    Use provider usage when available and set ``token_source="actual"``; use
    ``api_price.estimate_tokens`` when usage is unavailable and set
    ``token_source="estimated"``. A failed request still counts as one attempt.
    """
    clean_id = _valid_attempt_id(attempt_id)
    if clean_id is None:
        raise ValueError("attempt_id must be a safe identifier")
    if not isinstance(status, str) or not status.strip() or len(status) > 40:
        raise ValueError("status must be a short single-line string")
    status = status.strip()
    if "\n" in status or "\r" in status:
        raise ValueError("status must be a short single-line string")
    prompt, completion, token_source = _valid_token_fields(
        prompt_tokens, completion_tokens, token_source
    )

    with _PENDING_LOCK:
        pending = _PENDING_ATTEMPTS.get(clean_id)
        if pending is None:
            raise ValueError("unknown attempt_id; begin and finish must run in the same process")
        path = pending["path"]
    row: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": pending["type"],
        "attempt_id": clean_id,
        "event": "finish",
        "status": status,
    }
    if prompt is not None:
        row["prompt_tokens"] = prompt
    if completion is not None:
        row["completion_tokens"] = completion
    if token_source is not None:
        row["token_source"] = token_source
    result = _append_row(path, row)
    with _PENDING_LOCK:
        _PENDING_ATTEMPTS.pop(clean_id, None)
    return result


def _new_usage_item() -> Dict[str, Any]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "has_tokens": False,
        "token_source": "",
        "has_actual": False,
        "has_estimated": False,
    }


def _add_tokens(item: Dict[str, Any], row: Dict[str, Any], count: int) -> None:
    for field in ("prompt_tokens", "completion_tokens"):
        raw_tokens = row.get(field)
        tokens = _valid_tokens(raw_tokens)
        if raw_tokens is not None and tokens is not None:
            # Token fields are per attempt; a batch row with n>1 totals n*x tokens.
            item[field] += tokens * count
            item["has_tokens"] = True
    source = row.get("token_source")
    if source in TOKEN_SOURCES:
        item[f"has_{source}"] = True
        item["token_source"] = "mixed" if item["has_actual"] and item["has_estimated"] else source


def read_usage(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, Dict[str, Any]]:
    """Return calls and optional LLM token usage per API type for one day.

    Ledger rows may be one-shot records (no ``event``) or two-phase
    ``start``/``finish`` events. Only ``start`` rows count as calls; a
    ``finish`` row attaches response-side token usage to its ``start`` row.
    """
    day = day or local_day()
    if not valid_day(day):
        raise ValueError("day must be a real date in YYYY-MM-DD form")
    path = ledger_path(day, root)
    usage: Dict[str, Dict[str, Any]] = {}
    attempts: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return usage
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
            event = row.get("event")
            if event == "finish":
                attempt_id = _valid_attempt_id(row.get("attempt_id"))
                started = attempts.get(attempt_id) if attempt_id else None
                if started is None:
                    continue
                item = usage.setdefault(started["type"], _new_usage_item())
                _add_tokens(item, row, int(started["n"]))
                continue
            api_type = _valid_type(row.get("type", row.get("api_type")))
            if api_type is None:
                continue
            count = _valid_count(row.get("n", row.get("count", 1)))
            if count is None:
                continue
            item = usage.setdefault(api_type, _new_usage_item())
            item["calls"] += count
            if event == "start":
                attempt_id = _valid_attempt_id(row.get("attempt_id"))
                if attempt_id is not None:
                    attempts[attempt_id] = {"type": api_type, "n": count}
                continue
            # Legacy one-shot row: count and token usage have the same shape.
            _add_tokens(item, row, count)
    return usage


def read_day(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, int]:
    """Return ``{api_type: actual_calls}`` for one local day."""
    usage = read_usage(day=day, root=root)
    return {api_type: item["calls"] for api_type, item in usage.items()}


def total_calls(
    day: Optional[str] = None,
    root: Optional[os.PathLike[str] | str] = None,
) -> int:
    """Return the actual call total for one day across every API type."""
    return sum(read_day(day=day, root=root).values())


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Daily API-call counter template")
    parser.add_argument("--root", default=None, help="project root (default: API_GUARDRAIL_ROOT or .)")
    parser.add_argument("--self-test", action="store_true", help="write/read the self-test ledger under .api-guardrail/temp/selfcheck")
    subparsers = parser.add_subparsers(dest="command", required=True)

    record_parser = subparsers.add_parser("record", help="append one attempt")
    record_parser.add_argument("--type", required=True, help="registered API type")
    record_parser.add_argument("--n", type=int, default=1, help="attempts represented (default: 1)")
    record_parser.add_argument("--prompt-tokens", type=int, default=None, help="LLM input tokens")
    record_parser.add_argument("--completion-tokens", type=int, default=None, help="LLM output tokens")
    record_parser.add_argument("--token-source", choices=sorted(TOKEN_SOURCES), default=None,
                               help="whether token counts are actual or estimated")
    record_parser.add_argument("--source", default=None,
                               help="optional call-site label, e.g. llm_chat.py:26")

    total_parser = subparsers.add_parser("total", help="print daily totals")
    total_parser.add_argument("--day", default=None, help="YYYY-MM-DD (default: local today)")
    total_parser.add_argument("--json", action="store_true", help="print per-type JSON")

    args = parser.parse_args(argv)
    if args.self_test:
        os.environ["API_GUARDRAIL_SELF_TEST"] = "1"
    try:
        if args.command == "record":
            path = record_api_call(
                args.type,
                args.n,
                prompt_tokens=args.prompt_tokens,
                completion_tokens=args.completion_tokens,
                token_source=args.token_source,
                root=args.root,
                source=args.source,
            )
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
