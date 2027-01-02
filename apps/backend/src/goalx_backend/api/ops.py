"""Ops sentinel & append-only adjudication API (Ticket 10, D-1 / Rule U6)."""

from __future__ import annotations

import fcntl
import os
import sqlite3
import threading
import time
from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from goalx_backend import tasks
from goalx_backend.api.deps import (
    ReadOnlyDbDep,
    ReadOnlyResearchDbDep,
    ResearchDbDep,
    WritablePeersDbDep,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import jc_srct_identity, ops_sentinel, today
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect as db_connect
from goalx_backend.db import connect_research, utc_now_iso
from goalx_backend.evaluation import anchor_sentinel

router = APIRouter(tags=["ops"])


def _request_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


class PublicationItemView(BaseModel):
    """Latest BuildPublication record for a dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset: str
    status: Literal["built", "deferred", "failed"]
    ran_at: str
    note: str
    inputs: dict[str, Any]
    backlog: dict[str, Any]


class WatermarkItemView(BaseModel):
    """Latest APScheduler job watermark record."""

    model_config = ConfigDict(extra="forbid")

    job_key: str
    last_started_at: str | None
    last_succeeded_at: str | None
    last_status: str
    last_error: str | None
    missed_runs: int
    updated_at: str


class QuarantineRecordView(BaseModel):
    """Quarantined corrupt Bronze/Raw archive entry."""

    model_config = ConfigDict(extra="forbid")

    id: int
    layer: str
    provider: str
    dataset: str
    artifact_key: str
    reason: str
    intact_rows: int
    replayed_rows: int
    quarantined_at: str


class QuarantineSummaryView(BaseModel):
    """Corrupt archive quarantine summary (`status=degraded` when unavailable)."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    total: int | None
    bronze_count: int | None
    raw_count: int | None
    recent: list[QuarantineRecordView]


class DiskStatusView(BaseModel):
    """CorpusStore disk free-space check."""

    model_config = ConfigDict(extra="forbid")

    path: str
    free_gib: float | None
    total_gib: float | None
    threshold_gib: float
    status: Literal["ok", "low", "degraded"]


class BackupVolumeIsolationView(BaseModel):
    """Physical volume isolation status between state_root and backup_dir."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "warn"]
    reason: str | None = None
    state_root: str
    backup_dir: str
    state_root_dev: int
    backup_dir_dev: int


class OpsFindingView(BaseModel):
    """Active health check finding."""

    model_config = ConfigDict(extra="forbid")

    fingerprint: str
    severity: str
    title: str
    body: str


class OpsAlertEventView(BaseModel):
    """Recent dual-channel alert or recovery delivery event."""

    model_config = ConfigDict(extra="forbid")

    id: int
    fingerprint: str
    kind: Literal["alert", "recovery"]
    severity: str
    title: str
    body: str
    macos_delivery: str
    email_delivery: str
    created_at: str


class AlertChannelsView(BaseModel):
    """Readiness of local alert delivery channels."""

    model_config = ConfigDict(extra="forbid")

    macos_enabled: bool
    smtp_configured: bool


class CalibrationHealthView(BaseModel):
    """Signed OOF CalibrationArtifact health and expiry sentinel."""

    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "healthy",
        "expiring_soon",
        "expired_fail_closed",
        "missing",
        "version_mismatch",
    ]
    diagnostic_only: bool
    artifact_version: str | None
    sha256: str | None
    expires_at: str | None
    remaining_hours: float | None
    reason: str | None


class OpsSentinelView(BaseModel):
    """Full /ops sentinel snapshot (`degraded` explicitly marks missing surfaces)."""

    model_config = ConfigDict(extra="forbid")

    checked_at: str
    overall_status: Literal["healthy", "degraded", "alert"]
    headline: str
    degraded_reasons: list[str]
    pending_adjudications: int | None
    findings: list[OpsFindingView]
    publications: list[PublicationItemView]
    watermarks: list[WatermarkItemView]
    quarantine: QuarantineSummaryView
    disk: DiskStatusView
    backup_volume_isolation: BackupVolumeIsolationView | None = None
    calibration: CalibrationHealthView
    channels: AlertChannelsView
    recent_alerts: list[OpsAlertEventView]


class WeeklyAnchorAxisView(BaseModel):
    """Latest weekly anchor sentinel verdict for one axis."""

    model_config = ConfigDict(extra="forbid")

    axis: str
    iso_year: int
    iso_week: int
    status: str
    n_fixtures: int
    metrics: dict[str, Any]
    computed_at: str


class CompetitionAnchorRowView(BaseModel):
    """Per-competition anchor coverage over the active fixture window."""

    model_config = ConfigDict(extra="forbid")

    competition: str
    fixtures_n: int
    identity_linked_n: int
    cid177_quoted_n: int
    cid177_pct: float
    cid47_pct: float
    propline_pct: float
    jc_pct: float


class AnchorBookColumnView(BaseModel):
    """Anchor coverage matrix column header metadata (resolved name + raw cid)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    raw_id: str
    display_name: str


class AnchorMatrixView(BaseModel):
    """Weekly anchor sentinel axes and per-competition coverage matrix."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    degraded_reason: str | None
    checked_at: str
    book_columns: list[AnchorBookColumnView] = Field(default_factory=list)
    weekly_axes: list[WeeklyAnchorAxisView]
    competitions: list[CompetitionAnchorRowView]


class IdentityLedgerDayView(BaseModel):
    """Single Beijing calendar day summary inside the identity daily ledger window."""

    model_config = ConfigDict(extra="forbid")

    day: str
    present: bool
    green: bool
    problems: list[str]
    gates: dict[str, int | None]


class IdentityLedgerWindowView(BaseModel):
    """14-day identity daily ledger grid and 7-day closure window progress."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    degraded_reason: str | None
    through_day: str
    consecutive_green: int
    target_days: int
    weekend_covered: bool
    closure_ready: bool
    recompute_consistent: bool | None
    cutover_status: str
    days: list[IdentityLedgerDayView]


class ActiveRulingView(BaseModel):
    """Active adjudication summary keyed by kind."""

    model_config = ConfigDict(extra="forbid")

    id: int
    decision: str
    reason: str
    decided_by: str
    decided_at: str


class AdjudicationQueueItemView(BaseModel):
    """Side-by-side identity review item from jc_srct_catalog."""

    model_config = ConfigDict(extra="forbid")

    jc_match_id: str
    sid: str | None
    league_jc: str
    league_srct: str
    season: str
    home_jc: str
    away_jc: str
    home_srct: str | None
    away_srct: str | None
    last_change_date: str
    kickoff_date: str | None
    status: str
    cause: str | None
    score_check: str | None
    strict: bool | None
    pool_order: str | None
    score_reversed: bool
    orientation_swap: bool
    orientation_conflict: bool
    jc_score: str | None
    srct_score: str | None
    orientation_confirm_blocked: bool
    orientation_block_reason: str | None
    active_rulings: dict[str, ActiveRulingView]


class AdjudicationRecordView(BaseModel):
    """Immutable append-only adjudication ledger row."""

    model_config = ConfigDict(extra="forbid")

    id: int
    subject: str
    kind: str
    decision: str
    sid: str | None
    reason: str
    evidence_ref: str
    decided_by: str
    decided_at: str
    supersedes: int | None


class AdjudicationQueueView(BaseModel):
    """Adjudication review queue and append-only history."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    degraded_reason: str | None
    items: list[AdjudicationQueueItemView]
    history: list[AdjudicationRecordView]


class AdjudicationCreateRequest(BaseModel):
    """Request payload for appending a new identity adjudication row."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(..., min_length=1, description="Official jc_match_id")
    kind: Literal[
        "catalog_link",
        "settlement_conflict",
        "dual_claim",
        "xg_pending",
        "admin_flag",
        "catalog_orientation",
    ]
    decision: Literal["confirm", "withdraw", "force_link", "defer"]
    sid: str | None = Field(default=None, description="Optional Source T sid")
    reason: str = Field(..., min_length=1, description="Mandatory audit rationale")
    evidence_ref: str = Field(
        ..., min_length=1, description="Mandatory evidence link/ref"
    )
    decided_by: str = Field(default="operator", min_length=1)
    supersedes: int | None = Field(
        default=None,
        description="Optional prior adjudication id replaced by this new row",
    )


class TestAlertRequest(BaseModel):
    """Trigger payload for dual-channel alert self-test."""

    model_config = ConfigDict(extra="forbid")

    dry_run: bool = False


class TestAlertResponse(BaseModel):
    """Result of dual-channel self-test alert dispatch."""

    model_config = ConfigDict(extra="forbid")

    fingerprint: str
    dry_run: bool
    macos_delivery: str
    email_delivery: str
    recorded_at: str


@router.get(
    "/api/v1/ops/sentinel",
    summary="语料与管线哨兵快照",
    response_model=OpsSentinelView,
)
def get_ops_sentinel(
    request: Request,
    db: ReadOnlyDbDep,
    rdb: ReadOnlyResearchDbDep,
) -> OpsSentinelView:
    """Return full read-only /ops sentinel snapshot with explicit degraded flags."""
    settings = _request_settings(request)
    store = CorpusStore(settings.corpus_root)
    try:
        payload = ops_sentinel.ops_sentinel_snapshot(db, rdb, store, settings)
    finally:
        store.close()
    return OpsSentinelView.model_validate(payload)


def prewarm_ops_sentinel_cache(settings: Settings) -> None:
    """Populate slow-moving `/ops/sentinel` adjudication counts via readonly DBs."""
    conn: sqlite3.Connection | None = None
    rconn: sqlite3.Connection | None = None
    store: CorpusStore | None = None
    try:
        conn = db_connect(settings.db_path, readonly=True)
        if settings.research_db_path.exists():
            rconn = connect_research(settings.research_db_path, readonly=True)
        store = CorpusStore(settings.corpus_root)
        ops_sentinel.ops_sentinel_snapshot(
            conn,
            rconn if rconn is not None else conn,
            store,
            settings,
        )
    finally:
        if store is not None:
            store.close()
        if rconn is not None:
            rconn.close()
        if conn is not None:
            conn.close()


@router.get(
    "/api/v1/ops/anchors",
    summary="尖锐锚分赛事覆盖率与周级哨兵",
    response_model=AnchorMatrixView,
)
def get_ops_anchors(
    db: ReadOnlyDbDep,
    days: int = Query(default=3, ge=1, le=14),
) -> AnchorMatrixView:
    """Return weekly anchor sentinel verdicts and per-competition coverage matrix."""
    face = anchor_sentinel.latest_week_face(db)
    weekly_axes = [{"axis": axis, **entry} for axis, entry in sorted(face.items())]
    payload = ops_sentinel.anchor_coverage_matrix(
        db, weekly_axes=weekly_axes, days=days
    )
    return AnchorMatrixView.model_validate(payload)


@router.get(
    "/api/v1/ops/identity/ledger",
    summary="身份日账 14 日窗口与七日绿窗进度",
    response_model=IdentityLedgerWindowView,
)
def get_ops_identity_ledger(
    request: Request,
    days: int = Query(default=14, ge=7, le=30),
) -> IdentityLedgerWindowView:
    """Return 14-day identity daily ledger grid and 7-day closure status."""
    settings = _request_settings(request)
    store = CorpusStore(settings.corpus_root)
    try:
        payload = ops_sentinel.identity_ledger_window(store, days=days)
    finally:
        store.close()
    return IdentityLedgerWindowView.model_validate(payload)


@router.get(
    "/api/v1/ops/adjudications",
    summary="跨源身份裁决队列与 append-only 历史账",
    response_model=AdjudicationQueueView,
)
def get_ops_adjudications(
    request: Request,
    db: ReadOnlyDbDep,
    rdb: ReadOnlyResearchDbDep,
    limit: int = Query(default=100, ge=1, le=300),
) -> AdjudicationQueueView:
    """List reviewable identity conflicts side-by-side plus immutable ruling history."""
    settings = _request_settings(request)
    store = CorpusStore(settings.corpus_root)
    try:
        payload = ops_sentinel.adjudication_queue_snapshot(
            db, rdb, limit=limit, store=store
        )
    finally:
        store.close()
    return AdjudicationQueueView.model_validate(payload)


@router.post(
    "/api/v1/ops/adjudications",
    summary="追加写入人工裁决账（append-only，阻断矛盾换向裁决）",
    response_model=AdjudicationRecordView,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "矛盾的方向裁决（行自身名字与非对称比分均否认换向）"},
        422: {"description": "裁决字段非法或对象不符合要求"},
    },
)
def create_ops_adjudication(
    body: AdjudicationCreateRequest,
    db: ReadOnlyDbDep,
    rdb: ResearchDbDep,
) -> AdjudicationRecordView:
    """Append a new ruling row to jc_identity_adjudications (never mutates history)."""
    official_scores = ops_sentinel.official_scores_by_jc_id(db)
    score_override = official_scores.get(body.subject.strip())
    pool_order = ops_sentinel.resolve_pool_order_for_subject(
        db, rdb, body.subject.strip()
    )
    try:
        adj_id = jc_srct_identity.record_adjudication(
            rdb,
            subject=body.subject,
            kind=body.kind,
            decision=body.decision,
            sid=body.sid,
            reason=body.reason,
            evidence_ref=body.evidence_ref,
            decided_by=body.decided_by,
            supersedes=body.supersedes,
            score_override=score_override,
            pool_order=pool_order,
        )
    except jc_srct_identity.OrientationContradictionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    today.invalidate_today_watermarks()
    row = jc_srct_identity.adjudication_row(rdb, adj_id)
    if not row:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="裁决写入后回读失败",
        )
    return AdjudicationRecordView.model_validate(row)


