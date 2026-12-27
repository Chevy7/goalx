"""WC-08 & WC-09: 实验室真实熔断审签/复核上下文 + 哨兵台加锁恢复/书商直名测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.betting import store as bt_store
from goalx_backend.betting import versioning
from goalx_backend.betting.bets import BetDraft, create_bet_with_legs
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import ops_sentinel
from goalx_backend.data import results as rs_store
from goalx_backend.db import connect, migrate
from goalx_backend.llm.review import enqueue_post_settle, record_verdict
from goalx_backend.llm.store import IntelDraft, insert_intel_observation
from goalx_backend.main import create_app
from goalx_backend.modelling.forecast import content_hash
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.models import (
    BetMode,
    BetStatus,
    DrawResultInput,
    LegInput,
    MatchCodeInput,
    SettlementInput,
    SnapshotInput,
    Tier,
)


def _seed_settled_paper_bet(
    conn,
    *,
    idx: int,
    strategy: str,
    clv_val: float,
    won: bool = True,
) -> int:
    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    h_id = fx_store.upsert_team(conn, f"主队{idx}")
    a_id = fx_store.upsert_team(conn, f"客队{idx}")
    base_dt = datetime(2026, 10, 1, 12, 0, tzinfo=UTC) + timedelta(hours=idx * 3)
    placed = base_dt.isoformat()
    kickoff = (base_dt + timedelta(hours=2)).isoformat()
    settled = (base_dt + timedelta(hours=4)).isoformat()
    bdate = base_dt.strftime("%Y-%m-%d")
    fid = fx_store.upsert_fixture(conn, comp_id, kickoff, h_id, a_id)
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=bdate,
            code=f"周六{idx:03d}",
            is_single=True,
        ),
    )
    for sel, val in (("h", 2.0), ("d", 3.4), ("a", 3.8)):
        fx_store.insert_odds_snapshot(
            conn,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code=sel,
                source="sporttery",
                odds=val,
                captured_at=placed,
                observed_at=placed,
            ),
        )
        fx_store.insert_odds_snapshot(
            conn,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code=sel,
                source="odds_api:pinnacle",
                odds=val,
                captured_at=placed,
                observed_at=placed,
            ),
        )
    # 写入开球前 ML 预测与赛果，满足前瞻 market_skill >= 30 场
    matrix = ScoreMatrix.from_lambdas(1.65, 0.95)
    ml_payload = {
        "matrix": [list(row) for row in matrix.grid],
        "lambda_home": 1.65,
        "lambda_away": 0.95,
    }
    conn.execute(
        """
        INSERT INTO forecasts
            (fixture_id, track, model_version, issued_at, content_hash, payload)
        VALUES (?, 'ml', 'dc-v1', ?, ?, ?)
        """,
        (fid, placed, content_hash(ml_payload), json.dumps(ml_payload)),
    )
    rs_store.upsert_draw_result(
        conn,
        DrawResultInput(
            fixture_id=fid,
            home_goals=2 if won else 0,
            away_goals=0 if won else 2,
            source="official",
            published_at=settled,
        ),
    )
    bid = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10.0,
            legs=[
                LegInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
            strategy_version=strategy,
        ),
        placed_at=placed,
        price_source="system_paper",
    )
    slip_id = bt_store.create_slip(conn, BetMode.PAPER, placed_at=placed)
    bt_store.attach_bets_to_slip(conn, slip_id, [bid], placed)
    bt_store.save_settlement(
        conn,
        SettlementInput(
            bet_id=bid,
            status=BetStatus.WON if won else BetStatus.LOST,
            stake=10.0,
            payout=20.0 if won else 0.0,
            profit=10.0 if won else -10.0,
            detail={"status": "won" if won else "lost"},
        ),
    )
    close_prob = round(0.5 + clv_val, 6)
    conn.execute(
        """
        INSERT INTO clv_records
            (bet_id, fixture_id, market_code, selection_code, taken_odds,
             close_prob, clv_prob, close_source, computed_at, close_basis)
        VALUES (?, ?, 'had', 'h', 2.0, ?, ?, 'srct_1x2_closing', ?, 'srct_pinnacle')
        """,
        (bid, fid, close_prob, clv_val, settled),
    )
    conn.execute(
        "UPDATE bets SET settled_at = ?, clv = ? WHERE id = ?",
        (settled, clv_val, bid),
    )
    return fid


def test_ex_a7_circuit_breaker_blocks_promotion_409_then_promotes(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Seam 1: Ex-A7 熔断触发审签 409、解除后写入审签行、复核队列携带三轨/情报/比分。"""
    db_path = tmp_path / "wc08.sqlite"
    res_path = tmp_path / "wc08-res.sqlite"
    conn = connect(db_path)
    migrate(conn)
    rconn = connect(res_path)
    migrate(rconn)
    rconn.close()

    vid = versioning.register_version(
        conn,
        estimator_version="dc-v1",
        calibration_version="isotonic-v1",
        params_version="kelly-v1",
        label="auto-v2",
        initial_state=versioning.StrategyState.CANDIDATE,
    )

    # 先造 205 场独立暴露（>=200 唯一注），最后 50 注滚动窗设为显著负 CLV 触发熔断
    fids: list[int] = []
    for i in range(1, 206):
        clv_val = -0.04 if i > 155 else 0.03
        fid = _seed_settled_paper_bet(
            conn,
            idx=i,
            strategy="auto-v2",
            clv_val=clv_val,
            won=(i % 4 != 0),
        )
        fids.append(fid)

    # 造 >=10 条已完成复核（误导率 0% <= 10%）+ 1 条 open 复核项（附 LLM 轨与存证情报）
    for i in range(11):
        target_fid = fids[i]
        # LLM 轨故意预测客胜，与完场 2:0 主胜产生“一对一错”进入 review_items
        llm_payload = {"h": 0.20, "d": 0.25, "a": 0.55, "rationale": "客队反击强"}
        conn.execute(
            """
            INSERT INTO forecasts
                (fixture_id, track, model_version, issued_at, content_hash, payload)
            VALUES (?, 'llm', 'glm-scout-v1', '2026-10-01T10:00:00+00:00', ?, ?)
            """,
            (
                target_fid,
                content_hash(llm_payload),
                json.dumps(llm_payload),
            ),
        )
        insert_intel_observation(
            conn,
            target_fid,
            IntelDraft(
                kind="injury",
                text=f"主力中卫轮休观测 #{i}",
                source="guardian",
                collected_at="2026-11-01T10:00:00+00:00",
                collector="test",
                raw_payload={"idx": i},
            ),
        )
    enqueue_post_settle(conn, now="2026-11-28T00:00:00+00:00")
    open_rows = conn.execute(
        "SELECT id FROM review_items WHERE status = 'open' ORDER BY id"
    ).fetchall()
    assert len(open_rows) >= 11
    for r in open_rows[:10]:
        record_verdict(conn, int(r["id"]), "key_contribution")
    conn.commit()
    conn.close()

    app = create_app(
        Settings(
            db_path=db_path,
            research_db_path=res_path,
            corpus_root=tmp_path / "corpus",
        )
    )
    client = TestClient(app)

    # 1. 验证进度返回真实熔断器（clv=tripped）与多策略版本列表
    prog = client.get("/api/v1/validation/progress")
    assert prog.status_code == 200, prog.text
    prog_json = prog.json()
    clv_breaker = next(b for b in prog_json["breakers"] if b["key"] == "clv")
    assert clv_breaker["status"] == "tripped"
    assert any(
        s["label"] == "auto-v2" and s["state"] == "candidate"
        for s in prog_json["strategies"]
    )

    # 2. 熔断触发下尝试人工审签晋升 -> 409 breaker_tripped:clv
    blocked = client.post(
        "/api/v1/validation/promote",
        json={
            "version_id": vid,
            "to_state": "live-paper",
            "reason": "前瞻三条件通过申请晋升",
            "actor_name": "chevy",
        },
    )
    assert blocked.status_code == 409, blocked.text
    assert "breaker_tripped:clv" in blocked.json()["detail"]

    # 3. 解除最后 50 注负 CLV（三条件 3/3 达成，暴露 205 >= 200，零熔断）-> 审签成功
    conn2 = connect(db_path)
    conn2.execute("UPDATE bets SET clv = 0.025 WHERE clv < 0")
    conn2.execute(
        "UPDATE clv_records SET close_prob = 0.525, clv_prob = 0.025 WHERE clv_prob < 0"
    )
    conn2.commit()
    conn2.close()

    promoted = client.post(
        "/api/v1/validation/promote",
        json={
            "version_id": vid,
            "to_state": "live-paper",
            "reason": "205场前瞻全条件达标，人工审签晋升至 live-paper",
            "actor_name": "chevy",
        },
    )
    assert promoted.status_code == 201, promoted.text
    p_json = promoted.json()
    assert p_json["from_state"] == "candidate"
    assert p_json["to_state"] == "live-paper"
    assert p_json["actor"] == "human:chevy"

    # 4. 复核队列携带三轨概率向量、存证情报与完场比分
    queue = client.get("/api/v1/review/queue")
    assert queue.status_code == 200, queue.text
    q_items = queue.json()["items"]
    assert len(q_items) >= 1
    first_item = q_items[0]
    assert first_item["tracks"]["ml"] is not None
    assert first_item["tracks"]["llm"] is not None
    assert len(first_item["intels"]) >= 1
    assert first_item["final_score"] in ("2:0", "0:2")

    # 5. 回归验证: 同场多注与 void 不虚增独立暴露；0暴露晋升 409；live/草稿隔离
    conn3 = connect(db_path)
    challenger_vid = versioning.register_version(
        conn3,
        estimator_version="dc-v2",
        calibration_version="isotonic-v2",
        params_version="kelly-v2",
        label="auto-v3",
        initial_state=versioning.StrategyState.CANDIDATE,
    )
    # 同一场 fids[0] 灌多玩法已结注 + void + live + 未锁定草稿
    for mkt, sel in (("had", "d"), ("ttg", "2"), ("crs", "1:0")):
        b_dup = create_bet_with_legs(
            conn3,
            BetDraft(
                mode=BetMode.PAPER,
                stake=10.0,
                legs=[
                    LegInput(
                        fixture_id=fids[0],
                        market_code=mkt,
                        selection_code=sel,
                        locked_odds=3.2,
                    )
                ],
                strategy_version="auto-v3",
            ),
            price_source="system_paper",
        )
        s_dup = bt_store.create_slip(
            conn3, BetMode.PAPER, placed_at="2026-10-01T12:00:00+00:00"
        )
        bt_store.attach_bets_to_slip(conn3, s_dup, [b_dup], "2026-10-01T12:00:00+00:00")
        bt_store.save_settlement(
            conn3,
            SettlementInput(
                bet_id=b_dup,
                status=BetStatus.LOST,
                stake=10.0,
                payout=0.0,
                profit=-10.0,
                detail={"status": "lost"},
            ),
        )
    b_void = create_bet_with_legs(
        conn3,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10.0,
            legs=[
                LegInput(
                    fixture_id=fids[1],
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
            strategy_version="auto-v3",
        ),
        price_source="system_paper",
    )
    s_void = bt_store.create_slip(
        conn3, BetMode.PAPER, placed_at="2026-10-01T12:00:00+00:00"
    )
    bt_store.attach_bets_to_slip(conn3, s_void, [b_void], "2026-10-01T12:00:00+00:00")
    bt_store.save_settlement(
        conn3,
        SettlementInput(
            bet_id=b_void,
            status=BetStatus.VOID,
            stake=10.0,
            payout=10.0,
            profit=0.0,
            detail={"status": "void"},
        ),
    )
    # live 注与未锁草稿不应进入 auto-v3 纸面统计
    create_bet_with_legs(
        conn3,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10.0,
            legs=[
                LegInput(
                    fixture_id=fids[2],
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
            strategy_version="auto-v3",
        ),
        price_source="system_paper",
    )
    b_live = create_bet_with_legs(
        conn3,
        BetDraft(
            mode=BetMode.LIVE,
            stake=10.0,
            legs=[
                LegInput(
                    fixture_id=fids[3],
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
            strategy_version="auto-v3",
        ),
        price_source="live_backfill",
    )
    bt_store.record_deposit(conn3, 100.0, note="seed")
    s_live = bt_store.create_slip(
        conn3, BetMode.LIVE, placed_at="2026-10-01T12:00:00+00:00"
    )
    bt_store.attach_bets_to_slip(conn3, s_live, [b_live], "2026-10-01T12:00:00+00:00")
    conn3.commit()
    conn3.close()

    prog_after = client.get("/api/v1/validation/progress").json()
    # 全站独立暴露仍为 205 场（fids[0] 复用、fids[1] void 不计入）
    assert prog_after["independent_exposures_n"] == 205
    v3_row = next(s for s in prog_after["strategies"] if s["label"] == "auto-v3")
    # 仅统计已锁定的 4 笔纸面注（3 lost + 1 void），live 与未锁定草稿均被隔离
    assert v3_row["bets_n"] == 4
    challenger_blocked = client.post(
        "/api/v1/validation/promote",
        json={
            "version_id": challenger_vid,
            "to_state": "live-paper",
            "reason": "尝试蹭全站205场暴露直接晋升",
            "actor_name": "chevy",
        },
    )
    assert challenger_blocked.status_code == 409
    assert "insufficient_exposures:1/200" in challenger_blocked.json()["detail"]


def test_ex_a8_ops_bookmaker_names_and_coalesced_manual_recovery(
    tmp_path: Path,
) -> None:
    """Seam 1 & 2: Ex-A8 书商直名字典（未知回退原代号）与并发锁幂等合并恢复触发。"""
    assert ops_sentinel.resolve_anchor_book_name("cid177") == "平博 1X2 (Pinnacle)"
    assert ops_sentinel.resolve_anchor_book_name("cid47") == "平博亚盘 (Pinnacle AH)"
    assert ops_sentinel.resolve_anchor_book_name("cid9999_unknown") == "cid9999_unknown"

    db_path = tmp_path / "wc09.sqlite"
    res_path = tmp_path / "wc09-res.sqlite"
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    rconn = connect(res_path)
    migrate(rconn)
    rconn.close()

    app = create_app(
        Settings(
            db_path=db_path,
            research_db_path=res_path,
            corpus_root=tmp_path / "corpus",
        )
    )
    client = TestClient(app)

    # 1. 尖锐锚矩阵返回解析后的书商直名与原始代号列定义
    anchors = client.get("/api/v1/ops/anchors")
    assert anchors.status_code == 200, anchors.text
    cols = {c["key"]: c for c in anchors.json()["book_columns"]}
    assert cols["cid177"]["display_name"] == "平博 1X2 (Pinnacle)"
    assert cols["cid177"]["raw_id"] == "cid177"
    assert cols["cid47"]["display_name"] == "平博亚盘 (Pinnacle AH)"

    # 2. 无锁正常触发 run_settlement -> status == "executed"，记录耗时并刷新水位
    ok_recover = client.post("/api/v1/ops/recover/run_settlement")
    assert ok_recover.status_code == 200, ok_recover.text
    assert ok_recover.json()["status"] == "executed"
    assert ok_recover.json()["duration_ms"] >= 0

    sentinel_after = client.get("/api/v1/ops/sentinel").json()
    assert any(
        w["job_key"] == "manual-settlement" and w["last_status"] == "ok"
        for w in sentinel_after["watermarks"]
    )

    # 3. 模拟后台同项作业持锁运行中 -> 并发点击立即返回 status == "already_running"
    from goalx_backend.api import ops as ops_api

    lock = ops_api.get_recovery_lock("run_settlement")
    acquired = lock.acquire(blocking=False)
    assert acquired is True
    try:
        coalesced = client.post("/api/v1/ops/recover/run_settlement")
        assert coalesced.status_code == 200, coalesced.text
        assert coalesced.json()["status"] == "already_running"
        assert coalesced.json()["coalesced"] is True
    finally:
        lock.release()
