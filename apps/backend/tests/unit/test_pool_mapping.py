"""池映射 id 直连（pool-mapping-goals4/01）回归。

钉住的死法：官方池 kickoff 只有日期精度（北京当日 00:00），名字+±2h 时间容差
路径对晚场（开球 >02:00 北京）系统性 miss——26156 期 5/8 头部晚场全灭。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.models import MatchCodeInput

# 真实 26156 期缩影：纽卡晚场（北京 04:00 开球，id 直连才救得回）+
# 图尔库凌晨场（00:00 开球，名+窗路径本来就命中）。
_NIGHT_KICKOFF_UTC = "2026-11-02T20:00:00+00:00"  # 北京 11-03 04:00
_NIGHT_POOL_KICKOFF = "2026-11-02T16:00:00+00:00"  # 日期精度假时刻（北京零点）
_EARLY_KICKOFF_UTC = "2026-11-02T16:00:00+00:00"  # 北京 11-03 00:00（真=假）


def _seed_jc_match(
    db: sqlite3.Connection, code: str, kickoff_utc: str, home: str, away: str, sid: str
) -> int:
    comp = fx_store.upsert_competition(db, "英超")
    h = fx_store.upsert_team(db, home)
    a = fx_store.upsert_team(db, away)
    fid = fx_store.upsert_fixture(db, comp, kickoff_utc, h, a)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date="2026-11-02",
            code=code,
            source_match_id=sid,
        ),
    )
    return fid


def _seed_period(
    db: sqlite3.Connection, matches: list[pool_store.PoolMatchInput]
) -> int:
    pid = pool_store.upsert_pool_period(
        db, "ttt14", "26156", "2026-11-02T14:00:00+00:00"
    )
    pool_store.replace_pool_matches(db, pid, matches)
    return pid


def test_night_match_maps_via_source_match_id(db: sqlite3.Connection) -> None:
    """晚场（修复前 miss）经 id 直连命中。"""
    fid = _seed_jc_match(
        db, "周一006", _NIGHT_KICKOFF_UTC, "纽卡斯尔联", "埃弗顿", "2042443"
    )
    got = pool_store.match_fixture_id(
        db,
        _NIGHT_POOL_KICKOFF,
        "纽卡斯尔联",
        "埃弗顿",
        source_match_id="2042443",
    )
    assert got == fid


def test_night_match_without_id_stays_unmapped(db: sqlite3.Connection) -> None:
    """无 id 的晚场：名+窗路径仍 miss（原行为不变——修复不粉饰坏映射）。"""
    _seed_jc_match(db, "周一006", _NIGHT_KICKOFF_UTC, "纽卡斯尔联", "埃弗顿", "2042443")
    assert (
        pool_store.match_fixture_id(
            db, _NIGHT_POOL_KICKOFF, "纽卡斯尔联", "埃弗顿", source_match_id=None
        )
        is None
    )


def test_early_match_maps_by_name_window_without_id(db: sqlite3.Connection) -> None:
    """凌晨场（假时刻=真时刻）无 id 仍由名+窗命中——回落路径未退化。"""
    fid = _seed_jc_match(
        db, "周一001", _EARLY_KICKOFF_UTC, "国际图尔库", "赫尔辛基火花", "2042438"
    )
    got = pool_store.match_fixture_id(
        db, _EARLY_KICKOFF_UTC, "国际图尔库", "赫尔辛基火花", source_match_id=None
    )
    assert got == fid


def test_ambiguous_id_falls_back(db: sqlite3.Connection) -> None:
    """同 id 双 fixture=歧义不猜：回落名+窗（晚场即 None）。"""
    _seed_jc_match(db, "周一006", _NIGHT_KICKOFF_UTC, "纽卡斯尔联", "埃弗顿", "2042443")
    _seed_jc_match(db, "周一00X", _NIGHT_KICKOFF_UTC, "阿森纳", "热刺", "2042443")
    assert (
        pool_store.match_fixture_id(
            db, _NIGHT_POOL_KICKOFF, "纽卡斯尔联", "埃弗顿", source_match_id="2042443"
        )
        is None
    )


def test_id_date_guard_falls_back(db: sqlite3.Connection) -> None:
    """id 命中但开球日差 >2 天（脏 id/跨季）回落名+窗路径。"""
    _seed_jc_match(
        db, "周一006", "2026-11-20T20:00:00+00:00", "纽卡斯尔联", "埃弗顿", "2042443"
    )
    assert (
        pool_store.match_fixture_id(
            db, _NIGHT_POOL_KICKOFF, "纽卡斯尔联", "埃弗顿", source_match_id="2042443"
        )
        is None
    )


def test_period_rows_bridge_night_match(db: sqlite3.Connection) -> None:
    """端到端：期次骨架（详情/证据摘要共用）对晚场行给出 fixture_id。"""
    fid = _seed_jc_match(
        db, "周一006", _NIGHT_KICKOFF_UTC, "纽卡斯尔联", "埃弗顿", "2042443"
    )
    pid = _seed_period(
        db,
        [
            pool_store.PoolMatchInput(
                match_seq=1,
                source_match_id="2042443",
                league="英超",
                kickoff_utc=_NIGHT_POOL_KICKOFF,
                home_team="纽卡斯尔联",
                away_team="埃弗顿",
                euro_odds=(None, None, None),
            )
        ],
    )
    pairs = pool_store.match_rows_with_fixture_ids(db, pid)
    assert pairs[0][1] == fid


def _pool_row(
    seq: int,
    sid: str | None,
    home: str,
    away: str,
    odds: tuple[float | None, float | None, float | None] = (None, None, None),
) -> pool_store.PoolMatchInput:
    """一期一场：缺省是官方采集器的行形状（infohubMatchId + 三向空欧赔）。"""
    return pool_store.PoolMatchInput(
        match_seq=seq,
        source_match_id=sid,
        league="奥运男足",
        kickoff_utc=_NIGHT_POOL_KICKOFF,
        home_team=home,
        away_team=away,
        euro_odds=odds,
    )


def test_pool_match_orders_lists_each_match_once(db: sqlite3.Connection) -> None:
    """名单序读口：同一竞彩 matchId 进多期只留一对；无 id 的行不进；空库为空。"""
    assert pool_store.pool_match_orders(db) == {}
    _seed_period(db, [_pool_row(1, "1026306", "法国国奥", "新西兰国奥")])
    pid = pool_store.upsert_pool_period(
        db, "ttt14", "26157", "2026-11-03T14:00:00+00:00"
    )
    pool_store.replace_pool_matches(
        db,
        pid,
        [
            _pool_row(1, "1026306", "法国国奥", "新西兰国奥"),  # 同场再进一期
            _pool_row(2, None, "甲队", "乙队"),
        ],
    )
    assert pool_store.pool_match_orders(db) == {"1026306": [("法国国奥", "新西兰国奥")]}


def test_pool_match_orders_keeps_distinct_orders_sorted(db: sqlite3.Connection) -> None:
    """跨期名单序不一致（生产 0 例）不吞不挑：两种序都留、按主客排序，键按 matchId。"""
    pid = pool_store.upsert_pool_period(
        db, "ttt14", "26158", "2026-11-04T14:00:00+00:00"
    )
    pool_store.replace_pool_matches(
        db,
        pid,
        [
            _pool_row(1, "900002", "乙队", "甲队"),
            _pool_row(2, "900001", "丁队", "丙队"),
            _pool_row(3, "900002", "甲队", "乙队"),
        ],
    )
    assert pool_store.pool_match_orders(db) == {
        "900001": [("丁队", "丙队")],
        "900002": [("乙队", "甲队"), ("甲队", "乙队")],
    }


# 澳客期次页实测样本里的首行：场次 mid 1331808、伯恩茅–利物浦、99 家平均欧指
# （源B 时代 ingest/zucai 写进 pool_matches 的行形状——另一套 id 命名空间）
_OKOOO_MID = "1331808"
_OKOOO_ODDS = (3.05, 3.77, 2.14)


def test_pool_match_orders_skips_okooo_era_rows(db: sqlite3.Connection) -> None:
    """号段护栏：``source_match_id`` 历史上两段号共用一列——官方足彩的
    infohubMatchId（与竞彩 matchId 同源）和源B 时代澳客期次页的场次 mid。
    读口只出前者：澳客行（带欧赔）不进名单——它的 mid 是另一套命名空间，
    数字撞上竞彩 matchId 就会凭空造出名单对。"""
    _seed_period(
        db,
        [
            _pool_row(1, "2041732", "中国", "新西兰"),  # 官方行
            _pool_row(2, _OKOOO_MID, "伯恩茅", "利物浦", _OKOOO_ODDS),  # 澳客行
        ],
    )
    assert pool_store.pool_match_orders(db) == {"2041732": [("中国", "新西兰")]}


def test_pool_match_orders_guard_premise_splits_ingestors_on_euro_odds() -> None:
    """钉住号段护栏的前提——「三向欧赔全空」恰好划开两个写入方：官方解析器
    恒写空欧赔（官方无欧指）；澳客解析器带 mid 的行必带主/客欧赔（队名与
    赔率同组正则命中才成行，缺赔率的整行跳过）。任一前提破了，护栏失效。"""
    from goalx_backend.data.ingest import zucai, zucai_official

    official = zucai_official.parse_match_list(
        [
            {
                "matchNum": 1,
                "matchName": "国际赛",
                "masterTeamAllName": "中国",
                "guestTeamAllName": "新西兰",
                "infohubMatchId": 2041732,
                "startTime": "2026-09-27",
            }
        ]
    )
    assert [(m.source_match_id, m.euro_odds) for m in official] == [
        ("2041732", (None, None, None))
    ]

    fixtures = Path(__file__).resolve().parents[1] / "fixtures"
    raw = (fixtures / "zucai_issue_26131.html.txt").read_bytes()
    issue = zucai.parse_issue_page(
        zucai.FetchedPage(
            url="x", text=raw.decode("gb18030", errors="replace"), raw=raw
        ),
        "26131",
    )
    assert issue.matches
    assert all(
        m.source_match_id is not None and None not in (m.euro_odds[0], m.euro_odds[2])
        for m in issue.matches
    )
    assert _OKOOO_MID in {m.source_match_id for m in issue.matches}
    # 开赛时间、场次链接、队名齐全但缺赔率的行不成行：不存在「有 mid、无主/客
    # 欧赔」的澳客行
    no_odds = (
        '<tr id="tr1">比赛时间: 2026-09-20 19:00:00'
        + '<a href="/soccer/match/1339999/">x</a>'
        + '<span class="homenameobj homename">甲队</span>'
        + '<span class="awaynameobj awayname">乙队</span></tr>'
    )
    broken = zucai.parse_issue_page(
        zucai.FetchedPage(url="x", text=no_odds, raw=b""), "26131"
    )
    assert broken.matches == []
