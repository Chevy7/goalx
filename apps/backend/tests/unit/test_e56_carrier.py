"""E-56 载体判定·三臂静态对照语义单测（feature-mining 票 33；prereg-30 钉值）。

被测面=docs/plans/feature-mining-20261115/research/33-e56-carrier/e56_carrier_lib.py
的纯函数接缝——prereg-30 冻结值与红线门的回归钉：force τ=0.05、三臂 z2 块
字面、主判=残差 DM 单侧 0.05、「大部分」操作化阈值 0.5、票 23 金值（面
digest/腿读数）、「吃掉大部分」判决 fork 两向+未触发三分、恒等门（二值
归一/整数线/1:1 联接）、相关性门（corr>0 绊线——反向 fixture 必须炸）、
对齐门与复制门。外部 DB/语料不在单测面（真库重建=run_e56_carrier.py 工作面）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "docs/plans/feature-mining-20261115/research/33-e56-carrier"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


L = _load("e56_carrier_lib")


# —— 冻结常数钉值（prereg-30 + 票 23 tracked 制品金值；改动=冻结面漂移） ——


def test_frozen_constants() -> None:
    assert L.FORCE_TAU == 0.05  # prereg 字面：force τ=0.05
    assert L.ALPHA == 0.05  # 主判 DM 单侧
    assert L.EAT_MOST_FRAC == 0.5  # 「大部分」操作化（备案 1）
    assert L.ARM_I_Z2 == ("jc_p_static",)  # (i) JC 静态收盘覆盖概率
    assert L.ARM_II_Z2 == ("jc_last_line",)  # (ii) JC 静态让球线（描述臂）
    assert L.ARM_III_Z2 == (
        "jc_p_static",
        "z2_line_migrations",
        "z2_dw_h",
        "z2_dw_a",
    )  # (iii) 静态(i)+原序列块联合
    assert L.Z2_ORIG == ("z2_line_migrations", "z2_dw_h", "z2_dw_a")
    assert len(L.Z1_BLOCK) == 11  # AH 线轨道形态块（票 23 BLOCK_LINE 前缀形）
    assert L.ARM_III_Z2 == L.ARM_I_Z2 + L.Z2_ORIG  # 联合臂=静态+原块字面拼接


def test_golden_pins_ticket23_literal() -> None:
    """F3：票 23 tracked JSON 字面读入断言（非手抄——值/loader 双向钉死）。"""
    assert L.GOLDEN_LEG["n"] == 14_308
    assert L.GOLDEN_LEG["n_face"] == 14_421
    assert L.GOLDEN_LEG["warmup_n"] == 113
    assert (
        L.GOLDEN_LEG["mean"] == 0.002946266594095685
    )  # v1（反转管线读数，已废止判读用）
    assert L.GOLDEN_LEG["se"] == 0.0005796723444756837
    assert L.GOLDEN_LEG["t"] == 5.08264129240217
    assert L.GOLDEN_LEG["dm"] == 5.097787647727532
    assert L.GOLDEN_LEG["p_dm"] == 1.7182299849594074e-07
    # 独立重读 tracked JSON——loader 与文件本体互证（provenance 由构造保证）
    assert L.load_ticket23_leg() == L.GOLDEN_LEG


def test_golden_pins_digests_two_track() -> None:
    """digest 双轨：v2=朝向修正后（现行门）；v1=修正前留档；s2_hhad 双轨同值。"""
    assert L.GOLDEN_DIGESTS == {
        "s1_ah": "19ddb6e9531e0564",
        "s2_hhad": "e7883a5a525ef8bc",
        "s3_hhad": "3396629675782164",
    }
    assert L.GOLDEN_DIGESTS_V1 == {
        "s1_ah": "63933137aa252316",
        "s2_hhad": "e7883a5a525ef8bc",
        "s3_hhad": "465fa0e776143f9f",
    }
    assert (
        L.GOLDEN_DIGESTS["s2_hhad"] == L.GOLDEN_DIGESTS_V1["s2_hhad"]
    )  # JC 侧不经 devig2_hk
    assert L.GOLDEN_FACE_ROWS == {"s1_ah": 44_562, "s2_hhad": 26_237, "s3_hhad": 18_931}


def test_golden_pins_leg_fixed() -> None:
    """F1③ 修正后复制门金值（+0.002946→+0.0017166，t=+3.845 仍显著存活不动）。"""
    assert L.GOLDEN_LEG_FIXED["n"] == 14_308
    assert L.GOLDEN_LEG_FIXED["mean"] == 0.001716606836267437
    assert L.GOLDEN_LEG_FIXED["t"] == 3.845129311707435
    assert L.GOLDEN_LEG_FIXED["dm"] == 3.8613707705032883
    assert L.GOLDEN_LEG_FIXED["mean"] == L.GOLDEN_DELTA


# —— 静态列构造与恒等门 ——


def test_static_columns_identity() -> None:
    """二值归一恒等：p_h+p_a≡1、p_static=q_h/(q_h+q_a)、整数线随行。"""
    cols = L.static_columns(q_h=0.3922, q_a=0.3545, last_line=-1.0)
    assert cols["jc_p_static"] == pytest.approx(0.3922 / (0.3922 + 0.3545))
    p_a = cols["jc_q_a"] / (cols["jc_q_a"] + cols["jc_q_h"])
    assert cols["jc_p_static"] + p_a == pytest.approx(1.0)
    assert cols["jc_last_line"] == -1.0
    assert set(cols) == set(L.STATIC_JOIN_COLS)


@pytest.mark.parametrize(
    ("q_h", "q_a", "line"),
    [
        (0.0, 0.4, -1.0),  # 非正概率
        (0.4, 0.0, -1.0),
        (-0.1, 0.4, -1.0),
        (0.6, 0.6, -1.0),  # q_h+q_a>1（三向归一破坏）
        (0.4, 0.35, -1.5),  # 非整数线
        (0.4, 0.35, 2.5),
    ],
)
def test_static_columns_rejects_invalid(q_h: float, q_a: float, line: float) -> None:
    with pytest.raises(ValueError, match=r"非法|越界|非整数"):
        L.static_columns(q_h=q_h, q_a=q_a, last_line=line)


def _leg_row(sid: str, mid: str, outcome: int, q_side: float) -> dict[str, object]:
    row: dict[str, object] = {
        "sid": sid,
        "jc_match_id": mid,
        "tier": "tier1",
        "league": "英超",
        "season": "2023-24",
        "kickoff_ms": 1_700_000_000_000,
        "outcome": outcome,
        "q_side": q_side,
    }
    for f in L.Z1_BLOCK + L.Z2_ORIG:
        row[f] = 0.1
    return row


def _s2_row(
    sid: str, mid: str, q_h: float, q_a: float, line: float
) -> dict[str, object]:
    return {
        "sid": sid,
        "jc_match_id": mid,
        "q_h": q_h,
        "q_a": q_a,
        "last_line": line,
    }


def test_build_carrier_face_join_integrity() -> None:
    """1:1 联接恒等：静态列与源面逐位相等；核心列原样随行。"""
    legs = [_leg_row("s1", "m1", 1, 0.55), _leg_row("s2", "m2", 0, 0.48)]
    s2 = [
        _s2_row("s1", "m1", 0.40, 0.30, -1.0),
        _s2_row("s2", "m2", 0.25, 0.50, 1.0),
    ]
    face = L.build_carrier_face(legs, s2)
    assert [r["sid"] for r in face] == ["s1", "s2"]
    assert face[0]["jc_p_static"] == pytest.approx(0.40 / 0.70)
    assert face[0]["jc_last_line"] == -1.0
    assert face[1]["jc_p_static"] == pytest.approx(0.25 / 0.75)
    assert set(face[0]) == set(L.S3_CORE_COLS) | set(L.STATIC_JOIN_COLS)
    assert face[0]["outcome"] == 1
    assert face[1]["outcome"] == 0
    assert face[0]["q_side"] == 0.55


def test_build_carrier_face_rejects_missing_pair_and_dup() -> None:
    legs = [_leg_row("s1", "m1", 1, 0.55)]
    with pytest.raises(RuntimeError, match="对键缺席"):
        L.build_carrier_face(legs, [_s2_row("s1", "m9", 0.4, 0.3, -1.0)])
    with pytest.raises(RuntimeError, match="对键缺席"):
        L.build_carrier_face(legs, [_s2_row("s9", "m1", 0.4, 0.3, -1.0)])
    with pytest.raises(RuntimeError, match="对重复"):
        L.build_carrier_face(
            legs,
            [_s2_row("s1", "m1", 0.4, 0.3, -1.0), _s2_row("s1", "m1", 0.4, 0.3, -1.0)],
        )


def test_build_carrier_face_same_sid_two_jc_matches() -> None:
    """sid 单键合法重复（一场源T↔两条 JC 记录，票 23 面原样）：对键分流。"""
    legs = [_leg_row("s1", "m1", 1, 0.55), _leg_row("s1", "m2", 0, 0.55)]
    s2 = [_s2_row("s1", "m1", 0.40, 0.30, -1.0), _s2_row("s1", "m2", 0.20, 0.55, 1.0)]
    face = L.build_carrier_face(legs, s2)
    assert face[0]["jc_p_static"] == pytest.approx(0.40 / 0.70)
    assert face[1]["jc_p_static"] == pytest.approx(0.20 / 0.75)
    assert face[0]["jc_last_line"] == -1.0
    assert face[1]["jc_last_line"] == 1.0


# —— 相关性门（corr>0 绊线——反向 fixture 必须炸） ——


def _gate_face_rows(
    flipped_static: bool = False, flipped_base: bool = False
) -> list[dict[str, object]]:
    """合成面：p_static/q_side 与 outcome 同向（翻转臂=负相关接线 bug 形态）。

    jc_q_h/jc_q_a=s2_hhad 三向归一源对形态（draw 份额 s 使 q_h+q_a<1），
    jc_p_static=剔平局二值归一——重构恒等 p_static≡q_h/(q_h+q_a) 按此构造。
    """
    rng = np.random.default_rng(33)
    n = 400
    p = np.clip(rng.uniform(0.2, 0.8, n), 0.01, 0.99)
    y = (rng.uniform(0, 1, n) < p).astype(int)
    rows: list[dict[str, object]] = []
    for pi, yi in zip(p, y, strict=True):
        q_side = float(np.clip(pi + rng.normal(0, 0.05), 0.02, 0.98))
        p_static = float(pi) if not flipped_static else float(1.0 - pi)
        q_side_v = q_side if not flipped_base else 1.0 - q_side
        s = 0.85  # 平局档份额 0.15（三向归一：q_h+q_a<1）
        rows.append(
            {
                "jc_q_h": p_static * s,
                "jc_q_a": (1.0 - p_static) * s,
                "jc_p_static": p_static,
                "jc_last_line": -1.0,
                "q_side": q_side_v,
                "outcome": int(yi),
            }
        )
    return rows


def test_correlation_gate_passes_and_reports() -> None:
    report = L.assert_carrier_gates(_gate_face_rows())
    assert report["corr_p_static_outcome"] > 0.0
    assert report["corr_q_side_outcome"] > 0.0
    assert report["n"] == 400.0
    assert report["divergence_mean"] >= 0.0


def test_correlation_gate_trips_on_flipped_static() -> None:
    with pytest.raises(RuntimeError, match=r"corr\(p_static, outcome\)"):
        L.assert_carrier_gates(_gate_face_rows(flipped_static=True))


def test_correlation_gate_trips_on_flipped_baseline() -> None:
    """corr(q_side,outcome)>0 门（F1② 恢复）：翻转基线 fixture 必炸。

    F1② 更正（2026-11-15）：首跑此门在真面上炸（−0.055）曾被误判
    「跨线锚真属性」而拆除——correctness 终审证实那正是 osq.devig2_hk
    朝向反转（w/(1+w)=补集侧）的真阳性拦截；修复后真面 +0.0550 过门，
    本门恢复为常规面效度绊线（真阳性防线教训钉死）。
    """
    with pytest.raises(RuntimeError, match=r"corr\(q_side, outcome\)"):
        L.assert_carrier_gates(_gate_face_rows(flipped_base=True))


def test_identity_gate_trips_on_non_integer_line() -> None:
    rows = _gate_face_rows()
    rows[0]["jc_last_line"] = -1.5
    with pytest.raises(RuntimeError, match="整数恒等"):
        L.assert_carrier_gates(rows)


def test_identity_gate_trips_on_broken_renormalization() -> None:
    rows = _gate_face_rows()
    rows[0]["jc_q_a"] = float(rows[0]["jc_q_a"]) * 0.5  # 重构恒等 p=q_h/(q_h+q_a) 破坏
    with pytest.raises(RuntimeError, match="重构恒等"):
        L.assert_carrier_gates(rows)


def test_identity_gate_trips_on_illegal_pair() -> None:
    rows = _gate_face_rows()
    rows[0]["jc_q_h"] = 0.6
    rows[0]["jc_q_a"] = 0.6  # q_h+q_a>1（三向归一破坏）
    with pytest.raises(RuntimeError, match="三向归一合法对"):
        L.assert_carrier_gates(rows)


# —— 对齐门 + 复制门 ——


def _run_stub(ll1: list[float], sids: list[str]) -> dict[str, object]:
    return {
        "rows": [{"sid": s} for s in sids],
        "lls": [np.full(len(sids), np.nan), np.array(ll1, dtype=float)],
    }


def test_step1_alignment_gate() -> None:
    runs = {
        "arm_i": _run_stub([1.0, 2.0, 3.0], ["a", "b", "c"]),
        "arm_iii": _run_stub([1.0, 2.0, 3.0], ["a", "b", "c"]),
    }
    L.assert_step1_alignment(runs)  # 逐位相等+同序 → 过
    runs["arm_iii"] = _run_stub([1.0, 2.5, 3.0], ["a", "b", "c"])
    with pytest.raises(RuntimeError, match="不逐位相等"):
        L.assert_step1_alignment(runs)
    runs["arm_iii"] = _run_stub([1.0, 2.0, 3.0], ["a", "c", "b"])
    with pytest.raises(RuntimeError, match="行序"):
        L.assert_step1_alignment(runs)


def test_replication_gate() -> None:
    good = {
        "mean": L.GOLDEN_LEG_FIXED["mean"],
        "se": L.GOLDEN_LEG_FIXED["se"],
        "t": L.GOLDEN_LEG_FIXED["t"],
        "p_t": L.GOLDEN_LEG_FIXED["p_t"],
        "dm": L.GOLDEN_LEG_FIXED["dm"],
        "p_dm": L.GOLDEN_LEG_FIXED["p_dm"],
    }
    L.replication_gate(good, 14_308)  # 修正后金值 → 过
    # 尾 p 绝对容差 1e-9（浮点尾数抖动带；统计量保 1e-12 相对）
    within = dict(good, p_dm=L.GOLDEN_LEG_FIXED["p_dm"] + 6.2e-14)
    L.replication_gate(within, 14_308)
    beyond = dict(good, p_dm=1e-06)
    with pytest.raises(RuntimeError, match="p_dm 不复现"):
        L.replication_gate(beyond, 14_308)
    bad = dict(good, mean=L.GOLDEN_LEG_FIXED["mean"] * 1.01)
    with pytest.raises(RuntimeError, match="mean 不复现"):
        L.replication_gate(bad, 14_308)
    with pytest.raises(RuntimeError, match="n 不复现"):
        L.replication_gate(good, 14_000)
    # 双轨分离：v1（反转管线读数）喂现行门必炸——修正前后金值不可混用
    v1 = {k: L.GOLDEN_LEG[k] for k in ("mean", "se", "t", "p_t", "dm", "p_dm")}
    with pytest.raises(RuntimeError, match="不复现"):
        L.replication_gate(v1, 14_308)


# —— 残差读数与判决 fork（prereg 两向逐字+三分） ——


def test_residual_reading_sign_convention() -> None:
    """d=LL_(i)−LL_(iii)：正均值（iii 更优）⇒ 单侧 p_t<0.5。"""
    rng = np.random.default_rng(7)
    ll_i = rng.normal(0.69, 0.05, 2_000)
    ll_iii = ll_i - 0.01 - rng.normal(0, 0.02, 2_000)  # iii 系统性更优
    r = L.residual_reading(ll_i, ll_iii)
    assert r.mean > 0
    assert r.p_t < 0.5
    assert r.p_dm < 0.5
    with pytest.raises(RuntimeError, match="形状"):
        L.residual_reading(ll_i, ll_iii[:-1])


def test_verdict_fork_sequence_branch() -> None:
    """主判 p_dm≤0.05 ⇒ 序列形态归因成立（原候选维持）——优先判。"""
    v = L.verdict(0.03, 0.8 * L.GOLDEN_DELTA)
    assert v["branch"] == "sequence_morphology"
    assert "序列形态归因成立" in v["verdict"]
    assert v["ate_most"] is True  # 吃掉与否不改变该分支
    v_edge = L.verdict(0.05, 0.1 * L.GOLDEN_DELTA)  # 边界含等：≤ 触发
    assert v_edge["branch"] == "sequence_morphology"


def test_verdict_fork_level_branch() -> None:
    """残差不显著且 Δ_(i)≥半金值 ⇒ 载体=跨源收盘/线水平（序列块不毕业）。"""
    v = L.verdict(0.20, 0.8 * L.GOLDEN_DELTA)
    assert v["branch"] == "cross_source_level"
    assert "JC 收盘水平进特征面候选" in v["verdict"]
    assert v["ate_most"] is True
    v_edge = L.verdict(0.20, 0.5 * L.GOLDEN_DELTA)  # 「大部分」边界含等
    assert v_edge["branch"] == "cross_source_level"
    assert v_edge["eat_fraction"] == pytest.approx(0.5)


def test_verdict_fork_untriggered_branch() -> None:
    """残差不显著且未吃大部分 ⇒ 两向判决词均未触发（如实上报）。"""
    v = L.verdict(0.20, 0.3 * L.GOLDEN_DELTA)
    assert v["branch"] == "untriggered"
    assert "未触发" in v["verdict"]
    assert v["ate_most"] is False
    assert v["eat_fraction"] == pytest.approx(0.3)


def test_eat_fraction() -> None:
    assert L.eat_fraction(L.GOLDEN_DELTA) == pytest.approx(1.0)
    assert L.eat_fraction(0.0) == 0.0
    assert L.eat_fraction(-L.GOLDEN_DELTA) == pytest.approx(-1.0)
