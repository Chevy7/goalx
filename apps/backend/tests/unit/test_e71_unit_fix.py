"""E-71 支付单位与奖级守恒金值门（edge-correct-20261118 票 03；冻结判据裁 1）。

独立结算器（本文件自含实现）为金值：对 k=0,1,2,3 生成完整基本票列表——
枚举 3^14 全部选法向量，逐张基本票结算 成本/一等奖（14 全对）/二等奖
（恰 13 对）/任九中奖（保留 9 腿全对）；解析公式=
run_route_c.PeriodFace.faces 必须与金值逐位一致（rel 1e-9，脚本 selftest
先例容差）——一致是路线 C 重跑前置条件（票 03 冻结判据）。

容差语义注记（correctness 批修 F3）：「逐位一致」的实际断言=
pytest.approx(rel=1e-9, abs=1e-12)——真值量级 ≲1e-12 的退化角点
（14 腿 fair 积路径等）实为 abs 1e-12 **地板语义**（两实现各自的
浮点求和序在最后几位可差 ≳1 ulp，地板吸收之），非字面逐位相等；
非退化量级才是 rel 1e-9 主导。

修复语义（E-71 修订 2，实体票口径）：

1. 基本注数：λ_k=实体票上恰 k 个双选腿的分布；k 双选展开 2^k 基本注 ⇒
   实体票数 T=N/Σλ_k·2^k（N=销售额/2 元单价）。面值
   =T·Σ_kλ_k·核_k（核=每实体票期望中奖注数；一等奖全对组合每票至多
   1 张——2^k 只入票数折算，不在核内乘）。
2. 二等奖兄弟注：全覆盖复式票除一等奖外还有「某一个双选腿取错、其余
   全对」的二等奖基本注——全覆盖时 k=1→1 注、k=2→2 注、k=3→3 注
   （J3 D1 k=1 先例语义：I·(…+1)+2(1−I) 的 k 推广）；双选腿未被覆盖
   （观测落第三向）时两选项皆错=各一张二等奖注（每未覆盖双选腿 2 注）。

独立结算器实现要点（与解析式无共享代码路径）：显式枚举全部基本票，
按 miss-code 分桶聚合（分桶=对已枚举基本票的精确归约，逐票结算语义
不变）；双选腿落位/弃腿权重 w=hot^β、u=(1−hot)^ε 按模型定义独立复算。
"""

from __future__ import annotations

import importlib.util
import itertools
import math
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = (
    _REPO
    / "docs/plans/edge-iterate-20261116/research/13-route-c-parlay"
    / "run_route_c.py"
)
sys.path.insert(0, str(_SCRIPT.parent))

_spec = importlib.util.spec_from_file_location("run_route_c_e71fix", _SCRIPT)
assert _spec is not None
assert _spec.loader is not None
run_route_c = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = run_route_c
_spec.loader.exec_module(run_route_c)

