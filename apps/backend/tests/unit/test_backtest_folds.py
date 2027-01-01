"""训练折留痕测试（qdr2 票 01：折可独立回读）。

合成 gold 行喂真实引擎（gold_env 夹具；行构造器本地定义——importlib 模式下
跨文件不可裸 import）：每个决策周一折、未拟合周带理由、成员清单 sidecar
可复原且摘要可校验；稳定性=追加未来数据/赛果更正后旧行不动、较早折的成员
与窗口不变、标签版本随赛果数据变化；write-once / append-only 约束；sidecar
先于行落盘。稳定性用例在真研究库连接上跑（引擎的生产写口）。真源网络永不
进测试。
"""

from __future__ import annotations

import gzip
import hashlib
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import gold as gold_mod
from goalx_backend.data import mapping, silver
from goalx_backend.data import results as data_results
from goalx_backend.data.corpus_store import GOLD_DATASET, GOLD_PROVIDER
from goalx_backend.db import connect_research
from goalx_backend.evaluation import backtest as bt
from goalx_backend.modelling.dc_model import TrainingRow, TrainingRun
from goalx_backend.models import DrawResultInput

STRENGTH = {"A": 0.5, "B": 0.2, "C": -0.1, "D": -0.3, "E": 0.0, "F": -0.4}
ERA1_BALANCED = (2.30, 3.30, 3.10)  # 与实力无关的固定盘
START = date(2016, 8, 6)  # 周六开踢；首 ISO 周 2016-W31，窗口起点 2016-08-01
PARAMS = bt.BacktestParams(competitions=("E0",), min_train_matches=9)
# 折行里「同锚输入」的字段：同成员集重跑（快照换了）也必须逐值相同
SAME_ANCHOR_KEYS = (
    "status",
    "cutoff",
    "n_train",
    "train_window_start",
    "train_window_end",
    "members_sha256",
    "members_ref",
    "data_fingerprint",
    "model_fingerprint",
    "feature_version",
)


def _row(
    sid: str,
    day: str,
    home: str,
    away: str,
    gh: int,
    ga: int,
    *,
    psc: tuple[float, float, float] | None = ERA1_BALANCED,
) -> dict[str, Any]:
    """gold match_features 种子行（era1；收盘三元组按需给）。"""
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
        "psc_home": psc[0] if psc else None,
        "psc_draw": psc[1] if psc else None,
        "psc_away": psc[2] if psc else None,
        "version": gold_mod.GOLD_VERSION,
    }


def league_rows(rounds: int, *, start: date = START) -> list[dict[str, Any]]:
    """合成联赛：每周六 3 场（6 队），泊松得分固定种子（轮主序——前缀稳定）。"""
    rng = np.random.default_rng(21)
    teams = sorted(STRENGTH)
    rows: list[dict[str, Any]] = []
    sid = 8000
    for round_no in range(rounds):
        day = (start + timedelta(days=7 * round_no)).isoformat()
        for i in range(3):
            home, away = teams[i], teams[5 - i]
            lam_h = float(np.exp(0.3 + STRENGTH[home] - STRENGTH[away]))
            lam_a = float(np.exp(STRENGTH[away] - STRENGTH[home]))
            sid += 1
            rows.append(
                _row(
                    str(sid),
                    day,
                    home,
                    away,
                    int(rng.poisson(lam_h)),
                    int(rng.poisson(lam_a)),
                )
            )
    return rows


def week_keys(first: int, last: int) -> list[str]:
    """2016 年 ISO 周键闭区间。"""
    return [f"2016-W{week}" for week in range(first, last + 1)]


def by_week(folds: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(fold["week_key"]): fold for fold in folds}


def _dataset_level(label_version: dict[str, Any]) -> dict[str, Any]:
    """``label_version`` 的数据集级键（去掉逐场指针 ``per_match``）。"""
    return {key: value for key, value in label_version.items() if key != "per_match"}


