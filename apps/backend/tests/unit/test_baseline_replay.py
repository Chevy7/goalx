"""quant-data-repair 票 01：基准冻结读到的证据版本 + 同一锚的几种重放。

复审 812 的时序：锚前收到的报价被冻结；新报价在锚前收到、锚后才发布进 Silver。
按抓取时刻回看当前 Silver 读到的是新报价（源时钟口径），决策当时真正读到的
是旧报价（实际可见口径）——两者都要能精确解释。
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from typing import Any

import duckdb
import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, quote_evidence
from goalx_backend.evaluation import baseline_freeze as bf
from goalx_backend.models import MatchCodeInput, SnapshotInput, Tier

CUTOFF = "2026-11-28T08:33:20+00:00"  # 北京 16:33:20（16:30 锚后）
KICKOFF = "2026-11-28T20:00:00+00:00"
BUSINESS_DATE = "2026-11-28"
T_CONFIRMED = "2026-11-27T11:00:00+00:00"
PINNACLE = quote_evidence.SRCT_PINNACLE_BOOK
OTHER = "srct:1x2:8"
EARLY = "2026-11-28 02:30:06+00"  # 锚前收到、锚前已发布进 Silver
LATE = "2026-11-28 08:30:28+00"  # 锚前收到、锚后才发布进 Silver
AFTER = "2026-11-28 08:40:00+00"  # 锚后才收到：任何口径都不进
LATE_READ = "2026-11-29T08:33:22+00:00"  # 读数时刻比截止晚一天（晚跑/补跑）

EARLY_ROW = (EARLY, 2.30, 3.40, 3.10)
LATE_ROW = (LATE, 1.95, 3.90, 4.40)


def _bridge(rows: list[tuple[str, float, float, float]]) -> duckdb.DuckDBPyConnection:
    """内存 Silver：sid S 的逐书 1x2 变价（两本书同价，共识=该价）。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " market VARCHAR, published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,"
        " source_order INTEGER, odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,"
        " kickoff TIMESTAMPTZ)"
    )
    for at, home, draw, away in rows:
        for book in (PINNACLE, OTHER):
            con.execute(
                "INSERT INTO odds_change_event VALUES ('S', ?, ?, ?::TIMESTAMPTZ,"
                " ?::TIMESTAMPTZ, 1, ?, ?, ?, ?::TIMESTAMPTZ)",
                [book, quote_evidence.SRCT_MARKET, at, at, home, draw, away, KICKOFF],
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
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """冻结时读到的输入落账：之后 Silver 换版，按记录重放仍得原值，源时钟重放
    得新值，原件信封逐封给出哪一封复现冻结值。"""
    fid = _seed(db)
    # 定拍准点：读数时刻就在截止后 2 秒（晚读另有一例）
    monkeypatch.setattr(bf, "utc_now_iso", lambda: "2026-11-28T08:33:22+00:00")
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
    # 证据带着读数时源T 欧赔 Silver 的构建戳（组合根供入；读不到=不伪造）
    assert evidence["silver_built_at"] is None

    # 让位后晚跑：同一份记录如实留档，但读数时刻比截止晚得多——不冒充锚时可见
    db.execute("UPDATE market_baseline_snapshots SET created_at = ?", (LATE_READ,))
    db.commit()
    late = bf.replay_eu_consensus(db, fid, CUTOFF, duck_con=con)
    assert late is not None
    assert (late["strict_replay"], late["classification"]) == (
        bf.STRICT_RECORDED_LATE,
        bf.REPLAY_RECORDED,
    )

    # 记录在而重算不上（或重算不出）=记录与冻结值对不上，不落进旧行分类
    broken = json.loads(str(_eu_row(db, fid)["evidence"]))
    broken["books"][PINNACLE][0] = 9.9
    db.execute(
        "UPDATE market_baseline_snapshots SET evidence = ?",
        (json.dumps(broken),),
    )
    broken_replay = bf.replay_eu_consensus(db, fid, CUTOFF)
    assert broken_replay is not None
    assert broken_replay["classification"] == bf.REPLAY_RECORDED_MISMATCH
    db.execute("UPDATE market_baseline_snapshots SET evidence = 'null'")
    empty = bf.replay_eu_consensus(db, fid, CUTOFF)
    assert empty is not None
    # 没有可用的记录：按记录的重算不得静默回落别的行源
    assert (empty["recorded"], empty["classification"]) == (
        None,
        bf.REPLAY_LEGACY_UNKNOWN,
    )
    con.close()


def test_capture_clock_replay_when_silver_view_moved_past_the_anchor(
    db: sqlite3.Connection,
) -> None:
    """Silver 是最新视图：再物化后观测时刻整体后移到锚后，按源时钟对锚读不出价
    ——这不是「锚后发布」，原件按收到时钟（锚前最后一封）复现冻结值。"""
    fid = _seed(db)
    con = _bridge([EARLY_ROW])
    bf.freeze_anchor_baselines(
        db,
        anchor_label="16:30",
        cutoff_at=CUTOFF,
        business_date=BUSINESS_DATE,
        duck_con=con,
        silver_built_at="2026-11-28T02:31:00+00:00",
    )
    assert json.loads(str(_eu_row(db, fid)["evidence"]))["silver_built_at"] == (
        "2026-11-28T02:31:00+00:00"
    )
    rows = quote_evidence.srct_snapshot_rows_bulk(con, ["S"], CUTOFF)["S"]
    db.execute("UPDATE market_baseline_snapshots SET evidence = NULL")  # v75 前的旧行
    db.commit()
    # 当前 Silver 只剩锚后收到的信封（观测时刻 > 锚）：源时钟读不出
    con = _bridge([(AFTER, 1.10, 9.0, 20.0)])
    audit = bf.replay_audit(
        db,
        business_date=BUSINESS_DATE,
        anchor_label="16:30",
        duck_con=con,
        envelope_rows=lambda sid, as_of: [(EARLY[:19] + "+00:00", rows)],
    )
    (replay,) = audit["replays"]
    assert (replay["source_clock"], replay["source_clock_readable"]) == (None, False)
    assert replay["bronze_capture_match"] is True
    assert replay["classification"] == bf.REPLAY_LEGACY_CAPTURE
    assert audit["classification"] == {bf.REPLAY_LEGACY_CAPTURE: 1}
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


def test_replay_audit_names_a_failed_corpus_read(db: sqlite3.Connection) -> None:
    """空≠无：语料读失败时报告带 degraded 具名，不把「读不出」写成「没有」。"""

    class BrokenBridge:
        def execute(self, *_args: object, **_kwargs: object) -> None:
            raise duckdb.Error("lock held by another process")

    _seed(db)
    con = _bridge([EARLY_ROW])
    bf.freeze_anchor_baselines(
        db,
        anchor_label="16:30",
        cutoff_at=CUTOFF,
        business_date=BUSINESS_DATE,
        duck_con=con,
    )
    con.close()
    audit = bf.replay_audit(
        db, business_date=BUSINESS_DATE, anchor_label="16:30", duck_con=BrokenBridge()
    )
    assert audit["total"] == 1
    assert len(audit["degraded"]) == 1
    assert "lock held" in audit["degraded"][0]
    assert audit["replays"][0]["source_clock"] is None


def test_replay_never_falls_back_to_legacy_odds_api_rows(
    db: sqlite3.Connection,
) -> None:
    """三种口径不混源：当前语料/原件里没有行就是没有值，不回落旧 Odds API 快照
    贴着语料的标签给数（冻结当时走的就是旧行源，所以有冻结行、没有证据）。"""
    fid = _seed(db)
    for sel, price in zip(("h", "d", "a"), (2.2, 3.3, 3.4), strict=True):
        fx_store.insert_odds_snapshot(
            db,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code=sel,
                source="odds_api:pinnacle",
                odds=price,
                captured_at=EARLY[:19] + "+00:00",
                observed_at=EARLY[:19] + "+00:00",
            ),
        )
    db.commit()
    bf.freeze_anchor_baselines(
        db,
        anchor_label="16:30",
        cutoff_at=CUTOFF,
        business_date=BUSINESS_DATE,
        duck_con=None,
    )
    assert _eu_row(db, fid)["evidence"] is None
    replay = bf.replay_eu_consensus(db, fid, CUTOFF)
    assert replay is not None
    assert (replay["source_clock"], replay["bronze_capture"], replay["recorded"]) == (
        None,
        None,
        None,
    )


