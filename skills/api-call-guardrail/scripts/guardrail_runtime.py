#!/usr/bin/env python3
"""
guardrail_runtime -- drop-in bootstrap that puts a paid-API application under the
guardrail: recost telemetry + a hard spend circuit breaker.

Put this in the application entrypoint, before any API client is constructed:

    import guardrail_runtime as guardrail
    guardrail.start()

    # ... the rest of your program runs unchanged ...

What it does
------------
1. Loads ``.api-guardrail/config.json`` and ``.api-guardrail/pricing.json``.
2. Refuses to start when an approval is required and none is present (fail closed).
3. Calls ``recost.init(...)`` in local file mode, tagging every telemetry window with
   ``environment = "run:<run_id>"`` so windows can be attributed to this run.
4. Wraps urllib3 / httpx / aiohttp **in front of** recost's patches so that every
   outbound request is priced and counted *before* it leaves the process. When the
   approved budget or call ceiling is crossed, :class:`BudgetExceeded` is raised
   instead of the request being sent.
5. Writes ``<run_dir>/runtime.json`` on exit so the CLI can reconcile predicted vs
   actual even for processes that bypassed ``guardrail.py run``.

Environment contract (set by ``guardrail.py run``)
--------------------------------------------------
GUARDRAIL_RUN_ID            run identifier
GUARDRAIL_RUN_DIR           absolute directory for this run's artifacts
GUARDRAIL_APPROVAL          path to the approval JSON
GUARDRAIL_ROOT              repository root
GUARDRAIL_MAX_USD           hard cost ceiling in USD
GUARDRAIL_MAX_CALLS         hard call ceiling
GUARDRAIL_ON_BREACH         "raise" (default) | "exit"
GUARDRAIL_REQUIRE_APPROVAL  "1" -> refuse to start without a valid approval
GUARDRAIL_PROJECT_ID        recost project id (file name of the NDJSON stream)
GUARDRAIL_ALLOW_UNPRICED    "1" -> do not block on endpoints with no known price
GUARDRAIL_DISABLE           "1" -> start() becomes a no-op

Without ``guardrail.py run`` the module still works: it generates an ad-hoc run id,
records telemetry, and enforces whatever ceilings are configured.
"""

from __future__ import annotations

import atexit
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "start",
    "stop",
    "snapshot",
    "track",
    "Runtime",
    "BudgetExceeded",
    "ApprovalRequired",
    "UnpricedCall",
    "DailyLimitExceeded",
    "get_runtime",
]

VERSION = "1.19.3"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class GuardrailError(RuntimeError):
    """Base class for guardrail runtime errors."""


class BudgetExceeded(GuardrailError):
    """The approved cost or call ceiling was crossed; the request was not sent."""


class ApprovalRequired(GuardrailError):
    """No valid approval exists for this run and require_approval is on."""


class UnpricedCall(GuardrailError):
    """An outbound request hit an endpoint with no known unit price."""


