#!/usr/bin/env python3
"""Local daily API-call dashboard template.

This is one of the code templates shipped in the skill's ``scripts/`` folder. It
uses the Python standard library only and binds to 127.0.0.1. The coding agent may
change the HTML or add columns for a project, but should keep the daily
aggregation and the registry fields.

Data read:
  .api-guardrail/registry.json  (API types + every call site, tool-loop findings,
                                  per-tool billing answers in tool_billing_checks, and
                                  run_focus: which target the user asked to run)
  .api-guardrail/daily/YYYY-MM-DD.jsonl  (optional per-row ``source`` = file:line)
  .api-guardrail/daily/YYYY-MM-DD.tools.jsonl
  .api-guardrail/scan/latest.json  (confirmed call candidates + agent tool loops)

Views: **API calls** is one row per source (file:line) and never contains tool-loop
text; **LLM tool calls** is one card per risk point and never contains API counts.
Rows in the run-focus target are listed first; other files follow.

Run after every guarded program:
  python scripts/dashboard_template.py --root . --reuse
``--reuse`` returns immediately: it opens a running dashboard or starts a detached
background process, waits for its health endpoint, and opens the browser. ``--stop``
terminates the dashboard for this project. ``--no-open`` is for automated tests only and
is rejected unless ``--self-test`` or ``API_GUARDRAIL_TEST_MODE=1`` is active.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from api_price import llm_cost_from_tokens, per_call_cost

DEFAULT_PORT = 8787
DEFAULT_SELF_TEST_PORT = 8788
MAX_BODY = 64 * 1024
TEST_MODE_ENV = "API_GUARDRAIL_TEST_MODE"
# Never send 127.0.0.1 health probes through an HTTP proxy.
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
RISK_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "UNKNOWN": 4}
WRITE_LOCK = threading.Lock()


def today_local() -> str:
    return datetime.now().date().isoformat()


def read_json(path: Path, default: Any) -> Any:
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            value = json.load(handle)
        return value
    except (OSError, ValueError, TypeError):
        return default


def finite_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def valid_day(value: Any) -> bool:
    if not isinstance(value, str) or not DAY_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def parse_review_time(value: Any) -> Optional[float]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def core_file_mtime(root: Path, core_logic: Any) -> Optional[float]:
    if not isinstance(core_logic, str) or not core_logic.strip():
        return None
    raw = core_logic.strip()
    location = re.match(r"^(.+?):\d+(?:-\d+)?$", raw)
    if location:
        raw = location.group(1).strip()
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    try:
        return candidate.stat().st_mtime
    except OSError:
        return None


def risk_review_status(
    root: Path,
    core_logic: Any,
    reviewed_at: Any,
    evidence: Any = None,
) -> Tuple[bool, str]:
    """Return (is_stale, reason) for the risk review metadata."""
    reviewed_ts = parse_review_time(reviewed_at)
    if reviewed_ts is None:
        return True, "risk review time missing; revalidate"
    mtimes = []
    core_mtime = core_file_mtime(root, core_logic)
    if core_mtime is not None:
        mtimes.append(core_mtime)
    if isinstance(evidence, dict):
        watched = evidence.get("files")
        if isinstance(watched, list):
            for item in watched:
                mtime = core_file_mtime(root, item)
                if mtime is not None:
                    mtimes.append(mtime)
    if not mtimes:
        return True, "watched files not found; revalidate"
    if max(mtimes) > reviewed_ts + 1:
        return True, "watched file changed after review"
    return False, ""


def registry_path(root: Path) -> Path:
    return root / ".api-guardrail" / "registry.json"


def _norm_location(value: Any) -> str:
    """Normalize a file / ``file:line`` label for display and matching."""
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _split_file_line(value: Any) -> Tuple[str, Optional[int]]:
    """Split ``src/llm_chat.py:26`` or ``src/llm_chat.py:107-132``."""
    text = _norm_location(value)
    match = re.match(r"^(.*?):(\d+)(?:-\d+)?$", text)
    if not match:
        return text, None
    return match.group(1), int(match.group(2))


def _parse_run_focus(value: Any) -> Dict[str, Any]:
    """Read ``registry.run_focus``: which target the user asked to run.

    ``scope`` is ``file`` (one entrypoint), ``files`` (several named targets),
    or ``project`` (the whole program/test suite). The dashboard only uses it
    for ordering and for labelling sources; it never changes counts.
    """
    if not isinstance(value, dict):
        return {}
    scope = str(value.get("scope") or "").strip().lower()
    if scope not in {"file", "files", "project"}:
        scope = ""
    raw_files = value.get("files")
    files = [
        _norm_location(item)
        for item in raw_files if isinstance(item, str) and item.strip()
    ] if isinstance(raw_files, list) else []
    entrypoint = _norm_location(value.get("entrypoint"))
    if entrypoint and entrypoint not in files:
        files.insert(0, entrypoint)
    if scope == "project":
        files = []
    return {
        "scope": scope,
        "entrypoint": entrypoint,
        "files": files,
        "command": str(value.get("command") or "")[:300],
        "requested_at": str(value.get("requested_at") or ""),
        "note": str(value.get("note") or "")[:300],
    }


def _same_file(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return (
        left == right
        or left.endswith("/" + right)
        or right.endswith("/" + left)
    )


def _focus_hit(file_display: Any, focus_files: List[str], line: Optional[int] = None) -> bool:
    """True when a site belongs to the file(s) the user asked to run."""
    target, target_line = _split_file_line(file_display)
    if not target or not focus_files:
        return False
    for item in focus_files:
        focus_file, focus_line = _split_file_line(item)
        if not focus_file:
            continue
        if target != focus_file and not target.endswith("/" + focus_file) and not focus_file.endswith("/" + target):
            continue
        if focus_line is not None and line is not None and focus_line != line:
            # A focus of ``file:line`` only matches that exact site; a focus of
            # a plain file matches every site in the file.
            continue
        return True
    return False


def ledger_path(root: Path, day: str, self_test: bool = False) -> Path:
    base = root / ".api-guardrail"
    if self_test:
        return base / "temp" / "selfcheck" / "daily" / f"{day}.jsonl"
    return base / "daily" / f"{day}.jsonl"


def tool_ledger_path(root: Path, day: str, self_test: bool = False) -> Path:
    """Daily tool-call ledger, kept separate from the billable API ledger."""
    base = root / ".api-guardrail"
    if self_test:
        return base / "temp" / "selfcheck" / "daily" / f"{day}.tools.jsonl"
    return base / "daily" / f"{day}.tools.jsonl"


def load_registry(root: Path) -> Dict[str, Any]:
    raw = read_json(registry_path(root), {})
    if not isinstance(raw, dict):
        raw = {}
    key_map: Dict[str, Dict[str, Any]] = {}
    raw_keys = raw.get("keys")
    if isinstance(raw_keys, list):
        for item in raw_keys:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            key_map[name.strip()] = {
                "environment": str(item.get("environment") or "unknown").strip().lower(),
                "declared_at": str(item.get("declared_at") or ""),
            }
    api_map: Dict[str, Dict[str, Any]] = {}
    raw_calls = raw.get("api_calls")
    if isinstance(raw_calls, list):
        for item in raw_calls:
            if not isinstance(item, dict):
                continue
            api_type = item.get("type")
            if not isinstance(api_type, str) or not api_type.strip():
                continue
            api_type = api_type.strip()
            price_raw = item.get("price")
            pricing_mode = str(item.get("pricing_mode") or "").strip().lower()
            if not pricing_mode and isinstance(price_raw, dict):
                pricing_mode = str(price_raw.get("mode") or "").strip().lower()
            if not pricing_mode and isinstance(price_raw, dict):
                if "input_per_million" in price_raw or "output_per_million" in price_raw:
                    pricing_mode = "llm_tokens"
            if pricing_mode not in {"per_call", "llm_tokens"}:
                pricing_mode = "per_call"
            price: Optional[Dict[str, Any]] = None
            if isinstance(price_raw, dict):
                unit = price_raw.get("unit")
                unit_text = " ".join(unit.split())[:40] if isinstance(unit, str) else ""
                if pricing_mode == "llm_tokens":
                    input_price = finite_number(price_raw.get("input_per_million"))
                    output_price = finite_number(price_raw.get("output_per_million"))
                    if input_price is not None and output_price is not None and unit_text:
                        price = {
                            "unit": unit_text,
                            "input_per_million": input_price,
                            "output_per_million": output_price,
                        }
                else:
                    amount = finite_number(price_raw.get("amount"))
                    if amount is not None and unit_text:
                        price = {
                            "amount": amount,
                            "unit": unit_text,
                            "per": str(price_raw.get("per") or "call")[:40],
                        }
            risk = str(item.get("risk") or "UNKNOWN").strip().upper()
            if risk not in RISK_ORDER:
                risk = "UNKNOWN"
            evidence = item.get("risk_evidence")
            additional = item.get("additional_call_sites")
            api_map[api_type] = {
                "type": api_type,
                "core_logic": str(item.get("core_logic") or ""),
                "additional_call_sites": [
                    str(site) for site in additional if isinstance(site, str) and site.strip()
                ] if isinstance(additional, list) else [],
                "risk": risk,
                "risk_reason": str(item.get("risk_reason") or ""),
                "risk_reviewed_at": str(item.get("risk_reviewed_at") or ""),
                "risk_evidence": evidence if isinstance(evidence, dict) else {},
                "key": str(item.get("key") or ""),
                "pricing_mode": pricing_mode,
                "price": price,
                "price_discovery": (
                    item.get("price_discovery") if isinstance(item.get("price_discovery"), dict) else {}
                ),
            }
    policy = raw.get("policy")
    if not isinstance(policy, dict):
        policy = {}
    scan_raw = raw.get("scan")
    scan = scan_raw if isinstance(scan_raw, dict) else {}
    agent_tool_raw = raw.get("agent_tool_calls")
    run_focus = _parse_run_focus(raw.get("run_focus"))
    billing_checks: List[Dict[str, Any]] = []
    raw_checks = raw.get("tool_billing_checks")
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict):
                continue
            loop = _norm_location(item.get("loop"))
            tool = str(item.get("tool") or "").strip()
            if not loop or not tool:
                continue
            billing = str(item.get("billing") or "").strip().lower()
            if billing not in {"paid", "free", "unknown"}:
                billing = ""
            billing_checks.append({
                "loop": loop,
                "tool": tool[:200],
                "handler": _norm_location(item.get("handler"))[:300],
                "billing": billing,
                "api_type": str(item.get("api_type") or "").strip()[:200],
                "asked_at": str(item.get("asked_at") or "")[:60],
                "source": str(item.get("source") or "user")[:40],
            })
    return {
        "present": registry_path(root).is_file(),
        "keys": key_map,
        "api_calls": api_map,
        "agent_tool_calls": agent_tool_raw if isinstance(agent_tool_raw, list) else [],
        "run_focus": run_focus,
        "tool_billing_checks": billing_checks,
        "policy": policy,
        "scan": {
            "last_scan_at": str(scan.get("last_scan_at") or ""),
            "last_full_scan_at": str(scan.get("last_full_scan_at") or ""),
            "last_pre_run_scan_at": str(scan.get("last_pre_run_scan_at") or ""),
            "status": str(scan.get("status") or "missing"),
            "report": str(scan.get("report") or ""),
            "candidate_count": scan.get("candidate_count"),
            "confirmed_count": scan.get("confirmed_count"),
            "changed_files": scan.get("changed_files") if isinstance(scan.get("changed_files"), list) else [],
            "agent_tool_status": str(scan.get("agent_tool_status") or "missing"),
            "agent_tool_sites": scan.get("agent_tool_sites"),
            "agent_tool_unbounded": scan.get("agent_tool_unbounded"),
            "agent_tool_paid_without_limit": scan.get("agent_tool_paid_without_limit"),
            "agent_tool_definitions": scan.get("agent_tool_definitions"),
            "agent_tool_paid_definitions": scan.get("agent_tool_paid_definitions"),
        },
    }


def _token_count(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount < 0 or not amount.is_integer():
        return None
    if amount > 1_000_000_000:
        return None
    return int(amount)


def _new_usage_item() -> Dict[str, Any]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "has_tokens": False,
        "token_source": "",
        "has_actual": False,
        "has_estimated": False,
        "by_source": {},
    }


def _valid_source(value: Any) -> str:
    """Ledger ``source`` label (``llm_chat.py:26``), or an empty string."""
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\", "/")
    if not text or "\n" in text or "\r" in text or len(text) > 200:
        return ""
    return text


def _add_usage_tokens(item: Dict[str, Any], row: Dict[str, Any], count: int) -> None:
    for field in ("prompt_tokens", "completion_tokens"):
        raw_tokens = row.get(field)
        tokens = _token_count(raw_tokens)
        if raw_tokens is not None and tokens is not None:
            # Token fields are per attempt; a batch row with n>1 totals n*x tokens.
            item[field] += tokens * count
            item["has_tokens"] = True
    source = row.get("token_source")
    if source in {"actual", "estimated"}:
        item[f"has_{source}"] = True
        item["token_source"] = "mixed" if item["has_actual"] and item["has_estimated"] else source


def read_usage(root: Path, day: str, self_test: bool = False) -> Dict[str, Dict[str, Any]]:
    """Sum calls and optional LLM token usage from one day's JSONL ledger.

    Ledger rows may be one-shot records (no ``event``) or two-phase
    ``start``/``finish`` events. Only ``start`` rows count as calls; a
    ``finish`` row attaches response-side token usage to its ``start`` row.
    Malformed lines are ignored rather than taking down the dashboard.
    """
    path = ledger_path(root, day, self_test)
    usage: Dict[str, Dict[str, Any]] = {}
    attempts: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return usage
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("event") == "finish":
                    attempt_id = row.get("attempt_id")
                    if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
                        continue
                    started = attempts.get(attempt_id)
                    if started is None:
                        continue
                    item = usage.setdefault(started["type"], _new_usage_item())
                    _add_usage_tokens(item, row, int(started["n"]))
                    source_item = item["by_source"].get(started["source"]) if started["source"] else None
                    if source_item is not None:
                        _add_usage_tokens(source_item, row, int(started["n"]))
                    continue
                api_type = row.get("type", row.get("api_type"))
                if not isinstance(api_type, str) or not api_type.strip():
                    continue
                api_type = api_type.strip()[:200]
                raw_n = row.get("n", row.get("count", 1))
                try:
                    amount = float(raw_n)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(amount) or amount <= 0:
                    continue
                # API attempts are whole calls. Accept integral JSON numbers only.
                if not amount.is_integer() or amount > 1_000_000_000:
                    continue
                item = usage.setdefault(api_type, _new_usage_item())
                count = int(amount)
                item["calls"] += count
                source = _valid_source(row.get("source"))
                source_item = item["by_source"].setdefault(source, _new_usage_item())
                source_item["calls"] += count
                if row.get("event") == "start":
                    attempt_id = row.get("attempt_id")
                    if isinstance(attempt_id, str) and ATTEMPT_ID_RE.fullmatch(attempt_id):
                        attempts[attempt_id] = {"type": api_type, "n": count, "source": source}
                    continue
                # Legacy one-shot row: count and token usage have the same shape.
                _add_usage_tokens(item, row, count)
                _add_usage_tokens(source_item, row, count)
    except OSError:
        return usage
    return usage


def read_counts(root: Path, day: str, self_test: bool = False) -> Dict[str, int]:
    """Backward-compatible helper returning calls per API type."""
    return {api_type: item["calls"] for api_type, item in read_usage(root, day, self_test).items()}


def read_tool_usage(root: Path, day: str, self_test: bool = False) -> Dict[str, Any]:
    """Sum today's agent tool calls by tool name from the separate tool ledger."""
    path = tool_ledger_path(root, day, self_test)
    counts: Dict[str, int] = {}
    if not path.is_file():
        return {"total": 0, "tools": [], "ledger_present": False}
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(row, dict):
                    continue
                name = row.get("tool")
                if not isinstance(name, str) or not name.strip():
                    continue
                raw_n = row.get("n", 1)
                try:
                    amount = float(raw_n)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(amount) or not amount.is_integer() or not 0 < amount <= 1_000_000_000:
                    continue
                name = name.strip()[:200]
                counts[name] = counts.get(name, 0) + int(amount)
    except OSError:
        return {"total": 0, "tools": [], "ledger_present": False}
    tools = [
        {"name": name, "calls": count}
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return {"total": sum(counts.values()), "tools": tools, "ledger_present": True}


def _ledger_has_calls(path: Path) -> bool:
    """Return True when a ledger has at least one counted call row."""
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
                if row.get("event") == "finish":
                    continue
                api_type = row.get("type", row.get("api_type"))
                if not isinstance(api_type, str) or not api_type.strip():
                    continue
                raw_n = row.get("n", row.get("count", 1))
                try:
                    amount = float(raw_n)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(amount) and amount.is_integer() and 0 < amount <= 1_000_000_000:
                    return True
    except OSError:
        return False
    return False


def _tool_ledger_has_calls(path: Path) -> bool:
    """Return True when a tool ledger has at least one counted tool row."""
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
                if not isinstance(row.get("tool"), str) or not row["tool"].strip():
                    continue
                raw_n = row.get("n", 1)
                try:
                    amount = float(raw_n)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(amount) and amount.is_integer() and 0 < amount <= 1_000_000_000:
                    return True
    except OSError:
        return False
    return False


def available_days(root: Path, self_test: bool = False) -> List[str]:
    """List calendar days that contain at least one counted API or tool call."""
    directory = ledger_path(root, today_local(), self_test).parent
    if not directory.is_dir():
        return []
    days: set[str] = set()
    try:
        for path in directory.glob("*.jsonl"):
            name = path.name
            if name.endswith(".tools.jsonl"):
                day = name[: -len(".tools.jsonl")]
                if valid_day(day) and _tool_ledger_has_calls(path):
                    days.add(day)
                continue
            day = path.stem
            if valid_day(day) and _ledger_has_calls(path):
                days.add(day)
    except OSError:
        return []
    return sorted(days, reverse=True)


def scan_review_status(root: Path, scan: Dict[str, Any], api_calls: Dict[str, Dict[str, Any]]) -> Tuple[bool, str]:
    """Return (is_stale, reason) for the latest code scan."""
    last_ts = parse_review_time(scan.get("last_scan_at"))
    if last_ts is None:
        return True, "scan time missing; run the pre-run scan"
    mtimes: List[float] = []
    for api in api_calls.values():
        core_mtime = core_file_mtime(root, api.get("core_logic"))
        if core_mtime is not None:
            mtimes.append(core_mtime)
        evidence = api.get("risk_evidence")
        if isinstance(evidence, dict) and isinstance(evidence.get("files"), list):
            for item in evidence["files"]:
                mtime = core_file_mtime(root, item)
                if mtime is not None:
                    mtimes.append(mtime)
    if not mtimes:
        return True, "watched files not found; run the pre-run scan"
    if max(mtimes) > last_ts + 0.01:
        return True, "source changed after the last scan; run an incremental pre-run scan"
    if str(scan.get("status") or "") not in {"ok", "missing"}:
        return True, "last scan was partial; inspect the scan report"
    return False, ""


def read_agent_tool_scan(
    root: Path,
    scan: Dict[str, Any],
    registry: Optional[Dict[str, Any]] = None,
    focus_files: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Summarize the latest agent tool-loop scan for the dashboard.

    One finding = one LLM tool-call risk point: a place where a model call
    receives a ``tools`` list and the enclosing agent loop has no explicit
    max steps/turns/tool-calls bound. Inner dispatch loops belong to the same
    risk point and must not appear as extra findings.

    Findings come from the scan report and from the registry. The registry copy
    matters because the agent may have to explore the code by hand when the
    scanner cannot resolve a hand-written dispatcher; those manual findings are
    stored in ``registry.agent_tool_calls`` and must still reach the dashboard.
    A manual entry that falls inside a scanner-found loop range is folded into
    that finding instead of being reported twice.
    """
    focus_files = focus_files or []
    result: Dict[str, Any] = {
        "status": str(scan.get("agent_tool_status") or "missing"),
        "sites": int(scan.get("agent_tool_sites") or 0),
        "unbounded": int(scan.get("agent_tool_unbounded") or 0),
        "paid_without_limit": int(scan.get("agent_tool_paid_without_limit") or 0),
        "tool_definitions": int(scan.get("agent_tool_definitions") or 0),
        "paid_definitions": int(scan.get("agent_tool_paid_definitions") or 0),
        "findings": [],
        "has_findings": False,
        "highest_risk": "",
        "manual_findings": 0,
        "risk_points": 0,
    }
    findings: List[Dict[str, Any]] = []
    seen: set = set()
    scan_ranges: List[Tuple[str, int, int]] = []
    report_value = str(scan.get("report") or "")
    payload: Any = None
    if report_value:
        try:
            payload = json.loads((root / report_value).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            payload = None
    tool_block = payload.get("agent_tool_calls") if isinstance(payload, dict) else None
    if isinstance(tool_block, dict):
        for site in (tool_block.get("sites") or [])[:20]:
            if not isinstance(site, dict):
                continue
            limit = site.get("limit") if isinstance(site.get("limit"), dict) else {}
            paid = site.get("paid_tools_only") if isinstance(site.get("paid_tools_only"), list) else []
            unknown = site.get("unknown_tools_only") if isinstance(site.get("unknown_tools_only"), list) else []
            file_display = _norm_location(site.get("file_display") or site.get("file") or "")
            line_value = site.get("line")
            detail = site.get("agent_calls_detail") if isinstance(site.get("agent_calls_detail"), list) else []
            model_call = ""
            snippet = ""
            if detail and isinstance(detail[0], dict):
                first = detail[0]
                symbol = str(first.get("symbol") or "")
                if symbol:
                    model_call = f"{symbol} at {first.get('line')}"
                snippet = str(first.get("snippet") or "")[:300]
            tools = site.get("tools") if isinstance(site.get("tools"), list) else []
            findings.append({
                "file": file_display,
                "line": line_value,
                "end_line": site.get("end_line"),
                "framework": str(site.get("framework") or "unknown"),
                "enclosing": str(site.get("enclosing") or ""),
                "limit_status": str(limit.get("status") or "unknown"),
                "limit_name": str(limit.get("name") or ""),
                "limit_value": limit.get("value"),
                "limit_evidence": str(limit.get("evidence") or "")[:300],
                "risk": str(site.get("risk") or "UNKNOWN").upper(),
                "tools": [
                    str(tool.get("name") or "")
                    for tool in tools if isinstance(tool, dict) and tool.get("name")
                ][:12],
                "paid_tools": [
                    str(tool.get("name") or "")
                    for tool in paid if isinstance(tool, dict)
                ][:8],
                "unknown_tools": [
                    str(tool.get("name") or "")
                    for tool in unknown if isinstance(tool, dict)
                ][:8],
                "paid_calls_without_limit": [],
                "recommendation": str(site.get("recommendation") or "")[:500],
                "model_call": model_call,
                "snippet": snippet,
                "source": "scan",
                "evidence": "",
            })
            seen.add(f"{file_display}:{line_value}")
            if isinstance(line_value, int):
                end_value = site.get("end_line") if isinstance(site.get("end_line"), int) else line_value
                scan_ranges.append((file_display, line_value, end_value))
    registry_findings = (registry or {}).get("agent_tool_calls")
    manual = 0
    if isinstance(registry_findings, list):
        for item in registry_findings:
            if not isinstance(item, dict):
                continue
            loop = str(item.get("loop") or "")
            key = loop.strip()
            if key and key in seen:
                continue
            limit = item.get("limit") if isinstance(item.get("limit"), dict) else {}
            paid_names = [
                str(name) for name in (item.get("paid_tools") or []) if isinstance(name, str)
            ]
            file_display, line_value = _split_file_line(key)
            # Fold a stale/manual entry into the scanner finding that already
            # covers the same loop range: one risk point per agent loop.
            if isinstance(line_value, int) and any(
                _same_file(file_display, scan_file) and start <= line_value <= end
                for scan_file, start, end in scan_ranges
            ):
                continue
            findings.append({
                "file": file_display,
                "line": line_value,
                "end_line": None,
                "framework": str(item.get("framework") or "unknown"),
                "enclosing": str(item.get("enclosing") or ""),
                "limit_status": str(limit.get("status") or "unknown"),
                "limit_name": str(limit.get("name") or ""),
                "limit_value": limit.get("value"),
                "limit_evidence": "",
                "risk": str(item.get("risk") or "UNKNOWN").upper(),
                "tools": paid_names[:12],
                "paid_tools": paid_names[:8],
                "unknown_tools": [],
                "paid_calls_without_limit": [
                    str(name) for name in (item.get("paid_calls_without_limit") or [])[:8]
                ],
                "recommendation": str(item.get("recommendation") or "")[:500],
                "model_call": "",
                "snippet": "",
                "source": "manual",
                "evidence": str(item.get("evidence") or "")[:400],
            })
            if key:
                seen.add(key)
            manual += 1
    for finding in findings:
        finding["focus"] = _focus_hit(
            finding.get("file"),
            focus_files,
            finding.get("line") if isinstance(finding.get("line"), int) else None,
        )
    findings.sort(key=lambda item: (
        0 if item.get("focus") else 1,
        RISK_ORDER.get(str(item.get("risk") or "UNKNOWN"), RISK_ORDER["UNKNOWN"]),
        str(item.get("file") or ""),
        int(item.get("line") or 0),
    ))
    result["findings"] = findings
    result["has_findings"] = bool(findings)
    result["manual_findings"] = manual
    if findings:
        result["sites"] = max(result["sites"], len(findings))
        result["unbounded"] = max(
            result["unbounded"],
            sum(1 for f in findings if f.get("limit_status") == "unbounded"),
        )
        result["paid_without_limit"] = max(
            result["paid_without_limit"],
            sum(
                1 for f in findings
                if f.get("limit_status") in {"unbounded", "unknown", "retry-only", "time-bounded"}
                and (f.get("paid_tools") or f.get("unknown_tools") or f.get("paid_calls_without_limit"))
            ),
        )
        if result["status"] in {"missing", "ok"} and manual:
            result["status"] = "manual"
    # Count real risk points (paid/unknown tools without an explicit limit).
    result["risk_points"] = sum(
        1 for f in findings
        if f.get("limit_status") in {"unbounded", "unknown", "retry-only", "time-bounded", "default-bounded"}
        and (f.get("paid_tools") or f.get("unknown_tools") or f.get("paid_calls_without_limit"))
    )
    risks = [str(item.get("risk") or "UNKNOWN").upper() for item in findings]
    result["highest_risk"] = (
        min(risks, key=lambda risk: RISK_ORDER.get(risk, RISK_ORDER["UNKNOWN"]))
        if risks else ""
    )
    return result


def _billing_price_state(api_calls: Dict[str, Dict[str, Any]], api_type: str) -> str:
    """Describe whether the paid tool's API type has a recorded price answer."""
    if not api_type:
        return "api type missing"
    api = api_calls.get(api_type)
    if not api:
        return "api type not registered"
    discovery = api.get("price_discovery") if isinstance(api.get("price_discovery"), dict) else {}
    response = str(discovery.get("response") or "").strip().lower()
    if response == "provided" or discovery.get("price_known") is True:
        return "price provided (asked)"
    if response == "unknown" or (
        discovery.get("price_known") is False and discovery.get("asked_at")
    ):
        return "price unknown (asked)"
    if discovery.get("asked_at"):
        return "price answer recorded"
    if isinstance(api.get("price"), dict):
        return "price recorded (no discovery record)"
    return "price question missing"


def _find_billing_check(
    checks: List[Dict[str, Any]],
    loop_file: str,
    loop_line: Optional[int],
    tool: str,
) -> Optional[Dict[str, Any]]:
    """Match one recorded answer to a tool at a loop: exact line first, then file."""
    tool = tool.strip()
    if not tool:
        return None
    for check in checks:
        if check.get("tool") != tool:
            continue
        check_file, check_line = _split_file_line(check.get("loop"))
        if not _same_file(check_file, loop_file):
            continue
        if loop_line is None or check_line is None or check_line == loop_line:
            return check
    for check in checks:
        if check.get("tool") != tool:
            continue
        check_file, _ = _split_file_line(check.get("loop"))
        if _same_file(check_file, loop_file):
            return check
    return None


def enrich_tool_billing(
    agent_tool_scan: Dict[str, Any],
    registry: Dict[str, Any],
    api_calls: Dict[str, Dict[str, Any]],
) -> None:
    """Attach the recorded paid/free answer to every tool of every risk point.

    A tool without a ``tool_billing_checks`` row is a **gap**: the agent must ask
    whether the tool's backing API is paid (and its price when paid) before a
    run. A recorded ``unknown`` is not a gap — it is treated as paid.
    """
    checks = registry.get("tool_billing_checks") or []
    total_gaps = 0
    total_price_gaps = 0
    for finding in agent_tool_scan.get("findings") or []:
        loop_file = _norm_location(finding.get("file"))
        loop_line = finding.get("line") if isinstance(finding.get("line"), int) else None
        tools = [str(name) for name in (finding.get("tools") or []) if isinstance(name, str)]
        if not tools:
            tools = list(dict.fromkeys([
                *[str(name) for name in (finding.get("paid_tools") or []) if isinstance(name, str)],
                *[str(name) for name in (finding.get("unknown_tools") or []) if isinstance(name, str)],
            ]))
        rows: List[Dict[str, Any]] = []
        gaps = 0
        price_gaps = 0
        for tool in tools:
            check = _find_billing_check(checks, loop_file, loop_line, tool)
            if check is None:
                rows.append({
                    "tool": tool,
                    "billing": "not asked",
                    "api_type": "",
                    "handler": "",
                    "asked_at": "",
                    "price_state": "",
                })
                gaps += 1
                continue
            billing = str(check.get("billing") or "")
            api_type = str(check.get("api_type") or "")
            price_state = ""
            if billing in {"paid", "unknown"}:
                price_state = _billing_price_state(api_calls, api_type)
                if price_state in {
                    "api type missing", "api type not registered", "price question missing",
                }:
                    price_gaps += 1
            rows.append({
                "tool": tool,
                "billing": billing or "not asked",
                "api_type": api_type,
                "handler": str(check.get("handler") or ""),
                "asked_at": str(check.get("asked_at") or ""),
                "price_state": price_state,
            })
        if not tools:
            rows.append({
                "tool": "(no tool name resolved)",
                "billing": "not asked",
                "api_type": "",
                "handler": "",
                "asked_at": "",
                "price_state": "",
            })
            gaps = 1
        finding["tool_billing"] = rows
        finding["billing_gaps"] = gaps
        finding["billing_price_gaps"] = price_gaps
        total_gaps += gaps
        total_price_gaps += price_gaps
    agent_tool_scan["tool_billing_gaps"] = total_gaps
    agent_tool_scan["tool_billing_price_gaps"] = total_price_gaps


def read_scan_candidates(root: Path, scan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read confirmed call candidates from the latest scan report.

    These rows keep the dashboard useful before a project record is complete:
    a confirmed site the agent has not grouped yet still appears as its own
    source instead of vanishing from the view.
    """
    report_value = str(scan.get("report") or "")
    if not report_value:
        return []
    try:
        payload = json.loads((root / report_value).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    block = payload.get("call_candidates") if isinstance(payload, dict) else None
    if not isinstance(block, list):
        return []
    candidates: List[Dict[str, Any]] = []
    root_resolved = root.resolve()
    for item in block[:200]:
        if not isinstance(item, dict):
            continue
        file_display = _norm_location(item.get("file_display") or "")
        if not file_display:
            raw = item.get("file")
            if isinstance(raw, str) and raw.strip():
                try:
                    file_display = Path(raw).resolve().relative_to(root_resolved).as_posix()
                except (OSError, ValueError):
                    file_display = _norm_location(raw)
        candidates.append({
            "file": file_display,
            "line": item.get("line") if isinstance(item.get("line"), int) else None,
            "symbol": str(item.get("symbol") or ""),
            "snippet": str(item.get("snippet") or "")[:300],
            "found_by": [str(value) for value in (item.get("found_by") or [])][:8],
            "verification": str(item.get("verification") or ""),
        })
    return candidates


def _price_numbers(api: Dict[str, Any]) -> Tuple[str, Optional[float], Optional[float], Optional[float], bool]:
    price = api.get("price")
    pricing_mode = str(api.get("pricing_mode") or "per_call")
    amount = finite_number(price.get("amount")) if isinstance(price, dict) else None
    input_price = finite_number(price.get("input_per_million")) if isinstance(price, dict) else None
    output_price = finite_number(price.get("output_per_million")) if isinstance(price, dict) else None
    priced = (
        input_price is not None and output_price is not None
        if pricing_mode == "llm_tokens"
        else amount is not None
    )
    return pricing_mode, amount, input_price, output_price, priced


def _site_cost(
    pricing_mode: str,
    amount: Optional[float],
    input_price: Optional[float],
    output_price: Optional[float],
    priced: bool,
    calls: Optional[int],
    prompt_tokens: int,
    completion_tokens: int,
    has_tokens: bool,
) -> Optional[float]:
    if not priced or calls is None:
        return None
    if pricing_mode == "llm_tokens":
        if not has_tokens:
            return None
        return llm_cost_from_tokens(
            prompt_tokens, completion_tokens, input_price, output_price
        )
    return per_call_cost(amount, calls)


def _location_matches(site_file: str, site_line: Optional[int], source: str) -> bool:
    source_file, source_line = _split_file_line(source)
    if not site_file or not source_file:
        return False
    same = (
        site_file == source_file
        or site_file.endswith("/" + source_file)
        or source_file.endswith("/" + site_file)
    )
    if not same:
        return False
    if source_line is None or site_line is None:
        return True
    return source_line == site_line


def build_api_sites(
    root: Path,
    api_calls: Dict[str, Dict[str, Any]],
    keys: Dict[str, Dict[str, Any]],
    usage: Dict[str, Dict[str, Any]],
    scan_candidates: Optional[List[Dict[str, Any]]] = None,
    focus_files: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Build one row per API call source (file:line), with per-source counts.

    * registry ``core_logic`` and ``additional_call_sites`` define the known
      sources of every API type;
    * confirmed scan candidates that are not registered still appear, labelled
      by their file, so a scan result never disappears from the dashboard;
    * ledger rows that carry ``source`` attribute their counts to that source;
    * counts without a source label go to the focus-file site of the type,
      else to the type's core site, and are marked ``focus-inferred`` or
      ``type-total`` so the dashboard never pretends a count was attributed.
    """
    focus_files = focus_files or []
    sites: List[Dict[str, Any]] = []

    def add_site(api_type: str, api: Dict[str, Any], location: str, role: str) -> Dict[str, Any]:
        file_display, line_value = _split_file_line(location)
        pricing_mode, amount, input_price, output_price, priced = _price_numbers(api)
        key_name = str(api.get("key") or "")
        key_info = keys.get(key_name, {})
        risk_evidence = api.get("risk_evidence") or {}
        risk_stale, risk_stale_reason = risk_review_status(
            root, api.get("core_logic"), api.get("risk_reviewed_at"), risk_evidence
        )
        site = {
            "type": api_type,
            "type_label": api_type,
            "role": role,
            "source": f"registry-{role}",
            "site": _norm_location(location),
            "file": file_display,
            "line": line_value,
            "symbol": "",
            "snippet": "",
            "found_by": [],
            "verification": "",
            "risk": str(api.get("risk") or "UNKNOWN").upper(),
            "risk_reason": str(api.get("risk_reason") or ""),
            "risk_reviewed_at": str(api.get("risk_reviewed_at") or ""),
            "risk_stale": risk_stale,
            "risk_stale_reason": risk_stale_reason,
            "key": key_name,
            "key_environment": str(key_info.get("environment") or "unknown"),
            "declared_at": str(key_info.get("declared_at") or ""),
            "pricing_mode": pricing_mode,
            "price_amount": amount,
            "input_price_per_million": input_price,
            "output_price_per_million": output_price,
            "price_unit": str(api.get("price").get("unit") or "") if isinstance(api.get("price"), dict) else "",
            "price_per": str(api.get("price").get("per") or "call") if isinstance(api.get("price"), dict) else "call",
            "priced": priced,
            "calls": None,
            "type_total_calls": 0,
            "attributed": False,
            "attribution": "",
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "has_tokens": False,
            "token_source": "",
            "cost": None,
            "focus": _focus_hit(file_display, focus_files, line_value),
        }
        sites.append(site)
        return site

    for api_type in sorted(api_calls):
        api = api_calls[api_type]
        core_logic = _norm_location(api.get("core_logic"))
        if core_logic:
            add_site(api_type, api, core_logic, "core")
        for location in api.get("additional_call_sites") or []:
            if _norm_location(location):
                add_site(api_type, api, location, "additional")

    # Confirmed scan candidates not present in the registry.
    known = {(site["file"], site["line"]) for site in sites}
    for candidate in scan_candidates or []:
        file_display = _norm_location(candidate.get("file"))
        line_value = candidate.get("line")
        if not file_display:
            continue
        match = next(
            (site for site in sites if site["file"] == file_display and site["line"] == line_value),
            None,
        )
        if match is not None:
            match["symbol"] = match["symbol"] or str(candidate.get("symbol") or "")
            match["snippet"] = match["snippet"] or str(candidate.get("snippet") or "")
            match["found_by"] = match["found_by"] or list(candidate.get("found_by") or [])
            match["verification"] = match["verification"] or str(candidate.get("verification") or "")
            continue
        if (file_display, line_value) in known:
            continue
        pricing_mode, amount, input_price, output_price, priced = _price_numbers({})
        sites.append({
            "type": "",
            "type_label": "unregistered call candidate",
            "role": "scan",
            "source": "scan",
            "site": f"{file_display}:{line_value}" if line_value is not None else file_display,
            "file": file_display,
            "line": line_value,
            "symbol": str(candidate.get("symbol") or ""),
            "snippet": str(candidate.get("snippet") or ""),
            "found_by": list(candidate.get("found_by") or []),
            "verification": str(candidate.get("verification") or ""),
            "risk": "UNKNOWN",
            "risk_reason": "confirmed by the scan but not grouped into an API type yet",
            "risk_reviewed_at": "",
            "risk_stale": False,
            "risk_stale_reason": "",
            "key": "",
            "key_environment": "unknown",
            "declared_at": "",
            "pricing_mode": pricing_mode,
            "price_amount": amount,
            "input_price_per_million": input_price,
            "output_price_per_million": output_price,
            "price_unit": "",
            "price_per": "call",
            "priced": priced,
            "calls": None,
            "type_total_calls": 0,
            "attributed": False,
            "attribution": "",
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "has_tokens": False,
            "token_source": "",
            "cost": None,
            "focus": _focus_hit(file_display, focus_files, line_value),
        })
        known.add((file_display, line_value))

    # Attach ledger counts to a source.
    for api_type, usage_item in usage.items():
        type_sites = [site for site in sites if site["type"] == api_type]
        if not type_sites:
            continue
        by_source = usage_item.get("by_source") or {}
        matched_calls = 0
        for source, source_item in by_source.items():
            if not source:
                continue
            target = next(
                (site for site in type_sites if _location_matches(site["file"], site["line"], source)),
                None,
            )
            if target is None:
                api = api_calls.get(api_type, {})
                target = add_site(api_type, api, source, "ledger-source")
                target["source"] = "ledger-source"
                type_sites.append(target)
            target["calls"] = int(target["calls"] or 0) + int(source_item.get("calls") or 0)
            target["attributed"] = True
            target["attribution"] = "source"
            target["prompt_tokens"] += int(source_item.get("prompt_tokens") or 0)
            target["completion_tokens"] += int(source_item.get("completion_tokens") or 0)
            target["has_tokens"] = target["has_tokens"] or bool(source_item.get("has_tokens"))
            if source_item.get("token_source"):
                target["token_source"] = str(source_item.get("token_source"))
            matched_calls += int(source_item.get("calls") or 0)

        total_calls = int(usage_item.get("calls") or 0)
        remainder = total_calls - matched_calls
        if remainder > 0:
            target = (
                next((site for site in type_sites if site["focus"] and site["calls"] is None), None)
                or next((site for site in type_sites if site["role"] == "core" and site["calls"] is None), None)
                or next((site for site in type_sites if site["calls"] is None), None)
                or type_sites[0]
            )
            target["calls"] = int(target["calls"] or 0) + remainder
            target["attributed"] = True
            target["attribution"] = "focus-inferred" if target["focus"] else "type-total"

        counted = [site for site in type_sites if site["calls"]]
        if len(counted) == 1 and not counted[0]["has_tokens"] and usage_item.get("has_tokens"):
            # The ledger has tokens but no per-source split: only attach them
            # when every call of the type lands in one site.
            counted[0]["prompt_tokens"] = int(usage_item.get("prompt_tokens") or 0)
            counted[0]["completion_tokens"] = int(usage_item.get("completion_tokens") or 0)
            counted[0]["has_tokens"] = True
            counted[0]["token_source"] = str(usage_item.get("token_source") or "")

        for site in type_sites:
            site["type_total_calls"] = total_calls
            site["cost"] = _site_cost(
                site["pricing_mode"], site["price_amount"],
                site["input_price_per_million"], site["output_price_per_million"],
                bool(site["priced"]), site["calls"],
                site["prompt_tokens"], site["completion_tokens"], bool(site["has_tokens"]),
            )

    # Types that only exist in the ledger keep a visible source row.
    for api_type, usage_item in usage.items():
        if any(site["type"] == api_type for site in sites):
            continue
        total_calls = int(usage_item.get("calls") or 0)
        if total_calls <= 0:
            continue
        api = api_calls.get(api_type, {})
        site = add_site(api_type, api, "", "ledger")
        site["type_label"] = api_type
        site["source"] = "ledger"
        site["site"] = "no registered call site"
        site["calls"] = total_calls
        site["type_total_calls"] = total_calls
        site["attributed"] = True
        site["attribution"] = "type-total"
        site["prompt_tokens"] = int(usage_item.get("prompt_tokens") or 0)
        site["completion_tokens"] = int(usage_item.get("completion_tokens") or 0)
        site["has_tokens"] = bool(usage_item.get("has_tokens"))
        site["token_source"] = str(usage_item.get("token_source") or "")
        site["cost"] = _site_cost(
            site["pricing_mode"], site["price_amount"],
            site["input_price_per_million"], site["output_price_per_million"],
            bool(site["priced"]), site["calls"],
            site["prompt_tokens"], site["completion_tokens"], bool(site["has_tokens"]),
        )

    sites.sort(key=lambda item: (
        0 if item.get("focus") else 1,
        RISK_ORDER.get(str(item.get("risk") or "UNKNOWN"), RISK_ORDER["UNKNOWN"]),
        -(int(item.get("calls") or 0)),
        str(item.get("type_label") or ""),
        str(item.get("file") or ""),
        int(item.get("line") or 0),
    ))
    return sites


def build_state(
    root: Path,
    day: str,
    self_test: bool = False,
    available: Optional[List[str]] = None,
) -> Dict[str, Any]:
    registry = load_registry(root)
    usage = read_usage(root, day, self_test)
    tool_usage = read_tool_usage(root, day, self_test)
    if available is None:
        available = available_days(root, self_test)
    api_calls: Dict[str, Dict[str, Any]] = registry["api_calls"]
    keys: Dict[str, Dict[str, Any]] = registry["keys"]
    types = sorted(set(api_calls) | set(usage))
    rows: List[Dict[str, Any]] = []
    for api_type in types:
        api = api_calls.get(api_type, {})
        price = api.get("price")
        pricing_mode = str(api.get("pricing_mode") or "per_call")
        unit = price.get("unit", "") if isinstance(price, dict) else ""
        usage_item = usage.get(api_type, {})
        calls = int(usage_item.get("calls", 0))
        prompt_tokens = int(usage_item.get("prompt_tokens", 0))
        completion_tokens = int(usage_item.get("completion_tokens", 0))
        has_tokens = bool(usage_item.get("has_tokens"))
        amount = finite_number(price.get("amount")) if isinstance(price, dict) else None
        input_price = finite_number(price.get("input_per_million")) if isinstance(price, dict) else None
        output_price = finite_number(price.get("output_per_million")) if isinstance(price, dict) else None
        if pricing_mode == "llm_tokens":
            priced = input_price is not None and output_price is not None
            cost = (
                llm_cost_from_tokens(prompt_tokens, completion_tokens, input_price, output_price)
                if priced and has_tokens
                else None
            )
        else:
            priced = amount is not None
            cost = per_call_cost(amount, calls) if priced else None
        key_name = str(api.get("key") or "")
        key_info = keys.get(key_name, {})
        risk_reviewed_at = str(api.get("risk_reviewed_at") or "")
        risk_evidence = api.get("risk_evidence") or {}
        risk_stale, risk_stale_reason = risk_review_status(
            root, api.get("core_logic"), risk_reviewed_at, risk_evidence
        )
        rows.append({
            "type": api_type,
            "core_logic": str(api.get("core_logic") or ""),
            "risk": str(api.get("risk") or "UNKNOWN").upper(),
            "risk_reason": str(api.get("risk_reason") or ""),
            "risk_reviewed_at": risk_reviewed_at,
            "risk_evidence": risk_evidence,
            "risk_stale": risk_stale,
            "risk_stale_reason": risk_stale_reason,
            "key": key_name,
            "key_environment": str(key_info.get("environment") or "unknown"),
            "declared_at": str(key_info.get("declared_at") or ""),
            "calls": calls,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "has_tokens": has_tokens,
            "token_source": str(usage_item.get("token_source") or ""),
            "pricing_mode": pricing_mode,
            "price_amount": amount,
            "input_price_per_million": input_price,
            "output_price_per_million": output_price,
            "price_unit": str(unit or ""),
            "price_per": str(price.get("per") or "call") if isinstance(price, dict) else "call",
            "cost": cost,
            "priced": priced,
        })
    rows.sort(key=lambda item: (
        RISK_ORDER.get(item["risk"], RISK_ORDER["UNKNOWN"]),
        -item["calls"],
        item["type"],
    ))
    total_calls = sum(item["calls"] for item in rows)
    active = [item for item in rows if item["calls"] > 0]
    has_price = any(item["priced"] for item in rows)
    units = {item["price_unit"] for item in active if item["priced"]}
    if not active:
        cost_note = "no calls recorded for this day"
    elif any(not item["priced"] for item in active):
        cost_note = "some active types have an unknown price"
    elif any(item["pricing_mode"] == "llm_tokens" and not item["has_tokens"] for item in active):
        cost_note = "some active LLM calls have no token usage"
    elif len(units) != 1:
        cost_note = "active types use different price units; no combined total"
    else:
        cost_note = "all active types are priced in the same unit"
    cost_complete = bool(active) and all(item["cost"] is not None for item in active) and len(units) == 1
    total_cost = round(sum(item["cost"] or 0.0 for item in active), 6) if cost_complete else None
    total_unit = next(iter(units)) if cost_complete else ""
    scan_stale, scan_stale_reason = scan_review_status(root, registry["scan"], api_calls)
    scan_state = dict(registry["scan"])
    scan_state["stale"] = scan_stale
    scan_state["stale_reason"] = scan_stale_reason
    run_focus = registry.get("run_focus") or {}
    focus_files = list(run_focus.get("files") or []) if run_focus.get("scope") != "project" else []
    scan_candidates = read_scan_candidates(root, scan_state)
    api_sites = build_api_sites(root, api_calls, keys, usage, scan_candidates, focus_files)
    agent_tool_scan = read_agent_tool_scan(root, scan_state, registry, focus_files)
    enrich_tool_billing(agent_tool_scan, registry, api_calls)
    tool_tab_required = bool(agent_tool_scan.get("findings")) or int(tool_usage.get("total") or 0) > 0
    focus_active = bool(focus_files)
    focus_label = (
        ", ".join(focus_files) if focus_files else ("whole project" if run_focus.get("scope") == "project" else "")
    )
    return {
        "day": day,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "registry_present": registry["present"],
        "ledger_present": ledger_path(root, day, self_test).is_file(),
        "available_days": available,
        "rows": rows,
        "api_sites": api_sites,
        "run_focus": run_focus,
        "focus_active": focus_active,
        "focus_label": focus_label,
        "total_calls": total_calls,
        "total_cost": total_cost,
        "cost_complete": cost_complete,
        "cost_note": cost_note,
        "total_unit": total_unit,
        "has_price": has_price,
        "policy": registry["policy"],
        "scan": scan_state,
        "tool_calls": tool_usage,
        "tool_ledger_present": bool(tool_usage.get("ledger_present")),
        "agent_tool_scan": agent_tool_scan,
        "tool_risk_points": int(agent_tool_scan.get("risk_points") or 0),
        "tool_billing_gaps": int(agent_tool_scan.get("tool_billing_gaps") or 0),
        "tool_billing_price_gaps": int(agent_tool_scan.get("tool_billing_price_gaps") or 0),
        "tool_tab_required": tool_tab_required,
    }


def append_record(root: Path, api_type: Any, amount: Any, self_test: bool = False) -> Tuple[bool, str]:
    if not isinstance(api_type, str) or not api_type.strip():
        return False, "type is required"
    api_type = api_type.strip()
    if len(api_type) > 200 or "\n" in api_type or "\r" in api_type:
        return False, "type is invalid"
    if isinstance(amount, bool):
        return False, "n must be an integer"
    if isinstance(amount, int):
        n = amount
    elif isinstance(amount, float) and amount.is_integer():
        n = int(amount)
    elif isinstance(amount, str) and amount.strip().isdigit():
        n = int(amount.strip())
    else:
        return False, "n must be an integer"
    if n < 1 or n > 1_000_000:
        return False, "n must be between 1 and 1000000"
    day = today_local()
    path = ledger_path(root, day, self_test)
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": api_type,
        "n": n,
    }
    try:
        with WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(row, separators=(",", ":")) + "\n")
                handle.flush()
    except OSError as exc:
        return False, f"cannot write ledger: {exc}"
    return True, "recorded"


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>API call guardrail — daily totals</title>
<style>
  :root{
    --bg:#0a0a0b; --bg2:#141011; --panel:#231f20; --panel2:#1a1617;
    --line:rgba(0,246,255,.13); --line2:rgba(0,246,255,.28);
    --fg:#f2fafb; --fg2:#a0a0a0; --fg3:#6f7175;
    --accent:#00f6ff; --accent2:#00fff0; --accent3:#76cdd8;
    --ok:#00f6ff; --warn:#ffb020; --bad:#ff4d6d;
    --glow:0 0 22px rgba(0,246,255,.35);
    --glass-blur:blur(24px) saturate(170%);
    --glass-line:rgba(255,255,255,.14);
    --glass-shadow:inset 0 1px 0 rgba(255,255,255,.22), inset 0 -1px 0 rgba(255,255,255,.05),
                   0 20px 50px rgba(0,0,0,.45), 0 0 40px rgba(0,246,255,.05);
    --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
  }
  *{box-sizing:border-box}
  body{margin:0;background:
         radial-gradient(980px 460px at 10% -12%, rgba(0,246,255,.13), transparent 62%),
         radial-gradient(760px 420px at 92% -6%, rgba(0,255,240,.08), transparent 64%),
         linear-gradient(180deg,#0c0b0c 0%,var(--bg) 60%);
       color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
       min-height:100vh;padding:22px 26px 60px;position:relative;overflow-x:hidden}
  body::before{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
       background-image:linear-gradient(rgba(0,246,255,.045) 1px,transparent 1px),
                        linear-gradient(90deg,rgba(0,246,255,.045) 1px,transparent 1px);
       background-size:46px 46px;
       -webkit-mask-image:radial-gradient(1100px 560px at 50% -4%,#000 0%,transparent 76%);
       mask-image:radial-gradient(1100px 560px at 50% -4%,#000 0%,transparent 76%)}
  body>*{position:relative;z-index:1}
  h1{font-size:19px;margin:0;letter-spacing:.3px;font-weight:650;line-height:1.3;overflow-wrap:anywhere}
  .sub{color:var(--fg2);font-size:12.5px;margin-top:3px;overflow-wrap:anywhere}
  header{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;
         flex-wrap:wrap;padding:16px 20px;margin-bottom:20px;border-radius:20px;
         background:
           radial-gradient(130% 120% at 6% -40%, rgba(255,255,255,.16), transparent 48%),
           linear-gradient(160deg, rgba(255,255,255,.06), rgba(20,16,17,.58));
         border:1px solid var(--glass-line);
         -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
         box-shadow:var(--glass-shadow);position:relative;overflow:hidden}
  header::after{content:"";position:absolute;left:12%;right:12%;top:0;height:1px;
         background:linear-gradient(90deg,transparent,rgba(255,255,255,.65),transparent);
         opacity:.5;pointer-events:none}
  .brand{display:flex;gap:12px;align-items:center;min-width:0}
  .brand>div{min-width:0}
  .brandmark{width:26px;height:26px;border-radius:7px;display:grid;place-items:center;flex:none;
         background:linear-gradient(140deg,var(--accent2),var(--accent) 55%,#0e6d72);
         box-shadow:0 0 18px rgba(0,246,255,.45);color:#04211f;font-weight:800;font-size:11px;
         font-family:var(--mono)}
  .dot{width:9px;height:9px;border-radius:50%;background:var(--accent2);flex:none;
       box-shadow:0 0 0 4px rgba(0,246,255,.14), 0 0 14px rgba(0,246,255,.6)}
  .dot.live{animation:pulse 2s infinite}
  @keyframes pulse{0%,100%{opacity:1;box-shadow:0 0 0 4px rgba(0,246,255,.14),0 0 14px rgba(0,246,255,.6)}
                   50%{opacity:.45;box-shadow:0 0 0 7px rgba(0,246,255,.06),0 0 6px rgba(0,246,255,.25)}}
  .controls{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
  #day{min-width:160px;max-width:220px}
  input,select,button{background:linear-gradient(180deg,rgba(255,255,255,.12),rgba(255,255,255,.03));
        -webkit-backdrop-filter:blur(14px) saturate(160%);backdrop-filter:blur(14px) saturate(160%);
        color:var(--fg);border:1px solid rgba(255,255,255,.18);
        border-radius:12px;padding:7px 12px;font-size:13px;font-family:inherit;
        box-shadow:inset 0 1px 0 rgba(255,255,255,.22), 0 6px 18px rgba(0,0,0,.35);
        max-width:100%;color-scheme:dark;transition:box-shadow .2s ease,border-color .2s ease}
  button{cursor:pointer}
  input:hover,select:hover,button:hover{border-color:var(--accent);
        box-shadow:inset 0 1px 0 rgba(255,255,255,.28),0 0 18px rgba(0,246,255,.28)}
  input:focus-visible,select:focus-visible,button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:14px;margin-bottom:20px}
  .card{background:
          radial-gradient(140% 110% at 6% -40%, rgba(255,255,255,.20), transparent 46%),
          radial-gradient(90% 80% at 100% 130%, rgba(0,246,255,.10), transparent 58%),
          linear-gradient(160deg, rgba(255,255,255,.055), rgba(20,16,17,.60));
        border:1px solid var(--glass-line);border-radius:20px;padding:16px 18px;
        -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
        box-shadow:var(--glass-shadow);position:relative;overflow:hidden;min-width:0;
        transition:transform .25s ease,box-shadow .25s ease}
  .card::after{content:"";position:absolute;left:14%;right:14%;top:0;height:1px;
        background:linear-gradient(90deg,transparent,rgba(255,255,255,.7),transparent);
        opacity:.55;pointer-events:none}
  .card:hover{transform:translateY(-2px);
        box-shadow:inset 0 1px 0 rgba(255,255,255,.28),inset 0 -1px 0 rgba(255,255,255,.06),
                   0 26px 60px rgba(0,0,0,.5),0 0 46px rgba(0,246,255,.10)}
  @media (prefers-reduced-motion: reduce){.card{transition:none}.card:hover{transform:none}}
  .card .k{color:var(--accent3);font-size:11px;text-transform:uppercase;letter-spacing:.9px;font-weight:600}
  .card .v{font:600 25px/1.2 var(--mono);margin-top:7px;font-variant-numeric:tabular-nums;
        color:#fff;text-shadow:var(--glow)}
  .card .m{color:var(--fg2);font-size:11.5px;margin-top:5px}
  .panel{background:
           radial-gradient(140% 120% at 4% -50%, rgba(255,255,255,.14), transparent 46%),
           linear-gradient(165deg, rgba(255,255,255,.045), rgba(20,16,17,.62));
         border:1px solid var(--glass-line);border-radius:20px;padding:18px 20px;
         margin-bottom:18px;min-width:0;position:relative;
         -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
         box-shadow:var(--glass-shadow)}
  .tablewrap{overflow-x:auto;min-width:0}
  h2{font-size:13px;margin:0 0 14px;color:var(--accent3);text-transform:uppercase;letter-spacing:.9px;font-weight:600;overflow-wrap:anywhere}
  table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:13px;min-width:1180px}
  th{text-align:left;color:var(--fg2);font-weight:600;font-size:11px;text-transform:uppercase;
     letter-spacing:.7px;padding:7px 9px;border-bottom:1px solid var(--line2);
     white-space:normal;overflow-wrap:anywhere}
  th:nth-child(1){width:17%}
  th:nth-child(2){width:22%}
  th:nth-child(3){width:12%}
  th:nth-child(4){width:13%}
  th:nth-child(5){width:13%}
  th:nth-child(6){width:10%}
  th:nth-child(7){width:13%}
  td{padding:8px 9px;border-bottom:1px solid rgba(0,246,255,.08);font-variant-numeric:tabular-nums;
     text-align:left;vertical-align:top;overflow-wrap:anywhere;word-break:break-word}
  td:first-child{font-family:var(--mono);font-size:12.5px;color:#dff9fb}
  tr:last-child td{border-bottom:none}
  tr:hover td{background:rgba(0,246,255,.055)}
  .num{text-align:right;font-variant-numeric:tabular-nums;white-space:normal;overflow-wrap:anywhere;word-break:break-word}
  .price{white-space:normal;padding-right:12px;overflow-wrap:anywhere;word-break:break-word}
  .cost{padding-left:12px}
  .mono{font-family:var(--mono);font-size:12px;color:#cfe9ee}
  .pill{display:inline-block;border-radius:999px;padding:2px 8px;font-size:10.5px;font-weight:700;
        letter-spacing:.3px;white-space:nowrap}
  .pill.ok,.pill.low{background:rgba(0,246,255,.12);color:var(--accent);border:1px solid rgba(0,246,255,.3)}
  .pill.medium{background:rgba(255,176,32,.14);color:#ffd36e;border:1px solid rgba(255,176,32,.3)}
  .pill.high{background:rgba(255,150,80,.13);color:#ffc08a;border:1px solid rgba(255,150,80,.3)}
  .pill.critical{background:rgba(255,77,109,.14);color:#ff9aaa;border:1px solid rgba(255,77,109,.4)}
  .pill.unknown{background:rgba(255,255,255,.06);color:var(--fg2);border:1px solid var(--glass-line)}
  .chip{display:inline-block;border-radius:7px;padding:2px 7px;margin:1px 2px;font-size:10.5px;
        background:rgba(0,246,255,.08);border:1px solid rgba(0,246,255,.22);color:var(--accent3)}
  .panel-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px}
  .panel-head h2{margin:0}
  .tabs{display:flex;gap:6px;flex-wrap:wrap}
  .tab{border:1px solid var(--line);background:rgba(255,255,255,.035);color:var(--fg2);
       border-radius:999px;padding:6px 12px;font-size:11.5px;font-weight:700;letter-spacing:.03em;
       transition:border-color .18s ease,background .18s ease,color .18s ease}
  .tab:hover{border-color:var(--line2);color:var(--fg)}
  .tab.active{background:rgba(0,246,255,.12);border-color:var(--line2);color:var(--accent);box-shadow:0 0 16px rgba(0,246,255,.14)}
  .tab-badge{display:inline-block;margin-left:5px;border-radius:999px;padding:0 6px;
             background:rgba(0,246,255,.16);color:var(--accent);font-size:10px}
  .focusbar{border:1px solid rgba(0,246,255,.22);background:rgba(0,246,255,.055);
            border-radius:12px;padding:9px 13px;margin:0 0 12px;font-size:12px;color:var(--fg2);
            overflow-wrap:anywhere}
  .focusbar b{color:var(--accent);font-family:var(--mono);font-weight:600}
  .focus-row td{background:rgba(0,246,255,.045)}
  .focus-row td:first-child{box-shadow:inset 3px 0 0 var(--accent)}
  .toolcards{display:grid;gap:12px;min-width:0}
  .toolcard{border:1px solid rgba(255,255,255,.12);border-radius:14px;padding:14px 16px;
            background:rgba(255,255,255,.035);min-width:0;overflow-wrap:anywhere}
  .toolcard.critical{border-color:rgba(255,77,109,.4);background:rgba(255,77,109,.05)}
  .toolcard.high{border-color:rgba(255,150,80,.35);background:rgba(255,150,80,.045)}
  .toolcard-head{display:flex;align-items:center;gap:9px;flex-wrap:wrap;margin-bottom:10px}
  .toolcard-head .mono{font-size:13px;color:#dff9fb}
  .toolcard-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px 18px;min-width:0}
  .toolcard .k{color:var(--accent3);font-size:10.5px;text-transform:uppercase;letter-spacing:.7px;
               font-weight:700;margin-bottom:4px}
  .toolcard .v{font-size:12.5px;line-height:1.45;overflow-wrap:anywhere}
  .toolcard .snippet{font-family:var(--mono);font-size:11px;color:var(--fg2);white-space:pre-wrap;
                     overflow-wrap:anywhere;margin-top:4px;max-height:110px;overflow:auto}
  .chip.paid{background:rgba(255,77,109,.12);border-color:rgba(255,77,109,.35);color:#ff9aaa}
  .chip.unknown{background:rgba(255,176,32,.12);border-color:rgba(255,176,32,.32);color:#f5d58a}
  .chip.gap{background:rgba(255,77,109,.2);border-color:rgba(255,77,109,.55);color:#ffc2cd}
  .env{color:var(--fg2);font-size:11px}.env.production{color:#ff9aaa}.env.test{color:var(--accent3)}
  .risk-reason{max-width:420px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;
    overflow:hidden;overflow-wrap:anywhere;line-height:1.35}
  .panel-note{color:var(--fg3);font-size:11.5px;line-height:1.45;margin:-6px 0 12px;overflow-wrap:anywhere}
  .empty{color:var(--fg3);text-align:center;padding:34px 10px;font-size:13px}
  .banner{border-radius:12px;padding:11px 14px;margin-bottom:18px;font-size:12.5px;
          border:1px solid rgba(255,176,32,.3);background:rgba(255,176,32,.08);color:#f5d58a;
          -webkit-backdrop-filter:blur(14px) saturate(150%);backdrop-filter:blur(14px) saturate(150%)}
  .banner.bad{border-color:rgba(255,77,109,.38);background:rgba(255,77,109,.09);color:#ffc2cd}
  footer{color:var(--fg3);font-size:11.5px;margin-top:26px;border-top:1px solid var(--line);padding-top:14px}
  @supports not ((backdrop-filter: blur(4px)) or (-webkit-backdrop-filter: blur(4px))){
    .card,.panel,header,.banner{background:#231f20}
    input,select,button{background:#2b2627}
  }
  @media(max-width:980px){
    header{align-items:stretch}
    .controls{width:100%}
  }
  @media(max-width:700px){
    body{padding:16px 14px 48px}
    h1{font-size:17px}
    .card .v{font-size:22px}
    .controls{width:100%}
    #day{min-width:0;flex:1 1 160px;max-width:none}
  }
  @media(max-width:520px){
    tbody tr{padding:10px 11px}
    tbody td{font-size:11.5px}
    .controls{align-items:stretch}
    .controls .sub{flex-basis:100%}
    #day{flex:1 1 100%;width:100%}
    #refresh{width:100%}
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span class="brandmark">AC</span>
    <span class="dot live" aria-hidden="true"></span>
    <div>
      <h1>API call guardrail <span class="pill ok">daily totals</span></h1>
      <div class="sub" id="sub">loading the project record…</div>
    </div>
  </div>
  <div class="controls">
    <label class="sub" for="day">Recorded day</label>
    <select id="day" aria-label="Day with recorded API calls"></select>
    <button id="refresh" type="button">Refresh</button>
    <span class="pill low" id="live">local</span>
  </div>
</header>
<div id="banner"></div>
<div class="grid">
  <div class="card"><div class="k" id="callsLabel">calls · selected day</div><div class="v" id="calls">—</div><div class="m" id="callsNote">actual attempts in the daily ledger</div></div>
  <div class="card" id="costCard"><div class="k" id="costLabel">estimated cost · selected day</div><div class="v" id="cost">—</div><div class="m" id="costNote">Unknown until a price is supplied</div></div>
  <div class="card"><div class="k">API sources in view</div><div class="v" id="types">—</div><div class="m">one row per call site (file:line)</div></div>
  <div class="card"><div class="k">execution hard cap</div><div class="v">100</div><div class="m">calls per process · exit 101 · cannot be raised</div></div>
  <div class="card"><div class="k">LLM tool-call risk points</div><div class="v" id="toolRiskPoints">—</div><div class="m" id="toolRiskPointsNote">inside the LLM tool calls tab</div></div>
  <div class="card"><div class="k">tool calls · selected day</div><div class="v" id="toolCalls">—</div><div class="m" id="toolCallsNote">separate tool ledger · 100 per process · exit 102</div></div>
  <div class="card"><div class="k">last code scan</div><div class="v" id="scanTime">—</div><div class="m" id="scanNote">scan status unavailable</div></div>
  <div class="card"><div class="k">dashboard</div><div class="v" id="clock">—</div><div class="m">127.0.0.1 only · no external requests</div></div>
</div>
<div class="panel">
  <div class="panel-head">
    <h2>Daily API call totals</h2>
    <div class="tabs" role="tablist" aria-label="Call views">
      <button class="tab active" id="tab-api" type="button" role="tab" aria-selected="true" aria-controls="view-api" tabindex="0">API calls <span class="tab-badge" id="apiTabBadge">0</span></button>
      <button class="tab" id="tab-tools" type="button" role="tab" aria-selected="false" aria-controls="view-tools" tabindex="-1" hidden>LLM tool calls <span class="tab-badge" id="toolTabBadge">0</span></button>
    </div>
  </div>
  <div class="focusbar" id="focusbar">No run focus recorded yet.</div>
  <div id="view-api" role="tabpanel" aria-labelledby="tab-api">
    <div class="panel-note">One row per API call source (<span class="mono">file:line</span>), never per tool loop. Rows from the run-focus target are listed first; other files follow. The <strong>LLM tool calls</strong> tab carries the tool-loop risk and is kept separate from these API counts.</div>
    <div class="tablewrap">
      <table>
        <thead><tr><th>API type / source</th><th>risk</th><th>key / environment</th><th class="num" id="callsHead">calls · selected day</th><th>unit price</th><th class="num" id="costHead">estimated cost · selected day</th><th>call site</th></tr></thead>
        <tbody id="rows"><tr class="empty-row"><td colspan="7" class="empty">waiting for the first record…</td></tr></tbody>
      </table>
    </div>
  </div>
  <div id="view-tools" role="tabpanel" aria-labelledby="tab-tools" hidden>
    <div class="panel-note" id="toolRiskNote">No LLM tool-call data recorded for this project yet.</div>
    <div class="toolcards" id="toolCards"></div>
    <div class="panel-note" id="toolCounts">Tool calls by name: —</div>
  </div>
</div>
<footer>Daily cumulative counts, not per-run totals. Every instrumented execution is hard-stopped at 100 API attempts (exit 101) and 100 tool calls (exit 102), even when more calls were approved. The dashboard reads only the local ledgers; it does not call vendors or send data anywhere.</footer>
<script>
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const params = new URLSearchParams(location.search);
let selectedDay = DAY_RE.test(params.get("day") || "") ? params.get("day") : "";
const daySelect = document.getElementById("day");
const live = document.getElementById("live");
const tabApi = document.getElementById("tab-api");
const tabTools = document.getElementById("tab-tools");
const viewApi = document.getElementById("view-api");
const viewTools = document.getElementById("view-tools");
let tabInitialized = false;
function setTab(name){
  const tools = name === "tools" && !tabTools.hidden;
  tabApi.classList.toggle("active", !tools);
  tabTools.classList.toggle("active", tools);
  tabApi.setAttribute("aria-selected", String(!tools));
  tabTools.setAttribute("aria-selected", String(tools));
  tabApi.tabIndex = tools ? -1 : 0;
  tabTools.tabIndex = tools ? 0 : -1;
  viewApi.hidden = tools;
  viewTools.hidden = !tools;
}
tabApi.addEventListener("click", () => setTab("api"));
tabTools.addEventListener("click", () => setTab("tools"));
function localDay(){const d=new Date();return [d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");}
function esc(s){return String(s===undefined||s===null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");}
function renderDays(days, selected){
  const list = Array.isArray(days) ? days : [];
  if(!list.length){
    daySelect.innerHTML = '<option value="">No recorded days</option>';
    daySelect.disabled = true;
    return;
  }
  daySelect.disabled = false;
  daySelect.innerHTML = list.map((day) =>
    `<option value="${esc(day)}"${day === selected ? " selected" : ""}>${esc(day)}</option>`
  ).join("");
}
function num(n){return (n===null||n===undefined)?"—":Number(n).toLocaleString();}
function amount(n){return (n===null||n===undefined)?"—":Number(n).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:6});}
function money(n,unit){if(n===null||n===undefined)return "—";return `${unit?esc(unit)+" ":""}${amount(n)}`;}
function priceLabel(r){
  if(r.pricing_mode==="llm_tokens"){
    if(!r.priced) return "Unknown";
    return `${esc(r.price_unit)} ${amount(r.input_price_per_million)} in / ${amount(r.output_price_per_million)} out per 1M`;
  }
  return r.priced?`${esc(r.price_unit)} ${amount(r.price_amount)} / ${esc(r.price_per)}`:"Unknown";
}
function tokenLabel(r){
  if(r.pricing_mode!=="llm_tokens") return "";
  if(!r.has_tokens) return '<div class="env">tokens unknown</div>';
  const source=r.token_source?` · ${esc(r.token_source)}`:"";
  return `<div class="env">${num(r.prompt_tokens)} in · ${num(r.completion_tokens)} out${source}</div>`;
}
function riskClass(risk){const r=String(risk||"UNKNOWN").toLowerCase();return ["critical","high","medium","low"].includes(r)?r:"unknown";}
function envClass(env){const e=String(env||"").toLowerCase();return e==="production"?"production":e==="test"?"test":"";}
function roleLabel(role){
  return {
    "core":"core call site",
    "additional":"additional call site",
    "scan":"scan candidate (not grouped yet)",
    "ledger-source":"ledger source",
    "ledger":"ledger type (no registered site)"
  }[String(role||"")] || String(role||"source");
}
function riskCell(r){
  const showReason = Boolean(r.risk_reason) && ["core","additional","scan","ledger"].includes(r.role);
  const reviewed = r.risk_reviewed_at
    ? `<div class="env">reviewed ${esc(r.risk_reviewed_at)}</div>`
    : `<div class="env">${r.risk==="UNKNOWN"?"risk not reviewed":"risk review time missing"}</div>`;
  return `<span class="pill ${riskClass(r.risk)}">${esc(r.risk)}</span>${showReason?`<div class="env risk-reason" title="${esc(r.risk_reason)}">${esc(r.risk_reason)}</div>`:""}${reviewed}${r.risk_stale?`<div class="env production">${esc(r.risk_stale_reason)}</div>`:""}`;
}
function callsCell(r){
  if(r.calls===null||r.calls===undefined){
    const total = r.type_total_calls ? `type total ${num(r.type_total_calls)}` : "";
    return `<span class="env">no separate source count${total?" · "+total:""}</span>`;
  }
  const label = r.attribution==="source" ? "attributed by ledger source"
    : r.attribution==="focus-inferred" ? "focus-inferred (ledger row had no source)"
    : r.attribution==="type-total" ? "type total (not source-attributed)" : "";
  return `${num(r.calls)}${label?`<div class="env">${esc(label)}</div>`:""}${tokenLabel(r)}`;
}
function toolCard(f){
  const paid = new Set(Array.isArray(f.paid_tools)?f.paid_tools:[]);
  const unknown = new Set(Array.isArray(f.unknown_tools)?f.unknown_tools:[]);
  const names = Array.isArray(f.tools)&&f.tools.length ? f.tools : Array.from(new Set([...paid,...unknown]));
  const chips = names.length
    ? names.map((name) => `<span class="chip ${paid.has(name)?"paid":(unknown.has(name)?"unknown":"")}" title="${paid.has(name)?"paid API handler":(unknown.has(name)?"handler not resolved; treated as paid":"no paid evidence")}">${esc(name)}</span>`).join(" ")
    : '<span class="env">no tool list resolved</span>';
  const billingRows = Array.isArray(f.tool_billing) ? f.tool_billing : [];
  const billingHtml = billingRows.length
    ? billingRows.map((row) => {
        const gap = row.billing === "not asked";
        const cls = gap ? "gap" : (row.billing === "paid" ? "paid" : (row.billing === "unknown" ? "unknown" : ""));
        const label = gap ? "billing not asked" : row.billing;
        const extra = [row.api_type, row.price_state].filter(Boolean).join(" · ");
        return `<div class="v"><span class="chip ${cls}">${esc(row.tool)}: ${esc(label)}</span>${extra?` <span class="env">${esc(extra)}</span>`:""}${row.asked_at?` <span class="env">asked ${esc(row.asked_at)}</span>`:""}</div>`;
      }).join("")
    : '<span class="env">no tool name resolved — inspect the dispatcher and record a billing answer</span>';
  const rowGaps = Number(f.billing_gaps || 0);
  const low = ["bounded","bounded-by-loop"].includes(f.limit_status);
  const span = f.end_line && f.end_line!==f.line ? `:${f.line}–${f.end_line}` : `:${f.line}`;
  const evidence = f.source==="manual" && f.evidence ? `<div class="snippet">${esc(f.evidence)}</div>` : "";
  return `<div class="toolcard ${riskClass(f.risk)}">
    <div class="toolcard-head">
      <span class="pill ${riskClass(f.risk)}">${esc(f.risk)}</span>
      <span class="mono">${esc(f.file)}${esc(span)}</span>
      ${f.focus?'<span class="chip">run focus</span>':""}
      <span class="env">${esc(f.enclosing||"module")} · ${esc(f.framework)} · ${f.source==="manual"?"manual code review":"scanner"}</span>
    </div>
    <div class="toolcard-grid">
      <div>
        <div class="k">Model call with tools</div>
        <div class="mono">${esc(f.model_call||"—")}</div>
        ${f.snippet?`<div class="snippet">${esc(f.snippet)}</div>`:evidence||""}
      </div>
      <div>
        <div class="k">Tools passed to the model</div>
        <div class="v">${chips}</div>
      </div>
      <div>
        <div class="k">Backing API billing ${rowGaps?'<span class="chip gap">'+rowGaps+' not asked</span>':""}</div>
        ${billingHtml}
      </div>
      <div>
        <div class="k">Loop limit</div>
        <div class="v"><span class="pill ${low?"low":"high"}">${esc(f.limit_status)}</span>${f.limit_name?` ${esc(f.limit_name)}${f.limit_value===null||f.limit_value===undefined?"":"="+esc(f.limit_value)}`:""}</div>
        ${f.limit_evidence?`<div class="env">${esc(f.limit_evidence)}</div>`:""}
      </div>
      <div>
        <div class="k">Recommendation</div>
        <div class="v">${esc(f.recommendation||"Add an explicit max steps/turns/tool-calls limit for paid tools.")}</div>
      </div>
    </div>
  </div>`;
}
function render(d){
  const suffix = d.day === localDay() ? "today" : d.day;
  document.getElementById("callsLabel").textContent = `calls · ${suffix}`;
  document.getElementById("costLabel").textContent = `estimated cost · ${suffix}`;
  document.getElementById("callsHead").textContent = `calls · ${suffix}`;
  document.getElementById("costHead").textContent = `estimated cost · ${suffix}`;
  document.getElementById("calls").textContent = num(d.total_calls);
  const apiSites = Array.isArray(d.api_sites) ? d.api_sites : [];
  document.getElementById("types").textContent = num(apiSites.length);
  document.getElementById("apiTabBadge").textContent = num(apiSites.length);
  document.getElementById("cost").textContent = d.total_cost===null ? "Unknown" : money(d.total_cost,d.total_unit);
  document.getElementById("costNote").textContent = d.cost_note || "Unknown until a price is supplied";
  document.getElementById("clock").textContent = d.day;
  const focus = d.run_focus || {};
  const focusbar = document.getElementById("focusbar");
  if (d.focus_active) {
    focusbar.innerHTML = `Run focus: <b>${esc(d.focus_label)}</b> — sources from this target are listed first; every other file follows.${focus.requested_at?` <span class="env">recorded ${esc(focus.requested_at)}</span>`:""}`;
  } else if (focus.scope === "project") {
    focusbar.innerHTML = `Run focus: <b>whole project</b> — every source is shown in risk order.${focus.requested_at?` <span class="env">recorded ${esc(focus.requested_at)}</span>`:""}`;
  } else {
    focusbar.textContent = "No run focus recorded — sources are shown in risk order. The coding agent records registry.run_focus (a file/target, or whole project) before each run so the requested source is listed first.";
  }
  const scan = d.scan || {};
  const scanStamp = String(scan.last_scan_at || "");
  const scanTime = document.getElementById("scanTime");
  scanTime.textContent = scanStamp ? scanStamp.slice(0, 10) : "Never";
  scanTime.title = scanStamp;
  const scanClock = scanStamp ? scanStamp.slice(11, 16) + " · " : "";
  document.getElementById("scanNote").textContent = scan.stale ? (scanClock + (scan.stale_reason || "scan is stale")) : `${scanClock}status ${scan.status || "missing"} · ${scan.candidate_count ?? 0} candidates`;
  const toolCalls = d.tool_calls || {};
  const agentTool = d.agent_tool_scan || {};
  const findings = Array.isArray(agentTool.findings) ? agentTool.findings : [];
  const toolTabRequired = Boolean(d.tool_tab_required);
  const riskPoints = Number(d.tool_risk_points || 0);
  const billingGaps = Number(d.tool_billing_gaps || 0);
  const billingPriceGaps = Number(d.tool_billing_price_gaps || 0);
  tabTools.hidden = !toolTabRequired;
  document.getElementById("toolRiskPoints").textContent = num(riskPoints);
  document.getElementById("toolRiskPointsNote").textContent = toolTabRequired
    ? `${num(findings.length)} finding(s) · ${num(billingGaps)} billing answer gap(s)`
    : "no LLM tool-call risk recorded";
  document.getElementById("toolCalls").textContent = num(toolCalls.total || 0);
  document.getElementById("toolCallsNote").textContent = toolTabRequired
    ? `${num(findings.length)} risk finding(s) · separate tool ledger · 100 per process · exit 102`
    : "no LLM tool-call data · 100 per process · exit 102";
  document.getElementById("toolTabBadge").textContent = num(findings.length);
  const toolNames = Array.isArray(toolCalls.tools) ? toolCalls.tools : [];
  document.getElementById("toolCounts").textContent = toolNames.length
    ? "Tool calls by name: " + toolNames.map((item) => `${item.name} ${num(item.calls)}`).join(" · ")
    : "Tool calls by name: —";
  const highestToolRisk = String(agentTool.highest_risk || "").toUpperCase();
  const manualCount = Number(agentTool.manual_findings || 0);
  const manualNote = manualCount > 0 ? ` ${manualCount} finding(s) came from manual code review.` : "";
  const billingNote = billingGaps > 0
    ? ` ${billingGaps} tool(s) have no recorded paid/free answer — ask the user before running.`
    : (billingPriceGaps > 0 ? ` ${billingPriceGaps} paid tool(s) still need an API type or price answer.` : "");
  if (riskPoints > 0) {
    document.getElementById("toolRiskNote").innerHTML = `<span class="pill ${riskClass(highestToolRisk || "high")}">${esc(highestToolRisk || "HIGH")}</span> ${num(riskPoints)} LLM tool-call risk point(s): a model call passes tools that can reach a paid API, and the agent loop has no explicit max steps/turns/tool-call limit.${esc(manualNote)}${esc(billingNote)} Each place counts once — inner dispatch loops are part of the same risk point.`;
  } else if (findings.length) {
    document.getElementById("toolRiskNote").innerHTML = `<span class="pill ${riskClass(highestToolRisk || "low")}">${esc(highestToolRisk || "LOW")}</span> ${num(findings.length)} tool-calling place(s) found; every paid tool must keep an explicit limit.${esc(manualNote)}${esc(billingNote)} The instrumented copy still stops at 100 tool calls (exit 102).`;
  } else {
    document.getElementById("toolRiskNote").textContent = toolNames.length
      ? `Tool calls recorded (${num(toolCalls.total || 0)}), but the latest scan found no agent loop. Inspect the scan report before running.`
      : "No LLM tool-call data recorded for this project yet.";
  }
  if (!tabInitialized) {
    tabInitialized = true;
    setTab(location.hash === "#tool-calls" && toolTabRequired ? "tools" : "api");
  } else if (tabTools.hidden) {
    setTab("api");
  }
  const sub = `day ${d.day} · ${d.total_calls.toLocaleString()} actual attempts`;
  document.getElementById("sub").textContent = d.registry_present ? sub : sub + " · registry.json not found";
  const banners=[];
  if(!d.registry_present) banners.push("The project record is missing. Run the guardrail onboarding before using counts.");
  if(!d.ledger_present) banners.push("No ledger for this day yet. Instrumented calls will create it.");
  if(scan.stale) banners.push(`Code scan is stale: ${scan.stale_reason || "run the pre-run scan"}.`);
  if(agentTool.status && !["ok", "missing", "manual"].includes(agentTool.status)) banners.push(`Agent tool-loop scan is ${agentTool.status}; inspect the scan report before running.`);
  if(riskPoints > 0) banners.push(`${riskPoints} LLM tool-call risk point(s): paid tools without an explicit limit. Add max steps/turns/tool calls before running; the instrumented copy still enforces 100 tool calls (exit 102). See the LLM tool calls tab.`);
  if(billingGaps > 0) banners.push(`${billingGaps} tool(s) in LLM tool loops have no recorded paid/free answer. Ask whether each tool's backing API is paid (and its price when paid) before running; the dashboard shows every answer on the LLM tool calls tab.`);
  if(billingPriceGaps > 0) banners.push(`${billingPriceGaps} paid tool(s) have no recorded API type or price answer. Ask the once-per-type price question and record it in the registry.`);
  const stale = d.rows.filter((r) => r.risk_stale).map((r) => r.type);
  if(stale.length) banners.push(`Risk review is stale for: ${stale.join(", ")}. Re-read the current code and update registry before running.`);
  document.getElementById("banner").innerHTML = banners.length ? `<div class="banner">${banners.map(esc).join("<br>")}</div>` : "";
  document.getElementById("toolCards").innerHTML = findings.length
    ? findings.map(toolCard).join("")
    : '<div class="empty">no agent tool-loop scan recorded yet</div>';
  const body=document.getElementById("rows");
  if(!apiSites.length){body.innerHTML='<tr class="empty-row"><td colspan="7" class="empty">No API call sources or records for this day.</td></tr>';return;}
  body.innerHTML=apiSites.map((r)=>{
    const foundBy = Array.isArray(r.found_by)&&r.found_by.length ? ` · ${r.found_by.join(", ")}` : "";
    const siteDetail = r.symbol||r.snippet
      ? `<div class="env">${esc(r.symbol||"")}${esc(foundBy)}</div>${r.snippet?`<div class="snippet">${esc(r.snippet)}</div>`:""}`
      : "";
    return `<tr class="${r.focus?"focus-row":""}">
    <td class="mono" data-label="API type / source">${esc(r.type_label||r.type||"—")}<div class="env">${esc(roleLabel(r.role))}</div>${r.focus?'<div class="env">run focus</div>':""}</td>
    <td data-label="Risk">${riskCell(r)}</td>
    <td data-label="Key / environment">${esc(r.key||"—")}<div class="env ${envClass(r.key_environment)}">${esc(r.key_environment||"unknown")}${r.declared_at?" · "+esc(r.declared_at):""}</div></td>
    <td class="num" data-label="Calls">${callsCell(r)}</td>
    <td class="price" data-label="Unit price">${priceLabel(r)}</td>
    <td class="num cost" data-label="Estimated cost">${r.cost===null?(r.calls===null?"—":"Unknown"):money(r.cost,r.price_unit)}</td>
    <td class="mono" data-label="Call site">${esc(r.site||r.file||"—")}${siteDetail}</td>
  </tr>`;
  }).join("");
}
async function load(){
  try{
    const query = selectedDay ? `?day=${encodeURIComponent(selectedDay)}` : "";
    const response=await fetch(`/api/state${query}`,{cache:"no-store"});
    if(!response.ok) throw new Error(`HTTP ${response.status}`);
    const d=await response.json();
    if(Array.isArray(d.available_days) && d.available_days.length) selectedDay=d.day;
    else selectedDay="";
    renderDays(d.available_days,d.day);
    render(d);
    live.textContent="live";live.className="pill low";
  }catch(err){
    live.textContent="unavailable";live.className="pill high";
    document.getElementById("banner").innerHTML=`<div class="banner">Could not read the dashboard state: ${esc(err.message)}</div>`;
  }
}
daySelect.addEventListener("change",()=>{selectedDay=daySelect.value;load();});
document.getElementById("refresh").addEventListener("click",load);
load();
setInterval(load,3000);
</script>
</body>
</html>
"""


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port and
    # shadow the running dashboard, so only use it on POSIX (TIME_WAIT).
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, address: Tuple[str, int], root: Path, self_test: bool = False):
        self.root = root
        self.self_test = self_test
        self.last_heartbeat = 0.0
        super().__init__(address, DashboardHandler)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "api-call-guardrail/2.19.3"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    @property
    def root(self) -> Path:
        return self.server.root  # type: ignore[attr-defined]

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self.server.last_heartbeat = time.time()  # type: ignore[attr-defined]
            self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/health":
            self._json(200, {
                "ok": True,
                "day": today_local(),
                "root": str(self.root.resolve()),
                "self_test": bool(self.server.self_test),  # type: ignore[attr-defined]
                "pid": os.getpid(),
                "executable": sys.executable,
                "page_connected": (time.time() - float(getattr(self.server, "last_heartbeat", 0.0))) < 10,
                "version": self.server_version,
            })
            return
        if parsed.path == "/api/state":
            self.server.last_heartbeat = time.time()  # type: ignore[attr-defined]
            query = parse_qs(parsed.query)
            requested = (query.get("day") or [""])[0]
            if requested and not valid_day(requested):
                self._json(400, {"error": "day must be a valid YYYY-MM-DD date"})
                return
            available = available_days(self.root, self.server.self_test)  # type: ignore[attr-defined]
            if requested in available:
                day = requested
            elif available:
                day = available[0]
            else:
                day = requested or today_local()
            self._json(200, build_state(self.root, day, self.server.self_test, available))  # type: ignore[attr-defined]
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/record":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            length = -1
        if length < 1 or length > MAX_BODY:
            self._json(413, {"error": "request body is too large or empty"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json(400, {"error": "body must be JSON"})
            return
        if not isinstance(payload, dict):
            self._json(400, {"error": "body must be a JSON object"})
            return
        ok, message = append_record(self.root, payload.get("type"), payload.get("n", 1), self.server.self_test)  # type: ignore[attr-defined]
        self._json(200 if ok else 400, {"ok": ok, "message": message, "day": today_local()})


def probe_dashboard(port: int, timeout: float = 0.02) -> Optional[Dict[str, Any]]:
    """Return the health payload for a local dashboard, or None when absent."""
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with LOCAL_OPENER.open(url, timeout=timeout) as response:
            if response.status != 200:
                return None
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) and payload.get("ok") is True else None


def dashboard_matches(payload: Optional[Dict[str, Any]], root: Path, self_test: bool) -> bool:
    if not isinstance(payload, dict):
        return False
    raw_root = payload.get("root")
    if not isinstance(raw_root, str) or not raw_root.strip():
        return False
    try:
        same_root = os.path.normcase(str(Path(raw_root).resolve())) == os.path.normcase(str(root.resolve()))
    except (OSError, ValueError):
        same_root = False
    return same_root and bool(payload.get("self_test")) is bool(self_test)


def dashboard_state_path(root: Path, self_test: bool = False) -> Path:
    name = "dashboard-self-test.json" if self_test else "dashboard.json"
    return root / ".api-guardrail" / "temp" / name


def read_dashboard_state(root: Path, self_test: bool) -> Optional[str]:
    try:
        data = json.loads(dashboard_state_path(root, self_test).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or bool(data.get("self_test")) is not bool(self_test):
        return None
    raw_root = data.get("root")
    if not isinstance(raw_root, str):
        return None
    try:
        if os.path.normcase(str(Path(raw_root).resolve())) != os.path.normcase(str(root.resolve())):
            return None
    except (OSError, ValueError):
        return None
    url = data.get("url")
    return url if isinstance(url, str) and url.startswith("http://127.0.0.1:") else None


def write_dashboard_state(root: Path, port: int, self_test: bool) -> Path:
    path = dashboard_state_path(root, self_test)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": os.getpid(),
        "url": f"http://127.0.0.1:{port}/",
        "root": str(root.resolve()),
        "self_test": bool(self_test),
    }
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def clear_dashboard_state(root: Path, self_test: bool) -> None:
    path = dashboard_state_path(root, self_test)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict) and data.get("pid") == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass


def remembered_dashboard_port(root: Path, self_test: bool) -> Optional[int]:
    url = read_dashboard_state(root, self_test)
    return urlparse(url).port if url else None


def find_existing_dashboard(root: Path, port: int, self_test: bool = False) -> Optional[str]:
    """Find a healthy dashboard for this project, preferring the recorded state file."""
    state_url = read_dashboard_state(root, self_test)
    if state_url:
        state_port = urlparse(state_url).port
        if state_port and dashboard_matches(probe_dashboard(state_port, timeout=0.2), root, self_test):
            return state_url
    for candidate in range(port, port + 12):
        payload = probe_dashboard(candidate)
        if dashboard_matches(payload, root, self_test):
            return f"http://127.0.0.1:{candidate}/"
    return None


def open_dashboard(url: str) -> bool:
    """Open a new browser window (or a new tab) for the dashboard URL."""
    for opener in (webbrowser.open_new, webbrowser.open):
        try:
            if opener(url):
                return True
        except Exception:
            continue
    return False


def dashboard_log_path(root: Path, self_test: bool = False) -> Path:
    directory = root / ".api-guardrail" / "temp"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / ("dashboard-self-test.log" if self_test else "dashboard.log")


def background_python() -> str:
    """Use the windowless interpreter on Windows so no console window appears."""
    if os.name == "nt":
        candidate = Path(sys.executable).with_name("pythonw.exe")
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def spawn_background_dashboard(root: Path, port: int, self_test: bool) -> Optional[str]:
    """Start the dashboard detached, wait for health, and return its URL."""
    command = [
        background_python(),
        str(Path(__file__).resolve()),
        "--root", str(root),
        "--port", str(port),
        "--serve",
    ]
    if self_test:
        command.append("--self-test")
    try:
        dashboard_state_path(root, self_test).unlink()
    except OSError:
        pass
    log_path = dashboard_log_path(root, self_test)
    options: Dict[str, Any] = {
        "cwd": str(root),
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        options["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        options["startupinfo"] = startupinfo
    else:
        options["start_new_session"] = True
    try:
        log = log_path.open("ab")
    except OSError as exc:
        print(f"cannot open dashboard log {log_path}: {exc}", file=sys.stderr)
        return None
    try:
        process = subprocess.Popen(command, stdout=log, stderr=log, **options)
    except OSError as exc:
        print(f"cannot start the dashboard: {exc}", file=sys.stderr)
        return None
    finally:
        log.close()
    deadline = time.monotonic() + 15
    fallback_at = time.monotonic() + 2
    while time.monotonic() < deadline:
        state_url = read_dashboard_state(root, self_test)
        if state_url:
            state_port = urlparse(state_url).port
            if state_port and dashboard_matches(probe_dashboard(state_port, timeout=0.2), root, self_test):
                return state_url
        if process.poll() is not None:
            print(
                f"dashboard process exited with code {process.returncode}; see {log_path}",
                file=sys.stderr,
            )
            return None
        if time.monotonic() >= fallback_at:
            existing = find_existing_dashboard(root, port, self_test)
            if existing:
                return existing
            fallback_at = time.monotonic() + 2
        time.sleep(0.05)
    print(f"dashboard did not become ready; see {log_path}", file=sys.stderr)
    return None


def stop_dashboard(root: Path, port: int, self_test: bool) -> int:
    """Stop the dashboard process recorded by the local health endpoint."""
    existing = find_existing_dashboard(root, port, self_test)
    if not existing:
        print("No running dashboard was found for this project.")
        return 0
    parsed = urlparse(existing)
    target_port = parsed.port or port
    payload = probe_dashboard(target_port) or {}
    pid = payload.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        print(f"cannot determine the dashboard PID; stop {existing} manually", file=sys.stderr)
        return 1
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        print(f"cannot stop dashboard process {pid}: {exc}", file=sys.stderr)
        return 1
    for _ in range(50):
        if probe_dashboard(target_port) is None:
            try:
                dashboard_state_path(root, self_test).unlink()
            except OSError:
                pass
            print(f"API guardrail dashboard stopped: {existing}")
            return 0
        time.sleep(0.1)
    print(f"dashboard process {pid} did not stop; stop it manually", file=sys.stderr)
    return 1


def make_server(root: Path, port: int, self_test: bool = False) -> DashboardServer:
    last: Optional[OSError] = None
    for candidate in range(port, port + 40):
        try:
            return DashboardServer(("127.0.0.1", candidate), root, self_test)
        except OSError as exc:
            last = exc
    raise last if last is not None else OSError("no free port on 127.0.0.1")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Local daily API call dashboard template")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--port", type=int, default=None, help="dashboard port (default: 8787, or 8788 with --self-test)")
    parser.add_argument("--self-test", action="store_true", help="read/write .api-guardrail/temp/selfcheck instead of the real daily ledger")
    parser.add_argument("--reuse", action="store_true", help="open an already-running dashboard for this project, or start one in the background and return")
    parser.add_argument("--stop", action="store_true", help="stop the running dashboard for this project")
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-open", action="store_true", help="do not open a browser (automated tests only)")
    args = parser.parse_args(argv)
    if (
        args.no_open
        and not args.self_test
        and os.environ.get(TEST_MODE_ENV) != "1"
        and not args.serve
        and not args.stop
    ):
        print(
            "--no-open is reserved for automated tests; run with --reuse so the browser opens",
            file=sys.stderr,
        )
        return 2
    root = Path(args.root).resolve()
    port = args.port if args.port is not None else (
        DEFAULT_SELF_TEST_PORT if args.self_test else DEFAULT_PORT
    )
    if args.stop:
        return stop_dashboard(root, port, args.self_test)
    if args.reuse:
        existing = find_existing_dashboard(root, port, args.self_test)
        if existing:
            payload = probe_dashboard(urlparse(existing).port or port, timeout=0.3) or {}
            if payload.get("page_connected"):
                print(f"API guardrail dashboard is already open and refreshing: {existing}")
            else:
                print(f"API guardrail dashboard already running: {existing}")
                if not args.no_open and not open_dashboard(existing):
                    print(f"Could not open a browser; open {existing}", file=sys.stderr)
            return 0
        preferred = remembered_dashboard_port(root, args.self_test) or port
        existing = spawn_background_dashboard(root, preferred, args.self_test)
        if not existing:
            return 1
        print(f"API guardrail dashboard started in the background: {existing}")
        print(f"Log: {dashboard_log_path(root, args.self_test)}")
        print("The command returned; the dashboard keeps running. Stop it with --stop.")
        if not args.no_open and not open_dashboard(existing):
            print(f"Could not open a browser; open {existing}", file=sys.stderr)
        return 0
    try:
        server = make_server(root, port, args.self_test)
    except OSError as exc:
        print(f"cannot bind 127.0.0.1: {exc}", file=sys.stderr)
        return 1
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    try:
        write_dashboard_state(root, port, args.self_test)
    except OSError as exc:
        print(f"cannot write dashboard state: {exc}", file=sys.stderr)
    print(f"API guardrail dashboard: {url}")
    print("Press Ctrl+C to stop. Daily totals only; no data leaves this machine.")
    if not args.no_open and not open_dashboard(url):
        print(f"Could not open a browser; open {url}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        clear_dashboard_state(root, args.self_test)
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
