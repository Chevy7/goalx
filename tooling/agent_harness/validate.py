"""Validate knowledge policy, domain skills, markdown links/anchors, and harness LOC."""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote

from tooling.agent_harness.policy import forbidden_package_manager_paths

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
MAX_HARNESS_LOC = 5000
_MIN_QUOTED_LEN = 2
_MAX_ASCII_ORD = 127
_MAX_SKILL_NAME = 64
_MAX_SKILL_DESC = 1024
_MAX_SKILL_LINES = 500
_VALID_OWNERS = frozenset({"backend", "web", "cross-stack"})
_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
_HTML_ANCHOR_RE = re.compile(
    r"""<a\s+[^>]*\b(?:id|name)\s*=\s*["']([^"']+)["'][^>]*>""", re.IGNORECASE
)
_EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "file://", "data:")


def parse_frontmatter(path: Path) -> dict[str, str]:
    """Parse simple flat YAML frontmatter delimited by ``---`` lines."""
    lines = path.read_text("utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing opening frontmatter delimiter")
    try:
        end_idx = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("missing closing frontmatter delimiter") from exc
    data: dict[str, str] = {}
    for raw in lines[1:end_idx]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise ValueError(f"invalid frontmatter line: {raw!r}")
        key, value = stripped.split(":", 1)
        cleaned = value.strip()
        if (
            len(cleaned) >= _MIN_QUOTED_LEN
            and cleaned[0] == cleaned[-1]
            and cleaned[0] in {'"', "'"}
        ):
            cleaned = cleaned[1:-1]
        data[key.strip()] = cleaned
    return data