# ---- 按日分批（quant-data-repair 票 01 第三批：全量冻结行的重放审计） ----


def _seed_day(db: sqlite3.Connection, name: str, day: str, kickoff: str) -> int:
    """另一业务日的一场（已确认链到桥里唯一的 sid ``S``）。"""
    competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        db,
        competition,
        kickoff,
        fx_store.upsert_team(db, f"主队{name}"),
        fx_store.upsert_team(db, f"客队{name}"),
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid, kind="jingcai", business_date=day, code=f"周六{name}"
        ),
    )
    mapping.link_fixture_sid(db, fid, "S", method="manual", now=T_CONFIRMED)
    db.commit()
    return fid


def _batch_report(
    classification: dict[str, int],
    *,
    isolated_by_sid: dict[str, int] | None = None,
    degraded: list[str] | None = None,
    replays: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """一批 ``replay_audit`` 报告的最小形状（汇总函数只读这几个键）。"""
    return {
        "total": sum(classification.values()),
        "degraded": degraded or [],
        "classification": classification,
        "strict_replay": {},
        "identity_state": {},
        "isolated_far": {"rows": 0, "sids_total": 0, "sids": []},
        "isolated_far_by_sid": isolated_by_sid or {},
        "replays": replays or [],
    }


def test_snapshot_days_lists_business_days_with_frozen_rows(
    db: sqlite3.Connection,
) -> None:
    """批次清单=有欧赔共识冻结行的业务日（升序）；缩域参数同 snapshot_rows。"""
    con = _bridge([EARLY_ROW])
    for sid, day, kickoff in (
        ("S2", "2026-11-29", "2026-11-29T20:00:00+00:00"),
        ("S", BUSINESS_DATE, KICKOFF),
    ):
        fid = _seed_day(db, sid, day, kickoff)
        bf.freeze_anchor_baselines(
            db,
            anchor_label="16:30",
            cutoff_at=CUTOFF if sid == "S" else "2026-11-29T08:33:20+00:00",
            business_date=day,
            duck_con=con,
        )
        assert _eu_row(db, fid) is not None
    assert bf.snapshot_days(db) == ["2026-11-28", "2026-11-29"]
    assert bf.snapshot_days(db, anchor_label="12:30") == []
    assert bf.snapshot_days(db, business_date="2026-11-29") == ["2026-11-29"]
    con.close()


def test_merge_replay_audit_sums_batches_and_tags_replays(
    db: sqlite3.Connection,
) -> None:
    """按日分批的汇总：各批计数相加、重放逐条带业务日、读失败按批具名、隔离行并集。"""
    con = _bridge([EARLY_ROW])
    fid_28 = _seed_day(db, "早", BUSINESS_DATE, KICKOFF)
    fid_29 = _seed_day(db, "晚", "2026-11-29", "2026-11-29T20:00:00+00:00")
    for fid, day, cutoff in (
        (fid_28, BUSINESS_DATE, CUTOFF),
        (fid_29, "2026-11-29", "2026-11-29T08:33:20+00:00"),
    ):
        bf.freeze_anchor_baselines(
            db, anchor_label="16:30", cutoff_at=cutoff, business_date=day, duck_con=con
        )
        assert _eu_row(db, fid) is not None
    first = bf.replay_audit(db, business_date=BUSINESS_DATE, duck_con=con)

    # 第二批语料读失败：分类按「没有值」算，原因带批次名
    class BrokenBridge:
        def execute(self, *_args: object, **_kwargs: object) -> None:
            raise duckdb.Error("lock held by another process")

    second = bf.replay_audit(db, business_date="2026-11-29", duck_con=BrokenBridge())
    second["isolated_far_by_sid"] = {"S": 1, "T": 3}  # 人为并入原件信封换算的隔离
    merged = bf.merge_replay_audit([(BUSINESS_DATE, first), ("2026-11-29", second)])
    assert merged["total"] == 2
    # 两批都按记录重算成立（第二批语料读失败不影响「按记录」这一路）
    assert merged["explained"] == 2
    assert (merged["unexplained"], merged["recorded_mismatch"]) == (0, 0)
    assert merged["classification"] == {bf.REPLAY_RECORDED: 2}
    assert merged["strict_replay"] == dict(
        Counter(first["strict_replay"]) + Counter(second["strict_replay"])
    )
    assert sum(merged["strict_replay"].values()) == 2
    assert merged["degraded"] == [
        "2026-11-29: srct eu bulk rows: lock held by another process"
    ]
    assert merged["isolated_far"] == {"rows": 4, "sids_total": 2, "sids": ["S", "T"]}
    assert [batch["business_date"] for batch in merged["batches"]] == [
        BUSINESS_DATE,
        "2026-11-29",
    ]
    assert [batch["total"] for batch in merged["batches"]] == [1, 1]
    assert merged["batches"][1]["degraded"] == [
        "srct eu bulk rows: lock held by another process"
    ]
    assert [(r["business_date"], r["fixture_id"]) for r in merged["replays"]] == [
        (BUSINESS_DATE, fid_28),
        ("2026-11-29", fid_29),
    ]
    con.close()


def test_merge_replay_audit_counts_unexplained_and_mismatch_separately() -> None:
    """可解释之外的两类分列：记录在而重算不上（重放或冻结有 bug）、现存输入解释不了。"""
    replay = {
        "fixture_id": 1,
        "sid": "S",
        "classification": bf.REPLAY_RECORDED,
        "strict_replay": bf.STRICT_RECORDED,
        "identity_state": "confirmed",
    }
    report = _batch_report(
        {
            bf.REPLAY_RECORDED: 2,
            bf.REPLAY_RECORDED_MISMATCH: 1,
            bf.REPLAY_LEGACY_UNKNOWN: 3,
        },
        replays=[replay] * 6,
    )
    merged = bf.merge_replay_audit([("2026-11-28", report)])
    assert (merged["total"], merged["explained"]) == (6, 2)
    assert (merged["recorded_mismatch"], merged["unexplained"]) == (1, 3)
    empty = bf.merge_replay_audit([])
    assert empty["total"] == 0
    assert empty["isolated_far"] == {"rows": 0, "sids_total": 0, "sids": []}
