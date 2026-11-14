#!/usr/bin/env python3
# E-47 闸②双基线注数三面残差底（prereg-e47-route-c §3 + 附录 A3，2026-11-14 冻结）。
#
# 基线 A——κ 型低维份额模型 × 跨腿相关低维乘子：
#   单腿份额=fair 锚；跨腿乘子=discounted-Harville 形式 q*ᵢ=qᵢ^α/Σqᵢ（形式可搬
#   数值不可搬）：逐腿 p_i(o)=f_{i,o}^{α_d}/Σ_o f_{i,o}^{α_d}，实现值 x_i=p_i(o_i)；
#   E1=N·∏x_i、E2=N·∏x_i·Σ(1−x_i)/x_i（[E-39 L632-654 predicted] 形式，x→x*）；
#   任9 选场集中=D2 形态延续（E-43 κ=4 残差单调收窄）：w_i=exp(κ·max_fair_i)，
#   E9=N9·e_9(x∘w)/e_9(w)（[E-39/J3 d2_prob] 同因子化）。
#   网格（A3 冻结）：κ∈{2,3,4,5,6,8}×α_d∈{0.5,0.6,0.7,0.8,0.9}；
#   选择=train≤2022 三面 raw deviance 总和最小（**禁归一 quasi deviance**——
#   E-43 修订 R1 勘误：过离散下恒 3(n−1) 无分离力）；z 检验主判、全网格逐点
#   判门（J3 处置先例，判词不依赖单点选择）。
#
# 基线 B——结构均衡面预测（Compiani 式，形式可搬）：
#   需求简约式=fair 锚（x_i=f_{i,o_i} 实现值口径）+ 选场集中两档随行（E-39 既有
#   形态：均匀 e_9(x)/C(14,9) 与热门装载 e_9(x∘maxf)/e_9(maxf)）；本地自估数值
#   =train 面逐面需求水平 L̂（L̂1=ΣW1/ΣE1、L̂2=ΣW2/ΣE2、任9 逐档 L̂9u/L̂9f——
#   E-39 L̂ 同式扩到逐面）；供给=E-39 支付复算器确定性函数（importlib 复用：
#   d1̂=min((0.448·sale+rollover_in)/E1̂, 500 万)、d9̂=min(0.64·rj_sale/E9̂, 500 万)）。
#   弹性/文献数值一律不入——唯一数值=本地 train 自估 L̂。
#
# 指标（§3.2 写死，分布级）：
#   ① 逐期预测分布（quasi-Poisson 参数 bootstrap：λ~Gamma(μ/(φ̂−1), φ̂−1)、
#      W~Poisson(λ)；φ̂=train 面逐面 quasi-φ）对 W1/W2/W_rj 实现值 CRPS
#      （n_draw=20,000/期/面，种子 20261114）；
#   ② 尾部分位 pinball：d9 预测分布 q90/q99（d_draw=min(fund9/W_draw, cap)、
#      rj_w>0 期）+ W_rj q99；
#   ③ E-39 同法 R/z（quasi-φ 校正，φ̂=判读面自身）连续性对照列随报，
#      不单独作效度主张。
#
# 噪声底（§3.3 操作化冻结）：某面达底=该面 OOS 过离散校正 z 全档 |z|≤2
#   （基线 A 档=30 网格点逐点；基线 B 任9 档=均匀+热门装载两档）且 d1/d9
#   log-MAE ≤ 0.10（E-39 公式口径）。关门条款=双基线较优者（OOS 三面 raw
#   deviance 总和较小者——与选择判据同族，报告明示）三面+派彩同时达底→直接
#   关门；未达底→较优基线三面 CRPS/尾部分位 OOS 读数冻结为残差底=后续本体
#   （若有）增量门分母（增量门本体相对分母 CRPS 改进 ≥10% 且期层 block
#   bootstrap CI 下界>0——该门仅在两闸都过+本体票另立再人裁后存在，本票只
#   登记分母）。
#
# 闸②判读红线（随行不可弱化）：「平均注数拟合良好」/R≈1/均值误差小不构成
#   任何有效性主张；κ 识别成功也只能做校准不能当信号；两基线参数全部本地
#   自估，文献数值只允许出现在形式出处注记。
#
# 复用声明：run_j3.py 经 importlib 装载（load_anchors/open_ro/assemble/
# predicted/quasi_phi/elementary_9/evaluate 形式 + E-39 支付常量）——零逻辑
# 漂移；装配面与 J3 钉值（n=357、train 173/test 184 等）核对后才产读数。
# goals4 113 期仅作 1,738 覆盖账对账列，不单独判读（n=113 低于 E-23 ≥400
# 地板，判决词「无法识别」纪律不适用单独面）。
#
# 只读纪律：研究数据读取走 /tmp/e47-c-line-snapshot.db（sqlite3 .backup 产物）
# ro；duckdb read_only；bronze 只读；零写任何库（唯一写出=本目录机器账/报告）。
#
# 用法（从工作树根）：
#   uv run python .scratch/edge-deep-20261113/research/c-line/e47-gate2-baselines.py

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
J3_PATH = HERE.parents[3] / "docs" / "plans" / "edge-frontier-20261113" / \
    "research" / "02-pool-endgame" / "run_j3.py"
