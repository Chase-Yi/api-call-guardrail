#!/usr/bin/env python3
"""Per-tool billing checklist for LLM tool loops.

Every tool reachable from a model's tool list needs a recorded answer before a
guarded run: is the API behind the tool paid (``Paid API``), local/free
(``Not paid``), or unknown (``Unknown``, treated as paid)? A paid/unknown tool
also needs an API type with a recorded price answer (``provided`` or
``unknown``).

Commands::

    python scripts/tool_billing.py list   --root . [--json]
    python scripts/tool_billing.py record --root . --loop llm_tool_calling.py:107 \\
        --tool get_paid_weather --handler llm_tool_calling.py:25 \\
        --billing paid --api-type vendor::paid_weather
    python scripts/tool_billing.py gaps   --root . [--json]

Exit codes: ``0`` every tool answered; ``1`` at least one unanswered tool or a
paid tool without an API type/price answer (do not run); ``2`` usage error or a
missing/invalid project record. The script never reads ``.env`` and never makes
a network request. It is a checklist helper; the dashboard renders the same
answers in the LLM tool calls view.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BILLING_VALUES = {"paid", "free", "unknown"}
DEFAULT_REPORT = ".api-guardrail/scan/latest.json"


def registry_path(root: Path) -> Path:
    return root / ".api-guardrail" / "registry.json"


def read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(path.parent),
        prefix=path.name + ".", suffix=".tmp", delete=False, newline="\n",
    )
    try:
        with handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    finally:
        try:
            if os.path.exists(handle.name):
                os.unlink(handle.name)
        except OSError:
            pass


def norm(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def split_location(value: Any) -> Tuple[str, Optional[int]]:
    text = norm(value)
    if ":" not in text:
        return text, None
    head, _, tail = text.rpartition(":")
    if tail.isdigit():
        return head, int(tail)
    return text, None


def same_file(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return left == right or left.endswith("/" + right) or right.endswith("/" + left)


def load_registry(root: Path) -> Dict[str, Any]:
    payload = read_json(registry_path(root))
    if not isinstance(payload, dict):
        raise SystemExit(
            "tool_billing: .api-guardrail/registry.json is missing or invalid"
        )
    return payload


def load_scan_report(root: Path, registry: Dict[str, Any]) -> Dict[str, Any]:
    scan = registry.get("scan") if isinstance(registry.get("scan"), dict) else {}
    report_value = str(scan.get("report") or DEFAULT_REPORT)
    payload = read_json(root / report_value)
    return payload if isinstance(payload, dict) else {}


def _site_tools(site: Dict[str, Any]) -> List[str]:
    tools = [
        str(item.get("name") or "")
        for item in (site.get("tools") or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    for key in ("paid_tools_only", "unknown_tools_only"):
        for item in site.get(key) or []:
            if isinstance(item, dict) and str(item.get("name") or "").strip():
                name = str(item.get("name"))
                if name not in tools:
                    tools.append(name)
    return tools


def collect_findings(root: Path, registry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One finding per tool-call risk point, from the report plus manual entries."""
    report = load_scan_report(root, registry)
    block = report.get("agent_tool_calls") if isinstance(report.get("agent_tool_calls"), dict) else {}
    findings: List[Dict[str, Any]] = []
    ranges: List[Tuple[str, int, int]] = []
    for site in (block.get("sites") or [])[:100]:
        if not isinstance(site, dict):
            continue
        file_display = norm(site.get("file_display") or site.get("file"))
        line = site.get("line") if isinstance(site.get("line"), int) else None
        end_line = site.get("end_line") if isinstance(site.get("end_line"), int) else line
        findings.append({
            "file": file_display,
            "line": line,
            "end_line": end_line,
            "tools": _site_tools(site),
            "source": "scan",
        })
        if line is not None:
            ranges.append((file_display, line, end_line if end_line is not None else line))
    for item in registry.get("agent_tool_calls") or []:
        if not isinstance(item, dict):
            continue
        loop = str(item.get("loop") or "")
        file_display, line = split_location(loop)
        if not file_display:
            continue
        if line is not None and any(
            same_file(file_display, scan_file) and start <= line <= end
            for scan_file, start, end in ranges
        ):
            continue
        tools = [
            str(name) for name in (item.get("paid_tools") or [])
            if isinstance(name, str) and name.strip()
        ]
        findings.append({
            "file": file_display,
            "line": line,
            "end_line": line,
            "tools": tools,
            "source": "manual",
        })
    return findings


