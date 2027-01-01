"""期末同输入隔离复算（quant-data-repair 票 06）：成员与指纹逐键对平，拿不准不结案。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from goalx_backend import cli, tasks
from goalx_backend.betting import frozen as fz
from goalx_backend.betting import store as bt
from goalx_backend.betting.bets import BetDraft, create_bet_with_legs
from goalx_backend.betting.settle import run_settlement
from goalx_backend.config import Settings
from goalx_backend.data import cutover_recompute as cr
from goalx_backend.data import fixtures as fx
from goalx_backend.data import identity_ledger, mapping, publications, quote_evidence
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.db import connect, current_version, migrate
from goalx_backend.evaluation import baseline_freeze as bf
from goalx_backend.models import (
    BetMode,
    DrawResultInput,
    LegInput,
    MatchCodeInput,
    SaleStatusInput,
    SnapshotInput,
    Tier,
)

BUSINESS_DATE = "2026-11-25"
THROUGH_DAY = "2026-11-26"
NOW = datetime(2026, 11, 27, 0, 50, tzinfo=UTC)  # 北京 11-27 08:50：11-26 已结束
KICKOFF = "2026-11-25T20:00:00+00:00"
CUTOFF = "2026-11-25T08:33:20+00:00"  # 北京 16:33:20（16:30 锚后）
T_CONFIRMED = "2026-11-24T11:00:00+00:00"
QUOTE_AT = "2026-11-25T08:30:00+00:00"  # 体彩报价的本机观测时刻（锚前）
JC = {"h": 2.1, "d": 3.3, "a": 3.4}
EU_ROW = ("2026-11-25 02:30:06+00", 2.30, 3.40, 3.10)  # 锚前收到、锚前已发布进 Silver
LATE_ROW = ("2026-11-25 08:30:28+00", 1.95, 3.90, 4.40)  # 锚前收到、锚后才发布进 Silver
EARLY_ISO, LATE_ISO = "2026-11-25T02:30:06+00:00", "2026-11-25T08:30:28+00:00"
PLACED_AT = "2026-11-25T06:00:00+00:00"
#: 覆盖本期的身份隔离重建报告（对平、无降级）
REBUILD_OK = {"through_day": THROUGH_DAY, "consistent": True, "degraded": []}
PUBLISHED = (
    publications.SRCT_REMAT_DATASET,
    publications.IDENTITY_DATASET,
    publications.GOLD_DATASET,
    publications.JC_SILVER_DATASET,
    publications.HHAD_GOLD_DATASET,
)


# ---------------------------------------------------------------------------
# 纯逻辑：逐键三态、漂移、降级、状态
# ---------------------------------------------------------------------------


def test_judge_layer_names_mismatches_and_unresolvable_keys() -> None:
    """逐键三态：两侧相等=对平；都有值但不等（或只在一侧）=不符，两侧值并列；
    重算侧没有值或被点名=无法复算（带原因）；对平的键只计数。"""
    layer = cr.judge_layer(
        "price",
        recorded={"a": (2.1, 3.3, 3.4), "b": (9.9, 9.9, 9.9), "c": (1.0, 1.0, 1.0)},
        recomputed={
            "a": (2.1, 3.3, 3.4),
            "b": (2.0, 3.2, 3.6),
            "c": (1.0, 1.0, 1.0),  # 点名不作数：即使重算侧有值
            "d": (5.0, 5.0, 5.0),  # 只在重算侧
        },
        reasons={"c": "输入已降级"},
        fingerprints={"anchor_ref": {"srct:1x2:177": 2, "None": 1}},
    )
    assert (layer.matched, layer.mismatched, layer.unresolvable) == (1, 2, 1)
    payload = layer.to_dict()
    assert [item["key"] for item in payload["mismatches"]] == ["b", "d"]
    assert payload["mismatches"][0] == {
        "key": "b",
        "recorded": (9.9, 9.9, 9.9),
        "recomputed": (2.0, 3.2, 3.6),
    }
    assert payload["unresolvable_keys"] == [
        {"key": "c", "reason": "输入已降级", "recorded": (1.0, 1.0, 1.0)}
    ]
    assert payload["unresolvable_by_reason"] == {"输入已降级": 1}
    assert payload["fingerprints"] == {"anchor_ref": {"None": 1, "srct:1x2:177": 2}}
    assert json.dumps(payload, ensure_ascii=False)  # 可落盘


def test_unresolvable_defaults_to_not_recomputed() -> None:
    """重算侧没有值又没点名原因=无法复算，原因记 not_recomputed（不读成对平或缺键）。"""
    layer = cr.judge_layer("identity", recorded={"k": "S"}, recomputed={})
    (result,) = layer.keys
    assert (result.verdict, result.reason, result.recomputed) == (
        cr.UNRESOLVABLE,
        cr.NOT_RECOMPUTED,
        None,
    )


def _clean_layers() -> list[cr.LayerResult]:
    return [
        cr.judge_layer(name, {"k": 1}, {"k": 1})
        for name in ("identity", "price", "decision")
    ]


def _report(**overrides: Any) -> cr.CutoverReport:
    facts: dict[str, Any] = {
        "through_day": THROUGH_DAY,
        "generated_at": NOW.isoformat(),
        "inputs": [cr.InputVersion("gold", "49359")],
        "layers": _clean_layers(),
        "key_inputs": {"k": {"gold": "49359"}},
    }
    facts.update(overrides)
    return cr.build_report(**facts)


def test_status_is_matched_only_when_nothing_is_outstanding() -> None:
    """三层全对平、无漂移无降级无缺口=matched；任一环拿不准都是 unresolved——
    不符、无法复算、输入漂移、输入降级、没有可复用重建入口的层，逐项具名。"""
    clean = _report()
    assert (clean.status, clean.members_matched) == (cr.STATUS_MATCHED, True)
    broken = [
        cr.judge_layer("identity", {"k": 1}, {"k": 2}),
        *_clean_layers()[1:],
    ]
    mismatch = _report(layers=broken)
    assert (mismatch.status, mismatch.members_matched) == (cr.STATUS_UNRESOLVED, False)
    assert mismatch.layers["identity"].mismatched == 1
    lost = _report(
        layers=[cr.judge_layer("price", {"k": 1}, {}), *_clean_layers()[::2]]
    )
    assert (lost.status, lost.layers["price"].unresolvable) == (cr.STATUS_UNRESOLVED, 1)
    drifted = _report(key_inputs={"k": {"gold": "49300"}})
    assert (drifted.status, drifted.members_matched) == (cr.STATUS_UNRESOLVED, False)
    assert drifted.drifted_inputs == {"gold": ["k"]}
    degraded = _report(inputs=[cr.InputVersion("gold", None)])
    assert degraded.degraded_inputs == ["gold: 此刻读不到版本"]
    assert (degraded.status, degraded.members_matched) == (cr.STATUS_UNRESOLVED, False)
    gaps = _report(not_recomputed=["training: 训练未在隔离库重跑"])
    # 成员与指纹对平，但没真算的层在册：保持未结案，缺口具名
    assert (gaps.status, gaps.members_matched) == (cr.STATUS_UNRESOLVED, True)
    assert gaps.not_recomputed == ["training: 训练未在隔离库重跑"]


def test_drift_needs_both_versions_and_unreadable_inputs_are_degraded() -> None:
    """键记录了版本且与此刻不同才是漂移；键没记录版本的不作声明；此刻读不到版本
    归降级（不与漂移重复计）；键记录了版本而本次根本没取这项输入=也降级。"""
    drifted = cr.drifted_inputs(
        {"k1": {"silver": "v1"}, "k2": {"silver": None}, "k3": {"silver": "v2"}},
        {"silver": "v2", "absent": None},
    )
    assert drifted == {"silver": ["k1"]}  # k2 没记录、k3 同版：都不算
    report = _report(
        inputs=[cr.InputVersion("silver", None), cr.InputVersion("rule", "v1")],
        key_inputs={"k": {"silver": "v1", "rule": "v0", "extra": "e1"}},
    )
    assert report.drifted_inputs == {"rule": ["k"]}
    assert report.degraded_inputs == [
        "silver: 此刻读不到版本",
        "extra: 键记录了版本而本次没取到此刻版本",
    ]


def test_publication_versions_skip_per_attempt_keys() -> None:
    """发布账指纹：每次尝试都变的键（下一可运行时点/最近运行时刻/读新增计数）不进版本
    ——同输入的 noop 与前一拍版本相同；输入换了或没建成才变。"""
    bridge = {
        "face_version": "jc_srct_catalog_v8",
        "built_at": "2026-11-26T05:15:35+00:00",
    }
    versions = cr.publication_versions(
        {
            publications.IDENTITY_DATASET: {
                "status": "built",
                "ran_at": "2026-11-26T05:15:40+00:00",
                "inputs": {**bridge, "last_run_at": "b", "next_run_at": "n2", "new": 0},
            },
            publications.GOLD_DATASET: {
                "status": "deferred",
                "ran_at": "2026-11-26T00:40:00+00:00",
                "inputs": {"next_run_at": "n"},
            },
        }
    )
    assert [(item.name, item.version_key) for item in versions] == [
        (
            cr.publication_input_name(publications.IDENTITY_DATASET),
            "built|" + json.dumps(bridge, sort_keys=True),
        ),
        (
            cr.publication_input_name(publications.GOLD_DATASET),
            "deferred|{}",
        ),
    ]
    again = cr.publication_versions(
        {
            publications.IDENTITY_DATASET: {
                "status": "built",
                "inputs": {
                    **bridge,
                    "last_run_at": "c",
                    "next_run_at": "n3",
                    "reads": 7,
                },
            }
        }
    )
    assert again[0].version_key == versions[0].version_key


def test_drift_reasons_name_the_inputs_and_keep_the_recompute_apart() -> None:
    """漂移的键：点名漂移的输入；重算值留在键上另列 drifted（与同输入下的
    mismatches 分开），判定仍是无法复算；没留重算值的无法复算键不出 drifted。"""
    reasons = cr.reasons_from_drift({"gold": ["k1", "k2"], "impl": ["k1"]})
    assert set(reasons) == {"k1", "k2"}
    assert reasons["k1"] == cr.drift_reason(["gold", "impl"])
    assert reasons["k2"] == cr.drift_reason(["gold"])
    assert reasons["k1"].startswith(cr.DRIFT_PREFIX)
    assert "gold、impl" in reasons["k1"]
    layer = cr.judge_layer(
        "price", {"k1": 1, "k2": 2}, {"k1": 9, "k2": 2}, reasons=reasons
    )
    payload = layer.to_dict()
    assert (layer.matched, layer.mismatched, layer.unresolvable) == (0, 0, 2)
    assert payload["mismatches"] == []
    assert payload["drifted"] == {
        "keys": 2,
        "different": 1,
        "sample": [{"key": "k1", "recorded": 1, "recomputed": 9}],
    }
    # 留了重算值的键不逐键铺开（归 drifted），重算侧没有值的才逐键列
    assert payload["unresolvable_keys"] == []
    absent = cr.judge_layer(
        "price", {"k1": 1, "k2": 2}, {"k1": 9}, reasons=reasons
    ).to_dict()
    assert absent["unresolvable_keys"] == [
        {"key": "k2", "reason": reasons["k2"], "recorded": 2}
    ]
    assert absent["drifted"]["keys"] == 1
    assert "drifted" not in cr.judge_layer("price", {"k": 1}, {}).to_dict()
    # drifted.sample 有上限、计数恒为全量
    many = cr.judge_layer(
        "price",
        {f"k{i}": i for i in range(cr.DIFF_SAMPLE + 5)},
        {f"k{i}": i + 1000 for i in range(cr.DIFF_SAMPLE + 5)},
        reasons=dict.fromkeys([f"k{i}" for i in range(cr.DIFF_SAMPLE + 5)], "漂移"),
    ).to_dict()["drifted"]
    assert (many["keys"], many["different"]) == (cr.DIFF_SAMPLE + 5,) * 2
    assert len(many["sample"]) == cr.DIFF_SAMPLE


def test_closure_blockers_name_what_holds_the_report_open() -> None:
    """结案门用的阻断项摘要：逐层的不符/无法复算计数、漂移与降级的输入、没真算
    的层；对平的报告为空；坏形不炸。"""
    report = _report(
        layers=[cr.judge_layer("identity", {"k": 1}, {"k": 2}), *_clean_layers()[1:]],
        key_inputs={"k": {"gold": "old"}},
        degraded_inputs=["silver: 此刻读不到版本"],
        not_recomputed=["training: 未在隔离库重跑"],
    ).to_dict()
    assert cr.closure_blockers(report) == [
        "identity: 不符 1、无法复算 0",
        "漂移输入 gold: 1 键",
        "降级输入: silver: 此刻读不到版本",
        "未复算: training: 未在隔离库重跑",
    ]
    assert cr.closure_blockers(_report().to_dict()) == []
    assert cr.closure_blockers({"layers": "坏形", "drifted_inputs": None}) == []


def test_tally_buckets_verdicts_by_each_members_decision_time() -> None:
    """按时刻的分布：成员各按自己的决策时刻分桶，每桶条数与对平/不符/无法复算
    计数；没有时刻的键不计。窗外的成员只进 out_of_window，不拦结案。"""
    layer = cr.judge_layer(
        "price", {"a": 1, "b": 1, "c": 1}, {"a": 1, "b": 2, "c": 9}, reasons={"c": "x"}
    )
    assert cr.tally(layer, {"a": "t2", "b": "t1", "c": "t1", "zz": "t0"}) == {
        "t1": {"rows": 2, "matched": 0, "mismatched": 1, "unresolvable": 1},
        "t2": {"rows": 1, "matched": 1, "mismatched": 0, "unresolvable": 0},
    }
    outside = {
        "2026-10-20": {"rows": 3, "matched": 1, "mismatched": 2, "unresolvable": 0}
    }
    report = _report(
        window={"start": "2026-11-30"}, out_of_window={"backtest_predictions": outside}
    )
    payload = report.to_dict()
    assert (payload["window"], payload["out_of_window"]) == (
        {"start": "2026-11-30"},
        {"backtest_predictions": outside},
    )
    assert (report.status, cr.closure_blockers(payload)) == (cr.STATUS_MATCHED, [])
    assert _report().to_dict()["out_of_window"] == {}


def test_report_carries_how_the_layers_were_run_without_affecting_the_status() -> None:
    """details 只留痕（重跑的 run、耗时、范围、内存峰值）不参与判定。"""
    report = _report(details={"backtest_rerun": {"seconds": 612.3, "scope": "full"}})
    assert report.status == cr.STATUS_MATCHED
    assert report.to_dict()["details"] == {
        "backtest_rerun": {"seconds": 612.3, "scope": "full"}
    }
    assert _report().to_dict()["details"] == {}


def test_report_to_dict_keeps_counts_full_and_samples_drift() -> None:
    """落盘形：drifted_inputs 每项带全量键数与样例；JSON 可序列化。"""
    keys = [f"k{i:03d}" for i in range(60)]
    report = _report(key_inputs={key: {"gold": "old"} for key in keys})
    payload = json.loads(json.dumps(report.to_dict(), ensure_ascii=False))
    assert payload["schema_version"] == cr.REPORT_VERSION
    assert payload["inputs"] == [{"name": "gold", "version_key": "49359"}]
    assert payload["drifted_inputs"]["gold"]["keys"] == 60
    assert len(payload["drifted_inputs"]["gold"]["sample"]) == cr.DRIFT_SAMPLE
    assert payload["layers"]["decision"]["matched"] == 1


# ---------------------------------------------------------------------------
# 任务级：临时运行面库 + 既有读口重取
# ---------------------------------------------------------------------------


def _bridge(
    sids: dict[str, list[tuple[str, float, float, float]]],
) -> duckdb.DuckDBPyConnection:
    """内存 Silver：各 sid 的逐书 1x2 变价（两本书同价，共识=该价）。

    带 ``kickoff`` 列——原件信封查找的 Silver 探针要读它（开球拿不到按没有重放）。
    """
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " market VARCHAR, published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,"
        " source_order INTEGER, odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,"
        " kickoff TIMESTAMP)"
    )
    for sid, rows in sids.items():
        for at, home, draw, away in rows:
            for book in (quote_evidence.SRCT_PINNACLE_BOOK, "srct:1x2:8"):
                con.execute(
                    "INSERT INTO odds_change_event VALUES (?, ?, ?, ?::TIMESTAMPTZ,"
                    " ?::TIMESTAMPTZ, 1, ?, ?, ?, ?::TIMESTAMP)",
                    [
                        sid,
                        book,
                        quote_evidence.SRCT_MARKET,
                        at,
                        at,
                        home,
                        draw,
                        away,
                        "2026-11-25 20:00:00",
                    ],
                )
    return con


def _seed(
    db: sqlite3.Connection, count: int = 3, *, confirmed_at: str | None = T_CONFIRMED
) -> list[int]:
    """竞彩场（业务日 11-25）：已确认的链 + 锚前的体彩三向报价 + 在售状态。"""
    competition = fx.upsert_competition(db, "英超", tier=Tier.TIER1)
    ids: list[int] = []
    for n in range(count):
        fid = fx.upsert_fixture(
            db,
            competition,
            KICKOFF,
            fx.upsert_team(db, f"主队{n}"),
            fx.upsert_team(db, f"客队{n}"),
        )
        fx.upsert_match_code(
            db,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date=BUSINESS_DATE,
                code=f"周三{n:03d}",
            ),
        )
        if confirmed_at is not None:
            mapping.link_fixture_sid(
                db, fid, f"S{n}", method="manual", now=confirmed_at
            )
        for sel, odds in JC.items():
            fx.insert_odds_snapshot(
                db,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code=sel,
                    source="sporttery",
                    odds=odds,
                    captured_at=QUOTE_AT,
                    observed_at=QUOTE_AT,
                ),
            )
        fx.append_sale_status(
            db,
            SaleStatusInput(
                fixture_id=fid,
                market_code="had",
                sale_state="on_sale",
                single_eligible=True,
                observed_at=QUOTE_AT,
            ),
        )
        ids.append(fid)
    db.commit()
    return ids


def _freeze(db: sqlite3.Connection, sids: list[str], **kwargs: Any) -> None:
    """16:30 锚冻结：体彩三向 + 欧赔共识（带证据）。"""
    bridge = _bridge({sid: [EU_ROW] for sid in sids})
    try:
        stats = bf.freeze_anchor_baselines(
            db,
            anchor_label="16:30",
            cutoff_at=CUTOFF,
            business_date=BUSINESS_DATE,
            duck_con=bridge,
            **kwargs,
        )
    finally:
        bridge.close()
    # 体彩三向按业务日全场冻结（可能多于给了欧赔行的场）；欧赔共识逐场
    assert stats.jc_frozen >= len(sids)
    assert stats.eu_frozen == len(sids)


def _publish(db: sqlite3.Connection, *missing: str) -> None:
    """发布账里该有的五个数据集各记一次建成（点名缺的=没有发布账）。"""
    for dataset in PUBLISHED:
        if dataset not in missing:
            publications.record_publication(
                db, dataset, status="built", inputs={"built_at": T_CONFIRMED}
            )


def _freeze_decisions(db: sqlite3.Connection, fids: list[int]) -> None:
    """漏斗明细直写后冻结（走真实写口）：两场合格（一场 would_bet）、一场 L5 流失。"""
    rows = [
        (fids[0], 5, None, (3.0, 3.3, 3.5), (0.49, 0.30, 0.21)),  # h：3.0×0.49−1>0
        (fids[1], 5, None, (2.1, 3.3, 3.4), (0.30, 0.30, 0.30)),
        (fids[2], 4, "l5_single_ineligible", (2.0, 3.3, 3.5), (0.40, 0.30, 0.30)),
    ]
    for fid, level, loss, odds, sharp in rows:
        proxy = tuple(round(o * p - 1.0, 4) for o, p in zip(odds, sharp, strict=True))
        db.execute(
            "INSERT INTO funnel_fixture_days (business_date, fixture_id, as_of,"
            " level_reached, loss_reason, jc_odds_h, jc_odds_d, jc_odds_a,"
            " p_sharp_h, p_sharp_d, p_sharp_a,"
            " value_proxy_h, value_proxy_d, value_proxy_a)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (BUSINESS_DATE, fid, QUOTE_AT, level, loss, *odds, *sharp, *proxy),
        )
    db.commit()
    report = fz.record_frozen_decisions(db, business_date=BUSINESS_DATE)
    assert report.n_cards == 9


def _paper_bet(db: sqlite3.Connection, fid: int) -> int:
    """已购纸面注（单关 h @2.0，10 注），建注时刻钉在封账期内。"""
    bet = create_bet_with_legs(
        db,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10,
            legs=[
                LegInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
        ),
    )
    bt.attach_bets_to_slip(db, bt.create_slip(db, BetMode.PAPER), [bet], PLACED_AT)
    db.commit()
    return bet


def _settled_bet(db: sqlite3.Connection, fid: int) -> int:
    bet = _paper_bet(db, fid)
    import_draw_results(
        db, [DrawResultInput(fixture_id=fid, home_goals=1, away_goals=0)]
    )
    run_settlement(db)
    return bet


def _eu_key(fid: int) -> str:
    return cr.key_of("eu_consensus", fid, "16:30", BUSINESS_DATE)


def _audit(db: sqlite3.Connection, **kwargs: Any) -> cr.CutoverReport:
    kwargs.setdefault("identity_rebuild", REBUILD_OK)
    return tasks.cutover_recompute_audit(db, through_day=THROUGH_DAY, now=NOW, **kwargs)


def _members(db: sqlite3.Connection, count: int = 3, *missing: str) -> list[int]:
    """生产形态：三场冻结基准 + 九张冻结卡 + 一注已结算的已购纸面注；发布账
    齐全（``missing``=点名没有发布账的数据集）。"""
    fids = _seed(db, count)
    _freeze(db, [f"S{n}" for n in range(3)])
    _freeze_decisions(db, fids)
    _settled_bet(db, fids[0])
    _publish(db, *missing)
    return fids


def test_members_match_but_named_gaps_keep_the_period_unresolved(
    db: sqlite3.Connection,
) -> None:
    """全对平：身份、价格（含可购状态）、决策（冻结规则重走 + 纸面注结算重投影）逐键
    与账上一致，无漂移无降级=成员与指纹对平。但训练/回测等层没有可复用的重建入口，
    在 not_recomputed 具名——状态保持 unresolved，不伪造对平。"""
    fids = _members(db)
    report = _audit(db)
    assert (report.status, report.members_matched) == (cr.STATUS_UNRESOLVED, True)
    assert (report.drifted_inputs, report.degraded_inputs) == ({}, [])
    assert list(report.layers) == ["identity", "price", "decision"]
    identity, price, decision = report.layers.values()
    assert (identity.matched, identity.mismatched, identity.unresolvable) == (3, 0, 0)
    assert (price.matched, price.mismatched, price.unresolvable) == (6, 0, 0)  # 两来源
    assert (decision.matched, decision.mismatched, decision.unresolvable) == (10, 0, 0)
    # 成员键记录的输入引用汇总留痕（对平的键不逐个列）
    assert identity.fingerprints == {"identity_state": {"confirmed": 3}}
    assert price.fingerprints == {
        "anchor_label": {"16:30": 6},
        "silver_built_at": {"null": 3},  # 冻结时没供 Silver 构建戳
    }
    assert decision.fingerprints["rule_version"] == {fz.RULE_VERSION: 9}
    assert any(item.startswith("training") for item in report.not_recomputed)
    assert any(item.startswith("backtest") for item in report.not_recomputed)
    assert any(item.startswith("strategy_query") for item in report.not_recomputed)
    inputs = {item.name: item.version_key for item in report.inputs}
    assert inputs["run_db_schema"] == str(current_version(db))
    assert inputs["rule:frozen_decisions"] == fz.RULE_VERSION
    assert set(PUBLISHED) == {
        name.removeprefix("publication:")
        for name in inputs
        if name.startswith("publication:")
    }
    # 账上成员 untouched：审计全程只读
    assert (
        db.execute("SELECT count(*) FROM market_baseline_snapshots").fetchone()[0] == 6
    )
    assert {
        row[0] for row in db.execute("SELECT fixture_id FROM frozen_decisions")
    } == set(fids)


def test_identity_mismatch_lists_both_sides(db: sqlite3.Connection) -> None:
    """身份不符：账上记的冻结时身份与按锚时点重取的不同——unresolved，逐键列两侧值。"""
    fids = _members(db)
    evidence = json.loads(
        db.execute(
            "SELECT evidence FROM market_baseline_snapshots"
            " WHERE fixture_id = ? AND source = 'eu_consensus'",
            (fids[0],),
        ).fetchone()[0]
    )
    evidence["sid"] = "GHOST"  # 生产账被改坏
    db.execute(
        "UPDATE market_baseline_snapshots SET evidence = ?"
        " WHERE fixture_id = ? AND source = 'eu_consensus'",
        (json.dumps(evidence), fids[0]),
    )
    db.commit()
    report = _audit(db)
    assert (report.status, report.members_matched) == (cr.STATUS_UNRESOLVED, False)
    identity = report.layers["identity"]
    assert (identity.matched, identity.mismatched) == (2, 1)
    (item,) = identity.to_dict()["mismatches"]
    assert item["key"] == cr.key_of(fids[0], CUTOFF)
    assert item["recorded"]["sid"] == "GHOST"
    assert item["recomputed"] == {
        "sid": "S0",
        "state": "confirmed",
        "confirmed_at": T_CONFIRMED,
    }


def test_price_and_availability_mismatch_list_both_sides(
    db: sqlite3.Connection,
) -> None:
    """价格不符：冻结的体彩三向被改坏——按截止时刻重取的值并列给出，unresolved。"""
    fids = _members(db)
    frozen = json.loads(
        db.execute(
            "SELECT prices FROM market_baseline_snapshots"
            " WHERE fixture_id = ? AND source = 'jc_official'",
            (fids[1],),
        ).fetchone()[0]
    )
    frozen["h"] = 9.9
    db.execute(
        "UPDATE market_baseline_snapshots SET prices = ?, sale_state = 'not_on_sale'"
        " WHERE fixture_id = ? AND source = 'jc_official'",
        (json.dumps(frozen), fids[1]),
    )
    db.commit()
    report = _audit(db)
    price = report.layers["price"]
    assert (price.matched, price.mismatched) == (5, 1)
    (item,) = price.to_dict()["mismatches"]
    assert item["key"] == cr.key_of("jc_official", fids[1], "16:30", BUSINESS_DATE)
    assert item["recorded"] == {"prices": frozen, "sale_state": "not_on_sale"}
    assert item["recomputed"] == {"prices": JC, "sale_state": "on_sale"}
    assert report.status == cr.STATUS_UNRESOLVED


def test_input_drift_is_named_and_keeps_the_period_unresolved(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """输入漂移：键记录的输入版本 ≠ 此刻盘上的版本（欧赔 Silver 已重建、冻结规则已
    升版）——drifted_inputs 具名到键，unresolved。"""
    fids = _seed(db, 4)
    _freeze(db, ["S0", "S1", "S2"], silver_built_at="2026-11-25T02:31:00+00:00")
    _freeze_decisions(db, fids)
    db.execute(  # 旧规则版本冻结的一张卡
        "INSERT INTO frozen_decisions (business_date, fixture_id, selection_code,"
        " decision, reason_code, rule_version, as_of, odds, p_sharp, value_proxy)"
        " VALUES (?, ?, 'h', 'not', 'below_threshold', 'frozen-v0', ?, 2.0, 0.3, -0.4)",
        (BUSINESS_DATE, fids[3], QUOTE_AT),
    )
    db.commit()
    _publish(db)
    root = tmp_path / "corpus"
    _write_metas(root, srct_odds_built_at="2026-11-26T02:31:00+00:00")
    monkeypatch.setattr(
        tasks.corpus_duckdb,
        "connect_lockfree",
        lambda _s, **_kw: _bridge({"S0": [EU_ROW]}),
    )
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=root)
    report = _audit(db, settings=settings)
    assert report.drifted_inputs == {
        tasks._INPUT_SILVER_SRCT_ODDS: sorted(_eu_key(fid) for fid in fids[:3]),
        tasks._INPUT_RULE_FROZEN: [cr.key_of("frozen", BUSINESS_DATE, fids[3], "h")],
    }
    assert (report.degraded_inputs, report.members_matched, report.status) == (
        [],
        False,
        cr.STATUS_UNRESOLVED,
    )
    assert (
        report.to_dict()["drifted_inputs"][tasks._INPUT_SILVER_SRCT_ODDS]["keys"] == 3
    )


def test_degraded_input_keeps_the_period_unresolved(db: sqlite3.Connection) -> None:
    """输入降级：该有的发布账（Gold）没有——此刻读不到版本的输入具名，unresolved。"""
    _members(db, 3, publications.GOLD_DATASET)
    report = _audit(db)
    assert report.degraded_inputs == [
        cr.publication_input_name(publications.GOLD_DATASET) + ": 此刻读不到版本"
    ]
    assert (report.members_matched, report.status) == (False, cr.STATUS_UNRESOLVED)


def test_legacy_rows_without_recorded_inputs_are_unresolvable(
    db: sqlite3.Connection,
) -> None:
    """无法复算具名：v75 前的欧赔冻结行没有证据列——冻结时读到的身份/报价无从按记录
    重算（没接语料侧），不读成对平也不硬判不符。"""
    _members(db)
    db.execute("UPDATE market_baseline_snapshots SET evidence = NULL")
    db.commit()
    report = _audit(db)
    assert (report.members_matched, report.status) == (False, cr.STATUS_UNRESOLVED)
    identity = report.layers["identity"].to_dict()
    assert identity["unresolvable_by_reason"] == {
        "旧行未记录冻结时读到的身份（证据列 v75 才有）": 3
    }
    price = report.layers["price"].to_dict()
    assert price["matched"] == 3  # 体彩三向照常对平
    assert sum(price["unresolvable_by_reason"].values()) == 3
    assert all(key.startswith("旧行未记录") for key in price["unresolvable_by_reason"])


def test_bet_settlement_is_reprojected_and_pool_bets_are_named(
    db: sqlite3.Connection,
) -> None:
    """已购纸面注按当前赛果重投影结算：对平；账上派彩被改坏=不符（两侧值并列）；
    池票是另一套引擎——点名无法复算，不冒充对平。"""
    fids = _seed(db, 2)
    _freeze(db, ["S0", "S1"])
    bet = _settled_bet(db, fids[0])
    pool = _paper_bet(db, fids[1])
    db.execute("UPDATE bets SET market_kind = 'pool' WHERE id = ?", (pool,))
    _publish(db)
    clean = _audit(db).layers["decision"]
    assert (clean.matched, clean.mismatched, clean.unresolvable) == (1, 0, 1)
    (named,) = clean.to_dict()["unresolvable_keys"]
    assert named["key"] == cr.key_of("bet", pool)
    assert "池票" in str(named["reason"])
    db.execute("UPDATE bets SET payout_cents = payout_cents + 100 WHERE id = ?", (bet,))
    db.commit()
    broken = _audit(db).layers["decision"]
    assert (broken.matched, broken.mismatched) == (0, 1)
    (item,) = broken.to_dict()["mismatches"]
    assert item["key"] == cr.key_of("bet", bet)
    assert item["recorded"] == {"status": "won", "payout": 21.0}
    assert item["recomputed"] == {"status": "won", "payout": 20.0}


def test_members_are_taken_through_the_closed_day(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    """成员截至 through_day（含）：封账日之后的纸面注不入成员；报告 JSON 落盘可读。"""
    fids = _seed(db, 1)
    _freeze(db, ["S0"])
    _paper_bet(db, fids[0])
    late = create_bet_with_legs(
        db,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10,
            legs=[
                LegInput(
                    fixture_id=fids[0],
                    market_code="had",
                    selection_code="d",
                    locked_odds=3.0,
                )
            ],
        ),
    )
    bt.attach_bets_to_slip(
        db, bt.create_slip(db, BetMode.PAPER), [late], "2026-11-27T06:00:00+00:00"
    )
    _publish(db)
    out = tmp_path / "reports" / "cutover.json"
    report = _audit(db, out_path=out)
    assert report.layers["decision"].fingerprints["strategy_version"] == {"null": 1}
    stored = json.loads(out.read_text(encoding="utf-8"))
    assert stored["through_day"] == THROUGH_DAY
    assert stored["layers"]["decision"]["matched"] == 1
    assert bf.frozen_rows(db, through_day="2026-11-24") == []  # 读口按业务日截至


@pytest.mark.parametrize(
    ("through_day", "message"),
    [
        ("2026-11-27", "北京时还没结束"),  # NOW 的北京当日，尚未结束
        ("2026-1-1", "不是日期"),
        ("20261126", "不是日期"),
    ],
)
def test_through_day_must_be_a_closed_beijing_day(
    db: sqlite3.Connection, through_day: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        tasks.cutover_recompute_audit(db, through_day=through_day, now=NOW)


def test_identity_isolated_rebuild_report_is_reused(
    db: sqlite3.Connection,
) -> None:
    """身份面的隔离全量重建复用 identity-recompute 的报告：不一致=身份层不符（两侧值
    并列）；有面降级=降级输入；报告早于本期或没有报告=具名缺口。"""
    _members(db)
    inconsistent = _audit(
        db,
        identity_rebuild={
            "through_day": THROUGH_DAY,
            "consistent": False,
            "degraded": ["catalog: bronze missing"],
            "run_links_and_strategy_reads": {"different": 2},
            "catalog": {"different": 1},
        },
    )
    (item,) = inconsistent.layers["identity"].to_dict()["mismatches"]
    assert item == {
        "key": "isolated_rebuild",
        "recorded": "隔离重建与生产一致",
        "recomputed": "运行面链不符 2 个、目录不符 1 个",
    }
    assert inconsistent.degraded_inputs == [
        "identity_isolated_rebuild: catalog: bronze missing"
    ]
    stale = _audit(
        db, identity_rebuild={"through_day": "2026-11-25", "consistent": True}
    )
    assert stale.not_recomputed[-1] == (
        "identity_isolated_rebuild: 报告截至 2026-11-25，未覆盖到 " + THROUGH_DAY
    )
    missing = _audit(db, identity_rebuild=None, settings=None)
    assert missing.not_recomputed[-1].startswith(
        "identity_isolated_rebuild: 没有期末隔离复算报告"
    )


def _freeze_six_reason_paths(db: sqlite3.Connection) -> list[int]:
    """六场冻结成 18 张卡：五条原因路径（合格/门槛/不可购/陈旧/估值空）都在。"""
    fids = _seed(db, 6)
    _freeze_decisions(db, fids[:3])
    # 再补三条流失路径：L3 报价陈旧、漏斗级估值空（L4 止步）、合格场估值面空
    for fid, level, loss, odds, sharp in (
        (fids[3], 3, "l3_anchor_stale", (2.0, 3.3, 3.5), (0.4, 0.3, 0.3)),
        (fids[4], 4, None, (2.0, 3.3, 3.5), (0.4, 0.3, 0.3)),
        (fids[5], 5, None, (2.0, 3.3, 3.5), (None, None, None)),
    ):
        proxy = tuple(
            None if p is None else round(o * p - 1.0, 4)
            for o, p in zip(odds, sharp, strict=True)
        )
        db.execute(
            "INSERT INTO funnel_fixture_days (business_date, fixture_id, as_of,"
            " level_reached, loss_reason, jc_odds_h, jc_odds_d, jc_odds_a,"
            " p_sharp_h, p_sharp_d, p_sharp_a,"
            " value_proxy_h, value_proxy_d, value_proxy_a)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (BUSINESS_DATE, fid, QUOTE_AT, level, loss, *odds, *sharp, *proxy),
        )
    db.commit()
    assert fz.record_frozen_decisions(db, business_date=BUSINESS_DATE).n_cards == 18
    return fids


def test_decision_replay_mirrors_the_frozen_writer(db: sqlite3.Connection) -> None:
    """重走冻结规则与落账同一条规则：真实写口落下的每一张卡（五条原因路径），拿
    账上的输入重算都得回账上的 (决策, 原因码, 价值代理)；输入不足时如实说重算不了。"""
    _freeze_six_reason_paths(db)
    rows = fz.frozen_decision_rows(db, through_day=BUSINESS_DATE)
    assert len(rows) == 18
    assert fz.frozen_decision_rows(db, through_day="2026-11-24") == []
    for row in rows:
        replayed = fz.decision_from_inputs(
            row["reason_code"], row["value_proxy"], row["odds"], row["p_sharp"]
        )
        assert replayed == (row["decision"], row["reason_code"], row["value_proxy"])
    assert {row["reason_code"] for row in rows} == {
        "would_bet",
        "below_threshold",
        "ineligible",
        "stale_quote",
        "no_edge",
    }
    assert fz.decision_from_inputs("would_bet", 0.47, None, 0.49) is None
    assert fz.decision_from_inputs("mystery", 0.47, 3.0, 0.49) is None


def test_decision_from_valuation_mirrors_the_frozen_writer(
    db: sqlite3.Connection,
) -> None:
    """由估值重走规则与落账同一条规则：拿漏斗行的级/流失原因与价值代理重算，
    五条原因路径的 18 张卡都回到账上的 (决策, 原因码)。"""
    _freeze_six_reason_paths(db)
    cards = {
        (int(row["fixture_id"]), row["selection_code"]): (
            row["decision"],
            row["reason_code"],
        )
        for row in fz.frozen_decision_rows(db, through_day=BUSINESS_DATE)
    }
    assert len(cards) == 18
    for row in db.execute(
        "SELECT * FROM funnel_fixture_days WHERE business_date = ?", (BUSINESS_DATE,)
    ):
        for sel in ("h", "d", "a"):
            odds, sharp = row[f"jc_odds_{sel}"], row[f"p_sharp_{sel}"]
            proxy = (
                round(odds * sharp - 1.0, 4)
                if odds is not None and sharp is not None
                else None
            )
            assert (
                fz.decision_from_valuation(
                    row["loss_reason"], int(row["level_reached"]), proxy
                )
                == cards[(int(row["fixture_id"]), sel)]
            )


def test_cli_runs_read_only_and_prints_a_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI 接线：只读打开运行面库并钉 PRAGMA query_only（写入即拒），语料侧按生产
    装配接上；完整报告落 --out，stdout 出汇总；--through 必填。"""
    settings = Settings(
        db_path=tmp_path / "run.db",
        corpus_root=tmp_path / "corpus",
        research_db_path=tmp_path / "research.db",
        models_dir=tmp_path / "models",
    )
    conn = connect(settings.db_path)
    migrate(conn)
    _publish(conn)
    conn.close()
    _write_metas(settings.corpus_root, srct_odds_built_at="2026-11-26T02:31:00+00:00")
    _write_recompute(settings.corpus_root)
    monkeypatch.setattr(
        tasks.corpus_duckdb,
        "connect_lockfree",
        lambda _s, **_kw: _bridge({"S0": [EU_ROW]}),
    )
    real = tasks.cutover_recompute_audit
    seen: list[int] = []

    def spy(conn: sqlite3.Connection, **kwargs: Any) -> cr.CutoverReport:
        seen.append(int(conn.execute("PRAGMA query_only").fetchone()[0]))
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute(
                "INSERT INTO build_publications (dataset, status, ran_at, note)"
                " VALUES ('x', 'built', 't', '')"
            )
        return real(conn, **kwargs)

    monkeypatch.setattr(cli.tasks, "cutover_recompute_audit", spy)
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["cutover-recompute"])
    out = tmp_path / "reports" / "cutover.json"
    cli._cmd_cutover_recompute(
        parser.parse_args(
            ["cutover-recompute", "--through", THROUGH_DAY, "--out", str(out)]
        ),
        settings=settings,
        now=NOW,
    )
    summary = json.loads(capsys.readouterr().out)
    assert seen == [1]
    assert (summary["through_day"], summary["status"], summary["members_matched"]) == (
        THROUGH_DAY,
        cr.STATUS_UNRESOLVED,
        True,
    )
    assert summary["layers"]["identity"] == {
        "matched": 0,
        "mismatched": 0,
        "unresolvable": 0,
    }
    assert summary["drifted_inputs"] == {}
    assert any(item.startswith("training") for item in summary["not_recomputed"])
    assert summary["report"] == str(out)
    assert summary["details"]["peak_rss_mb"] > 0  # 各层怎么跑的随汇总出
    assert summary["window"]["start"] is None  # 没有当前版本的日账：窗未起算
    assert any(
        gap.startswith("window: 观测窗未起算") for gap in summary["not_recomputed"]
    )
    assert summary["out_of_window"] == {}
    stored = json.loads(out.read_text(encoding="utf-8"))
    assert stored["status"] == cr.STATUS_UNRESOLVED
    assert stored["schema_version"] == cr.REPORT_VERSION
    assert stored["inputs"]  # 输入指纹表落盘


