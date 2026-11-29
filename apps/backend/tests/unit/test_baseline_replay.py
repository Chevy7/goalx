"""quant-data-repair 票 01：基准冻结读到的证据版本 + 同一锚的几种重放。

复审 812 的时序：锚前收到的报价被冻结；新报价在锚前收到、锚后才发布进 Silver。
按抓取时刻回看当前 Silver 读到的是新报价（源时钟口径），决策当时真正读到的
是旧报价（实际可见口径）——两者都要能精确解释。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import duckdb

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, quote_evidence
from goalx_backend.evaluation import baseline_freeze as bf
from goalx_backend.models import MatchCodeInput, Tier

CUTOFF = "2026-11-28T08:33:20+00:00"  # 北京 16:33:20（16:30 锚后）
KICKOFF = "2026-11-28T20:00:00+00:00"
BUSINESS_DATE = "2026-11-28"
T_CONFIRMED = "2026-11-27T11:00:00+00:00"
PINNACLE = quote_evidence.SRCT_PINNACLE_BOOK
OTHER = "srct:1x2:8"
EARLY = "2026-11-28 02:30:06+00"  # 锚前收到、锚前已发布进 Silver
LATE = "2026-11-28 08:30:28+00"  # 锚前收到、锚后才发布进 Silver
AFTER = "2026-11-28 08:40:00+00"  # 锚后才收到：任何口径都不进

EARLY_ROW = (EARLY, 2.30, 3.40, 3.10)
LATE_ROW = (LATE, 1.95, 3.90, 4.40)


def _bridge(rows: list[tuple[str, float, float, float]]) -> duckdb.DuckDBPyConnection:
    """内存 Silver：sid S 的逐书 1x2 变价（两本书同价，共识=该价）。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " market VARCHAR, published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,"
        " source_order INTEGER, odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE)"
    )
    for at, home, draw, away in rows:
        for book in (PINNACLE, OTHER):
            con.execute(
                "INSERT INTO odds_change_event VALUES ('S', ?, ?, ?::TIMESTAMPTZ,"
                " ?::TIMESTAMPTZ, 1, ?, ?, ?)",
                [book, quote_evidence.SRCT_MARKET, at, at, home, draw, away],
            )
    return con


def _seed(db: sqlite3.Connection, *, confirmed_at: str = T_CONFIRMED) -> int:
    competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        db,
        competition,
        KICKOFF,
        fx_store.upsert_team(db, "冻结主队"),
        fx_store.upsert_team(db, "冻结客队"),
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid, kind="jingcai", business_date=BUSINESS_DATE, code="周六001"
        ),
    )
    if confirmed_at is not None:
        mapping.link_fixture_sid(db, fid, "S", method="manual", now=confirmed_at)
    db.commit()
    return fid


def _eu_row(db: sqlite3.Connection, fid: int) -> sqlite3.Row:
    row = db.execute(
        "SELECT * FROM market_baseline_snapshots WHERE fixture_id = ? AND source ="
        " 'eu_consensus'",
        (fid,),
    ).fetchone()
    assert row is not None
    return row


def _frozen_home(db: sqlite3.Connection, fid: int) -> float:
    return float(json.loads(str(_eu_row(db, fid)["prices"]))["h"])


def test_late_confirmed_link_is_not_frozen_into_an_earlier_anchor(
    db: sqlite3.Connection,
) -> None:
    """复审 Spec P1：链在锚之后才确认——补跑不得把此刻的确认写进老锚。"""
    _seed(db, confirmed_at="2026-11-28T09:04:00+00:00")  # 锚后 31 分钟才确认
    con = _bridge([EARLY_ROW])
    stats = bf.freeze_anchor_baselines(
        db,
        anchor_label="16:30",
        cutoff_at=CUTOFF,
        business_date=BUSINESS_DATE,
        duck_con=con,
    )
    assert (stats.eu_frozen, stats.eu_absent) == (0, 1)
    con.close()


