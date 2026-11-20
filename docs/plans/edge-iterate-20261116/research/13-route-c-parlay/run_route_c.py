#!/usr/bin/env python3
"""票 13 · 路线 C 跑数——显式复式结构建模冻结版执行（Seam 3 研究脚本）。

规格=冻结预注册 docs/plans/edge-iterate-20261116/prereg/12-route-c-explicit-parlay.md
（2026-11-17 人裁批准，四项全按推荐）。本脚本零新增规格自由度；实现层约定
（预注册未显式钉死处）逐一备案于本头：

1. **生成序（任9）**：先指派双选腿 D（k~λ，β 落位于 14 腿全域），再从余腿
   按 ε-弃腿倾向补足 9 腿（L9⊇D 构造性保证「选定 9 腿内 k∈{0..3}」）。
   「先选 9 再双选」与「先双选再补」两序冻结文本均未钉死——取后者（精确
   可算），差异属实现层；14场 同一落位机制单源。
2. **λ 并格语义**：λ=(λ0,λ1,λ2,λ_{3+}) 四格（prereg 裁④）；k=4 并入 k=3
   格建模（14场 k=4 子集折算为 k=3——稀疏格动机即并格；任9 格 3+=k=3 恰
   同构，无需重归一）。
3. **网格（实现层）**：κ=np.logspace(0,log10(16),12)（裁③ [1,16] 12 点，
   端点含 16）；β∈{−2,−1,−0.5,0,0.5,1,2}（7）；ε∈{0,0.5,1,2}（4）——
   336 点全组合全判（禁挑格）。
4. **λ 估计**：每网格点内 λ̂=train 三面 raw deviance 总和最小的单纯形
   内点（SLSQP，确定性多起点：5 起点；E 面线性于 λ——核子张量预计算后
   内点优化廉价）。
5. **选点与门**：判读点=全网格 train raw deviance 总和最小者（唯一）；
   三面门=该点 test 三面 |z|≤2（E-39 同法 z，φ̂=判读面自身）；任一其他
   网格点三面全过而选点不过 ⇒ 「无法识别（选点-门冲突）」留痕禁挑格。
6. **增量门（裁②）**：主面 W_rj+至少一辅面（W1/W2）对基线 B 冻结分母
   CRPS 改进 ≥10%，且主面期层 block bootstrap（期=块，B=2,000、
   seed 20261117、百分位 CI）下界>0。基线 B 逐期 CRPS 本票复现
   （predict_b_base+L̂+φ̂_train+种子抽样，同 gate2 协议；聚合值对冻结
   分母（66.8/1005.7/4269.5 均匀·4025.6 热门装载）核对 |Δ|≤2%（MC 噪声
   档）——漂移即装配 bug）。配对比较=同种子共随机数（uniform 级 CRN：
   同 rng 流不同 μ/φ 的相关抽样——方差缩减标准技术）。
7. **代数（selftest 钉死）**：E1=N·F14·Σλ_k·e_k(w̃r)/e_k(w̃)；
   E2=N·[Σλ_k(T1_k+T2_k)/e_k(w̃)−14·F14·Σλ_k A_k]（e13−14·e14 分解，
   T1/T2 见代码）；E9=N9·Σλ_k/e_k(w̃)·Σ_{|D|=k}∏_D(w̃r/f̃)·F14·
   e_5(b|∖D)/e_5(u|∖D)（b=u/f̃，逐 D 排除法向量化）。配置
   (κ=1,λ=(1,0,0,0),ε=0) 必须逐位复现 predict_b_base 的 b1/b2/b9u
   （E-47 基线 B 基底）——锚一致性的机械断言；随机合成 14 腿×3 组
   (κ,β,ε) 对暴力枚举（生成序字面）逐位对照。
8. **公平性与红线**：零策略收益推断；E-25 红线（人群生成过程假设≠份额
   实测）；κ 识别成功只做校准不当信号；raw deviance 选点（禁归一 quasi，
   E-43 修订 R1）；d1/d9 派彩诊断随报（lift 修注数则派彩过冲的看门）。
9. **数据面**：快照纪律同 gate2——sqlite .backup 至 /tmp/e71-route-c/
   goalx-ro.db（ro）；duckdb read_only；bronze 只读；零写库。装配钉值
   核对（PIN：n=357/train 173/test 184 等）漂移即退出（读前崩溃纪律）。
10. **判读词（prereg §4 逐字）**：方向 A（三面+增量门双过）⇒ 构票回测票
    解锁（另开再人裁，「池面转正」表述仍禁）；方向 B（全网格三面全拒）
    ⇒ 假设族出清（E-22 修正口径维持，留门=份额实测新介质）；无法识别
    分立附数。

【修订 2——E-71 支付单位与奖级守恒修复（2026-11-18，edge-correct 票 03，
append-only 不回改上文；原协议重读，判别面/增量门/选点零改动）】

- **基本注数（实体票口径）**：λ_k 按预注册定义为**实体票**上恰 k 个双选
  腿的分布，k 个双选展开 2^k 基本注 ⇒ 实体票数 T=N/Σλ_k·2^k（N=sale/2）
  而非旧实现的 N。核_k=每实体票期望中奖注数（一等奖全对组合每票至多
  1 张——2^k 在票数折算不在核内乘），面值=T·Σ_kλ_k·核_k
  =N·t_scale·Σ_kλ_k·核_k（t_scale=1/Σλ_k·2^k，faces()/fit 内部统一
  折算）；守恒：T·Σλ_k2^k=N 基本注=销售额/2 元单价（金值门钉死）。
- **二等奖兄弟注**：全覆盖复式票除一等奖外还有「某一个双选取错、其余
  全对」的二等奖基本注（全覆盖 k=1→1/2→2/3→3 注）；双选腿观测落第三向
  （未覆盖）时两选项皆错=各一张二等奖注（每未覆盖双选腿 2 注，J3 D1 的
  k=1 先例语义 I·(…+1)+2(1−I) 推广）。核式修正：
  K2[k] 的 e13(h)−14·e14(h) ⇒ e13(h)+Σ_{j∈D,cov_j=0}LOO_j−(14−k)·e14(h)
  （k=0 格不变）。旧式把双选当覆盖指示量，漏掉兄弟基本注。
- **金值一致门（冻结判据裁 1）**：独立结算器（枚举 3^14 全部基本票逐张
  结算 成本/一等/二等/任九）为金值，与解析 faces 逐位一致是重跑前置
  条件——pytest 常驻门=
  apps/backend/tests/unit/test_e71_unit_fix.py（兄弟注钉值 k=1/2/3、
  未覆盖 2 注、注数守恒 2^k、三组网格+分离 λ 形态逐位一致）。
- raw_dev 损失函数**不动**（换标准 Poisson deviance 另列修订，不与本
  修复混车）；E-39 三面门语义不动。
- **线性声明澄清（correctness 批修 F5，append-only）**：t_scale 折算后
  faces 对 λ 整体为**有理式**（分子 Σλ_k·核_k 与分母 Σλ_k·2^k 皆线性），
  头注 §4「E 面线性于 λ」及核子张量段注释/输出文本「λ-线性核」按
  「核_k 线性于 λ、faces=N·t_scale(λ)·线性组合」理解——核子张量预计算
  与 SLSQP 内点优化的廉价性前提不受影响（t_scale 为标量函数，逐迭代
  代价一次 dot）。

用法（从工作树根）：
  uv run python docs/plans/edge-iterate-20261116/research/13-route-c-parlay/run_route_c.py --stage {selftest,run}
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import itertools
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
_PLAN = HERE.parents[1]
_J3_PATH = _PLAN.parents[0] / "edge-frontier-20261113" / "research" / "02-pool-endgame" / "run_j3.py"
_GATE2_PATH = _PLAN.parents[0] / "edge-deep-20261113" / "research" / "c-line" / "e47-gate2-baselines.py"
SNAPSHOT = "/tmp/e71-route-c/goalx-ro.db"
REPORTS = _PLAN / "reports"
RAW_OUT = REPORTS / "13-raw-output.txt"
LEDGER_JSON = REPORTS / "13-machine-ledger.json"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


j3 = _load("run_j3", _J3_PATH)

# gate2（E-47 闸②）板转正后其模块级 J3_PATH 相对路径已断（原 .scratch 位置），
# 其 j3 依赖改为本脚本直载；以下统计纯函数自 gate2 最小拷贝（逐字，出处注记；
# J3 对 E-39 复算器同法先例）——零逻辑漂移由 selftest 锚一致性断言背书。
quasi_phi = j3.quasi_phi
elementary_9 = j3.elementary_9
CURRENT_PRIZE_RATE = j3.CURRENT_PRIZE_RATE
TIER1_SHARE_14 = j3.TIER1_SHARE_14
CAP_PER_NOTE = j3.CAP_PER_NOTE
C14_9 = j3.C14_9


def raw_dev(w: np.ndarray, e: np.ndarray) -> float:
    """raw（未归一）deviance=Σ(W−E)²/E——选择判据（禁归一 quasi，修订 R1）。"""
    return float(((w - e) ** 2 / np.maximum(e, 1e-9)).sum())


def z_face(w: np.ndarray, e: np.ndarray) -> float:
    """E-39 同法 OOS z：φ̂=判读面自身 quasi-φ（下限 1）。"""
    return float((w.sum() - e.sum()) / math.sqrt(max(quasi_phi(w, e), 1.0) * e.sum()))


def predict_b_base(periods_):
    """基线 B 需求侧基底（fair 锚、乘积独立）：E1/E2/E9u/E9f（未乘 L̂）。"""
    e1s, e2s, e9us, e9fs = [], [], [], []
    for p in periods_:
        x = np.array([f[o] for f, o in p["legs"]], dtype=float)
        x14 = float(np.prod(x))
        sumrel = float(sum((1.0 - xi) / xi for xi in x))
        n = p["sale"] / 2.0
        e1s.append(n * x14)
        e2s.append(n * x14 * sumrel)
        n9 = p["rj_sale"] / 2.0
        e9us.append(n9 * elementary_9(list(x)) / C14_9)
        maxf = [max(f) for f, _o in p["legs"]]
        e9fs.append(n9 * elementary_9([xi * m for xi, m in zip(x, maxf)])
                    / elementary_9(maxf))
    return np.array(e1s), np.array(e2s), np.array(e9us), np.array(e9fs)


def predictive_draws(mu: np.ndarray, phi: float, rng: np.random.Generator) -> np.ndarray:
    """quasi-Poisson 参数 bootstrap（逐期一行，n_draw 列）。φ=1 退化 Poisson。"""
    out = np.empty((len(mu), N_DRAW))
    for i, m in enumerate(mu):
        if phi > 1.0 + 1e-12:
            lam = rng.gamma(shape=m / (phi - 1.0), scale=phi - 1.0, size=N_DRAW)
            out[i] = rng.poisson(lam)
        else:
            out[i] = rng.poisson(m, size=N_DRAW)
    return out


def crps_sample(draws: np.ndarray, y: float) -> float:
    """CRPS 的样本估计：mean|X−y| − 0.5·mean|X−X'|（成对和用排序闭式）。"""
    xs = np.sort(draws)
    n = xs.size
    pair = 2.0 * float(np.sum((2.0 * np.arange(1, n + 1) - n - 1.0) * xs)) / (n * n)
    return float(np.mean(np.abs(xs - y)) - 0.5 * pair)


