"""
Static package hygiene gate for ``goalx_backend`` (v4 Ticket 07 / Ex-C7).

Enforces two zero-allowlist invariants:
1. No Python module filename under ``apps/backend/src/goalx_backend`` uses vague
   or version-suffixed tokens (``helper(s)``, ``util(s)``, ``common(s)``,
   ``v2``, ``v3``).
2. Every custom exception class defined under ``apps/backend/src/goalx_backend``
   inherits (transitively) from ``GoalxError`` and has a globally unique class
   name across the entire package.

Run with:
    uv run python tooling/quality/package_hygiene.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

BANNED_FILENAME_TOKENS: frozenset[str] = frozenset(
    {"helper", "helpers", "util", "utils", "common", "commons", "v2", "v3"}
)

BUILTIN_EXC_BASES: frozenset[str] = frozenset(
    {
        "BaseException",
        "Exception",
        "ArithmeticError",
        "AssertionError",
        "AttributeError",
        "BufferError",
        "EOFError",
        "ImportError",
        "KeyError",
        "LookupError",
        "MemoryError",
        "NameError",
        "NotImplementedError",
        "OSError",
        "OverflowError",
        "RuntimeError",
        "StopIteration",
        "SyntaxError",
        "TypeError",
        "ValueError",
        "ZeroDivisionError",
    }
)

type _ClassDefs = dict[str, list[tuple[str, int, list[str]]]]


def _base_name(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _scan_sources(src_root: Path) -> tuple[list[str], _ClassDefs]:
    violations: list[str] = []
    all_classes: _ClassDefs = {}
    for py_file in sorted(src_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = str(py_file.relative_to(src_root))
        tokens = set(py_file.stem.lower().split("_"))
        bad = sorted(tokens & BANNED_FILENAME_TOKENS)
        if bad:
            violations.append(f"banned filename token(s) {bad} in {rel}")
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = [n for b in node.bases if (n := _base_name(b)) is not None]
            all_classes.setdefault(node.name, []).append((rel, node.lineno, bases))
    return violations, all_classes


def _classify_exceptions(all_classes: _ClassDefs) -> tuple[set[str], set[str]]:
    is_exception: set[str] = set(BUILTIN_EXC_BASES)
    inherits_goalx: set[str] = {"GoalxError"}
    changed = True
    while changed:
        changed = False
        for cls_name, defs in all_classes.items():
            for _rel, _ln, bases in defs:
                if cls_name not in is_exception and any(
                    b in is_exception for b in bases
                ):
                    is_exception.add(cls_name)
                    changed = True
                if cls_name not in inherits_goalx and any(
                    b in inherits_goalx for b in bases
                ):
                    inherits_goalx.add(cls_name)
                    changed = True
    return is_exception, inherits_goalx


def _check_exceptions(all_classes: _ClassDefs) -> list[str]:
    is_exception, inherits_goalx = _classify_exceptions(all_classes)
    violations: list[str] = []
    for cls_name, defs in sorted(all_classes.items()):
        if cls_name not in is_exception or cls_name == "GoalxError":
            continue
        if len(defs) > 1:
            locs = ", ".join(f"{r}:{ln}" for r, ln, _ in defs)
            violations.append(f"duplicate exception class name {cls_name}: {locs}")
        for rel, ln, bases in defs:
            if cls_name not in inherits_goalx:
                violations.append(
                    f"exception {cls_name} ({rel}:{ln}, bases={bases}) "
                    "must inherit from GoalxError"
                )
    return violations


def check_package_hygiene(src_root: Path) -> list[str]:
    """Return all hygiene violations under ``src_root`` (empty list = clean)."""
    name_violations, all_classes = _scan_sources(src_root)
    return name_violations + _check_exceptions(all_classes)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    args = argv if argv is not None else sys.argv[1:]
    if args:
        src_root = Path(args[0])
    else:
        src_root = (
            Path(__file__).resolve().parents[2]
            / "apps"
            / "backend"
            / "src"
            / "goalx_backend"
        )
    if not src_root.is_dir():
        sys.stderr.write(f"package_hygiene: directory not found: {src_root}\n")
        return 2
    violations = check_package_hygiene(src_root)
    if violations:
        for v in violations:
            sys.stderr.write(f"HYGIENE VIOLATION: {v}\n")
        return 1
    sys.stdout.write(f"package_hygiene passed ({src_root})\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
