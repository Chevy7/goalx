"""Monotonic path-to-obligation policy for GoalX Agent Harness and dual CI."""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class Obligation(StrEnum):
    """Canonical verification obligation identifiers."""

    HARNESS_VALIDATE = "harness-validate"
    BACKEND_QUALITY = "backend-quality"
    BACKEND_TYPES = "backend-types"
    BACKEND_TESTS = "backend-tests"
    WEB_QUALITY = "web-quality"
    WEB_BUILD = "web-build"
    API_CONTRACT = "api-contract"
    WEB_E2E = "web-e2e"
    SECURITY = "security"


ALL_OBLIGATIONS: frozenset[Obligation] = frozenset(Obligation)

FORBIDDEN_PACKAGE_MANAGER_FILES: tuple[str, ...] = (
    "bun.lock",
    "bun.lockb",
    "bunfig.toml",
    ".github/actions/setup-bun/action.yml",
    "package-lock.json",
    "yarn.lock",
    "apps/web/bun.lock",
    "apps/web/bun.lockb",
    "apps/web/package-lock.json",
    "apps/web/yarn.lock",
)

_ROOT_CONFIG_FILES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        "package.json",
        "pnpm-workspace.yaml",
        "pnpm-lock.yaml",
        "Taskfile.yml",
        "tach.toml",
        "ty.tests.toml",
        ".node-version",
        ".python-version",
        ".task-version",
    }
)

_API_SENSITIVE_BACKEND_FILES: frozenset[str] = frozenset(
    {
        "apps/backend/src/goalx_backend/main.py",
        "apps/backend/src/goalx_backend/export_openapi.py",
    }
)

_UNKNOWN_PATH_FALLBACK: frozenset[Obligation] = frozenset(
    {
        Obligation.HARNESS_VALIDATE,
        Obligation.BACKEND_QUALITY,
        Obligation.BACKEND_TYPES,
        Obligation.BACKEND_TESTS,
        Obligation.WEB_QUALITY,
        Obligation.WEB_BUILD,
        Obligation.API_CONTRACT,
    }
)

_BACKEND_TESTED_DOCS: tuple[str, ...] = (
    "docs/db-and-domains.md",
    "docs/plans/lessons/",
    "docs/plans/edge-ledger",
    "docs/plans/prereg-template.md",
)


@dataclass(frozen=True, slots=True)
class ObligationPlan:
    """Composed verification obligations for a set of changed repository paths."""

    changed_paths: tuple[str, ...]
    obligations: frozenset[Obligation]

    def includes(self, obligation: Obligation) -> bool:
        """Return whether the plan requires the given obligation."""
        return obligation in self.obligations

    def as_sorted_list(self) -> list[str]:
        """Return obligation string names in deterministic sorted order."""
        return sorted(item.value for item in self.obligations)


_KNOWLEDGE_POLICY_FILES: frozenset[str] = frozenset(
    {
        "apps/web/PRODUCT.md",
        "apps/web/DESIGN.md",
    }
)


def normalize_repo_path(raw_path: str) -> str:
    """Normalize a repo-relative path to POSIX format collapsing ``.`` and ``..``."""
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return ""
    norm = posixpath.normpath(cleaned)
    if norm == ".":
        return ""
    return norm.lstrip("/")


def _is_doc_path(path: str) -> bool:
    return path.startswith("docs/") or (
        "/" not in path and path.lower().endswith(".md")
    )


_E63_REPORTS: frozenset[str] = frozenset(
    {
        "docs/plans/feature-mining-20261115/reports/30-e63-coverage.json",
        "docs/plans/feature-mining-20261115/reports/30-e63-parity.json",
        "docs/plans/feature-mining-20261115/reports/35-e66-europa.md",
    }
)


