#!/usr/bin/env python3
"""Shared exclusion policy for the scan channels.

The Python scanner, the orchestrator, Semgrep, dependency-cruiser, and the
incremental Git gate must agree on what is project source. Keeping the policy
in one place prevents a channel from scanning generated copies, installed skill
code, or virtual environments.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

EXCLUDED_DIR_NAMES = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "dist", "build",
    "coverage", ".next", ".nuxt", ".cache", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "target", "vendor", ".api-guardrail",
    ".agents", ".claude",
}

SEMGREP_EXCLUDES = (
    ".git", ".api-guardrail", ".agents", ".claude", "node_modules", "dist",
    "build", "vendor", "coverage", ".venv", "venv", "__pycache__",
)

SKILL_ROOT = Path(__file__).resolve().parent.parent


def canonical_path(value: os.PathLike[str] | str) -> Path:
    """Return a real path so junctions/symlinks share one candidate identity."""
    return Path(os.path.realpath(os.fspath(value)))


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def is_excluded_path(
    path: os.PathLike[str] | str,
    root: Path,
    extra_skill_roots: Iterable[Path] = (),
) -> bool:
    """Return True when a path must not be scanned or treated as project code."""
    candidate = canonical_path(path)
    root_real = canonical_path(root)
    if not is_relative_to(candidate, root_real):
        return True
    relative = candidate.relative_to(root_real)
    if any(part in EXCLUDED_DIR_NAMES for part in relative.parts):
        return True
    skill_roots = {canonical_path(SKILL_ROOT), *(canonical_path(item) for item in extra_skill_roots)}
    if any(
        skill_root != root_real and is_relative_to(candidate, skill_root)
        for skill_root in skill_roots
    ):
        return True
    return False


def excluded_parts(relative: Path) -> bool:
    return any(part in EXCLUDED_DIR_NAMES for part in relative.parts)
