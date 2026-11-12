"""特征面①（票 10）：② 积分意外/③a 对手调整 npxG/① 配对的行为断言。

钉外部行为（spec Testing Decisions Seam 2）：严格 PIT（过去比赛赛前锚、
同日互不可见、未来行不改既有读数）、置零/留空语义、衰减权重约定、
配对歧义不硬配——不钉内部结构。③a 含一个「直接式参考实现」对照测试
（按 §2 公式直算 vs 模块增量递推，两条独立代码路径互证）。
"""

from __future__ import annotations

import math

import pytest

from goalx_backend.modelling.edge_features import (
    MIN_ANCHORED_SURPRISE,
    SEASON_MIN_SAMPLES,
    SURPRISE_HALF_LIFE,
    EdgeRow,
    UnderstatRow,
    UniverseFixture,
    build_edge_features,
    devig_simple,
    pair_understat_npxg,
)

DAY = 86_400_000
HOUR = 3_600_000


def _row(
    sid: str,
    day: int,
    home: str = "H",
    away: str = "A",
    hg: int = 1,
    ag: int = 0,
    *,
    sp: tuple[float, float, float] | None = None,
    npxg: tuple[float, float] | None = None,
    season: str = "2023-24",
    league: str = "英超",
    pub_offset: int = -HOUR,
    ko_offset: int = 0,
) -> EdgeRow:
    """测试行工厂：kickoff=day 日 ko_offset 时刻；SP 末笔=kickoff+pub_offset。"""
    kwargs: dict[str, object] = {}
    if sp is not None:
        kwargs = {
            "sp_h": sp[0],
            "sp_d": sp[1],
            "sp_a": sp[2],
            "q_published_ms": day * DAY + ko_offset + pub_offset,
        }
    if npxg is not None:
        kwargs["npxg_home"] = npxg[0]
        kwargs["npxg_away"] = npxg[1]
        kwargs["npxg_source"] = "understat_history"
    return EdgeRow(
        sid=sid,
        league=league,
        kickoff_ms=day * DAY + ko_offset,
        season=season,
        home=home,
        away=away,
        home_goals=hg,
        away_goals=ag,
        **kwargs,  # type: ignore[arg-type]
    )


def _r(half_life: float = SURPRISE_HALF_LIFE) -> float:
    return 0.5 ** (1.0 / half_life)


def test_devig_simple_normalizes() -> None:
    """简单归一去水：1/o 归一、三向和为 1。"""
    p = devig_simple(2.0, 3.0, 3.0)
    assert p == pytest.approx((0.45 / 1.05, 0.3 / 1.05, 0.3 / 1.05))
    assert sum(p) == pytest.approx(1.0)


# --------------------------------------------------------------- ② PIT 断言


def test_sp_anchor_not_strictly_pre_kickoff_rejected() -> None:
    """严格 PIT：末笔时刻 == kickoff 或晚于 → fail-loud（恰开球不放行）。"""
    for offset in (0, HOUR):
        with pytest.raises(ValueError, match="kickoff"):
            build_edge_features([_row("m1", 1, sp=(2.0, 3.0, 3.0), pub_offset=offset)])


def test_sp_anchor_without_timestamp_rejected() -> None:
    """SP 在场而末笔时刻缺席 → fail-loud（PIT 不可断言）。"""
    row = EdgeRow(
        sid="m1",
        league="英超",
        kickoff_ms=DAY,
        season="2023-24",
        home="H",
        away="A",
        home_goals=1,
        away_goals=0,
        sp_h=2.0,
        sp_d=3.0,
        sp_a=3.0,
    )
    with pytest.raises(ValueError, match="末笔时刻缺席"):
        build_edge_features([row])


def test_partial_triple_or_single_sided_npxg_rejected() -> None:
    """SP 三向/ npxG 双侧须齐备——不拆对。"""
    with pytest.raises(ValueError, match="SP 三向"):
        build_edge_features([_row("m1", 1, sp=(2.0, 3.0, None))])
    with pytest.raises(ValueError, match="npxG"):
        build_edge_features([_row("m1", 1, npxg=(1.0, None))])


