"""WC-03 & WC-10: 传统足彩 ttt14/pick9 复式胆拖与纸面派彩结算闭环测试 (Ex-A3, Ex-A9)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from goalx_backend.betting import store as bt_store
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.data import results as rs_store
from goalx_backend.db import connect, migrate
from goalx_backend.main import create_app
from goalx_backend.models import DrawResultInput, MatchCodeInput, SnapshotInput, Tier


def test_ex_a3_pool_duplex_and_pick9_banker_math() -> None:
    """Seam 2: Ex-A3 14场单/复式与任9胆拖组合计数与非法边界。"""
    # 1. ttt14 14 场单选 -> 1 注
    ttt14_single = {seq: ["3"] for seq in range(1, 15)}
    bt_store.require_pool_slip_creatable(ttt14_single, "ttt14")
    assert bt_store.count_pool_combinations(ttt14_single, "ttt14") == 1

    # 2. ttt14 第1、2场双选 31，其余 12 场单选 -> 2 * 2 = 4 注
    ttt14_duplex = {
        seq: (["3", "1"] if seq in (1, 2) else ["3"]) for seq in range(1, 15)
    }
    assert bt_store.count_pool_combinations(ttt14_duplex, "ttt14") == 4

    # 3. ttt14 仅选 13 场 -> 拒绝建票，且不支持设胆
    ttt14_13 = {seq: ["3"] for seq in range(1, 14)}
    with pytest.raises(ValueError, match="14"):
        bt_store.require_pool_slip_creatable(ttt14_13, "ttt14")
    with pytest.raises(ValueError, match="胆"):
        bt_store.count_pool_combinations(ttt14_single, "ttt14", bankers=[1])

    # 4. pick9: 7 胆(单选) + 4 拖(单选)，共 11 场 -> C(4, 2) = 6 注
    pick9_11 = {seq: ["3"] for seq in range(1, 12)}
    bankers_7 = [1, 2, 3, 4, 5, 6, 7]
    assert bt_store.count_pool_combinations(pick9_11, "pick9", bankers=bankers_7) == 6
    expanded_6 = list(
        bt_store.iter_pool_selections(pick9_11, "pick9", bankers=bankers_7)
    )
    assert len(expanded_6) == 6
    assert all(
        set(bankers_7).issubset({int(item["match_seq"]) for item in comb})
        for comb in expanded_6
    )

    # 5. pick9: 将其中 1 个拖码(场8)改为双选 31 -> C(3,2)*1 + C(3,1)*2 = 9 注
    pick9_11_duplex = {seq: (["3", "1"] if seq == 8 else ["3"]) for seq in range(1, 12)}
    assert (
        bt_store.count_pool_combinations(pick9_11_duplex, "pick9", bankers=bankers_7)
        == 9
    )

    # 6. 边界：8 胆 + 3 拖单选 -> C(3, 1) = 3 注；9 胆或胆不在已选场次内 -> 拒绝
    assert (
        bt_store.count_pool_combinations(
            pick9_11, "pick9", bankers=[1, 2, 3, 4, 5, 6, 7, 8]
        )
        == 3
    )
    with pytest.raises(ValueError, match="8"):
        bt_store.count_pool_combinations(
            pick9_11, "pick9", bankers=[1, 2, 3, 4, 5, 6, 7, 8, 9]
        )
    with pytest.raises(ValueError, match="已选"):
        bt_store.count_pool_combinations(pick9_11, "pick9", bankers=[14])


def _seed_pool_period_with_fixtures(
    db_path: Path, period_no: str, *, market_code: str = "ttt14"
) -> tuple[int, list[int]]:
    conn = connect(db_path)
    migrate(conn)
    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    fids: list[int] = []
    matches: list[pool_store.PoolMatchInput] = []
    n_matches = 4 if market_code == "goals4" else 14
    biz_date = f"2026-12-{20 + (int(period_no) % 9):02d}"
    for seq in range(1, n_matches + 1):
        home_id = fx_store.upsert_team(conn, f"主队{period_no}_{seq}")
        away_id = fx_store.upsert_team(conn, f"客队{period_no}_{seq}")
        kickoff = f"{biz_date}T{10 + (seq % 10):02d}:00:00+00:00"
        fid = fx_store.upsert_fixture(
            conn,
            competition_id=comp_id,
            kickoff_utc=kickoff,
            home_team_id=home_id,
            away_team_id=away_id,
        )
        src_mid = f"{period_no}{seq:02d}"
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date=biz_date,
                code=f"周六{seq:03d}",
                source_match_id=src_mid,
            ),
        )
        for sel, price in (("h", 1.80), ("d", 3.50), ("a", 4.30)):
            fx_store.insert_odds_snapshot(
                conn,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code=sel,
                    source="sporttery",
                    odds=price,
                    captured_at="2026-12-26T10:00:00+00:00",
                    observed_at="2026-12-26T10:00:00+00:00",
                ),
            )
        fids.append(fid)
        matches.append(
            pool_store.PoolMatchInput(
                match_seq=seq,
                source_match_id=src_mid,
                league="英超",
                kickoff_utc=kickoff,
                home_team=f"主队{period_no}_{seq}",
                away_team=f"客队{period_no}_{seq}",
                euro_odds=(1.85, 3.45, 4.20),
            )
        )
    pid = pool_store.upsert_pool_period(
        conn, market_code, period_no, "2026-12-26T14:00:00+00:00"
    )
    pool_store.replace_pool_matches(conn, pid, matches)
    conn.commit()
    conn.close()
    return pid, fids


def test_ex_a3_and_ex_a9_api_bankers_awaiting_payout_and_settlement(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Seam 1: Ex-A3 API 预览/建票一致性 + Ex-A9 待补派彩、计税与无效场次闭环。"""
    db_path = tmp_path / "wc03_10.sqlite"
    pid_26030, fids_26030 = _seed_pool_period_with_fixtures(db_path, "26030")
    app = create_app(
        Settings(
            db_path=db_path,
            research_db_path=tmp_path / "research.sqlite",
            corpus_root=tmp_path / "corpus",
        )
    )
    client = TestClient(app)

    # --- Ex-A3: pick9 7胆 + 4拖(含1双选) 预览 == 落库 == 9注 ¥18.00 ---
    picks_11 = []
    for seq in range(1, 12):
        picks_11.append(
            {
                "match_seq": seq,
                "selection_code": "3",
                "fixture_id": fids_26030[seq - 1],
            }
        )
        if seq == 8:
            picks_11.append(
                {
                    "match_seq": seq,
                    "selection_code": "1",
                    "fixture_id": fids_26030[seq - 1],
                }
            )
    preview_resp = client.post(
        "/api/v1/pool-slips/preview",
        json={
            "market_code": "pick9",
            "stake_per_combination": 2.0,
            "picks": picks_11,
            "bankers": [1, 2, 3, 4, 5, 6, 7],
        },
    )
    assert preview_resp.status_code == 200, preview_resp.text
    assert preview_resp.json()["combination_count"] == 9
    assert preview_resp.json()["total_stake"] == 18.0

    # 9 个胆码 -> 400/422 拒绝
    bad_bankers = client.post(
        "/api/v1/pool-slips/preview",
        json={
            "market_code": "pick9",
            "stake_per_combination": 2.0,
            "picks": picks_11,
            "bankers": [1, 2, 3, 4, 5, 6, 7, 8, 9],
        },
    )
    assert bad_bankers.status_code in (400, 422)

    # --- Ex-A9: 第 26030 期 pick9 纸面池票（2 注复式，总投入 ¥4.00） ---
    ex_a9_picks = [
        {"match_seq": seq, "selection_code": "3", "fixture_id": fids_26030[seq - 1]}
        for seq in range(1, 10)
    ] + [{"match_seq": 9, "selection_code": "1", "fixture_id": fids_26030[8]}]
    create_resp = client.post(
        "/api/v1/pool-slips",
        json={
            "mode": "paper",
            "pool_period_id": pid_26030,
            "market_code": "pick9",
            "stake_per_combination": 2.0,
            "picks": ex_a9_picks,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    slip_created = create_resp.json()
    slip_id = slip_created["id"]
    assert slip_created["combination_count"] == 2
    assert slip_created["pool_stake_total"] == 4.0
    assert slip_created["pool_market_code"] == "pick9"
    assert slip_created["pool_period_no"] == "26030"
    assert slip_created["pool_settlement_status"] == "pending_results"

    # 录入 14 场官方赛果（全部主胜 2:0 -> 1 注 9/9 一等奖，1 注 8/9 未中奖）
    conn = connect(db_path)
    for fid in fids_26030:
        rs_store.upsert_draw_result(
            conn,
            DrawResultInput(
                fixture_id=fid,
                home_goals=2,
                away_goals=0,
                half_home_goals=1,
                half_away_goals=0,
                source="sporttery_official",
            ),
        )
    conn.commit()
    conn.close()

    # 赛果齐全但未录官方派彩奖金 -> 显式保持 awaiting_payout_tier（绝不按 ¥0/lost 结算）
    slips_before_payout = client.get("/api/v1/bet-slips").json()
    target_before = next(s for s in slips_before_payout if s["id"] == slip_id)
    assert target_before["pool_settlement_status"] == "awaiting_payout_tier"
    assert target_before["pool_net_payout"] is None

    # 录入第 26030 期 pick9 官方单注派彩 ¥12,000.00 -> 自动结算并计税 ¥2,400.00
    import_resp = client.post(
        "/api/v1/pool-states",
        json={
            "period_no": "26030",
            "market_code": "pick9",
            "first_prize": 12000.0,
            "source": "manual_official",
            "published_at": "2026-12-27T02:00:00Z",
        },
    )
    assert import_resp.status_code == 201, import_resp.text
    assert import_resp.json()["settled_slips"] == 1

    slips_after = client.get("/api/v1/bet-slips").json()
    settled = next(s for s in slips_after if s["id"] == slip_id)
    assert settled["pool_settlement_status"] == "settled"
    assert settled["pool_tier_hits"] == {"1": 1}
    assert settled["pool_gross_payout"] == 12000.0
    assert settled["pool_tax_withheld"] == 2400.0
    assert settled["pool_net_payout"] == 9600.0
    assert settled["pool_net_profit"] == 9596.0

    # 幂等重放：不重复产生修订或改动真金 Bankroll / HAD 前瞻验证分母
    replay_resp = client.post(
        "/api/v1/pool-states",
        json={
            "period_no": "26030",
            "market_code": "pick9",
            "first_prize": 12000.0,
            "source": "manual_official",
            "published_at": "2026-12-27T02:00:00Z",
        },
    )
    assert replay_resp.status_code == 201
    conn = connect(db_path)
    assert bt_store.list_bankroll_events(conn) == []
    assert bt_store.settled_purchased_bets(conn) == []
    conn.close()

    # --- Ex-A9 相邻边界 2: 延期取消无效场次（第14场无90分钟比分，官方公告标 void） ---
    pid_26031, fids_26031 = _seed_pool_period_with_fixtures(db_path, "26031")
    ttt14_picks = [
        {
            "match_seq": seq,
            "selection_code": ("0" if seq == 14 else "3"),
            "fixture_id": fids_26031[seq - 1],
        }
        for seq in range(1, 15)
    ]
    slip_31 = client.post(
        "/api/v1/pool-slips",
        json={
            "mode": "paper",
            "pool_period_id": pid_26031,
            "market_code": "ttt14",
            "stake_per_combination": 2.0,
            "picks": ttt14_picks,
        },
    ).json()
    conn = connect(db_path)
    for fid in fids_26031[:13]:  # 第 14 场延期无比分
        rs_store.upsert_draw_result(
            conn,
            DrawResultInput(
                fixture_id=fid,
                home_goals=1,
                away_goals=0,
                source="sporttery_official",
            ),
        )
    conn.commit()
    conn.close()

    void_import = client.post(
        "/api/v1/pool-states",
        json={
            "period_no": "26031",
            "market_code": "ttt14",
            "first_prize": 5000.0,
            "second_prize": 200.0,
            "void_match_seqs": [14],
            "source": "lottery_gov_notice",
            "published_at": "2026-12-27T03:00:00Z",
        },
    )
    assert void_import.status_code == 201, void_import.text
    settled_31 = next(
        s for s in client.get("/api/v1/bet-slips").json() if s["id"] == slip_31["id"]
    )
    assert settled_31["pool_settlement_status"] == "settled"
    assert settled_31["pool_tier_hits"] == {"1": 1}
    assert settled_31["pool_gross_payout"] == 5000.0
    assert settled_31["pool_tax_withheld"] == 0.0
    assert settled_31["pool_net_profit"] == 4998.0
    assert "void_wildcard_slots:1" in (settled_31["pool_settlement_notes"] or [])

    # --- 回归验证 (Correctness F2 & F9 + Spec a.2): 双中奖池票重放幂等与账户守恒 ---
    pid_26032, fids_26032 = _seed_pool_period_with_fixtures(db_path, "26032")
    pick9_9legs = [
        {"match_seq": seq, "selection_code": "3", "fixture_id": fids_26032[seq - 1]}
        for seq in range(1, 10)
    ]
    for _ in range(2):
        r_slip = client.post(
            "/api/v1/pool-slips",
            json={
                "mode": "paper",
                "pool_period_id": pid_26032,
                "market_code": "pick9",
                "stake_per_combination": 2.0,
                "picks": pick9_9legs,
            },
        )
        assert r_slip.status_code == 201, r_slip.text

    conn = connect(db_path)
    for fid in fids_26032:
        rs_store.upsert_draw_result(
            conn,
            DrawResultInput(
                fixture_id=fid,
                home_goals=2,
                away_goals=0,
                source="sporttery_official",
            ),
        )
    conn.commit()
    conn.close()

    # 两张票各中 ¥6,000（合计 ¥12,000 > ¥10,000，整组法定税额 ¥2,400）
    first_post = client.post(
        "/api/v1/pool-states",
        json={
            "period_no": "26032",
            "market_code": "pick9",
            "first_prize": 6000.0,
            "source": "official_bulletin",
        },
    )
    assert first_post.status_code == 201, first_post.text
    conn = connect(db_path)
    rev_count_before = int(
        conn.execute("SELECT COUNT(*) AS n FROM settlement_revisions").fetchone()["n"]
    )
    conn.close()

    # 幂等重放同一派彩请求：总扣税必须保持 ¥2,400（绝不翻倍成 ¥4,800），且修订表零新增
    second_post = client.post(
        "/api/v1/pool-states",
        json={
            "period_no": "26032",
            "market_code": "pick9",
            "first_prize": 6000.0,
            "source": "official_bulletin",
        },
    )
    assert second_post.status_code == 201, second_post.text
    slips_26032 = [
        s
        for s in client.get("/api/v1/bet-slips").json()
        if s.get("pool_period_no") == "26032"
    ]
    assert len(slips_26032) == 2
    total_tax_26032 = sum(float(s["pool_tax_withheld"] or 0.0) for s in slips_26032)
    assert total_tax_26032 == 2400.0
    conn = connect(db_path)
    rev_count_after = int(
        conn.execute("SELECT COUNT(*) AS n FROM settlement_revisions").fetchone()["n"]
    )
    conn.close()
    assert rev_count_after == rev_count_before

    # 纸面账户守恒：已结算池票退出浮仓并进盈亏/税额，且不污染独立暴露分母
    paper_face = client.get("/api/v1/paper-account").json()
    assert paper_face["floating_stake_pool"] == 0.0
    assert paper_face["independent_exposures_n"] == 0
    assert paper_face["tax_total"] == 4800.0  # 26030 期 2400 + 26032 期 2400
    pool_bucket = next(m for m in paper_face["per_market"] if m["market"] == "pool")
    assert pool_bucket["bets_n"] == 4

    # pick9 生成器与目标反推共享 ttt14 期次对阵，不报 404
    cold_p9 = client.post(
        "/api/v1/pool/cold-variants",
        json={"period_no": "26030", "market_code": "pick9", "coldness": 2},
    )
    assert cold_p9.status_code == 200, cold_p9.text
    assert len(cold_p9.json()["base"]["picks"]) == 9
    plan_p9 = client.post(
        "/api/v1/pool/target-plan",
        json={
            "period_no": "26030",
            "market_code": "pick9",
            "target_amount": 10000,
            "risk": "balanced",
        },
    )
    assert plan_p9.status_code == 200, plan_p9.text