@router.post(
    "/api/v1/ops/alerts/test",
    summary="触发双通道告警自检（macOS 系统通知 + SMTP）",
    response_model=TestAlertResponse,
)
def trigger_ops_test_alert(
    request: Request,
    body: TestAlertRequest,
    db: WritablePeersDbDep,
) -> TestAlertResponse:
    """Run or dry-run a dual-channel ops self-test alert outside DB transactions."""
    settings = _request_settings(request)
    payload = ops_sentinel.dispatch_test_alert(db, settings, dry_run=body.dry_run)
    return TestAlertResponse.model_validate(payload)


OpsRecoveryAction = Literal["ingest_jingcai", "sync_results", "run_settlement"]

_RECOVERY_LOCKS_GUARD = threading.Lock()
_RECOVERY_LOCKS: dict[str, threading.Lock] = {}

_RECOVERY_WATERMARK_KEYS: dict[OpsRecoveryAction, str] = {
    "ingest_jingcai": "manual-ingest-jingcai",
    "sync_results": "manual-draw-sync",
    "run_settlement": "manual-settlement",
}

_RECOVERY_SCHEDULER_OVERLAPS: dict[OpsRecoveryAction, frozenset[str]] = {
    "ingest_jingcai": frozenset(
        {
            "daily-capture",
            "daily-capture-window",
            "daily-capture-window-evening",
            "jingcai-snapshot",
        }
    ),
    "sync_results": frozenset({"draw-results-sync", "draw-results-sweep"}),
    "run_settlement": frozenset({"daily-wrap", "settlement-sweep"}),
}