SNAPSHOT = "/tmp/e47-c-line-snapshot.db"
LEDGER_JSON = HERE / "e47-gate2-machine-ledger.json"

_spec = importlib.util.spec_from_file_location("run_j3", J3_PATH)
j3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(j3)

devig = j3.devig
quasi_phi = j3.quasi_phi
elementary_9 = j3.elementary_9
CURRENT_PRIZE_RATE = j3.CURRENT_PRIZE_RATE
TIER1_SHARE_14 = j3.TIER1_SHARE_14
CAP_PER_NOTE = j3.CAP_PER_NOTE
C14_9 = j3.C14_9

# A3 冻结网格
KAPPA_GRID = (2.0, 3.0, 4.0, 5.0, 6.0, 8.0)
ALPHA_D_GRID = (0.5, 0.6, 0.7, 0.8, 0.9)
N_DRAW = 20_000
SEED = 20261114
NOISE_Z = 2.0        # §3.3 冻结：|z|≤2 全档
NOISE_LOGMAE = 0.10  # §3.3 冻结：d1/d9 log-MAE ≤ 0.10

# J3 钉值（装配核对基准，PIN_COVER 摘录——漂移即装配 bug）
PIN = {"n_sample": 357, "n_ttt14": 1625, "n_goals4": 113,
       "drop_list": 143, "drop_unres": 1125, "train_n": 173, "test_n": 184,
       "train_sumN": 2777522097.0, "test_sumN": 2688211441.0}


def raw_dev(w: np.ndarray, e: np.ndarray) -> float:
    """raw（未归一）deviance=Σ(W−E)²/E——选择判据（禁归一 quasi，修订 R1）。"""
    return float(((w - e) ** 2 / np.maximum(e, 1e-9)).sum())


def z_face(w: np.ndarray, e: np.ndarray) -> float:
    """E-39 同法 OOS z：φ̂=判读面自身 quasi-φ（下限 1）。"""
    return float((w.sum() - e.sum()) / math.sqrt(max(quasi_phi(w, e), 1.0) * e.sum()))


def alpha_x(legs, alpha_d: float, os_) -> np.ndarray:
    """跨腿乘子（discounted-Harville 形式）：p_i(o)=f^α_d 归一；x_i=p_i(o_i)。"""
    x = np.empty(len(legs))
    for i, (f, o) in enumerate(legs):
        p = np.power(np.array(f), alpha_d)
        p = p / p.sum()
        x[i] = p[o if o is not None else os_[i]]
    return x


