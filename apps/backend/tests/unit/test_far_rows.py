"""读侧远期行隔离（quant-data-repair 票 01）：判据单一出处；赛前读口默认隔离且具名。

远期行=源发布时刻早于开球 300 天以上（旧七列行为满足「不晚于开球」被回推
一年的赛后价）。修复后的正常形态——赛后价落在开球之后——不得被误隔离。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import duckdb

from goalx_backend.data import corpus_gate, far_rows, gold, mapping, quote_evidence
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.ingest import srct_asof
from goalx_backend.evaluation import baseline_freeze as bf
from goalx_backend.models import MatchCodeInput, Tier

BEIJING = timezone(timedelta(hours=8))
#: 苏超场形态的代称数据：北京 2021-02-18 02:00 开球
KICKOFF = datetime(2021, 2, 18, 2, 0, tzinfo=BEIJING)
SID = "900001"
OTHER = "900002"
BOOK = "srct:1x2:281"
ANCHOR = quote_evidence.SRCT_PINNACLE_BOOK
#: 开球前 30 分钟的决策锚
AS_OF = (KICKOFF - timedelta(minutes=30)).isoformat()
#: 被回推一年的赛后价：开球后 1 分钟的变价写成上一年同分时刻
FAR_PUBLISHED = KICKOFF - timedelta(days=365) + timedelta(minutes=1)
NORMAL_PUBLISHED = KICKOFF - timedelta(days=1)
OBSERVED = KICKOFF - timedelta(minutes=40)

_DAY_MS = 86_400_000


# ---------------------------------------------------------------------------
# 判据与账本（纯函数）
# ---------------------------------------------------------------------------


def test_is_far_threshold_is_exclusive_and_tolerates_unknown_clock() -> None:
    kickoff = 1_600_000_000_000
    assert not far_rows.is_far(kickoff - far_rows.FAR_MS, kickoff)  # 恰 300 天不隔离
    assert far_rows.is_far(kickoff - far_rows.FAR_MS - 1, kickoff)
    assert far_rows.FAR_MS == 300 * _DAY_MS
    # 判不了（开球/发布时刻缺席）=不隔离，不凭空造缺席
    assert not far_rows.is_far(None, kickoff)
    assert not far_rows.is_far(kickoff - far_rows.FAR_MS * 3, None)


def test_far_predicate_flattens_null_to_false() -> None:
    """三值逻辑：谓词对 NULL 恒 FALSE——NOT 它才不会把孤儿场整场滤掉。"""
    con = duckdb.connect(":memory:")
    far_ms = far_rows.FAR_MS + 1
    sql = (
        f"SELECT {far_rows.far_predicate('p', 'k')}"
        f" FROM (VALUES (1, NULL), (NULL, 9), (0, {far_ms})) t(p, k)"
    )
    assert [row[0] for row in con.execute(sql).fetchall()] == [False, False, True]


def test_ledger_reports_rows_and_bounded_sids_and_zero_is_explicit() -> None:
    ledger = far_rows.IsolationLedger()
    assert ledger.report() == {"rows": 0, "sids_total": 0, "sids": []}
    ledger.note("s2", 3)
    ledger.note("s1", 1)
    ledger.note("s2", 2)
    ledger.note(None, 4)  # 无 sid 的读口（聚合面）只计行数
    ledger.note("s3", 0)  # 零隔离不产生条目
    assert ledger.rows == 10
    assert ledger.report() == {"rows": 10, "sids_total": 2, "sids": ["s1", "s2"]}
    many = far_rows.IsolationLedger()
    for i in range(far_rows.MAX_REPORT_SIDS + 5):
        many.note(f"s{i:03d}", 1)
    report = many.report()
    assert report["sids_total"] == far_rows.MAX_REPORT_SIDS + 5
    assert len(report["sids"]) == far_rows.MAX_REPORT_SIDS  # 列表有界，总数不截断


def test_isolation_ledger_collects_and_resets_outside_scope() -> None:
    assert far_rows._ledger.get() is None
    with far_rows.isolation_ledger() as ledger:
        far_rows.note_isolated(SID, 2, where="unit")
        assert ledger.rows == 2
        assert ledger.by_sid == {SID: 2}
    far_rows.note_isolated(SID, 5, where="unit")  # 账本外：不抛、不入账
    assert far_rows._ledger.get() is None
    assert ledger.rows == 2


# ---------------------------------------------------------------------------
# Silver as-of 四口
# ---------------------------------------------------------------------------


def seed_silver(
    events: list[tuple[str, str, datetime, float, float, float]],
) -> duckdb.DuckDBPyConnection:
    """内存 odds_change_event 最小投影（列型对齐 silver，时间列带时区）。

    行的 ``observed_at``（本机收到）取 ``max(默认观测时刻, published)``——赛后价
    不可能在开球前被收到。
    """
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE odds_change_event (
            sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,
            published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ, kickoff TIMESTAMPTZ,
            odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE, source_order INTEGER,
            line DOUBLE, home_water DOUBLE, away_water DOUBLE
        )
        """
    )
    for i, (sid, book, published, h, d, a) in enumerate(events):
        con.execute(
            "INSERT INTO odds_change_event VALUES"
            " (?, ?, '1x2', ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)",
            [sid, book, published, max(OBSERVED, published), KICKOFF, h, d, a, i + 1],
        )
    return con