def payout_logmae(periods_, e1: np.ndarray, e9: np.ndarray, lift1: float = 1.0,
                   lift9: float = 1.0) -> dict:
    """E-39 d1/d9 log-MAE/bias 公式口径（[E-39 L581-596] 形式；E 面乘 L̂）。"""
    lmae1, bias1, lmae9, bias9 = [], [], [], []
    for p, e1p, e9p in zip(periods_, e1, e9):
        if p["w1"] > 0 and e1p > 0:
            fund1 = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
            d_pred = min(fund1 / (e1p * lift1), CAP_PER_NOTE)
            d_act = p["prize1"] / p["w1"]
            lr = math.log(max(d_pred, 1.0)) - math.log(max(d_act, 1.0))
            lmae1.append(abs(lr))
            bias1.append(lr)
        if p["rj_w"] > 0 and e9p > 0:
            fund9 = CURRENT_PRIZE_RATE * p["rj_sale"]
            d_pred9 = min(fund9 / (e9p * lift9), CAP_PER_NOTE)
            d_act9 = p["rj_prize"] / p["rj_w"]
            lr9 = math.log(max(d_pred9, 1.0)) - math.log(max(d_act9, 1.0))
            lmae9.append(abs(lr9))
            bias9.append(lr9)
    return {
        "d1_mae": float(np.mean(lmae1)) if lmae1 else None,
        "d1_bias": float(np.mean(bias1)) if bias1 else None,
        "d1_n": len(lmae1),
        "d9_mae": float(np.mean(lmae9)) if lmae9 else None,
        "d9_bias": float(np.mean(bias9)) if bias9 else None,
        "d9_n": len(lmae9),
    }


# 网格与常数（头注 §3/§6）
KAPPA_GRID = tuple(float(k) for k in np.logspace(0, math.log10(16.0), 12))
BETA_GRID = (-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0)
EPS_GRID = (0.0, 0.5, 1.0, 2.0)
SEED_BASE = 20261117
N_DRAW = 20_000
B_BOOT = 2_000
# 修订 2（E-71）：k 个双选展开 2^k 基本注——实体票数 T=N/Σλ_k·2^k（N=sale/2）；
# 核_k=**每实体票**期望中奖注数（一等奖全对组合每票至多 1 张、二等奖兄弟注
# 已入核），面值=T·Σ_kλ_k·核_k=N·Σ_kλ_k·核_k/Σλ_k·2^k（头注修订 2）。
_POW2 = np.array([1.0, 2.0, 4.0, 8.0])


def t_scale(lam: np.ndarray) -> float:
    """实体票数折算：T/N=1/Σλ_k·2^k（λ=实体票双选度分布）。"""
    return 1.0 / float(np.dot(np.asarray(lam, float), _POW2))


def scaled_face(k_row, lam: np.ndarray, n):
    """面值折算单点（correctness 批修 F1）：n·t_scale(λ)·(K@λ)。

    修订 2 实体票口径的 T 折算原先散布 7 处手工同步（faces/fit_lambda.
    faces/faces_at/e9_at/obj9/e9_tr_sel/E1E2 诊断），金值门只覆盖
    PeriodFace.faces 一处——收敛为本 helper 供全部路径调用，折算语义
    单点可审（E1 的 F14 因子由调用处乘，不入本式）。
    """
    return n * t_scale(lam) * (np.asarray(k_row) @ lam)
# 装配钉值（gate2 PIN 逐字拷贝——板转正路径断，见头注）。面级钉=硬门
# （判读面身份：n/train/test/双 sumN）；库级覆盖计数=信息审计（2026-11-17
# 实测漂移：ttt14 1625→1627、goals4 113→128、drop_unres 1125→1127——
# E-46 goals4 兜底回填等 11-14 后新入库行，全部落入 drop 阶段不进判读面，
# 面级钉逐位不动=读数零漂移；此差异属库演进非装配 bug，转注记不改门）。
# 2026-11-20 人裁（全按推荐 A+留门B）：面演进重钉——2026-11-18 08:45Z corpus 重建
# （gold_features_v2 分区覆写）使 26078 期新配入面（+1/184 期≪2% 容差，基线 B
# 分母仍复现 E-47 冻结数）；差量账=reports/13-rev2-rerun-blocked.md。旧钉存史。
PIN_FACE = {"n_sample": 358, "train_n": 173, "test_n": 185,
            "train_sumN": 2777522097.0, "test_sumN": 2701328570.0}
