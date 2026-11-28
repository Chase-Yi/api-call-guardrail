#!/usr/bin/env python3
"""
api-cost-guardrail -- fail-closed cost gate for code paths that make paid API calls.

    scan       static discovery of outbound API call sites   -> .api-guardrail/inventory.json
    price      inspect / extend the unit price catalog
    estimate   turn a run plan into a call-count + cost estimate
    confirm    approval gate (human must confirm the number)  -> approvals/<run_id>.json
    run        execute a command under an approval, then open the dashboard
    report     reconcile predicted vs actual for a finished run
    dashboard  serve the local monitoring dashboard
    status     list runs with predicted vs actual
    init       scaffold .api-guardrail/ in the current repository

Design rules
------------
1. Fail closed. A missing price is never treated as zero. A missing approval is never
   treated as consent. Every unknown resolves to "block", not "proceed".
2. The estimate is an explicit arithmetic chain, never a single opaque number.
3. Every run is identified by a run_id and carries the hash of the plan and the price
   catalog it was approved against. Change either one and the approval is void.
4. Stdlib only. No network. No LLM. Safe to run in any repository.

Companion runtime: scripts/guardrail_runtime.py  (imported by the application under test)
Companion UI:      scripts/guardrail_dashboard.py (local monitoring dashboard)
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import platform
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

VERSION = "1.19.3"
SCHEMA_VERSION = 1

STATE_DIRNAME = ".api-guardrail"
DEFAULT_RUNS_DIR = ".api-guardrail/runs"
RESERVED_RUN_IDS = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} \
    | {f"lpt{i}" for i in range(1, 10)}
ASSET_PRICES = "recost_builtin_prices.json"
RUN_LOG_NAME = "api_call_log.jsonl"
DASHBOARD_STATE = "dashboard.json"
MODE_COST = "cost"
MODE_COUNT_ONLY = "count-only"

EXIT_OK = 0
EXIT_GATE_BLOCKED = 2
EXIT_UNPRICED = 3
EXIT_BREACH = 4
EXIT_UNINSTRUMENTED = 5
EXIT_USAGE = 64

STANDALONE_SCRIPTS = {"guardrail.py", "guardrail_runtime.py", "guardrail_dashboard.py"}


def self_cmd(*extra: str) -> str:
    """`<python> <this file> ...` -- the hint must stay runnable wherever the skill lives."""
    script = Path(__file__).resolve()
    try:
        shown: Any = script.relative_to(Path.cwd().resolve())
    except ValueError:
        shown = script
    return " ".join([f'"{sys.executable}"', f'"{shown}"', *extra])


def self_hint(fix: str, width: int = 74) -> str:
    """Table-cell form: drop the script path (it is printed in full under the table), then clip."""
    prefix = self_cmd("").rstrip()
    text = Path(__file__).name + fix[len(prefix):] if fix.startswith(prefix) else fix
    return text if len(text) <= width else text[:width - 3] + "..."


_DASHBOARD_OPENED: set = set()


def _dashboard_answers(port: int, root: Optional[Path] = None) -> bool:
    """True if a guardrail dashboard for *this* project is serving on that port."""
    if not port:
        return False
    payload: Any = {}
    try:
        # Never route 127.0.0.1 through an http_proxy that may be set in the environment.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/state", timeout=0.8) as resp:
            if resp.status != 200:
                return False
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:
        return False
    if root is None:
        return True
    try:
        if not isinstance(payload, dict):
            return False
        return Path(str(payload.get("root") or "")).resolve() == Path(root).resolve()
    except (OSError, ValueError, TypeError):
        return False


def _show_dashboard(url: str, open_browser: bool) -> None:
    print(f"dashboard : {url}   (open it to watch calls and cost live)")
    if open_browser and url not in _DASHBOARD_OPENED:
        _DASHBOARD_OPENED.add(url)
        try:
            webbrowser.open(url)
        except Exception:
            pass


def _latest_run_id(paths: Paths) -> Optional[str]:
    root = paths.runs_root()
    try:
        if not root.is_dir():
            return None
        names = sorted(p.name for p in root.iterdir()
                       if p.is_dir() and (p / "actual.json").exists())
    except OSError:
        return None
    return names[-1] if names else None


def _dashboard_exe() -> str:
    """The windowless interpreter to run the panel with.

    A venv's pythonw.exe is a launcher that re-executes the base interpreter (the state
    file's pid would then belong to a grandchild). Prefer the base interpreter's pythonw
    so the process we start is the process that serves.
    """
    exe = sys.executable
    if os.name != "nt":
        return exe
    base = getattr(sys, "_base_executable", "") or exe
    for candidate in (Path(base).with_name("pythonw.exe"), Path(exe).with_name("pythonw.exe")):
        if candidate.exists():
            return str(candidate)
    return exe


def ensure_dashboard(paths: Paths, run_id: Optional[str] = None, port: Optional[int] = None,
                     open_browser: bool = True) -> Optional[str]:
    """Make sure the local panel is running, then show it to the user.

    The panel must outlive the command that opened it — an in-process server dies the
    moment the CLI exits, leaving a dead tab. So it is started as a detached process and
    recorded in ``.api-guardrail/runs/dashboard.json``; the next `run`, `report`, `daily`,
    `log` or `status` reuses that process instead of opening a second panel.
    """
    state_path = paths.runs_root() / DASHBOARD_STATE
    if os.environ.get("GUARDRAIL_NO_DASHBOARD"):
        return None
    run_id = run_id or _latest_run_id(paths)
    state = read_json(state_path, {}) or {}
    existing = _int_or_zero(state.get("port"))
    if _dashboard_answers(existing, paths.root):
        url = str(state.get("url") or f"http://127.0.0.1:{existing}/")
        if run_id:
            url = url.split("?")[0] + f"?run={run_id}"
        _show_dashboard(url, open_browser)
        return url
    try:
        state_path.unlink()  # stale pointer to a panel that is no longer running
    except OSError:
        pass

    script = Path(__file__).resolve().parent / "guardrail_dashboard.py"
    exe = _dashboard_exe()
    cmd = [exe, str(script), "--root", str(paths.root), "--no-open"]
    if run_id:
        cmd += ["--run-id", run_id]
    if port:
        cmd += ["--port", str(port)]
    # The panel must not die with the command that started it. On Windows that means
    # escaping the parent's job object as well as detaching from its console; some shells
    # and agent terminals kill their whole process tree when a command ends.
    if os.name == "nt":
        attempts: List[Optional[int]] = [0x00000008 | 0x00000200 | 0x01000000,  # + BREAKAWAY_FROM_JOB
                                         0x00000008 | 0x00000200,               # DETACHED | NEW_GROUP
                                         0x08000000]                            # CREATE_NO_WINDOW
    else:
        attempts = [None]
    proc = None
    for flags in attempts:
        spawn: Dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                                 "stdin": subprocess.DEVNULL, "close_fds": True}
        if flags is not None:
            spawn["creationflags"] = flags
        else:
            spawn["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **spawn)
            break
        except OSError:
            continue
    if proc is None:  # pragma: no cover - depends on the host
        warn("could not start the dashboard process; the numbers above are the record")
        return None

    # The panel writes its own state file (it is the only one that knows the real port),
    # so wait for an entry that answers for this project -- ours, or a sibling that won a
    # startup race. The loser exits by itself thanks to the single-instance guard.
    deadline = time.time() + 10
    url = ""
    while time.time() < deadline:
        state = read_json(state_path, {}) or {}
        candidate = _int_or_zero(state.get("port"))
        if candidate and _dashboard_answers(candidate, paths.root):
            url = str(state.get("url") or f"http://127.0.0.1:{candidate}/")
            break
        if proc.poll() is not None and not candidate:
            break
        time.sleep(0.2)
    if not url:
        warn("the dashboard did not start; the numbers above are the record")
        return None

    _show_dashboard(url, open_browser)
    return url



SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__",
    "dist", "build", "target", "vendor", "site-packages", ".next", ".nuxt", ".svelte-kit",
    ".idea", ".mypy_cache", ".pytest_cache", ".tox", ".ruff_cache", ".terraform",
    "coverage", "htmlcov", ".api-guardrail", "logs", ".research", "bin", "obj",
}

SCAN_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".env", ".json",
}

MAX_SCAN_BYTES = 2 * 1024 * 1024

# (regex, kind) -- matched case-insensitively against one source line.
CALL_PATTERNS: List[Tuple[str, str]] = [
    (r"\brequests\.(?:get|post|put|patch|delete|head|options|request|Session)\s*\(", "requests"),
    (r"\bhttpx\.(?:get|post|put|patch|delete|head|options|request|Client|AsyncClient)\b", "httpx"),
    (r"\baiohttp\.(?:ClientSession|request)\b", "aiohttp"),
    (r"\burllib3\.(?:PoolManager|ProxyManager|HTTPConnectionPool)\s*\(", "urllib3"),
    (r"\burlopen\s*\(", "urllib"),
    (r"\b(?:OpenAI|AzureOpenAI|AsyncOpenAI|Anthropic|AsyncAnthropic|GenerativeModel)\s*\(", "llm-sdk"),
    (r"\.chat\.completions\.create\s*\(", "openai-chat"),
    (r"\.messages\.create\s*\(", "anthropic-messages"),
    (r"\bboto3\.(?:client|resource)\s*\(", "aws-sdk"),
    (r"\bgoogle\.(?:cloud|generativeai)\b", "gcp-sdk"),
    (r"\b(?:fetch|axios(?:\.\w+)?|got|superagent|request)\s*\(", "node-http"),
    (r"\bhttp(?:s)?\.(?:get|request)\s*\(", "node-http"),
    (r"\bcurl\s+-\w", "curl"),
]

URL_RE = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")

LOOP_PY_RE = re.compile(r"^\s*(for|while)\b")
RETRY_HINT_RE = re.compile(
    r"(@retry|tenacity|\bbackoff\b|max_retries|max_attempts|maxRetries|Retry\(|retry_count|"
    r"axios-retry|pRetry|p-retry|retr(?:y|ies)\s*:|"
    r"while\s+.*retr|for\s+\w*attempt\w*\s+in|for\s+_\s+in\s+range\(\s*\d*\s*\)\s*:\s*#\s*retr)",
    re.IGNORECASE,
)
FANOUT_HINT_RE = re.compile(
    r"(--accounts?|--limit|--batch|--concurren\w*|--max-\w+|--count|--pages?|"
    r"max_concurrent|batch_size|page_size|chunk_size|MAX_[A-Z_]+|range\(\s*\d{2,})",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

def _reconfigure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(value: Any) -> Optional[datetime]:
    """ISO-8601 -> aware UTC datetime, or None.

    Approvals are hand-editable JSON. A value without a timezone (for example
    ``2026-01-01T00:00:00``) must not make verification crash with a naive/aware
    comparison, and a non-string must not raise AttributeError. Treat a missing
    timezone as UTC: that is what ``now_iso`` writes, and it keeps old approvals
    comparable.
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


def new_run_id(paths: Optional["Paths"] = None) -> str:
    """`run-YYYYMMDDHHMMSS`, the moment the approval was minted.

    Second resolution is what a human reads; uniqueness is guaranteed by claiming the
    run directory atomically: two approvals in the same second get `-2`, `-3`, … So the
    id is never reused, even by two processes racing on the same project.
    """
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    base = f"run-{stamp}"
    if paths is None:
        return base
    for seq in range(1, 1000):
        candidate = base if seq == 1 else f"{base}-{seq}"
        if (paths.approvals / f"{candidate}.json").exists():
            continue
        try:
            paths.run_dir(candidate).mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            continue
        except OSError:
            break
    # The filesystem refused to let us claim a directory (read-only, exotic mount):
    # keep the timestamp readable and append a random tail so the id is still unique.
    return f"{base}-{secrets.token_hex(3)}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_obj(obj: Any) -> str:
    return sha256_text(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


_WARNED_BAD_JSON: set = set()


def read_json(path: Path, default: Any = None, strict: bool = False) -> Any:
    """Read JSON, tolerating a corrupt artifact unless the caller demands otherwise.

    A malformed file must not take down a long-running reader (the dashboard answers HTTP
    requests), so the default is warn-and-use-default; plan loading passes ``strict=True``
    because a broken plan is a user error worth stopping for.
    """
    try:
        # utf-8-sig: Notepad and PowerShell write a BOM on Windows, and a BOM would
        # otherwise discard the whole file (plan, approval, pricing, runtime.json).
        with path.open("r", encoding="utf-8-sig") as fh:
            value = json.load(fh)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        if strict:
            die(f"invalid JSON in {path}: {exc}", EXIT_USAGE)
        if str(path) not in _WARNED_BAD_JSON:
            _WARNED_BAD_JSON.add(str(path))
            warn(f"ignoring invalid JSON in {path}: {exc}")
        return default
    except (UnicodeDecodeError, ValueError) as exc:
        if strict:
            die(f"invalid text encoding in {path}: {exc}", EXIT_USAGE)
        if str(path) not in _WARNED_BAD_JSON:
            _WARNED_BAD_JSON.add(str(path))
            warn(f"ignoring unreadable text in {path}: {exc}")
        return default
    except OSError as exc:
        if strict:
            die(f"cannot read {path}: {exc}", EXIT_USAGE)
        if str(path) not in _WARNED_BAD_JSON:
            _WARNED_BAD_JSON.add(str(path))
            warn(f"cannot read {path}: {exc}")
        return default
    # When the caller asked for an object, a hand-edited array or scalar is not one:
    # returning it would turn every later `.get` into a traceback.
    if isinstance(default, dict) and not isinstance(value, dict):
        if str(path) not in _WARNED_BAD_JSON:
            _WARNED_BAD_JSON.add(str(path))
            warn(f"ignoring non-object JSON in {path}: expected an object")
        return default
    return value


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(obj, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def die(message: str, code: int = EXIT_USAGE) -> "None":
    print(f"\n[guardrail] ERROR: {message}\n", file=sys.stderr)
    raise SystemExit(code)


def warn(message: str) -> None:
    print(f"[guardrail] WARNING: {message}", file=sys.stderr)


def info(message: str) -> None:
    print(f"[guardrail] {message}")


def normalize_currency(value: Any, default: str = "USD") -> str:
    """A display unit is user data: keep it verbatim, trim whitespace, cap length."""
    if isinstance(value, str):
        text = " ".join(value.split())[:40]
        if text:
            return text
    return default


def money(usd: Optional[float]) -> str:
    if usd is None:
        return "?"
    try:
        value = float(usd)
    except (TypeError, ValueError):
        return "?"
    if not math.isfinite(value):
        return "?"
    if value == 0:
        return "$0.00"
    if value < 0.01:
        return f"${value:.6f}"
    return f"${value:,.2f}"


def cost_text(usd: Optional[float], tracked: bool = True) -> str:
    """Money when the price is known, an explicit label when it is not.

    A count-only run must never render as `$0.00`: that reads as "free", which is the
    one thing a run with unknown prices is not.
    """
    return money(usd) if tracked else "not tracked"


def count(n: Optional[float]) -> str:
    if n is None:
        return "?"
    try:
        value = float(n)
    except (TypeError, ValueError):
        return "?"
    if not math.isfinite(value):
        return "?"
    if value.is_integer():
        return f"{int(value):,}"
    return f"{value:,.2f}"


def safe_run_id(value: Any, label: str = "--run-id") -> str:
    """A run id becomes a directory name: no separators, no `..`, nothing exotic.

    Names that only work on one OS are rejected everywhere: the skill must behave the
    same when a project is moved between Windows and macOS.
    """
    rid = str(value or "").strip()
    if (not rid or rid in {".", ".."} or len(rid) > 120 or ".." in rid
            or rid.endswith(".") or rid.split(".", 1)[0].lower() in RESERVED_RUN_IDS
            or not re.fullmatch(r"[A-Za-z0-9._-]+", rid)):
        die(f"{label} is not a valid run id: {value!r}", EXIT_USAGE)
    return rid


def rule(title: str = "", width: int = 78) -> None:
    if title:
        pad = max(0, width - len(title) - 3)
        print(f"-- {title} " + "-" * pad)
    else:
        print("-" * width)


def table(headers: List[str], rows: List[List[str]], aligns: Optional[List[str]] = None) -> None:
    if not rows:
        return
    # Widths follow the widest row, not the header count: a caller that builds a row with
    # one extra cell must not crash the report it is printing.
    cols = max([len(headers)] + [len(row) for row in rows])
    headers = list(headers) + [""] * (cols - len(headers))
    aligns = (list(aligns or []) + ["l"] * cols)[:cols]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row[:cols]):
            widths[i] = max(widths[i], len(cell))
    fmt = "  ".join(
        ("{:<%d}" if a == "l" else "{:>%d}") % widths[i] for i, a in enumerate(aligns)
    )
    header_line = fmt.format(*headers)
    print(header_line)
    print("  ".join("-" * w for w in widths))
    for row in rows:
        cells = list(row[:cols]) + [""] * (cols - len(row))
        print(fmt.format(*cells).rstrip())


def _whole(value: Any) -> Any:
    """3.0 -> 3, keep 3.5 as 3.5, keep anything unparseable as it is."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(num):
        return value
    return int(num) if num.is_integer() else num


def _float_arg(raw: Any, flag: str) -> float:
    """Parse a numeric CLI value, or stop with a usage error instead of a traceback."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        die(f"{flag} expects a number, got {raw!r}", EXIT_USAGE)
    if not math.isfinite(value):
        die(f"{flag} expects a finite number, got {raw!r}", EXIT_USAGE)
    if value < 0:
        die(f"{flag} cannot be negative (got {value:g})", EXIT_USAGE)
    return value


def _int_or_zero(value: Any) -> int:
    """A hand-edited state file must not crash a command: 0 when it is not a number."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _port_or_die(value: Any, flag: str = "--port") -> Optional[int]:
    if value is None:
        return None
    try:
        port = int(value)
    except (TypeError, ValueError):
        die(f"{flag} expects a TCP port number", EXIT_USAGE)
    if not 1 <= port <= 65535:
        die(f"{flag} must be between 1 and 65535 (got {port})", EXIT_USAGE)
    return port


def _num(value: Any, default: float = 0.0) -> float:
    """Same idea for artifacts people edit by hand: a bad number is 0, not a traceback."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _python_file_starts_runtime(text: str) -> bool:
    """Import *and* a start() call: a comment or an unused import is not a brake."""
    if not re.search(r"(?m)^\s*(?:from\s+guardrail_runtime\b|import\s+guardrail_runtime\b)", text):
        return False
    # Prefer the documented `guardrail.start()` / `runtime.start()` shape. Also
    # accept `from guardrail_runtime import start` followed by a bare call, but do
    # not count a `def start(...)` declaration as evidence that it ever runs.
    if re.search(r"\.\s*start\s*\(", text):
        return True
    return bool(re.search(r"from\s+guardrail_runtime\s+import\s+[^\n]*\bstart\b", text)
                and re.search(r"(?m)^\s*start\s*\(", text))


def python_runtime_is_wired(root: Path) -> Tuple[bool, str]:
    """True if some Python file in the project starts the guardrail runtime.

    The spend brakes live inside the process, so a program that never calls
    ``guardrail_runtime.start()`` cannot be limited — no matter what approval exists.
    This is the static half of that check; ``run`` also verifies the runtime actually
    started (it writes ``runtime_started.json``).
    """
    def check(path: Path) -> Optional[str]:
        try:
            if path.stat().st_size > 512 * 1024:
                return None
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        if not _python_file_starts_runtime(text):
            return None
        try:
            return str(path.relative_to(root)).replace("\\", "/")
        except ValueError:
            return str(path)

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".venv")]
        for name in filenames:
            if not name.endswith(".py") or name in STANDALONE_SCRIPTS:
                continue
            where = check(Path(dirpath) / name)
            if where:
                return True, where
    # The documented launcher may live at `.api-guardrail/boot.py`; the state
    # folder is skipped by the scanner, so include that one file explicitly.
    boot = root / STATE_DIRNAME / "boot.py"
    where = check(boot) if boot.is_file() else None
    if where:
        return True, where
    return False, ""


def _strip_js_comments(text: str) -> str:
    """Remove JS/TS comments before looking for wiring evidence."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    # Keep the `//` in `https://`; that is not a comment.
    return re.sub(r"(?m)(^|[^:\\])//.*$", r"\1", text)


def node_runtime_is_wired(root: Path) -> Tuple[bool, str]:
    """True if a TS/JS file references the brake wrapper *and* calls init().

    ``@recost-dev/node`` alone is telemetry, not a brake. Only the shipped
    ``guardrail.cjs``/``guardrail.mjs`` wrapper can enforce the ceiling and the daily
    allowance, so an SDK import is deliberately not accepted as wiring. Comments are
    stripped first: a commented-out require + init() is not a brake either.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".venv")]
        for name in filenames:
            if Path(name).suffix.lower() not in JS_EXT:
                continue
            if name.lower() in {"guardrail.cjs", "guardrail.mjs"}:
                continue  # the brake itself is not evidence that anything starts it
            path = Path(dirpath) / name
            try:
                if path.stat().st_size > 512 * 1024:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            code = _strip_js_comments(text)
            starts_wrapper = (re.search(r"guardrail\.(?:cjs|mjs)\b", code) is not None
                              and re.search(r"\binit\s*\(", code) is not None)
            if starts_wrapper:
                try:
                    return True, str(path.relative_to(root)).replace("\\", "/") + " (node)"
                except ValueError:
                    return True, str(path) + " (node)"
    return False, ""


def runtime_is_wired(root: Path) -> Tuple[bool, str]:
    """Python first, then Node: either runtime makes the program enforceable."""
    wired, where = python_runtime_is_wired(root)
    if wired:
        return wired, where
    return node_runtime_is_wired(root)


def node_sdk_version(root: Path) -> Tuple[bool, str]:
    """Is `@recost-dev/node` installed, and which version? Declared-only is not installed."""
    doc = read_json(root / "node_modules" / "@recost-dev" / "node" / "package.json", {}) or {}
    version = doc.get("version") if isinstance(doc, dict) else None
    if version:
        return True, f"@recost-dev/node {version}"
    manifest = read_json(root / "package.json", {}) or {}
    if isinstance(manifest, dict):
        deps: Dict[str, Any] = {}
        for key in ("dependencies", "devDependencies"):
            if isinstance(manifest.get(key), dict):
                deps.update(manifest[key])
        if "@recost-dev/node" in deps:
            return False, f"declared {deps['@recost-dev/node']} (not installed)"
    return False, ""


def find_repo_root(start: Optional[Path] = None) -> Path:
    here = (start or Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / ".git").exists() or (candidate / STATE_DIRNAME).exists():
            return candidate
    return here


class Paths:
    """All filesystem locations used by the guardrail, resolved once."""

    def __init__(self, root: Optional[Path] = None) -> None:
        base = Path(root) if root else find_repo_root()
        self.root = base.resolve()
        self.state = self.root / STATE_DIRNAME
        self.config = self.state / "config.json"
        self.pricing = self.state / "pricing.json"
        self.inventory = self.state / "inventory.json"
        self.plans = self.state / "plans"
        self.approvals = self.state / "approvals"
        self.assets = Path(__file__).resolve().parent.parent / "assets"
        self.builtin_prices = self.assets / ASSET_PRICES

    def runs_root(self) -> Path:
        """Config `logs_dir`, defaulting to the one folder the skill owns."""
        cfg = read_json(self.config, {}) or {}
        rel = cfg.get("logs_dir") or DEFAULT_RUNS_DIR
        if not isinstance(rel, str) or not rel.strip():
            rel = DEFAULT_RUNS_DIR        # a hand-edited config must not crash every command
        p = Path(rel.strip())
        return p if p.is_absolute() else self.root / p

    def run_dir(self, run_id: str) -> Path:
        return self.runs_root() / run_id

    def api_call_log(self) -> Path:
        """One JSON object per run: the window it occupied and what each endpoint cost."""
        return self.runs_root() / RUN_LOG_NAME


