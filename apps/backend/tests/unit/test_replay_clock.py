"""E-69 修复不变性门（edge-correct 票 01；判据=裁 1 冻结回归门）。

断言面=「输入变换 → 输出集合不变」（板 spec Testing Decisions 字面），
不 assert 内部结构。五门各一 + 墙钟行为用例：

1. 赛果替换不变性：固定赛前数据仅换最终比分 → 候选 (sid, mid) 集合不变
   （keep_push 面）；修复前红对照=旧 push 剔除规则同比分替换下集合改变。
2. 前缀不变性：追加未来价格记录 → 既往时刻决策不变；修复前红对照=旧
   「此后无更新 ⇒ 停售」配腿规则在追加后翻转。
3. 决策时刻冻结：t_stop 纯函数于 kickoff（票 47 先例：锚=竞彩停售非
   开球）；一切消费时戳 ≤ t_dec。
4. 可购性未识别=双报：无实际销售状态证据 → unidentified（不默认停售/
   在售），主面剔除、伴随面单列；有证据 → evidenced 按证据分类。
5. 特征可得时间 ≤ t_dec 逐行证明，或该行标注排除。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from goalx_backend.evaluation import replay_clock as rc

BEIJING = timezone(timedelta(hours=8))


#: 合成毫秒时刻（北京墙钟）
def bj_ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(
        datetime(year, month, day, hour, minute, tzinfo=BEIJING).timestamp() * 1000
    )


def fixture_row(sid: str, kickoff_ms: int, hg: int, ag: int) -> dict[str, int | str]:
    return {
        "sid": sid,
        "league": "英超",
        "season": "2025-26",
        "kickoff_ms": kickoff_ms,
        "home_goals": hg,
        "away_goals": ag,
    }


def ah_events(sid_kickoff: int) -> list[tuple[int, str, float, float, float]]:
    """五书 AH 线事件（中位线 -1.0；末笔近 t_stop——盘口在售期间的正常形态）。"""
    base = sid_kickoff - 6 * 3_600_000
    books = ("Bet 365", "Pinnacle", "William Hill", "Ladbrokes", "Crown")
    events: list[tuple[int, str, float, float, float]] = []
    for i, book in enumerate(books):
        events.append((base + i * 60_000, book, -1.0, 0.95, 0.95))
        events.append((base + 3 * 3_600_000 + i * 60_000, book, -1.0, 0.92, 0.98))
    return events


def hhad_ticks(kickoff_ms: int) -> list[tuple[int, int, float, float, float, float]]:
    """JC hhad 两笔合格变价（整数线 -1；t ≤ t_stop）。"""
    t_stop = rc.sale_stop_ms(kickoff_ms)
    return [
        (t_stop - 5 * 3_600_000, 1, 2.20, 3.30, 3.05, -1.0),
        (t_stop - 1 * 3_600_000, 2, 2.10, 3.35, 3.15, -1.0),
    ]


def s2_row(sid: str, mid: str, kickoff_ms: int, hg: int, ag: int) -> dict[str, object]:
    return {
        "sid": sid,
        "jc_match_id": mid,
        "tier": "tier1",
        "kickoff_ms": kickoff_ms,
        "home_goals": hg,
        "away_goals": ag,
        "hhad_ticks": hhad_ticks(kickoff_ms),
    }


# ---------------------------------------------------------------- 门 1


def test_gate1_candidate_keys_invariant_under_score_replacement() -> None:
    """门 1：仅换最终比分 → 候选 (sid, mid) 集合完全不变（push 行不消失）。"""
    ko_a, ko_b = bj_ms(2026, 3, 10, 19, 30), bj_ms(2026, 3, 10, 22, 0)
    # m1: 中位线 -1.0——比分 A (2,0) 非走盘、比分 B (0,1) 恰走盘（margin=line）
    for hg_a, ag_a, hg_b, ag_b in ((2, 0, 0, 1), (1, 1, 2, 1)):
        fx_a = [
            fixture_row("s1", ko_a, hg_a, ag_a),
            fixture_row("s2", ko_b, hg_b, ag_b),
        ]
        fx_b = [
            fixture_row("s1", ko_a, hg_b, ag_b),
            fixture_row("s2", ko_b, hg_a, ag_a),
        ]
        s2_rows = [
            s2_row("s1", "m1", ko_a, 2, 0),
            s2_row("s2", "m2", ko_b, 1, 1),
        ]
        keys_a = rc.candidate_keys(
            [
                rc.ah_face_row(r, ah_events(ko_a if r["sid"] == "s1" else ko_b))
                for r in fx_a
            ],
            s2_rows,
        )
        keys_b = rc.candidate_keys(
            [
                rc.ah_face_row(r, ah_events(ko_a if r["sid"] == "s1" else ko_b))
                for r in fx_b
            ],
            s2_rows,
        )
        assert keys_a == keys_b
        assert ("s1", "m1") in keys_a
        assert ("s2", "m2") in keys_a


def test_gate1_red_old_push_drop_rule_was_result_dependent() -> None:
    """修复前红对照：旧 push 剔除规则（keep_push=False）同比分替换下集合改变。"""
    ko = bj_ms(2026, 3, 10, 19, 30)
    events = ah_events(ko)
    nonpush = rc.ah_face_row(fixture_row("s1", ko, 2, 0), events, keep_push=False)
    push = rc.ah_face_row(fixture_row("s1", ko, 0, 1), events, keep_push=False)
    assert nonpush is not None
    assert push is None  # 旧行为：走盘比分 → 行被删（结果依赖=被废止语义）
    # 同数据 keep_push=True：push 比分行保留（标签缺失、候选不消失）
    kept = rc.ah_face_row(fixture_row("s1", ko, 0, 1), events, keep_push=True)
    assert kept is not None
    assert kept["outcome"] is None


# ---------------------------------------------------------------- 门 3


def test_gate3_sale_stop_wall_clock_forms() -> None:
    """门 3a：停售锚墙钟两形态（票 47/票 09 考据）。"""
    # 晚间场（同销售日、开球前 1h 提前量）
    assert rc.sale_stop_ms(bj_ms(2026, 3, 10, 19, 30)) == bj_ms(2026, 3, 10, 18, 30)
    # 临近日终场：min(开球−1h, 22:00)=22:00
    assert rc.sale_stop_ms(bj_ms(2026, 3, 10, 23, 0)) == bj_ms(2026, 3, 10, 22, 0)
    # 凌晨场：前夜 22:00 日终停售（距开球 3-12h+）
    assert rc.sale_stop_ms(bj_ms(2026, 3, 11, 3, 0)) == bj_ms(2026, 3, 10, 22, 0)
    # 跨月/跨年边界（销售日=前一自然日）
    assert rc.sale_stop_ms(bj_ms(2026, 1, 1, 1, 0)) == bj_ms(2025, 12, 31, 22, 0)


def test_gate3_decision_snapshot_frozen_and_truncated() -> None:
    """门 3b：决策快照冻结——t_dec 纯于 kickoff，一切消费时戳 ≤ t_dec。

    输入变换=追加未来 hhad/had 变价记录 → 快照逐字段不变（前缀不变性的
    时钟面）。
    """
    ko = bj_ms(2026, 3, 10, 19, 30)
    fx = fixture_row("s1", ko, 2, 0)
    ticks = hhad_ticks(ko)
    snap = rc.decision_snapshot(fx, ticks)
    assert snap["t_dec_ms"] == rc.sale_stop_ms(ko)
    assert snap["inputs_time_max_ms"] <= snap["t_dec_ms"]
    assert snap["sp"] is not None
    # 追加未来记录（hhad 变价晚于 t_stop）→ 快照不变
    appended = [*ticks, (ko - 60_000, 9, 1.90, 3.60, 3.60, -1.0)]
    snap2 = rc.decision_snapshot(fx, appended)
    assert snap2 == snap


# ---------------------------------------------------------------- 门 2


def _had_pool(kickoff_ms: int) -> dict[str, list[tuple[int, int, float, float, float]]]:
    t_stop = rc.sale_stop_ms(kickoff_ms)
    return {
        "p1": [(t_stop - 4 * 3_600_000, 1, 1.80, 3.40, 4.20)],
        "p2": [(t_stop - 2 * 3_600_000, 1, 2.50, 3.10, 2.70)],
    }


def test_gate2_pair_decision_prefix_invariant() -> None:
    """门 2：追加未来价格记录 → 既往时刻配腿决策不变。"""
    ko_main = bj_ms(2026, 3, 10, 19, 30)
    t_dec = rc.sale_stop_ms(ko_main)
    pool = _had_pool(ko_main)
    stops = {
        "p1": rc.sale_stop_ms(bj_ms(2026, 3, 10, 21, 0)),
        "p2": rc.sale_stop_ms(bj_ms(2026, 3, 10, 20, 0)),
    }
    day_index = {"2026-03-10": ["p1", "p2"]}
    base = rc.pair_leg(day_index, pool, stops, "2026-03-10", t_dec, own_mid="m0")
    # 归一隐含概率最大格：p1 主格 1/1.80 归一 ≈0.511 > p2 主格 ≈0.366
    assert base is not None
    assert base[0] == "p1"
    assert base[1] == "h"
    assert math.isclose(base[3], (1 / 1.80) / (1 / 1.80 + 1 / 3.40 + 1 / 4.20))
    # 追加未来 had 变价（晚于 t_dec）→ 决策不变
    pool_appended = {k: list(v) for k, v in pool.items()}
    pool_appended["p1"].append((ko_main, 2, 1.50, 4.00, 6.00))
    again = rc.pair_leg(
        day_index, pool_appended, stops, "2026-03-10", t_dec, own_mid="m0"
    )
    assert again == base


def test_gate2_red_old_stopped_inference_flips_on_append() -> None:
    """修复前红对照：旧「此后无更新 ⇒ 已停售」规则在追加记录后翻转。"""
    ko_main = bj_ms(2026, 3, 10, 19, 30)
    t_dec = rc.sale_stop_ms(ko_main)
    pool = {"p1": [(t_dec - 4 * 3_600_000, 1, 1.80, 3.40, 4.20)]}
    stops = {"p1": rc.sale_stop_ms(bj_ms(2026, 3, 10, 21, 0))}

    def old_rule(ticks: list[tuple[int, int, float, float, float]]) -> str | None:
        # 旧语义（run_10 C5）：末笔时刻 < 决策时点 → 已停售不可购；否则在售
        return "stopped" if ticks[-1][0] < t_dec else "on_sale"

    assert old_rule(pool["p1"]) == "stopped"  # 旧行为：无更新被臆断为停售
    appended = pool["p1"] + [(ko_main, 2, 1.50, 4.00, 6.00)]
    assert old_rule(appended) == "on_sale"  # 追加一条未来记录 → 过去决策翻转
    # 修复后：资格只看构造窗与 ≤t_dec 数据，追加不改变结果
    fixed = rc.pair_leg(
        {"2026-03-10": ["p1"]}, pool, stops, "2026-03-10", t_dec, own_mid="m0"
    )
    fixed_appended = rc.pair_leg(
        {"2026-03-10": ["p1"]},
        {"p1": appended},
        stops,
        "2026-03-10",
        t_dec,
        own_mid="m0",
    )
    assert fixed is not None
    assert fixed == fixed_appended


# ---------------------------------------------------------------- 门 4


def test_gate4_purchasability_unidentified_double_report() -> None:
    """门 4：无实际销售状态证据 → unidentified（不默认停售/在售）=双报。"""
    t_dec = bj_ms(2026, 3, 10, 18, 30)
    # 无任何观测 → 未识别
    assert rc.purchasability_at([], t_dec) == "unidentified"
    # 观测全晚于 t_dec → 未识别（不得用未来观测回填）
    late = [(t_dec + 3_600_000, "on_sale")]
    assert rc.purchasability_at(late, t_dec) == "unidentified"
    # 实际证据：t_dec 前最后观测 on_sale → evidenced_on_sale
    obs = [(t_dec - 7_200_000, "on_sale"), (t_dec - 3_600_000, "on_sale")]
    assert rc.purchasability_at(obs, t_dec) == "evidenced_on_sale"
    # 实际证据：t_dec 前已 stopped → evidenced_stopped（识别为不可购=剔除非双报）
    obs_stop = [(t_dec - 7_200_000, "on_sale"), (t_dec - 3_600_000, "stopped")]
    assert rc.purchasability_at(obs_stop, t_dec) == "evidenced_stopped"
    # 双报结构：主面=evidenced_on_sale；伴随面=unidentified；evidenced_stopped 剔除
    rows = [
        {"id": "t1", "purchasability": "evidenced_on_sale"},
        {"id": "t2", "purchasability": "unidentified"},
        {"id": "t3", "purchasability": "unidentified"},
        {"id": "t4", "purchasability": "evidenced_stopped"},
    ]
    main_face, companion_face, dropped = rc.split_by_purchasability(rows)
    assert [r["id"] for r in main_face] == ["t1"]
    assert [r["id"] for r in companion_face] == ["t2", "t3"]
    assert [r["id"] for r in dropped] == ["t4"]


# ---------------------------------------------------------------- 门 5


def test_gate5_feature_time_proven_or_excluded() -> None:
    """门 5：特征可得时间 ≤ t_dec 逐行证明，或该行标注排除。"""
    t_dec = bj_ms(2026, 3, 10, 18, 30)
    rows = [
        {"id": "r1", "t_dec_ms": t_dec, "inputs_time_max_ms": t_dec - 3_600_000},
        {"id": "r2", "t_dec_ms": t_dec, "inputs_time_max_ms": t_dec - 1},
        {"id": "r3", "t_dec_ms": t_dec, "inputs_time_max_ms": t_dec + 3_600_000},
    ]
    clean, excluded = rc.partition_time_proven(rows)
    assert [r["id"] for r in clean] == ["r1", "r2"]
    assert [r["id"] for r in excluded] == ["r3"]
    assert excluded[0]["exclusion"] == "feature_time_gt_t_dec"
    # 面构造层即证明：ah/hhad 行的消费时戳上界=as_of
    ko = bj_ms(2026, 3, 10, 19, 30)
    as_of = rc.sale_stop_ms(ko)
    ah = rc.ah_face_row(fixture_row("s1", ko, 2, 0), ah_events(ko), as_of_ms=as_of)
    assert ah is not None
    assert ah["feature_time_ms"] <= as_of
    jc = rc.hhad_face_row(
        fixture_row("s1", ko, 2, 0),
        hhad_ticks(ko),
        as_of_ms=as_of,
    )
    assert jc is not None
    assert jc["feature_time_ms"] <= as_of


# ---------------------------------------------------------------- 面构造行为


def test_ah_face_row_basics() -> None:
    """AH 面：≥5 书门槛（赛前可得性，非比分依赖）；q_side 朝向与截断。"""
    ko = bj_ms(2026, 3, 10, 19, 30)
    events = ah_events(ko)
    row = rc.ah_face_row(fixture_row("s1", ko, 3, 0), events)
    assert row is not None
    assert row["outcome"] == 1
    assert row["q_side"] > 0.5  # 主水 0.92<0.98 → 主侧概率大（devig2_hk 朝向）
    # 四书=基线不足 → 行不构造（赛前数据可得性；换比分不改变此判定）
    thin = events[:4]
    assert rc.ah_face_row(fixture_row("s1", ko, 3, 0), thin) is None
    # as_of 截断：更早截止=只用 ≤as_of 事件
    early = rc.sale_stop_ms(ko) - 4 * 3_600_000
    row_early = rc.ah_face_row(fixture_row("s1", ko, 3, 0), events, as_of_ms=early)
    assert row_early is not None
    assert row_early["feature_time_ms"] <= early
    assert row_early["q_side"] != row["q_side"]  # 末段水位变化被截断


def test_ah_face_row_median_line_group_semantics() -> None:
    """AH 面：中位线=**每书收盘线**中位（非事件流线中位）；半阶点取最近线
    书群（tie 浅线）——票 23 ``build_face_ah_ou`` 逐字语义钉值。"""
    ko = bj_ms(2026, 3, 10, 19, 30)
    base = ko - 6 * 3_600_000
    # 6 书收盘线 [-1.25, -1.0, -1.0, -1.0, -0.75, -0.5] → 中位 -1.0；
    # at-line 群=三个 -1.0 书（水位各书不同 → q_side 只由该群决定）
    spec = [
        (-1.25, 0.80, 1.10),
        (-1.0, 0.90, 1.00),
        (-1.0, 0.94, 0.96),
        (-1.0, 0.98, 0.92),
        (-0.75, 1.02, 0.88),
        (-0.5, 1.10, 0.80),
    ]
    events = [
        (base + i * 60_000, f"b{i}", ln, hw, aw) for i, (ln, hw, aw) in enumerate(spec)
    ]
    row = rc.ah_face_row(fixture_row("s1", ko, 3, 0), events)
    assert row is not None
    assert row["close_line"] == -1.0
    assert row["n_close_books"] == 6
    # at-line 群=中位水位 (0.94, 0.96)：devig2_hk → ph=1/1.94, pa=1/1.96
    expect = (1 / 1.94) / (1 / 1.94 + 1 / 1.96)
    assert math.isclose(row["q_side"], expect)
    # 半阶点：6 书收盘线中位 -0.875 无书 → 最近线群=浅侧 -0.75（tie 浅线）
    spec2 = [
        (-1.25, 0.80, 1.10),
        (-1.0, 0.90, 1.00),
        (-1.0, 0.94, 0.96),
        (-0.75, 1.02, 0.88),
        (-0.75, 1.06, 0.84),
        (-0.5, 1.10, 0.80),
    ]
    events2 = [
        (base + i * 60_000, f"c{i}", ln, hw, aw) for i, (ln, hw, aw) in enumerate(spec2)
    ]
    row2 = rc.ah_face_row(fixture_row("s1", ko, 0, 1), events2)
    assert row2 is not None
    # 群=-0.75 两书中位水 (1.04, 0.86) → devig2_hk=1/(1+w)
    expect2 = (1 / 2.04) / (1 / 2.04 + 1 / 1.86)
    assert math.isclose(row2["q_side"], expect2)
    # 收盘=每书末笔：同书追加末笔，早笔不改收盘
    events3 = [*events2[:1], (base + 9 * 60_000, "c0", -1.25, 0.70, 1.30), *events2[1:]]
    row3 = rc.ah_face_row(fixture_row("s1", ko, 0, 1), events3)
    assert row3 is not None
    assert row3["q_side"] == row2["q_side"]  # c0 末笔仍 -1.25，群构成不变


def test_hhad_face_row_basics() -> None:
    """hhad 面：≥2 合格变价门槛；z2 特征与末笔基线按 as_of 截断。"""
    ko = bj_ms(2026, 3, 10, 19, 30)
    ticks = hhad_ticks(ko)
    row = rc.hhad_face_row(fixture_row("s1", ko, 2, 0), ticks)
    assert row is not None
    assert row["last_line"] == -1.0
    assert row["line_migrations"] == 0.0
    assert row["dw_h"] == 2.10 - 2.20  # 末笔−首笔
    assert abs(sum((row["q_h"], row["q_d"], row["q_a"])) - 1.0) < 1e-9
    assert row["outcome"] == 0  # 调整后 2-0+(-1)=1>0 → 主胜格 0（osq 语义）
    # 单笔合格变价 → 面规则不收（<2）
    assert rc.hhad_face_row(fixture_row("s1", ko, 2, 0), ticks[:1]) is None
    # 平局结局（让球平格）在标签层映射为 push 哨兵——由 legs 层处理，此处 outcome=1
    draw = rc.hhad_face_row(fixture_row("s1", ko, 1, 0), ticks)
    assert draw is not None
    assert draw["outcome"] == 1
