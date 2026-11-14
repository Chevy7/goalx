"""decade_context 十年 as-of 物化件测试（feature-mining 票 07 / ⑥战意族基建）。

四件套=逐场赛前积分榜快照（PIT）/轮次/过去密集度/未来赛程。PIT 铁律：
快照只用该场开球前已知结果（12h 赛日窗，票 29 §C 定峰同口径——与
prematch_standings 2023+ 段可比）；密集度用开球前已开赛场次（物理发生，
不含结果）；未来赛程用开球后的既排场次（赛程结构）。杯赛轮次=库内可
判定最小口径（qualifier/main + 月界 league_phase/knockout + 末场 final），
细粒度淘汰轮次序不可判定→residue 如实标注。
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

import duckdb
import pytest

from goalx_backend import db
from goalx_backend.data import decade_context as dc

# —— 研究库迁移 v3（decade 三表）：表形状 + 幂等 ——


def test_research_v3_decade_tables_idempotent(tmp_path: Path) -> None:
    conn = db.connect_research(tmp_path / "research.db")
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "decade_match_context",
            "decade_team_schedule",
            "decade_derive_state",
        } <= (tables)
        ctx_cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(decade_match_context)"
            ).fetchall()
        }
        assert {
            "sid",
            "league",
            "season",
            "kickoff",
            "stage",
            "home_team",
            "away_team",
            "cup_phase",
            "round_index",
            "rounds_in_group",
            "n_teams",
            "scope_flag",
            "home_pts_pre",
            "home_played_pre",
            "home_rank_pre",
            "home_tie_flag",
            "home_title_gap",
            "home_bottom_gap",
            "home_rank_from_bottom",
            "away_pts_pre",
            "away_rank_pre",
            "pit_max_info_kickoff",
            "rebuilt_at",
        } <= ctx_cols
        sched_cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(decade_team_schedule)"
            ).fetchall()
        }
        assert {
            "sid",
            "side",
            "team",
            "matches_prev_7d",
            "matches_prev_14d",
            "matches_prev_21d",
            "days_since_prev",
            "next_days_gap",
            "next_opponent",
            "next_opponent_elo_now",
            "next_pairing_pit_safe",
            "nextlg_days_gap",
            "nextlg_opponent",
            "nextlg_opponent_rank_now",
            "elo_now",
            "pit_max_info_kickoff",
        } <= sched_cols
        # 重开（迁移幂等）不炸
        again = db.connect_research(tmp_path / "research.db")
        again.close()
    finally:
        conn.close()


# —— 构造工具 ——


def _u(
    sid: str,
    league: str,
    season: str,
    kickoff: str,
    home: str,
    away: str,
    hg: int | None,
    ag: int | None,
    *,
    stage: str = "league",
) -> dc.UniverseMatch:
    return dc.UniverseMatch(
        sid=sid,
        league=league,
        season=season,
        kickoff=dt.datetime.fromisoformat(kickoff),
        home=home,
        away=away,
        home_goals=hg,
        away_goals=ag,
        stage=stage,
    )


def _golden_universe() -> list[dc.UniverseMatch]:
    """手算黄金例：五队小联赛三整轮 + 杯赛插场 + 次季跨界（结果可全手算）。"""
    return [
        # R1（2024-08-17）：甲 2:0 乙；丙 1:1 丁
        _u("s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0),
        _u("s2", "英超", "2024-25", "2024-08-17 17:00:00", "丙", "丁", 1, 1),
        # 杯赛插场（08-21）：甲 2:1 戊（欧冠 league_phase；只进密集度/赛程面）
        _u(
            "s5",
            "欧冠杯",
            "2024-25",
            "2024-08-21 20:00:00",
            "甲",
            "戊",
            2,
            1,
            stage="main",
        ),
        # 杯赛组结构补全（只动己/庚——不触甲乙丙丁戊的密集度/未来面）：
        # 10 月小组赛 + 5 月末场（final 判读=组内末场）
        _u(
            "s5b",
            "欧冠杯",
            "2024-25",
            "2024-10-02 20:00:00",
            "己",
            "庚",
            1,
            0,
            stage="main",
        ),
        _u(
            "s5c",
            "欧冠杯",
            "2024-25",
            "2025-05-31 20:00:00",
            "庚",
            "己",
            0,
            1,
            stage="main",
        ),
        # R2（08-24/25）：甲 1:0 丙；丁 0:3 乙
        _u("s3", "英超", "2024-25", "2024-08-24 15:00:00", "甲", "丙", 1, 0),
        _u("s4", "英超", "2024-25", "2024-08-25 15:00:00", "丁", "乙", 0, 3),
        # R3（08-31）：戊 1:0 丁；乙 0:1 甲（手算赛前态见各断言）
        _u("s6", "英超", "2024-25", "2024-08-31 10:00:00", "戊", "丁", 1, 0),
        _u("s7", "英超", "2024-25", "2024-08-31 17:00:00", "乙", "甲", 0, 1),
        # R4（09-14）：甲 2:2 乙（未来赛程锚：s7 后甲的下一场）
        _u("s8", "英超", "2024-25", "2024-09-14 15:00:00", "甲", "乙", 2, 2),
        # 次季首战（2025-08-16）：跨界日边界——上季结果不得入新赛季榜
        _u("s9", "英超", "2025-26", "2025-08-16 15:00:00", "甲", "丙", 3, 0),
    ]


# —— 纯函数：联赛积分榜快照（PIT 12h 窗）——


def test_context_standings_golden_hand_computed() -> None:
    """手算黄金例：R3 赛前榜=甲6/乙3/丙1/丁1（戊杯赛不入联赛榜），
    排名并列按（积分降序,场次升序,码点升序）——丁(4E01)<丙(4E19)。"""
    rows, _stats, _book = dc.build_match_context(_golden_universe())
    by_sid = {r["sid"]: r for r in rows}
    # R3 乙-甲（s7）赛前手算态
    s7 = by_sid["s7"]
    assert s7["home_pts_pre"] == 3  # 乙：R1 负 0 + R2 客胜 3
    assert s7["away_pts_pre"] == 6  # 甲：R1 主胜 + R2 主胜
    assert s7["home_played_pre"] == 2
    assert s7["away_played_pre"] == 2
    assert s7["home_gf_pre"] == 3  # 乙：0+3
    assert s7["home_ga_pre"] == 2
    assert s7["away_gf_pre"] == 3  # 甲：2+1
    assert s7["away_ga_pre"] == 0
    assert s7["away_rank_pre"] == 1  # 甲 6 分独占头名
    assert s7["away_tie_flag"] == 0
    # 丙/丁（不在本场）经 s6 赛前态验证：R3 早场 s6 戊-丁 的赛前=同 R2 后
    s6 = by_sid["s6"]
    assert s6["away_pts_pre"] == 1  # 丁：R1 平
    assert s6["away_rank_pre"] == 3  # 丁并列 1 分，码点序先于丙 → 第 3
    assert s6["away_tie_flag"] == 1  # 与丙 (1 分, 1 场) 并列
    assert s6["home_pts_pre"] == 0  # 戊：联赛未出场（杯赛不算）
    assert s6["home_played_pre"] == 0
    assert s6["n_teams"] == 5
    # 利害（s7 赛前：leader=甲 6，bottom=戊 0——榜含未出场队）
    assert s7["home_title_gap"] == 3  # 乙 6−3
    assert s7["away_title_gap"] == 0  # 甲 leader
    assert s7["home_bottom_gap"] == 3  # 乙 3−0（bottom=戊 0 分）
    assert s7["away_bottom_gap"] == 6  # 甲 6−0
    assert s7["home_rank_from_bottom"] == 4  # 乙 rank2 → 5−2+1
    assert s7["home_title_race"] == 1  # gap 3 ≤ 6
    # 五队小联赛甲 rank_from_bottom=5 → ≤5 阈内（小样本阈值口径，主判读用原始列）
    assert s7["away_relegation_fight"] == 1
    # 轮次与轮数（schedule 结构聚类：R1..R4 → 1..4；杯赛轮独立成组）
    assert [
        by_sid[s]["round_index"] for s in ("s1", "s2", "s3", "s4", "s6", "s7", "s8")
    ] == [
        1,
        1,
        2,
        2,
        3,
        3,
        4,
    ]
    assert by_sid["s1"]["rounds_in_group"] == 4
    # 杯赛行：无榜、独立轮组（08-21/10-02/05-31 三轮）。08-21=8 月→月界规则
    # 判 knockout（真实语料 main 段无 8 月场次——此处钉规则边界行为本身）
    s5 = by_sid["s5"]
    assert s5["cup_phase"] == "knockout"
    assert by_sid["s5b"]["cup_phase"] == "league_phase"
    assert by_sid["s5c"]["cup_phase"] == "final"
    assert s5["home_pts_pre"] is None
    assert s5["n_teams"] is None
    assert s5["round_index"] == 1
    assert s5["rounds_in_group"] == 3
    # 跨界日：次季 s9 赛前全零（上季零泄漏）+ 轮次重启
    s9 = by_sid["s9"]
    assert s9["home_pts_pre"] == 0
    assert s9["away_pts_pre"] == 0
    assert s9["home_played_pre"] == 0
    assert s9["away_played_pre"] == 0
    assert s9["round_index"] == 1
    assert s9["rounds_in_group"] == 1


def test_context_pit_12h_window_same_day() -> None:
    """PIT 断言族核心：同日早场（7h<12h）不入晚场赛前态，但入密集度。

    构造=prematch_standings 票 29 同款可观察形态：早场戊-丁、晚场戊-甲。
    """
    universe = [
        _u("r1", "英超", "2024-25", "2024-08-17 15:00:00", "戊", "丁", 2, 0),
        _u("r2", "英超", "2024-25", "2024-08-24 15:00:00", "甲", "乙", 1, 1),
        # 同日 7h 间隔：r3b 赛前不得含 r3a（戊 3 分不进 r3b 的戊行）
        _u("r3a", "英超", "2024-25", "2024-08-31 10:00:00", "戊", "丁", 3, 0),
        _u("r3b", "英超", "2024-25", "2024-08-31 17:00:00", "戊", "甲", 0, 0),
    ]
    ctx_rows, _, _book2 = dc.build_match_context(universe)
    sched_rows, _ = dc.build_team_schedule(universe, {})
    by_sid = {r["sid"]: r for r in ctx_rows}
    r3b = by_sid["r3b"]
    assert r3b["home_pts_pre"] == 3  # 戊 r1 主胜（r3a 同日 7h 内——不入）
    assert r3b["home_played_pre"] == 1  # 只算 r1
    # 密集度=物理发生口径：r3a 计入 r3b 的 7 日窗
    sched = {(r["sid"], r["side"]): r for r in sched_rows}
    row = sched[("r3b", "home")]
    assert row["matches_prev_7d"] == 1  # r3a（含 <12h 场次）
    assert row["days_since_prev"] == pytest.approx(7 / 24, abs=1e-6)
    # PIT 审计列：r3b 的信息输入最大 kickoff = r2（08-24）< 08-31 05:00 窗界
    assert r3b["pit_max_info_kickoff"] == "2024-08-24 15:00:00"


def test_context_pit_assertion_fires_on_lookahead() -> None:
    """fail-loud：构造性防线下，审计列晚于窗界即 AssertionError（gold 先例）。"""
    bad = {
        "sid": "x",
        "kickoff": "2024-08-31 17:00:00",
        "pit_max_info_kickoff": "2024-08-31 10:00:00",  # 同日 7h > 窗界 −12h
    }
    with pytest.raises(AssertionError, match="PIT"):
        dc.pit_assert_info_rows([bad])  # type: ignore[list-item]


# —— 杯赛最小口径 ——


def test_cup_phase_minimal_semantics() -> None:
    """qualifier(7-8月)/league_phase(9-1月)/knockout(2月起)/final(末场)。"""
    universe = [
        _u(
            "q1",
            "欧冠杯",
            "2024-25",
            "2024-07-30 02:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="qualifier",
        ),
        _u(
            "q2",
            "欧冠杯",
            "2024-25",
            "2024-08-06 02:00:00",
            "丙",
            "丁",
            1,
            0,
            stage="qualifier",
        ),
        _u(
            "g1",
            "欧冠杯",
            "2024-25",
            "2024-09-17 03:00:00",
            "甲",
            "丙",
            2,
            0,
            stage="main",
        ),
        _u(
            "g2",
            "欧冠杯",
            "2024-25",
            "2024-09-18 03:00:00",
            "乙",
            "丁",
            1,
            1,
            stage="main",
        ),
        _u(
            "g3",
            "欧冠杯",
            "2024-25",
            "2024-10-01 03:00:00",
            "丙",
            "甲",
            0,
            1,
            stage="main",
        ),
        _u(
            "k1",
            "欧冠杯",
            "2024-25",
            "2025-02-11 04:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="main",
        ),
        _u(
            "k2",
            "欧冠杯",
            "2024-25",
            "2025-02-18 04:00:00",
            "乙",
            "甲",
            1,
            1,
            stage="main",
        ),
        _u(
            "f1",
            "欧冠杯",
            "2024-25",
            "2025-05-31 03:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="main",
        ),
    ]
    rows, stats, _book3 = dc.build_match_context(universe)
    by_sid = {r["sid"]: r for r in rows}
    assert by_sid["q1"]["cup_phase"] == "qualifier"
    assert by_sid["q2"]["cup_phase"] == "qualifier"
    assert [by_sid[s]["cup_phase"] for s in ("g1", "g2", "g3")] == [
        "league_phase",
        "league_phase",
        "league_phase",
    ]
    assert by_sid["k1"]["cup_phase"] == "knockout"
    assert by_sid["k2"]["cup_phase"] == "knockout"
    assert by_sid["f1"]["cup_phase"] == "final"
    # 轮组：qualifier 两场隔 7 天 → 两轮；main：9月两日一轮+10月一轮+2月两腿+决赛
    assert by_sid["q1"]["round_index"] == 1
    assert by_sid["q2"]["round_index"] == 2
    assert by_sid["q1"]["rounds_in_group"] == 2
    assert [by_sid[s]["round_index"] for s in ("g1", "g2", "g3", "k1", "k2", "f1")] == [
        1,
        1,
        2,
        3,
        4,
        5,
    ]
    assert by_sid["f1"]["rounds_in_group"] == 5
    # 杯赛无积分榜/利害（诚实 NULL）；residue 账在 stats
    assert by_sid["g1"]["home_pts_pre"] is None
    assert by_sid["g1"]["home_title_gap"] is None
    assert stats["cup_rows"] == 8
    # residue=knockout/final 行（淘汰轮次序/回合制不可判定）；qualifier/
    # league_phase 的聚类轮号可作 matchday 代理——不计 residue
    assert stats["cup_round_residue"] == 3


def test_belgian_playoff_scope_excluded() -> None:
    """比甲 4-6 月（积分减半重组的 playoff）不入榜：scope_flag+NULL，如实可见。"""
    universe = [
        _u("b1", "比甲", "2024-25", "2025-03-01 20:00:00", "甲", "乙", 1, 0),
        _u("b2", "比甲", "2024-25", "2025-04-20 20:00:00", "甲", "乙", 1, 0),
        _u("b3", "比甲", "2024-25", "2025-07-27 20:00:00", "丙", "丁", 1, 0),
        _u("b4", "比甲", "2025-26", "2025-08-09 20:00:00", "丙", "丁", 2, 1),
    ]
    rows, stats, _book3 = dc.build_match_context(universe)
    by_sid = {r["sid"]: r for r in rows}
    assert by_sid["b1"]["scope_flag"] is None
    assert by_sid["b1"]["home_pts_pre"] is not None
    assert by_sid["b2"]["scope_flag"] == "playoff_excluded"
    assert by_sid["b2"]["home_pts_pre"] is None
    assert by_sid["b2"]["away_title_gap"] is None
    # F3：次季 7 月早开球误键旧 cell（b3 距 b2 98d>45d 且 7 月）——真实格=
    # 2025-26（corpus 键不可达），榜 NULL 不冒充零表；同月紧随行同检
    assert by_sid["b3"]["scope_flag"] == "season_boundary_keying"
    assert by_sid["b3"]["home_pts_pre"] is None
    assert stats["season_boundary_keyed_rows"] == 1
    # 次季 8 月正常键新 cell（b4 全零开季）
    assert by_sid["b4"]["scope_flag"] is None
    assert by_sid["b4"]["home_pts_pre"] == 0
    assert stats["standings_scope_excluded"] == 1


def test_norway_calendar_year_rekey() -> None:
    """F1：挪超 corpus Aug→Jul 键劈裂日历年赛季——按 kickoff 年重键后
    春季场不再折入上年秋季（罗森博格 2017-04-03 pts_pre=29 形态的根因）。"""
    universe = [
        # 真实 2016 赛季秋段（corpus 键 2016-17）
        _u("n1", "挪超", "2016-17", "2016-09-18 18:00:00", "罗森博格", "甲", 2, 0),
        _u("n2", "挪超", "2016-17", "2016-10-02 18:00:00", "罗森博格", "乙", 1, 1),
        # 真实 2017 赛季春段（corpus 键仍是 2016-17——Aug→Jul 劈裂）
        _u("n3", "挪超", "2016-17", "2017-04-03 18:00:00", "罗森博格", "丙", 1, 0),
        # 真实 2017 赛季夏段（corpus 键 2017-18）
        _u("n4", "挪超", "2017-18", "2017-07-02 18:00:00", "罗森博格", "丁", 0, 2),
    ]
    rows, stats, book = dc.build_match_context(universe)
    by_sid = {r["sid"]: r for r in rows}
    # 重键：n1/n2 → "2016"，n3/n4 → "2017"（各自成完整日历年格）
    assert by_sid["n1"]["season"] == "2016"
    assert by_sid["n2"]["season"] == "2016"
    assert by_sid["n3"]["season"] == "2017"
    assert by_sid["n4"]["season"] == "2017"
    # 春季场（n3）赛前态=新格零表——上年秋季（4 分/2 场）不泄漏
    assert by_sid["n3"]["home_pts_pre"] == 0
    assert by_sid["n3"]["home_played_pre"] == 0
    assert by_sid["n3"]["round_index"] == 1
    # 夏段（n4）折入春段（3 分/1 场）
    assert by_sid["n4"]["home_pts_pre"] == 3
    assert by_sid["n4"]["home_played_pre"] == 1
    assert ("挪超", "2016") in book
    assert ("挪超", "2017") in book
    assert stats["seasons_rekeyed_rows"] == 4


def test_cup_in_progress_group_final_suspect() -> None:
    """F2：进行中赛季杯组末场（9 月）≠决赛——月护栏回落 league_phase+
    cup_final_suspect 入账；完结组（末场 5 月/6 月上旬）final 判读不变；
    6 月下旬=下季 Q1 预赛幻影行（欧冠 2015-16..2022-23 真实键形）同护栏。"""
    universe = [
        # 完结组：末场 5 月 → final 合法
        _u(
            "k0",
            "欧冠杯",
            "2023-24",
            "2023-09-19 03:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="main",
        ),
        _u(
            "k1",
            "欧冠杯",
            "2023-24",
            "2024-05-01 03:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="main",
        ),
        _u(
            "k2",
            "欧冠杯",
            "2023-24",
            "2024-06-01 03:00:00",
            "丙",
            "丁",
            1,
            0,
            stage="main",
        ),
        # 进行中组：只有 9-10 月联赛阶段场——末场 10 月非决赛
        _u(
            "p1",
            "欧冠杯",
            "2026-27",
            "2026-09-15 03:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="main",
        ),
        _u(
            "p2",
            "欧冠杯",
            "2026-27",
            "2026-10-01 03:00:00",
            "丙",
            "甲",
            1,
            0,
            stage="main",
        ),
        # 幻影组：真决赛 6/1 后跟着下季 Q1 预赛 6/28（stage=main 误键本季）
        _u(
            "h0",
            "欧冠杯",
            "2018-19",
            "2019-05-02 03:00:00",
            "甲",
            "乙",
            1,
            0,
            stage="main",
        ),
        _u(
            "h1",
            "欧冠杯",
            "2018-19",
            "2019-06-01 03:00:00",
            "丙",
            "丁",
            1,
            0,
            stage="main",
        ),
        _u(
            "h2",
            "欧冠杯",
            "2018-19",
            "2019-06-28 02:45:00",
            "圣达哥林玛",
            "艾拉斯克特",
            1,
            0,
            stage="main",
        ),
    ]
    rows, stats = dc.build_match_context(universe)[:2]
    by_sid = {r["sid"]: r for r in rows}
    assert by_sid["k2"]["cup_phase"] == "final"  # 6 月上旬末场=决赛窗内
    assert by_sid["p2"]["cup_phase"] == "league_phase"  # 护栏：不冒充 final
    assert by_sid["p1"]["cup_phase"] == "league_phase"
    # 幻影组：末场 6/28（下季 Q1 预赛）在决赛窗外——不冒充 final，真决赛
    # 6/1 行随月界规则=knockout（行级 final 语义只在末场成立）
    assert by_sid["h2"]["cup_phase"] == "knockout"
    assert by_sid["h1"]["cup_phase"] == "knockout"
    assert stats["cup_final_suspect"] == 2  # 进行中组+幻影组入账


def test_scottish_july_2021_boundary_keying() -> None:
    """F3 苏超真实键形：2021-07-31 次季揭幕误键 2020-21 cell（距 5 月末轮
    >45d）——scope_flag+榜 NULL+不入折（旧行为=折入整张旧季终榜）。"""
    universe = [
        _u("sc1", "苏超", "2020-21", "2021-02-06 15:00:00", "流浪者", "凯尔特人", 1, 0),
        _u("sc2", "苏超", "2020-21", "2021-05-15 15:00:00", "凯尔特人", "流浪者", 0, 1),
        # 次季揭幕（77d gap、7 月）——corpus Aug 界误键旧 cell
        _u("sc3", "苏超", "2020-21", "2021-07-31 15:00:00", "哈茨", "流浪者", 1, 0),
        # 同轮拆号行（8 月起 corpus 键自界新 cell——新格零表）
        _u("sc4", "苏超", "2021-22", "2021-08-01 14:00:00", "圣米伦", "罗斯郡", 0, 0),
    ]
    rows, stats, _book = dc.build_match_context(universe)
    by_sid = {r["sid"]: r for r in rows}
    assert by_sid["sc1"]["scope_flag"] is None
    assert by_sid["sc1"]["home_pts_pre"] == 0  # 旧季首行零表不受影响
    assert by_sid["sc3"]["scope_flag"] == "season_boundary_keying"
    assert by_sid["sc3"]["away_pts_pre"] is None  # 旧季终榜不冒充零表
    # sc3 被旧 cell 折叠排除——sc2（5 月末轮）赛前态不含 sc3（时序本就先于）
    # sc4 正常键入新 cell：零表开季
    assert by_sid["sc4"]["scope_flag"] is None
    assert by_sid["sc4"]["home_pts_pre"] == 0
    assert stats["season_boundary_keyed_rows"] == 1


# —— 密集度 / 未来赛程 ——


def test_schedule_density_and_future_golden() -> None:
    _ctx, _stats, book = dc.build_match_context(_golden_universe())
    rows, _ = dc.build_team_schedule(_golden_universe(), {}, book)
    sched = {(r["sid"], r["side"]): r for r in rows}
    # s7（08-31 17:00 乙-甲）主队乙的过去密集度：
    # 乙此前 = s1(08-17 客) s4(08-25 客) → 7d 窗(>08-24 17:00)只含 s4
    yi = sched[("s7", "home")]
    assert yi["matches_prev_7d"] == 1
    assert yi["matches_prev_14d"] == 1  # s4（s1 距 s7 超 14d）
    assert yi["matches_prev_21d"] == 2  # s1+s4
    assert yi["days_since_prev"] == pytest.approx(6 + 2 / 24, abs=1e-6)  # s4→s7
    # 甲（s7 客队）：s1(08-17)、杯 s5(08-21)、s3(08-24)
    jia = sched[("s7", "away")]
    assert jia["matches_prev_7d"] == 0  # s3 08-24 15:00 距 s7 7d2h——窗外
    assert jia["matches_prev_14d"] == 2  # s3+s5
    assert jia["days_since_prev"] == pytest.approx(7 + 2 / 24, abs=1e-6)
    # 未来赛程（任何赛事）：甲 s7 后下一场 = s8（09-14 英超 主场 vs 乙）
    assert jia["next_days_gap"] == pytest.approx(13 + 22 / 24, abs=1e-6)
    assert jia["next_league"] == "英超"
    assert jia["next_stage"] == "league"
    assert jia["next_cup_phase"] is None
    assert jia["next_side"] == "home"
    assert jia["next_opponent"] == "乙"
    assert jia["next_pairing_pit_safe"] == 1  # 联赛赛程预排
    assert jia["nextlg_days_gap"] == pytest.approx(13 + 22 / 24, abs=1e-6)
    assert jia["nextlg_opponent"] == "乙"
    # 乙（s7 主队）未来=s8 客场 vs 甲
    assert sched[("s7", "home")]["next_opponent"] == "甲"
    assert sched[("s7", "home")]["next_side"] == "away"
    # s8 乙行=其宇宙末场：next_*=None（诚实缺）；甲行下一场=次季 s9（跨季 336 天）
    last = sched[("s8", "away")]
    assert last["next_days_gap"] is None
    assert last["next_opponent"] is None
    assert sched[("s8", "home")]["next_days_gap"] == pytest.approx(336.0, abs=1e-6)
    # F5：nextlg 跨季（甲 s8 后的联赛场=次季 s9）——对手丙在 2025-26 格
    # as-of 态未出场（零表），码点序名次是幻影 → NULL 诚实缺
    assert sched[("s8", "home")]["nextlg_opponent"] == "丙"
    assert sched[("s8", "home")]["nextlg_opponent_rank_now"] is None
    # 赛季首战：days_since_prev=None（休赛间歇=无穷，消费方自判阈值）
    first = sched[("s1", "home")]
    assert first["days_since_prev"] is None
    assert first["matches_prev_7d"] == 0
    # 跨赛季间歇：s9（2025-08-16 甲-丙）甲的上一场=s8（2024-09-14）→ 336 天
    cross = sched[("s9", "home")]
    assert cross["days_since_prev"] == pytest.approx(336.0, abs=1e-6)
    assert cross["matches_prev_21d"] == 0
    # 未来杯赛附加：k 场 next_pairing_pit_safe=0（对阵=前序结果条件）
    cup_universe = [
        _u("lg", "英超", "2024-25", "2025-02-01 15:00:00", "甲", "乙", 1, 0),
        _u(
            "ko",
            "欧冠杯",
            "2024-25",
            "2025-02-11 03:00:00",
            "甲",
            "丙",
            1,
            0,
            stage="main",
        ),
        # 组末场（final）——衬托 ko 场的 knockout 判读
        _u(
            "cupf",
            "欧冠杯",
            "2024-25",
            "2025-05-31 20:00:00",
            "丙",
            "甲",
            1,
            1,
            stage="main",
        ),
    ]
    _c, _s, cup_book = dc.build_match_context(cup_universe)
    cup_sched, _ = dc.build_team_schedule(cup_universe, {}, cup_book)
    ko_row = {(r["sid"], r["side"]): r for r in cup_sched}[("lg", "home")]
    assert ko_row["next_league"] == "欧冠杯"
    assert ko_row["next_cup_phase"] == "knockout"
    assert ko_row["next_pairing_pit_safe"] == 0
    assert ko_row["nextlg_days_gap"] is None  # 无未来联赛场


def test_schedule_elo_asof_and_difficulty() -> None:
    """对手当期强度：elo_self 时间线（pre+delta 折后值）× 12h 窗 as-of。"""
    universe = [
        _u("e1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 1, 0),
        _u("e2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "乙", 0, 2),
        _u("e3", "英超", "2024-25", "2024-09-14 15:00:00", "乙", "丙", 1, 1),
        _u("e4", "英超", "2024-25", "2024-09-28 15:00:00", "甲", "丙", 2, 0),
    ]
    # elo_self 时间线（合成）：乙 e1 客 pre=1500、e2 客 pre=1510、e3 主 pre=1520
    elo_points = {
        "乙": [
            dc.EloPoint(
                kickoff=dt.datetime(2024, 8, 17, 15, 0),
                pre=1500.0,
                post=1515.0,
                sid="e1",
            ),
            dc.EloPoint(
                kickoff=dt.datetime(2024, 8, 24, 15, 0),
                pre=1510.0,
                post=1525.0,
                sid="e2",
            ),
            dc.EloPoint(
                kickoff=dt.datetime(2024, 9, 14, 15, 0),
                pre=1520.0,
                post=1520.0,
                sid="e3",
            ),
        ],
        "甲": [
            dc.EloPoint(
                kickoff=dt.datetime(2024, 8, 17, 15, 0),
                pre=1480.0,
                post=1490.0,
                sid="e1",
            ),
            dc.EloPoint(
                kickoff=dt.datetime(2024, 9, 28, 15, 0),
                pre=1500.0,
                post=1508.0,
                sid="e4",
            ),
        ],
    }
    _ctx_rows, _ctx_stats, book = dc.build_match_context(universe)
    rows, _ = dc.build_team_schedule(universe, elo_points, book)
    sched = {(r["sid"], r["side"]): r for r in rows}
    # e3（09-14 15:00 乙-丙）：乙 elo_now=e2 折后 1525（e3 自身不算——as-of 窗外即本体）
    row = sched[("e3", "home")]
    assert row["elo_now"] == pytest.approx(1525.0)
    # 未来（e4 09-28 甲-丙）：丙的下一场=e4，对手甲当期 Elo=e1 折后 1490
    bing = sched[("e3", "away")]
    assert bing["next_opponent"] == "甲"
    assert bing["next_opponent_elo_now"] == pytest.approx(1490.0)
    assert bing["nextlg_opponent_elo_now"] == pytest.approx(1490.0)
    # 对手当前联赛排名（e3 时点折 e1+e2：甲 3 分 1 场第 1——场次升序压乙 3 分 2 场）
    assert bing["nextlg_opponent_rank_now"] == 1
    # elo_now 的 PIT 审计列=e2 的 kickoff
    assert row["pit_max_info_kickoff"] == "2024-08-24 15:00:00"


def test_elo_points_fold_from_self() -> None:
    """
    elo_self pre+delta 折后重建：post=pre+k*(actual−expected)（同律）。
    """
    duck_con = duckdb.connect(":memory:")
    duck_con.execute(
        """
        CREATE TABLE elo_self (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, elo_home_pre DOUBLE, elo_away_pre DOUBLE, version VARCHAR)
        """
    )
    duck_con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, season VARCHAR, kickoff TIMESTAMP,
            home VARCHAR, away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,
            stage VARCHAR, day VARCHAR)
        """
    )
    duck_con.executemany(
        "INSERT INTO elo_self VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "e1",
                "英超",
                dt.datetime(2024, 8, 17, 15, 0),
                "甲",
                "乙",
                1600.0,
                1500.0,
                "v",
            ),
            (
                "e2",
                "英超",
                dt.datetime(2024, 8, 24, 15, 0),
                "乙",
                "甲",
                1520.0,
                1580.0,
                "v",
            ),
        ],
    )
    duck_con.executemany(
        "INSERT INTO fixture_universe VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "e1",
                "英超",
                "2024-25",
                dt.datetime(2024, 8, 17, 15, 0),
                "甲",
                "乙",
                2,
                0,
                "league",
                "2024-08-17",
            ),
            (
                "e2",
                "英超",
                "2024-25",
                dt.datetime(2024, 8, 24, 15, 0),
                "乙",
                "甲",
                1,
                1,
                "league",
                "2024-08-24",
            ),
        ],
    )
    elo_load = dc.load_elo_points(duck_con)
    from goalx_backend.modelling import elo as elo_mod

    delta = elo_mod.k_factor(2) * (1.0 - elo_mod.expected_score(1600.0, 1500.0))
    assert elo_load.timeline["甲"][0].post == pytest.approx(1600.0 + delta)
    assert elo_load.timeline["乙"][0].post == pytest.approx(1500.0 - delta)
    # 链一致性：甲 e2.pre(1580) ≠ e1.post(1600+delta)→mismatch（era 搬运痕）
    assert (
        elo_load.chain_mismatches == 2
    )  # 甲乙各一（e2 pre 由 era 搬运，不等于 e1 折后）
    duck_con.close()