@contextmanager
def _research(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """真研究库连接（引擎的生产写口；自动迁移到含 backtest_folds 的 v13）。"""
    conn = connect_research(tmp_path / "research.db")
    try:
        yield conn
    finally:
        conn.close()


def _pin_gold_meta(store: Any, n_rows: int) -> str:
    """
    按生产 gold 构建的 _meta 契约重钉输入摘要，返回摘要。

    真构建的 input_digests=输入 silver parquet 的内容摘要，数据变则摘要变；
    夹具直写 gold parquet、无 silver 层，_meta 里是罐头值 deadbeef。这里以
    gold parquet 自身的内容摘要充当「这一版赛果数据」的标识（同一
    silver.dataset_digest），构建戳保持夹具原值——两版之间只有摘要变。
    """
    root = store.gold_path(GOLD_PROVIDER, GOLD_DATASET)
    digest = silver.dataset_digest(root)
    silver.write_dataset_meta(
        root,
        {
            "gold_version": gold_mod.GOLD_VERSION,
            "built_at": "2026-10-08T00:00:00",
            "rows": n_rows,
            "maturity_today": "2026-10-08",
            "input_digests": {"srct/fixture_universe": digest},
        },
    )
    return digest


def _sidecar(store: Any, fold: dict[str, Any]) -> Path:
    return store.root / str(fold["members_ref"])


def _assert_members_and_window(
    store: Any, fold: dict[str, Any], rows: list[dict[str, Any]]
) -> None:
    """成员=截止时的训练池（逐场同比分、定序）；训练窗=实际比赛日；sidecar 可校验。"""
    cutoff = str(fold["cutoff"])
    members = bt.read_fold_members(store, fold)
    assert len(members) == fold["n_train"]
    expected = {
        str(r["sid"]): (
            r["kickoff"].date().isoformat(),
            r["home"],
            r["away"],
            r["home_goals"],
            r["away_goals"],
        )
        for r in rows
        if r["kickoff"].date().isoformat() <= cutoff
    }
    assert {m["sid"] for m in members} == set(expected)
    for m in members:
        assert (
            m["match_date"],
            m["home"],
            m["away"],
            m["fthg"],
            m["ftag"],
        ) == expected[m["sid"]]
    assert members == sorted(
        members, key=lambda m: (m["match_date"], m["home"], m["away"], m["sid"])
    )
    # 训练窗=成员实际比赛日上下界（≠ 截止：周赛制下总早于截止）
    dates = [m["match_date"] for m in members]
    assert fold["train_window_start"] == (min(dates) if dates else None)
    assert fold["train_window_end"] == (max(dates) if dates else None)
    # sidecar：内容寻址路径、解压字节 sha256=members_sha256
    path = _sidecar(store, fold)
    assert str(fold["members_ref"]).startswith("reports/backtest-folds/members/")
    assert path.name == f"{fold['members_sha256']}.jsonl.gz"
    payload = gzip.decompress(path.read_bytes())
    assert hashlib.sha256(payload).hexdigest() == fold["members_sha256"]


def _assert_versions(fold: dict[str, Any]) -> None:
    """版本三列：特征定义版本/标签版本（数据集级）/各输入版本（拿不到的键=null）。"""
    assert re.fullmatch(r"[0-9a-f]{16}", str(fold["feature_version"]))
    assert fold["label_version"]["level"] == "dataset"
    assert fold["label_version"]["source"] == "srct/fixture_universe"
    assert fold["label_version"]["digest"] == "deadbeef"  # 夹具 _meta 原值
    assert fold["label_version"]["gold_version"] == gold_mod.GOLD_VERSION
    inputs = fold["input_versions"]
    assert inputs["schema"] == bt.FOLD_INPUT_VERSIONS_SCHEMA
    assert inputs["gold"]["gold_version"] == gold_mod.GOLD_VERSION
    assert inputs["gold"]["built_at"] == "2026-10-08T00:00:00"
    assert inputs["gold_input_digests"] == {"srct/fixture_universe": "deadbeef"}
    assert inputs["silver_meta_on_disk"] == {
        "srct/fixture_universe": None
    }  # 夹具无 silver 层
    assert inputs["feature_version"] == fold["feature_version"]
    pytest.importorskip("lightgbm")
    assert inputs["implementation"]["lightgbm"]
    assert "build_publications" not in inputs  # 没读的输入不挂空键


def test_every_decision_week_has_one_fold_row_with_full_fields(gold_env) -> None:
    """每个决策周一折：字段齐全、成员可复原、窗口/截止口径分明、未拟合折带理由。"""
    rows = league_rows(6)
    dates_by_week: dict[str, set[str]] = {}
    for row in rows:
        week = bt.match_week_key(row["kickoff"].date().isoformat())
        dates_by_week.setdefault(week, set()).add(row["kickoff"].date().isoformat())
    with gold_env(rows) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="folds")
        run_id = result.run_id
        folds = bt.fold_rows(face, run_id)
    assert [f["week_key"] for f in folds] == week_keys(31, 36)
    # 前 3 周池 0/3/6 行不足；其后每周全池重拟合
    assert [f["status"] for f in folds] == ["thin_train"] * 3 + ["fit"] * 3
    assert result.skipped["thin_train_weeks"] == 3
    assert {f["feature_version"] for f in folds} == {folds[0]["feature_version"]}
    for fold in folds:
        assert fold["run_id"] == run_id
        assert fold["competition"] == "E0"
        assert fold["created_at"]
        first_day = min(dates_by_week[str(fold["week_key"])])
        expected_cutoff = (
            date.fromisoformat(first_day) - timedelta(days=1)
        ).isoformat()
        assert fold["cutoff"] == expected_cutoff
        _assert_members_and_window(store, fold, rows)
        _assert_versions(fold)
        if fold["status"] == "thin_train":
            assert fold["reason"] == (
                f"训练池 {fold['n_train']} 行 < min_train_matches 9"
            )
            assert fold["data_fingerprint"] is None
            assert fold["model_fingerprint"] is None
        else:
            assert fold["reason"] is None
            assert re.fullmatch(r"[0-9a-f]{64}", str(fold["data_fingerprint"]))
            assert re.fullmatch(r"[0-9a-f]{64}", str(fold["model_fingerprint"]))
            assert fold["train_window_end"] < fold["cutoff"]


