from pathlib import Path

from tooling.agent_harness.validate import (
    DEFAULT_ROOT,
    MAX_HARNESS_LOC,
    extract_heading_slugs,
    validate_repo,
)


def _seed_valid_repo(root: Path) -> None:
    (root / ".knowledge-policy.toml").write_text(
        "schema_version = 1\n"
        'machine_inputs = ["README.md"]\n'
        'active_docs = ["docs/README.md"]\n',
        "utf-8",
    )
    (root / "README.md").write_text("# GoalX\n\n## 快速开始\n", "utf-8")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs/README.md").write_text(
        "# Docs\n\nSee [home](../README.md#快速开始).\n", "utf-8"
    )
    skill_dir = root / ".agents/skills/demo-skill"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (root / ".agents/skills/registry.toml").write_text(
        'schema_version = 1\n\n[[skills]]\nname = "demo-skill"\nowner = "backend"\n',
        "utf-8",
    )
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill.\n---\n\n# Demo\n", "utf-8"
    )


def test_heading_slugs_handle_cjk_and_duplicates():
    slugs = extract_heading_slugs(
        '# 标题\n## Section A\n## Section A\n<a id="custom-1"></a>\n'
    )
    assert "标题" in slugs
    assert "section-a" in slugs
    assert "section-a-1" in slugs
    assert "custom-1" in slugs


def test_live_repository_passes_harness_validation():
    assert validate_repo(DEFAULT_ROOT) == []


def test_validate_catches_broken_link_anchor_skill_and_forbidden_lock(tmp_path):
    _seed_valid_repo(tmp_path)
    assert validate_repo(tmp_path) == []

    (tmp_path / "docs/README.md").write_text(
        "# Docs\n[missing](nope.md)\n[bad-anchor](../README.md#does-not-exist)\n",
        "utf-8",
    )
    (tmp_path / ".agents/skills/orphan").mkdir(parents=True)
    (tmp_path / "bun.lock").write_text("", "utf-8")
    errors = validate_repo(tmp_path)
    assert any("broken relative link" in e for e in errors)
    assert any("broken anchor" in e for e in errors)
    assert any("unregistered skill directory" in e for e in errors)
    assert any("bun.lock" in e for e in errors)


def test_validate_catches_loc_budget_overflow(tmp_path):
    _seed_valid_repo(tmp_path)
    sub_dir = tmp_path / "tooling/agent_harness/sub"
    sub_dir.mkdir(parents=True)
    (sub_dir / "huge.py").write_text("x = 1\n" * (MAX_HARNESS_LOC + 1), "utf-8")
    errors = validate_repo(tmp_path)
    assert any("exceeds" in e for e in errors)