N_LEG = 14
POW2 = np.array([1.0, 2.0, 4.0, 8.0])
# 全部 3^14 选法向量（完整基本票空间；一次性构建，测试会话内复用）
_IDX = np.arange(3**N_LEG, dtype=np.int64)
_PICKS = (_IDX[:, None] // 3 ** np.arange(N_LEG, dtype=np.int64)) % 3
_PICKS = _PICKS.astype(np.int8)
_ONE_MISS_CODES = np.array([1 << leg for leg in range(N_LEG)], dtype=np.int64)
# 每 5 腿弃腿集的全部子码（弃腿集的 2^5=32 个子集的 miss-code）
_SUB_MASKS: dict[tuple[int, ...], np.ndarray] = {}


def _submasks(drop: tuple[int, ...]) -> np.ndarray:
    """弃腿集 E（5 腿）的全部 2^5 个子集的 miss-code（用于「miss⊆E」求和）。"""
    if drop not in _SUB_MASKS:
        bits = [1 << d for d in drop]
        _SUB_MASKS[drop] = np.array(
            [
                sum(b for b, s in zip(bits, sel, strict=True) if s)
                for sel in itertools.product((0, 1), repeat=5)
            ],
            dtype=np.int64,
        )
    return _SUB_MASKS[drop]


def _settle_drop9(wc: np.ndarray, u: np.ndarray, rest: list[int]) -> float:
    """任九结算（金值）：Σ_E p(E|D)·Σ_{miss⊆E}W[miss]（保留 9 腿全对）。"""
    drops = list(itertools.combinations(rest, 5))
    zdrop = math.fsum(math.prod(u[i] for i in e5) for e5 in drops)
    if zdrop <= 0.0:
        return 0.0
    w9 = math.fsum(
        math.prod(u[i] for i in e5) * float(wc[_submasks(e5)].sum()) for e5 in drops
    )
    return w9 / zdrop


def independent_settler(
    legs: list,
    lam: np.ndarray,
    beta: float,
    eps: float,
    kappa: float,
    only_kd: set | None = None,
) -> dict:
    """独立结算器（金值）：枚举每张基本票，结算成本/一等/二等/任九。

    返回 {'faces': (e1, e2, e9)（n1=n9=1 下的面值，已含实体票 T 折算；
    only_kd 限定时空缺的 (k,D) 以 0 计，faces 无意义）、
    'per_kd': {(k, D): {'bets','w1','w2','w9'}}、'lam2': Σλ_k·2^k}。
    n1=n9=1 ⇒ N=1 基本注 ⇒ 实体票数 T=1/Σλ_k·2^k。
    """
    f = np.array([np.asarray(leg[0], float) for leg in legs])  # (14,3)
    o = np.array([leg[1] for leg in legs], int)
    ft = np.power(f, kappa)
    ft = ft / ft.sum(axis=1, keepdims=True)
    top2 = np.argsort(f, axis=1)[:, -2:]
    hot = f.max(axis=1)
    w = np.power(hot, beta)
    u = np.power(1.0 - hot, eps)

    # 逐票派生（枚举空间=全部 3^14 选法向量，一次性派生）：
    # misscode=错腿位图；t2code=双选可落位（选法∈该腿 top2）位图；
    # w14=∏_l f̃[l,e_l]（全腿积——fast path 权重基底）
    t2look = np.array(
        [[1.0 if out in top2[leg] else 0.0 for out in range(3)] for leg in range(N_LEG)]
    )
    misscode = np.zeros(len(_PICKS), dtype=np.int16)
    t2code = np.zeros(len(_PICKS), dtype=np.int16)
    w14 = np.ones(len(_PICKS))
    pick_col = [_PICKS[:, leg].copy() for leg in range(N_LEG)]
    for leg in range(N_LEG):
        picks = pick_col[leg]
        misscode += np.where(picks != o[leg], np.int16(1 << leg), np.int16(0))
        t2code += (t2look[leg][picks] * (1 << leg)).astype(np.int16)
        w14 *= ft[leg, picks]
    wcol = [ft[leg, pick_col[leg]] for leg in range(N_LEG)]
    # 零概率选项存在时（点质量腿）fast path 除法不可用——回退逐腿直积
    fast_div = bool(np.all(ft > 0))

    lam = np.asarray(lam, float)
    lam2 = float(np.dot(lam, POW2))  # Σλ_k·2^k：每实体票平均基本注数
    per_kd: dict[tuple[int, tuple[int, ...]], dict] = {}
    acc = np.zeros((4, 3))  # 每 k：Σ_D p(D|k)·(w1,w2,w9)（每实体票期望）
    for k in range(4):
        subs = list(itertools.combinations(range(N_LEG), k))
        ew = math.fsum(math.prod(w[i] for i in d) for d in subs)
        for d in subs:
            if only_kd is not None and (k, d) not in only_kd:
                continue
            dmask = np.int16(sum(1 << i for i in d))
            sel = (t2code & dmask) == dmask
            if d and fast_div:
                wsel = w14[sel]
                for i in d:
                    wsel = wsel / ft[i, pick_col[i][sel]]
            else:
                wsel = np.ones(int(sel.sum()))
                for leg in range(N_LEG):
                    if leg not in d:
                        wsel *= wcol[leg][sel]
            wc = np.bincount(misscode[sel], weights=wsel, minlength=1 << N_LEG)
            bets = float(wc.sum())  # 该 (k,d) 实体票展开的基本注数 = 2^k
            w1 = float(wc[0])  # 一等奖：14 腿全对
            w2 = float(wc[_ONE_MISS_CODES].sum())  # 二等奖：恰 13 对（含兄弟注）
            rest = [i for i in range(N_LEG) if i not in d]
            w9 = _settle_drop9(wc, u, rest)  # 任九：保留 9 腿全对
            per_kd[(k, d)] = {"bets": bets, "w1": w1, "w2": w2, "w9": w9}
            q_d = math.prod(w[i] for i in d) / ew if ew > 0 else 0.0
            acc[k] += q_d * np.array([w1, w2, w9])
    # 面值=实体票数 T=1/Σλ_k·2^k × Σ_kλ_k·(每实体票期望)——2^k 只入票数
    # 折算不入核（一等奖全对组合每票至多 1 张）
    faces = (
        float(lam @ acc[:, 0]) / lam2,
        float(lam @ acc[:, 1]) / lam2,
        float(lam @ acc[:, 2]) / lam2,
    )
    return {"faces": faces, "per_kd": per_kd, "lam2": lam2}


# —— 固定 fixture（钉死；与脚本 selftest 不同流，独立可复现） ——

_RNG = np.random.default_rng(20261118)
_F = _RNG.dirichlet([2.2, 1.8, 1.4], size=N_LEG)
_LEGS = [(_F[i].tolist(), int(_RNG.integers(0, 3))) for i in range(N_LEG)]
_LAM = np.array([0.62, 0.25, 0.09, 0.04])
_GRID = ((1.0, 0.5, 1.0), (3.2, -1.0, 0.5), (8.0, 2.0, 2.0))


# —— 微观语义钉值（手推字面量：全覆盖兄弟注 k 张 / 未覆盖双选腿 2 张） ——


def _certain_legs(n_certain: int, tail: tuple[list[float], int]) -> list:
    """前 n_certain 腿全对必然（f=(1,0,0), o=0 ⇒ fw=1、cov=1），尾腿按 tail。"""
    return [([1.0, 0.0, 0.0], 0)] * n_certain + [tail]


def test_sibling_bets_covered_pinned() -> None:
    """全覆盖复式票：一等奖 1 注、二等奖恰 k 注兄弟注（k=1→1、2→2、3→3）。"""
    legs = _certain_legs(13, ([0.5, 0.3, 0.2], 0))  # 尾腿亦覆盖（cov=1, fw=1）
    kd = independent_settler(
        legs,
        np.array([0.0, 1.0, 0.0, 0.0]),
        0.0,
        0.0,
        1.0,
        only_kd={(1, (13,)), (2, (12, 13)), (3, (11, 12, 13))},
    )["per_kd"]
    d1 = kd[(1, (13,))]
    assert d1["bets"] == pytest.approx(2.0, rel=1e-12)
    assert d1["w1"] == pytest.approx(1.0, rel=1e-12)
    assert d1["w2"] == pytest.approx(1.0, rel=1e-12)  # k=1 → 1 注
    d2 = kd[(2, (12, 13))]
    assert d2["bets"] == pytest.approx(4.0, rel=1e-12)
    assert d2["w1"] == pytest.approx(1.0, rel=1e-12)
    assert d2["w2"] == pytest.approx(2.0, rel=1e-12)  # k=2 → 2 注
    d3 = kd[(3, (11, 12, 13))]
    assert d3["bets"] == pytest.approx(8.0, rel=1e-12)
    assert d3["w1"] == pytest.approx(1.0, rel=1e-12)
    assert d3["w2"] == pytest.approx(3.0, rel=1e-12)  # k=3 → 3 注


def test_sibling_bets_uncovered_pinned() -> None:
    """双选腿未覆盖（观测落第三向）：两选项皆错=各一张二等奖注（2 注/腿）。"""
    legs = _certain_legs(13, ([0.36, 0.34, 0.30], 2))  # top2={0,1}，o=2 未覆盖
    d1 = independent_settler(
        legs, np.array([0.0, 1.0, 0.0, 0.0]), 0.0, 0.0, 1.0, only_kd={(1, (13,))}
    )["per_kd"][(1, (13,))]
    assert d1["w1"] == pytest.approx(0.0, abs=1e-15)
    assert d1["w2"] == pytest.approx(2.0, rel=1e-12)  # 未覆盖 → 恰 2 注


def test_bet_multiplicity_conservation() -> None:
    """抽样 (k,D) 上实体票展开基本注数恒=2^k；Σλ_k·2^k=T 折算的守恒基底。"""
    gold = independent_settler(
        _LEGS,
        _LAM,
        0.5,
        1.0,
        1.0,
        only_kd={
            (0, ()),
            (1, (4,)),
            (1, (13,)),
            (2, (0, 7)),
            (2, (6, 13)),
            (3, (0, 1, 2)),
            (3, (11, 12, 13)),
        },
    )
    assert gold["lam2"] == pytest.approx(float(np.dot(_LAM, POW2)), rel=1e-15)
    for (k, d), row in gold["per_kd"].items():
        assert row["bets"] == pytest.approx(2.0**k, rel=1e-9), (k, d)


# —— 金值一致门：解析公式 vs 独立结算器（逐位，重跑前置条件） ——
# 全 (k,D) 枚举（472 组×3^14 基本票）单次 ~15s 级——标 slow：进 task test
# 全量门（冻结判据回归门），test-fast 跳过。


@pytest.mark.slow
@pytest.mark.parametrize(("kappa", "beta", "eps"), _GRID)
def test_faces_match_gold_settler(kappa: float, beta: float, eps: float) -> None:
    gold = independent_settler(_LEGS, _LAM, beta, eps, kappa)
    pf = run_route_c.PeriodFace(_LEGS, kappa, beta, eps)
    e1, e2, e9 = pf.faces(_LAM, 1.0, 1.0)
    g1, g2, g9 = gold["faces"]
    assert e1 == pytest.approx(g1, rel=1e-9, abs=1e-12), f"E1 κ={kappa}: {e1} vs {g1}"
    assert e2 == pytest.approx(g2, rel=1e-9, abs=1e-12), f"E2 κ={kappa}: {e2} vs {g2}"
    assert e9 == pytest.approx(g9, rel=1e-9, abs=1e-12), f"E9 κ={kappa}: {e9} vs {g9}"


@pytest.mark.slow
def test_faces_match_gold_settler_separated_lam() -> None:
    """修订 1 分离参数化形态（λ 重 k=1）+ 选点 κ 亦逐位一致。"""
    lam_r1 = np.array([0.715, 0.285, 0.0, 0.0])
    gold = independent_settler(_LEGS, lam_r1, 2.0, 2.0, 1.2866648980094317)
    pf = run_route_c.PeriodFace(_LEGS, 1.2866648980094317, 2.0, 2.0)
    e1, e2, e9 = pf.faces(lam_r1, 1.0, 1.0)
    g1, g2, g9 = gold["faces"]
    assert e1 == pytest.approx(g1, rel=1e-9, abs=1e-12)
    assert e2 == pytest.approx(g2, rel=1e-9, abs=1e-12)
    assert e9 == pytest.approx(g9, rel=1e-9, abs=1e-12)


@pytest.mark.slow
@pytest.mark.parametrize(("kappa", "beta", "eps"), _GRID)
def test_per_k_kernels_match_gold(kappa: float, beta: float, eps: float) -> None:
    """F2 跨 k 抵消盲区：逐 k 核 vs 结算器 per_kd 按 k 聚合。

    既有门只断言 Σ_kλ_k·核_k 的面值和——逐 k 分歧可在跨 k 求和中
    抵消（Σ_kλ_k·Δ_k=0 型错误不可见）。逐 k 钉死：解析 F14·K1[k] /
    K2[k] / K9[k] == Σ_D p(D|k)·(w1/w2/w9)(D)（p(D|k)=∏_D w/e_k(w)；
    n=1 下 faces 逐 k 贡献=λ_k/Σλ·2^k·左式，λ_k>0 时两侧公共因子
    约去即本断言——与 test_faces_match_gold_settler 合起来面值和与
    逐 k 分布双钉）。
    """
    gold = independent_settler(_LEGS, _LAM, beta, eps, kappa)
    pf = run_route_c.PeriodFace(_LEGS, kappa, beta, eps)
    k1, k2, k9 = pf.kernels()
    hot = _F.max(axis=1)
    w = np.power(hot, beta)
    for k in range(4):
        subs = list(itertools.combinations(range(N_LEG), k))
        ew = math.fsum(math.prod(w[i] for i in d) for d in subs)
        g1 = math.fsum(
            math.prod(w[i] for i in d) / ew * gold["per_kd"][(k, d)]["w1"] for d in subs
        )
        g2 = math.fsum(
            math.prod(w[i] for i in d) / ew * gold["per_kd"][(k, d)]["w2"] for d in subs
        )
        g9 = math.fsum(
            math.prod(w[i] for i in d) / ew * gold["per_kd"][(k, d)]["w9"] for d in subs
        )
        assert pf.F14 * k1[k] == pytest.approx(g1, rel=1e-9, abs=1e-12), (
            f"K1[{k}] κ={kappa}: {pf.F14 * k1[k]} vs {g1}"
        )
        assert k2[k] == pytest.approx(g2, rel=1e-9, abs=1e-12), (
            f"K2[{k}] κ={kappa}: {k2[k]} vs {g2}"
        )
        assert k9[k] == pytest.approx(g9, rel=1e-9, abs=1e-12), (
            f"K9[{k}] κ={kappa}: {k9[k]} vs {g9}"
        )


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_zero_fair_uncovered_leg_divergence_pinned() -> None:
    """F6 零 fair 未覆盖腿：解析核 0/0=NaN vs 结算器有限值——钉现状。

    点质量腿 f=(1,0,0)、观测落真第三向（o=1∉top2）⇒ fw=0 且 cov=0 ⇒
    解析 K1 的 a=w·cov/fw=0/0 → K1[k≥1] NaN、K2[0] 的 prod0/fw=0/0
    → NaN（faces=(NaN, NaN, 有限)）；独立结算器逐票直积无除零 ⇒
    faces/per_kd 全有限。run 路径 isfinite fail-loud 兜底
    （main_run/main_run_separated 面值非有限即退出）——本门只钉
    现状语义（NaN 不改为有限），不改运行行为；divide RuntimeWarning
    为现状副产，marker 豁免之。
    """
    legs = _certain_legs(13, ([1.0, 0.0, 0.0], 1))
    pf = run_route_c.PeriodFace(legs, 1.0, 0.5, 1.0)
    k1, k2, _k9 = pf.kernels()
    assert np.isnan(k1[1:]).all()  # 0/0 经 esp DP 传播（k1[0]=e_0=1 恒有限）
    assert np.isnan(k2[0])  # prod0/fw 的 0/0（k≥1 子集式有限）
    e1, e2, e9 = pf.faces(_LAM, 1.0, 1.0)
    assert math.isnan(e1)  # F14=0 · inf/NaN 核
    assert math.isnan(e2)
    assert math.isfinite(e9)  # k9 走 good 掩码（u 全 0 ⇒ 空和=0）
    gold = independent_settler(legs, _LAM, 0.5, 1.0, 1.0)
    assert all(math.isfinite(x) for x in gold["faces"])  # 金值有限（分歧钉死）
    assert all(
        math.isfinite(v) for row in gold["per_kd"].values() for v in row.values()
    )
