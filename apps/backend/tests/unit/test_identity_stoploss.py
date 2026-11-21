"""批 0 止损测试（srct-identity-repair：排除名单 + 读口守卫 + 对账/冻结）。

反例=audit-official L91-93：官方 2042923（fixture 722，摩纳哥 vs 欧塞尔）
错绑 PropLine 683463（朗斯 vs 图卢兹），错价与两条污染别名退出消费；
解绑 + join/写入双闸阻止复发。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3

import duckdb
import pytest

from goalx_backend import migrations
from goalx_backend.data import identity_repair, quote_evidence
from goalx_backend.data.ingest import propline
from goalx_backend.modelling import team_align

MONACO = 129
AUXERRE = 402
WRONG_EVENT = "683463"
WRONG_SOURCE = "propline:pinnacle"
SPORT_KEY = "soccer_france_ligue_one"


def seed_fixture_722(db, *, event_id: str | None = WRONG_EVENT, fid: int = 722) -> None:
    """直插生产形态的 fixture 722（摩纳哥 vs 欧塞尔，含竞彩码）。"""
    db.execute(
        "INSERT OR IGNORE INTO teams (id, canonical_name, created_at)"
        " VALUES (?, '摩纳哥', '2026-09-17T00:00:00+00:00')",
        (MONACO,),
    )
    db.execute(
        "INSERT OR IGNORE INTO teams (id, canonical_name, created_at)"
        " VALUES (?, '欧塞尔', '2026-09-17T00:00:00+00:00')",
        (AUXERRE,),
    )
    db.execute(
        "INSERT OR IGNORE INTO competitions"
        " (name, tier, odds_api_sport_key, created_at)"
        " VALUES ('法甲', 'tier1', ?, '2026-09-17T00:00:00+00:00')",
        (SPORT_KEY,),
    )
    comp = db.execute("SELECT id FROM competitions WHERE name = '法甲'").fetchone()[
        "id"
    ]
    db.execute(
        """
        INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,
            away_team_id, propline_event_id, propline_sport_key)
        VALUES (?, ?, '2026-11-21T19:45:00+00:00', ?, ?, ?, ?)
        """,
        (fid, comp, MONACO, AUXERRE, event_id, SPORT_KEY),
    )
    db.execute(
        "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
        " VALUES (?, 'jingcai', '2026-11-21', '周六022')",
        (fid,),
    )
    db.commit()


def seed_polluted_aliases(db) -> None:
    """种出两条污染别名（生产 id 821/822 形态）。"""
    for team_id, name in ((MONACO, "摩纳哥"), (AUXERRE, "欧塞尔")):
        db.execute(
            "INSERT OR IGNORE INTO teams (id, canonical_name, created_at)"
            " VALUES (?, ?, '2026-09-17T00:00:00+00:00')",
            (team_id, name),
        )
    db.executemany(
        """
        INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
        VALUES (?, 'propline', ?)
        """,
        [(MONACO, "Racing Club de Lens"), (AUXERRE, "Toulouse FC")],
    )
    db.commit()


def seed_wrong_snapshots(db, observations: int = 3, *, fid: int = 722) -> None:
    """fixture 下种 N 拍三向错价（observation_id 逐拍递增）。"""
    for obs in range(1, observations + 1):
        db.execute(
            """
            INSERT INTO quote_observations (
                id, source, purpose, observed_at, parse_version, raw_sha256,
                created_at)
            VALUES (?, 'propline', 'live', ?, 't', ?, ?)
            """,
            (
                obs,
                f"2026-11-20T0{obs}:00:00+00:00",
                f"{obs:064x}",
                f"2026-11-20T0{obs}:00:00+00:00",
            ),
        )
        for sel, odds in (("h", 2.08), ("d", 3.90), ("a", 3.40)):
            db.execute(
                """
                INSERT INTO odds_snapshots (
                    fixture_id, market_code, selection_code, source, odds,
                    captured_at, created_at, observed_at, observation_id)
                VALUES (?, 'had', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fid,
                    sel,
                    WRONG_SOURCE,
                    odds,
                    f"2026-11-20T0{obs}:00:00+00:00",
                    f"2026-11-20T0{obs}:00:00+00:00",
                    f"2026-11-20T0{obs}:00:00+00:00",
                    obs,
                ),
            )
    # 批 3（v70）语义：(722, propline:pinnacle) 已解除整对阻断改行级隔离
    # ——错价行入 quote_snapshot_exclusions（镜像生产 v70 种子）
    if fid == 722:
        db.execute(
            """
            INSERT OR IGNORE INTO quote_snapshot_exclusions
                (snapshot_id, fixture_id, source, reason, evidence_ref, created_at)
            SELECT id, 722, ?, 'wrong_event_683463', 'batch-0-ledger',
                   '2026-11-21T00:00:00'
            FROM odds_snapshots WHERE fixture_id = 722 AND source = ?
            """,
            (WRONG_SOURCE, WRONG_SOURCE),
        )
    db.commit()