def _books(rows: list[quote_evidence.SnapshotRow]) -> dict[str, tuple[float, ...]]:
    """伪快照行 → 逐书三向（主, 平, 客）。"""
    out: dict[str, list[float]] = {}
    for row in rows:
        out.setdefault(str(row["source"]), []).append(float(row["odds"]))
    return {book: tuple(prices) for book, prices in out.items()}


def test_asof_reader_isolates_far_row_and_names_it() -> None:
    """只剩远期行的轨迹：隔离后读不出价，且具名（数量 + sid），不无声吞掉。"""
    con = seed_silver([(SID, BOOK, FAR_PUBLISHED, 1.5, 4.0, 6.0)])
    with far_rows.isolation_ledger() as ledger:
        rows = quote_evidence.srct_snapshot_rows_asof(con, SID, AS_OF)
    assert rows == []
    assert ledger.rows == 1
    assert ledger.by_sid == {SID: 1}


def test_asof_reader_keeps_repaired_shape_and_never_isolates_post_kickoff() -> None:
    """修复后形态：赛前价在开球前一天、赛后价在开球后——锚取赛前价，零隔离。"""
    con = seed_silver(
        [
            (SID, BOOK, NORMAL_PUBLISHED, 2.0, 3.2, 3.6),
            (SID, BOOK, KICKOFF + timedelta(minutes=1), 1.2, 5.0, 9.0),
        ]
    )
    with far_rows.isolation_ledger() as ledger:
        rows = quote_evidence.srct_snapshot_rows_asof(con, SID, AS_OF)
        # 赛后回看：赛后价落在 2021（开球之后），照常可读，不算远期
        after = quote_evidence.srct_snapshot_rows_asof(
            con, SID, (KICKOFF + timedelta(hours=1)).isoformat()
        )
    assert _books(rows) == {BOOK: (2.0, 3.2, 3.6)}
    assert _books(after) == {BOOK: (1.2, 5.0, 9.0)}
    assert ledger.rows == 0


def test_asof_reader_excludes_far_row_before_ranking() -> None:
    """远期行不参与「最新一笔」决胜：与赛前正常行并存时只读正常行。"""
    con = seed_silver(
        [
            (SID, BOOK, FAR_PUBLISHED, 1.5, 4.0, 6.0),
            (SID, BOOK, NORMAL_PUBLISHED, 2.0, 3.2, 3.6),
        ]
    )
    with far_rows.isolation_ledger() as ledger:
        rows = quote_evidence.srct_snapshot_rows_asof(con, SID, AS_OF)
    assert _books(rows) == {BOOK: (2.0, 3.2, 3.6)}
    assert ledger.by_sid == {SID: 1}


def test_bulk_reader_isolates_per_sid_and_orphans_are_kept() -> None:
    con = seed_silver(
        [
            (SID, BOOK, FAR_PUBLISHED, 1.5, 4.0, 6.0),
            (OTHER, BOOK, FAR_PUBLISHED, 1.5, 4.0, 6.0),
            (OTHER, BOOK, FAR_PUBLISHED + timedelta(minutes=1), 1.6, 3.9, 5.8),
        ]
    )
    con.execute("UPDATE odds_change_event SET kickoff = NULL WHERE sid = ?", [OTHER])
    with far_rows.isolation_ledger() as ledger:
        by_sid = quote_evidence.srct_snapshot_rows_bulk(con, [SID, OTHER], AS_OF)
    # 有开球的场：远期行隔离后无价；孤儿场（无开球）判不了，照常可读
    assert SID not in by_sid
    assert _books(by_sid[OTHER]) == {BOOK: (1.6, 3.9, 5.8)}
    assert ledger.by_sid == {SID: 1}