def test_freeze_records_what_it_read_and_replays_exactly(
    db: sqlite3.Connection,
) -> None:
    """冻结时读到的输入落账：之后 Silver 换版，按记录重放仍得原值，源时钟重放
    得新值，原件信封逐封给出哪一封复现冻结值。"""
    fid = _seed(db)
    con = _bridge([EARLY_ROW])
    bf.freeze_anchor_baselines(
        db,
        anchor_label="16:30",
        cutoff_at=CUTOFF,
        business_date=BUSINESS_DATE,
        duck_con=con,
    )
    frozen_home = _frozen_home(db, fid)
    evidence = json.loads(str(_eu_row(db, fid)["evidence"]))
    assert evidence["schema"] == bf.EVIDENCE_SCHEMA
    assert (evidence["sid"], evidence["identity_state"]) == ("S", "confirmed")
    assert evidence["identity_confirmed_at"] == T_CONFIRMED
    # 逐书证据：三价 + 源发布时刻 + 本机收到时刻（=信封指针）
    assert evidence["books"][PINNACLE][:3] == [2.30, 3.40, 3.10]
    assert evidence["books"][PINNACLE][4].startswith("2026-11-28T02:30:06")

    # 新报价：锚前收到、锚后才发布进 Silver；锚后收到的另一笔任何口径都不进
    con = _bridge([EARLY_ROW, LATE_ROW, (AFTER, 1.10, 9.0, 20.0)])
    early_rows = quote_evidence.srct_snapshot_rows_bulk(
        con, ["S"], EARLY[:19] + "+00:00"
    )["S"]
    late_rows = quote_evidence.srct_snapshot_rows_bulk(con, ["S"], CUTOFF)["S"]
    replay = bf.replay_eu_consensus(
        db,
        fid,
        CUTOFF,
        duck_con=con,
        envelope_rows=lambda sid, as_of: [
            (EARLY[:19] + "+00:00", early_rows),
            (LATE[:19] + "+00:00", late_rows),
        ],
    )
    assert replay is not None
    assert replay["recorded"] == replay["frozen"]  # 实际可见重放=冻结值
    assert replay["recorded"]["h"] == frozen_home
    assert replay["source_clock"]["h"] != frozen_home  # 源时钟读到锚后才发布的新报价
    assert replay["classification"] == bf.REPLAY_RECORDED
    assert replay["strict_replay"] == bf.STRICT_RECORDED
    assert [e["matches_frozen"] for e in replay["envelopes"]] == [True, False]
    con.close()


def test_legacy_row_without_evidence_is_explained_or_flagged_unknown(
    db: sqlite3.Connection,
) -> None:
    """旧行没有记录实际读到的输入：严格重放资格未知；原件信封能复现冻结值的
    逐条解释为「锚后发布」，解释不了的如实留未知；源时钟对得上的单列。"""
    fid = _seed(db)
    con = _bridge([EARLY_ROW])
    bf.freeze_anchor_baselines(
        db,
        anchor_label="16:30",
        cutoff_at=CUTOFF,
        business_date=BUSINESS_DATE,
        duck_con=con,
    )
    db.execute("UPDATE market_baseline_snapshots SET evidence = NULL")  # v75 前的旧形态
    db.commit()
    frozen_home = _frozen_home(db, fid)
    early_rows = quote_evidence.srct_snapshot_rows_bulk(con, ["S"], CUTOFF)["S"]

    same = bf.replay_eu_consensus(db, fid, CUTOFF, duck_con=con)
    assert same is not None
    assert (same["strict_replay"], same["classification"]) == (
        bf.STRICT_UNKNOWN,
        bf.REPLAY_LEGACY_MATCH,
    )

    con = _bridge([EARLY_ROW, LATE_ROW])
    late_rows = quote_evidence.srct_snapshot_rows_bulk(con, ["S"], CUTOFF)["S"]
    explained = bf.replay_eu_consensus(
        db,
        fid,
        CUTOFF,
        duck_con=con,
        envelope_rows=lambda sid, as_of: [
            (EARLY[:19] + "+00:00", early_rows),
            (LATE[:19] + "+00:00", late_rows),
        ],
    )
    assert explained is not None
    assert explained["source_clock"]["h"] != frozen_home
    assert explained["bronze_capture_match"] is False
    assert explained["classification"] == bf.REPLAY_LEGACY_LAG
    assert [e["fetched_at"] for e in explained["envelopes"] if e["matches_frozen"]] == [
        EARLY[:19] + "+00:00"
    ]

    unknown = bf.replay_eu_consensus(
        db,
        fid,
        CUTOFF,
        duck_con=con,
        envelope_rows=lambda sid, as_of: [(LATE[:19] + "+00:00", late_rows)],
    )
    assert unknown is not None
    assert unknown["classification"] == bf.REPLAY_LEGACY_UNKNOWN

    audit: dict[str, Any] = bf.replay_audit(
        db,
        business_date=BUSINESS_DATE,
        anchor_label="16:30",
        envelope_rows=lambda sid, as_of: [(LATE[:19] + "+00:00", late_rows)],
    )
    assert audit["total"] == 1
    assert audit["strict_replay"] == {bf.STRICT_UNKNOWN: 1}
    assert audit["classification"] == {bf.REPLAY_LEGACY_UNKNOWN: 1}
    con.close()