# —— 重建闭环（研究库落表 + 幂等 + degraded） ——


def _research_conn(tmp_path: Path) -> sqlite3.Connection:
    return db.connect_research(tmp_path / "research.db")


def _seed_universe_view(
    duck_con: duckdb.DuckDBPyConnection, rows: list[dc.UniverseMatch]
) -> None:
    duck_con.execute(
        """
        CREATE OR REPLACE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, season VARCHAR, kickoff TIMESTAMP,
            home VARCHAR, away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,
            stage VARCHAR, day VARCHAR)
        """
    )
    payload = [
        (
            m.sid,
            m.league,
            m.season,
            m.kickoff,
            m.home,
            m.away,
            m.home_goals,
            m.away_goals,
            m.stage,
            m.kickoff.date().isoformat(),
        )
        for m in rows
    ]
    if payload:
        duck_con.executemany(
            "INSERT INTO fixture_universe VALUES (?,?,?,?,?,?,?,?,?,?)", payload
        )


def test_rebuild_round_trip_idempotent_degraded(tmp_path: Path) -> None:
    conn = _research_conn(tmp_path)
    duck_con = duckdb.connect(":memory:")
    _seed_universe_view(duck_con, _golden_universe())
    try:
        report = dc.rebuild_decade_context(
            conn, duck_con, now="2026-11-15T00:00:00+00:00"
        )
        assert report["universe_rows"] == 11
        assert report["context_rows"] == 11
        assert report["schedule_rows"] == 22
        assert (
            conn.execute("SELECT COUNT(*) FROM decade_match_context").fetchone()[0]
            == 11
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM decade_team_schedule").fetchone()[0]
            == 22
        )
        # 派生现态（研究库版 face_derive_state 惯例）：三行数+digest 已入
        # 持久化 stats（F8——prereg 钉 face 版本用的指纹）
        state = conn.execute(
            "SELECT stats FROM decade_derive_state WHERE face = ?", (dc.FACE_NAME,)
        ).fetchone()
        assert state is not None
        persisted = json.loads(str(state["stats"]))
        assert persisted["context_rows"] == 11
        assert persisted["schedule_rows"] == 22
        assert persisted["rows"] == 33
        assert isinstance(persisted["rows_digest"], str)
        assert len(persisted["rows_digest"]) == 64
        assert persisted["next_fixture_semantics"] == "end_state_schedule"
        # 幂等：重跑行集不变（fixed now → 字节级一致，digest 同指纹）
        before = conn.execute(
            "SELECT * FROM decade_match_context ORDER BY sid"
        ).fetchall()
        again = dc.rebuild_decade_context(
            conn, duck_con, now="2026-11-15T00:00:00+00:00"
        )
        assert again["context_rows"] == 11
        assert again["rows_digest"] == persisted["rows_digest"]
        after = conn.execute(
            "SELECT * FROM decade_match_context ORDER BY sid"
        ).fetchall()
        assert before == after
        # degraded：duck 缺席零动作不清旧面
        degraded = dc.rebuild_decade_context(conn, None)
        assert degraded["rows"] == 0
        assert "degraded" in degraded
        assert (
            conn.execute("SELECT COUNT(*) FROM decade_match_context").fetchone()[0]
            == 11
        )
    finally:
        conn.close()
        duck_con.close()