def wrong_event_payload() -> list[dict[str, object]]:
    """可解析的朗斯场事件（错绑源事件形状，audit L92）。"""
    return [
        {
            "id": WRONG_EVENT,
            "sport_key": SPORT_KEY,
            "commence_time": "2026-11-21T19:45:00Z",
            "home_team": "Racing Club de Lens",
            "away_team": "Toulouse FC",
            "bookmakers": [
                {
                    "key": "pinnacle",
                    "markets": [
                        {
                            "key": "h2h",
                            "outcomes": [
                                {"name": "Racing Club de Lens", "price": 221},
                                {"name": "Draw", "price": 340},
                                {"name": "Toulouse FC", "price": -103},
                            ],
                        }
                    ],
                }
            ],
        }
    ]


# ---- 迁移：种子 + 解绑 ----


def test_migration_seeds_exclusions(db) -> None:
    rows = {
        (row["kind"], row["fixture_id"], row["event_id"], row["team_id"], row["alias"])
        for row in db.execute("SELECT * FROM identity_exclusions")
    }
    assert ("propline_binding", 722, WRONG_EVENT, 0, "") in rows
    assert ("propline_binding", 722, "683467", 0, "") in rows  # 正确候选禁自动绑
    assert ("quote_source", 722, "", 0, "") in rows
    assert ("alias", 0, "", MONACO, "Racing Club de Lens") in rows
    assert ("alias", 0, "", AUXERRE, "Toulouse FC") in rows


def test_migration_unbinds_wrong_fixture_722(db) -> None:
    seed_fixture_722(db)
    migrations._apply_v65(db)  # 幂等重放=生产迁移同一函数
    row = db.execute(
        "SELECT propline_event_id, propline_sport_key FROM fixtures WHERE id = 722"
    ).fetchone()
    assert row["propline_event_id"] is None
    assert row["propline_sport_key"] is None


def test_migration_keeps_other_bindings(db) -> None:
    seed_fixture_722(db, event_id="999999")
    migrations._apply_v65(db)
    row = db.execute("SELECT propline_event_id FROM fixtures WHERE id = 722").fetchone()
    assert row["propline_event_id"] == "999999"


def test_exclusions_append_only(db) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM identity_exclusions")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE identity_exclusions SET reason = 'x'")


# ---- 别名读口守卫 ----


def test_polluted_aliases_out_of_all_alias_reads(db) -> None:
    seed_polluted_aliases(db)
    assert "Racing Club de Lens" not in team_align.english_aliases_for_team(db, MONACO)
    assert "Toulouse FC" not in team_align.english_aliases_for_team(db, AUXERRE)
    assert team_align.alias_index(db).resolve("Racing Club de Lens") != MONACO
    assert team_align.odds_api_aliases_for_team(db, MONACO) == set()
    # 原料行保留（append-only 证据不动），只是退出消费
    kept = db.execute(
        """
        SELECT COUNT(*) AS n FROM team_aliases
        WHERE team_id = ? AND source = 'propline'
        """,
        (MONACO,),
    ).fetchone()["n"]
    assert kept == 1