def test_prediction_rows_join_back_to_their_fit_fold(gold_env) -> None:
    """预测行按（赛事, 周）join 回折：只出自 fit 折，指纹与折的数据指纹同值。"""
    with gold_env(league_rows(6)) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="join")
        folds = bt.fold_rows(face, result.run_id)
        predictions = face.execute(
            """
            SELECT match_date, model_fingerprint FROM backtest_predictions
            WHERE run_id = ?
            """,
            (result.run_id,),
        ).fetchall()
    index = by_week(folds)
    for pred in predictions:
        fold = index[bt.match_week_key(str(pred["match_date"]))]
        assert fold["status"] == "fit"
        assert str(pred["model_fingerprint"]) == fold["data_fingerprint"]
    assert {bt.match_week_key(str(p["match_date"])) for p in predictions} == {
        f["week_key"] for f in folds if f["status"] == "fit"
    }


def test_pre_start_weeks_train_but_are_not_folds(gold_env) -> None:
    """窗口前的周只进训练池（不产生决策），不落折；首决策周成员=全部热身行。"""
    warmup = league_rows(3, start=date(2016, 7, 9))
    for row in warmup:
        row["sid"] = f"j{row['sid']}"
    rows = [*warmup, *league_rows(3)]
    with gold_env(rows) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="warmup")
        folds = bt.fold_rows(face, result.run_id)
        first = bt.read_fold_members(store, folds[0])
    assert result.skipped["pre_start_matches"] == 9
    assert [f["week_key"] for f in folds] == week_keys(31, 33)
    assert all(f["status"] == "fit" for f in folds)
    assert {m["sid"] for m in first} == {str(r["sid"]) for r in warmup}


def test_fit_failed_week_keeps_reason_and_members(gold_env, monkeypatch) -> None:
    """拟合失败的周同样落行：理由可回读、成员在、无模型指纹、零预测。"""

    def _unidentifiable(*args: object, **kwargs: object) -> None:
        raise ValueError("不可辨识")

    monkeypatch.setattr(bt, "fit_dc_model", _unidentifiable)
    with gold_env(rows=league_rows(6)) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="fit-fail")
        folds = bt.fold_rows(face, result.run_id)
        failed = folds[3]
        members = bt.read_fold_members(store, failed)
    assert [f["status"] for f in folds] == ["thin_train"] * 3 + ["fit_failed"] * 3
    assert result.skipped["fit_failed_weeks"] == 3
    assert result.predictions == 0
    assert failed["reason"] == "不可辨识"
    assert failed["data_fingerprint"] is None
    assert failed["model_fingerprint"] is None
    assert [m["sid"] for m in members] == [str(r["sid"]) for r in league_rows(6)[:9]]


def test_appending_later_data_leaves_earlier_folds_and_old_run_untouched(
    gold_env, tmp_path
) -> None:
    """
    核心稳定性（在真研究库上）：追加更晚的数据后重跑——

    - 旧 run 的折行与 sidecar 字节逐值不动（append-only）；
    - 两 run 共有的较早折：同锚输入逐值相同（成员哈希/窗口/成员数/模型身份/
      特征版本），且共用同一份内容寻址 sidecar；
    - 覆盖新数据的周成为新折；标签/输入版本如实记新快照（数据集级摘要变）。
    """
    v1 = league_rows(6)
    v2 = league_rows(9)
    new_sids = {str(r["sid"]) for r in v2[len(v1) :]}
    with gold_env(v1) as (face, duck_con, store):
        digest1 = _pin_gold_meta(store, len(v1))
        with _research(tmp_path) as rconn:
            run1 = bt.run_backtest(
                rconn, duck_con, store, PARAMS, label="v1", fingerprint_conn=face
            )
            folds1 = bt.fold_rows(rconn, run1.run_id)
            sidecars1 = {
                str(f["members_ref"]): _sidecar(store, f).read_bytes() for f in folds1
            }
    with gold_env(v2) as (face, duck_con, store):
        digest2 = _pin_gold_meta(store, len(v2))
        with _research(tmp_path) as rconn:
            run2 = bt.run_backtest(
                rconn, duck_con, store, PARAMS, label="v2", fingerprint_conn=face
            )
            assert bt.fold_rows(rconn, run1.run_id) == folds1  # 旧行不动
            folds2 = bt.fold_rows(rconn, run2.run_id)
    assert run2.run_id != run1.run_id
    assert digest2 != digest1  # 新快照=新的一版赛果数据
    assert [f["week_key"] for f in folds2] == week_keys(31, 39)
    index2 = by_week(folds2)
    for fold1 in folds1:
        fold2 = index2[str(fold1["week_key"])]
        for key in SAME_ANCHOR_KEYS:
            assert fold2[key] == fold1[key], key
        assert fold2["label_version"] != fold1["label_version"]
        assert fold2["label_version"]["digest"] == digest2
        assert (
            fold2["input_versions"]["gold_input_digests"]
            != (fold1["input_versions"]["gold_input_digests"])
        )
        # 旧 sidecar 字节不动（run2 的同锚折共用同一路径）
        assert (
            _sidecar(store, fold1).read_bytes() == sidecars1[str(fold1["members_ref"])]
        )
    for week in week_keys(37, 39):  # 新折：决策周在新数据里
        fold = index2[week]
        assert fold["status"] == "fit"
        sids = {m["sid"] for m in bt.read_fold_members(store, fold)}
        if week == "2016-W37":  # 截止早于新数据：成员仍是 v1 全体
            assert not sids & new_sids
            assert fold["n_train"] == len(v1)
        else:
            assert sids & new_sids
    for fold in folds2:
        assert fold["label_version"]["gold_built_at"] == "2026-10-08T00:00:00"


