"""E-56 载体判定·三臂静态对照——共享纯函数库（fm 票 33；prereg-30 冻结件）。

规格=冻结 prereg ``research/33-e56-carrier-prereg.md``（2026-11-15 协调者
冻结，E-56 更正注 F1 毕业票 intake 第一门）。执行先例=E-56 回放（票 23
``research/23-e56-replay/run_e56_replay.py``）：s3_hhad 面构造/基线（源T AH
收盘中位线锚覆盖概率）/目标（JC 整数线二值、push 剔除留痕）/τ 机制
（28 日网格 expanding refit+强收缩）全部复用——**只换 z2 块**：

- 臂 (i)：z2 = JC 静态收盘覆盖概率 ``q_h/(q_h+q_a)``（末笔线三向简单归一
  去水后剔平局归一二值——q_h/q_a 取自 s2_hhad 面末笔事件，票 23 同源）；
- 臂 (ii)：z2 = JC 静态让球线 ``last_line``（末笔整数线；**描述臂不进门**）；
- 臂 (iii)：z2 = 静态 (i) + 原序列块（``line_migrations/dw_h/dw_a``）联合。

主判=（iii）对（i）的逐场 log-loss 残差配对单检 DM 单侧 0.05（读数与
判决只按主判；m=3 报告不进门，prereg 字面）。判决词两向照 prereg 逐字。

实现层约定（prereg 未显式钉死处，逐条备案；执行脚本头注同步）：

1. **「吃掉大部分」操作化**：prereg 判决向一「(i) 吃掉 +0.0029 的大部分」
   未钉数值——操作化为 Δ_(i) ≥ 0.5×金值 Δ（+0.002946266594095685，
   票 23 tracked readings JSON s3_hhad 腿主读数）。阈值 0.5=「大部分」
   的自然读法（过半），报告随读数披露分数原值。
2. **两步全 force τ=0.05**：prereg「force τ=0.05」适用于臂两步（step1
   基线+z1 与 step2 +z2′ 同为 0.05）；与票 23 主口径 CV 选出值一致
   （腿格两步 τ 字典存值均 0.05——readings JSON 在案）。
3. **复制门（门④）**：三臂之外设原序列块复制臂（z2=原 BLOCK_HHAD，
   force τ=0.05）——聚合读数须逐位复现票 23 金值（n/Δ/SE/t/p_t/DM/p_dm），
   证明管线=E-56 首读管线（fail-loud，非判读臂不进门）。
4. **对齐门**：四臂 step1 逐场 LL 须逐位相等（同面同 z1 同 τ 的解析
   推论——不相等=装配 bug；E-55 教训 #36 同族绊线）。
5. **恒等/相关性门**（读数前 fail-loud）：p_static≡q_h/(q_h+q_a) 重构
   恒等（源对=三向简单归一概率，q_h+q_a≤1——平局档为正时和严格小于 1，
   非二值归一对）、last_line 整数恒等、p_static∈(0,1)、(sid, jc_match_id)
   对键 1:1 联接恒等（sid 单键在两面对各有 1 例合法重复——一场源T 赛事
   对应两条 JC 赛事记录，票 23 面原样消费；静态列取自对键源行）、
   corr(p_static, outcome)>0 与 **corr(q_side, outcome)>0**（双门恢复，
   F1② 更正 2026-11-15：首跑时 q_side 门在真面上炸（−0.055）曾被误判
   「跨线锚真属性」而拆除——correctness 终审证实那正是 osq.devig2_hk
   朝向反转（w/(1+w)=补集侧）的真阳性拦截；修复后 q_side 朝向复原、
   双门皆为常规面效度绊线，反转必红钉进单测）。
6. **裁决三分**：主判 p_dm≤0.05 ⇒ 序列形态归因成立（原候选维持）；
   p_dm>0.05 且 Δ_(i)≥半 ⇒ 载体=跨源收盘/线水平（序列块不毕业）；
   p_dm>0.05 且 Δ_(i)<半 ⇒ prereg 两向判决词均未触发（如实上报待裁）。
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from goalx_backend.evaluation import odds_sequence as osq

#: prereg 冻结常数
FORCE_TAU = 0.05  # prereg 字面：force τ=0.05
ALPHA = 0.05  # 主判 DM 单侧
EAT_MOST_FRAC = 0.5  # 「大部分」操作化阈值（备案 1）

#: z 块（票 23 同名常量的 s3_hhad 腿前缀形；BLOCK_HHAD 原样=复制臂 z2）
Z1_BLOCK: tuple[str, ...] = tuple(
    f"z1_{f}"
    for f in (
        tuple(
            f"l_{k}_{i}" for k in ("slope", "tv", "turn") for i in (1, 2, 3)
        )
        + ("dens_centroid", "dens_iqr")
    )
)
Z2_ORIG: tuple[str, ...] = (
    "z2_line_migrations",
    "z2_dw_h",
    "z2_dw_a",
)
#: 三臂 z2 替换块（prereg 字面；(ii) 描述臂不进门）
ARM_I_Z2: tuple[str, ...] = ("jc_p_static",)
ARM_II_Z2: tuple[str, ...] = ("jc_last_line",)
ARM_III_Z2: tuple[str, ...] = ("jc_p_static", "z2_line_migrations", "z2_dw_h", "z2_dw_a")

#: 载体面静态列（联接自 s2_hhad 面；恒等门检联接完整性）
STATIC_JOIN_COLS: tuple[str, ...] = ("jc_q_h", "jc_q_a", "jc_p_static", "jc_last_line")
#: s3_hhad 腿核心列（票 23 面列集——digest 金值口径；载体面=核心列+静态列）
S3_CORE_COLS: tuple[str, ...] = (
    "sid", "jc_match_id", "tier", "league", "season", "kickoff_ms",
    "outcome", "q_side",
) + Z1_BLOCK + Z2_ORIG

#: 金值——双轨（F1 朝向修正 2026-11-15 前后）：
#: v1=票 23 原读（devig2_hk 反转管线，已废止判读用、留档对勘）；
#: v2=朝向修正后（本票修正重跑钉值）。s2_hhad 面 JC 侧不经 devig2_hk，
#: digest 修正前后不变。
GOLDEN_DIGESTS: dict[str, str] = {
    "s1_ah": "19ddb6e9531e0564",
    "s2_hhad": "e7883a5a525ef8bc",
    "s3_hhad": "3396629675782164",
}
GOLDEN_DIGESTS_V1: dict[str, str] = {
    "s1_ah": "63933137aa252316",
    "s2_hhad": "e7883a5a525ef8bc",
    "s3_hhad": "465fa0e776143f9f",
}
GOLDEN_FACE_ROWS: dict[str, int] = {
    "s1_ah": 44_562,
    "s2_hhad": 26_237,
    "s3_hhad": 18_931,
}


def load_ticket23_leg() -> dict[str, float]:
    """
    票 23 tracked readings JSON 的 s3_hhad 腿读数——字面读入（F3：非手抄）。

    读 docs/plans/feature-mining-20261115/reports/23-e56-replay-readings.json
    （tracked 制品）legs.s3_hhad 的 n/n_face/warmup_n/primary 八数；缺失/
    形状异常=RuntimeError（provenance 由构造保证）。
    """
    import json
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[2] / "reports" / "23-e56-replay-readings.json"
    )
    leg = json.loads(path.read_text(encoding="utf-8"))["cells"]["s3_pooled"]["legs"][
        "s3_hhad"
    ]
    out: dict[str, float] = {
        "n": float(leg["n"]),
        "n_face": float(leg["n_face"]),
        "warmup_n": float(leg["warmup_n"]),
    }
    out.update({k: float(v) for k, v in leg["primary"].items() if k != "note"})
    required = ("n", "n_face", "warmup_n", "mean", "se", "t", "p_t", "dm", "p_dm")
    missing = [k for k in required if k not in out]
    if missing:
        raise RuntimeError(f"票 23 tracked 腿读数缺字段：{missing}")
    return out


#: 票 23 tracked 腿读数（v1=反转管线读数；字面读入+单测断言，F3）
GOLDEN_LEG: dict[str, float] = load_ticket23_leg()
#: 朝向修正后的复制门金值（F1③：+0.002946→+0.0017166，t=+3.845 仍显著
#: 存活不动；终审快估 +0.00169/t=3.81 同判——差异=终审走 CV、本票 prereg
#: force τ=0.05。钉值源=修正管线确定性重算（/tmp 一次性驱动 2026-11-15，
#: digest 门同面））
GOLDEN_LEG_FIXED: dict[str, float] = {
    "n": 14_308,
    "mean": 0.001716606836267437,
    "se": 0.0004464366987713023,
    "t": 3.845129311707435,
    "p_t": 6.0505404282484854e-05,
    "dm": 3.8613707705032883,
    "p_dm": 5.637632274968496e-05,
}
#: 「吃掉大部分」分母=修正后同管线复制臂 Δ（prereg「+0.0029」的修正读法）
GOLDEN_DELTA: float | None = GOLDEN_LEG_FIXED["mean"]

#: 判决词（prereg-30 逐字）
VERDICT_SEQUENCE = (
    "序列形态归因成立，原候选维持（序列块在 (iii) 中保持显著残差，"
    "DM 单侧 p≤0.05）"
)
VERDICT_LEVEL = (
    "载体=跨源收盘/线水平，毕业特征改判「JC 收盘水平进特征面候选」"
    "（序列块不毕业）"
)
VERDICT_UNTRIGGERED = (
    "prereg 两向判决词均未触发（残差不显著且静态水平未吃掉大部分）——"
    "载体判定未闭合，如实上报待人裁"
)


def static_columns(q_h: float, q_a: float, last_line: float) -> dict[str, float]:
    """
    JC 静态载体列（臂 (i)/(ii) 特征源）。

    ``q_h``/``q_a``=s2_hhad 面末笔线三向简单归一概率（devig3，票 23 同源）；
    ``p_static=q_h/(q_h+q_a)``=剔平局归一二值覆盖概率。非法输入（非正和/
    概率越界/非整线）=ValueError——恒等门在构造层即 fail-loud。
    """
    if not (q_h > 0.0 and q_a > 0.0 and q_h + q_a <= 1.0 + 1e-9):
        raise ValueError(f"q_h/q_a 非法：{q_h}/{q_a}")
    p_static = q_h / (q_h + q_a)
    if not (0.0 < p_static < 1.0):
        raise ValueError(f"p_static 越界：{p_static}")
    if not float(last_line).is_integer():
        raise ValueError(f"last_line 非整数：{last_line}")
    return {
        "jc_q_h": float(q_h),
        "jc_q_a": float(q_a),
        "jc_p_static": float(p_static),
        "jc_last_line": float(last_line),
    }


def build_carrier_face(
    s3_rows: list[dict[str, Any]],
    s2_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    载体面=s3_hhad 腿核心列 ⊕ s2_hhad 静态列（(sid, jc_match_id) 1:1 联接）。

    联接键=桥双侧键对：sid 单键在两面对各有 1 例重复（一场源T 赛事对应
    两条 JC 赛事记录，票 23 面原样消费）——(sid, jc_match_id) 对在两面均
    唯一（26,237/18,931 对逐对验证）。对重复/腿行无源行=RuntimeError
    （联接恒等门）。输出行=核心列（票 23 列集原样）+STATIC_JOIN_COLS——
    核心列子集的 sha_rows digest 须复现金值 465fa0e7…（面重建门，调用方检）。
    """
    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    for r in s2_rows:
        pair = (str(r["sid"]), str(r["jc_match_id"]))
        if pair in by_pair:
            raise RuntimeError(f"s2_hhad 面 (sid, jc_match_id) 对重复：{pair}")
        by_pair[pair] = r
    out: list[dict[str, Any]] = []
    for leg in s3_rows:
        pair = (str(leg["sid"]), str(leg["jc_match_id"]))
        src = by_pair.get(pair)
        if src is None:
            raise RuntimeError(f"腿行无 s2_hhad 源行（对键缺席）：{pair}")
        core = {c: leg.get(c) for c in S3_CORE_COLS}
        row: dict[str, Any] = dict(core)
        row.update(
            static_columns(float(src["q_h"]), float(src["q_a"]), float(src["last_line"]))
        )
        out.append(row)
    return out


