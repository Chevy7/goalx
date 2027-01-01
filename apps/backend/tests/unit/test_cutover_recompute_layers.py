"""期末同输入隔离复算：回测/折账/训练/漏斗估值/策略查询各层（quant-data-repair 票 06）。

合成 gold 行与种子运行库喂真实引擎和真实写口，先落「生产」结果，再走
``tasks.cutover_recompute_audit`` 的隔离重跑逐键比：同输入=对平；输入漂移=
无法复算并点名输入（两侧差异另列）；同输入下的不符单列；生产侧没有折账
行（早于研究库 v13 的 run）=具名缺口。隔离重跑不写生产研究库、不写语料树。
真源网络永不进测试。
"""

from __future__ import annotations

import dataclasses
import json
import random
import shutil
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from goalx_backend import tasks
from goalx_backend.betting import auto_strategy as au
from goalx_backend.betting import frozen as fz
from goalx_backend.betting import probes, versioning
from goalx_backend.betting.funnel import record_funnel_day
from goalx_backend.betting.versioning import StrategyState
from goalx_backend.config import Settings
from goalx_backend.data import cutover_recompute as cr
from goalx_backend.data import fixtures as fx
from goalx_backend.data import (
    gold,
    identity_ledger,
    mapping,
    publications,
    quote_evidence,
    silver,
)
from goalx_backend.data import (
    results as rs,
)
from goalx_backend.data.corpus_store import GOLD_DATASET, GOLD_PROVIDER, CorpusStore
from goalx_backend.db import connect, connect_research, migrate
from goalx_backend.evaluation import backtest as bt
from goalx_backend.evaluation import isolated_recompute as ir
from goalx_backend.modelling import dc_model
from goalx_backend.modelling.forecast import insert_forecast
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.models import (
    MatchCodeInput,
    SaleStatusInput,
    SnapshotInput,
    Tier,
)

THROUGH_DAY = "2026-11-26"
NOW = datetime(2026, 11, 27, 0, 50, tzinfo=UTC)  # 北京 11-27 08:50：11-26 已结束
REBUILD_OK = {"through_day": THROUGH_DAY, "consistent": True, "degraded": []}
PUBLISHED = (
    publications.SRCT_REMAT_DATASET,
    publications.IDENTITY_DATASET,
    publications.GOLD_DATASET,
    publications.JC_SILVER_DATASET,
    publications.HHAD_GOLD_DATASET,
)


def _settings(tmp_path: Path) -> Settings:
    """与 gold_env 夹具同一张运行面库/语料树；研究库与工件目录各在临时目录。"""
    return Settings(
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
        corpus_root=tmp_path / "corpus",
        models_dir=tmp_path / "models",
    )


def _publish(db: sqlite3.Connection) -> None:
    """发布账里该有的五个数据集各记一次建成。"""
    for dataset in PUBLISHED:
        publications.record_publication(
            db,
            dataset,
            status="built",
            inputs={"built_at": "2026-11-24T11:00:00+00:00"},
        )


def _write_metas(root: Path) -> None:
    """补齐 gold_env 没写的三个 Silver/Gold `_meta`（供输入指纹读版本）。"""
    store = CorpusStore(root)
    silver.write_dataset_meta(
        store.silver_path("jc", publications.JC_SILVER_DATASET),
        {"built_at": "2026-11-24T16:41:09+00:00", "bronze_anchor": "7000:1"},
    )
    silver.write_dataset_meta(
        store.silver_path("srct", "odds_change_event"),
        {"built_at": "2026-11-24T16:41:09+00:00"},
    )
    silver.write_dataset_meta(
        store.gold_path(GOLD_PROVIDER, publications.HHAD_GOLD_DATASET),
        {
            "built_at": "2026-11-26T05:16:00+00:00",
            "bridge_face": "jc_srct_catalog_v8",
            "face_digest": "deadbeef",
        },
    )


#: 测试里观测窗已起算：本文件的成员（11-08、11-25）都在窗内
WINDOW_START = "2026-11-01"
THROUGH = "through"  # ``window_start=THROUGH``：窗=只有截至日这一天


