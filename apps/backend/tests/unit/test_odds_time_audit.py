"""源T 欧赔时点审计（quant-data-repair 票 01/04）：远期事件、重放对照、下游暴露。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from goalx_backend.data import coverage_types as ct
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import coverage_reads as cr
from goalx_backend.data.ingest import srct, srct_odds
from goalx_backend.evaluation import baseline_freeze
from goalx_backend.evaluation import odds_time_audit as ota


@pytest.fixture
def duck_con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE odds_change_event (
            sid VARCHAR, market VARCHAR, competition VARCHAR,
            published_at TIMESTAMP, kickoff TIMESTAMP
        )
        """
    )
    return con


def test_silver_outliers_groups_far_rows_per_sid_and_market(duck_con) -> None:
    kickoff = datetime(2021, 2, 18, 2, 0)
    duck_con.executemany(
        "INSERT INTO odds_change_event VALUES (?, ?, ?, ?, ?)",
        [
            ("1878156", "1x2", "苏超", kickoff - timedelta(days=364), kickoff),
            (
                "1878156",
                "1x2",
                "苏超",
                kickoff - timedelta(days=364, minutes=1),
                kickoff,
            ),
            (
                "1878156",
                "1x2",
                "苏超",
                kickoff - timedelta(days=5),
                kickoff,
            ),  # 正常赛前价
            ("9001", "ah", "英超", kickoff - timedelta(days=400), kickoff),
            ("9002", "1x2", "英超", kickoff - timedelta(days=299), kickoff),  # 未过阈
            ("9003", "1x2", "英超", kickoff - timedelta(days=400), None),  # 无开球不计
        ],
    )
    rows = cr.silver_outliers(duck_con, min_days=300)
    assert [(r.sid, r.market, r.far_rows) for r in rows] == [
        ("1878156", "1x2", 2),
        ("9001", "ah", 1),
    ]
    assert rows[0].competition == "苏超"
    assert rows[0].first_far == kickoff - timedelta(days=364, minutes=1)


def test_silver_outliers_empty_table_is_empty(duck_con) -> None:
    assert cr.silver_outliers(duck_con) == []
    report = ota.OddsTimeAudit(
        snapshot_at="t", min_days=300, silver_version="v", silver_built_at="b"
    )
    out = report.to_dict()
    assert out["outlier_sids"] == 0
    assert out["outlier_rows"] == 0


def test_replay_outlier_redates_same_day_post_kickoff_rows(tmp_path: Path) -> None:
    """旧七列行的赛后价：重放后不再是远期行，而是带开球后时刻的事件。"""
    store = CorpusStore(tmp_path / "corpus")
    kickoff = datetime(2021, 2, 18, 2, 0)
    kickoff_ms = srct_odds.beijing_ms(kickoff)
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": srct.ODDS_DATASET,
                "sid": "1878156",
                "fetched_at": "2026-10-02T19:26:49+00:00",
                "parser_version": srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
                "raw_sha": "b" * 64,
                "payload": {
                    "game": [
                        "177|700177|TestBook|1.30|5.50|8.50|71|17|12|93|1.30|5.50|"
                        "8.50|72|17|11|94|0.93|0.97|0.84|2021,02-1,17,19,23,00|测试*|1|0"
                    ],
                    "game_detail": [
                        "700177^1.14|6.87|40.7|02-18 03:23|0.86|1.26|2.37;"
                        "1.49|4.32|6.85|02-18 02:01|1.13|0.79|0.40;"
                        "1.49|4.3|6.87|02-18 02:00|1.13|0.79|0.40;"
                        "1.46|4.1|6.6|02-18 01:45|1.11|0.75|0.38;"
                        "1.48|4.6|7.4|02-13 18:44|1.12|0.85|0.43;"
                    ],
                },
            }
        ],
    )
    store.close()
    counts = cr.replay_outlier(store, {"1878156", "nope"}, {"1878156": kickoff_ms})
    assert counts["1878156"] == ct.ReplayCounts(
        events=5,
        far_rows=0,
        post_kickoff_rows=2,
        undated_rows=0,
        legacy_rows=0,
        envelopes=1,
    )
    assert counts["nope"].envelopes == 0  # 没扫到信封的 sid 如实给 0，不报错


def test_snapshots_for_sids_reads_the_evidence_sid(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "face.db")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE market_baseline_snapshots (
            business_date TEXT, anchor_label TEXT, fixture_id INTEGER,
            cutoff_at TEXT, source TEXT, market TEXT, evidence TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO market_baseline_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "2026-11-28",
                "12:30",
                812,
                "t1",
                "eu_consensus",
                "had",
                '{"sid": "2996215"}',
            ),
            (
                "2026-11-28",
                "12:30",
                9,
                "t2",
                "eu_consensus",
                "had",
                '{"sid": "1878156"}',
            ),
            (
                "2026-11-28",
                "12:30",
                9,
                "t2",
                "jc_official",
                "had",
                '{"sid": "1878156"}',
            ),
        ],
    )
    rows = baseline_freeze.snapshots_for_sids(conn, {"1878156"})
    assert [row["fixture_id"] for row in rows] == [9]
    assert baseline_freeze.snapshots_for_sids(conn, set()) == []
    conn.close()