def assert_carrier_gates(face_rows: list[dict[str, Any]]) -> dict[str, float]:
    """
    恒等/相关性门（读数前 fail-loud；红线钉进单测）。

    恒等：p_static≡q_h/(q_h+q_a) 重构恒等（源对=s2_hhad 三向简单归一概率，
    q_h+q_a≤1——平局档概率为正时和严格小于 1，非二值归一对）、p_static∈(0,1)、
    last_line 整数（构造层已检，此处全行复检）。相关性（corr>0 绊线，双门）：
    corr(p_static, outcome)>0（静态特征锚 JC 线=结算线）与 corr(q_side,
    outcome)>0（基线朝向面效度——F1② 更正：首跑 −0.055 曾被误判真属性
    而拆门，实为 osq.devig2_hk 朝向反转的真阳性拦截，修复后恢复为常规门）。
    返回门读数（报告披露）：相关系数+跨源水平差均值/分位（描述）。
    """
    n = len(face_rows)
    if n < 2:
        raise RuntimeError("载体面行数 <2")
    p_h = np.array([float(r["jc_q_h"]) for r in face_rows])
    p_a = np.array([float(r["jc_q_a"]) for r in face_rows])
    p_static = np.array([float(r["jc_p_static"]) for r in face_rows])
    lines = np.array([float(r["jc_last_line"]) for r in face_rows])
    q_side = np.array([float(r["q_side"]) for r in face_rows])
    y = np.array([int(r["outcome"]) for r in face_rows])
    if bool(np.any(p_h + p_a > 1.0 + 1e-9)) or bool(np.any(p_h <= 0.0)) or bool(np.any(p_a <= 0.0)):
        raise RuntimeError("恒等门：jc_q_h/jc_q_a 非三向归一合法对（和>1 或非正）")
    recon = p_h / (p_h + p_a)
    if not bool(np.allclose(p_static, recon, rtol=0.0, atol=1e-12)):
        raise RuntimeError("恒等门：p_static≡q_h/(q_h+q_a) 重构恒等违例（1e-12）")
    if not bool(np.all((p_static > 0.0) & (p_static < 1.0))):
        raise RuntimeError("恒等门：p_static ∈(0,1) 违例")
    if not all(float(v).is_integer() for v in lines):
        raise RuntimeError("恒等门：last_line 整数恒等违例")
    corr_static = float(np.corrcoef(p_static, y)[0, 1])
    if not (corr_static > 0.0 and np.isfinite(corr_static)):
        raise RuntimeError(f"相关性门：corr(p_static, outcome)={corr_static} 须 >0")
    corr_base = float(np.corrcoef(q_side, y)[0, 1])
    if not (corr_base > 0.0 and np.isfinite(corr_base)):
        raise RuntimeError(f"相关性门：corr(q_side, outcome)={corr_base} 须 >0")
    divergence = np.abs(p_static - q_side)
    return {
        "n": float(n),
        "corr_p_static_outcome": corr_static,
        "corr_q_side_outcome": corr_base,
        "corr_q_side_outcome_gated": True,
        "corr_p_static_q_side": float(np.corrcoef(p_static, q_side)[0, 1]),
        "divergence_mean": float(divergence.mean()),
        "divergence_p50": float(np.percentile(divergence, 50)),
        "divergence_p95": float(np.percentile(divergence, 95)),
    }