def get_recovery_lock(action: str) -> threading.Lock:
    """Return process-wide non-blocking mutex for a manual recovery action."""
    with _RECOVERY_LOCKS_GUARD:
        lock = _RECOVERY_LOCKS.get(action)
        if lock is None:
            lock = threading.Lock()
            _RECOVERY_LOCKS[action] = lock
        return lock


class OpsRecoveryResultView(BaseModel):
    """Idempotent manual recovery action execution or coalesced status."""

    model_config = ConfigDict(extra="forbid")

    action: OpsRecoveryAction
    status: Literal["executed", "already_running"]
    coalesced: bool
    duration_ms: int
    message: str
    ran_at: str
    summary: dict[str, Any] = Field(default_factory=dict)


def _coalesced_recovery(
    action: OpsRecoveryAction, reason: str
) -> OpsRecoveryResultView:
    return OpsRecoveryResultView(
        action=action,
        status="already_running",
        coalesced=True,
        duration_ms=0,
        message=reason,
        ran_at=utc_now_iso(),
        summary={},
    )


def _execute_recovery_action(
    action: OpsRecoveryAction, settings: Settings
) -> tuple[str, dict[str, Any]]:
    if action == "run_settlement":
        stats = tasks.settlement_sweep(settings)
        return (
            f"结算批跑完成（已结算 {stats.get('settled', 0)} 笔）",
            dict(stats),
        )
    if action == "sync_results":
        result = tasks.draw_results_sync(settings)
        uniform_info = result.get("uniform")
        imported = (
            int(uniform_info.get("imported", 0))
            if isinstance(uniform_info, dict)
            else 0
        )
        return (
            f"官方赛果同步完成（新增导入 {imported} 场）",
            dict(result),
        )
    jc_stats = tasks.jingcai_snapshot(settings)
    summary = asdict(jc_stats)
    return (
        f"竞彩盘面拉取完成（{jc_stats.matches} 场 / {jc_stats.snapshots} 条快照）",
        summary,
    )