def _label_shas(store: Any, folds: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """各折逐场标签版本：周键 → (sid → label_sha)。"""
    return {
        str(fold["week_key"]): {
            cell["sid"]: cell["label_sha"] for cell in bt.read_fold_labels(store, fold)
        }
        for fold in folds
    }


def _fold_after_correction(  # 逐折比对读入面：两折+两周标签版本+成员+摘要+目标场
    fold1: dict[str, Any],
    fold2: dict[str, Any],
    *,
    shas1: dict[str, str],
    shas2: dict[str, str],
    members2: list[dict[str, Any]],
    digests: tuple[str, str],
    target_sid: str,
    new_score: tuple[int, int],
) -> bool:
    """更正前后同一折的逐值比对；返回该折成员是否含被更正的那一场。"""
    digest1, digest2 = digests
    assert fold2["label_version"]["digest"] == digest2
    assert fold1["label_version"]["digest"] == digest1
    # 构建戳未变：数据集级的差别只来自赛果数据本身
    assert _dataset_level(fold2["label_version"]) == _dataset_level(
        fold1["label_version"]
    ) | {"digest": digest2}
    has_target = target_sid in {m["sid"] for m in members2}
    for key in ("cutoff", "n_train", "feature_version"):
        assert fold2[key] == fold1[key]
    per1 = fold1["label_version"]["per_match"]
    per2 = fold2["label_version"]["per_match"]
    if not has_target:
        assert fold2["members_sha256"] == fold1["members_sha256"]
        assert fold2["members_ref"] == fold1["members_ref"]
        assert shas2 == shas1
        assert per2 == per1
        return False
    assert fold2["members_sha256"] != fold1["members_sha256"]
    assert fold2["members_ref"] != fold1["members_ref"]
    member = next(m for m in members2 if m["sid"] == target_sid)
    assert (member["fthg"], member["ftag"]) == new_score
    if fold2["status"] == "fit":
        assert fold2["data_fingerprint"] != fold1["data_fingerprint"]
    # 逐场标签版本：只有被更正的那一场换版本，同折其余成员逐值不变
    assert shas1.keys() == shas2.keys()
    changed = {sid for sid in shas1 if shas1[sid] != shas2[sid]}
    assert changed == {target_sid}
    assert per2 != per1
    return True


def test_score_correction_bumps_label_version_and_only_affected_members(
    gold_env, tmp_path
) -> None:
    """赛果更正：标签版本（数据集级摘要）必变；只有含该场的折成员变；旧折应用当时的标签仍可回读。"""
    rows = league_rows(7)
    corrected = [dict(r) for r in rows]
    target = corrected[3]
    target_sid = str(target["sid"])
    old_score = (int(target["home_goals"]), int(target["away_goals"]))
    target["home_goals"] = old_score[0] + 1
    new_score = (old_score[0] + 1, old_score[1])
    with gold_env(rows) as (face, duck_con, store):
        digest1 = _pin_gold_meta(store, len(rows))
        with _research(tmp_path) as rconn:
            run1 = bt.run_backtest(
                rconn, duck_con, store, PARAMS, label="before", fingerprint_conn=face
            )
            folds1 = bt.fold_rows(rconn, run1.run_id)
            members1 = {
                str(f["week_key"]): bt.read_fold_members(store, f) for f in folds1
            }
    with gold_env(corrected) as (face, duck_con, store):
        digest2 = _pin_gold_meta(store, len(corrected))
        with _research(tmp_path) as rconn:
            run2 = bt.run_backtest(
                rconn, duck_con, store, PARAMS, label="after", fingerprint_conn=face
            )
            assert bt.fold_rows(rconn, run1.run_id) == folds1  # 旧行不动
            folds2 = bt.fold_rows(rconn, run2.run_id)
            members2 = {
                str(f["week_key"]): bt.read_fold_members(store, f) for f in folds2
            }
    assert digest2 != digest1
    assert [f["week_key"] for f in folds2] == [f["week_key"] for f in folds1]
    with gold_env(corrected) as (_face, _duck_con, store):
        shas1 = _label_shas(store, folds1)
        shas2 = _label_shas(store, folds2)
        touched = [
            str(fold2["week_key"])
            for fold1, fold2 in zip(folds1, folds2, strict=True)
            if _fold_after_correction(
                fold1,
                fold2,
                shas1=shas1[str(fold2["week_key"])],
                shas2=shas2[str(fold2["week_key"])],
                members2=members2[str(fold2["week_key"])],
                digests=(digest1, digest2),
                target_sid=target_sid,
                new_score=new_score,
            )
        ]
    # 目标场在 W32：W31/W32 的截止早于它，成员不含；W33 起每折都含
    assert touched == week_keys(33, 37)
    old = next(m for m in members1["2016-W33"] if m["sid"] == target_sid)
    assert (old["fthg"], old["ftag"]) == old_score  # 旧折：应用当时的标签


def test_same_run_rewalk_never_duplicates_or_rewrites_folds(
    gold_env, monkeypatch
) -> None:
    """write-once：同 run 同内容重走幂等（不产生重复行）；成员不同=改写历史，拒绝。"""
    original = bt._walk_competition

    def twice(*args: object, **kwargs: object) -> None:
        original(*args, **kwargs)
        original(*args, **kwargs)

    monkeypatch.setattr(bt, "_walk_competition", twice)
    with gold_env(league_rows(6)) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="rewalk")
        run_id = result.run_id
        folds = bt.fold_rows(face, run_id)
        count = face.execute(
            "SELECT COUNT(*) FROM backtest_folds WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
        # 异内容重写（同 run 同周、成员不同）→ fail-loud
        prov = bt._FoldProvenance(
            root=store.root,
            versions={},
            feature_version="x",
            label_base={},
            input_versions="{}",
        )
        with pytest.raises(RuntimeError, match="拒绝改写"):
            bt._record_fold(
                face,
                prov,
                bt._Fold(run_id, "E0", "2016-W34", "2016-08-26", ()),
                status="fit",
            )
    assert count == len(folds) == len({f["week_key"] for f in folds})
    assert [f["week_key"] for f in folds] == week_keys(31, 36)


def test_backtest_folds_is_append_only(gold_env) -> None:
    """折一经落账不改不删（触发器兜底「不得改变较早训练折」）。"""
    with gold_env(league_rows(4)) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="append-only")
        for sql in (
            "UPDATE backtest_folds SET reason = 'x' WHERE run_id = ?",
            "DELETE FROM backtest_folds WHERE run_id = ?",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                face.execute(sql, (result.run_id,))
        assert len(bt.fold_rows(face, result.run_id)) == 4


def test_sidecar_write_failure_leaves_no_fold_row(gold_env, monkeypatch) -> None:
    """先写 sidecar 再插行：写盘失败即整 run 失败，不留任何无 sidecar 的折行/预测行。"""

    def _disk_full(*args: object, **kwargs: object) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(bt, "_write_members_sidecar", _disk_full)
    with gold_env(league_rows(6)) as (face, duck_con, store):
        with pytest.raises(OSError, match="disk full"):
            bt.run_backtest(face, duck_con, store, PARAMS, label="disk-full")
        run = face.execute(
            "SELECT id, status FROM backtest_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        for table in ("backtest_folds", "backtest_predictions", "backtest_bets"):
            left = face.execute(
                f"SELECT COUNT(*) FROM {table} WHERE run_id = ?", (run["id"],)
            ).fetchone()[0]
            assert left == 0, table
        assert str(run["status"]) == "failed"


def test_read_fold_members_rejects_missing_or_tampered_sidecar(gold_env) -> None:
    """读口自证：sidecar 缺席/摘要不符/形状版本不识一律报错，不返回残缺清单。"""
    with gold_env(league_rows(5)) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="tamper")
        fold = bt.fold_rows(face, result.run_id)[-1]
        path = _sidecar(store, fold)
        path.unlink()
        with pytest.raises(FileNotFoundError):
            bt.read_fold_members(store, fold)
        path.write_bytes(gzip.compress(b'{"schema": 1}\n', mtime=0))
        with pytest.raises(RuntimeError, match="摘要不符"):
            bt.read_fold_members(store, fold)
        forged = b'{"schema": 999}\n'
        path.write_bytes(gzip.compress(forged, mtime=0))
        with pytest.raises(RuntimeError, match="形状版本"):
            bt.read_fold_members(
                store, fold | {"members_sha256": hashlib.sha256(forged).hexdigest()}
            )


def test_model_fingerprint_separates_config_from_data(gold_env) -> None:
    """同数据不同半衰期：数据指纹同、模型身份不同；DC 模型身份=生产工件身份公式。"""
    rows = league_rows(6)
    with gold_env(rows) as (face, duck_con, store):
        base = bt.run_backtest(face, duck_con, store, PARAMS, label="half-365")
        alt = bt.run_backtest(
            face,
            duck_con,
            store,
            bt.BacktestParams(
                competitions=("E0",), min_train_matches=9, half_life_days=180.0
            ),
            label="half-180",
        )
        folds = bt.fold_rows(face, base.run_id)
        alts = bt.fold_rows(face, alt.run_id)
    for fold, other in zip(folds, alts, strict=True):
        assert other["members_sha256"] == fold["members_sha256"]
        assert other["feature_version"] == fold["feature_version"]  # 半衰期不是特征
        if fold["status"] != "fit":
            continue
        assert other["data_fingerprint"] == fold["data_fingerprint"]
        assert other["model_fingerprint"] != fold["model_fingerprint"]
    fold = folds[-1]
    artifact = bt.fit_dc_model(
        [
            TrainingRow(
                m["match_date"], m["home"], m["away"], int(m["fthg"]), int(m["ftag"])
            )
            for m in bt.read_fold_members(store, fold)
        ],
        competition="E0",
        half_life_days=PARAMS.half_life_days,
    )
    assert artifact.data_fingerprint == fold["data_fingerprint"]
    assert TrainingRun(base=artifact).artifact_id() == fold["model_fingerprint"]


def test_gbm_folds_track_sample_members_not_walk_pool(gold_env) -> None:
    """GBM 线折成员=实际进样本的行（无公平基准的行不在）；训练窗尾=实际最大比赛日。"""
    pytest.importorskip("lightgbm")
    rows = league_rows(6)
    rows[3] = _row(  # W32 一场无收盘价：进 DC 训练池，但不是 GBM 样本
        str(rows[3]["sid"]),
        rows[3]["kickoff"].date().isoformat(),
        str(rows[3]["home"]),
        str(rows[3]["away"]),
        int(rows[3]["home_goals"]),
        int(rows[3]["away_goals"]),
        psc=None,
    )
    orphan = str(rows[3]["sid"])
    with gold_env(rows) as (face, duck_con, store):
        dc = bt.fold_rows(
            face,
            bt.run_backtest(face, duck_con, store, PARAMS, label="dc").run_id,
        )
        gbm = bt.fold_rows(
            face,
            bt.run_backtest(
                face,
                duck_con,
                store,
                bt.BacktestParams(
                    competitions=("E0",), min_train_matches=9, model="gbm"
                ),
                label="gbm",
            ).run_id,
        )
        # Week 34 has nine games but only eight usable fair prices.
        assert gbm[3]["n_train"] == 8
        assert gbm[3]["status"] == "thin_train"
        assert gbm[3]["members_ref"]
        assert "8" in gbm[3]["reason"]
        gbm_members = {str(f["week_key"]): bt.read_fold_members(store, f) for f in gbm}
        dc_members = {str(f["week_key"]): bt.read_fold_members(store, f) for f in dc}
    assert [f["status"] for f in gbm] == ["thin_train"] * 4 + ["fit"] * 2
    assert gbm[0]["feature_version"] != dc[0]["feature_version"]
    for fold, dc_fold in zip(gbm, dc, strict=True):
        week = str(fold["week_key"])
        sids = {m["sid"] for m in gbm_members[week]}
        dc_sids = {m["sid"] for m in dc_members[week]}
        assert len(sids) == fold["n_train"]
        assert sids <= dc_sids
        # 无价场在 W32：W31/W32 的截止早于它，两线成员相同；W33 起它在 DC
        # 训练池里、不在 GBM 样本里
        in_pool = week not in ("2016-W31", "2016-W32")
        assert (orphan in dc_sids) is in_pool
        assert orphan not in sids
        assert fold["n_train"] == dc_fold["n_train"] - int(in_pool)
        if fold["status"] == "fit":
            assert str(fold["data_fingerprint"]).startswith("lgbm-")
            # GBM 工件的 train_window_end=cutoff；折行记的是实际最大训练比赛日
            assert fold["train_window_end"] < fold["cutoff"]
            assert fold["train_window_end"] == max(
                m["match_date"] for m in gbm_members[week]
            )


def test_feature_version_tracks_definition_not_data() -> None:
    """特征定义版本：只随特征列集/公平链/实现版本变，模型线之间不同。"""
    dc = bt.feature_version(bt.BacktestParams(), {})
    assert dc == bt.feature_version(bt.BacktestParams(), {})
    assert dc != bt.feature_version(bt.BacktestParams(model="gbm"), {})
    gbm = bt.BacktestParams(model="gbm")
    assert bt.feature_version(gbm, {}) != bt.feature_version(
        gbm, {"goalx-backend": "0.1.1"}
    )
    assert bt.feature_version(gbm, {}) != bt.feature_version(
        gbm, {"fair_source": "psc"}
    )


def test_research_v13_folds_table_shape() -> None:
    """研究库 v13：列序、唯一键、append-only 触发器。"""
    conn = connect_research(":memory:")
    try:
        cols = [
            str(r["name"]) for r in conn.execute("PRAGMA table_info(backtest_folds)")
        ]
        uniques = {
            tuple(
                str(c[2])
                for c in conn.execute(f'PRAGMA index_info("{idx[1]}")').fetchall()
            )
            for idx in conn.execute("PRAGMA index_list(backtest_folds)").fetchall()
            if int(idx[2]) and str(idx[3])
        }
        triggers = {
            str(r["name"])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
                " AND tbl_name='backtest_folds'"
            )
        }
    finally:
        conn.close()
    assert cols == [
        "id",
        "run_id",
        "competition",
        "week_key",
        "status",
        "cutoff",
        "train_window_start",
        "train_window_end",
        "n_train",
        "data_fingerprint",
        "model_fingerprint",
        "feature_version",
        "label_version",
        "input_versions",
        "members_sha256",
        "members_ref",
        "reason",
        "created_at",
    ]
    assert uniques == {("run_id", "competition", "week_key")}
    assert triggers == {"backtest_folds_no_update", "backtest_folds_no_delete"}