def build_run_log_entry(run_dir: Path) -> Optional[Dict[str, Any]]:
    """Turn one run directory into one run-log line. Returns None if the run has no actuals."""
    actual_doc = read_json(run_dir / "actual.json", {}) or {}
    if not actual_doc:
        return None
    manifest = read_json(run_dir / "manifest.json", {}) or {}
    raw_actual = actual_doc.get("actual")
    actual = raw_actual if isinstance(raw_actual, dict) else {}
    raw_predicted = actual_doc.get("predicted")
    predicted = raw_predicted if isinstance(raw_predicted, dict) else {}
    # The window the *program* occupied: manifest.start is written before the child starts,
    # actual.finished_at after it exits. Telemetry timestamps are only a fallback.
    started = manifest.get("started_at") or actual.get("started_at") or actual_doc.get("finished_at")
    ended = actual_doc.get("finished_at") or actual.get("ended_at")
    endpoints: Dict[str, Dict[str, Any]] = {}
    pricing_mode = actual_doc.get("pricing_mode", MODE_COST)
    count_only = pricing_mode == MODE_COUNT_ONLY
    raw_endpoints = actual.get("by_endpoint")
    endpoint_list = raw_endpoints if isinstance(raw_endpoints, list) else []
    for bucket in endpoint_list:
        if not isinstance(bucket, dict):
            continue
        key = f"{bucket.get('provider')}::{bucket.get('endpoint')}"
        endpoints[key] = {
            "calls": max(0, int(_num(bucket.get("calls")))),
            "usd": None if count_only else round(max(0.0, _num(bucket.get("usd"))), 6),
        }
    command = manifest.get("command")
    if isinstance(command, (list, tuple)):
        command = " ".join(str(part) for part in command)
    predicted_calls = predicted.get("calls")
    predicted_usd = predicted.get("usd_expected")
    return {
        "version": SCHEMA_VERSION,
        "run_id": actual_doc.get("run_id") or run_dir.name,
        "started_at": started,
        "ended_at": ended,
        "duration_s": actual_doc.get("elapsed_s"),
        "exit_code": actual_doc.get("child_exit_code"),
        "protected": bool(actual_doc.get("protected")),
        "breached": bool(actual_doc.get("breached")),
        "predicted_calls": (None if predicted_calls is None
                            else _whole(max(0.0, _num(predicted_calls)))),
        "predicted_usd": (None if count_only or predicted_usd is None
                          else round(max(0.0, _num(predicted_usd)), 6)),
        "calls_total": max(0, int(_num(actual.get("calls")))),
        "usd_total": (None if count_only
                      else round(max(0.0, _num(actual.get("usd"))), 6)),
        "pricing_mode": pricing_mode,
        "endpoints": endpoints,
        "command": command,
    }


def write_api_call_log(paths: Paths) -> Path:
    """Rewrite the run log from the run directories.

    Rebuilt rather than appended so it can never drift, duplicate, or lose a run that was
    reported later. One line per run window, oldest first.
    """
    root = paths.runs_root()
    out = paths.api_call_log()
    try:
        if not root.is_dir():
            return out
        run_dirs = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return out
    entries = []
    for run_dir in run_dirs:
        entry = build_run_log_entry(run_dir)
        if entry:
            entries.append(entry)
    entries.sort(key=lambda e: str(e.get("started_at") or ""))
    lines = [json.dumps(e, ensure_ascii=False, sort_keys=False) for e in entries]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out


def read_api_call_log(paths: Paths) -> List[Dict[str, Any]]:
    """Read the run log, rebuilding it first if it is missing."""
    path = paths.api_call_log()
    if not path.exists():
        write_api_call_log(paths)
    entries: List[Dict[str, Any]] = []
    if path.exists():
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


# ---------------------------------------------------------------------------
# Price catalog
# ---------------------------------------------------------------------------

def _host_matches(pattern: Any, host: Any) -> bool:
    pattern = str(pattern or "").strip().lower()
    host = str(host or "").strip().lower()
    if not pattern or not host:
        return False
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return host == pattern


def _split_url(url: str) -> Tuple[str, str]:
    from urllib.parse import urlparse
    try:
        p = urlparse(url)
        return (p.hostname or "").lower(), (p.path or "/")
    except Exception:
        return "", "/"


class PricingCatalog:
    """Unit prices, resolved in this order:

    1. ``.api-guardrail/pricing.json`` -> ``overrides`` (``provider::endpoint`` -> price/call)
    2. ``.api-guardrail/pricing.json`` -> ``custom_rules`` (host/path -> provider::endpoint + price/call)
    3. recost built-in rules: live ``recost.BUILTIN_PROVIDERS`` if importable, else the
       bundled snapshot ``assets/recost_builtin_prices.json``

    The amount is in ``pricing.json.currency`` (user's unit); anything unresolved is
    *unpriced*, which is a blocking condition, never a zero.
    """

    def __init__(self, paths: Paths, override_path: Optional[Path] = None) -> None:
        self.paths = paths
        self.pricing_path = override_path or paths.pricing
        self.doc: Dict[str, Any] = read_json(self.pricing_path, {}) or {}
        if not isinstance(self.doc, dict):
            self.doc = {}
        # The unit is user-provided data, not a dollar sign by default. Accept any
        # short label (USD, CNY, credits, ¥) and fall back only when it is empty.
        self.currency = normalize_currency(self.doc.get("currency"))
        raw_overrides = self.doc.get("overrides", {})
        self.overrides: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_overrides, dict):
            for key, value in raw_overrides.items():
                if not isinstance(key, str):
                    continue
                if isinstance(value, dict):
                    self.overrides[key] = value
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    # A hand-written `"provider::endpoint": 0.01` is a price, not a bug.
                    self.overrides[key] = {"usd_per_call": float(value),
                                           "source": "pricing.json:override"}
        custom = self.doc.get("custom_rules", [])
        self.custom_rules: List[Dict[str, Any]] = (
            [r for r in custom if isinstance(r, dict)] if isinstance(custom, list) else [])
        self.builtin_rules: List[Dict[str, Any]] = self._load_builtin()
        self.unpriced_policy = self.doc.get("unpriced_policy", "block")

    # -- sources ----------------------------------------------------------

    def _load_builtin(self) -> List[Dict[str, Any]]:
        try:
            import recost  # type: ignore

            rules = []
            for r in getattr(recost, "BUILTIN_PROVIDERS", []):
                rules.append({
                    "host_pattern": r.host_pattern,
                    "path_prefix": r.path_prefix,
                    "provider": r.provider,
                    "endpoint": r.endpoint_category,
                    "usd_per_call": round((r.cost_per_request_cents or 0.0) / 100.0, 6),
                    "source": "recost:live",
                })
            if rules:
                return rules
        except Exception:
            pass

        bundled = read_json(self.paths.builtin_prices, {}) or {}
        rules = bundled.get("rules", []) if isinstance(bundled, dict) else []
        if not isinstance(rules, list) or not rules:
            bundled = read_json(self.paths.state / ASSET_PRICES, {}) or {}
            rules = bundled.get("rules", []) if isinstance(bundled, dict) else []
        if not isinstance(rules, list):
            return []
        cleaned: List[Dict[str, Any]] = []
        for r in rules:
            if not isinstance(r, dict):
                continue
            entry = dict(r)
            entry.setdefault("source", "recost:snapshot")
            cleaned.append(entry)
        return cleaned

    # -- lookups ----------------------------------------------------------

    def resolve(self, provider: str, endpoint: str) -> Optional[Dict[str, Any]]:
        key = f"{provider}::{endpoint}"
        if key in self.overrides:
            entry = dict(self.overrides[key])
            entry.setdefault("source", "pricing.json:override")
            entry.setdefault("provider", provider)
            entry.setdefault("endpoint", endpoint)
            return entry

        for rule in self.custom_rules:
            if rule.get("provider") == provider and rule.get("endpoint") == endpoint:
                entry = dict(rule)
                entry.setdefault("source", "pricing.json:custom")
                return entry

        for rule in self.builtin_rules:
            if rule.get("provider") == provider and rule.get("endpoint") == endpoint:
                entry = dict(rule)
                entry.setdefault("source", "recost:builtin")
                return entry

        return None

    def resolve_url(self, url: str) -> Optional[Dict[str, Any]]:
        """Mirror recost's match order: custom rules first, then built-ins in order."""
        host, path = _split_url(url)
        if not host:
            return None

        for rule in self.custom_rules:
            if not _host_matches(rule.get("host_pattern", ""), host):
                continue
            prefix = rule.get("path_prefix")
            if prefix and not path.startswith(str(prefix)):
                continue
            provider = rule.get("provider", "unknown")
            endpoint = rule.get("endpoint") or path
            entry = dict(rule)
            entry.setdefault("source", "pricing.json:custom")
            entry["provider"] = provider
            entry["endpoint"] = endpoint
            entry.setdefault("usd_per_call", None)
            override = self.overrides.get(f"{provider}::{endpoint}")
            if isinstance(override, dict) and override.get("usd_per_call") is not None:
                entry["usd_per_call"] = override["usd_per_call"]
                entry["source"] = override.get("source", "pricing.json:override")
            return entry

        for rule in self.builtin_rules:
            if not _host_matches(rule.get("host_pattern", ""), host):
                continue
            prefix = rule.get("path_prefix")
            if prefix and not path.startswith(str(prefix)):
                continue
            provider = rule.get("provider", "unknown")
            endpoint = rule.get("endpoint") or path
            entry = dict(rule)
            entry["provider"] = provider
            entry["endpoint"] = endpoint
            override = self.overrides.get(f"{provider}::{endpoint}")
            if isinstance(override, dict) and override.get("usd_per_call") is not None:
                entry["usd_per_call"] = override["usd_per_call"]
                entry["source"] = override.get("source", "pricing.json:override")
            return entry

        return None

    def usd_per_call(self, provider: str, endpoint: str) -> Optional[float]:
        entry = self.resolve(provider, endpoint)
        if entry is None:
            return None
        value = entry.get("usd_per_call")
        if value is None or isinstance(value, bool):
            return None
        try:
            price = float(value)
        except (TypeError, ValueError):
            return None
        # A negative unit price is not a discount: it would reduce the run
        # total and let later calls through the ceiling. Treat it as unpriced.
        return price if math.isfinite(price) and price >= 0 else None

    # -- reporting --------------------------------------------------------

    def unpriced(self, wanted: Iterable[Tuple[str, str]]) -> List[Tuple[str, str]]:
        missing = []
        for provider, endpoint in wanted:
            if self.usd_per_call(provider, endpoint) is None:
                missing.append((provider, endpoint))
        return missing

    def catalog_hash(self) -> str:
        # The unit is part of the price contract: changing USD -> CNY must
        # invalidate an approval just like changing a number, or a run could be
        # approved in one unit and displayed/limited in another.
        return sha256_text(json.dumps(
            {"currency": self.currency, "overrides": self.overrides,
             "custom_rules": self.custom_rules, "builtin": self.builtin_rules},
            sort_keys=True, ensure_ascii=False,
        ))


# ---------------------------------------------------------------------------
# Static discovery
# ---------------------------------------------------------------------------
#
# Finding "an API call" is easy. Finding "an API call that will run 40,000 times,
# whose host is not even in the source" needs three passes that a plain grep
# does not do:
#
#   1. Call sites + the loops / retries / fan-out flags around them.
#   2. Config reverse-mapping: index every URL-ish key in `.env` and settings
#      files, then find the code that reads that key. Most production call sites
#      take their host from configuration, so the URL never appears in code.
#   3. Blast-radius scoring: a call inside two loops and a retry wrapper is a
#      different object from a call in a linear script, and must be reported as
#      DANGEROUS, with the reason.
#
# The output is deliberately opinionated: the agent's job is to hand the user a
# short list of "these lines can cost you a lot of money", not a file dump.

CONFIG_NAME_RE = re.compile(
    r"(^\.env(\..+)?$|\.env$"
    r"|(^|[._\-])(config|settings|secrets?|env|credentials|appsettings)([._\-]|$)"
    r"|^(docker-)?compose\.ya?ml$)",
    re.IGNORECASE,
)
CONFIG_LINE_RE = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.\-]*)\s*[:=]\s*[\"']?([^\"'\n#]+?)[\"']?\s*$",
    re.MULTILINE,
)
JSON_PAIR_RE = re.compile(r"\"([A-Za-z_][A-Za-z0-9_.\-]*)\"\s*:\s*\"([^\"]{4,300})\"")
URLISH_RE = re.compile(
    # Userinfo is common in DATABASE_URL-style settings. It only counts when a
    # scheme is present, so an ordinary email value is not mistaken for a host;
    # the host after `@` is what the config->code map needs, and the preview is
    # redacted later.
    r"^(?:https?://(?:[^/@\s]+@)?)?[A-Za-z0-9][A-Za-z0-9.\-]*\.[A-Za-z]{2,}"
    r"(?::\d+)?(?:/\S*)?$")
SECRET_NAME_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|SALT)", re.I)
# Query-string names that commonly carry a credential even when the config key
# itself is innocuous (signed URLs, OAuth codes, session identifiers).
SECRET_QUERY_RE = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|SALT|SIGNATURE|SIG|AUTH|SESSION|COOKIE|CODE)",
    re.I)
ENDER_NAME_RE = re.compile(r"(URL|URI|HOST|ENDPOINT|BASE|API|DSN|DOMAIN|GATEWAY)", re.I)
ENV_READ_RES = [
    re.compile(r"(?:getenv|get_environment_variable|GetEnvironmentVariable)\s*\(\s*[\"']([A-Za-z_][A-Za-z0-9_]*)", re.I),
    re.compile(r"(?:os\.environ|process\.env|Environment)\s*(?:\.get\s*\(|\[)\s*[\"']?([A-Za-z_][A-Za-z0-9_]*)", re.I),
    re.compile(r"(?:process\.env|import\.meta\.env)\.([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}"),
    re.compile(r"(?:settings|config|conf|cfg|SETTINGS|CONFIG)\.([A-Za-z_][A-Za-z0-9_]*)"),
]
CALL_EXPR_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\s*\(")
RISK_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


def _norm_key(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def _redact_text(value: str) -> str:
    """Mask obvious secrets in a source line before it enters the inventory.

    Call-site evidence is written to disk and shown in the dashboard. A line can
    legitimately contain `Authorization: Bearer ...` or a hard-coded vendor key,
    so the scanner stores a redacted preview rather than the secret itself.
    """
    text = str(value)
    # Mask the common header form first; otherwise the assignment rule below
    # would stop at the space and leave the actual token in plain sight.
    text = re.sub(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/\-=]+", r"\1 ***", text)
    text = re.sub(
        r"(?i)([A-Za-z0-9_]*(?:api[_-]?key|access[_-]?key|key|token|secret|"
        r"password|passwd|credential|authorization|cookie|session)"
        r"[\"']?\s*[:=]\s*)([\"']?)[^\"'\s,;}]+", r"\1\2***", text)
    text = re.sub(r"\b(sk|pk|rk)-[A-Za-z0-9_-]{8,}", r"\1-***", text)
    text = re.sub(r"\bsk_(?:live|test)_[A-Za-z0-9]{10,}", "sk_***", text)
    text = re.sub(r"\bAKIA[0-9A-Z]{16}\b", "AKIA***", text)
    text = re.sub(r"\bAIza[0-9A-Za-z_-]{20,}", "AIza***", text)
    text = re.sub(r"\bgh[pousr]_[A-Za-z0-9]{10,}", "gh*_***", text)
    text = re.sub(r"\bxox[baprs]-[A-Za-z0-9-]{10,}", "xox*-***", text)
    return _redact_url_preview(text)


_SECRET_FLAG_RE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?key|key|token|secret|password|passwd|"
    r"credential|authorization|auth|bearer|user|cookie|session)")


def _redact_command(parts: Any) -> List[str]:
    """Redact credentials from a child command before printing/storing it.

    ``run -- python app.py --api-key sk-...`` is a normal way to launch a paid
    program; the manifest and report must not turn that into a stored secret.
    The unredacted list is still what subprocess executes.
    """
    if not isinstance(parts, (list, tuple)):
        return []
    out: List[str] = []
    skip_value = False
    for part in parts:
        text = str(part)
        if skip_value:
            out.append("***")
            skip_value = False
            continue
        if "=" in text:
            name, _value = text.split("=", 1)
            # Only NAME=value env/flag assignments; a URL or an HTTP header
            # (`Cookie: SID=...`) is left to _redact_text so its shape survives.
            if ":" not in name and not any(c.isspace() for c in name) \
                    and _SECRET_FLAG_RE.search(name):
                out.append(f"{name}=***")
                continue
        if text in {"-u", "-U"} or (text.startswith("-") and _SECRET_FLAG_RE.search(text)):
            out.append(_redact_text(text))
            skip_value = True
            continue
        out.append(_redact_text(text))
    return out


def _redact_url_preview(value: str) -> str:
    """A URL preview must never carry userinfo or a key/token query value.

    `DATABASE_URL=https://user:pass@host` is not named like a secret, so the
    credential-name check does not catch it. The inventory and dashboard are
    supposed to show where a host lives, never the secret that reaches it.
    """
    text = str(value)
    text = re.sub(r"(://)[^/@\s]+@", r"\1***@", text)
    # Also catch scheme-less userinfo (`user:pass@host`); an email has no colon
    # before `@`, so it is left alone.
    text = re.sub(r"\b([A-Za-z0-9._%+\-]+):([^@\s/]+)@([A-Za-z0-9.\-]+)",
                  r"\1:***@\3", text)

    def query(match: "re.Match[str]") -> str:
        sep, name, val = match.group(1), match.group(2), match.group(3)
        return f"{sep}{name}={'***' if SECRET_QUERY_RE.search(name) else val}"

    text = re.sub(r"([?&#;])([A-Za-z0-9_.\-]+)=([^&#;\s]+)", query, text)
    return text


# ---------------------------------------------------------------------------
# Syntax-tree pass (Python)
# ---------------------------------------------------------------------------
#
# The regex pass above is fast, language-neutral, and blind: it cannot tell that
# `self.session.get(URL)` is an HTTP call, cannot see real loop nesting through a
# helper, and cannot follow `base = os.getenv("BASE_URL")` into `f"{base}/x"`.
# The AST passes do exactly those three things — `ast` for Python, a structural parser
# for TypeScript/JavaScript — and merge their
# findings into the same inventory (`found_by` says which pass saw the call).

AST_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options",
                  "request", "send"}
AST_CLIENT_TOKENS = {"requests", "httpx", "aiohttp", "urllib3", "session", "client",
                     "http", "https", "api", "sdk", "pool", "conn", "transport",
                     "adapter", "caller", "gateway", "service"}
AST_CONSTRUCTORS = {"Session", "Client", "AsyncClient", "ClientSession", "PoolManager",
                    "ProxyManager", "HTTPConnectionPool", "HTTPSConnectionPool"}
AST_ENV_SOURCES = {"settings", "config", "cfg", "conf", "SETTINGS", "CONFIG",
                   "environ", "os.environ", "env", "ENV"}
# A `.get()` on one of these is a database, cache or framework lookup, not an HTTP call.
AST_BLOCK_WORDS = {"db", "database", "sqlalchemy", "sqla", "orm", "flask", "django",
                   "request", "redis", "cache", "store", "registry", "config", "settings",
                   "environ", "os", "headers", "params", "args", "kwargs", "metadata",
                   "env", "cookie", "cookies", "local", "mongo", "sqlite", "psycopg",
                   "peewee", "sessionmaker", "queryset", "objects"}
AST_DB_MODULES = {"flask", "django", "sqlalchemy", "redis", "pymongo", "sqlite3",
                  "psycopg2", "asyncpg", "peewee", "flask_session", "werkzeug"}
AST_URL_KWARGS = {"url", "params", "json", "data", "headers", "timeout", "files",
                  "auth", "cookies", "stream"}


def _ast_blocked(parts: List[str], blocked_names: set) -> bool:
    if parts and parts[0] in blocked_names:
        return True
    for part in parts[:-1]:
        if any(word in AST_BLOCK_WORDS for word in _ast_words(part)):
            return True
    return False


def _ast_url_evidence(node: ast.Call) -> bool:
    """A generic `.get()` is only an HTTP call if it is given a URL-ish payload."""
    if node.args:
        first = node.args[0]
        if isinstance(first, ast.JoinedStr):
            return True
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return True
    for keyword in node.keywords or []:
        if keyword.arg in AST_URL_KWARGS:
            return True
    return False


def _ast_dotted(node: Any) -> str:
    """`self.session.get` -> "self.session.get"; unordered/anonymous -> ""."""
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    elif isinstance(node, ast.Call):
        inner = _ast_dotted(node.func)
        if not inner:
            return ""
        parts.append(inner)
    else:
        return ""
    return ".".join(reversed(parts))


def _ast_words(part: str) -> List[str]:
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", part) if w]


def _ast_looks_like_client(parts: List[str]) -> bool:
    for part in parts[:-1]:
        if any(word in AST_CLIENT_TOKENS for word in _ast_words(part)):
            return True
    return False


def _ast_env_key(node: Any) -> Optional[str]:
    """The config key a value comes from: os.getenv("X"), os.environ["X"], settings.X."""
    if isinstance(node, ast.Call):
        name = _ast_dotted(node.func)
        if name == "getenv" or name.endswith("os.getenv") or name.endswith(".environ.get") \
                or name == "os.environ.get":
            if node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                return node.args[0].value
    if isinstance(node, ast.Subscript):
        base = _ast_dotted(node.value)
        if base in {"os.environ", "environ", "env", "ENV"}:
            index = node.slice
            if isinstance(index, ast.Constant) and isinstance(index.value, str):
                return index.value
    if isinstance(node, ast.Attribute) and _ast_dotted(node.value) in AST_ENV_SOURCES:
        return node.attr
    return None


def _ast_names(node: Any) -> set:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _ast_urls(node: Any, limit: int = 4) -> List[str]:
    """Literal URLs anywhere in the call, plus the literal part of an f-string."""
    found: List[str] = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            found.extend(URL_RE.findall(sub.value))
        elif isinstance(sub, ast.JoinedStr):
            literal = "".join(v.value for v in sub.values
                              if isinstance(v, ast.Constant) and isinstance(v.value, str))
            found.extend(URL_RE.findall(literal))
    seen: List[str] = []
    for url in found:
        if url not in seen:
            seen.append(url)
    return seen[:limit]


