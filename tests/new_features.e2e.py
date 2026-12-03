#!/usr/bin/env python3
"""Dedicated E2E for the v2.16.0, v2.17.0, and v2.18.x features.

Run from the repository root (it may use the network on a fresh checkout to
install the pinned scan toolchain):

    python tests/new_features.e2e.py

Covers:
  * install mode B (policy-only): writes exactly one marked block into an
    existing agent markdown file, preserves unrelated content, is idempotent,
    creates no .api-guardrail/, and refuses to invent a target;
  * install mode A (full initialization): policy block + pinned scan toolchain +
    onboarding scan + registry scan fields;
  * the agent tool-loop scanner inside the real scan orchestrator: unbounded
    paid tool loop, paid handler evidence, framework/limit status, and the
    registry/dashboard wiring;
  * the no-change incremental pre-run scan does not erase tool-loop findings;
  * the runtime tool-call monitor: 250 attempts -> exactly 100 rows, exit 102,
    separate .tools.jsonl ledger, no API ledger;
  * the user-supplied price book: per-call and per-token prices, an "unknown"
    answer that stores null and points at the project owner, updates with
    history, and no network access;
  * the dashboard state exposes tool-call totals and agent tool-loop findings,
    and renders them inside one panel as an "LLM tool calls" sub-tab (no
    separate tool-call panel).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "api-call-guardrail"
SCRIPTS = SKILL / "scripts"
PY = sys.executable
NODE = shutil.which("node")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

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


def run(command: list[str], cwd: Path, timeout: int = 600, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def link_toolchain(root: Path) -> None:
    """Link the repo-local pinned toolchain, or install it when absent."""
    target = ROOT / ".api-guardrail" / "tools"
    link = root / ".api-guardrail" / "tools"
    link.parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        if os.name == "nt":
            result = run(["cmd", "/c", "mklink", "/J", str(link), str(target)], root)
        else:
            link.symlink_to(target, target_is_directory=True)
            result = subprocess.CompletedProcess([], 0, "", "")
        require(result.returncode == 0, "fixture links the repo scan toolchain", result.stderr[-800:])
        return
    result = run([PY, str(SCRIPTS / "setup_scan_tools.py"), "--root", str(root), "--yes"], root)
    require(result.returncode == 0, "fixture installs the pinned scan toolchain", result.stderr[-1500:])


def write_fixture(root: Path, *, bounded: bool = False) -> None:
    (root / "src").mkdir(parents=True)
    (root / ".api-guardrail").mkdir(parents=True)
    (root / "package.json").write_text('{"name":"agent-fixture","private":true}\n', encoding="utf-8")
    (root / ".env").write_text("VENDOR_API_KEY=SECRET_SHOULD_NOT_LEAK\n", encoding="utf-8")
    (root / ".api-guardrail" / ".gitignore").write_text("tools/\nscan/\ntemp/\ndaily/\nmocks/\n", encoding="utf-8")
    (root / "src" / "tools.py").write_text(
        "import requests\n\n"
        "def fetch_orders(order_id):\n"
        "    return requests.get(f'https://api.vendor.test/orders/{order_id}')\n",
        encoding="utf-8",
    )
    if bounded:
        (root / "src" / "agent.py").write_text(
            "from langchain.agents import AgentExecutor, create_react_agent\n"
            "from tools import fetch_orders\n\n"
            "agent = create_react_agent(None, [], None)\n"
            "executor = AgentExecutor(agent=agent, tools=[fetch_orders], max_iterations=5)\n"
            "result = executor.invoke({'input': 'x'})\n",
            encoding="utf-8",
        )
    else:
        (root / "src" / "agent.py").write_text(
            "from openai import OpenAI\n"
            "from tools import fetch_orders\n\n"
            "client = OpenAI()\n"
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
    now = "2026-12-02T10:00:00Z"
    registry = {
        "version": 1,
        "project": "agent-fixture",
        "keys": [
            {"name": "VENDOR_API_KEY", "environment": "test", "declared_at": ".env:1"},
            {"name": "LLM_API_KEY", "environment": "test", "declared_at": ".env:2"},
        ],
        "api_calls": [
            {
                "type": "vendor::orders",
                "core_logic": "src/tools.py:4",
                "risk": "LOW",
                "risk_reason": "one call",
                "risk_reviewed_at": now,
                "risk_evidence": {"files": ["src/tools.py", "src/agent.py"]},
                "key": "VENDOR_API_KEY",
                "price": None,
            },
            {
                "type": "llm::chat_completion",
                "pricing_mode": "llm_tokens",
                "core_logic": "src/agent.py:13",
                "risk": "CRITICAL",
                "risk_reason": "the agent loop calls the model on every turn",
                "risk_reviewed_at": now,
                "risk_evidence": {"files": ["src/agent.py"]},
                "key": "LLM_API_KEY",
                "price": None,
            },
        ],
        "run_focus": {
            "scope": "file",
            "entrypoint": "src/agent.py",
            "files": ["src/agent.py"],
            "command": "python -m src.agent",
            "requested_at": now,
        },
        "tool_billing_checks": [
            {
                "loop": "src/agent.py:9",
                "tool": "fetch_orders",
                "handler": "src/tools.py:4",
                "billing": "paid",
                "api_type": "vendor::orders",
                "asked_at": now,
                "source": "user",
            }
        ],
        "policy": {"require_scan_before_every_run": True},
    }
    (root / ".api-guardrail" / "registry.json").write_text(json.dumps(registry), encoding="utf-8")
    if (root / ".git").exists():
        return
    run(["git", "init", "-q"], root)
    run(["git", "add", "."], root)
    run(["git", "-c", "user.email=e2e@example.invalid", "-c", "user.name=e2e", "commit", "-qm", "fixture"], root)


def scan(root: Path, phase: str, incremental: bool = False) -> dict:
    command = [PY, str(SCRIPTS / "scan_api_calls.py"), "--root", str(root),
               "--phase", phase, "--update-registry", "--json"]
    if incremental:
        command.append("--incremental")
    result = run(command, root)
    require(result.returncode == 0, f"{phase} scan exits 0", (result.stderr or result.stdout)[-1500:])
    return json.loads(result.stdout)


# ---------------------------------------------------------------------------
# 1. Install mode B — policy-only
# ---------------------------------------------------------------------------
def check_policy_only() -> None:
    with tempfile.TemporaryDirectory(prefix="acg-feature-policy-") as temporary:
        root = Path(temporary)
        agents = root / "AGENTS.md"
        agents.write_text("# Project rules\n\nKeep this line.\n", encoding="utf-8")
        result = run([PY, str(SCRIPTS / "install_mode.py"), "apply", "--root", str(root),
                      "--mode", "policy-only", "--json"], root)
        require(result.returncode == 0, "policy-only apply exits 0", result.stderr[-800:])
        payload = json.loads(result.stdout)
        require(payload.get("mode") == "policy-only", "policy-only apply returns its mode")
        require(payload.get("target") == "AGENTS.md", "policy-only chooses the existing AGENTS.md")
        text = agents.read_text(encoding="utf-8")
        require("install_mode: policy-only" in text, "policy-only records install_mode")
        require("Keep this line." in text, "policy-only preserves unrelated content")
        require("Policy-only mode (advisory)" in text, "policy-only block is marked advisory")
        require(
            "At most 100 tool calls per execution" in text,
            "policy-only block keeps the tool-loop limit rule",
        )
        require(
            "scan_api_calls.py" not in text,
            "policy-only block contains no skill script instructions",
        )
        require(not (root / ".api-guardrail").exists(), "policy-only creates no .api-guardrail")
        second = run([PY, str(SCRIPTS / "install_mode.py"), "apply", "--root", str(root),
                      "--mode", "policy-only", "--json"], root)
        require(second.returncode == 0, "second policy-only apply exits 0")
        require(
            agents.read_text(encoding="utf-8").count("<!-- api-call-guardrail:begin -->") == 1,
            "policy-only apply is idempotent",
        )
        status = run([PY, str(SCRIPTS / "install_mode.py"), "status", "--root", str(root),
                      "--json"], root)
        require(status.returncode == 0, "install_mode status exits 0")
        require(json.loads(status.stdout).get("mode") == "policy-only", "status reports policy-only")

    with tempfile.TemporaryDirectory(prefix="acg-feature-policy-none-") as temporary:
        root = Path(temporary)
        result = run([PY, str(SCRIPTS / "install_mode.py"), "apply", "--root", str(root),
                      "--mode", "policy-only", "--json"], root)
        require(result.returncode == 3, "policy-only exits 3 with no agent markdown")
        require(not (root / "AGENTS.md").exists(), "policy-only never invents AGENTS.md")
        require(not (root / ".api-guardrail").exists(), "no-target creates no .api-guardrail")


# ---------------------------------------------------------------------------
# 2. Install mode A — full initialization + orchestrator tool-loop scan
# ---------------------------------------------------------------------------
def check_full_initialization() -> dict:
    temporary = tempfile.TemporaryDirectory(prefix="acg-feature-full-")
    root = Path(temporary.name)
    write_fixture(root)
    agents = root / "AGENTS.md"
    agents.write_text("# Project rules\n\nKeep this line.\n", encoding="utf-8")
    result = run([PY, str(SCRIPTS / "install_mode.py"), "apply", "--root", str(root),
                  "--mode", "full", "--json"], root)
    require(result.returncode == 0, "full install mode writes the policy block")
    require(
        "install_mode: full" in agents.read_text(encoding="utf-8"),
        "full install mode records install_mode: full",
    )
    link_toolchain(root)
    report = scan(root, "init")
    require(report["status"] == "ok", "full onboarding scan is ok")
    require(report["summary"]["candidate_count"] >= 1, "full scan finds API call candidates")
    summary = report["summary"]
    require(summary["agent_tool_sites"] >= 1, "full scan reports an agent tool loop")
    require(summary["agent_tool_unbounded"] >= 1, "full scan reports an unbounded agent loop")
    require(
        summary["agent_tool_paid_without_limit"] >= 1,
        "full scan reports a paid tool without a limit",
    )
    agent = report["agent_tool_calls"]
    require(agent["status"] == "ok", "agent tool channel is ok")
    site = next(
        item for item in agent["sites"]
        if item.get("file_display", "").endswith("src/agent.py")
    )
    require(site["limit"]["status"] == "unbounded", "OpenAI while-true loop is unbounded")
    require(site["risk"] == "CRITICAL", "paid unbounded loop is CRITICAL")
    require(
        any(tool.get("name") == "fetch_orders" for tool in site.get("paid_tools_only") or []),
        "fetch_orders is resolved as a paid tool",
    )
    require(
        any(tool.get("name") == "fetch_orders" and tool.get("paid_api") is True
            for tool in agent["tool_definitions"]),
        "fetch_orders handler has paid API evidence",
    )
    registry = read_json(root / ".api-guardrail" / "registry.json")
    require(registry["scan"]["agent_tool_status"] == "ok", "registry records agent_tool_status")
    require(
        registry["scan"]["agent_tool_paid_without_limit"] >= 1,
        "registry records paid tools without a limit",
    )
    report_text = (root / ".api-guardrail" / "scan" / "latest.json").read_text(encoding="utf-8")
    require("SECRET_SHOULD_NOT_LEAK" not in report_text, "scan report contains no env value")

    pre = scan(root, "pre-run", incremental=True)
    require(pre["summary"]["files_scanned"] == 0, "no-change pre-run scan is empty")
    registry = read_json(root / ".api-guardrail" / "registry.json")
    require(
        registry["scan"]["agent_tool_paid_without_limit"] >= 1,
        "no-change pre-run scan preserves tool-loop findings",
    )
    require(
        registry["scan"]["agent_tool_status"] == "ok",
        "no-change pre-run scan preserves the agent channel status",
    )
    return {"root": root, "temporary": temporary, "registry": registry}


# ---------------------------------------------------------------------------
# 3. User-supplied price book
# ---------------------------------------------------------------------------
def check_price_book(root: Path) -> None:
    price_book = SCRIPTS / "price_book.py"
    result = run([PY, str(price_book), "set", "--root", str(root),
                  "--type", "vendor::orders", "--amount", "0.12", "--unit", "CNY", "--json"], root)
    require(result.returncode == 0, "price book sets a per-call price", result.stderr[-800:])
    result = run([PY, str(price_book), "set", "--root", str(root),
                  "--type", "llm::chat_completion", "--mode", "llm_tokens", "--unit", "USD",
                  "--input-per-million", "0.5", "--output-per-million", "1.5", "--json"], root)
    require(result.returncode == 0, "price book sets LLM token rates", result.stderr[-800:])
    result = run([PY, str(price_book), "unknown", "--root", str(root),
                  "--type", "vendor::orders", "--json"], root)
    require(result.returncode == 0, "price book records an unknown answer", result.stderr[-800:])
    unknown = json.loads(result.stdout)
    require(unknown["price"] is None, "unknown price is stored as null")
    require(
        unknown["price_discovery"]["recommended_ask_project_owner"] is True,
        "unknown price recommends the project manager/owner",
    )
    result = run([PY, str(price_book), "set", "--root", str(root),
                  "--type", "vendor::orders", "--amount", "0.15", "--unit", "CNY", "--json"], root)
    require(result.returncode == 0, "price book updates the price", result.stderr[-800:])
    updated = json.loads(result.stdout)
    require(updated["price_history_count"] == 3, "price book keeps a history of changes")
    result = run([PY, str(price_book), "show", "--root", str(root), "--json"], root)
    require(result.returncode == 0, "price book show exits 0", result.stderr[-800:])
    shown = json.loads(result.stdout)
    types = {item["type"]: item for item in shown["api_types"]}
    require(types["vendor::orders"]["price"]["amount"] == 0.15, "price book shows the updated price")
    require(
        types["llm::chat_completion"]["price"]["input_per_million"] == 0.5,
        "price book shows the token price",
    )


# ---------------------------------------------------------------------------
# 4. Runtime tool-call monitor
# ---------------------------------------------------------------------------
def check_tool_counter(root: Path) -> None:
    script = root / "run_tools.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "from tool_call_counter import record_tool_call\n"
        "for _ in range(250):\n"
        "    record_tool_call('fetch_orders')\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["API_GUARDRAIL_ROOT"] = str(root)
    env.pop("API_GUARDRAIL_SELF_TEST", None)
    result = run([PY, str(script)], root, env=env)
    require(result.returncode == 102, "tool monitor exits 102", result.stderr[-800:])
    require("API-GUARDRAIL TOOL HARD STOP" in result.stderr, "tool monitor prints the hard stop")
    ledger = next((root / ".api-guardrail" / "daily").glob("*.tools.jsonl"))
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    require(len(rows) == 100, "tool monitor records exactly 100 calls")
    require(all(row.get("tool") == "fetch_orders" for row in rows), "tool monitor records the tool name")
    api_ledger = ledger.with_name(ledger.name.replace(".tools.jsonl", ".jsonl"))
    require(not api_ledger.exists(), "tool monitor does not create an API ledger")
    if NODE:
        with tempfile.TemporaryDirectory(prefix="acg-feature-node-tools-") as node_tmp:
            node_root = Path(node_tmp)
            node_script = node_root / "run_tools.mjs"
            node_script.write_text(
                f"import {{ recordToolCall }} from {json.dumps((SCRIPTS / 'tool_call_counter.mjs').as_uri())};\n"
                "for (let i = 0; i < 250; i += 1) recordToolCall('fetch_orders');\n",
                encoding="utf-8",
            )
            node_env = env.copy()
            node_env["API_GUARDRAIL_ROOT"] = str(node_root)
            node_result = run([NODE, str(node_script)], node_root, env=node_env)
            require(node_result.returncode == 102, "Node tool monitor exits 102", node_result.stderr[-800:])
            node_tools = list((node_root / ".api-guardrail" / "daily").glob("*.tools.jsonl"))
            require(len(node_tools) == 1, "Node tool monitor writes a separate tool ledger")
            node_rows = [
                json.loads(line)
                for line in node_tools[0].read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            require(len(node_rows) == 100, "Node tool monitor records exactly 100 calls")


# ---------------------------------------------------------------------------
# 4. Dashboard state exposes tool totals and tool-loop findings
# ---------------------------------------------------------------------------
def check_dashboard(root: Path) -> None:
    port = free_port()
    env = os.environ.copy()
    env["API_GUARDRAIL_TEST_MODE"] = "1"
    process = subprocess.Popen(
        [PY, str(SCRIPTS / "dashboard_template.py"), "--root", str(root),
         "--port", str(port), "--no-open"],
        cwd=str(root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    try:
        for _ in range(120):
            try:
                with OPENER.open(f"http://127.0.0.1:{port}/api/health", timeout=0.5) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        with OPENER.open(f"http://127.0.0.1:{port}/api/state", timeout=3) as response:
            state = json.loads(response.read().decode("utf-8"))
        require(state["tool_calls"]["total"] == 100, "dashboard shows the tool-call total")
        require(
            state["tool_calls"]["tools"][0]["name"] == "fetch_orders",
            "dashboard groups tool calls by name",
        )
        require(state["tool_tab_required"] is True, "dashboard enables the LLM tool-calls tab")
        require(state["focus_active"] is True, "dashboard exposes the run focus")
        require(
            state["api_sites"] and state["api_sites"][0]["file"] == "src/agent.py",
            "the focused source file is listed first",
            str([(site.get("file"), site.get("site")) for site in state["api_sites"]]),
        )
        llm_sites = [site for site in state["api_sites"] if site["type"] == "llm::chat_completion"]
        require(len(llm_sites) == 1, "dashboard has the LLM API source row")
        require(
            all("tool_calls_applicable" not in site for site in state["api_sites"]),
            "API source rows carry no tool-call fields",
        )
        vendor_sites = [site for site in state["api_sites"] if site["type"] == "vendor::orders"]
        require(len(vendor_sites) == 1, "dashboard has the vendor API source row")
        require(
            vendor_sites[0]["priced"] is True and vendor_sites[0]["price_amount"] == 0.15,
            "dashboard reads the user-supplied price book",
        )
        require(state["tool_risk_points"] >= 1, "dashboard counts the LLM tool-call risk points")
        require(
            state["tool_billing_gaps"] == 0,
            "a recorded per-tool billing answer closes the billing gap",
            str(state["tool_billing_gaps"]),
        )
        require(
            any(
                row.get("billing") == "paid"
                for finding in state["agent_tool_scan"]["findings"]
                for row in finding.get("tool_billing") or []
            ),
            "the dashboard shows the paid tool's billing answer",
        )
        require(state["agent_tool_scan"]["status"] == "ok", "dashboard shows the tool-loop status")
        require(
            state["agent_tool_scan"]["paid_without_limit"] >= 1,
            "dashboard shows paid tools without a limit",
        )
        require(
            any(finding["limit_status"] == "unbounded" for finding in state["agent_tool_scan"]["findings"]),
            "dashboard lists the unbounded loop",
        )
        with OPENER.open(f"http://127.0.0.1:{port}/", timeout=3) as response:
            html = response.read().decode("utf-8")
        require('id="tab-tools"' in html, "dashboard HTML has the LLM tool-calls tab")
        require('role="tablist"' in html, "dashboard HTML has a tab list")
        require("data-tool-tab" not in html, "API rows do not nest the tool view")
        require("tool_calls_applicable" not in html, "API rows carry no tool-call fields")
        require("Agent tool-call loop scan" not in html, "tool calls are not a separate dashboard panel")

        # A manual (agent-explored) tool loop lives only in the registry; the sub-tab must
        # still open and carry its risk.
        registry_file = root / ".api-guardrail" / "registry.json"
        registry_doc = json.loads(registry_file.read_text(encoding="utf-8-sig"))
        manual_registry = dict(registry_doc)
        manual_registry["agent_tool_calls"] = [
            {
                "loop": "src/handwritten_agent.py:41",
                "framework": "openai-chat-completions (hand-written dispatcher)",
                "enclosing": "run_agent",
                "limit": {"status": "unbounded", "name": None, "value": None},
                "paid_tools": ["fetch_orders"],
                "paid_calls_without_limit": ["llm::chat_completion"],
                "risk": "CRITICAL",
                "found_by": ["manual"],
                "evidence": "scanner reported no site; hand-written dispatcher",
            }
        ]
        manual_registry["scan"] = dict(registry_doc.get("scan") or {})
        for field in ("agent_tool_sites", "agent_tool_unbounded", "agent_tool_paid_without_limit"):
            manual_registry["scan"][field] = 0
        registry_file.write_text(json.dumps(manual_registry, indent=2), encoding="utf-8")
        with OPENER.open(f"http://127.0.0.1:{port}/api/state", timeout=3) as response:
            manual_state = json.loads(response.read().decode("utf-8"))
        require(
            manual_state["tool_tab_required"] is True,
            "a manual tool loop keeps the LLM tool-calls sub-tab open",
        )
        require(
            manual_state["agent_tool_scan"]["manual_findings"] == 1,
            "dashboard counts the manual tool loop",
        )
        require(
            manual_state["agent_tool_scan"]["highest_risk"] == "CRITICAL",
            "dashboard keeps the manual tool-loop risk",
        )
        require(
            any(finding.get("source") == "manual" for finding in manual_state["agent_tool_scan"]["findings"]),
            "dashboard lists the manual tool loop",
        )

        require(
            manual_state["tool_billing_gaps"] >= 1,
            "a manual loop's unanswered tool is a billing gap",
            str(manual_state["tool_billing_gaps"]),
        )
        require(
            all("tool_calls_applicable" not in site for site in manual_state["api_sites"]),
            "manual tool loop stays out of the API rows",
        )
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


# ---------------------------------------------------------------------------
# 5. A bounded paid loop is recognized as bounded
# ---------------------------------------------------------------------------
def check_bounded_fixture() -> None:
    with tempfile.TemporaryDirectory(prefix="acg-feature-bounded-") as temporary:
        root = Path(temporary)
        write_fixture(root, bounded=True)
        result = run([PY, str(SCRIPTS / "agent_tool_scanner.py"), "--root", str(root), "--json"], root)
        require(result.returncode == 0, "bounded fixture scanner exits 0", result.stderr[-800:])
        report = json.loads(result.stdout)
        require(
            report["summary"]["paid_call_without_limit_count"] == 0,
            "bounded AgentExecutor has no paid call without a limit",
        )
        site = report["sites"][0]
        require(site["limit"]["status"] == "bounded", "AgentExecutor max_iterations is bounded")
        require(site["risk"] == "MEDIUM", "bounded paid loop is MEDIUM")


def main() -> int:
    print("api-call-guardrail new-feature e2e (v2.18.1)")
    check_policy_only()
    fixture = check_full_initialization()
    try:
        check_price_book(fixture["root"])
        check_tool_counter(fixture["root"])
        check_dashboard(fixture["root"])
    finally:
        fixture["temporary"].cleanup()
    check_bounded_fixture()
    print(f"\nNEW_FEATURES_E2E_PASS ({checks} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
