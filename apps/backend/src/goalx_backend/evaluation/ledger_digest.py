"""
「当前有效裁决」digest 生成器（edge-iterate 票 03，裁 3 形态 A）。

append-only 总账（``docs/plans/edge-ledger.md``）的更正散在条尾与追加条目，
外部消费面常漏读撤回/勘误（E-22 撤回、E-67 判 C 被漏即实证）。本模块以
人工维护的 registry（``docs/plans/edge-ledger-verdicts.json``，每 E 一行：
最新有效判决 + 更正指针 + 单位口径 + 消费面）为数据源，渲染 digest md 入
``docs/plans/edge-ledger-digest.md``，并以三道 fail-loud 门防陈旧：

1. 总账出现 registry 未登记的 E 条目 → 陈旧（新增探索须同步登记）；
2. registry 条目在总账无对应 → 孤儿行；
3. 总账条目内出现更正标记（勘误/更正/撤回/修正/降级/正字，含
   ``#### E-NN 修正`` 追加条目）而 registry 该条无更正指针 → 指针缺口
   （「最新更正优先」不变量的机械执行）。

判决词本体不自动抽取（自由文本不可靠）——陈旧时 exit 非零报人工修，
维护目标 ≤30 分钟/周；不做治理平台（票 03 约束）。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from goalx_backend.evaluation.lessons import repo_root

# 更正标记词（条目标签或追加条目标题内出现即触发指针门）。
# 注意只扫条目标签/标题，不扫正文——正文里引用他条更正的句段不是本条更正。
CORRECTION_MARK = re.compile(r"勘误|更正|撤回|修正|降级|正字")
# 标题级专用：更严——标题里的「修正」须为追加条形（「E-22 修正（日期）」），
# 防止判词正文形标题（如 E-40「表现修正无增量」）误触发指针门。
TITLE_CORRECTION_MARK = re.compile(r"勘误|更正|撤回|降级|正字|修正（")
# E 条目标题：#### E-22 … / ### E-60/E-61/E-62 …（须以 E-NN 起头）。
_E_IDS = r"E-\d+"
HEADING_RE = re.compile(
    "^(#{3,4})\\s+((?:" + _E_IDS + ")(?:/\\s?" + _E_IDS + ")*)\\s*(.*)$"
)
# 条目内 bullet：bold 标签（``- **审计更正…**：``）或前 40 字符带标记的裸 bullet
# （``- 2026-11-15 勘误（E-29 正名…``）。前缀窗=只认「标签形」bullet，正文深处
# 引用他条更正的句段不触发；已知边界：更正词落在第 40 字符之外的裸 bullet 漏检。
BOLD_LABEL_RE = re.compile(r"^- \*\*(.+?)\*\*")
PLAIN_MARK_RE = re.compile(r"^- (.{0,40})")
ANY_E_ID_RE = re.compile(_E_IDS)


@dataclass(frozen=True)
class Section:
    """总账中一个 E 条目累计的更正标记（含追加的 ``E-NN 修正`` 段）。"""

    ids: tuple[str, ...]
    title: str
    correction_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class VerdictRow:
    """registry 单行：最新有效判决 + 指针 + 单位口径 + 消费面。"""

    id: str
    title: str
    verdict: str
    unit: str
    corrections: tuple[str, ...]
    consumption: str


def _add_labels(
    sections: dict[str, Section], e_id: str, labels: tuple[str, ...]
) -> None:
    """把更正标签并入该条目的累计段（同 id 的追加段聚合）。"""
    sec = sections.setdefault(e_id, Section(ids=(e_id,), title=e_id))
    sections[e_id] = Section(
        ids=sec.ids,
        title=sec.title,
        correction_labels=(*sec.correction_labels, *labels),
    )


def _bullet_label(line: str) -> str | None:
    """提取携带更正标记的 bullet 标签（bold 标签或裸 bullet 前缀窗）。"""
    bold = BOLD_LABEL_RE.match(line)
    if bold:
        label: str | None = bold.group(1)
    else:
        plain = PLAIN_MARK_RE.match(line)
        label = plain.group(1).rstrip("（(：: ") if plain else None
    if label is None or not CORRECTION_MARK.search(label):
        return None
    return label


def parse_sections(text: str) -> dict[str, Section]:
    """
    按 E 条目标题切分总账，收集每条的更正标记标签。

    多臂合段（E-60/E-61/E-62）按标签内显式 E-NN 归属；标签引用段外
    E-NN（如 E-66 段内的 E-29 正名注）归属被引用条。非 E 起头的标题
    （家族标题、登记模板 E-NN 占位）终止当前段，不参与归属。
    """
    sections: dict[str, Section] = {}
    current_ids: tuple[str, ...] = ()
    for line in text.splitlines():
        heading = HEADING_RE.match(line)
        if heading:
            current_ids = tuple(re.findall(ANY_E_ID_RE, heading.group(2)))
            full_title = " ".join((heading.group(2) + " " + heading.group(3)).split())
            if TITLE_CORRECTION_MARK.search(full_title):
                # 标题形更正（追加「E-NN 修正」条）：归属本条全部 id；标题额外
                # 点名的段外 E-NN（如「E-71 E-70 勘误复检」）同样要求指针。
                owners = set(current_ids) | (
                    set(re.findall(ANY_E_ID_RE, full_title)) - set(current_ids)
                )
                for e_id in owners:
                    _add_labels(sections, e_id, (full_title,))
            else:
                for e_id in current_ids:
                    sections.setdefault(
                        e_id, Section(ids=current_ids, title=full_title)
                    )
            continue
        if re.match(r"^#+\s", line) or not current_ids:
            current_ids = ()
            continue
        label = _bullet_label(line)
        if label is None:
            continue
        ref_ids = set(re.findall(ANY_E_ID_RE, label))
        owners = (ref_ids & set(current_ids)) or (ref_ids or set(current_ids))
        for e_id in owners:
            _add_labels(sections, e_id, (label,))
    return sections


_REQUIRED_FIELDS = frozenset(
    {"id", "title", "verdict", "unit", "corrections", "consumption"}
)
_STR_FIELDS = ("id", "title", "verdict", "unit", "consumption")
_ID_RE = re.compile(r"E-\d+")


def load_registry(path: Path) -> list[VerdictRow]:
    """读 registry 并做 schema 校验（字段缺失/类型不符即抛错，fail-loud）。"""
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"{path}: registry 顶层必须是列表")
    rows: list[VerdictRow] = []
    for i, item in enumerate(cast("list[object]", raw)):
        if not isinstance(item, dict):
            raise ValueError(f"{path}: 第 {i} 行不是对象")
        row_map = cast("dict[str, object]", item)
        values: dict[str, object] = dict(row_map)
        missing = _REQUIRED_FIELDS - set(values)
        if missing:
            raise ValueError(f"{path}: 第 {i} 行缺字段 {sorted(missing)}")
        bad_types = [k for k in _STR_FIELDS if not isinstance(values[k], str)]
        if bad_types:
            raise ValueError(f"{path}: 第 {i} 行字段须为字符串: {bad_types}")
        row_id = cast("str", values["id"])
        verdict = cast("str", values["verdict"])
        if not verdict.strip():
            raise ValueError(f"{path}: 第 {i} 行（{row_id}）verdict 为空")
        if not _ID_RE.fullmatch(row_id):
            raise ValueError(f"{path}: 第 {i} 行 id 须形如 E-NN，得到 {row_id!r}")
        corrections = values["corrections"]
        if not isinstance(corrections, list) or not all(
            isinstance(c, str) for c in cast("list[object]", corrections)
        ):
            raise ValueError(f"{path}: 第 {i} 行（{row_id}）corrections 须为字符串列表")
        rows.append(
            VerdictRow(
                id=row_id,
                title=cast("str", values["title"]),
                verdict=verdict,
                unit=cast("str", values["unit"]),
                corrections=tuple(cast("list[str]", corrections)),
                consumption=cast("str", values["consumption"]),
            )
        )
    return rows


def validate(rows: list[VerdictRow], sections: dict[str, Section]) -> list[str]:
    """三道门：陈旧 / 孤儿 / 指针缺口。返回问题清单（空=通过）。"""
    problems: list[str] = []
    registry_ids = [row.id for row in rows]
    for e_id in sorted(set(sections) - set(registry_ids)):
        problems.append(f"陈旧：总账有 {e_id} 而 registry 未登记（新增探索须同步登记）")
    for e_id in [i for i in registry_ids if i not in sections]:
        problems.append(f"孤儿：registry 有 {e_id} 而总账无对应条目")
    seen: set[str] = set()
    for row in rows:
        if row.id in seen:
            problems.append(f"重复：registry 中 {row.id} 出现多次")
        seen.add(row.id)
        section = sections.get(row.id)
        if section and section.correction_labels and not row.corrections:
            problems.append(
                "指针缺口：总账 {} 有更正标记（{}）而 registry 无更正指针".format(
                    row.id, "；".join(section.correction_labels)
                )
            )
    return problems


def _escape(text: str) -> str:
    """单元格内管道/换行转义。"""
    return text.replace("|", "\\|").replace("\n", " ")


def render(rows: list[VerdictRow], ledger_text: str, *, generated_at: str) -> str:
    """渲染 digest md：每 E 一行（判决+指针+单位+消费面）。"""
    digest_sha = hashlib.sha256(ledger_text.encode("utf-8")).hexdigest()[:12]
    lines = [
        "# 当前有效裁决 digest（edge ledger verdict digest）",
        "",
        "> 生成件（edge-iterate 票 03，裁 3 形态 A）：总账的「最新更正优先」出口——",
        "> 每 E 一行 = 最新有效判决 + 撤回/勘误指针 + 单位口径 + 消费面。",
        f"> 源=总账 `docs/plans/edge-ledger.md`（sha256 前 12 位 {digest_sha}）",
        "> × 人工维护的 `docs/plans/edge-ledger-verdicts.json`；",
        "> 重渲染=`uv run python -m goalx_backend.cli ledger-digest`"
        + "（总账演进后同步 registry 再渲染）。",
        f"> 生成时间：{generated_at}。更正一律按指针所指修正条目读（E-22 先例）。",
        "",
        "| E | 最新有效判决 | 单位口径 | 撤回/勘误指针 | 消费面 |",
        "|---|---|---|---|---|",
    ]
    for row in sorted(rows, key=lambda r: int(r.id.split("-")[1])):
        pointer = "；".join(row.corrections) if row.corrections else "—"
        lines.append(
            f"| {_escape(row.id)} | {_escape(row.verdict)} | {_escape(row.unit)}"
            + f" | {_escape(pointer)} | {_escape(row.consumption)} |"
        )
    lines.append("")
    return "\n".join(lines)


def build_digest(root: Path | None = None) -> tuple[str, list[str]]:
    """
    读总账+registry → 校验 → 返回 (digest 文本, 问题清单)。

    问题非空时调用方须拒绝写盘（fail-loud），digest 文本仍返回供检查。
    """
    ledger = ledger_path(root).read_text(encoding="utf-8")
    sections = parse_sections(ledger)
    rows = load_registry(registry_path(root))
    problems = validate(rows, sections)
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return render(rows, ledger, generated_at=generated_at), problems


def ledger_path(root: Path | None = None) -> Path:
    """总账路径。"""
    return (repo_root() if root is None else root) / "docs" / "plans" / "edge-ledger.md"


def registry_path(root: Path | None = None) -> Path:
    """判决登记表路径（与总账同目录，随总账演进人工维护）。"""
    return ledger_path(root).parent / "edge-ledger-verdicts.json"


def digest_path(root: Path | None = None) -> Path:
    """渲染产物路径。"""
    return ledger_path(root).parent / "edge-ledger-digest.md"
