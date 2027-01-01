"""身份桥 v1 测试（feature-mining 票 08）：源T pid×中文名锚 → 快照 player_id。

黄金三分支（票面）：同名不同人 / 同人异名 / DOB 冲突。全部纯函数、
fixture 驱动；确定性键 =（league→comp × 日期±1 × 定向比分）唯一场 →
（club × 号码 × DOB 核验）唯一人；歧义一律进人工队列，不冒充覆盖。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from goalx_backend.data import tm_player_identity as bridge


def _card(name: str, dob: str) -> str:
    return f"姓名：{name} 生日：{dob} 身高：180(CM) 身价：1000(万欧元) 国籍：英格兰"


class TestParseProfileCards:
    """events 清洗串 → 球员档案卡（姓名/生日/身高/身价/国籍 五联组）。"""

    def test_extracts_five_field_runs(self) -> None:
        events = [
            "9' 埃利奥特 ( 助攻:C.布拉德利 )",
            _card("巴特·韦布鲁根", "2002-08-18"),
            _card("亚当·韦斯达", "1995-01-04"),
        ]
        cards = bridge.parse_profile_cards(events)
        assert len(cards) == 2
        assert cards[0].name_cn == "巴特·韦布鲁根"
        assert cards[0].dob == "2002-08-18"
        assert cards[0].height_cm == 180
        assert cards[0].value_wan_eur == 1000

    def test_partial_run_is_skipped(self) -> None:
        events = ["姓名：某人", "生日：1990-01-01", "无关行"]  # 缺身高/身价/国籍
        assert bridge.parse_profile_cards(events) == ()


class TestPidDobs:
    """卡全名 ↔ lineup 短名 尾段唯一关联 → pid DOB；跨场冲突 → 未知。"""

    def test_tail_unique_association_and_accumulation(self) -> None:
        fixture = bridge.AnchorFixture(
            sid="1",
            league_cn="英超",
            day="2025-05-20",
            home_goals=3,
            away_goals=2,
            home=bridge.AnchorSide(
                club_cn="布莱顿",
                players=(
                    bridge.AnchorPlayer(pid="202128", num="1", name_cn="B·韦布鲁根"),
                    bridge.AnchorPlayer(pid="104000", num="4", name_cn="韦斯达"),
                ),
            ),
            away=bridge.AnchorSide(
                club_cn="利物浦",
                players=(bridge.AnchorPlayer(pid="9", num="1", name_cn="阿利松"),),
            ),
            events=(
                _card("巴特·韦布鲁根", "2002-08-18"),
                _card("亚当·韦斯达", "1995-01-04"),
            ),
        )
        dobs, conflicts = bridge.resolve_pid_dobs([fixture, fixture])
        assert dobs["202128"] == "2002-08-18"
        assert dobs["104000"] == "1995-01-04"
        assert "9" not in dobs
        assert conflicts == 0

    def test_tail_collision_is_not_associated(self) -> None:
        # 同场两队各一名"席尔瓦"：尾段撞车 → 都不关联（不硬配）
        fixture = bridge.AnchorFixture(
            sid="1",
            league_cn="英超",
            day="2025-05-20",
            home_goals=1,
            away_goals=1,
            home=bridge.AnchorSide(
                club_cn="A队",
                players=(
                    bridge.AnchorPlayer(pid="1", num="3", name_cn="B·席尔瓦"),
                    bridge.AnchorPlayer(pid="2", num="5", name_cn="T·席尔瓦"),
                ),
            ),
            away=bridge.AnchorSide(club_cn="B队", players=()),
            events=(_card("贝尔纳多·席尔瓦", "1994-05-08"),),
        )
        dobs, _ = bridge.resolve_pid_dobs([fixture])
        assert "1" not in dobs
        assert "2" not in dobs

    def test_cross_fixture_dob_conflict_yields_unknown(self) -> None:
        def fixture(dob: str) -> bridge.AnchorFixture:
            return bridge.AnchorFixture(
                sid="1",
                league_cn="英超",
                day="2025-05-20",
                home_goals=1,
                away_goals=1,
                home=bridge.AnchorSide(
                    club_cn="A队",
                    players=(
                        bridge.AnchorPlayer(pid="1", num="9", name_cn="韦布鲁根"),
                    ),
                ),
                away=bridge.AnchorSide(club_cn="B队", players=()),
                events=(_card("巴特·韦布鲁根", dob),),
            )

        dobs, conflicts = bridge.resolve_pid_dobs(
            [fixture("2002-08-18"), fixture("2002-08-19")]
        )
        assert "1" not in dobs
        assert conflicts == 1


def _snap_game(
    game_id: int,
    *,
    date: str,
    comp: str = "GB1",
    home_club: int = 100,
    away_club: int = 200,
    home_goals: int = 3,
    away_goals: int = 2,
    home_players: tuple[bridge.SnapPlayer, ...] = (),
    away_players: tuple[bridge.SnapPlayer, ...] = (),
) -> bridge.SnapGame:
    return bridge.SnapGame(
        game_id=game_id,
        competition_id=comp,
        date=date,
        home_club_id=home_club,
        away_club_id=away_club,
        home_club_goals=home_goals,
        away_club_goals=away_goals,
        lineups={home_club: home_players, away_club: away_players},
    )


def _anchor_fixture(
    *,
    sid: str = "1",
    day: str = "2025-05-20",
    home_goals: int = 3,
    away_goals: int = 2,
    home: bridge.AnchorSide | None = None,
    away: bridge.AnchorSide | None = None,
) -> bridge.AnchorFixture:
    return bridge.AnchorFixture(
        sid=sid,
        league_cn="英超",
        day=day,
        home_goals=home_goals,
        away_goals=away_goals,
        home=home or bridge.AnchorSide(club_cn="布莱顿", players=()),
        away=away or bridge.AnchorSide(club_cn="利物浦", players=()),
        events=(),
    )


class TestMatchGames:
    """场匹配两遍：定向比分唯一 → club votes 补第二遍。"""

    def test_pass1_unique_scoreline_with_date_window(self) -> None:
        # 北京时间日晚场 = TM 前一日（日期窗 ±1 的存在理由）
        games = [_snap_game(1, date="2025-05-19")]
        matches = bridge.match_anchor_games([_anchor_fixture()], games)
        assert matches["1"].game_id == 1
        assert matches["1"].method == "scoreline_unique"

    def test_pass1_ambiguous_then_pass2_club_votes(self) -> None:
        # 同日同联赛同比分两场（不同俱乐部对）→ pass1 歧义；
        # 另一日的唯一比分场建立 club votes 后，pass2 唯一落定
        f_unique = _anchor_fixture(
            sid="u",
            day="2025-04-01",
            home=bridge.AnchorSide(
                club_cn="布莱顿",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i), num=str(i), name_cn=f"布{i}")
                    for i in range(1, 12)
                ),
            ),
            away=bridge.AnchorSide(
                club_cn="利物浦",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 20), num=str(i), name_cn=f"利{i}")
                    for i in range(1, 12)
                ),
            ),
        )
        f_amb = _anchor_fixture(
            sid="a",
            home_goals=1,
            away_goals=1,
            home=bridge.AnchorSide(
                club_cn="布莱顿",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 40), num=str(i), name_cn=f"布{i}")
                    for i in range(1, 12)
                ),
            ),
            away=bridge.AnchorSide(
                club_cn="利物浦",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 60), num=str(i), name_cn=f"利{i}")
                    for i in range(1, 12)
                ),
            ),
        )
        games = [
            _snap_game(
                1, date="2025-04-01", home_club=100, away_club=200
            ),  # 布莱顿×利物浦 3:2 唯一
            _snap_game(
                2,
                date="2025-05-20",
                home_goals=1,
                away_goals=1,
                home_club=100,
                away_club=200,
            ),
            _snap_game(
                3,
                date="2025-05-20",
                home_goals=1,
                away_goals=1,
                home_club=300,
                away_club=400,
            ),  # 同比分干扰场
        ]
        matches = bridge.match_anchor_games([f_unique, f_amb], games)
        assert matches["u"].method == "scoreline_unique"
        assert matches["a"].game_id == 2
        assert matches["a"].method == "club_votes"

    def test_no_candidate_is_unmatched(self) -> None:
        matches = bridge.match_anchor_games(
            [_anchor_fixture()], [_snap_game(1, date="2024-01-01")]
        )
        assert "1" not in matches


class TestMatchSideGolden:
    """号码×DOB 配对：黄金三分支。"""

    def _side_result(
        self,
        anchor_players: tuple[bridge.AnchorPlayer, ...],
        snap_players: tuple[bridge.SnapPlayer, ...],
        pid_dobs: dict[str, str] | None = None,
    ) -> bridge.SideResult:
        return bridge.match_side(
            bridge.AnchorSide(club_cn="C", players=anchor_players),
            snap_players,
            pid_dobs or {},
        )

    def test_same_name_different_persons_not_merged(self) -> None:
        # 同名不同人：同姓（甚至同名）两人在同队同场——号码与 DOB 区分身份，
        # 两对链接各自成立，绝不合并为一人
        result = self._side_result(
            (
                bridge.AnchorPlayer(pid="1", num="8", name_cn="席尔瓦"),
                bridge.AnchorPlayer(pid="2", num="17", name_cn="席尔瓦"),
            ),
            (
                bridge.SnapPlayer(
                    player_id=501, number=8, name="Thiago Silva", dob="1984-09-22"
                ),
                bridge.SnapPlayer(
                    player_id=502, number=17, name="Danilo Silva", dob="1991-07-06"
                ),
            ),
            {"1": "1984-09-22", "2": "1991-07-06"},
        )
        auto = {t[0]: t[1] for t in result.auto_links}
        assert auto["1"] == 501
        assert auto["2"] == 502

    def test_same_person_different_names_still_links(self) -> None:
        # 同人异名：中文名与拉丁名无关——号码+DOB 定
        result = self._side_result(
            (bridge.AnchorPlayer(pid="202128", num="1", name_cn="B·韦布鲁根"),),
            (
                bridge.SnapPlayer(
                    player_id=443715, number=1, name="Bart Verbruggen", dob="2002-08-18"
                ),
            ),
            {"202128": "2002-08-18"},
        )
        assert result.auto_links[0] == ("202128", 443715, True)  # F3：真比对过
        assert result.dob_conflicts == ()

    def test_dob_conflict_goes_to_queue_not_auto(self) -> None:
        # DOB 冲突：号码配上了但两侧生日矛盾 → 人工队列，不自动链接
        result = self._side_result(
            (bridge.AnchorPlayer(pid="1", num="9", name_cn="韦布鲁根"),),
            (
                bridge.SnapPlayer(
                    player_id=999, number=9, name="Bart Verbruggen", dob="2003-01-01"
                ),
            ),
            {"1": "2002-08-18"},
        )
        assert result.auto_links == ()
        assert len(result.dob_conflicts) == 1
        assert result.dob_conflicts[0].pid == "1"

    def test_snap_dob_absent_links_but_unverified(self) -> None:
        # F3：快照侧 DOB 缺席 → 号码唯一仍自动链接，但 dob_compared=False
        # （dob_verified 不得虚报"验证过"）
        result = self._side_result(
            (bridge.AnchorPlayer(pid="202128", num="1", name_cn="B·韦布鲁根"),),
            (bridge.SnapPlayer(player_id=443715, number=1, name="Bart", dob=None),),
            {"202128": "2002-08-18"},
        )
        assert result.auto_links[0] == ("202128", 443715, False)
        assert result.dob_conflicts == ()  # DOB 缺席不是冲突

    def test_duplicate_number_is_ambiguous_not_auto(self) -> None:
        # 同侧重复号码（源T 数据脏）→ 号码键失效 → 队列
        result = self._side_result(
            (
                bridge.AnchorPlayer(pid="1", num="7", name_cn="甲"),
                bridge.AnchorPlayer(pid="2", num="7", name_cn="乙"),
            ),
            (bridge.SnapPlayer(player_id=1, number=7, name="Player Seven", dob=None),),
            {},
        )
        assert result.auto_links == ()
        assert {q.pid for q in result.ambiguous} == {"1", "2"}


def _fixture_pair() -> list[bridge.AnchorFixture]:
    """跨场一致性样例：s1 布莱顿 3:2 利物浦；s2 布莱顿 1:0 曼城。"""
    home = bridge.AnchorSide(
        club_cn="布莱顿",
        players=(
            bridge.AnchorPlayer(pid="202128", num="1", name_cn="B·韦布鲁根"),
            bridge.AnchorPlayer(pid="70302", num="23", name_cn="德赫亚"),
            bridge.AnchorPlayer(pid="777", num="99", name_cn="无号者"),
        ),
    )
    away = bridge.AnchorSide(
        club_cn="利物浦",
        players=tuple(
            bridge.AnchorPlayer(pid=str(i), num=str(i), name_cn=f"利{i}")
            for i in range(1, 12)
        ),
    )
    first = bridge.AnchorFixture(
        sid="s1",
        league_cn="英超",
        day="2025-05-20",
        home_goals=3,
        away_goals=2,
        home=home,
        away=away,
        events=(),
    )
    # 第二场：同 pid 202128 复现（跨场一致性）；70302 改配冲突对象
    home2 = bridge.AnchorSide(
        club_cn="布莱顿",
        players=(
            bridge.AnchorPlayer(pid="202128", num="1", name_cn="B·韦布鲁根"),
            bridge.AnchorPlayer(pid="70302", num="12", name_cn="德赫亚"),
        ),
    )
    away2 = bridge.AnchorSide(
        club_cn="曼城",
        players=tuple(
            bridge.AnchorPlayer(pid=str(i + 100), num=str(i), name_cn=f"曼{i}")
            for i in range(1, 12)
        ),
    )
    second = bridge.AnchorFixture(
        sid="s2",
        league_cn="英超",
        day="2025-04-01",
        home_goals=1,
        away_goals=0,
        home=home2,
        away=away2,
        events=(),
    )
    return [first, second]


def _snap_pair() -> list[bridge.SnapGame]:
    brighton1 = (
        bridge.SnapPlayer(
            player_id=443715, number=1, name="Bart Verbruggen", dob="2002-08-18"
        ),
        bridge.SnapPlayer(
            player_id=70302, number=23, name="David de Gea", dob="1990-11-07"
        ),
    )
    brighton2 = (
        bridge.SnapPlayer(
            player_id=443715, number=1, name="Bart Verbruggen", dob="2002-08-18"
        ),
        bridge.SnapPlayer(
            player_id=8888, number=12, name="Someone Else", dob="1999-09-09"
        ),
    )
    return [
        _snap_game(
            1,
            date="2025-05-20",
            home_players=brighton1,
            away_players=tuple(
                bridge.SnapPlayer(
                    player_id=1000 + i, number=i, name=f"Liverpool {i}", dob=None
                )
                for i in range(1, 12)
            ),
        ),
        _snap_game(
            2,
            date="2025-04-01",
            home_goals=1,
            away_goals=0,
            home_players=brighton2,
            away_players=tuple(
                bridge.SnapPlayer(
                    player_id=2000 + i, number=i, name=f"City {i}", dob=None
                )
                for i in range(1, 12)
            ),
        ),
    ]


class TestBuildBridge:
    """端到端聚合：pid 跨场一致性、player 被抢注、tier 账。"""

    def test_pid_consistency_and_conflict_queues(self) -> None:
        result = bridge.build_bridge(_fixture_pair(), _snap_pair(), {}, {})
        links = {link.pid: link for link in result.player_links}
        # 202128 两场一致 → 链接（votes=2）
        assert links["202128"].tm_player_id == 443715
        assert links["202128"].games == 2
        # 70302 两场两配 → pid_conflict 入队，不链接
        assert "70302" not in links
        reasons = {q.pid: q.reason for q in result.player_queue}
        assert reasons["70302"] == "pid_conflict"
        # 777（无快照号 99 对应）→ number_missing 队列
        assert reasons["777"] == "number_missing"

    def test_player_claimed_by_two_pids_queues_both(self) -> None:
        home = bridge.AnchorSide(
            club_cn="布莱顿",
            players=(
                bridge.AnchorPlayer(pid="1", num="1", name_cn="甲"),
                bridge.AnchorPlayer(pid="2", num="1", name_cn="乙"),
            ),
        )
        fixture = bridge.AnchorFixture(
            sid="s1",
            league_cn="英超",
            day="2025-05-20",
            home_goals=1,
            away_goals=1,
            home=home,
            away=bridge.AnchorSide(club_cn="利物浦", players=()),
            events=(),
        )
        snap = [
            _snap_game(
                1,
                date="2025-05-20",
                home_goals=1,
                away_goals=1,
                home_players=(
                    bridge.SnapPlayer(
                        player_id=443715, number=1, name="Bart", dob=None
                    ),
                ),
            )
        ]
        result = bridge.build_bridge([fixture], snap, {}, {})
        # 同号双 pid 抢同一 player：两边都不自动链接（重复号码歧义先行）
        assert result.player_links == ()
        assert {q.reason for q in result.player_queue} == {"number_ambiguous"}

    def test_tier_account_honest_counts(self) -> None:
        result = bridge.build_bridge(_fixture_pair(), _snap_pair(), {}, {})
        tier1 = result.account.tiers["tier1"]
        assert tier1.fixtures == 2
        assert tier1.fixtures_game_matched == 2
        # distinct pids = {202128,70302,777} ∪ 利物浦 11 ∪ 曼城 11 = 25
        assert tier1.distinct_pids == 25
        # 链接 = 202128 + 利物浦 11 + 曼城 11 = 23；队列 = 70302 + 777 = 2
        assert tier1.pids_linked == 23
        assert tier1.pids_queued == 2

    def test_league_without_tm_coverage_reports_zero_bridge(self) -> None:
        # 英冠不在快照（GB2 缺）→ 场匹配 0、pid 全队列，账如实出 0
        home = bridge.AnchorSide(
            club_cn="某队",
            players=tuple(
                bridge.AnchorPlayer(pid=str(i), num=str(i), name_cn=f"球{i}")
                for i in range(1, 12)
            ),
        )
        fixture = bridge.AnchorFixture(
            sid="s1",
            league_cn="英冠",
            day="2025-05-20",
            home_goals=1,
            away_goals=1,
            home=home,
            away=bridge.AnchorSide(
                club_cn="另一队",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 50), num=str(i), name_cn=f"另{i}")
                    for i in range(1, 12)
                ),
            ),
            events=(),
        )
        result = bridge.build_bridge([fixture], [], {}, {})
        tier2 = result.account.tiers["tier2"]
        assert tier2.fixtures == 1
        assert tier2.fixtures_game_matched == 0
        assert tier2.pids_linked == 0
        assert tier2.pids_queued == 22


class TestCorrectnessFixes:
    """correctness 批修判例（F2 弱段/冲突留档；F3 语义在黄金组）。"""

    def test_dob_conflict_history_survives_in_link_evidence(self) -> None:
        # F2①③：pid 场 A DOB 冲突（票被否）、场 B/C 一致 → 终态链接，
        # evidence 保留被丢弃的冲突场记录；且属弱段外的 DOB 验证链接
        def fixture(
            sid: str, day: str, snap_dob: str, game_id: int
        ) -> tuple[bridge.AnchorFixture, bridge.SnapGame]:
            home = bridge.AnchorSide(
                club_cn="布莱顿",
                players=(bridge.AnchorPlayer(pid="p1", num="1", name_cn="韦布尔"),),
            )
            away = bridge.AnchorSide(
                club_cn="利物浦",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i), num=str(i), name_cn=f"利{i}")
                    for i in range(1, 12)
                ),
            )
            f = bridge.AnchorFixture(
                sid=sid,
                league_cn="英超",
                day=day,
                home_goals=3,
                away_goals=2,
                home=home,
                away=away,
                events=(),
            )
            g = _snap_game(
                game_id,
                date=day,
                home_players=(
                    bridge.SnapPlayer(
                        player_id=777, number=1, name="B V", dob=snap_dob
                    ),
                ),
                away_players=tuple(
                    bridge.SnapPlayer(
                        player_id=1000 + i, number=i, name=f"L {i}", dob=None
                    )
                    for i in range(1, 12)
                ),
            )
            return f, g

        fa, ga = fixture("s1", "2025-05-20", "1999-09-09", game_id=1)  # 冲突场
        fb, gb = fixture("s2", "2025-04-20", "2002-08-18", game_id=2)  # 一致场×2
        fc, gc = fixture("s3", "2025-03-20", "2002-08-18", game_id=3)
        result = bridge.build_bridge([fa, fb, fc], [ga, gb, gc], {"p1": "2002-08-18"})
        link = {link.pid: link for link in result.player_links}["p1"]
        assert link.games == 2
        assert link.dob_verified is True  # F3：真比对过（B/C）
        evidence = json.loads(link.evidence)
        assert evidence["dob_conflicts"][0]["tm_dob"] == "1999-09-09"

    def test_weak_segment_accounted(self) -> None:
        # F2②：games==1 且未 DOB 验证 → links_weak 计数（弱段出账）
        home = bridge.AnchorSide(
            club_cn="布莱顿",
            players=(bridge.AnchorPlayer(pid="p1", num="1", name_cn="甲"),),
        )
        fixture = bridge.AnchorFixture(
            sid="s1",
            league_cn="英超",
            day="2025-05-20",
            home_goals=3,
            away_goals=2,
            home=home,
            away=bridge.AnchorSide(club_cn="利物浦", players=()),
            events=(),
        )
        snap = [
            _snap_game(
                1,
                date="2025-05-20",
                home_players=(
                    bridge.SnapPlayer(player_id=1, number=1, name="A", dob=None),
                ),
            )
        ]
        result = bridge.build_bridge([fixture], snap, {}, {})
        assert result.account.tiers["tier1"].links_weak == 1
        assert result.account.tiers["tier1"].pids_linked == 1

    def test_first_league_cn_persisted_on_link(self) -> None:
        # F8：链接带首见联赛（tier 归属落库）
        home = bridge.AnchorSide(
            club_cn="布莱顿",
            players=(bridge.AnchorPlayer(pid="p1", num="1", name_cn="甲"),),
        )
        fixture = bridge.AnchorFixture(
            sid="s1",
            league_cn="英超",
            day="2025-05-20",
            home_goals=3,
            away_goals=2,
            home=home,
            away=bridge.AnchorSide(club_cn="利物浦", players=()),
            events=(),
        )
        snap = [
            _snap_game(
                1,
                date="2025-05-20",
                home_players=(
                    bridge.SnapPlayer(player_id=1, number=1, name="A", dob=None),
                ),
            )
        ]
        result = bridge.build_bridge([fixture], snap, {}, {})
        assert result.player_links[0].first_league_cn == "英超"

    def test_manual_seed_conflicting_auto_vote_fails_closed(self) -> None:
        # F7：种子票与自动票冲突 → _unanimous 否决（fail-closed），
        # 权重不参与判定——歧义场不因种子冒进落定
        f_unique = _anchor_fixture(
            sid="x",
            day="2025-04-01",
            home=bridge.AnchorSide(
                club_cn="A队",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i), num=str(i), name_cn=f"a{i}")
                    for i in range(1, 12)
                ),
            ),
            away=bridge.AnchorSide(
                club_cn="B队",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 20), num=str(i), name_cn=f"b{i}")
                    for i in range(1, 12)
                ),
            ),
        )
        f_amb = _anchor_fixture(
            sid="y",
            home_goals=1,
            away_goals=1,
            home=bridge.AnchorSide(
                club_cn="A队",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 40), num=str(i), name_cn=f"a{i}")
                    for i in range(1, 12)
                ),
            ),
            away=bridge.AnchorSide(
                club_cn="C队",
                players=tuple(
                    bridge.AnchorPlayer(pid=str(i + 60), num=str(i), name_cn=f"c{i}")
                    for i in range(1, 12)
                ),
            ),
        )
        games = [
            _snap_game(1, date="2025-04-01", home_club=10, away_club=20),  # x 唯一 3:2
            _snap_game(
                2,
                date="2025-05-20",
                home_goals=1,
                away_goals=1,
                home_club=10,
                away_club=30,
            ),
            _snap_game(
                3,
                date="2025-05-20",
                home_goals=1,
                away_goals=1,
                home_club=99,
                away_club=30,
            ),
        ]
        # 自动票 A队→10（来自 x）；种子 A队→99 → 分裂 → y 的 pass2 被否决
        matches = bridge.match_anchor_games(
            [f_unique, f_amb], games, manual_club_links={("英超", "A队"): 99}
        )
        assert matches["x"].method == "scoreline_unique"
        assert "y" not in matches


class TestPersistBridge:
    """落库：链接/队列/账三表 + runs append-only（研究库 v3）。"""

    def test_persist_writes_tables(self, tmp_path: Path) -> None:
        from apps.backend.tests.conftest import seed_retired_archive_tables

        from goalx_backend.db import connect_research

        result = bridge.build_bridge(_fixture_pair(), _snap_pair(), {}, {})
        conn = connect_research(tmp_path / "research.db")
        seed_retired_archive_tables(
            conn,
            (
                "tm_club_links",
                "tm_club_bridge_queue",
                "tm_player_links",
                "tm_player_bridge_queue",
                "tm_player_bridge_runs",
            ),
        )
        bridge.persist_bridge(conn, result, parse_version="test_v1")
        n_links = conn.execute("SELECT COUNT(*) AS n FROM tm_player_links").fetchone()
        assert n_links is not None
        assert n_links["n"] == len(result.player_links)
        n_queue = conn.execute(
            "SELECT COUNT(*) AS n FROM tm_player_bridge_queue"
        ).fetchone()
        assert n_queue is not None
        assert n_queue["n"] == len(result.player_queue)
        run = conn.execute(
            "SELECT * FROM tm_player_bridge_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert run is not None
        assert "tier1" in str(run["account"])
        # 重跑 = 链接/队列全量替换（derive 语义），runs 追加
        bridge.persist_bridge(conn, result, parse_version="test_v1")
        n_links2 = conn.execute("SELECT COUNT(*) AS n FROM tm_player_links").fetchone()
        assert n_links2 is not None
        assert n_links2["n"] == n_links["n"]
        runs = conn.execute(
            "SELECT COUNT(*) AS n FROM tm_player_bridge_runs"
        ).fetchone()
        assert runs is not None
        assert runs["n"] == 2
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM tm_player_bridge_runs")