def _audit(
    settings: Settings, *, later: bool = False, **kwargs: Any
) -> cr.CutoverReport:
    """
    生产姿势：运行面库只读打开并钉 query_only，再走期末同输入隔离复算。

    ``later=True``：封账时刻往后拨两天——回测 run 与训练工件的时刻是真实时钟
    的当下，要让它们落进 [窗首日, 截至日] 且截至日已结束，就得把截至日推到
    「今天之后」。``window_start`` 不给=WINDOW_START（不推日账）。
    """
    through, now = THROUGH_DAY, NOW
    if later:
        through = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
        now = datetime.fromisoformat(through).replace(
            tzinfo=UTC, minute=50
        ) + timedelta(days=1)
    if kwargs.get("window_start") == THROUGH:
        kwargs["window_start"] = through
    kwargs.setdefault("window_start", WINDOW_START)
    kwargs.setdefault("identity_rebuild", {**REBUILD_OK, "through_day": through})
    conn = connect(settings.db_path, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        return tasks.cutover_recompute_audit(
            conn, through_day=through, now=now, settings=settings, **kwargs
        )
    finally:
        conn.close()


def _files(root: Path) -> list[str]:
    return sorted(str(path) for path in root.rglob("*") if path.is_file())


# ---- 回测：合成 gold 行（行构造器本地定义——importlib 模式下跨文件不可裸 import） ----

STRENGTH = {"A": 0.5, "B": 0.2, "C": -0.1, "D": -0.3, "E": 0.0, "F": -0.4}
ERA1_BALANCED = (2.30, 3.30, 3.10)
START = date(2016, 8, 6)
PARAMS = bt.BacktestParams(competitions=("E0",), min_train_matches=9)


def _row(sid: str, day: str, home: str, away: str, gh: int, ga: int) -> dict[str, Any]:
    """gold match_features 种子行（era1）。"""
    return {
        "sid": sid,
        "league": "英超",
        "kickoff": datetime.fromisoformat(f"{day}T20:00:00"),
        "season": "2016-17",
        "home": home,
        "away": away,
        "home_goals": gh,
        "away_goals": ga,
        "stage": "常规轮",
        "era": "psc_proxy",
        "admin_excluded": False,
        "psc_home": ERA1_BALANCED[0],
        "psc_draw": ERA1_BALANCED[1],
        "psc_away": ERA1_BALANCED[2],
        "version": gold.GOLD_VERSION,
    }


def league_rows(rounds: int) -> list[dict[str, Any]]:
    """合成联赛：每周六 3 场（6 队），泊松得分固定种子。"""
    import numpy as np

    rng = np.random.default_rng(21)
    teams = sorted(STRENGTH)
    rows: list[dict[str, Any]] = []
    sid = 8000
    for round_no in range(rounds):
        day = (START + timedelta(days=7 * round_no)).isoformat()
        for i in range(3):
            home, away = teams[i], teams[5 - i]
            sid += 1
            rows.append(
                _row(
                    str(sid),
                    day,
                    home,
                    away,
                    int(
                        rng.poisson(
                            float(np.exp(0.3 + STRENGTH[home] - STRENGTH[away]))
                        )
                    ),
                    int(rng.poisson(float(np.exp(STRENGTH[away] - STRENGTH[home])))),
                )
            )
    return rows


def _backtest(
    face: sqlite3.Connection, duck_con: Any, store: CorpusStore, settings: Settings
) -> int:
    """生产形态：在真研究库里跑一次回测（引擎的生产写口），返回 run_id。"""
    rconn = connect_research(settings.research_db_path)
    try:
        return bt.run_backtest(
            rconn, duck_con, store, PARAMS, label="prod", fingerprint_conn=face
        ).run_id
    finally:
        rconn.close()


def _hist_row(index: int) -> dict[str, Any]:
    """训练底座的一行：四队轮转、周赛。"""
    rng = random.Random(5 + index)
    teams = ["甲", "乙", "丙", "丁"]
    return {
        "competition": "E0",
        "season": "2627",
        "match_date": (date(2026, 9, 1) + timedelta(days=7 * (index // 2))).isoformat(),
        "home_team": teams[index % 4],
        "away_team": teams[(index + 1) % 4],
        "fthg": rng.randint(0, 3),
        "ftag": rng.randint(0, 2),
        "ftr": "H",
        "psc_home": None,
        "psc_draw": None,
        "psc_away": None,
        "avgc_home": None,
        "avgc_draw": None,
        "avgc_away": None,
    }


def _train(db: sqlite3.Connection, settings: Settings) -> None:
    """生产形态：周训练落一份工件（基准 + 2 份 bootstrap）。"""
    db.commit()
    dc_model.train_competition(
        db, "E0", models_dir=settings.models_dir, n_boot=2, seed=7
    )


def _seed_hist(db: sqlite3.Connection, count: int = 24) -> None:
    rs.upsert_hist_matches(db, [_hist_row(index) for index in range(count)])
    db.commit()


def test_same_input_rerun_matches_and_leaves_production_untouched(
    gold_env: Any, tmp_path: Path
) -> None:
    """同输入：最近的生产回测在研究库备份副本上同入口整跑，run 溯源/折账/预测/
    下注逐键逐值对平；生产工件按原截止重训逐值对平；status=matched。重跑只写
    副本与临时目录——生产研究库仍只有原来那一个 run，语料树文件清单不变，
    临时目录用完即删。"""
    settings = _settings(tmp_path)
    with gold_env(league_rows(30)) as (face, duck_con, store):
        _seed_hist(face)
        _train(face, settings)
        _publish(face)
        run_id = _backtest(face, duck_con, store, settings)
        store.close()
    _write_metas(settings.corpus_root)
    before = _files(settings.corpus_root)
    work = tmp_path / "work"
    work.mkdir()
    report = _audit(settings, later=True, work_dir=work)
    assert (report.status, report.members_matched) == (cr.STATUS_MATCHED, True)
    assert (report.not_recomputed, report.degraded_inputs) == ([], [])
    assert report.drifted_inputs == {}
    layers = report.layers
    assert [name for name in layers if name.startswith("backtest")] == list(
        ir.MODEL_LAYERS
    )
    assert (layers[ir.LAYER_RUN].matched, layers[ir.LAYER_RUN].unresolvable) == (1, 0)
    folds = layers[ir.LAYER_FOLDS]
    assert folds.matched == len(folds.keys) > 0
    assert folds.mismatched == 0
    predictions = layers[ir.LAYER_PREDICTIONS]
    assert predictions.matched == len(predictions.keys) > 0
    assert layers[ir.LAYER_BETS].mismatched == layers[ir.LAYER_BETS].unresolvable == 0
    training = layers["training"]
    assert (training.matched, training.mismatched, training.unresolvable) == (1, 0, 0)
    assert training.keys[0].key == "training|E0"
    rerun = report.details["backtest_rerun"]
    assert rerun["run_id"] == run_id
    assert rerun["rerun_run_id"] != run_id
    assert (rerun["error"], rerun["fold_ledger"], rerun["scope"]) == (
        None,
        None,
        "full",
    )
    assert report.details["training"]["retrained"] == ["E0"]
    assert report.details["peak_rss_mb"] > 0
    assert report.window["start"] == WINDOW_START
    assert report.out_of_window == {}
    # 生产侧零写入
    assert _files(settings.corpus_root) == before
    assert list(work.iterdir()) == []  # 隔离临时库用完即删
    prod = connect(settings.research_db_path, readonly=True)
    try:
        runs = prod.execute("SELECT id FROM backtest_runs ORDER BY id").fetchall()
        assert [row["id"] for row in runs] == [run_id]
    finally:
        prod.close()


def test_input_drift_runs_anyway_but_is_unresolvable_with_both_sides(
    gold_env: Any, tmp_path: Path
) -> None:
    """输入漂移：gold 重建（改了一场早期比分、多一轮，构建戳与输入摘要都换）。
    重跑照跑完（入口可用、两侧成员都有），但逐键一律无法复算并点名漂移的输入
    ——不记成「不符」；两侧不同的键另列 drifted（带两侧值），同输入下的
    mismatches 为空；status=unresolved。"""
    settings = _settings(tmp_path)
    with gold_env(league_rows(30)) as (face, duck_con, store):
        _backtest(face, duck_con, store, settings)
        store.close()
    rows = league_rows(31)
    rows[0]["home_goals"] += 1
    with gold_env(rows) as (_face, _duck, store):
        root = store.gold_path(GOLD_PROVIDER, GOLD_DATASET)
        silver.write_dataset_meta(
            root,
            {
                "gold_version": gold.GOLD_VERSION,
                "built_at": "2026-11-30T00:00:00+00:00",
                "rows": len(rows),
                "maturity_today": "2026-11-30",
                "input_digests": {"srct/fixture_universe": silver.dataset_digest(root)},
            },
        )
        store.close()
    report = _audit(settings, later=True)
    assert (report.status, report.members_matched) == (cr.STATUS_UNRESOLVED, False)
    assert set(report.drifted_inputs) == {ir.INPUT_GOLD, ir.INPUT_GOLD_DIGESTS}
    for name in ir.MODEL_LAYERS:
        layer = report.layers[name]
        payload = layer.to_dict()
        assert layer.matched == layer.mismatched == 0
        assert layer.unresolvable == len(layer.keys) > 0
        assert payload["mismatches"] == []
        (reason,) = payload["unresolvable_by_reason"]
        assert reason.startswith(cr.DRIFT_PREFIX)
        assert ir.INPUT_GOLD in reason
    predictions = report.layers[ir.LAYER_PREDICTIONS].to_dict()
    # drifted.keys=无法复算但重算侧仍有值的键（重跑没再产出的键不在其中）
    assert 0 < predictions["drifted"]["keys"] <= predictions["unresolvable"]
    assert predictions["drifted"]["different"] >= 1
    sample = predictions["drifted"]["sample"][0]
    assert {"key", "recorded", "recomputed"} <= set(sample)
    assert sample["recorded"] != sample["recomputed"]
    run = report.layers[ir.LAYER_RUN].to_dict()["drifted"]["sample"][0]
    assert run["recorded"]["gold_built_at"] == "2026-10-08T00:00:00"
    assert run["recomputed"]["gold_built_at"] == "2026-11-30T00:00:00+00:00"
    # 漂移下照跑完：重跑有自己的 run，没有失败
    assert report.details["backtest_rerun"]["rerun_run_id"] is not None
    assert report.details["backtest_rerun"]["error"] is None


def test_mismatch_on_the_same_input_is_listed_apart_from_drift(
    gold_env: Any, tmp_path: Path
) -> None:
    """同输入下的不符：生产账上一行预测被改坏——逐键判不符、两侧值并列；
    没有漂移、没有 drifted 块；status=unresolved。"""
    settings = _settings(tmp_path)
    with gold_env(league_rows(30)) as (face, duck_con, store):
        run_id = _backtest(face, duck_con, store, settings)
        store.close()
    prod = connect(settings.research_db_path)
    try:
        row = prod.execute(
            "SELECT id, match_key FROM backtest_predictions WHERE run_id = ?"
            " ORDER BY id LIMIT 1",
            (run_id,),
        ).fetchone()
        tampered = {"h": 9.9, "d": 8.8, "a": 7.7}
        prod.execute(
            "UPDATE backtest_predictions SET had_probs = ? WHERE id = ?",
            (json.dumps(tampered), row["id"]),
        )
        prod.commit()
    finally:
        prod.close()
    report = _audit(settings, later=True)
    assert (report.drifted_inputs, report.status) == ({}, cr.STATUS_UNRESOLVED)
    layer = report.layers[ir.LAYER_PREDICTIONS]
    payload = layer.to_dict()
    assert (layer.mismatched, layer.unresolvable) == (1, 0)
    assert layer.matched == len(layer.keys) - 1
    assert "drifted" not in payload
    (item,) = payload["mismatches"]
    assert item["key"] == row["match_key"]
    assert item["recorded"]["had_probs"] == tampered
    assert item["recomputed"]["had_probs"] != tampered


def test_production_run_without_a_fold_ledger_is_a_named_gap(
    gold_env: Any, tmp_path: Path
) -> None:
    """生产 run 早于研究库 v13（库里没有折账表）：折账层留一个具名无法复算键
    （production_run_has_no_fold_ledger）；run 溯源/预测/下注照常对平；
    status=unresolved。合并后跑过带折账的新生产回测即走逐键比（见首个用例）。"""
    settings = _settings(tmp_path)
    with gold_env(league_rows(20)) as (face, duck_con, store):
        _backtest(face, duck_con, store, settings)
        store.close()
    legacy = tmp_path / "research-legacy.db"
    src = sqlite3.connect(settings.research_db_path)
    dst = sqlite3.connect(legacy)
    src.backup(dst)
    dst.close()
    src.close()
    old = sqlite3.connect(legacy)
    try:
        old.execute("DROP TABLE backtest_folds")
        old.execute("DELETE FROM schema_migrations")
        old.execute("PRAGMA user_version = 0")
        old.commit()
    finally:
        old.close()
    report = _audit(
        settings.model_copy(update={"research_db_path": legacy}), later=True
    )
    assert report.status == cr.STATUS_UNRESOLVED
    folds = report.layers[ir.LAYER_FOLDS]
    assert (folds.matched, folds.mismatched, folds.unresolvable) == (0, 0, 1)
    (named,) = folds.to_dict()["unresolvable_keys"]
    assert named["reason"].startswith(ir.NO_FOLD_LEDGER)
    assert named["key"].startswith("folds|run|")
    rerun = report.details["backtest_rerun"]
    assert rerun["fold_ledger"].startswith(ir.NO_FOLD_LEDGER)
    # D-6 扁平化基线仅保留 v13 记录；删除 v13 后表内版本为 0
    assert (rerun["production_research_schema"], rerun["error"]) == (0, None)
    for name in (ir.LAYER_RUN, ir.LAYER_PREDICTIONS, ir.LAYER_BETS):
        layer = report.layers[name]
        assert layer.mismatched == layer.unresolvable == 0
        assert layer.keys


def test_fold_faces_name_fields_only_one_side_has() -> None:
    """折账里有的键就逐键比：落账身份/落盘路径不比；重算侧多出的字段（写入结构
    升级后才有）=那一折无法复算并具名，不拿新字段判旧行不符。"""
    recorded = {
        "run_id": 1,
        "competition": "E0",
        "week_key": "2016-W31",
        "status": "thin_train",
        "n_train": 0,
        "members_ref": "reports/x.gz",
        "created_at": "t1",
    }
    recomputed = {**recorded, "run_id": 2, "created_at": "t2", "label_versions": ["v"]}
    left, right, reasons = ir.fold_faces([recorded], [recomputed])
    assert left == {"E0|2016-W31": {"status": "thin_train", "n_train": 0}}
    assert right == left
    (reason,) = reasons.values()
    assert reason.startswith("production_fold_row_lacks_fields")
    assert "label_versions" in reason
    # 键只在一侧：照常进两侧（由判定层判只在一侧），不谈字段集
    extra = {**recorded, "week_key": "2016-W32"}
    left, right, reasons = ir.fold_faces([recorded, extra], [recorded])
    assert set(left) == {"E0|2016-W31", "E0|2016-W32"}
    assert set(right) == {"E0|2016-W31"}
    assert reasons == {}


def test_members_root_keeps_rerun_sidecars_out_of_the_corpus(
    gold_env: Any, tmp_path: Path
) -> None:
    """引擎参数 ``members_root``：折成员清单 sidecar 落到指定根，不落语料树——
    同成员集的内容寻址文件在树里已删掉也不写回（否则隔离重跑会写生产语料）。"""
    with gold_env(league_rows(12)) as (face, duck_con, store):
        rconn = connect_research(tmp_path / "research.db")
        try:
            first = bt.run_backtest(
                rconn, duck_con, store, PARAMS, label="a", fingerprint_conn=face
            )
            sidecars = store.root / "reports" / bt.FOLD_MEMBERS_SUBDIR
            produced = sorted(path.name for path in sidecars.rglob("*.gz"))
            assert produced  # 缺省落语料树
            shutil.rmtree(store.root / "reports")
            second = bt.run_backtest(
                rconn,
                duck_con,
                store,
                PARAMS,
                label="b",
                fingerprint_conn=face,
                members_root=tmp_path / "members",
            )
            assert not (store.root / "reports").exists()
            moved = tmp_path / "members" / "reports" / bt.FOLD_MEMBERS_SUBDIR
            assert sorted(path.name for path in moved.rglob("*.gz")) == produced
            assert second.predictions == first.predictions
        finally:
            rconn.close()
            store.close()


def test_training_drift_and_engine_mismatch_are_told_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """训练：同输入逐值对平；训练底座在原截止前多了一行（赛果补录）=输入漂移，
    无法复算并点名；数据没变而拟合结果不同=同输入下的不符，两侧并列。"""
    settings = _settings(tmp_path)
    face = connect(settings.db_path)
    migrate(face)
    try:
        _seed_hist(face)
        _train(face, settings)
    finally:
        face.close()
    clean = _audit(settings, later=True).layers["training"]
    assert (clean.matched, clean.mismatched, clean.unresolvable) == (1, 0, 0)
    prod = connect(settings.db_path)
    try:
        rs.upsert_hist_matches(
            prod,
            [
                {
                    **_hist_row(0),
                    "match_date": "2026-09-20",
                    "home_team": "戊",
                    "away_team": "己",
                }
            ],
        )
        prod.commit()
    finally:
        prod.close()
    drifted = _audit(settings, later=True)
    assert set(drifted.drifted_inputs) == {"training:E0:hist_matches"}
    layer = drifted.layers["training"]
    assert (layer.matched, layer.mismatched, layer.unresolvable) == (0, 0, 1)
    assert layer.to_dict()["unresolvable_by_reason"] == {
        cr.drift_reason(["training:E0:hist_matches"]): 1
    }
    kept = layer.to_dict()["drifted"]
    assert (kept["keys"], kept["different"]) == (1, 1)
    assert kept["sample"][0]["recorded"]["base"]["n_matches"] == 24
    assert kept["sample"][0]["recomputed"]["base"]["n_matches"] == 25
    # 引擎不符：生产按新底座重训后数据不再漂移，重训出的 rho 被扰动
    prod = connect(settings.db_path)
    try:
        _train(prod, settings)
    finally:
        prod.close()
    real = dc_model.fit_dc_model

    def perturbed(rows: Any, *, competition: str, **kwargs: Any) -> Any:
        return dataclasses.replace(
            real(rows, competition=competition, **kwargs), rho=0.123456
        )

    monkeypatch.setattr(dc_model, "fit_dc_model", perturbed)
    layer = _audit(settings, later=True).layers["training"]
    payload = layer.to_dict()
    assert (layer.matched, layer.unresolvable) == (0, 0)
    assert layer.mismatched == 1
    (item,) = payload["mismatches"]
    assert item["key"] == "training|E0"
    assert item["recorded"]["base"]["n_matches"] == 25
    assert item["recomputed"]["base"]["n_matches"] == 25
    assert item["recorded"]["base"]["rho"] != item["recomputed"]["base"]["rho"]


# ---- 漏斗估值 + 策略查询的冻结卡 ----

BUSINESS_DATE = "2026-11-25"
KICKOFF = "2026-11-25T20:00:00+00:00"
QUOTE_AT = "2026-11-25T08:30:00+00:00"  # 漏斗的决策时刻（体彩报价同刻）
T_CONFIRMED = "2026-11-24T11:00:00+00:00"
SILVER_ROW = ("2026-11-25 08:28:00+00", 2.30, 3.40, 3.10)  # 锚前 2 分钟
_SILVER = {f"S{n}": [SILVER_ROW] for n in range(3)}


def _bridge(
    sids: dict[str, list[tuple[str, float, float, float]]],
) -> duckdb.DuckDBPyConnection:
    """内存 Silver：各 sid 的逐书 1x2（两本书同价；pinnacle 书为主锚）。"""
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


def _seed_funnel_fixtures(db: sqlite3.Connection) -> list[int]:
    """三场竞彩（业务日 11-25）：已确认链 + 决策时刻的体彩三向。

    一场可单关、一场不可单关、一场已停售——漏斗的三条路径都在。
    """
    competition = fx.upsert_competition(db, "英超", tier=Tier.TIER1)
    ids: list[int] = []
    for n, (sale_state, single) in enumerate(
        (("on_sale", True), ("on_sale", False), ("stopped", True))
    ):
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
        mapping.link_fixture_sid(db, fid, f"S{n}", method="manual", now=T_CONFIRMED)
        for sel, odds in (("h", 2.1), ("d", 3.3), ("a", 3.4)):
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
                sale_state=sale_state,
                single_eligible=single,
                observed_at=QUOTE_AT,
            ),
        )
        ids.append(fid)
    db.commit()
    return ids


def _funnel_production(db: sqlite3.Connection) -> None:
    """生产形态：漏斗日拍（reader 与 funnel_day 同一构造）+ 冻结决策，走真实写口。"""
    bridge = _bridge(_SILVER)
    try:
        record_funnel_day(
            db,
            as_of=QUOTE_AT,
            business_date=BUSINESS_DATE,
            reads=quote_evidence.bind_quote_reads(
                db, bridge, mapping.confirmed_sid_resolver(db, as_of=QUOTE_AT)
            ),
        )
    finally:
        bridge.close()
    fz.record_frozen_decisions(db, business_date=BUSINESS_DATE)


def _funnel_audit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> cr.CutoverReport:
    """语料桥换成内存 Silver（与生产写口读到的是同一批行）。"""
    monkeypatch.setattr(
        tasks.corpus_duckdb,
        "connect_lockfree",
        lambda _settings, **_kw: _bridge(_SILVER),
    )
    return _audit(settings, **kwargs)


def _seed_db(settings: Settings) -> None:
    db = connect(settings.db_path)
    migrate(db)
    db.close()


def test_funnel_valuation_and_frozen_cards_match_at_the_decision_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """漏斗估值：每行按决策时刻重取赔率与 p_sharp，与落账时逐值对平；策略查询
    的冻结卡：重取的估值重走规则回到账上的 (决策, 原因码, 价值代理, 赔率,
    p_sharp)。可单关/不可单关/停售三条路径都在成员里。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        _seed_funnel_fixtures(db)
        _funnel_production(db)
        levels = {
            int(row["level_reached"])
            for row in db.execute("SELECT level_reached FROM funnel_fixture_days")
        }
        cards = db.execute("SELECT count(*) FROM frozen_decisions").fetchone()[0]
    finally:
        db.close()
    assert levels == {5, 4, 1}
    assert cards == 9
    report = _funnel_audit(settings, monkeypatch)
    valuation = report.layers["funnel_valuation"]
    assert (valuation.matched, valuation.mismatched, valuation.unresolvable) == (
        3,
        0,
        0,
    )
    strategy = report.layers["strategy_query"]
    assert [key.verdict for key in strategy.keys] == [cr.MATCHED] * 9
    eligible = next(
        key
        for key in strategy.keys
        if key.key == cr.key_of("frozen", BUSINESS_DATE, 1, "h")
    )
    assert eligible.recorded[3] == 2.1  # 账上赔率
    assert eligible.recorded[4] == pytest.approx(eligible.recomputed[4])


def test_funnel_mismatch_and_a_missing_funnel_row_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """漏斗明细里记的 p_sharp 被改坏 → 漏斗估值层逐键不符（两侧并列）；冻结卡的
    决策被改坏 → 策略查询层逐键不符；漏斗明细里不再有这一场（重跑后流失）→
    它的冻结卡无法复算并具名。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        fids = _seed_funnel_fixtures(db)
        _funnel_production(db)
        held = db.execute(
            "SELECT decision, reason_code FROM frozen_decisions"
            " WHERE fixture_id = ? AND selection_code = 'h'",
            (fids[0],),
        ).fetchone()
        db.execute(
            "UPDATE funnel_fixture_days SET p_sharp_h = p_sharp_h + 0.01"
            " WHERE fixture_id = ?",
            (fids[0],),
        )
        db.execute(
            "UPDATE frozen_decisions SET decision = 'would_bet',"
            " reason_code = 'would_bet'"
            " WHERE fixture_id = ? AND selection_code = 'h'",
            (fids[0],),
        )
        db.execute("DELETE FROM funnel_fixture_days WHERE fixture_id = ?", (fids[2],))
        db.commit()
    finally:
        db.close()
    report = _funnel_audit(settings, monkeypatch)
    valuation = report.layers["funnel_valuation"]
    assert (valuation.matched, valuation.mismatched, valuation.unresolvable) == (
        1,
        1,
        0,
    )
    (item,) = valuation.to_dict()["mismatches"]
    assert item["key"] == cr.key_of("funnel", BUSINESS_DATE, fids[0])
    assert item["recorded"]["p_sharp"]["h"] == pytest.approx(
        item["recomputed"]["p_sharp"]["h"] + 0.01
    )
    cards = {key.key: key for key in report.layers["strategy_query"].keys}
    tampered = cards[cr.key_of("frozen", BUSINESS_DATE, fids[0], "h")]
    assert tampered.verdict == cr.MISMATCH
    assert (tampered.recorded[0], tampered.recomputed[0]) == (
        "would_bet",
        held["decision"],
    )
    assert tampered.recomputed[1] == held["reason_code"]
    unresolvable = {
        key.key: key for key in cards.values() if key.verdict == cr.UNRESOLVABLE
    }
    assert set(unresolvable) == {
        cr.key_of("frozen", BUSINESS_DATE, fids[2], sel) for sel in "hda"
    }
    assert all(
        "漏斗明细里没有这一场" in str(key.reason) for key in unresolvable.values()
    )


def test_out_of_window_mismatches_keep_the_latest_samples_with_both_sides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """窗外参考面里的不符键不留进层，但最新的若干条带两侧值留在 details 里——
    合并后新增的行还对不对得上要靠它点名。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        fids = _seed_funnel_fixtures(db)
        _funnel_production(db)
        db.execute(
            "UPDATE funnel_fixture_days SET p_sharp_h = p_sharp_h + 0.01"
            " WHERE fixture_id = ?",
            (fids[0],),
        )
        db.commit()
    finally:
        db.close()
    report = _funnel_audit(settings, monkeypatch, window_start="2026-12-01")
    assert report.out_of_window["funnel_valuation"] == {
        QUOTE_AT: _tally(3, matched=2, mismatched=1)
    }
    (sample,) = report.details["out_of_window_mismatches"]["funnel_valuation"]
    assert (sample["key"], sample["at"]) == (
        cr.key_of("funnel", BUSINESS_DATE, fids[0]),
        QUOTE_AT,
    )
    assert sample["recorded"]["p_sharp"]["h"] == pytest.approx(
        sample["recomputed"]["p_sharp"]["h"] + 0.01
    )
    assert report.layers["funnel_valuation"].keys == []


def test_layers_needing_the_corpus_bridge_are_named_when_it_is_missing(
    tmp_path: Path,
) -> None:
    """语料树里没有 corpus.duckdb：p_sharp 读不到、回测读不到 gold——这些层只
    具名缺口，不拿「读不到」当重算值去比；语料桥开不了进降级输入。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    connect_research(settings.research_db_path).close()  # 研究库在，但没有语料桥
    db = connect(settings.db_path)
    try:
        _seed_funnel_fixtures(db)
        _funnel_production(db)
    finally:
        db.close()
    report = _audit(settings)
    gaps = report.not_recomputed
    assert any(gap.startswith("backtest: 语料桥缺席") for gap in gaps)
    assert any(gap.startswith("feature_label_versions: 语料桥缺席") for gap in gaps)
    assert any(gap.startswith("funnel_valuation: 语料桥缺席") for gap in gaps)
    assert any(gap.startswith("strategy_query: 语料桥缺席") for gap in gaps)
    assert any(gap.startswith("training: 没有生产工件目录") for gap in gaps)
    assert "funnel_valuation" not in report.layers
    assert "backtest_run" not in report.layers
    assert report.layers["strategy_query"].keys == []
    assert any("语料桥开不了" in reason for reason in report.degraded_inputs)


# ---- 策略查询的 auto-v2 候选面 ----

AUTO_DATE = "2026-11-08"
AUTO_ANCHOR = "21:00"
AUTO_KICKOFF = "2026-11-08T15:00:00+00:00"  # 北京 23:00，锚后 2 小时
SEEN_AT = "2026-11-08T12:50:00+00:00"  # 锚前有效观测
RUN_AT = datetime(2026, 11, 8, 21, 1, tzinfo=au.BJ)
TTG_PROB = 0.2  # 占位：真实值在 _auto_production 里按矩阵反推赔率时现算


def _matrix(home_lam: float, away_lam: float) -> ScoreMatrix:
    """确定性得分矩阵：泊松权重 0..7 截断归一。"""
    import math

    def poisson(lam: float, k: int) -> float:
        return math.exp(-lam) * lam**k / math.factorial(k)

    grid = [
        [poisson(home_lam, i) * poisson(away_lam, j) for j in range(8)]
        for i in range(8)
    ]
    total = sum(map(sum, grid))
    return ScoreMatrix(
        tuple(tuple(cell / total for cell in row) for row in grid),
        lam_home=home_lam,
        lam_away=away_lam,
    )


def _ttg_odds(ev: float) -> float:
    """让 ttg「2」选项 EV=+ev 的体彩价。"""
    return round((1.0 + ev) / float(_matrix(1.3, 1.1).ttg()["2"]), 2)


def _snap(
    db: sqlite3.Connection, fixture_id: int, odds: float, *, at: str = SEEN_AT
) -> None:
    fx.insert_odds_snapshot(
        db,
        SnapshotInput(
            fixture_id=fixture_id,
            market_code="ttg",
            selection_code="2",
            source="sporttery",
            odds=odds,
            captured_at=at,
            observed_at=at,
        ),
    )


def _make_v2_live(db: sqlite3.Connection) -> None:
    """注册 auto-v2 引擎三元组并升 live-paper（版本闸 fail-closed）。"""
    estimator, calibration, fingerprint = au.engine_version_triple(
        probes.AUTO_V2_PARAMS
    )
    version_id = versioning.register_version(
        db,
        estimator_version=estimator,
        calibration_version=calibration,
        params_version=fingerprint,
        label=probes.AUTO_V2,
    )
    for target in (
        StrategyState.SHADOW,
        StrategyState.PROBE,
        StrategyState.CANDIDATE,
        StrategyState.LIVE_PAPER,
    ):
        versioning.transition_version(
            db, version_id, target, actor="human:test", reason="测试晋升"
        )


def _auto_production(db: sqlite3.Connection) -> tuple[list[int], dict[str, int]]:
    """生产形态：两场在售、有预测、各一条 ttg 正 EV → auto-v2 锚整跑各落一注。"""
    competition = fx.upsert_competition(db, "英超", tier=Tier.TIER1)
    matrix = _matrix(1.3, 1.1)
    fids: list[int] = []
    for n in range(2):
        fid = fx.upsert_fixture(
            db,
            competition,
            AUTO_KICKOFF,
            fx.upsert_team(db, f"auto主{n}"),
            fx.upsert_team(db, f"auto客{n}"),
        )
        fx.upsert_match_code(
            db,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date=AUTO_DATE,
                code=f"周日{n:03d}",
            ),
        )
        fx.append_sale_status(
            db,
            SaleStatusInput(
                fixture_id=fid,
                market_code=None,
                sale_state="on_sale",
                single_eligible=True,
                observed_at=SEEN_AT,
            ),
        )
        insert_forecast(
            db,
            fixture_id=fid,
            track="ml",
            model_version="test-matrix-v1",
            content_hash=f"hash-{fid}",
            payload={
                "matrix": [list(row) for row in matrix.grid],
                "lambda_home": 1.3,
                "lambda_away": 1.1,
                "had_probs": matrix.had(),
            },
            issued_at=SEEN_AT,
        )
        _snap(db, fid, _ttg_odds(0.5))
        fids.append(fid)
    db.commit()
    _make_v2_live(db)
    stats = probes.run_auto_v2(db, run_at=RUN_AT, anchor_label=AUTO_ANCHOR)
    assert stats["bets"] == 2
    return fids, stats


def _auto_key(report: cr.CutoverReport) -> cr.KeyResult:
    (key,) = [
        item
        for item in report.layers["strategy_query"].keys
        if item.key.startswith("auto|")
    ]
    return key


@pytest.mark.usefixtures("archived_probe_inputs")
def test_auto_v2_candidates_and_legs_are_replayed_at_the_anchor(tmp_path: Path) -> None:
    """策略查询的 auto-v2 部分：按锚时点重跑候选面与选票——候选数、排除账、
    成注腿（选项/价格）逐值对平。一笔晚到的报价（观测时刻记在锚前、决策之后
    才进库）会让重跑读到另一份候选：同输入声明下的不符，两侧并列。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        fids, stats = _auto_production(db)
    finally:
        db.close()
    key = _auto_key(_audit(settings))
    assert key.key == cr.key_of("auto", AUTO_DATE, AUTO_ANCHOR, probes.AUTO_V2)
    assert key.verdict == cr.MATCHED
    assert key.recorded == {
        "candidates": stats["candidates"],
        "excluded": {},
        "legs": {
            f"{fids[0]}|ttg": {
                "selection_code": "2",
                "odds": _ttg_odds(0.5),
                "goal_line": None,
            },
            f"{fids[1]}|ttg": {
                "selection_code": "2",
                "odds": _ttg_odds(0.5),
                "goal_line": None,
            },
        },
    }
    late = "2026-11-08T12:55:00+00:00"  # 锚前 5 分钟、晚于已见的那笔
    db = connect(settings.db_path)
    try:
        _snap(db, fids[0], _ttg_odds(1.5), at=late)
        db.commit()
    finally:
        db.close()
    key = _auto_key(_audit(settings))
    assert key.verdict == cr.MISMATCH
    assert key.recorded["candidates"] == key.recomputed["candidates"]
    assert key.recorded["excluded"] == key.recomputed["excluded"] == {}
    changed = f"{fids[0]}|ttg"
    assert key.recorded["legs"][changed]["odds"] == _ttg_odds(0.5)
    assert key.recomputed["legs"][changed]["odds"] == _ttg_odds(1.5)
    untouched = f"{fids[1]}|ttg"
    assert key.recorded["legs"][untouched] == key.recomputed["legs"][untouched]


@pytest.mark.usefixtures("archived_probe_inputs")
def test_retired_engine_and_gate_refused_anchor_runs_are_named(tmp_path: Path) -> None:
    """已退役引擎的史行、版本闸当时拒单的锚（没执行查询）：不可重跑，具名无法
    复算；同一份报告里正常跑过的锚照常对平。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        _fids, _stats = _auto_production(db)
        au.record_anchor_run(
            db,
            AUTO_DATE,
            "12:30",
            stats={"candidates": 0, "bets": 0, "slips": 0},
            strategy="auto-v1",
        )
        au.record_anchor_run(
            db,
            AUTO_DATE,
            "16:30",
            stats={"candidates": 0, "bets": 0, "slips": 0, "version_not_live": 1},
            strategy=probes.AUTO_V2,
            zero_note="version_unregistered",
        )
        db.commit()
    finally:
        db.close()
    cards = {key.key: key for key in _audit(settings).layers["strategy_query"].keys}
    retired = cards[cr.key_of("auto", AUTO_DATE, "12:30", "auto-v1")]
    assert retired.verdict == cr.UNRESOLVABLE
    assert "已退役引擎" in str(retired.reason)
    refused = cards[cr.key_of("auto", AUTO_DATE, "16:30", probes.AUTO_V2)]
    assert refused.verdict == cr.UNRESOLVABLE
    assert "版本闸当时拒单" in str(refused.reason)
    assert (
        cards[cr.key_of("auto", AUTO_DATE, AUTO_ANCHOR, probes.AUTO_V2)].verdict
        == cr.MATCHED
    )


@pytest.mark.usefixtures("archived_probe_inputs")
def test_a_picked_leg_without_a_placed_bet_is_not_adjudicated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """选了票却查不到成注：成注与否是运行时刻的落注闸定的、闸因没入账——不判
    不符，具名无法复算并点名没有成注记录的那几注。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        _auto_production(db)
    finally:
        db.close()
    real = probes.replay_calibration_probe

    def with_an_extra_pick(
        conn: sqlite3.Connection, *, anchor_at: datetime, **kw: Any
    ) -> Any:
        replay = real(conn, anchor_at=anchor_at, **kw)
        ghost = dataclasses.replace(replay.picks[0], fixture_id=999)
        return dataclasses.replace(replay, picks=(*replay.picks, ghost))

    monkeypatch.setattr(tasks.probes, "replay_calibration_probe", with_an_extra_pick)
    key = _auto_key(_audit(settings))
    assert key.verdict == cr.UNRESOLVABLE
    assert "没有成注记录" in str(key.reason)
    assert "999|ttg" in str(key.reason)


@pytest.mark.usefixtures("archived_probe_inputs")
def test_a_layer_that_crashes_is_a_named_gap_not_a_lost_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一层整体抛错：只把这一层记成具名缺口（带错因），其余层照常出结果——
    期末报告是只读的，一层出错不该让整份报告没了。"""

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("备份炸了")

    monkeypatch.setattr(tasks, "_cutover_backtest", boom)
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        _auto_production(db)
    finally:
        db.close()
    report = _audit(settings)
    assert any(
        gap == "backtest: 这一层重跑出错（RuntimeError: 备份炸了）"
        for gap in report.not_recomputed
    )
    assert _auto_key(report).verdict == cr.MATCHED  # 其余层照常


def test_a_fixture_whose_replay_crashes_is_named_and_the_rest_still_recomputed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一场的漏斗重跑出错：只点名这一场（它的冻结卡一并无法复算），其余场照常对平。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        fids = _seed_funnel_fixtures(db)
        _funnel_production(db)
    finally:
        db.close()
    real = tasks.funnel_mod.replay_fixture

    def flaky(
        conn: sqlite3.Connection, fixture_id: int, as_of: str, **kwargs: Any
    ) -> Any:
        if fixture_id == fids[1]:
            raise duckdb.IOException("桥断了")
        return real(conn, fixture_id, as_of, **kwargs)

    monkeypatch.setattr(tasks.funnel_mod, "replay_fixture", flaky)
    report = _funnel_audit(settings, monkeypatch)
    valuation = report.layers["funnel_valuation"]
    assert (valuation.matched, valuation.mismatched, valuation.unresolvable) == (
        2,
        0,
        1,
    )
    (named,) = valuation.to_dict()["unresolvable_keys"]
    assert named["key"] == cr.key_of("funnel", BUSINESS_DATE, fids[1])
    assert named["reason"] == "重跑出错（IOException: 桥断了）"
    cards = {key.key: key for key in report.layers["strategy_query"].keys}
    for sel in "hda":
        assert (
            cards[cr.key_of("frozen", BUSINESS_DATE, fids[1], sel)].verdict
            == cr.UNRESOLVABLE
        )
    assert cards[cr.key_of("frozen", BUSINESS_DATE, fids[0], "h")].verdict == cr.MATCHED


def _write_v4_ledger(root: Path, day: str) -> None:
    """语料树里一份当前版本的日账（只用到版本与业务日）。"""
    path = identity_ledger.batch5_observe_path(root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": identity_ledger.LEDGER_VERSION,
                "business_date": day,
            }
        ),
        encoding="utf-8",
    )