def _github_slug(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    kept: list[str] = []
    for ch in text:
        if ch.isalnum() or ch in {" ", "-", "_"} or ord(ch) > _MAX_ASCII_ORD:
            if ord(ch) > _MAX_ASCII_ORD and not ch.isalnum() and ch not in {"-", "_"}:
                continue
            kept.append(ch)
    slug = "".join(kept).replace(" ", "-")
    return re.sub(r"-{2,}", "-", slug).strip("-")


def extract_heading_slugs(markdown_text: str) -> set[str]:
    """Extract GitHub-style heading and explicit ``<a id=...>`` anchor slugs."""
    cleaned = _FENCE_RE.sub("", markdown_text)
    counts: Counter[str] = Counter()
    slugs: set[str] = set()
    for match in _HTML_ANCHOR_RE.finditer(cleaned):
        slugs.add(match.group(1).strip().lower())
    for line in cleaned.splitlines():
        match = _HEADING_RE.match(line)
        if not match:
            continue
        base = _github_slug(match.group(1))
        if not base:
            continue
        idx = counts[base]
        counts[base] += 1
        slugs.add(base if idx == 0 else f"{base}-{idx}")
    return slugs


def _validate_knowledge_policy(
    repo_root: Path, errors: list[str]
) -> tuple[list[str], list[str]]:
    policy_path = repo_root / ".knowledge-policy.toml"
    if not policy_path.is_file():
        errors.append(".knowledge-policy.toml: file missing")
        return [], []
    try:
        data = tomllib.loads(policy_path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        errors.append(f".knowledge-policy.toml: invalid TOML: {exc}")
        return [], []
    if data.get("schema_version") != 1:
        errors.append(".knowledge-policy.toml: schema_version must be 1")
    machine_inputs = data.get("machine_inputs")
    active_docs = data.get("active_docs")
    if (
        not isinstance(machine_inputs, list)
        or not machine_inputs
        or not all(isinstance(item, str) for item in machine_inputs)
    ):
        errors.append(
            ".knowledge-policy.toml: machine_inputs must be a non-empty string list"
        )
        machine_inputs = []
    if (
        not isinstance(active_docs, list)
        or not active_docs
        or not all(isinstance(item, str) for item in active_docs)
    ):
        errors.append(
            ".knowledge-policy.toml: active_docs must be a non-empty string list"
        )
        active_docs = []
    for rel in [*machine_inputs, *active_docs]:
        if not (repo_root / rel).exists():
            errors.append(f".knowledge-policy.toml: missing path '{rel}'")
    return list(machine_inputs), list(active_docs)


def _validate_single_skill_md(
    skills_dir: Path, name: str, errors: list[str]
) -> str | None:
    skill_md = skills_dir / name / "SKILL.md"
    if not skill_md.is_file():
        errors.append(f".agents/skills/{name}/SKILL.md: missing")
        return None
    rel = f".agents/skills/{name}/SKILL.md"
    try:
        fm = parse_frontmatter(skill_md)
    except ValueError as exc:
        errors.append(f"{rel}: {exc}")
        return rel
    if fm.get("name") != name:
        errors.append(f"{rel}: frontmatter name mismatch ({fm.get('name')!r})")
    desc = fm.get("description", "")
    if not desc or len(desc) > _MAX_SKILL_DESC:
        errors.append(f"{rel}: description must be 1..{_MAX_SKILL_DESC} chars")
    line_count = len(skill_md.read_text("utf-8").splitlines())
    if line_count >= _MAX_SKILL_LINES:
        errors.append(f"{rel}: {line_count} lines exceeds limit ({_MAX_SKILL_LINES})")
    return rel


def _validate_skill_entry(
    idx: int, entry: object, registered: dict[str, str], errors: list[str]
) -> str | None:
    if not isinstance(entry, dict) or set(entry) != {"name", "owner"}:
        errors.append(
            f".agents/skills/registry.toml: entry {idx} must have name and owner"
        )
        return None
    name, owner = entry["name"], entry["owner"]
    if (
        not isinstance(name, str)
        or not name
        or len(name) > _MAX_SKILL_NAME
        or not _SKILL_NAME_RE.fullmatch(name)
    ):
        errors.append(f".agents/skills/registry.toml: invalid skill name {name!r}")
        return None
    if owner not in _VALID_OWNERS:
        errors.append(f".agents/skills/registry.toml: invalid owner {owner!r}")
        return None
    if name in registered:
        errors.append(f".agents/skills/registry.toml: duplicate skill '{name}'")
        return None
    registered[name] = owner
    return name


def _validate_skills(repo_root: Path, errors: list[str]) -> list[str]:
    skills_dir = repo_root / ".agents/skills"
    registry_path = skills_dir / "registry.toml"
    if not registry_path.is_file():
        errors.append(".agents/skills/registry.toml: file missing")
        return []
    try:
        data = tomllib.loads(registry_path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        errors.append(f".agents/skills/registry.toml: invalid TOML: {exc}")
        return []
    entries = data.get("skills")
    if data.get("schema_version") != 1 or not isinstance(entries, list):
        errors.append(
            ".agents/skills/registry.toml: requires schema_version=1 and [[skills]]"
        )
        return []

    registered: dict[str, str] = {}
    skill_md_paths: list[str] = []
    for idx, entry in enumerate(entries):
        name = _validate_skill_entry(idx, entry, registered, errors)
        if name is not None:
            md_rel = _validate_single_skill_md(skills_dir, name, errors)
            if md_rel is not None:
                skill_md_paths.append(md_rel)

    if skills_dir.is_dir():
        on_disk = sorted(
            child.name
            for child in skills_dir.iterdir()
            if child.is_dir() and not child.name.startswith(".")
        )
        for dirname in on_disk:
            if dirname not in registered:
                errors.append(f".agents/skills/{dirname}: unregistered skill directory")
    return skill_md_paths


def _check_link_target(
    rel: str,
    md_path: Path,
    href: str,
    resolved_root: Path,
    slugs_for: Callable[[Path], set[str]],
    errors: list[str],
) -> None:
    target_part, sep, fragment = href.partition("#")
    target_part = unquote(target_part)
    fragment = unquote(fragment)
    if not target_part:
        target_path = md_path
    else:
        target_path = (md_path.parent / target_part).resolve()
        if not target_path.is_relative_to(resolved_root):
            errors.append(f"{rel}: link escapes repository root: '{href}'")
            return
        if not target_path.exists():
            errors.append(f"{rel}: broken relative link: '{href}'")
            return
    if (
        sep
        and fragment
        and target_path.is_file()
        and target_path.suffix.lower() == ".md"
    ):
        slug = _github_slug(fragment)
        if slug and slug not in slugs_for(target_path):
            errors.append(f"{rel}: broken anchor '#{fragment}' in '{href}'")


def _validate_markdown_links(
    repo_root: Path, md_rel_paths: list[str], errors: list[str]
) -> None:
    resolved_root = repo_root.resolve()
    slug_cache: dict[Path, set[str]] = {}

    def slugs_for(target: Path) -> set[str]:
        if target not in slug_cache:
            slug_cache[target] = extract_heading_slugs(target.read_text("utf-8"))
        return slug_cache[target]

    for rel in sorted(set(md_rel_paths)):
        md_path = (repo_root / rel).resolve()
        if not md_path.is_file() or md_path.suffix.lower() != ".md":
            continue
        raw = md_path.read_text("utf-8")
        scrubbed = _INLINE_CODE_RE.sub("", _FENCE_RE.sub("", raw))
        for match in _MD_LINK_RE.finditer(scrubbed):
            href = match.group(1).strip()
            if href and not href.startswith(_EXTERNAL_PREFIXES):
                _check_link_target(rel, md_path, href, resolved_root, slugs_for, errors)


def harness_production_loc(repo_root: Path) -> int:
    """Count lines across production Python modules in ``tooling/agent_harness``."""
    harness_dir = repo_root / "tooling/agent_harness"
    if not harness_dir.is_dir():
        return 0
    total = 0
    for py_file in harness_dir.rglob("*.py"):
        rel_parts = py_file.relative_to(harness_dir).parts
        if "tests" in rel_parts or "__pycache__" in rel_parts:
            continue
        total += len(py_file.read_text("utf-8").splitlines())
    return total


def validate_repo(repo_root: Path = DEFAULT_ROOT) -> list[str]:
    """Run all harness validation checks and return a list of error strings."""
    errors: list[str] = []
    machine_inputs, active_docs = _validate_knowledge_policy(repo_root, errors)
    skill_mds = _validate_skills(repo_root, errors)
    md_targets = [
        *[p for p in machine_inputs if p.endswith(".md")],
        *active_docs,
        *skill_mds,
    ]
    _validate_markdown_links(repo_root, md_targets, errors)

    for forbidden in forbidden_package_manager_paths(repo_root):
        errors.append(f"forbidden package manager artifact present: {forbidden}")

    loc = harness_production_loc(repo_root)
    if loc > MAX_HARNESS_LOC:
        errors.append(
            f"tooling/agent_harness production LOC {loc} exceeds {MAX_HARNESS_LOC}"
        )
    return errors


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``task harness-validate``."""
    parser = argparse.ArgumentParser(description="Validate GoalX Agent Harness.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    errors = validate_repo(args.root)
    if errors:
        for err in errors:
            sys.stderr.write(f"ERROR: {err}\n")
        return 1
    loc = harness_production_loc(args.root)
    sys.stdout.write(f"Harness validation passed (tooling/agent_harness={loc} LOC).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
