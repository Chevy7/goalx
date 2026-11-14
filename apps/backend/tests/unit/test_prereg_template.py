"""prereg 模板强制字段存在性检查（method-audit-20261114 票 09）。

模板无 lint 机制（文档面）——按 spec Testing Decisions 用 ≤10 行存在性
测试钉三个强制字段（供给门槛/双报口径/功效单位），不建模板 lint 框架。
"""

from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_TEMPLATE = _REPO / "docs/plans/prereg-template.md"


def test_prereg_template_has_three_mandatory_fields() -> None:
    text = _TEMPLATE.read_text(encoding="utf-8")
    for field in ("供给门槛", "双报口径", "功效单位"):
        assert field in text, f"prereg 模板缺强制字段：{field}"
