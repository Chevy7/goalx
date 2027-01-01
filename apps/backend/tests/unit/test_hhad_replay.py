"""hhad-impl I-04：并列臂回放路径（prereg 指标结构/warm-up/确定性/防前视）。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import duckdb
import pytest

pytest.importorskip("lightgbm")

from goalx_backend.data.jc_hhad_gold import JC_HHAD_GOLD_SCHEMA
from goalx_backend.data.silver import write_partition
from goalx_backend.evaluation import hhad_replay
from goalx_backend.modelling.hhad_arms import HHAD_GBM_FEATURES, MF_PREMATCH_FEATURES

_MF_CORE = (
    "sid",
    "league",
    "kickoff",
    "season",
    "era",
    "home",
    "away",
    "home_goals",
    "away_goals",
    "admin_excluded",
    "ah_close_line_med",
    "ou_close_line_med",
    "fd_ahc_line",
)


def _build_rows() -> list[tuple]:
    """种子面（W31，每联赛 12 行 4 队全配对）+ 预测周（08-20 warm-up 内、
    10-01/02 warm-up 外——face 起点 08-01）。"""
    import random

    rng = random.Random(20261116)
    teams = {
        "英超": ["曼联", "曼城", "阿森纳", "切尔西"],
        "英冠": ["利兹", "桑德兰", "伯恩利", "沃特福德"],
    }
    days = ["01", "02", "03", "04", "05", "06"]
    rows: list[tuple] = []
    for lg, ts in teams.items():
        pairings = [(h, a) for i, h in enumerate(ts) for a in ts[i + 1 :]]
        pairings += [(a, h) for h, a in pairings]  # 双回合=12 行
        for i, (h, a) in enumerate(pairings):
            hg, ag = rng.randint(0, 3), rng.randint(0, 3)
            sup = round((hg - ag) / 2.0, 2)
            rows.append(
                (
                    f"t{lg}{i}",
                    lg,
                    f"2023-08-{days[i % 6]} 20:00",
                    h,
                    a,
                    hg,
                    ag,
                    sup,
                    1.5 + (hg + ag) / 2.0,
                    "psc_proxy",
                )
            )
    rows += [
        ("w1", "英超", "2023-08-20 20:00", "曼联", "曼城", 1, 2, 0.5, 2.5, "psc_proxy"),
        (
            "w2",
            "英超",
            "2023-08-20 21:00",
            "阿森纳",
            "切尔西",
            0,
            0,
            0.0,
            2.0,
            "psc_proxy",
        ),
        (
            "w3",
            "英冠",
            "2023-08-21 20:00",
            "利兹",
            "桑德兰",
            2,
            2,
            1.0,
            2.5,
            "psc_proxy",
        ),
        (
            "w4",
            "英冠",
            "2023-08-21 21:00",
            "伯恩利",
            "沃特福德",
            1,
            1,
            -0.5,
            3.5,
            "psc_proxy",
        ),
        ("v1", "英超", "2023-10-01 20:00", "曼联", "曼城", 3, 1, 0.5, 2.5, "psc_proxy"),
        (
            "v2",
            "英超",
            "2023-10-01 21:00",
            "阿森纳",
            "切尔西",
            1,
            0,
            0.0,
            2.0,
            "psc_proxy",
        ),
        (
            "v3",
            "英冠",
            "2023-10-02 20:00",
            "利兹",
            "桑德兰",
            0,
            1,
            1.0,
            2.5,
            "psc_proxy",
        ),
        (
            "v4",
            "英冠",
            "2023-10-02 21:00",
            "伯恩利",
            "沃特福德",
            2,
            0,
            -0.5,
            3.5,
            "psc_proxy",
        ),
    ]
    return rows


_ROWS = _build_rows()


def _duck_face(rows: list[tuple] | None = None) -> duckdb.DuckDBPyConnection:
    cols = list(dict.fromkeys(list(_MF_CORE) + list(MF_PREMATCH_FEATURES)))
    table_rows = rows if rows is not None else _ROWS
    ddl = ", ".join(
        f"{c} VARCHAR"
        if c in ("sid", "league", "era", "home", "away", "season")
        else f"{c} BOOLEAN"
        if c == "admin_excluded"
        else f"{c} TIMESTAMP"
        if c == "kickoff"
        else f"{c} DOUBLE"
        if c not in ("home_goals", "away_goals")
        else f"{c} INTEGER"
        for c in cols
    )
    con = duckdb.connect()
    con.execute(f"CREATE TABLE match_features ({ddl})")
    # 赛前特征列给定值（Elo 差量随 sup 单调——给 B/C 可学信号）
    for sid, lg, ko, home, away, hg, ag, sup, ou, era in table_rows:
        vals = dict.fromkeys(cols)
        vals.update(
            sid=sid,
            league=lg,
            kickoff=ko,
            season="2023-24",
            era=era,
            home=home,
            away=away,
            home_goals=hg,
            away_goals=ag,
            admin_excluded=False,
            ah_close_line_med=sup,
            ou_close_line_med=ou,
            fd_ahc_line=-sup,
            elo_home_pre=1500.0 + 100 * sup,
            elo_away_pre=1500.0 - 100 * sup,
        )
        con.execute(
            f"INSERT INTO match_features VALUES ({', '.join('?' * len(cols))})",
            [vals[c] for c in cols],
        )
    return con


def _jc_gold_parquet(tmp_path: Path, table_rows: list[tuple] | None = None) -> Path:
    root = tmp_path / "gold" / "jc_hhad_close"
    rows = []
    for sid, _, _, _, _, hg, ag, _, _, _ in (
        table_rows if table_rows is not None else _ROWS
    ):
        line = -1.0 if hg >= ag else 1.0
        margin = hg - ag + int(line)
        # JC 收盘锚：真结果侧轻微倾斜（E-56 谱系 ΔLL 可非零）
        qh, qd, qa = (
            (0.45, 0.25, 0.30)
            if margin > 0
            else (0.25, 0.30, 0.45)
            if margin == 0
            else (0.30, 0.25, 0.45)
        )
        rows.append(
            {
                "sid": sid,
                "jc_hhad_cover": qh / (qh + qa),
                "jc_hhad_line": line,
                "jc_hhad_qh": qh,
                "jc_hhad_qd": qd,
                "jc_hhad_qa": qa,
                "as_of_ms": 1_691_000_000_000,
                "kickoff_ms": 1_691_100_000_000,
                "hours_to_stop": 27.7,
                "jc_single": False,
            }
        )
    write_partition(root / "all", rows, JC_HHAD_GOLD_SCHEMA)
    return root / "all" / "data.parquet"


@pytest.fixture
def small_pools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hhad_replay, "GBM_MIN_POOL", 4)
    monkeypatch.setattr(hhad_replay, "MIN_DC_POOL", 4)


def test_replay_report_structure(tmp_path: Path, small_pools: None) -> None:
    con = _duck_face()
    try:
        report = hhad_replay.run_hhad_replay(con, _jc_gold_parquet(tmp_path))
    finally:
        con.close()
    assert report["coverage"]["pred_rows"] == 8  # 08-20/10-01/10-02 各预测周
    assert report["coverage"]["skipped_rows"] == 24  # 种子周(W31)无训练面跳过
    # 三臂预测面：B/C 全 hit；A=6（一联赛周 rho 越界跳过=引擎 L1051 同款
    # 语义，合成小池不稳定属真实行为）
    assert report["rps_overall"]["B"]["n"] == 8
    assert report["rps_overall"]["C"]["n"] == 8
    assert report["rps_overall"]["A"]["n"] == 6
    assert report["rps_overall"]["jc_close"]["n"] == 8
    # 资格门结构（B/C 各 n_pair=6=与 A 共同行、判读字段齐）
    for arm in ("B", "C"):
        g = report["gate_vs_A"][arm]
        assert g["n_pair"] == 6
        assert {"delta_rps_vs_A", "t", "p_one_sided", "noninferior", "superior"} <= set(
            g
        )
    # 主指标：warm-up 28 日 → 08-20/21 周剔、10-01/02 周入；era 全
    # psc_proxy、线组仅 ±1 → 2 线组 × 1 era × 2 臂 = 4 格
    assert len(report["lineage_cells"]) == 4
    assert set(report["lineage_cells"]) == {
        f"{arm}|{lg}|psc_proxy" for arm in ("B", "C") for lg in ("line_-1", "line_+1")
    }
    for cell in report["lineage_cells"].values():
        assert {"n", "delta_ll", "t", "p_one_sided", "dm", "dm_p", "bh_adj_p"} <= set(
            cell
        )
    # 判读词门字段全布尔（合成面固定 seed 下两臂 superiority=False）
    assert all(isinstance(v, bool) for v in report["verdict"]["gate"].values())
    assert "rps_by_era" in report
    assert "rps_by_season" in report
    # B 臂特征面身份钉入工件（correctness F1：受染/修复面工件外观同构）
    assert (
        report["prereg"]["gbm_features_sha256"]
        == hashlib.sha256("|".join(HHAD_GBM_FEATURES).encode()).hexdigest()
    )
    assert report["prereg"]["gbm_features_n"] == len(HHAD_GBM_FEATURES)


def test_replay_deterministic(tmp_path: Path, small_pools: None) -> None:
    """同输入双跑 report 逐位一致（一读不回头的前置确定性）。"""
    gold = _jc_gold_parquet(tmp_path)
    con = _duck_face()
    try:
        r1 = hhad_replay.run_hhad_replay(con, gold)
    finally:
        con.close()
    con = _duck_face()
    try:
        r2 = hhad_replay.run_hhad_replay(con, gold)
    finally:
        con.close()
    assert r1 == r2


def test_warmup_anchored_to_face_start(tmp_path: Path, small_pools: None) -> None:
    """correctness F1 回归：warm-up 锚=读数面起点（含被跳过的首周行）。

    面起 08-01（种子周，无训练面被跳过）；首预测周 08-21（面起+20d，
    warm-up 内）；次预测周 09-05（面起+35d ≥28 → **须入 lineage**——
    锚在首个被预测行（08-21）时仅 +15d 会被误剔）。
    """
    tweaked = [r for r in _ROWS if r[0] not in ("w1", "w2", "w3", "w4")]
    tweaked += [
        ("x1", "英超", "2023-08-21 20:00", "曼联", "曼城", 1, 2, 0.5, 2.5, "psc_proxy"),
        (
            "x2",
            "英冠",
            "2023-08-21 21:00",
            "利兹",
            "桑德兰",
            0,
            1,
            1.0,
            2.5,
            "psc_proxy",
        ),
        ("y1", "英超", "2023-09-05 20:00", "曼联", "曼城", 2, 1, 0.5, 2.5, "psc_proxy"),
        (
            "y2",
            "英冠",
            "2023-09-05 21:00",
            "利兹",
            "桑德兰",
            1,
            1,
            1.0,
            2.5,
            "psc_proxy",
        ),
    ]
    con = _duck_face(tweaked)
    try:
        report = hhad_replay.run_hhad_replay(con, _jc_gold_parquet(tmp_path, tweaked))
    finally:
        con.close()
    # y 行（面起+35d）必须进 lineage（x 行 +20d 不进）
    warm_n = sum(c["n"] for c in report["lineage_cells"].values())
    warm_rows_per_arm = sum(
        c["n"] for k, c in report["lineage_cells"].items() if k.startswith("C|")
    )
    assert warm_rows_per_arm == 6  # y1/y2+v1..v4；锚漂移到 08-21 时 y 被误剔=4
    assert warm_n == 2 * warm_rows_per_arm