def _tally(rows: int, **verdicts: int) -> dict[str, int]:
    return {
        "rows": rows,
        "matched": verdicts.get("matched", 0),
        "mismatched": verdicts.get("mismatched", 0),
        "unresolvable": verdicts.get("unresolvable", 0),
    }


def test_members_before_the_window_are_listed_but_do_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """窗从 12-01 才起算：11-25 的漏斗行与冻结卡在窗外——照常重跑，但只进
    out_of_window 的参考分布（按决策时刻列条数与「假如比会怎样」），不进层、
    不进判定。窗没覆盖到截至日时具名缺口，不拿「窗口内没有成员」冒充对平。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        _seed_funnel_fixtures(db)
        _funnel_production(db)
    finally:
        db.close()
    report = _funnel_audit(settings, monkeypatch, window_start="2026-12-01")
    assert report.layers["funnel_valuation"].keys == []
    assert report.layers["strategy_query"].keys == []
    assert report.out_of_window["funnel_valuation"] == {QUOTE_AT: _tally(3, matched=3)}
    assert report.out_of_window["strategy_query"] == {QUOTE_AT: _tally(9, matched=9)}
    assert "funnel_valuation" not in report.to_dict()["details"]["by_decision_time"]
    assert any(
        gap.startswith("window: 截至日 2026-11-26 早于观测窗首日 2026-12-01")
        for gap in report.not_recomputed
    )
    assert report.window["start"] == "2026-12-01"


def test_window_is_read_from_the_ledgers_unless_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不给窗首日就从语料树的日账推：首个当前版本日账的业务日是切换当日（单列），
    窗从次日起；没有当前版本的日账=窗未起算（具名缺口，没有窗内成员）。"""
    settings = _settings(tmp_path)
    _seed_db(settings)
    db = connect(settings.db_path)
    try:
        _seed_funnel_fixtures(db)
        _funnel_production(db)
    finally:
        db.close()
    none = _funnel_audit(settings, monkeypatch, window_start=None)
    assert none.window["start"] is None
    assert any(gap.startswith("window: 观测窗未起算") for gap in none.not_recomputed)
    assert none.layers["funnel_valuation"].keys == []
    assert none.out_of_window["funnel_valuation"] == {QUOTE_AT: _tally(3, matched=3)}
    _write_v4_ledger(settings.corpus_root, "2026-11-24")
    started = _funnel_audit(settings, monkeypatch, window_start=None)
    window = started.window
    assert (window["cutover_day"], window["start"]) == ("2026-11-24", "2026-11-25")
    assert started.layers["funnel_valuation"].matched == 3
    assert started.to_dict()["details"]["by_decision_time"]["funnel_valuation"] == {
        QUOTE_AT: _tally(3, matched=3)
    }
    assert "funnel_valuation" not in started.out_of_window
    assert not any(gap.startswith("window:") for gap in started.not_recomputed)