def predict_a(periods_, kappa: float, alpha_d: float):
    """基线 A 三面 E 向量（realized 条件口径，[E-39 predicted] x→x* + D2 选场）。"""
    e1s, e2s, e9s = [], [], []
    for p in periods_:
        os_ = [o for _f, o in p["legs"]]
        x = alpha_x(p["legs"], alpha_d, os_)
        x14 = float(np.prod(x))
        sumrel = float(sum((1.0 - xi) / xi for xi in x))
        n = p["sale"] / 2.0
        e1s.append(n * x14)
        e2s.append(n * x14 * sumrel)
        w = [math.exp(kappa * max(f)) for f, _o in p["legs"]]
        e9 = elementary_9([xi * wi for xi, wi in zip(x, w)]) / elementary_9(w)
        e9s.append(p["rj_sale"] / 2.0 * e9)
    return np.array(e1s), np.array(e2s), np.array(e9s)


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


def face_zs(w: np.ndarray, e: np.ndarray) -> dict:
    return {"R": float(w.sum() / e.sum()), "z": z_face(w, e),
            "phi": float(max(quasi_phi(w, e), 1.0))}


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


def pinball(y: float, q: float, tau: float) -> float:
    return float(tau * (y - q) if y >= q else (1.0 - tau) * (q - y))


def dist_metrics(periods_, e_face: np.ndarray, w_key: str, phi: float,
                 fund_fn, rng) -> dict:
    """①CRPS（该面）+ 尾部 pinball（d9 q90/q99 或 W q99 由调用面决定）+ 均值注记。"""
    w = np.array([p[w_key] for p in periods_], dtype=float)
    draws = predictive_draws(e_face, phi, rng)
    crps = np.array([crps_sample(draws[i], w[i]) for i in range(len(w))])
    return {"mean_crps": float(crps.mean()),
            "median_crps": float(np.median(crps)),
            "max_crps": float(crps.max()), "draws": draws}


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