# ---- 逐场标签版本（quant-data-repair 票 01 第三批） ----


_KICKOFF_SEQ = count()  # 逐场错开开球日：fixtures 按对阵+开球去重，别撞同一场


def _linked_result(
    db: sqlite3.Connection, row: dict[str, Any], *, score: tuple[int, int], **facts: str
) -> int:
    """运行面一场：已确认链到 gold 行的 sid + 正式赛果（首见/发布时刻可指定）。"""
    competition = fx_store.upsert_competition(db, "英超")
    kickoff = row["kickoff"] + timedelta(days=next(_KICKOFF_SEQ))
    fid = fx_store.upsert_fixture(
        db,
        competition,
        kickoff.isoformat() + "+00:00",
        fx_store.upsert_team(db, row["home"]),
        fx_store.upsert_team(db, row["away"]),
    )
    mapping.link_fixture_sid(
        db, fid, str(row["sid"]), method="manual", now="2016-08-14T00:00:00+00:00"
    )
    data_results.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=fid, home_goals=score[0], away_goals=score[1], source="uniform"
        ),
    )
    if facts:
        sets = ", ".join(f"{key} = ?" for key in facts)
        db.execute(
            f"UPDATE draw_results SET {sets} WHERE fixture_id = ?",
            (*facts.values(), fid),
        )
    db.commit()
    return fid