def test_an_out_of_window_backtest_is_counted_not_rerun(
    gold_env: Any, tmp_path: Path
) -> None:
    """窗外的生产回测：默认不重跑（不占语料桥只读锁），只按 run 建立日列成员
    条数，不进层、不进缺口；``reference_rerun`` 才整跑一次，结果只进参考分布。"""
    settings = _settings(tmp_path)
    with gold_env(league_rows(12)) as (face, duck_con, store):
        _backtest(face, duck_con, store, settings)
        store.close()
    counted = _audit(settings, later=True, window_start=THROUGH)
    detail = counted.details["backtest_rerun"]
    members = detail["members"]
    assert (detail["rerun"], detail["in_window"]) == (False, False)
    assert members["predictions"] > 0
    assert counted.out_of_window == {
        "backtest": {
            detail["run_day"]: _tally(
                members["predictions"] + members["bets"] + members["folds"]
            )
        }
    }
    assert [name for name in counted.layers if name.startswith("backtest")] == []
    assert not any(gap.startswith("backtest") for gap in counted.not_recomputed)
    assert counted.drifted_inputs == {}
    reference = _audit(settings, later=True, window_start=THROUGH, reference_rerun=True)
    assert reference.details["backtest_rerun"]["rerun"] is True
    assert [name for name in reference.layers if name.startswith("backtest")] == []
    assert reference.drifted_inputs == {}
    assert reference.out_of_window["backtest_predictions"] == {
        detail["run_day"]: _tally(
            members["predictions"], matched=members["predictions"]
        )
    }
    # 参考重跑的两侧差异样例留在 details：同输入没有漂移，没有差异可列
    assert reference.details["backtest_reference"]["backtest_predictions"] == {}
    # gold 重建后参考重跑：漂移只体现为参考分布里的无法复算与差异样例，
    # 不进 drifted_inputs
    rows = league_rows(13)
    rows[0]["home_goals"] += 1
    with gold_env(rows) as (_face, _duck, store):
        root = store.gold_path(GOLD_PROVIDER, GOLD_DATASET)
        silver.write_dataset_meta(
            root,
            {
                "gold_version": gold.GOLD_VERSION,
                "built_at": "2026-12-20T00:00:00+00:00",
                "rows": len(rows),
                "maturity_today": "2026-12-20",
                "input_digests": {"srct/fixture_universe": silver.dataset_digest(root)},
            },
        )
        store.close()
    drifted = _audit(settings, later=True, window_start=THROUGH, reference_rerun=True)
    assert drifted.drifted_inputs == {}
    assert drifted.out_of_window["backtest_run"] == {
        detail["run_day"]: _tally(1, unresolvable=1)
    }
    kept = drifted.details["backtest_reference"]
    assert kept["backtest_run"]["different"] == 1
    assert kept["backtest_predictions"]["keys"] > 0
    assert kept["backtest_predictions"]["different"] >= 1
    assert {"key", "recorded", "recomputed"} <= set(
        kept["backtest_predictions"]["sample"][0]
    )
