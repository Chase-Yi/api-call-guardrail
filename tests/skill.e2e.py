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
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "api-call-guardrail"
SKILL_MD = SKILL_DIR / "SKILL.md"
SCANNER = SKILL_DIR / "scripts" / "api_call_scanner.py"
ENV_NAMES = SKILL_DIR / "scripts" / "env_names.py"
SETUP = SKILL_DIR / "scripts" / "setup_scan_tools.py"
README = ROOT / "README.md"
PACKAGE = ROOT / "package.json"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
DASHBOARD = SKILL_DIR / "scripts" / "dashboard_template.py"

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
        ("Price discovery — mandatory once per API type", "mandatory price question section"),
        ("price_discovery", "registry records the price answer"),
        ("Environment secret isolation", "env isolation section"),
        ("secret_isolation", "scan report records env isolation"),
        ("Install provenance and artifact integrity", "provenance section"),
        ("SHA-256 verified against the official `SHASUMS256.txt` values", "Node checksum claim"),
        ("npm install --ignore-scripts", "npm lifecycle scripts are disabled"),
        ("https://nodejs.org/dist/v22.14.0/", "Node download source is named"),
        ("Never request a secret value through the question tool or chat", "no-secrets-in-chat rule"),
        ("After the initial full scan and before the first execution, ask the price question", "price question timing"),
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
        ("The close-out must also re-assert the two strengthened standing rules", "end-of-skill reinforcement"),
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


# ---------------------------------------------------------------------------
# 3. Installer provenance and version mirrors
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
    ):
        require(policy.get(key) is True, f"registry policy sets {key}")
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


def main() -> int:
    print("api-call-guardrail skill e2e")
    check_env_isolation()
    check_env_name_reader()
    check_skill_contract()
    check_installer_and_versions()
    check_registry_example()
    check_mock_fixture_helper()
    check_dashboard_nonblocking()
    check_node_toolchain_migration()
    print(f"\nSKILL_E2E_PASS ({checks} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
