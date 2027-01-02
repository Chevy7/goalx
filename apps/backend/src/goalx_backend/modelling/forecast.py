"""
Forecast 生成与内容哈希存证（票 27，ADR 0001/0006；票 47 xG blend 接线）。

对在售竞彩场次（经票 25 对齐映射到训练域球队）生成 10×10 矩阵 Forecast
（track=ml）：

- append-only 落库 + 内容哈希存证：同 payload 同哈希，重复生成被 UNIQUE
  吸收（幂等）；
- bootstrap CI：训练期重采样工件（票 26）逐个重算 λ → 矩阵 → had 概率，
  百分位区间随 payload 落库（样本数=工件数，alpha 参数化）；
- 玩法概率推导视图即时计算（视图态不落库，ADR 0006）；
- 无映射/无模型场次进跳过清单（明确可查）；
- xG 工件按联赛、赛季和可见对照窗对齐，逐队按天数与缺场降权。
  在对数强度空间融合。CI 只保留比分工件和按周重拟合的 xG 工件均可用的样本。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import kernel_reads
from goalx_backend.data import results as rs_store
from goalx_backend.data import team_aliases as team_align
from goalx_backend.data.team_aliases import NameIndex, match_model_team
from goalx_backend.db import utc_now_iso
from goalx_backend.modelling import process_form
from goalx_backend.modelling.dc_model import (
    DCArtifact,
    TrainingRun,
    load_latest_run,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.modelling.xg_dc import XGRow, fit_xg_dc

CANONICAL_TRACK = "canonical"


@dataclass(frozen=True)
class CanonicalSnapshot:
    """Immutable pre-SaleStop ``PricingKernel`` valuation snapshot for scoring."""

    fixture_id: int
    matrix: ScoreMatrix
    model_version: str
    ht_source: str
    effective_salestop_utc: datetime


def freeze_canonical_valuations(
    conn: sqlite3.Connection,
    *,
    cutoff_at: datetime,
    snapshots: list[CanonicalSnapshot],
) -> dict[str, int]:
    """
    Persist idempotent ``track='canonical'`` forecasts <= ``effective_salestop``.

    Skips any snapshot issued after its fixture's effective ``SaleStop``.
    """
    cut_utc = cutoff_at.astimezone(UTC)
    issued_iso = cut_utc.isoformat(timespec="seconds")
    stats = {"frozen": 0, "duplicates": 0, "skipped_past_salestop": 0}
    for snap in snapshots:
        stop_utc = snap.effective_salestop_utc.astimezone(UTC)
        if cut_utc > stop_utc:
            stats["skipped_past_salestop"] += 1
            continue
        payload: dict[str, Any] = {
            "matrix": [list(row) for row in snap.matrix.grid],
            "lambda_home": float(snap.matrix.lam_home),
            "lambda_away": float(snap.matrix.lam_away),
            "source": "pricing_kernel",
            "ht_source": snap.ht_source,
            "effective_salestop_utc": stop_utc.isoformat(timespec="seconds"),
        }
        digest = content_hash(payload)
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO forecasts
                (fixture_id, track, model_version, issued_at, content_hash, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                snap.fixture_id,
                CANONICAL_TRACK,
                snap.model_version,
                issued_iso,
                digest,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
            ),
        )
        if cur.rowcount:
            stats["frozen"] += 1
        else:
            stats["duplicates"] += 1
    return stats


# 竞彩联赛名（competitions.name）→ fd 历史底座代码（票 26 五大主动）
FD_LEAGUE_MAP: dict[str, str] = {
    "英超": "E0",
    "西甲": "SP1",
    "意甲": "I1",
    "德甲": "D1",
    "法甲": "F1",
    # Tier2 顺手（票 26 可选项；导入 N1 历史后自动生效）
    "荷甲": "N1",
}
CI_ALPHA = 0.1  # had CI 双侧分位（0.1 → 80% 区间）
_MIN_BOOTSTRAP_SAMPLES = 2  # 少于该数不落 CI
# xG blend 权重（票 45 实证：had 线性池 50/50 全桶一致改善，用户裁决 2026-09-21）
XG_BLEND_WEIGHT = 0.5


@dataclass
class ForecastStats:
    """一次 Forecast 生成的统计与跳过清单。"""

    generated: int = 0
    duplicates: int = 0
    xg_blended: int = 0  # 附 xG blend 的场次数（票 47）
    xg_unresolved: int = 0  # xG 工件在但队名解析不到（纯 goal-DC 落库）
    skipped: list[dict[str, str]] = field(default_factory=list)


def content_hash(payload: dict[str, Any]) -> str:
    """规范 JSON 序列化的 sha256（同 payload 恒同哈希，票 27 验收）。"""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _team_aliases(conn: sqlite3.Connection, team_id: int) -> list[str]:
    # team_aliases 读走属主守卫口（批 0：排除名单行不进名字解析）
    return team_align.aliases_for_team(conn, team_id)


def bootstrap_distribution(
    run: TrainingRun, home: str, away: str
) -> tuple[list[list[float]], list[dict[str, float]]]:
    """
    单次遍历 bootstrap 工件：返回 (λ 样本列表, had 概率样本列表)。

    重采样工件缺该队或 ρ 数值越界（小样本常见）的样本不计入。
    """
    bootstrap_lambda: list[list[float]] = []
    had_samples: list[dict[str, float]] = []
    for boot in run.bootstrap:
        try:
            lambdas = boot.lambdas(home, away)
            had = boot.predict(home, away).had()
        except (KeyError, ValueError):
            continue
        bootstrap_lambda.append(list(lambdas))
        had_samples.append(had)
    return bootstrap_lambda, had_samples


def had_ci_from_samples(
    samples: list[dict[str, float]], *, alpha: float = CI_ALPHA
) -> dict[str, list[float]] | None:
    """Bootstrap had 概率区间（百分位法）；样本不足返回 None。"""
    if len(samples) < _MIN_BOOTSTRAP_SAMPLES:
        return None

    def _bounds(selection: str) -> list[float]:
        values = sorted(s[selection] for s in samples)
        low = values[max(0, int(len(values) * alpha / 2) - 1)]
        high = values[min(len(values) - 1, int(len(values) * (1 - alpha / 2)))]
        return [low, high]

    return {sel: _bounds(sel) for sel in ("h", "d", "a")}


@dataclass(frozen=True)
class XGSide:
    """一场 blend 的 xG 侧材料（工件 + 双方 understat 队名键）。"""

    artifact: DCArtifact
    home_title: str
    away_title: str
    freshness: process_form.Freshness | None = None
    bootstrap: tuple[DCArtifact, ...] = ()
    support: tuple[int, int, int] = (0, 0, 0)


@dataclass(frozen=True)
class _ProcessPack:
    model: DCArtifact
    index: NameIndex
    titles: list[str]
    panel: process_form.Panel
    bootstrap: tuple[DCArtifact, ...]


def _paired_samples(
    run: TrainingRun, home: str, away: str, xg: XGSide, weight: float, size: int
) -> tuple[list[list[float]], list[dict[str, float]]]:
    draws = []
    probs = []
    for goal, process in zip(run.bootstrap, xg.bootstrap, strict=False):
        try:
            lh, la = goal.lambdas(home, away)
            xh, xa = process.lambdas(xg.home_title, xg.away_title)
            pair = [lh**weight * xh ** (1 - weight), la**weight * xa ** (1 - weight)]
            matrix = ScoreMatrix.from_lambdas(
                pair[0],
                pair[1],
                rho=goal.rho * weight + process.rho * (1 - weight),
                size=size,
            )
        except (KeyError, ValueError):
            continue
        draws.append(pair)
        probs.append(matrix.had())
    return draws, probs


def build_forecast_payload(
    run: TrainingRun,
    *,
    fd_competition: str,
    home_model_team: str,
    away_model_team: str,
    xg_side: XGSide | None = None,
) -> dict[str, Any]:
    """
    从训练工件构造 Forecast payload（矩阵 + λ + bootstrap CI 材料）。

    xg_side 提供时（Bug 1 / ADR-0006 强化）：废除概率空间双网格线性混合，
    统一在对数强度空间 ``(ln λ_H, ln λ_A, ρ)`` 融合后生成单一自洽
    ``ScoreMatrix``；bootstrap 样本同步在对数强度空间融合后重算 had。
    """
    lam_home, lam_away = run.base.lambdas(home_model_team, away_model_team)
    matrix = run.base.predict(home_model_team, away_model_team)
    rho = run.base.rho
    freshness = xg_side.freshness if xg_side else None
    xg_blend_meta: dict[str, Any] | None = None
    if xg_side is None or (freshness and freshness.weight == 0):
        bootstrap_lambda, had_samples = bootstrap_distribution(
            run, home_model_team, away_model_team
        )
    else:
        xg_lam_home, xg_lam_away = xg_side.artifact.lambdas(
            xg_side.home_title, xg_side.away_title
        )
        if min(lam_home, lam_away, xg_lam_home, xg_lam_away) <= 0.0:
            raise ValueError("对数强度融合要求 λ 严格为正")
        weight = 1 - (1 - XG_BLEND_WEIGHT) * (freshness.weight if freshness else 1.0)
        lam_home = math.exp(
            weight * math.log(lam_home) + (1.0 - weight) * math.log(xg_lam_home)
        )
        lam_away = math.exp(
            weight * math.log(lam_away) + (1.0 - weight) * math.log(xg_lam_away)
        )
        rho = weight * rho + (1.0 - weight) * xg_side.artifact.rho
        grid_size = len(matrix.grid)
        matrix = ScoreMatrix.from_lambdas(lam_home, lam_away, rho=rho, size=grid_size)
        bootstrap_lambda, had_samples = _paired_samples(
            run, home_model_team, away_model_team, xg_side, weight, grid_size
        )
        xg_blend_meta = {
            "weight_goal_side": weight,
            "xg_bootstrap_refits": len(xg_side.bootstrap),
            "xg_resampling": "iso_week",
            "deep_switched": xg_side.support[0],
            "deep_with_xgot": xg_side.support[1],
            "deep_uncalibrated": xg_side.support[2],
            "xg_model_fingerprint": xg_side.artifact.data_fingerprint,
            "xg_matches": xg_side.artifact.n_matches,
            "xg_as_of": xg_side.artifact.as_of,
            "xg_home": xg_side.home_title,
            "xg_away": xg_side.away_title,
            "ci_method": "log_intensity_fused_dc",
        }
    had_ci = had_ci_from_samples(had_samples)
    return {
        "fd_competition": fd_competition,
        "model_fingerprint": run.base.data_fingerprint,
        "artifact_id": run.artifact_id(),
        "model_as_of": run.base.as_of,
        "half_life_days": run.base.half_life_days,
        "home_team": home_model_team,
        "away_team": away_model_team,
        "lambda_home": lam_home,
        "lambda_away": lam_away,
        "rho": rho,
        "matrix": [list(row) for row in matrix.grid],
        "bootstrap_lambda": bootstrap_lambda,
        # 名义水平 + 有效样本数（票 34：覆盖未验收，不得称校准成功）
        "had_ci": had_ci,
        "ci_nominal_level": 1.0 - CI_ALPHA if had_ci is not None else None,
        "ci_effective_samples": len(had_samples),
        "xg_blend": xg_blend_meta,
        "xg_cutoff_date": freshness.cutoff
        if freshness
        else xg_side.artifact.as_of
        if xg_side
        else None,
        "xg_degradation_reason": freshness.reason
        if freshness
        else None
        if xg_side
        else "no_resolved_process",
        "xg_sources": asdict(freshness)["teams"] if freshness else {},
    }


def insert_forecast(  # noqa: PLR0913 - 仓储原始层, 参数即列（store.py 同例）
    conn: sqlite3.Connection,
    *,
    fixture_id: int,
    track: str,
    model_version: str,
    content_hash: str,
    payload: dict[str, object],
    issued_at: str | None = None,
    strategy_version_id: int | None = None,
) -> int | None:
    """
    Append 一条 Forecast（forecasts 表归本模块）。

    同 (fixture_id, track, content_hash) 重复插入被吸收（v57 起 UNIQUE 含
    track——影子轨与 ml 轨同内容并存，同轨幂等不变）；返回新行 id，已存在
    返回 None（幂等重跑）。issued_at 缺省取当前 UTC——测试/回放可显式冻结
    发出时点（票 41 as-of 快照的用例需要）。strategy_version_id=票 07
    影子行版本标签（NULL=ml 生产史行，不回溯打标）。
    """
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO forecasts
        (fixture_id, track, model_version, issued_at, content_hash, payload,
         strategy_version_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fixture_id,
            track,
            model_version,
            issued_at or utc_now_iso(),
            content_hash,
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            strategy_version_id,
        ),
    )
    if cur.rowcount > 0 and cur.lastrowid:
        return int(cur.lastrowid)
    return None


def forecasts_for_fixture_between(
    conn: sqlite3.Connection, fixture_id: int, start: str, end: str
) -> list[sqlite3.Row]:
    """
    一场在 ``[start, end)`` 内发布的预测（id/轨/模型版本/发布时刻/内容哈希）。

    错链定位用（quant-data-repair 票 02）：这段时间身份读口给的是旧链，
    预测可能读了旧链的特征。只读；不改预测（旧预测保留指纹）。
    """
    return conn.execute(
        """
        SELECT id, track, model_version, issued_at, content_hash
        FROM forecasts
        WHERE fixture_id = ? AND issued_at >= ? AND issued_at < ?
        ORDER BY issued_at, id
        """,
        (fixture_id, start, end),
    ).fetchall()


def latest_model_version(conn: sqlite3.Connection, track: str = "ml") -> str | None:
    """
    最新发出的 Forecast 的 model_version（= 当前部署版本；票 09 裁决口径）。

    票 05：限 track——fused/llm 预测通常晚于 ml 发出,不限轨道会把融合版
    当 ML 部署版本,前瞻页分组匹配落空误报「无前瞻样本」。
    """
    row = conn.execute(
        """
        SELECT model_version FROM forecasts
        WHERE track = ? ORDER BY issued_at DESC, id DESC LIMIT 1
        """,
        (track,),
    ).fetchone()
    return str(row["model_version"]) if row is not None else None


def forecasts_for_track(conn: sqlite3.Connection, track: str) -> list[sqlite3.Row]:
    """
    某轨道全部 Forecast 行，按 (fixture, issued_at, id) 排序。

    前瞻评分冻结规则要求赛前最新一条，排序保证「最后一条即最新」。
    """
    return conn.execute(
        """
        SELECT fixture_id, id, model_version, issued_at, payload
        FROM forecasts WHERE track = ?
        ORDER BY fixture_id, issued_at, id
        """,
        (track,),
    ).fetchall()


def model_version_counts(
    conn: sqlite3.Connection,
    *,
    ts_from: str,
    ts_to: str,
    track: str | None = None,
) -> dict[str, int]:
    """
    窗内各 model_version 的 Forecast 行数（票 04/票 07 读缝）。

    月读③节占位读口=票 07 champion/challenger 影子对比的消费缝（版本
    标签面在库即读得到）。窗=[ts_from, ts_to)（issued_at 半开）；
    track 缺省不限（ml/fused/llm/shadow 同面分列由版本前缀自表），
    传值则限轨（③节影子行在场判定用 track='shadow'）。
    """
    sql = """
        SELECT model_version, COUNT(*) AS c FROM forecasts
        WHERE issued_at >= ? AND issued_at < ?
    """
    params: list[str] = [ts_from, ts_to]
    if track is not None:
        sql += " AND track = ?"
        params.append(track)
    sql += " GROUP BY model_version ORDER BY model_version"
    rows = conn.execute(sql, params).fetchall()
    return {str(row["model_version"]): int(row["c"]) for row in rows}


def champion_traffic_fixture_ids(
    conn: sqlite3.Connection, *, business_date: str
) -> list[int]:
    """
    Champion 当日流量面（票 07）。

    业务日场次中已有 track='ml' 前瞻的
    fixture id 列表（升序）——影子双算的目标集=champion 已覆盖的同一批
    场次（同流量由构造保证：challenger 只写 champion 写过的 fixture）。

    影子行不计入（champion 轨=ml 生产轨，v57 轨道分离）。
    """
    ids = [
        int(row["id"])
        for row in fx_store.fixtures_for_business_date(conn, business_date)
    ]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    covered = {
        int(row["fixture_id"])
        for row in conn.execute(
            f"""
            SELECT DISTINCT fixture_id FROM forecasts
            WHERE track = 'ml' AND fixture_id IN ({placeholders})
            """,  # noqa: S608 — 占位符拼接，值全参数化
            ids,
        )
    }
    return sorted(covered)


def _issued_pre_kickoff(issued_at: str, kickoff_utc: str | None) -> bool:
    """
    预报发布是否早于开球（票 07 漂移窗 PIT 口径）。

    与 evaluation/forward_validation._issued_pre_kickoff 同口径（双胞胎，
    分层不允许 modelling→evaluation 反向 import）：kickoff 走
    fx_store.kickoff_to_utc 双代读口；任一侧不可解析按**赛后**计——证
    不出赛前就不进漂移分母（fail-closed）；issued_at naive 兜底按 UTC。
    """
    if kickoff_utc is None:
        return False
    try:
        issued = datetime.fromisoformat(issued_at)
    except ValueError:
        return False
    kickoff = fx_store.kickoff_to_utc(kickoff_utc)
    return kickoff is not None and issued.replace(tzinfo=issued.tzinfo or UTC) < kickoff


def ml_had_probabilities(
    conn: sqlite3.Connection, *, ts_from: str, ts_to: str
) -> list[dict[str, float]]:
    """
    窗内 ml 轨逐行 had 三概率（票 07 漂移读数取数口；PIT 过滤在内）。

    只取 issued_at ≤ kickoff 的行（correctness F2：开球后才 issued 的
    重发行不是模型输出面，混进 30/90 窗会污染漂移读数——同场多次发出
    仍可为多行，但都在赛前）。payload → 矩阵重建 → had 视图（与消费端
    同口径）；窗=[ts_from, ts_to)（issued_at 半开）。kickoff 逐场经
    fx_store 读（fixtures 表 SQL 归 data 域，不跨包 join）。
    """
    rows = conn.execute(
        """
        SELECT fixture_id, issued_at, payload FROM forecasts
        WHERE track = 'ml' AND issued_at >= ? AND issued_at < ?
        ORDER BY issued_at, id
        """,
        (ts_from, ts_to),
    ).fetchall()
    kickoffs: dict[int, str | None] = {}
    probabilities: list[dict[str, float]] = []
    for row in rows:
        fixture_id = int(row["fixture_id"])
        if fixture_id not in kickoffs:
            fixture = fx_store.get_fixture(conn, fixture_id)
            kickoffs[fixture_id] = (
                None if fixture is None else str(fixture["kickoff_utc"])
            )
        if not _issued_pre_kickoff(str(row["issued_at"]), kickoffs[fixture_id]):
            continue
        probabilities.append(
            forecast_matrix_from_payload(json.loads(str(row["payload"]))).had()
        )
    return probabilities


def latest_forecast(
    conn: sqlite3.Connection, fixture_id: int, track: str = "ml"
) -> sqlite3.Row | None:
    """
    某场次的最新一条 Forecast（票 wb-02 研究页模型概率）。

    与前瞻冻结规则同口径：按 (issued_at, id) 取最新——之后的覆盖之前的。
    """
    return conn.execute(
        """
        SELECT fixture_id, id, model_version, issued_at, payload
        FROM forecasts WHERE fixture_id = ? AND track = ?
        ORDER BY issued_at DESC, id DESC
        LIMIT 1
        """,
        (fixture_id, track),
    ).fetchone()


def latest_forecasts_bulk(
    conn: sqlite3.Connection,
    fixture_ids: list[int],
    track: str = "ml",
    *,
    as_of: str | None = None,
) -> dict[int, sqlite3.Row]:
    """
    Fixture → 最新一条 Forecast 批量窗口查（票 04 D12）。

    与 latest_forecast 同 (issued_at, id) 最新口径；goals 页逐场查询
    收敛为一条；传入 ``as_of`` 时过滤 ``issued_at <= as_of`` 严守 PIT。
    """
    if not fixture_ids:
        return {}
    placeholders = ", ".join("?" for _ in fixture_ids)
    asof_sql = " AND issued_at <= ?" if as_of is not None else ""
    params: list[object] = [*fixture_ids, track]
    if as_of is not None:
        params.append(as_of)
    rows = conn.execute(
        f"""
        SELECT fixture_id, id, model_version, issued_at, payload FROM (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY fixture_id ORDER BY issued_at DESC, id DESC
            ) AS rn
            FROM forecasts WHERE fixture_id IN ({placeholders}) AND track = ?{asof_sql}
        ) WHERE rn = 1
        """,  # noqa: S608 占位符拼接
        params,
    ).fetchall()
    return {int(row["fixture_id"]): row for row in rows}


def latest_forecast_asof(
    conn: sqlite3.Connection, fixture_id: int, as_of: str, track: str = "ml"
) -> sqlite3.Row | None:
    """
    as_of 时点已发出的最新一条 Forecast（票 41 注级快照读取）。

    与 latest_forecast 同排序口径，加 issued_at <= as_of 过滤——决策时点
    之后才生成的预测不进该时点的快照（防时间泄漏，与前瞻冻结同语义）。
    """
    return conn.execute(
        """
        SELECT fixture_id, id, model_version, issued_at, payload
        FROM forecasts WHERE fixture_id = ? AND track = ? AND issued_at <= ?
        ORDER BY issued_at DESC, id DESC
        LIMIT 1
        """,
        (fixture_id, track, as_of),
    ).fetchone()


@dataclass(frozen=True)
class _PendingForecast:
    """算完待落库的一场（先算完再写：计算期间不开写事务）。"""

    fixture_id: int
    run: TrainingRun
    xg_side: XGSide | None
    payload: dict[str, Any]


def generate_forecasts(
    conn: sqlite3.Connection,
    *,
    business_date: str,
    models_dir: str,
    process_con: kernel_reads.DuckCon | None = None,
    track: str = "ml",
    fixture_ids: tuple[int, ...] | None = None,
    strategy_version_id: int | None = None,
) -> ForecastStats:
    """
    对一个业务日的全部竞彩场次生成 ML Forecast（幂等）。

    跳过原因：not_fd_league（无 fd 历史映射）、no_model（无训练工件）、
    no_mapping（队名对不上训练域）、no_odds（无模型可用赔率以外的输入缺失
    不在此列）。五大联赛（understat 覆盖域）附 xG blend（票 47）；xG 侧
    不可得时纯 goal-DC 落库（xg_blend=None，model_version 无 xgblend 前缀）。

    票 07 影子面参数（缺省=生产行为不变）：track='shadow' 写 challenger
    轨（model_version 加 shadow- 前缀，与 champion 同工件也分版本可数）；
    fixture_ids=目标场次集（champion 流量面——集外场次静默跳过，不记
    skip：不是模型失败，是双算范围）；strategy_version_id=版本标签。

    先算完再写：整轮只读只算完才集中落库、一次提交——计算期间不持写锁，
    整轮要么全写要么全不写。调用方须知：

    - 入口前提：连接上不得有未提交事务——本函数自己要在落库段开写事务
      并一次提交，带着事务进来会被入口守卫拒绝（不替调用方提交）。
    - 计算段没有快照：期间其它写入者可以提交，后面的场次读得到——别名
      中途补齐，同轮后段的场次直接生成；同业务日中途新增的场次不在本轮
      （场次集开跑时取定），由下一拍自愈。
    - 整轮原子：落库段任何一场失败则不提交（异常照常抛出、不 commit），
      回滚靠调用方关闭连接。

    issued_at 取落库时刻（INSERT 时取当前 UTC）——比该场的计算时刻更
    贴近这一行对读者真实可见的时刻。
    """
    if conn.in_transaction:
        raise RuntimeError(
            "generate_forecasts 要求入口连接上没有未提交事务：本函数自己要在"
            + "落库段开写事务并一次提交，带着事务进来会让整段计算泡在调用方的"
            + "写事务里（其它写入者全程 database is locked），末尾的提交还会"
            + "连带提交调用方的事务——请调用方先自行 commit 或 rollback"
        )
    stats, pending = _compute_forecasts(
        conn,
        business_date=business_date,
        models_dir=models_dir,
        fixture_ids=fixture_ids,
        process_con=process_con,
    )
    # 写锁内只做落库：INSERT 隐式开事务并持锁到 commit，慢计算必须全部在前
    _write_forecasts(
        conn, pending, stats, track=track, strategy_version_id=strategy_version_id
    )
    conn.commit()
    return stats


def _compute_forecasts(
    conn: sqlite3.Connection,
    *,
    business_date: str,
    process_con: kernel_reads.DuckCon | None,
    models_dir: str,
    fixture_ids: tuple[int, ...] | None,
) -> tuple[ForecastStats, list[_PendingForecast]]:
    """
    只读只算的一段：逐场解析出待落库项（保持场次序）。

    skip 清单与 xg_unresolved 计数记进 stats；本段不写库——读的只有场次、
    别名、understat 与磁盘工件，不依赖前一场已落库。
    """
    stats = ForecastStats()
    run_cache: dict[str, TrainingRun | None] = {}
    xg_cache: dict[str, _ProcessPack | None] = {}
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    scope: frozenset[int] | None = (
        frozenset(fixture_ids) if fixture_ids is not None else None
    )
    pending: list[_PendingForecast] = []

    def skip(fixture: sqlite3.Row, reason: str, detail: str | None = None) -> None:
        entry: dict[str, str] = {
            "fixture_id": str(fixture["id"]),
            "match_code": str(fixture["match_code"]),
            "fixture": f"{fixture['home_team']} vs {fixture['away_team']}",
            "reason": reason,
        }
        if detail is not None:
            entry["detail"] = detail
        stats.skipped.append(entry)

    for fixture in fx_store.fixtures_for_business_date(conn, business_date):
        fixture_id = int(fixture["id"])
        if scope is not None and fixture_id not in scope:
            continue  # 双算范围外（非模型失败，不进跳过清单）
        fd_competition = FD_LEAGUE_MAP.get(str(fixture["competition_name"]))
        if fd_competition is None:
            skip(fixture, "not_fd_league")
            continue
        if fd_competition not in run_cache:
            run_cache[fd_competition] = load_latest_run(models_dir, fd_competition)
        run = run_cache[fd_competition]
        if run is None:
            skip(fixture, "no_model")
            continue
        if fd_competition not in xg_cache:
            xg_cache[fd_competition] = _fit_league_xg(
                conn, fd_competition, now_iso, len(run.bootstrap), process_con
            )
        home_model, away_model = _resolve_model_teams(conn, run, fixture)
        if home_model is None or away_model is None:
            skip(
                fixture,
                "no_mapping",
                detail=f"home={home_model} away={away_model}",
            )
            continue
        home_names = [
            str(fixture["home_team"]),
            *_team_aliases(conn, int(fixture["home_team_id"])),
        ]
        away_names = [
            str(fixture["away_team"]),
            *_team_aliases(conn, int(fixture["away_team_id"])),
        ]
        xg_side = _resolve_xg_side(
            xg_cache[fd_competition], home_names, away_names, stats
        )
        payload = build_forecast_payload(
            run,
            fd_competition=fd_competition,
            home_model_team=home_model,
            away_model_team=away_model,
            xg_side=xg_side,
        )
        pending.append(
            _PendingForecast(
                fixture_id=fixture_id,
                run=run,
                xg_side=xg_side if payload["xg_blend"] else None,
                payload=payload,
            )
        )
    return stats, pending


def _write_forecasts(
    conn: sqlite3.Connection,
    pending: list[_PendingForecast],
    stats: ForecastStats,
    *,
    track: str,
    strategy_version_id: int | None,
) -> None:
    """
    集中落库的一段（场次序同计算段）；一次提交由调用方负责。

    就地累加 ``stats``：落库一场计 generated（UNIQUE 吸收的计 duplicates），
    带 xG blend 的再计 xg_blended。
    """
    for item in pending:
        _record_forecast(
            conn,
            item.fixture_id,
            item.run,
            item.xg_side,
            item.payload,
            stats,
            track=track,
            strategy_version_id=strategy_version_id,
        )


def _record_forecast(  # noqa: PLR0913 - 落库通道参数即列（insert_forecast 转发面）
    conn: sqlite3.Connection,
    fixture_id: int,
    run: TrainingRun,
    xg_side: XGSide | None,
    payload: dict[str, Any],
    stats: ForecastStats,
    *,
    track: str = "ml",
    strategy_version_id: int | None = None,
) -> None:
    """落库一条 Forecast 并计数（model_version 带 blend 溯源前缀）。"""
    # 工件身份（数据+配置+seed+版本）而非裸数据指纹：不同配置的
    # 预测分组可见，旧 Forecast 不被覆盖（票 34 验收 6）；影子轨再加
    # shadow- 前缀（票 07：与 champion 同工件行在版本读数面也分列）
    version = (
        f"dc-xgblend-{run.artifact_id()[:10]}+{xg_side.artifact.data_fingerprint[:8]}"
        if xg_side is not None
        else f"dc-{run.artifact_id()[:12]}"
    )
    if track == "shadow":
        version = f"shadow-{version}"
    inserted = insert_forecast(
        conn,
        fixture_id=fixture_id,
        track=track,
        model_version=version,
        content_hash=content_hash(payload),
        payload=payload,
        strategy_version_id=strategy_version_id,
    )
    if inserted is None:
        stats.duplicates += 1
    else:
        stats.generated += 1
    if xg_side is not None:
        stats.xg_blended += 1


def _resolve_model_teams(
    conn: sqlite3.Connection, run: TrainingRun, fixture: sqlite3.Row
) -> tuple[str | None, str | None]:
    """Fixture 双方 → 训练域队名（canonical + 别名三级匹配，票 25）。"""
    model_teams = sorted(run.base.teams)
    home_names = [
        str(fixture["home_team"]),
        *_team_aliases(conn, int(fixture["home_team_id"])),
    ]
    away_names = [
        str(fixture["away_team"]),
        *_team_aliases(conn, int(fixture["away_team_id"])),
    ]
    return (
        match_model_team(model_teams, home_names),
        match_model_team(model_teams, away_names),
    )


def _first_xg_position(index: NameIndex, names: list[str]) -> int | None:
    """
    Fixture 侧名字 → understat title 位置；别名优先、canonical 兜底。

    显式判 ``is not None``——位置 0 是合法命中,``or`` 会把它当失败吞掉
    （票 05：静默退纯 DC 的根因）。
    """
    for name in names[1:]:
        pos = index.resolve(name)
        if pos is not None:
            return pos
    return index.resolve(names[0])


def _resolve_xg_side(
    xg_pack: _ProcessPack | None,
    home_names: list[str],
    away_names: list[str],
    stats: ForecastStats,
) -> XGSide | None:
    """
    把 fixture 双方解析到 understat title（别名优先，canonical 兜底）。

    任一侧解析不到 → None（纯 goal-DC 落库，xg_unresolved 计数）。索引值
    为 titles 列表位置（NameIndex 值类型约定 int）。
    """
    if xg_pack is None:
        return None
    index, titles = xg_pack.index, xg_pack.titles
    home_pos = _first_xg_position(index, home_names)
    away_pos = _first_xg_position(index, away_names)
    if home_pos is None or away_pos is None or home_pos == away_pos:
        stats.xg_unresolved += 1
        return None
    return XGSide(
        artifact=xg_pack.model,
        home_title=titles[home_pos],
        away_title=titles[away_pos],
        freshness=xg_pack.panel.for_match(titles[home_pos], titles[away_pos]),
        bootstrap=xg_pack.bootstrap,
        support=(
            xg_pack.panel.switched,
            xg_pack.panel.with_xgot,
            xg_pack.panel.unscaled,
        ),
    )


def _process_panel(
    conn: sqlite3.Connection,
    code: str,
    at: datetime,
    rows: list[XGRow],
    con: kernel_reads.DuckCon | None,
) -> process_form.Panel:
    titles = {row.home_team for row in rows} | {row.away_team for row in rows}
    # Accept exact names or independently curated, unambiguous groups only.
    candidates = {title: {title} for title in titles}
    aliases = team_align.trusted_alias_sets(conn)
    for tid, canonical in fx_store.team_canonical_names(conn).items():
        names = aliases.get(tid, set()) | {canonical}
        for name in names:
            candidates.setdefault(name, set()).update(names & titles)
    index = {k: next(iter(v)) for k, v in candidates.items() if len(v) == 1}
    league = next(k for k, v in FD_LEAGUE_MAP.items() if v == code)
    data = kernel_reads.read_deep_process(con, league, at) if con is not None else []
    deep = [
        process_form.ProcessGame(
            XGRow(d.day, index[d.home], index[d.away], d.home_npxg, d.away_npxg),
            d.home_xgot,
            d.away_xgot,
            d.origin,
        )
        for d in data
        if d.home in index and d.away in index and index[d.home] != index[d.away]
    ]
    played = []
    for match in rs_store.hist_rows_through(conn, code, at.date().isoformat()):
        home, away = match["home_team"], match["away_team"]
        if match["fthg"] is None or match["ftag"] is None:
            continue
        if home in index or away in index:
            played.append(
                (str(match["match_date"]), index.get(home, home), index.get(away, away))
            )
    return process_form.prepare(rows, deep, played, at.date())


def _fit_league_xg(
    conn: sqlite3.Connection,
    fd_competition: str,
    now_iso: str,
    n_boot: int,
    process_con: kernel_reads.DuckCon | None,
) -> _ProcessPack | None:
    """
    拟合该联赛的 xG 版 DC（as-of 当日）+ 队名解析索引（title → 位置）。

    取数走 rs_store.understat_training_rows（SQL 归 data 域）；understat
    无该联赛数据（Tier2/荷甲）或拟合不收敛 → None（纯 goal-DC 兜底）。
    """
    slug = rs_store.UNDERSTAT_LEAGUES.get(fd_competition)
    if slug is None:
        return None
    rows = rs_store.understat_training_rows(conn, slug, through_iso=now_iso)
    if not rows:
        return None
    xg_rows = [
        XGRow(
            match_date=str(row["datetime_utc"])[:10],
            home_team=str(row["home_team"]),
            away_team=str(row["away_team"]),
            xg_home=float(row["npxg_home"]),
            xg_away=float(row["npxg_away"]),
        )
        for row in rows
    ]
    panel = _process_panel(
        conn, fd_competition, datetime.fromisoformat(now_iso), xg_rows, process_con
    )
    xg_rows = panel.rows
    try:
        artifact = fit_xg_dc(xg_rows, competition=f"xg-{fd_competition}")
    except ValueError:
        return None
    titles = sorted({r.home_team for r in xg_rows} | {r.away_team for r in xg_rows})
    index = NameIndex.build({title: pos for pos, title in enumerate(titles)})
    samples = (
        process_form.week_bootstrap(xg_rows, f"xg-{fd_competition}", n_boot)
        if any(c["combined"].weight for c in panel.clocks.values())
        else ()
    )
    return _ProcessPack(artifact, index, titles, panel, samples)


def forecast_matrix_from_payload(payload: dict[str, Any]) -> ScoreMatrix:
    """把落库 payload 重建为 ScoreMatrix（视图即时计算的入口）。"""
    return ScoreMatrix(
        tuple(tuple(cell for cell in row) for row in payload["matrix"]),
        lam_home=float(payload["lambda_home"]),
        lam_away=float(payload["lambda_away"]),
    )


def latest_coverage_date(conn: sqlite3.Connection) -> str | None:
    """最近有覆盖账的业务日；表缺失（只读旧库）→ None 不炸调用方。"""
    try:
        row = conn.execute(
            "SELECT MAX(business_date) AS latest FROM forecast_coverage"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return str(row["latest"]) if row is not None and row["latest"] else None


def no_mapping_fixtures(conn: sqlite3.Connection, *, business_date: str) -> list[str]:
    """
    该业务日 no_mapping 覆盖行的队名清单（晨检守门面，identity 票 02）。

    forecast_coverage 只存 fixture_id；canonical 队名经 fx_store 按业务日取
    （fixtures 表 SQL 归 data 域，不跨包 join），detail 保留模型侧断名供
    补别名定位。
    """
    rows = conn.execute(
        """
        SELECT fixture_id, detail FROM forecast_coverage
        WHERE business_date = ? AND reason = 'no_mapping'
        ORDER BY fixture_id
        """,
        (business_date,),
    ).fetchall()
    if not rows:
        return []
    by_id = {
        int(row["id"]): row
        for row in fx_store.fixtures_for_business_date(conn, business_date)
    }
    names: list[str] = []
    for row in rows:
        fixture = by_id.get(int(row["fixture_id"]))
        label = (
            f"{fixture['home_team']} vs {fixture['away_team']}"
            if fixture is not None
            else f"fixture#{row['fixture_id']}"
        )
        detail = str(row["detail"] or "").strip()
        if detail:
            label = f"{label}（{detail}）"
        names.append(label)
    return names


def coverage_months(conn: sqlite3.Connection) -> list[str]:
    """覆盖账出现过的月键清单（票 02 报告月块=覆盖月∪评分月）。"""
    return [
        str(row["m"])
        for row in conn.execute(
            """
            SELECT DISTINCT substr(business_date, 1, 7) AS m FROM forecast_coverage
            ORDER BY m DESC
            """
        ).fetchall()
    ]


def coverage_census_by_month(conn: sqlite3.Connection, month: str) -> dict[str, int]:
    """
    某月覆盖账普查（票 02 报告首行同源读）：按 covered/reason 汇总。

    返回键：total/covered/not_fd_league/no_model/no_mapping/unknown——
    未知 reason 归 unknown 不猜（与 record_coverage 写侧语义一致）。
    """
    rows = conn.execute(
        """
        SELECT covered, reason, COUNT(*) AS n FROM forecast_coverage
        WHERE business_date LIKE ? GROUP BY covered, reason
        """,
        (f"{month}-%",),
    ).fetchall()
    census: dict[str, int] = dict.fromkeys(
        ("total", "covered", "not_fd_league", "no_model", "no_mapping", "unknown"), 0
    )
    for row in rows:
        n = int(row["n"])
        census["total"] += n
        if int(row["covered"]):
            census["covered"] += n
        else:
            reason = str(row["reason"] or "unknown")
            census[reason if reason in census else "unknown"] += n
    return census


def forecast_payloads_by_ids(
    conn: sqlite3.Connection, forecast_ids: list[int]
) -> dict[int, str]:
    """按 id 批量取 Forecast payload（auto-paper 票 02 报告侧即时派生用）。"""
    if not forecast_ids:
        return {}
    placeholders = ",".join("?" * len(forecast_ids))
    rows = conn.execute(
        f"SELECT id, payload FROM forecasts WHERE id IN ({placeholders})",  # noqa: S608 — 占位符拼接，值全参数化
        forecast_ids,
    ).fetchall()
    return {int(row["id"]): str(row["payload"]) for row in rows}


def record_coverage(
    conn: sqlite3.Connection,
    *,
    business_date: str,
    skipped: list[dict[str, str]],
) -> dict[str, int]:
    """
    每日 ML 覆盖普查落账（auto-paper 票 01；forecast_coverage 表归本模块）。

    覆盖判定=该场存在 track=ml Forecast 行（含重复生成被内容哈希吸收的）；
    未覆盖场的 skip 三因直接取 generate_forecasts 的清单，不在清单也不
    覆盖的场（理论不可能，防御）reason 记 unknown 不猜。日重跑 REPLACE
    重建普查——派生态非证据，与基准快照的 write-once 语义刻意不同。
    """
    fixtures = fx_store.fixtures_for_business_date(conn, business_date)
    ids = [int(f["id"]) for f in fixtures]
    covered: set[int] = set()
    if ids:
        placeholders = ",".join("?" * len(ids))
        covered = {
            int(row["fixture_id"])
            for row in conn.execute(
                f"""
                SELECT DISTINCT fixture_id FROM forecasts
                WHERE track = 'ml' AND fixture_id IN ({placeholders})
                """,  # noqa: S608 — 占位符拼接，值全参数化
                ids,
            )
        }
    skip_map = {int(entry["fixture_id"]): entry for entry in skipped}
    now_iso = utc_now_iso()
    for fixture_id in ids:
        entry = skip_map.get(fixture_id)
        is_covered = fixture_id in covered
        conn.execute(
            """
            INSERT OR REPLACE INTO forecast_coverage
            (business_date, fixture_id, covered, reason, detail, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                business_date,
                fixture_id,
                int(is_covered),
                None if is_covered else str(entry["reason"]) if entry else "unknown",
                (
                    None
                    if is_covered or entry is None
                    else str(entry.get("detail"))
                    if entry.get("detail")
                    else None
                ),
                now_iso,
            ),
        )
    conn.commit()
    return {
        "total": len(ids),
        "covered": len(covered),
        "skipped": len(ids) - len(covered),
    }
