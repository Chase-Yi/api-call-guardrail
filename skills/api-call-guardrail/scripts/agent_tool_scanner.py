#!/usr/bin/env python3
"""Agent tool-calling (function-calling) loop scanner.

This scanner is a dedicated channel next to the API-call scanners. It answers
one question: **can an AI agent in this code base keep invoking tools forever?**

Modern agent stacks all share the same shape: the application sends a model
request with a tool/function list, the model returns one or more tool calls,
the application executes the tools, appends the results, and repeats until the
model stops calling tools. The repetition is an implicit loop even when the
source contains no ``while``:

* OpenAI Chat Completions / Responses API (``tools=``, ``tool_calls``,
  ``function_call_output``) and the OpenAI Agents SDK (``Runner.run``,
  ``max_turns``);
* Anthropic Messages (``tools=``, ``stop_reason == "tool_use"``);
* LangChain (``bind_tools``, ``AgentExecutor(max_iterations=...)``),
  LangGraph (``ToolNode``, ``recursion_limit``);
* LlamaIndex (``FunctionAgent`` / ``ReActAgent``), CrewAI (``max_iter``),
  AutoGen (``max_consecutive_auto_reply``), Semantic Kernel
  (``FunctionChoiceBehavior.Auto(maximum_auto_invoke_attempts=...)``);
* Pydantic AI (``UsageLimits(tool_calls_limit=...)``), smolagents
  (``CodeAgent(max_steps=...)``), Google GenAI
  (``AutomaticFunctionCallingConfig(maximum_remote_calls=...)``), Genkit
  (``ai.generate(..., max_turns=...)``);
* Vercel AI SDK (``generateText({ maxSteps })``, ``stopWhen: stepCountIs(N)``,
  ``ToolLoopAgent``), LangChain.js, LangGraph.js, Mastra (``maxSteps``), and
  hand-written ``while (true)`` dispatchers.

For every detected loop or framework-managed tool cycle the scanner reports:

* the framework/pattern, ``file:line`` and enclosing function;
* the tool definitions reachable from it and whether their handlers make a
  paid API call (HTTP/SDK calls inside the handler);
* the loop/tool-call limit evidence (``max_steps``, ``max_turns``,
  ``recursion_limit``, ``tool_calls_limit``, ``stopWhen: stepCountIs``, a
  numeric ``for``/``while`` bound, ...);
* a status: ``bounded``, ``bounded-by-loop``, ``default-bounded``,
  ``retry-only``, ``time-bounded``, ``unbounded`` or ``unknown``;
* a risk level aligned with the guardrail's CRITICAL/HIGH/MEDIUM/LOW scale.

An unbounded loop that can reach a paid-API tool is **CRITICAL**: every model
turn is a billable LLM call, and every tool turn can be another billable API
call. The guardrail requires an explicit limit for paid tools and a runtime
tool-call counter in the instrumented copy (see ``tool_call_counter.py`` /
``tool_call_counter.mjs``).

The scanner never runs the project, never prints values from env files, and
never makes a network request. It emits locations, redacted snippets, and
container/description names only.

Usage:
    python scripts/agent_tool_scanner.py --root .
    python scripts/agent_tool_scanner.py --root . --json
    python scripts/agent_tool_scanner.py --root . --files src/agent.py --json
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from api_call_scanner import (
    MAX_FILE_BYTES,
    TEXT_SUFFIXES,
    iter_files,
    looks_like_http_call,
    redact_snippet,
)
from scan_policy import canonical_path, is_excluded_path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent

# ---------------------------------------------------------------------------
# Pattern catalog
# ---------------------------------------------------------------------------

# Names that bound an agent loop, a tool-call count, a retry, or a runtime.
LIMIT_NAME_KINDS: Dict[str, str] = {}
for _kind, _names in {
    "loop": (
        "max_steps", "max_step", "max_iterations", "max_iteration", "max_turns",
        "max_turn", "max_rounds", "max_round", "max_iter", "max_agent_turns",
        "max_tool_iterations", "max_tool_rounds", "max_consecutive_auto_reply",
        "max_consecutive_auto_replies", "maximum_auto_invoke_attempts",
        "recursion_limit", "max_loops", "max_cycles",
        "maxSteps", "maxTurns", "maxIterations", "maxRounds", "maxIter",
        "maxAgentTurns", "maxToolIterations", "maxToolRounds",
        "maxConsecutiveAutoReply", "maxConsecutiveAutoReplies",
        "maximumAutoInvokeAttempts", "recursionLimit", "maxLoops", "maxCycles",
    ),
    "tool_budget": (
        "max_tool_calls", "max_tool_call", "tool_calls_limit", "tool_call_limit",
        "max_function_calls", "request_limit", "max_calls", "max_calls_per_run",
        "max_tool_calls_per_run", "maxToolCalls", "maxToolCall",
        "toolCallsLimit", "toolCallLimit", "maxFunctionCalls", "requestLimit",
        "maxCalls", "maxCallsPerRun", "maxToolCallsPerRun",
    ),
    "retry": (
        "max_retries", "max_retry", "retries", "retry_limit", "max_attempts",
        "max_attempt", "maxRetries", "maxRetry", "retriesLimit", "maxAttempts",
        "maxAttempt",
    ),
    "time": (
        "max_execution_time", "max_runtime", "max_run_seconds", "maxExecutionTime",
        "maxRuntime", "maxRunSeconds",
    ),
}.items():
    for _name in _names:
        LIMIT_NAME_KINDS[_name] = _kind

LOOP_LIMIT_NAMES = {name for name, kind in LIMIT_NAME_KINDS.items() if kind in {"loop", "tool_budget"}}
RETRY_LIMIT_NAMES = {name for name, kind in LIMIT_NAME_KINDS.items() if kind == "retry"}
TIME_LIMIT_NAMES = {name for name, kind in LIMIT_NAME_KINDS.items() if kind == "time"}
SUFFICIENT_LIMIT_KINDS = {"loop", "tool_budget"}

# Framework defaults are recorded as evidence only. A paid tool still needs an
# explicit limit in the project; a default can be changed by a dependency
# upgrade and is often far above the guardrail's 100-call ceiling.
FRAMEWORK_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "openai-agents-sdk": {"name": "max_turns", "value": 10},
    "langgraph": {"name": "recursion_limit", "value": 25},
    "langchain-agent-executor": {"name": "max_iterations", "value": 15},
    "llamaindex": {"name": "max_iterations", "value": 10},
    "crewai": {"name": "max_iter", "value": 25},
    "autogen": {"name": "max_consecutive_auto_reply", "value": 100},
    "semantic-kernel": {"name": "maximum_auto_invoke_attempts", "value": 5},
    "smolagents": {"name": "max_steps", "value": 20},
    "genkit": {"name": "max_turns", "value": 50},
}

TOOL_EXECUTION_HINTS = {
    "execute_tool", "call_tool", "run_tool", "invoke_tool", "dispatch_tool",
    "handle_tool_call", "handle_tool_calls", "execute_tool_call",
    "executeTool", "callTool", "runTool", "invokeTool", "dispatchTool",
    "handleToolCall", "handleToolCalls", "executeToolCall",
}
# Tokens that mark a loop as a tool-calling loop even when the model call and
# the tool handler are wrapped in local functions instead of framework symbols.
AGENT_SIGNAL_TOKENS = (
    "tool_calls", "toolCalls", "tool_use", "toolUse", "function_call",
    "functionCall", "tool_call_id", "toolCallId", "'role': 'tool'",
    '"role": "tool"', "role=\"tool\"",
)
TOOL_CONSTRUCTORS = {
    "Tool", "FunctionTool", "StructuredTool", "QueryEngineTool", "DynamicTool",
    "Tool.from_function", "FunctionTool.from_defaults", "tool", "createTool",
    "server.tool", "register_function", "registerTool", "defineTool",
}
TOOL_DECORATORS = {
    "tool", "function_tool", "agent.tool", "agent.tool_plain", "mcp.tool",
    "server.tool", "ai.tool", "kernel_function",
}

SDK_ROOTS = {
    "openai", "anthropic", "stripe", "google", "genai", "cohere", "mistralai",
    "groq", "replicate", "huggingface", "boto3", "azure", "langchain",
    "llama_index", "crewai", "autogen", "semantic_kernel", "pydantic_ai",
    "smolagents", "agents", "genkit",
}

PY_LIMIT_ASSIGN_RE = re.compile(
    r"^\s*(?:self\.)?([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*[^=]+)?=\s*"
    r"(?:int\()?([0-9]+|[A-Za-z_][A-Za-z0-9_]*)(?:\))?\s*$"
)
JS_LIMIT_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(name) for name in LIMIT_NAME_KINDS), key=len, reverse=True)) + r")"
    r"\s*[:=]\s*([0-9]+|[A-Za-z_$][\w$]*)"
)
JS_STOP_WHEN_RE = re.compile(
    r"\b(?:stopWhen|stop_when)\s*:\s*(?:\[[^\]]*?)?(?:stepCountIs|isStepCount)\s*\(\s*"
    r"([0-9]+|[A-Za-z_$][\w$]*)\s*\)"
)
JS_CONST_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*([0-9]+)\b")
JS_TOOL_CONSTRUCT_RE = re.compile(
    r"\b(tool|createTool|server\.tool|new\s+(?:DynamicTool|StructuredTool|FunctionTool)|"
    r"defineTool)\s*\(\s*\{?"
)
JS_TOOL_NAME_RE = re.compile(r"\bname\s*:\s*['\"]([^'\"]+)['\"]")
JS_AGENT_CALL_RE = re.compile(
    r"(?:chat\.completions\.create|responses\.create|messages\.create|"
    r"generateText|streamText|ToolLoopAgent|Runner\.run|run\(|agent\.(?:generate|stream|run)|"
    r"generateContent|bindTools|\.invoke\(|\.kickoff\(|generateReply|initiateChat)"
)
JS_PAID_EVIDENCE_RE = re.compile(
    r"\b(?:fetch|axios|got|undici|superagent|ky|ofetch|openai|anthropic|stripe|"
    r"generateContent|chat\.completions|messages\.create|responses\.create)\b"
    r"|\.(?:get|post|put|patch|delete|request|send|create|invoke|execute)\s*\("
)
# A tool handler that tracks money is billable even when the transport is a
# local mock (a pretend vendor, a credit counter, an invoice builder). The
# guardrail must treat those handlers as paid API tools too.
MONEY_MARKER_RE = re.compile(
    r"(?i)(?:^|_)(?:paid|pay|billing|billed|charge|charged|cost|price|pricing|"
    r"credit|invoice|usd|fee|fees)(?:_|$)"
)


def _dotted(node: ast.AST) -> Optional[str]:
    parts: List[str] = []
    current: Optional[ast.AST] = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def _call_name(node: ast.Call) -> Optional[str]:
    name = _dotted(node.func)
    if name:
        return name
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
        inner = _dotted(node.func.value.func)
        if inner:
            return f"{inner}.{node.func.attr}"
    return None


def _kwargs(node: ast.Call) -> Dict[str, ast.AST]:
    return {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}


def _string(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        value = node.value.strip()
        return value or None
    return None


def _int_value(node: Optional[ast.AST]) -> Tuple[Optional[int], bool]:
    """Return (value, dynamic). ``dynamic`` means a name resolved to a bound."""
    if node is None:
        return None, False
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return None, False
        if isinstance(node.value, int):
            return node.value, False
        if isinstance(node.value, float) and node.value.is_integer():
            return int(node.value), False
        if isinstance(node.value, str) and node.value.strip().isdigit():
            return int(node.value.strip()), False
        return None, False
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value, dynamic = _int_value(node.operand)
        return (-value if value is not None else None), dynamic
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mult)):
        left, left_dynamic = _int_value(node.left)
        right, right_dynamic = _int_value(node.right)
        if left is not None and right is not None:
            return (left + right if isinstance(node.op, ast.Add) else left * right), False
        return None, left_dynamic or right_dynamic
    if isinstance(node, ast.Call):
        name = _dotted(node.func) or ""
        if name in {"int", "float"} and node.args:
            return _int_value(node.args[0])
        if name in {"os.getenv", "os.environ.get"} and len(node.args) >= 2:
            return _int_value(node.args[1])
    return None, False


def _function_name(node: ast.AST) -> Optional[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node.name
    return None


def _framework_for_name(name: str) -> Optional[str]:
    lowered = name.lower()
    if "chat.completions.create" in lowered or lowered.endswith("chat.completions"):
        return "openai-chat-completions"
    if "responses.create" in lowered:
        return "openai-responses"
    if "messages.create" in lowered or lowered.endswith("messages"):
        return "anthropic-messages"
    if lowered == "bind_tools" or lowered.endswith(".bind_tools") or lowered == "bindtools":
        return "langchain"
    if "agentexecutor" in lowered:
        return "langchain-agent-executor"
    if "create_react_agent" in lowered or "create_tool_calling_agent" in lowered or "initialize_agent" in lowered:
        return "langchain"
    if "toolnode" in lowered or "stategraph" in lowered:
        return "langgraph"
    if "functionagent" in lowered or "reactagent" in lowered or "agentrunner" in lowered:
        return "llamaindex"
    if lowered.startswith("crew") or lowered == "crew":
        return "crewai"
    if "assistantagent" in lowered or "userproxyagent" in lowered or "groupchat" in lowered:
        return "autogen"
    if "functionchoicebehavior" in lowered:
        return "semantic-kernel"
    if "usagelimits" in lowered:
        return "pydantic-ai"
    if lowered in {"codeagent", "toolcallingagent"}:
        return "smolagents"
    if lowered in {"runner.run", "runner.run_sync", "runner.run_streamed"}:
        return "openai-agents-sdk"
    if lowered in {"agent", "agent.with_config"}:
        return "agent-constructor"
    if "generate_content" in lowered or "generatecontent" in lowered:
        return "google-genai"
    if lowered in {"ai.generate", "generate"}:
        return "genkit"
    if lowered in {"generatetext", "streamtext", "toolloopagent"}:
        return "vercel-ai-sdk"
    if "agent.generate" in lowered or "agent.run" in lowered or "agent.stream" in lowered:
        return "generic-agent"
    return None


def _looks_like_paid_call(name: str) -> bool:
    is_http, _ = looks_like_http_call(name)
    if is_http:
        return True
    parts = name.split(".")
    root = parts[0] if parts else ""
    if root in SDK_ROOTS:
        return True
    lowered = name.lower()
    return any(
        token in lowered
        for token in (
            "chat.completions", "responses.create", "messages.create",
            "generatecontent", "generate_content", "function_declarations",
            "embeddings", "completion", "stripe", "payment",
        )
    )


class ToolScanVisitor(ast.NodeVisitor):
    """Collect tool definitions, agent calls, loops, and limit evidence."""

    def __init__(
        self,
        path: Path,
        text: str,
        paid_helpers: Optional[Dict[str, List[str]]] = None,
        model_helpers: Optional[Dict[str, List[str]]] = None,
        registry_nodes: Optional[Dict[str, ast.AST]] = None,
    ) -> None:
        self.path = path
        self.text = text
        # Function names defined in this module whose body reaches a paid HTTP
        # call or a model endpoint. A hand-written agent often wraps both in
        # local helpers, so the loop body contains no framework symbol.
        self.paid_helpers = paid_helpers or {}
        self.model_helpers = model_helpers or {}
        # Literal assignments (``TOOLS = [...]``) are only treated as tool
        # registries when an agent call actually passes that name as ``tools=``.
        # Registering every dict/list literal created fake tools from unrelated
        # data (cities, config maps, error payloads).
        self.registry_nodes = registry_nodes or {}
        self._resolving: set = set()
        self.scope: List[str] = []
        self.function_limits: List[List[Dict[str, Any]]] = [[]]
        self.module_limits: List[Dict[str, Any]] = []
        self.constants: Dict[str, Any] = {}
        self.scope_constants: List[Dict[str, Any]] = [{}]
        self.registries: Dict[str, List[Dict[str, Any]]] = {}
        self.functions: Dict[str, ast.AST] = {}
        self.imports: Dict[str, Tuple[str, str]] = {}
        self.tool_defs: List[Dict[str, Any]] = []
        self.agent_calls: List[Dict[str, Any]] = []
        self.loops: List[Dict[str, Any]] = []
        self.limits: List[Dict[str, Any]] = []
        self.tool_choice_required: List[Dict[str, Any]] = []

    # -- helpers ---------------------------------------------------------
    def _scope_name(self) -> str:
        return ".".join(self.scope) if self.scope else "<module>"

    def _line_text(self, node: ast.AST) -> str:
        return redact_snippet(ast.get_source_segment(self.text, node) or "")

    def _resolve_name(self, name: str) -> Tuple[Optional[int], bool]:
        for scope in reversed(self.scope_constants):
            if name in scope:
                value = scope[name]
                return value if isinstance(value, int) else None, not isinstance(value, int)
        if name in self.constants:
            value = self.constants[name]
            return value if isinstance(value, int) else None, not isinstance(value, int)
        return None, False

    def _limit_record(
        self,
        name: str,
        value: Optional[int],
        dynamic: bool,
        line: int,
        scope: str,
        source: str,
    ) -> None:
        kind = LIMIT_NAME_KINDS.get(name)
        if not kind:
            return
        record = {
            "name": name,
            "kind": kind,
            "value": value,
            "dynamic": dynamic,
            "file": str(self.path),
            "line": line,
            "scope": scope,
            "source": source,
        }
        self.limits.append(record)
        bucket = self.function_limits[-1] if self.scope else self.module_limits
        bucket.append(record)

    def _add_tool_def(
        self,
        name: Optional[str],
        handler: Optional[str],
        line: int,
        source: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not name and not handler:
            return
        record = {
            "name": name or handler or "<anonymous>",
            "handler": handler or name,
            "file": str(self.path),
            "line": line,
            "enclosing": self._scope_name(),
            "language": "python",
            "source": source,
            "confidence": "ast",
        }
        if extra:
            record.update(extra)
        self.tool_defs.append(record)

    def _register_tools_node(self, node: ast.AST, line: int, source: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            for element in node.elts:
                items.extend(self._tool_items(element, line))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                name = _string(key)
                handler = _dotted(value) if isinstance(value, (ast.Name, ast.Attribute)) else None
                items.append({"name": name, "handler": handler, "line": line, "source": source})
                if name or handler:
                    self._add_tool_def(name, handler, line, source)
        elif isinstance(node, (ast.Name, ast.Attribute)):
            key = _dotted(node)
            if key and key in self.registries:
                return [dict(item) for item in self.registries[key]]
            raw = self.registry_nodes.get(key) if key else None
            if raw is not None and key not in self._resolving:
                self._resolving.add(key)
                try:
                    items = self._register_tools_node(raw, line, source)
                finally:
                    self._resolving.discard(key)
                if key:
                    self.registries[key] = [dict(item) for item in items]
                return items
            # A bare parameter/constant name is not a tool definition. Keep
            # the site marked unresolved so it never borrows another file's
            # tools, but do not create a fake tool entry.
            return [{"name": key or "<unresolved>", "handler": None, "line": line, "source": source, "unresolved": True}]
        for item in items:
            if not item.get("unresolved") and (item.get("name") or item.get("handler")):
                self._add_tool_def(item.get("name"), item.get("handler"), line, item.get("source") or source)
        return items

    def _tool_items(self, element: ast.AST, line: int) -> List[Dict[str, Any]]:
        if isinstance(element, (ast.Name, ast.Attribute)):
            name = _dotted(element)
            return [{"name": name, "handler": name, "line": line, "source": "tools-list"}]
        if isinstance(element, ast.Dict):
            name: Optional[str] = None
            handler: Optional[str] = None
            for key, value in zip(element.keys, element.values):
                key_text = _string(key)
                if key_text in {"name", "tool_name"} and isinstance(value, ast.Constant) and isinstance(value.value, str):
                    name = value.value.strip() or name
                if key_text in {"function", "func", "handler", "execute", "run", "coroutine"}:
                    if isinstance(value, (ast.Name, ast.Attribute)):
                        handler = _dotted(value)
                    elif isinstance(value, ast.Dict):
                        for nested_key, nested_value in zip(value.keys, value.values):
                            nested_text = _string(nested_key)
                            if nested_text in {"name", "tool_name"} and isinstance(nested_value, ast.Constant) and isinstance(nested_value.value, str):
                                name = nested_value.value.strip() or name
                            if nested_text in {"function", "func", "handler"} and isinstance(nested_value, (ast.Name, ast.Attribute)):
                                handler = _dotted(nested_value)
                if key_text == "type" and isinstance(value, ast.Constant) and value.value == "function":
                    continue
            if name or handler:
                self._add_tool_def(name, handler, element.lineno, "tools-list-dict")
                return [{"name": name or handler, "handler": handler, "line": element.lineno, "source": "tools-list-dict"}]
        if isinstance(element, ast.Call):
            name = _call_name(element) or ""
            kwargs = _kwargs(element)
            tool_name = _string(kwargs.get("name"))
            handler_node = (
                kwargs.get("func") or kwargs.get("function") or kwargs.get("handler")
                or kwargs.get("execute") or kwargs.get("run") or kwargs.get("coroutine")
            )
            handler = _dotted(handler_node) if isinstance(handler_node, (ast.Name, ast.Attribute)) else None
            if name in TOOL_CONSTRUCTORS:
                if not tool_name:
                    for arg in element.args:
                        tool_name = _string(arg) or tool_name
                        if isinstance(arg, (ast.Name, ast.Attribute)) and not handler:
                            handler = _dotted(arg)
                self._add_tool_def(tool_name, handler, element.lineno, f"constructor:{name}")
                return [{"name": tool_name or handler, "handler": handler, "line": element.lineno, "source": f"constructor:{name}"}]
            if handler:
                self._add_tool_def(tool_name, handler, element.lineno, f"call:{name}")
                return [{"name": tool_name or handler, "handler": handler, "line": element.lineno, "source": f"call:{name}"}]
        return []

    # -- traversal -------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports[alias.asname or alias.name.split(".")[0]] = (alias.name, alias.name.split(".")[-1])
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            self.imports[alias.asname or alias.name] = (module, alias.name)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        value, dynamic = _int_value(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                if value is not None or dynamic:
                    self.scope_constants[-1][target.id] = value if value is not None else "<dynamic>"
                if target.id in LIMIT_NAME_KINDS:
                    self._limit_record(target.id, value, dynamic, node.lineno, self._scope_name(), "assignment")
            if isinstance(target, ast.Attribute):
                dotted = _dotted(target) or ""
                leaf = dotted.split(".")[-1]
                if leaf in LIMIT_NAME_KINDS:
                    self._limit_record(leaf, value, dynamic, node.lineno, self._scope_name(), "attribute-assignment")
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name) and node.value is not None:
            value, dynamic = _int_value(node.value)
            if value is not None or dynamic:
                self.scope_constants[-1][node.target.id] = value if value is not None else "<dynamic>"
            if node.target.id in LIMIT_NAME_KINDS:
                self._limit_record(node.target.id, value, dynamic, node.lineno, self._scope_name(), "annotated-assignment")
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._enter_function(node)
        self.generic_visit(node)
        self._exit_function()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._enter_function(node)
        self.generic_visit(node)
        self._exit_function()

    def _enter_function(self, node: ast.AST) -> None:
        name = getattr(node, "name", "")
        qualname = ".".join([*self.scope, name]) if self.scope else name
        self.functions[qualname] = node
        self.functions.setdefault(name, node)
        decorators = []
        for decorator in getattr(node, "decorator_list", []):
            decorators.append(_dotted(decorator.func if isinstance(decorator, ast.Call) else decorator) or "")
        if any(decorator in TOOL_DECORATORS or decorator.split(".")[-1] in TOOL_DECORATORS for decorator in decorators):
            self._add_tool_def(name, name, getattr(node, "lineno", 0), "decorator")
        self.scope.append(name)
        self.scope_constants.append({})
        self.function_limits.append([])

    def _exit_function(self) -> None:
        self.scope.pop()
        self.scope_constants.pop()
        self.function_limits.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.scope_constants.append({})
        self.function_limits.append([])
        self.generic_visit(node)
        self.scope.pop()
        self.scope_constants.pop()
        self.function_limits.pop()

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node) or ""
        kwargs = _kwargs(node)
        line = node.lineno
        scope = self._scope_name()

        # Limit kwargs on any call are evidence for the enclosing function or
        # for the agent call itself.
        for key, value in kwargs.items():
            if key in LIMIT_NAME_KINDS:
                resolved, dynamic = _int_value(value)
                if isinstance(value, (ast.Name, ast.Attribute)):
                    resolved, dynamic = self._resolve_name(_dotted(value) or "")
                self._limit_record(key, resolved, dynamic, line, scope, f"kwarg:{name or '<call>'}")

        # Tool definitions constructed by a call.
        if name in TOOL_CONSTRUCTORS or name.split(".")[-1] in TOOL_CONSTRUCTORS:
            tool_name = _string(kwargs.get("name"))
            handler_node = (
                kwargs.get("func") or kwargs.get("function") or kwargs.get("handler")
                or kwargs.get("execute") or kwargs.get("run") or kwargs.get("coroutine")
            )
            handler = _dotted(handler_node) if isinstance(handler_node, (ast.Name, ast.Attribute)) else None
            if not tool_name:
                for arg in node.args:
                    text = _string(arg)
                    if text:
                        tool_name = text
                    elif isinstance(arg, (ast.Name, ast.Attribute)) and not handler:
                        handler = _dotted(arg)
            if not handler and name.startswith(("register_function", "registerTool")):
                for arg in node.args:
                    if isinstance(arg, (ast.Name, ast.Attribute)):
                        handler = _dotted(arg)
                        break
            self._add_tool_def(tool_name, handler, line, f"constructor:{name}")

        # Tool lists passed to a model/agent call or bind_tools.
        registrations: List[Dict[str, Any]] = []
        for key in ("tools", "functions", "function_declarations", "toolsets", "local_tools"):
            if key in kwargs:
                registrations.extend(self._register_tools_node(kwargs[key], line, f"kwarg:{key}"))
        if name in {"bind_tools", "bindTools"} and node.args:
            registrations.extend(self._register_tools_node(node.args[0], line, "bind_tools"))
        # A local helper that performs the model/paid call often receives the
        # tool list positionally: ``ask_model(messages, TOOLS)``. Register that
        # list as tool definitions (no synthetic agent call: the enclosing loop
        # stays the single risk point).
        root_name = name.split(".")[0] if name else ""
        if root_name and (root_name in self.paid_helpers or root_name in self.model_helpers):
            for argument in node.args:
                if not isinstance(argument, (ast.Name, ast.Attribute)):
                    continue
                key_name = _dotted(argument) or ""
                if key_name in self.registry_nodes:
                    self._register_tools_node(argument, line, f"positional:{root_name}")
        if name in {"create_react_agent", "create_tool_calling_agent", "initialize_agent"}:
            for argument in node.args[1:]:
                registrations.extend(self._register_tools_node(argument, line, "positional-tools"))
        if registrations:
            self.agent_calls.append({
                "file": str(self.path),
                "line": line,
                "end_line": getattr(node, "end_lineno", line),
                "enclosing": scope,
                "framework": _framework_for_name(name) or "unknown",
                "symbol": name or "<call>",
                "snippet": self._line_text(node),
                "tools": _dedupe_items(registrations),
                "limits": _dedupe_limits(self.function_limits[-1] if self.scope else self.module_limits),
                "confidence": "ast",
            })
        elif name and _framework_for_name(name):
            framework = _framework_for_name(name) or "unknown"
            if framework in {
                "openai-agents-sdk", "langchain-agent-executor", "llamaindex",
                "crewai", "autogen", "semantic-kernel", "pydantic-ai",
                "smolagents", "google-genai", "genkit", "vercel-ai-sdk",
                "generic-agent", "langgraph",
            }:
                self.agent_calls.append({
                    "file": str(self.path),
                    "line": line,
                    "end_line": getattr(node, "end_lineno", line),
                    "enclosing": scope,
                    "framework": framework,
                    "symbol": name,
                    "snippet": self._line_text(node),
                    "tools": [],
                    "limits": _dedupe_limits(self.function_limits[-1] if self.scope else self.module_limits),
                    "confidence": "ast",
                })

        tool_choice = kwargs.get("tool_choice") or kwargs.get("toolChoice")
        choice_text = _string(tool_choice)
        if choice_text in {"required", "any"}:
            self.tool_choice_required.append({
                "file": str(self.path), "line": line, "enclosing": scope,
                "framework": _framework_for_name(name) or "unknown",
                "value": choice_text,
            })

        # A dispatcher call is evidence for its enclosing tool loop, not a
        # risk point on its own. Emitting a site per call double-counted every
        # agent loop (one site for the loop, one per dispatch call).
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        self._record_loop(node, node.body, "while-true" if _is_true(node.test) else "while-condition", node.test)
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self._record_loop(node, node.body, "for-loop", node.iter)
        self.generic_visit(node)

    def _record_loop(self, node: ast.AST, body: List[ast.AST], kind: str, test: ast.AST) -> None:
        agent_count, execution_count, choice, paid_evidence = _loop_contents(body)
        bound = _loop_bound(node, test, self, kind)
        signals: List[str] = []
        paid_helper_calls: List[str] = []
        model_helper_calls: List[str] = []
        for statement in body:
            snippet = ast.get_source_segment(self.text, statement) or ""
            for token in AGENT_SIGNAL_TOKENS:
                if token in snippet and token not in signals:
                    signals.append(token)
            for child in ast.walk(statement):
                if not isinstance(child, ast.Call):
                    continue
                name = _call_name(child) or ""
                root = name.split(".")[0] if name else ""
                line_text = f"{name} at {getattr(child, 'lineno', '?')}"
                if root in self.paid_helpers and line_text not in paid_helper_calls:
                    paid_helper_calls.append(line_text)
                if root in self.model_helpers and line_text not in model_helper_calls:
                    model_helper_calls.append(line_text)
        self.loops.append({
            "file": str(self.path),
            "line": getattr(node, "lineno", 0),
            "end_line": getattr(node, "end_lineno", getattr(node, "lineno", 0)),
            "enclosing": self._scope_name(),
            "kind": kind,
            "test": redact_snippet(ast.get_source_segment(self.text, test) or "")[:300],
            "bound": bound,
            "tool_execution": execution_count > 0,
            "agent_calls": agent_count,
            "tool_choice_required": choice,
            "agent_signals": signals[:8],
            "paid_helper_calls": paid_helper_calls[:8],
            "model_helper_calls": model_helper_calls[:8],
            "paid_evidence": paid_evidence,
            "limits": _dedupe_limits(self.function_limits[-1] if self.scope else self.module_limits),
            "confidence": "ast",
        })


def _is_true(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _loop_contents(body: Iterable[ast.AST]) -> Tuple[int, int, bool, List[str]]:
    agent_count = 0
    execution_count = 0
    choice = False
    paid_evidence: List[str] = []
    for statement in body:
        for child in ast.walk(statement):
            if not isinstance(child, ast.Call):
                continue
            name = _call_name(child) or ""
            if _framework_for_name(name) and (
                "tools" in _kwargs(child) or "functions" in _kwargs(child)
                or _framework_for_name(name) not in {"openai-chat-completions", "openai-responses", "anthropic-messages"}
            ):
                agent_count += 1
            if name.split(".")[-1] in TOOL_EXECUTION_HINTS:
                execution_count += 1
            if name and _looks_like_paid_call(name):
                paid_evidence.append(f"{name} at {getattr(child, 'lineno', '?')}")
            choice_value = _string(_kwargs(child).get("tool_choice") or _kwargs(child).get("toolChoice"))
            if choice_value in {"required", "any"}:
                choice = True
    return agent_count, execution_count, choice, paid_evidence[:8]


def _loop_bound(node: ast.AST, test: ast.AST, visitor: ToolScanVisitor, kind: str) -> Optional[Dict[str, Any]]:
    # ``for _ in range(N)`` / ``range(0, N)``.
    if isinstance(node, ast.For):
        target = test
        if isinstance(target, ast.Call) and (_dotted(target.func) or "").endswith("range") and target.args:
            last = target.args[-1]
            value, dynamic = _int_value(last)
            if value is None and isinstance(last, (ast.Name, ast.Attribute)):
                value, dynamic = visitor._resolve_name(_dotted(last) or "")
            if value is not None or dynamic:
                return {
                    "status": "bounded-by-loop",
                    "kind": "loop-range",
                    "name": _dotted(last) if isinstance(last, (ast.Name, ast.Attribute)) else "range",
                    "value": value,
                    "dynamic": dynamic,
                    "evidence": f"for ... in range({_dotted(last) or value})",
                    "line": getattr(node, "lineno", 0),
                }
        return None
    # ``while counter < N``.
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left = test.left
        right = test.comparators[0]
        for counter, bound_node, op in (
            (left, right, test.ops[0]),
            (right, left, test.ops[0]),
        ):
            if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.NotEq)):
                value, dynamic = _int_value(bound_node)
                if value is None and isinstance(bound_node, (ast.Name, ast.Attribute)):
                    value, dynamic = visitor._resolve_name(_dotted(bound_node) or "")
                if value is not None or dynamic:
                    return {
                        "status": "bounded-by-loop",
                        "kind": "loop-condition",
                        "name": _dotted(bound_node) if isinstance(bound_node, (ast.Name, ast.Attribute)) else "literal",
                        "value": value,
                        "dynamic": dynamic,
                        "evidence": redact_snippet(ast.get_source_segment(visitor.text, test) or ""),
                        "line": getattr(node, "lineno", 0),
                    }
    # ``while True: ... if counter >= N: break`` (also a for-loop break).
    body = getattr(node, "body", []) or []
    for statement in body:
        for child in ast.walk(statement):
            if not isinstance(child, ast.If):
                continue
            if not any(isinstance(item, ast.Break) for item in ast.walk(child)):
                continue
            if isinstance(child.test, ast.Compare) and len(child.test.ops) == 1:
                bound_node = child.test.comparators[0]
                value, dynamic = _int_value(bound_node)
                if value is None and isinstance(bound_node, (ast.Name, ast.Attribute)):
                    value, dynamic = visitor._resolve_name(_dotted(bound_node) or "")
                if value is not None or dynamic:
                    return {
                        "status": "bounded-by-loop",
                        "kind": "loop-break",
                        "name": _dotted(bound_node) if isinstance(bound_node, (ast.Name, ast.Attribute)) else "literal",
                        "value": value,
                        "dynamic": dynamic,
                        "evidence": redact_snippet(ast.get_source_segment(visitor.text, child.test) or ""),
                        "line": getattr(node, "lineno", 0),
                    }
    return None


def _dedupe_items(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    result = []
    for item in items:
        key = (item.get("name"), item.get("handler"), item.get("line"))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _dedupe_limits(limits: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    result = []
    for item in limits:
        key = (item.get("name"), item.get("value"), item.get("line"))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _tool_definition_from_items(
    items: List[Dict[str, Any]],
    file: str,
) -> List[Dict[str, Any]]:
    """Create tool definition records from a tools list."""
    records: List[Dict[str, Any]] = []
    for item in items:
        handler = item.get("handler") or item.get("name")
        records.append({
            "name": item.get("name") or handler or "<anonymous>",
            "handler": handler,
            "file": file,
            "line": int(item.get("line") or 0),
            "language": "python",
            "source": item.get("source") or "tools-list",
            "confidence": "ast",
        })
    return records


def _looks_like_tool_registry(node: ast.AST) -> bool:
    """True for literals shaped like OpenAI/LangChain tool registries.

    Only these are candidates for lazy resolution; an arbitrary dict literal
    (city table, config map, error payload) must never become a tool list.
    """
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for element in node.elts:
            if isinstance(element, ast.Dict):
                keys = {_string(key) for key in element.keys}
                if keys & {"name", "tool_name", "function", "func", "handler", "type"}:
                    return True
            elif isinstance(element, ast.Call):
                call_name = (_call_name(element) or "").split(".")[-1]
                if call_name in TOOL_CONSTRUCTORS:
                    return True
        return False
    if isinstance(node, ast.Dict):
        values = [value for value in node.values if value is not None]
        if not values:
            return False
        return all(
            isinstance(value, (ast.Name, ast.Attribute, ast.Call, ast.Dict))
            for value in values
        )
    return False


def _registry_nodes(tree: ast.AST) -> Dict[str, ast.AST]:
    """Collect literal assignments that *may* be tool registries.

    Nothing is registered up front. A name only becomes a tool definition when
    an agent call passes it through ``tools=`` / ``bind_tools`` or as a
    positional argument to a local model/paid helper; otherwise a plain data
    dict (city table, config map, error payload) would be reported as a tool.
    Both ``NAME = [...]`` and ``self.name = [...]`` are collected.
    """
    nodes: Dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _looks_like_tool_registry(node.value):
            for target in node.targets:
                key = _dotted(target) if isinstance(target, (ast.Name, ast.Attribute)) else None
                if key:
                    nodes[key] = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and node.value is not None
            and _looks_like_tool_registry(node.value)
        ):
            key = _dotted(node.target) if isinstance(node.target, (ast.Name, ast.Attribute)) else None
            if key:
                nodes[key] = node.value
    return nodes


def _billing_markers(node: ast.AST, handler_name: str) -> List[str]:
    """Money/billing identifiers inside a handler body.

    A local mock vendor (``paid_api_cost_usd += PRICE``) or a credit counter is
    still a billable API from the guardrail's point of view, even though no
    ``requests`` call appears in the handler.
    """
    hits: List[str] = []

    def add(value: Optional[str]) -> None:
        if not value or not isinstance(value, str):
            return
        leaf = value.split(".")[-1]
        if MONEY_MARKER_RE.search(leaf) and leaf not in hits:
            hits.append(leaf)

    add(handler_name)
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            add(child.id)
        elif isinstance(child, ast.Attribute):
            add(child.attr)
        elif isinstance(child, ast.keyword):
            add(child.arg)
    return hits[:5]


def _local_helper_kinds(tree: ast.AST) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Map local function names to the paid/model calls inside their bodies.

    A hand-written agent usually wraps the model request and the paid tool in
    plain helpers, so the loop body calls ``ask_llm()`` and ``fetch_order()``
    instead of a framework symbol. The loop is still an agent tool loop, and the
    scanner must see the paid path without inventing framework detections.
    """
    paid: Dict[str, List[str]] = {}
    model: Dict[str, List[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        paid_hits: List[str] = []
        model_hits: List[str] = []
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            name = _call_name(child) or ""
            if not name:
                continue
            evidence = f"{name} at {getattr(child, 'lineno', '?')}"
            if _looks_like_paid_call(name):
                if evidence not in paid_hits:
                    paid_hits.append(evidence)
            elif _framework_for_name(name):
                if evidence not in model_hits:
                    model_hits.append(evidence)
        if paid_hits:
            paid.setdefault(node.name, paid_hits[:5])
        if model_hits:
            model.setdefault(node.name, model_hits[:5])
    return paid, model


def scan_python_file(path: Path, text: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "tool_defs": [], "agent_calls": [], "loops": [], "limits": [],
        "tool_choice_required": [], "functions": {}, "imports": {},
        "parse_error": None,
    }
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        result["parse_error"] = f"{path}: syntax error at line {exc.lineno}"
        return result
    paid_helpers, model_helpers = _local_helper_kinds(tree)
    visitor = ToolScanVisitor(path, text, paid_helpers, model_helpers, _registry_nodes(tree))
    visitor.visit(tree)
    result.update({
        "tool_defs": visitor.tool_defs,
        "agent_calls": visitor.agent_calls,
        "loops": visitor.loops,
        "limits": visitor.limits,
        "tool_choice_required": visitor.tool_choice_required,
        "functions": visitor.functions,
        "imports": visitor.imports,
    })
    return result


# ---------------------------------------------------------------------------
# TypeScript / JavaScript regex channel
# ---------------------------------------------------------------------------

def _js_block_end(lines: List[str], start: int) -> int:
    """Best-effort brace matching for a JS/TS block; returns a 1-based end line."""
    depth = 0
    started = False
    for index in range(start, min(len(lines), start + 400)):
        for character in lines[index]:
            if character == "{":
                depth += 1
                started = True
            elif character == "}":
                depth -= 1
                if started and depth <= 0:
                    return index + 1
    return start + 1


def scan_js_text(path: Path, text: str) -> Dict[str, Any]:
    lines = text.splitlines()
    constants: Dict[str, int] = {}
    for line in lines:
        for match in JS_CONST_RE.finditer(line):
            constants[match.group(1)] = int(match.group(2))
    tool_defs: List[Dict[str, Any]] = []
    agent_calls: List[Dict[str, Any]] = []
    loops: List[Dict[str, Any]] = []
    limits: List[Dict[str, Any]] = []
    seen_defs = set()

    def paid_evidence(start: int, end: int) -> List[str]:
        evidence: List[str] = []
        for index in range(max(0, start), min(len(lines), end)):
            match = JS_PAID_EVIDENCE_RE.search(lines[index])
            if match:
                evidence.append(f"{match.group(0)} at {index + 1}")
        return evidence[:8]

    for index, line in enumerate(lines):
        for match in JS_TOOL_CONSTRUCT_RE.finditer(line):
            name_match = JS_TOOL_NAME_RE.search(line)
            if not name_match:
                window = "\n".join(lines[index:index + 20])
                name_match = JS_TOOL_NAME_RE.search(window)
            name = name_match.group(1) if name_match else None
            if not name:
                const_match = re.search(
                    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:tool|createTool|defineTool|new\s+\w+Tool)\s*\(",
                    line,
                )
                name = const_match.group(1) if const_match else f"<anonymous@{index + 1}>"
            key = (name, index + 1)
            if key in seen_defs:
                continue
            seen_defs.add(key)
            evidence = paid_evidence(index, index + 30)
            tool_defs.append({
                "name": name,
                "handler": name,
                "file": str(path),
                "line": index + 1,
                "language": "typescript",
                "source": f"constructor:{match.group(1)}",
                "confidence": "regex",
                "paid_evidence": evidence,
            })

        # Limits anywhere in the file are attached to nearby sites.
        for limit_match in JS_LIMIT_RE.finditer(line):
            name = limit_match.group(1)
            raw_value = limit_match.group(2)
            value = int(raw_value) if raw_value.isdigit() else constants.get(raw_value)
            limits.append({
                "name": name,
                "kind": LIMIT_NAME_KINDS.get(name, "unknown"),
                "value": value,
                "dynamic": value is None,
                "file": str(path),
                "line": index + 1,
                "scope": "<module>",
                "source": "js-regex",
            })
        for stop_match in JS_STOP_WHEN_RE.finditer(line):
            raw_value = stop_match.group(1)
            value = int(raw_value) if raw_value.isdigit() else constants.get(raw_value)
            limits.append({
                "name": "stepCountIs",
                "kind": "loop",
                "value": value,
                "dynamic": value is None,
                "file": str(path),
                "line": index + 1,
                "scope": "<module>",
                "source": "vercel-ai-sdk-stopWhen",
            })

    def nearby_limits(center: int, radius: int = 80) -> List[Dict[str, Any]]:
        return [
            item for item in limits
            if abs(int(item.get("line") or 0) - center) <= radius
        ]

    def nearest_agent_call(center: int, radius: int = 80) -> Optional[Dict[str, Any]]:
        candidates = [
            item for item in agent_calls
            if abs(int(item.get("line") or 0) - center) <= radius
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda item: abs(int(item.get("line") or 0) - center))

    # Agent calls: a known model/agent API with a tools mention nearby.
    for index, line in enumerate(lines):
        if re.match(r"^\s*(?:import|export\s+\{[^}]*\}\s+from|.*=\s*require\()", line):
            continue
        if not JS_AGENT_CALL_RE.search(line):
            continue
        window = "\n".join(lines[max(0, index - 12):index + 12])
        if not re.search(r"\btools\b|\bfunctions\b|bindTools|ToolNode", window):
            continue
        framework = "vercel-ai-sdk" if re.search(r"generateText|streamText|ToolLoopAgent|stepCountIs", window) else (
            "openai-agents-sdk" if re.search(r"Runner\.run", window) else (
                "langchain" if re.search(r"bindTools|AgentExecutor|tool\(", window) else (
                    "langgraph" if re.search(r"ToolNode|StateGraph", window) else "generic-agent"
                )
            )
        )
        agent_calls.append({
            "file": str(path),
            "line": index + 1,
            "end_line": index + 1,
            "enclosing": "<module>",
            "framework": framework,
            "symbol": line.strip()[:200],
            "snippet": redact_snippet(line.strip()),
            "tools": [],
            "limits": nearby_limits(index + 1),
            "confidence": "regex",
        })

    def loop_bound(index: int, kind: str, line: str) -> Optional[Dict[str, Any]]:
        if kind == "for":
            match = re.search(r"<\s*([0-9]+|[A-Za-z_$][\w$]*)", line)
            if match:
                raw = match.group(1)
                value = int(raw) if raw.isdigit() else constants.get(raw)
                if value is not None or not raw.isdigit():
                    return {
                        "status": "bounded-by-loop", "kind": "loop-range",
                        "name": raw, "value": value, "dynamic": value is None,
                        "evidence": line.strip()[:300], "line": index + 1,
                    }
        if re.search(r"while\s*\(\s*true\s*\)", line):
            return None
        match = re.search(r"(?:<|<=|>|>=)\s*([0-9]+|[A-Za-z_$][\w$]*)", line)
        if match:
            raw = match.group(1)
            value = int(raw) if raw.isdigit() else constants.get(raw)
            if value is not None or not raw.isdigit():
                return {
                    "status": "bounded-by-loop", "kind": "loop-condition",
                    "name": raw, "value": value, "dynamic": value is None,
                    "evidence": line.strip()[:300], "line": index + 1,
                }
        return None

    for index, line in enumerate(lines):
        kind = None
        if re.search(r"\bwhile\s*\(", line):
            kind = "while"
        elif re.search(r"\bfor\s*\(", line):
            kind = "for"
        if not kind:
            continue
        block_end = _js_block_end(lines, index)
        body = "\n".join(lines[index:block_end])
        signals = sorted({
            match.group(0)
            for match in re.finditer(
                r"tool_calls|toolCalls|tool_use|toolUse|function_call|functionCall|"
                r"tool_call_id|toolCallId|role\s*:\s*['\"]tool['\"]",
                body,
            )
        })
        loop_paid = paid_evidence(index, block_end)
        handwritten = bool(signals) and bool(loop_paid)
        if not (
            JS_AGENT_CALL_RE.search(body)
            or re.search(r"\b(?:executeTool|callTool|runTool|dispatchTool|handleToolCall)\b", body)
            or re.search(r"\btool\.(?:execute|run|call)\b", body)
            or handwritten
        ):
            continue
        forward_calls = [
            item for item in agent_calls
            if 0 <= int(item.get("line") or 0) - (index + 1) <= max(1, block_end - index)
        ]
        loops.append({
            "file": str(path),
            "line": index + 1,
            "end_line": block_end,
            "enclosing": "<module>",
            "kind": "while-loop" if kind == "while" else "for-loop",
            "test": redact_snippet(line.strip()),
            "bound": loop_bound(index, kind, line),
            "tool_execution": bool(re.search(r"\b(?:executeTool|callTool|runTool|dispatchTool|handleToolCall|tool\.(?:execute|run|call))\b", body)),
            "agent_calls": len(forward_calls),
            "tool_choice_required": bool(re.search(r"tool_choice\s*:\s*['\"](?:required|any)['\"]", body)),
            "agent_signals": signals[:8],
            "paid_helper_calls": [],
            "model_helper_calls": [],
            "paid_evidence": loop_paid,
            "limits": nearby_limits(index + 1),
            "confidence": "regex",
        })

    return {
        "tool_defs": tool_defs,
        "agent_calls": agent_calls,
        "loops": loops,
        "limits": limits,
        "tool_choice_required": [],
        "functions": {},
        "imports": {},
        "parse_error": None,
    }


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def _resolve_paid_tools(
    tool_defs: List[Dict[str, Any]],
    handler_index: Dict[str, List[Tuple[Path, str, ast.AST]]],
    imports_by_file: Dict[str, Dict[str, Tuple[str, str]]],
) -> List[Dict[str, Any]]:
    resolved: List[Dict[str, Any]] = []
    for tool in tool_defs:
        item = dict(tool)
        handler = str(item.get("handler") or item.get("name") or "")
        evidence = list(item.get("paid_evidence") or [])
        handler_file = None
        handler_line = None
        if evidence:
            item["paid_api"] = True
        else:
            candidates: List[Tuple[Path, str, ast.AST]] = []
            if handler:
                if handler in handler_index:
                    candidates = handler_index[handler]
                else:
                    imports = imports_by_file.get(str(item.get("file")) or "", {})
                    imported = imports.get(handler.split(".")[0])
                    if imported:
                        module, name = imported
                        candidates = handler_index.get(f"{module}.{name}") or handler_index.get(name) or []
                    else:
                        candidates = handler_index.get(handler) or []
            # The same function is indexed under its bare and module-qualified
            # name; dedupe before deciding the handler is ambiguous.
            deduped: List[Tuple[Path, str, ast.AST]] = []
            seen_handlers = set()
            for candidate in candidates:
                dedupe_key = (str(candidate[0]), getattr(candidate[2], "lineno", 0))
                if dedupe_key in seen_handlers:
                    continue
                seen_handlers.add(dedupe_key)
                deduped.append(candidate)
            candidates = deduped
            billing: List[str] = []
            if len(candidates) == 1:
                handler_path, handler_text, node = candidates[0]
                handler_file = str(handler_path)
                handler_line = getattr(node, "lineno", None)
                found: List[str] = []
                for depth_node in [node]:
                    for child in ast.walk(depth_node):
                        if not isinstance(child, ast.Call):
                            continue
                        name = _call_name(child) or ""
                        if name and _looks_like_paid_call(name):
                            found.append(f"{name} at {handler_path.name}:{getattr(child, 'lineno', '?')}")
                if found:
                    evidence = found[:8]
                else:
                    billing = _billing_markers(node, handler)
            if evidence:
                item["paid_api"] = True
            elif billing:
                item["paid_api"] = True
                item["confidence"] = "heuristic"
                evidence = [f"billing markers in handler: {', '.join(billing)}"]
            elif candidates:
                item["paid_api"] = False
            else:
                item["paid_api"] = None
        item["paid_evidence"] = evidence
        if handler_file:
            item["handler_file"] = handler_file
        if handler_line:
            item["handler_line"] = handler_line
        if item.get("paid_api") is None:
            name_text = f"{item.get('name')} {handler}".lower()
            item["paid_api_unknown"] = any(
                token in name_text
                for token in ("api", "http", "fetch", "request", "search", "pay", "llm", "chat", "completion", "order", "send")
            )
        resolved.append(item)
    return resolved


def _find_tools_for_site(
    site: Dict[str, Any],
    tool_defs: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    items = site.get("tools") or []
    site_file = str(site.get("file") or "")
    if items:
        matched: List[Dict[str, Any]] = []
        for item in items:
            key = item.get("handler") or item.get("name")
            for tool in tool_defs:
                if str(tool.get("file")) == site_file and (
                    tool.get("handler") == key or tool.get("name") == item.get("name")
                ):
                    matched.append(tool)
        if matched:
            return _unique_tools(matched)
        # The site named its tools, but they could not be resolved to a
        # definition. Never borrow another file's tools: that creates false
        # paid-tool associations.
        return []
    # No explicit list: only use tools defined in the same file. Borrowing the
    # project-wide inventory attached unrelated tools to loops and produced
    # false paid-tool associations across files.
    same_file = [tool for tool in tool_defs if str(tool.get("file")) == site_file]
    if same_file:
        return _unique_tools(same_file)
    return []


def _unique_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    result = []
    for tool in tools:
        key = (tool.get("name"), tool.get("file"), tool.get("line"))
        if key in seen:
            continue
        seen.add(key)
        result.append(tool)
    return result


def _limit_status(
    site: Dict[str, Any],
    framework: str,
) -> Dict[str, Any]:
    bound = site.get("bound")
    if isinstance(bound, dict) and bound.get("status") == "bounded-by-loop":
        return dict(bound)
    limits = site.get("limits") or []
    sufficient = [item for item in limits if item.get("kind") in SUFFICIENT_LIMIT_KINDS]
    if sufficient:
        preferred = next((item for item in sufficient if item.get("kind") == "tool_budget"), sufficient[0])
        return {
            "status": "bounded",
            "kind": preferred.get("kind"),
            "name": preferred.get("name"),
            "value": preferred.get("value"),
            "dynamic": preferred.get("dynamic"),
            "evidence": f"{preferred.get('name')} at {preferred.get('file')}:{preferred.get('line')}",
            "line": preferred.get("line"),
            "source": "explicit-limit",
        }
    retry = [item for item in limits if item.get("kind") == "retry"]
    if retry:
        item = retry[0]
        return {
            "status": "retry-only",
            "kind": "retry",
            "name": item.get("name"),
            "value": item.get("value"),
            "dynamic": item.get("dynamic"),
            "evidence": f"{item.get('name')} at {item.get('file')}:{item.get('line')}; retries do not bound the agent loop",
            "line": item.get("line"),
            "source": "retry-limit",
        }
    time_limits = [item for item in limits if item.get("kind") == "time"]
    if time_limits:
        item = time_limits[0]
        return {
            "status": "time-bounded",
            "kind": "time",
            "name": item.get("name"),
            "value": item.get("value"),
            "dynamic": item.get("dynamic"),
            "evidence": f"{item.get('name')} at {item.get('file')}:{item.get('line')}; time does not bound the call count",
            "line": item.get("line"),
            "source": "time-limit",
        }
    default = FRAMEWORK_DEFAULTS.get(framework)
    if default:
        return {
            "status": "default-bounded",
            "kind": "framework-default",
            "name": default.get("name"),
            "value": default.get("value"),
            "dynamic": False,
            "evidence": f"{framework} default {default.get('name')}={default.get('value')} (not explicit in this project)",
            "line": None,
            "source": "framework-default",
        }
    if site.get("kind") == "tool-execution":
        return {
            "status": "unknown",
            "kind": "none",
            "name": None,
            "value": None,
            "dynamic": False,
            "evidence": "tool execution detected without a visible agent loop; inspect the dispatcher caller",
            "line": None,
            "source": "none",
        }
    if site.get("kind") == "framework-managed" and not site.get("manages_loop"):
        return {
            "status": "unknown",
            "kind": "none",
            "name": None,
            "value": None,
            "dynamic": False,
            "evidence": "model/tool binding found outside a visible loop; inspect the caller that repeats it",
            "line": None,
            "source": "none",
        }
    if site.get("kind") in {"while-true", "while-condition", "while-loop", "for-loop", "for-loop-js"}:
        return {
            "status": "unbounded",
            "kind": "none",
            "name": None,
            "value": None,
            "dynamic": False,
            "evidence": "loop has no loop/tool-call limit",
            "line": None,
            "source": "none",
        }
    return {
        "status": "unbounded",
        "kind": "none",
        "name": None,
        "value": None,
        "dynamic": False,
        "evidence": "agent-managed tool loop has no explicit limit",
        "line": None,
        "source": "none",
    }


def _risk_for(limit_status: str, paid_tools: List[Dict[str, Any]], unknown_tools: List[Dict[str, Any]]) -> str:
    has_paid = bool(paid_tools)
    has_unknown = bool(unknown_tools)
    if limit_status in {"unbounded", "unknown"}:
        return "CRITICAL" if (has_paid or has_unknown) else "HIGH"
    if limit_status in {"retry-only", "time-bounded"}:
        return "CRITICAL" if has_paid else "HIGH"
    if limit_status == "default-bounded":
        return "HIGH" if (has_paid or has_unknown) else "MEDIUM"
    if limit_status in {"bounded", "bounded-by-loop"}:
        return "MEDIUM" if has_paid else "LOW"
    return "HIGH"


def _recommendation(limit: Dict[str, Any], paid_tools: List[Dict[str, Any]]) -> str:
    status = limit.get("status")
    if status in {"bounded", "bounded-by-loop"} and not paid_tools:
        return "Loop is bounded; no paid tool was found. Re-check if a tool handler later gains an API call."
    if status in {"bounded", "bounded-by-loop"}:
        return "Keep the limit, verify its value at runtime, and wrap the tool dispatcher with tool_call_counter so the 100-tool-call hard stop also applies."
    if status == "default-bounded":
        return "Add an explicit max steps/turns/tool-calls limit for this agent; do not rely on a framework default that can change. Wrap the dispatcher with tool_call_counter."
    if status in {"retry-only", "time-bounded"}:
        return "Retries/timeouts do not bound the agent loop. Add max steps/turns or max tool calls, and wrap the dispatcher with tool_call_counter."
    return "Add an explicit max steps/turns/tool-calls limit and a per-tool retry cap before running; wrap the dispatcher with tool_call_counter (100-call hard stop, exit 102) in the instrumented copy."


def _build_sites(
    parsed: List[Dict[str, Any]],
    tool_defs: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    sites: List[Dict[str, Any]] = []
    for result in parsed:
        file = str(result.get("path") or "")
        agent_calls = result.get("agent_calls") or []
        loops = result.get("loops") or []
        for loop in loops:
            # A bare dispatcher call is not a loop and not a risk point by
            # itself; it is evidence inside its enclosing agent loop.
            if str(loop.get("kind") or "") == "tool-execution":
                continue
            start = int(loop.get("line") or 0)
            end = int(loop.get("end_line") or start)
            inside = [
                call for call in agent_calls
                if start <= int(call.get("line") or 0) <= end
            ]
            # A hand-written agent loop calls local wrappers instead of a
            # framework symbol: tool-call signals plus a paid path (direct,
            # through a local helper, or through a resolved paid tool) is an
            # agent tool loop even without a framework match.
            handwritten = bool(
                not inside
                and not loop.get("tool_execution")
                and not loop.get("tool_choice_required")
                and not int(loop.get("agent_calls") or 0)
                and loop.get("agent_signals")
                and (
                    loop.get("paid_evidence")
                    or loop.get("paid_helper_calls")
                    or loop.get("model_helper_calls")
                )
            )
            if (
                not inside
                and not loop.get("tool_execution")
                and not loop.get("tool_choice_required")
                and not int(loop.get("agent_calls") or 0)
                and not handwritten
            ):
                continue
            site = dict(loop)
            site["file"] = file
            site["agent_calls_detail"] = inside
            site["tools"] = _unique_items([tool for call in inside for tool in call.get("tools") or []])
            site["framework"] = (inside[0].get("framework") if inside else ("hand-written-tool-loop" if handwritten else "unknown"))
            site["handwritten"] = handwritten
            site["paid_tools"] = _find_tools_for_site(site, tool_defs)
            if not any(tool.get("paid_api") is True for tool in site["paid_tools"]) and site.get("paid_evidence"):
                site["paid_tools"] = [
                    *site["paid_tools"],
                    {
                        "name": "inline-paid-call",
                        "handler": None,
                        "file": file,
                        "line": int(site.get("line") or 0),
                        "paid_api": True,
                        "paid_evidence": site.get("paid_evidence"),
                        "synthetic": True,
                    },
                ]
            sites.append(site)
        # Framework-managed calls outside any loop.
        for call in agent_calls:
            line = int(call.get("line") or 0)
            if any(
                int(loop.get("line") or 0) <= line <= int(loop.get("end_line") or line)
                for loop in loops
            ):
                continue
            site = dict(call)
            site["file"] = file
            site["kind"] = "framework-managed"
            site["bound"] = None
            site["manages_loop"] = _manages_loop(str(call.get("symbol") or ""))
            site["agent_calls_detail"] = [call]
            site["tools"] = call.get("tools") or []
            site["paid_tools"] = _find_tools_for_site(site, tool_defs)
            sites.append(site)
    return _drop_contained_sites(sites)


LOOP_SITE_KINDS = {
    "while-true", "while-condition", "while-loop", "while-condition-js",
    "for-loop", "for-loop-js",
}


def _drop_contained_sites(sites: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Report one risk point per agent loop: keep the outer loop only.

    An agent loop usually contains an inner ``for call in message.tool_calls``
    dispatch loop. Both match the same tool-call signals, and the guardrail
    definition says the whole place counts once. Any loop site fully contained
    in another loop site of the same file is therefore dropped, no matter which
    framework (or hand-written) shape created it.
    """
    loops = [site for site in sites if site.get("kind") in LOOP_SITE_KINDS]
    result: List[Dict[str, Any]] = []
    for site in sites:
        if site.get("kind") not in LOOP_SITE_KINDS:
            result.append(site)
            continue
        start = int(site.get("line") or 0)
        end = int(site.get("end_line") or start)
        nested = any(
            other is not site
            and other.get("file") == site.get("file")
            and int(other.get("line") or 0) <= start
            and int(other.get("end_line") or 0) >= end
            and (
                int(other.get("end_line") or 0) - int(other.get("line") or 0)
                > end - start
            )
            for other in loops
        )
        if not nested:
            result.append(site)
    return result


def _manages_loop(symbol: str) -> bool:
    """True only for framework entry points that own the tool loop."""
    lowered = symbol.lower()
    return any(
        token in lowered
        for token in (
            "runner.run", "agentexecutor", "create_react_agent", "create_tool_calling_agent",
            "initialize_agent", "reactagent", "functionagent", "codeagent", "toolcallingagent",
            "crew", "assistantagent", "ai.generate", "generate_content", "generatetext",
            "streamtext", "toolloopagent", "kickoff", "initiate_chat", "agent.run",
            "agent.generate", "agent.stream",
        )
    )


def _unique_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    result = []
    for item in items:
        key = (item.get("name"), item.get("handler"), item.get("line"))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def scan(root: Path, only: Optional[Sequence[Path]] = None) -> Dict[str, Any]:
    files, notes = iter_files(root, only)
    skill_scripts = SCRIPT_DIR.resolve()
    filtered: List[Path] = []
    for path in files:
        try:
            resolved = path.resolve()
            if resolved == skill_scripts or skill_scripts in resolved.parents:
                # Never scan the scanner itself (or its sibling skill scripts).
                continue
            if resolved == SKILL_DIR.resolve() or SKILL_DIR.resolve() in resolved.parents:
                continue
        except OSError:
            pass
        filtered.append(path)
    files = filtered

    parsed: List[Dict[str, Any]] = []
    tool_defs: List[Dict[str, Any]] = []
    agent_calls: List[Dict[str, Any]] = []
    loops: List[Dict[str, Any]] = []
    limits: List[Dict[str, Any]] = []
    tool_choice_required: List[Dict[str, Any]] = []
    errors: List[str] = []
    handler_index: Dict[str, List[Tuple[Path, str, ast.AST]]] = defaultdict(list)
    imports_by_file: Dict[str, Dict[str, Tuple[str, str]]] = {}

    for path in files:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            notes.append(f"cannot read {path}: {exc}")
            continue
        if b"\x00" in raw:
            notes.append(f"skipped binary-looking file: {path}")
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            notes.append(f"skipped large file: {path}")
            continue
        text = raw.decode("utf-8-sig", errors="replace")
        if path.suffix.lower() == ".py":
            result = scan_python_file(path, text)
            if result.get("parse_error"):
                errors.append(result["parse_error"])
            result["path"] = str(path)
            parsed.append(result)
            tool_defs.extend(result.get("tool_defs") or [])
            agent_calls.extend(result.get("agent_calls") or [])
            loops.extend(result.get("loops") or [])
            limits.extend(result.get("limits") or [])
            tool_choice_required.extend(result.get("tool_choice_required") or [])
            imports_by_file[str(path)] = result.get("imports") or {}
            module = path.stem
            for name, node in (result.get("functions") or {}).items():
                handler_index[name].append((path, text, node))
                handler_index[f"{module}.{name}"].append((path, text, node))
        else:
            result = scan_js_text(path, text)
            result["path"] = str(path)
            parsed.append(result)
            tool_defs.extend(result.get("tool_defs") or [])
            agent_calls.extend(result.get("agent_calls") or [])
            loops.extend(result.get("loops") or [])
            limits.extend(result.get("limits") or [])
            tool_choice_required.extend(result.get("tool_choice_required") or [])

    # De-duplicate tool definitions (the same tool may be found by a
    # constructor and by the tools list).
    unique_defs: List[Dict[str, Any]] = []
    seen_defs = set()
    for item in tool_defs:
        key = (
            item.get("file"),
            item.get("name"),
            item.get("handler"),
            item.get("handler_line"),
        )
        if key in seen_defs:
            continue
        seen_defs.add(key)
        unique_defs.append(item)
    tool_defs = unique_defs

    tool_defs = _resolve_paid_tools(tool_defs, handler_index, imports_by_file)
    sites = _build_sites(parsed, tool_defs)
    for site in sites:
        paid_tools = [tool for tool in site.get("paid_tools") or [] if tool.get("paid_api") is True]
        unknown_tools = [tool for tool in site.get("paid_tools") or [] if tool.get("paid_api") is None]
        limit = _limit_status(site, str(site.get("framework") or "unknown"))
        site["limit"] = limit
        site["paid_tools_only"] = paid_tools
        site["unknown_tools_only"] = unknown_tools
        site["risk"] = _risk_for(str(limit.get("status")), paid_tools, unknown_tools)
        site["recommendation"] = _recommendation(limit, paid_tools)
        site["tool_choice_required"] = bool(site.get("tool_choice_required")) or any(
            choice.get("line") == site.get("line") for choice in tool_choice_required
        )

    for site in sites:
        site["file_display"] = _display(root, site.get("file") or "")
    for tool in tool_defs:
        tool["file_display"] = _display(root, tool.get("file") or "")
    for item in limits:
        item["file_display"] = _display(root, item.get("file") or "")

    def count_status(*statuses: str) -> int:
        return sum(1 for site in sites if site.get("limit", {}).get("status") in statuses)

    paid_unbounded = sum(
        1 for site in sites
        if site.get("limit", {}).get("status") in {"unbounded", "unknown", "retry-only", "time-bounded"}
        and (site.get("paid_tools_only") or site.get("unknown_tools_only"))
    )
    frameworks = sorted({str(site.get("framework")) for site in sites if site.get("framework")})
    status = "partial" if errors else "ok"
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "files_scanned": len(files),
        "status": status,
        "summary": {
            "status": status,
            "site_count": len(sites),
            "bounded_count": count_status("bounded", "bounded-by-loop"),
            "default_bounded_count": count_status("default-bounded"),
            "retry_only_count": count_status("retry-only"),
            "time_bounded_count": count_status("time-bounded"),
            "unbounded_count": count_status("unbounded"),
            "unknown_count": count_status("unknown"),
            "paid_call_without_limit_count": paid_unbounded,
            "paid_tool_without_limit_count": paid_unbounded,
            # One risk point = one agent loop whose tools can reach a paid API
            # and whose loop/tool-call limit is not explicit.
            "risk_point_count": paid_unbounded,
            "tool_definition_count": len(tool_defs),
            "paid_tool_count": sum(1 for tool in tool_defs if tool.get("paid_api") is True),
            "unknown_tool_count": sum(1 for tool in tool_defs if tool.get("paid_api") is None),
            "frameworks": frameworks,
            "tool_choice_required_count": len(tool_choice_required),
        },
        "sites": sites,
        "tool_definitions": tool_defs,
        "limits": limits,
        "tool_choice_required": tool_choice_required,
        "errors": errors,
        "notes": notes,
        "secret_isolation": {
            "env_values_emitted": False,
            "env_names_only": True,
            "snippets_redacted": True,
            "scan_network_access": False,
        },
    }


def _display(root: Path, value: str) -> str:
    if not value:
        return ""
    try:
        return canonical_path(value).relative_to(canonical_path(root)).as_posix()
    except (OSError, ValueError):
        return Path(value).as_posix()


def print_text(result: Dict[str, Any]) -> None:
    summary = result["summary"]
    print(f"root: {result['root']}")
    print(f"files scanned: {result['files_scanned']}")
    print(f"status: {result['status']}")
    print(
        f"agent tool loops: {summary['site_count']} "
        f"({summary['bounded_count']} bounded, {summary['unbounded_count']} unbounded, "
        f"{summary['default_bounded_count']} framework-default)"
    )
    print(
        f"tool definitions: {summary['tool_definition_count']} "
        f"({summary['paid_tool_count']} paid, {summary['unknown_tool_count']} unknown)"
    )
    if summary["paid_tool_without_limit_count"]:
        print(
            f"PAID TOOLS REACHABLE FROM AN UNBOUNDED/UNKNOWN LOOP: "
            f"{summary['paid_tool_without_limit_count']}"
        )
    print("\nAGENT TOOL LOOPS")
    if not result["sites"]:
        print("  none found; this does not prove the project has no agent tool calling")
    for site in result["sites"]:
        limit = site.get("limit") or {}
        print(
            f"  {site.get('file_display')}:{site.get('line')}\t{site.get('framework')}\t"
            f"{limit.get('status')}\t{site.get('risk')}\t{site.get('enclosing')}"
        )
    print("\nTOOL DEFINITIONS")
    if not result["tool_definitions"]:
        print("  none found")
    for tool in result["tool_definitions"]:
        paid = "paid" if tool.get("paid_api") is True else ("unknown" if tool.get("paid_api") is None else "no-paid-evidence")
        print(f"  {tool.get('file_display')}:{tool.get('line')}\t{tool.get('name')}\t{paid}")
    if result["errors"]:
        print("\nERRORS")
        for error in result["errors"]:
            print(f"  {error}")
    if result["notes"]:
        print("\nNOTES")
        for note in result["notes"][:20]:
            print(f"  {note}")
    print("\nThis is a candidate inventory. Read the loop and tool dispatcher before running.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Scan AI agent tool-calling loops and limits")
    parser.add_argument("--root", default=".", help="project root (default: current directory)")
    parser.add_argument("--files", nargs="*", default=None, help="scan only these project-relative files")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"agent_tool_scanner: not a directory: {root}", file=sys.stderr)
        return 1
    only = None
    if args.files:
        only = []
        for value in args.files:
            candidate = (root / value).resolve() if not Path(value).is_absolute() else Path(value).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                print(f"agent_tool_scanner: file is outside root: {candidate}", file=sys.stderr)
                return 1
            if candidate.is_file() and not is_excluded_path(candidate, root):
                only.append(candidate)
    result = scan(root, only)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_text(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