def test_every_fold_records_per_match_label_versions(gold_env) -> None:
    """每折逐场记标签版本：内容寻址 sidecar、与成员清单同行序同比分、指针入账。"""
    rows = league_rows(6)
    with gold_env(rows) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="labels")
        folds = bt.fold_rows(face, result.run_id)
        paths: set[str] = set()
        for fold in folds:
            per = fold["label_version"]["per_match"]
            assert per["schema"] == bt.FOLD_LABELS_SCHEMA
            assert (per["n"], per["with_result_facts"]) == (fold["n_train"], 0)
            labels = bt.read_fold_labels(store, fold)
            members = bt.read_fold_members(store, fold)
            assert labels is not None
            assert len(labels) == fold["n_train"]
            # 与成员清单逐行对齐：同序、同场、应用当时的比分
            assert [(c["sid"], c["fthg"], c["ftag"]) for c in labels] == [
                (m["sid"], m["fthg"], m["ftag"]) for m in members
            ]
            assert all(re.fullmatch(r"[0-9a-f]{16}", c["label_sha"]) for c in labels)
            # 研究库连接上没有运行面赛果表：正式赛果事实如实留空
            assert all(c["result"] is None for c in labels)
            # sidecar：内容寻址路径、解压字节 sha256=per_match.sha256
            path = store.root / str(per["ref"])
            assert str(per["ref"]).startswith("reports/backtest-folds/labels/")
            assert path.name == f"{per['sha256']}.jsonl.gz"
            payload = gzip.decompress(path.read_bytes())
            assert hashlib.sha256(payload).hexdigest() == per["sha256"]
            # 逐场版本摘要=各成员 label_sha 再摘要（16 hex）
            assert re.fullmatch(r"[0-9a-f]{16}", per["digest"])
            paths.add(str(per["ref"]))
        # 数据集级键不动（只加不改）
        assert folds[0]["label_version"]["level"] == "dataset"
        assert folds[0]["label_version"]["digest"] == "deadbeef"
    # 同一场比分未变 → 同一个版本号；空折（训练池 0 行）只有表头
    first_two = bt.read_fold_labels(store, folds[0])
    assert first_two == []
    week4, week5 = (bt.read_fold_labels(store, f) for f in folds[3:5])
    shared = {c["sid"]: c["label_sha"] for c in week4}
    assert all(shared[c["sid"]] == c["label_sha"] for c in week5[: len(week4)])
    assert len(paths) == len({f["members_sha256"] for f in folds})