def test_record_propline_alias_does_not_relearn_excluded(db) -> None:
    seed_polluted_aliases(db)
    # 追加一条 odds_api 源排除（名单按键 (team, alias, source) 生效）
    db.execute(
        """
        INSERT OR IGNORE INTO identity_exclusions
            (kind, fixture_id, event_id, team_id, alias, source, reason,
             evidence_ref, created_at)
        VALUES ('alias', 0, '', ?, 'Toulouse FC', 'odds_api', 't', 't',
                '2026-11-21T00:00:00')
        """,
        (AUXERRE,),
    )
    db.execute("DELETE FROM team_aliases WHERE source IN ('propline', 'odds_api')")
    db.commit()
    team_align.record_propline_alias(db, MONACO, "Racing Club de Lens")
    team_align.record_odds_api_alias(db, AUXERRE, "Toulouse FC")
    n = db.execute(
        "SELECT COUNT(*) AS n FROM team_aliases WHERE alias IN"
        " ('Racing Club de Lens', 'Toulouse FC')"
    ).fetchone()["n"]
    assert n == 0


def test_sync_clubelo_does_not_match_via_polluted_alias(db) -> None:
    seed_polluted_aliases(db)
    report = team_align.sync_clubelo_aliases(db, ["Racing Club de Lens", "Toulouse FC"])
    assert report.unmatched == ["Racing Club de Lens", "Toulouse FC"]
    assert report.added == 0


def test_english_alias_census_excludes_polluted(db) -> None:
    seed_fixture_722(db, event_id=None)
    seed_polluted_aliases(db)
    census = team_align.english_alias_census(db)
    # 两队仅持被排除的 propline 别名 → 不计入覆盖、全列未解析
    assert census["jc_teams"] == 2
    assert census["english_resolvable"] == 0
    assert sorted(census["unresolved"]) == ["摩纳哥", "欧塞尔"]


# ---- 哨兵/写入/join 守卫 ----


def test_sentinel_triplet_none_for_excluded_fixture(db) -> None:
    """批 3 行级隔离：错价行全量隔离后哨兵读空（整对阻断已解除，防护
    降一层不改效果——无合格行可读）。"""
    seed_fixture_722(db, event_id=None)
    seed_wrong_snapshots(db)
    assert (
        quote_evidence.propline_pinnacle_closing_triplet(
            db, 722, "2026-11-21T19:45:00+00:00"
        )
        is None
    )