class AstScanner:
    """Python syntax-tree pass: confirms regex hits and finds what a regex cannot."""

    def __init__(self) -> None:
        self.files_parsed = 0
        self.files_failed = 0

    def scan(self, rel: str, lines: List[str]) -> List[Dict[str, Any]]:
        text = "\n".join(lines)
        try:
            tree = ast.parse(text, filename=rel)
        except (SyntaxError, ValueError):
            self.files_failed += 1
            return []
        self.files_parsed += 1

        parents: Dict[Any, Any] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node

        env = self._env_map(tree)
        clients, blocked = self._client_names(tree)
        called_in_loop = self._names_called_in_loops(tree, parents)

        hits: List[Dict[str, Any]] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            kind = self._kind_of(node, clients, blocked)
            if kind is None:
                continue
            line_no = int(getattr(node, "lineno", 0) or 0)
            if line_no < 1 or line_no > len(lines):
                continue
            loops, function = [], ""
            parent = parents.get(node)
            while parent is not None:
                if isinstance(parent, (ast.For, ast.AsyncFor, ast.While)):
                    outer = int(getattr(parent, "lineno", 0) or 0)
                    text_line = (_redact_text(lines[outer - 1].strip())[:120]
                                 if 0 < outer <= len(lines) else "")
                    loops.append({"line": outer, "text": text_line})
                elif isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)) and not function:
                    function = parent.name
                parent = parents.get(parent)

            keys = set()
            direct = _ast_env_key(node)
            if direct:
                keys.add(direct)
            for sub in ast.walk(node):
                sub_key = _ast_env_key(sub)
                if sub_key:
                    keys.add(sub_key)
            for name in _ast_names(node):
                keys |= env.get(name, set())

            urls = _ast_urls(node)
            evidence_line = _redact_text(lines[line_no - 1].strip())[:200]
            hits.append({
                "id": "",
                "file": rel,
                "line": line_no,
                "kind": kind,
                "evidence": evidence_line,
                "url_hints": [_redact_url_preview(u) for u in urls],
                "hosts": sorted({_split_url(u)[0] for u in urls if _split_url(u)[0]}),
                "enclosing_loops": loops[:4],
                "enclosing_function": function,
                "in_loop": bool(loops),
                "retry_hint": bool(RETRY_HINT_RE.search(evidence_line))
                              or any(RETRY_HINT_RE.search(l)
                                     for l in lines[max(0, line_no - 4):line_no - 1]),
                "config_keys": sorted(keys),
                "called_in_loop": ([{"file": rel, "line": line_no, "depth": 1}]
                                   if function and function in called_in_loop else []),
                "risk": "LOW",
                "risk_reasons": [],
                "window": [max(1, line_no - 40), min(len(lines), line_no + 40)],
                "found_by": ["ast"],
            })
        return hits

    @staticmethod
    def _kind_of(node: ast.Call, clients: set, blocked_names: set) -> Optional[str]:
        name = _ast_dotted(node.func)
        if not name:
            return None
        parts = name.split(".")
        last, head = parts[-1], parts[0]
        if last == "create" and ("chat.completions" in name or name.endswith("messages.create")):
            return "llm-sdk"
        if head == "boto3" or name.startswith("boto3."):
            return "aws-sdk"
        if last == "urlopen":
            return "urllib"
        if last in AST_CONSTRUCTORS and (head in AST_CLIENT_TOKENS or head in clients):
            return "ast-client"
        if last not in AST_HTTP_VERBS:
            return None
        if _ast_blocked(parts, blocked_names):
            return None
        if head in {"requests", "httpx", "aiohttp", "urllib3"} or head in clients:
            return "ast-http"
        # `self.session.get(...)`: an HTTP-ish receiver *and* a URL-shaped call.
        if _ast_looks_like_client(parts) and _ast_url_evidence(node):
            return "ast-http"
        return None

    @staticmethod
    def _env_map(tree: ast.AST) -> Dict[str, set]:
        """`base = os.getenv("BASE_URL")` → {"base": {"BASE_URL"}}, propagated one hop."""
        env: Dict[str, set] = {}
        for _ in range(2):
            for node in ast.walk(tree):
                if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                    continue
                value = node.value
                if value is None:
                    continue
                keys = set()
                direct = _ast_env_key(value)
                if direct:
                    keys.add(direct)
                for name in _ast_names(value):
                    keys |= env.get(name, set())
                if not keys:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        env.setdefault(target.id, set()).update(keys)
        return env

    @staticmethod
    def _client_names(tree: ast.AST) -> Tuple[set, set]:
        """Aliases of HTTP clients, and names imported from ORM/framework modules.

        `session = requests.Session()` makes `session.get()` an HTTP call;
        `from flask import session` makes `session.get()` the opposite.
        """
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                callee = _ast_dotted(node.value.func)
                head = callee.split(".")[0]
                last = callee.split(".")[-1] if callee else ""
                if last in AST_CONSTRUCTORS or head in {"boto3", "httpx", "requests", "aiohttp"}:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            names.add(target.id)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    call = item.context_expr
                    if isinstance(call, ast.Call) and isinstance(item.optional_vars, ast.Name):
                        if _ast_dotted(call.func).split(".")[-1] in AST_CONSTRUCTORS:
                            names.add(item.optional_vars.id)

        blocked = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in AST_DB_MODULES:
                for alias in node.names:
                    blocked.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in AST_DB_MODULES:
                        blocked.add(alias.asname or alias.name.split(".")[0])
        return names, blocked

    @staticmethod
    def _names_called_in_loops(tree: ast.AST, parents: Dict[Any, Any]) -> set:
        names = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            parent = parents.get(node)
            while parent is not None:
                if isinstance(parent, (ast.For, ast.AsyncFor, ast.While)):
                    callee = _ast_dotted(node.func)
                    if callee:
                        names.add(callee.split(".")[-1])
                    break
                parent = parents.get(parent)
        return names


# ---------------------------------------------------------------------------
# TypeScript / JavaScript structural pass
# ---------------------------------------------------------------------------
#
# Node projects get the same second opinion Python gets from `ast`: a token-level
# pass that knows strings from code, braces from template literals, and therefore
# sees what a per-line regex cannot -- multi-line calls, client aliases, real loop
# nesting, and `process.env` provenance. It is structure, not type checking.

JS_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
JS_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
JS_LOOP_METHODS = {"foreach", "map", "filter", "reduce", "reduceright", "flatmap", "some",
                   "every", "find", "findindex", "findlast", "findlastindex"}
JS_CLIENT_MODULES = {"axios", "got", "ky", "superagent", "request", "wretch", "ofetch"}
JS_CLIENT_TOKENS = {"http", "https", "axios", "fetch", "got", "ky", "superagent", "request",
                    "wretch", "ofetch", "client", "api", "session", "gateway", "fetcher",
                    "rest", "httpclient", "apiclient", "sdk"}
# Receivers where `.get()` is a map/header/request accessor, never an HTTP call.
JS_BLOCKED_RECEIVERS = {"req", "res", "map", "headers", "header", "params", "searchparams",
                        "query", "formdata", "payload", "body", "cache", "store", "db",
                        "redis", "cookie", "cookies", "localstorage", "sessionstorage",
                        "document", "window", "process", "url", "urlsearchparams", "props",
                        "state", "context", "env", "config", "settings", "options", "args",
                        "response", "data", "result", "record", "row", "item"}
JS_LLM_CONSTRUCTORS = {"openai", "anthropic", "azureopenai", "googlegenerativeai",
                       "bedrockruntimeclient", "s3client", "dynamodbclient"}
_JS_REGEX_PREV_PUNCT = {"(", "[", "{", ",", ";", ":", "=", "!", "&", "|", "?", "+", "-",
                        "*", "%", "^", "~", "<", ">", "=>"}
_JS_REGEX_PREV_WORD = {"return", "typeof", "case", "in", "of", "delete", "void", "throw",
                       "new", "yield", "await", "else", "do"}


def _js_tokenize(text: str) -> Tuple[List[Tuple[str, str, int]], Dict[int, int]]:
    """Split TS/JS into tokens with line numbers and bracket pairs.

    Strings, template literals, comments and regex literals are consumed whole, so a
    brace inside one can never be read as a block. Template bodies keep their raw
    text (``${BASE}`` stays visible) because that is where URL provenance lives.
    """
    toks: List[Tuple[str, str, int]] = []
    pairs: Dict[int, int] = {}
    stack: List[int] = []
    i, n, line = 0, len(text), 1
    prev_kind, prev_val = "", ""

    def read_quoted(j: int, quote: str, ln: int) -> Tuple[str, int, int]:
        body: List[str] = []
        j += 1
        while j < n:
            ch = text[j]
            if ch == "\\" and j + 1 < n:
                body.append(text[j:j + 2])
                j += 2
                continue
            if ch == quote:
                return "".join(body), j + 1, ln
            if ch == "\n":
                ln += 1
            body.append(ch)
            j += 1
        return "".join(body), j, ln

    def read_template(j: int, ln: int) -> Tuple[str, int, int]:
        body: List[str] = []
        j += 1
        depth = 0
        while j < n:
            ch = text[j]
            if ch == "\\" and j + 1 < n:
                body.append(text[j:j + 2])
                j += 2
                continue
            if ch == "`" and depth == 0:
                return "".join(body), j + 1, ln
            if ch == "$" and j + 1 < n and text[j + 1] == "{":
                depth += 1
                body.append("${")
                j += 2
                continue
            if ch == "}" and depth > 0:
                depth -= 1
                body.append("}")
                j += 1
                continue
            if ch == "{" and depth > 0:
                depth += 1
                body.append(ch)
                j += 1
                continue
            if depth > 0 and ch in "'\"":
                value, j, ln = read_quoted(j, ch, ln)
                body.append(ch + value + ch)
                continue
            if ch == "\n":
                ln += 1
            body.append(ch)
            j += 1
        return "".join(body), j, ln

    while i < n:
        ch = text[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch in " \t\r\f\v":
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            end = n if j < 0 else j
            line += text.count("\n", i, end)
            i = n if j < 0 else j + 2
            continue
        if ch in "'\"":
            start = line
            value, i, line = read_quoted(i, ch, line)
            toks.append(("str", value, start))
            prev_kind, prev_val = "str", ""
            continue
        if ch == "`":
            start = line
            value, i, line = read_template(i, line)
            toks.append(("tpl", value, start))
            prev_kind, prev_val = "tpl", ""
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "._xXoObBeE"):
                j += 1
            toks.append(("num", text[i:j], line))
            i = j
            prev_kind, prev_val = "num", ""
            continue
        if ch.isalpha() or ch in "_$":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_$"):
                j += 1
            value = text[i:j]
            toks.append(("id", value, line))
            i = j
            prev_kind, prev_val = "id", value
            continue
        if ch == "/" and (prev_kind == "" or
                          (prev_kind == "punct" and prev_val in _JS_REGEX_PREV_PUNCT) or
                          (prev_kind == "id" and prev_val in _JS_REGEX_PREV_WORD)):
            j = i + 1
            in_class = False
            while j < n:
                c2 = text[j]
                if c2 == "\\":
                    j += 2
                    continue
                if c2 == "\n":
                    break
                if c2 == "[":
                    in_class = True
                elif c2 == "]":
                    in_class = False
                elif c2 == "/" and not in_class:
                    j += 1
                    while j < n and text[j].isalpha():
                        j += 1
                    break
                j += 1
            toks.append(("regex", text[i:j], line))
            i = j
            prev_kind, prev_val = "regex", ""
            continue
        if text[i:i + 3] == "...":
            toks.append(("punct", "...", line))
            i += 3
            prev_kind, prev_val = "punct", "..."
            continue
        two = text[i:i + 2]
        if two in {"=>", "?.", "??", "==", "!=", "<=", ">=", "&&", "||", "++", "--",
                   "+=", "-=", "*=", "/=", "**"}:
            toks.append(("punct", two, line))
            i += 2
            prev_kind, prev_val = "punct", two
            continue
        idx = len(toks)
        toks.append(("punct", ch, line))
        if ch in "([{":
            stack.append(idx)
        elif ch in ")]}" and stack:
            open_idx = stack.pop()
            pairs[open_idx] = idx
            pairs[idx] = open_idx
        i += 1
        prev_kind, prev_val = "punct", ch
    return toks, pairs


def _js_enclosing(toks: List[Tuple[str, str, int]]) -> List[Tuple[int, ...]]:
    """For every token, the stack of open brackets that contain it."""
    out: List[Tuple[int, ...]] = []
    stack: List[int] = []
    for i, tok in enumerate(toks):
        val = tok[1]
        if tok[0] == "punct" and val in "([{":
            out.append(tuple(stack))
            stack.append(i)
        elif tok[0] == "punct" and val in ")]}":
            out.append(tuple(stack))
            if stack:
                stack.pop()
        else:
            out.append(tuple(stack))
    return out


def _js_function_name(toks: List[Tuple[str, str, int]], open_paren: int) -> Optional[str]:
    j = open_paren - 1
    if j < 0 or toks[j][0] != "id":
        return None
    name = toks[j][1]
    before = toks[j - 1][1] if j >= 1 else ""
    before2 = toks[j - 2][1] if j >= 2 else ""
    if before in {"function", "async"} or (before == "*" and before2 in {"function", "async"}):
        return name
    if before in {"get", "set", "static"}:
        return name
    if before in {"{", "}", ";", ",", ")"}:
        return name  # class / object method shorthand
    return None


def _js_arrow_name(toks: List[Tuple[str, str, int]], arrow: int) -> str:
    for k in range(arrow - 1, max(-1, arrow - 40), -1):
        val = toks[k][1]
        if val in {";", "{", "}"}:
            return ""
        if val == "=" and k >= 2 and toks[k - 2][1] in {"const", "let", "var"} \
                and toks[k - 1][0] == "id":
            return toks[k - 1][1]
    return ""


def _js_block_kinds(toks: List[Tuple[str, str, int]], pairs: Dict[int, int]) \
        -> Tuple[Dict[int, str], Dict[int, str], Dict[int, int]]:
    """Classify every `{...}` block and record where its loop starts."""
    kinds: Dict[int, str] = {}
    names: Dict[int, str] = {}
    lines: Dict[int, int] = {}
    for i, tok in enumerate(toks):
        if not (tok[0] == "punct" and tok[1] == "{"):
            continue
        kind = "block"
        line = tok[2]
        prev = i - 1
        if prev >= 0:
            pv = toks[prev]
            if pv[0] == "punct" and pv[1] == ")":
                open_p = pairs.get(prev)
                if open_p is not None and open_p >= 1:
                    head = toks[open_p - 1]
                    word = head[1].lower()
                    if word == "await" and open_p >= 2:
                        head = toks[open_p - 2]
                        word = head[1].lower()
                    if word in {"for", "while", "do"}:
                        kind = "loop"
                        line = head[2]
                    elif word == "switch":
                        kind = "switch"
                    elif word not in {"if", "catch", "with"}:
                        name = _js_function_name(toks, open_p)
                        if name:
                            kind = "fn"
                            names[i] = name
            elif pv[0] == "punct" and pv[1] == "=>":
                kind = "fn"
                name = _js_arrow_name(toks, prev)
                if name:
                    names[i] = name
            elif pv[0] == "id" and pv[1].lower() in {"else", "try", "finally"}:
                kind = "block"
            elif pv[0] == "id" and pv[1].lower() == "do":
                kind = "loop"
                line = pv[2]
            elif pv[0] == "id" and prev >= 1 and toks[prev - 1][1] == "class":
                kind = "class"
        kinds[i] = kind
        lines[i] = line
    return kinds, names, lines


def _js_paren_kinds(toks: List[Tuple[str, str, int]]) -> Dict[int, str]:
    kinds: Dict[int, str] = {}
    for i, tok in enumerate(toks):
        if tok[0] == "punct" and tok[1] == "(" and i >= 2:
            if toks[i - 1][0] == "id" and toks[i - 1][1].lower() in JS_LOOP_METHODS \
                    and toks[i - 2][1] in {".", "?."}:
                kinds[i] = "loop-cb"
    return kinds


def _js_bare_loop_ranges(toks: List[Tuple[str, str, int]], pairs: Dict[int, int]) \
        -> List[Tuple[int, int, int]]:
    """`for (...) await fetch(...)` — a loop body without braces is still a loop."""
    ranges: List[Tuple[int, int, int]] = []
    for i, tok in enumerate(toks):
        if not (tok[0] == "id" and tok[1] in {"for", "while"}):
            continue
        k = i + 1
        if k < len(toks) and toks[k][0] == "id" and toks[k][1] == "await":
            k += 1
        if k >= len(toks) or toks[k][1] != "(":
            continue
        close = pairs.get(k)
        if close is None or close + 1 >= len(toks):
            continue
        body = close + 1
        if toks[body][1] in {"{", ";"}:
            continue
        depth = 0
        start_line = toks[body][2]
        j = body
        while j < len(toks):
            val = toks[j][1]
            if toks[j][0] == "punct" and val in "([{":
                depth += 1
            elif toks[j][0] == "punct" and val in ")]}":
                if depth == 0:
                    break
                depth -= 1
            if depth == 0 and toks[j][2] > start_line and val not in {
                    ".", "?.", "+", "-", "=", "?", ":", "&&", "||", "=>"}:
                break
            if depth == 0 and val == ";":
                j += 1
                break
            if toks[j][2] > start_line + 1:
                break
            j += 1
        ranges.append((body, max(body + 1, j), tok[2]))
    return ranges


def _js_client_aliases(toks: List[Tuple[str, str, int]],
                       env: Optional[Dict[str, set]] = None) -> Dict[str, set]:
    """Aliases of HTTP clients, and the env keys their base URL came from."""
    aliases: Dict[str, set] = {}

    def add(name: str, start: int) -> None:
        keys: set = set()
        if start >= len(toks):
            aliases.setdefault(name, set())
            return
        limit_line = toks[start][2] + 6
        end = len(toks)
        for j2 in range(start, len(toks)):
            if toks[j2][2] > limit_line or toks[j2][1] == ";":
                end = j2
                break
        for j in range(start, end):
            if toks[j][0] == "id" and toks[j][1] in (env or {}):
                keys |= (env or {})[toks[j][1]]
            if (toks[j][0] == "id" and toks[j][1] == "process" and j + 4 < len(toks)
                    and toks[j + 1][1] == "." and toks[j + 2][1] == "env"
                    and toks[j + 3][1] == "." and toks[j + 4][0] == "id"):
                keys.add(toks[j + 4][1])
        aliases.setdefault(name, set()).update(keys)

    for i in range(len(toks) - 3):
        # import http from "node:http" / import axios from "axios"
        if (toks[i][0] == "id" and toks[i][1] == "import"
                and toks[i + 1][0] == "id" and toks[i + 2][1] == "from"
                and toks[i + 3][0] == "str"):
            module = toks[i + 3][1].lower()
            if module.startswith("node:"):
                module = module[5:]
            if (module.split("/")[0] in JS_CLIENT_MODULES
                    or module in {"http", "https"}):
                add(toks[i + 1][1], i + 3)
        # const http = require("node:https")
        if (toks[i][0] == "id" and toks[i][1] in {"const", "let", "var"}
                and toks[i + 1][0] == "id" and toks[i + 2][1] == "="
                and i + 3 < len(toks) and toks[i + 3][1] == "require"):
            module = ""
            j = i + 4
            while j < len(toks) and j < i + 10:
                if toks[j][0] == "str":
                    module = toks[j][1].lower()
                    break
                j += 1
            if module.startswith("node:"):
                module = module[5:]
            if module.split("/")[0] in JS_CLIENT_MODULES or module in {"http", "https"}:
                add(toks[i + 1][1], i + 4)
        if not (toks[i][0] == "id" and toks[i][1] in {"const", "let", "var"}
                and toks[i + 1][0] == "id" and toks[i + 2][1] in {"=", ":"}):
            continue
        name = toks[i + 1][1]
        limit_line = toks[i + 2][2] + 5
        j = i + 3
        while j < len(toks) and j < i + 60 and toks[j][2] <= limit_line:
            val = toks[j][1]
            if val == ";":
                break
            if toks[j][0] == "id":
                low = val.lower()
                is_new = j >= 1 and toks[j - 1][1] == "new"
                if (low in JS_CLIENT_MODULES or low in JS_LLM_CONSTRUCTORS
                        or (is_new and low.endswith("client"))):
                    add(name, i + 3)
                    break
            if toks[j][0] == "str":
                low = val.lower()
                if low.startswith("node:"):
                    low = low[5:]
                if low.split("/")[0] in JS_CLIENT_MODULES or low in {"http", "https"}:
                    add(name, i + 3)
                    break
            j += 1
    return aliases


def _js_env_map(toks: List[Tuple[str, str, int]]) -> Dict[str, set]:
    """`const BASE = process.env.VENDOR_URL` → {"BASE": {"VENDOR_URL"}}, two hops."""
    env: Dict[str, set] = {}
    for _ in range(2):
        for i in range(len(toks) - 3):
            if not (toks[i][0] == "id" and toks[i][1] in {"const", "let", "var"}
                    and toks[i + 1][0] == "id" and toks[i + 2][1] == "="):
                continue
            name = toks[i + 1][1]
            keys: set = set()
            j = i + 3
            depth = 0
            limit_line = toks[i + 2][2] + 6
            while j < len(toks) and toks[j][2] <= limit_line:
                val = toks[j][1]
                if toks[j][0] == "punct" and val in "([{":
                    depth += 1
                elif toks[j][0] == "punct" and val in ")]}":
                    if depth == 0:
                        break
                    depth -= 1
                if toks[j][0] == "punct" and val == ";" and depth == 0:
                    break
                if (toks[j][0] == "id" and val == "process" and j + 4 < len(toks)
                        and toks[j + 1][1] == "." and toks[j + 2][1] == "env"
                        and toks[j + 3][1] == "." and toks[j + 4][0] == "id"):
                    keys.add(toks[j + 4][1])
                if toks[j][0] == "id" and val in env:
                    keys |= env[val]
                j += 1
            if keys:
                env.setdefault(name, set()).update(keys)
    return env


def _js_callee(toks: List[Tuple[str, str, int]], open_idx: int):
    """`session . http . get (` -> (["session","http","get"], start, is_new)."""
    j = open_idx - 1
    if j < 0 or toks[j][0] != "id":
        return None
    parts = [toks[j][1]]
    start = j
    j -= 1
    while j >= 1 and toks[j][1] in {".", "?."} and toks[j - 1][0] == "id":
        parts.insert(0, toks[j - 1][1])
        start = j - 1
        j -= 2
    is_new = start >= 1 and toks[start - 1][0] == "id" and toks[start - 1][1] == "new"
    return parts, start, is_new


def _js_looks_like_client(parts: List[str]) -> bool:
    for part in parts:
        low = part.lower()
        if low in JS_CLIENT_TOKENS:
            return True
        if any(tok in low for tok in ("http", "client", "api", "fetch", "gateway")):
            return True
    return False