def test_sp_bad_odds_rejected() -> None:
    """SP ≤1.0 的封盘占位价 → fail-loud（装配层须先滤）。"""
    with pytest.raises(ValueError, match="非法价"):
        build_edge_features([_row("m1", 1, sp=(1.0, 3.0, 3.0))])


def test_unsorted_or_duplicate_sid_rejected() -> None:
    """乱序/重复 sid → fail-loud（严格 PIT 前提）。"""
    with pytest.raises(ValueError, match="升序"):
        build_edge_features([_row("m2", 2), _row("m1", 1)])
    with pytest.raises(ValueError, match="sid 重复"):
        build_edge_features([_row("m1", 1), _row("m1", 2)])


# --------------------------------------------------------------- ② 派生行为


def test_surprise_decay_hand_computed() -> None:
    """主窗手算对齐：权重 r^k（按全部已赛场次计龄），<3 锚备侧置零。"""
    sp = (2.0, 3.0, 3.0)
    rows = [
        _row("m1", 1, "H", "A", 2, 1, sp=sp),
        _row("m2", 2, "H", "B", 1, 1, sp=sp),
        _row("m3", 3, "H", "A", 3, 0, sp=sp),
        _row("t", 4, "H", "A", 0, 0),
    ]
    face = build_edge_features(rows)["t"]
    qh, qd, _ = devig_simple(*sp)
    s_home_win = 3.0 - (3.0 * qh + qd)
    s_home_draw = 1.0 - (3.0 * qh + qd)
    r = _r()
    expected_h = (r * s_home_win + r**2 * s_home_draw + r**3 * s_home_win) / (
        r + r**2 + r**3
    )
    assert face.surprise_anchored_home == 3
    # A 侧仅 2 场锚备（m1/m3 客场败）——<3 置零退回① → 差=H 侧值本身
    assert face.surprise_anchored_away == 2
    assert face.surprise_diff_hl10 == pytest.approx(expected_h)


def test_unanchored_match_consumes_age_not_value() -> None:
    """锚缺失场不入值但占龄：隔场锚与相邻锚权重不同（有效样本收缩）。"""
    sp = (2.0, 3.0, 3.0)
    qh, qd, _ = devig_simple(*sp)
    value = 3.0 - (3.0 * qh + qd)
    anchored_old = _row("m1", 1, "H", "X1", 2, 0, sp=sp)
    unanchored = _row("gap", 2, "H", "X2", 2, 0)
    anchored_mid = _row("m3", 3, "H", "X3", 2, 0, sp=sp)
    anchored_new = _row("m4", 4, "H", "X4", 2, 0, sp=sp)
    target = _row("t", 5, "H", "A", 0, 0)
    with_gap = build_edge_features(
        [anchored_old, unanchored, anchored_mid, anchored_new, target]
    )["t"]
    no_gap = build_edge_features([anchored_old, anchored_mid, anchored_new, target])[
        "t"
    ]
    r = _r()
    # 两边都是 3 场锚备（过 <3 门）：有隔场 → 老锚龄 +1（权重 r⁴）；无 → r³
    assert with_gap.surprise_diff_hl10 == pytest.approx(
        (r * value + r**2 * value + r**4 * value) / (r + r**2 + r**4)
    )
    assert no_gap.surprise_diff_hl10 == pytest.approx(
        (r * value + r**2 * value + r**3 * value) / (r + r**2 + r**3)
    )
    assert with_gap.surprise_diff_hl10 != no_gap.surprise_diff_hl10


def test_sensitivity_windows_weights_differ() -> None:
    """敏感性窗一次派生：hl6/hl10/hl20 各自权重手算对齐。"""
    sp = (2.0, 3.0, 3.0)
    qh, qd, _ = devig_simple(*sp)
    rows = [
        _row("m1", 1, "H", "X1", 2, 0, sp=sp),
        _row("m2", 2, "H", "X2", 1, 1, sp=sp),
        _row("m3", 3, "H", "X3", 2, 0, sp=sp),
        _row("t", 4, "H", "A", 0, 0),
    ]
    face = build_edge_features(rows)["t"]
    values = [
        3.0 - (3.0 * qh + qd),  # m1 胜（最老）
        1.0 - (3.0 * qh + qd),  # m2 平
        3.0 - (3.0 * qh + qd),  # m3 胜（最近）
    ]
    for hl, attr in (
        (6.0, "surprise_diff_hl6"),
        (10.0, "surprise_diff_hl10"),
        (20.0, "surprise_diff_hl20"),
    ):
        rr = _r(hl)
        expected = (rr * values[2] + rr**2 * values[1] + rr**3 * values[0]) / (
            rr + rr**2 + rr**3
        )
        assert getattr(face, attr) == pytest.approx(expected)
    assert face.surprise_diff_hl6 != face.surprise_diff_hl20


