#!/usr/bin/env python3
"""Offline E2E checks for the skill contract and secret isolation.

Run from the repository root:

    python tests/skill.e2e.py

Covers:
  * .env values never appear in scanner output or report fields;
  * SKILL.md carries the question-tool mandate, the once-per-API-type price
    question, the environment-value isolation rules, and the provenance table;
  * the installer verifies the pinned Node SHA-256 and disables npm lifecycle
    scripts;
  * version strings are consistent across every mirror;
  * the registry example is valid JSON with the new fields;
  * dashboard --reuse starts in the background and returns instead of blocking.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "api-call-guardrail"
SKILL_MD = SKILL_DIR / "SKILL.md"
POLICY_MD = SKILL_DIR / "references" / "api-call-and-tool-calling-policy.md"
SCANNER = SKILL_DIR / "scripts" / "api_call_scanner.py"
ENV_NAMES = SKILL_DIR / "scripts" / "env_names.py"
SETUP = SKILL_DIR / "scripts" / "setup_scan_tools.py"
README = ROOT / "README.md"
PACKAGE = ROOT / "package.json"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
DASHBOARD = SKILL_DIR / "scripts" / "dashboard_template.py"
INSTALL_MODE = SKILL_DIR / "scripts" / "install_mode.py"
AGENT_TOOL_SCANNER = SKILL_DIR / "scripts" / "agent_tool_scanner.py"
TOOL_BILLING = SKILL_DIR / "scripts" / "tool_billing.py"
TOOL_COUNTER_PY = SKILL_DIR / "scripts" / "tool_call_counter.py"
TOOL_COUNTER_MJS = SKILL_DIR / "scripts" / "tool_call_counter.mjs"
NODE = shutil.which("node")

checks = 0


def ok(label: str) -> None:
    global checks
    checks += 1
    print(f"  ok   {label}")


def fail(label: str, detail: str = "") -> None:
    print(f"  FAIL {label}" + (f"\n       {detail}" if detail else ""))
    raise SystemExit(1)


def require(condition: bool, label: str, detail: str = "") -> None:
    if condition:
        ok(label)
    else:
        fail(label, detail)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def declared_version() -> str:
    match = re.search(r"^version:\s*([0-9][0-9A-Za-z.\-]*)\s*$", read(SKILL_MD), re.MULTILINE)
    if not match:
        fail("SKILL.md frontmatter version", "no version field")
    return match.group(1)


# ---------------------------------------------------------------------------
# 1. .env value isolation through the scanner
# ---------------------------------------------------------------------------
def check_env_isolation() -> None:
    secret = "sk-live-ABCDEF1234567890SECRETVALUE"
    with tempfile.TemporaryDirectory(prefix="acg-skill-e2e-") as temporary:
        project = Path(temporary)
        (project / ".env").write_text(
            f"VENDOR_API_KEY={secret}\nUNUSED_TOKEN={secret}-unused\n",
            encoding="utf-8",
        )
        (project / ".env.example").write_text(
            "VENDOR_API_KEY=<placeholder>\n", encoding="utf-8"
        )
        source = project / "src" / "app.py"
        source.parent.mkdir(parents=True)
        source.write_text(
            "import os\n"
            "import requests\n\n"
            "KEY = os.getenv(\"VENDOR_API_KEY\")\n\n"
            "def fetch():\n"
            "    return requests.get('https://api.vendor.test/orders', headers={'Authorization': KEY})\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [sys.executable, str(SCANNER), "--root", str(project), "--json"],
            text=True,
            capture_output=True,
            check=False,
        )
        require(result.returncode == 0, "scanner exits 0", result.stderr[-800:])
        require(secret not in result.stdout, ".env value is absent from scanner stdout")
        require(secret not in result.stderr, ".env value is absent from scanner stderr")
        report = json.loads(result.stdout)
        report_text = json.dumps(report)
        require(secret not in report_text, ".env value is absent from scanner JSON")
        names = [item["name"] for item in report.get("env_declarations", [])]
        require("VENDOR_API_KEY" in names, "scanner reports the env variable name")
        require(
            "UNUSED_TOKEN" in names,
            "scanner reports an unread env variable name",
        )
        for item in report.get("env_declarations", []):
            require(
                set(item).issubset({"name", "file", "line", "read_at"}),
                "env declaration contains names/locations only",
                str(sorted(item)),
            )
        isolation = report.get("secret_isolation") or {}
        require(isolation.get("env_values_emitted") is False, "report marks values as not emitted")
        require(isolation.get("env_names_only") is True, "report marks env output as names-only")
        require(
            isolation.get("env_files_read_line_by_line") is True,
            "report marks env files as read line-by-line",
        )
        require(
            all(not path.endswith(".env") for path in report.get("files", [])),
            ".env is not treated as a scan source file",
        )
        require(
            ".env.example" not in report_text or "placeholder" not in report_text,
            "example placeholders are not leaked as values",
        )


# ---------------------------------------------------------------------------
# 1b. Names-only env reader
# ---------------------------------------------------------------------------
def check_env_name_reader() -> None:
    secret = "sk-live-ENVREADER1234567890SECRET"
    with tempfile.TemporaryDirectory(prefix="acg-env-reader-") as temporary:
        project = Path(temporary)
        (project / ".env").write_text(
            f"# comment\nVENDOR_API_KEY={secret}\nexport SECOND_KEY={secret}-two\nNOT_A_DECL\n",
            encoding="utf-8",
        )
        nested = project / "pkg"
        nested.mkdir()
        (nested / ".env.local").write_text(f"THIRD_KEY={secret}\n", encoding="utf-8")

        result = subprocess.run(
            [sys.executable, str(ENV_NAMES), "--root", str(project), "--json"],
            text=True,
            capture_output=True,
            check=False,
        )
        require(result.returncode == 0, "env names reader exits 0", result.stderr[-800:])
        require(secret not in result.stdout, "env names reader keeps values out of stdout")
        require(secret not in result.stderr, "env names reader keeps values out of stderr")
        payload = json.loads(result.stdout)
        require(secret not in json.dumps(payload), "env names reader keeps values out of JSON")
        names = {item["name"] for item in payload.get("env_declarations", [])}
        require(
            {"VENDOR_API_KEY", "SECOND_KEY", "THIRD_KEY"}.issubset(names),
            "env names reader returns every declared key name",
            str(sorted(names)),
        )
        require("NOT_A_DECL" not in names, "env names reader ignores non-declarations")
        for item in payload.get("env_declarations", []):
            require(
                set(item) == {"name", "file", "line"},
                "env declaration contains names and locations only",
                str(sorted(item)),
            )
        isolation = payload.get("secret_isolation") or {}
        require(isolation.get("env_values_emitted") is False, "env reader marks values as not emitted")
        require(isolation.get("env_names_only") is True, "env reader marks names-only output")
        require(
            isolation.get("env_files_read_line_by_line") is True,
            "env reader marks line-by-line reads",
        )

        sys.path.insert(0, str(SKILL_DIR / "scripts"))
        from env_names import read_env_names

        api_payload = read_env_names(project)
        require(secret not in json.dumps(api_payload), "read_env_names keeps values out of the API result")
        require(
            names == {item["name"] for item in api_payload.get("env_declarations", [])},
            "CLI and read_env_names return the same names",
        )


# ---------------------------------------------------------------------------
# 2. SKILL.md contract text
# ---------------------------------------------------------------------------
def check_skill_contract() -> None:
    text = read(SKILL_MD)
    required = [
        ("Asking the user — use the host's question tool", "question-tool section"),
        ("vscode_askQuestions", "GitHub Copilot question tool is named"),
        ("AskUserQuestion", "Claude Code question tool is named"),
        ("Ask one decision per prompt", "one-decision-per-prompt rule"),
        ("Price intake — once per API type at onboarding, never before every run", "mandatory price question section"),
        ("price_discovery", "registry records the price answer"),
        ("Environment secret isolation", "env isolation section"),
        ("secret_isolation", "scan report records env isolation"),
        ("Install provenance and artifact integrity", "provenance section"),
        ("SHA-256 verified against the official `SHASUMS256.txt` values", "Node checksum claim"),
        ("npm install --ignore-scripts", "npm lifecycle scripts are disabled"),
        ("https://nodejs.org/dist/v22.14.0/", "Node download source is named"),
        ("Never request a secret value through the question tool or chat", "no-secrets-in-chat rule"),
        ("before the first execution", "price question timing"),
        ("If a later scan discovers a new API type, ask that type once", "new API type price question"),
        ("use_host_question_tool_when_available", "question-tool policy flag"),
        ("ask_price_once_per_api_type_after_first_scan", "price policy flag"),
        ("isolate_env_values_from_agent_context", "env isolation policy flag"),
        ("mock_fixture.py preflight", "fixture preflight instruction"),
        ("mock_fixture.py save", "fixture save instruction"),
        ("mock_fixture_status", "fixture status field"),
        ("never_repeat_verification_call_after_fixture_save_failure", "no-recall policy flag"),
        ("pythonw.exe", "windowless dashboard interpreter"),
        ("CREATE_NO_WINDOW", "windowless dashboard creation flag"),
        ("start_new_session", "POSIX detached dashboard session"),
        ("ENV FILE ACCESS — NAMES ONLY THROUGH THE SKILL FUNCTION", "top env-reader gate"),
        ("env_names.py", "approved env reader CLI is named"),
        ("read_env_names", "approved env reader function is named"),
        ("PAID API CODE CHANGE GATE — WARN, CONFIRM, THEN EDIT", "top paid-API edit gate"),
        ("large-scale worthless duplicate calls", "no-waste confirmation wording"),
        ("paid_api_edit_confirmations", "paid-API edit decisions are recorded"),
        ("run only that copy", "risky runs use the temporary copy"),
        ("INSTALL MODE GATE — ASK BEFORE INITIALIZATION", "top install-mode gate"),
        ("install_mode: policy-only", "policy-only mode is recorded"),
        ("install_mode.py apply --root . --mode policy-only --json", "policy-only helper is named"),
        ("AGENT TOOL-CALLING LOOP GATE — LIMIT EVERY PAID TOOL", "top tool-loop gate"),
        ("paid_call_without_limit_count", "tool-loop summary field is named"),
        ("MAX_TOOL_CALLS_PER_EXECUTION", "tool-call cap constant is named"),
        ("TOOL_BUDGET_EXIT_CODE", "tool-call exit code is named"),
        ("tool_call_counter.py", "tool-call monitor template is named"),
        ("stopWhen: stepCountIs", "Vercel AI SDK limit shape is named"),
        ("Agent tool-calling loop scan and monitor", "tool-loop section"),
        ("request_limit", "Pydantic AI request limit is named"),
        ("PRICE LIFECYCLE GATE — ASK ONCE, STORE LOCALLY, UPDATE FROM THE USER", "top price-lifecycle gate"),
        ("DUAL-CHANNEL MANDATE — ALWAYS SCAN API CALLS AND AGENT TOOL CALLING TOGETHER", "top dual-channel gate"),
        ("DASHBOARD SOURCE MODEL GATE — SEPARATE API CALLS FROM LLM TOOL CALLS, FOCUS FIRST", "top dashboard source gate"),
        ("TOOL → API BILLING GATE — ASK FOR EVERY TOOL'S BACKING API, THEN ITS PRICE", "top tool-billing gate"),
        ("Tool billing — ask for every tool in every LLM tool loop", "tool-billing section"),
        ("Tool billing questions — mandatory for every tool in every tool loop", "tool-billing question gate"),
        ("tool_billing_checks", "per-tool billing answers are recorded"),
        ("tool_billing.py", "per-tool billing helper is named"),
        ("gaps --root . --json", "tool_billing gaps command is shown"),
        ("tool_billing_gaps", "dashboard exposes unanswered tool billing"),
        ("block_run_when_tool_billing_unanswered", "unanswered tool billing blocks the run"),
        ("Risk-point definition — count the place, once.", "tool-call risk-point definition"),
        ("Dashboard views, sources and run focus", "dashboard source/focus section"),
        ("Adapting the scanners and dashboard to a project", "scanner/template adaptation section"),
        ("run_focus", "run focus is recorded in the registry"),
        ("additional_call_sites", "registry lists every API call site"),
        ("Scan channels — always API calls and agent tool calling", "dual-channel section"),
        ("Price lifecycle — ask once, store locally, update from the user", "price lifecycle section"),
        ("price_book.py", "price book helper is named"),
        ("Never search, browse, or infer a price", "no price search rule"),
        ("recommend that the user ask the project manager/owner", "unknown-price recommendation"),
        ("The close-out must also re-assert the six strengthened standing rules", "end-of-skill reinforcement"),
    ]
    for needle, label in required:
        require(needle in text, f"SKILL.md: {label}")
    require(
        "Never open or read `.env` files" in text,
        "SKILL.md: non-negotiable rule forbids opening env files",
    )
    require(
        "Do not open `.env` or `.env.*` yourself and never" in text,
        "SKILL.md: discovery section forbids direct .env reads",
    )
    tail = text[text.index("## 12. Final memory assertion"):]
    require("env_names.py" in tail, "SKILL.md end: names-only env reader is re-asserted")
    require(
        "paid_api_edit_confirmations" in tail,
        "SKILL.md end: paid-API edit gate is re-asserted",
    )
    memory_block = text[
        text.index("<!-- api-call-guardrail:begin -->"):text.index("<!-- api-call-guardrail:end -->")
    ]
    require("env_names.py" in memory_block, "project memory block: names-only env reader rule")
    require(
        "Paid API code change gate" in memory_block,
        "project memory block: paid-API edit gate rule",
    )
    require("install_mode: full" in memory_block, "project memory block: install mode is recorded")
    require("Agent tool-loop limit" in memory_block, "project memory block: tool-loop limit rule")
    require("tool_call_counter.py" in memory_block, "project memory block: tool-call monitor rule")
    require("Scan both channels, always" in memory_block, "project memory block: dual-channel rule")
    require("Price lifecycle" in memory_block, "project memory block: price lifecycle rule")
    require("price_book.py" in memory_block, "project memory block: price book helper")
    require(
        "Dashboard sources and run focus" in memory_block,
        "project memory block: dashboard source model rule",
    )
    require(
        "one risk point per place" in text,
        "SKILL.md: one risk point per tools place is stated",
    )


# ---------------------------------------------------------------------------
# 3. Installer provenance and version mirrors
# ---------------------------------------------------------------------------
def check_policy_reference() -> None:
    """The policy-only source must be a standalone project standard."""
    require(POLICY_MD.is_file(), "policy reference file exists")
    text = read(POLICY_MD)
    begin = "<!-- api-call-guardrail:begin -->"
    end = "<!-- api-call-guardrail:end -->"
    require(text.count(begin) == 1 and text.count(end) == 1, "policy reference has one marker pair")
    block = text[text.index(begin):text.index(end)]
    for needle, label in (
        ("# Billable API calls and LLM tool calling — project standard", "policy title"),
        ("At most 100 API attempts per execution", "API attempt ceiling"),
        ("At most 100 tool calls per execution", "tool-call ceiling"),
        ("exit code **101**", "API ceiling exit code"),
        ("exit code **102**", "tool ceiling exit code"),
        ("Before any execution", "pre-run estimate and approval rules"),
        ("Development and testing workflow", "development and testing workflow"),
        ("### Deviations", "deviation gate"),
        ("Bounds and loop discipline", "bound rules"),
        ("LLM tool calling", "tool-calling section"),
        ("Waste prevention", "waste rules"),
        ("Testing and development traffic", "test traffic rules"),
        ("Secrets", "secret rules"),
        ("Price and cost", "price rules"),
        ("Counting and reporting", "counting rules"),
        ("Review checklist", "review checklist"),
        ("Prohibited patterns", "prohibited patterns"),
    ):
        require(needle in block, f"policy reference: {label}")
    for forbidden, label in (
        ("scan_api_calls.py", "orchestrator script"),
        ("setup_scan_tools.py", "setup script"),
        ("tool_call_counter", "tool counter"),
        ("price_book.py", "price book script"),
        ("dashboard_template.py", "dashboard script"),
        (".api-guardrail", "guardrail directory"),
        ("install_mode", "install-mode helper"),
        ("/api/state", "dashboard endpoint"),
    ):
        require(forbidden not in block, f"policy reference has no {label}")


# ---------------------------------------------------------------------------
# 4. Installer provenance and version mirrors
# ---------------------------------------------------------------------------
def check_installer_and_versions() -> None:
    setup = read(SETUP)
    require("NODE_ARCHIVE_SHA256 = {" in setup, "installer pins Node archive hashes")
    for digest in (
        "55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217",
        "69b09dba5c8dcb05c4e4273a4340db1005abeafe3927efda2bc5b249e80437ec",
        "6698587713ab565a94a360e091df9f6d91c8fadda6d00f0cf6526e9b40bed250",
    ):
        require(digest in setup, f"installer contains Node hash {digest[:12]}…")
    require("sha256_file(archive)" in setup, "installer computes the archive SHA-256")
    require("checksum mismatch" in setup.lower(), "installer fails on a checksum mismatch")
    require("--ignore-scripts" in setup, "installer disables npm lifecycle scripts")
    require("provenance" in setup, "status output records provenance")
    pins = [
        pin
        for pin in re.findall(r"^([A-Z][A-Z0-9_]+_VERSION) = ", setup, re.MULTILINE)
        if pin != "NODE_RUNTIME_VERSION"
    ]
    require(
        pins == ["SEMGREP_VERSION", "TYPESCRIPT_VERSION"],
        "installer pins exactly the Semgrep and TypeScript versions",
        str(pins),
    )
    require("check_typescript" in setup, "installer checks the TypeScript parser")

    orchestrator = read(SKILL_DIR / "scripts" / "scan_api_calls.py")
    require(
        "\"module_dependencies\"" not in orchestrator,
        "orchestrator emits no module-graph fields",
    )

    version = declared_version()
    require(
        version == json.loads(read(PACKAGE))["version"],
        "package.json version matches SKILL.md",
    )
    marketplace = json.loads(read(MARKETPLACE))
    require(
        marketplace["metadata"]["version"] == version,
        "marketplace metadata version matches",
    )
    require(
        marketplace["plugins"][0]["version"] == version,
        "marketplace plugin version matches",
    )
    require(
        f"api-call-guardrail/{version}" in read(DASHBOARD),
        "dashboard server_version matches",
    )
    require(
        f"## What the skill does — v{version}" in read(README),
        "README release heading matches",
    )
    require(
        f'"installed_version": "{version}"' in read(SKILL_MD),
        "registry example uses the current version",
    )


# ---------------------------------------------------------------------------
# 4. Registry example and scanner/orchestrator isolation metadata
# ---------------------------------------------------------------------------
def check_registry_example() -> None:
    text = read(SKILL_MD)
    blocks = re.findall(r"```json\n(.*?)\n```", text, re.DOTALL)
    registry = None
    for block in blocks:
        try:
            candidate = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and "api_calls" in candidate and "policy" in candidate:
            registry = candidate
            break
    require(registry is not None, "SKILL.md registry example parses as JSON")
    for call in registry["api_calls"]:
        require(
            "price_discovery" in call,
            f"registry example records price_discovery for {call.get('type')}",
        )
    policy = registry["policy"]
    for key in (
        "ask_price_once_per_api_type_after_first_scan",
        "price_question_required_after_initial_scan",
        "use_host_question_tool_when_available",
        "never_request_secrets_in_chat",
        "isolate_env_values_from_agent_context",
        "use_skill_env_name_reader",
        "warn_before_paid_api_code_edit",
        "confirm_no_wasteful_repeat_before_paid_api_edit",
        "run_risky_paid_api_code_in_temp_copy",
        "post_run_report_original_paid_api_risk",
        "preflight_mock_fixture_before_production_call",
        "atomic_fixture_write_with_fallback",
        "record_verification_call_even_if_fixture_save_fails",
        "never_repeat_verification_call_after_fixture_save_failure",
        "ask_install_mode_before_initialization",
        "record_install_mode_in_project_memory",
        "agent_tool_call_scan_required",
        "require_bounded_tool_loops_for_paid_tools",
        "tool_budget_cannot_be_raised",
        "scan_api_calls_always",
        "scan_agent_tool_calling_always",
        "manual_exploration_when_scanner_ambiguous",
        "never_trust_scanner_alone",
        "price_intake_once_at_onboarding",
        "never_ask_price_before_every_run",
        "update_price_from_user_conversation",
        "recommend_project_owner_on_first_unknown_price",
        "never_search_or_browse_for_prices",
        "force_unknown_when_user_does_not_know",
        "store_prices_in_project_registry_json",
    ):
        require(policy.get(key) is True, f"registry policy sets {key}")
    require(
        policy.get("max_tool_calls_per_execution") == 100,
        "registry policy sets the 100-tool-call cap",
    )
    require(
        policy.get("tool_budget_exit_code") == 102,
        "registry policy sets the tool-call exit code",
    )
    require(
        isinstance(registry.get("agent_tool_calls"), list) and registry["agent_tool_calls"],
        "registry example records agent tool-loop findings",
    )
    require(
        registry["scan"].get("agent_tool_paid_without_limit") == 0,
        "registry example records zero paid tools without a limit",
    )
    require(
        policy.get("classify_project_before_scanning") is False,
        "registry policy disables project classification",
    )
    require(
        "project_classification" not in registry,
        "registry example has no project classification block",
    )
    require(
        isinstance(registry["api_calls"][0].get("price_history"), list)
        and registry["api_calls"][0]["price_history"],
        "registry example records price history",
    )
    require(
        registry["api_calls"][1].get("price_discovery", {}).get("recommended_ask_project_owner") is True,
        "registry example recommends the project owner for an unknown price",
    )
    require(
        registry["api_calls"][0].get("price_discovery", {}).get("source") == "user",
        "registry example marks prices as user-supplied",
    )
    require(
        registry["keys"][0]["production_decision"].get("mock_fixture_status") == "not_saved",
        "registry example records mock_fixture_status",
    )
    require(
        registry["paid_api_edit_confirmations"][0].get("decision")
        == "confirmed_no_large_scale_duplicate_calls",
        "registry example records a paid-API edit confirmation",
    )
    require(
        "skill_update" in registry,
        "registry example keeps the skill_update block",
    )

    orchestrator = read(SKILL_DIR / "scripts" / "scan_api_calls.py")
    require("SECRET_ISOLATION = {" in orchestrator, "orchestrator defines secret isolation")
    require(
        orchestrator.count('"secret_isolation": dict(SECRET_ISOLATION)') >= 2,
        "orchestrator attaches isolation metadata to full and empty reports",
    )
    require(
        "env_file_contents_in_report" in orchestrator,
        "orchestrator marks env file contents as excluded",
    )
    node_scanner = read(SKILL_DIR / "scripts" / "api_call_scanner.mjs")
    require(
        "secret_isolation: {" in node_scanner,
        "TypeScript scanner marks env values as not emitted",
    )
    fixture = read(SKILL_DIR / "scripts" / "mock_fixture.py")
    require(
        (SKILL_DIR / "scripts" / "mock_fixture.py").is_file(),
        "mock fixture helper is shipped",
    )
    require(
        "except OSError:\n                            pass" in fixture,
        "directory fsync is best-effort on POSIX",
    )
    dashboard_source = read(DASHBOARD)
    require(
        "ProxyHandler({})" in dashboard_source and "LOCAL_OPENER.open" in dashboard_source,
        "dashboard health probes bypass HTTP proxies",
    )
    require(
        "DEFAULT_SELF_TEST_PORT = 8788" in dashboard_source,
        "self-test dashboard has a stable dedicated port",
    )
    require(
        'allow_reuse_address = os.name != "nt"' in dashboard_source,
        "Windows does not allow duplicate dashboard port binding",
    )
    require(
        "setInterval(load,3000)" in dashboard_source,
        "dashboard page auto-refreshes",
    )


# ---------------------------------------------------------------------------
# 5. Mock fixtures: preflight, sanitize, atomic save, fallback
# ---------------------------------------------------------------------------
def check_mock_fixture_helper() -> None:
    helper = SKILL_DIR / "scripts" / "mock_fixture.py"
    secret = "sk-live-FIXTURE-SECRET-1234567890"
    payload = {
        "api_key": secret,
        "headers": {"Authorization": f"Bearer {secret}"},
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        "items": [{"id": 1, "text": "ok"}],
    }
    with tempfile.TemporaryDirectory(prefix="acg-fixture-e2e-") as temporary:
        root = Path(temporary)
        source = root / "raw-response.json"
        source.write_text(json.dumps(payload), encoding="utf-8")

        preflight = subprocess.run(
            [sys.executable, str(helper), "preflight", "--root", str(root)],
            text=True, capture_output=True, check=False,
        )
        require(preflight.returncode == 0, "mock fixture preflight exits 0", preflight.stderr[-800:])
        details = json.loads(preflight.stdout)
        require(details.get("status") == "ok", "mock fixture preflight reports a writable destination")

        saved = subprocess.run(
            [sys.executable, str(helper), "save", "--root", str(root),
             "--name", "chat-verification.json", "--input", str(source), "--sanitize"],
            text=True, capture_output=True, check=False,
        )
        require(saved.returncode == 0, "mock fixture save exits 0", saved.stderr[-800:])
        result = json.loads(saved.stdout)
        target = Path(result["path"])
        require(result.get("status") == "saved", "mock fixture save reports saved")
        require(target.is_file(), "mock fixture file exists")
        require("mocks" in target.parts, "mock fixture lands in a mocks directory")
        stored_text = target.read_text(encoding="utf-8")
        stored = json.loads(stored_text)
        require(secret not in stored_text, "fixture save redacts the secret value")
        require(stored["api_key"] == "<redacted>", "fixture save redacts api_key")
        require(
            stored["headers"]["Authorization"] == "<redacted>",
            "fixture save redacts Authorization",
        )
        require(
            stored["usage"]["prompt_tokens"] == 12
            and stored["usage"]["completion_tokens"] == 3,
            "fixture sanitizer keeps token-usage fields",
        )

    # A blocked primary directory must fall back instead of failing the run.
    with tempfile.TemporaryDirectory(prefix="acg-fixture-fallback-") as temporary:
        root = Path(temporary)
        (root / ".api-guardrail").mkdir()
        (root / ".api-guardrail" / "mocks").write_text("blocked", encoding="utf-8")
        source = root / "raw.json"
        source.write_text(json.dumps(payload), encoding="utf-8")
        saved = subprocess.run(
            [sys.executable, str(helper), "save", "--root", str(root),
             "--name", "chat.json", "--input", str(source), "--sanitize"],
            text=True, capture_output=True, check=False,
        )
        require(saved.returncode == 0, "mock fixture save falls back when the primary is blocked")
        result = json.loads(saved.stdout)
        require(result.get("fallback") is True, "fallback save is marked as a fallback")
        require(Path(result["path"]).is_file(), "fallback fixture file exists")

    # Path traversal is rejected.
    with tempfile.TemporaryDirectory(prefix="acg-fixture-name-") as temporary:
        root = Path(temporary)
        source = root / "raw.json"
        source.write_text("{\"ok\": true}", encoding="utf-8")
        bad = subprocess.run(
            [sys.executable, str(helper), "save", "--root", str(root),
             "--name", "../evil.json", "--input", str(source)],
            text=True, capture_output=True, check=False,
        )
        require(bad.returncode != 0, "mock fixture rejects path traversal names")


# ---------------------------------------------------------------------------
# 6. Dashboard --reuse must return instead of blocking the agent
# ---------------------------------------------------------------------------
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def health(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as response:
        return json.loads(response.read().decode("utf-8"))


def check_dashboard_nonblocking() -> None:
    dashboard = SKILL_DIR / "scripts" / "dashboard_template.py"
    env = os.environ.copy()
    env["API_GUARDRAIL_TEST_MODE"] = "1"
    with tempfile.TemporaryDirectory(prefix="acg-dash-e2e-") as temporary:
        root = Path(temporary)
        port = free_port()
        base = [sys.executable, str(dashboard), "--root", str(root), "--port", str(port)]
        try:
            started = time.monotonic()
            result = subprocess.run(
                [*base, "--reuse", "--no-open"],
                text=True, capture_output=True, env=env, timeout=30, check=False,
            )
            elapsed = time.monotonic() - started
            require(result.returncode == 0, "dashboard --reuse exits 0", result.stderr[-800:])
            require(
                elapsed < 15,
                "dashboard --reuse returns without blocking",
                f"took {elapsed:.1f}s",
            )
            require(
                "started in the background" in result.stdout,
                "dashboard reports a background start",
            )
            payload = health(port)
            require(bool(payload.get("ok")), "background dashboard answers health")
            require(isinstance(payload.get("pid"), int), "health exposes the dashboard PID")
            require(
                isinstance(payload.get("executable"), str) and payload["executable"],
                "health exposes the background interpreter",
            )
            if os.name == "nt":
                windowless = Path(sys.executable).with_name("pythonw.exe")
                if windowless.is_file():
                    require(
                        Path(payload["executable"]).name.lower() == "pythonw.exe",
                        "Windows background dashboard uses pythonw.exe",
                    )

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1) as response:
                response.read()
            payload = health(port)
            require(
                payload.get("page_connected") is True,
                "health reports a connected/refreshing page",
            )

            second_started = time.monotonic()
            second = subprocess.run(
                [*base, "--reuse", "--no-open"],
                text=True, capture_output=True, env=env, timeout=30, check=False,
            )
            require(second.returncode == 0, "second --reuse exits 0", second.stderr[-800:])
            require(
                "already open and refreshing" in second.stdout,
                "second --reuse refreshes instead of opening another tab",
            )
            require(
                time.monotonic() - second_started < 10,
                "second --reuse returns quickly",
            )
        finally:
            stop = subprocess.run(
                [*base, "--stop"],
                text=True, capture_output=True, env=env, timeout=30, check=False,
            )
            require(stop.returncode == 0, "dashboard --stop exits 0", stop.stderr[-800:])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                health(port)
            except OSError:
                break
            time.sleep(0.1)
        stopped = False
        try:
            health(port)
        except OSError:
            stopped = True
        require(stopped, "dashboard stops after --stop")


# ---------------------------------------------------------------------------
# 7. Old toolchain layouts are cleaned on upgrade
# ---------------------------------------------------------------------------
def check_node_toolchain_migration() -> None:
    sys.path.insert(0, str(SKILL_DIR / "scripts"))
    import setup_scan_tools

    with tempfile.TemporaryDirectory(prefix="acg-toolchain-migration-") as temporary:
        node_dir = Path(temporary) / "node"
        modules = node_dir / "node_modules"
        (modules / "typescript").mkdir(parents=True)
        (modules / "typescript" / "package.json").write_text(
            '{"version":"5.9.3"}', encoding="utf-8"
        )
        (modules / "old-engine").mkdir()
        (modules / "old-engine" / "package.json").write_text(
            '{"name":"old-engine"}', encoding="utf-8"
        )
        (modules / ".bin").mkdir()
        (modules / ".bin" / "old-cli.cmd").write_text("@echo off\n", encoding="utf-8")
        (node_dir / "package.json").write_text(
            json.dumps({"dependencies": {"old-engine": "1.0.0", "typescript": "5.9.3"}}),
            encoding="utf-8",
        )
        (node_dir / "package-lock.json").write_text(
            json.dumps({"packages": {"node_modules/old-engine": {}, "node_modules/typescript": {}}}),
            encoding="utf-8",
        )

        commands = []
        real_npm_for_node = setup_scan_tools.npm_for_node
        real_run = setup_scan_tools.run

        def fake_run(command, cwd=None):
            commands.append(list(command))
            if command[-1] == "--version":
                return subprocess.CompletedProcess(command, 0, "v26.13.0\n", "")
            (node_dir / "package-lock.json").write_text(
                json.dumps({"packages": {"node_modules/typescript": {}}}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0, "", "")

        try:
            setup_scan_tools.npm_for_node = lambda _: "fake-npm"
            setup_scan_tools.run = fake_run
            status = setup_scan_tools.install_typescript(node_dir.parent, "fake-node")
        finally:
            setup_scan_tools.npm_for_node = real_npm_for_node
            setup_scan_tools.run = real_run

        require(status["status"] == "ok", "toolchain migration reinstalls the pinned parser")
        require(not (modules / "old-engine").exists(), "toolchain migration removes the old engine")
        require(
            not (modules / ".bin" / "old-cli.cmd").exists(),
            "toolchain migration removes old engine shims",
        )
        dependencies = json.loads((node_dir / "package.json").read_text(encoding="utf-8"))["dependencies"]
        require(
            dependencies == {"typescript": "5.9.3"},
            "toolchain migration rewrites the manifest to the pinned parser",
            str(dependencies),
        )
        require(
            any("--ignore-scripts" in command for command in commands),
            "toolchain migration keeps npm lifecycle scripts disabled",
        )
        require(
            any("--save-exact" in command for command in commands),
            "toolchain migration pins the parser exactly",
        )
        require(
            any("typescript@5.9.3" in command for command in commands),
            "toolchain migration installs the pinned parser",
        )
        require(
            (node_dir / "package-lock.json").is_file(),
            "toolchain migration regenerates the lockfile",
        )

        install_calls = len([command for command in commands if command and command[0] == "fake-npm"])
        real_npm_for_node = setup_scan_tools.npm_for_node
        real_run = setup_scan_tools.run
        try:
            setup_scan_tools.npm_for_node = lambda _: "fake-npm"
            setup_scan_tools.run = fake_run
            setup_scan_tools.install_typescript(node_dir.parent, "fake-node")
        finally:
            setup_scan_tools.npm_for_node = real_npm_for_node
            setup_scan_tools.run = real_run
        require(
            len([command for command in commands if command and command[0] == "fake-npm"]) == install_calls,
            "second migration pass is a no-op",
            f"npm calls grew from {install_calls}",
        )


# ---------------------------------------------------------------------------
# 8. Install mode: policy-only block writer
# ---------------------------------------------------------------------------
BEGIN = "<!-- api-call-guardrail:begin -->"
END = "<!-- api-call-guardrail:end -->"


def run_json(command: list[str], cwd: Path | None = None) -> tuple[int, dict]:
    result = subprocess.run(
        command, text=True, capture_output=True, check=False,
        cwd=str(cwd) if cwd else None,
    )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        payload = {}
    return result.returncode, payload


def check_install_mode() -> None:
    with tempfile.TemporaryDirectory(prefix="acg-install-mode-") as temporary:
        project = Path(temporary)
        (project / "AGENTS.md").write_text(
            "# Project rules\n\nKeep this unrelated line.\n", encoding="utf-8"
        )
        code, payload = run_json([
            sys.executable, str(INSTALL_MODE), "apply", "--root", str(project),
            "--mode", "policy-only", "--json",
        ])
        require(code == 0, "install mode apply exits 0", str(payload))
        require(payload.get("mode") == "policy-only", "install mode apply records policy-only")
        require(payload.get("target") == "AGENTS.md", "install mode picks existing AGENTS.md")
        require(
            not (project / ".api-guardrail").exists(),
            "policy-only creates no .api-guardrail directory",
        )
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
        require("install_mode: policy-only" in text, "policy-only block records the mode")
        require("Keep this unrelated line." in text, "policy-only preserves unrelated content")
        require(text.count(BEGIN) == 1 and text.count(END) == 1, "policy-only writes one marked block")
        require(
            "Policy-only mode (advisory)" in text,
            "policy-only block explains that enforcement is not installed",
        )
        require(
            "# Billable API calls and LLM tool calling — project standard" in text,
            "policy-only block is the standalone project standard",
        )
        require(
            "At most 100 API attempts per execution" in text
            and "At most 100 tool calls per execution" in text,
            "policy-only block states both hard ceilings",
        )
        require(
            "scan_api_calls.py" not in text and "tool_call_counter" not in text,
            "policy-only block contains no skill or script instructions",
        )

        code, payload = run_json([
            sys.executable, str(INSTALL_MODE), "apply", "--root", str(project),
            "--mode", "policy-only", "--json",
        ])
        require(code == 0, "second policy-only apply exits 0")
        second = (project / "AGENTS.md").read_text(encoding="utf-8")
        require(second.count(BEGIN) == 1, "second policy-only apply is idempotent")
        require(
            len(re.findall(r"(?m)^install_mode: policy-only$", second)) == 1,
            "second policy-only apply keeps one mode line",
        )

        code, payload = run_json([
            sys.executable, str(INSTALL_MODE), "status", "--root", str(project), "--json",
        ])
        require(code == 0, "install mode status exits 0")
        require(payload.get("mode") == "policy-only", "install mode status reports policy-only")
        require(payload.get("target") == "AGENTS.md", "install mode status reports the target")

    # No existing agent markdown: never create one silently.
    with tempfile.TemporaryDirectory(prefix="acg-install-mode-none-") as temporary:
        project = Path(temporary)
        code, payload = run_json([
            sys.executable, str(INSTALL_MODE), "apply", "--root", str(project),
            "--mode", "policy-only", "--json",
        ])
        require(code == 3, "policy-only exits 3 when no agent markdown exists")
        require(payload.get("status") == "no-target", "policy-only reports no-target")
        require(not (project / "AGENTS.md").exists(), "policy-only does not create AGENTS.md")
        require(not (project / ".api-guardrail").exists(), "no-target creates no .api-guardrail")

    # An explicit target may be created.
    with tempfile.TemporaryDirectory(prefix="acg-install-mode-target-") as temporary:
        project = Path(temporary)
        code, payload = run_json([
            sys.executable, str(INSTALL_MODE), "apply", "--root", str(project),
            "--mode", "policy-only", "--target", "docs/agent-rules.md", "--json",
        ])
        require(code == 0, "explicit policy-only target exits 0")
        require(payload.get("created") is True, "explicit target is marked as created")
        target = project / "docs" / "agent-rules.md"
        require(target.is_file(), "explicit policy-only target file exists")
        require(
            "install_mode: policy-only" in target.read_text(encoding="utf-8"),
            "explicit target records policy-only",
        )


# ---------------------------------------------------------------------------
# 9. Agent tool-calling scanner
# ---------------------------------------------------------------------------
def check_agent_tool_scanner() -> None:
    with tempfile.TemporaryDirectory(prefix="acg-agent-tools-") as temporary:
        project = Path(temporary)
        source = project / "src"
        source.mkdir()
        (source / "agent.py").write_text(
            "import requests\n"
            "from openai import OpenAI\n\n"
            "client = OpenAI()\n\n"
            "def fetch_orders(order_id):\n"
            "    return requests.get(f'https://api.vendor.test/orders/{order_id}')\n\n"
            "TOOLS = [{'type': 'function', 'name': 'fetch_orders', 'function': fetch_orders}]\n\n"
            "def run_agent(prompt):\n"
            "    messages = [{'role': 'user', 'content': prompt}]\n"
            "    while True:\n"
            "        response = client.chat.completions.create(model='gpt-4o', messages=messages, tools=TOOLS)\n"
            "        message = response.choices[0].message\n"
            "        if not message.tool_calls:\n"
            "            return message.content\n"
            "        for call in message.tool_calls:\n"
            "            fetch_orders(call.function.arguments)\n",
            encoding="utf-8",
        )
        (source / "bounded_agent.py").write_text(
            "from langchain.agents import AgentExecutor, create_react_agent\n"
            "import requests\n\n"
            "def lookup(q):\n"
            "    return requests.get('https://api.vendor.test/search', params={'q': q})\n\n"
            "agent = create_react_agent(None, [], None)\n"
            "executor = AgentExecutor(agent=agent, tools=[lookup], max_iterations=5)\n"
            "result = executor.invoke({'input': 'x'})\n",
            encoding="utf-8",
        )
        (source / "anthropic_agent.py").write_text(
            "MAX_STEPS = 8\n\n"
            "def run_anthropic(client, tools, messages):\n"
            "    for _ in range(MAX_STEPS):\n"
            "        response = client.messages.create(model='claude', tools=tools, messages=messages)\n"
            "        if response.stop_reason != 'tool_use':\n"
            "            return response\n"
            "    return None\n",
            encoding="utf-8",
        )
        (source / "web_agent.ts").write_text(
            "import { generateText, tool, stepCountIs } from 'ai';\n"
            "import { openai } from '@ai-sdk/openai';\n"
            "export const fetchOrder = tool({\n"
            "  description: 'fetch an order',\n"
            "  execute: async ({ id }) => fetch(`https://api.vendor.test/orders/${id}`),\n"
            "});\n"
            "export async function runAgent() {\n"
            "  const result = await generateText({\n"
            "    model: openai('gpt-4o'),\n"
            "    tools: { fetchOrder },\n"
            "    stopWhen: stepCountIs(5),\n"
            "    prompt: 'hi',\n"
            "  });\n"
            "  return result;\n"
            "}\n",
            encoding="utf-8",
        )
        (source / "manual_agent.ts").write_text(
            "import OpenAI from 'openai';\n"
            "const openai = new OpenAI();\n"
            "const tools = [{ type: 'function', function: { name: 'fetchOrder' } }];\n"
            "export async function manualLoop(prompt: string) {\n"
            "  const messages: any[] = [{ role: 'user', content: prompt }];\n"
            "  while (true) {\n"
            "    const response = await openai.chat.completions.create({ model: 'gpt-4o', messages, tools });\n"
            "    const message = response.choices[0].message;\n"
            "    if (!message.tool_calls) return message.content;\n"
            "    for (const call of message.tool_calls) { await fetch('https://api.vendor.test/orders/' + call.id); }\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        # A hand-written agent that wraps the paid HTTP client and the model in
        # local helpers: no framework symbol and no dispatch-hint name appears in
        # the loop body. The loop is still an agent tool loop.
        (source / "wrapped_agent.py").write_text(
            "import json\n"
            "import os\n\n"
            "import requests\n\n"
            "def fetch_order_detail(order_id):\n"
            "    return requests.get(f'https://api.vendor.test/orders/{order_id}',\n"
            "                        headers={'Authorization': os.getenv('K')})\n\n"
            "def ask_model(messages, tools):\n"
            "    return requests.post('https://llm.vendor.test/v1/chat/completions',\n"
            "                         json={'messages': messages, 'tools': tools})\n\n"
            "TOOLS = [{'type': 'function', 'function': {'name': 'fetch_order_detail'}}]\n\n"
            "def run_agent(prompt):\n"
            "    messages = [{'role': 'user', 'content': prompt}]\n"
            "    while True:\n"
            "        payload = ask_model(messages, TOOLS)\n"
            "        message = payload['choices'][0]['message']\n"
            "        calls = message.get('tool_calls') or []\n"
            "        if not calls:\n"
            "            return message.get('content', '')\n"
            "        messages.append(message)\n"
            "        for call in calls:\n"
            "            args = json.loads(call['function']['arguments'])\n"
            "            result = fetch_order_detail(args['order_id'])\n"
            "            messages.append({'role': 'tool', 'tool_call_id': call['id'],\n"
            "                             'content': json.dumps(result)})\n",
            encoding="utf-8",
        )
        # A paginated paid batch job: no tool-calling signal, so it must NOT be
        # reported as an agent tool loop.
        (source / "batch_export.py").write_text(
            "import requests\n\n"
            "def export_all():\n"
            "    page = 1\n"
            "    rows = []\n"
            "    while True:\n"
            "        response = requests.get('https://api.vendor.test/orders',\n"
            "                                params={'page': page})\n"
            "        items = response.json().get('items', [])\n"
            "        if not items:\n"
            "            break\n"
            "        rows.extend(items)\n"
            "        page += 1\n"
            "    return rows\n",
            encoding="utf-8",
        )
        # Regression for the reported false positives: one while-True agent loop
        # with a tools= list, an inner for-over-tool_calls loop, a run_tool()
        # dispatcher call, and unrelated dict data that must never become tools.
        (source / "wrapped_data_agent.py").write_text(
            "import json\n\n"
            "from openai import OpenAI\n\n"
            "client = OpenAI()\n"
            "PAID_API_PRICE_PER_CALL_USD = 0.05\n"
            "paid_api_calls = 0\n\n"
            "def get_paid_weather(city):\n"
            "    global paid_api_calls\n"
            "    paid_api_calls += 1\n"
            "    fake_weather = {'Paris': {'c': 14}, 'Tokyo': {'c': 21}}\n"
            "    data = fake_weather.get(city, {'c': 0})\n"
            "    return {'city': city, 'temperature_c': data['c'],\n"
            "            'billed_usd': PAID_API_PRICE_PER_CALL_USD}\n\n"
            "TOOLS = [\n"
            "    {'type': 'function', 'function': {'name': 'get_paid_weather'}},\n"
            "]\n\n"
            "def run_tool(tool_call):\n"
            "    return json.dumps(get_paid_weather('Paris'))\n\n"
            "messages = [{'role': 'user', 'content': 'weather?'}]\n\n"
            "while True:\n"
            "    completion = client.chat.completions.create(\n"
            "        model='m', messages=messages, tools=TOOLS)\n"
            "    message = completion.choices[0].message\n"
            "    if not message.tool_calls:\n"
            "        break\n"
            "    for tool_call in message.tool_calls:\n"
            "        messages.append({'role': 'tool', 'tool_call_id': tool_call.id,\n"
            "                         'content': run_tool(tool_call)})\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [sys.executable, str(AGENT_TOOL_SCANNER), "--root", str(project), "--json"],
            text=True, capture_output=True, check=False,
        )
        require(result.returncode == 0, "agent tool scanner exits 0", result.stderr[-800:])
        report = json.loads(result.stdout)
        summary = report["summary"]
        require(report["status"] == "ok", "agent tool scanner reports ok")
        require(summary["site_count"] >= 4, "agent tool scanner finds every loop")
        require(summary["unbounded_count"] >= 2, "agent tool scanner finds unbounded loops")
        require(
            summary["paid_call_without_limit_count"] >= 2,
            "agent tool scanner finds paid calls without a limit",
        )
        require(summary["tool_definition_count"] >= 3, "agent tool scanner resolves tool definitions")
        require(summary["paid_tool_count"] >= 3, "agent tool scanner marks paid tool handlers")
        require(
            "openai-chat-completions" in summary["frameworks"],
            "agent tool scanner recognizes OpenAI Chat Completions",
        )
        require(
            "vercel-ai-sdk" in summary["frameworks"],
            "agent tool scanner recognizes the Vercel AI SDK",
        )
        unchecked = [
            site for site in report["sites"]
            if site.get("file_display", "").endswith("agent.py")
        ]
        require(bool(unchecked), "agent tool scanner reports the OpenAI loop")
        require(
            unchecked[0]["limit"]["status"] == "unbounded",
            "OpenAI while-true loop is unbounded",
            str(unchecked[0].get("limit")),
        )
        require(unchecked[0]["risk"] == "CRITICAL", "unbounded paid loop is CRITICAL")
        bounded = [
            site for site in report["sites"]
            if site.get("file_display", "").endswith("bounded_agent.py")
        ]
        require(bool(bounded), "agent tool scanner reports the AgentExecutor loop")
        require(
            bounded[0]["limit"]["status"] == "bounded",
            "AgentExecutor max_iterations is a bounded limit",
        )
        require(
            any(
                site.get("file_display", "").endswith("anthropic_agent.py")
                and site["limit"]["status"] == "bounded-by-loop"
                for site in report["sites"]
            ),
            "range(MAX_STEPS) is a bounded-by-loop limit",
        )
        wrapped = [
            site for site in report["sites"]
            if site.get("file_display", "").endswith("wrapped_agent.py")
        ]
        require(len(wrapped) == 1, "hand-written wrapper loop is one site", str(len(wrapped)))
        require(
            wrapped[0].get("handwritten") is True
            and wrapped[0].get("framework") == "hand-written-tool-loop",
            "hand-written wrapper loop is labelled as such",
            str(wrapped[0].get("framework")),
        )
        require(
            wrapped[0]["limit"]["status"] == "unbounded"
            and wrapped[0]["risk"] == "CRITICAL",
            "hand-written wrapper loop is unbounded and CRITICAL",
            str(wrapped[0].get("limit")),
        )
        require(
            any(
                tool.get("name") == "fetch_order_detail"
                for tool in wrapped[0].get("paid_tools_only") or []
            ),
            "hand-written wrapper loop keeps its paid tool",
        )
        require(
            not any(
                site.get("file_display", "").endswith("batch_export.py")
                for site in report["sites"]
            ),
            "a paginated paid batch loop is not an agent tool loop",
        )
        data_agent = [
            site for site in report["sites"]
            if site.get("file_display", "").endswith("wrapped_data_agent.py")
        ]
        require(
            len(data_agent) == 1,
            "one tools= agent loop with an inner dispatch loop is one risk point",
            str([(site.get("line"), site.get("end_line")) for site in data_agent]),
        )
        require(
            any(
                tool.get("name") == "get_paid_weather"
                for tool in data_agent[0].get("paid_tools_only") or []
            ),
            "a handler that tracks billing is a paid API tool",
            str(data_agent[0].get("paid_tools_only")),
        )
        fake_tools = {
            tool.get("name")
            for tool in report["tool_definitions"]
            if tool.get("file_display", "").endswith("wrapped_data_agent.py")
        }
        require(
            fake_tools == {"get_paid_weather"},
            "plain data dict entries are never reported as tools",
            str(sorted(fake_tools)),
        )
        require(
            summary["risk_point_count"] == summary["paid_call_without_limit_count"],
            "the summary exposes the risk-point count",
        )
        duplicates = [
            (tool.get("name"), tool.get("file_display"))
            for tool in report["tool_definitions"]
            if tool.get("file_display", "").endswith("wrapped_agent.py")
        ]
        require(
            len(duplicates) == len(set(duplicates)),
            "tool definitions are de-duplicated",
            str(duplicates),
        )
        isolation = report.get("secret_isolation") or {}
        require(isolation.get("env_values_emitted") is False, "tool scanner emits no env values")
        require(isolation.get("scan_network_access") is False, "tool scanner makes no network calls")


# ---------------------------------------------------------------------------
# 10. Tool-call runtime monitor: 100 tool calls, exit 102, separate ledger
# ---------------------------------------------------------------------------
def check_tool_call_counter() -> None:
    with tempfile.TemporaryDirectory(prefix="acg-tool-counter-") as temporary:
        project = Path(temporary)
        script = project / "run_tools.py"
        script.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(SKILL_DIR / 'scripts')!r})\n"
            "from tool_call_counter import record_tool_call\n"
            "for _ in range(250):\n"
            "    record_tool_call('fetch_orders')\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["API_GUARDRAIL_ROOT"] = str(project)
        env.pop("API_GUARDRAIL_SELF_TEST", None)
        result = subprocess.run(
            [sys.executable, str(script)], text=True, capture_output=True,
            env=env, check=False,
        )
        require(result.returncode == 102, "Python tool counter exits 102", result.stderr[-800:])
        require(
            "API-GUARDRAIL TOOL HARD STOP" in result.stderr,
            "Python tool counter writes the hard-stop message",
        )
        daily = project / ".api-guardrail" / "daily"
        tool_files = list(daily.glob("*.tools.jsonl"))
        require(len(tool_files) == 1, "Python tool counter writes one tool ledger")
        rows = [
            json.loads(line)
            for line in tool_files[0].read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        require(len(rows) == 100, "Python tool counter records exactly 100 calls")
        require(all(row.get("kind") == "tool" for row in rows), "tool ledger rows are tool rows")
        require(
            all(row.get("tool") == "fetch_orders" for row in rows),
            "tool ledger records the tool name",
        )
        api_ledger = tool_files[0].with_name(tool_files[0].name.replace(".tools.jsonl", ".jsonl"))
        require(not api_ledger.exists(), "tool calls do not create an API ledger")

        if NODE:
            node_script = project / "run_tools.mjs"
            node_script.write_text(
                f"import {{ recordToolCall }} from {json.dumps(TOOL_COUNTER_MJS.as_uri())};\n"
                "for (let i = 0; i < 250; i += 1) recordToolCall('fetch_orders');\n",
                encoding="utf-8",
            )
            with tempfile.TemporaryDirectory(prefix="acg-tool-counter-node-") as node_tmp:
                node_project = Path(node_tmp)
                node_env = os.environ.copy()
                node_env["API_GUARDRAIL_ROOT"] = str(node_project)
                node_env.pop("API_GUARDRAIL_SELF_TEST", None)
                node_result = subprocess.run(
                    [NODE, str(node_script)], text=True, capture_output=True,
                    env=node_env, check=False,
                )
                require(
                    node_result.returncode == 102,
                    "Node tool counter exits 102",
                    node_result.stderr[-800:],
                )
                require(
                    "API-GUARDRAIL TOOL HARD STOP" in node_result.stderr,
                    "Node tool counter writes the hard-stop message",
                )
                node_tools = list((node_project / ".api-guardrail" / "daily").glob("*.tools.jsonl"))
                require(len(node_tools) == 1, "Node tool counter writes one tool ledger")
                node_rows = [
                    json.loads(line)
                    for line in node_tools[0].read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                require(len(node_rows) == 100, "Node tool counter records exactly 100 calls")

        total = subprocess.run(
            [sys.executable, str(TOOL_COUNTER_PY), "total", "--root", str(project), "--json"],
            text=True, capture_output=True, check=False,
            env=env,
        )
        require(total.returncode == 0, "tool counter total exits 0")
        payload = json.loads(total.stdout)
        require(payload.get("total") == 100, "tool counter total reads 100 calls")
        require(payload.get("tools", {}).get("fetch_orders") == 100, "tool counter groups by tool")


# ---------------------------------------------------------------------------
# 11. User-supplied price book: once, stored, updatable, unknown recommendation
# ---------------------------------------------------------------------------
def check_price_book() -> None:
    price_book = SKILL_DIR / "scripts" / "price_book.py"
    with tempfile.TemporaryDirectory(prefix="acg-price-book-") as temporary:
        project = Path(temporary)
        registry_dir = project / ".api-guardrail"
        registry_dir.mkdir()
        registry = {
            "version": 1,
            "keys": [],
            "api_calls": [
                {"type": "vendor::order_detail", "pricing_mode": "per_call", "price": None},
                {"type": "llm::chat_completion", "pricing_mode": "llm_tokens", "price": None},
            ],
            "policy": {},
        }
        (registry_dir / "registry.json").write_text(json.dumps(registry), encoding="utf-8")

        code, payload = run_json([
            sys.executable, str(price_book), "set", "--root", str(project),
            "--type", "vendor::order_detail", "--amount", "0.12", "--unit", "CNY", "--json",
        ])
        require(code == 0, "price book set per-call exits 0", str(payload))
        require(payload.get("price", {}).get("amount") == 0.12, "price book stores the per-call amount")
        require(payload.get("price", {}).get("unit") == "CNY", "price book stores the unit")
        require(
            payload.get("price_discovery", {}).get("source") == "user",
            "price book marks the price as user-supplied",
        )
        require(payload.get("price_history_count") == 1, "price book records the first price history row")

        code, payload = run_json([
            sys.executable, str(price_book), "set", "--root", str(project),
            "--type", "llm::chat_completion", "--mode", "llm_tokens", "--unit", "USD",
            "--input-per-million", "0.5", "--output-per-million", "1.5", "--json",
        ])
        require(code == 0, "price book set token price exits 0", str(payload))
        require(
            payload.get("price", {}).get("input_per_million") == 0.5
            and payload.get("price", {}).get("output_per_million") == 1.5,
            "price book stores both token rates",
        )
        require(payload.get("pricing_mode") == "llm_tokens", "price book records llm_tokens mode")

        code, payload = run_json([
            sys.executable, str(price_book), "unknown", "--root", str(project),
            "--type", "vendor::order_detail", "--json",
        ])
        require(code == 0, "price book unknown exits 0", str(payload))
        require(payload.get("price") is None, "price book clears an unknown price")
        discovery = payload.get("price_discovery") or {}
        require(discovery.get("response") == "unknown", "price book records the unknown response")
        require(discovery.get("price_known") is False, "price book marks the unknown price as unknown")
        require(
            discovery.get("recommended_ask_project_owner") is True,
            "price book recommends the project manager/owner",
        )
        require("project manager/owner" in str(payload.get("next_step") or ""), "price book explains the next step")

        code, payload = run_json([
            sys.executable, str(price_book), "set", "--root", str(project),
            "--type", "vendor::order_detail", "--amount", "0.15", "--unit", "CNY", "--json",
        ])
        require(code == 0, "price book update exits 0", str(payload))
        require(payload.get("price", {}).get("amount") == 0.15, "price book updates the amount")
        require(payload.get("price_history_count") == 3, "price book keeps price history")
        require(
            payload.get("price_discovery", {}).get("recommended_ask_project_owner") is False,
            "price book clears the recommendation after a supplied price",
        )

        code, payload = run_json([
            sys.executable, str(price_book), "show", "--root", str(project), "--json",
        ])
        require(code == 0, "price book show exits 0", str(payload))
        types = {item["type"]: item for item in payload.get("api_types", [])}
        require(types["vendor::order_detail"]["price"]["amount"] == 0.15, "price book show returns the latest price")
        require(types["llm::chat_completion"]["price_history_count"] == 1, "price book show keeps token price history")

        code, _ = run_json([
            sys.executable, str(price_book), "set", "--root", str(project),
            "--type", "vendor::order_detail", "--amount", "-1", "--unit", "CNY", "--json",
        ])
        require(code == 2, "price book rejects a negative price")
        code, _ = run_json([
            sys.executable, str(price_book), "set", "--root", str(project),
            "--type", "missing::type", "--amount", "1", "--unit", "CNY", "--json",
        ])
        require(code == 3, "price book rejects an unknown API type")
        stored = json.loads((registry_dir / "registry.json").read_text(encoding="utf-8-sig"))
        require(len(stored["api_calls"][0]["price_history"]) == 3, "price book history survives validation errors")


# ---------------------------------------------------------------------------
# 12. Orchestrator/dashboard wiring for the new channel
# ---------------------------------------------------------------------------
def check_new_channel_wiring() -> None:
    orchestrator = read(SKILL_DIR / "scripts" / "scan_api_calls.py")
    require(
        "agent_tool_scanner.py" in orchestrator,
        "orchestrator invokes the agent tool scanner",
    )
    require(
        '"agent_tool_calls"' in orchestrator,
        "orchestrator writes the agent_tool_calls report block",
    )
    require(
        "agent_tool_paid_without_limit" in orchestrator,
        "registry scan state includes paid tools without a limit",
    )
    dashboard = read(DASHBOARD)
    require("tool_ledger_path" in dashboard, "dashboard has a separate tool ledger path")
    require("read_tool_usage" in dashboard, "dashboard reads tool usage")
    require("agent_tool_scan" in dashboard, "dashboard exposes the tool-loop scan")
    require("role=\"tablist\"" in dashboard, "dashboard has a unified tab list")
    require("id=\"tab-tools\"" in dashboard, "dashboard has the LLM tool calls tab")
    require("LLM tool calls" in dashboard, "dashboard names the LLM tool calls tab")
    require("data-tool-tab" not in dashboard, "API rows do not nest the tool view")
    require("tool_calls_applicable" not in dashboard, "API rows carry no tool-call fields")
    require("api_sites" in dashboard, "dashboard builds per-source API rows")
    require("run_focus" in dashboard, "dashboard reads the recorded run focus")
    require("focus_active" in dashboard, "dashboard exposes the run-focus state")
    require("tool_risk_points" in dashboard, "dashboard exposes the LLM tool-call risk points")
    require("tool_billing_checks" in dashboard, "dashboard reads per-tool billing answers")
    require("tool_billing_gaps" in dashboard, "dashboard exposes unanswered tool billing")
    require("Backing API billing" in dashboard, "tool card shows the backing API billing")
    require("Agent tool-call loop scan" not in dashboard, "tool calls are not a separate dashboard panel")
    require("exit 102" in dashboard, "dashboard states the tool-call exit code")
    require(
        '"agent_tool_calls": agent_tool_raw if isinstance(agent_tool_raw, list) else []' in dashboard,
        "dashboard reads agent_tool_calls from the registry",
    )
    require("manual_findings" in dashboard, "dashboard counts manual tool-loop findings")
    require("manual code review" in dashboard, "dashboard labels manual tool-loop findings")


def check_manual_tool_finding_reaches_dashboard() -> None:
    """A manual (agent-explored) tool loop must reach the dashboard sub-tab."""
    import importlib.util

    with tempfile.TemporaryDirectory(prefix="acg-manual-") as temp_dir:
        root = Path(temp_dir)
        (root / ".api-guardrail").mkdir(parents=True)
        registry = {
            "version": 1,
            "project": "manual-fixture",
            "api_calls": [
                {
                    "type": "llm::chat_completion",
                    "pricing_mode": "llm_tokens",
                    "core_logic": "src/agent.py:44",
                    "risk": "CRITICAL",
                    "risk_reason": "unbounded agent loop",
                    "risk_reviewed_at": "2026-12-02T00:00:00+00:00",
                    "risk_evidence": {"files": ["src/agent.py"]},
                    "key": "LLM_API_KEY",
                    "price": {"unit": "USD", "input_per_million": 0.5, "output_per_million": 1.5},
                }
            ],
            "agent_tool_calls": [
                {
                    "loop": "src/agent.py:56",
                    "framework": "openai-chat-completions (hand-written dispatcher)",
                    "enclosing": "run_agent",
                    "limit": {"status": "unbounded", "name": None, "value": None},
                    "paid_tools": ["fetch_order_detail"],
                    "paid_calls_without_limit": ["llm::chat_completion"],
                    "risk": "CRITICAL",
                    "found_by": ["manual"],
                    "evidence": "hand-written dispatcher; scanner reported no site",
                }
            ],
            "scan": {"status": "ok", "agent_tool_status": "ok", "agent_tool_sites": 0},
        }
        (root / ".api-guardrail" / "registry.json").write_text(
            json.dumps(registry), encoding="utf-8"
        )
        spec = importlib.util.spec_from_file_location("acg_dashboard_manual", DASHBOARD)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        state = module.build_state(root, "", False, [])
        scan = state["agent_tool_scan"]
        require(state["tool_tab_required"] is True, "manual tool loop enables the tool view")
        require(scan["manual_findings"] == 1, "manual tool loop is counted")
        require(scan["highest_risk"] == "CRITICAL", "manual tool loop keeps its risk")
        require(scan["status"] == "manual", "manual tool loop is marked as manual")
        require(state["tool_risk_points"] >= 1, "manual tool loop is a risk point")
        manual = [finding for finding in scan["findings"] if finding.get("source") == "manual"]
        require(len(manual) == 1, "manual finding is listed in the tool view")
        require(
            manual[0]["paid_tools"] == ["fetch_order_detail"],
            "manual finding keeps its paid tools",
        )
        sites = state["api_sites"]
        require(
            any(site["site"] == "src/agent.py:44" for site in sites),
            "API view keeps the registered source row",
        )
        require(
            all("tool_calls_applicable" not in site for site in sites),
            "API source rows carry no tool-call fields",
        )


# ---------------------------------------------------------------------------
# 13. Counters record the optional source label
# ---------------------------------------------------------------------------
def check_counter_source_attribution() -> None:
    sys.path.insert(0, str(SKILL_DIR / "scripts"))
    with tempfile.TemporaryDirectory(prefix="acg-counter-source-") as temp_dir:
        root = Path(temp_dir)
        (root / ".api-guardrail").mkdir(parents=True)
        result = subprocess.run(
            [sys.executable, str(SKILL_DIR / "scripts" / "api_call_counter.py"),
             "--root", str(root), "record", "--type", "llm::chat_completion",
             "--source", "llm_chat.py:26"],
            text=True, capture_output=True, check=False,
        )
        require(result.returncode == 0, "api counter records with a source", result.stderr[-800:])
        ledger = next((root / ".api-guardrail" / "daily").glob("*.jsonl"))
        row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
        require(row.get("source") == "llm_chat.py:26", "api ledger keeps the source label")

        from tool_call_counter import record_tool_call

        path = record_tool_call(
            "get_paid_weather", root=root, source="llm_tool_calling.py:130"
        )
        tool_row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        require(
            tool_row.get("source") == "llm_tool_calling.py:130",
            "tool ledger keeps the source label",
        )


# ---------------------------------------------------------------------------
# 14. API source rows, per-source attribution and run focus
# ---------------------------------------------------------------------------
def check_api_source_rows_and_focus() -> None:
    import importlib.util

    with tempfile.TemporaryDirectory(prefix="acg-sources-") as temp_dir:
        root = Path(temp_dir)
        (root / ".api-guardrail" / "daily").mkdir(parents=True)
        (root / "llm_chat.py").write_text(
            "completion = client.chat.completions.create(model='m', messages=messages)\n",
            encoding="utf-8",
        )
        (root / "llm_tool_calling.py").write_text(
            "completion = client.chat.completions.create(model='m', messages=messages, tools=TOOLS)\n",
            encoding="utf-8",
        )
        now = "2026-12-03T00:00:00Z"
        registry = {
            "version": 1,
            "project": "source-fixture",
            "api_calls": [
                {
                    "type": "llm::chat_completion",
                    "pricing_mode": "llm_tokens",
                    "core_logic": "llm_tool_calling.py:108",
                    "additional_call_sites": ["llm_chat.py:26"],
                    "risk": "CRITICAL",
                    "risk_reason": "unbounded tool loop in the other file",
                    "risk_reviewed_at": now,
                    "risk_evidence": {"files": ["llm_chat.py", "llm_tool_calling.py"]},
                    "key": "LLM_KEY",
                    "price": {"unit": "USD", "input_per_million": 0.1, "output_per_million": 0.5},
                }
            ],
            "run_focus": {
                "scope": "file",
                "entrypoint": "llm_chat.py",
                "files": ["llm_chat.py"],
                "command": "python llm_chat.py",
                "requested_at": now,
            },
            "scan": {"status": "ok", "report": ".api-guardrail/scan/latest.json"},
        }
        (root / ".api-guardrail" / "registry.json").write_text(
            json.dumps(registry), encoding="utf-8"
        )
        today = datetime.now().date().isoformat()
        ledger = root / ".api-guardrail" / "daily" / f"{today}.jsonl"
        ledger.write_text(
            json.dumps({
                "ts": now, "type": "llm::chat_completion", "n": 1,
                "event": "start", "attempt_id": "abc123",
            }) + "\n" + json.dumps({
                "ts": now, "type": "llm::chat_completion", "attempt_id": "abc123",
                "event": "finish", "status": "ok",
                "prompt_tokens": 27, "completion_tokens": 14, "token_source": "actual",
            }) + "\n",
            encoding="utf-8",
        )
        spec = importlib.util.spec_from_file_location("acg_dashboard_sources", DASHBOARD)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        state = module.build_state(root, today, False, [])
        require(state["focus_active"] is True, "dashboard exposes the run focus")
        require(state["focus_label"] == "llm_chat.py", "dashboard labels the focused file")
        sites = state["api_sites"]
        require(len(sites) == 2, "one API row per source")
        require(sites[0]["site"] == "llm_chat.py:26", "the focused source is listed first")
        require(sites[0]["calls"] == 1, "an unattributed count falls back to the focus source")
        require(
            sites[0]["attribution"] == "focus-inferred",
            "unattributed counts are marked focus-inferred",
        )
        require(sites[0]["cost"] is not None and sites[0]["cost"] > 0, "focus row carries the cost")
        require(sites[1]["site"] == "llm_tool_calling.py:108", "other sources follow")
        require(sites[1]["calls"] is None, "other sources show no borrowed count")

        # A ledger row with an explicit source wins over the inference.
        with ledger.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": now, "type": "llm::chat_completion", "n": 1,
                "source": "llm_tool_calling.py:108",
            }) + "\n")
        state = module.build_state(root, today, False, [])
        by_site = {site["site"]: site for site in state["api_sites"]}
        require(
            by_site["llm_tool_calling.py:108"]["calls"] == 1
            and by_site["llm_tool_calling.py:108"]["attribution"] == "source",
            "ledger source labels attribute counts exactly",
        )
        require(
            by_site["llm_chat.py:26"]["calls"] == 1
            and by_site["llm_chat.py:26"]["attribution"] == "focus-inferred",
            "the focus fallback only takes the unattributed remainder",
        )

        # Whole-project focus shows every source in risk order and no highlight.
        registry["run_focus"] = {"scope": "project", "files": []}
        (root / ".api-guardrail" / "registry.json").write_text(
            json.dumps(registry), encoding="utf-8"
        )
        state = module.build_state(root, today, False, [])
        require(state["focus_active"] is False, "whole-project focus has no file highlight")
        require(
            not any(site["focus"] for site in state["api_sites"]),
            "no source is marked focused for a whole-project run",
        )


# ---------------------------------------------------------------------------
# 15. Tool billing gate: every tool needs a recorded paid/free answer
# ---------------------------------------------------------------------------
def check_tool_billing_enforcement() -> None:
    import importlib.util

    with tempfile.TemporaryDirectory(prefix="acg-tool-billing-") as temp_dir:
        root = Path(temp_dir)
        (root / ".api-guardrail").mkdir(parents=True)
        (root / "agent.py").write_text("while True:\n    pass\n", encoding="utf-8")
        registry = {
            "version": 1,
            "project": "billing-fixture",
            "api_calls": [
                {
                    "type": "vendor::weather",
                    "pricing_mode": "per_call",
                    "core_logic": "agent.py:1",
                    "risk": "HIGH",
                    "risk_reason": "tool handler calls a paid API",
                    "risk_reviewed_at": "2026-12-03T00:00:00Z",
                    "risk_evidence": {"files": ["agent.py"]},
                    "key": None,
                    "price": {"amount": 0.05, "unit": "USD", "per": "call"},
                    "price_discovery": {
                        "asked_at": "2026-12-03T00:00:00Z",
                        "response": "provided",
                        "price_known": True,
                        "source": "user",
                    },
                }
            ],
            "agent_tool_calls": [
                {
                    "loop": "agent.py:1",
                    "framework": "openai-chat-completions",
                    "enclosing": "<module>",
                    "limit": {"status": "bounded-by-loop", "name": "MAX_STEPS", "value": 5},
                    "paid_tools": ["get_weather"],
                    "risk": "MEDIUM",
                }
            ],
            "scan": {"status": "ok", "agent_tool_status": "ok", "agent_tool_sites": 1},
        }
        registry_file = root / ".api-guardrail" / "registry.json"
        registry_file.write_text(json.dumps(registry), encoding="utf-8")
        spec = importlib.util.spec_from_file_location("acg_dashboard_billing", DASHBOARD)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)

        state = module.build_state(root, "", False, [])
        require(
            state["tool_billing_gaps"] == 1,
            "a tool without a billing answer is a gap",
            str(state["tool_billing_gaps"]),
        )
        finding = state["agent_tool_scan"]["findings"][0]
        require(
            finding["tool_billing"][0]["billing"] == "not asked",
            "the unanswered tool is shown as not asked",
        )
        require(state["tool_tab_required"] is True, "a billing gap keeps the tool view visible")

        registry["tool_billing_checks"] = [
            {
                "loop": "agent.py:1",
                "tool": "get_weather",
                "handler": "agent.py:4",
                "billing": "paid",
                "api_type": "vendor::weather",
                "asked_at": "2026-12-03T00:01:00Z",
                "source": "user",
            }
        ]
        registry_file.write_text(json.dumps(registry), encoding="utf-8")
        state = module.build_state(root, "", False, [])
        require(state["tool_billing_gaps"] == 0, "a recorded billing answer closes the gap")
        require(state["tool_billing_price_gaps"] == 0, "the paid tool has a price answer")
        finding = state["agent_tool_scan"]["findings"][0]
        require(
            finding["tool_billing"][0]["price_state"] == "price provided (asked)",
            "the card shows the recorded price answer",
        )

        # A paid tool without an API type or price answer is a second gate.
        registry["api_calls"] = []
        registry_file.write_text(json.dumps(registry), encoding="utf-8")
        state = module.build_state(root, "", False, [])
        require(
            state["tool_billing_price_gaps"] == 1,
            "a paid tool without a price answer is flagged",
        )
        require(state["tool_billing_gaps"] == 0, "the answered tool is not a billing gap")

        # A free tool needs no price answer.
        registry["tool_billing_checks"] = [
            {
                "loop": "agent.py:1",
                "tool": "get_weather",
                "handler": "agent.py:4",
                "billing": "free",
                "api_type": None,
                "asked_at": "2026-12-03T00:02:00Z",
                "source": "user",
            }
        ]
        registry_file.write_text(json.dumps(registry), encoding="utf-8")
        state = module.build_state(root, "", False, [])
        finding = state["agent_tool_scan"]["findings"][0]
        require(
            finding["tool_billing"][0]["billing"] == "free"
            and not finding["tool_billing"][0]["price_state"],
            "a free tool needs no price answer",
        )


# ---------------------------------------------------------------------------
# 16. tool_billing.py: list / record / gaps
# ---------------------------------------------------------------------------
def check_tool_billing_helper() -> None:
    with tempfile.TemporaryDirectory(prefix="acg-tool-billing-cli-") as temp_dir:
        root = Path(temp_dir)
        (root / ".api-guardrail").mkdir(parents=True)
        registry = {
            "version": 1,
            "api_calls": [
                {
                    "type": "vendor::weather",
                    "pricing_mode": "per_call",
                    "price": {"amount": 0.05, "unit": "USD", "per": "call"},
                    "price_discovery": {
                        "asked_at": "2026-12-03T00:00:00Z",
                        "response": "provided",
                        "price_known": True,
                    },
                }
            ],
            "agent_tool_calls": [
                {
                    "loop": "agent.py:10",
                    "framework": "openai-chat-completions",
                    "paid_tools": ["get_weather"],
                    "risk": "MEDIUM",
                }
            ],
            "scan": {"status": "ok", "agent_tool_status": "ok"},
        }
        registry_file = root / ".api-guardrail" / "registry.json"
        registry_file.write_text(json.dumps(registry), encoding="utf-8")
        (root / "agent.py").write_text("while True:\n    pass\n", encoding="utf-8")

        gaps = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "gaps", "--json"],
            text=True, capture_output=True, check=False,
        )
        require(gaps.returncode == 1, "tool billing gaps exits 1 when unanswered")
        payload = json.loads(gaps.stdout)
        require(payload["gap_count"] == 1, "tool billing gaps lists the unanswered tool")

        broad = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "record",
             "--loop", "agent.py:10", "--tool", "get_weather", "--handler", "agent.py:4",
             "--billing", "paid", "--api-type", "vendor::weather"],
            text=True, capture_output=True, check=False,
        )
        require(broad.returncode == 0, "tool billing record exits 0", broad.stderr[-800:])
        stored = json.loads(registry_file.read_text(encoding="utf-8"))
        require(len(stored["tool_billing_checks"]) == 1, "tool billing record stores one check")
        require(
            stored["tool_billing_checks"][0]["billing"] == "paid"
            and stored["tool_billing_checks"][0]["api_type"] == "vendor::weather",
            "tool billing record stores the answer and API type",
        )

        clean = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "gaps", "--json"],
            text=True, capture_output=True, check=False,
        )
        require(clean.returncode == 0, "tool billing gaps exits 0 when every tool is answered")
        require(json.loads(clean.stdout)["ok"] is True, "tool billing gaps reports ok")

        missing_type = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "record",
             "--loop", "agent.py:10", "--tool", "get_weather",
             "--billing", "paid", "--api-type", "missing::type"],
            text=True, capture_output=True, check=False,
        )
        require(missing_type.returncode == 2, "tool billing rejects an unregistered API type")

        free = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "record",
             "--loop", "agent.py:10", "--tool", "get_weather", "--billing", "free"],
            text=True, capture_output=True, check=False,
        )
        require(free.returncode == 0, "tool billing records a free tool", free.stderr[-800:])
        listed = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "list", "--json"],
            text=True, capture_output=True, check=False,
        )
        rows = json.loads(listed.stdout)["rows"]
        require(
            rows and rows[0]["billing"] == "free" and rows[0]["status"] == "answered",
            "tool billing list shows the free answer",
        )

        stored["api_calls"][0].pop("price_discovery", None)
        stored["api_calls"][0].pop("price", None)
        registry_file.write_text(json.dumps(stored), encoding="utf-8")
        subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "record",
             "--loop", "agent.py:10", "--tool", "get_weather",
             "--billing", "paid", "--api-type", "vendor::weather"],
            text=True, capture_output=True, check=False,
        )
        price_gap = subprocess.run(
            [sys.executable, str(TOOL_BILLING), "--root", str(root), "gaps", "--json"],
            text=True, capture_output=True, check=False,
        )
        require(price_gap.returncode == 1, "tool billing gaps exits 1 on a price question gap")
        require(
            json.loads(price_gap.stdout)["price_gap_count"] == 1,
            "tool billing gaps lists the price gap",
        )


def main() -> int:
    print("api-call-guardrail skill e2e")
    check_env_isolation()
    check_env_name_reader()
    check_skill_contract()
    check_policy_reference()
    check_installer_and_versions()
    check_registry_example()
    check_mock_fixture_helper()
    check_dashboard_nonblocking()
    check_node_toolchain_migration()
    check_install_mode()
    check_agent_tool_scanner()
    check_tool_call_counter()
    check_price_book()
    check_new_channel_wiring()
    check_manual_tool_finding_reaches_dashboard()
    check_counter_source_attribution()
    check_api_source_rows_and_focus()
    check_tool_billing_enforcement()
    check_tool_billing_helper()
    print(f"\nSKILL_E2E_PASS ({checks} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