class JsScanner:
    """TypeScript / JavaScript structural pass: the same second opinion as `ast`."""

    def __init__(self) -> None:
        self.files_parsed = 0
        self.files_failed = 0

    def scan(self, rel: str, text: str) -> List[Dict[str, Any]]:
        lines = text.splitlines()
        try:
            toks, pairs = _js_tokenize(text)
        except Exception:
            self.files_failed += 1
            return []
        if not toks:
            self.files_failed += 1
            return []
        self.files_parsed += 1
        opens = _js_enclosing(toks)
        blocks, block_names, block_lines = _js_block_kinds(toks, pairs)
        parens = _js_paren_kinds(toks)
        bare_loops = _js_bare_loop_ranges(toks, pairs)
        env = _js_env_map(toks)
        clients = _js_client_aliases(toks, env)
        in_loops = self._names_called_in_loops(toks, opens, blocks, parens, bare_loops)

        hits: List[Dict[str, Any]] = []
        seen_sites: set = set()
        for i, tok in enumerate(toks):
            if not (tok[0] == "punct" and tok[1] == "("):
                continue
            kind = self._kind_of(toks, pairs, i, clients, env)
            if kind is None:
                continue
            callee = _js_callee(toks, i)
            line_no = toks[callee[1]][2] if callee else tok[2]
            if line_no < 1 or line_no > len(lines):
                continue
            if (line_no, kind, callee[1] if callee else i) in seen_sites:
                continue
            seen_sites.add((line_no, kind, callee[1] if callee else i))
            args = _js_arg_tokens(toks, i, pairs)
            urls: List[str] = []
            for akind, aval, _ln in args:
                if akind in {"str", "tpl"}:
                    urls.extend(URL_RE.findall(aval))
            loops, function = self._containing(toks, opens, blocks, block_names,
                                               block_lines, parens, bare_loops, i, lines)
            keys = set()
            for j in range(len(args) - 4):
                if (args[j][0] == "id" and args[j][1] == "process"
                        and args[j + 1][1] == "." and args[j + 2][1] == "env"
                        and args[j + 3][1] == "." and args[j + 4][0] == "id"):
                    keys.add(args[j + 4][1])
            for akind, aval, _ln in args:
                if akind == "tpl":
                    for name in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", aval):
                        keys |= env.get(name, set())
                elif akind == "id" and aval in env:
                    keys |= env[aval]
            if callee:
                for part in callee[0][:-1]:
                    keys |= clients.get(part, set())
            evidence_line = _redact_text(lines[line_no - 1].strip())[:200]
            hits.append({
                "id": "",
                "file": rel,
                "line": line_no,
                "kind": kind,
                "evidence": evidence_line,
                "url_hints": [_redact_url_preview(u) for u in urls[:4]],
                "hosts": sorted({_split_url(u)[0] for u in urls if _split_url(u)[0]}),
                "enclosing_loops": loops[:4],
                "enclosing_function": function,
                "in_loop": bool(loops),
                "retry_hint": bool(RETRY_HINT_RE.search(evidence_line))
                              or any(RETRY_HINT_RE.search(l)
                                     for l in lines[max(0, line_no - 4):line_no - 1]),
                "config_keys": sorted(keys),
                "called_in_loop": ([{"file": rel, "line": line_no, "depth": 1}]
                                   if function and function in in_loops else []),
                "risk": "LOW",
                "risk_reasons": [],
                "window": [max(1, line_no - 40), min(len(lines), line_no + 40)],
                "found_by": ["js"],
            })
        return hits

    @staticmethod
    def _kind_of(toks: List[Tuple[str, str, int]], pairs: Dict[int, int], i: int,
                 clients: Dict[str, set], env: Dict[str, set]) -> Optional[str]:
        callee = _js_callee(toks, i)
        if callee is None:
            return None
        parts, _start, is_new = callee
        low = [p.lower() for p in parts]
        last = low[-1]
        full = ".".join(low)
        receivers = low[:-1]
        if any(r in JS_BLOCKED_RECEIVERS for r in receivers):
            return None
        if last in {"create"} and any(word in full for word in
                                      ("chat.completions", "messages", "responses",
                                       "completions")):
            return "llm-sdk"
        if is_new and (last in JS_LLM_CONSTRUCTORS or last.endswith("client")):
            return "js-client"
        if last == "fetch" and (len(low) == 1 or low[:-1] in (["window"], ["globalthis"],
                                                             ["self"], ["global"])):
            return "js-fetch"
        if last in JS_CLIENT_MODULES and len(low) == 1:
            return "js-http"
        if last not in JS_HTTP_VERBS or is_new:
            return None
        if low[0] in JS_CLIENT_MODULES or low[0] in {"http", "https"}:
            return "js-http"
        if any(p in clients for p in receivers):
            return "js-http"
        args = _js_arg_tokens(toks, i, pairs)
        urls = [u for akind, aval, _ln in args if akind in {"str", "tpl"}
                for u in URL_RE.findall(aval)]
        path_like = any(akind in {"str", "tpl"} and aval.lstrip().startswith("/")
                        for akind, aval, _ln in args)
        if _js_looks_like_client(receivers) and (urls or path_like):
            return "js-http"
        return None

    @staticmethod
    def _containing(toks: List[Tuple[str, str, int]], opens: List[Tuple[int, ...]],
                    blocks: Dict[int, str], block_names: Dict[int, str],
                    block_lines: Dict[int, int], parens: Dict[int, str],
                    bare_loops: List[Tuple[int, int, int]], i: int,
                    lines: List[str]):
        loops: List[Dict[str, Any]] = []
        function = ""
        for oi in opens[i]:
            tok = toks[oi]
            if tok[1] == "{":
                kind = blocks.get(oi, "")
                if kind == "loop":
                    ln = block_lines.get(oi, tok[2])
                    text = _redact_text(lines[ln - 1].strip())[:120] if 0 < ln <= len(lines) else ""
                    loops.append({"line": ln, "text": text})
                elif kind == "fn" and not function:
                    function = block_names.get(oi, "")
            elif tok[1] == "(" and parens.get(oi):
                ln = tok[2]
                text = _redact_text(lines[ln - 1].strip())[:120] if 0 < ln <= len(lines) else ""
                loops.append({"line": ln, "text": text})
        for start, end, ln in bare_loops:
            if start <= i < end:
                text = _redact_text(lines[ln - 1].strip())[:120] if 0 < ln <= len(lines) else ""
                loops.append({"line": ln, "text": text})
        return loops, function

    @staticmethod
    def _names_called_in_loops(toks: List[Tuple[str, str, int]], opens: List[Tuple[int, ...]],
                               blocks: Dict[int, str], parens: Dict[int, str],
                               bare_loops: List[Tuple[int, int, int]]) -> set:
        names: set = set()
        for i, tok in enumerate(toks):
            if tok[0] != "id" or i + 1 >= len(toks) or toks[i + 1][1] != "(":
                continue
            if i >= 1 and toks[i - 1][1] in {".", "?."}:
                continue
            in_loop = any(start <= i < end for start, end, _ln in bare_loops)
            if not in_loop:
                for oi in opens[i]:
                    if blocks.get(oi) == "loop" or parens.get(oi):
                        in_loop = True
                        break
            if in_loop:
                names.add(tok[1])
        return names


def _js_arg_tokens(toks: List[Tuple[str, str, int]], open_idx: int,
                   pairs: Dict[int, int]) -> List[Tuple[str, str, int]]:
    close = pairs.get(open_idx)
    if close is None or close <= open_idx:
        return []
    return toks[open_idx + 1:close]


class Scanner:
    def __init__(self, root: Path, extra_patterns: Optional[List[Dict[str, Any]]] = None) -> None:
        self.root = root
        self.findings: List[Dict[str, Any]] = []
        self.fanout: List[Dict[str, Any]] = []
        self.files_scanned = 0
        self.skipped_large = 0
        # config reverse-mapping
        self.config_entries: Dict[str, Dict[str, Any]] = {}
        self.config_usages: Dict[str, List[Dict[str, Any]]] = {}
        # credential-like keys: names and locations only, never values
        self.credentials: Dict[str, Dict[str, Any]] = {}
        # call-graph amplification: "function called from inside a loop"
        self.loop_calls: Dict[str, List[Dict[str, Any]]] = {}
        # syntax tree pass (Python `ast`, plus the TS/JS structural pass): confirms
        # regex hits, finds what a regex cannot
        self.ast = AstScanner()
        self.js = JsScanner()
        self.ast_only_sites = 0
        self.confirmed_by_both = 0
        self.js_only_sites = 0
        self.js_confirmed = 0
        # compiled once: built-in shapes plus whatever this project added
        self.patterns: List[Tuple[Any, str]] = []
        self.extra_patterns: List[Dict[str, Any]] = []
        self.bad_patterns: List[str] = []
        for regex, kind in CALL_PATTERNS:
            try:
                self.patterns.append((re.compile(regex, re.IGNORECASE), kind))
            except re.error:  # a broken built-in would be a bug; skip it rather than crash
                continue
        for item in extra_patterns or []:
            if not isinstance(item, dict):
                continue
            regex = str(item.get("regex") or "").strip()
            kind = str(item.get("kind") or "custom").strip()[:40] or "custom"
            if not regex:
                continue
            try:
                self.patterns.append((re.compile(regex, re.IGNORECASE), kind))
                self.extra_patterns.append({"regex": regex, "kind": kind})
            except re.error as exc:
                self.bad_patterns.append(f"{regex} ({exc})")
                warn(f"scan: ignoring extra_call_patterns entry {regex!r}: {exc}")

    # -- orchestration ---------------------------------------------------

    def run(self) -> Dict[str, Any]:
        for path in self._iter_files():
            try:
                if self._is_config_file(path):
                    self._index_config(path)
            except (OSError, UnicodeDecodeError):
                continue

        for path in self._iter_files():
            try:
                self._scan_source(path)
            except (OSError, UnicodeDecodeError):
                continue

        self._scan_structural()
        self._link_config_to_calls()
        self._classify()
        self._attach_callgraph()
        for index, finding in enumerate(self.findings):
            if not finding.get("id"):
                finding["id"] = f"API-{index + 1:04d}"
            finding.setdefault("found_by", ["regex"])

        dangerous = [f for f in self.findings if f["risk"] in ("CRITICAL", "HIGH")]
        dangerous.sort(key=lambda f: (RISK_ORDER[f["risk"]], f["file"], f["line"]))

        return {
            "version": SCHEMA_VERSION,
            "generated_at": now_iso(),
            "root": str(self.root),
            "files_scanned": self.files_scanned,
            "skipped_large": self.skipped_large,
            "summary": {
                "call_sites": len(self.findings),
                "in_loop": sum(1 for f in self.findings if f["in_loop"]),
                "with_retry": sum(1 for f in self.findings if f["retry_hint"]),
                "critical": sum(1 for f in self.findings if f["risk"] == "CRITICAL"),
                "high": sum(1 for f in self.findings if f["risk"] == "HIGH"),
                "calls": len(self.findings),
                "config_keys": len(self.config_entries),
                "config_linked": sum(1 for f in self.findings if f.get("config_keys")),
                "credentials": len(self.credentials),
                "ast_only": self.ast_only_sites,
                "confirmed_by_both": self.confirmed_by_both,
                "js_only": self.js_only_sites,
                "js_confirmed": self.js_confirmed,
            },
            "config_map": sorted(self.config_entries.values(), key=lambda e: e["key"]),
            "credentials": sorted(self.credentials.values(), key=lambda c: c["key"]),
            "call_sites": self.findings,
            "dangerous": dangerous,
            "fanout_signals": self.fanout[:400],
            "scan_patterns": {
                "builtin": len(CALL_PATTERNS),
                "custom": len(self.extra_patterns),
                "custom_kinds": sorted({p["kind"] for p in self.extra_patterns}),
                "rejected": self.bad_patterns,
            },
            "scan_ast": {
                "files_parsed": self.ast.files_parsed,
                "files_failed": self.ast.files_failed,
                "js_files_parsed": self.js.files_parsed,
                "js_files_failed": self.js.files_failed,
                "ast_only_sites": self.ast_only_sites,
                "confirmed_by_both": self.confirmed_by_both,
                "js_only_sites": self.js_only_sites,
                "js_confirmed": self.js_confirmed,
            },
        }

    # -- file iteration --------------------------------------------------

    def _iter_files(self) -> Iterable[Path]:
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".venv")]
            for name in filenames:
                p = Path(dirpath) / name
                if p.suffix.lower() in SCAN_EXT or name.lower().startswith(".env"):
                    yield p

    @staticmethod
    def _is_config_file(path: Path) -> bool:
        name = path.name.lower()
        if CONFIG_NAME_RE.search(name):
            return True
        return path.suffix.lower() in {".properties", ".ini", ".cfg", ".conf", ".toml"}

    # -- pass 1: configuration -------------------------------------------

    def _index_config(self, path: Path) -> None:
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                return
        except OSError:
            return
        text = path.read_text(encoding="utf-8", errors="replace")
        if not text:
            return
        rel = str(path.relative_to(self.root)).replace("\\", "/")

        pairs: List[Tuple[str, str, int]] = []
        if path.suffix.lower() == ".json":
            for m in JSON_PAIR_RE.finditer(text):
                line = text[: m.start()].count("\n") + 1
                pairs.append((m.group(1), m.group(2).strip(), line))
        else:
            for m in CONFIG_LINE_RE.finditer(text):
                line = text[: m.start()].count("\n") + 1
                pairs.append((m.group(1), m.group(2).strip(), line))

        for raw_key, raw_value, line in pairs:
            key = raw_key.split(".")[-1] if raw_key.count(".") and raw_key.isupper() else raw_key
            looks_like_url = bool(URLISH_RE.match(raw_value))
            interesting = looks_like_url or bool(ENDER_NAME_RE.search(key))
            if not interesting:
                continue
            if raw_value.startswith(("http://localhost", "http://127.0.0.1", "https://localhost")):
                continue  # local-only, never billed

            host = ""
            if looks_like_url:
                candidate = raw_value if "://" in raw_value else f"https://{raw_value}"
                host = _split_url(candidate)[0]

            norm = _norm_key(key)
            if not norm:
                continue
            secret = bool(SECRET_NAME_RE.search(key))
            entry = self.config_entries.setdefault(norm, {
                "key": key,
                "host": "",
                "kind": "env" if path.name.lower().startswith(".env") else "config",
                "secret": secret,
                "defined_in": [],
                "used_in": [],
            })
            if host and not entry["host"]:
                entry["host"] = host
            entry["defined_in"].append({"file": rel, "line": line})
            if secret:
                entry["value_preview"] = "***redacted***"
                cred = self.credentials.setdefault(norm, {
                    "key": key,
                    "kind": "env" if path.name.lower().startswith(".env") else "config",
                    "defined_in": [],
                    "used_in": [],
                })
                cred["defined_in"].append({"file": rel, "line": line})
            elif looks_like_url:
                entry["value_preview"] = _redact_url_preview(raw_value)[:120]

    # -- pass 2: source ---------------------------------------------------

    def _scan_source(self, path: Path) -> None:
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                self.skipped_large += 1
                return
        except OSError:
            return
        if self._is_config_file(path):
            return

        text = path.read_text(encoding="utf-8", errors="replace")
        if not text:
            return
        self.files_scanned += 1
        lines = text.splitlines()
        rel = str(path.relative_to(self.root)).replace("\\", "/")
        is_python = path.suffix.lower() == ".py"

        # record "function called from inside a loop" for call-graph amplification.
        # Only lines that contain a call-like expression need the (up to 400-line)
        # enclosing-loop walk. Running it for every source line made a 2 MB file
        # quadratic in line count for no additional signal.
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "//", "*", "/*")):
                continue
            if not CALL_EXPR_RE.search(line):
                continue
            loops = self._python_enclosing(lines, idx) if is_python \
                else self._brace_enclosing(lines, idx)
            if not loops:
                continue
            for m in CALL_EXPR_RE.finditer(line):
                name = m.group(1)
                if name in {"if", "for", "while", "return", "print", "len", "range", "str",
                            "int", "float", "dict", "list", "set", "tuple", "super", "isinstance",
                            "Exception", "ValueError", "TypeError", "KeyError"}:
                    continue
                bucket = self.loop_calls.setdefault(name, [])
                if len(bucket) < 40:
                    bucket.append({"file": rel, "line": idx + 1, "depth": len(loops)})

        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "//", "*", "/*")):
                continue

            # config reads anywhere in the file
            for regex in ENV_READ_RES:
                for m in regex.finditer(line):
                    token = m.group(1)
                    norm = _norm_key(token)
                    if norm:
                        self.config_usages.setdefault(norm, []).append(
                            {"file": rel, "line": idx + 1, "token": token})

            for pattern, kind in self.patterns:
                if not pattern.search(line):
                    continue
                url_hints = URL_RE.findall(line)
                hosts = sorted({_split_url(u)[0] for u in url_hints if _split_url(u)[0]})
                loops = (self._python_enclosing(lines, idx) if is_python
                         else self._brace_enclosing(lines, idx))
                self.findings.append({
                    "id": "",
                    "file": rel,
                    "line": idx + 1,
                    "kind": kind,
                    "evidence": _redact_text(stripped)[:200],
                    "url_hints": [_redact_url_preview(u) for u in url_hints[:4]],
                    "hosts": hosts,
                    "enclosing_loops": loops,
                    "enclosing_function": self._python_function(lines, idx) if is_python else "",
                    "in_loop": bool(loops),
                    "retry_hint": bool(RETRY_HINT_RE.search(line))
                                  or any(RETRY_HINT_RE.search(l) for l in lines[max(0, idx - 3):idx]),
                    "config_keys": [],
                    "called_in_loop": [],
                    "risk": "LOW",
                    "risk_reasons": [],
                    "window": [max(1, idx + 1 - 40), min(len(lines), idx + 1 + 40)],
                    "found_by": ["regex"],
                })
                break

            m = FANOUT_HINT_RE.search(line)
            if m:
                self.fanout.append({
                    "file": rel,
                    "line": idx + 1,
                    "signal": m.group(0)[:60],
                    "evidence": _redact_text(stripped)[:160],
                })

        for i, f in enumerate(self.findings):
            if not f["id"]:
                f["id"] = f"API-{i + 1:04d}"

    # -- pass 2b: syntax tree (Python `ast`, TS/JS structural) ------------

    def _scan_structural(self) -> None:
        """Merge the syntax-tree passes into the regex inventory.

        A hit on the same line as a regex finding enriches it (real loop nesting, the
        enclosing function, precise env provenance). A hit the regex never saw
        becomes its own finding, marked `found_by: ["ast"]` (Python) or `["js"]`
        (TypeScript/JavaScript), so the report can say which method found it.
        """
        by_line = {(f["file"], f["line"]): f for f in self.findings}
        for path in self._iter_files():
            suffix = path.suffix.lower()
            if suffix == ".py":
                scanner, marker = self.ast, "ast"
            elif suffix in JS_EXT:
                scanner, marker = self.js, "js"
            else:
                continue
            try:
                if path.stat().st_size > MAX_SCAN_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not text.strip():
                continue
            rel = str(path.relative_to(self.root)).replace("\\", "/")
            payload = text.splitlines() if marker == "ast" else text
            for hit in scanner.scan(rel, payload):
                existing = by_line.get((hit["file"], hit["line"]))
                if existing is None:
                    hit["found_by"] = [marker]
                    self.findings.append(hit)
                    if marker == "js":
                        self.js_only_sites += 1
                    else:
                        self.ast_only_sites += 1
                    continue
                if marker == "js":
                    self.js_confirmed += 1
                else:
                    self.confirmed_by_both += 1
                # One merge per regex row: a second call site on the same line gets
                # its own finding instead of being folded into the first.
                by_line.pop((hit["file"], hit["line"]), None)
                if marker not in existing["found_by"]:
                    existing["found_by"].append(marker)
                if hit["in_loop"]:
                    existing["in_loop"] = True
                    existing["enclosing_loops"] = hit["enclosing_loops"]
                if hit["enclosing_function"]:
                    existing["enclosing_function"] = hit["enclosing_function"]
                if hit["retry_hint"]:
                    existing["retry_hint"] = True
                if hit["url_hints"] and not existing.get("url_hints"):
                    existing["url_hints"] = hit["url_hints"]
                if hit["hosts"]:
                    existing["hosts"] = sorted(set(existing.get("hosts") or []) | set(hit["hosts"]))
                if hit["config_keys"]:
                    existing["config_keys"] = sorted(
                        set(existing.get("config_keys") or []) | set(hit["config_keys"]))
                if hit["called_in_loop"] and not existing.get("called_in_loop"):
                    existing["called_in_loop"] = hit["called_in_loop"]

    # -- pass 3: linking + scoring ---------------------------------------

    def _link_config_to_calls(self) -> None:
        for norm, entry in self.config_entries.items():
            entry["used_in"] = self.config_usages.get(norm, [])[:20]
        for norm, cred in self.credentials.items():
            cred["used_in"] = self.config_usages.get(norm, [])[:20]

        for finding in self.findings:
            lo, hi = finding["window"]
            endpoint_keys: List[str] = []
            credential_keys: List[str] = []
            for norm, entry in self.config_entries.items():
                for use in self.config_usages.get(norm, []):
                    if use["file"] == finding["file"] and lo <= use["line"] <= hi:
                        target = credential_keys if entry.get("secret") else endpoint_keys
                        target.append(entry["key"])
                        break
            # a config-declared host that matches a literal host in the same file
            for entry in self.config_entries.values():
                if entry["host"] and entry["host"] in finding["hosts"]:
                    endpoint_keys.append(entry["key"])
            # union, never replace: the AST pass may already have attributed a key that
            # the ±40-line window heuristic cannot see.
            merged = set(finding.get("config_keys") or [])
            merged.update(endpoint_keys)
            merged.update(credential_keys)
            finding["config_keys"] = sorted(merged)

    def _classify(self) -> None:
        per_file_fanout: Dict[str, int] = {}
        for signal in self.fanout:
            per_file_fanout[signal["file"]] = per_file_fanout.get(signal["file"], 0) + 1

        for finding in self.findings:
            loops = len(finding["enclosing_loops"])
            retry = bool(finding["retry_hint"])
            fanout = per_file_fanout.get(finding["file"], 0)
            reasons: List[str] = []

            if loops >= 2:
                reasons.append(f"{loops} nested loops")
            elif loops == 1:
                reasons.append("inside a loop")
            if retry:
                reasons.append("retry wrapper present")
            if fanout >= 3:
                reasons.append(f"{fanout} fan-out signals in this file")
            if finding["config_keys"]:
                reasons.append("host from config: " + ", ".join(finding["config_keys"][:3]))

            if loops >= 2 or (loops >= 1 and retry):
                level = "CRITICAL"
            elif loops == 1 or retry:
                level = "HIGH"
            elif fanout >= 3:
                level = "MEDIUM"
            else:
                level = "LOW"

            finding["risk"] = level
            finding["risk_reasons"] = reasons

    def _attach_callgraph(self) -> None:
        """A call site with no loop of its own is still dangerous if its caller loops."""
        for finding in self.findings:
            name = finding.get("enclosing_function") or ""
            if not name:
                continue
            callers = [c for c in self.loop_calls.get(name, [])
                       if not (c["file"] == finding["file"] and c["line"] == finding["line"])]
            if not callers:
                continue
            finding["called_in_loop"] = callers[:5]
            deepest = max(int(c.get("depth", 1)) for c in callers)
            finding["risk_reasons"].append(
                f"{name}() called from loop depth {deepest} at "
                f"{callers[0]['file']}:{callers[0]['line']}")
            finding["risk"] = "CRITICAL" if deepest >= 2 else (
                "CRITICAL" if finding["risk"] == "CRITICAL" else "HIGH")

    # -- line helpers -----------------------------------------------------

    @staticmethod
    def _python_enclosing(lines: List[str], idx: int) -> List[Dict[str, Any]]:
        target_indent = len(lines[idx]) - len(lines[idx].lstrip())
        found: List[Dict[str, Any]] = []
        for j in range(idx - 1, max(-1, idx - 400), -1):
            line = lines[j]
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip())
            if indent >= target_indent:
                continue
            if LOOP_PY_RE.match(line):
                found.append({"line": j + 1, "text": _redact_text(line.strip())[:120]})
                target_indent = indent
            elif line.lstrip().startswith(("def ", "class ", "async def ")):
                if found:
                    break
                target_indent = indent
            if len(found) >= 4:
                break
        return found

    @staticmethod
    def _python_function(lines: List[str], idx: int) -> str:
        target_indent = len(lines[idx]) - len(lines[idx].lstrip())
        for j in range(idx - 1, max(-1, idx - 400), -1):
            line = lines[j]
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip())
            if indent >= target_indent:
                continue
            stripped = line.lstrip()
            if stripped.startswith(("def ", "async def ")):
                m = re.match(r"(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", stripped)
                return m.group(1) if m else ""
            target_indent = indent
        return ""

    @staticmethod
    def _brace_enclosing(lines: List[str], idx: int) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        depth = 0
        for j in range(idx - 1, max(-1, idx - 400), -1):
            line = lines[j]
            depth += line.count("}") - line.count("{")
            if depth < 0:
                depth = 0
                if re.search(r"\b(for|while|forEach|\.map\(|\.each\()\b", line):
                    found.append({"line": j + 1, "text": _redact_text(line.strip())[:120]})
                    if len(found) >= 4:
                        break
        return found


