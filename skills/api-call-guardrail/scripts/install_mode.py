#!/usr/bin/env python3
"""Install-mode helper for the api-call-guardrail skill.

The skill has two install modes, chosen by the developer through the host
agent's question tool **before** any initialization:

* ``full`` — full project initialization: project agent memory, scan-tool
  setup, onboarding scan, ``.api-guardrail/registry.json``, ledgers, and the
  dashboard.
* ``policy-only`` — copy the normative development and testing standard from
  ``references/api-call-and-tool-calling-policy.md`` into an **existing** project
  agent markdown file (``AGENTS.md``, ``.github/copilot-instructions.md``,
  ``CLAUDE.md``, ``GEMINI.md``, or a ``.cursor/rules/*.mdc`` file). That policy
  document contains only the rules the project must follow; it deliberately
  contains no instructions about this skill, its scripts, or its scans. No
  ``.api-guardrail/`` directory, no scan toolchain, no scans, no ledgers, and no
  dashboard are created. The policy is advisory in this mode.

The full-mode block is extracted from the installed ``SKILL.md``; the
policy-only block is extracted from the policy reference. Each block is copied
verbatim so the text cannot drift between releases and the project copy.
Only the block is replaced; every other line of the target file is preserved.

Usage:
    python scripts/install_mode.py status --root . --json
    python scripts/install_mode.py apply --root . --mode policy-only --json
    python scripts/install_mode.py apply --root . --mode policy-only --target AGENTS.md --json
    python scripts/install_mode.py show --mode policy-only --json

Exit codes: 0 success, 2 error, 3 no existing agent markdown file found.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_MD = SCRIPT_DIR.parent / "SKILL.md"
POLICY_MD = SCRIPT_DIR.parent / "references" / "api-call-and-tool-calling-policy.md"

BEGIN_MARKER = "<!-- api-call-guardrail:begin -->"
END_MARKER = "<!-- api-call-guardrail:end -->"
MODE_RE = re.compile(r"^install_mode:\s*([A-Za-z0-9._-]+)\s*$", re.MULTILINE)
MODES = ("full", "policy-only")

# Existing project agent markdown files, in preference order. Policy-only mode
# never creates one of these implicitly; the agent must ask the user to choose
# full initialization or name a target file.
CANDIDATE_PATHS = (
    "AGENTS.md",
    ".github/copilot-instructions.md",
    "CLAUDE.md",
    "GEMINI.md",
)
CURSOR_RULES_GLOB = ".cursor/rules/*.mdc"
ALLOWED_SUFFIXES = {".md", ".mdc", ".markdown"}

POLICY_ONLY_NOTE = (
    "**Policy-only mode (advisory).** No guardrail toolchain, scan, registry, "
    "ledger, dashboard, or runtime counter is installed in this project. The "
    "rules above are this project's standing instructions; enforcement is "
    "activated separately when the guardrail tooling is installed."
)


class InstallModeError(RuntimeError):
    """The target file cannot be updated safely."""


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _block_from(source: Path, label: str) -> str:
    """Return the marked block from one markdown source, including its markers."""
    try:
        text = _read_text(source)
    except OSError as exc:
        raise InstallModeError(f"cannot read {source}: {exc}") from exc
    if text.count(BEGIN_MARKER) != 1 or text.count(END_MARKER) != 1:
        raise InstallModeError(
            f"{label} must contain exactly one api-call-guardrail begin/end "
            "marker pair"
        )
    start = text.index(BEGIN_MARKER)
    end = text.index(END_MARKER) + len(END_MARKER)
    block = text[start:end]
    # SKILL.md presents its block inside a blockquote; project memory files
    # must receive plain markdown, not a quote. The policy reference is already
    # plain markdown, so this is a no-op there.
    lines = []
    for line in block.splitlines():
        if line.startswith("> "):
            lines.append(line[2:])
        elif line.strip() == ">":
            lines.append("")
        else:
            lines.append(line)
    return "\n".join(lines)


def _skill_block(skill_md: Path = SKILL_MD) -> str:
    """Return the marked full-initialization block from SKILL.md."""
    return _block_from(skill_md, "SKILL.md")


def _policy_block(policy_md: Path = POLICY_MD) -> str:
    """Return the marked project standard from the policy reference."""
    return _block_from(policy_md, "references/api-call-and-tool-calling-policy.md")


def source_path(mode: str) -> Path:
    """The markdown file a mode copies its block from."""
    if mode not in MODES:
        raise InstallModeError(f"mode must be one of {', '.join(MODES)}")
    return POLICY_MD if mode == "policy-only" else SKILL_MD


def render_block(mode: str) -> str:
    """Render the project-memory block for one install mode."""
    if mode not in MODES:
        raise InstallModeError(f"mode must be one of {', '.join(MODES)}")
    block = _policy_block() if mode == "policy-only" else _skill_block()
    # Drop any old mode line so repeated applies are idempotent.
    block = MODE_RE.sub("", block).replace("\n\n\n", "\n\n")
    block = block.replace(BEGIN_MARKER, f"{BEGIN_MARKER}\ninstall_mode: {mode}", 1)
    if mode == "policy-only":
        block = block.replace(END_MARKER, f"{POLICY_ONLY_NOTE}\n{END_MARKER}", 1)
    return block


def candidate_files(root: Path) -> List[Path]:
    """Existing agent markdown files in preference order."""
    found: List[Path] = []
    for relative in CANDIDATE_PATHS:
        path = root / relative
        if path.is_file():
            found.append(path)
    try:
        found.extend(sorted(path for path in root.glob(CURSOR_RULES_GLOB) if path.is_file()))
    except OSError:
        pass
    return found


def _display(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return path.as_posix()


def _plain_lines(text: str) -> str:
    """Strip a leading blockquote marker so SKILL.md and project files match."""
    return "\n".join(
        line[2:] if line.startswith("> ") else ("" if line.strip() == ">" else line)
        for line in text.splitlines()
    )


def block_mode(text: str) -> Optional[str]:
    """Return the mode recorded in a marked block, or None when absent."""
    if BEGIN_MARKER not in text or END_MARKER not in text:
        return None
    start = text.index(BEGIN_MARKER)
    end = text.index(END_MARKER, start)
    match = MODE_RE.search(_plain_lines(text[start:end]))
    return match.group(1) if match else "unversioned"


def inspect(root: Path) -> Dict[str, Any]:
    candidates: List[Dict[str, Any]] = []
    for path in candidate_files(root):
        try:
            text = _read_text(path)
        except OSError as exc:
            candidates.append({
                "path": _display(root, path),
                "exists": True,
                "has_block": False,
                "mode": None,
                "error": str(exc),
            })
            continue
        candidates.append({
            "path": _display(root, path),
            "exists": True,
            "has_block": BEGIN_MARKER in text and END_MARKER in text,
            "mode": block_mode(text),
        })
    selected = next((item for item in candidates if item.get("has_block")), None)
    return {
        "root": str(root),
        "mode": selected.get("mode") if selected else None,
        "target": selected.get("path") if selected else None,
        "block_present": bool(selected),
        "candidates": candidates,
        "skill_md": str(SKILL_MD),
        "policy_md": str(POLICY_MD),
    }


def _atomic_write(path: Path, content: str, bom: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            if bom:
                handle.write("\ufeff")
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise InstallModeError(f"cannot write {path}: {exc}") from exc


def apply_block(root: Path, mode: str, target: Optional[str] = None) -> Dict[str, Any]:
    """Write or update the marked block in exactly one agent markdown file."""
    block = render_block(mode)
    created = False
    if target:
        path = Path(target)
        if not path.is_absolute():
            path = root / path
        try:
            path.resolve().relative_to(root.resolve())
        except (OSError, ValueError) as exc:
            raise InstallModeError("target must stay inside the project root") from exc
        if path.suffix.lower() not in ALLOWED_SUFFIXES:
            raise InstallModeError("target must be a markdown file (.md or .mdc)")
        if not path.exists():
            # Only an explicitly named target may be created. Auto-selection
            # never creates an agent document in policy-only mode.
            created = True
    else:
        candidates = candidate_files(root)
        if not candidates:
            return {
                "status": "no-target",
                "mode": mode,
                "target": None,
                "reason": (
                    "no existing agent markdown file found; choose full "
                    "initialization or pass --target <path> explicitly"
                ),
            }
        path = candidates[0]

    raw = path.read_bytes() if path.is_file() else b""
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InstallModeError(f"target is not valid UTF-8: {path}") from exc
    newline = "\r\n" if "\r\n" in text else "\n"
    block = block.replace("\r\n", "\n").replace("\n", newline)

    if BEGIN_MARKER in text or END_MARKER in text:
        if text.count(BEGIN_MARKER) != 1 or text.count(END_MARKER) != 1:
            raise InstallModeError(
                f"refusing to edit a malformed marked block in {path}"
            )
        start = text.index(BEGIN_MARKER)
        end = text.index(END_MARKER) + len(END_MARKER)
        updated = text[:start] + block + text[end:]
    else:
        separator = "" if not text else (newline if text.endswith(("\n", "\r")) else newline + newline)
        updated = text + separator + block + newline

    _atomic_write(path, updated, bom)
    verify = _read_text(path)
    if (
        verify.count(BEGIN_MARKER) != 1
        or verify.count(END_MARKER) != 1
        or block_mode(verify) != mode
    ):
        raise InstallModeError(f"verification failed after writing {path}")
    return {
        "status": "applied",
        "mode": mode,
        "target": _display(root, path),
        "created": created,
        "block_present": True,
        "guardrail_dir_created": (root / ".api-guardrail").exists(),
    }


def main(argv: Optional[list[str]] = None) -> int:
    # The policy text is UTF-8 (em dashes, arrows). A Windows console defaults
    # to a legacy code page, so force UTF-8 on the streams we write to.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    parser = argparse.ArgumentParser(description="api-call-guardrail install-mode helper")
    sub = parser.add_subparsers(dest="command", required=True)
    status_parser = sub.add_parser("status", help="report the installed mode and target")
    status_parser.add_argument("--root", default=".")
    status_parser.add_argument("--json", action="store_true")
    apply_parser = sub.add_parser("apply", help="write the policy block in one agent markdown file")
    apply_parser.add_argument("--root", default=".")
    apply_parser.add_argument("--mode", choices=list(MODES), required=True)
    apply_parser.add_argument("--target", default=None, help="explicit project-relative markdown file")
    apply_parser.add_argument("--json", action="store_true")
    show_parser = sub.add_parser("show", help="print the exact block a mode would write")
    show_parser.add_argument("--mode", choices=list(MODES), default="policy-only")
    show_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "show":
        try:
            block = render_block(args.mode)
        except InstallModeError as exc:
            print(f"install_mode: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({
                "status": "ok",
                "mode": args.mode,
                "source": str(source_path(args.mode)),
                "block": block,
            }, indent=2))
        else:
            print(block)
        return 0

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"install_mode: not a directory: {root}", file=sys.stderr)
        return 2
    try:
        if args.command == "status":
            payload = inspect(root)
            payload["status"] = "ok"
            code = 0
        else:
            payload = apply_block(root, args.mode, args.target)
            code = 0 if payload["status"] == "applied" else 3
    except InstallModeError as exc:
        print(f"install_mode: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, indent=2))
    elif args.command == "status":
        print(f"install mode: {payload.get('mode') or 'not-recorded'}")
        print(f"target: {payload.get('target') or 'none'}")
        for item in payload.get("candidates") or []:
            print(f"  {item['path']}\tblock={str(item['has_block']).lower()}\tmode={item.get('mode') or '-'}")
    else:
        print(f"status: {payload['status']}")
        print(f"mode: {payload['mode']}")
        print(f"target: {payload.get('target') or 'none'}")
        if payload.get("reason"):
            print(payload["reason"])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
