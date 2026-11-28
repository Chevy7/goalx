"""Forecast 生成测试（票 27 验收：哈希可复验、CI 合理、跳过清单可查）。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.db import connect, migrate
from goalx_backend.modelling import dc_model as dcm
from goalx_backend.modelling import forecast as fc
from goalx_backend.models import MatchCodeInput, Tier


def seed_league_history(db, teams: list[str], rounds: int = 30, seed: int = 9):
    """合成 fd 历史并导入 hist_matches。"""
    rng = np.random.default_rng(seed)
    rows = []
    day = 1
    for _round_no in range(rounds):
        for i in range(len(teams) // 2):
            home = teams[i]
            away = teams[len(teams) - 1 - i]
            date_str = f"2025-09-{day:02d}"
            rows.append(
                {
                    "competition": "E0",
                    "season": "2526",
                    "match_date": date_str,
                    "home_team": home,
                    "away_team": away,
                    "fthg": int(rng.poisson(1.5)),
                    "ftag": int(rng.poisson(1.1)),
                    "ftr": "H",
                    "psc_home": 2.0,
                    "psc_draw": 3.4,
                    "psc_away": 3.8,
                    "avgc_home": 2.0,
                    "avgc_draw": 3.4,
                    "avgc_away": 3.8,
                }
            )
        day = min(day + 3, 28)
    rs_store.upsert_hist_matches(db, rows)
    return rows


def seed_jingcai_fixture(
    db,
    *,
    league: str = "英超",
    home_cn: str = "曼联",
    away_cn: str = "利物浦",
    aliases: tuple[tuple[str, str], ...] = (
        ("曼联", "Manchester United"),
        ("利物浦", "Liverpool"),
    ),
    kickoff: str = "2026-09-19T19:00:00+00:00",
    code: str = "周六001",
) -> int:
    sport_key = {"英超": "soccer_epl"}.get(league)
    competition = fx_store.upsert_competition(
        db, league, tier=Tier.TIER1, odds_api_sport_key=sport_key
    )
    home = fx_store.upsert_team(db, home_cn)
    away = fx_store.upsert_team(db, away_cn)
    fixture = fx_store.upsert_fixture(db, competition, kickoff, home, away)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fixture,
            kind="jingcai",
            business_date="2026-09-19",
            code=code,
            source_match_id="m1",
            is_single=True,
        ),
    )
    for canonical, alias in aliases:
        team_id = fx_store.upsert_team(db, canonical)
        db.execute(
            "INSERT OR IGNORE INTO team_aliases (team_id, source, alias)"
            " VALUES (?, 'odds_api', ?)",
            (team_id, alias),
        )
    db.commit()
    return fixture


def test_content_hash_stable_and_sensitive() -> None:
    payload = {"a": 1, "b": [1.5, 2.5]}
    same = {"b": [1.5, 2.5], "a": 1}
    assert fc.content_hash(payload) == fc.content_hash(same)  # 键序无关
    assert len(fc.content_hash(payload)) == 64
    changed = {"a": 1, "b": [1.5, 2.6]}
    assert fc.content_hash(payload) != fc.content_hash(changed)


def test_generate_forecasts_end_to_end(db, tmp_path) -> None:
    teams = [
        "Man United",
        "Liverpool",
        "Arsenal",
        "Chelsea",
        "Everton",
        "Fulham",
        "Burnley",
        "Brentford",
    ]
    seed_league_history(db, teams)
    dcm.train_competition(db, "E0", models_dir=tmp_path, n_boot=8, seed=3)
    fixture_id = seed_jingcai_fixture(db)

    stats = fc.generate_forecasts(
        db, business_date="2026-09-19", models_dir=str(tmp_path)
    )
    assert stats.generated == 1
    assert stats.skipped == []

    row = db.execute(
        "SELECT * FROM forecasts WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    assert row is not None
    assert row["track"] == "ml"
    assert row["model_version"].startswith("dc-")

    import json

    payload = json.loads(row["payload"])
    assert payload["home_team"] == "Man United"
    assert payload["away_team"] == "Liverpool"
    matrix = fc.forecast_matrix_from_payload(payload)
    had = matrix.had()
    assert sum(had.values()) > 0.99
    # 哈希可复验：同 payload 重算哈希一致
    assert fc.content_hash(payload) == row["content_hash"]
    # bootstrap CI：单调（lo ≤ 点估计 ≤ hi，宽容 bootstrap 噪声）
    ci = payload["had_ci"]
    assert ci is not None
    for sel in ("h", "d", "a"):
        assert ci[sel][0] <= had[sel] + 0.02
        assert ci[sel][1] >= had[sel] - 0.02
        assert ci[sel][0] <= ci[sel][1]
    # bootstrap 样本数 ≥ 6（重采样偶发坏样本被跳过是设计行为，票 27）
    assert len(payload["bootstrap_lambda"]) >= 6


def test_generate_forecasts_idempotent_rerun(db, tmp_path) -> None:
    teams = [
        "Man United",
        "Liverpool",
        "Arsenal",
        "Chelsea",
        "Everton",
        "Fulham",
        "Burnley",
        "Brentford",
    ]
    seed_league_history(db, teams)
    dcm.train_competition(db, "E0", models_dir=tmp_path)
    seed_jingcai_fixture(db)
    first = fc.generate_forecasts(
        db, business_date="2026-09-19", models_dir=str(tmp_path)
    )
    second = fc.generate_forecasts(
        db, business_date="2026-09-19", models_dir=str(tmp_path)
    )
    assert first.generated == 1
    assert second.generated == 0
    assert second.duplicates == 1
    total = db.execute("SELECT COUNT(*) AS c FROM forecasts").fetchone()["c"]
    assert total == 1


def test_generate_forecasts_skip_reasons(db, tmp_path) -> None:
    # 无 fd 映射的联赛（欧冠）→ not_fd_league；英超无模型 → no_model
    seed_jingcai_fixture(db, league="欧冠")
    seed_jingcai_fixture(
        db,
        league="英超",
        home_cn="曼城",
        away_cn="热刺",
        aliases=(("曼城", "Manchester City"), ("热刺", "Tottenham Hotspur")),
        kickoff="2026-09-19T21:00:00+00:00",
        code="周六002",
    )
    before_train = fc.generate_forecasts(
        db, business_date="2026-09-19", models_dir=str(tmp_path)
    )
    assert {item["reason"] for item in before_train.skipped} == {
        "not_fd_league",
        "no_model",
    }

    # 训练后：队名对不上模型池 → no_mapping
    teams = ["Aa", "Bb", "Cc", "Dd", "Ee", "Ff", "Gg", "Hh"]
    seed_league_history(db, teams, rounds=14, seed=4)
    dcm.train_competition(db, "E0", models_dir=tmp_path)
    seed_jingcai_fixture(
        db,
        league="英超",
        home_cn="阿斯顿维拉",
        away_cn="纽卡斯尔",
        aliases=(
            ("阿斯顿维拉", "Aston Villa"),
            ("纽卡斯尔", "Newcastle United"),
        ),
        kickoff="2026-09-19T22:00:00+00:00",
        code="周六003",
    )
    stats = fc.generate_forecasts(
        db, business_date="2026-09-19", models_dir=str(tmp_path)
    )
    by_reason = {}
    for item in stats.skipped:
        by_reason.setdefault(item["reason"], []).append(item)
    assert set(by_reason) == {"not_fd_league", "no_mapping"}
    assert stats.generated == 0
    no_mapping_fixtures = {item["fixture"] for item in by_reason["no_mapping"]}
    assert no_mapping_fixtures == {"曼城 vs 热刺", "阿斯顿维拉 vs 纽卡斯尔"}


# 训练域英超八队（下方三场在售都取自这里 → 三场都能生成）
_EPL_TEAMS = [
    "Man United",
    "Liverpool",
    "Arsenal",
    "Chelsea",
    "Everton",
    "Fulham",
    "Burnley",
    "Brentford",
]
# (编号, 主队, 客队, 主队别名, 客队别名)：开球 19/20/21 点，递增=生成循环的场次序
_SALE_TRIO = (
    ("周六001", "曼联", "利物浦", "Manchester United", "Liverpool"),
    ("周六002", "阿森纳", "切尔西", "Arsenal", "Chelsea"),
    ("周六003", "埃弗顿", "富勒姆", "Everton", "Fulham"),
)


@pytest.fixture
def file_db(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, Path]]:
    """(连接, 库文件)：WAL 文件库——跨连接的写锁与提交可见性，内存库测不出。"""
    path = tmp_path / "goalx.db"
    conn = connect(path)
    migrate(conn)
    yield conn, path
    conn.close()


def _seed_three_fixture_day(db, tmp_path: Path) -> None:
    """训练域八队 + 模型工件 + 同一业务日三场在售英超（三场都生成）。"""
    seed_league_history(db, _EPL_TEAMS)
    dcm.train_competition(db, "E0", models_dir=tmp_path, n_boot=8, seed=3)
    for hour, (code, home, away, home_alias, away_alias) in enumerate(_SALE_TRIO):
        seed_jingcai_fixture(
            db,
            home_cn=home,
            away_cn=away,
            aliases=((home, home_alias), (away, away_alias)),
            kickoff=f"2026-09-19T{19 + hour}:00:00+00:00",
            code=code,
        )


def _committed_forecasts(path: Path) -> list[sqlite3.Row]:
    """另开连接读到的 forecasts 行（= 已提交的；未提交的行看不见）。"""
    reader = connect(path, readonly=True)
    try:
        return reader.execute("SELECT * FROM forecasts ORDER BY id").fetchall()
    finally:
        reader.close()


def test_generate_forecasts_holds_no_write_lock_while_computing(
    file_db, tmp_path, monkeypatch
) -> None:
    """先算完再写：计算期间不持写锁。

    边算边写时第一场的 INSERT 已隐式开写事务并持锁到整轮提交，期间还在
    做慢计算（2026-11-28 事故：哨兵等锁 90 秒耗尽）——第二场算完时另一
    连接 BEGIN IMMEDIATE（timeout=0）必须拿得到写锁。
    """
    db, path = file_db
    _seed_three_fixture_day(db, tmp_path)
    real_build = fc.build_forecast_payload
    computed = 0

    def _probe_write_lock_on_second(*args, **kwargs):
        nonlocal computed
        payload = real_build(*args, **kwargs)
        computed += 1
        if computed == 2:
            other = sqlite3.connect(path, timeout=0)
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
            finally:
                other.close()
        return payload

    monkeypatch.setattr(fc, "build_forecast_payload", _probe_write_lock_on_second)

    stats = fc.generate_forecasts(
        db, business_date="2026-09-19", models_dir=str(tmp_path)
    )

    assert computed == 3
    assert stats.generated == 3
    assert len(_committed_forecasts(path)) == 3


def test_generate_forecasts_write_failure_commits_nothing(
    file_db, tmp_path, monkeypatch
) -> None:
    """落库段任一场抛异常 → 整轮不提交：forecasts 零新增。

    异常照常抛出、不 commit（连接关闭才回滚）；另一连接在失败连接仍开着
    时读到 0 行——钉住「集中落库」不退化成分段提交。
    """
    db, path = file_db
    _seed_three_fixture_day(db, tmp_path)
    real_record = fc._record_forecast
    recorded = 0

    def _fail_on_second(*args, **kwargs):
        nonlocal recorded
        recorded += 1
        if recorded == 2:
            raise RuntimeError("第二场落库炸")
        return real_record(*args, **kwargs)

    monkeypatch.setattr(fc, "_record_forecast", _fail_on_second)

    with pytest.raises(RuntimeError, match="第二场落库炸"):
        fc.generate_forecasts(db, business_date="2026-09-19", models_dir=str(tmp_path))

    assert recorded == 2
    # 失败连接自己看得见第一场的未提交行；别的连接看不见
    assert db.execute("SELECT COUNT(*) AS c FROM forecasts").fetchone()["c"] == 1
    assert _committed_forecasts(path) == []
    db.close()  # task_conn 的 finally：未提交事务随关闭回滚
    assert _committed_forecasts(path) == []


def test_generate_forecasts_rejects_connection_with_open_transaction(
    file_db, tmp_path
) -> None:
    """入口守卫：连接带着未提交事务 → 抛错拒绝，不替调用方提交。

    「计算期间不持写锁」靠入口无未提交事务成立：带着事务进来，整段计算
    泡在调用方的写事务里（别的写入者全程 database is locked），末尾的
    commit 还会把调用方的事务一并提交。守卫只拒绝——调用方的行原样留在
    未提交态：别的连接看不见，rollback 即消失（= 从未落库）。
    """
    db, path = file_db
    _seed_three_fixture_day(db, tmp_path)
    first_fixture = db.execute("SELECT MIN(id) AS id FROM fixtures").fetchone()["id"]
    # 调用方的未提交写入：一条 ml 前瞻（与三场生成同表，下面的对账一并覆盖）
    fc.insert_forecast(
        db,
        fixture_id=first_fixture,
        track="ml",
        model_version="dc-caller",
        content_hash="caller-uncommitted",
        payload={"matrix": [[0.25, 0.25], [0.25, 0.25]]},
    )
    assert db.in_transaction

    with pytest.raises(RuntimeError, match="未提交事务"):
        fc.generate_forecasts(db, business_date="2026-09-19", models_dir=str(tmp_path))

    def own_model_versions() -> list[str]:
        rows = db.execute("SELECT model_version FROM forecasts ORDER BY id")
        return [str(row["model_version"]) for row in rows]

    # 零新增：这条连接上只有调用方那一行，三场一行没写
    assert own_model_versions() == ["dc-caller"]
    # 调用方的事务没被提交：仍开着，别的连接一行都看不见
    assert db.in_transaction
    assert _committed_forecasts(path) == []
    db.rollback()  # 调用方自己收尾：行随回滚消失 = 守卫没有替它提交过
    assert own_model_versions() == []


def test_forecast_matrix_views_from_payload(db, tmp_path) -> None:
    # 视图态不落库：从 payload 即时推导各玩法视图
    teams = [
        "Man United",
        "Liverpool",
        "Arsenal",
        "Chelsea",
        "Everton",
        "Fulham",
        "Burnley",
        "Brentford",
    ]
    seed_league_history(db, teams)
    dcm.train_competition(db, "E0", models_dir=tmp_path)
    fixture_id = seed_jingcai_fixture(db)
    fc.generate_forecasts(db, business_date="2026-09-19", models_dir=str(tmp_path))
    import json

    row = db.execute(
        "SELECT payload FROM forecasts WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    payload = json.loads(row["payload"])
    matrix = fc.forecast_matrix_from_payload(payload)
    assert sum(matrix.ttg().values()) > 0.99
    assert sum(matrix.crs().values()) > 0.99
    assert sum(matrix.hafu().values()) > 0.99


def test_had_ci_coverage_frequency(monkeypatch) -> None:
    """票 27 验收：80% CI 的覆盖频率符合名义水平（固定种子确定性）。"""
    import numpy as np

    from goalx_backend.modelling.score_matrix import ScoreMatrix

    rng = np.random.default_rng(31)
    teams = [f"T{i}" for i in range(8)]
    strength = {t: float(rng.normal(0, 0.3)) for t in teams}
    rows: list[dcm.TrainingRow] = []
    from datetime import date, timedelta

    match_day = date(2025, 9, 1)
    for _round_no in range(34):
        for i in range(4):
            home, away = teams[i], teams[7 - i]
            lam_h = float(np.exp(0.3 + strength[home] - strength[away]))
            lam_a = float(np.exp(strength[away] - strength[home]))
            rows.append(
                dcm.TrainingRow(
                    match_date=match_day.isoformat(),
                    home_team=home,
                    away_team=away,
                    fthg=int(rng.poisson(lam_h)),
                    ftag=int(rng.poisson(lam_a)),
                )
            )
        match_day += timedelta(days=7)
    from datetime import date

    boots = dcm.bootstrap_dc_models(
        rows, competition="E0", n_boot=40, seed=99, as_of=date(2026, 6, 1)
    )
    run = dcm.TrainingRun(
        base=dcm.fit_dc_model(rows, competition="E0"), bootstrap=boots, seed=99
    )
    monkeypatch.setattr(fc, "CI_ALPHA", 0.2)  # 80% 区间(测试后自动复原)
    covered = 0
    checks = 0
    for home in teams[:6]:
        for away in teams[6:]:
            if home == away:
                continue
            _bootstrap_lambda, had_samples = fc.bootstrap_distribution(run, home, away)
            ci = fc.had_ci_from_samples(had_samples)
            if ci is None:
                continue
            # 真值来自数据生成过程（ρ=0）
            lam_h = float(np.exp(0.3 + strength[home] - strength[away]))
            lam_a = float(np.exp(strength[away] - strength[home]))
            truth = ScoreMatrix.from_lambdas(lam_h, lam_a).had()
            for sel in ("h", "d", "a"):
                checks += 1
                if ci[sel][0] <= truth[sel] <= ci[sel][1]:
                    covered += 1
    assert checks >= 30
    coverage = covered / checks
    # 80% 名义水平，小样本/bootstrap 近似 → 宽容带
    assert 0.6 <= coverage <= 0.97, f"coverage={coverage:.2f}"


def test_payload_carries_artifact_identity_and_ci_metadata(db, tmp_path) -> None:
    """票 34 验收 6：工件身份入 payload/model_version；CI 标名义水平与有效样本。"""
    teams = [
        "Man United",
        "Liverpool",
        "Arsenal",
        "Chelsea",
        "Everton",
        "Fulham",
        "Burnley",
        "Brentford",
    ]
    seed_league_history(db, teams)
    dcm.train_competition(db, "E0", models_dir=tmp_path, n_boot=8, seed=3)
    fixture_id = seed_jingcai_fixture(db)
    assert (
        fc.generate_forecasts(
            db, business_date="2026-09-19", models_dir=str(tmp_path)
        ).generated
        == 1
    )
    row = db.execute(
        "SELECT * FROM forecasts WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    import json

    payload = json.loads(row["payload"])
    assert payload["artifact_id"] == payload["artifact_id"].strip()
    assert len(payload["artifact_id"]) == 64  # sha256 工件身份
    assert row["model_version"] == f"dc-{payload['artifact_id'][:12]}"
    assert payload["ci_nominal_level"] == pytest.approx(0.9)
    assert payload["ci_effective_samples"] == len(payload["bootstrap_lambda"])