PIN_DB_INFO = {"n_ttt14": 1625, "n_goals4": 113, "drop_list": 143, "drop_unres": 1125}
DEN_FROZEN = {"W1": 66.8, "W2": 1005.7, "W_rj_u": 4269.5, "W_rj_f": 4025.6}
DEN_TOL = 0.02  # 基线 B 复现聚合对冻结分母容差（MC 噪声档，头注 §6）


# --------------------------------------------------------------- 对称函数件


def esp(x: np.ndarray, kmax: int) -> np.ndarray:
    """e_0..e_kmax of ∏(1+x_l t)（DP；返回长 kmax+1 数组）。"""
    out = np.zeros(kmax + 1)
    out[0] = 1.0
    for xi in x:
        out[1:] += xi * out[:-1]
    return out


def exclude_multi_rows(base: np.ndarray, idx: np.ndarray, x: np.ndarray) -> np.ndarray:
    """对每行排除 idx 行内多个元素（idx: n×k 列；x: 14 向量）→ (n, len(base))。"""
    cur = np.tile(base, (idx.shape[0], 1))
    for t in range(idx.shape[1]):
        xjs = x[idx[:, t]]
        nxt = np.zeros_like(cur)
        nxt[:, 0] = 1.0
        for m in range(1, cur.shape[1]):
            nxt[:, m] = cur[:, m] - xjs * nxt[:, m - 1]
        cur = nxt
    return cur


# —— 全局子集/配对表（与期、网格无关，一次构建）——
# _SUBS[k−1]=C(14,k)×k 索引；_PAIR_* =（D,E）配对（|D|≤3、|E|=5、D∩E=∅）
# ——K9 的直接枚举件（头注 §7：排除法在 fw 极端小（重热门腿第二向实现，
# κ 高权 f̃~1e-7）时系数跨 1e32 量级灾难性消没出负核——实测 2026-11-17
# κ=7.51×β=−2 抓出；直接积商路径无数值消没）。
_SUBS = [np.array(list(itertools.combinations(range(14), k)), dtype=int) for k in (1, 2, 3)]
_PAIR_D: list[np.ndarray] = []   # 每行 D 的成员（pad=-1）
_PAIR_E: list[np.ndarray] = []   # 每行 E 的成员
_PAIR_K: list[int] = []          # 每行 k=|D|
_DUNIQ: list[np.ndarray] = []    # 每 k 的唯一 D 表
_DROW: list[np.ndarray] = []     # 行 → 唯一 D 行 映射
for _k in range(4):
    dtab = (np.full((1, 3), -1, dtype=int) if _k == 0 else
            np.pad(_SUBS[_k - 1], ((0, 0), (0, 3 - _k)), constant_values=-1))
    _DUNIQ.append(dtab)
    rows_d, rows_e, drow = [], [], []
    for _di in range(dtab.shape[0]):
        members = [m for m in dtab[_di] if m >= 0]
        rest = [i for i in range(14) if i not in members]
        esubs = np.array(list(itertools.combinations(rest, 5)), dtype=int)
        rows_d.append(np.broadcast_to(dtab[_di], (esubs.shape[0], 3)).copy())
        rows_e.append(esubs)
        drow.append(np.full(esubs.shape[0], _di))
    _PAIR_D.append(np.concatenate(rows_d) if rows_d else np.zeros((0, 3), int))
    _PAIR_E.append(np.concatenate(rows_e) if rows_e else np.zeros((0, 5), int))
    _DROW.append(np.concatenate(drow) if drow else np.zeros(0, int))


def _prod_pad(x: np.ndarray, idx: np.ndarray, width: int) -> np.ndarray:
    """逐行 ∏ x[idx]（pad=-1 → 因子 1）。"""
    out = np.ones(idx.shape[0])
    for t in range(width):
        col = idx[:, t]
        out *= np.where(col >= 0, x[np.clip(col, 0, len(x) - 1)], 1.0)
    return out


# --------------------------------------------------------------- 每期派生量（κ/β/ε 的公共件）