def find_check(
    checks: List[Dict[str, Any]], file_display: str, line: Optional[int], tool: str
) -> Optional[Dict[str, Any]]:
    for check in checks:
        if str(check.get("tool") or "") != tool:
            continue
        check_file, check_line = split_location(check.get("loop"))
        if not same_file(check_file, file_display):
            continue
        if line is None or check_line is None or check_line == line:
            return check
    for check in checks:
        if str(check.get("tool") or "") != tool:
            continue
        check_file, _ = split_location(check.get("loop"))
        if same_file(check_file, file_display):
            return check
    return None


def api_types(registry: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for item in registry.get("api_calls") or []:
        if not isinstance(item, dict):
            continue
        api_type = str(item.get("type") or "").strip()
        if api_type:
            result[api_type] = item
    return result


def price_state(registry: Dict[str, Any], api_type: str) -> str:
    if not api_type:
        return "api type missing"
    api = api_types(registry).get(api_type)
    if api is None:
        return "api type not registered"
    discovery = api.get("price_discovery") if isinstance(api.get("price_discovery"), dict) else {}
    response = str(discovery.get("response") or "").strip().lower()
    if response == "provided" or discovery.get("price_known") is True:
        return "price provided"
    if response == "unknown" or (
        discovery.get("price_known") is False and discovery.get("asked_at")
    ):
        return "price unknown (asked)"
    if discovery.get("asked_at"):
        return "price answer recorded"
    if isinstance(api.get("price"), dict):
        return "price recorded (no discovery record)"
    return "price question missing"


def build_rows(root: Path, registry: Dict[str, Any]) -> List[Dict[str, Any]]:
    checks = [
        check for check in (registry.get("tool_billing_checks") or [])
        if isinstance(check, dict)
    ]
    rows: List[Dict[str, Any]] = []
    for finding in collect_findings(root, registry):
        loop = (
            f"{finding['file']}:{finding['line']}"
            if finding.get("line") is not None else str(finding.get("file") or "")
        )
        tools = finding.get("tools") or [""]
        for tool in tools:
            row: Dict[str, Any] = {
                "loop": loop,
                "tool": tool or "(no tool name resolved)",
                "billing": "",
                "api_type": "",
                "handler": "",
                "asked_at": "",
                "price_state": "",
                "status": "gap",
                "source": finding.get("source") or "scan",
            }
            check = find_check(checks, str(finding.get("file") or ""), finding.get("line"), tool) if tool else None
            if check is None:
                rows.append(row)
                continue
            billing = str(check.get("billing") or "")
            row["billing"] = billing
            row["api_type"] = str(check.get("api_type") or "")
            row["handler"] = norm(check.get("handler"))
            row["asked_at"] = str(check.get("asked_at") or "")
            if billing == "free":
                row["status"] = "answered"
            elif billing in {"paid", "unknown"}:
                state = price_state(registry, row["api_type"])
                row["price_state"] = state
                row["status"] = (
                    "answered" if state not in {
                        "api type missing", "api type not registered", "price question missing",
                    } else "price-gap"
                )
            else:
                row["status"] = "gap"
            rows.append(row)
    return rows


def print_rows(rows: List[Dict[str, Any]], as_json: bool) -> None:
    if as_json:
        print(json.dumps({"rows": rows}, indent=2, ensure_ascii=False))
        return
    if not rows:
        print("no tool-call risk points found (is the scan report present?)")
        return
    print("loop\ttool\tbilling\tapi_type\tprice\tstatus")
    for row in rows:
        print(
            f"{row['loop']}\t{row['tool']}\t{row['billing'] or '-'}\t"
            f"{row['api_type'] or '-'}\t{row['price_state'] or '-'}\t{row['status']}"
        )


def command_list(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    registry = load_registry(root)
    print_rows(build_rows(root, registry), args.json)
    return 0


def command_gaps(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    registry = load_registry(root)
    rows = build_rows(root, registry)
    gaps = [row for row in rows if row["status"] == "gap"]
    price_gaps = [row for row in rows if row["status"] == "price-gap"]
    if args.json:
        print(json.dumps({
            "ok": not gaps and not price_gaps,
            "gap_count": len(gaps),
            "price_gap_count": len(price_gaps),
            "gaps": gaps,
            "price_gaps": price_gaps,
        }, indent=2, ensure_ascii=False))
    else:
        if not gaps and not price_gaps:
            print("tool billing: every tool has a recorded paid/free answer")
        for row in gaps:
            print(f"UNANSWERED {row['loop']} tool={row['tool']} source={row['source']}")
        for row in price_gaps:
            print(
                f"PRICE GAP {row['loop']} tool={row['tool']} billing={row['billing']} "
                f"api_type={row['api_type'] or '-'} ({row['price_state']})"
            )
    return 0 if not gaps and not price_gaps else 1


def command_record(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    registry = load_registry(root)
    loop = norm(args.loop)
    loop_file, loop_line = split_location(loop)
    if not loop_file or loop_line is None:
        print("tool_billing: --loop must be file:line", file=sys.stderr)
        return 2
    tool = str(args.tool or "").strip()
    if not tool:
        print("tool_billing: --tool is required", file=sys.stderr)
        return 2
    billing = str(args.billing or "").strip().lower()
    if billing not in BILLING_VALUES:
        print("tool_billing: --billing must be paid, free, or unknown", file=sys.stderr)
        return 2
    api_type = str(args.api_type or "").strip()
    if billing in {"paid", "unknown"}:
        if not api_type:
            print("tool_billing: paid/unknown requires --api-type", file=sys.stderr)
            return 2
        if api_type not in api_types(registry):
            print(
                f"tool_billing: API type not registered: {api_type}; add it to api_calls first",
                file=sys.stderr,
            )
            return 2
    if billing == "free":
        api_type = ""
    asked_at = str(args.asked_at or "").strip() or datetime.now(timezone.utc).isoformat()
    check = {
        "loop": loop,
        "tool": tool,
        "handler": norm(args.handler),
        "billing": billing,
        "api_type": api_type or None,
        "asked_at": asked_at,
        "source": "user",
    }
    checks = [
        item for item in (registry.get("tool_billing_checks") or [])
        if isinstance(item, dict)
    ]
    replaced = False
    for index, item in enumerate(checks):
        if str(item.get("tool") or "") == tool and same_file(
            split_location(item.get("loop"))[0], loop_file
        ) and split_location(item.get("loop"))[1] in {None, loop_line}:
            checks[index] = check
            replaced = True
            break
    if not replaced:
        checks.append(check)
    registry["tool_billing_checks"] = checks
    registry["updated_at"] = datetime.now(timezone.utc).isoformat()
    write_json_atomic(registry_path(root), registry)
    payload = {
        "recorded": True,
        "replaced": replaced,
        "check": check,
        "price_state": price_state(registry, api_type) if billing in {"paid", "unknown"} else "",
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Per-tool billing checklist for LLM tool loops")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="show every tool and its billing answer")
    list_parser.add_argument("--json", action="store_true")

    gaps_parser = subparsers.add_parser("gaps", help="exit 1 when any tool is unanswered")
    gaps_parser.add_argument("--json", action="store_true")

    record_parser = subparsers.add_parser("record", help="record one Tool -> API billing answer")
    record_parser.add_argument("--loop", required=True, help="tool-call risk point file:line")
    record_parser.add_argument("--tool", required=True, help="tool/function name")
    record_parser.add_argument("--handler", default="", help="handler file:line (optional)")
    record_parser.add_argument("--billing", required=True, choices=sorted(BILLING_VALUES))
    record_parser.add_argument("--api-type", default="", help="API type for paid/unknown tools")
    record_parser.add_argument("--asked-at", default="", help="ISO timestamp (default: now)")

    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        print(f"tool_billing: not a directory: {root}", file=sys.stderr)
        return 2
    if args.command == "list":
        return command_list(args)
    if args.command == "gaps":
        return command_gaps(args)
    return command_record(args)


if __name__ == "__main__":
    sys.exit(main())