def test_season_window_is_plain_mean_at_six_samples() -> None:
    """当季累计=无衰减均值：同值 6 场（场龄不同）→ 均值=该值。"""
    sp = (2.0, 3.0, 3.0)
    qh, qd, _ = devig_simple(*sp)
    value = 3.0 - (3.0 * qh + qd)
    rows = [
        *(_row(f"m{i}", i + 1, "H", f"X{i}", 2, 0, sp=sp) for i in range(6)),
        _row("t", 30, "H", "A", 0, 0),
    ]
    face = build_edge_features(rows)["t"]
    assert face.surprise_diff_season == pytest.approx(value)  # H 侧 6 场均值
    assert face.surprise_anchored_home == 6


def test_season_window_floor_and_reset() -> None:
    """当季 <6 置零；跨季重置（新赛季从零计）但衰减主窗跨季连续。"""
    sp = (2.0, 3.0, 3.0)
    rows = [
        *(
            _row(f"a{i}", i + 1, "H", f"X{i}", 2, 0, sp=sp, season="2022-23")
            for i in range(6)
        ),
        _row("t1", 20, "H", "A", 0, 0, season="2022-23"),
        _row("t2", 21, "H", "A", 0, 0, season="2023-24"),
    ]
    faces = build_edge_features(rows)
    qh, qd, _ = devig_simple(*sp)
    assert faces["t1"].surprise_diff_season == pytest.approx(3.0 - (3.0 * qh + qd))
    # 新赛季 0 场锚备 → 当季置零（衰减主窗跨季连续保留历史）
    assert faces["t2"].surprise_diff_season == 0.0
    assert faces["t2"].surprise_diff_hl10 != 0.0


# --------------------------------------------------------------- PIT 消费纪律


def test_same_day_matches_invisible_to_each_other() -> None:
    """同日互不可见：晚场不见早场（保守 PIT，lag_features 先例）。"""
    sp = (2.0, 3.0, 3.0)
    early = _row("early", 1, "H", "A", 2, 0, sp=sp, ko_offset=10 * HOUR)
    late = _row("late", 1, "H", "A", 1, 1, sp=sp, ko_offset=20 * HOUR)
    solo = build_edge_features([late])["late"]
    both = build_edge_features([early, late])["late"]
    assert solo.surprise_anchored_home == both.surprise_anchored_home == 0
    next_day = build_edge_features([early, late, _row("next", 2, "H", "A", 0, 0)])[
        "next"
    ]
    assert next_day.surprise_anchored_home == 2  # 次日双场皆可见


def test_future_rows_do_not_change_past_features() -> None:
    """外部行为钉死：追加未来行，既有场的特征读数一字不变（无前视）。"""
    sp = (2.0, 3.0, 3.0)
    rows = [
        _row("m1", 1, "H", "A", 2, 0, sp=sp, npxg=(2.0, 0.5)),
        _row("m2", 2, "H", "B", 1, 1, sp=sp, npxg=(1.0, 1.0)),
        _row("m3", 3, "H", "A", 2, 0, sp=sp, npxg=(1.5, 0.7)),
    ]
    prefix_faces = build_edge_features(rows)
    extended = [
        *rows,
        _row("m4", 4, "H", "A", 0, 1, sp=sp, npxg=(0.4, 1.8)),
        _row("m5", 5, "H", "A", 0, 2, sp=sp, npxg=(0.3, 2.2)),
    ]
    full_faces = build_edge_features(extended)
    for sid in ("m1", "m2", "m3"):
        assert prefix_faces[sid] == full_faces[sid]