def test_cli_writes_the_report_the_closure_gate_reads_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """不带 ``--out``：报告落语料树 ``reports/batch5-observe/cutover-{截至日}.json``
    ——结案门读的就是这一份（此前=待复算）。``--work-dir`` 是隔离重跑临时文件的
    父目录，用完即删。"""
    settings = Settings(
        db_path=tmp_path / "run.db",
        corpus_root=tmp_path / "corpus",
        research_db_path=tmp_path / "research.db",
        models_dir=tmp_path / "models",
    )
    conn = connect(settings.db_path)
    migrate(conn)
    conn.close()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    seen: list[Path | None] = []
    real = tasks.cutover_recompute_audit

    def spy(conn: sqlite3.Connection, **kwargs: Any) -> cr.CutoverReport:
        seen.append(kwargs.get("work_dir"))
        return real(conn, **kwargs)

    monkeypatch.setattr(cli.tasks, "cutover_recompute_audit", spy)
    parser = cli.build_parser()
    cli._cmd_cutover_recompute(
        parser.parse_args(
            ["cutover-recompute", "--through", THROUGH_DAY, "--work-dir", str(scratch)]
        ),
        settings=settings,
        now=NOW,
    )
    summary = json.loads(capsys.readouterr().out)
    canonical = identity_ledger.cutover_report_path(settings.corpus_root, THROUGH_DAY)
    assert (seen, summary["report"]) == ([scratch], str(canonical))
    assert canonical.is_file()
    assert list(scratch.iterdir()) == []
    gate = identity_ledger.closure_window(settings.corpus_root, THROUGH_DAY)
    assert gate["cutover_recompute"]["status"] == cr.STATUS_UNRESOLVED
    assert gate["closure_ready"] is False


