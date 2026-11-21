"""批 1（srct-identity-repair）：PropLine 显式验证绑定通道测试。

批 0 止损把 (722, 683463) 错绑解掉并把 (722, 683467) 列入
identity_exclusions 禁自动绑（join 冷启动时间窗对同刻两场法甲无法分辨）。
批 1 的重验通道：从归档 raw（data/observations/propline，539 份）取事件
原件证据，双侧队名（走 team_align 英文别名口——批 0 的污染别名排除
天然生效）+开球窗三关全过才允许显式绑定；绑定动作与审计落账
（propline_verified_binds，append-only）不触碰排除名单——自动 join 永久
禁、显式通道单点放行。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from goalx_backend import db
from goalx_backend.data import identity_exclusions as ix_store
from goalx_backend.data import observations
from goalx_backend.data.ingest import propline


def _seed_run_db() -> sqlite3.Connection:
    conn = db.connect(":memory:")
    db.migrate(conn)
    conn.execute(
        "INSERT INTO competitions (id, name, created_at) VALUES (1, '法甲', 't')"
    )
    conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at)"
        " VALUES (129, '摩纳哥', 't'), (402, '欧塞尔', 't')"
    )
    conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,"
        " away_team_id) VALUES (722, 1, '2026-11-21T19:45:00+00:00', 129, 402)"
    )
    # 双侧英文别名：与事件原件名精确等值（odds_api / srct_en 两源）
    conn.executemany(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, ?, ?)",
        [
            (129, "odds_api", "AS Monaco"),
            (402, "srct_en", "AJ Auxerre"),
        ],
    )
    conn.commit()
    return conn


def _raw_body(*events: dict[str, object]) -> bytes:
    return json.dumps(list(events)).encode()


def _event(
    event_id: int,
    home: str,
    away: str,
    *,
    commence: str = "2026-11-21T19:45:00Z",
) -> dict[str, object]:
    return {
        "id": event_id,
        "sport_key": "soccer_france_ligue_one",
        "home_team": home,
        "away_team": away,
        "commence_time": commence,
        "last_update": "2026-11-21T04:00:00Z",
        "bookmakers": [],
    }


def _seed_observation(
    conn: sqlite3.Connection, raw_root: Path, body: bytes, observed_at: str
) -> None:
    sha, ref = observations.save_raw(raw_root, "propline", body)
    conn.execute(
        """
        INSERT INTO quote_observations (
            source, purpose, observed_at, endpoint, parse_version, raw_sha256,
            raw_ref, created_at)
        VALUES ('propline', 'live', ?, '/sports/soccer_france_ligue_one/odds',
                'propline_h2h_v1', ?, ?, ?)
        """,
        (observed_at, sha, ref, observed_at),
    )
    conn.commit()


@pytest.fixture
def raw_root(tmp_path: Path) -> Path:
    return tmp_path / "observations"


def test_verify_passes_both_sides_and_kickoff(raw_root: Path) -> None:
    conn = _seed_run_db()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(
            _event(683463, "Racing Club de Lens", "Toulouse FC"),
            _event(683467, "AS Monaco", "AJ Auxerre"),
        ),
        "2026-11-21T05:00:00+00:00",
    )

    result = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)

    assert result["passed"] is True
    assert result["event"]["home_team"] == "AS Monaco"
    assert result["event"]["away_team"] == "AJ Auxerre"
    assert result["checks"]["home_match"] is True
    assert result["checks"]["away_match"] is True
    assert result["checks"]["kickoff_within_window"] is True
    assert result["evidence_observations"] == 1


def test_verify_rejects_wrong_event_same_kickoff(raw_root: Path) -> None:
    """同刻另一场（683463=朗斯 vs 图卢兹）：开球关过、双侧名关必挂——
    这正是批 0 冷启动 join 翻车的场景，显式通道必须拦下。"""
    conn = _seed_run_db()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683463, "Racing Club de Lens", "Toulouse FC")),
        "2026-11-21T05:00:00+00:00",
    )

    result = propline.verify_event_pair(conn, 722, "683463", raw_root=raw_root)

    assert result["passed"] is False
    assert result["checks"]["home_match"] is False
    assert result["checks"]["away_match"] is False


def test_verify_rejects_kickoff_out_of_window(raw_root: Path) -> None:
    conn = _seed_run_db()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(
            _event(683467, "AS Monaco", "AJ Auxerre", commence="2026-11-21T22:30:00Z")
        ),
        "2026-11-21T05:00:00+00:00",
    )

    result = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)

    assert result["passed"] is False
    assert result["checks"]["kickoff_within_window"] is False


def test_verify_alias_exclusion_flows_through(raw_root: Path) -> None:
    """批 0 污染别名在排除名单：即使库里有「Racing Club of Lens」别名行，
    验证也不得借它认下错事件（排除读口径在验证通道同样生效）。"""
    conn = _seed_run_db()
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias)"
        " VALUES (129, 'propline', 'Racing Club of Lens')"
    )
    conn.execute(
        "INSERT INTO identity_exclusions (kind, team_id, alias, source, reason,"
        " evidence_ref, created_at) VALUES ('alias', 129,"
        " 'Racing Club of Lens', 'propline', '批0污染别名', 'test', 't')"
    )
    conn.commit()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683463, "Racing Club of Lens", "Toulouse FC")),
        "2026-11-21T05:00:00+00:00",
    )

    result = propline.verify_event_pair(conn, 722, "683463", raw_root=raw_root)

    assert result["passed"] is False
    assert result["checks"]["home_match"] is False


def test_verify_requires_archived_evidence(raw_root: Path) -> None:
    conn = _seed_run_db()

    result = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)

    assert result["passed"] is False
    assert result["checks"]["event_found"] is False


def test_bind_verified_writes_binding_and_audit(raw_root: Path) -> None:
    conn = _seed_run_db()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683467, "AS Monaco", "AJ Auxerre")),
        "2026-11-21T05:00:00+00:00",
    )
    evidence = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)
    assert evidence["passed"] is True

    propline.bind_verified(
        conn,
        722,
        "683467",
        "soccer_france_ligue_one",
        evidence,
        now="2026-11-21T06:00:00+00:00",
    )

    row = conn.execute(
        "SELECT propline_event_id, propline_sport_key FROM fixtures WHERE id = 722"
    ).fetchone()
    assert tuple(row) == ("683467", "soccer_france_ligue_one")
    audit = conn.execute(
        "SELECT fixture_id, event_id, sport_key FROM propline_verified_binds"
    ).fetchall()
    assert [tuple(a) for a in audit] == [(722, "683467", "soccer_france_ligue_one")]
    # 排除名单不动：自动 join 通道对该对仍禁（显式绑定≠恢复自动权）
    assert (722, "683467") in ix_store.excluded_propline_bindings(conn)


def test_bind_verified_refuses_unpassed_and_clobber(raw_root: Path) -> None:
    conn = _seed_run_db()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683463, "Racing Club of Lens", "Toulouse FC")),
        "2026-11-21T05:00:00+00:00",
    )
    bad = propline.verify_event_pair(conn, 722, "683463", raw_root=raw_root)
    with pytest.raises(ValueError, match="双侧"):
        propline.bind_verified(conn, 722, "683463", "soccer_france_ligue_one", bad)

    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683467, "AS Monaco", "AJ Auxerre")),
        "2026-11-21T05:30:00+00:00",
    )
    good = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)
    propline.bind_verified(
        conn, 722, "683467", "soccer_france_ligue_one", good, now="t"
    )
    # 已绑别的场次：拒绝静默改写（不同对阵避开 fixtures 自然键唯一约束）
    conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at)"
        " VALUES (500, '甲', 't'), (501, '乙', 't')"
    )
    conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,"
        " away_team_id, propline_event_id, propline_sport_key)"
        " VALUES (723, 1, '2026-11-21T19:45:00+00:00', 500, 501, '999', 'x')"
    )
    conn.commit()
    with pytest.raises(ValueError, match="已绑定"):
        propline.bind_verified(
            conn, 723, "683467", "soccer_france_ligue_one", good, now="t"
        )


def test_bind_verified_idempotent_same_event(raw_root: Path) -> None:
    conn = _seed_run_db()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683467, "AS Monaco", "AJ Auxerre")),
        "2026-11-21T05:00:00+00:00",
    )
    evidence = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)
    propline.bind_verified(
        conn, 722, "683467", "soccer_france_ligue_one", evidence, now="t1"
    )
    propline.bind_verified(
        conn, 722, "683467", "soccer_france_ligue_one", evidence, now="t2"
    )  # 幂等：同对重复绑定不炸不再落审计行

    count = conn.execute("SELECT COUNT(*) FROM propline_verified_binds").fetchone()[0]
    assert count == 1


def test_verified_binds_table_append_only(raw_root: Path) -> None:
    conn = db.connect(":memory:")
    db.migrate(conn)
    conn.execute(
        "INSERT INTO competitions (id, name, created_at) VALUES (1, '法甲', 't')"
    )
    conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at) VALUES (1, '甲', 't')"
    )
    conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,"
        " away_team_id) VALUES (1, 1, '2026-11-21T19:45:00+00:00', 1, 1)"
    )
    conn.commit()
    conn.execute(
        "INSERT INTO propline_verified_binds (fixture_id, event_id, sport_key,"
        " verified_at, evidence) VALUES (1, 'e', 's', 't', '{}')"
    )
    conn.commit()
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM propline_verified_binds")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(
            "UPDATE propline_verified_binds SET event_id = 'x' WHERE fixture_id = 1"
        )


def test_store_events_verified_binding_all_books_flow(
    raw_root: Path,
) -> None:
    """批 3 承接：显式绑定后正确事件的全书价（含哨兵书 pinnacle）入库
    ——v70 已把 (722, propline:pinnacle) 收窄为行级隔离（写口重开），
    旧错价行的防护在读侧行级排除（见 test_identity_stoploss 承接测试）。"""
    from goalx_backend.data.ingest.oddsapi import ParsedEvent
    from goalx_backend.models import SnapshotPurpose

    conn = _seed_run_db()
    conn.executemany(
        "INSERT OR IGNORE INTO selections (market_code, code, label)"
        " VALUES ('had', ?, ?)",
        [("h", "胜"), ("d", "平"), ("a", "负")],
    )
    conn.execute(
        "UPDATE fixtures SET propline_event_id = '683467',"
        " propline_sport_key = 'soccer_france_ligue_one' WHERE id = 722"
    )
    conn.commit()
    event = ParsedEvent(
        event_id="683467",
        sport_key="soccer_france_ligue_one",
        home_team="AS Monaco",
        away_team="AJ Auxerre",
        commence_utc="2026-11-21T19:45:00Z",
        books={
            "pinnacle": {"h": 2.1, "d": 3.4, "a": 3.2},
            "betfair_ex_uk": {"h": 2.2, "d": 3.3, "a": 3.3},
        },
        last_update_utc="2026-11-21T20:00:00Z",
        observed_at="2026-11-21T20:01:00+00:00",
    )

    stats = propline.store_events(conn, [event], purpose=SnapshotPurpose.LIVE_CAPTURE)

    sources = {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT source FROM odds_snapshots WHERE fixture_id = 722"
        )
    }
    assert sources == {"propline:pinnacle", "propline:betfair_ex_uk"}
    assert stats.events == 1


def test_verify_survives_legacy_naive_kickoff(raw_root: Path) -> None:
    """correctness F1：v1 legacy 北京墙钟 naive kickoff_utc（无时区尾缀）不得
    让 commence−kickoff 抛 TypeError——双模读口转换，判 False 不炸。"""
    conn = _seed_run_db()
    conn.execute(
        "UPDATE fixtures SET kickoff_utc = '2026-11-22 03:45:00' WHERE id = 722"
    )
    conn.commit()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683467, "AS Monaco", "AJ Auxerre")),
        "2026-11-21T05:00:00+00:00",
    )

    result = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)

    # 北京墙钟 03:45 = UTC 19:45（前一日），窗口内 → True；关键是不抛
    assert result["checks"]["kickoff_within_window"] is True


def test_verify_rejects_non_english_event_via_empty_normalize(raw_root: Path) -> None:
    """correctness F2：中文事件名与中文别名归一后都是空串——空串等空串
    不得判双侧名命中（否则任意中文对阵都能通过名关）。"""
    conn = _seed_run_db()
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias)"
        " VALUES (129, 'srct', '摩纳哥'), (402, 'srct', '欧塞尔')"
    )
    conn.commit()
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683467, "摩纳哥队", "欧塞尔队")),
        "2026-11-21T05:00:00+00:00",
    )

    result = propline.verify_event_pair(conn, 722, "683467", raw_root=raw_root)

    assert result["checks"]["home_match"] is False
    assert result["checks"]["away_match"] is False
    assert result["passed"] is False


def test_backfill_verified_binds_replays_archive_into_sentinel(
    raw_root: Path,
) -> None:
    """批 3 承接：归档 raw 零网络回填——验证绑定事件价入哨兵面。"""
    from goalx_backend.data import quote_evidence

    conn = _seed_run_db()
    conn.executemany(
        "INSERT OR IGNORE INTO selections (market_code, code, label)"
        " VALUES ('had', ?, ?)",
        [("h", "胜"), ("d", "平"), ("a", "负")],
    )
    conn.execute(
        "UPDATE fixtures SET propline_event_id = '683467',"
        " propline_sport_key = 'soccer_france_ligue_one' WHERE id = 722"
    )
    conn.execute(
        "INSERT INTO propline_verified_binds (fixture_id, event_id, sport_key,"
        " verified_at, evidence) VALUES (722, '683467',"
        " 'soccer_france_ligue_one', 't', '{\"passed\": true}')"
    )
    # 归档观测两拍：raw 同时含错绑 683463 与正确 683467（生产形态）；
    # 首拍只含 683463（应被跳过）
    event_ok = {
        "id": 683467,
        "sport_key": "soccer_france_ligue_one",
        "home_team": "AS Monaco",
        "away_team": "AJ Auxerre",
        "commence_time": "2026-11-21T19:45:00Z",
        "last_update": "2026-11-21T06:00:00Z",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            # american 赔率（票 50 解析口径）：+95/+250/+280
                            # → decimal 1.95/3.5/3.8；side=回填直读字段
                            # （生产 payload 形状，名字短形不影响回填）
                            {"name": "Monaco", "price": 95, "side": "home"},
                            {"name": "Draw", "price": 250, "side": "draw"},
                            {"name": "Auxerre", "price": 280, "side": "away"},
                        ],
                    },
                ],
            }
        ],
    }
    _seed_observation(
        conn,
        raw_root,
        _raw_body(_event(683463, "Racing Club de Lens", "Toulouse FC")),
        "2026-11-21T05:00:00+00:00",
    )
    # 同刻四场重放形态（spec 验收）：同一 raw 内另有三场同开球事件
    # （含错绑 683463）——回填/写口只允许验证绑定事件挂价
    four_event_raw = _raw_body(
        _event(683463, "Racing Club de Lens", "Toulouse FC"),
        _event(683468, "Lille", "Nice"),
        _event(683469, "Lyon", "Rennes"),
        event_ok,
    )
    _seed_observation(conn, raw_root, four_event_raw, "2026-11-21T06:00:00+00:00")
    conn.commit()

    dry = propline.backfill_verified_binds(conn, raw_root=raw_root, apply=False)
    assert dry["snapshots"] == 0  # dry-run 零写入
    assert dry["binds"][0]["observations_with_event"] == 1
    assert dry["binds"][0]["observations_scanned"] == 2

    report = propline.backfill_verified_binds(conn, raw_root=raw_root, apply=True)
    assert report["snapshots"] == 3  # 三向一拍
    # 同刻四场重放：其余三场（含错绑 683463）零挂价
    only = conn.execute(
        "SELECT COUNT(DISTINCT meta) FROM odds_snapshots WHERE fixture_id = 722"
    ).fetchone()[0]
    assert int(only) == 1
    meta = conn.execute(
        "SELECT DISTINCT meta FROM odds_snapshots WHERE fixture_id = 722"
    ).fetchone()[0]
    assert "srct-identity-batch3" in str(meta)
    # 哨兵第二源腿自此可读（captured < kickoff），值来自回填行
    triplet = quote_evidence.propline_pinnacle_closing_triplet(
        conn, 722, "2026-11-21T19:45:00+00:00"
    )
    assert triplet == (1.95, 3.5, 3.8)
    # 幂等：重放零新行（唯一键吸收）
    again = propline.backfill_verified_binds(conn, raw_root=raw_root, apply=True)
    assert again["snapshots"] == 0
    assert again["duplicate_snapshots"] == 3