def test_anchor_asof_and_closing_triplets_isolate_far_rows() -> None:
    """锚书 as-of（收盘锚同一函数）与多切点批查同口径。"""
    con = seed_silver([(SID, ANCHOR, FAR_PUBLISHED, 1.5, 4.0, 6.0)])
    cutoff = (KICKOFF + timedelta(minutes=5)).isoformat()
    with far_rows.isolation_ledger() as ledger:
        assert (
            quote_evidence.srct_pinnacle_asof_triplet(
                con, "甲", "乙", cutoff, as_of=cutoff, sid=SID
            )
            is None
        )
        assert quote_evidence.srct_anchor_triplets_at_cutoffs(
            con, [(SID, (KICKOFF - timedelta(hours=1), KICKOFF))]
        ) == [[None, None]]
    assert ledger.rows == 2  # 两个读口各隔离同一行，各记一笔
    assert ledger.by_sid == {SID: 2}
    con.execute(
        "INSERT INTO odds_change_event VALUES (?, ?, '1x2', ?, ?, ?, 2.0, 3.2, 3.6, 2,"
        " NULL, NULL, NULL)",
        [SID, ANCHOR, NORMAL_PUBLISHED, OBSERVED, KICKOFF],
    )
    with far_rows.isolation_ledger() as ledger:
        assert quote_evidence.srct_pinnacle_asof_triplet(
            con, "甲", "乙", cutoff, as_of=cutoff, sid=SID
        ) == (2.0, 3.2, 3.6)
        assert quote_evidence.srct_anchor_triplets_at_cutoffs(
            con, [(SID, (KICKOFF - timedelta(hours=1), KICKOFF))]
        ) == [[None, (2.0, 3.2, 3.6)]]  # 第一切点尚未收到
    assert ledger.by_sid == {SID: 2}


# ---------------------------------------------------------------------------
# 青铜重放（ingest.srct_asof）
# ---------------------------------------------------------------------------


def _bronze_rows(published: list[datetime]) -> list[dict[str, object]]:
    return [
        {
            "sid": SID,
            "bookmaker_id": BOOK,
            "published_at": int(moment.timestamp() * 1000),
            "observed_at": int(OBSERVED.timestamp() * 1000),
            "source_order": i,
            "kickoff": int(KICKOFF.timestamp() * 1000),
            "odds_home": 2.0 + i,
            "odds_draw": 3.2,
            "odds_away": 3.6,
        }
        for i, moment in enumerate(published)
    ]


def test_bronze_replay_isolates_far_rows_with_row_kickoff() -> None:
    """青铜重放与 Silver 读口同一把尺（行自带 kickoff 毫秒）。"""
    with far_rows.isolation_ledger() as ledger:
        only_far = srct_asof._books_from_event_rows(_bronze_rows([FAR_PUBLISHED]), None)
        mixed = srct_asof._books_from_event_rows(
            _bronze_rows([FAR_PUBLISHED, NORMAL_PUBLISHED]), None
        )
        # 开球缺席的信封（孤儿场）判不了：不隔离
        orphan = _bronze_rows([FAR_PUBLISHED])
        orphan[0]["kickoff"] = None
        unknown = srct_asof._books_from_event_rows(orphan, None)
    assert only_far == {}
    assert mixed[BOOK][:3] == (3.0, 3.2, 3.6)
    assert unknown[BOOK][:3] == (2.0, 3.2, 3.6)
    assert ledger.by_sid == {SID: 2}


# ---------------------------------------------------------------------------
# Gold 轨迹收盘/切片、门②锚价
# ---------------------------------------------------------------------------


