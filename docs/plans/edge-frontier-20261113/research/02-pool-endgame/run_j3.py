#!/usr/bin/env python3
# 票 02（edge-frontier-20261113）：池面真终局——票 68 官方注数半边 J3 回放
# + E-23 重判门预注册读数面（限投研究票，不做策略收益推断、不构票回测）。
#
# 总账 E-43（预注册基据）：以官方 prize_tiers 1,738 期（ttt14 1,625+goals4 113）
# 为人群分布实测监督面，任一人群模型设定（含 E-39 重开条件①的显式复式结构
# 建模）能同时通过注数面+派彩面样本外检验（E-39 三面门复用）⇒ 过门进构票
# 回测（另开票再人裁）；全部设定被拒且 E-23 重判样本 ≥400 场 ⇒ 池面真终局
# 阴性关门。本脚本=该判据的读数机器。
#
# ─────────────────────────────────────────────────────────────────────────────
# 【规格冻结节——先于读数写死（票面授权：臂 B=E-39 重开条件①试探臂，自由度
# 全部在此列明；跑数前未计算过任何臂 B 读数）】
#
# 臂 A（纯执行，零新自由度）：E-39 设定族重判
#   A1 数据面：prize_tiers 全量对账（ttt14+goals4=1,738 计数入覆盖账）；
#       支付函数会计面扩到全量 1,625 期（任9 fund=0.64×rj_sale、14场二级
#       0.192×sale 逐期复算，只需官方 JSON 不需 fair；E-39 只在 357 期重建面
#       做过，J3 扩为全量核验；14场一级三口径链复算同面随行）。
#   A2 重建面重判：与 E-39 同重建（jc/mf 双锚+同匹配器+同纳入门）、同切分
#       （train≤2022 / test≥2023）对 E-39 §3 全部 8 设定 + §4 全部模型行
#       重跑——读数逐位复现 E-39（钉值表 PINNED_E39 内嵌，任何不一致=装配
#       bug，读数冻结退出）。S2a-d 四角点额外过三面门（E-39 §4 未跑过，
#       J3 扩展读数，标 [ext]）。
#   A3 S5 份额面现值计数：pool_matches→match_fixture_id→
#       latest_odds_by_selection_asof('had','sporttery', PIT) 三腿非空的
#       distinct fixture 数（E-23 重判门读数面；PIT 主口径=该期 sales_deadline
#       「真终局」，副口径=该场 kickoff「临场」；242 为旧静态钉数，J3 给当日
#       实数）。
#
# 臂 B（试探臂，E-39 重开条件①授权，2 个设定）：
#   公共基底：边际人群 q = S2mid（shift(f, +4pp, −6.75pp)）——E-39 14场双面
#       过门的最强设定（z=−0.32/−0.15），任9 面 R_rj 均匀档 1.876（z=+7.61）
#       被拒；臂 B 检验「S2mid 边际 + 显式复式结构」能否同过三面。
#   D1 复式双选混合：总体=物理票（票面口径「比例 ρ 的票」）：(1−ρ) 单选票
#       （1 注，每腿一向按 q 边际独立抽）+ ρ 双选票（2 注成对：除 ℓ* 外各腿
#       按 q 抽，ℓ* 腿持 q 的 top-2 两向，一向一注）。ℓ*=q top-1 概率最小的
#       腿（人群最难腿；14场=全局，任9=所选 9 场内）。注数 N=sale/2 ⇒ 票数
#       T=N/(1+ρ)——双选票双计注数，E[W] 乘积式按混合修正并按 1/(1+ρ) 归一
#       （realized 条件口径，与 E-39 predicted() 同条件化）：双选腿命中=
#       1[o_{ℓ*}∈top2(q_{ℓ*})]，成对全对注数=1[o∈top2]·∏_{i≠ℓ*}x_i（x_i=
#       q_i(o_i)）；W2 成对账=I·(Σ_{j≠ℓ}r_j+1)+2(1−I)（兄弟错向+1/双错向+2）。
#       ρ 网格写死 {0.05, 0.10, 0.20}；ρ̂=train 期三注数面（W1/W2/W_rj）
#       quasi deviance 联合最小（与 E-39 2D 拟合同目标），test 面判。
#   D2 选场集中：任9 选场分布 P(S) ∝ ∏_{i∈S} w_i，w_i=exp(κ·max_fair_i)
#       （fair 锚各腿最大向；κ=0 退化为均匀=E-39 已有档；注意 E-39 热门装载
#       档是线性 maxq 加权，与 exp(maxfair) 不同族，κ=1 不等于该档）。
#       E9=N9·e_9(x∘w)/e_9(w)（可因子化，E-39 e9f 同法）。14场 两面不涉
#       （继承 S2mid 基底读数）。κ 网格写死 {1,2,4}；κ̂=train 期任9 面
#       quasi deviance 最小，test 面判。
#   过门判据（与 E-39 §5 实质判据一致）：注数三面 |z|≤1.96 全过（14场 W1、
#       14场 W2、任9 W_rj）⇒ 该设定过三面门；派彩面 d1/d9 MAE/bias 随行诊断
#       （|bias|>0.3 记「派彩张力」注记，不单独 veto——E-39 被拒设定全部死在
#       注数面 z，派彩面是张力记录）。
#   方差口径：quasi-Poisson 过离散 φ̂（票 30 修订 C1 同法），任一面 φ̂ 下限 1。
#
# 【修订注记 R1——首跑发现（2026-11-13，append-only，不覆写上节）】
#   冻结的 train 选择判据「三面 φ̂ 归一 quasi deviance」在过离散数据上数学退化：
#   φ̂=Σ(W−E)²/E/(n−1) ≫1 时归一 deviance ≡ n−1/面（实测三面恒 516.000=3×172，
#   逐网格点恒等）——判据无分离力，ρ̂/κ̂ 的「拟合」实为浮点噪声下的首格。
#   同构缺陷回溯及 E-39：其 2D shift 拟合用同一归一式 ⇒ δ̂=(0,−12pp)「边界解」
#   同样是退化判据下的首格（(d_d 从 0 起扫)，E-39 判读3「shift 族退化信号」的
#   拟合依据失效（raw deviance 排序下方向巧合成立，见报告 §5 修订注记）。
#   处置：保留冻结判据的输出以存证；增报 raw（未归一）deviance 作诊断列；
#   臂 B 判词不依赖单点选择——全网格逐点判门（全拒 ⇒ 判词对选择歧义稳健）。
#
# ─────────────────────────────────────────────────────────────────────────────
# 复用声明：
#   - 纯函数与常量（devig/shift/mix_uniform/quasi_phi/elementary_9/lcs_len/
#     sim_ok/days/NICK/LG_FIX/支付常量/人群设定常量）经 importlib 从
#     docs/plans/edge-research-20261112/reports/11-constructive-upper-bound.py
#     导入（该模块已核无模块级副作用：仅常量与函数定义，DB=sys.argv 读取
#     不触发 IO）。
#   - 期次装载/resolve 闭包/匹配器验证/期次组装/滚存链顶加（该脚本 L193-396）
#     与 predicted()/evaluate()/§3 上限门（L529-743）为 main() 内嵌代码，
#     不可 import——最小拷贝至本文件，逻辑逐行保真（拷自 E-39 已验证版，
#     拷贝处以「[E-39 L…]」注记）。臂 B 的乘积式改动只在本文件内
#     （predicted_mix_*），不改 E-39 原文件（原文件 predicted() 假设注间
#     独立——基建笔记警告项）。
#   - S5 计数复用生产读模型 goalx_backend.data.pool.match_fixture_id 与
#     goalx_backend.data.fixtures.latest_odds_by_selection_asof（只读调用，
#     与投影器 P0 同读取口径）。
#
# 只读纪律（票 06/30/11 先例）：sqlite 主库走文件级快照 cp 后只读
# （WAL 库无 -shm 伴档时回退 immutable=1——快照为静态副本，immutable 语义
# 正确）；duckdb read_only；bronze ndjson 只读；全程零写任何库（唯一写出=
# 本目录旁的报告机器账 JSON）。
#
# 用法（从工作树根）：
#   cp data/goalx.db /tmp/j3-pool-snapshot.db
#   uv run python docs/plans/edge-frontier-20261113/research/02-pool-endgame/run_j3.py \
#       /tmp/j3-pool-snapshot.db --stage selftest   # 装配+小 fixture 断言，不产读数
#   uv run python .../run_j3.py /tmp/j3-pool-snapshot.db --stage run        # 全量读数
#   uv run python .../run_j3.py /tmp/j3-pool-snapshot.db --stage s5count   # 仅 S5 现值
# stdout 全部落 reports/02-j3-raw-output.txt；机器账写 reports/02-j3-machine-ledger.json。

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import gzip
import importlib.util
import itertools
import json
import math
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import numpy as np
from scipy.stats import norm