def test_sentinel_row_scoped_backfill_flows_and_wrong_rows_isolated(db) -> None:
    """批 3 承接：解除对上正确重绑（回填）行供数、错价行隔离——同场
    双源新旧行并存时哨兵只读隔离集外行。"""
    seed_fixture_722(db, event_id="683467")
    seed_wrong_snapshots(db, observations=1)
    # 回填形态：正确事件 683467 的行（新 id，拍在隔离行之后、开球前）
    db.execute(
        "INSERT INTO quote_observations (id, source, purpose, observed_at,"
        " parse_version, raw_sha256, created_at)"
        " VALUES (99, 'propline', 'live', '2026-11-20T05:00:00+00:00', 't',"
        " '99', '2026-11-20T05:00:00+00:00')"
    )
    for sel, odds in (("h", 1.95), ("d", 3.50), ("a", 3.80)):
        db.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, created_at, observed_at, observation_id, meta)
            VALUES (722, 'had', ?, ?, ?, '2026-11-20T05:00:00+00:00',
                    '2026-11-20T05:00:00+00:00', '2026-11-20T05:00:00+00:00',
                    99, '{"backfill": "srct-identity-batch3"}')
            """,
            (sel, WRONG_SOURCE, odds),
        )
    db.commit()
    assert quote_evidence.propline_pinnacle_closing_triplet(
        db, 722, "2026-11-21T19:45:00+00:00"
    ) == (1.95, 3.50, 3.80)


def test_sentinel_triplet_still_works_when_not_excluded(db) -> None:
    # 对照面：未进排除名单的场次（fid≠722）读口不受影响
    seed_fixture_722(db, event_id=None, fid=888)
    seed_wrong_snapshots(db, observations=1, fid=888)
    assert quote_evidence.propline_pinnacle_closing_triplet(
        db, 888, "2026-11-21T19:45:00+00:00"
    ) == (2.08, 3.90, 3.40)


def test_store_events_write_guard(db) -> None:
    """整对排除（未解除）的写口闸仍闭合——用另一对 (999, propline:pinnacle)
    钉通用语义；(722, ·) 已被 v70 定点解除改行级隔离（承接测试另钉）。"""
    seed_fixture_722(db, event_id=None, fid=999)
    db.execute(
        """
        INSERT INTO identity_exclusions (
            kind, fixture_id, source, reason, evidence_ref, created_at)
        VALUES ('quote_source', 999, ?, 'test', '', 't')
        """,
        (WRONG_SOURCE,),
    )
    db.commit()
    events = propline.parse_events(SPORT_KEY, wrong_event_payload())
    for event in events:
        event.event_id = "999evt"
    db.execute("UPDATE fixtures SET propline_event_id = '999evt' WHERE id = 999")
    db.commit()
    stats = propline.store_events(db, events)
    assert stats.snapshots == 0
    n = db.execute(
        "SELECT COUNT(*) AS n FROM odds_snapshots WHERE source = ?", (WRONG_SOURCE,)
    ).fetchone()["n"]
    assert n == 0


def test_join_guard_blocks_rebind_of_excluded_pair(db) -> None:
    seed_fixture_722(db, event_id=None)
    events = propline.parse_events(SPORT_KEY, wrong_event_payload())
    assert len(events) == 1
    report = propline.join_fixtures(db, events)
    assert report.joined == 0
    row = db.execute("SELECT propline_event_id FROM fixtures WHERE id = 722").fetchone()
    assert row["propline_event_id"] is None


def test_join_guard_blocks_683467_pending_reverification(db) -> None:
    """正确候选也禁冷启动自动绑——批 1 双侧重验通过前只走显式通道。"""
    seed_fixture_722(db, event_id=None)
    event = {
        "id": "683467",
        "sport_key": SPORT_KEY,
        "commence_time": "2026-11-21T19:45:00Z",
        "home_team": "AS Monaco",
        "away_team": "AJ Auxerre",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": "AS Monaco", "price": 108},
                            {"name": "Draw", "price": 290},
                            {"name": "AJ Auxerre", "price": 340},
                        ],
                    }
                ],
            }
        ],
    }
    events = propline.parse_events(SPORT_KEY, [event])
    assert len(events) == 1
    report = propline.join_fixtures(db, events)
    assert report.joined == 0
    row = db.execute("SELECT propline_event_id FROM fixtures WHERE id = 722").fetchone()
    assert row["propline_event_id"] is None


def test_aliases_for_team_excludes_listed(db) -> None:
    seed_polluted_aliases(db)
    aliases = team_align.aliases_for_team(db, MONACO)
    assert "Racing Club de Lens" not in aliases


# ---- 对账报告 ----


def test_stoploss_report_reconciles_audit_freeze(db, monkeypatch) -> None:
    seed_fixture_722(db, event_id=None)
    seed_wrong_snapshots(db, observations=3)
    monkeypatch.setattr(identity_repair, "AUDIT_FREEZE_OBSERVATIONS", 2)
    monkeypatch.setattr(identity_repair, "AUDIT_FREEZE_PRICES", 6)
    report = identity_repair.stoploss_report(db)
    pair = report["wrong_prices"]["722:propline:pinnacle"]
    assert pair["price_rows"] == 9
    assert pair["observations"] == 3
    assert pair["rows_without_observation"] == 0
    assert pair["after_audit_freeze_observations"] == 1
    recon = pair["audit_freeze_reconciliation"]
    assert recon["observations_at_freeze"] == 2
    assert recon["price_rows_at_freeze"] == 6
    assert recon["matches_audit_observations"] is True
    assert recon["matches_audit_prices"] is True
    assert pair["itemized"][-1]["after_audit_freeze"] is True
    assert pair["itemized"][0]["prices"] == pytest.approx(
        {"h": 2.08, "d": 3.9, "a": 3.4}
    )
    assert report["unbind"][0]["cleared"] is True
    guards = report["guards"]
    assert guards["aliases"][0]["out_of_english_aliases"] is True
    assert guards["aliases"][0]["out_of_alias_index"] is True
    assert guards["sentinel_reads"][0]["closing_triplet_none"] is True


def test_ledger_flags_rows_without_observation(db, monkeypatch) -> None:
    """旧行无观测身份：单列计数不并入任何拍（并入会移位审计冻结边界）。"""
    seed_fixture_722(db, event_id=None)
    seed_wrong_snapshots(db, observations=2)
    db.execute(
        """
        INSERT INTO odds_snapshots (
            fixture_id, market_code, selection_code, source, odds,
            captured_at, created_at, observed_at, observation_id)
        VALUES (722, 'had', 'h', 'propline:pinnacle', 2.08,
                '2026-11-19T00:00:00+00:00', '2026-11-19T00:00:00+00:00',
                '2026-11-19T00:00:00+00:00', NULL)
        """
    )
    # 批 3：行级隔离账口径——该行同样入隔离登记（v70 种子镜像）
    db.execute(
        """
        INSERT OR IGNORE INTO quote_snapshot_exclusions
            (snapshot_id, fixture_id, source, reason, evidence_ref, created_at)
        SELECT id, 722, 'propline:pinnacle', 'wrong_event_683463',
               'batch-0-ledger', '2026-11-21T00:00:00'
        FROM odds_snapshots
        WHERE fixture_id = 722 AND source = 'propline:pinnacle'
          AND observation_id IS NULL
        """
    )
    db.commit()
    monkeypatch.setattr(identity_repair, "AUDIT_FREEZE_OBSERVATIONS", 2)
    monkeypatch.setattr(identity_repair, "AUDIT_FREEZE_PRICES", 6)
    pair = identity_repair.stoploss_report(db)["wrong_prices"]["722:propline:pinnacle"]
    assert pair["rows_without_observation"] == 1
    assert pair["observations"] == 2  # NULL 行不占拍位
    recon = pair["audit_freeze_reconciliation"]
    assert recon["matches_audit_observations"] is True
    assert recon["matches_audit_prices"] is True


def test_git_sha_absent_git_yields_empty(monkeypatch) -> None:
    from goalx_backend import run_fingerprint

    monkeypatch.setattr(
        run_fingerprint, "_git_face", lambda root: {"sha": None, "dirty": None}
    )
    assert run_fingerprint.git_sha() == ""


def test_baseline_recheck_bad_format_reports_not_raises(
    tmp_path, monkeypatch, db
) -> None:
    """格式漂移的文件只报 sha256_pinned_ok=false，不 traceback（F2）。"""
    path = tmp_path / "baseline.jsonl.gz"
    path.write_bytes(gzip.compress(b'{"not": "a list"}\n'))
    monkeypatch.setattr(identity_repair, "BASELINE_SHA256", "0" * 64)
    recheck = identity_repair.stoploss_report(db, baseline_path=path)[
        "baseline_recheck"
    ]
    assert recheck["sha256_pinned_ok"] is False
    assert recheck["parse_ok"] is False
    assert "checks" not in recheck


def test_freeze_rerun_removes_stale_manifest_first(db, tmp_path, monkeypatch) -> None:
    """重跑先摘旧 manifest：中途失败留下「无 manifest」而非陈旧索引（F3）。"""
    rconn = _research_with_bridge()
    duck_con = duckdb.connect(":memory:")
    duck_con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, season VARCHAR, home_goals SMALLINT, away_goals SMALLINT)
        """
    )
    identity_repair.freeze_baseline(rconn, duck_con, tmp_path, run_conn=db)
    assert (tmp_path / "manifest.json").exists()

    def boom(*args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("kill between artifact writes")

    monkeypatch.setattr(identity_repair, "_dump_jsonl_gz", boom)
    with pytest.raises(RuntimeError):
        identity_repair.freeze_baseline(rconn, duck_con, tmp_path, run_conn=db)
    assert not (tmp_path / "manifest.json").exists()  # 陈旧 manifest 不残留
    rconn.close()
    duck_con.close()


def test_baseline_recheck_reproduces_denominators(tmp_path, monkeypatch, db) -> None:
    rows: list[list[object]] = [["100000", True, None, None, None, None, None]]
    for i in range(50):
        rows.append([f"2000{i:03d}", i % 2 == 0, "sid1", "linked", "tier1", "ok", None])
    rows.append(["300001", False, "sid2", "linked", "tier2", "mismatch", None])
    payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    data = gzip.compress(payload.encode(), mtime=0)
    path = tmp_path / "baseline.jsonl.gz"
    path.write_bytes(data)
    monkeypatch.setattr(
        identity_repair, "BASELINE_SHA256", hashlib.sha256(data).hexdigest()
    )
    monkeypatch.setattr(identity_repair, "BASELINE_ROWS", len(rows))
    monkeypatch.setattr(
        identity_repair,
        "BASELINE_OLD_SILVER_IDS",
        sum(1 for r in rows if r[1]),
    )
    monkeypatch.setattr(
        identity_repair,
        "BASELINE_LINKED_IN_SILVER",
        sum(1 for r in rows if r[1] and r[3] == "linked"),
    )
    monkeypatch.setattr(
        identity_repair,
        "BASELINE_LINKED_TOTAL",
        sum(1 for r in rows if r[3] == "linked"),
    )
    monkeypatch.setattr(
        identity_repair,
        "BASELINE_NO_CONFLICT_LINKED",
        sum(1 for r in rows if r[3] == "linked" and r[5] != "mismatch"),
    )
    recheck = identity_repair.stoploss_report(db, baseline_path=path)[
        "baseline_recheck"
    ]
    assert recheck["sha256_pinned_ok"] is True
    assert all(ok for _, ok in recheck["checks"].values())


def test_baseline_recheck_flags_hash_drift(tmp_path, monkeypatch, db) -> None:
    path = tmp_path / "baseline.jsonl.gz"
    path.write_bytes(gzip.compress(b'["x", true, null, null, null, null, null]\n'))
    monkeypatch.setattr(identity_repair, "BASELINE_SHA256", "0" * 64)
    recheck = identity_repair.stoploss_report(db, baseline_path=path)[
        "baseline_recheck"
    ]
    assert recheck["sha256_pinned_ok"] is False


# ---- 冻结 ----


def _research_with_bridge() -> sqlite3.Connection:
    from goalx_backend import db as db_mod

    rconn = db_mod.connect_research(":memory:")
    rconn.execute(
        """
        INSERT INTO jc_srct_identity (
            jc_match_id, sid, league_jc, league_srct, season, home_jc, away_jc,
            home_srct, away_srct, last_change_date, kickoff_date, method, tier,
            status, cause, score_check, meta, built_at)
        VALUES ('2042923', '2701852', '法甲', '法甲', '2026-27', '摩纳哥', '欧塞尔',
                '摩纳哥', '欧塞尔', '2026-11-20', '2026-11-21', 'name_day', 'tier1',
                'linked', NULL, 'ok', '{}', '2026-11-15T15:34:15+00:00')
        """
    )
    rconn.execute(
        """
        INSERT INTO jc_srct_identity_state (
            id, input_fingerprint, last_run_at, last_build_at, stats)
        VALUES (1, 'fp', '2026-11-15T15:34:15+00:00', '2026-11-15T15:34:15+00:00', '{}')
        """
    )
    rconn.commit()
    return rconn


def test_freeze_baseline_writes_manifest_and_artifacts(db, tmp_path) -> None:
    rconn = _research_with_bridge()
    duck_con = duckdb.connect(":memory:")
    duck_con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, season VARCHAR, home_goals SMALLINT, away_goals SMALLINT)
        """
    )
    duck_con.execute(
        "INSERT INTO fixture_universe VALUES"
        " ('2701852', '法甲', '2026-11-21 03:45:00', '摩纳哥', '欧塞尔',"
        " '2026-27', 2, 1)"
    )
    manifest = identity_repair.freeze_baseline(
        rconn, duck_con, tmp_path, run_conn=db, code_version="deadbeef"
    )
    assert manifest["code_version"] == "deadbeef"
    assert manifest["bridge"]["jc_srct_identity"]["rows"] == 1
    assert manifest["srct_universe"]["rows"] == 1
    assert manifest["bridge"]["account"]["linked"] == 1
    assert manifest["run_watermarks"]["722:propline:pinnacle"]["price_rows"] == 0
    assert "spec_input_pins" not in manifest  # 未给 corpus_root 则跳过钉
    assert (tmp_path / "manifest.json").exists()
    assert (tmp_path / "bridge" / "jc_srct_identity.jsonl.gz").exists()
    assert (tmp_path / "srct-dim" / "fixture_universe.jsonl.gz").exists()
    again = identity_repair.freeze_baseline(
        rconn, duck_con, tmp_path, run_conn=db, code_version="deadbeef"
    )
    assert (
        again["bridge"]["jc_srct_identity"]["sha256"]
        == (manifest["bridge"]["jc_srct_identity"]["sha256"])
    )
    rconn.close()
    duck_con.close()


def test_spec_input_pins_rehash(tmp_path, monkeypatch) -> None:
    """bronze 前缀与旧 Silver parquet 当场重哈希；缺文件=observed None。"""
    bronze = tmp_path / "bronze" / "jc" / "sp_history.ndjson.gz"
    bronze.parent.mkdir(parents=True)
    blob = bytes(range(256)) * 512  # 128 KiB
    bronze.write_bytes(blob)
    silver = tmp_path / "silver" / "jc" / "jc_sp_change_event" / "data.parquet"
    silver.parent.mkdir(parents=True)
    silver.write_bytes(b"parquet-bytes")
    monkeypatch.setattr(
        identity_repair,
        "_SPEC_INPUT_PINS",
        {
            "bronze_prefix_1115": {
                "bytes": 100_000,
                "pinned": hashlib.sha256(blob[:100_000]).hexdigest(),
            },
            "bronze_prefix_1121": {
                "bytes": 108_925_560,  # 长于文件 → observed None
                "pinned": "0" * 64,
            },
            "old_silver_parquet": {
                "pinned": hashlib.sha256(b"parquet-bytes").hexdigest(),
            },
            "srct_daypage_odds_project_fingerprint": {
                "pinned": "b42da9af4bf7e3ff",
            },
        },
    )
    pins = identity_repair._spec_input_pins(tmp_path)
    assert pins["bronze_prefix_1115"]["matches"] is True
    assert pins["bronze_prefix_1121"]["observed"] is None
    assert pins["bronze_prefix_1121"]["matches"] is None
    assert pins["old_silver_parquet"]["matches"] is True
    assert pins["srct_daypage_odds_project_fingerprint"]["observed"] is None
    # 缺文件（corpus root 不存在）→ 重哈希腿全 None 不误报
    empty = identity_repair._spec_input_pins(tmp_path / "nope")
    assert empty["bronze_prefix_1115"]["matches"] is None
    assert empty["old_silver_parquet"]["matches"] is None