class PeriodFace:
    """一期在 (κ,β,ε) 下的核子（头注 §7 代数；向量化）。"""

    def __init__(self, legs, kappa: float, beta: float, eps: float) -> None:
        f = np.array([np.asarray(l[0], float) for l in legs])  # (14,3)
        o = np.array([l[1] for l in legs], int)
        ft = np.power(f, kappa)
        ft = ft / ft.sum(axis=1, keepdims=True)  # f̃=κ 加权归一 fair
        self.fw = ft[np.arange(14), o]  # f̃_{ω_l}
        self.F14 = float(np.prod(self.fw))
        top2 = np.argsort(f, axis=1)[:, -2:]
        self.cov = np.array([1.0 if o[i] in top2[i] else 0.0 for i in range(14)])
        hot = f.max(axis=1)
        self.w = np.power(hot, beta)  # 双选落位权（尺度不变）
        self.u = np.power(1.0 - hot, eps)  # 弃腿倾向
        self.wr = self.w * self.cov / self.fw  # E9 的 D-权重 w̃r/f̃

    def kernels(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(K1, K2, K9) 各长 4——E 面线性于 λ（头注 §7；全积路径）。

        K2 用逐子集 leave-one-out 全积式（correctness 复查 F1 修正：T1 的
        S_v−Σ_差分在 0.98 级重热门腿+冷二向实现时大量级差消没〔实测
        κ≥12 E2 相对误差至 5e-1〕——h∈[0,1] 的 LOO 前后缀积无动态范围爆炸）。
        """
        e_w = esp(self.w, 3)
        a = self.w * self.cov / self.fw
        # K1[k] = e_k(w̃r)/e_k(w̃)（乘积和 DP，无消没）
        K1 = esp(a, 3) / e_w
        # K2[k] = Σ_{|D|=k} ∏_D w̃·(e13(h) + Σ_{j∈D,cov_j=0}LOO_j − (14−k)·e14(h))
        #        / e_k(w̃)（修订 2：二等奖兄弟注——全覆盖 k 张「某一双选取错
        # 其余全对」注 + 未覆盖双选腿两选项皆错各 1 注；(14−k)=非双选腿的
        # 一等→二等净扣。旧式 e13−14·e14 漏兄弟注）
        K2 = np.zeros(4)
        prod0 = float(np.prod(self.fw))
        K2[0] = float(np.sum(prod0 / self.fw) - 14.0 * prod0)
        for k in (1, 2, 3):
            subs = _SUBS[k - 1]
            n = subs.shape[0]
            h = np.broadcast_to(self.fw, (n, 14)).copy()
            h[np.arange(n)[:, None], subs] = self.cov[subs]
            pre = np.ones((n, 14))
            suf = np.ones((n, 14))
            for i in range(1, 14):
                pre[:, i] = pre[:, i - 1] * h[:, i - 1]
            for i in range(12, -1, -1):
                suf[:, i] = suf[:, i + 1] * h[:, i + 1]
            loo = pre * suf  # LOO_j = ∏_{l≠j} h_l（h=0 位=排除该位后的积）
            e13 = loo.sum(axis=1)
            e14 = np.prod(h, axis=1)
            # 未覆盖双选腿（cov=0）：其两选项皆错——两组合张二等奖注，
            # e13 已计 1·LOO_j，补第 2 张（全覆盖腿 h_j=1 不补：兄弟注由
            # (14−k)·e14 的 k 张净扣差承载）
            unc = ((1.0 - self.cov)[subs] * loo[np.arange(n)[:, None], subs]).sum(axis=1)
            wD = np.prod(self.w[subs], axis=1)
            K2[k] = float(np.sum(wD * (e13 + unc - (14.0 - k) * e14))) / e_w[k]
        # K9：（D,E）直接配对枚举（全积商；e_5(u|∖D) 用 u 向量安全排除——
        # u∈[0,1] 系数 ≤C(14,5) 无量级差）
        e_u_full = esp(self.u, 5)
        K9 = np.zeros(4)
        for k in range(4):
            dtab = _DUNIQ[k]
            e_u_ex = (np.full(_PAIR_D[k].shape[0], e_u_full[5]) if k == 0 else
                      exclude_multi_rows(e_u_full, dtab[:, :k], self.u)[:, 5])
            pd, pe, drow = _PAIR_D[k], _PAIR_E[k], _DROW[k]
            wD = _prod_pad(self.w, pd, 3)
            uE = _prod_pad(self.u, pe, 5)
            covD = _prod_pad(self.cov, pd, 3)
            fwD = _prod_pad(self.fw, pd, 3)
            fwE = _prod_pad(self.fw, pe, 5)
            kernel = self.F14 * covD / (fwD * fwE)
            good = (covD > 0) & (e_u_ex[drow] > 0)
            K9[k] = float(
                np.sum(wD[good] * uE[good] * kernel[good] / e_u_ex[drow[good]])
            ) / e_w[k]
        return K1, K2, K9

    def faces(self, lam: np.ndarray, n1: float, n9: float) -> tuple[float, float, float]:
        """E1/E2/E9 期望注数（修订 2 实体票口径）。

        n1/n9=基本注总数 N（sale/2、rj_sale/2）；λ=实体票分布 ⇒ 实体票数
        T=N/Σλ_k·2^k=t_scale·N；核=每实体票期望（兄弟注已在 K2 逐 k 内含，
        头注修订 2）：E*=N·t_scale·Σ_kλ_k·核_k。
        """
        K1, K2, K9 = self.kernels()
        e1 = self.F14 * scaled_face(K1, lam, n1)  # T 折算单点=scaled_face（F1）
        e2 = scaled_face(K2, lam, n1)
        e9 = scaled_face(K9, lam, n9)
        return e1, e2, e9


# --------------------------------------------------------------- selftest（钉代数+锚一致性）


def _brute_force(legs, lam, beta, eps, kappa) -> tuple[float, float, float]:
    """暴力枚举（头注 §1 生成序字面；修订 2 实体票口径）。

    D⊆14（|D|≤3，落位∝∏w）× 弃腿 E⊆14∖D（|E|=5，∝∏u）；实体票展开
    2^k 基本注=双选腿 top2 两向全组合（字面枚举每个组合）。返回**每实体票**
    期望中奖注数（E1/E2/E9）；faces(lam,1,1)=本值/Σλ_k·2^k。
    E2 逐组合计数：双选腿全对组合承担「恰一单选腿错」张数、恰一双选腿
    错组合（兄弟注；未覆盖腿两选项各一张）各承担「单选全对」1 张。
    """
    f = np.array([np.asarray(l[0], float) for l in legs])
    o = np.array([l[1] for l in legs], int)
    ft = np.power(f, kappa)
    ft = ft / ft.sum(axis=1, keepdims=True)
    fw = ft[np.arange(14), o]
    top2 = np.argsort(f, axis=1)[:, -2:]
    cov = np.array([1.0 if o[i] in top2[i] else 0.0 for i in range(14)])
    hot = f.max(axis=1)
    w = np.power(hot, beta)
    u = np.power(1.0 - hot, eps)
    e1 = e2 = e9 = 0.0
    for k in range(4):
        subs = list(itertools.combinations(range(14), k))
        ew = float(np.sum([np.prod([w[i] for i in D]) for D in subs]))
        for D in subs:
            pD = lam[k] * float(np.prod([w[i] for i in D])) / ew
            if pD == 0.0:
                continue
            combos = list(itertools.product(*[tuple(int(x) for x in top2[i]) for i in D]))
            miss_d = [sum(cl != o[l] for l, cl in zip(D, cb)) for cb in combos]
            n_hit = float(sum(1 for m in miss_d if m == 0))   # 双选腿全对组合数
            n_one = float(sum(1 for m in miss_d if m == 1))   # 恰一双选腿错组合数
            others = [l for l in range(14) if l not in D]
            alls = float(np.prod([fw[l] for l in others]))    # 单选腿全对概率
            one_s = float(np.sum([(1.0 - fw[j]) * float(np.prod([fw[l] for l in others if l != j]))
                                  for j in others]))          # 恰一单选腿错
            e1 += pD * n_hit * alls
            e2 += pD * (n_hit * one_s + n_one * alls)
            drops = list(itertools.combinations(others, 5))
            zu = float(np.sum([np.prod([u[i] for i in E]) for E in drops]))
            for E in drops:
                pE = float(np.prod([u[i] for i in E])) / zu
                kept = [i for i in range(14) if i not in E]
                e9 += pD * pE * n_hit * float(np.prod([fw[l] for l in kept if l not in D]))
    return e1, e2, e9


def selftest() -> None:
    rng = np.random.default_rng(7)
    rng2 = np.random.default_rng(11)  # 角点腿组的独立流（可复现）
    f = rng.dirichlet([2, 2, 2], size=14)
    legs = [(f[i].tolist(), int(rng.integers(0, 3))) for i in range(14)]
    lam = np.array([0.72, 0.18, 0.08, 0.02])
    lam2 = float(np.dot(lam, _POW2))  # 修订 2：brute 为每实体票口径，faces=brute/T
    for kappa, beta, eps in ((1.0, 0.5, 1.0), (3.2, -1.0, 0.5), (8.0, 2.0, 2.0),
                             (7.511447285293652, -2.0, 0.0)):  # 数值角点（消没 bug 抓出点）
        b1, b2, b9 = _brute_force(legs, lam, beta, eps, kappa)
        pf = PeriodFace(legs, kappa, beta, eps)
        E1, E2, E9 = pf.faces(lam, 1.0, 1.0)
        assert abs(E1 - b1 / lam2) < 1e-9 * max(1.0, abs(b1)), f"E1 代数漂移 {E1} vs {b1}"
        assert abs(E2 - b2 / lam2) < 1e-9 * max(1.0, abs(b2)), f"E2 代数漂移 {E2} vs {b2}"
        assert abs(E9 - b9 / lam2) < 1e-9 * max(1.0, abs(b9)), f"E9 代数漂移 {E9} vs {b9}"
    # 锚一致性：κ=1、λ=(1,0,0,0)、ε=0 ⇒ 逐位复现 predict_b_base 基底
    # （Σλ2^k=1：单选票实体票=基本注，v=λ）
    lam0 = np.array([1.0, 0.0, 0.0, 0.0])
    pf = PeriodFace(legs, 1.0, 0.0, 0.0)
    E1, E2, E9 = pf.faces(lam0, 1.0, 1.0)
    b1s, b2s, b9us, _ = predict_b_base([{"legs": legs, "sale": 2.0, "rj_sale": 2.0}])
    assert abs(E1 - b1s[0]) < 1e-12, f"锚一致性 E1 {E1} vs {b1s[0]}"
    assert abs(E2 - b2s[0]) < 1e-12, f"锚一致性 E2 {E2} vs {b2s[0]}"
    assert abs(E9 - b9us[0]) < 1e-12, f"锚一致性 E9 {E9} vs {b9us[0]}"
    # 数值角点巡检（correctness F1 修正件）：0.98 级重热门腿+冷二向实现，
    # 高 κ 下 fw~1e-16——T1 差分旧路径在此相对误差至 5e-1；LOO 全积路径钉死
    f98 = [[0.98, 0.011, 0.009]] * 3 + [list(rng2.dirichlet([2, 2, 2])) for _ in range(11)]
    legs98 = [(f98[i], 1 if i < 3 else int(rng2.integers(0, 3))) for i in range(14)]
    for kap in (7.51, 12.435, 16.0):
        b1, b2, b9 = _brute_force(legs98, lam, -1.0, 1.0, kap)
        pf = PeriodFace(legs98, kap, -1.0, 1.0)
        E1, E2, E9 = pf.faces(lam, 1.0, 1.0)
        assert abs(E1 - b1 / lam2) < 1e-9 * max(1.0, abs(b1)), f"角点 E1 {E1} vs {b1}（κ={kap}）"
        assert abs(E2 - b2 / lam2) < 1e-9 * max(1.0, abs(b2)), f"角点 E2 {E2} vs {b2}（κ={kap}）"
        assert abs(E9 - b9 / lam2) < 1e-9 * max(1.0, abs(b9)), f"角点 E9 {E9} vs {b9}（κ={kap}）"
    print("selftest: 4 组网格暴力对照+3 组 0.98 角点+基线 B 锚一致性全过"
          "（E1/E2/E9 代数钉死；修订 2 实体票口径：faces=brute/Σλ_k·2^k）")


# --------------------------------------------------------------- run


def fit_lambda(K_tr: dict, w_tr: dict, starts: list[np.ndarray]) -> tuple[np.ndarray, float]:
    """SLSQP 单纯形内点：train 三面 raw deviance 总和最小（确定性多起点）。"""
    from scipy.optimize import minimize

    def faces(lam: np.ndarray):
        e1 = K_tr["F14"] * scaled_face(K_tr["K1"], lam, K_tr["n1"])  # F1：T 折算单点
        e2 = scaled_face(K_tr["K2"], lam, K_tr["n1"])  # K2（LOO 式）已内含兄弟注
        e9 = scaled_face(K_tr["K9"], lam, K_tr["n9"])
        return e1, e2, e9

    def obj(lam: np.ndarray) -> float:
        e1, e2, e9 = faces(lam)
        return raw_dev(w_tr["w1"], e1) + raw_dev(w_tr["w2"], e2) + raw_dev(w_tr["w9"], e9)

    best_x, best_f = None, math.inf
    for x0 in starts:
        res = minimize(
            obj, x0, method="SLSQP",
            bounds=[(1e-6, 1.0)] * 4,
            constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1.0}],
            options={"maxiter": 200, "ftol": 1e-12},
        )
        x = np.clip(res.x, 1e-9, None)
        x = x / x.sum()
        f = obj(x)
        if f < best_f - 1e-12:
            best_x, best_f = x, f
    if best_x is None:
        raise RuntimeError("fit_lambda：全部起点失败（NaN/不可行）——fail-loud（correctness F3）")
    return best_x, best_f


def main_run() -> int:
    lines: list[str] = []
    say = lines.append
    say("=" * 78)
    say("票 13 路线 C 跑数 · 显式复式结构建模冻结版 · %s" %
        dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    say("=" * 78)

    # ── 装配 + 钉值核对（J3 复用，零逻辑漂移）──────────────────────────
    jc, by_day_jc, by_day_mf = j3.load_anchors()
    con = j3.open_ro(SNAPSHOT)
    sample, meta = j3.assemble(con, jc, by_day_jc, by_day_mf)
    train = [p for p in sample if p["year"] <= 2022]
    test = [p for p in sample if p["year"] >= 2023]
    checks = {"n_sample": len(sample), "n_ttt14": meta["n_ttt14"],
              "n_goals4": meta["n_goals4"], "drop_list": meta["drop_list"],
              "drop_unres": meta["drop_unres"], "train_n": len(train),
              "test_n": len(test),
              "train_sumN": sum(p["sale"] / 2 for p in train),
              "test_sumN": sum(p["sale"] / 2 for p in test)}
    say("[0) 装配钉值核对]（面级钉硬门——判读面身份；库级计数信息审计）")
    failed = False
    for k, exp in PIN_FACE.items():
        got = checks[k]
        ok = abs(float(got) - float(exp)) <= 0.6
        say("  复现[%s] %-14s got %-18.6g exp %-18.6g %s" %
            ("PASS" if ok else "FAIL", k, float(got), float(exp), ""))
        failed |= not ok
    if failed:
        say("*** 判读面漂移——退出（E-39/E-55 纪律：读前崩溃）***")
        print("\n".join(lines))
        return 2
    for k, exp in PIN_DB_INFO.items():
        delta = float(checks[k]) - float(exp)
        say("  注记[库级] %-14s got %-10.6g gate2 钉 %-10.6g Δ=%+g（库演进信息审计，"
            "非判读面漂移——面级钉全过）" % (k, float(checks[k]), float(exp), delta))

    # ── 核子张量：逐期×逐网格点（E 面线性于 λ——头注 §4）───────────────
    grid = [(k, b, e) for k in KAPPA_GRID for b in BETA_GRID for e in EPS_GRID]
    say("[1) 核子张量] %d 网格点 × %d 期（E1/E2/E9 λ-线性核）" % (len(grid), len(sample)))
    kern = {g: {"F14": np.empty(len(sample)), "K1": np.empty((len(sample), 4)),
                "K2": np.empty((len(sample), 4)), "K9": np.empty((len(sample), 4))}
            for g in grid}
    for i, p in enumerate(sample):
        for g in grid:
            pf = PeriodFace(p["legs"], g[0], g[1], g[2])
            k1, k2, k9 = pf.kernels()
            kern[g]["F14"][i] = pf.F14
            kern[g]["K1"][i] = k1
            kern[g]["K2"][i] = k2
            kern[g]["K9"][i] = k9
    say("  核子完成（%d 点 × %d 期 × E1/E2/E9）" % (len(grid), len(sample)))

    idx_of = {id(p): i for i, p in enumerate(sample)}
    tr_idx = np.array([idx_of[id(p)] for p in train])
    te_idx = np.array([idx_of[id(p)] for p in test])
    w1_tr = np.array([p["w1"] for p in train], float)
    w2_tr = np.array([p["w2"] for p in train], float)
    w9_tr = np.array([p["rj_w"] for p in train], float)
    w1_te = np.array([p["w1"] for p in test], float)
    w2_te = np.array([p["w2"] for p in test], float)
    w9_te = np.array([p["rj_w"] for p in test], float)
    n1_tr = np.array([p["sale"] / 2.0 for p in train])
    n9_tr = np.array([p["rj_sale"] / 2.0 for p in train])
    n1_te = np.array([p["sale"] / 2.0 for p in test])
    n9_te = np.array([p["rj_sale"] / 2.0 for p in test])
    starts = [np.array([0.25] * 4), np.array([0.97, 0.01, 0.01, 0.01]),
              np.array([0.6, 0.37, 0.02, 0.01]), np.array([0.4, 0.3, 0.25, 0.05]),
              np.array([0.85, 0.1, 0.04, 0.01])]

    def faces_at(g, lam, idx, n1, n9):
        kr = kern[g]
        e1 = kr["F14"][idx] * scaled_face(kr["K1"][idx], lam, n1)  # F1：T 折算单点
        e2 = scaled_face(kr["K2"][idx], lam, n1)  # K2（LOO 式）已内含兄弟注
        e9 = scaled_face(kr["K9"][idx], lam, n9)
        return e1, e2, e9

    say("[2) 全网格逐点：λ̂（SLSQP）+ train raw dev + test 三面 z（禁挑格）")
    rows = []
    for g in grid:
        K_tr = {"F14": kern[g]["F14"][tr_idx], "K1": kern[g]["K1"][tr_idx],
                "K2": kern[g]["K2"][tr_idx], "K9": kern[g]["K9"][tr_idx],
                "n1": n1_tr, "n9": n9_tr}
        w_tr = {"w1": w1_tr, "w2": w2_tr, "w9": w9_tr}
        lam_hat, dev_tr = fit_lambda(K_tr, w_tr, starts)
        e1t, e2t, e9t = faces_at(g, lam_hat, te_idx, n1_te, n9_te)
        for tag, et in (("E1", e1t), ("E2", e2t), ("E9", e9t)):
            if not np.all(np.isfinite(et)) or et.sum() <= 0:
                say("*** 面 %s 非有限/非正：网格 %s λ̂=%s e[min]=%g sum=%g"
                    "——装配/数值 bug，读前崩溃（E-39 纪律）***"
                    % (tag, g, lam_hat.tolist(), et.min() if len(et) else float("nan"),
                       et.sum()))
                RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
                print("\n".join(lines))
                return 2
        rows.append({
            "kappa": g[0], "beta": g[1], "eps": g[2], "lam": lam_hat.tolist(),
            "train_raw_dev_total": dev_tr,
            "test_z": [z_face(w1_te, e1t), z_face(w2_te, e2t), z_face(w9_te, e9t)],
            "_faces_te": (e1t, e2t, e9t),
        })
    rows.sort(key=lambda r: r["train_raw_dev_total"])
    sel = rows[0]
    say("  train raw deviance 最小 5 点（κ,β,ε, dev, λ̂, test z1/z2/z9）：")
    for r in rows[:5]:
        say("    κ=%.2f β=%+.1f ε=%.1f dev=%12.1f λ=%s z=(%+.2f,%+.2f,%+.2f)" %
            (r["kappa"], r["beta"], r["eps"], r["train_raw_dev_total"],
             np.round(r["lam"], 3).tolist(), *r["test_z"]))
    z_arr = np.array([r["test_z"] for r in rows])
    any_pass = [r for r in rows if all(abs(z) <= 2.0 for z in r["test_z"])]
    sel_pass = all(abs(z) <= 2.0 for z in sel["test_z"])
    say("  全网格 test z 范围：z1∈[%+.2f,%+.2f] z2∈[%+.2f,%+.2f] z9∈[%+.2f,%+.2f]" %
        (z_arr[:, 0].min(), z_arr[:, 0].max(), z_arr[:, 1].min(), z_arr[:, 1].max(),
         z_arr[:, 2].min(), z_arr[:, 2].max()))
    say("  三面全过点数（|z|≤2×3）：全网格 %d/%d；选点过=%s" %
        (len(any_pass), len(rows), sel_pass))

    # ── 基线 B 逐期 CRPS 复现（增量门分母；头注 §6）────────────────────
    say("[3) 基线 B 逐期 CRPS 复现]（predict_b_base+L̂+φ̂_train；聚合对冻结分母核对 |Δ|≤2%）")
    b1_tr, b2_tr, b9u_tr, b9f_tr = predict_b_base(train)
    b1_te, b2_te, b9u_te, b9f_te = predict_b_base(test)
    L1 = float(w1_tr.sum() / b1_tr.sum())
    L2 = float(w2_tr.sum() / b2_tr.sum())
    L9u = float(w9_tr.sum() / b9u_tr.sum())
    L9f = float(w9_tr.sum() / b9f_tr.sum())
    phiB = {"W1": max(quasi_phi(w1_tr, b1_tr * L1), 1.0),
            "W2": max(quasi_phi(w2_tr, b2_tr * L2), 1.0),
            "W_rj_u": max(quasi_phi(w9_tr, b9u_tr * L9u), 1.0),
            "W_rj_f": max(quasi_phi(w9_tr, b9f_tr * L9f), 1.0)}
    den_faces = {"W1": b1_te * L1, "W2": b2_te * L2,
                 "W_rj_u": b9u_te * L9u, "W_rj_f": b9f_te * L9f}
    den_crps = {}
    den_ok = True
    for fi, (face, w_te) in enumerate((("W1", w1_te), ("W2", w2_te),
                                       ("W_rj_u", w9_te), ("W_rj_f", w9_te))):
        rng = np.random.default_rng(SEED_BASE + fi)
        draws = predictive_draws(den_faces[face], phiB[face], rng)
        c = np.array([crps_sample(draws[i], w_te[i]) for i in range(len(w_te))])
        den_crps[face] = c
        diff = abs(c.mean() - DEN_FROZEN[face]) / DEN_FROZEN[face]
        den_ok &= diff <= DEN_TOL
        say("  [%s] 复现 mean CRPS=%.1f（冻结 %.1f，|Δ|=%.2f%%）%s" %
            (face, c.mean(), DEN_FROZEN[face], 100 * diff,
             "PASS" if diff <= DEN_TOL else "FAIL"))
    if not den_ok:
        say("*** 基线 B 分母复现漂移 >2%——增量门不可判，退出 ***")
        print("\n".join(lines))
        return 2

    # ── 增量门（仅对判读点=选点；共随机数 vs 基线 B）───────────────────
    say("[4) 增量门] 选点 CRPS（CRN）+ 期层 block bootstrap（B=%d、seed=%d）" %
        (B_BOOT, SEED_BASE))
    e1s, e2s, e9s = sel["_faces_te"]
    lam_sel = np.array(sel["lam"])
    e1_tr_sel, e2_tr_sel, e9_tr_sel = faces_at(
        (sel["kappa"], sel["beta"], sel["eps"]), lam_sel, tr_idx, n1_tr, n9_tr)
    phiN = {"W1": max(quasi_phi(w1_tr, e1_tr_sel), 1.0),
            "W2": max(quasi_phi(w2_tr, e2_tr_sel), 1.0),
            "W_rj": max(quasi_phi(w9_tr, e9_tr_sel), 1.0)}
    new_faces = {"W1": e1s, "W2": e2s, "W_rj": e9s}
    gate_detail = {}
    # 双分母注册（correctness F2 修正）：E-47 注册的 W_rj 增量门分母语义=
    # 「对抗性分母取较小 CRPS 档」⇒ 主判=热门装载档（4025.6），均匀档随行
    # ——单档判读（仅均匀档）会高估主面改进（实测 +14.7% vs 对抗档 +9.6%）。
    gate_specs = (("W1", "W1", w1_te), ("W2", "W2", w2_te),
                  ("W_rj_f", "W_rj_f", w9_te), ("W_rj_u", "W_rj_u", w9_te))
    for fi, (face, den_key, w_te) in enumerate(gate_specs):
        rng = np.random.default_rng(SEED_BASE + fi)
        den_draws = predictive_draws(den_faces[den_key], phiB[den_key], rng)
        rng = np.random.default_rng(SEED_BASE + fi)
        new_face = "W_rj" if face.startswith("W_rj") else face
        new_draws = predictive_draws(new_faces[new_face], phiN[new_face], rng)
        c_new = np.array([crps_sample(new_draws[i], w_te[i]) for i in range(len(w_te))])
        diff_c = den_crps[den_key] - c_new
        improve = float(diff_c.mean() / den_crps[den_key].mean())
        rng = np.random.default_rng(SEED_BASE + 100 + fi)
        idxs = rng.integers(0, len(diff_c), size=(B_BOOT, len(diff_c)))
        boots = diff_c[idxs].mean(axis=1)
        lo, hi = np.percentile(boots, [2.5, 97.5])
        gate_detail[face] = {
            "crps_new": float(c_new.mean()),
            "crps_den": float(den_crps[den_key].mean()),
            "improvement_share": improve,
            "boot_ci95": [float(lo), float(hi)],
            "boot_mean_pos_share": float((boots > 0).mean()),
            "role": ("主判（对抗档=E-47 注册语义）" if face == "W_rj_f" else
                     ("随行（均匀档）" if face == "W_rj_u" else "辅面")),
        }
        say("  [%s%s] new CRPS=%.1f den=%.1f 改进=%.1f%% boot CI=[%+.1f,%+.1f] P(>0)=%.3f" %
            (face, "·主判" if face == "W_rj_f" else "", gate_detail[face]["crps_new"],
             gate_detail[face]["crps_den"], 100 * improve, lo, hi,
             gate_detail[face]["boot_mean_pos_share"]))

    inc_main = (gate_detail["W_rj_f"]["improvement_share"] >= 0.10
                and gate_detail["W_rj_f"]["boot_ci95"][0] > 0)
    inc_aux = any(gate_detail[f]["improvement_share"] >= 0.10 for f in ("W1", "W2"))
    inc_pass = inc_main and inc_aux
    say("  增量门：主面过=%s（≥10%%+CI下界>0）辅面过=%s（≥1 面 ≥10%%）⇒ %s" %
        (inc_main, inc_aux, "PASS" if inc_pass else "FAIL"))

    pay = payout_logmae(test, e1s, e9s, 1.0, 1.0)
    say("  派彩诊断：d1 MAE/bias=%.3f/%+.3f(n=%d) d9 MAE/bias=%.3f/%+.3f(n=%d)" %
        (pay["d1_mae"], pay["d1_bias"], pay["d1_n"], pay["d9_mae"], pay["d9_bias"], pay["d9_n"]))

    # ── 判读（prereg §4 逐字）─────────────────────────────────────────
    say("[5) 判读] 三面门（选点 |z|≤2×3）=%s | 增量门=%s" % (sel_pass, inc_pass))
    if sel_pass and inc_pass:
        verdict = ("方向 A：三面+增量门双过——构票回测票解锁"
                   "（另开再人裁；「池面转正」表述仍禁〔E-22 修正口径〕）")
    elif not any_pass:
        verdict = ("方向 B：全网格三面全拒——假设族出清（已搜索空间内未发现"
                   "〔含显式复式结构族〕；E-22 修正口径维持，留门=份额实测面恢复/"
                   "新介质，不自动换族）")
    else:
        verdict = ("无法识别：三面全过点 %d 个但选点不过门/增量门未过"
                   "（选点-门冲突或功效边界，附数留痕；禁挑格）" % len(any_pass))
    say("  判读词：%s" % verdict)

    ledger = {
        "built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "snapshot": SNAPSHOT,
        "grid": {"kappa": list(KAPPA_GRID), "beta": list(BETA_GRID), "eps": list(EPS_GRID)},
        "assembly_checks": checks,
        "selected": {k: v for k, v in sel.items() if k != "_faces_te"},
        "grid_rows": [{k: v for k, v in r.items() if k != "_faces_te"} for r in rows],
        "three_face_gate": {"selected_pass": sel_pass, "any_pass_n": len(any_pass)},
        "baseline_b_repro": {"L_hat": {"L1": L1, "L2": L2, "L9u": L9u, "L9f": L9f},
                             "phi_train": phiB,
                             "den_crps_mean": {k: float(v.mean()) for k, v in den_crps.items()},
                             "frozen": DEN_FROZEN},
        "increment_gate": gate_detail,
        "increment_pass": bool(inc_pass),
        "payment_diag": pay,
        "verdict": verdict,
        "redlines": "零策略收益推断；E-25 份额代理红线；κ 只做校准不当信号；"
                    "E-22 修正口径（禁池面转正表述）",
    }
    REPORTS.mkdir(exist_ok=True)
    LEDGER_JSON.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("机器账：%s\nraw：%s" % (LEDGER_JSON, RAW_OUT))
    return 0


def main_run_separated() -> int:
    """修订 1 执行：14场-任9 分离参数化（prereg §修订 1 冻结，2026-11-17 人裁）。

    任9 面=显式结构族（选点=train 任9 raw dev；判读=W_rj z 门+增量门对抗档主判）；
    14场 面=基线 B 承载（z 复用 E-47 在案读数，零新参数；族 14场 读数=伴随诊断列）。
    """
    lines: list[str] = []
    say = lines.append
    say("=" * 78)
    say("票 13 修订 1 · 分离参数化执行 · %s" %
        dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    say("=" * 78)
    jc, by_day_jc, by_day_mf = j3.load_anchors()
    con = j3.open_ro(SNAPSHOT)
    sample, meta = j3.assemble(con, jc, by_day_jc, by_day_mf)
    train = [p for p in sample if p["year"] <= 2022]
    test = [p for p in sample if p["year"] >= 2023]
    # 面级钉值硬门（与主跑同一装配——漂移即退出）
    face_pins = {"n_sample": len(sample), "train_n": len(train), "test_n": len(test),
                 "train_sumN": sum(p["sale"] / 2 for p in train),
                 "test_sumN": sum(p["sale"] / 2 for p in test)}
    if any(abs(float(face_pins[k]) - float(PIN_FACE[k])) > 0.6 for k in PIN_FACE):
        say("*** 判读面漂移——退出（修订 1 与主跑同装配门）***")
        print("\n".join(lines))
        return 2
    say("[0) 装配] 面级钉 5/5 全过（同主跑）")

    grid = [(k, b, e) for k in KAPPA_GRID for b in BETA_GRID for e in EPS_GRID]
    say("[1) 核子张量（任9 K9 为主；K1/K2 备诊断）] %d 点 × %d 期" % (len(grid), len(sample)))
    kern = {g: {"K9": np.empty((len(sample), 4)), "K1": np.empty((len(sample), 4)),
                "K2": np.empty((len(sample), 4)), "F14": np.empty(len(sample))}
            for g in grid}
    for i, p in enumerate(sample):
        for g in grid:
            pf = PeriodFace(p["legs"], g[0], g[1], g[2])
            k1, k2, k9 = pf.kernels()
            kern[g]["K9"][i] = k9
            kern[g]["K1"][i] = k1
            kern[g]["K2"][i] = k2
            kern[g]["F14"][i] = pf.F14

    idx_of = {id(p): i for i, p in enumerate(sample)}
    tr_idx = np.array([idx_of[id(p)] for p in train])
    te_idx = np.array([idx_of[id(p)] for p in test])
    w9_tr = np.array([p["rj_w"] for p in train], float)
    w9_te = np.array([p["rj_w"] for p in test], float)
    n9_tr = np.array([p["rj_sale"] / 2.0 for p in train])
    n9_te = np.array([p["rj_sale"] / 2.0 for p in test])
    n1_te = np.array([p["sale"] / 2.0 for p in test])
    w1_te = np.array([p["w1"] for p in test], float)
    w2_te = np.array([p["w2"] for p in test], float)
    starts = [np.array([0.25] * 4), np.array([0.97, 0.01, 0.01, 0.01]),
              np.array([0.6, 0.37, 0.02, 0.01]), np.array([0.4, 0.3, 0.25, 0.05]),
              np.array([0.85, 0.1, 0.04, 0.01])]

    def e9_at(g, lam, idx, n9):
        return scaled_face(kern[g]["K9"][idx], lam, n9)  # F1：T 折算单点

    say("[2) 选点：train 任9 面 raw deviance（修订 1 分离目标）+ 全网格 W_rj test z")
    rows = []
    for g in grid:
        K9_tr = kern[g]["K9"][tr_idx]

        def obj9(lam: np.ndarray) -> float:
            return raw_dev(w9_tr, scaled_face(K9_tr, lam, n9_tr))  # F1：T 折算单点

        from scipy.optimize import minimize
        best_x, best_f = None, math.inf
        for x0 in starts:
            res = minimize(obj9, x0, method="SLSQP", bounds=[(1e-6, 1.0)] * 4,
                           constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1.0}],
                           options={"maxiter": 200, "ftol": 1e-12})
            x = np.clip(res.x, 1e-9, None)
            x = x / x.sum()
            f = obj9(x)
            if f < best_f - 1e-12:
                best_x, best_f = x, f
        if best_x is None:
            raise RuntimeError("fit_lambda(任9)：全部起点失败——fail-loud")
        e9_te = e9_at(g, best_x, te_idx, n9_te)
        if not np.all(np.isfinite(e9_te)) or e9_te.sum() <= 0:
            say("*** W_rj 非有限/非正：网格 %s λ̂=%s——读前崩溃 ***" % (g, best_x.tolist()))
            print("\n".join(lines))
            return 2
        rows.append({"kappa": g[0], "beta": g[1], "eps": g[2], "lam": best_x.tolist(),
                     "train_raw_dev_rj": best_f, "test_z9": z_face(w9_te, e9_te),
                     "_e9_te": e9_te})
    rows.sort(key=lambda r: r["train_raw_dev_rj"])
    sel = rows[0]
    say("  train 任9 raw dev 最小 5 点（κ,β,ε, dev, λ̂, test z9）：")
    for r in rows[:5]:
        say("    κ=%.2f β=%+.1f ε=%.1f dev=%12.1f λ=%s z9=%+.2f" %
            (r["kappa"], r["beta"], r["eps"], r["train_raw_dev_rj"],
             np.round(r["lam"], 3).tolist(), r["test_z9"]))
    z9_arr = np.array([r["test_z9"] for r in rows])
    say("  全网格 z9∈[%+.2f,%+.2f]；任9 z 全过点（|z9|≤2）：%d/%d；选点 z9过=%s" %
        (z9_arr.min(), z9_arr.max(), int((np.abs(z9_arr) <= 2).sum()), len(rows),
         abs(sel["test_z9"]) <= 2))
    # 方向 B 判据：全授权网格任9 z 全拒（修订 1 §3）
    all_rejected_rj = bool(np.all(np.abs(z9_arr) > 2))

    # ── 增量门（选点，双分母，对抗档主判——同主跑协议/种子）────────────
    say("[3) 增量门] 基线 B 复现+选点 CRPS（CRN）+block bootstrap")
    b1_tr, b2_tr, b9u_tr, b9f_tr = predict_b_base(train)
    b1_te, b2_te, b9u_te, b9f_te = predict_b_base(test)
    w1_tr = np.array([p["w1"] for p in train], float)
    w2_tr = np.array([p["w2"] for p in train], float)
    L9u = float(w9_tr.sum() / b9u_tr.sum())
    L9f = float(w9_tr.sum() / b9f_tr.sum())
    phiB = {"W_rj_u": max(quasi_phi(w9_tr, b9u_tr * L9u), 1.0),
            "W_rj_f": max(quasi_phi(w9_tr, b9f_tr * L9f), 1.0)}
    den_faces = {"W_rj_u": b9u_te * L9u, "W_rj_f": b9f_te * L9f}
    e9_tr_sel = scaled_face(
        kern[(sel["kappa"], sel["beta"], sel["eps"])]["K9"][tr_idx],
        np.array(sel["lam"]), n9_tr)  # F1：T 折算单点
    phiN9 = max(quasi_phi(w9_tr, e9_tr_sel), 1.0)
    e9_sel = sel["_e9_te"]
    gate_detail = {}
    for fi, face in enumerate(("W_rj_f", "W_rj_u")):
        rng = np.random.default_rng(SEED_BASE + fi)
        den_draws = predictive_draws(den_faces[face], phiB[face], rng)
        rng = np.random.default_rng(SEED_BASE + fi)
        new_draws = predictive_draws(e9_sel, phiN9, rng)
        c_den = np.array([crps_sample(den_draws[i], w9_te[i]) for i in range(len(w9_te))])
        c_new = np.array([crps_sample(new_draws[i], w9_te[i]) for i in range(len(w9_te))])
        diff_c = c_den - c_new
        improve = float(diff_c.mean() / c_den.mean())
        rng = np.random.default_rng(SEED_BASE + 100 + fi)
        idxs = rng.integers(0, len(diff_c), size=(B_BOOT, len(diff_c)))
        boots = diff_c[idxs].mean(axis=1)
        lo, hi = np.percentile(boots, [2.5, 97.5])
        gate_detail[face] = {
            "crps_new": float(c_new.mean()), "crps_den": float(c_den.mean()),
            "improvement_share": improve, "boot_ci95": [float(lo), float(hi)],
            "boot_mean_pos_share": float((boots > 0).mean()),
            "role": "主判（对抗档）" if face == "W_rj_f" else "随行（均匀档）",
        }
        say("  [%s] new=%.1f den=%.1f 改进=%.1f%% CI=[%+.1f,%+.1f] P(>0)=%.3f" %
            (face, c_new.mean(), c_den.mean(), 100 * improve, lo, hi,
             gate_detail[face]["boot_mean_pos_share"]))
    inc_main = (gate_detail["W_rj_f"]["improvement_share"] >= 0.10
                and gate_detail["W_rj_f"]["boot_ci95"][0] > 0)
    sel_z_pass = abs(sel["test_z9"]) <= 2

    # 14场 伴随诊断列（族选点的 E1/E2 z——不进门；门由基线 B 承载 z=−0.69/−0.56 在案）
    g_sel = (sel["kappa"], sel["beta"], sel["eps"])
    lam_sel = np.array(sel["lam"])
    e1_diag = (kern[g_sel]["F14"][te_idx]
               * scaled_face(kern[g_sel]["K1"][te_idx], lam_sel, n1_te))  # F1：T 折算单点
    e2_diag = scaled_face(kern[g_sel]["K2"][te_idx], lam_sel, n1_te)
    say("[4) 14场 伴随诊断（不进门；门=基线 B 在案 z=−0.69/−0.56）")
    say("  族选点 14场 z：W1 %+.2f W2 %+.2f（诊断列）" %
        (z_face(w1_te, e1_diag), z_face(w2_te, e2_diag)))

    say("[5) 判读] 任9 z 门=%s | 增量门（对抗档主判）=%s | 全网格任9 z 全拒=%s" %
        (sel_z_pass, inc_main, all_rejected_rj))
    if sel_z_pass and inc_main:
        verdict = ("方向 A（修订 1）：任9 z 门+增量门双过——构票回测票解锁"
                   "（另开再人裁；「池面转正」表述仍禁〔E-22 修正口径〕）")
    elif all_rejected_rj:
        verdict = ("方向 B（修订 1）：全授权网格任9 z 全拒——族出清（已搜索空间内"
                   "未发现〔含显式复式结构族分离形态〕；留门=份额实测面恢复/新介质）")
    else:
        verdict = ("无法识别（修订 1）：选点 z9 %s、增量门（对抗档）%s——选点-门"
                   "冲突或功效边界，附数留痕；禁挑格" %
                   ("过" if sel_z_pass else "不过", "过" if inc_main else "不过"))
    say("  判读词：%s" % verdict)

    ledger = {
        "built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "revision": "prereg 12 修订 1（分离参数化，2026-11-17 人裁）",
        "assembly_face_pins": face_pins,
        "selected": {k: v for k, v in sel.items() if k != "_e9_te"},
        "grid_rows": [{k: v for k, v in r.items() if k != "_e9_te"} for r in rows],
        "z9_all_grid_rejected": all_rejected_rj,
        "increment_gate": gate_detail,
        "increment_pass": bool(inc_main),
        "selected_z9_pass": bool(sel_z_pass),
        "diag_14": {"W1_z": z_face(w1_te, e1_diag), "W2_z": z_face(w2_te, e2_diag),
                    "note": "伴随诊断不进门；14场 门=基线 B 承载（E-47 在案）"},
        "baseline_B_rj": {"L9u": L9u, "L9f": L9f, "phi_train": phiB},
        "verdict": verdict,
        "redlines": "零策略收益推断；E-25 份额代理红线；κ 只做校准不当信号；"
                    "E-22 修正口径（禁池面转正表述）",
    }
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "13-revision1-ledger.json").write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    with (REPORTS / "13-raw-output.txt").open("a", encoding="utf-8") as fh:
        fh.write("\n" + "\n".join(lines) + "\n")
    print("\n".join(lines))
    print("机器账：%s" % (REPORTS / "13-revision1-ledger.json"))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "run", "run-separated"), required=True)
    args = parser.parse_args()
    if args.stage == "selftest":
        selftest()
        return 0
    if args.stage == "run-separated":
        return main_run_separated()
    return main_run()


if __name__ == "__main__":
    sys.exit(main())