def assert_step1_alignment(runs: dict[str, dict[str, Any]]) -> None:
    """
    对齐门：各臂 step1 逐场 LL 逐位相等（备案 4；不相等=装配 bug）。
    """
    ref_name = next(iter(runs))
    ref = np.asarray(runs[ref_name]["lls"][1], dtype=float)
    ref_sid = [str(r["sid"]) for r in runs[ref_name]["rows"]]
    for name, run in runs.items():
        sid = [str(r["sid"]) for r in run["rows"]]
        if sid != ref_sid:
            raise RuntimeError(f"对齐门：{name} 行序（sid）与 {ref_name} 不一致")
        ll1 = np.asarray(run["lls"][1], dtype=float)
        if ll1.shape != ref.shape or not bool(np.array_equal(ll1, ref, equal_nan=True)):
            raise RuntimeError(f"对齐门：{name} step1 LL 与 {ref_name} 不逐位相等")


def replication_gate(
    primary: dict[str, Any], n: int, golden: dict[str, float] | None = None
) -> None:
    """
    门④复制门：原序列块复制臂聚合读数逐位复现金值（备案 3；F1③ 修正后
    目标=朝向修正管线的腿读数，即 GOLDEN_LEG_FIXED——回填前拒跑防误用）。

    统计量（mean/se/t/dm）容差 1e-12 相对（同机同码同序=解析确定性；
    超差=管线漂移）。**尾 p 值（p_t/p_dm）容差 1e-9 绝对**：尾 p 的浮点
    下溢/序列化在 1e-07 量级有 ~1e-13 绝对抖动（票 23 v1 制品实测：
    tracked (dm, p_dm) 对与同 scipy 复算 1−Φ(dm) 差 6.2e-14 绝对——成因
    未明备案，对判决零影响），绝对 1e-9 足以钉「同一读数到报告精度」。
    """
    gold_map = golden if golden is not None else GOLDEN_LEG_FIXED
    if not gold_map:
        raise RuntimeError("门④复制门：GOLDEN_LEG_FIXED 未回填（修正重跑先落账）")
    if int(n) != int(gold_map["n"]):
        raise RuntimeError(f"门④复制门 n 不复现：obs={n} gold={gold_map['n']}")
    obs = {
        "mean": primary["mean"], "se": primary["se"], "t": primary["t"],
        "dm": primary["dm"], "p_t": primary["p_t"], "p_dm": primary["p_dm"],
    }
    for key, val in obs.items():
        gold = float(gold_map[key])
        if key in ("p_t", "p_dm"):
            ok = val is not None and abs(float(val) - gold) <= 1e-9
        else:
            ok = val is not None and math.isclose(float(val), gold, rel_tol=1e-12, abs_tol=1e-15)
        if not ok:
            raise RuntimeError(f"门④复制门 {key} 不复现：obs={val} gold={gold}")


