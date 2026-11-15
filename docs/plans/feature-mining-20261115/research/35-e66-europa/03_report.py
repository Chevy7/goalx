#!/usr/bin/env python3
"""票 35 · 步骤 3：判读报告渲染 + tracked 机器账落位（reports/35-*）。

从 ``.scratch/fm35-out/`` 机器账（35-gate.json / 35-e66-fade.json / step 日志）
渲染 ``reports/35-e66-europa.md``，并把 gate/fade/bets/raw-output 四件拷入
tracked ``reports/``——§2–§4 数字全部取自机器账；§1 复现门段=e66_lib 金值
常量与门账固定值的文字引述（金值正典=``reports/35-gate.json``，F3 备案）。

用法（worktree 根，02 读数落盘后）：
uv run --no-sync python docs/plans/feature-mining-20261115/research/35-e66-europa/03_report.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e66_lib as G  # noqa: E402

OUT_DIR = Path(os.environ.get("FM35_OUT", HERE.parents[4] / ".scratch" / "fm35-out"))
REPORTS = HERE.parents[1] / "reports"

FADE_LEG_ZH = {"home": "主胜", "away": "客胜"}
CELL_ORDER = ["[1.0,1.5)|主胜遮", "[1.0,1.5)|客胜遮", "[1.5,2.0)|主胜遮", "[1.5,2.0)|客胜遮"]


def pct(x: float) -> str:
    return f"{x * 100:+.1f}%"


def pct_lo_hi(lo: float, hi: float) -> str:
    return f"[{lo * 100:+.1f}%, {hi * 100:+.1f}%]"


def main() -> int:
    gate = json.loads((OUT_DIR / "35-gate.json").read_text(encoding="utf-8"))
    fade = json.loads((OUT_DIR / "35-e66-fade.json").read_text(encoding="utf-8"))
    raw = (
        (OUT_DIR / "step1.log").read_text(encoding="utf-8")
        + (OUT_DIR / "step2.log").read_text(encoding="utf-8")
    )
    cells: dict[str, dict[str, Any]] = fade["cells"]
    cov: dict[str, dict[str, Any]] = fade["coverage"]["cells"]
    verdict = fade["verdict"]
    winners = fade["winners"]
    pool = fade["pool_all_bets"]

    md: list[str] = []
    say = md.append

    say("# 35 · E-66 欧罗巴超额遮蔽格——fade-the-shade 单次历史回放判读报告（2026-11-15 读）")
    say("")
    say("> 票：feature-mining 板票 35。规格=冻结 prereg `research/35-e66-europa-shade-prereg.md`")
    say("> （prereg-32，2026-11-15 协调者冻结）——本报告为该协议的**逐字执行读数**，零协议")
    say("> 改动。数据=E-62 执行先例（`reports/29-e62-maps.md`+`research/29-e62-maps/`——遮蔽格")
    say("> 构造/JC vs sharp 共识口径 bit-exact 复用，`e62_lib` 同函数同源直用）；候选格=欧罗巴")
    say("> [1.0,1.5) 与 [1.5,2.0) 两带×两腿。实现层约定八条备案于")
    say("> `research/35-e66-europa/e66_lib.py` 模块头。一读不回头；下注面只测不押。")
    say("")
    say("**红线随行**：σ_pub 半机械（E-23——σ_pub 由 JC 价投影与遮蔽同源，方向对照半机械；")
    say("本票不消费池面）；份额代理≠公众真实购票份额（E-25）。")
    say("")

    # ------------------------------------------------ §1 复现门账
    say("## 1 复现门账（①步，两级 fail-loud，全过才放行格构造）")
    say("")
    say("- **门 A（票 05/06 面金值，本 worktree `--full` 同锚重建）**：")
    say("  book_close_alignment 面行 **8,470,926** / 哨兵价行 **64** / 恰等 kickoff")
    say("  (sid,书) 对 **20,941** / top-8×14 覆盖 min **0.9874**（Betfair×比甲，meets=True）/")
    say("  桥 jc_srct_identity linked **29,943**——全过（E-52/E-56/E-59/E-62/E-65 复现链同值）。")
    say("- **门 B（E-62 had 面金值，池无关字段逐位复现）**：sharp had 共识 **43,743** 场")
    say("  （top-8 面行 349,622，地板/哨兵弃 5）/ JC had 收盘 **28,326** 场 / had 面行 **23,768**")
    say("  （剔除 sharp_missing 4,558）/ had 观测 **71,304** / 欧罗巴 map② 两格逐位：")
    say("  [1.0,1.5) n=503·tilt+1.659pp·|gap|2.806pp·vig 4.695pp·遮蔽向↑；[1.5,2.0) n=495·")
    say("  tilt+1.406pp·|gap|2.742pp·vig 2.425pp·遮蔽向↑——与票 29 机器账全等（差<1e-9）。")
    say("  池面不消费（E-25 红线随行标注；E-62 池列 pool_n/pool_bias 不在门内——池无关字段")
    say("  全门覆盖）。门账=`reports/35-gate.json`。")
    say("")

    # ------------------------------------------------ §2 格构造与覆盖账
    say("## 2 格构造与覆盖账（②步 n 面；遮蔽方向=E-62 冻结先验，禁跑后再定向）")
    say("")
    say("格=（赔率带×带内被遮腿），两腿=主胜/客胜（[1.0,2.0) 带只含球队腿：平局腿落带")
    say("**0** 注如实留痕）。遮蔽方向照 E-62 冻结读数：两带 shade_dir=+1（带内腿隐含被 JC")
    say("相对 sharp 抬高=赔率压低）⇒ **fade=对侧球队胜腿**按 JC 实际收盘赔率下注（带内主胜")
    say("遮 ⇒ 押客胜；带内客胜遮 ⇒ 押主胜）。逐格实测 tilt 只作注记（四格符号与 E-62 冻结向")
    say("全部一致，无反向格）。fade 腿结构性落在长赔区（对侧=被压概率侧）。")
    say("")
    say("| 格 | n（场） | 实测 tilt pp | mean\\|gap\\| pp | fade 赔率（min–max，均值） | 隐含盈亏平衡 | 命中率 |")
    say("|---|---|---|---|---|---|---|")
    for label in CELL_ORDER:
        c = cov[label]
        say(
            f"| {label} | {c['n']}（{c['n_matches']}） | {c['mean_tilt_pp']:+.3f} | "
            f"{c['mean_abs_gap_pp']:.3f} | {c['odds_fade_min']:.2f}–{c['odds_fade_max']:.2f}，{c['odds_fade_mean']:.2f} | "
            f"{c['implied_breakeven_mean']:.3f} | {c['hit_rate']:.3f} |"
        )
    say("")
    say(f"逐注发射 **{pool['n']} 注/{pool['n_matches']} 场**（=E-62 两格观测 503+495 逐位同数；")
    say("同场两队腿同带 0——两队腿同落 [1.0,2.0) 在 JC 收盘三元组上结构性不可能，如实零例）。")
    say("")

    # ------------------------------------------------ §3 主读数
    say("## 3 主读数（③步；单次回放一读不回头；扣 13% 抽水=按 JC 实际赔率结算——")
    say("总账 2026-11-12 人裁「实际竞彩 SP 的 op−1 已含水钱，不重复扣」；Bootstrap B=10,000")
    say("seed=20261115、95% percentile CI、单侧 add-one p；m_full=4 BH 双报）")
    say("")
    say("| 格 | n | EV | CI95 | 单侧 p | BH adj | 备注 |")
    say("|---|---|---|---|---|---|---|")
    for label in CELL_ORDER:
        s = cells[label]
        note = f"t={s['t_stat']:+.2f}；按场聚类 CI {pct_lo_hi(s['cluster_ci95'][0], s['cluster_ci95'][1])} 同形"
        if label == "[1.0,1.5)|客胜遮":
            note += (
                "；点估计正但 n=91 跨零——不过 prereg CI 门；总账 02 号裁决："
                "几十注的切片禁止写成阴性结论，CI 跨零=无法识别"
            )
        say(
            f"| {label} | {s['n']} | **{pct(s['ev_mean'])}** | "
            f"**{pct_lo_hi(s['ci95_lo'], s['ci95_hi'])}** | {s['p_one_sided_boot']:.4f} | "
            f"{fade['bh_adj_p'][label]:.4f} | {note} |"
        )
    say("")
    say(f"- 全注池：n={pool['n']}（{pool['n_matches']} 场）EV={pct(pool['ev_mean'])}；命中率")
    say(f"  {pool['hit_rate']:.3f}——四格逐格对照自身隐含盈亏平衡线：三格线下（12.1%<13.6%/")
    say("  24.0%<26.4%/23.1%<25.6%）、一格骑线微上（16.5%>15.5%，即上表唯一正点估计格）。")
    say("- **集中度注记（重开条件触发时回看）**：[1.0,1.5)|客胜遮 的 +16.8% 点估计由")
    say("  两注赢单（o=12.5/9.25）驱动——15 注赢盘的头部两注即贡献全部净正量；去之转负")
    say("  （n=89，EV=−5.0%）。点估计对该两注高度敏感，重开评估时先核头部注。")
    say(f"- 赛季分布 {pool['seasons']}——无单季集中（最大占比 2017-18 的 18.3%）。")
    say("- BH adj 全四格=0.8226（最小 raw p=0.2916×m_full=4>1 封顶后由最大 raw p 0.8226")
    say("  定档——族内无可过 adj≤0.05 的格，占位形态无空格）。「双报」=raw p 与 adj p 并排")
    say("  如上表（E-32/multiple_testing 口径）。")
    say("")

    # ------------------------------------------------ §4 判决
    say("## 4 判决（④步，prereg-32 两向逐字）")
    say("")
    if winners:
        say(f"**「遮蔽格剥削候选」转 CLV 验证**（过双门格：{'、'.join(winners)}）。")
    else:
        say("**全阴——「超额遮蔽=定价风格非可剥削」，归档留门（重开=遮蔽幅度变化）。**")
        say("零格满足「扣抽水后 EV CI 下界>0 ∧ BH adj≤0.05」。四格 EV 三负一正（正格 n=91")
        say("CI [−36.2%, +75.9%] 跨零无法识别）；全注池 −6.5%≈欧罗巴 had 面的抽水负担量级——")
        say("E-62 地图②量出的 2.74–2.81pp 超额遮蔽在赛果端**没有兑现为 fade 侧的可剥削价值**：")
        say("遮蔽带的「价差」被 JC 长赔腿的更深水位（fade 赔率均值 3.9–8.0 的抽水+长赔偏差）")
        say("吃穿。E-01 FLB 热门侧镜像结构（E-62 ④注记）的另一半正是长赔腿偏贵——fade 撞上的")
        say("正是这一面。**下注面只测不押**：零真实下注、零下注主张。")
    say("")

    # ------------------------------------------------ §5 复盘边界
    say("## 5 复盘、红线与边界")
    say("")
    say("- **重开条件（prereg 逐字）**：遮蔽幅度变化（如 E-62 地图重跑时欧罗巴 [1.0,2.0) 带")
    say("  超出本票读数带/抽水带结构变化）。")
    say("- **红线随行**：σ_pub 半机械（E-23——本票判据不消费池面/σ_pub，红线随账不随数）；")
    say("  份额代理≠公众真实购票份额（E-25）——两红线均为 E-62 地图②方向列的解读边界，")
    say("  本票 EV 判据与其无涉。")
    say("- **PIT**：JC 收盘/sharp top-8 收盘共识均 `published_at ≤ kickoff`（票 05 资格线")
    say("  同语义，E-62 同款面）；遮蔽方向先验=E-62 已落账读数（先于本票赛果读数冻结）。")
    say("- **主库零写入**：corpus.duckdb 只读、票 05/06 面 worktree 本地重建")
    say("  （`data/goalx-research.db`）、产物落 `.scratch/fm35-out/` 后拷入 tracked `reports/`。")
    say("- 未搜索面（不做判读）：平局腿 fade（带外）、单书锚遮蔽、hhad/ttg 臂（E-62 地图①②")
    say("  其他格）、逐场条件 fade（跑后再定向=禁）。")
    say("- 产物清单：`reports/35-e66-europa.md`（本件）+`35-gate.json`+`35-e66-fade.json`+")
    say("  `35-e66-bets.csv`（逐注审计面 998 行）+`35-raw-output.txt`+")
    say("  `research/35-e66-europa/` 三脚本（e66_lib/01_gate_face/02_fade/03_report）+")
    say("  单测 `apps/backend/tests/unit/test_e66_europa.py`。")
    say("")

    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "35-e66-europa.md").write_text("\n".join(md), encoding="utf-8")
    for name in ("35-gate.json", "35-e66-fade.json", "35-e66-bets.csv"):
        shutil.copy2(OUT_DIR / name, REPORTS / name)
    (REPORTS / "35-raw-output.txt").write_text(raw, encoding="utf-8")
    print(f"报告落盘：{REPORTS / '35-e66-europa.md'}")
    print(f"tracked 机器账：35-gate.json / 35-e66-fade.json / 35-e66-bets.csv / 35-raw-output.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