def test_rebuild_empty_corpus_no_crash(tmp_path: Path) -> None:
    conn = _research_conn(tmp_path)
    duck_con = duckdb.connect(":memory:")
    _seed_universe_view(duck_con, [])
    try:
        report = dc.rebuild_decade_context(conn, duck_con)
        assert report["universe_rows"] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM decade_match_context").fetchone()[0] == 0
        )
    finally:
        conn.close()
        duck_con.close()


# —— 与 prematch_standings 2023+ 交叉对账（偏差账） ——


def _baseline_db(tmp_path: Path) -> sqlite3.Connection:
    """主库只读面对照：v63 prematch_standings 表形状（最小重建）。"""
    conn = sqlite3.connect(tmp_path / "main.db")
    conn.row_factory = sqlite3.Row
    db.migrate(conn)
    return conn


def test_crosscheck_agreement_and_deviation_buckets(tmp_path: Path) -> None:
    conn = _research_conn(tmp_path)
    main = _baseline_db(tmp_path)
    duck_con = duckdb.connect(":memory:")
    universe = [
        _u("s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0),
        _u("s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 0, 3),
    ]
    _seed_universe_view(duck_con, universe)
    try:
        dc.rebuild_decade_context(conn, duck_con, now="t0")
        # 基线=本体重建（应全一致）
        main.executemany(
            """
            INSERT INTO prematch_standings (
                sid, league, season, kickoff, team_id, team_name,
                pts_home_pre, pts_away_pre, pts_total_pre, played_pre,
                matchday_index, rank_total_pre, tie_flag,
                snapshot_observed_at, rebuilt_at)
            VALUES (:sid, :league, :season, :kickoff, :team_id, :team_name,
                :pts_home_pre, :pts_away_pre, :pts_total_pre, :played_pre,
                :matchday_index, :rank_total_pre, :tie_flag,
                :snapshot_observed_at, :rebuilt_at)
            """,
            [
                {
                    "sid": "s1",
                    "league": "英超",
                    "season": "2024-25",
                    "kickoff": "2024-08-17 15:00:00",
                    "team_id": None,
                    "team_name": t,
                    "pts_home_pre": h,
                    "pts_away_pre": a,
                    "pts_total_pre": h + a,
                    "played_pre": p,
                    "matchday_index": 1,
                    "rank_total_pre": r,
                    "tie_flag": 1,
                    "snapshot_observed_at": None,
                    "rebuilt_at": "t0",
                }
                # 全零并列三名次序（码点丙<乙<甲）：参赛两队乙2/甲3
                for t, h, a, p, r in (("甲", 0, 0, 0, 3), ("乙", 0, 0, 0, 2))
            ]
            + [
                {
                    "sid": "s2",
                    "league": "英超",
                    "season": "2024-25",
                    "kickoff": "2024-08-24 15:00:00",
                    "team_id": None,
                    "team_name": t,
                    "pts_home_pre": h,
                    "pts_away_pre": a,
                    "pts_total_pre": h + a,
                    "played_pre": p,
                    "matchday_index": 2,
                    "rank_total_pre": r,
                    "tie_flag": f,
                    "snapshot_observed_at": None,
                    "rebuilt_at": "t0",
                }
                for t, h, a, p, r, f in (
                    ("丙", 0, 0, 0, 2, 0),  # 0 分 0 场居乙(0分1场)前、无并列
                    ("甲", 3, 0, 1, 1, 0),
                )
            ],
        )
        report = dc.crosscheck_prematch_standings(conn, main)
        assert report["n_baseline"] == 4
        assert report["n_compared"] == 4
        assert report["deviations"]["pts_total"] == 0
        assert report["deviations"]["matchday_index"] == 0
        assert report["deviations"]["rank_total"] == 0
        assert report["deviations"]["tie_flag"] == 0
        assert report["mine_only"] == 0  # 本体自造基线——无对照外行
        assert report["baseline_only"] == 0
        assert report["deviation_samples"] == []
    finally:
        conn.close()
        main.close()
        duck_con.close()


# —— CLI 接线 ——


def test_cli_decade_context_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """decade-context 命令注册 + silver→duckdb→研究库闭环（conftest 隔离路径内）。"""
    from goalx_backend import cli
    from goalx_backend.config import Settings
    from goalx_backend.data import corpus_duckdb, silver
    from goalx_backend.data.corpus_store import CorpusStore
    from goalx_backend.data.ingest import srct, srct_silver

    args = cli.build_parser().parse_args(
        ["decade-context", "--db", str(tmp_path / "research.db")]
    )
    settings = Settings(corpus_root=tmp_path / "corpus", db_path=tmp_path / "goalx.db")
    store = CorpusStore(settings.corpus_root)
    root = store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    silver.write_partition(
        root / "season=2024-25" / "competition=英超",
        [
            {
                "sid": "s1",
                "league": "英超",
                "kickoff": dt.datetime(2024, 8, 17, 15, 0),
                "home": "甲",
                "away": "乙",
                "home_goals": 2,
                "away_goals": 0,
                "stage": "league",
                "day": "2024-08-17",
            },
            {
                "sid": "s2",
                "league": "英超",
                "kickoff": dt.datetime(2024, 8, 24, 15, 0),
                "home": "丙",
                "away": "甲",
                "home_goals": 0,
                "away_goals": 3,
                "stage": "league",
                "day": "2024-08-24",
            },
        ],
        srct_silver._FIXTURE_SCHEMA,
    )
    silver.write_dataset_meta(
        root,
        {"silver_version": srct_silver.SILVER_VERSION, "built_at": "t", "rows": 2},
    )
    corpus_duckdb.build_corpus_duckdb(store)
    store.close()

    cli._cmd_decade_context(args, settings=settings)
    payload = json.loads(capsys.readouterr().out)
    assert payload["universe_rows"] == 2
    assert payload["context_rows"] == 2

    check = sqlite3.connect(tmp_path / "research.db")
    check.row_factory = sqlite3.Row
    try:
        rows = check.execute(
            "SELECT sid, home_pts_pre FROM decade_match_context ORDER BY sid"
        ).fetchall()
        assert len(rows) == 2
        assert rows[1]["home_pts_pre"] == 0  # s2 丙赛前 0 分
    finally:
        check.close()