def test_determinism() -> None:
    """纯函数：同输入同输出。"""
    rows = [
        _row("m1", 1, "H", "A", 2, 0, sp=(2.0, 3.0, 3.0), npxg=(2.0, 0.5)),
        _row("m2", 2, "H", "A", 1, 1, sp=(2.0, 3.0, 3.0), npxg=(1.0, 1.0)),
        _row("t", 3, "H", "A", 0, 0),
    ]
    assert build_edge_features(rows) == build_edge_features(rows)


# --------------------------------------------------------------- ③a 派生行为


def test_adj_hand_computed_with_v_neutral() -> None:
    """③a 手算对齐（v=1：<50 场联赛样本）：对手强度÷联赛均值校正。"""
    rows = [
        _row("d1a", 1, "A", "B", 1, 0, npxg=(2.0, 0.5)),
        _row("d1b", 1, "C", "D", 1, 0, npxg=(1.0, 1.0)),
        _row("d2a", 2, "A", "C", 1, 0, npxg=(1.5, 0.75)),
        _row("d2b", 2, "B", "D", 1, 0, npxg=(1.0, 1.2)),
        _row("t", 3, "A", "B", 0, 0),
    ]
    face = build_edge_features(rows)["t"]
    # day2 的 adj 用 day1 前批联赛均值（同日不可见）=4.5/4；C/D 赛前速率=1.0
    league_mean = 4.5 / 4
    adj_for_a = 1.5 / (1.0 / league_mean)
    adj_against_a = 0.75 / (1.0 / league_mean)
    adj_for_b = 1.0 / (1.0 / league_mean)
    adj_against_b = 1.2 / (1.0 / league_mean)
    assert face.npxg_adj_for_short_diff == pytest.approx(adj_for_a - adj_for_b)
    assert face.npxg_adj_against_short_diff == pytest.approx(
        adj_against_a - adj_against_b
    )
    # 长层：当季 adj 样本 1 <6 → 置零（有覆盖史的中性值）
    assert face.npxg_adj_for_long_diff == 0.0
    assert face.npxg_adj_against_long_diff == 0.0
    assert face.adj_samples_home == 1
    assert face.adj_season_home == 1


def test_adj_venue_ratio_when_season_samples_sufficient() -> None:
    """v 系数真生效：当季样本过门后主/客速率比进入分母（主÷v、客÷1/v）。"""
    rows = [
        _row("d1a", 1, "A", "B", 1, 0, npxg=(3.0, 1.0)),
        _row("d1b", 1, "C", "D", 1, 0, npxg=(1.0, 1.0)),
        _row("d2a", 2, "A", "C", 1, 0, npxg=(1.2, 0.9)),
        _row("t", 3, "A", "C", 0, 0),
    ]
    neutral = build_edge_features(rows)["t"]  # 默认门 50 → v=1
    venue = build_edge_features(rows, venue_min_matches=2)["t"]
    league_mean = (3.0 + 1.0 + 1.0 + 1.0) / 4  # day2 前批均值
    # day1 后当季主 4.0 / 客 2.0 → v=2.0（n=2 过门）；A 主场 v_j=2、C 客场 v_j=1/2
    # C 赛前 raw_for=1.0/raw_against=1.0；A 赛前 raw_for=3.0/raw_against=1.0
    def_opp_c, att_opp_c = 1.0 / league_mean, 1.0 / league_mean  # A 的对手 C
    def_opp_a, att_opp_a = 1.0 / league_mean, 3.0 / league_mean  # C 的对手 A
    assert neutral.npxg_adj_for_short_diff == pytest.approx(
        1.2 / def_opp_c - 0.9 / def_opp_a
    )
    assert neutral.npxg_adj_against_short_diff == pytest.approx(
        0.9 / att_opp_c - 1.2 / att_opp_a
    )
    assert venue.npxg_adj_for_short_diff == pytest.approx(
        1.2 / (def_opp_c * 2.0) - 0.9 / (def_opp_a * 0.5)
    )
    assert venue.npxg_adj_against_short_diff == pytest.approx(
        0.9 / (att_opp_c * 2.0) - 1.2 / (att_opp_a * 0.5)
    )


