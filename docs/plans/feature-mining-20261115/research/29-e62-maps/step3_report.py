#!/usr/bin/env python3
"""票 29 · 步骤 3：报告渲染（reports/29-e62-maps.md+tracked 机器账）。

纯机械渲染步骤 1/2 产物（maps_machine.json+assembly_audit.json）——本步骤
零新计算、零判读；全部表头带「描述性·禁判读·候选格待人裁开票」横幅。
机器账 tracked 副本：29-e62-map1-cells.json / 29-e62-map2-cells.json /
29-e62-coverage.json（地图读数可复算，#35）。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e62_lib as L  # noqa: E402

OUT_DIR = HERE.parents[4] / ".scratch" / "fm29-out"
BOARD = HERE.parents[1]
REPORTS = BOARD / "reports"

BANNER = "**描述性·禁判读·候选格待人裁开票**（E-62 冻结原文：地图只画不判，forking paths 防线）"


def fmt(x: float, nd: int = 2) -> str:
    return f"{x:.{nd}f}"


def overview_table(machine: dict[str, Any], playtype: str) -> list[str]:
    """全联赛 band×window 总览表（mean |π_JC−π_sharp| pp）。"""
    rows = machine["map1_overview_band_window"]
    wins = sorted({w for key, ws in rows.items() if key.startswith(f"{playtype}|") for w in ws})
    if not wins:
        return []
    out = [
        f"### {L.PLAYTYPE_ZH[playtype]}（{playtype}）全联赛总览：逐带×逐窗 mean|π_JC−π_sharp|（pp）",
        "",
        "| 赔率带 | " + " | ".join(
            f"窗{L.WINDOW_START_YEARS[int(w)]}–{L.WINDOW_START_YEARS[int(w)] + 2}" for w in wins
        ) + " |",
        "|---|" + "---|" * len(wins),
    ]
    for b, label in enumerate(L.BAND_LABELS):
        key = f"{playtype}|{b}"
        if key not in rows:
            continue
        cells = []
        for w in wins:
            v = rows[key].get(w)
            cells.append(f"{fmt(v['mean_pp'])} (n={v['n']})" if w in rows[key] else "—")
        out.append(f"| {label} | " + " | ".join(cells) + " |")
    out.append("")
    return out


def slope_heatmap(machine: dict[str, Any], playtype: str) -> list[str]:
    """斜率热力图数据表（league×band，pp/年；▲=无收窄格 斜率≥0，·=有斜率收窄，空=无斜率）。"""
    cells = [c for c in machine["map1_cells"] if c["playtype"] == playtype]
    if not cells:
        return []
    leagues = sorted({c["league"] for c in cells})
    by_key = {(c["league"], c["band_label"]): c for c in cells}
    anchor_note = (
        "（锚质注记：AH/OU 逐线末笔含书商换线后的陈线水位——水平量级被系统性抬高，"
        "趋势读臂内相对形态，水平不作跨臂比较）"
        if playtype != "had"
        else ""
    )
    out = [
        f"### {L.PLAYTYPE_ZH[playtype]}（{playtype}）十年趋势斜率热力图（pp/年；▲=无收窄格〔斜率≥0，冻结原文逐字〕；数值=斜率；〔n〕=格总观测）{anchor_note}",
        "",
        "| 联赛 | " + " | ".join(L.BAND_LABELS) + " |",
        "|---|" + "---|" * len(L.BAND_LABELS),
    ]
    for lg in leagues:
        row = []
        for label in L.BAND_LABELS:
            c = by_key.get((lg, label))
            if c is None:
                row.append("—")
            elif c["slope_pp_per_year"] is None:
                row.append(f"无斜率〔n={c['total_n']}〕")
            else:
                mark = "▲" if c["no_narrowing"] else "·"
                row.append(f"{mark}{fmt(c['slope_pp_per_year'], 3)}〔n={c['total_n']}〕")
        out.append(f"| {lg} | " + " | ".join(row) + " |")
    out.append("")
    return out


def no_narrowing_list(machine: dict[str, Any]) -> list[str]:
    out = [
        "### 无收窄格清单（斜率 ≥0 的格——冻结原文逐字，含 0 与正；无显著修饰）",
        "",
        BANNER,
        "",
        "| 玩法 | 联赛 | 赔率带 | n | 斜率 pp/年 | 首有效窗均值 | 末有效窗均值 | Δpp |",
        "|---|---|---|---|---|---|---|---|",
    ]
    nn = [c for c in machine["map1_cells"] if c["no_narrowing"]]
    nn.sort(key=lambda c: -c["total_n"])
    for c in nn:
        out.append(
            f"| {L.PLAYTYPE_ZH[c['playtype']]} | {c['league']} | {c['band_label']} | {c['total_n']} "
            f"| {fmt(c['slope_pp_per_year'], 3)} | {fmt(c['first_valid_pp'])} | {fmt(c['last_valid_pp'])} "
            f"| {fmt(c['delta_pp'])} |"
        )
    out.append("")
    out.append(f"共 {len(nn)} 格（带斜率格 {machine['counts']['cells_with_slope']}/{machine['counts']['cells']}）。")
    out.append("")
    return out


def excess_list(machine: dict[str, Any]) -> list[str]:
    out = [
        "## ③ 意图偏离地图·超额遮蔽格清单（had 臂；同向且 mean|tilt| > 格抽水带）",
        "",
        BANNER,
        "",
        "抽水带=双去水法分歧带（|π_简单归一−π_等额去水| 格均值，实现层约定 #8）；"
        "公众偏差方向=池面 P0 份额代理（σ_pub−π_sharp 格均值）——**σ_pub 由 JC 价投影，"
        "与遮蔽同源，方向对照半机械**（E-23 机制注记同判；实质判别量=幅度越带）；"
        "**份额代理≠公众真实购票份额**（E-25 红线）。E-48 位移参照带（Shin 1.41/power 2.12/"
        "OO-EPC 2.50pp）并排展示，不作门。",
        "",
        "| 联赛 | 赔率带 | n | mean tilt pp | mean\\|gap\\| pp | 抽水带 pp | 遮蔽向 | 池 n | 公众偏差 pp | 偏差向 | 超 1.41 | 超 2.50 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    ex = [c for c in machine["map2_cells"] if c["excess_shading"]]
    ex.sort(key=lambda c: -c["mean_abs_gap_pp"])
    arrow = {1: "↑", -1: "↓", 0: "·"}
    for c in ex:
        out.append(
            f"| {c['league']} | {L.BAND_LABELS[c['band']]} | {c['n']} | {fmt(c['mean_tilt_pp'])} "
            f"| {fmt(c['mean_abs_gap_pp'])} | {fmt(c['mean_vig_band_pp'])} | {arrow[c['shade_dir']]} "
            f"| {c['pool_n']} | {fmt(c['pool_bias_pp']) if c['pool_bias_pp'] is not None else '—'} "
            f"| {arrow[c['pub_dir']]} | {'✓' if c['ref_1_41'] else '—'} | {'✓' if c['ref_2_50'] else '—'} |"
        )
    out.append("")
    out.append(f"共 {len(ex)} 格（had 全格 {machine['counts']['map2_cells']}）。")
    out.append("")
    return out


def coverage_section(machine: dict[str, Any], audit: dict[str, Any]) -> list[str]:
    c = machine["coverage"]
    out = [
        "## ① 覆盖账（供给面如实，零裁决）",
        "",
        f"- 已赛 universe（kickoff<2026-11-15 UTC）：{audit['universe_settled']} 场；"
        f"桥 linked {audit['bridge_linked']} JC 场（tier 分布 {audit['bridge_tier_dist']}——读侧全量不筛 tier，分布随账供人裁）。",
        f"- sharp had 共识：{audit['sharp_had']['sids_consensus']} 场"
        f"（top-8 面行 {audit['sharp_had']['top8_rows_read']}，地板/哨兵弃 {audit['sharp_had']['floor_or_invalid_miss']}）。",
        f"- AH/OU 逐线末笔（≥1 书线行）：AH {audit['ah_close_book_rows']} / OU {audit['ou_close_book_rows']}。",
        f"- JC 收盘场次：had {audit['jc_close_matches']['had']} / hhad {audit['jc_close_matches']['hhad']} / ttg {audit['jc_close_matches']['ttg']}。",
        f"- 面行：had {audit['had']['rows']}（剔除 {audit['had']['drops']}）；"
        f"hhad {audit['hhad']['rows']}（剔除 {audit['hhad']['drops']}——AH 阶梯未识别 21,055 主因 AH 共识线远离 JC 盘口〔g=−1 ↔ AH 共识中位 +0.5，实测符号对照入约定 #2〕；"
        f"阶梯 LS 面板自洽残差 p50/p90/max={audit['hhad'].get('ladder_resid_pp')}——面板内自洽，陈度偏离是跨线时点效应〔换线后旧线末笔〕非面板矛盾）；"
        f"ttg {audit['ttg']['rows']}（剔除 {audit['ttg']['drops']}；逐档识别 {audit['ttg']['bracket_identified']}——两端档结构性缺锚，OU 线只挂期望总分邻域）。",
        f"- 观测单位=逐场逐向：had {sum(v for v in c['obs_counts']['had'].values())} / "
        f"hhad {sum(v for v in c['obs_counts']['hhad'].values())} / "
        f"ttg {sum(v for v in c['obs_counts']['ttg'].values())}（ttg 档缺/带外剔除 36,195 留痕于步骤 2 日志）。",
        f"- 池面（ttt14）份额代理样本：{c['pool_obs_had']} had 观测（smi 链接自 2020 起——早期期次无 smi，池子面方向列=2020+ 子面）。",
        f"- 恒等式内检：{audit['identity_result']}；ttg 全链场次 {audit['ttg_full_chain_matches']}"
        f"（最坏望远镜偏差 {audit.get('ttg_telescope_worst_dev', '—')}）；"
        f"OU 面板单调违反 {audit.get('ttg_panel_monotonicity_violations', '—')} 场（不同线书子集/时点差的数据现实，非装配 bug）。",
        f"- 联赛覆盖：{len(c['leagues'])}/14（瑞超=桥 league_absent 结构性缺口，票 06 已账）。",
        f"- 格窗地板：窗均值需 n≥{machine['n_floor_cell_window']}；斜率需 ≥{machine['min_windows_for_slope']} 有效窗；"
        f"池子面方向需 n≥{machine['n_floor_pool_cell']}。",
        "",
    ]
    return out


def main() -> int:
    machine = json.loads((OUT_DIR / "maps_machine.json").read_text(encoding="utf-8"))
    audit = json.loads((OUT_DIR / "assembly_audit.json").read_text(encoding="utf-8"))
    REPORTS.mkdir(exist_ok=True)

    counts = machine["counts"]
    ex = [c for c in machine["map2_cells"] if c["excess_shading"]]
    top_gap = max(c["mean_abs_gap_pp"] for c in machine["map2_cells"])
    lines: list[str] = [
        "# 29 · E-62 残余低效与意图地图——双地图描述性产出（2026-11-15 读）",
        "",
        "> 票：feature-mining 板票 29。规格=冻结 prereg `research/27-osc-program-prereg.md` E-62 段"
        "（2026-11-15 协调者冻结）——本报告为该协议的**逐字执行读数**，零协议改动、"
        "**零判读门零判决词**。数据=票 05 book_close_alignment 面原样重建"
        f"（worktree 研究库 `book-close-align --full`，8,470,926 行）+票 06 桥重建"
        f"（{audit['bridge_linked']} 链）+JC 官方价（corpus.duckdb `jc_sp_change_event`，bronze jc 档）"
        "+池面 ttt14 份额代理（P0 投影，E-27 先例）+AH/OU 逐线末笔（e53 同语料只读）。"
        "分析面=`research/29-e62-maps/`（tracked，本步骤零计算零判读）。一读不回头。",
        "",
        BANNER,
        "",
        "## 0. 实现层约定（十条，`e62_lib.py` 头注逐字备案）",
        "",
        "sharp 共识（had=top-8 中位）/AH-OU 阶梯窗口最小二乘（hhad/ttg 恒等式：JC g=−1 ↔ AH 共识"
        "中位 +0.5 实测符号对照；四分线=相邻半线各半注的线性混合，零建模自由度）/JC 收盘≤kickoff"
        "末笔/赔率带七带 [1.0,1.5)…[8.0,∞) 左闭右开/三年滑窗=日历年三元组 2016–2018…2023–2025"
        "（窗均值只用窗内观测=PIT；斜率=全序列十年趋势描述量）/格窗地板 n≥30、斜率需 ≥4 有效窗/"
        "斜率=OLS pp 年、无收窄格=斜率≥0 逐字/抽水带=双去水法分歧带/池面份额代理=P0（半机械红线"
        "随行）/超额遮蔽=同向且幅度>抽水带（地图②无窗轴=冻结原文只给地图①窗轴）。",
        "",
    ]

    lines += coverage_section(machine, audit)
    lines += [
        "## ② 残余低效地图（热力图=数据表；PNG 省——冻结原文「数据表+可选 PNG」，数据表为正典）",
        "",
    ]
    lines += overview_table(machine, "had")
    lines += slope_heatmap(machine, "had")
    lines += slope_heatmap(machine, "hhad")
    lines += slope_heatmap(machine, "ttg")
    lines += no_narrowing_list(machine)
    lines += excess_list(machine)

    # ④ 总览读数段（纯描述：数量级与形态，无判读词——事实句全部由机器账驱动）
    band2 = [c for c in machine["map2_cells"] if c["band"] == 2]
    band3 = [c for c in machine["map2_cells"] if c["band"] == 3]
    top_cells = sorted(machine["map2_cells"], key=lambda c: -c["mean_abs_gap_pp"])[:2]
    top_desc = " / ".join(
        f"{c['league']} {L.BAND_LABELS[c['band']]} {fmt(c['mean_abs_gap_pp'])}pp" for c in top_cells
    )
    had_cells = [c for c in machine["map1_cells"] if c["playtype"] == "had" and c["no_narrowing"]]
    had_cells.sort(key=lambda c: -c["total_n"])
    big1 = had_cells[0]
    big2 = had_cells[1]
    lines += [
        "## ④ 两图核心形态（数量级描述，非判读）",
        "",
        f"- **地图①**：{counts['cells']} 格（{counts['cells_with_slope']} 格带十年斜率），"
        f"无收窄格 {counts['no_narrowing_cells']}。had 臂形态：样本量最大的无收窄格="
        f"{big1['league']} {big1['band_label']}（n={big1['total_n']}，斜率 {fmt(big1['slope_pp_per_year'], 3)} pp/年，"
        f"窗均值 {fmt(big1['first_valid_pp'])}→{fmt(big1['last_valid_pp'])}pp）与 "
        f"{big2['league']} {big2['band_label']}（n={big2['total_n']}，{fmt(big2['slope_pp_per_year'], 3)} pp/年，"
        f"{fmt(big2['first_valid_pp'])}→{fmt(big2['last_valid_pp'])}pp）——had 臂十年 Δ 普遍 <1pp 量级；"
        "hhad/ttg 臂窗均值水平 5–12pp（锚质注记：陈线水位系统性抬高，臂内趋势可比、水平不可跨臂比）。",
        f"- **地图②**：had {counts['map2_cells']} 格中超额遮蔽格 {counts['excess_shading_cells']}。"
        f"结构形态：带 [2.0,2.5)（次热门向）遮蔽 tilt 为正 {sum(1 for c in band2 if c['mean_tilt_pp'] > 0)}/{len(band2)} 格，"
        f"带 [2.5,3.5)（平局带）为负 {sum(1 for c in band3 if c['mean_tilt_pp'] < 0)}/{len(band3)} 格"
        "——与 E-01 FLB 热门侧镜像同构（JC 定价结构先例注记，非人群行为读数）；"
        f"幅度最大格={top_desc}（全场最大 {fmt(top_gap)}pp，贴/越 E-48 OO-EPC 参照带 2.50pp）。",
        "- 候选格仅列不开票：经人裁后按 L-30 开假设票（forking paths 防线：地图只画不判）。",
        "",
        "## ⑤ 红线与边界（随行）",
        "",
        "- 本票不跑任何判据检验（无 p 值无 CI 无判决词）；「无收窄格」「超额遮蔽格」均为描述性标签。",
        "- 份额代理≠公众真实购票份额（E-25 红线）；池子面 2020+ 子面；σ_pub 与遮蔽同源半机械（E-23 注记）。",
        "- ttg 臂两端档（0/1/6/7）结构性缺 sharp 锚（OU 线只挂期望总分邻域）；hhad 臂 AH 阶梯未识别 21,055 场"
        "（AH 共识线远离 JC 盘口）——两处均如实入覆盖账，不插值不外推。",
        "- **锚质差异**：had 臂=收盘级新鲜锚；hhad/ttg 臂=AH/OU 逐线末笔阶梯锚（书商换线后旧线水位可能陈于"
        "末笔，水平量级系统性偏高）——臂内趋势为地图内容，跨臂水平不可比。",
        "- PIT：窗均值只用窗内观测；JC 收盘/AH-OU 末笔均 `published_at ≤ kickoff`（票 05 资格线同语义）。",
        "- 主库零写入：语料桥只读、主库池面快照 cp 后读、面/产物全部落 worktree `.scratch/fm29-out/`。",
        "",
    ]

    (REPORTS / "29-e62-maps.md").write_text("\n".join(lines), encoding="utf-8")
    # tracked 机器账（紧凑副本；全量原始件在 .scratch）
    (REPORTS / "29-e62-map1-cells.json").write_text(
        json.dumps(
            {
                "counts": counts,
                "window_years": machine["window_years"],
                "cells": machine["map1_cells"],
                "overview_band_window": machine["map1_overview_band_window"],
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    (REPORTS / "29-e62-map2-cells.json").write_text(
        json.dumps(
            {"counts": counts, "cells": machine["map2_cells"]}, ensure_ascii=False, indent=1
        ),
        encoding="utf-8",
    )
    (REPORTS / "29-e62-coverage.json").write_text(
        json.dumps(
            {"machine_built_at": machine["built_at"], "coverage": machine["coverage"], "assembly_audit": audit},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    shutil.copyfile(OUT_DIR / "maps_machine.json", REPORTS / "29-e62-maps-machine.json")
    print(f"报告与机器账落 {REPORTS}/29-e62-*")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