HERE = Path(__file__).resolve().parent
E39_PATH = HERE.parents[2] / "edge-research-20261112" / "reports" / "11-constructive-upper-bound.py"
LEDGER_JSON = HERE.parents[1] / "reports" / "02-j3-machine-ledger.json"
BRONZE = str(Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz")
DUCK = os.environ.get("GOALX_CORPUS", str(Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"))

# ── E-39 模块装载（无副作用已核）───────────────────────────────────────────
_spec = importlib.util.spec_from_file_location("e39_upper_bound", E39_PATH)
e39 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e39)
# 名字落地（拷贝段直接用 e39.xxx 引用，保持单一来源）
NICK, LG_FIX = e39.NICK, e39.LG_FIX
CURRENT_PRIZE_RATE = e39.CURRENT_PRIZE_RATE
TIER1_SHARE_14 = e39.TIER1_SHARE_14
TIER2_SHARE_14 = e39.TIER2_SHARE_14
CAP_PER_NOTE = e39.CAP_PER_NOTE
BREAKEVEN_L0 = e39.BREAKEVEN_L0
C14_9 = e39.C14_9
S1_POINT, S2_CORNERS, S2_MID, MIX_M = e39.S1_POINT, e39.S2_CORNERS, e39.S2_MID, e39.MIX_M
devig, shift, mix_uniform = e39.devig, e39.shift, e39.mix_uniform
quasi_phi, elementary_9 = e39.quasi_phi, e39.elementary_9
lcs_len, sim_ok, days = e39.lcs_len, e39.sim_ok, e39.days

# ── E-39 钉值表（11-raw-output.txt 逐字誊录；臂 A 复现核对基准）────────────
# tol=打印末位半格×1.2（%.4g→rel 8e-4；3dp→6e-4；2dp→6e-3；1dp→6e-2；整数→0.6）
PIN_COVER = {
    "ttt14": (1625, 0.6), "goals4": (113, 0.6), "drop_tier": (0, 0.6),
    "drop_list": (143, 0.6), "drop_unres": (1125, 0.6), "n_sample": (357, 0.6),
    "n_rj_face": (357, 0.6), "val_total": (10217, 0.6), "val_yield": (9788, 0.6),
    "val_hit": (9788, 0.6), "anchor_jc": (177, 0.6), "anchor_mf": (0, 0.6),
    "anchor_mixed": (180, 0.6), "n_measured": (4, 0.6),
    "train_n": (173, 0.6), "train_sumN": (2777522097.0, 0.6),
    "test_n": (184, 0.6), "test_sumN": (2688211441.0, 0.6),
    "year_2017": (55, 0.6), "year_2018": (36, 0.6), "year_2019": (12, 0.6),
    "year_2020": (12, 0.6), "year_2021": (17, 0.6), "year_2022": (41, 0.6),
    "year_2023": (22, 0.6), "year_2024": (42, 0.6), "year_2025": (73, 0.6),
    "year_2026": (47, 0.6),
}
PIN_PAY357 = {  # 值全以 % 为单位（除 d9 金额与计数）
    "rj_n": (357, 0.6), "rj_med": (0.0097, 6e-5), "rj_p90": (0.1517, 6e-5),
    "rj_le1": (0.992, 6e-4), "rj_cap": (0, 0.6),
    "d9_med": (3917, 0.6), "t2_n": (356, 0.6), "t2_med": (0.0045, 6e-5),
    "t2_p90": (0.0842, 6e-5), "t2_le1": (0.997, 6e-4),
    "t1a_n": (99, 0.6), "t1a_med": (0.0001, 6e-5), "t1a_le1": (0.980, 6e-4),
    "t1b_n": (99, 0.6), "t1b_med": (0.0002, 6e-5), "t1b_le1": (0.889, 6e-4),
    "t1c_n": (21, 0.6), "t1c_med": (0.0001, 6e-5), "t1c_max": (0.0075, 6e-5),
    "t1c_le1": (1.000, 6e-4), "obs_cap": (41, 0.6), "w1_zero": (45, 0.6),
}
PIN_T0 = {  # §3 T0（%.4g → rel 8e-4）
    "t0_14_med": (279.7, 0.24), "t0_14_p90": (1020.0, 0.82), "t0_14_max": (2914.0, 2.3),
    "t0_14_pos": (357, 0.6), "t0_9_med": (25020.0, 20.0), "t0_9_p90": (61420.0, 49.0),
    "t0_9_max": (179100.0, 143.0), "t0_9_pos": (357, 0.6),
}
# §3 八设定：max∏14 中位 / 腿几何均值中位 / EV_ub14 中位 / max∏9 中位 /
# EV_ub9 中位 / ev9_unif 中位 / ev9_fav 中位（全 %.4g）
PIN_GATE = {
    "S0 镜面(q=fair)": (1.0, 1.000, -0.552, 1.0, -0.36, 0.9566, 0.6491),
    "S1 投票外推(+6.7pp,+4.9pp)": (6.537, 1.144, 1.99, 3.878, 1.482, 3.75, 2.942),
    "S2a 可行域角点(0,-5.5pp)": (221.8, 1.471, 121.8, 85.32, 53.61, -0.2002, -0.3129),
    "S2b 可行域角点(8,-5.5pp)": (2.601e7, 3.386, 1.196e7, 1.523e6, 9.745e5, -0.1339, -0.2511),
    "S2c 可行域角点(0,-8pp)": (7065.0, 1.883, 3576.0, 1494.0, 955.4, -0.4478, -0.5241),
    "S2d 可行域角点(8,-8pp)": (1.308e9, 4.479, 6.367e8, 3.363e7, 2.152e7, -0.3703, -0.4491),
    "S2mid 可行域中点(4,-6.75pp)": (4.476e5, 2.533, 2.127e5, 4.636e4, 2.967e4, -0.3145, -0.408),
    "S3 复式混合(m=0.2 @S2mid)": (93.47, 1.383, 42.41, 24.62, 14.76, 0.5527, 0.3518),
}
PIN_SUM = {  # §5 汇总（14腿>0, 任9>0, 任9精确>0）
    "S0 镜面(q=fair)": (4, 0, 357), "S1 投票外推(+6.7pp,+4.9pp)": (357, 357, 357),
    "S2a 可行域角点(0,-5.5pp)": (357, 357, 59), "S2b 可行域角点(8,-5.5pp)": (357, 357, 105),
    "S2c 可行域角点(0,-8pp)": (357, 357, 3), "S2d 可行域角点(8,-8pp)": (357, 357, 29),
    "S2mid 可行域中点(4,-6.75pp)": (357, 357, 28), "S3 复式混合(m=0.2 @S2mid)": (357, 357, 328),
}
# §4 各行：R1,z1,R2,z2,R9,z9,R9f,z9f,d1mae,d1bias,d9mae,d9bias
PIN_EVAL = {
    "M-fair train参照": (1.811, 6.71, 1.774, 8.35, 3.271, 9.65, 2.703, 9.73, 0.570, -0.053, 0.776, 0.242),
    "M-fair test": (1.630, 2.36, 1.679, 3.86, 2.890, 8.26, 2.474, 7.86, 0.555, -0.029, 0.766, 0.216),
    "M-behav投票 test": (2.589, 6.07, 2.526, 7.57, 3.832, 9.23, 3.291, 9.11, 0.693, 0.118, 0.900, 0.337),
    "M-L(fair×L̂1) test": (0.900, -0.69, 0.927, -0.78, 1.596, 5.45, 1.366, 4.14, 0.819, -0.600, 0.794, -0.378),
    "M-shift2D test": (0.685, -3.18, 0.696, -4.47, 1.428, 4.99, 1.251, 3.63, 0.682, 0.101, 0.582, 0.030),
    "M-shift2D+L test": (0.378, -8.85, 0.384, -10.67, 0.788, -4.53, 0.691, -7.15, 0.837, -0.375, 0.735, -0.564),
    "S2mid test": (0.970, -0.32, 0.990, -0.15, 1.876, 7.61, 1.628, 6.92, 0.660, 0.040, 0.623, 0.064),
    "S3-mix test": (1.774, 4.45, 1.769, 6.13, 2.906, 8.89, 2.615, 8.83, 0.667, 0.036, 0.777, 0.211),
}
PIN_FIT = {"L_hat1": (1.811, 6e-4), "L_hat9": (3.271, 6e-4),
           "d_hat_d": (0.0, 6e-4), "d_hat_f": (-0.120, 6e-4)}
RTOL_G4 = 8e-4  # %.4g 打印末位半格×1.2（相对）
ATOL_R3, ATOL_Z2, ATOL_D3 = 6e-4, 6e-3, 6e-3  # 3dp/2dp/3dp 绝对

CHECKS: list[tuple[str, float, float, float, str]] = []  # (label, got, exp, tol, unit)


def chk(label: str, got: float, exp: float, tol: float, unit: str = "") -> None:
    CHECKS.append((label, float(got), float(exp), tol, unit))
    ok = abs(float(got) - float(exp)) <= tol
    print("  复现[%s] %-34s got %-14.6g exp %-14.6g %s"
          % ("PASS" if ok else "FAIL", label, float(got), float(exp), unit))
    if not ok:
        global _REPRO_FAILED
        _REPRO_FAILED = True


_REPRO_FAILED = False

# ── 臂 B 常量（规格冻结）───────────────────────────────────────────────────
RHO_GRID = (0.05, 0.10, 0.20)      # D1 双选注占比网格
KAPPA_GRID = (1.0, 2.0, 4.0)       # D2 选场集中 κ 网格
SUBSET9 = np.array(list(itertools.combinations(range(14), 9)), dtype=np.int64)
SETTINGS = [  # [E-39 L550-559] 八设定逐字
    ("S0 镜面(q=fair)", ("mirror", None)),
    ("S1 投票外推(+6.7pp,+4.9pp)", ("shift", S1_POINT)),
    ("S2a 可行域角点(0,-5.5pp)", ("shift", S2_CORNERS[0])),
    ("S2b 可行域角点(8,-5.5pp)", ("shift", S2_CORNERS[1])),
    ("S2c 可行域角点(0,-8pp)", ("shift", S2_CORNERS[2])),
    ("S2d 可行域角点(8,-8pp)", ("shift", S2_CORNERS[3])),
    ("S2mid 可行域中点(4,-6.75pp)", ("shift", S2_MID)),
    ("S3 复式混合(m=0.2 @S2mid)", ("mix", S2_MID)),
]


def crowd_shares(f, spec):  # [E-39 L561-568]
    kind, point = spec
    if kind == "mirror":
        return f
    q = shift(f, point[0], point[1])
    if kind == "mix":
        q = mix_uniform(q)
    return q


# ═══════════════════════ 数据装载（拷自 E-39 L193-296，逐行保真）════════════


def load_anchors():
    jc: dict[str, dict] = {}
    by_day_jc: dict[str, list[dict]] = defaultdict(list)
    with gzip.open(BRONZE, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            p = r["payload"]
            oh = p.get("oddsHistory") or {}
            hl = oh.get("hadList") or []
            if not hl:
                continue
            c = hl[-1]
            try:
                odds = (float(c["h"]), float(c["d"]), float(c["a"]))
            except (KeyError, ValueError, TypeError):
                continue
            j = {
                "home": (oh.get("homeTeamAllName") or "").replace(" ", ""),
                "away": (oh.get("awayTeamAllName") or "").replace(" ", ""),
                "date": (c.get("updateDate") or "")[:10],
                "score": p.get("sectionsNo999"),
                "odds": odds,
                "cancel": bool(p.get("isCancel")),
            }
            jc[str(r["sid"])] = j
            by_day_jc[j["date"]].append(j)

    dcon = duckdb.connect(DUCK, read_only=True)
    mf_rows = dcon.sql(
        """select league, home, away, cast(kickoff as date), home_goals, away_goals,
                  coalesce(avgc_home, psc_home) h, coalesce(avgc_draw, psc_draw) d,
                  coalesce(avgc_away, psc_away) a
           from match_features
           where admin_excluded = 0 and home_goals is not null"""
    ).fetchall()
    dcon.close()
    by_day_mf: dict[str, list[tuple]] = defaultdict(list)
    for lg, h, a, d, hg, ag, oh_, od_, oa_ in mf_rows:
        if oh_ is None or oh_ <= 1 or od_ is None or od_ <= 1 or oa_ is None or oa_ <= 1:
            continue
        by_day_mf[d.isoformat()].append(
            (h.replace(" ", ""), a.replace(" ", ""), (float(oh_), float(od_), float(oa_)),
             int(hg), int(ag), LG_FIX.get(lg, lg))
        )
    return jc, by_day_jc, by_day_mf


def open_ro(db_path: str) -> sqlite3.Connection:
    """快照只读打开：WAL 库无 -shm 伴档时 mode=ro 会被拒（不能建 shm），
    回退 immutable=1（静态副本语义正确；主库本体从不以此路径打开）。"""
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.execute("select 1 from sqlite_master limit 1").fetchone()
    except sqlite3.OperationalError:
        con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        con.execute("select 1 from sqlite_master limit 1").fetchone()
    con.row_factory = sqlite3.Row  # [E-39 L239]
    return con


def make_resolver(jc, by_day_jc, by_day_mf, byp):
    def resolve(smi, lg, home, away, d0):  # [E-39 L265-296]
        if smi and smi in jc:
            j = jc[smi]
            f = devig(*j["odds"])
            if f is None:
                return None
            if j["cancel"] or not j["score"] or ":" not in str(j["score"]):
                return ("jc-sid", f, None)
            hg, ag = str(j["score"]).split(":")
            return ("jc-sid", f, 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2))
        h2, a2 = NICK.get(home, home), NICK.get(away, away)
        cs = [j for dd in days(d0) for j in by_day_jc.get(dd, [])
              if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
        if len(cs) == 1:
            j = cs[0]
            f = devig(*j["odds"])
            if f is None:
                return None
            if j["cancel"] or not j["score"] or ":" not in str(j["score"]):
                return ("jc-name", f, None)
            hg, ag = str(j["score"]).split(":")
            return ("jc-name", f, 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2))
        lg2 = LG_FIX.get(lg, lg)
        ms = [m for dd in days(d0) for m in by_day_mf.get(dd, [])
              if sim_ok(h2, m[0]) and sim_ok(a2, m[1]) and m[5] == lg2]
        if len(ms) == 1:
            m = ms[0]
            f = devig(*m[2])
            if f is None:
                return None
            return ("mf", f, 0 if m[3] > m[4] else (1 if m[3] == m[4] else 2))
        return None

    return resolve


def assemble(con, jc, by_day_jc, by_day_mf):
    periods = con.execute(  # [E-39 L240-245]
        """select p.id, p.period_no, s.prize_tiers, s.rollover_in
           from pool_periods p join pool_states s on s.pool_period_id = p.id
           where p.market_code = 'ttt14' and s.prize_tiers is not null
           order by cast(p.period_no as integer)"""
    ).fetchall()
    mrows = con.execute(  # [E-39 L246-249]
        "select pool_period_id, source_match_id, league, home_team, away_team, kickoff_utc "
        "from pool_matches"
    ).fetchall()
    n_goals4 = con.execute(  # [E-39 L250-253]
        """select count(*) from pool_periods p join pool_states s on s.pool_period_id = p.id
           where p.market_code = 'goals4' and s.prize_tiers is not null"""
    ).fetchone()[0]
    n_measured = con.execute(  # [E-39 L254-256]
        "select count(distinct pool_period_id) from public_shares"
    ).fetchone()[0]
    byp: dict[int, list[tuple]] = defaultdict(list)
    for pid, smi, lg, h, a, ko in mrows:
        byp[pid].append(
            (str(smi) if smi else None, lg, (h or "").replace(" ", ""),
             (a or "").replace(" ", ""), (ko or "")[:10])
        )
    resolve = make_resolver(jc, by_day_jc, by_day_mf, byp)
    # 匹配器验证行 [E-39 L298-310]
    val_total = val_yield = val_hit = 0
    for pid, rows in byp.items():
        for smi, lg, h, a, d in rows:
            if not (smi and smi in jc):
                continue
            val_total += 1
            h2, a2 = NICK.get(h, h), NICK.get(a, a)
            cs = [j for dd in days(d) for j in by_day_jc.get(dd, [])
                  if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
            if len(cs) == 1:
                val_yield += 1
                val_hit += 1 if cs[0] is jc[smi] else 0
    # 期次组装 [E-39 L312-382]
    sample: list[dict] = []
    drop_list = drop_unres = drop_tier = 0
    for r in periods:
        state = json.loads(r["prize_tiers"])
        sfc = state.get("sfc") or {}
        sale = sfc.get("total_sale")
        if not sale or sale <= 0:
            drop_tier += 1
            continue
        tiers = sfc.get("tiers") or []
        seen = set()
        dedup: list[dict] = []
        for t in tiers:
            key = (t.get("level"), t.get("stake_count"), t.get("stake_amount"), t.get("prize_amount"))
            if key in seen:
                continue
            seen.add(key)
            dedup.append(t)
        w1 = w2 = prize1 = prize2 = 0.0
        rj_w = rj_prize = 0.0
        for t in dedup:
            lvl = str(t.get("level") or "")
            if "派奖" in lvl:
                continue
            cnt = float(t.get("stake_count") or 0.0)
            amt = float(t.get("prize_amount") or 0.0)
            if "任" in lvl or "9" in lvl:
                rj_w, rj_prize = cnt, amt
            elif "一" in lvl:
                w1, prize1 = cnt, amt
            elif "二" in lvl:
                w2, prize2 = cnt, amt
        rjf = state.get("rj") or {}
        if not rj_prize and rjf.get("tiers"):
            t9 = rjf["tiers"][-1]
            rj_w = float(t9.get("stake_count") or 0.0)
            rj_prize = float(t9.get("prize_amount") or 0.0)
        rj_sale = (rjf.get("total_sale") or (state.get("rj_amounts") or {}).get("total_sale") or 0.0)
        ms = byp.get(r["id"], [])
        if len(ms) != 14:
            drop_list += 1
            continue
        legs, srcs = [], []
        bad = False
        for smi, lg, h, a, d in ms:
            res = resolve(smi, lg, h, a, d)
            if res is None:
                bad = True
                break
            src, f, o = res
            if o is None:
                bad = True
                break
            legs.append((f, o))
            srcs.append(src)
        if bad:
            drop_unres += 1
            continue
        n_jc = sum(1 for s in srcs if s.startswith("jc"))
        sample.append(
            {
                "no": r["period_no"],
                "sale": sale, "pool_after": float(r["rollover_in"] or 0.0),
                "w1": w1, "w2": w2, "prize1": prize1, "prize2": prize2,
                "rj_w": rj_w, "rj_prize": rj_prize, "rj_sale": float(rj_sale),
                "legs": legs, "draws": sum(1 for _, o in legs if o == 1),
                "anchor": "jc" if n_jc == 14 else ("mf" if n_jc == 0 else "mixed"),
                "year": int("20" + r["period_no"][:2]),
            }
        )
    # 滚存链顶加 [E-39 L383-396]
    for i, p in enumerate(sample):
        prev_ok = i > 0 and int(sample[i - 1]["no"]) + 1 == int(p["no"])
        if prev_ok:
            prev = sample[i - 1]
            overflow = (max(0.0, TIER1_SHARE_14 * CURRENT_PRIZE_RATE * prev["sale"] - prev["prize1"])
                        if prev["w1"] > 0 else 0.0)
            p["rollover_in"] = prev["pool_after"] + overflow
        else:
            p["rollover_in"] = 0.0
        p["chain_ok"] = prev_ok
    meta = {
        "n_ttt14": len(periods), "n_goals4": n_goals4, "n_measured": n_measured,
        "drop_tier": drop_tier, "drop_list": drop_list, "drop_unres": drop_unres,
        "val_total": val_total, "val_yield": val_yield, "val_hit": val_hit,
    }
    return sample, meta


# ═══════════════════════ E-39 §3/§4 机器（拷自 L529-743，逐行保真）══════════


def gate_upper(sample):
    """[E-39 L529-621] T0 + 八设定上限门；返回 (t0_14, t0_9, gate_rows)。"""
    t0_14, t0_9 = [], []
    for p in sample:
        fund14 = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
        pmaxes = sorted((max(f) for f, _ in p["legs"]), reverse=True)
        t0_14.append(float(np.prod(pmaxes)) * min(fund14, CAP_PER_NOTE) / 2.0 - 1.0)
        t0_9.append(float(np.prod(pmaxes[:9])) * min(CURRENT_PRIZE_RATE * p["rj_sale"], CAP_PER_NOTE) / 2.0 - 1.0)
    t0_14, t0_9 = np.array(t0_14), np.array(t0_9)
    print("  [T0 封顶感知无假设上界]（E[payout]≤P_hit×min(基金,500 万)，份额模型无关）")
    print("    14腿：EV_ub 中位 %+.4g p90 %+.4g 最大 %+.4g | >0 %d 期（打平即关门判据）"
          % (np.median(t0_14), np.percentile(t0_14, 90), t0_14.max(), int((t0_14 > 0).sum())))
    print("    任9 ：EV_ub 中位 %+.4g p90 %+.4g 最大 %+.4g | >0 %d 期"
          % (np.median(t0_9), np.percentile(t0_9, 90), t0_9.max(), int((t0_9 > 0).sum())))
    gate_rows = []
    for name, spec in SETTINGS:
        ratios14, ratios9, evs9, evs14 = [], [], [], []
        gm_leg = []
        ev9_unif, ev9_fav = [], []
        for p in sample:
            fund14 = (TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]) / p["sale"]
            legmax, mypick_x, mypick_p = [], [], []
            for f, _o in p["legs"]:
                q = crowd_shares(f, spec)
                r = [f[k] / q[k] if q[k] > 0 else float("inf") for k in range(3)]
                legmax.append(max(r))
                o_star = int(np.argmax(f))
                mypick_x.append(q[o_star])
                mypick_p.append(f[o_star])
            r14 = float(np.prod(legmax))
            r9 = float(np.prod(sorted(legmax, reverse=True)[:9]))
            ratios14.append(r14)
            ratios9.append(r9)
            evs14.append(fund14 * r14 - 1.0)
            evs9.append(CURRENT_PRIZE_RATE * r9 - 1.0)
            gm_leg.append(float(np.exp(np.mean(np.log(legmax)))))
            order = sorted(range(14), key=lambda i: -mypick_p[i])[:9]
            prod_p = float(np.prod([mypick_p[i] for i in order]))
            prand_unif = elementary_9(mypick_x) / C14_9
            maxf = [max(f) for f, _ in p["legs"]]
            prand_fav = (elementary_9([x * m for x, m in zip(mypick_x, maxf)])
                         / elementary_9(maxf))
            ev9_unif.append(CURRENT_PRIZE_RATE * prod_p / prand_unif - 1.0)
            ev9_fav.append(CURRENT_PRIZE_RATE * prod_p / prand_fav - 1.0)
        ratios14, ratios9 = np.array(ratios14), np.array(ratios9)
        evs9, evs14 = np.array(evs9), np.array(evs14)
        gate_rows.append((name, ratios14, ratios9, evs14, evs9, np.array(ev9_unif),
                          np.array(ev9_fav), float(np.median(gm_leg))))
        print("  [%s]" % name)
        print("    14腿：max∏ 中位 %.4g p90 %.4g 最大 %.4g（腿几何均值中位 %.3f）| "
              "EV_ub=fund14×max∏−1 中位 %+.4g 最大 %+.4g | 过固定线(>%.4f) %d 期 | 过fund线(EV>0) %d 期"
              % (np.median(ratios14), np.percentile(ratios14, 90), ratios14.max(),
                 float(np.median(gm_leg)),
                 np.median(evs14), evs14.max(), BREAKEVEN_L0,
                 int((ratios14 > BREAKEVEN_L0).sum()), int((evs14 > 0).sum())))
        print("    任9 ：max∏ 中位 %.4g p90 %.4g 最大 %.4g | EV_ub=0.64×max∏−1 中位 %+.4g "
              "最大 %+.4g | 过固定线 %d 期 | 过fund线(1/0.64) %d 期"
              % (np.median(ratios9), np.percentile(ratios9, 90), ratios9.max(),
                 np.median(evs9), evs9.max(), int((ratios9 > BREAKEVEN_L0).sum()),
                 int((ratios9 > 1 / CURRENT_PRIZE_RATE).sum())))
        print("    任9 精确结构 EV（max-P 票；选场分布两档假设）：均匀选场中位 %+.4g p90 %+.4g | "
              "热门装载选场中位 %+.4g——选场分布=未识别维，两档只括弧不判定（[4) 任9 面]检验均匀档）"
              % (np.median(ev9_unif), np.percentile(ev9_unif, 90), np.median(ev9_fav)))
    return t0_14, t0_9, gate_rows


def predicted(periods_, qfun, lift=1.0):  # [E-39 L632-654] 逐行保真
    e1s, e2s, e9s, e9fs = [], [], [], []
    for p in periods_:
        prod1 = 1.0
        sumrel = 0.0
        xs, maxfs = [], []
        for f, o in p["legs"]:
            q = qfun(f)
            qo = q[o]
            prod1 *= qo
            sumrel += (1 - qo) / qo
            xs.append(qo)
            maxfs.append(max(q))
        n = p["sale"] / 2.0
        e1s.append(lift * n * prod1)
        e2s.append(lift * n * prod1 * sumrel)
        n9 = p["rj_sale"] / 2.0
        e9s.append(lift * n9 * elementary_9(xs) / C14_9)
        e9fs.append(lift * n9 * elementary_9([x * m for x, m in zip(xs, maxfs)])
                    / elementary_9(maxfs))
    return np.array(e1s), np.array(e2s), np.array(e9s), np.array(e9fs)


def evaluate(tag, periods_, qfun, lift=1.0, pin=None, quiet=False):  # [E-39 L656-696]
    e1, e2, e9, e9f = predicted(periods_, qfun, lift)
    w1 = np.array([p["w1"] for p in periods_], dtype=float)
    w2 = np.array([p["w2"] for p in periods_], dtype=float)
    w9 = np.array([p["rj_w"] for p in periods_], dtype=float)
    r1 = w1.sum() / e1.sum()
    r2 = w2.sum() / e2.sum()
    r9 = w9.sum() / e9.sum() if e9.sum() > 0 else float("nan")
    r9f = w9.sum() / e9f.sum() if e9f.sum() > 0 else float("nan")
    phi1 = max(quasi_phi(w1, e1), 1.0)
    phi2 = max(quasi_phi(w2, e2), 1.0)
    phi9 = max(quasi_phi(w9, e9), 1.0)
    z1 = (w1.sum() - e1.sum()) / math.sqrt(phi1 * e1.sum())
    z2 = (w2.sum() - e2.sum()) / math.sqrt(phi2 * e2.sum())
    z9 = (w9.sum() - e9.sum()) / math.sqrt(phi9 * e9.sum())
    z9f = (w9.sum() - e9f.sum()) / math.sqrt(max(quasi_phi(w9, e9f), 1.0) * e9f.sum())
    lmae1, bias1, lmae9, bias9 = [], [], [], []
    for p, e1p, e9p in zip(periods_, e1, e9):
        if p["w1"] > 0 and e1p > 0:
            fund1_pred = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
            d_pred = min(fund1_pred / e1p, CAP_PER_NOTE)
            d_act = p["prize1"] / p["w1"]
            lr = math.log(max(d_pred, 1.0)) - math.log(max(d_act, 1.0))
            lmae1.append(abs(lr))
            bias1.append(lr)
        if p["rj_w"] > 0 and e9p > 0:
            fund9_pred = CURRENT_PRIZE_RATE * p["rj_sale"]
            d_pred9 = min(fund9_pred / e9p, CAP_PER_NOTE)
            d_act9 = p["rj_prize"] / p["rj_w"]
            lr9 = math.log(max(d_pred9, 1.0)) - math.log(max(d_act9, 1.0))
            lmae9.append(abs(lr9))
            bias9.append(lr9)
    if not quiet:
        print("  [%-16s] 14场 R1=%.3f(z=%+.2f,φ₁=%.0f) R2=%.3f(z=%+.2f,φ₂=%.0f) | "
              "任9 Rrj均匀=%.3f(z=%+.2f) 热门装载=%.3f(z=%+.2f,φ₉=%.0f) | "
              "d1 MAE/bias=%.3f/%+.3f(n=%d) d9 MAE/bias=%.3f/%+.3f(n=%d)"
              % (tag, r1, z1, phi1, r2, z2, phi2, r9, z9, r9f, z9f, phi9,
                 float(np.mean(lmae1)) if lmae1 else float("nan"),
                 float(np.mean(bias1)) if bias1 else float("nan"), len(lmae1),
                 float(np.mean(lmae9)) if lmae9 else float("nan"),
                 float(np.mean(bias9)) if bias9 else float("nan"), len(lmae9)))
    if pin is not None:
        vals = (r1, z1, r2, z2, r9, z9, r9f, z9f,
                float(np.mean(lmae1)) if lmae1 else float("nan"),
                float(np.mean(bias1)) if bias1 else float("nan"),
                float(np.mean(lmae9)) if lmae9 else float("nan"),
                float(np.mean(bias9)) if bias9 else float("nan"))
        labels = ("R1", "z1", "R2", "z2", "R9", "z9", "R9f", "z9f", "d1mae", "d1bias", "d9mae", "d9bias")
        for lab, got, exp in zip(labels, vals, pin):
            tol = ATOL_Z2 if lab.startswith("z") else ATOL_R3
            chk("%s·%s" % (tag, lab), got, exp, tol)
    return r1, r2, r9


# ═══════════════════════ 臂 B 机器（J3 新增；改动只在本文件）════════════════


def _leg_arrays(p, qfun):
    """(x, top1, top2mask, o)：x_i=q_i(o_i) realized 口径；top2=q 的 top-2 向。"""
    qs = [qfun(f) for f, _ in p["legs"]]
    os_ = [o for _, o in p["legs"]]
    x = np.array([q[o] for q, o in zip(qs, os_)])
    top1 = np.array([max(q) for q in qs])
    top2mask = np.zeros((len(qs), 3), dtype=bool)
    for i, q in enumerate(qs):
        for k in np.argsort(q)[-2:]:
            top2mask[i, k] = True
    return x, top1, top2mask, np.array(os_)


def d1_probs(p, qfun, rho):
    """D1 双选混合的 realized 条件期望（乘注数 N 前的每注期望）。

    票面口径：ρ=双选票占比（双选票=2 注）⇒ 注数归一 1/(1+ρ)。
    14场：E1=[(1−ρ)·X14+ρ·I·X14/x_{ℓ*}]/(1+ρ)；
         E2=[(1−ρ)·X14·R+ρ·(X14/x_{ℓ*})·(I·(R−r_{ℓ*}+1)+2(1−I))]/(1+ρ)
    （ℓ*=q top-1 最小腿；I=1[o_{ℓ*}∈top2]；成对注兄弟错向+1/双错向+2 计 W2）。
    任9（均匀选场）：E9=[(1−ρ)·e9(x)+ρ·Σ_S I_S∏_{S\\ℓ*(S)}x]/C(14,9)/(1+ρ)。
    """
    x, top1, top2mask, os_ = _leg_arrays(p, qfun)
    n = len(x)
    x14 = float(np.prod(x))
    sumrel = float(sum((1.0 - xi) / xi for xi in x))
    lstar = int(np.argmin(top1))
    hold_star = bool(top2mask[lstar, os_[lstar]])
    base = x14 / x[lstar]
    r_l = (1.0 - x[lstar]) / x[lstar]
    i_star = 1.0 if hold_star else 0.0
    e1 = ((1.0 - rho) * x14 + rho * i_star * base) / (1.0 + rho)
    e2 = ((1.0 - rho) * x14 * sumrel
          + rho * base * (i_star * (sumrel - r_l + 1.0) + 2.0 * (1.0 - i_star))) / (1.0 + rho)
    if n == 14:
        xsub = x[SUBSET9]                       # (2002, 9)
        tsub = top1[SUBSET9]
        lsub = tsub.argmin(axis=1)
        rows = np.arange(SUBSET9.shape[0])
        leg_at = SUBSET9[rows, lsub]
        hold = top2mask[leg_at, os_[leg_at]]
        prod9 = xsub.prod(axis=1)
        double_term = hold * prod9 / xsub[rows, lsub]
        e9 = ((1.0 - rho) * prod9.sum() + rho * double_term.sum()) / C14_9 / (1.0 + rho)
    else:  # selftest 玩具面（腿数≠14 时退化为逐子集枚举）
        e9 = 0.0
        for s in itertools.combinations(range(n), min(9, n)):
            prod = float(np.prod([x[i] for i in s]))
            ls = min(s, key=lambda i: top1[i])
            dbl = (float(np.prod([x[i] for i in s if i != ls]))
                   * (1.0 if top2mask[ls, os_[ls]] else 0.0))
            e9 += (1.0 - rho) * prod + rho * dbl
        e9 = e9 / math.comb(n, min(9, n)) / (1.0 + rho)
    return e1, e2, e9


def d2_prob(p, qfun, kappa):
    """D2 选场集中：E9（乘注数前）=e_9(x∘w)/e_9(w)，w=exp(κ·max_fair)。"""
    xs, ws = [], []
    for f, o in p["legs"]:
        q = qfun(f)
        xs.append(q[o])
        ws.append(math.exp(kappa * max(f)))
    return elementary_9([a * b for a, b in zip(xs, ws)]) / elementary_9(ws)


def predicted_mix(periods_, qfun, rho=None, kappa=None):
    """臂 B 的 E 向量（realized 条件）。rho=D1（三面全混合）；kappa=D2（仅任9）。"""
    e1s, e2s, e9s = [], [], []
    for p in periods_:
        n = p["sale"] / 2.0
        n9 = p["rj_sale"] / 2.0
        if rho is not None:
            e1, e2, e9 = d1_probs(p, qfun, rho)
            e1s.append(n * e1)
            e2s.append(n * e2)
            e9s.append(n9 * e9)
        else:  # D2：14场 面=基底独立乘积式（S2mid）
            prod1 = 1.0
            sumrel = 0.0
            for f, o in p["legs"]:
                qo = qfun(f)[o]
                prod1 *= qo
                sumrel += (1 - qo) / qo
            e1s.append(n * prod1)
            e2s.append(n * prod1 * sumrel)
            e9s.append(n9 * d2_prob(p, qfun, kappa))
    return np.array(e1s), np.array(e2s), np.array(e9s)


def evaluate_mix(tag, periods_, e1, e2, e9):
    """臂 B 三面门读数（同 z/φ̂ 口径；d1/d9 同 E-39 公式）。"""
    w1 = np.array([p["w1"] for p in periods_], dtype=float)
    w2 = np.array([p["w2"] for p in periods_], dtype=float)
    w9 = np.array([p["rj_w"] for p in periods_], dtype=float)
    r1 = w1.sum() / e1.sum()
    r2 = w2.sum() / e2.sum()
    r9 = w9.sum() / e9.sum()
    phi1 = max(quasi_phi(w1, e1), 1.0)
    phi2 = max(quasi_phi(w2, e2), 1.0)
    phi9 = max(quasi_phi(w9, e9), 1.0)
    z1 = (w1.sum() - e1.sum()) / math.sqrt(phi1 * e1.sum())
    z2 = (w2.sum() - e2.sum()) / math.sqrt(phi2 * e2.sum())
    z9 = (w9.sum() - e9.sum()) / math.sqrt(phi9 * e9.sum())
    lmae1, bias1, lmae9, bias9 = [], [], [], []
    for p, e1p, e9p in zip(periods_, e1, e9):
        if p["w1"] > 0 and e1p > 0:
            fund1_pred = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
            d_pred = min(fund1_pred / e1p, CAP_PER_NOTE)
            d_act = p["prize1"] / p["w1"]
            lr = math.log(max(d_pred, 1.0)) - math.log(max(d_act, 1.0))
            lmae1.append(abs(lr))
            bias1.append(lr)
        if p["rj_w"] > 0 and e9p > 0:
            fund9_pred = CURRENT_PRIZE_RATE * p["rj_sale"]
            d_pred9 = min(fund9_pred / e9p, CAP_PER_NOTE)
            d_act9 = p["rj_prize"] / p["rj_w"]
            lr9 = math.log(max(d_pred9, 1.0)) - math.log(max(d_act9, 1.0))
            lmae9.append(abs(lr9))
            bias9.append(lr9)
    # quasi 95%CI：R ± 1.96·√(φ̂·ΣE)/ΣE（可加型；判据=注数三面 |z|≤1.96）
    ci1 = 1.96 * math.sqrt(phi1 * e1.sum()) / e1.sum()
    ci2 = 1.96 * math.sqrt(phi2 * e2.sum()) / e2.sum()
    ci9 = 1.96 * math.sqrt(phi9 * e9.sum()) / e9.sum()
    print("  [%-14s] 14场 R1=%.3f CI[%.3f,%.3f](z=%+.2f,φ₁=%.0f) R2=%.3f CI[%.3f,%.3f](z=%+.2f,φ₂=%.0f) | "
          "任9 R9=%.3f CI[%.3f,%.3f](z=%+.2f,φ₉=%.0f) | "
          "d1 MAE/bias=%.3f/%+.3f(n=%d) d9 MAE/bias=%.3f/%+.3f(n=%d)"
          % (tag, r1, r1 - ci1, r1 + ci1, z1, phi1, r2, r2 - ci2, r2 + ci2, z2, phi2,
             r9, r9 - ci9, r9 + ci9, z9, phi9,
             float(np.mean(lmae1)) if lmae1 else float("nan"),
             float(np.mean(bias1)) if bias1 else float("nan"), len(lmae1),
             float(np.mean(lmae9)) if lmae9 else float("nan"),
             float(np.mean(bias9)) if bias9 else float("nan"), len(lmae9)))
    passed = abs(z1) <= 1.96 and abs(z2) <= 1.96 and abs(z9) <= 1.96
    pay_tension = ((abs(float(np.mean(bias1))) > 0.3 if bias1 else False)
                   or (abs(float(np.mean(bias9))) > 0.3 if bias9 else False))
    print("    → 三面门（|z|≤1.96 三面全过）：%s%s"
          % ("过" if passed else "拒",
             "（派彩张力：|bias|>0.3）" if pay_tension else ""))
    return {
        "R1": float(r1), "z1": float(z1), "R2": float(r2), "z2": float(z2),
        "R9": float(r9), "z9": float(z9), "phi1": float(phi1), "phi2": float(phi2),
        "phi9": float(phi9),
        "ci1": [float(r1 - ci1), float(r1 + ci1)], "ci2": [float(r2 - ci2), float(r2 + ci2)],
        "ci9": [float(r9 - ci9), float(r9 + ci9)],
        "d1_mae": float(np.mean(lmae1)) if lmae1 else None,
        "d1_bias": float(np.mean(bias1)) if bias1 else None,
        "d9_mae": float(np.mean(lmae9)) if lmae9 else None,
        "d9_bias": float(np.mean(bias9)) if bias9 else None,
        "pass_three_face": bool(passed), "payment_tension": bool(pay_tension),
    }


def quasi_dev3(periods_, e1, e2, e9):
    """三注数面 quasi deviance 联合：返回（φ̂ 归一，raw 未归一）。

    归一式在 φ̂≫1 时 ≡ 3(n−1) 恒定（修订注记 R1：判据退化，只作存证）；
    raw 式为诊断列（有分离力）。
    """
    w1 = np.array([p["w1"] for p in periods_], float)
    w2 = np.array([p["w2"] for p in periods_], float)
    w9 = np.array([p["rj_w"] for p in periods_], float)
    dev = raw = 0.0
    for w, e in ((w1, e1), (w2, e2), (w9, e9)):
        phi = max(quasi_phi(w, e), 1.0)
        s = ((w - e) ** 2 / np.maximum(e, 1e-9)).sum()
        dev += s / phi
        raw += s
    return float(dev), float(raw)


# ═══════════════════════ 全量支付会计（臂 A1：JSON-only，1,625 期）══════════


def payment_full(con):
    rows = con.execute(
        """select p.period_no, s.prize_tiers, s.rollover_in
           from pool_periods p join pool_states s on s.pool_period_id = p.id
           where p.market_code = 'ttt14' and s.prize_tiers is not null
           order by cast(p.period_no as integer)"""
    ).fetchall()
    recs = []
    drop_tier = 0
    for r in rows:
        state = json.loads(r["prize_tiers"])
        sfc = state.get("sfc") or {}
        sale = sfc.get("total_sale")
        if not sale or sale <= 0:
            drop_tier += 1
            continue
        tiers = sfc.get("tiers") or []
        seen, dedup = set(), []
        for t in tiers:
            key = (t.get("level"), t.get("stake_count"), t.get("stake_amount"), t.get("prize_amount"))
            if key in seen:
                continue
            seen.add(key)
            dedup.append(t)
        w1 = w2 = prize1 = prize2 = 0.0
        rj_w = rj_prize = 0.0
        for t in dedup:
            lvl = str(t.get("level") or "")
            if "派奖" in lvl:
                continue
            cnt = float(t.get("stake_count") or 0.0)
            amt = float(t.get("prize_amount") or 0.0)
            if "任" in lvl or "9" in lvl:
                rj_w, rj_prize = cnt, amt
            elif "一" in lvl:
                w1, prize1 = cnt, amt
            elif "二" in lvl:
                w2, prize2 = cnt, amt
        rjf = state.get("rj") or {}
        if not rj_prize and rjf.get("tiers"):
            t9 = rjf["tiers"][-1]
            rj_w = float(t9.get("stake_count") or 0.0)
            rj_prize = float(t9.get("prize_amount") or 0.0)
        rj_sale = (rjf.get("total_sale") or (state.get("rj_amounts") or {}).get("total_sale") or 0.0)
        recs.append({"no": r["period_no"], "sale": float(sale),
                     "pool_after": float(r["rollover_in"] or 0.0),
                     "w1": w1, "w2": w2, "prize1": prize1, "prize2": prize2,
                     "rj_w": rj_w, "rj_prize": rj_prize, "rj_sale": float(rj_sale)})
    # 滚存链（全量序列上重建，同 E-39 门控顶加规则）
    for i, p in enumerate(recs):
        prev_ok = i > 0 and int(recs[i - 1]["no"]) + 1 == int(p["no"])
        if prev_ok:
            prev = recs[i - 1]
            overflow = (max(0.0, TIER1_SHARE_14 * CURRENT_PRIZE_RATE * prev["sale"] - prev["prize1"])
                        if prev["w1"] > 0 else 0.0)
            p["rollover_in"] = prev["pool_after"] + overflow
        else:
            p["rollover_in"] = 0.0
        p["chain_ok"] = prev_ok

    out = {"n_periods_json": len(rows), "n_accounted": len(recs), "drop_tier": drop_tier}
    rj_errs, rj_cap = [], 0
    for p in recs:
        if p["rj_prize"] <= 0 or p["rj_sale"] <= 0 or p["rj_w"] <= 0:
            continue
        fund = CURRENT_PRIZE_RATE * p["rj_sale"]
        if fund / p["rj_w"] > CAP_PER_NOTE:
            rj_cap += 1
            fund = min(fund, CAP_PER_NOTE * p["rj_w"])
        rj_errs.append(abs(fund - p["rj_prize"]) / p["rj_prize"])
    rj_errs = np.array(rj_errs)
    out["rj"] = {"n": len(rj_errs), "med": float(np.median(rj_errs)),
                 "p90": float(np.percentile(rj_errs, 90)), "max": float(rj_errs.max()),
                 "le1": float((rj_errs <= 0.01).mean()), "cap": rj_cap}
    t2_errs = np.array([abs(TIER2_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] - p["prize2"]) / p["prize2"]
                        for p in recs if p["prize2"] > 0])
    out["t2"] = {"n": len(t2_errs), "med": float(np.median(t2_errs)),
                 "p90": float(np.percentile(t2_errs, 90)), "max": float(t2_errs.max()),
                 "le1": float((t2_errs <= 0.01).mean())}
    chains = {}
    for tag, use_plain in (("bare", True), ("topup", False)):
        errs, worst = [], []
        for i, p in enumerate(recs):
            if p["prize1"] <= 0 or not p["chain_ok"]:
                continue
            rin = (recs[i - 1]["pool_after"] if use_plain else p["rollover_in"])
            pred = min(TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + rin,
                       CAP_PER_NOTE * max(p["w1"], 1.0))
            err = abs(pred - p["prize1"]) / max(p["prize1"], 1.0)
            errs.append(err)
            worst.append((err, p["no"]))
        errs = np.array(errs)
        chains[tag] = {"n": len(errs), "med": float(np.median(errs)),
                       "p90": float(np.percentile(errs, 90)), "max": float(errs.max()),
                       "le1": float((errs <= 0.01).mean()),
                       "worst3": [(no, float(e)) for e, no in sorted(worst, reverse=True)[:3]]}
    noroll = [p for p in recs if p["prize1"] > 0 and p["chain_ok"] and p["rollover_in"] == 0]
    e3 = np.array([abs(min(TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"],
                           CAP_PER_NOTE * max(p["w1"], 1.0)) - p["prize1"])
                   / max(p["prize1"], 1.0) for p in noroll])
    chains["noroll"] = {"n": len(e3),
                        "med": float(np.median(e3)) if len(e3) else None,
                        "p90": float(np.percentile(e3, 90)) if len(e3) else None,
                        "max": float(e3.max()) if len(e3) else None,
                        "le1": float((e3 <= 0.01).mean()) if len(e3) else None}
    out["t1"] = chains
    out["obs_cap"] = int(sum(1 for p in recs
                             if 0 < p["prize1"] and p["prize1"] / max(p["w1"], 1.0) >= CAP_PER_NOTE * 0.999))
    out["w1_zero"] = int(sum(1 for p in recs if p["w1"] == 0))
    return out


# ═══════════════════════ S5 份额面现值（E-23 重判门读数面）══════════════════


def s5_face_count(con):
    """pool_matches→fixture→PIT 三腿投影（生产读模型只读复用）。

    PIT 主口径=该期 sales_deadline（真终局：售止时刻可见的最后一份 sporttery
    had 快照）；副口径=该场 kickoff_utc（临场）。ttt14 期（had 1x2 面专属）。
    """
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data import pool as pool_store

    rows = con.execute(
        """select p.period_no, p.sales_deadline, m.source_match_id, m.kickoff_utc,
                  m.home_team, m.away_team
           from pool_matches m join pool_periods p on p.id = m.pool_period_id
           where p.market_code = 'ttt14'"""
    ).fetchall()
    n_rows = len(rows)
    n_mapped = 0
    fx_deadline: set[int] = set()
    fx_kickoff: set[int] = set()
    fx_mapped: set[int] = set()
    for period_no, deadline, smi, ko, home, away in rows:
        if not ko or not home or not away:
            continue
        try:
            fid = pool_store.match_fixture_id(
                con, str(ko), str(home), str(away),
                source_match_id=(str(smi) if smi else None))
        except Exception:  # noqa: BLE001 计数面容错：单行异常不阻断
            continue
        if fid is None:
            continue
        n_mapped += 1
        fx_mapped.add(fid)
        if deadline:
            odds = fx_store.latest_odds_by_selection_asof(con, fid, "had", "sporttery", str(deadline))
            if all(s in odds for s in ("h", "d", "a")):
                fx_deadline.add(fid)
        odds_k = fx_store.latest_odds_by_selection_asof(con, fid, "had", "sporttery", str(ko))
        if all(s in odds_k for s in ("h", "d", "a")):
            fx_kickoff.add(fid)
    return {
        "n_pool_match_rows": n_rows, "n_mapped_rows": n_mapped,
        "n_mapped_fixtures": len(fx_mapped),
        "n_fixtures_pit_deadline": len(fx_deadline),
        "n_fixtures_pit_kickoff": len(fx_kickoff),
    }


# ═══════════════════════ selftest（装配+小 fixture 断言，不产读数）══════════


def _toy_period(legs_q, legs_o, legs_f=None, sale=1_000_000.0, rj_sale=500_000.0):
    """玩具期：legs 存 fair=legs_f（缺省=人群 q 本身），qfun 按 fair 映射回 q。"""
    fs = [tuple(f) for f in (legs_f or legs_q)]
    assert len({tuple(f) for f in fs}) == len(fs), "玩具 fair 需逐腿唯一"
    qmap = {tuple(f): tuple(q) for f, q in zip(fs, legs_q)}

    def qfun(f):
        return qmap[tuple(f)]
    return {"no": "selftest", "sale": sale, "rj_sale": rj_sale,
            "pool_after": 0.0, "rollover_in": 0.0, "chain_ok": False,
            "w1": 1.0, "w2": 2.0, "prize1": 448000.0, "prize2": 192000.0,
            "rj_w": 1.0, "rj_prize": 320000.0,
            "legs": [(f, o) for f, o in zip(fs, legs_o)], "draws": 0, "year": 2023,
            "_qfun": qfun}


def selftest(db_path: str | None) -> int:
    print("=== 票 02 J3 · stage=selftest · %s ===" % dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    print("E-39 模块：%s" % E39_PATH)
    # 1) E-39 常量与纯函数 fixture（独立手算值）
    assert CURRENT_PRIZE_RATE == 0.64 and TIER1_SHARE_14 == 0.70 and TIER2_SHARE_14 == 0.30
    assert CAP_PER_NOTE == 5_000_000.0 and C14_9 == 2002
    assert S1_POINT == (0.067, 0.049) and S2_MID == (0.04, -0.0675)
    dv = devig(2.5, 3.2, 3.0)
    # 手算：inv=(.4,.3125,.3333…) 和=251/240 → 归一=(96,75,80)/251
    assert abs(dv[0] - 96.0 / 251.0) < 1e-12 and abs(dv[1] - 75.0 / 251.0) < 1e-12, dv
    assert abs(dv[2] - 80.0 / 251.0) < 1e-12
    assert abs(sum(dv) - 1.0) < 1e-12
    assert abs(elementary_9([1.0] * 14) - 2002.0) < 1e-9  # 组合恒等式 e_9(1)=C(14,9)
    xv = [0.5, 0.3, 0.2, 0.4, 0.35, 0.25, 0.6, 0.25, 0.15, 0.45, 0.3, 0.25, 0.55, 0.28]
    assert abs(elementary_9(xv) - sum(
        float(np.prod([xv[i] for i in s])) for s in itertools.combinations(range(14), 9))) < 1e-9 \
        , "e_9 DP vs 显式子集枚举不一致"
    w_obs = np.array([10.0, 12.0, 9.0, 14.0])
    w_exp = np.array([10.0, 10.0, 10.0, 10.0])
    # quasi_phi 手算：Σ(W−E)²/E=0+0.4+0.1+1.6=2.1；/(n−1)=0.7
    assert abs(quasi_phi(w_obs, w_exp) - 0.7) < 1e-12
    sq = shift((0.5, 0.3, 0.2), 0.04, -0.0675)
    # 手算：fav=0 → q[1]=0.34、q[0]=0.5675、q[2]=0.2−0.1075=0.0925（无截断时保和=1）
    assert abs(sum(sq) - 1.0) < 1e-12 and sq[1] > 0.3 and sq[0] > 0.5  # 平局+、δ_F<0 热门超配
    assert abs(sq[0] - 0.5675) < 1e-12 and abs(sq[1] - 0.34) < 1e-12 and abs(sq[2] - 0.0925) < 1e-12
    mq = mix_uniform((1.0, 0.0, 0.0))
    assert abs(mq[0] - 13.0 / 15.0) < 1e-12 and abs(mq[1] - 1 / 15) < 1e-12  # 0.8·1+0.2/3
    print("  [1] E-39 常量+纯函数 fixture：ok（devig/e_9/quasi_phi/shift/mix 手算一致）")

    # 2) 支付复算常量面（独立手算）
    sale = 100_000_000.0
    assert abs(TIER2_SHARE_14 * CURRENT_PRIZE_RATE * sale - 19_200_000.0) < 1e-6  # 0.192×sale
    fund9 = CURRENT_PRIZE_RATE * 50_000_000.0
    assert abs(fund9 - 32_000_000.0) < 1e-6
    assert fund9 / 20 == 1_600_000.0 and fund9 / 4 > CAP_PER_NOTE  # W=4 → 封顶触发
    print("  [2] 支付函数常量：ok（0.192×sale / 0.64×rj_sale / 500 万封顶手算一致）")

    # 3) D1 闭式 vs 独立枚举（4 腿玩具：3^4 单选票 + 成对双选票全枚举，票面口径）
    qs = [(0.5, 0.3, 0.2), (0.45, 0.35, 0.2), (0.6, 0.25, 0.15), (0.4, 0.33, 0.27)]
    os_ = [0, 1, 2, 1]
    rho = 0.10
    toy = _toy_period(qs, os_)
    e1c, e2c, _ = d1_probs(toy, toy["_qfun"], rho)
    lstar = min(range(4), key=lambda i: max(qs[i]))  # =3（top1=0.4 最平）
    top2 = [sorted(np.argsort(q)[-2:]) for q in qs]
    # 单选票全枚举（每票 W1/W2 中注数 0/1）
    p1 = p2 = 0.0
    for combo in itertools.product(range(3), repeat=4):
        pw = float(np.prod([qs[i][combo[i]] for i in range(4)]))
        nwrong = sum(1 for i in range(4) if combo[i] != os_[i])
        if nwrong == 0:
            p1 += pw
        elif nwrong == 1:
            p2 += pw
    # 双选票全枚举（ℓ* 持 top-2 两向=2 注；其余 3 腿按 q；两注逐注计错腿数）
    others_idx = [i for i in range(4) if i != lstar]
    d1p = d2p = 0.0
    for picks in itertools.product(range(3), repeat=3):
        pw_others = float(np.prod([qs[i][d] for i, d in zip(others_idx, picks)]))
        w1c = w2c = 0
        for ldir in top2[lstar]:
            nwrong = (1 if ldir != os_[lstar] else 0) + sum(
                1 for i, d in zip(others_idx, picks) if d != os_[i])
            if nwrong == 0:
                w1c += 1
            elif nwrong == 1:
                w2c += 1
        d1p += pw_others * w1c
        d2p += pw_others * w2c
    e1_enum = ((1 - rho) * p1 + rho * d1p) / (1 + rho)
    e2_enum = ((1 - rho) * p2 + rho * d2p) / (1 + rho)
    assert abs(e1c - e1_enum) < 1e-12, (e1c, e1_enum)
    assert abs(e2c - e2_enum) < 1e-12, (e2c, e2_enum)
    # ρ=0 退化为 E-39 独立乘积式
    p = _toy_period(qs, os_)
    e1_0, e2_0, _ = d1_probs(p, p["_qfun"], 0.0)
    prod1 = float(np.prod([qs[i][os_[i]] for i in range(4)]))
    sumrel = sum((1 - qs[i][os_[i]]) / qs[i][os_[i]] for i in range(4))
    assert abs(e1_0 - prod1) < 1e-12 and abs(e2_0 - prod1 * sumrel) < 1e-12
    print("  [3] D1 闭式 vs 独立枚举（4 腿全枚举，票面口径 1/(1+ρ)）：ok；ρ=0 退化 E-39 独立项：ok")

    # 4) D1 任9 面（14 腿）闭式 vs 蒙特卡洛（独立生成过程；固定种子；向量式）
    rng = np.random.default_rng(20261113)
    qs14 = [tuple(float(v) for v in rng.dirichlet(np.ones(3) * 3.0)) for _ in range(14)]
    os14 = [int(rng.choice(3, p=list(q))) for q in qs14]  # realized 按 q 生成
    p14 = _toy_period(qs14, os14)
    rho_t = 0.20
    _, _, e9c = d1_probs(p14, p14["_qfun"], rho_t)
    n_mc = 200_000
    qmat = np.array(qs14)                      # (14, 3)
    cum = qmat.cumsum(axis=1)
    picks = (rng.random((n_mc, 14))[:, :, None] > cum[None, :, :]).sum(axis=2)  # (n_mc,14)
    skey = rng.random((n_mc, 14))
    S = np.argpartition(skey, 9, axis=1)[:, :9]            # 均匀 9 子集
    real = np.array(os14)
    rows_i = np.arange(n_mc)
    picks_at = picks[rows_i[:, None], S]                    # (n_mc, 9)
    hit_single = (picks_at == real[S]).all(axis=1)
    top1v = qmat.max(axis=1)
    ls_in_s = top1v[S].argmin(axis=1)
    leg_l = S[rows_i, ls_in_s]                              # 每票双选腿
    top2arr = np.argsort(qmat, axis=1)[:, -2:]              # (14,2) q top-2 向
    dir_pick = top2arr[leg_l, rng.integers(0, 2, n_mc)]     # 注的 ℓ 向=两向均匀
    others = S != leg_l[:, None]
    hit_others = np.where(others, picks_at == real[S], True).all(axis=1)
    hit_double = (dir_pick == real[leg_l]) & hit_others
    is_single = rng.random(n_mc) < (1 - rho_t) / (1 + rho_t)
    e9_mc = float(np.where(is_single, hit_single, hit_double).mean())
    se = math.sqrt(max(e9_mc * (1 - e9_mc), 1e-12) / n_mc)
    assert abs(e9c - e9_mc) < 5 * se + 1e-4, (e9c, e9_mc, se)
    print("  [4] D1 任9 闭式 %.6f vs MC %.6f（SE %.6f，5σ 内）：ok" % (e9c, e9_mc, se))

    # 5) D2：κ=0 均匀退化 + 因子化 vs 显式归一枚举
    xv = [float(v) for v in rng.random(14)]
    p14b = _toy_period(qs14, os14)
    assert abs(d2_prob(p14b, p14b["_qfun"], 0.0) - elementary_9(
        [qs14[i][os14[i]] for i in range(14)]) / C14_9) < 1e-15
    for kap in (1.0, 2.0, 4.0):
        w = [math.exp(kap * max(q)) for q in qs14]
        num = sum(float(np.prod([qs14[i][os14[i]] * w[i] for i in s]))
                  for s in itertools.combinations(range(14), 9))
        den = sum(float(np.prod([w[i] for i in s]))
                  for s in itertools.combinations(range(14), 9))
        assert abs(d2_prob(p14b, p14b["_qfun"], kap) - num / den) < 1e-12
    print("  [5] D2 因子化 e_9(x∘w)/e_9(w) vs 显式子集归一枚举（κ=1/2/4）：ok；κ=0 退化均匀：ok")

    # 6) S5 读缝（生产函数 vs 内存库 fixture）
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.execute("""create table odds_snapshots (
        id integer primary key, fixture_id integer not null, market_code text not null,
        selection_code text not null, source text not null, odds real not null,
        captured_at text not null, observed_at text)""")
    rows_ins = [
        (1, "had", "h", "sporttery", 2.1, "2026-11-01T01:00:00+00:00", "2026-11-01T01:00:00+00:00"),
        (1, "had", "d", "sporttery", 3.2, "2026-11-01T01:00:00+00:00", "2026-11-01T01:00:00+00:00"),
        (1, "had", "a", "sporttery", 3.0, "2026-11-01T01:00:00+00:00", "2026-11-01T01:00:00+00:00"),
        (2, "had", "h", "sporttery", 2.0, "2026-11-01T01:00:00+00:00", "2026-11-01T01:00:00+00:00"),
        (2, "had", "d", "sporttery", 3.1, "2026-11-01T01:00:00+00:00", "2026-11-01T01:00:00+00:00"),
        (3, "had", "h", "odds_api:x", 1.9, "2026-11-01T00:00:00+00:00", None),  # 兜底 captured_at
        (3, "had", "d", "odds_api:x", 3.4, "2026-11-01T00:00:00+00:00", None),
        (3, "had", "a", "odds_api:x", 3.9, "2026-11-01T00:00:00+00:00", None),
        (4, "had", "h", "sporttery", 1.8, "2026-11-02T00:00:00+00:00", None),  # 观测时刻未知→不入
        (4, "had", "d", "sporttery", 3.5, "2026-11-02T00:00:00+00:00", None),
        (4, "had", "a", "sporttery", 4.2, "2026-11-02T00:00:00+00:00", None),
    ]
    mem.executemany("insert into odds_snapshots (fixture_id, market_code, selection_code, source,"
                    " odds, captured_at, observed_at) values (?,?,?,?,?,?,?)", rows_ins)
    from goalx_backend.data import fixtures as fx_store
    a1 = fx_store.latest_odds_by_selection_asof(mem, 1, "had", "sporttery", "2026-11-01T12:00:00+00:00")
    assert all(s in a1 for s in ("h", "d", "a")) and abs(a1["h"][0] - 2.1) < 1e-12
    a1b = fx_store.latest_odds_by_selection_asof(mem, 1, "had", "sporttery", "2026-10-31T00:00:00+00:00")
    assert not a1b, a1b  # PIT 门：早于观测→空
    a2 = fx_store.latest_odds_by_selection_asof(mem, 2, "had", "sporttery", "2026-11-01T12:00:00+00:00")
    assert "a" not in a2  # 缺腿→三腿非空 False
    a3 = fx_store.latest_odds_by_selection_asof(mem, 3, "had", "odds_api:x", "2026-11-01T12:00:00+00:00")
    assert all(s in a3 for s in ("h", "d", "a"))  # odds_api 兜底 captured_at
    a4 = fx_store.latest_odds_by_selection_asof(mem, 4, "had", "sporttery", "2026-11-02T12:00:00+00:00")
    assert not a4, a4  # sporttery 观测时刻未知不入锚
    mem.close()
    print("  [6] S5 读缝（latest_odds_by_selection_asof PIT/缺腿/兜底/未知时刻）：ok")

    # 7) 快照钉账（如快照在场）：1,738 静态账
    if db_path and Path(db_path).exists():
        con = open_ro(db_path)
        n14 = con.execute("select count(*) from pool_periods p join pool_states s on"
                          " s.pool_period_id=p.id where p.market_code='ttt14' and s.prize_tiers is not null").fetchone()[0]
        n4 = con.execute("select count(*) from pool_periods p join pool_states s on"
                         " s.pool_period_id=p.id where p.market_code='goals4' and s.prize_tiers is not null").fetchone()[0]
        nsh = con.execute("select count(distinct pool_period_id) from public_shares").fetchone()[0]
        con.close()
        assert (n14, n4) == (1625, 113), (n14, n4)
        print("  [7] 快照钉账：ttt14 %d + goals4 %d = %d（1,738 口径）| public_shares %d 期：ok"
              % (n14, n4, n14 + n4, nsh))
    else:
        print("  [7] 快照缺席：跳过钉账（run 阶段强制）")

    print("selftest ok：装配+fixture 断言全过；未产出任何研究读数。")
    return 0


# ═══════════════════════ run 主面 ══════════════════════════════════════════


def run(db_path: str) -> int:
    global _REPRO_FAILED
    print("=" * 78)
    print("票 02 · 池面真终局 J3 回放：官方注数 1,738 期对 E-39 人群设定族重判 + E-23 重判门读数面")
    print("快照: %s | duckdb: read_only | bronze: 只读 | 零写任何库" % db_path)
    print("=" * 78)
    ledger: dict = {"stage": "run", "built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "snapshot": db_path, "bronze": BRONZE, "duck": DUCK}

    jc, by_day_jc, by_day_mf = load_anchors()
    con = open_ro(db_path)
    sample, meta = assemble(con, jc, by_day_jc, by_day_mf)

    # ── §0 覆盖账（复现核对）───────────────────────────────────────────────
    print("\n[0) 覆盖账]")
    print("  prize_tiers 对账：ttt14 %d 期 + goals4 %d 期 = %d 期（账面 1,738 口径）"
          % (meta["n_ttt14"], meta["n_goals4"], meta["n_ttt14"] + meta["n_goals4"]))
    print("  份额面缺口：实测 public_shares 仅 %d 期（源B死后零采集，E-27）；"
          "P0 投影面现值计数见 [S5) ]" % meta["n_measured"])
    print("  剔除：奖级缺销量 %d | 名单≠14 场 %d | 场未全解/取消 %d"
          % (meta["drop_tier"], meta["drop_list"], meta["drop_unres"]))
    n_rj = sum(1 for p in sample if p["rj_prize"] > 0 and p["rj_sale"] > 0)
    print("  重建全解期 n=%d（n_场=%d）；任9 面可用（奖池>0 且销量>0）n=%d"
          % (len(sample), 14 * len(sample), n_rj))
    print("  [匹配器验证] sid 直连子样本 n=%d：名字匹配产出 %d（%.1f%%），与 sid 真值吻合 %d/%d（%.3f）"
          % (meta["val_total"], meta["val_yield"], 100.0 * meta["val_yield"] / max(1, meta["val_total"]),
             meta["val_hit"], meta["val_yield"], meta["val_hit"] / max(1, meta["val_yield"])))
    by_year = Counter(p["year"] for p in sample)
    print("  分年：" + "；".join("%s:%d" % (y, c) for y, c in sorted(by_year.items())))
    print("  锚档：jc %d | mf %d | mixed %d"
          % (sum(1 for p in sample if p["anchor"] == "jc"),
             sum(1 for p in sample if p["anchor"] == "mf"),
             sum(1 for p in sample if p["anchor"] == "mixed")))

    print("\n[A0) E-39 复现核对·覆盖面]")
    drift_keys = {"val_total", "val_yield", "val_hit"}
    for k, (exp, tol) in PIN_COVER.items():
        if k in drift_keys or k in ("train_n", "train_sumN", "test_n", "test_sumN"):
            continue  # 匹配器普查行=随快照时点漂移的诊断面（见下注）；切分行随后单核
        if k.startswith("year_"):
            got = by_year.get(int(k[5:]), 0)
        else:
            got = {"ttt14": meta["n_ttt14"], "goals4": meta["n_goals4"],
                   "drop_tier": meta["drop_tier"], "drop_list": meta["drop_list"],
                   "drop_unres": meta["drop_unres"], "n_sample": len(sample),
                   "n_rj_face": n_rj,
                   "anchor_jc": sum(1 for p in sample if p["anchor"] == "jc"),
                   "anchor_mf": sum(1 for p in sample if p["anchor"] == "mf"),
                   "anchor_mixed": sum(1 for p in sample if p["anchor"] == "mixed"),
                   "n_measured": meta["n_measured"]}[k]
        chk(k, got, exp, tol)
    # 匹配器普查行漂移注记：E-39 快照（2026-11-13 07:42）pool_matches 21,362 行
    # vs 本快照 21,380 行（26163 期补全 +4、26164 期新增 +14）+ bronze 新增行——
    # 普查计数随快照时点单调漂移（票 30→E-39→J3：10,201→10,217→10,221），冻结的
    # 复现不变量=零错配（吻合率 1.000）与 357 重建面逐位一致（上表已核）。
    print("  [漂移注记] 匹配器普查行：E-39 n=10,217/产出 9,788 vs 本跑 n=%d/产出 %d"
          "（快照时点差：pool_matches 21,362→21,380 行+bronze 增行；357 面不变）"
          % (meta["val_total"], meta["val_yield"]))
    chk("val_zero_mismatch(吻合率)", meta["val_hit"] / max(1, meta["val_yield"]), 1.0, 6e-4)
    train = [p for p in sample if p["year"] <= 2022]
    test = [p for p in sample if p["year"] >= 2023]
    print("  train n=%d（ΣN=%.0f 注）test n=%d（ΣN=%.0f 注）"
          % (len(train), sum(p["sale"] / 2 for p in train),
             len(test), sum(p["sale"] / 2 for p in test)))
    chk("train_n", len(train), PIN_COVER["train_n"][0], 0.6)
    chk("train_sumN", sum(p["sale"] / 2 for p in train), PIN_COVER["train_sumN"][0], 0.6)
    chk("test_n", len(test), PIN_COVER["test_n"][0], 0.6)
    chk("test_sumN", sum(p["sale"] / 2 for p in test), PIN_COVER["test_sumN"][0], 0.6)

    if _REPRO_FAILED:
        print("\n*** 覆盖面复现失败——装配 bug，读数冻结（票面验收条款），退出 ***")
        return 2

    # ── §1 支付函数复算（357 重建面，复现 E-39）────────────────────────────
    print("\n[1) 支付函数复算·357 重建面]（E-39 §1 复现；官方原文定版结构）")
    rj_errs, rj_cap_hits, rj_n = [], 0, 0
    rj_werrs = []
    for p in sample:
        if p["rj_prize"] <= 0 or p["rj_sale"] <= 0 or p["rj_w"] <= 0:
            continue
        fund_pred = CURRENT_PRIZE_RATE * p["rj_sale"]
        if fund_pred / p["rj_w"] > CAP_PER_NOTE:
            rj_cap_hits += 1
            fund_pred = min(fund_pred, CAP_PER_NOTE * p["rj_w"])
        rj_n += 1
        rj_errs.append(abs(fund_pred - p["rj_prize"]) / p["rj_prize"])
        rj_werrs.append(p["rj_prize"] / p["rj_w"])
    rj_errs = np.array(rj_errs)
    print("  任9：n=%d（W>0）；奖池复现误差中位 %.4f%% p90 %.4f%% 最大 %.4f%%；≤1%% 占比 %.3f；"
          "复算触发封顶 %d 期"
          % (rj_n, 100 * np.median(rj_errs), 100 * np.percentile(rj_errs, 90),
             100 * rj_errs.max(), float((rj_errs <= 0.01).mean()), rj_cap_hits))
    print("    实测每注派彩 d9：中位 ¥%.0f p10 ¥%.0f p90 ¥%.0f（任9 面实付）"
          % (np.median(rj_werrs), np.percentile(rj_werrs, 10), np.percentile(rj_werrs, 90)))
    t2_errs = np.array([abs(TIER2_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] - p["prize2"]) / p["prize2"]
                        for p in sample if p["prize2"] > 0])
    print("  14场二级：n=%d；0.192×sale 复现误差中位 %.4f%% p90 %.4f%%；≤1%% 占比 %.3f"
          % (len(t2_errs), 100 * np.median(t2_errs), 100 * np.percentile(t2_errs, 90),
             float((t2_errs <= 0.01).mean())))
    plain_chain_in = {}
    for i, p in enumerate(sample):
        plain_chain_in[id(p)] = (sample[i - 1]["pool_after"] if p["chain_ok"] else 0.0)

    def _t1_stats(rows_in, key):
        errs = []
        for p in rows_in:
            if p["prize1"] <= 0 or not p["chain_ok"]:
                continue
            rin = plain_chain_in[id(p)] if key == "plain" else p["rollover_in"]
            pred = min(TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + rin,
                       CAP_PER_NOTE * max(p["w1"], 1.0))
            errs.append(abs(pred - p["prize1"]) / max(p["prize1"], 1.0))
        return np.array(errs)

    def _t1c_stats():
        errs = []
        for p in sample:
            if p["prize1"] <= 0 or not p["chain_ok"] or p["rollover_in"] > 0:
                continue
            pred = min(TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"],
                       CAP_PER_NOTE * max(p["w1"], 1.0))
            errs.append(abs(pred - p["prize1"]) / max(p["prize1"], 1.0))
        return np.array(errs)

    ea, eb, ec = _t1_stats(sample, "plain"), _t1_stats(sample, "topup"), _t1c_stats()
    print("  14场一级[裸链 pool_after]：n=%d；复现误差中位 %.4f%% p90 %.4f%% ≤1%% 占比 %.3f"
          % (len(ea), 100 * np.median(ea), 100 * np.percentile(ea, 90), float((ea <= 0.01).mean())))
    print("  14场一级[封顶溢出顶加链]：n=%d；复现误差中位 %.4f%% p90 %.4f%% ≤1%% 占比 %.3f"
          % (len(eb), 100 * np.median(eb), 100 * np.percentile(eb, 90), float((eb <= 0.01).mean())))
    print("  14场一级[无滚存子样本]：n=%d；复现误差中位 %.4f%% 最大 %.4f%% ≤1%% 占比 %.3f"
          % (len(ec), 100 * np.median(ec), 100 * ec.max(), float((ec <= 0.01).mean())))
    obs_cap = sum(1 for p in sample
                  if 0 < p["prize1"] and p["prize1"] / max(p["w1"], 1.0) >= CAP_PER_NOTE * 0.999)
    print("    实测封顶命中：%d 期；W1=0：%d 期" % (obs_cap, sum(1 for p in sample if p["w1"] == 0)))

    print("\n[A1) E-39 复现核对·支付面（357）]")
    chk("rj_n", rj_n, PIN_PAY357["rj_n"][0], 0.6)
    chk("rj_med%", 100 * np.median(rj_errs), PIN_PAY357["rj_med"][0], PIN_PAY357["rj_med"][1])
    chk("rj_p90%", 100 * np.percentile(rj_errs, 90), PIN_PAY357["rj_p90"][0], PIN_PAY357["rj_p90"][1])
    chk("rj_le1", float((rj_errs <= 0.01).mean()), PIN_PAY357["rj_le1"][0], PIN_PAY357["rj_le1"][1])
    chk("rj_cap", rj_cap_hits, PIN_PAY357["rj_cap"][0], 0.6)
    chk("d9_med", np.median(rj_werrs), PIN_PAY357["d9_med"][0], PIN_PAY357["d9_med"][1])
    chk("t2_n", len(t2_errs), PIN_PAY357["t2_n"][0], 0.6)
    chk("t2_med%", 100 * np.median(t2_errs), PIN_PAY357["t2_med"][0], PIN_PAY357["t2_med"][1])
    chk("t2_le1", float((t2_errs <= 0.01).mean()), PIN_PAY357["t2_le1"][0], PIN_PAY357["t2_le1"][1])
    chk("t1a_n", len(ea), PIN_PAY357["t1a_n"][0], 0.6)
    chk("t1a_med%", 100 * np.median(ea), PIN_PAY357["t1a_med"][0], PIN_PAY357["t1a_med"][1])
    chk("t1a_le1", float((ea <= 0.01).mean()), PIN_PAY357["t1a_le1"][0], PIN_PAY357["t1a_le1"][1])
    chk("t1b_n", len(eb), PIN_PAY357["t1b_n"][0], 0.6)
    chk("t1b_med%", 100 * np.median(eb), PIN_PAY357["t1b_med"][0], PIN_PAY357["t1b_med"][1])
    chk("t1b_le1", float((eb <= 0.01).mean()), PIN_PAY357["t1b_le1"][0], PIN_PAY357["t1b_le1"][1])
    chk("t1c_n", len(ec), PIN_PAY357["t1c_n"][0], 0.6)
    chk("t1c_max%", 100 * ec.max(), PIN_PAY357["t1c_max"][0], PIN_PAY357["t1c_max"][1])
    chk("t1c_le1", float((ec <= 0.01).mean()), PIN_PAY357["t1c_le1"][0], PIN_PAY357["t1c_le1"][1])
    chk("obs_cap", obs_cap, PIN_PAY357["obs_cap"][0], 0.6)
    chk("w1_zero", sum(1 for p in sample if p["w1"] == 0), PIN_PAY357["w1_zero"][0], 0.6)
    if _REPRO_FAILED:
        print("\n*** 支付面复现失败——装配 bug，读数冻结，退出 ***")
        return 2

    # ── §2 上限门 + §4 三面门（357 重建面，复现 E-39）──────────────────────
    print("\n[2) 可构造上限侦察] max ∏(fair/share)（逐腿 argmax 精确最大；9/14 腿）——E-39 §3 复现")
    t0_14, t0_9, gate_rows = gate_upper(sample)
    print("\n[A2) E-39 复现核对·T0+八设定上限门]")
    for k, (exp, tol) in PIN_T0.items():
        got = {"t0_14_med": np.median(t0_14), "t0_14_p90": np.percentile(t0_14, 90),
               "t0_14_max": t0_14.max(), "t0_14_pos": int((t0_14 > 0).sum()),
               "t0_9_med": np.median(t0_9), "t0_9_p90": np.percentile(t0_9, 90),
               "t0_9_max": t0_9.max(), "t0_9_pos": int((t0_9 > 0).sum())}[k]
        chk(k, got, exp, tol)
    for (name, r14, r9, ev14, ev9, e9u, e9f, gm_med), pin in zip(gate_rows, PIN_GATE.values()):
        vals7 = (np.median(r14), gm_med, np.median(ev14), np.median(r9), np.median(ev9),
                 np.median(e9u), np.median(e9f))
        labels7 = ("max∏14中位", "gm腿中位", "EV_ub14中位", "max∏9中位", "EV_ub9中位",
                   "ev9unif中位", "ev9fav中位")
        for lab, got, exp in zip(labels7, vals7, pin):
            tol = max(abs(exp) * RTOL_G4, 6e-4)
            chk("%s·%s" % (name.split()[0], lab), got, exp, tol)
    if _REPRO_FAILED:
        print("\n*** 上限门复现失败——装配 bug，读数冻结，退出 ***")
        return 2

    print("\n[3) 人群设定样本外解释力] train ≤2022 / test ≥2023；三观测面：14场 W1/W2、"
          "任9 W_rj（均匀选场假设检验面）、派彩 d1/d9——E-39 §4 复现")
    fair = lambda f: f  # noqa: E731
    evaluate("M-fair train参照", train, fair, pin=PIN_EVAL["M-fair train参照"])
    evaluate("M-fair test", test, fair, pin=PIN_EVAL["M-fair test"])
    evaluate("M-behav投票 test", test, lambda f: shift(f, *S1_POINT), pin=PIN_EVAL["M-behav投票 test"])
    e1_tr, _, e9_tr, _ = predicted(train, fair)
    w1_tr = np.array([p["w1"] for p in train], dtype=float)
    L_hat = float(w1_tr.sum() / e1_tr.sum())
    L9_hat = float(np.array([p["rj_w"] for p in train], float).sum() / e9_tr.sum())
    print("  train 拟合：L̂(14场)=%.3f | L̂(任9均匀)=%.3f（M-fair 水平抬升=复式捆绑+选场集中代理）"
          % (L_hat, L9_hat))
    evaluate("M-L(fair×L̂1) test", test, fair, lift=L_hat, pin=PIN_EVAL["M-L(fair×L̂1) test"])
    w1_trf = np.array([p["w1"] for p in train], float)
    w2_trf = np.array([p["w2"] for p in train], float)
    w9_trf = np.array([p["rj_w"] for p in train], float)
    grid = np.arange(-0.12, 0.121, 0.01)
    best = (None, float("inf"))
    for d_d in np.arange(0.0, 0.121, 0.01):
        for d_f in grid:
            e1, e2, e9, _e9f = predicted(train, lambda f, dd=d_d, df=d_f: shift(f, dd, df))
            phi1 = max(quasi_phi(w1_trf, e1), 1.0)
            phi2 = max(quasi_phi(w2_trf, e2), 1.0)
            phi9 = max(quasi_phi(w9_trf, e9), 1.0)
            dev = ((w1_trf - e1) ** 2 / np.maximum(e1, 1e-9)).sum() / phi1
            dev += ((w2_trf - e2) ** 2 / np.maximum(e2, 1e-9)).sum() / phi2
            dev += ((w9_trf - e9) ** 2 / np.maximum(e9, 1e-9)).sum() / phi9
            if dev < best[1]:
                best = ((float(d_d), float(d_f)), float(dev))
    d_hat = best[0]
    at_edge = abs(abs(d_hat[1]) - 0.12) < 1e-9 or abs(d_hat[0] - 0.12) < 1e-9
    print("  train 拟合：2D shift δ̂=(%+.3f, %+.3f)（quasi deviance 三面联合网格，±12pp）%s"
          % (d_hat[0], d_hat[1], "←边界解（族想要更极端，shift 族退化信号）" if at_edge else ""))
    print("  [J3 修订 R1 注记] 上行 δ̂ 的拟合判据=φ̂ 归一 quasi deviance——过离散下恒等于 "
          "3(n−1)=516 无分离力，δ̂=(0,−12pp) 实为网格扫描首格（非「族想要更极端」的"
          "拟合证据；raw deviance 诊断下方向巧合成立，见脚本头修订注记 R1 与报告 §5）")
    evaluate("M-shift2D test", test, lambda f: shift(f, *d_hat), pin=PIN_EVAL["M-shift2D test"])
    evaluate("M-shift2D+L test", test, lambda f: shift(f, *d_hat), lift=L_hat,
             pin=PIN_EVAL["M-shift2D+L test"])
    evaluate("S2mid test", test, lambda f: shift(f, *S2_MID), pin=PIN_EVAL["S2mid test"])
    evaluate("S3-mix test", test, lambda f: mix_uniform(shift(f, *S2_MID)), pin=PIN_EVAL["S3-mix test"])
    print("\n[A3) E-39 复现核对·§4 三面门与拟合参数]")
    chk("L_hat1", L_hat, PIN_FIT["L_hat1"][0], PIN_FIT["L_hat1"][1])
    chk("L_hat9", L9_hat, PIN_FIT["L_hat9"][0], PIN_FIT["L_hat9"][1])
    chk("d_hat_d", d_hat[0], PIN_FIT["d_hat_d"][0], PIN_FIT["d_hat_d"][1])
    chk("d_hat_f", d_hat[1], PIN_FIT["d_hat_f"][0], PIN_FIT["d_hat_f"][1])
    if _REPRO_FAILED:
        print("\n*** §4 复现失败——装配 bug，读数冻结，退出 ***")
        return 2

    print("\n[4) 门读数敏感性汇总]（H-C1 读数是否跨设定翻转；L̂ 修正=EV_ub/L̂）——E-39 §5 复现")
    for (name, r14, r9, ev14, ev9, e9u, e9f, _gm), pin in zip(gate_rows, PIN_SUM.values()):
        print("  %-28s 14腿 EV_ub>0 %4d/%d | 任9 EV_ub>0 %4d/%d | 任9 精确(均匀选场)>0 %4d/%d | "
              "14腿 EV_ub/L̂>0 %4d | 任9 EV_ub/L̂>0 %4d"
              % (name, int((ev14 > 0).sum()), len(sample), int((ev9 > 0).sum()), len(sample),
                 int((e9u > 0).sum()), len(sample),
                 int((ev14 / L_hat > 0).sum()), int((ev9 / L_hat > 0).sum())))
        for lab, got, exp in zip(("ev14pos", "ev9pos", "e9upos"),
                                  (int((ev14 > 0).sum()), int((ev9 > 0).sum()), int((e9u > 0).sum())),
                                  pin):
            chk("%s·%s" % (name.split()[0], lab), got, exp, 0.6)
    if _REPRO_FAILED:
        print("\n*** §5 汇总复现失败——装配 bug，读数冻结，退出 ***")
        return 2
    print("\n>>> 臂 A 复现核对：全部 PASS（E-39 读数逐位复现）——纯执行验收成立，以下为 J3 新读数 <<<")

    # ── §5 臂 A 扩展：全量支付会计 + S2 角点三面门 [ext] ──────────────────
    print("\n[5) 支付函数会计面·全量 1,625 期]（JSON-only：任9 0.64×rj_sale / 二级 0.192×sale "
          "逐期复算 + 一级三口径链随行；不设名单/解析门）")
    pay_full = payment_full(con)
    pf = pay_full
    print("  会计面期数 n=%d（prize_tiers JSON 可解析且 sfc 销量>0；剔除 %d）"
          % (pf["n_accounted"], pf["drop_tier"]))
    print("  任9：n=%d（W>0 且销量>0）；0.64×rj_sale 复现误差中位 %.4f%% p90 %.4f%% 最大 %.4f%%；"
          "≤1%% 占比 %.3f；复算触发封顶 %d 期"
          % (pf["rj"]["n"], 100 * pf["rj"]["med"], 100 * pf["rj"]["p90"], 100 * pf["rj"]["max"],
             pf["rj"]["le1"], pf["rj"]["cap"]))
    print("  14场二级：n=%d；0.192×sale 复现误差中位 %.4f%% p90 %.4f%% 最大 %.4f%%；≤1%% 占比 %.3f"
          % (pf["t2"]["n"], 100 * pf["t2"]["med"], 100 * pf["t2"]["p90"], 100 * pf["t2"]["max"],
             pf["t2"]["le1"]))
    for tag, label in (("bare", "裸链 pool_after"), ("topup", "封顶溢出顶加链"), ("noroll", "无滚存子样本")):
        c = pf["t1"][tag]
        if c["n"] == 0:
            print("  14场一级[%s]：无样本" % label)
            continue
        w3 = "；".join("%s|%.2f%%" % (no, 100 * e) for no, e in c.get("worst3", []))
        print("  14场一级[%s]：n=%d；复现误差中位 %.4f%% p90 %.4f%% 最大 %.4f%%；≤1%% 占比 %.3f%s"
              % (label, c["n"], 100 * c["med"], 100 * c["p90"] if c.get("p90") is not None else float("nan"),
                 100 * c["max"] if c["max"] is not None else float("nan"), c["le1"],
                 "；最差 3 期：" + w3 if w3 else ""))
    print("    实测封顶命中（全量）：%d 期；W1=0（全量）：%d 期" % (pf["obs_cap"], pf["w1_zero"]))
    ledger["payment_full"] = pf

    print("\n[6) E-39 八设定三面门全族重跑·含 S2 角点 [ext]]（判据：注数三面 |z|≤1.96 全过；"
          "派彩面张力随 [3) ] 各行）")
    ext_rows = {}
    for name, spec in SETTINGS:
        qfun = (lambda f, sp=spec: crowd_shares(f, sp))
        out = {}
        for split_tag, periods_ in (("train", train), ("test", test)):
            e1, e2, e9, _ = predicted(periods_, qfun)
            w1x = np.array([p["w1"] for p in periods_], float)
            w2x = np.array([p["w2"] for p in periods_], float)
            w9x = np.array([p["rj_w"] for p in periods_], float)
            rx, zx = [], []
            for w, e in ((w1x, e1), (w2x, e2), (w9x, e9)):
                rx.append(float(w.sum() / e.sum()))
                zx.append(float((w.sum() - e.sum()) / math.sqrt(max(quasi_phi(w, e), 1.0) * e.sum())))
            out[split_tag] = {"R": rx, "z": zx}
        passed = all(abs(z) <= 1.96 for z in out["test"]["z"])
        print("  [%-26s] train R=(%.3f,%.3f,%.3f) z=(%+.2f,%+.2f,%+.2f) | "
              "test R=(%.3f,%.3f,%.3f) z=(%+.2f,%+.2f,%+.2f) → %s"
              % (name, *out["train"]["R"], *out["train"]["z"], *out["test"]["R"], *out["test"]["z"],
                 "过三面门" if passed else "拒"))
        ext_rows[name] = {"train": out["train"], "test": out["test"], "pass": bool(passed)}
    ledger["arm_a_ext_gate"] = ext_rows

    # ── §6 臂 B：试探臂（D1/D2）───────────────────────────────────────────
    print("\n[7) 臂 B·试探臂]（E-39 重开条件①授权；公共基底=S2mid；规格见脚本头【规格冻结节】）")
    q_base = lambda f: shift(f, *S2_MID)  # noqa: E731
    arm_b: dict = {"base": "S2mid shift(+4pp,-6.75pp)"}
    # D1
    print("  [D1 复式双选混合] ρ 网格 {0.05,0.10,0.20}；ℓ*=q top-1 最小腿；train 三面 deviance 选 ρ̂")
    print("    （修订 R1：φ̂ 归一判据在过离散下退化恒 3(n−1)=516.000——选择无分离力，"
          "存证保留；raw deviance 为诊断列；判词按全网格逐点）")
    d1_grid = {}
    d1_raw = {}
    for rho in RHO_GRID:
        e1, e2, e9 = predicted_mix(train, q_base, rho=rho)
        dev, raw = quasi_dev3(train, e1, e2, e9)
        d1_grid[rho] = dev
        d1_raw[rho] = raw
        print("    train ρ=%.2f：归一 dev=%.3f（退化恒等）| raw dev=%.1f" % (rho, dev, raw))
    rho_hat = min(RHO_GRID, key=lambda r: d1_grid[r])
    rho_raw = min(RHO_GRID, key=lambda r: d1_raw[r])
    print("    → 冻结判据 ρ̂=%.2f（首格，无分离力）| raw 诊断最优 ρ=%.2f；test 面判（全网格随行）："
          % (rho_hat, rho_raw))
    d1_out = {"grid_dev": {str(r): d1_grid[r] for r in RHO_GRID},
              "grid_dev_raw": {str(r): d1_raw[r] for r in RHO_GRID},
              "rho_hat": rho_hat, "rho_raw_diag": rho_raw, "test": {}}
    for rho in RHO_GRID:
        e1, e2, e9 = predicted_mix(test, q_base, rho=rho)
        res = evaluate_mix("D1 ρ=%.2f%s" % (rho, " ←ρ̂" if rho == rho_hat else ""), test, e1, e2, e9)
        d1_out["test"][str(rho)] = res
    # D1 机械上限注记：E9 抬升系数（相对 ρ=0 基线，test 面）
    e9_base = predicted_mix(test, q_base, rho=0.0)[2].sum()
    for rho in RHO_GRID:
        e9_rho = predicted_mix(test, q_base, rho=rho)[2].sum()
        print("    E9 抬升（test 合计，vs ρ=0）：ρ=%.2f → ×%.3f" % (rho, e9_rho / e9_base))
        d1_out.setdefault("e9_lift", {})[str(rho)] = float(e9_rho / e9_base)
    e1_base = predicted_mix(test, q_base, rho=0.0)[0].sum()
    e1_rh = predicted_mix(test, q_base, rho=rho_hat)[0].sum()
    print("    E1 抬升（test 合计）：ρ̂=%.2f → ×%.3f（对照 14场 所需 L̂=%.3f）" % (rho_hat, e1_rh / e1_base, L_hat))
    d1_out["e1_lift_at_rho_hat"] = float(e1_rh / e1_base)
    arm_b["D1"] = d1_out
    # D2
    print("  [D2 选场集中] κ 网格 {1,2,4}（κ=0=E-39 均匀档）；w=exp(κ·max_fair)；train 任9 面 deviance 选 κ̂")
    d2_grid = {}
    d2_raw = {}
    for kap in (0.0,) + KAPPA_GRID:
        e1, e2, e9 = predicted_mix(train, q_base, kappa=kap)
        w9t = np.array([p["rj_w"] for p in train], float)
        phi9 = max(quasi_phi(w9t, e9), 1.0)
        s9 = float(((w9t - e9) ** 2 / np.maximum(e9, 1e-9)).sum())
        d2_grid[kap] = s9 / phi9
        d2_raw[kap] = s9
        print("    train κ=%.1f：归一 dev=%.3f（退化恒等）| raw dev=%.1f" % (kap, d2_grid[kap], s9))
    kappa_hat = min(KAPPA_GRID, key=lambda k: d2_grid[k])
    kappa_raw = min(KAPPA_GRID, key=lambda k: d2_raw[k])
    print("    → 冻结判据 κ̂=%.1f（首格，无分离力）| raw 诊断最优 κ=%.1f；test 面判（全网格随行）："
          % (kappa_hat, kappa_raw))
    d2_out = {"grid_dev9": {str(k): d2_grid[k] for k in d2_grid},
              "grid_dev9_raw": {str(k): d2_raw[k] for k in d2_raw},
              "kappa_hat": kappa_hat, "kappa_raw_diag": kappa_raw, "test": {}}
    for kap in (0.0,) + KAPPA_GRID:
        e1, e2, e9 = predicted_mix(test, q_base, kappa=kap)
        res = evaluate_mix("D2 κ=%.1f%s" % (kap, " ←κ̂" if kap == kappa_hat else ""), test, e1, e2, e9)
        d2_out["test"][str(kap)] = res
    arm_b["D2"] = d2_out
    ledger["arm_b"] = arm_b
    ledger["revision_R1"] = {
        "finding": "φ̂ 归一 quasi deviance 在过离散下恒等于 3(n−1)（首跑实测 516.000 逐点恒等）"
                   "——冻结选择判据无分离力；同构缺陷及 E-39 2D 拟合（δ̂=(0,−12pp)=扫描首格）",
        "disposition": "冻结判据输出存证；raw deviance 增报为诊断列；臂 B 判词按全网格逐点（对选择歧义稳健）",
    }

    # ── §7 S5 份额面现值（E-23 重判门读数面）──────────────────────────────
    print("\n[8) S5 份额面现值]（E-23 重判门读数面；P0 投影=PIT sporttery had 隐含；"
          "主口径=期 sales_deadline「真终局」/副口径=场 kickoff「临场」；旧静态钉数=242）")
    s5 = s5_face_count(con)
    print("  pool_matches 行（ttt14）：%d | 映射成功行：%d（distinct fixtures %d）"
          % (s5["n_pool_match_rows"], s5["n_mapped_rows"], s5["n_mapped_fixtures"]))
    print("  三腿非空 distinct fixtures：售止口径 %d | 临场口径 %d（E-23 门 ≥400 比对主口径）"
          % (s5["n_fixtures_pit_deadline"], s5["n_fixtures_pit_kickoff"]))
    print("    → E-23 重判门（≥400 场）：%s（缺口 %d 场，主口径）"
          % ("已到位" if s5["n_fixtures_pit_deadline"] >= 400 else "未到位",
             max(0, 400 - s5["n_fixtures_pit_deadline"])))
    ledger["s5"] = s5
    con.close()

    # ── 判词素材汇总 ───────────────────────────────────────────────────────
    any_pass = any(v["pass"] for v in ext_rows.values()) or any(
        v["pass_three_face"] for v in d1_out["test"].values()) or any(
        v["pass_three_face"] for k, v in d2_out["test"].items() if float(k) > 0)
    print("\n[9) 判词素材]")
    print("  臂 A：E-39 全部钉值逐位复现（纯执行验收成立）；8 设定三面门：%s"
          % ("；".join("%s=%s" % (n.split()[0], "过" if v["pass"] else "拒") for n, v in ext_rows.items())))
    print("  臂 B（判词按全网格逐点——修订 R1：冻结选择判据退化，单点 ρ̂/κ̂ 无分离力）："
          "D1 全网格过门=%s | D2 全网格过门=%s"
          % (any(v["pass_three_face"] for v in d1_out["test"].values()),
             any(v["pass_three_face"] for k, v in d2_out["test"].items() if float(k) > 0)))
    print("  任一设定过三面门 ⇒ 构票回测票解锁（另开票再人裁）；全部被拒 ⇒ E-23 样本到位后真终局关门读数齐备待人裁")
    print("  本票一切 EV/期望读数=标注人群设定下的模型读数，非策略收益推断；份额代理≠公众真实购票份额")
    ledger["any_setting_passed"] = bool(any_pass)
    ledger["reproduction_all_pass"] = not _REPRO_FAILED
    ledger["reproduction_checks"] = [
        {"label": lb, "got": g, "expected": e, "tol": t, "unit": u, "pass": abs(g - e) <= t}
        for lb, g, e, t, u in CHECKS]

    LEDGER_JSON.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n机器账已写：%s" % LEDGER_JSON)
    print("[完] 判词与适用边界见 02-j3-replay.md。")
    return 0


def s5count(db_path: str) -> int:
    print("=== 票 02 J3 · stage=s5count · %s ===" % dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    con = open_ro(db_path)
    s5 = s5_face_count(con)
    con.close()
    print("pool_matches 行（ttt14）：%d | 映射成功行：%d（distinct fixtures %d）"
          % (s5["n_pool_match_rows"], s5["n_mapped_rows"], s5["n_mapped_fixtures"]))
    print("三腿非空 distinct fixtures：售止口径 %d | 临场口径 %d"
          % (s5["n_fixtures_pit_deadline"], s5["n_fixtures_pit_kickoff"]))
    print("E-23 重判门（≥400 场，主口径=售止）：%s（缺口 %d 场）"
          % ("已到位" if s5["n_fixtures_pit_deadline"] >= 400 else "未到位",
             max(0, 400 - s5["n_fixtures_pit_deadline"])))
    (HERE.parents[1] / "reports" / "02-s5-count.json").write_text(
        json.dumps({"built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "snapshot": db_path, **s5}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0



def e23hist(db_path: str) -> int:
    """E-23 重判门·历史面（prereg-e23-reeval 修订 1）：pool×bronze 售止口径 J1。

    前向积累门废除（2026-11-13 人裁「历史回放优先」再强调）——J1 直接在
    bronze JC 十年自包含面上重判：pool_matches（ttt14 全期）× bronze sid/名
    字解析 → 该场售止时刻（所属期 sales_deadline）前的最后一份 had 报价 →
    简单归一去水三向=投影份额（P0 口径）→ 热门命中校准检验（J1 同式）。
    同场多期不重复计数（取最早所属期售止读数——prereg P1 冻结语义）。
    """
    print("=== 票 02 J3 · stage=e23hist · %s ===" % dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    con = open_ro(db_path)

    # bronze：sid → 轨迹（(时刻串, 三价) 升序）+名字+比分（自包含面）
    traj: dict[str, list[tuple[str, tuple[float, float, float]]]] = {}
    meta: dict[str, dict] = {}
    by_day_name: dict[str, list[tuple]] = {}
    with gzip.open(BRONZE, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            pay = r["payload"]
            oh = pay.get("oddsHistory") or {}
            hl = oh.get("hadList") or []
            sid = str(r["sid"])
            legs = []
            for c in hl:
                try:
                    legs.append((f"{c['updateDate']} {c['updateTime']}",
                                 (float(c["h"]), float(c["d"]), float(c["a"]))))
                except (KeyError, ValueError, TypeError):
                    continue
            if not legs:
                continue
            legs.sort(key=lambda x: x[0])
            traj[sid] = legs
            m = {"home": (oh.get("homeTeamAllName") or "").replace(" ", ""),
                 "away": (oh.get("awayTeamAllName") or "").replace(" ", ""),
                 "score": pay.get("sectionsNo999"), "cancel": bool(pay.get("isCancel")),
                 "day": legs[-1][0][:10]}
            meta[sid] = m
            by_day_name.setdefault(m["day"], []).append((sid, m))

    def bj_deadline(iso: str) -> str:
        d = dt.datetime.fromisoformat(iso) + dt.timedelta(hours=8)  # UTC→北京墙钟
        return d.strftime("%Y-%m-%d %H:%M:%S")

    rows = con.execute(
        """select p.period_no, p.sales_deadline, m.source_match_id, m.home_team,
                  m.away_team, m.kickoff_utc
           from pool_matches m join pool_periods p on p.id = m.pool_period_id
           where p.market_code = 'ttt14'
           order by cast(p.period_no as integer), m.match_seq"""
    ).fetchall()
    con.close()

    aud = {"rows": len(rows), "sid_direct": 0, "name_match": 0, "unresolved": 0,
           "no_quote_before_deadline": 0, "no_score_or_cancel": 0,
           "bad_odds": 0, "dup_dedup": 0, "sample": 0}
    # 同场多期去重（prereg P1 冻结语义）：JC 每售卖期发新 match id——真场次
    # 键=(NICK 规范主队, 客队, 开球日)，行按期升序 ⇒ 首见=最早所属期售止
    seen: set[str] = set()

    def match_key(home: str, away: str, kickoff: object) -> str:
        return f"{NICK.get(home, home)}|{NICK.get(away, away)}|{str(kickoff)[:10]}"
    sample: list[tuple[float, int, str]] = []  # (s_fav, hit, period_no) + 分年审计用
    by_year: dict[str, list[tuple[float, int]]] = {}

    def take(sid: str, deadline: str, period_no: str) -> None:
        m = meta[sid]
        sc = m["score"]
        if m["cancel"] or not isinstance(sc, str) or ":" not in sc:
            aud["no_score_or_cancel"] += 1
            return
        legs = traj[sid]
        idx = bisect.bisect_right([k for k, _ in legs], deadline) - 1
        if idx < 0:
            aud["no_quote_before_deadline"] += 1
            return
        f = devig(*legs[idx][1])
        if f is None or max(f) <= 1.0 / 3.0 + 1e-12 and min(f) <= 0.0:
            aud["bad_odds"] += 1
            return
        fav = int(np.argmax(f))
        hg, ag = (int(x) for x in sc.split(":"))
        hit = 1 if fav == (0 if hg > ag else (1 if hg == ag else 2)) else 0
        sample.append((float(max(f)), hit, period_no))
        y = period_no[:2]
        by_year.setdefault(y, []).append((float(max(f)), hit))

    for period_no, deadline_iso, smi, home, away, kickoff in rows:
        if deadline_iso is None:
            continue
        key = match_key(home, away, kickoff)
        if key in seen:
            aud["dup_dedup"] += 1
            continue
        deadline = bj_deadline(str(deadline_iso))
        sid = str(smi) if smi else ""
        if sid and sid in traj:
            seen.add(key)
            aud["sid_direct"] += 1
            take(sid, deadline, str(period_no))
            continue
        h2, a2 = NICK.get(home, home), NICK.get(away, away)
        d0 = str(kickoff)[:10]
        cs = [s for dd in days(d0) for s, m in by_day_name.get(dd, [])
              if sim_ok(h2, m["home"]) and sim_ok(a2, m["away"])]
        if len(cs) == 1:
            seen.add(key)
            aud["name_match"] += 1
            take(cs[0], deadline, str(period_no))
        else:
            aud["unresolved"] += 1
    aud["sample"] = len(sample)

    s_arr = np.array([x[0] for x in sample], dtype=float)
    h_arr = np.array([x[1] for x in sample], dtype=float)
    n = len(sample)
    dev = float(np.mean(h_arr - s_arr)) if n else 0.0
    se = float(np.sqrt(np.sum(s_arr * (1.0 - s_arr)))) if n else 0.0
    z = float(np.sum(h_arr - s_arr)) / se if se > 0 else 0.0
    p_val = float(2.0 * norm.sf(abs(z))) if se > 0 else 1.0
    mde = 2.802 * se / n if n else 0.0
    bands = [(0.40, 0.50), (0.50, 0.60), (0.60, 0.70), (0.70, 1.01)]
    band_rows = []
    for lo, hi in bands:
        mask = (s_arr >= lo) & (s_arr < hi)
        bn = int(mask.sum())
        band_rows.append({
            "band": f"[{lo:.2f},{hi:.2f})", "n": bn,
            "mean_share": round(float(s_arr[mask].mean()), 4) if bn else None,
            "hit_rate": round(float(h_arr[mask].mean()), 4) if bn else None,
            "dev": round(float((h_arr[mask] - s_arr[mask]).mean()), 4) if bn else None,
        })
    # P4 敏感性随行：同期 14 场组内相关粗估（hit−s 残差的期内 ICC）→ 有效样本
    per_period: dict[str, list[float]] = defaultdict(list)
    for sf, hit, pno in sample:
        per_period[pno].append(float(hit) - sf)
    devs_p = [np.mean(v) for v in per_period.values() if len(v) >= 5]
    grand = float(np.mean([d for d in devs_p]))
    between = float(np.var([np.mean(v) for v in per_period.values() if len(v) >= 5], ddof=1))
    within = float(np.mean([np.var(v, ddof=1) for v in per_period.values() if len(v) >= 5]))
    icc = between / (between + within) if between + within > 0 else 0.0
    mean_cluster = float(np.mean([len(v) for v in per_period.values()]))
    n_eff = n / (1.0 + (mean_cluster - 1.0) * icc) if n else 0.0
    z_eff = float(np.sum(h_arr - s_arr)) / (se * math.sqrt(max(1e-12, n / n_eff))) if n and se > 0 else 0.0

    year_rows = [{"year": f"20{y}", "n": len(v),
                  "dev": round(float(np.mean(np.array([a for a, _ in v]) * 0 + [b - a for a, b in v])), 4)}
                 for y, v in sorted(by_year.items())]
    out = {
        "built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "snapshot": db_path, "audit": aud,
        "j1": {"n": n, "mean_share_fav": round(float(s_arr.mean()), 4) if n else None,
               "hit_rate": round(float(h_arr.mean()), 4) if n else None,
               "dev": round(dev, 4), "se": round(se / n, 4) if n else None,
               "z": round(z, 4), "p_two_sided": round(p_val, 6),
               "mde80": round(mde, 4), "alpha": 0.05,
               "cross_196": bool(abs(z) > 1.96)},
        "bands": band_rows, "by_year": year_rows,
        "cluster_sensitivity": {"n_periods": len(per_period), "mean_cluster_size": round(mean_cluster, 2),
                                 "icc_within_period": round(icc, 6), "n_eff": int(round(n_eff)),
                                 "z_cluster_adjusted": round(z_eff, 4),
                                 "grand_mean_dev": round(grand, 6)},
        "e23_original_reference": {"n": 54, "dev_pp": 9.0, "z": 1.32},
    }
    print("解析审计：", json.dumps(aud, ensure_ascii=False))
    j = out["j1"]
    print("J1（历史面，售止主口径）：n=%(n)d  dev=%(dev)+.4f  z=%(z)+.3f  p=%(p_two_sided).4f  MDE80=%(mde80).4f  越|1.96|=%(cross_196)s" % j)
    print("分带：", json.dumps(band_rows, ensure_ascii=False))
    print("分年 dev：", json.dumps(year_rows, ensure_ascii=False))
    print("期内相关诊断：", json.dumps(out["cluster_sensitivity"], ensure_ascii=False))
    verdict = "支持（z>+1.96）" if z > 1.96 else ("反向（z<−1.96）" if z < -1.96 else "未过门（|z|≤1.96）")
    print("判读：E-23 方向（热门命中超份额）在历史售止投影面上 %s" % verdict)
    (HERE.parents[1] / "reports" / "02-e23-hist.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0

def main() -> int:
    ap = argparse.ArgumentParser(description="票 02 J3 回放（只读）")
    ap.add_argument("snapshot", nargs="?", default="/tmp/j3-pool-snapshot.db")
    ap.add_argument("--stage", choices=("selftest", "run", "s5count", "e23hist"), default="run")
    args = ap.parse_args()
    if args.stage == "selftest":
        return selftest(args.snapshot)
    if not Path(args.snapshot).exists():
        print("快照不存在：%s（先 cp data/goalx.db %s）" % (args.snapshot, args.snapshot))
        return 1
    if args.stage == "run":
        return run(args.snapshot)
    if args.stage == "e23hist":
        return e23hist(args.snapshot)
    return s5count(args.snapshot)


if __name__ == "__main__":
    sys.exit(main())
