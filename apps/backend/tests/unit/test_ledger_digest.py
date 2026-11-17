"""ledger-digest 票 03 单测：解析/三门 + 已知更正回放验收（真实总账）。

验收面（票 03 不变量）= 本轮四件已知更正在 digest 出口处正确：
E-22 撤回（按修正条目读）/ E-60 注 2 / E-67 判 C / 票 01 勘误（E-05 Brier）。
"""

from __future__ import annotations

import pytest

from goalx_backend.evaluation import ledger_digest as ldg
from goalx_backend.evaluation.lessons import repo_root

# --- 解析器：最小 fixture -------------------------------------------------

FIXTURE_LEDGER = """# 总账

### 家族 A：市场定价差异面

#### E-01 市场自校准首扫（2026-11-07）
- **判决**：结构存在 / 不可利用。
- **审计注记（2026-11-10）**：普通注记不触发指针门。

#### E-22 票 51 冷门十年（2026-09-22）
- **判决**：结构性出局。

#### E-22 修正（2026-11-12）——外推撤回
- **判决词修正**：「结构性钉死」→「已搜索票族内未发现」。

### E-60/E-61/E-62 操盘意图程序（2026-11-15 开题，三臂）
- **判决**：待验证。
- **E-60 更正注 2（2026-11-16 append-only）**：机理更正，判决维持。

#### E-66 欧罗巴超额遮蔽格假设（2026-11-15 开题）
- **判决**：全阴。
- 2026-11-15 勘误（E-29 正名，票 10 审查发现）：裁定主=E-29。

#### E-99 新条目未登记（2026-11-17）
- **判决**：待验证。
"""


def test_parse_sections_collects_correction_markers() -> None:
    sections = ldg.parse_sections(FIXTURE_LEDGER)
    # E-22：追加「修正」条目标题本身即更正标记，聚合到同 id。
    assert any("外推撤回" in label for label in sections["E-22"].correction_labels)
    assert any("判决词修正" in label for label in sections["E-22"].correction_labels)
    # 多臂合段：标签内显式 E-60 只归属 E-60，不误挂 E-61/E-62。
    assert any("E-60 更正注 2" in label for label in sections["E-60"].correction_labels)
    assert "E-61" not in sections or not sections["E-61"].correction_labels
    assert "E-62" not in sections or not sections["E-62"].correction_labels
    # 段内裸 bullet 引用段外 E-NN → 归属被引用条（foreign attribution）。
    assert any("E-29 正名" in label for label in sections["E-29"].correction_labels)
    # 普通审计注记不触发。
    assert not sections["E-01"].correction_labels
    # 家族标题与 E-99 均在 sections 里（E-99 无标签）。
    assert "E-99" in sections


def test_validate_gates() -> None:
    sections = ldg.parse_sections(FIXTURE_LEDGER)
    rows = [
        ldg.VerdictRow("E-01", "t", "v", "—", (), "c"),
        ldg.VerdictRow("E-22", "t", "v", "—", ("修正指针",), "c"),
        ldg.VerdictRow("E-60", "t", "v", "—", ("注2指针",), "c"),
        ldg.VerdictRow("E-29", "t", "v", "—", ("正名指针",), "c"),
        ldg.VerdictRow("E-66", "t", "v", "—", (), "c"),
    ]
    # E-99 未登记 → 陈旧；其余条目指针齐备。
    problems = ldg.validate(rows, sections)
    assert any("陈旧" in p and "E-99" in p for p in problems)
    assert not any("指针缺口" in p for p in problems)

    # 指针缺口：E-22 清空指针 → fail。
    rows[1] = ldg.VerdictRow("E-22", "t", "v", "—", (), "c")
    assert any("指针缺口" in p and "E-22" in p for p in ldg.validate(rows, sections))

    # 孤儿：registry 多出总账没有的条目。
    rows.append(ldg.VerdictRow("E-98", "t", "v", "—", (), "c"))
    assert any("孤儿" in p and "E-98" in p for p in ldg.validate(rows, sections))


def test_render_escapes_and_sorts() -> None:
    rows = [
        ldg.VerdictRow("E-02", "t", "a|b", "—", (), "x"),
        ldg.VerdictRow("E-01", "t", "v", "—", ("p",), "y"),
    ]
    text = ldg.render(rows, "ledger", generated_at="2026-11-17 00:00 UTC")
    lines = text.splitlines()
    assert lines.index("| E-01 | v | — | p | y |") < lines.index(
        "| E-02 | a\\|b | — | — | x |"
    )


# --- 验收回放：真实总账 + 真实 registry ------------------------------------


@pytest.fixture(scope="module")
def real_digest() -> str:
    root = repo_root()
    text, problems = ldg.build_digest(root)
    assert problems == [], f"真实总账/registry 校验未过: {problems}"
    return text


def _row(real_digest: str, e_id: str) -> str:
    for line in real_digest.splitlines():
        if line.startswith(f"| {e_id} |"):
            return line
    raise AssertionError(f"digest 缺 {e_id} 行")


def test_acceptance_e22_withdrawn_reads_per_correction(real_digest: str) -> None:
    """E-22 撤回：digest 按修正条目口径读，结构性钉死只出现在指针里。"""
    row = _row(real_digest, "E-22")
    assert "已搜索票族" in row
    assert "全票空间未封闭" in row
    assert "外推撤回" in row
    assert "E-22 修正（2026-11-12" in row
    assert "结构性钉死/结构性出局」收窄" in row  # 原判只作为被撤回对象出现在指针


def test_acceptance_e60_note2_pointer(real_digest: str) -> None:
    """E-60 注 2：机理更正指针随行，判决维持归档留门。"""
    row = _row(real_digest, "E-60")
    assert "更正注 2（2026-11-16）" in row
    assert "归档留门" in row
    assert "补贴不足以越抽水" in row


def test_acceptance_e67_verdict_c(real_digest: str) -> None:
    """E-67 判 C：方向 C 归档留门 + 终审更正注/B 臂复核注指针。"""
    row = _row(real_digest, "E-67")
    assert "方向 C" in row
    assert "归档留门" in row
    assert "终审更正注" in row
    assert "归因被证伪" in row
    assert "B 臂后视通路复核注" in row
    assert "零波及" in row


def test_acceptance_e05_brier_scale_errata(real_digest: str) -> None:
    """票 01 勘误：E-05 单位口径=Brier，跨尺度句式作废指针随行。"""
    row = _row(real_digest, "E-05")
    assert "Brier" in row.split("|")[3]
    assert "勘误注（2026-11-16" in row
    assert "非 log-loss" in row
    assert "supported" in row  # 判决词零改写


def test_all_ledger_entries_covered(real_digest: str) -> None:
    """digest 行集与总账 E 条目一一对应（无缺口；三门已在前置断言）。"""
    ids = {
        line.split("|")[1].strip()
        for line in real_digest.splitlines()
        if line.startswith("| E-")
    }
    ledger_ids = set(
        ldg.parse_sections(ldg.ledger_path(repo_root()).read_text("utf-8"))
    )
    assert ids == ledger_ids
    assert "E-01" in ids