def _write_recompute(root: Path) -> None:
    """语料树里一份覆盖本期的身份隔离复算报告（对平）。"""
    path = identity_ledger.recompute_report_path(root, THROUGH_DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(REBUILD_OK), encoding="utf-8")


def _write_metas(root: Path, *, srct_odds_built_at: str) -> None:
    """语料树盘上各 Silver/Gold 的 _meta（读到版本，不降级）。"""
    store = CorpusStore(root)

    def write(path: Path, payload: dict[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    write(
        store.silver_path("jc", publications.JC_SILVER_DATASET) / "_meta.json",
        {"built_at": "2026-11-24T16:41:09+00:00", "bronze_anchor": "7000:1"},
    )
    write(
        store.silver_path("srct", tasks._SRCT_ODDS_SILVER) / "_meta.json",
        {"built_at": srct_odds_built_at},
    )
    write(
        store.gold_path("goalx", publications.GOLD_DATASET) / "_meta.json",
        {"built_at": "2026-11-26T00:45:00+00:00", "rows": 49359},
    )
    write(
        store.gold_path("goalx", publications.HHAD_GOLD_DATASET) / "_meta.json",
        {
            "built_at": "2026-11-26T05:16:00+00:00",
            "bridge_face": "jc_srct_catalog_v8",
            "face_digest": "deadbeef",
        },
    )


def _rows(
    rows: list[tuple[str, float, float, float]],
) -> list[quote_evidence.SnapshotRow]:
    """这些 Silver 行在截止时刻的 as-of 逐书三向。"""
    con = _bridge({"S0": rows})
    try:
        return quote_evidence.srct_snapshot_rows_bulk(con, ["S0"], CUTOFF)["S0"]
    finally:
        con.close()


def test_legacy_row_explained_by_a_late_published_envelope_is_recomputed_from_it(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧行没有证据列：按源时钟读到的是锚后才发布进 Silver 的新价（对不上冻结值），
    而锚前收到的更早一封精确复现冻结值——接了原件重放就按那一封重算复核，对平；
    只认得新价那一封则无法复算，不拿审计结论冒充重算。"""
    (fid,) = _seed(db, 1)
    _freeze(db, ["S0"])  # 冻结时 Silver 只有早一封
    db.execute("UPDATE market_baseline_snapshots SET evidence = NULL")  # v75 前的旧行
    db.commit()
    frozen = json.loads(
        db.execute(
            "SELECT prices FROM market_baseline_snapshots WHERE source = 'eu_consensus'"
        ).fetchone()[0]
    )
    early_rows, late_rows = _rows([EU_ROW]), _rows([EU_ROW, LATE_ROW])
    opened: list[duckdb.DuckDBPyConnection] = []

    def bridge(
        _settings: Settings, *, attach_sqlite: bool = False
    ) -> duckdb.DuckDBPyConnection:
        del attach_sqlite
        con = _bridge({"S0": [EU_ROW, LATE_ROW]})  # 当前 Silver：锚后才发布的新价已在
        opened.append(con)
        return con

    def envelopes(items: list[tuple[str, list[quote_evidence.SnapshotRow]]]) -> Any:
        return lambda store, duck_con, sids, on_error=None: lambda sid, as_of: items

    _write_metas(tmp_path / "corpus", srct_odds_built_at="2026-11-26T02:31:00+00:00")
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    monkeypatch.setattr(tasks.corpus_duckdb, "connect_lockfree", bridge)
    _publish(db)
    try:
        monkeypatch.setattr(
            tasks.srct_asof,
            "envelope_rows_lookup",
            envelopes([(EARLY_ISO, early_rows), (LATE_ISO, late_rows)]),
        )
        explained = _audit(db, settings=settings).layers["price"]
        (item,) = [key for key in explained.keys if key.key == _eu_key(fid)]
        assert (item.verdict, item.recomputed) == (
            cr.MATCHED,
            {"prices": frozen, "sale_state": "on_sale"},
        )
        # 只认得新价那一封：现存输入复现不了 → 无法复算（具名原因）
        monkeypatch.setattr(
            tasks.srct_asof,
            "envelope_rows_lookup",
            envelopes([(LATE_ISO, late_rows)]),
        )
        unknown = _audit(db, settings=settings).layers["price"]
        (item,) = [key for key in unknown.keys if key.key == _eu_key(fid)]
        assert (item.verdict, item.reason) == (
            cr.UNRESOLVABLE,
            "旧行未记录读到的输入，按现存输入复现不了（legacy_unknown）",
        )
    finally:
        for con in opened:
            con.close()


def test_bet_with_an_unparseable_placed_at_is_named_not_crashing(
    db: sqlite3.Connection,
) -> None:
    """建注时刻坏了的一注已购纸面注：点名无法归期（无法复算），不炸整份只读审计。"""
    (fid,) = _seed(db, 1)
    _freeze(db, ["S0"])
    bet = _paper_bet(db, fid)
    db.execute("UPDATE bets SET placed_at = 'not-a-time' WHERE id = ?", (bet,))
    db.commit()
    _publish(db)
    decision = _audit(db).layers["decision"]
    (item,) = decision.to_dict()["unresolvable_keys"]
    assert (item["key"], item["reason"]) == (
        cr.key_of("bet", bet),
        "建注时刻不可解析，无法归期",
    )