def test_label_versions_carry_confirmed_result_facts(gold_env, db) -> None:
    """有已确认链的成员带正式赛果事实：比分是否一致、本机首见是否不晚于训练截止。"""
    rows = league_rows(6)
    target, other = rows[3], rows[4]  # W32 的两场：W33 起每折都含
    target_sid, other_sid = str(target["sid"]), str(other["sid"])
    # 目标场：正式赛果与 gold 比分一致，首见 2016-09-01（W33/W34 截止晚于它之前）
    _linked_result(
        db,
        target,
        score=(int(target["home_goals"]), int(target["away_goals"])),
        first_seen_at="2016-09-01T10:00:00+00:00",
        published_at="2016-08-13T14:05:00+00:00",
    )
    # 另一场：正式赛果改过一次且与 gold 比分不一致（gold 快照里的标签不是终版）
    fid = _linked_result(
        db, other, score=(0, 0), first_seen_at="2016-08-13T00:00:00+00:00"
    )
    data_results.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=fid,
            home_goals=7,
            away_goals=0,
            source="manual",
            correction_reason="记错",
        ),
    )
    db.commit()
    with gold_env(rows) as (face, duck_con, store):
        result = bt.run_backtest(
            face, duck_con, store, PARAMS, label="labels-face", fingerprint_conn=db
        )
        folds = {str(f["week_key"]): f for f in bt.fold_rows(face, result.run_id)}
        by_week: dict[str, dict[str, dict[str, Any]]] = {}
        for week, fold in folds.items():
            labels = bt.read_fold_labels(store, fold)
            assert labels is not None
            by_week[week] = {c["sid"]: c for c in labels}
            expected = sum(1 for c in labels if c["sid"] in {target_sid, other_sid})
            assert fold["label_version"]["per_match"]["with_result_facts"] == expected
    assert (
        by_week["2016-W32"].keys().isdisjoint({target_sid, other_sid})
    )  # 截止早于比赛日
    for week in week_keys(33, 36):
        target_cell = by_week[week][target_sid]
        result_facts = target_cell["result"]
        assert result_facts is not None
        assert (
            result_facts["source"],
            result_facts["void"],
            result_facts["revisions"],
        ) == (
            "uniform",
            0,
            0,
        )
        assert result_facts["score_matches"] is True
        assert result_facts["published_at"] == "2016-08-13T14:05:00+00:00"
        # 首见 09-01：W33/W34 的截止（08-19/08-26）早于首见；
        # W35/W36 的截止（09-02/09-09）不晚于首见
        expected_known = week in ("2016-W35", "2016-W36")
        assert result_facts["first_seen_by_cutoff"] is expected_known
        other_cell = by_week[week][other_sid]
        assert other_cell["result"] is not None
        assert other_cell["result"]["revisions"] == 1
        assert (
            other_cell["result"]["score_matches"] is False
        )  # 终版 7-0 ≠ gold 里的标签
        # 未链到运行面的成员照旧只有比分版本
        assert all(
            c["result"] is None
            for sid, c in by_week[week].items()
            if sid not in {target_sid, other_sid}
        )
    # 同一成员同一事实：跨折同一个版本号
    assert (
        by_week["2016-W33"][target_sid]["label_sha"]
        == by_week["2016-W36"][target_sid]["label_sha"]
    )


