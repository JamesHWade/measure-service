"""Blind-verification isolation guards and static AST import auditing (V-01)."""

from __future__ import annotations

import ast
import contextvars
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Production modules in measure_methods.nmr must never import network, web, or external
# database clients (V-01 blind no-lookup invariant).
FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "urllib",
        "http",
        "httpx",
        "requests",
        "aiohttp",
        "socket",
        "ftplib",
        "smtplib",
        "sqlite3",
        "psycopg",
        "psycopg2",
        "pymysql",
        "sqlalchemy",
        "subprocess",
        "webbrowser",
    }
)

_BLOCKED_DIRS: contextvars.ContextVar[tuple[Path, ...]] = contextvars.ContextVar(
    "measure_methods_nmr_blocked_dirs", default=()
)
_AUDIT_HOOK_INSTALLED = False


def _is_under_any(candidate: object, blocked: tuple[Path, ...]) -> bool:
    if not blocked or not isinstance(candidate, (str, bytes, os.PathLike)):
        return False
    try:
        text = os.fsdecode(candidate)
    except (TypeError, ValueError):
        return False
    if not text:
        return False
    try:
        resolved = Path(text).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return False
    for root in blocked:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    blocked = _BLOCKED_DIRS.get()
    if not blocked:
        return
    if event in {"open", "os.listdir", "os.scandir", "os.stat", "pathlib.Path.glob"}:
        if args and _is_under_any(args[0], blocked):
            raise PermissionError(
                "Blind NMR verification blocks access to configured benchmark directories"
            )


def install_blind_file_guard() -> None:
    """Install the process-level audit hook once (there is intentionally no uninstall)."""
    global _AUDIT_HOOK_INSTALLED
    if not _AUDIT_HOOK_INSTALLED:
        sys.addaudithook(_audit_hook)
        _AUDIT_HOOK_INSTALLED = True


@contextmanager
def blind_file_isolation(
    blocked_dirs: tuple[Path, ...] | None = None,
) -> Iterator[tuple[Path, ...]]:
    """Block file access inside benchmark/ground-truth directories for the current context."""
    install_blind_file_guard()
    dirs: list[Path] = []
    if blocked_dirs is not None:
        dirs.extend(Path(p).expanduser().resolve(strict=False) for p in blocked_dirs)
    env_dir = os.environ.get("NMR_BENCHMARK_DATA_DIR")
    if env_dir:
        for entry in env_dir.split(os.pathsep):
            entry = entry.strip()
            if entry:
                dirs.append(Path(entry).expanduser().resolve(strict=False))
    resolved = tuple(dict.fromkeys(dirs))
    token = _BLOCKED_DIRS.set(resolved)
    try:
        yield resolved
    finally:
        _BLOCKED_DIRS.reset(token)


def audit_no_network_or_db_imports(package_dir: Path | None = None) -> list[str]:
    """Return a list of forbidden network/database imports found in ``measure_methods.nmr``."""
    root = Path(__file__).resolve().parent if package_dir is None else Path(package_dir)
    py_files = [root] if root.is_file() else sorted(root.rglob("*.py"))
    violations: list[str] = []
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in FORBIDDEN_MODULES:
                        violations.append(f"{py_file.name}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                if top in FORBIDDEN_MODULES:
                    violations.append(
                        f"{py_file.name}:{node.lineno}: from {node.module} import ..."
                    )
    return violations