def _obligations_for_doc(path: str) -> frozenset[Obligation]:
    obs = {Obligation.HARNESS_VALIDATE}
    is_backend_evidence = (
        any(path.startswith(prefix) for prefix in _BACKEND_TESTED_DOCS)
        or path.endswith(".py")
        or path in _E63_REPORTS
    )
    if is_backend_evidence:
        obs.add(Obligation.BACKEND_TESTS)
    return frozenset(obs)


def _obligations_for_code(path: str) -> frozenset[Obligation] | None:
    if path in _API_SENSITIVE_BACKEND_FILES or path.startswith(
        "apps/backend/src/goalx_backend/api/"
    ):
        return frozenset(
            {
                Obligation.BACKEND_QUALITY,
                Obligation.BACKEND_TYPES,
                Obligation.BACKEND_TESTS,
                Obligation.API_CONTRACT,
                Obligation.WEB_E2E,
            }
        )
    if path.startswith("apps/backend/src/"):
        return frozenset(
            {
                Obligation.BACKEND_QUALITY,
                Obligation.BACKEND_TYPES,
                Obligation.BACKEND_TESTS,
                Obligation.WEB_E2E,
            }
        )
    if path.startswith("apps/backend/"):
        return frozenset(
            {
                Obligation.BACKEND_QUALITY,
                Obligation.BACKEND_TYPES,
                Obligation.BACKEND_TESTS,
            }
        )
    if path.startswith(("apps/web/", "tooling/quality/")):
        return frozenset(
            {
                Obligation.WEB_QUALITY,
                Obligation.WEB_BUILD,
                Obligation.WEB_E2E,
            }
        )
    return None


def _obligations_for_tooling(path: str) -> frozenset[Obligation] | None:
    if path in _KNOWLEDGE_POLICY_FILES:
        return frozenset(
            {
                Obligation.HARNESS_VALIDATE,
                Obligation.WEB_QUALITY,
                Obligation.WEB_BUILD,
                Obligation.WEB_E2E,
            }
        )
    if path.startswith("tooling/agent_harness/"):
        return frozenset(
            {
                Obligation.HARNESS_VALIDATE,
                Obligation.BACKEND_QUALITY,
                Obligation.BACKEND_TYPES,
            }
        )
    if path.startswith(".agents/") or path == ".knowledge-policy.toml":
        return frozenset({Obligation.HARNESS_VALIDATE})
    return None


def _obligations_for_path(path: str) -> frozenset[Obligation]:
    if not path:
        return frozenset()
    if path.startswith("../") or path == "..":
        return _UNKNOWN_PATH_FALLBACK
    if path in _ROOT_CONFIG_FILES or path.startswith(".github/"):
        return ALL_OBLIGATIONS
    if path.startswith(("contracts/", "tooling/contracts/")) or path == "redocly.yaml":
        return frozenset(
            {
                Obligation.API_CONTRACT,
                Obligation.WEB_QUALITY,
                Obligation.WEB_BUILD,
                Obligation.WEB_E2E,
                Obligation.BACKEND_TESTS,
                Obligation.HARNESS_VALIDATE,
            }
        )
    matched = _obligations_for_tooling(path) or _obligations_for_code(path)
    if matched is not None:
        return matched
    return _obligations_for_doc(path) if _is_doc_path(path) else _UNKNOWN_PATH_FALLBACK


def compose_obligations(changed_paths: Iterable[str]) -> ObligationPlan:
    """Compose obligations monotonically as the union of per-path requirements."""
    normalized = tuple(
        sorted({p for raw in changed_paths if (p := normalize_repo_path(raw))})
    )
    obligations: set[Obligation] = set()
    for path in normalized:
        obligations.update(_obligations_for_path(path))
    return ObligationPlan(
        changed_paths=normalized,
        obligations=frozenset(obligations),
    )


def forbidden_package_manager_paths(repo_root: Path) -> list[str]:
    """Return any forbidden legacy/foreign package manager files present on disk."""
    return [
        rel for rel in FORBIDDEN_PACKAGE_MANAGER_FILES if (repo_root / rel).exists()
    ]