@router.post(
    "/api/v1/ops/recover/{action}",
    summary="受运行锁保护的幂等手动恢复动作（盘面拉取 / 赛果同步 / 结算批跑）",
    response_model=OpsRecoveryResultView,
)
def trigger_ops_recovery(
    action: OpsRecoveryAction,
    request: Request,
) -> OpsRecoveryResultView:
    """Execute manual ops recovery outside DB write tx and coalesce overlaps."""
    scheduler = getattr(request.app.state, "scheduler", None)
    active_jobs: set[str] = set(getattr(scheduler, "_active_jobs", set()) or ())
    if active_jobs & _RECOVERY_SCHEDULER_OVERLAPS[action]:
        return _coalesced_recovery(
            action, "同名后台定时任务正在运行，本次手动触发已幂等合并"
        )

    proc_lock = get_recovery_lock(action)
    if not proc_lock.acquire(blocking=False):
        return _coalesced_recovery(action, "同项恢复动作已在执行中，本次点击已幂等合并")

    settings = _request_settings(request)
    lock_dir = settings.corpus_root / "runtime" / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"ops-{action}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    flocked = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            flocked = True
        except BlockingIOError:
            return _coalesced_recovery(
                action, "检测到运行文件锁占用，本次手动触发已幂等合并"
            )

        started_iso = utc_now_iso()
        started_mono = time.monotonic()
        wm_key = _RECOVERY_WATERMARK_KEYS[action]
        store = CorpusStore(settings.corpus_root)
        try:
            store.record_job_start(wm_key, started_at=started_iso)
            try:
                msg, summary = _execute_recovery_action(action, settings)
            except Exception as exc:
                finished_iso = utc_now_iso()
                store.record_job_finish(
                    wm_key,
                    status="failed",
                    finished_at=finished_iso,
                    error=f"{type(exc).__name__}: {exc}"[:400],
                )
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"恢复动作 {action} 执行失败: {exc}",
                ) from exc
            finished_iso = utc_now_iso()
            duration_ms = max(0, round((time.monotonic() - started_mono) * 1000))
            store.record_job_finish(
                wm_key,
                status="ok",
                finished_at=finished_iso,
                error=None,
            )
        finally:
            store.close()

        return OpsRecoveryResultView(
            action=action,
            status="executed",
            coalesced=False,
            duration_ms=duration_ms,
            message=msg,
            ran_at=finished_iso,
            summary=summary,
        )
    finally:
        if flocked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        proc_lock.release()