def eat_fraction(arm_i_mean: float) -> float:
    """Δ_(i) / 修正后复制臂 Δ（「吃掉大部分」分数原值；报告披露）。"""
    if GOLDEN_DELTA is None:
        raise RuntimeError("eat_fraction：GOLDEN_DELTA 未回填（修正重跑先落账）")
    return float(arm_i_mean) / GOLDEN_DELTA


def verdict(main_dm_p: float, arm_i_mean: float) -> dict[str, Any]:
    """
    判决 fork（prereg-30 两向逐字 + 备案 6 三分）。

    主判=(iii) vs (i) 残差 DM 单侧 p；向二（序列形态）优先判（p≤0.05
    即触发）；向一须残差不显著且 Δ_(i)≥EAT_MOST_FRAC×修正后金值 Δ
    （prereg「+0.0029」的修正管线读法——分母随 F1 朝向修正更新）。
    """
    if GOLDEN_DELTA is None:
        raise RuntimeError("verdict：GOLDEN_DELTA 未回填（修正重跑先落账）")
    frac = eat_fraction(arm_i_mean)
    ate_most = arm_i_mean >= EAT_MOST_FRAC * GOLDEN_DELTA
    if main_dm_p <= ALPHA:
        branch, word = "sequence_morphology", VERDICT_SEQUENCE
    elif ate_most:
        branch, word = "cross_source_level", VERDICT_LEVEL
    else:
        branch, word = "untriggered", VERDICT_UNTRIGGERED
    return {
        "main_dm_p": float(main_dm_p),
        "arm_i_mean": float(arm_i_mean),
        "eat_fraction": frac,
        "eat_most_threshold": EAT_MOST_FRAC * GOLDEN_DELTA,
        "ate_most": bool(ate_most),
        "branch": branch,
        "verdict": word,
    }


def residual_reading(ll_arm_i: np.ndarray, ll_arm_iii: np.ndarray) -> osq.PairedReading:
    """
    主判残差配对单检：d = LL_(i) − LL_(iii)（正=序列块在静态水平之上再改善）。

    单侧（改善方向）t+DM(1) 共报——``osq.paired_reading`` E-40 仪器同式；
    nan（warm-up 段）由调用方先行同掩码（对齐门保证两臂掩码一致）。
    """
    if ll_arm_i.shape != ll_arm_iii.shape:
        raise RuntimeError("残差读数：两臂 LL 形状不一致")
    mask = ~np.isnan(ll_arm_i) & ~np.isnan(ll_arm_iii)
    if int(mask.sum()) < 2:
        raise RuntimeError("残差读数：有效行 <2")
    return osq.paired_reading(ll_arm_i[mask], ll_arm_iii[mask])