class DailyLimitExceeded(BudgetExceeded):
    """A per-endpoint (or all-endpoints) daily allowance was exhausted.

    Subclasses :class:`BudgetExceeded` so existing ``except BudgetExceeded``
    handlers stop the run, while still being distinguishable by type.
    """


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        import json
        # utf-8-sig: a BOM (Notepad, PowerShell) must not hide the whole config.
        with path.open("r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except Exception:
        return default


def _write_json(path: Path, obj: Any) -> None:
    import json
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(obj, fh, indent=2, ensure_ascii=False, default=str)
            fh.write("\n")
        tmp.replace(path)
    except Exception:
        pass


def _bool_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _safe_print(text: str, **kwargs: Any) -> None:
    """Print a guardrail message without letting a cp1252 console kill accounting.

    Endpoint names and URLs can contain non-ASCII characters. A UnicodeEncodeError
    from ``print`` used to be caught by the HTTP wrapper as a failed accounting
    step, turning a valid request into a false BudgetExceeded.
    """
    try:
        print(text, **kwargs)
    except UnicodeEncodeError:
        try:
            print(text.encode("ascii", "backslashreplace").decode("ascii"), **kwargs)
        except Exception:
            pass


def _finite_or_none(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _float_env(name: str, default: Optional[float]) -> Optional[float]:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return _finite_or_none(default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _finite_or_none(default)
    return value if math.isfinite(value) else _finite_or_none(default)


def _int_env(value: Any, default: int) -> int:
    """config.json is hand-edited: a string where an int belongs must not raise."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _config_enabled(value: Any, default: bool = True) -> bool:
    """Read a boolean flag from hand-edited config, accepting "false"/"0"/"off"."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off", "disabled"}
    return default


def _parse_approval_expiry(value: Any) -> Optional[datetime]:
    """Parse an approval expiry without letting a malformed value crash/fail open.

    Returns an aware UTC datetime, or None when the value is missing or invalid.
    The caller treats None as a hard approval failure.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _ceiling_value(raw: Any, name: str) -> Optional[float]:
    """Validate one run ceiling from an env var, approval or config.

    ``None``/empty means unset. Anything else must be a finite, non-negative
    number; treating an invalid value as None would silently remove the brake.
    """
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    if isinstance(raw, bool):
        raise GuardrailError(f"guardrail: {name} must be a finite non-negative number")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise GuardrailError(
            f"guardrail: {name} must be a finite non-negative number"
        ) from exc
    if not math.isfinite(value) or value < 0:
        raise GuardrailError(
            f"guardrail: {name} must be a finite non-negative number"
        )
    return value


def _safe_run_id(value: Optional[str]) -> Optional[str]:
    text = str(value or "").strip()
    reserved = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} \
        | {f"lpt{i}" for i in range(1, 10)}
    if (not text or len(text) > 120 or text in {".", ".."} or ".." in text
            or text.endswith(".")
            or text.split(".", 1)[0].lower() in reserved
            or not re.fullmatch(r"[A-Za-z0-9._-]+", text)):
        return None
    return text


def _find_root() -> Path:
    env = os.environ.get("GUARDRAIL_ROOT")
    if env:
        return Path(env).resolve()
    here = Path.cwd().resolve()
    for candidate in [here, *here.parents]:
        if (candidate / ".api-guardrail" / "config.json").exists():
            return candidate
    return here


def _split_url(url: str) -> Tuple[str, str]:
    from urllib.parse import urlparse
    try:
        p = urlparse(url)
        return (p.hostname or "").lower(), (p.path or "/")
    except Exception:
        return "", "/"


def _redact_url_text(value: Any) -> str:
    """Remove credentials from a URL before it appears in an error/breach file.

    A paid API often carries its key in the query string. The breaker's messages
    and `breach.json` are read by agents and dashboards, so they must not become
    a second copy of that key.
    """
    text = str(value or "")
    text = re.sub(r"(://)[^/@\s]+@", r"\1***@", text)
    # Scheme-less DSNs (`user:pass@host`) and header values are also common.
    text = re.sub(r"\b([A-Za-z0-9._%+\-]+):([^@\s/]+)@([A-Za-z0-9.\-]+)",
                  r"\1:***@\3", text)
    text = re.sub(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/\-=]+", r"\1 ***", text)

    def query(match: "re.Match[str]") -> str:
        name, val = match.group(2), match.group(3)
        secret = re.search(
            r"(?i)(key|token|secret|password|passwd|credential|auth|sig|session|cookie)",
            name)
        return f"{match.group(1)}{name}={'***' if secret else val}"

    text = re.sub(
        r"([?&#;])([A-Za-z0-9_.\-]+)=([^&#;\s]+)", query, text)
    return text


def _host_matches(pattern: Any, host: Any) -> bool:
    pattern = str(pattern or "").strip().lower()
    host = str(host or "").strip().lower()
    if not pattern or not host:
        return False
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return host == pattern


# ---------------------------------------------------------------------------
# Price resolution (mirrors scripts/guardrail.py PricingCatalog)
# ---------------------------------------------------------------------------

class _Prices:
    def __init__(self, pricing_path: Path) -> None:
        doc = _read_json(pricing_path, {}) or {}
        if not isinstance(doc, dict):
            doc = {}
        self.currency = doc.get("currency", "USD")
        raw_overrides = doc.get("overrides", {})
        self.overrides: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_overrides, dict):
            for key, value in raw_overrides.items():
                if not isinstance(key, str):
                    continue
                if isinstance(value, dict):
                    self.overrides[key] = value
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.overrides[key] = {"usd_per_call": float(value)}
        custom = doc.get("custom_rules", [])
        self.custom_rules: List[Dict[str, Any]] = (
            [r for r in custom if isinstance(r, dict)] if isinstance(custom, list) else [])
        self.builtin: List[Dict[str, Any]] = self._load_builtin(pricing_path.parent)

    @staticmethod
    def _load_builtin(state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
        try:
            import recost  # type: ignore

            rules = [
                {
                    "host_pattern": r.host_pattern,
                    "path_prefix": r.path_prefix,
                    "provider": r.provider,
                    "endpoint": r.endpoint_category,
                    "usd_per_call": round((r.cost_per_request_cents or 0.0) / 100.0, 6),
                }
                for r in getattr(recost, "BUILTIN_PROVIDERS", [])
            ]
            if rules:
                return rules
        except Exception:
            pass

        snapshot = _read_json(
            Path(__file__).resolve().parent.parent / "assets" / "recost_builtin_prices.json",
            {},
        ) or {}
        raw_rules = snapshot.get("rules") if isinstance(snapshot, dict) else []
        if not isinstance(raw_rules, list) or not raw_rules:
            project_snapshot = state_dir / "recost_builtin_prices.json" if state_dir else None
            if project_snapshot is not None:
                snapshot = _read_json(project_snapshot, {}) or {}
                raw_rules = snapshot.get("rules") if isinstance(snapshot, dict) else []
        if not isinstance(raw_rules, list):
            return []
        return [dict(rule) for rule in raw_rules if isinstance(rule, dict)]

    def resolve_url(self, url: str) -> Tuple[Optional[Dict[str, Any]], str, str]:
        host, path = _split_url(url)
        for rule in self.custom_rules:
            if not _host_matches(rule.get("host_pattern", ""), host):
                continue
            prefix = rule.get("path_prefix")
            if prefix and not path.startswith(str(prefix)):
                continue
            provider = rule.get("provider", "unknown")
            endpoint = rule.get("endpoint") or path
            override = self.overrides.get(f"{provider}::{endpoint}")
            if isinstance(override, dict):
                merged = dict(rule)
                merged.update(override)
                return merged, provider, endpoint
            return rule, provider, endpoint
        for rule in self.builtin:
            if not _host_matches(rule.get("host_pattern", ""), host):
                continue
            prefix = rule.get("path_prefix")
            if prefix and not path.startswith(str(prefix)):
                continue
            provider = rule.get("provider", "unknown")
            endpoint = rule.get("endpoint") or path
            override = self.overrides.get(f"{provider}::{endpoint}")
            if isinstance(override, dict):
                merged = dict(rule)
                merged.update(override)
                return merged, provider, endpoint
            return rule, provider, endpoint
        return None, host or "unknown", path

    def resolve_key(self, provider: str, endpoint: str) -> Optional[float]:
        """Price a ``provider::endpoint`` pair directly, without a URL."""
        def valid(value: Any) -> Optional[float]:
            if value is None or isinstance(value, bool):
                return None
            try:
                price = float(value)
            except (TypeError, ValueError):
                return None
            # A negative price must never offset spend already counted.
            return price if math.isfinite(price) and price >= 0 else None

        override = self.overrides.get(f"{provider}::{endpoint}")
        if isinstance(override, dict) and override.get("usd_per_call") is not None:
            return valid(override.get("usd_per_call"))
        for rule in self.custom_rules:
            if rule.get("provider") == provider and rule.get("endpoint") == endpoint:
                return valid(rule.get("usd_per_call"))
        for rule in self.builtin:
            if rule.get("provider") == provider and rule.get("endpoint") == endpoint:
                return valid(rule.get("usd_per_call"))
        return None


# ---------------------------------------------------------------------------
# Daily allowances
# ---------------------------------------------------------------------------
#
# A run budget answers "how much may this execution spend". A daily allowance
# answers "how much may this endpoint spend today, across every execution".
# The second one is what stops an agent that re-runs the same command twenty
# times: each run stays under its own ceiling, but the day does not.
#
# Storage is an append-only journal per calendar day:
#
#     .api-guardrail/ledger/daily-2026-11-28.jsonl
#     {"t":"2026-11-28T11:02:03Z","k":"vendor/order_detail","u":0.12,"r":"run-..."}
#
# Append-only means no locking, crash-safe, and shared by every process on the
# machine that uses the same repository. The file is replayed on start to
# rebuild today's totals.

def _local_today() -> str:
    return datetime.now().date().isoformat()


def _clean_rule(raw: Any) -> Dict[str, Optional[float]]:
    """Normalise one daily rule to {max_calls, max_usd}.

    A non-empty value that is not a finite non-negative number is rejected:
    silently dropping it would turn a typo into "no daily cap" and fail open.
    Empty strings are treated as unset so hand-edited templates remain usable.
    """
    out: Dict[str, Optional[float]] = {"max_calls": None, "max_usd": None}
    if not isinstance(raw, dict):
        return out
    for field_name in ("max_calls", "max_usd"):
        value = raw.get(field_name)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, bool):
            raise GuardrailError(
                f"guardrail: daily_limits.{field_name} must be a finite non-negative number")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise GuardrailError(
                f"guardrail: daily_limits.{field_name} must be a finite non-negative number"
            ) from exc
        if not math.isfinite(number) or number < 0:
            raise GuardrailError(
                f"guardrail: daily_limits.{field_name} must be a finite non-negative number")
        out[field_name] = number
    return out


@dataclass
class DailyLedger:
    """Per-endpoint daily counters with hard caps."""

    root: Path
    limits: Dict[str, Any] = field(default_factory=dict)
    run_id: str = ""
    enabled: bool = True

    calls: Dict[str, int] = field(default_factory=dict)
    usd: Dict[str, float] = field(default_factory=dict)
    total_calls: int = 0
    total_usd: float = 0.0
    tripped: bool = False
    tripped_reason: str = ""

    _fh: Any = field(default=None, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    # -- config ----------------------------------------------------------

    @staticmethod
    def normalize_limits(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        raw = raw if isinstance(raw, dict) else {}
        per = raw.get("per_endpoint") or raw.get("per_api") or {}
        if not isinstance(per, dict):
            per = {}
        clean: Dict[str, Any] = {
            "default": _clean_rule(raw.get("default")),
            "per_endpoint": {str(k): _clean_rule(v) for k, v in per.items()},
            "global": _clean_rule(raw.get("global")),
        }
        return clean

    def rule_for(self, key: str) -> Dict[str, Any]:
        per = self.limits.get("per_endpoint") or {}
        if key in per:
            return per[key]
        return self.limits.get("default") or {}

    # -- storage ---------------------------------------------------------

    def journal_path(self, day: Optional[str] = None) -> Path:
        return self.root / ".api-guardrail" / "ledger" / f"daily-{day or _local_today()}.jsonl"

    def load(self) -> "DailyLedger":
        if not self.enabled:
            return self
        path = self.journal_path()
        try:
            if not path.exists():
                return self
            with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(row, dict):
                        continue
                    key = str(row.get("k", "unknown/unknown"))
                    try:
                        cost = float(row.get("u", 0.0) or 0.0)
                    except (TypeError, ValueError):
                        cost = 0.0
                    # Negative rows would refund the day and defeat the cap; a
                    # corrupted journal is treated as zero cost, never a credit.
                    if not math.isfinite(cost) or cost < 0:
                        cost = 0.0
                    self.calls[key] = self.calls.get(key, 0) + 1
                    self.usd[key] = self.usd.get(key, 0.0) + cost
                    self.total_calls += 1
                    self.total_usd += cost
        except OSError:
            pass
        return self

    def _append(self, key: str, cost: float) -> None:
        if not self.enabled:
            return
        try:
            if self._fh is None:
                path = self.journal_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                # Line-buffered: a crash/kill must not lose calls that were already
                # counted in this process, or the next process gets a fresh allowance.
                self._fh = path.open("a", encoding="utf-8", newline="\n", buffering=1)
            import json as _json
            self._fh.write(_json.dumps({
                "t": _now_iso(), "k": key, "u": round(cost, 6), "r": self.run_id,
            }) + "\n")
        except OSError:
            pass  # never break the host program because the ledger is unwritable

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    # -- enforcement -----------------------------------------------------

    def check(self, key: str, cost: Optional[float]) -> None:
        """Raise :class:`DailyLimitExceeded` if spending now would cross a cap."""
        if not self.enabled:
            return
        with self._lock:
            if self.tripped:
                raise DailyLimitExceeded(
                    f"guardrail: daily allowance already exhausted ({self.tripped_reason}). "
                    f"Blocked {key}."
                )

            reasons: List[str] = []

            rule = self.rule_for(key)
            used_calls = self.calls.get(key, 0)
            used_usd = self.usd.get(key, 0.0)
            if rule.get("max_calls") is not None and used_calls + 1 > float(rule["max_calls"]):
                reasons.append(
                    f"{key}: {used_calls:,}/{int(rule['max_calls']):,} calls used today")
            if (rule.get("max_usd") is not None and cost is not None
                    and used_usd + cost > float(rule["max_usd"]) + 1e-9):
                reasons.append(
                    f"{key}: ${used_usd:,.2f}/${float(rule['max_usd']):,.2f} used today")

            g = self.limits.get("global") or {}
            if g.get("max_calls") is not None and self.total_calls + 1 > float(g["max_calls"]):
                reasons.append(
                    f"all endpoints: {self.total_calls:,}/{int(g['max_calls']):,} calls used today")
            if g.get("max_usd") is not None and cost is not None \
                    and self.total_usd + cost > float(g["max_usd"]) + 1e-9:
                reasons.append(
                    f"all endpoints: ${self.total_usd:,.2f}/${float(g['max_usd']):,.2f} used today")

            if reasons:
                self.tripped = True
                self.tripped_reason = "; ".join(reasons)
                raise DailyLimitExceeded(
                    "guardrail: DAILY LIMIT REACHED -- " + self.tripped_reason
                    + ". Calls are blocked until the counter resets at local midnight "
                      "(delete the ledger file only if you intend to reset it)."
                )

    def record(self, key: str, cost: Optional[float]) -> None:
        if not self.enabled:
            return
        try:
            value = float(cost or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value) or value < 0:
            value = 0.0
        with self._lock:
            self.calls[key] = self.calls.get(key, 0) + 1
            self.usd[key] = self.usd.get(key, 0.0) + value
            self.total_calls += 1
            self.total_usd += value
            self._append(key, value)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            endpoints = []
            for key in sorted(set(self.calls) | set(self.usd)):
                rule = self.rule_for(key)
                used_calls = self.calls.get(key, 0)
                used_usd = self.usd.get(key, 0.0)
                endpoints.append({
                    "key": key,
                    "calls": used_calls,
                    "usd": round(used_usd, 6),
                    "max_calls": rule.get("max_calls"),
                    "max_usd": rule.get("max_usd"),
                    "remaining_calls": (None if rule.get("max_calls") is None
                                        else max(0.0, float(rule["max_calls"]) - used_calls)),
                    "remaining_usd": (None if rule.get("max_usd") is None
                                      else max(0.0, float(rule["max_usd"]) - used_usd)),
                })
            return {
                "day": _local_today(),
                "journal": str(self.journal_path()),
                "enabled": self.enabled,
                "tripped": self.tripped,
                "tripped_reason": self.tripped_reason,
                "total_calls": self.total_calls,
                "total_usd": round(self.total_usd, 6),
                "limits": self.limits,
                "endpoints": endpoints,
            }

# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------

@dataclass
class BudgetGuard:
    prices: _Prices
    run_id: str
    run_dir: Path
    max_usd: Optional[float] = None
    max_calls: Optional[float] = None
    on_breach: str = "raise"
    block_unpriced: bool = True
    exclude_hosts: List[str] = field(default_factory=list)
    exclude_patterns: List[str] = field(default_factory=list)
    enabled: bool = True
    daily: Optional[DailyLedger] = None
    pricing_mode: str = "cost"

    attempts: int = 0
    unpriced_attempts: int = 0
    usd: float = 0.0
    tripped: bool = False
    started_at: str = field(default_factory=lambda: _now_iso())
    by_key: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _patches: List[Tuple[Any, str, Any]] = field(default_factory=list, repr=False)
    _warned: bool = False

    # -- pricing ---------------------------------------------------------

    def price_for(self, url: str) -> Tuple[Optional[float], str, str]:
        entry, provider, endpoint = self.prices.resolve_url(url)
        price = None
        if entry is not None and entry.get("usd_per_call") is not None:
            try:
                price = float(entry["usd_per_call"])
            except (TypeError, ValueError):
                price = None
            if price is not None and (not math.isfinite(price) or price < 0):
                price = None
        override = self.prices.overrides.get(f"{provider}::{endpoint}")
        if isinstance(override, dict) and override.get("usd_per_call") is not None:
            try:
                price = float(override["usd_per_call"])
            except (TypeError, ValueError):
                price = None
            if price is not None and (not math.isfinite(price) or price < 0):
                price = None
        return price, provider, endpoint

    def is_excluded(self, url: str, host: str) -> bool:
        hosts = self.exclude_hosts if isinstance(self.exclude_hosts, list) else []
        patterns = self.exclude_patterns if isinstance(self.exclude_patterns, list) else []
        if host in hosts:
            return True
        for pattern in patterns:
            text = str(pattern or "")
            if text and (text in url or text in host):
                return True
        return False

    # -- metering --------------------------------------------------------

    def before_request(self, url: str, method: str = "GET") -> None:
        """Price + count a request about to be sent. Raises before it leaves the process."""
        if not self.enabled:
            return
        host, _path = _split_url(url)
        if self.is_excluded(url, host):
            return
        price, provider, endpoint = self.price_for(url)
        # Only the message label is redacted; pricing already used the real URL.
        self._account(provider, endpoint, price, method, _redact_url_text(url))

    def before_key(self, provider: str, endpoint: str, method: str = "CALL") -> None:
        """Meter a call identified by ``provider::endpoint`` rather than by URL."""
        if not self.enabled:
            return
        price = self.prices.resolve_key(provider, endpoint)
        self._account(provider, endpoint, price, method,
                      _redact_url_text(f"{provider}::{endpoint}"))

    def _account(self, provider: str, endpoint: str, price: Optional[float],
                 method: str, label: str) -> None:
        key = f"{provider}/{endpoint}"
        daily_key = f"{provider}::{endpoint}"
        with self._lock:
            if self.tripped:
                raise BudgetExceeded(
                    f"guardrail: run {self.run_id} is already over budget "
                    f"({len(self.by_key)} endpoints; ${self.usd:,.2f} spent, "
                    f"{self.attempts:,} calls). Blocked {method} {label}"
                )

            # 1. The endpoint must be priced before it is allowed out.
            if price is None and self.block_unpriced:
                with self._lock:
                    self.unpriced_attempts += 1
                raise UnpricedCall(
                    f"guardrail: no unit price for {key} ({method} {label}). "
                    f"Record one with: python scripts/guardrail.py price --set "
                    f"{provider}::{endpoint}=<USD_PER_CALL> --source user"
                )

            # 2. Today's allowance for this endpoint (and for all endpoints).
            if self.daily is not None:
                try:
                    self.daily.check(daily_key, price)
                except DailyLimitExceeded as exc:
                    self._write_breach("daily_limit", str(exc),
                                       {"daily": self.daily.snapshot()})
                    if self.on_breach == "exit":
                        _safe_print(f"[guardrail] {exc} Exiting with code 4.", flush=True)
                        self._snapshot()
                        # os._exit() skips atexit: flush the ledger before dying, or
                        # the calls that led to this breach may be lost and the next
                        # process would get a fresh daily allowance.
                        if self.daily is not None:
                            try:
                                self.daily.close()
                            except Exception:
                                pass
                        os._exit(4)
                    raise

            # 3. This run's own ceiling. Checked before the call is counted, so a blocked
            #    call never appears in the totals as if it had been sent.
            would_calls = self.attempts + 1
            would_usd = self.usd + (price or 0.0)
            breached_usd = self.max_usd is not None and would_usd > self.max_usd
            breached_calls = self.max_calls is not None and would_calls > self.max_calls
            if breached_usd or breached_calls:
                reason = []
                if breached_usd:
                    reason.append(f"the next call would take the run to ${would_usd:,.2f}, "
                                  f"over the ${self.max_usd:,.2f} ceiling")
                if breached_calls:
                    reason.append(f"the next call would be #{would_calls:,}, "
                                  f"over the {int(self.max_calls):,} call ceiling")
                self._trip("; ".join(reason))
                message = (
                    f"guardrail: BUDGET BREACH on run {self.run_id} -- "
                    f"{reason[0]}. Blocked {method} {label}."
                )
                if self.on_breach == "exit":
                    _safe_print(f"[guardrail] {message} Exiting with code 4.", flush=True)
                    self._snapshot()
                    if self.daily is not None:
                        try:
                            self.daily.close()
                        except Exception:
                            pass
                    os._exit(4)
                raise BudgetExceeded(message)

            # 4. Count it.
            self.attempts += 1
            bucket = self.by_key.setdefault(key, {
                "provider": provider, "endpoint": endpoint,
                "attempts": 0, "usd": 0.0, "unpriced": 0,
            })
            bucket["attempts"] += 1

            if price is None:
                self.unpriced_attempts += 1
                bucket["unpriced"] += 1
                if not self._warned:
                    self._warned = True
                    if self.pricing_mode == "count-only":
                        _safe_print(f"[guardrail] count-only run: {key} has no price; calls are "
                                    f"counted against the call ceiling, cost is not tracked",
                                    flush=True)
                    else:
                        _safe_print(f"[guardrail] WARNING: unpriced endpoint {key}; "
                                    f"counting as $0.00", flush=True)
            else:
                self.usd += price
                bucket["usd"] += price

            if self.daily is not None:
                self.daily.record(daily_key, price)

    def track(self, target: str, n: int = 1, url: Optional[str] = None) -> None:
        """Manually meter calls that no HTTP library interceptor can see.

        ``target`` is either a URL or ``provider::endpoint``.
        """
        if not self.enabled:
            return
        try:
            total = max(0, int(n))
        except (TypeError, ValueError, OverflowError) as exc:
            raise GuardrailError(f"guardrail.track(): n must be an integer, got {n!r}") from exc
        if url is not None:
            for _ in range(total):
                self.before_request(str(url))
            return
        if not isinstance(target, str) or not target.strip():
            raise GuardrailError("guardrail.track(): target must be a URL or provider::endpoint")
        if "::" in target:
            provider, endpoint = target.split("::", 1)
            for _ in range(total):
                self.before_key(provider, endpoint)
            return
        for _ in range(total):
            self.before_request(target)

    def _write_breach(self, kind: str, reason: str,
                      extra: Optional[Dict[str, Any]] = None) -> None:
        payload: Dict[str, Any] = {
            "version": 1,
            "run_id": self.run_id,
            "kind": kind,
            "tripped_at": _now_iso(),
            "reason": reason,
            "attempts": self.attempts,
            "usd": None if self.pricing_mode == "count-only" else round(self.usd, 6),
            "max_usd": self.max_usd,
            "max_calls": self.max_calls,
            "by_endpoint": self.by_key,
        }
        if extra:
            payload.update(extra)
        _write_json(self.run_dir / "breach.json", payload)

    def _trip(self, reason: str) -> None:
        if self.tripped:
            return
        self.tripped = True
        self._write_breach("budget", reason)

    # -- instrumentation -------------------------------------------------

    def install(self) -> None:
        installed: List[str] = []
        try:
            import urllib3  # noqa: F401
            self._wrap_urllib3()
            installed.append("urllib3")
        except Exception:
            pass
        try:
            import httpx  # noqa: F401
            self._wrap_httpx()
            installed.append("httpx")
        except Exception:
            pass
        try:
            import aiohttp  # noqa: F401
            self._wrap_aiohttp()
            installed.append("aiohttp")
        except Exception:
            pass
        if not installed:
            _safe_print("[guardrail] WARNING: no HTTP library found to wrap "
                        "(requests/httpx/aiohttp). Use guardrail.track() manually.", flush=True)

    def uninstall(self) -> None:
        for owner, attr, original in reversed(self._patches):
            try:
                setattr(owner, attr, original)
            except Exception:
                pass
        self._patches.clear()

    def _wrap_urllib3(self) -> None:
        import urllib3

        pool_cls = urllib3.HTTPConnectionPool
        original = pool_cls.urlopen
        guard = self

        def _patched(self_pool: Any, method: str, url: str, *args: Any, **kwargs: Any) -> Any:
            try:
                scheme = getattr(self_pool, "scheme", "http")
                host = getattr(self_pool, "host", "")
                full = url if str(url).startswith(("http://", "https://")) else f"{scheme}://{host}{url}"
                guard.before_request(full, str(method).upper())
            except (BudgetExceeded, UnpricedCall):
                raise
            except Exception as exc:  # fail closed: an unaccounted request must not leave
                raise BudgetExceeded(
                    f"guardrail: could not account for {method} "
                    f"{_redact_url_text(url)} ({exc}); request blocked"
                ) from exc
            return original(self_pool, method, url, *args, **kwargs)

        pool_cls.urlopen = _patched  # type: ignore[assignment]
        self._patches.append((pool_cls, "urlopen", original))

    def _wrap_httpx(self) -> None:
        import httpx

        guard = self

        sync_original = httpx.Client.send

        def _sync(self_client: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                guard.before_request(str(getattr(request, "url", "")),
                                     str(getattr(request, "method", "GET")).upper())
            except (BudgetExceeded, UnpricedCall):
                raise
            except Exception as exc:  # fail closed
                raise BudgetExceeded(
                    f"guardrail: could not account for {getattr(request, 'method', 'GET')} "
                    f"{_redact_url_text(getattr(request, 'url', ''))} ({exc}); request blocked"
                ) from exc
            return sync_original(self_client, request, *args, **kwargs)

        httpx.Client.send = _sync  # type: ignore[assignment]
        self._patches.append((httpx.Client, "send", sync_original))

        async_original = httpx.AsyncClient.send

        async def _async(self_client: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                guard.before_request(str(getattr(request, "url", "")),
                                     str(getattr(request, "method", "GET")).upper())
            except (BudgetExceeded, UnpricedCall):
                raise
            except Exception as exc:  # fail closed
                raise BudgetExceeded(
                    f"guardrail: could not account for {getattr(request, 'method', 'GET')} "
                    f"{_redact_url_text(getattr(request, 'url', ''))} ({exc}); request blocked"
                ) from exc
            return await async_original(self_client, request, *args, **kwargs)

        httpx.AsyncClient.send = _async  # type: ignore[assignment]
        self._patches.append((httpx.AsyncClient, "send", async_original))

    def _wrap_aiohttp(self) -> None:
        import aiohttp

        guard = self
        original = aiohttp.ClientSession._request

        async def _request(self_session: Any, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                guard.before_request(str(url), str(method).upper())
            except (BudgetExceeded, UnpricedCall):
                raise
            except Exception as exc:  # fail closed
                raise BudgetExceeded(
                    f"guardrail: could not account for {method} "
                    f"{_redact_url_text(url)} ({exc}); request blocked"
                ) from exc
            return await original(self_session, method, url, *args, **kwargs)

        aiohttp.ClientSession._request = _request  # type: ignore[assignment]
        self._patches.append((aiohttp.ClientSession, "_request", original))

    # -- reporting -------------------------------------------------------

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "version": 1,
            "run_id": self.run_id,
            "generated_at": _now_iso(),
            "started_at": self.started_at,
            "pricing_mode": self.pricing_mode,
            "attempts": self.attempts,
            "unpriced_attempts": self.unpriced_attempts,
            "usd": None if self.pricing_mode == "count-only" else round(self.usd, 6),
            "max_usd": self.max_usd,
            "max_calls": self.max_calls,
            "tripped": self.tripped,
            "by_endpoint": self.by_key,
            "daily": self.daily.snapshot() if self.daily is not None else None,
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return self._snapshot()


def _target_to_url(target: str) -> str:
    """Legacy helper retained for compatibility with older call sites."""
    if target.startswith(("http://", "https://")):
        return target
    if "::" in target:
        provider, endpoint = target.split("::", 1)
        return f"https://{provider}.guardrail.local/{endpoint}"
    return target


# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------

@dataclass
class Runtime:
    run_id: str
    root: Path
    run_dir: Path
    guard: BudgetGuard
    recost_handle: Any = None
    recost_available: bool = False
    approval: Optional[Dict[str, Any]] = None
    started_at: str = field(default_factory=_now_iso)
    _at_exit_registered: bool = False

    # -- lifecycle -------------------------------------------------------

    def stop(self) -> None:
        """Flush telemetry and restore the HTTP libraries. Idempotent."""
        global _runtime
        if getattr(self, "_stopped", False):
            return
        self._stopped = True  # type: ignore[attr-defined]

        # Unwind in reverse install order: our breaker wraps recost's patches,
        # so it must be removed first or recost's uninstall would be undone.
        try:
            self.guard.uninstall()
        except Exception:
            pass

        if self.recost_handle is not None:
            try:
                self.recost_handle.flush_blocking(timeout_s=3.0)
            except Exception:
                pass
            try:
                self.recost_handle.dispose()
            except Exception:
                pass

        if self.run_id == "disabled":
            return

        try:
            if self.guard.daily is not None:
                self.guard.daily.close()
        except Exception:
            pass

        snapshot = self.guard.snapshot()
        snapshot["recost_available"] = self.recost_available
        snapshot["approval_present"] = self.approval is not None
        _write_json(self.run_dir / "runtime.json", snapshot)

        # Forget this runtime: patches are gone, so a later start() in the same process
        # must build a new one instead of handing back an unprotected object.
        with _lock:
            if _runtime is self:
                _runtime = None

    # -- helpers ---------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        return self.guard.snapshot()

    def daily(self) -> Dict[str, Any]:
        """Today's per-endpoint usage and remaining allowance."""
        return self.guard.daily.snapshot() if self.guard.daily is not None else {}

    def remaining_usd(self) -> Optional[float]:
        if self.guard.max_usd is None:
            return None
        return self.guard.max_usd - self.guard.usd

    def remaining_calls(self) -> Optional[float]:
        if self.guard.max_calls is None:
            return None
        return self.guard.max_calls - self.guard.attempts

    def __enter__(self) -> "Runtime":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


_runtime: Optional[Runtime] = None
_lock = threading.RLock()


def get_runtime() -> Optional[Runtime]:
    return _runtime


def start(
    project_id: Optional[str] = None,
    require_approval: Optional[bool] = None,
    max_usd: Optional[float] = None,
    max_calls: Optional[float] = None,
    on_breach: Optional[str] = None,
    block_unpriced: Optional[bool] = None,
    enable_recost: bool = True,
    debug: bool = False,
) -> Runtime:
    """Put this process under the guardrail. Returns the live :class:`Runtime`."""
    global _runtime

    if _bool_env("GUARDRAIL_DISABLE"):
        with _lock:
            if _runtime is None:
                _runtime = _make_noop()
            return _runtime

    with _lock:
        if _runtime is not None:
            return _runtime

        root = _find_root()
        state = root / ".api-guardrail"
        config = _read_json(state / "config.json", {}) or {}
        if not isinstance(config, dict):
            config = {}
        prices = _Prices(state / "pricing.json")

        run_id = os.environ.get("GUARDRAIL_RUN_ID") or f"adhoc-{int(time.time())}-{os.getpid()}"
        if os.environ.get("GUARDRAIL_RUN_ID") and _safe_run_id(run_id) is None:
            raise GuardrailError("guardrail: GUARDRAIL_RUN_ID contains invalid path characters")
        run_dir_env = os.environ.get("GUARDRAIL_RUN_DIR")
        if run_dir_env:
            run_dir = Path(run_dir_env)
            if not run_dir.is_absolute():
                run_dir = root / run_dir
        else:
            runs_dir = config.get("logs_dir") or ".api-guardrail/runs"
            if not isinstance(runs_dir, str) or not runs_dir.strip():
                runs_dir = ".api-guardrail/runs"
            runs_root = Path(runs_dir) if Path(runs_dir).is_absolute() else root / runs_dir
            run_dir = runs_root / run_id
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise GuardrailError(f"guardrail: cannot create run directory {run_dir}: {exc}") from exc

        # -- approval -----------------------------------------------------
        approval: Optional[Dict[str, Any]] = None
        approval_path = os.environ.get("GUARDRAIL_APPROVAL")
        candidates = [Path(approval_path)] if approval_path else []
        candidates.append(run_dir / "approval.json")
        for candidate in candidates:
            doc = _read_json(candidate)
            if isinstance(doc, dict) and doc:
                approval = doc
                break

        need_approval = _config_enabled(
            config.get("require_approval") if require_approval is None else require_approval,
            True)
        if _bool_env("GUARDRAIL_REQUIRE_APPROVAL"):
            need_approval = True

        if need_approval and approval is None and not _bool_env("GUARDRAIL_ALLOW_UNGATED"):
            raise ApprovalRequired(
                "guardrail: this project requires an approved cost estimate before it can run.\n"
                "  python scripts/guardrail.py estimate --plan .api-guardrail/plans/<plan>.json\n"
                "  python scripts/guardrail.py confirm  --plan .api-guardrail/plans/<plan>.json\n"
                "  python scripts/guardrail.py run --approval <approval.json> -- <your command>\n"
                "Set GUARDRAIL_ALLOW_UNGATED=1 only for a deliberate, non-billable smoke run."
            )

        budget: Dict[str, Any] = {}
        if approval is not None:
            expires_raw = approval.get("expires_at")
            expires = _parse_approval_expiry(expires_raw)
            if expires is None:
                raise ApprovalRequired(
                    "guardrail: approval has no valid expires_at timestamp; re-run confirm")
            if expires < datetime.now(timezone.utc):
                raise ApprovalRequired(f"guardrail: approval expired at {expires_raw}")
            raw_budget = approval.get("budget")
            if not isinstance(raw_budget, dict):
                raise ApprovalRequired("guardrail: approval has no budget object")
            budget = raw_budget
            # Validate both stored ceilings even when the environment overrides
            # one of them: a malformed approval must never be treated as valid.
            for field_name in ("max_usd", "max_calls"):
                _ceiling_value(budget.get(field_name), f"approval budget.{field_name}")
            if budget.get("max_usd") is None and budget.get("max_calls") is None:
                raise ApprovalRequired("guardrail: approval has no ceiling")

        config_budget = config.get("budget")
        if not isinstance(config_budget, dict):
            config_budget = {}

        def _resolve_ceiling(name: str, explicit: Optional[float], stored: Any,
                             configured: Any) -> Optional[float]:
            if explicit is not None:
                return _ceiling_value(explicit, name)
            env_name = "GUARDRAIL_MAX_USD" if name == "max_usd" else "GUARDRAIL_MAX_CALLS"
            env_raw = os.environ.get(env_name)
            if env_raw is not None and env_raw.strip() != "":
                return _ceiling_value(env_raw, name)
            if approval is not None:
                return _ceiling_value(stored, name)
            return _ceiling_value(configured, name)

        resolved_max_usd = _resolve_ceiling(
            "max_usd", max_usd, budget.get("max_usd"), config_budget.get("default_max_usd"))
        resolved_max_calls = _resolve_ceiling(
            "max_calls", max_calls, budget.get("max_calls"), config_budget.get("default_max_calls"))
        if approval is not None and resolved_max_usd is None and resolved_max_calls is None:
            raise ApprovalRequired("guardrail: approval has no active ceiling")

        resolved_on_breach = on_breach or os.environ.get("GUARDRAIL_ON_BREACH") \
            or budget.get("on_breach") or config_budget.get("on_breach", "raise")
        resolved_on_breach = str(resolved_on_breach).strip().lower()
        if resolved_on_breach not in {"raise", "exit"}:
            raise GuardrailError("guardrail: on_breach must be 'raise' or 'exit'")
        resolved_pricing_mode = (os.environ.get("GUARDRAIL_PRICING_MODE")
                                 or (approval or {}).get("pricing_mode") or "cost")
        if str(resolved_pricing_mode) not in {"cost", "count-only"}:
            raise GuardrailError(
                f"guardrail: unknown pricing_mode {resolved_pricing_mode!r}; expected cost or count-only")
        # In count-only mode no prices exist by definition. Blocking every unpriced call
        # would make the mode unusable when the program is started directly instead of
        # through `guardrail.py run` (which sets GUARDRAIL_ALLOW_UNPRICED). The call
        # ceiling is still enforced, so nothing is left unbounded.
        resolved_block_unpriced = (not _bool_env("GUARDRAIL_ALLOW_UNPRICED")
                                   if block_unpriced is None
                                   else _config_enabled(block_unpriced, True))
        if str(resolved_pricing_mode) == "count-only" \
                and not _bool_env("GUARDRAIL_BLOCK_UNPRICED"):
            resolved_block_unpriced = False

        daily_raw = config.get("daily_limits") or {}
        daily_enabled = True
        if isinstance(daily_raw, dict):
            daily_enabled = _config_enabled(daily_raw.get("enabled"), True)
        daily_ledger = DailyLedger(
            root=root,
            limits=DailyLedger.normalize_limits(daily_raw if isinstance(daily_raw, dict) else {}),
            run_id=run_id,
            enabled=daily_enabled,
        ).load()

        def _str_list(value: Any, fallback: List[str]) -> List[str]:
            if not isinstance(value, list):
                return list(fallback)
            return [str(item) for item in value if isinstance(item, (str, int, float))]

        recost_cfg = config.get("recost")
        if not isinstance(recost_cfg, dict):
            recost_cfg = {}
        guard = BudgetGuard(
            prices=prices,
            run_id=run_id,
            run_dir=run_dir,
            max_usd=resolved_max_usd,
            max_calls=resolved_max_calls,
            on_breach=str(resolved_on_breach),
            block_unpriced=resolved_block_unpriced,
            exclude_hosts=_str_list(config.get("exclude_hosts"), ["localhost", "127.0.0.1"]),
            exclude_patterns=_str_list(config.get("exclude_patterns"), []),
            daily=daily_ledger,
            pricing_mode=str(resolved_pricing_mode),
        )

        # -- recost telemetry ---------------------------------------------
        # recost patches first so that our breaker sits on TOP of it: a blocked
        # request is rejected before it can reach recost's wrapper and therefore
        # never appears in telemetry as a failed-but-billed call.
        recost_handle = None
        recost_available = False
        if _config_enabled(enable_recost, True) and _config_enabled(
                recost_cfg.get("enabled"), True):
            try:
                import recost  # type: ignore
                from recost import ProviderDef, RecostConfig  # type: ignore

                custom = [
                    ProviderDef(
                        host_pattern=rule.get("host_pattern", ""),
                        provider=rule.get("provider", "unknown"),
                        path_prefix=rule.get("path_prefix") or None,
                        endpoint_category=rule.get("endpoint") or None,
                        cost_per_request_cents=(
                            float(rule["usd_per_call"]) * 100.0
                            if rule.get("usd_per_call") is not None else None
                        ),
                    )
                    for rule in prices.custom_rules
                    if rule.get("host_pattern") and rule.get("provider")
                ]
                recost_handle = recost.init(RecostConfig(
                    api_key=None,                                   # local mode
                    project_id=project_id or os.environ.get("GUARDRAIL_PROJECT_ID")
                    or config.get("project_id") or "default",
                    environment=f"run:{run_id}",                    # <- run attribution
                    local_transport="file",
                    flush_interval_ms=_int_env(
                        recost_cfg.get("flush_interval_ms", 1000), 1000),
                    exclude_hosts=_str_list(config.get("exclude_hosts"), ["localhost", "127.0.0.1"]),
                    exclude_patterns=_str_list(config.get("exclude_patterns"), []),
                    custom_providers=custom,
                    debug=debug,
                ))
                recost_available = True
            except ImportError:
                if not _bool_env("GUARDRAIL_QUIET"):
                    _safe_print("[guardrail] recost is not installed; telemetry file disabled. "
                                "pip install recost", flush=True)
            except Exception as exc:
                if not _bool_env("GUARDRAIL_QUIET"):
                    _safe_print(f"[guardrail] recost init failed ({exc}); "
                                "continuing with breaker only.", flush=True)

        # Breaker goes on top of whatever recost installed.
        guard.install()

        runtime = Runtime(
            run_id=run_id,
            root=root,
            run_dir=run_dir,
            guard=guard,
            recost_handle=recost_handle,
            recost_available=recost_available,
            approval=approval,
        )

        if not runtime._at_exit_registered:
            atexit.register(runtime.stop)
            runtime._at_exit_registered = True

        _write_json(run_dir / "runtime_started.json", {
            "version": 1,
            "run_id": run_id,
            "pid": os.getpid(),
            "started_at": _now_iso(),
            "recost_available": recost_available,
            "approval_present": approval is not None,
            "budget": {"max_usd": resolved_max_usd, "max_calls": resolved_max_calls,
                       "on_breach": resolved_on_breach},
        })

        _runtime = runtime
        return runtime


def _make_noop() -> Runtime:
    guard = BudgetGuard(prices=_Prices(Path("__nonexistent__")), run_id="disabled",
                        run_dir=Path("."), enabled=False, block_unpriced=False)
    return Runtime(run_id="disabled", root=Path.cwd(), run_dir=Path("."), guard=guard)


def stop() -> None:
    global _runtime
    with _lock:
        runtime, _runtime = _runtime, None
    if runtime is not None:
        runtime.stop()


def snapshot() -> Dict[str, Any]:
    return _runtime.snapshot() if _runtime is not None else {}


def daily() -> Dict[str, Any]:
    """Today's per-endpoint usage against the configured daily allowances."""
    return _runtime.daily() if _runtime is not None else {}


def track(target: str, n: int = 1, url: Optional[str] = None) -> None:
    """Meter calls the interceptors cannot see (custom transports, gRPC gateways, CLIs).

    ``guardrail.track("vendorx::order_detail", n=3)``
    ``guardrail.track(url="https://api.vendor.com/v1/x", n=1)``

    If ``start()`` was never called, start it now. Silently doing nothing would
    let an unmetered call through, which is the one thing this helper must not do.
    """
    runtime = _runtime
    if runtime is None:
        runtime = start()
    runtime.guard.track(target, n=n, url=url)
