"""Cached affected-test selector driven by tach.toml and web import edges."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tooling.agent_harness.policy import normalize_repo_path

_CACHE_REL_PATH = Path(".scratch/harness-cache/impact_scope.json")
_MAX_SCOPED_FILES = 10
_BACKEND_SRC_PREFIX = "apps/backend/src/"
_BACKEND_TESTS_DIR = "apps/backend/tests"
_WEB_SRC_PREFIX = "apps/web/src/"

_FULL_SUITE_TRIGGERS: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    "package.json",
    "pnpm-workspace.yaml",
    "pnpm-lock.yaml",
    "Taskfile.yml",
    "tach.toml",
    "ty.tests.toml",
    "contracts/",
    "redocly.yaml",
    "apps/backend/src/goalx_backend/migrations.py",
    "apps/backend/src/goalx_backend/storage_",
    "apps/backend/tests/conftest.py",
    "apps/web/src/router.tsx",
    "apps/web/src/test/",
    "apps/web/vite.config.ts",
    "apps/web/vitest.config.ts",
)

_TS_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_TS_STATIC_IMPORT_RE = re.compile(
    r"""^\s*(?:import|export)\s+(?:type\s+)?(?:[^;"'\n]*?\s+from\s+)?["'](\.[^"']+)["']""",
    re.M,
)
_TS_DYNAMIC_IMPORT_RE = re.compile(r"""\bimport\s*\(\s*["'](\.[^"']+)["']\s*\)""")
_PY_FROM_RE = re.compile(
    r"^\s*from\s+(goalx_backend(?:\.[A-Za-z0-9_]+)*)\s+import\s+([^\n#]+)", re.M
)
_PY_IMP_RE = re.compile(r"^\s*import\s+(goalx_backend(?:\.[A-Za-z0-9_]+)*)", re.M)


@dataclass(frozen=True, slots=True)
class ImpactScope:
    """Selected backend and web test targets for a set of changed files."""

    full_backend: bool
    full_web: bool
    backend_tests: tuple[str, ...]
    web_tests: tuple[str, ...]
    cache_hit: bool = False


def load_tach_reverse_graph(repo_root: Path) -> dict[str, set[str]]:
    """Build reverse dependency map (dependency -> dependents) from ``tach.toml``."""
    tach_path = repo_root / "tach.toml"
    data = tomllib.loads(tach_path.read_text("utf-8"))
    modules = data.get("modules", [])
    if not isinstance(modules, list):
        raise ValueError("tach.toml modules must be a list")
    reverse: dict[str, set[str]] = {}
    for entry in modules:
        if not isinstance(entry, dict):
            continue
        mod_path = entry.get("path")
        depends_on = entry.get("depends_on", [])
        if not isinstance(mod_path, str):
            continue
        reverse.setdefault(mod_path, set())
        if isinstance(depends_on, list):
            for dep in depends_on:
                if isinstance(dep, str):
                    reverse.setdefault(dep, set()).add(mod_path)
    return reverse


def _reverse_closure(seeds: set[str], reverse_graph: dict[str, set[str]]) -> set[str]:
    visited = set(seeds)
    queue: deque[str] = deque(seeds)
    while queue:
        current = queue.popleft()
        for dependent in reverse_graph.get(current, ()):
            if dependent not in visited:
                visited.add(dependent)
                queue.append(dependent)
    return visited


def _python_module_for_path(path: str) -> str | None:
    if not path.startswith(_BACKEND_SRC_PREFIX) or not path.endswith(".py"):
        return None
    rel = path[len(_BACKEND_SRC_PREFIX) : -3]
    parts = rel.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _matching_tach_nodes(module: str, tach_nodes: set[str]) -> set[str]:
    matches = {
        node for node in tach_nodes if module == node or module.startswith(f"{node}.")
    }
    return matches or {module}


def _partition_backend_changes(
    repo_root: Path, backend_changes: Sequence[str]
) -> tuple[set[str], set[str]] | None:
    direct_tests: set[str] = set()
    changed_modules: set[str] = set()
    for path in backend_changes:
        if path.startswith("apps/backend/tests/") and path.endswith(".py"):
            if (repo_root / path).is_file():
                direct_tests.add(path)
            continue
        mod = _python_module_for_path(path)
        if mod is None:
            return None
        changed_modules.add(mod)
    return direct_tests, changed_modules