# ---------------------------------------------------------------------------
# Estimates
# ---------------------------------------------------------------------------

def compute_estimate(plan: Dict[str, Any], catalog: PricingCatalog) -> Dict[str, Any]:
    dims = plan.get("dimensions")
    if dims is None:
        dims = []
    if not isinstance(dims, list):
        die("plan.dimensions must be a list", EXIT_USAGE)
    units = 1.0
    chain: List[Dict[str, Any]] = []
    for d in dims:
        if not isinstance(d, dict):
            die("every plan.dimensions entry must be an object", EXIT_USAGE)
        raw = d.get("count", 1)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            die(f"dimension {d.get('name')!r} has non-numeric count {raw!r}", EXIT_USAGE)
        if not math.isfinite(value):
            die(f"dimension {d.get('name')!r} has a non-finite count {raw!r}", EXIT_USAGE)
        if value < 0:
            die(f"dimension {d.get('name')!r} has negative count", EXIT_USAGE)
        units *= value
        if not math.isfinite(units):
            die("plan dimensions overflow: the call count is not finite", EXIT_USAGE)
        chain.append({"name": d.get("name", "dimension"), "count": value,
                      "source": d.get("source", "")})

    if "units" in plan and not dims:
        try:
            units = float(plan["units"])
        except (TypeError, ValueError):
            die(f"plan.units is not a number: {plan['units']!r}", EXIT_USAGE)
        if not math.isfinite(units):
            die(f"plan.units is not finite: {plan['units']!r}", EXIT_USAGE)
        if units < 0:
            die("plan.units is negative", EXIT_USAGE)
        chain.append({"name": "units", "count": units, "source": plan.get("units_source", "plan.units")})

    endpoints = plan.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        die("plan.endpoints must be a non-empty list", EXIT_USAGE)

    endpoints_out: List[Dict[str, Any]] = []
    total_calls = 0.0
    total_usd = 0.0
    unpriced: List[Dict[str, str]] = []

    for e in endpoints:
        if not isinstance(e, dict):
            die("every plan.endpoints entry must be an object", EXIT_USAGE)
        provider = e.get("provider", "unknown")
        endpoint = e.get("endpoint", "unknown")
        raw_per_unit = e.get("calls_per_unit", 1)
        if raw_per_unit is None:          # omitted means "one call per unit"
            raw_per_unit = 1
        try:
            per_unit = float(raw_per_unit)
        except (TypeError, ValueError):
            die(f"endpoint {provider}::{endpoint} has a non-numeric calls_per_unit "
                f"({e.get('calls_per_unit')!r})", EXIT_USAGE)
        if not math.isfinite(per_unit):
            die(f"endpoint {provider}::{endpoint} has a non-finite calls_per_unit", EXIT_USAGE)
        if per_unit < 0:
            die(f"endpoint {provider}::{endpoint} has a negative calls_per_unit", EXIT_USAGE)
        calls = units * per_unit
        if not math.isfinite(calls):
            die(f"endpoint {provider}::{endpoint} call count overflows", EXIT_USAGE)
        price = e.get("usd_per_call")
        source = "plan"
        if price is None:
            price = catalog.usd_per_call(provider, endpoint)
            entry = catalog.resolve(provider, endpoint)
            source = (entry or {}).get("source", "unpriced")
        if price is None:
            unpriced.append({"provider": provider, "endpoint": endpoint})
            usd = None
        else:
            try:
                price = float(price)
            except (TypeError, ValueError):
                die(f"endpoint {provider}::{endpoint} has a non-numeric usd_per_call "
                    f"({price!r})", EXIT_USAGE)
            if not math.isfinite(price):
                die(f"endpoint {provider}::{endpoint} has a non-finite usd_per_call", EXIT_USAGE)
            if price < 0:
                die(f"endpoint {provider}::{endpoint} has a negative usd_per_call", EXIT_USAGE)
            usd = calls * price
            if not math.isfinite(usd):
                die(f"endpoint {provider}::{endpoint} cost overflows", EXIT_USAGE)

        total_calls += calls
        if usd is not None:
            total_usd += usd
        if not math.isfinite(total_calls) or not math.isfinite(total_usd):
            die("estimate overflow: totals are not finite; reduce the plan counts", EXIT_USAGE)

        endpoints_out.append({
            "provider": provider,
            "endpoint": endpoint,
            "calls_per_unit": per_unit,
            "calls": calls,
            "usd_per_call": price,
            "usd_per_call_source": source,
            "usd": usd,
            "currency": catalog.currency,
        })

    bands_cfg = plan.get("bands") or {}
    if not isinstance(bands_cfg, dict):
        bands_cfg = {}
    try:
        low_factor = float(bands_cfg.get("low", 0.8))
        high_factor = float(bands_cfg.get("high", 1.5))
        contingency_pct = float(plan.get("contingency_pct", 20.0))
    except (TypeError, ValueError):
        die("plan.bands and plan.contingency_pct must be numbers", EXIT_USAGE)
    if not all(math.isfinite(x) for x in (low_factor, high_factor, contingency_pct)):
        die("plan.bands and plan.contingency_pct must be finite numbers", EXIT_USAGE)
    if low_factor < 0 or high_factor < 0 or contingency_pct < 0:
        die("plan.bands and plan.contingency_pct cannot be negative", EXIT_USAGE)
    high_with_contingency = total_usd * (1.0 + contingency_pct / 100.0)
    effective_high = max(total_usd * high_factor, high_with_contingency)
    if not math.isfinite(effective_high):
        die("estimate bands overflow; reduce the plan counts or contingency", EXIT_USAGE)

    return {
        "version": SCHEMA_VERSION,
        "computed_at": now_iso(),
        "currency": catalog.currency,
        "units": units,
        "chain": chain,
        "endpoints": endpoints_out,
        "calls_total": total_calls,
        "usd_expected": total_usd,
        "usd_low": total_usd * low_factor,
        "usd_high": effective_high,
        "contingency_pct": contingency_pct,
        "unpriced": unpriced,
        "priced_endpoints": sum(1 for e in endpoints_out if e["usd"] is not None),
        "total_endpoints": len(endpoints_out),
        "catalog_hash": catalog.catalog_hash(),
        "priced": not unpriced,
    }


def render_estimate(plan: Dict[str, Any], est: Dict[str, Any],
                    count_only: bool = False) -> None:
    print()
    rule(f"ESTIMATE  {plan.get('name') or plan.get('entrypoint') or 'unnamed plan'}")
    if plan.get("entrypoint"):
        print(f"entrypoint : {plan['entrypoint']}")
    if plan.get("notes"):
        print(f"notes      : {plan['notes']}")

    print()
    print("Multiplier chain (calls scale with the product of every dimension):")
    rows = [[c["name"], count(c["count"]), c["source"] or "-"] for c in est["chain"]]
    table(["dimension", "count", "where it comes from"], rows, ["l", "r", "l"])
    print(f"{'units':<34}{count(est['units']):>12}   <- product of the chain")

    print()
    print("Endpoints:")
    rows = []
    for e in est["endpoints"]:
        price = "-" if e["usd_per_call"] is None else f"{money(e['usd_per_call'])}/call"
        if e["usd"] is None:
            usd = "-" if count_only else "UNPRICED"
        else:
            usd = money(e["usd"])
        rows.append([
            f"{e['provider']}/{e['endpoint']}",
            f"x{e['calls_per_unit']:g}",
            price,
            count(e["calls"]),
            usd,
            e["usd_per_call_source"],
        ])
    table(["provider/endpoint", "calls/unit", "unit price", "calls", "cost", "price source"],
          rows, ["l", "r", "r", "r", "r", "l"])

    print()
    rule()
    total = f"{count(est['calls_total'])} calls"
    if count_only:
        print(f"{'TOTAL':<34}{total:>12}   cost not tracked (count-only)")
        print("mode: COUNT-ONLY -- no unit price is known, so calls are counted and capped;")
        print("      cost is not measured, and must never be shown as $0.00.")
    else:
        print(f"{'TOTAL':<34}{total:>12}  {money(est['usd_expected'])}")
        print(f"bands: low {money(est['usd_low'])} | expected {money(est['usd_expected'])} | "
              f"high {money(est['usd_high'])} (contingency {est['contingency_pct']:g}%)")

    if est["unpriced"]:
        print()
        if count_only:
            print("Endpoints with no unit price (counted, not priced):")
        else:
            print("UNPRICED ENDPOINTS -- a cost-mode run cannot be approved until a unit "
                  "price is supplied:")
        for u in est["unpriced"]:
            print(f"  - {u['provider']}::{u['endpoint']}")
        print()
        print("If the user can supply the real unit price, record it and re-estimate:")
        for u in est["unpriced"]:
            print(f'  {self_cmd("price", "--set")} '
                  f'{u["provider"]}::{u["endpoint"]}=<USD_PER_CALL> --source "user-provided"')
        if not count_only:
            print()
            print("If the user cannot supply a price, run in count-only mode instead:")
            print("  " + self_cmd("estimate", "--plan", "<plan>.json", "--count-only"))
            print("  then ask the user for the maximum number of calls this run may make, and:")
            print("  " + self_cmd("confirm", "--plan", "<plan>.json", "--count-only",
                                    "--budget-calls", "<N from the user>"))
    print()


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------

def build_approval(paths: Paths, plan_path: Path, plan: Dict[str, Any],
                   est: Dict[str, Any], approved_by: str, method: str,
                   budget_usd: Optional[float], budget_calls: Optional[float],
                   ttl_days: float, pricing_mode: str = MODE_COST) -> Dict[str, Any]:
    run_id = new_run_id(paths)
    count_only = pricing_mode == MODE_COUNT_ONLY
    if count_only:
        max_usd = None
        max_calls = float(budget_calls) if budget_calls is not None else None
    else:
        max_usd = float(budget_usd) if budget_usd is not None else est["usd_high"]
        # Floor at 1: a plan that rounds to zero calls must not produce a ceiling that
        # blocks the very first request.
        max_calls = (float(budget_calls) if budget_calls is not None
                     else max(1.0, est["calls_total"] * 1.1))
    return {
        "version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": now_iso(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=ttl_days))
                      .isoformat(timespec="seconds").replace("+00:00", "Z"),
        "approved_by": approved_by,
        "confirmation_method": method,
        "pricing_mode": pricing_mode,
        "plan_path": str(plan_path),
        "plan_sha256": sha256_obj(plan),
        "prices_sha256": est["catalog_hash"],
        "scope": {
            "units": est["units"],
            "calls": est["calls_total"],
            "usd_low": None if count_only else est["usd_low"],
            "usd_expected": None if count_only else est["usd_expected"],
            "usd_high": None if count_only else est["usd_high"],
            "currency": est["currency"],
            "unpriced_endpoints": list(est["unpriced"]) if count_only else [],
            "endpoints": [
                {"provider": e["provider"], "endpoint": e["endpoint"], "calls": e["calls"]}
                for e in est["endpoints"]
            ],
        },
        "budget": {
            "max_calls": max_calls,
            "max_usd": max_usd,
            "on_breach": "raise",
        },
        "nonce": secrets.token_hex(8),
        "guardrail_version": VERSION,
    }


def verify_approval(path: Path, plan: Optional[Dict[str, Any]],
                    catalog: Optional[PricingCatalog]) -> List[str]:
    problems: List[str] = []
    approval = read_json(path)
    if not isinstance(approval, dict) or not approval:
        return [f"approval file not found or unreadable: {path}"]

    run_id = approval.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        problems.append("approval has no run_id")

    if plan is None or not isinstance(plan, dict):
        problems.append("approval has no readable plan -- re-run estimate + confirm")
    elif approval.get("plan_sha256") != sha256_obj(plan):
        problems.append("plan changed after approval (plan_sha256 mismatch) -- re-run estimate + confirm")

    mode = approval.get("pricing_mode", MODE_COST)
    if mode not in (MODE_COST, MODE_COUNT_ONLY):
        problems.append(f"approval has an unknown pricing_mode: {mode!r}")

    budget = approval.get("budget")
    if not isinstance(budget, dict):
        problems.append("approval has no budget object")
    else:
        # A budget is a machine-checked contract, not prose. A value such as
        # "nan", "", true or -1 must never be accepted as a ceiling and then
        # silently disappear in the runtime's float parsing (which would leave
        # the run unbounded).
        for field_name in ("max_usd", "max_calls"):
            raw_ceiling = budget.get(field_name)
            if raw_ceiling is None:
                continue
            if isinstance(raw_ceiling, bool):
                problems.append(f"approval budget.{field_name} must be a finite non-negative number")
                continue
            try:
                ceiling = float(raw_ceiling)
            except (TypeError, ValueError):
                problems.append(f"approval budget.{field_name} must be a finite non-negative number")
                continue
            if not math.isfinite(ceiling) or ceiling < 0:
                problems.append(f"approval budget.{field_name} must be a finite non-negative number")
        if budget.get("max_usd") is None and budget.get("max_calls") is None:
            problems.append("approval has no ceiling (max_usd and max_calls are both empty)")
        on_breach = budget.get("on_breach", "raise")
        if on_breach not in ("raise", "exit"):
            problems.append("approval budget.on_breach must be 'raise' or 'exit'")

    expires_raw = approval.get("expires_at")
    expires = parse_iso(expires_raw)
    if expires is None:
        problems.append("approval has no valid expires_at timestamp")
    elif expires < datetime.now(timezone.utc):
        problems.append(f"approval expired at {expires_raw}")

    if catalog is not None and approval.get("prices_sha256") != catalog.catalog_hash():
        problems.append("price catalog changed after approval (prices_sha256 mismatch) -- re-confirm")

    if not approval.get("approved_by"):
        problems.append("approval has no approved_by field")

    return problems


# ---------------------------------------------------------------------------
# Telemetry reading (shared with the dashboard)
# ---------------------------------------------------------------------------

def recost_local_dir(root: Optional[Path] = None) -> Path:
    env = os.environ.get("RECOST_LOCAL_DIR")
    if env:
        return Path(env)
    return Path.home() / ".recost" / "local-telemetry"


def iter_windows(local_dir: Path, project_id: Optional[str] = None) -> Iterable[Dict[str, Any]]:
    if not local_dir.is_dir():
        return
    pattern = f"{project_id}.jsonl" if project_id else "*.jsonl"
    try:
        files = sorted(local_dir.glob(pattern))
    except (OSError, ValueError):
        return
    for path in files:
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        window = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(window, dict):
                        yield window
        except OSError:
            continue


def run_id_from_window(window: Dict[str, Any]) -> Optional[str]:
    env = str(window.get("environment", ""))
    if env.startswith("run:"):
        return env[4:]
    return None


def _iso_epoch(value: Any) -> Optional[float]:
    """ISO-8601 to epoch seconds, or None. Used to keep a run's windows separate."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def aggregate(windows: Iterable[Dict[str, Any]], run_id: Optional[str] = None,
              catalog: Optional["PricingCatalog"] = None,
              since: Optional[str] = None) -> Dict[str, Any]:
    """Fold recost WindowSummary frames into totals.

    When a price catalog is supplied, cost is recomputed as ``calls * catalog_price``
    so the dashboard agrees with the number the user approved. recost's own
    ``estimatedCostCents`` is used only for endpoints the catalog cannot price.
    """
    by_endpoint: Dict[str, Dict[str, Any]] = {}
    timeline: List[Dict[str, Any]] = []
    first: Optional[str] = None
    last: Optional[str] = None
    calls = 0
    usd = 0.0
    errors = 0
    since_ts = _iso_epoch(since) if since else None

    for w in windows:
        if run_id and run_id_from_window(w) != run_id:
            continue
        if since_ts is not None:
            w_ts = _iso_epoch(w.get("windowStart"))
            if w_ts is not None and w_ts < since_ts - 1.0:
                continue  # a window that closed before this execution started
        w_calls = 0
        w_usd = 0.0
        for m in w.get("metrics", []) or []:
            if not isinstance(m, dict):
                continue
            # recost writes this file, but a half-flushed line or a hand-edited NDJSON
            # must not take down the report right after a paid run.
            c = max(0, int(_num(m.get("requestCount"))))
            errors_n = max(0, int(_num(m.get("errorCount"))))
            latency = max(0.0, _num(m.get("totalLatencyMs")))
            p95 = max(0.0, _num(m.get("p95LatencyMs")))
            key = f"{m.get('provider')}/{m.get('endpoint')}"
            bucket = by_endpoint.setdefault(key, {
                "provider": m.get("provider"),
                "endpoint": m.get("endpoint"),
                "calls": 0,
                "errors": 0,
                "usd": 0.0,
                "latency_total": 0.0,
                "p95_max": 0.0,
                "usd_source": "recost:estimatedCostCents",
            })
            catalog_price = None
            if catalog is not None:
                catalog_price = catalog.usd_per_call(str(m.get("provider")), str(m.get("endpoint")))
            if catalog_price is not None:
                cost = c * catalog_price
                bucket["usd_source"] = "pricing.json"
            else:
                cost = max(0.0, _num(m.get("estimatedCostCents")) / 100.0)
            bucket["calls"] += c
            bucket["errors"] += errors_n
            bucket["usd"] += cost
            bucket["latency_total"] += latency
            bucket["p95_max"] = max(bucket["p95_max"], p95)
            w_calls += c
            w_usd += cost

        calls += w_calls
        usd += w_usd
        ws = w.get("windowStart") if isinstance(w.get("windowStart"), str) else None
        we = w.get("windowEnd") if isinstance(w.get("windowEnd"), str) else None
        first = ws if first is None or (ws and ws < first) else first
        last = we if last is None or (we and we > last) else last
        timeline.append({"window_start": ws, "window_end": we, "calls": w_calls, "usd": w_usd,
                         "run_id": run_id_from_window(w)})

    errors = sum(b["errors"] for b in by_endpoint.values())
    for b in by_endpoint.values():
        b["avg_latency"] = (b["latency_total"] / b["calls"]) if b["calls"] else 0.0
        b.pop("latency_total", None)

    return {
        "calls": calls,
        "errors": errors,
        "usd": usd,
        "started_at": first,
        "ended_at": last,
        "by_endpoint": sorted(by_endpoint.values(), key=lambda x: (-x["usd"], -x["calls"])),
        "timeline": timeline,
    }


# ---------------------------------------------------------------------------
# Daily allowances (shared with the dashboard)
# ---------------------------------------------------------------------------

def daily_journal_path(paths: Paths, day: Optional[str] = None) -> Path:
    stamp = str(day or datetime.now().date().isoformat())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
        die("--date must be a calendar date in YYYY-MM-DD form", EXIT_USAGE)
    return paths.state / "ledger" / f"daily-{stamp}.jsonl"


def read_daily_usage(paths: Paths, day: Optional[str] = None) -> Dict[str, Any]:
    """Replay today's ledger journal into per-endpoint counters."""
    path = daily_journal_path(paths, day)
    calls: Dict[str, int] = {}
    usd: Dict[str, float] = {}
    total_calls = 0
    total_usd = 0.0
    runs: Dict[str, int] = {}

    if path.exists():
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    key = str(row.get("k", "unknown/unknown"))
                    try:
                        cost = float(row.get("u", 0.0) or 0.0)
                    except (TypeError, ValueError):
                        cost = 0.0
                    if not math.isfinite(cost) or cost < 0:
                        # The ledger is append-only and trusted at runtime, but a
                        # corrupted/edited negative row must not refund the day.
                        cost = 0.0
                    calls[key] = calls.get(key, 0) + 1
                    usd[key] = usd.get(key, 0.0) + cost
                    total_calls += 1
                    total_usd += cost
                    run_id = str(row.get("r", ""))
                    if run_id:
                        runs[run_id] = runs.get(run_id, 0) + 1
        except OSError:
            pass

    return {
        "day": day or datetime.now().date().isoformat(),
        "journal": str(path),
        "exists": path.exists(),
        "calls": calls,
        "usd": usd,
        "total_calls": total_calls,
        "total_usd": total_usd,
        "runs": runs,
    }


def daily_config(paths: Paths) -> Dict[str, Any]:
    cfg = read_json(paths.config, {}) or {}
    raw = cfg.get("daily_limits") or {}
    if not isinstance(raw, dict):
        raw = {}
    default = raw.get("default") if isinstance(raw.get("default"), dict) else {}
    global_rule = raw.get("global") if isinstance(raw.get("global"), dict) else {}
    per_raw = raw.get("per_endpoint")
    per = {str(k): v for k, v in per_raw.items() if isinstance(v, dict)} \
        if isinstance(per_raw, dict) else {}
    return {
        "enabled": _config_enabled(raw.get("enabled"), True),
        "default": default,
        "per_endpoint": per,
        "global": global_rule,
    }


def daily_rule_for(limits: Dict[str, Any], key: str) -> Dict[str, Any]:
    per = limits.get("per_endpoint") or {}
    if key in per:
        return per[key] or {}
    return limits.get("default") or {}


def _daily_cap_error(rule: Any) -> Optional[str]:
    """Return why a daily rule cannot be enforced, or None when it is usable.

    The runtimes reject these values; `check` must report the same typo instead of
    counting the rule and claiming a daily cap exists.
    """
    if not isinstance(rule, dict):
        return None
    for field_name in ("max_calls", "max_usd"):
        raw = rule.get(field_name)
        if raw is None:
            continue
        if isinstance(raw, str) and not raw.strip():
            continue
        if isinstance(raw, bool):
            return f"{field_name} must be a finite non-negative number"
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return f"{field_name} must be a finite non-negative number"
        if not math.isfinite(value) or value < 0:
            return f"{field_name} must be a finite non-negative number"
    return None


