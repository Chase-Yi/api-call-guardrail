#!/usr/bin/env python3
"""User-supplied local price book for the api-call-guardrail skill.

Prices come **only** from the user. The coding agent must never browse, search,
or infer a price from the internet, vendor documentation, an invoice, or another
project. This helper records the user's answer once in
``.api-guardrail/registry.json`` so later runs read the stored price instead of
asking again.

Two pricing modes are supported:

* ``per_call`` — ``--amount`` + ``--unit`` (for example ``0.12 CNY`` per call);
* ``llm_tokens`` — ``--input-per-million`` + ``--output-per-million`` + ``--unit``.

An explicit ``unknown`` answer is a complete answer: it stores
``price: null``, ``price_known: false``, and a follow-up recommendation to ask
the project manager/owner. A missing price never blocks a run.

The helper writes only the project registry; it never reads ``.env``, never
queries a network, and never invents a price.

CLI examples:
    python scripts/price_book.py set --root . --type vendor::order_detail \
        --amount 0.12 --unit CNY --json
    python scripts/price_book.py set --root . --type llm::chat_completion \
        --mode llm_tokens --unit USD --input-per-million 0.50 \
        --output-per-million 1.50 --json
    python scripts/price_book.py unknown --root . --type vendor::order_detail --json
    python scripts/price_book.py show --root . --json

Exit codes: 0 success, 2 invalid input/registry, 3 API type not found.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_TYPE_LENGTH = 200
MAX_HISTORY = 100
PRICE_FOLLOWUP = (
    "Ask the project manager/owner for the real unit price and supply it later; "
    "the agent must not search the internet or invent a price."
)


class PriceBookError(RuntimeError):
    """Invalid input or an unreadable/unwritable registry."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _registry_path(root: Path) -> Path:
    return root / ".api-guardrail" / "registry.json"


def _read_registry(root: Path) -> Dict[str, Any]:
    path = _registry_path(root)
    if not path.is_file():
        raise PriceBookError(f"registry.json not found: {path}")
    try:
        registry = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PriceBookError(f"cannot read registry.json: {exc}") from exc
    if not isinstance(registry, dict):
        raise PriceBookError("registry.json must contain a JSON object")
    api_calls = registry.get("api_calls")
    if api_calls is None:
        registry["api_calls"] = []
    elif not isinstance(api_calls, list):
        raise PriceBookError("registry.json api_calls must be an array")
    return registry