def _python_imports_in_text(text: str) -> set[str]:
    imported: set[str] = set(_PY_IMP_RE.findall(text))
    for base, names in _PY_FROM_RE.findall(text):
        imported.add(base)
        for item in names.strip("() ").split(","):
            symbol = item.strip().split(" as ", 1)[0].strip()
            if symbol and symbol != "*":
                imported.add(f"{base}.{symbol}")
    return imported


def _matching_backend_tests(
    repo_root: Path, affected_nodes: set[str]
) -> set[str] | None:
    tests_root = repo_root / _BACKEND_TESTS_DIR
    if not tests_root.is_dir():
        return None
    matched: set[str] = set()
    for test_file in tests_root.rglob("test_*.py"):
        try:
            text = test_file.read_text("utf-8")
        except OSError:
            continue
        imported = _python_imports_in_text(text)
        if any(
            imp == node or imp.startswith(f"{node}.")
            for imp in imported
            for node in affected_nodes
        ):
            matched.add(test_file.relative_to(repo_root).as_posix())
    return matched


def _select_backend_tests(
    repo_root: Path, changed: Sequence[str]
) -> tuple[bool, tuple[str, ...]]:
    backend_changes = [p for p in changed if p.startswith("apps/backend/")]
    if not backend_changes:
        return False, ()
    partitioned = (
        None
        if len(backend_changes) > _MAX_SCOPED_FILES
        else _partition_backend_changes(repo_root, backend_changes)
    )
    if partitioned is None:
        return True, ()
    direct_tests, changed_modules = partitioned
    if not changed_modules:
        return False, tuple(sorted(direct_tests))
    try:
        reverse_graph = load_tach_reverse_graph(repo_root)
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return True, ()
    tach_nodes = set(reverse_graph)
    seed_nodes = {
        node
        for mod in changed_modules
        for node in _matching_tach_nodes(mod, tach_nodes)
    }
    affected_nodes = _reverse_closure(seed_nodes, reverse_graph) | changed_modules
    matched = _matching_backend_tests(repo_root, affected_nodes)
    selected = set(direct_tests) | (matched or set())
    if matched is None or not selected:
        return True, ()
    return False, tuple(sorted(selected))


def _resolve_ts_target(source_file: Path, specifier: str, web_src: Path) -> Path | None:
    base = (source_file.parent / specifier).resolve()
    candidates = (
        base,
        base.with_suffix(".ts"),
        base.with_suffix(".tsx"),
        base / "index.ts",
        base / "index.tsx",
    )
    for candidate in candidates:
        if candidate.is_file() and candidate.is_relative_to(web_src):
            return candidate
    return None


def _build_web_reverse_graph(web_src: Path) -> tuple[dict[Path, set[Path]], list[Path]]:
    reverse_map: dict[Path, set[Path]] = {}
    all_tests: list[Path] = []
    for ts_file in web_src.rglob("*"):
        if not ts_file.is_file() or ts_file.suffix not in {".ts", ".tsx"}:
            continue
        resolved = ts_file.resolve()
        if resolved.name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")):
            all_tests.append(resolved)
        try:
            text = resolved.read_text("utf-8")
        except OSError:
            continue
        clean_text = _TS_COMMENT_RE.sub("", text)
        specs = _TS_STATIC_IMPORT_RE.findall(
            clean_text
        ) + _TS_DYNAMIC_IMPORT_RE.findall(clean_text)
        for spec in specs:
            target = _resolve_ts_target(resolved, spec, web_src)
            if target is not None:
                reverse_map.setdefault(target, set()).add(resolved)
    return reverse_map, all_tests


def _select_web_tests(
    repo_root: Path, changed: Sequence[str]
) -> tuple[bool, tuple[str, ...]]:
    web_changes = [p for p in changed if p.startswith("apps/web/")]
    if not web_changes:
        return False, ()
    if len(web_changes) > _MAX_SCOPED_FILES or any(
        not p.startswith(_WEB_SRC_PREFIX) for p in web_changes
    ):
        return True, ()
    web_src = (repo_root / "apps/web/src").resolve()
    if not web_src.is_dir():
        return True, ()
    seed_files = {
        candidate
        for rel in web_changes
        if (candidate := (repo_root / rel).resolve()).is_file()
    }
    if not seed_files:
        return True, ()
    reverse_map, all_tests = _build_web_reverse_graph(web_src)
    visited = set(seed_files)
    queue: deque[Path] = deque(seed_files)
    while queue:
        current = queue.popleft()
        for dependent in reverse_map.get(current, ()):
            if dependent not in visited:
                visited.add(dependent)
                queue.append(dependent)
    resolved_root = repo_root.resolve()
    selected = sorted(
        f.relative_to(resolved_root).as_posix() for f in all_tests if f in visited
    )
    return (False, tuple(selected)) if selected else (True, ())