def _config_enabled(value: Any, default: bool = True) -> bool:
    """Read a boolean flag from hand-edited config.

    JSON booleans are preferred, but users (and older docs) often write
    ``"false"``/``"off"``/``0``. Treat those as false consistently in the CLI,
    dashboard and both runtimes instead of silently keeping the brake off.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off", "disabled"}
    return default


def _num_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _cap_label(rule_doc: Dict[str, Any]) -> str:
    """'2000 calls / $240.00', with a readable fallback when a side is unset."""
    max_calls = _num_or_none(rule_doc.get("max_calls"))
    max_usd = _num_or_none(rule_doc.get("max_usd"))
    calls_part = f"{count(max_calls)} calls" if max_calls is not None else "no call cap"
    usd_part = money(max_usd) if max_usd is not None else "no $ cap"
    return f"{calls_part} / {usd_part}"


def daily_headroom_warnings(paths: Paths, est: Dict[str, Any]) -> List[str]:
    """Flag endpoints whose estimate would exhaust today's allowance."""
    limits = daily_config(paths)
    if not limits["enabled"]:
        return []
    usage = read_daily_usage(paths)
    warnings: List[str] = []

    for e in est.get("endpoints", []):
        key = f"{e['provider']}::{e['endpoint']}"
        rule_doc = daily_rule_for(limits, key)
        max_calls = _num_or_none(rule_doc.get("max_calls"))
        max_usd = _num_or_none(rule_doc.get("max_usd"))
        expected_calls = float(e.get("calls") or 0.0)
        expected_usd = float(e.get("usd") or 0.0)

        if max_calls is not None:
            left = max(0.0, max_calls - usage["calls"].get(key, 0))
            if expected_calls > left:
                warnings.append(
                    f"{key}: today's allowance has {count(left)} of {count(max_calls)} calls left, "
                    f"this run expects {count(expected_calls)} -> it will be stopped early")
        if max_usd is not None:
            left_usd = max(0.0, max_usd - usage["usd"].get(key, 0.0))
            if expected_usd > left_usd:
                warnings.append(
                    f"{key}: today's allowance has {money(left_usd)} of {money(max_usd)} left, "
                    f"this run expects {money(expected_usd)} -> it will be stopped early")

    g = limits.get("global") or {}
    g_calls = _num_or_none(g.get("max_calls"))
    g_usd = _num_or_none(g.get("max_usd"))
    if g_calls is not None:
        left = max(0.0, g_calls - usage["total_calls"])
        if est["calls_total"] > left:
            warnings.append(
                f"all endpoints: {count(left)} of {count(g_calls)} calls left today, "
                f"this run expects {count(est['calls_total'])} -> it will be stopped early")
    if g_usd is not None:
        left_usd = max(0.0, g_usd - usage["total_usd"])
        if est["usd_expected"] > left_usd:
            warnings.append(
                f"all endpoints: {money(left_usd)} of {money(g_usd)} left today, "
                f"this run expects {money(est['usd_expected'])} -> it will be stopped early")

    return warnings