def test_npxg_absent_leaves_adj_blank_but_surprise_derived() -> None:
    """E1/SC0 形态：无 npxG 主口径覆盖 → ③a 留空 None；② 照常派生。"""
    sp = (2.0, 3.0, 3.0)
    rows = [
        _row("m1", 1, "H", "A", 2, 0, sp=sp),
        _row("m2", 2, "H", "A", 2, 0, sp=sp),
        _row("m3", 3, "H", "A", 2, 0, sp=sp),
        _row("t", 4, "H", "A", 0, 0),
    ]
    face = build_edge_features(rows)["t"]
    assert face.npxg_adj_for_short_diff is None
    assert face.npxg_adj_against_short_diff is None
    assert face.npxg_adj_for_long_diff is None
    assert face.npxg_adj_against_long_diff is None
    assert face.npxg_source is None
    assert face.surprise_diff_hl10 != 0.0


def test_adj_blank_when_one_side_lacks_samples() -> None:
    """差特征任一侧无 adj 样本即留空；有样本侧计数如实。"""
    rows = [
        _row("d1a", 1, "A", "B", 1, 0, npxg=(2.0, 0.5)),
        _row("d1b", 1, "C", "D", 1, 0, npxg=(1.0, 1.0)),
        _row("d2b", 2, "B", "C", 1, 0, npxg=(1.0, 1.2)),  # B 的对手 C 有史 → B 得 adj
        _row("t", 3, "A", "B", 0, 0),  # A 侧 0 样本（其对手均无史）
    ]
    face = build_edge_features(rows)["t"]
    assert face.npxg_adj_for_short_diff is None  # A 侧缺 → 差留空
    assert face.adj_samples_home == 0
    assert face.adj_samples_away == 1  # B 侧自身有样本（计数如实）


def test_adj_matches_direct_reference_implementation() -> None:
    """③a 对照独立参考实现（§2 公式直算）——增量递推与直算逐场一致。"""

    def _cmp(module_val: float | None, ref_val: float) -> None:
        if module_val is None:
            assert math.isnan(ref_val)  # 留空（None）↔ 参考侧缺样本（nan）
        else:
            assert module_val == pytest.approx(ref_val)

    rows = _schedule_rows()
    faces = build_edge_features(rows)
    ref = _reference_adj_faces(rows)
    for sid, face in faces.items():
        _cmp(face.npxg_adj_for_short_diff, ref[sid]["for_short"])
        _cmp(face.npxg_adj_against_short_diff, ref[sid]["against_short"])
        _cmp(face.npxg_adj_for_long_diff, ref[sid]["for_long"])
        _cmp(face.npxg_adj_against_long_diff, ref[sid]["against_long"])
        assert face.adj_samples_home == ref[sid]["n_home"]
        assert face.adj_samples_away == ref[sid]["n_away"]


def _schedule_rows() -> list[EdgeRow]:
    """确定性 4 队循环赛程（16 场跨 2 季，A 累积 ≥6 当季 adj 样本）。"""
    teams = ("A", "B", "C", "D")
    rows: list[EdgeRow] = []
    for day in range(1, 17):
        season = "2023-24" if day <= 10 else "2024-25"
        h1, a1 = teams[day % 4], teams[(day + 1) % 4]
        h2, a2 = teams[(day + 2) % 4], teams[(day + 3) % 4]
        for tag, h, a in (("x", h1, a1), ("y", h2, a2)):
            npxg_h = 1.0 + 0.11 * (day % 5)
            npxg_a = 0.7 + 0.13 * (day % 7)
            rows.append(
                _row(
                    f"d{day}{tag}",
                    day,
                    h,
                    a,
                    1,
                    0,
                    npxg=(npxg_h, npxg_a),
                    season=season,
                )
            )
    return rows


def _ref_side_of(row: EdgeRow, home_side: bool) -> tuple[str, str, float, float, bool]:
    """参考实现侧投影：(队, 对手, npxg_for, npxg_against, 主场?)。"""
    if home_side:
        return (
            row.home,
            row.away,
            float(row.npxg_home or 0.0),
            float(row.npxg_away or 0.0),
            True,
        )
    return (
        row.away,
        row.home,
        float(row.npxg_away or 0.0),
        float(row.npxg_home or 0.0),
        False,
    )