def _needs_full_suite(changed: Sequence[str]) -> bool:
    return any(
        path == trigger or path.startswith(trigger)
        for path in changed
        for trigger in _FULL_SUITE_TRIGGERS
    )


def _digest_tree(hasher: hashlib._Hash, base: Path, suffixes: tuple[str, ...]) -> None:
    if not base.is_dir():
        return
    for fp in sorted(base.rglob("*")):
        if fp.is_file() and fp.suffix in suffixes:
            try:
                st = fp.stat()
                hasher.update(
                    f"\0{fp.relative_to(base).as_posix()}:{st.st_mtime_ns}:{st.st_size}".encode()
                )
            except OSError:
                continue


def _cache_key(repo_root: Path, changed: Sequence[str]) -> str:
    hasher = hashlib.sha256()
    hasher.update("\n".join(changed).encode("utf-8"))
    for rel in ("tach.toml", *changed):
        fp = repo_root / rel
        hasher.update(f"\0{rel}:".encode())
        if fp.is_file():
            hasher.update(fp.read_bytes())
        else:
            hasher.update(b"<missing>")
    _digest_tree(hasher, repo_root / _BACKEND_TESTS_DIR, (".py",))
    _digest_tree(hasher, repo_root / "apps/web/src", (".ts", ".tsx"))
    return hasher.hexdigest()


def _read_cache_entry(cache_file: Path, key: str) -> ImpactScope | None:
    if not cache_file.is_file():
        return None
    try:
        payload = json.loads(cache_file.read_text("utf-8"))
        cached = payload.get(key)
        if not isinstance(cached, dict):
            return None
        return ImpactScope(
            full_backend=bool(cached["full_backend"]),
            full_web=bool(cached["full_web"]),
            backend_tests=tuple(cached["backend_tests"]),
            web_tests=tuple(cached["web_tests"]),
            cache_hit=True,
        )
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None


def _write_cache_entry(cache_file: Path, key: str, scope: ImpactScope) -> None:
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, object] = {}
        if cache_file.is_file():
            try:
                loaded = json.loads(cache_file.read_text("utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, json.JSONDecodeError):
                existing = {}
        existing[key] = {
            "full_backend": scope.full_backend,
            "full_web": scope.full_web,
            "backend_tests": list(scope.backend_tests),
            "web_tests": list(scope.web_tests),
        }
        tmp_cache = cache_file.with_suffix(".json.tmp")
        tmp_cache.write_text(json.dumps(existing, indent=2) + "\n", "utf-8")
        tmp_cache.replace(cache_file)
    except OSError:
        pass


def select_impact_scope(
    repo_root: Path, changed_paths: Sequence[str], *, use_cache: bool = True
) -> ImpactScope:
    """Compute (with content-addressed cache) affected backend and web tests."""
    changed = tuple(
        sorted({p for raw in changed_paths if (p := normalize_repo_path(raw))})
    )
    if not changed:
        return ImpactScope(
            full_backend=False,
            full_web=False,
            backend_tests=(),
            web_tests=(),
        )
    if _needs_full_suite(changed):
        return ImpactScope(
            full_backend=True,
            full_web=True,
            backend_tests=(),
            web_tests=(),
        )

    cache_file = repo_root / _CACHE_REL_PATH
    key = _cache_key(repo_root, changed)
    if use_cache:
        cached = _read_cache_entry(cache_file, key)
        if cached is not None:
            return cached

    full_backend, backend_tests = _select_backend_tests(repo_root, changed)
    full_web, web_tests = _select_web_tests(repo_root, changed)
    scope = ImpactScope(
        full_backend=full_backend,
        full_web=full_web,
        backend_tests=backend_tests,
        web_tests=web_tests,
        cache_hit=False,
    )
    if use_cache:
        _write_cache_entry(cache_file, key, scope)
    return scope