def main() -> int:
    print("=" * 78)
    print("E-47 闸②双基线注数三面残差底 · %s" %
          dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    print("快照：%s（sqlite3 .backup 产物，ro）| duckdb read_only | bronze 只读" % SNAPSHOT)
    print("=" * 78)
    ledger: dict = {"built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "snapshot": SNAPSHOT}

    # ── 装配 + 钉值核对（J3 复用，零逻辑漂移）────────────────────────────
    jc, by_day_jc, by_day_mf = j3.load_anchors()
    con = j3.open_ro(SNAPSHOT)
    sample, meta = j3.assemble(con, jc, by_day_jc, by_day_mf)
    n_goals4 = meta["n_goals4"]
    checks = {
        "n_sample": len(sample), "n_ttt14": meta["n_ttt14"], "n_goals4": n_goals4,
        "drop_list": meta["drop_list"], "drop_unres": meta["drop_unres"],
    }
    train = [p for p in sample if p["year"] <= 2022]
    test = [p for p in sample if p["year"] >= 2023]
    checks["train_n"] = len(train)
    checks["test_n"] = len(test)
    checks["train_sumN"] = sum(p["sale"] / 2 for p in train)
    checks["test_sumN"] = sum(p["sale"] / 2 for p in test)
    print("\n[0) 装配钉值核对]（J3 PIN_COVER 摘录；漂移即装配 bug，读数冻结）")
    failed = False
    for k, exp in PIN.items():
        got = checks[k]
        ok = abs(float(got) - float(exp)) <= 0.6
        print("  复现[%s] %-12s got %-16.6g exp %-16.6g %s"
              % ("PASS" if ok else "FAIL", k, float(got), float(exp), ""))
        failed |= not ok
    if failed:
        print("*** 装配面漂移——退出 ***")
        return 2
    print("  prize_tiers 对账：ttt14 %d + goals4 %d = %d 期（1,738 口径；goals4 仅"
          "覆盖账列不单独判读——n=113<E-23 ≥400 地板）"
          % (meta["n_ttt14"], n_goals4, meta["n_ttt14"] + n_goals4))

    w1_tr = np.array([p["w1"] for p in train], float)
    w2_tr = np.array([p["w2"] for p in train], float)
    w9_tr = np.array([p["rj_w"] for p in train], float)
    w1_te = np.array([p["w1"] for p in test], float)
    w2_te = np.array([p["w2"] for p in test], float)
    w9_te = np.array([p["rj_w"] for p in test], float)

    # ── 基线 A：网格扫描（train raw deviance 选点）+ 全网格逐点 test z ────
    print("\n[1) 基线 A] κ∈{2,3,4,5,6,8}×α_d∈{.5,.6,.7,.8,.9}（A3 冻结网格）"
          "——train raw deviance 三面总和选点；全网格逐点 test z（判词不依赖单点）")
    grid_rows = []
    for kap in KAPPA_GRID:
        for alp in ALPHA_D_GRID:
            e1, e2, e9 = predict_a(train, kap, alp)
            dev = raw_dev(w1_tr, e1) + raw_dev(w2_tr, e2) + raw_dev(w9_tr, e9)
            t1, t2, t9 = predict_a(test, kap, alp)
            grid_rows.append({
                "kappa": kap, "alpha_d": alp, "train_raw_dev_total": dev,
                "train_raw_dev_split": [raw_dev(w1_tr, e1), raw_dev(w2_tr, e2),
                                        raw_dev(w9_tr, e9)],
                "test_z": [z_face(w1_te, t1), z_face(w2_te, t2), z_face(w9_te, t9)],
            })
    grid_rows.sort(key=lambda r: r["train_raw_dev_total"])
    best = grid_rows[0]
    print("  train raw deviance 最小 5 点（κ, α_d, 总, test z1/z2/z9）：")
    for r in grid_rows[:5]:
        print("    κ=%.1f α_d=%.1f raw=%12.1f test z=(%+.2f, %+.2f, %+.2f)"
              % (r["kappa"], r["alpha_d"], r["train_raw_dev_total"], *r["test_z"]))
    kap_hat, alp_hat = best["kappa"], best["alpha_d"]
    e1a_tr, e2a_tr, e9a_tr = predict_a(train, kap_hat, alp_hat)
    e1a_te, e2a_te, e9a_te = predict_a(test, kap_hat, alp_hat)
    z_all = np.array([r["test_z"] for r in grid_rows])
    print("  → 选择 (κ̂=%.1f, α̂_d=%.1f)；全网格 test z 范围：z1∈[%+.2f,%+.2f] "
          "z2∈[%+.2f,%+.2f] z9∈[%+.2f,%+.2f]"
          % (kap_hat, alp_hat, z_all[:, 0].min(), z_all[:, 0].max(),
             z_all[:, 1].min(), z_all[:, 1].max(), z_all[:, 2].min(), z_all[:, 2].max()))
    # 噪声底 z 全档判（逐面）
    a_floor_z = {"W1": bool(np.all(np.abs(z_all[:, 0]) <= NOISE_Z)),
                 "W2": bool(np.all(np.abs(z_all[:, 1]) <= NOISE_Z)),
                 "W_rj": bool(np.all(np.abs(z_all[:, 2]) <= NOISE_Z))}
    print("  噪声底 z 全档（30 点逐面 |z|≤2）：%s" % a_floor_z)
    ledger["baseline_a"] = {
        "form": "fair 锚×α_d 乘子（q*=q^α/Σq^α 逐腿）+ 任9 D2 选场 w=exp(κ·max_fair)",
        "grid": {"kappa": list(KAPPA_GRID), "alpha_d": list(ALPHA_D_GRID)},
        "selection": "train≤2022 三面 raw deviance 总和（禁归一 quasi——E-43 修订 R1）",
        "selected": {"kappa": kap_hat, "alpha_d": alp_hat},
        "grid_rows": grid_rows,
        "floor_z_all_grid": a_floor_z,
    }

    # ── 基线 B：结构均衡面（需求简约式×支付复算器供给）───────────────────
    print("\n[2) 基线 B] 结构均衡面：fair 锚需求简约式（任9 两档随行）× E-39 支付"
          "复算器供给腿；本地自估 L̂=train 逐面需求水平")
    b1_tr, b2_tr, b9u_tr, b9f_tr = predict_b_base(train)
    b1_te, b2_te, b9u_te, b9f_te = predict_b_base(test)
    L1 = float(w1_tr.sum() / b1_tr.sum())
    L2 = float(w2_tr.sum() / b2_tr.sum())
    L9u = float(w9_tr.sum() / b9u_tr.sum())
    L9f = float(w9_tr.sum() / b9f_tr.sum())
    print("  train 自估：L̂1=%.3f L̂2=%.3f | L̂9u=%.3f L̂9f=%.3f（E-39 L̂ 同式逐面化）"
          % (L1, L2, L9u, L9f))
    B = {
        "E1": b1_te * L1, "E2": b2_te * L2,
        "E9u": b9u_te * L9u, "E9f": b9f_te * L9f,
    }
    zB = {"W1": face_zs(w1_te, B["E1"]), "W2": face_zs(w2_te, B["E2"]),
          "W_rj_u": face_zs(w9_te, B["E9u"]), "W_rj_f": face_zs(w9_te, B["E9f"])}
    print("  test 对照 z：W1 %+.2f W2 %+.2f | W_rj 均匀 %+.2f 热门装载 %+.2f"
          % (zB["W1"]["z"], zB["W2"]["z"], zB["W_rj_u"]["z"], zB["W_rj_f"]["z"]))
    b_floor_z = {"W1": abs(zB["W1"]["z"]) <= NOISE_Z, "W2": abs(zB["W2"]["z"]) <= NOISE_Z,
                 "W_rj": abs(zB["W_rj_u"]["z"]) <= NOISE_Z and abs(zB["W_rj_f"]["z"]) <= NOISE_Z}
    # B 的派彩（供给腿：L̂ 修正后的 E 进复算器）
    payB = payout_logmae(test, B["E1"], B["E9u"], lift1=1.0, lift9=1.0)
    print("  派彩：d1 MAE/bias=%.3f/%+.3f(n=%d) d9 MAE/bias=%.3f/%+.3f(n=%d)"
          % (payB["d1_mae"], payB["d1_bias"], payB["d1_n"],
             payB["d9_mae"], payB["d9_bias"], payB["d9_n"]))
    ledger["baseline_b"] = {
        "form": "需求简约式 fair 锚（任9 均匀+热门装载两档）×供给=E-39 支付复算器；"
                "本地自估=train 逐面 L̂",
        "L_hat": {"L1": L1, "L2": L2, "L9u": L9u, "L9f": L9f},
        "test_z_R": zB, "floor_z_all_dang": b_floor_z, "payment": payB,
    }

    # ── 分布级指标：CRPS + 尾部 pinball（种子固定）───────────────────────
    print("\n[3) 分布级指标] CRPS（quasi-φ 参数 bootstrap，n_draw=%d/期/面）+"
          " 尾部 pinball（d9 q90/q99、W_rj q99）——OOS test 面" % N_DRAW)
    rng = np.random.default_rng(SEED)

    def tail_metrics(tag, e9, phi9, lift9):
        """d9 q90/q99 pinball + W_rj q99 pinball（rj_w>0 期；E9 已含 L̂）。"""
        w9 = np.array([p["rj_w"] for p in test], float)
        draws = predictive_draws(e9, phi9, rng)
        l90, l99, l99w = [], [], []
        for i, p in enumerate(test):
            if p["rj_w"] <= 0:
                continue
            fund9 = CURRENT_PRIZE_RATE * p["rj_sale"]
            d_draw = np.where(draws[i] > 0, fund9 / np.maximum(draws[i], 1e-9),
                              CAP_PER_NOTE)
            d_draw = np.minimum(d_draw, CAP_PER_NOTE)
            q90, q99 = np.percentile(d_draw, 90), np.percentile(d_draw, 99)
            y = p["rj_prize"] / p["rj_w"]
            l90.append(pinball(y, q90, 0.90))
            l99.append(pinball(y, q99, 0.99))
            q99w = np.percentile(draws[i], 99)
            l99w.append(pinball(w9[i], q99w, 0.99))
        print("  [%-18s] d9 pinball q90=%.1f q99=%.1f | W_rj q99=%.1f（n=%d）"
              % (tag, np.mean(l90), np.mean(l99), np.mean(l99w), len(l90)))
        return {"d9_pinball_q90": float(np.mean(l90)),
                "d9_pinball_q99": float(np.mean(l99)),
                "Wrj_pinball_q99": float(np.mean(l99w)), "n": len(l90)}

    # 基线 A（选择点）
    phiA = {"W1": max(quasi_phi(w1_tr, e1a_tr), 1.0),
            "W2": max(quasi_phi(w2_tr, e2a_tr), 1.0),
            "W_rj": max(quasi_phi(w9_tr, e9a_tr), 1.0)}
    crA = {}
    for face, e_te, w_te, key in (("W1", e1a_te, w1_te, "w1"),
                                  ("W2", e2a_te, w2_te, "w2"),
                                  ("W_rj", e9a_te, w9_te, "rj_w")):
        r = dist_metrics(test, e_te, key, phiA[face], None, rng)
        crA[face] = {"mean_crps": r["mean_crps"], "median_crps": r["median_crps"],
                     "max_crps": r["max_crps"], "phi_train": phiA[face]}
        print("  [基线A %s] mean CRPS=%.1f（median %.1f max %.1f；φ̂_train=%.0f）"
              % (face, r["mean_crps"], r["median_crps"], r["max_crps"], phiA[face]))
    tailA = tail_metrics("基线A 任9(D2 κ)", e9a_te, phiA["W_rj"], 1.0)
    payA = payout_logmae(test, e1a_te, e9a_te)
    print("  [基线A 派彩] d1 MAE=%.3f d9 MAE=%.3f" % (payA["d1_mae"], payA["d9_mae"]))
    ledger["baseline_a"]["dist_oos"] = {
        "crps": crA, "tail": tailA, "payment": payA,
        "z_R_test": {"W1": face_zs(w1_te, e1a_te), "W2": face_zs(w2_te, e2a_te),
                     "W_rj": face_zs(w9_te, e9a_te)}}

    # 基线 B（均匀档主判 + 热门装载随行）
    phiB = {"W1": max(quasi_phi(w1_tr, b1_tr * L1), 1.0),
            "W2": max(quasi_phi(w2_tr, b2_tr * L2), 1.0),
            "W_rj_u": max(quasi_phi(w9_tr, b9u_tr * L9u), 1.0),
            "W_rj_f": max(quasi_phi(w9_tr, b9f_tr * L9f), 1.0)}
    crB = {}
    for face, e_te, key, phi in (("W1", B["E1"], "w1", phiB["W1"]),
                                 ("W2", B["E2"], "w2", phiB["W2"]),
                                 ("W_rj_u", B["E9u"], "rj_w", phiB["W_rj_u"]),
                                 ("W_rj_f", B["E9f"], "rj_w", phiB["W_rj_f"])):
        r = dist_metrics(test, e_te, key, phi, None, rng)
        crB[face] = {"mean_crps": r["mean_crps"], "median_crps": r["median_crps"],
                     "max_crps": r["max_crps"], "phi_train": phi}
        print("  [基线B %s] mean CRPS=%.1f（median %.1f max %.1f；φ̂_train=%.0f）"
              % (face, r["mean_crps"], r["median_crps"], r["max_crps"], phi))
    tailBu = tail_metrics("基线B 任9均匀", B["E9u"], phiB["W_rj_u"], 1.0)
    tailBf = tail_metrics("基线B 任9热门装载", B["E9f"], phiB["W_rj_f"], 1.0)
    ledger["baseline_b"]["dist_oos"] = {"crps": crB, "tail": {"uniform": tailBu,
                                          "favload": tailBf}}

    # ── 噪声底判定 + 残差底冻结 ──────────────────────────────────────────
    print("\n[4) 噪声底判定]（§3.3 冻结：z 全档 |z|≤2 且 d1/d9 log-MAE≤%.2f）" % NOISE_LOGMAE)
    a_pay_ok = (payA["d1_mae"] is not None and payA["d1_mae"] <= NOISE_LOGMAE
                and payA["d9_mae"] is not None and payA["d9_mae"] <= NOISE_LOGMAE)
    b_pay_ok = payB["d1_mae"] <= NOISE_LOGMAE and payB["d9_mae"] <= NOISE_LOGMAE
    a_floor = all(a_floor_z.values()) and a_pay_ok
    b_floor = all(b_floor_z.values()) and b_pay_ok
    print("  基线 A：z 全档 %s | d1/d9 MAE %.3f/%.3f ≤0.10=%s → 达底=%s"
          % (all(a_floor_z.values()), payA["d1_mae"], payA["d9_mae"], a_pay_ok, a_floor))
    print("  基线 B：z 全档 %s | d1/d9 MAE %.3f/%.3f ≤0.10=%s → 达底=%s"
          % (all(b_floor_z.values()), payB["d1_mae"], payB["d9_mae"], b_pay_ok, b_floor))
    # 较优者=OOS 三面 raw deviance 总和较小（与选择判据同族；报告明示规则）
    rawA = raw_dev(w1_te, e1a_te) + raw_dev(w2_te, e2a_te) + raw_dev(w9_te, e9a_te)
    rawB = raw_dev(w1_te, B["E1"]) + raw_dev(w2_te, B["E2"]) + raw_dev(w9_te, B["E9u"])
    better = "A" if rawA <= rawB else "B"
    print("  较优者（OOS 三面 raw deviance 总和：A=%.4g vs B=%.4g）→ 基线 %s"
          % (rawA, rawB, better))
    floor_reached = a_floor if better == "A" else b_floor
    ledger["noise_floor"] = {
        "criterion": {"z_all_dang_abs": NOISE_Z, "d_log_mae_max": NOISE_LOGMAE},
        "a_floor_z": a_floor_z, "a_payment_ok": a_pay_ok, "a_reached": a_floor,
        "b_floor_z": b_floor_z, "b_payment_ok": b_pay_ok, "b_reached": b_floor,
        "test_raw_dev_total": {"A": rawA, "B": rawB}, "better": better,
        "floor_reached_by_better": bool(floor_reached),
    }
    if floor_reached:
        print("  → 关门条款触发：双基线较优者（%s）三面+派彩同时达噪声底——模拟器"
              "无存在必要，按「发现优先于建设」直接关门（C 线阴性收口）" % better)
    else:
        print("  → 未达噪声底：较优基线（%s）三面 CRPS/尾部分位 OOS 读数冻结为"
              "残差底=后续本体（若有）增量门分母（增量门=CRPS 改进≥10%% 且期层"
              "block bootstrap CI 下界>0，仅两闸都过+本体票另立再人裁后存在）" % better)
        ledger["residual_floor"] = {
            "baseline": better,
            "readings": ({"crps": crA, "tail": tailA, "payment": payA,
                          "z_R_test": ledger["baseline_a"]["dist_oos"]["z_R_test"]}
                         if better == "A" else
                         {"crps": {k: crB[k] for k in ("W1", "W2", "W_rj_u", "W_rj_f")},
                          "tail": {"uniform": tailBu, "favload": tailBf},
                          "payment": payB, "z_R_test": zB}),
            "increment_gate_registered": "本体相对分母 CRPS 改进 ≥10%（冻结定值）且"
                                         "期层 block bootstrap CI 下界>0——门在两闸都"
                                         "过+本体票另立再人裁后才存在，本票只登记分母",
        }

    con.close()
    LEDGER_JSON.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print("\n[红线随行] κ 识别成功也只能做校准不能当信号；「平均注数拟合良好」不构成"
          "任何有效性主张；两闸都过才谈本体，本体票不在本 spec。")
    print("机器账：%s" % LEDGER_JSON)
    return 0


if __name__ == "__main__":
    sys.exit(main())