def _ref_adj_values(
    ordered: list[EdgeRow],
) -> dict[tuple[str, str], tuple[float, float] | None]:
    """参考实现：逐场逐侧 adj 值（对手/联赛状态=该场前批快照，直算）。"""
    r = _r()

    def before(day: int) -> list[EdgeRow]:
        """比赛日严格早于 day 的场（全 npxG 覆盖——龄=全部已赛场次）。"""
        return [x for x in ordered if x.kickoff_ms // DAY < day]

    adj_of: dict[tuple[str, str], tuple[float, float] | None] = {}
    for row in ordered:
        day = row.kickoff_ms // DAY
        prior = before(day)
        league_mean = (
            sum(float(x.npxg_home or 0.0) + float(x.npxg_away or 0.0) for x in prior)
            / (2 * len(prior))
            if prior
            else None
        )
        season_prior = [x for x in prior if x.season == row.season]
        sum_h = sum(float(x.npxg_home or 0.0) for x in season_prior)
        sum_a = sum(float(x.npxg_away or 0.0) for x in season_prior)
        if len(season_prior) >= 50 and sum_h > 0 and sum_a > 0:
            n_s = len(season_prior)
            v = (sum_h / n_s) / (sum_a / n_s)
        else:
            v = 1.0
        for home_side in (True, False):
            team, opp, npxg_for, npxg_against, is_home = _ref_side_of(row, home_side)
            opp_matches = [x for x in prior if opp in (x.home, x.away)]
            if league_mean is None or not opp_matches:
                adj_of[(row.sid, team)] = None
                continue
            opp_for_vals, opp_against_vals = [], []
            for x in opp_matches:
                if x.home == opp:
                    opp_for_vals.append(float(x.npxg_home or 0.0))
                    opp_against_vals.append(float(x.npxg_away or 0.0))
                else:
                    opp_for_vals.append(float(x.npxg_away or 0.0))
                    opp_against_vals.append(float(x.npxg_home or 0.0))
            w = [r ** (len(opp_for_vals) - i) for i in range(len(opp_for_vals))]
            opp_def = sum(a * b for a, b in zip(w, opp_against_vals, strict=True))
            opp_def /= sum(w)
            opp_att = sum(a * b for a, b in zip(w, opp_for_vals, strict=True))
            opp_att /= sum(w)
            v_j = v if is_home else 1.0 / v
            def_opp, att_opp = opp_def / league_mean, opp_att / league_mean
            if def_opp <= 0 or att_opp <= 0 or v_j <= 0:
                adj_of[(row.sid, team)] = None
                continue
            adj_of[(row.sid, team)] = (
                npxg_for / (def_opp * v_j),
                npxg_against / (att_opp * v_j),
            )
    return adj_of


def _ref_side_features(
    row: EdgeRow,
    team: str,
    ordered: list[EdgeRow],
    adj_of: dict[tuple[str, str], tuple[float, float] | None],
) -> dict[str, float]:
    """参考实现：一队在一场的 ③a 侧特征（短层带龄加权/长层当季平线）。"""
    r = _r()
    prior = [x for x in ordered if x.kickoff_ms // DAY < row.kickoff_ms // DAY]
    team_matches = [x for x in prior if team in (x.home, x.away)]
    # 龄=该队全部已赛场次（最老=K … 最近=1）
    age_of = {x.sid: len(team_matches) - i for i, x in enumerate(team_matches)}
    samples = [
        (adj_of[(x.sid, team)], age_of[x.sid], x.season)
        for x in team_matches
        if adj_of.get((x.sid, team)) is not None
    ]
    if not samples:
        return {}
    weight_sum = sum(r**age for _, age, _ in samples)
    season_samples = [s for s, _, season in samples if season == row.season]
    out = {
        "for": sum(r**a * s[0] for s, a, _ in samples) / weight_sum,
        "against": sum(r**a * s[1] for s, a, _ in samples) / weight_sum,
        "n": float(len(samples)),
    }
    if len(season_samples) >= SEASON_MIN_SAMPLES:
        out["long_for"] = sum(s[0] for s in season_samples) / len(season_samples)
        out["long_against"] = sum(s[1] for s in season_samples) / len(season_samples)
    else:
        out["long_for"] = 0.0
        out["long_against"] = 0.0
    return out


def _reference_adj_faces(rows: list[EdgeRow]) -> dict[str, dict[str, float]]:
    """直接式参考实现（独立于模块的递推）：逐场重算 §2③a（全 npxG 覆盖面）。"""
    ordered = sorted(rows, key=lambda x: (x.kickoff_ms, x.sid))
    adj_of = _ref_adj_values(ordered)
    out: dict[str, dict[str, float]] = {}
    for row in ordered:
        sides = {
            suffix: _ref_side_features(row, _ref_side_of(row, home)[0], ordered, adj_of)
            for suffix, home in (("home", True), ("away", False))
        }
        both = bool(sides["home"]) and bool(sides["away"])  # 空侧=缺样本（nan）
        out[row.sid] = {
            "for_short": sides["home"]["for"] - sides["away"]["for"]
            if both
            else float("nan"),
            "against_short": sides["home"]["against"] - sides["away"]["against"]
            if both
            else float("nan"),
            "for_long": sides["home"]["long_for"] - sides["away"]["long_for"]
            if both
            else float("nan"),
            "against_long": sides["home"]["long_against"]
            - sides["away"]["long_against"]
            if both
            else float("nan"),
            "n_home": sides.get("home", {}).get("n", 0.0),
            "n_away": sides.get("away", {}).get("n", 0.0),
        }
    return out


# --------------------------------------------------------------- ① 配对


def test_pair_exact_day_unique() -> None:
    """精确日唯一候选即配。"""
    fixtures = [
        UniverseFixture("s1", "英超", "2024-01-01", 2, 1),
        UniverseFixture("s2", "英超", "2024-01-01", 0, 0),
    ]
    under = [UnderstatRow("英超", "2024-01-01", 2, 1, 1.5, 0.8)]
    assert pair_understat_npxg(fixtures, under) == {"s1": (1.5, 0.8)}


def test_pair_window_plus_minus_one_day() -> None:
    """±1 日窗唯一候选兜底（跨源日期基准吸收）。"""
    fixtures = [UniverseFixture("s1", "英超", "2024-01-02", 2, 1)]
    under = [UnderstatRow("英超", "2024-01-01", 2, 1, 1.5, 0.8)]
    assert pair_understat_npxg(fixtures, under) == {"s1": (1.5, 0.8)}


def test_pair_ambiguous_dropped_not_hard_merged() -> None:
    """同联赛同日同比分多候选 → 歧义丢弃（禁自信合并）。"""
    fixtures = [
        UniverseFixture("s1", "英超", "2024-01-01", 2, 1),
        UniverseFixture("s2", "英超", "2024-01-01", 2, 1),
    ]
    under = [UnderstatRow("英超", "2024-01-01", 2, 1, 1.5, 0.8)]
    assert pair_understat_npxg(fixtures, under) == {}


def test_pair_league_mismatch_no_pair() -> None:
    """联赛键不一致（调用方映射责任）→ 不配。"""
    fixtures = [UniverseFixture("s1", "英冠", "2024-01-01", 2, 1)]
    under = [UnderstatRow("英超", "2024-01-01", 2, 1, 1.5, 0.8)]
    assert pair_understat_npxg(fixtures, under) == {}


def test_pair_fixture_used_once() -> None:
    """fixture 一对一：两条 understat 行不重复占同一 sid。"""
    fixtures = [UniverseFixture("s1", "英超", "2024-01-01", 2, 1)]
    under = [
        UnderstatRow("英超", "2024-01-01", 2, 1, 1.5, 0.8),
        UnderstatRow("英超", "2024-01-02", 2, 1, 2.5, 1.8),
    ]
    paired = pair_understat_npxg(fixtures, under)
    assert paired == {"s1": (1.5, 0.8)}  # 先到占位，第二条无候选


def test_prereg_constants_pinned() -> None:
    """预注册写死常量钉数（§2/§8.5）。"""
    assert MIN_ANCHORED_SURPRISE == 3
    assert SEASON_MIN_SAMPLES == 6
    assert SURPRISE_HALF_LIFE == 10.0
    assert math.isclose(_r(), 0.5 ** (1 / 10))