def cmd_limits(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    cfg = read_json(paths.config, {}) or {}
    raw = cfg.setdefault("daily_limits", {})
    if not isinstance(raw, dict):
        raw = {}
        cfg["daily_limits"] = raw
    for section, fallback in (("default", {"max_calls": None, "max_usd": None}),
                              ("per_endpoint", {}),
                              ("global", {"max_calls": None, "max_usd": None})):
        if not isinstance(raw.get(section), dict):
            raw[section] = dict(fallback) if isinstance(fallback, dict) else fallback

    changed = False

    if args.enable:
        raw["enabled"] = True
        changed = True
    if args.disable:
        raw["enabled"] = False
        changed = True

    if args.default_calls is not None:
        raw["default"]["max_calls"] = _float_arg(args.default_calls, "--default-calls")
        changed = True
    if args.default_usd is not None:
        raw["default"]["max_usd"] = _float_arg(args.default_usd, "--default-usd")
        changed = True
    if args.global_calls is not None:
        raw["global"]["max_calls"] = _float_arg(args.global_calls, "--global-calls")
        changed = True
    if args.global_usd is not None:
        raw["global"]["max_usd"] = _float_arg(args.global_usd, "--global-usd")
        changed = True

    for spec in (args.set or []):
        if "=" not in spec:
            die("--set expects 'provider::endpoint=MAX_CALLS'", EXIT_USAGE)
        key, value = spec.split("=", 1)
        limit = _float_arg(value, "--set")
        entry = raw["per_endpoint"].get(key)
        if not isinstance(entry, dict):
            entry = {"max_calls": None, "max_usd": None}
            raw["per_endpoint"][key] = entry
        entry["max_calls"] = limit
        changed = True
        info(f"daily cap for {key}: {count(limit)} calls/day")

    for spec in (args.set_usd or []):
        if "=" not in spec:
            die("--set-usd expects 'provider::endpoint=USD'", EXIT_USAGE)
        key, value = spec.split("=", 1)
        limit = _float_arg(value, "--set-usd")
        entry = raw["per_endpoint"].get(key)
        if not isinstance(entry, dict):
            entry = {"max_calls": None, "max_usd": None}
            raw["per_endpoint"][key] = entry
        entry["max_usd"] = limit
        changed = True
        info(f"daily cap for {key}: {money(limit)}/day")

    for spec in (args.clear or []):
        if raw["per_endpoint"].pop(spec, None) is not None:
            changed = True
            info(f"cleared daily cap for {spec}")

    if changed:
        write_json(paths.config, cfg)
        info(f"updated {paths.config.relative_to(paths.root)}")

    limits = daily_config(paths)
    usage = read_daily_usage(paths)

    print()
    rule("DAILY ALLOWANCES")
    print(f"enabled : {limits['enabled']}   (local midnight reset)")
    print(f"journal : {usage['journal']}")
    d = limits["default"]
    g = limits["global"]
    print(f"default : {_cap_label(d)}   (per endpoint)")
    print(f"global  : {_cap_label(g)}   (all endpoints combined)")

    if limits["per_endpoint"]:
        print()
        rows = []
        for key, rule_doc in sorted(limits["per_endpoint"].items()):
            rows.append([key, count(_num_or_none(rule_doc.get("max_calls"))),
                         money(_num_or_none(rule_doc.get("max_usd"))),
                         count(usage["calls"].get(key, 0)),
                         money(usage["usd"].get(key, 0.0))])
        table(["endpoint", "cap calls", "cap $", "used today", "spent today"], rows,
              ["l", "r", "r", "r", "r"])
    else:
        print()
        print("No per-endpoint caps yet. Examples:")
        print('  ' + self_cmd("limits", "--set", '"vendor::order_detail=2000"'))
        print('  ' + self_cmd("limits", "--set-usd", '"vendor::order_detail=240"'))
        print('  ' + self_cmd("limits", "--default-calls", "5000", "--global-usd", "250"))
    print()
    return EXIT_OK


def cmd_daily(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    limits = daily_config(paths)
    usage = read_daily_usage(paths, args.date)
    keys = sorted(set(usage["calls"]) | set(limits["per_endpoint"]))

    print()
    rule(f"TODAY  {usage['day']}")
    if not limits["enabled"]:
        print("daily allowances are DISABLED in config.json (enabled: false)")
    if not usage["exists"]:
        print("no calls recorded today yet")

    rows = []
    for key in keys:
        rule_doc = daily_rule_for(limits, key)
        max_calls = _num_or_none(rule_doc.get("max_calls"))
        max_usd = _num_or_none(rule_doc.get("max_usd"))
        used = usage["calls"].get(key, 0)
        spent = usage["usd"].get(key, 0.0)
        left_calls = "" if max_calls is None else count(max(0.0, max_calls - used))
        left_usd = "" if max_usd is None else money(max(0.0, max_usd - spent))
        state = ""
        if max_calls is not None and used >= max_calls:
            state = "EXHAUSTED"
        elif max_usd is not None and spent >= max_usd:
            state = "EXHAUSTED"
        elif max_calls is not None and used >= 0.8 * max_calls:
            state = "near cap"
        rows.append([key, count(used),
                     count(max_calls) if max_calls is not None else "-",
                     left_calls or "-", money(spent),
                     money(max_usd) if max_usd is not None else "-", left_usd or "-", state])

    if rows:
        table(["endpoint", "calls", "cap", "left", "spent", "cap $", "left $", ""],
              rows, ["l", "r", "r", "r", "r", "r", "r", "l"])

    print()
    print(f"total today: {count(usage['total_calls'])} calls, {money(usage['total_usd'])}"
          + (f"  across {len(usage['runs'])} run(s)" if usage["runs"] else ""))
    print()
    ensure_dashboard(paths, open_browser=not getattr(args, "no_open", False))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": SCHEMA_VERSION,
    "project_id": "",
    "require_approval": True,
    "currency": "USD",
    "logs_dir": DEFAULT_RUNS_DIR,
    "budget": {
        "default_max_usd": 5.0,
        "tolerance_pct": 10,
        "on_breach": "raise",
    },
    "recost": {
        "flush_interval_ms": 1000,
        "enabled": True,
    },
    "daily_limits": {
        "enabled": True,
        "_readme": [
            "Hard caps per endpoint per calendar day (local midnight reset).",
            "default applies to any endpoint without a per_endpoint rule.",
            "global caps every endpoint combined.",
            "Enforced in-process before each request; crossing a cap blocks all further calls.",
        ],
        "default": {"max_calls": None, "max_usd": None},
        "per_endpoint": {},
        "global": {"max_calls": None, "max_usd": None},
    },
    "exclude_hosts": ["localhost", "127.0.0.1"],
    "exclude_patterns": [],
    "entrypoints": [],
    "scan": {
        "_readme": [
            "extra_call_patterns: teach the scanner this repository's own vendor SDK or client shapes.",
            "Each entry is {\"regex\": \"\\\\bmy_vendor\\\\.[a-z_]+\\\\(\", \"kind\": \"my-vendor\"},",
            "applied per line, case-insensitively, exactly like the built-in patterns.",
            "Prefer this over editing scripts/: it survives `skills update` and is reviewable in a diff.",
        ],
        "extra_call_patterns": [],
    },
}


def cmd_init(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    try:
        paths.state.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        die(f"cannot create {paths.state}: {exc}", EXIT_USAGE)
    try:
        paths.plans.mkdir(exist_ok=True)
        paths.approvals.mkdir(exist_ok=True)
        paths.runs_root().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        die(f"cannot create the guardrail state folders under {paths.state}: {exc}", EXIT_USAGE)

    gitkeep = paths.runs_root() / ".gitignore"
    if not gitkeep.exists():
        try:
            gitkeep.write_text("*\n!.gitignore\n", encoding="utf-8")
        except OSError as exc:
            warn(f"cannot write {gitkeep}: {exc}")

    # The Node brake cannot read the installed skill's assets once it is vendored into a
    # project, so keep a copy of the built-in price snapshot in the one state folder.
    snapshot_src = paths.assets / ASSET_PRICES
    snapshot_dst = paths.state / ASSET_PRICES
    if snapshot_src.exists():
        try:
            shutil.copyfile(snapshot_src, snapshot_dst)
        except OSError:
            pass

    if not paths.config.exists():
        cfg = dict(DEFAULT_CONFIG)
        cfg["project_id"] = re.sub(r"[^A-Za-z0-9._-]+", "-", paths.root.name).lower() or "project"
        write_json(paths.config, cfg)
        info(f"created {paths.config.relative_to(paths.root)}")
    else:
        info(f"kept existing {paths.config.relative_to(paths.root)}")

    if not paths.pricing.exists():
        write_json(paths.pricing, {
            "version": SCHEMA_VERSION,
            "currency": "USD",
            "unpriced_policy": "block",
            "overrides": {},
            "custom_rules": [],
            "_readme": [
                "overrides: '<provider>::<endpoint>' -> {\"usd_per_call\": <number>, \"source\": \"user\", \"note\": \"\"}",
                "custom_rules: host/path -> provider+endpoint+price for vendors recost does not know.",
                "Every value here must come from the user or a cited price sheet. Never guess.",
            ],
        })
        info(f"created {paths.pricing.relative_to(paths.root)}")
    else:
        info(f"kept existing {paths.pricing.relative_to(paths.root)}")

    print()
    info("guardrail scaffold ready")
    print(f"  state    : {paths.state}")
    print(f"  runs     : {paths.runs_root()}")
    print()
    print("Next:")
    print("  " + self_cmd("scan"))
    return EXIT_OK


def cmd_scan(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    if not paths.config.exists():
        warn("no .api-guardrail/config.json yet -- run `guardrail.py init` first "
             "(scanning anyway, inventory will be written to the same place)")
    cfg = read_json(paths.config, {}) or {}
    scan_cfg = cfg.get("scan") if isinstance(cfg.get("scan"), dict) else {}
    declared = scan_cfg.get("extra_call_patterns") if isinstance(scan_cfg, dict) else None
    extra = [item for item in declared if isinstance(item, dict)] \
        if isinstance(declared, list) else []
    for regex in (getattr(args, "extra_pattern", None) or []):
        extra.append({"regex": regex, "kind": "custom-cli"})
    scanner = Scanner(paths.root, extra)
    result = scanner.run()
    write_json(paths.inventory, result)

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return EXIT_OK

    sites = result["call_sites"]
    summary = result["summary"]
    hosts = sorted({h for s in sites for h in s["hosts"]})

    print()
    rule("SCAN")
    print(f"files scanned : {result['files_scanned']}")
    print(f"call sites    : {summary['call_sites']}  "
          f"(in a loop: {summary['in_loop']}, near a retry: {summary['with_retry']})")
    print(f"dangerous     : {summary['critical']} CRITICAL, {summary['high']} HIGH")
    print(f"config keys   : {summary['config_keys']} indexed, "
          f"{summary['config_linked']} call sites resolved through them")
    print(f"credentials   : {summary['credentials']} key-like settings found")
    print(f"literal hosts : {', '.join(hosts) if hosts else '(none -- hosts come from config)'}")
    print(f"inventory     : {paths.inventory.relative_to(paths.root)}")
    patterns = result.get("scan_patterns") or {}
    if patterns.get("custom"):
        print(f"custom shapes : {patterns['custom']} extra call pattern(s) from "
              f"config -- {', '.join(patterns.get('custom_kinds') or [])}")
    ast_stats = result.get("scan_ast") or {}
    if ast_stats.get("files_parsed") or ast_stats.get("files_failed") \
            or ast_stats.get("js_files_parsed") or ast_stats.get("js_files_failed"):
        failed = ast_stats.get("files_failed") or 0
        js_failed = ast_stats.get("js_files_failed") or 0
        print(f"syntax tree   : {ast_stats.get('files_parsed', 0)} python file(s) parsed"
              + (f", {failed} unparsable" if failed else "")
              + f", {ast_stats.get('js_files_parsed', 0)} ts/js file(s) parsed"
              + (f", {js_failed} unparsable" if js_failed else ""))
        print(f"                {summary.get('ast_only', 0)} python + "
              f"{summary.get('js_only', 0)} ts/js call site(s) only the tree found; "
              f"{summary.get('confirmed_by_both', 0)} + {summary.get('js_confirmed', 0)} "
              f"confirmed by both")

    # -- credentials: ask the user about each one --------------------------
    credentials = result.get("credentials", [])
    if credentials:
        print()
        rule("CREDENTIALS  (ask the user about each key before running anything)")
        rows = []
        for cred in credentials:
            declared = (f"{cred['defined_in'][0]['file']}:{cred['defined_in'][0]['line']}"
                        if cred.get("defined_in") else "-")
            read_at = ", ".join(f"{u['file']}:{u['line']}" for u in cred.get("used_in", [])[:2]) or "-"
            rows.append([cred["key"], declared, read_at, "test key or production key?"])
        table(["key", "declared at", "read at", "question for the user"], rows,
              ["l", "l", "l", "l"])
        print()
        print("For every PRODUCTION key: warn the user, then recommend all four steps --")
        print("  1. revoke and rotate it (anything local can spend real money)")
        print("  2. keep it out of the repository (.env + .gitignore, or a secret manager)")
        print("  3. use the vendor's sandbox, or a mock API, for development and tests")
        print("  4. if it was ever committed or logged, treat it as leaked: rotate first")
        print("Never print, log, or copy the value itself.")

    # -- configuration -> code reverse map -------------------------------
    config_map = result["config_map"]
    if config_map:
        print()
        rule("CONFIG -> CODE  (where each configured host is actually read)")
        rows = []
        for entry in config_map:
            if not entry.get("defined_in"):
                continue
            defined = f"{entry['defined_in'][0]['file']}:{entry['defined_in'][0]['line']}"
            used = ", ".join(f"{u['file']}:{u['line']}" for u in entry.get("used_in", [])[:3]) or "-"
            host = entry.get("host") or "-"
            preview = entry.get("value_preview", "")
            if entry.get("secret"):
                preview = "***redacted***"
            rows.append([entry["key"], host, preview[:38], defined, used])
        table(["config key", "host", "value", "defined at", "read at"], rows,
              ["l", "l", "l", "l", "l"])
        unresolved = [e["key"] for e in config_map if not e.get("used_in")]
        if unresolved:
            print(f"never read in code: {', '.join(unresolved[:12])}"
                  + (" ..." if len(unresolved) > 12 else ""))

    # -- dangerous code ---------------------------------------------------
    dangerous = result["dangerous"]
    host_by_key = {e["key"]: e.get("host") for e in config_map}

    def _host_or_key(site: Dict[str, Any]) -> str:
        if site["hosts"]:
            return site["hosts"][0]
        keys = site.get("config_keys") or []
        for key in keys:
            if host_by_key.get(key):
                return f"{key} -> {host_by_key[key]}"
        return keys[0] if keys else "-"

    if dangerous:
        print()
        rule("DANGEROUS CODE  (can multiply one logical action into thousands of calls)")
        rows = []
        for s in dangerous[: args.top]:
            rows.append([
                s["risk"],
                s["id"],
                f"{s['file']}:{s['line']}",
                _host_or_key(s),
                "; ".join(s["risk_reasons"])[:56],
            ])
        table(["risk", "id", "location", "host / config", "signal"], rows,
              ["l", "l", "l", "l", "l"])
        if len(dangerous) > args.top:
            print(f"... {len(dangerous) - args.top} more in the inventory file")
        print()
        print("Full reasons (report these to the user):")
        for s in dangerous[: max(5, args.top)]:
            print(f"  [{s['risk']}] {s['file']}:{s['line']} -- {'; '.join(s['risk_reasons'])}")
        print()
        print("These are the lines that turn one 'test' into a five-figure bill.")
    elif sites:
        print()
        print("No CRITICAL/HIGH call sites found. Re-check the fan-out signals below:")
        print("loops that do not contain a call directly can still drive one through a helper.")

    if result["fanout_signals"]:
        print()
        print("Fan-out signals (the multipliers that turn 1 call into 10,000):")
        seen = set()
        for f in result["fanout_signals"]:
            sig = f["signal"].strip()
            if sig in seen:
                continue
            seen.add(sig)
            print(f"  {f['file']}:{f['line']:<6} {sig}")
            if len(seen) >= 25:
                break

    print()
    print("Next: build a plan from this inventory, then:")
    print("  " + self_cmd("estimate", "--plan", "<plan.json>"))
    print("See references/03-estimation-math.md for the multiplier-chain worksheet.")
    return EXIT_OK


def _price_amount(value: Any, unit: str) -> str:
    """Render a catalog amount without crashing on a hand-edited bad value."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return f"{unit} ?"
    if not math.isfinite(number) or number < 0:
        return f"{unit} ?"
    return f"{unit} {number:g}"


def cmd_price(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    requested_unit = None
    if args.currency is not None:
        requested_unit = " ".join(args.currency.split())[:40]
        if not requested_unit:
            die("--currency must be a non-empty unit such as USD, CNY or credits", EXIT_USAGE)
        doc = read_json(paths.pricing, {}) or {}
        if not isinstance(doc, dict):
            doc = {}
        doc["currency"] = requested_unit
        doc.setdefault("unpriced_policy", "block")
        write_json(paths.pricing, doc)

    catalog = PricingCatalog(paths)

    if args.set:
        if "=" not in args.set:
            die("--set expects '<provider>::<endpoint>=<PRICE_PER_CALL>'", EXIT_USAGE)
        key, raw = args.set.split("=", 1)
        if "::" not in key:
            die("--set key must be '<provider>::<endpoint>'", EXIT_USAGE)
        value = _float_arg(raw, "--set value")
        doc = read_json(paths.pricing, {}) or {}
        if not isinstance(doc, dict):
            doc = {}
        if not isinstance(doc.get("overrides"), dict):
            doc["overrides"] = {}
        doc["overrides"][key] = {
            "usd_per_call": value,
            "source": args.source or "user-provided",
            "note": args.note or "",
            "set_at": now_iso(),
        }
        doc["currency"] = normalize_currency(doc.get("currency"))
        doc.setdefault("unpriced_policy", "block")
        write_json(paths.pricing, doc)
        info(f"priced {key} = {doc['currency']} {value:g} per call "
             f"({args.source or 'user-provided'})")
        return EXIT_OK

    if args.add_custom:
        parts = dict(p.split("=", 1) for p in args.add_custom if "=" in p)
        required = {"host", "provider", "endpoint", "usd"}
        if not required.issubset(parts):
            die("--add-custom needs host= provider= endpoint= usd= [path=]", EXIT_USAGE)
        doc = read_json(paths.pricing, {}) or {}
        if not isinstance(doc, dict):
            doc = {}
        if not isinstance(doc.get("custom_rules"), list):
            doc["custom_rules"] = []
        usd = _float_arg(parts["usd"], "--add-custom usd=")
        rule_doc = {
            "host_pattern": parts["host"],
            "path_prefix": parts.get("path") or None,
            "provider": parts["provider"],
            "endpoint": parts["endpoint"],
            "usd_per_call": usd,
            "source": parts.get("source", "user-provided"),
            "set_at": now_iso(),
        }
        doc["custom_rules"].append(rule_doc)
        doc["currency"] = normalize_currency(doc.get("currency"))
        doc.setdefault("unpriced_policy", "block")
        write_json(paths.pricing, doc)
        info(f"added custom rule {rule_doc['host_pattern']}{rule_doc['path_prefix'] or ''} "
             f"-> {rule_doc['provider']}::{rule_doc['endpoint']} @ "
             f"{doc['currency']} {rule_doc['usd_per_call']:g}")
        return EXIT_OK

    if requested_unit is not None and not args.list:
        info(f"price unit set to {requested_unit}")
        return EXIT_OK

    print()
    rule("PRICE CATALOG")
    print(f"currency     : {catalog.currency}")
    print(f"overrides    : {len(catalog.overrides)}")
    print(f"custom rules : {len(catalog.custom_rules)}")
    print(f"recost rules : {len(catalog.builtin_rules)} "
          f"({catalog.builtin_rules[0]['source'] if catalog.builtin_rules else 'n/a'})")
    print(f"policy       : unpriced = {catalog.unpriced_policy}")

    if args.list:
        print()
        rows = []
        for key, entry in sorted(catalog.overrides.items()):
            rows.append([key, _price_amount(entry.get("usd_per_call"), catalog.currency),
                         entry.get("source", "-")])
        for entry in catalog.custom_rules:
            rows.append([f"{entry.get('provider')}::{entry.get('endpoint')}",
                         _price_amount(entry.get("usd_per_call"), catalog.currency),
                         entry.get("source", "-")])
        if rows:
            table(["endpoint key", f"{catalog.currency}/call", "source"], rows, ["l", "r", "l"])
        else:
            print("(no overrides or custom rules yet)")
            print("Everything falls back to recost's built-in rough averages:")
            rows = [[f"{r.get('provider')}::{r.get('endpoint')}",
                     _price_amount(r.get("usd_per_call"), catalog.currency)]
                    for r in catalog.builtin_rules if r.get("endpoint")][:40]
            table(["provider::endpoint", f"{catalog.currency}/call"], rows, ["l", "r"])
    print()
    return EXIT_OK


def _print_daily_warnings(warnings: List[str]) -> None:
    if not warnings:
        return
    print()
    print("DAILY ALLOWANCE WARNINGS -- these caps will stop the run before the estimate is reached:")
    for item in warnings:
        print(f"  ! {item}")
    print("  (raise a cap with: " + self_cmd("limits", "--set", "'provider::endpoint=<calls>'") + ")")
    print()


def _load_plan(path: Path) -> Dict[str, Any]:
    plan = read_json(path, strict=True)
    if not isinstance(plan, dict) or not plan:
        die(f"plan not found or not an object: {path}", EXIT_USAGE)
    endpoints = plan.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        die("plan has no 'endpoints' list -- nothing to estimate", EXIT_USAGE)
    return plan


def cmd_estimate(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    plan_path = Path(args.plan).resolve()
    plan = _load_plan(plan_path)
    catalog = PricingCatalog(paths)
    est = compute_estimate(plan, catalog)
    count_only = bool(getattr(args, "count_only", False))
    daily_warnings = daily_headroom_warnings(paths, est)
    mode = MODE_COUNT_ONLY if count_only else MODE_COST

    if args.json:
        print(json.dumps({"plan": plan, "estimate": est, "pricing_mode": mode,
                          "daily_warnings": daily_warnings}, indent=2, ensure_ascii=False))
    else:
        render_estimate(plan, est, count_only=count_only)
        _print_daily_warnings(daily_warnings)

    if not args.no_write:
        stored = dict(est)
        stored["plan_name"] = plan.get("name")
        stored["pricing_mode"] = mode
        write_json(paths.state / "estimates" / f"{plan_path.stem}.estimate.json", stored)

    if est["unpriced"] and not count_only:
        print("BLOCKED in cost mode: unpriced endpoints. Either ask the user for the unit "
              "price, or re-run with --count-only and a call ceiling the user chose.",
              file=sys.stderr)
        return EXIT_UNPRICED
    return EXIT_OK


def _auto_seed_daily_limits(paths: Paths, est: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Give every endpoint a daily cap derived from this plan.

    Never lowers or replaces an existing cap -- only fills in the blanks, so a
    deliberate cap set earlier keeps winning. Returns (created, existing).
    """
    cfg = read_json(paths.config, {}) or {}
    dl = cfg.get("daily_limits")
    if not isinstance(dl, dict):
        dl = {}
        cfg["daily_limits"] = dl
    dl.setdefault("enabled", True)
    dl.setdefault("default", {"max_calls": None, "max_usd": None})
    dl.setdefault("global", {"max_calls": None, "max_usd": None})
    per = dl.get("per_endpoint")
    if not isinstance(per, dict):
        per = {}
        dl["per_endpoint"] = per

    created: List[str] = []
    existing: List[str] = []

    for e in est.get("endpoints", []):
        key = f"{e['provider']}::{e['endpoint']}"
        # A null/string placeholder is not a usable cap; fill it instead of
        # silently leaving this endpoint with no daily allowance.
        if isinstance(per.get(key), dict):
            existing.append(key)
            continue
        calls = max(1.0, float(e.get("calls") or 0.0))
        usd = float(e.get("usd") or 0.0)
        per[key] = {
            "max_calls": int(calls * 2) + 1,
            "max_usd": round(usd * 2, 2) if usd else None,
            "source": "auto: 2x this plan",
            "set_at": now_iso(),
        }
        created.append(f"{key}  {count(per[key]['max_calls'])} calls"
                       + (f" / {money(per[key]['max_usd'])}" if usd else ""))

    if created:
        write_json(paths.config, cfg)
    return created, existing


def cmd_confirm(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    plan_path = Path(args.plan).resolve()
    plan = _load_plan(plan_path)
    catalog = PricingCatalog(paths)
    est = compute_estimate(plan, catalog)
    count_only = bool(getattr(args, "count_only", False))
    mode = MODE_COUNT_ONLY if count_only else MODE_COST

    if args.budget_usd is not None:
        args.budget_usd = _float_arg(args.budget_usd, "--budget-usd")
    if args.budget_calls is not None:
        args.budget_calls = _float_arg(args.budget_calls, "--budget-calls")
        if args.budget_calls <= 0:
            die("--budget-calls must be a positive number of calls; a ceiling of 0 would "
                "block the very first request.", EXIT_USAGE)
    try:
        ttl_days = float(args.ttl_days)
    except (TypeError, ValueError):
        die("--ttl-days expects a number", EXIT_USAGE)
    if not math.isfinite(ttl_days) or ttl_days <= 0:
        die("--ttl-days must be a positive finite number of days", EXIT_USAGE)
    args.ttl_days = ttl_days

    if count_only:
        if args.budget_calls is None:
            die("count-only mode needs the call ceiling the user chose: --budget-calls <N>. "
                "Ask the user how many calls this run may make, then pass their number.",
                EXIT_USAGE)
        if args.budget_usd is not None:
            die("--budget-usd has no meaning in count-only mode (no prices are known). "
                "Drop it, or price the endpoints and confirm in cost mode.", EXIT_USAGE)
    elif est["unpriced"]:
        render_estimate(plan, est)
        print("Refusing to confirm in cost mode: the estimate contains unpriced endpoints.\n"
              "Either record a price, or confirm with --count-only --budget-calls <N> "
              "after the user has set the call ceiling.", file=sys.stderr)
        return EXIT_UNPRICED

    render_estimate(plan, est, count_only=count_only)

    # Daily caps: fill the blanks from this plan so the agent never has to ask
    # the user for a number. Existing caps are left exactly as they are.
    created_caps: List[str] = []
    existing_caps: List[str] = []
    if not args.no_auto_limits:
        created_caps, existing_caps = _auto_seed_daily_limits(paths, est)
    _print_daily_warnings(daily_headroom_warnings(paths, est))

    if not count_only and args.budget_usd is not None and args.budget_usd < est["usd_expected"]:
        warn(f"budget {money(args.budget_usd)} is BELOW the expected cost "
             f"{money(est['usd_expected'])}; the circuit breaker will trip mid-run")

    approved_by = args.by or "agent"
    method = "agent-delegated"

    # The agent is the operator: it mints the approval itself after showing the
    # numbers to the user. --strict-human is the opt-in human-typed ritual.
    if args.strict_human:
        if not sys.stdin.isatty():
            die("--strict-human needs a TTY. Omit it and let the agent mint the approval.",
                EXIT_USAGE)
        expected_value = float(args.budget_calls) if count_only else float(est["usd_expected"])
        wanted = count(expected_value) if count_only else money(expected_value)
        print()
        print("Type the call ceiling to approve this run" if count_only else
              "Type the expected total to approve this run",
              f"(exactly `{wanted}`), or press Enter to abort:")
        try:
            typed = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            typed = ""
        normalise = lambda raw: raw.replace(",", "").replace("$", "").strip()  # noqa: E731
        accepted = {normalise(wanted), normalise(f"{expected_value:g}"),
                    normalise(f"{expected_value:.2f}")}
        if normalise(typed) not in accepted:
            print("Not confirmed. Nothing was approved.")
            return EXIT_GATE_BLOCKED
        method = "typed-amount"

    approval = build_approval(paths, plan_path, plan, est, approved_by, method,
                              args.budget_usd, args.budget_calls, args.ttl_days,
                              pricing_mode=mode)
    run_id = approval["run_id"]
    approval_path = paths.approvals / f"{run_id}.json"
    write_json(approval_path, approval)
    write_json(paths.run_dir(run_id) / "approval.json", approval)
    write_json(paths.run_dir(run_id) / "plan.json", plan)

    print()
    rule("APPROVED")
    print(f"run_id     : {run_id}")
    if count_only:
        print("mode       : COUNT-ONLY -- calls are counted and capped, cost is not tracked")
        print(f"calls      : {count(est['calls_total'])} estimated, "
              f"hard ceiling {count(approval['budget']['max_calls'])} (the user's number)")
        print("cost       : not tracked (no unit price known)")
    else:
        print(f"calls      : {count(est['calls_total'])}  "
              f"(hard ceiling {count(approval['budget']['max_calls'])})")
        print(f"cost       : {money(est['usd_expected'])} expected, "
              f"band {money(est['usd_low'])}-{money(est['usd_high'])}")
        print(f"budget     : {money(approval['budget']['max_usd'])} hard ceiling")
    if created_caps:
        print("daily caps : seeded from this plan (reset at local midnight)")
        for item in created_caps:
            print(f"             + {item}")
    if existing_caps:
        print(f"daily caps : kept existing for {', '.join(existing_caps[:4])}"
              + (" ..." if len(existing_caps) > 4 else ""))
    print(f"approval   : {approval_path.relative_to(paths.root)}")
    print(f"expires    : {approval['expires_at']}")
    print()
    print("Run it with:")
    print("  " + self_cmd("run", "--approval", str(approval_path.relative_to(paths.root)),
                          "--", "<command...>"))
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    port = _port_or_die(args.port)

    if args.approval:
        approval_path = Path(args.approval).resolve()
    elif args.run_id:
        approval_path = paths.approvals / f"{safe_run_id(args.run_id)}.json"
    else:
        die("run needs --approval <file> or --run-id <id>", EXIT_USAGE)

    approval = read_json(approval_path)
    if not isinstance(approval, dict) or not approval:
        die(f"approval not found or not an object: {approval_path}", EXIT_GATE_BLOCKED)

    plan_path = Path(str(approval.get("plan_path", ""))).resolve()
    plan = read_json(plan_path) if plan_path.is_file() else None
    catalog = PricingCatalog(paths)
    problems = verify_approval(approval_path, plan, catalog)
    if problems:
        print()
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        die("approval is not valid for the current code/prices. Re-run `confirm`.", EXIT_GATE_BLOCKED)

    if not args.cmd and not args.export_env:
        die("nothing to run -- pass the command after `--`", EXIT_USAGE)

    # The brakes live inside the process. A program that never starts the runtime
    # cannot be limited, whatever approval exists -- so refuse up front.
    if not args.allow_uninstrumented and not args.export_env:
        wired, where = runtime_is_wired(paths.root)
        if not wired:
            print()
            print("[guardrail] This program does not start the guardrail runtime, so it cannot")
            print("[guardrail] be limited: no ceiling, no daily allowance, no stop.")
            print("[guardrail] Add the runtime at the entrypoint, before any HTTP client is built:")
            print()
            print("    # Python")
            print("    import guardrail_runtime as guardrail")
            print("    guardrail.start()")
            print()
            print("    // Node (first line of the entrypoint)")
            print("    require(\"./tools/api-cost-guardrail/guardrail.cjs\").init();")
            print()
            print("[guardrail] Then run `guardrail.py check` to confirm the brakes are wired.")
            die("refusing to run an uninstrumented program", EXIT_UNINSTRUMENTED)

    run_id = safe_run_id(approval.get("run_id"), "approval run_id")
    run_dir = paths.run_dir(run_id)
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        die(f"cannot create run directory {run_dir}: {exc}", EXIT_USAGE)

    budget = approval.get("budget", {})
    if not isinstance(budget, dict):
        budget = {}
    pricing_mode = approval.get("pricing_mode", MODE_COST)
    count_only = pricing_mode == MODE_COUNT_ONLY
    cfg_doc = read_json(paths.config, {}) or {}
    project_id = cfg_doc.get("project_id", "") if isinstance(cfg_doc, dict) else ""
    if not isinstance(project_id, str):
        # A hand-edited config must not make subprocess.run() raise TypeError
        # while building the child environment.
        project_id = str(project_id) if project_id is not None else ""
    env = os.environ.copy()
    env.update({
        "GUARDRAIL_RUN_ID": run_id,
        "GUARDRAIL_RUN_DIR": str(run_dir),
        "GUARDRAIL_APPROVAL": str(approval_path),
        "GUARDRAIL_ROOT": str(paths.root),
        "GUARDRAIL_MAX_CALLS": ("" if budget.get("max_calls") is None
                                else str(budget.get("max_calls"))),
        "GUARDRAIL_ON_BREACH": str(budget.get("on_breach", "raise")),
        "GUARDRAIL_REQUIRE_APPROVAL": "1",
        "GUARDRAIL_PRICING_MODE": pricing_mode,
        "GUARDRAIL_PROJECT_ID": project_id,
    })
    if budget.get("max_usd") is not None:
        env["GUARDRAIL_MAX_USD"] = str(budget["max_usd"])
    else:
        env.pop("GUARDRAIL_MAX_USD", None)
    if count_only:
        # No price is known, so the only brake is the call ceiling. Unpriced calls are
        # counted, never priced, and never rendered as $0.00.
        env["GUARDRAIL_ALLOW_UNPRICED"] = "1"
    else:
        env.pop("GUARDRAIL_ALLOW_UNPRICED", None)
    if args.dry_run:
        env["GUARDRAIL_DRY_RUN"] = "1"

    # A re-used run id must not inherit the previous attempt's evidence: a stale
    # breach would mark a clean run as breached, a stale runtime_started file
    # would mark an uninstrumented run as protected, and a stale actual.json would
    # make `--export-env` + `report` describe the previous attempt. Clear before
    # either mode, not only before a direct child run.
    for stale in ("runtime_started.json", "breach.json", "actual.json", "report.md",
                  "runtime.json", "manifest.json", "approval.json", "plan.json"):
        try:
            (run_dir / stale).unlink()
        except OSError:
            pass

    # Keep the run directory self-describing even when --approval points outside
    # it: the dashboard, report fallback and a later audit all read approval.json
    # and plan.json from here.
    try:
        write_json(run_dir / "approval.json", approval)
        if isinstance(plan, dict):
            write_json(run_dir / "plan.json", plan)
        # Point the child at the snapshot we just verified, not at the mutable
        # external file. Otherwise an edit between verify_approval() and the child
        # could silently raise the ceiling the runtime reads.
        env["GUARDRAIL_APPROVAL"] = str(run_dir / "approval.json")
    except OSError as exc:
        if args.export_env:
            # An exported environment can outlive this process and the external
            # approval file is mutable; do not hand out a snapshot that was not written.
            die(f"could not snapshot the approval/plan into {run_dir}: {exc}", EXIT_USAGE)
        # The direct child still gets the verified original path in its environment,
        # and the stale snapshot was removed above, so it cannot fall back to old terms.
        warn(f"could not snapshot the approval/plan into {run_dir}: {exc}")

    if args.export_env:
        keys = [
            "GUARDRAIL_RUN_ID", "GUARDRAIL_RUN_DIR", "GUARDRAIL_APPROVAL", "GUARDRAIL_ROOT",
            "GUARDRAIL_MAX_USD", "GUARDRAIL_MAX_CALLS", "GUARDRAIL_ON_BREACH",
            "GUARDRAIL_REQUIRE_APPROVAL", "GUARDRAIL_PRICING_MODE",
            "GUARDRAIL_ALLOW_UNPRICED", "GUARDRAIL_PROJECT_ID",
            "GUARDRAIL_DRY_RUN",
        ]
        for key in keys:
            # Values are paths and numbers, but a project path can contain spaces
            # (common on Windows and macOS). Quote for `eval "$(...)"` in POSIX
            # shells; the docs show the matching PowerShell unquoting step.
            print(f"{key}={shlex.quote(str(env.get(key, '')))}")
        return EXIT_OK

    started = now_iso()
    shown_command = _redact_command(args.cmd)
    print()
    rule("RUN")
    print(f"run_id   : {run_id}")
    if count_only:
        print(f"budget   : {count(budget.get('max_calls'))} calls "
              f"(count-only: cost is not tracked)")
    else:
        print(f"budget   : {money(budget.get('max_usd'))} / {count(budget.get('max_calls'))} calls")
    print(f"command  : {' '.join(shown_command)}")
    print()

    manifest = {
        "version": SCHEMA_VERSION,
        "run_id": run_id,
        "started_at": started,
        "command": shown_command,
        "cwd": str(Path.cwd()),
        "approval_path": str(approval_path),
        "pricing_mode": pricing_mode,
        "budget": budget,
        "scope": approval.get("scope"),
        "host": {"os": platform.platform(), "python": platform.python_version(),
                 "node": shutil.which("node") is not None},
    }
    write_json(run_dir / "manifest.json", manifest)

    t0 = time.time()
    try:
        completed = subprocess.run(args.cmd, env=env, cwd=str(Path.cwd()))
        exit_code = completed.returncode
    except FileNotFoundError:
        die(f"command not found: {(shown_command or ['?'])[0]}", EXIT_USAGE)
        return EXIT_USAGE
    except OSError as exc:
        die(f"cannot start the command: {exc}", EXIT_USAGE)
        return EXIT_USAGE
    except KeyboardInterrupt:
        exit_code = 130

    elapsed = time.time() - t0
    enforce_no_breach = run_dir / "breach.json"
    breached = enforce_no_breach.exists()

    # Final flush: the app's own atexit handler normally handles this; give it a moment.
    time.sleep(0.3)

    cfg = read_json(paths.config, {}) or {}
    project_id = cfg.get("project_id") or None
    local_dir = recost_local_dir()
    actuals = aggregate(iter_windows(local_dir, project_id), run_id, catalog=catalog,
                        since=started)

    # Processes that never imported the recost runtime still leave a runtime.json
    # behind via guardrail_runtime.stop(); use it so the numbers are never blank.
    runtime_doc = read_json(run_dir / "runtime.json", {}) or {}
    runtime_started = (run_dir / "runtime_started.json").exists()
    telemetry_source = "recost-ndjson"
    if not actuals["calls"] and runtime_doc:
        by_endpoint = []
        raw_by_endpoint = runtime_doc.get("by_endpoint")
        if not isinstance(raw_by_endpoint, dict):
            raw_by_endpoint = {}
        for key, bucket in raw_by_endpoint.items():
            if not isinstance(bucket, dict):
                continue
            by_endpoint.append({
                "provider": bucket.get("provider"),
                "endpoint": bucket.get("endpoint"),
                "calls": max(0, int(_num(bucket.get("attempts")))),
                "errors": 0,
                "usd": max(0.0, _num(bucket.get("usd"))),
                "p95_max": 0.0,
                "avg_latency": 0.0,
                "usd_source": "runtime-guard",
            })
        actuals = {
            "calls": max(0, int(_num(runtime_doc.get("attempts")))),
            "errors": 0,
            "usd": max(0.0, _num(runtime_doc.get("usd"))),
            "started_at": runtime_doc.get("started_at"),
            "ended_at": runtime_doc.get("generated_at"),
            "by_endpoint": sorted(by_endpoint, key=lambda x: (-(x.get("usd") or 0.0), -x["calls"])),
            "timeline": [],
        }
        telemetry_source = "runtime-guard"

    actual_doc = {
        "version": SCHEMA_VERSION,
        "run_id": run_id,
        "finished_at": now_iso(),
        "elapsed_s": round(elapsed, 2),
        "child_exit_code": exit_code,
        "breached": breached,
        "actual": actuals,
        "budget": budget,
        "predicted": approval.get("scope"),
        "telemetry_dir": str(local_dir),
        "telemetry_source": telemetry_source,
        "protected": runtime_started,
        "pricing_mode": pricing_mode,
        "cost_tracked": not count_only,
    }
    if breached:
        actual_doc["breach"] = read_json(enforce_no_breach)
    write_json(run_dir / "actual.json", actual_doc)
    run_log = write_api_call_log(paths)

    print()
    rule("RESULT")
    breach_doc = read_json(enforce_no_breach) if breached else {}
    if not isinstance(breach_doc, dict):
        breach_doc = {}
    breach_kind = breach_doc.get("kind", "budget")
    breach_label = "DAILY LIMIT REACHED" if breach_kind == "daily_limit" else "BUDGET BREACH"
    print(f"exit code : {exit_code}{'  (' + breach_label + ')' if breached else ''}")
    if breached and breach_doc.get("reason"):
        print(f"breach    : {breach_doc['reason']}")
    print("protected : " + ("yes - runtime started, brakes active" if runtime_started
                            else "NO - the runtime never started"))
    print(f"elapsed   : {elapsed:.1f}s")
    scope = approval.get("scope")
    approved_calls = scope.get("calls") if isinstance(scope, dict) else None
    print(f"calls     : {count(actuals['calls'])} actual vs "
          f"{count(approved_calls)} approved")
    if count_only:
        print("cost      : not tracked -- no unit price was known for this run; take the money "
              "from the vendor's own invoice")
    else:
        expected_usd = scope.get("usd_expected") if isinstance(scope, dict) else None
        print(f"cost      : {money(actuals['usd'])} actual vs "
              f"{money(expected_usd)} expected")
    if actuals["errors"]:
        print(f"errors    : {actuals['errors']} failed requests")
    if actuals["by_endpoint"]:
        print()
        rows = [[f"{b['provider']}/{b['endpoint']}", count(b["calls"]),
                 ("-" if count_only else money(b["usd"])), str(b["errors"]),
                 f"{b['avg_latency']:.0f} ms"]
                for b in actuals["by_endpoint"]]
        table(["provider/endpoint", "calls", "cost" if not count_only else "cost (n/a)",
               "errors", "avg latency"], rows, ["l", "r", "r", "r", "r"])
    else:
        print()
        if runtime_started:
            print("The runtime started but recorded no API calls. Either this run made none,")
            print("or it uses a client the interceptor cannot see (not requests/urllib3/")
            print("httpx/aiohttp, or fetch/http on Node). For that case, meter it yourself:")
            print("guardrail.track('provider::endpoint', n=1), and read")
            print("references/01-recost-sdk-facts.md for the localhost trap.")
        else:
            print("No telemetry: the program never started the guardrail runtime (see below).")

    # Today's allowance, so the next run is not a surprise.
    limits = daily_config(paths)
    if limits["enabled"]:
        usage = read_daily_usage(paths)
        daily_rows = []
        for b in actuals["by_endpoint"]:
            key = f"{b['provider']}::{b['endpoint']}"
            rule_doc = daily_rule_for(limits, key)
            max_calls = _num_or_none(rule_doc.get("max_calls"))
            max_usd = _num_or_none(rule_doc.get("max_usd"))
            if max_calls is None and max_usd is None:
                continue
            daily_rows.append([
                key,
                count(usage["calls"].get(key, 0)),
                count(max_calls) if max_calls is not None else "-",
                ("-" if count_only else money(usage["usd"].get(key, 0.0))),
                ("-" if count_only else (money(max_usd) if max_usd is not None else "-")),
            ])
        print()
        if daily_rows:
            print("Daily allowance (local midnight reset):")
            table(["endpoint", "calls today", "cap", "spent today", "cap $"], daily_rows,
                  ["l", "r", "r", "r", "r"])
        if count_only:
            print(f"All endpoints today: {count(usage['total_calls'])} calls "
                  f"(cost not tracked)")
        else:
            print(f"All endpoints today: {count(usage['total_calls'])} calls, "
                  f"{money(usage['total_usd'])}")
    print()
    try:
        shown_log: Any = run_log.relative_to(paths.root)
    except ValueError:
        shown_log = run_log
    print(f"run log   : {shown_log}  (one line per run: window, calls, cost per endpoint)")

    if not args.no_dashboard:
        ensure_dashboard(paths, run_id, port, open_browser=not args.no_open)

    if not runtime_started:
        print()
        print("" + "=" * 76)
        print("THIS RUN WAS NOT PROTECTED")
        print("The child process never called guardrail_runtime.start(), so no ceiling and no")
        print("daily allowance were enforced. The numbers above describe what happened; they")
        print("did not limit it. Add these two lines to the entrypoint and run again:")
        print()
        print("    import guardrail_runtime as guardrail")
        print("    guardrail.start()")
        print("=" * 76)
        return EXIT_UNINSTRUMENTED

    return EXIT_BREACH if breached else exit_code


def _actual_from_runtime(run_dir: Path, run_id: str, approval: Dict[str, Any],
                         runtime: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build the reconciled actual.json for a run launched via `--export-env`.

    That workflow never runs a child through `guardrail.py run`, so no CLI
    actual.json exists; the in-process runtime still wrote runtime.json (and
    maybe breach.json). Reconcile both so `report`, `status`, `log` and the
    dashboard can see the run instead of claiming it never happened.
    """
    if not isinstance(runtime, dict) or not runtime:
        return None
    mode = (runtime.get("pricing_mode") or approval.get("pricing_mode") or MODE_COST)
    count_only = mode == MODE_COUNT_ONLY
    raw_buckets = runtime.get("by_endpoint")
    if not isinstance(raw_buckets, dict):
        raw_buckets = {}
    buckets: List[Dict[str, Any]] = []
    for bucket in raw_buckets.values():
        if not isinstance(bucket, dict):
            continue
        buckets.append({
            "provider": bucket.get("provider"),
            "endpoint": bucket.get("endpoint"),
            "calls": max(0, int(_num(bucket.get("attempts")))),
            "errors": 0,
            "usd": None if count_only else max(0.0, _num(bucket.get("usd"))),
            "p95_max": 0.0,
            "avg_latency": 0.0,
            "usd_source": "runtime-guard",
        })
    started = runtime.get("started_at")
    finished = runtime.get("generated_at") or now_iso()
    elapsed = None
    start_epoch = _iso_epoch(started) if isinstance(started, str) else None
    end_epoch = _iso_epoch(finished) if isinstance(finished, str) else None
    if start_epoch is not None and end_epoch is not None and end_epoch >= start_epoch:
        elapsed = round(end_epoch - start_epoch, 2)
    breach = read_json(run_dir / "breach.json") if (run_dir / "breach.json").exists() else None
    doc: Dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "run_id": runtime.get("run_id") or run_id,
        "started_at": started or finished,
        "finished_at": finished,
        "elapsed_s": elapsed,
        "child_exit_code": None,
        "breached": bool(breach),
        "protected": True,
        "actual": {
            "calls": max(0, int(_num(runtime.get("attempts")))),
            "errors": 0,
            "usd": None if count_only else max(0.0, _num(runtime.get("usd"))),
            "started_at": started,
            "ended_at": finished,
            "by_endpoint": sorted(
                buckets, key=lambda x: (-(x.get("usd") or 0.0), -x["calls"])),
            "timeline": [],
        },
        "budget": approval.get("budget") or {},
        "predicted": approval.get("scope"),
        "telemetry_dir": str(recost_local_dir()),
        "telemetry_source": "runtime-guard",
        "pricing_mode": mode,
        "cost_tracked": not count_only,
        "reconciled_from": "runtime.json",
    }
    if breach is not None:
        doc["breach"] = breach
    return doc


def cmd_report(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    run_id = safe_run_id(args.run_id)
    run_dir = paths.run_dir(run_id)
    actual_doc = read_json(run_dir / "actual.json")
    approval = read_json(run_dir / "approval.json", {}) or {}
    if not isinstance(approval, dict):
        approval = {}
    if not isinstance(actual_doc, dict) or not actual_doc:
        runtime = read_json(run_dir / "runtime.json", {}) or {}
        actual_doc = _actual_from_runtime(run_dir, run_id, approval, runtime)
        if not actual_doc:
            die(f"no actual.json for {args.run_id} -- was the run started via "
                f"`guardrail.py run` (or via its --export-env environment)?",
                EXIT_USAGE)
        try:
            write_json(run_dir / "actual.json", actual_doc)
        except OSError as exc:
            warn(f"could not write {run_dir / 'actual.json'}: {exc}")

    manifest = read_json(run_dir / "manifest.json", {}) or {}
    if not isinstance(manifest, dict):
        manifest = {}
    scope = approval.get("scope")
    predicted = scope if isinstance(scope, dict) else {}
    raw_actual = actual_doc.get("actual")
    actual = raw_actual if isinstance(raw_actual, dict) else {}
    count_only = actual_doc.get("pricing_mode") == MODE_COUNT_ONLY

    lines = [
        f"# API cost report -- {run_id}",
        "",
        f"- entrypoint: `{manifest.get('command')}`",
        f"- started: {actual_doc.get('started_at') or manifest.get('started_at')}",
        f"- finished: {actual_doc.get('finished_at')}",
        f"- exit code: {actual_doc.get('child_exit_code')}",
        f"- budget breach: {'YES' if actual_doc.get('breached') else 'no'}",
        "",
        "## Predicted vs actual",
        "",
        "| metric | predicted | actual | delta |",
        "|---|---:|---:|---:|",
    ]
    p_calls = predicted.get("calls")
    a_calls = actual.get("calls")
    p_usd = predicted.get("usd_expected")
    a_usd = actual.get("usd")

    def _delta(a, p):
        try:
            av, pv = float(a), float(p)
        except (TypeError, ValueError):
            return "-"
        if pv == 0:
            return "-"
        return f"{(av - pv) / pv * 100:+.1f}%"

    lines.append(f"| calls | {count(p_calls)} | {count(a_calls)} | {_delta(a_calls, p_calls)} |")
    if count_only:
        lines.append("| cost | not tracked | not tracked | - |")
        lines.append("")
        lines.append("> Count-only run: no unit price was known, so calls were counted and "
                     "capped but cost was not measured. Take the money from the vendor invoice.")
    else:
        lines.append(f"| cost | {money(p_usd)} | {money(a_usd)} | {_delta(a_usd, p_usd)} |")
    lines.append("")
    lines.append("## Breakdown")
    lines.append("")
    lines.append("| provider/endpoint | calls | cost | errors | avg latency |")
    lines.append("|---|---:|---:|---:|---:|")
    raw_endpoints = actual.get("by_endpoint")
    endpoints = raw_endpoints if isinstance(raw_endpoints, list) else []
    for b in endpoints:
        if not isinstance(b, dict):
            continue
        provider = b.get("provider")
        endpoint = b.get("endpoint")
        lines.append(f"| `{provider}/{endpoint}` | {count(b.get('calls'))} | "
                     f"{'-' if count_only else money(b.get('usd'))} | "
                     f"{int(_num(b.get('errors')))} | "
                     f"{_num(b.get('avg_latency')):.0f} ms |")
    lines.append("")
    if actual_doc.get("breached"):
        lines.append("## Breach")
        lines.append("")
        lines.append("```json")
        lines.append(json.dumps(actual_doc.get("breach"), indent=2))
        lines.append("```")
        lines.append("")

    report_path = run_dir / "report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    write_api_call_log(paths)

    print("\n".join(lines))
    info(f"written to {report_path}")
    ensure_dashboard(paths, args.run_id, open_browser=not getattr(args, "no_open", False))
    return EXIT_OK


def cmd_dashboard(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    run_id = safe_run_id(args.run_id) if args.run_id else None
    port = _port_or_die(args.port)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import guardrail_dashboard as dash  # type: ignore
    try:
        dash.serve(paths, run_id=run_id, port=port,
                   open_browser=not args.no_open, block=True)
    except OSError as exc:
        die(f"cannot start the dashboard: {exc} (try --port on a free port)", EXIT_USAGE)
    return EXIT_OK


def cmd_check(args: argparse.Namespace) -> int:
    """Answer one question: will this program actually be limited when it runs?"""
    paths = Paths(args.root)
    rows: List[List[str]] = []
    fixes: List[Tuple[str, str]] = []
    failures = 0

    def add(name: str, ok: bool, detail: str, fix: str) -> None:
        nonlocal failures
        if not ok:
            failures += 1
            fixes.append((name, fix))
        rows.append([name, "OK" if ok else "FAIL", detail, "" if ok else self_hint(fix)])

    cfg_exists = paths.config.exists()
    add("config", cfg_exists,
        str(paths.config.relative_to(paths.root)) if cfg_exists else "missing",
        self_cmd("init"))

    wired, where = runtime_is_wired(paths.root)
    py_wired, _py_where = python_runtime_is_wired(paths.root)
    node_wired, _node_where = node_runtime_is_wired(paths.root)
    add("runtime wired", wired,
        where or "no entrypoint imports guardrail_runtime or requires the node wrapper",
        "Python: add `import guardrail_runtime as guardrail; guardrail.start()` to the "
        "entrypoint; Node: require `assets/node/guardrail.cjs` as the first line")

    if py_wired or not node_wired:
        recost_ver = ""
        try:
            import importlib.metadata as _md
            recost_ver = _md.version("recost")
        except Exception:
            try:
                import recost  # noqa: F401
                recost_ver = "installed"
            except Exception:
                recost_ver = ""
        add("recost installed", bool(recost_ver), recost_ver or "not installed", "pip install recost")

    if node_wired:
        node_installed, node_detail = node_sdk_version(paths.root)
        add("node sdk", node_installed, node_detail or "not installed",
            "npm install @recost-dev/node")

    if py_wired or not node_wired:
        clients = []
        for module in ("requests", "urllib3", "httpx", "aiohttp"):
            try:
                import importlib.util as _util
                if _util.find_spec(module) is not None:
                    clients.append(module)
            except Exception:
                pass
        add("http client", bool(clients), ", ".join(clients) or "none of requests/urllib3/httpx/aiohttp",
            "pip install requests   (or httpx / aiohttp)")
    else:
        node_ok = shutil.which("node") is not None
        add("http client", node_ok, "node global fetch" if node_ok else "node not on PATH",
            "install Node.js 18+ (fetch is global)")

    try:
        catalog = PricingCatalog(paths)
        priced = len(catalog.overrides) + len(
            [r for r in catalog.custom_rules if r.get("usd_per_call") is not None])
    except SystemExit:
        priced = 0
    add("prices recorded", priced > 0, f"{priced} endpoint(s) with a real price",
        self_cmd("price", "--set", "'provider::endpoint=<USD>'", "--source", "'<url | invoice | user>'")
        + "   (or run count-only with a call ceiling the user sets)")

    limits = daily_config(paths)
    default_set = (limits["default"].get("max_calls") is not None
                   or limits["default"].get("max_usd") is not None)
    caps = len(limits["per_endpoint"]) + (1 if default_set else 0)
    bad_caps = []
    for label, rule_doc in [("default", limits["default"]),
                            ("global", limits["global"])] + [
                                (key, value) for key, value in limits["per_endpoint"].items()]:
        problem = _daily_cap_error(rule_doc)
        if problem:
            bad_caps.append(f"{label}: {problem}")
    add("daily caps", limits["enabled"] and caps > 0 and not bad_caps,
        (f"{caps} rule(s), enabled={limits['enabled']}" if not bad_caps
         else f"{len(bad_caps)} invalid: " + "; ".join(bad_caps)[:100]),
        self_cmd("limits", "--set", "'provider::endpoint=2000'") +
        "   (or let `confirm` seed them)")

    # Custom scan patterns are a project's own extension point: a broken regex would
    # silently match nothing, so it is checked here like every other brake.
    cfg = read_json(paths.config, {}) or {}
    scan_cfg = cfg.get("scan") if isinstance(cfg.get("scan"), dict) else {}
    declared = scan_cfg.get("extra_call_patterns") if isinstance(scan_cfg, dict) else None
    declared = [p for p in declared if isinstance(p, dict)] if isinstance(declared, list) else []
    bad_patterns = []
    for item in declared:
        regex = str(item.get("regex") or "")
        try:
            re.compile(regex, re.IGNORECASE)
        except re.error as exc:
            bad_patterns.append(f"{regex} ({exc})")
    add("scan patterns", not bad_patterns,
        (f"{len(declared)} extra pattern(s), all valid" if declared else "none configured (built-ins only)")
        if not bad_patterns else f"{len(bad_patterns)} unusable: " + "; ".join(bad_patterns)[:80],
        "fix .api-guardrail/config.json -> scan.extra_call_patterns")

    print()
    rule("CHECK  will this program actually be limited?")
    table(["check", "state", "detail", "how to fix"], rows, ["l", "l", "l", "l"])
    print()
    if failures:
        print(f"{failures} check(s) failed. The brakes are NOT fully active yet.")
        print("Fix them before the first paid run; `guardrail.py run` refuses an uninstrumented program.")
        print()
        print("Run these, in this order:")
        for name, fix in fixes:
            print(f"  {name:<16} {fix}")
        return EXIT_UNINSTRUMENTED
    print("All checks passed. A run started through `guardrail.py run` will be limited.")
    return EXIT_OK


def cmd_log(args: argparse.Namespace) -> int:
    """Every run as one row: the window it occupied, its calls, and its cost."""
    paths = Paths(args.root)
    entries = read_api_call_log(paths)
    if not entries:
        die("no runs in the log yet -- `guardrail.py run` writes one line per run", EXIT_USAGE)
    selected = entries[-max(1, args.limit):]
    if args.json:
        print(json.dumps(selected, indent=2))
        return EXIT_OK
    rows = []
    for e in selected:
        duration = _num(e.get("duration_s"))
        tracked = e.get("usd_total") is not None
        rows.append([
            str(e.get("run_id") or "-")[:26],
            str(e.get("started_at") or "-")[:19],
            str(e.get("ended_at") or "-")[:19],
            (f"{duration:.1f}s" if duration < 10 else f"{duration:.0f}s"),
            count(e.get("calls_total")),
            cost_text(e.get("usd_total"), tracked),
            "BREACH" if e.get("breached") else ("" if e.get("protected") else "unprotected"),
        ])
    print()
    rule("API CALL LOG  one line per run window")
    table(["run_id", "started", "ended", "dur", "calls", "cost", ""], rows,
          ["l", "l", "l", "r", "r", "r", "l"])
    total_calls = sum(int(_num(e.get("calls_total"))) for e in entries)
    tracked_entries = [e for e in entries if e.get("usd_total") is not None]
    total_usd = sum(_num(e.get("usd_total")) for e in tracked_entries)
    cost_part = money(total_usd) if tracked_entries else "cost not tracked"
    print()
    print(f"{len(entries)} run(s) on record: {count(total_calls)} calls, {cost_part}"
          + (f" across {len(tracked_entries)} priced run(s)"
             if 0 < len(tracked_entries) < len(entries) else ""))
    try:
        shown_log: Any = paths.api_call_log().relative_to(paths.root)
    except ValueError:
        shown_log = paths.api_call_log()
    print(f"log file : {shown_log}")
    print()
    ensure_dashboard(paths, open_browser=not getattr(args, "no_open", False))
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    paths = Paths(args.root)
    root = paths.runs_root()
    if not root.is_dir():
        die("no runs yet -- run `guardrail.py init` then a gated run", EXIT_USAGE)

    rows = []
    try:
        run_dirs = sorted([p for p in root.iterdir() if p.is_dir()], reverse=True)
    except OSError as exc:
        die(f"cannot read the runs directory {root}: {exc}", EXIT_USAGE)
    for run_dir in run_dirs:
        actual = read_json(run_dir / "actual.json", {}) or {}
        approval = read_json(run_dir / "approval.json", {}) or {}
        manifest = read_json(run_dir / "manifest.json", {}) or {}
        if not isinstance(actual, dict):
            actual = {}
        if not isinstance(approval, dict):
            approval = {}
        if not isinstance(manifest, dict):
            manifest = {}
        scope = approval.get("scope")
        predicted = scope if isinstance(scope, dict) else {}
        actuals = actual.get("actual")
        if not isinstance(actuals, dict):
            actuals = {}
        # A count-only run has no price, so its cost columns must read "not tracked" --
        # never "?" for the prediction and "$0.00" for the actual.
        mode = actual.get("pricing_mode") or approval.get("pricing_mode") or MODE_COST
        tracked = mode != MODE_COUNT_ONLY
        started = (manifest.get("started_at") or actuals.get("started_at")
                   or actual.get("started_at") or predicted.get("started_at") or "-")
        started = str(started)[:19] if started is not None else "-"
        rows.append([
            run_dir.name,
            started,
            count(predicted.get("calls")),
            count(actuals.get("calls")) if actual else "-",
            cost_text(predicted.get("usd_expected"), tracked),
            cost_text(actuals.get("usd"), tracked) if actual else "-",
            str(actual.get("child_exit_code", "-")),
            "BREACH" if actual.get("breached") else "",
        ])
        if len(rows) >= args.limit:
            break

    print()
    rule("RUNS")
    table(["run_id", "started", "pred calls", "actual calls", "pred cost", "actual cost",
           "exit", ""], rows, ["l", "l", "r", "r", "r", "r", "r", "l"])
    print()
    ensure_dashboard(paths, open_browser=not getattr(args, "no_open", False))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="guardrail.py",
        description="Fail-closed cost gate for paid-API code paths.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  guardrail.py init\n"
            "  guardrail.py scan --top 25\n"
            "  guardrail.py estimate --plan .api-guardrail/plans/nightly.json\n"
            "  guardrail.py confirm --plan .api-guardrail/plans/nightly.json\n"
            "  guardrail.py run --approval .api-guardrail/approvals/run-....json -- python src/main.py\n"
            "  guardrail.py dashboard --run-id run-...\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"api-cost-guardrail {VERSION}")
    parser.add_argument("--root", help="repository root (default: auto-detect)")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("init", help="scaffold .api-guardrail/")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("scan", help="static discovery of API call sites")
    p.add_argument("--top", type=int, default=30)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--extra-pattern", action="append", metavar="REGEX",
                   help="add a call-site regex for this run (same as scan.extra_call_patterns)")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("price", help="inspect or extend the unit price catalog")
    p.add_argument("--list", action="store_true")
    p.add_argument("--set", help="'provider::endpoint=PRICE_PER_CALL'")
    p.add_argument("--currency", help="unit/currency for every price, e.g. USD, CNY, credits")
    p.add_argument("--source", help="where the price came from (user, invoice, price sheet URL)")
    p.add_argument("--note")
    p.add_argument("--add-custom", nargs="+",
                   help="host=api.x.com path=/v1/foo provider=x endpoint=foo usd=0.12")
    p.set_defaults(func=cmd_price)

    p = sub.add_parser("estimate", help="estimate calls + cost for a plan (or calls only)")
    p.add_argument("--plan", required=True)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--count-only", action="store_true",
                   help="calls only: the user cannot supply a per-call price. Exits 0 with "
                        "unpriced endpoints instead of blocking.")
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("confirm", help="mint an approval for a plan")
    p.add_argument("--plan", required=True)
    p.add_argument("--yes", action="store_true",
                   help="deprecated, accepted for compatibility (confirm is non-interactive by default)")
    p.add_argument("--strict-human", action="store_true",
                   help="require a human to type the expected total (opt-in; default is agent-minted)")
    p.add_argument("--no-auto-limits", action="store_true",
                   help="do not seed missing daily caps from this plan")
    p.add_argument("--by", help="who approved (default: agent)")
    p.add_argument("--budget-usd", type=float, help="tighten the hard ceiling (default: high band)")
    p.add_argument("--budget-calls", type=float, help="tighten the hard call ceiling (default: expected x1.1)")
    p.add_argument("--count-only", action="store_true",
                   help="calls-only run: no price is known, so --budget-calls is required and "
                        "--budget-usd is refused")
    p.add_argument("--ttl-days", type=float, default=7.0)
    p.set_defaults(func=cmd_confirm)

    p = sub.add_parser("run", help="execute a command under an approval")
    p.add_argument("--approval")
    p.add_argument("--run-id")
    p.add_argument("--port", type=int)
    p.add_argument("--no-dashboard", action="store_true")
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--dry-run", action="store_true",
                   help="sets GUARDRAIL_DRY_RUN=1 for the child (app decides what that means)")
    p.add_argument("--export-env", action="store_true",
                   help="print KEY=VALUE lines for the approved run and exit "
                        "(use when you cannot launch through `guardrail.py run`)")
    p.add_argument("--allow-uninstrumented", action="store_true",
                   help="run even though the program never starts the runtime "
                        "(no ceiling, no daily cap -- the run is unprotected)")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="reconcile a finished run")
    p.add_argument("--run-id", required=True)
    p.add_argument("--no-open", action="store_true", help="do not open the local dashboard")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("dashboard", help="local monitoring dashboard")
    p.add_argument("--run-id")
    p.add_argument("--port", type=int)
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("daily", help="today's usage per endpoint vs daily caps")
    p.add_argument("--date", help="ISO date, default today")
    p.add_argument("--no-open", action="store_true", help="do not open the local dashboard")
    p.set_defaults(func=cmd_daily)

    p = sub.add_parser("limits", help="show or set per-endpoint daily allowances")
    p.add_argument("--enable", action="store_true")
    p.add_argument("--disable", action="store_true")
    p.add_argument("--set", action="append", metavar="KEY=MAX_CALLS",
                   help="per-endpoint daily call cap, e.g. 'vendor::order_detail=2000'")
    p.add_argument("--set-usd", action="append", metavar="KEY=MAX_USD",
                   help="per-endpoint daily USD cap, e.g. 'vendor::order_detail=240'")
    p.add_argument("--clear", action="append", metavar="KEY", help="remove a per-endpoint rule")
    p.add_argument("--default-calls", type=float, help="cap applied to endpoints with no rule")
    p.add_argument("--default-usd", type=float)
    p.add_argument("--global-calls", type=float, help="cap across all endpoints")
    p.add_argument("--global-usd", type=float)
    p.set_defaults(func=cmd_limits)

    p = sub.add_parser("check", help="verify the brakes are wired into the program")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("status", help="list runs")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--no-open", action="store_true", help="do not open the local dashboard")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("log", help="one row per run window: calls and cost per endpoint")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--no-open", action="store_true", help="do not open the local dashboard")
    p.set_defaults(func=cmd_log)

    # `--root` on the parent parser only parses before the subcommand, which makes
    # `guardrail.py scan --root .` fail even though `guardrail.py --root . scan` works.
    # Accept it on every subcommand as well (SUPPRESS keeps the parent value otherwise).
    for _name, _sub in sub.choices.items():
        _sub.add_argument("--root", default=argparse.SUPPRESS, metavar="DIR",
                          help="repository root (same as the global --root)")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    _reconfigure_stdout()
    argv = list(sys.argv[1:] if argv is None else argv)

    # Everything after the first bare `--` belongs to `run`'s child command.
    child_cmd: List[str] = []
    if "--" in argv:
        idx = argv.index("--")
        child_cmd = argv[idx + 1:]
        argv = argv[:idx]

    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE

    if args.command == "run":
        # Only the separator we added is dropped. A `--` that belongs to the child
        # (`python tool.py -- --flag`) must survive untouched.
        cmd = list(child_cmd or getattr(args, "cmd", []) or [])
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        args.cmd = cmd

    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