def seed_gold_corpus(
    events: list[tuple[str, str, datetime, float, float, float]],
) -> duckdb.DuckDBPyConnection:
    """gold/corpus_gate 读口的两关系：fixture_universe（北京 naive 开球）+ 事件表。"""
    con = seed_silver(events)
    con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, season VARCHAR
        )
        """
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES (?, '瑞超', ?, '2020-21')",
        [SID, KICKOFF.replace(tzinfo=None)],
    )
    return con


def test_gold_trajectory_close_and_slices_isolate_far_rows() -> None:
    con = seed_gold_corpus(
        [
            (SID, gold.E1X2_ANCHOR, FAR_PUBLISHED, 1.5, 4.0, 6.0),
            (SID, BOOK, FAR_PUBLISHED, 1.5, 4.0, 6.0),
            (SID, BOOK, NORMAL_PUBLISHED, 2.0, 3.2, 3.6),
        ]
    )
    with far_rows.isolation_ledger() as ledger:
        close, coverage = gold._trajectory_close(con)
        slices = gold._anchor_slices(con)
    # 锚书只剩远期行 → 零资格书，不入收盘面；另一书读正常行
    assert set(close) == {SID}
    assert "close1x2_h" not in close[SID]
    assert close[SID]["close1x2_books"] == 1
    assert coverage == {"2020-21": {"fixtures": 1, "books": 1, "quotes": 1}}
    assert slices == {}
    assert ledger.by_sid == {SID: 3}


def test_corpus_gate_anchor_price_isolates_far_rows() -> None:
    """门②锚价与 gold 收盘同口径隔离——否则隔离后的 gold 会被门判成偏差。"""
    con = seed_gold_corpus(
        [(SID, corpus_gate.ANCHOR_BOOK, FAR_PUBLISHED, 1.5, 4.0, 6.0)]
    )
    with far_rows.isolation_ledger() as ledger:
        assert corpus_gate._anchor_last_pre_kickoff(con, [SID]) == {}
    assert ledger.by_sid == {SID: 1}
    con.execute(
        "INSERT INTO odds_change_event VALUES (?, ?, '1x2', ?, ?, ?, 2.0, 3.2, 3.6, 2,"
        " NULL, NULL, NULL)",
        [SID, corpus_gate.ANCHOR_BOOK, NORMAL_PUBLISHED, OBSERVED, KICKOFF],
    )
    with far_rows.isolation_ledger() as ledger:
        assert corpus_gate._anchor_last_pre_kickoff(con, [SID]) == {
            SID: (2.0, 3.2, 3.6)
        }
    assert ledger.by_sid == {SID: 1}


# ---------------------------------------------------------------------------
# 报告面具名：基准冻结证据与重放审计
# ---------------------------------------------------------------------------

_CUTOFF = (KICKOFF - timedelta(minutes=30)).isoformat()


def _seed_fixture(db: sqlite3.Connection) -> int:
    competition = fx_store.upsert_competition(db, "瑞超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        db,
        competition,
        KICKOFF.astimezone(UTC).isoformat(),
        fx_store.upsert_team(db, "主队代称"),
        fx_store.upsert_team(db, "客队代称"),
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid, kind="jingcai", business_date="2021-02-17", code="周二001"
        ),
    )
    mapping.link_fixture_sid(
        db, fid, SID, method="manual", now="2021-02-16T00:00:00+00:00"
    )
    db.commit()
    return fid


def test_freeze_evidence_and_replay_audit_name_isolated_far(
    db: sqlite3.Connection,
) -> None:
    """冻结时读到的证据记下隔离行数；重放审计汇总与逐条都具名，零隔离给显式的 0。"""
    fid = _seed_fixture(db)
    con = seed_silver(
        [
            (SID, ANCHOR, FAR_PUBLISHED, 1.5, 4.0, 6.0),  # 锚书只剩远期行
            (SID, BOOK, NORMAL_PUBLISHED, 2.0, 3.2, 3.6),  # 另一书正常
        ]
    )
    with far_rows.isolation_ledger() as outer:
        stats = bf.freeze_anchor_baselines(
            db,
            anchor_label="16:30",
            cutoff_at=_CUTOFF,
            business_date="2021-02-17",
            duck_con=con,
        )
        # 冻结读数的隔离逐笔上报外层账本（嵌套合计）
        assert outer.by_sid == {SID: 1}
    assert (stats.eu_frozen, stats.eu_absent, stats.isolated_far) == (1, 0, 1)
    evidence = json.loads(
        str(
            db.execute(
                "SELECT evidence FROM market_baseline_snapshots WHERE fixture_id = ?",
                (fid,),
            ).fetchone()[0]
        )
    )
    assert set(evidence["books"]) == {BOOK}  # books=隔离后的行
    assert evidence["isolated_far"] == 1

    report = bf.replay_audit(db, duck_con=con)
    assert report["total"] == 1
    assert report["isolated_far"] == {"rows": 1, "sids_total": 1, "sids": [SID]}
    assert report["replays"][0]["isolated_far"] == 1

    # 健康输入：显式的 0，证据里不出现隔离键（健康行的证据字节不变）
    con2 = seed_silver([(SID, BOOK, NORMAL_PUBLISHED, 2.0, 3.2, 3.6)])
    healthy = bf.replay_audit(db, duck_con=con2)
    assert healthy["isolated_far"] == {"rows": 0, "sids_total": 0, "sids": []}
    assert healthy["replays"][0]["isolated_far"] == 0