def _write_registry(root: Path, registry: Dict[str, Any]) -> Path:
    path = _registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(registry, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise PriceBookError(f"cannot write registry.json: {exc}") from exc
    return path


def _valid_type(value: Any) -> str:
    if not isinstance(value, str):
        raise PriceBookError("--type is required")
    api_type = value.strip()
    if not api_type or len(api_type) > MAX_TYPE_LENGTH or "\n" in api_type or "\r" in api_type:
        raise PriceBookError("--type must be a short single-line string")
    return api_type


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise PriceBookError(f"{label} must be a finite non-negative number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise PriceBookError(f"{label} must be a finite non-negative number") from exc
    if not math.isfinite(number) or number < 0:
        raise PriceBookError(f"{label} must be a finite non-negative number")
    return number


def _unit(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PriceBookError("--unit is required (for example CNY, USD, credits)")
    unit = value.strip()
    if len(unit) > 40 or "\n" in unit or "\r" in unit:
        raise PriceBookError("--unit must be a short single-line string")
    return unit


def _find_type(registry: Dict[str, Any], api_type: str) -> Dict[str, Any]:
    for item in registry.get("api_calls") or []:
        if isinstance(item, dict) and str(item.get("type") or "") == api_type:
            return item
    raise PriceBookError(f"API type not found in registry: {api_type}")


def _record_discovery(
    item: Dict[str, Any],
    *,
    response: str,
    price_known: bool,
    source: str = "user",
    recommendation: Optional[str] = None,
) -> Dict[str, Any]:
    now = _now()
    discovery = item.get("price_discovery")
    if not isinstance(discovery, dict):
        discovery = {}
    discovery.setdefault("asked_at", now)
    discovery["response"] = response
    discovery["price_known"] = bool(price_known)
    discovery["source"] = source
    discovery["last_updated_at"] = now
    if response == "unknown":
        discovery["recommended_ask_project_owner"] = True
        discovery.setdefault("recommended_at", now)
        discovery["recommendation"] = recommendation or PRICE_FOLLOWUP
    else:
        discovery["recommended_ask_project_owner"] = False
        discovery.pop("recommendation", None)
    item["price_discovery"] = discovery
    return discovery


def _append_history(item: Dict[str, Any], price: Optional[Dict[str, Any]], event: str) -> None:
    history = item.get("price_history")
    if not isinstance(history, list):
        history = []
    history.append({
        "recorded_at": _now(),
        "event": event,
        "price": price,
        "source": "user",
    })
    item["price_history"] = history[-MAX_HISTORY:]


def set_price(
    root: Path,
    api_type: str,
    mode: str,
    unit: str,
    amount: Optional[float] = None,
    input_per_million: Optional[float] = None,
    output_per_million: Optional[float] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    """Record a user-supplied price in the registry."""
    clean_type = _valid_type(api_type)
    if mode not in {"per_call", "llm_tokens"}:
        raise PriceBookError("--mode must be per_call or llm_tokens")
    clean_unit = _unit(unit)
    registry = _read_registry(root)
    item = _find_type(registry, clean_type)

    previous = item.get("price")
    if mode == "per_call":
        if amount is None:
            raise PriceBookError("per_call mode requires --amount")
        price: Dict[str, Any] = {
            "amount": _number(amount, "--amount"),
            "unit": clean_unit,
            "per": "call",
        }
    else:
        if input_per_million is None or output_per_million is None:
            raise PriceBookError("llm_tokens mode requires --input-per-million and --output-per-million")
        price = {
            "unit": clean_unit,
            "input_per_million": _number(input_per_million, "--input-per-million"),
            "output_per_million": _number(output_per_million, "--output-per-million"),
        }
    item["pricing_mode"] = mode
    item["price"] = price
    _record_discovery(item, response="provided", price_known=True)
    if note:
        item["price_discovery"]["note"] = str(note)[:500]
    _append_history(item, price, "set")
    if isinstance(previous, dict) and previous != price:
        item["price_discovery"]["replaced_price"] = previous
    _write_registry(root, registry)
    return {
        "status": "ok",
        "type": clean_type,
        "pricing_mode": mode,
        "price": price,
        "price_discovery": item["price_discovery"],
        "price_history_count": len(item.get("price_history") or []),
        "registry": str(_registry_path(root)),
    }


def mark_unknown(root: Path, api_type: str, note: Optional[str] = None) -> Dict[str, Any]:
    """Record an explicit user 'unknown' answer and the follow-up recommendation."""
    clean_type = _valid_type(api_type)
    registry = _read_registry(root)
    item = _find_type(registry, clean_type)
    item["price"] = None
    discovery = _record_discovery(
        item,
        response="unknown",
        price_known=False,
        recommendation=PRICE_FOLLOWUP,
    )
    if note:
        discovery["note"] = str(note)[:500]
    _append_history(item, None, "unknown")
    _write_registry(root, registry)
    return {
        "status": "ok",
        "type": clean_type,
        "price": None,
        "price_discovery": discovery,
        "next_step": PRICE_FOLLOWUP,
        "registry": str(_registry_path(root)),
    }


def show_prices(root: Path, api_type: Optional[str] = None) -> Dict[str, Any]:
    registry = _read_registry(root)
    items: List[Dict[str, Any]] = []
    for item in registry.get("api_calls") or []:
        if not isinstance(item, dict):
            continue
        if api_type and str(item.get("type") or "") != api_type:
            continue
        items.append({
            "type": str(item.get("type") or ""),
            "pricing_mode": str(item.get("pricing_mode") or "per_call"),
            "price": item.get("price"),
            "price_discovery": item.get("price_discovery") if isinstance(item.get("price_discovery"), dict) else {},
            "price_history_count": len(item.get("price_history") or []) if isinstance(item.get("price_history"), list) else 0,
        })
    return {"status": "ok", "root": str(root), "api_types": items}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="User-supplied api-call price book")
    sub = parser.add_subparsers(dest="command", required=True)

    set_parser = sub.add_parser("set", help="record a user-supplied price")
    set_parser.add_argument("--root", default=".")
    set_parser.add_argument("--type", required=True)
    set_parser.add_argument("--mode", choices=["per_call", "llm_tokens"], default="per_call")
    set_parser.add_argument("--unit", required=True)
    set_parser.add_argument("--amount", type=float, default=None)
    set_parser.add_argument("--input-per-million", type=float, default=None)
    set_parser.add_argument("--output-per-million", type=float, default=None)
    set_parser.add_argument("--note", default=None)
    set_parser.add_argument("--json", action="store_true")

    unknown_parser = sub.add_parser("unknown", help="record an explicit user unknown answer")
    unknown_parser.add_argument("--root", default=".")
    unknown_parser.add_argument("--type", required=True)
    unknown_parser.add_argument("--note", default=None)
    unknown_parser.add_argument("--json", action="store_true")

    show_parser = sub.add_parser("show", help="show stored prices")
    show_parser.add_argument("--root", default=".")
    show_parser.add_argument("--type", default=None)
    show_parser.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"price_book: not a directory: {root}", file=sys.stderr)
        return 2
    try:
        if args.command == "set":
            payload = set_price(
                root=root,
                api_type=args.type,
                mode=args.mode,
                unit=args.unit,
                amount=args.amount,
                input_per_million=args.input_per_million,
                output_per_million=args.output_per_million,
                note=args.note,
            )
        elif args.command == "unknown":
            payload = mark_unknown(root, args.type, args.note)
        else:
            payload = show_prices(root, args.type)
    except PriceBookError as exc:
        print(f"price_book: {exc}", file=sys.stderr)
        return 3 if str(exc).startswith("API type not found") else 2
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"status: {payload['status']}")
        if "api_types" in payload:
            for item in payload["api_types"]:
                price = item.get("price")
                print(f"  {item['type']}\t{item['pricing_mode']}\t"
                      f"{json.dumps(price) if price is not None else 'unknown'}")
        else:
            print(f"type: {payload['type']}")
            print(f"price: {json.dumps(payload['price']) if payload['price'] is not None else 'unknown'}")
            if payload.get("next_step"):
                print(f"next step: {payload['next_step']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
