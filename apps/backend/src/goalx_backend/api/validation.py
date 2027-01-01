"""验证 API（票 31；票 34 重订边界）：HTTP 映射层，规则在 evaluation/validation。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from goalx_backend.api.deps import (
    ReadOnlyDbDep,
    ReadOnlyResearchDbDep,
    get_db,
)
from goalx_backend.betting import versioning
from goalx_backend.config import get_settings
from goalx_backend.data import corpus_duckdb, ops_sentinel
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct_asof
from goalx_backend.evaluation import (
    anchor_sentinel,
    baseline,
    kernel_health,
)
from goalx_backend.evaluation import forward_validation as fwd
from goalx_backend.evaluation.baseline import BaselineQualityReport
from goalx_backend.evaluation.forward_validation import ForwardSkillReport
from goalx_backend.evaluation.kernel_health import PricingKernelHealthView
from goalx_backend.evaluation.validation import (
    CLV_MIN_BETS,
    CORE_PROMOTION_KEYS,
    BacktestRunDetailView,
    BacktestRunView,
    ValidationProgressView,
    backtest_run_details,
    validation_progress,
)
from goalx_backend.evaluation.validation import list_backtest_runs as list_runs
from goalx_backend.llm import m3_report
from goalx_backend.llm.m3_report import M3ProtocolReport
from goalx_backend.llm.review import verdict_counts as review_verdict_counts

router = APIRouter(tags=["validation"])
DbDep = ReadOnlyDbDep
WriteDbDep = Annotated[sqlite3.Connection, Depends(get_db)]
# 回测表读面走研究库（票 07②：与运行面库分文件）
ResearchDbDep = ReadOnlyResearchDbDep


def _sentinel_breaker_reading(
    db: sqlite3.Connection,
) -> tuple[versioning.BreakerStatus, str]:
    failed_pubs = ops_sentinel.failed_publication_names(db)
    if failed_pubs:
        return "tripped", f"数据集物化失败: {', '.join(failed_pubs)}"
    face = anchor_sentinel.latest_week_face(db)
    alert_axes = [
        axis for axis, entry in sorted(face.items()) if entry.get("status") == "alert"
    ]
    if alert_axes:
        return "tripped", f"尖锐锚周级哨兵告警: {', '.join(alert_axes)}"
    ok_axes = [
        axis for axis, entry in sorted(face.items()) if entry.get("status") == "ok"
    ]
    if ok_axes:
        return "ok", f"尖锐锚周级对账正常 ({len(ok_axes)}/{len(face)} 轴)"
    return "monitoring", "周级断点哨兵样本累积观测中"


def _unlocked_asof_batch(
    db: ReadOnlyDbDep,
    tracks: tuple[str, ...],
) -> fwd.AsOfBatch:
    """
    W0-3 Bug 3：在打开外层 DuckDB reader 之前完成青铜重放预扫描。

    ``_scan_visible_envelopes`` 期间不持有任何 DuckDB reader 锁，杜绝挡住
    08:10 remat 写方；预计算结果通过只读闭包返回，绝不在锁窗内重入扫盘。
    """
    store = CorpusStore(get_settings().corpus_root)
    try:
        resolver = srct_asof.unlocked_batch_asof_resolver(store, corpus_duckdb.reader)
        requests = fwd.collect_replay_requests(db, tracks)
        cache: dict[tuple[str, str], list[srct_asof.qe.SnapshotRow] | None] = {}
        if requests:
            for pair, rows in zip(requests, resolver(requests), strict=True):
                cache[pair] = rows
    finally:
        store.close()

    def _memo(
        reqs: list[tuple[str, str]],
    ) -> list[list[srct_asof.qe.SnapshotRow] | None]:
        return [cache.get(r) for r in reqs]

    return _memo


@router.get(
    "/api/v1/backtest/runs",
    summary="回测 run 列表",
    response_model=list[BacktestRunView],
)
def list_backtest_runs(db: ResearchDbDep) -> list[BacktestRunView]:
    """
    全部回测 run（新→旧），附 overall 指标摘要（读研究库）。

    同步 def（票 04，B2 同族收尾）：同步体 async 会阻事件环，走线程池。
    """
    return list_runs(db)


@router.get(
    "/api/v1/backtest/runs/{run_id}",
    summary="回测 run 详情(分层指标)",
    response_model=BacktestRunDetailView,
    responses={404: {"description": "run 不存在"}},
)
def get_backtest_run(run_id: int, db: ResearchDbDep) -> BacktestRunDetailView:
    """
    一个 run 的全部 scope 指标（overall/联赛/赛季/玩法下注侧;研究库）。

    同步 def（票 04，B2 同族收尾）：同 list_backtest_runs。
    """
    detail = backtest_run_details(db, run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="run not found")
    return detail


@router.get(
    "/api/v1/validation/progress",
    summary="纸面三条件进度、mode 隔离计数与前瞻评分",
    response_model=ValidationProgressView,
)
def get_validation_progress(
    db: DbDep,
    research_db: ResearchDbDep,
    yield_mode: Annotated[
        str, Query(pattern="^(paper|live)$", description="收益曲线 mode")
    ] = "paper",
) -> ValidationProgressView:
    """
    验证页主数据（票 34 边界）：

    - CLV beat：唯一纸面注（单关/2串1 分开报告）≥200 且 beat ≥60%；
    - 市场 skill：前瞻评分集合（冻结赛前 Forecast + 同期市场基准），
      不读取任何历史回测 run，只认部署版本（票 09 裁决）；
    - 复核：误导率 ≤10% 且 ≥10 条（counts 在 api 层取——evaluation 不引 llm）；
    - 整赛季：独立显示，未验收前不通过。
    """
    # W0-3 Bug 3：/validation/progress 仅走 Silver/水位快路径（<50ms），
    # 严禁触发 GB 级 Bronze 扫描（历史重放在 forward-skill/m3-protocol）。
    sentinel_status, sentinel_detail = _sentinel_breaker_reading(db)
    with corpus_duckdb.reader() as duck_con:
        return validation_progress(
            db,
            research_conn=research_db,
            yield_mode=yield_mode,
            review_counts=review_verdict_counts(db),
            duck_con=duck_con,
            asof_batch=None,
            sentinel_status=sentinel_status,
            sentinel_detail=sentinel_detail,
        )


class StrategyPromoteRequest(BaseModel):
    """人工审签策略版本晋升请求（append-only 审计账，WC-08）。"""

    model_config = ConfigDict(extra="forbid")

    version_id: int
    to_state: Literal[
        "registered",
        "shadow",
        "probe",
        "candidate",
        "live-paper",
        "live-real",
    ]
    reason: str = Field(..., min_length=3, max_length=500)
    actor_name: str = Field(default="operator", min_length=1, max_length=64)


class StrategyPromoteResultView(BaseModel):
    """人工审签晋升落账回执。"""

    model_config = ConfigDict(extra="forbid")

    version_id: int
    label: str
    from_state: str
    to_state: str
    actor: str
    reason: str


@router.post(
    "/api/v1/validation/promote",
    summary="人工审签策略版本晋升（强校验零活跃熔断、独立暴露与前瞻三条件）",
    response_model=StrategyPromoteResultView,
    status_code=status.HTTP_201_CREATED,
    responses={
        404: {"description": "策略版本不存在"},
        409: {"description": "熔断触发、验证门槛未达标或非法梯级转移"},
    },
)
def promote_strategy_version(
    body: StrategyPromoteRequest,
    db: WriteDbDep,
    research_db: ResearchDbDep,
) -> StrategyPromoteResultView:
    """人工审签晋升：任一熔断器 tripped 或验证条件未过均以 409 fail-closed 拒绝。"""
    label = versioning.version_label(db, body.version_id)
    from_state = versioning.current_state(db, body.version_id)
    if label is None or from_state is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"strategy version {body.version_id} not found",
        )
    target_state = versioning.StrategyState(body.to_state)
    if not versioning.is_promotion(from_state, target_state):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"invalid_promotion:{from_state.value}->{target_state.value}",
        )

    sentinel_status, sentinel_detail = _sentinel_breaker_reading(db)
    with corpus_duckdb.reader() as duck_con:
        prog = validation_progress(
            db,
            research_conn=research_db,
            review_counts=review_verdict_counts(db),
            duck_con=duck_con,
            asof_batch=None,
            sentinel_status=sentinel_status,
            sentinel_detail=sentinel_detail,
        )

    tripped = [b for b in prog.breakers if b.status == "tripped"]
    if tripped:
        first = tripped[0]
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"breaker_tripped:{first.key}: {first.detail}",
        )

    if target_state in (
        versioning.StrategyState.LIVE_PAPER,
        versioning.StrategyState.LIVE_REAL,
    ):
        version_exposures = versioning.count_independent_paper_exposures(db, label)
        if version_exposures < CLV_MIN_BETS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(f"insufficient_exposures:{version_exposures}/{CLV_MIN_BETS}"),
            )

        required_keys = set(CORE_PROMOTION_KEYS)
        if target_state is versioning.StrategyState.LIVE_REAL:
            required_keys.add("full_season")
        cond_by_key = {c.key: c for c in prog.conditions}
        unmet = [
            key
            for key in required_keys
            if not (cond_by_key.get(key) and cond_by_key[key].achieved)
        ]
        if unmet:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"conditions_unmet:{','.join(sorted(unmet))}",
            )

    clean_actor_suffix = body.actor_name.strip().replace(":", "_")
    actor = f"human:{clean_actor_suffix}"
    clean_reason = body.reason.strip()
    try:
        versioning.transition_version(
            db,
            body.version_id,
            target_state,
            actor=actor,
            reason=clean_reason,
        )
    except versioning.UnknownVersion as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except versioning.InvalidTransition as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    return StrategyPromoteResultView(
        version_id=body.version_id,
        label=label,
        from_state=from_state.value,
        to_state=target_state.value,
        actor=actor,
        reason=clean_reason,
    )


@router.get(
    "/api/v1/validation/forward-skill",
    summary="前瞻评分集合分组报告",
    response_model=ForwardSkillReport,
)
def get_forward_skill(db: DbDep) -> ForwardSkillReport:
    """
    冻结赛前 Forecast × 同期市场基准的分组 skill 与排除分母（票 34）。

    票 05：市场基准接 corpus 行源（srct 链场次 corpus 唯一真值 + 历史
    时点青铜重放；无语料环境自动降级 legacy odds_snapshots 口径）。
    同步 def：corpus 行源含青铜全文件扫（GB 级 ~10s），走线程池不阻
    事件环。
    """
    asof_batch = _unlocked_asof_batch(db, ("ml",))
    with corpus_duckdb.reader() as duck_con:
        return fwd.forward_skill_report(
            db,
            duck_con=duck_con,
            asof_batch=asof_batch if duck_con is not None else None,
        )


@router.get(
    "/api/v1/validation/m3-protocol",
    summary="M3 评测协议报告(三轨参考列+两档冻结阈值)",
    response_model=M3ProtocolReport,
)
def get_m3_protocol(db: DbDep) -> M3ProtocolReport:
    """
    三列（ml/llm/fused）前瞻评分 + 配对 RPS/DM + Tier A/B 达标状态行。

    （票 05 冻结阈值，票 13 落库）。LLM/Fused 永远是参考列——真钱资格
    三条件只读 ML 轨（票 04 冻结）。

    票 03 判词语义：Tier A 的 ECE 检查为三键按样本数（场次数）加权真算（原桩恒 None
    已修）；Tier B 增方向核验——判词三态：达标候选（须用户显式裁决
    切换）/ 未达标 / 方向反向（融合显著更差）——未达标（DM 双侧只测
    有差异，显著更差不再误判达标候选）。

    票 05 口径对齐：ECE 比较改为相同场次集合（两轨 fixture 交集）上
    双侧同分母计算，交集为空/不足=不可比（不默认通过）；盲评两档进
    Tier B 判定——缺席/平局自动通过，方向性结果须人工确认后计入
    （未确认=未达标"待人工确认"）。

    同步 def：同 forward-skill（青铜批扫走线程池）。
    """
    asof_batch = _unlocked_asof_batch(db, ("ml", "llm", "fused"))
    with corpus_duckdb.reader() as duck_con:
        return m3_report.m3_protocol_report(
            db,
            duck_con=duck_con,
            asof_batch=asof_batch if duck_con is not None else None,
        )


@router.get(
    "/api/v1/validation/kernel-health",
    summary="现役 PricingKernel (canonical) 四维体检面",
    response_model=PricingKernelHealthView,
)
def get_pricing_kernel_health(request: Request, db: DbDep) -> PricingKernelHealthView:
    """五玩法校准曲线/ECE、EV_lower 覆盖、CLV 分布与校准工件到期倒计时。"""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    return kernel_health.build_pricing_kernel_health(
        db,
        calibration_artifact_path=settings.calibration_artifact_path,
    )


@router.get(
    "/api/v1/backtest/baseline-quality",
    summary="历史基准分期/来源质检",
    response_model=BaselineQualityReport,
)
def get_baseline_quality(db: DbDep) -> BaselineQualityReport:
    """
    PSC/AvgC 按 2025-07-23 切期的数量/缺失/overround/两源差异（票 34）。

    同步 def（票 04，B2 同族收尾）：同 list_backtest_runs。
    """
    return baseline.baseline_quality_report(db)