def test_draw_result_facts_for_sids_needs_confirmed_unique_link(db) -> None:
    """只认已确认链；候选链不作证；多场认领同一 sid 不猜；空库/研究库=空表。"""
    row = league_rows(2)[0]
    confirmed = _linked_result(
        db, row, score=(int(row["home_goals"]), int(row["away_goals"]))
    )
    candidate_row = {**row, "sid": "cand"}
    candidate = _linked_result(db, candidate_row, score=(1, 1))
    db.execute(
        "UPDATE source_match_links SET confirmed_at = NULL WHERE fixture_id = ?",
        (candidate,),
    )
    shared_row = {**row, "sid": "shared"}
    _linked_result(db, shared_row, score=(1, 0))
    _linked_result(db, shared_row, score=(2, 0))  # 第二场也确认到同一 sid
    db.commit()

    facts = data_results.draw_result_facts_for_sids(
        db, [str(row["sid"]), "cand", "shared", "missing"]
    )
    assert set(facts) == {str(row["sid"])}
    fact = facts[str(row["sid"])]
    assert fact.fixture_id == confirmed
    assert (fact.source, fact.void, fact.revisions) == ("uniform", 0, 0)
    assert fact.first_seen_at  # 首写落下
    # 更正一次：修订数 +1、created_at 改写为首见之后的更正时刻、首见不动
    data_results.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=confirmed, home_goals=9, away_goals=9, correction_reason="记错"
        ),
    )
    db.commit()
    revised = data_results.draw_result_facts_for_sids(db, [str(row["sid"])])[
        str(row["sid"])
    ]
    assert (revised.revisions, revised.first_seen_at) == (1, fact.first_seen_at)
    assert (revised.home_goals, revised.away_goals) == (9, 9)
    assert data_results.draw_result_facts_for_sids(db, []) == {}
    research = connect_research(":memory:")
    try:
        assert data_results.draw_result_facts_for_sids(research, ["x"]) == {}
    finally:
        research.close()


def test_read_fold_labels_is_none_for_legacy_rows_and_rejects_tampering(
    gold_env,
) -> None:
    """旧行（无逐场指针）读口给 None 不猜；sidecar 缺席/篡改/条数不符一律报错。"""
    with gold_env(league_rows(5)) as (face, duck_con, store):
        result = bt.run_backtest(face, duck_con, store, PARAMS, label="labels-tamper")
        fold = bt.fold_rows(face, result.run_id)[-1]
    legacy = {**fold, "label_version": _dataset_level(fold["label_version"])}
    assert bt.read_fold_labels(store, legacy) is None
    assert bt.read_fold_labels(store, {"label_version": None}) is None
    path = store.root / str(fold["label_version"]["per_match"]["ref"])
    payload = gzip.decompress(path.read_bytes())
    path.unlink()
    with pytest.raises(FileNotFoundError):
        bt.read_fold_labels(store, fold)
    tampered = payload.replace(b'"fthg"', b'"ftHg"')
    assert tampered != payload
    path.write_bytes(gzip.compress(tampered, mtime=0))
    with pytest.raises(RuntimeError, match="摘要不符"):
        bt.read_fold_labels(store, fold)
    path.write_bytes(gzip.compress(payload, mtime=0))
    short = {
        **fold,
        "label_version": {
            **fold["label_version"],
            "per_match": {
                **fold["label_version"]["per_match"],
                "n": fold["n_train"] + 1,
            },
        },
    }
    with pytest.raises(RuntimeError, match="条数不符"):
        bt.read_fold_labels(store, short)
