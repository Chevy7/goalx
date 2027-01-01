"""GoalX FastAPI application factory and system routes."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from goalx_backend.api import accuracy as accuracy_api
from goalx_backend.api import bets as bets_api
from goalx_backend.api import evidence as evidence_api
from goalx_backend.api import fixtures as fixtures_api
from goalx_backend.api import markets as markets_api
from goalx_backend.api import ops as ops_api
from goalx_backend.api import polymarket as polymarket_api
from goalx_backend.api import pool as pool_api
from goalx_backend.api import results as results_api
from goalx_backend.api import validation as validation_api
from goalx_backend.config import Environment, Settings, get_settings
from goalx_backend.data import today as today_mod
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect as db_connect
from goalx_backend.db import verify_storage_ready
from goalx_backend.errors import GoalxError
from goalx_backend.run_fingerprint import process_face
from goalx_backend.schedules import (
    EmbeddedScheduler,
    acquire_serve_lock,
    log_startup_fingerprint,
    release_serve_lock,
    select_jobs,
)

OPENAPI_DESCRIPTION = (
    "GoalX backend API. The contract under `contracts/openapi/v1.json` is the "
    "reviewed source of truth; this application must serve exactly that document."
)

_RESERVED_NON_SPA_PREFIXES: frozenset[str] = frozenset(
    {"api", "assets", "healthz", "readyz", "docs", "redoc", "openapi.json"}
)


class _SSEExemptGZipMiddleware:
    """Apply GZip (>= 1 KiB) while bypassing SSE endpoints and event streams."""

    def __init__(self, app: ASGIApp, *, minimum_size: int = 1024) -> None:
        self._app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = str(scope.get("path", ""))
            headers = scope.get("headers") or ()
            accept = ""
            for key, value in headers:
                if key.lower() == b"accept":
                    accept = value.decode("latin-1").lower()
                    break
            if path.endswith("/ask") or "text/event-stream" in accept:
                await self._app(scope, receive, send)
                return
        await self._gzip(scope, receive, send)


def _is_forbidden_spa_path(rel_path: str) -> bool:
    """Reject hidden segments, parent traversal, and null bytes."""
    if "\x00" in rel_path:
        return True
    rel = Path(rel_path)
    return rel.is_absolute() or any(
        part == ".." or part.startswith(".") for part in rel.parts
    )


def _safe_static_file(root: Path, rel_path: str) -> Path | None:
    """Resolve a non-hidden regular file strictly inside ``root``."""
    if not rel_path or _is_forbidden_spa_path(rel_path):
        return None
    try:
        candidate = (root / rel_path).resolve()
    except (OSError, ValueError):
        return None
    if not (candidate.is_relative_to(root) and candidate.is_file()):
        return None
    resolved_rel = candidate.relative_to(root)
    if any(part.startswith(".") for part in resolved_rel.parts):
        return None
    return candidate


class _ImmutableStaticFiles(StaticFiles):
    """Serve Vite content-hashed `/assets/*` bundles with immutable long-term cache."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _mount_web_dist(app: FastAPI, dist_dir: Path) -> None:
    """Mount built SPA assets and catch-all fallback after all API routers."""
    root = dist_dir.resolve()
    index_html = root / "index.html"
    if not index_html.is_file():
        logger.warning("GOALX_WEB_DIST_DIR missing index.html: {}", root)
        return
    assets_dir = root / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets", _ImmutableStaticFiles(directory=assets_dir), name="web-assets"
        )

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    def serve_spa(full_path: str) -> FileResponse:
        stripped = full_path.lstrip("/")
        first_segment = stripped.split("/", 1)[0] if stripped else ""
        if first_segment in _RESERVED_NON_SPA_PREFIXES or (
            stripped and _is_forbidden_spa_path(stripped)
        ):
            raise HTTPException(status_code=404, detail="Not Found")
        static_file = _safe_static_file(root, stripped)
        if static_file is not None:
            return FileResponse(static_file)
        return FileResponse(index_html, headers={"Cache-Control": "no-cache"})


class StatusResponse(BaseModel):
    """Machine-readable service identity."""

    app_name: str
    app_version: str
    environment: Environment


class _BackgroundPrewarmer:
    """Coalesce startup & post-job read-cache prewarm onto at most one thread."""

    def __init__(self, resolved: Settings) -> None:
        self._resolved = resolved
        self._lock = threading.Lock()
        self._active = False
        self._pending = False
        self._stopped = False
        self._thread: threading.Thread | None = None

    def trigger(self, job_key: str) -> None:
        if job_key == "stack-watchdog":
            return
        with self._lock:
            if self._stopped:
                return
            if self._active:
                self._pending = True
                return
            self._active = True
            self._pending = False
            thread = threading.Thread(
                target=self._run_loop,
                name="goalx-cache-prewarm",
                daemon=True,
            )
            self._thread = thread
        try:
            thread.start()
        except BaseException:
            with self._lock:
                self._active = False
                self._pending = False
                if self._thread is thread:
                    self._thread = None
            raise

    def stop(self, *, timeout: float = 2.0) -> None:
        with self._lock:
            self._stopped = True
            self._pending = False
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def _run_loop(self) -> None:
        try:
            while True:
                with self._lock:
                    if self._stopped:
                        return
                _startup_prewarm(self._resolved)
                with self._lock:
                    if self._stopped or not self._pending:
                        return
                    self._pending = False
        finally:
            with self._lock:
                self._active = False
                self._pending = False
                if self._thread is threading.current_thread():
                    self._thread = None


def _startup_prewarm(resolved: Settings) -> None:
    """Best-effort daemon prewarm for homepage and sentinel read caches."""
    try:
        fixtures_api.prewarm_live_today_cache(resolved)
    except Exception as exc:
        logger.warning("startup prewarm live today cache skipped: {}", exc)
    try:
        ops_api.prewarm_ops_sentinel_cache(resolved)
    except Exception as exc:
        logger.warning("startup prewarm ops sentinel cache skipped: {}", exc)


async def _run_lifespan(app: FastAPI, resolved: Settings) -> AsyncGenerator[None]:
    """Manage startup/shutdown logging and optional embedded APScheduler."""
    logger.info(
        "{} v{} starting ({})",
        resolved.app_name,
        resolved.app_version,
        resolved.environment,
    )
    log_startup_fingerprint()
    scheduler: EmbeddedScheduler | None = None
    prewarmer: _BackgroundPrewarmer | None = None
    store: CorpusStore | None = None
    lock_acquired = False
    app.state.scheduler = None
    try:
        if resolved.enable_embedded_scheduler:
            if not acquire_serve_lock():
                raise RuntimeError(
                    "embedded scheduler lock held (.scratch/serve.lock); "
                    "stop existing scheduler before starting single-process server"
                )
            lock_acquired = True
            store = CorpusStore(resolved.corpus_root)
            selected = select_jobs(resolved.scheduler_only)
            scheduler = EmbeddedScheduler(selected, store)
            prewarmer = _BackgroundPrewarmer(resolved)

            def _on_job_done(job_key: str) -> None:
                today_mod.invalidate_today_watermarks()
                prewarmer.trigger(job_key)

            scheduler.set_post_job_hook(_on_job_done)
            scheduler.start()
            app.state.scheduler = scheduler
            prewarmer.trigger("startup")
        yield
    finally:
        if prewarmer is not None:
            prewarmer.stop()
        if scheduler is not None:
            await scheduler.stop()
        if store is not None:
            store.close()
        if lock_acquired:
            release_serve_lock()
        app.state.scheduler = None
        logger.info("{} stopping", resolved.app_name)


def _readyz_payload(app: FastAPI, version: int) -> dict[str, str]:
    payload: dict[str, str] = {
        "status": "ready",
        "schema_version": str(version),
    }
    scheduler = getattr(app.state, "scheduler", None)
    snap_fn = getattr(scheduler, "snapshot", None) if scheduler is not None else None
    if callable(snap_fn):
        snap = snap_fn()
        if isinstance(snap, dict):
            heartbeat_at = snap.get("heartbeat_at")
            if isinstance(heartbeat_at, str) and heartbeat_at:
                payload["heartbeat_at"] = heartbeat_at
            payload["scheduler_running"] = "true" if snap.get("running") else "false"
    return payload


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(GoalxError)
    async def _goalx_error_handler(_request: Request, exc: GoalxError) -> JSONResponse:
        detail_fn = getattr(exc, "detail", None)
        detail = detail_fn() if callable(detail_fn) else str(exc)
        return JSONResponse(
            status_code=exc.http_status,
            content={
                "type": f"urn:goalx:error:{exc.error_code.lower()}",
                "title": type(exc).__name__,
                "status": exc.http_status,
                "detail": detail,
                "error_code": exc.error_code,
                "details": exc.details,
            },
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        raw_errors = jsonable_encoder(exc.errors())
        pointers = [
            {
                "pointer": "/" + "/".join(str(p) for p in err.get("loc", ())),
                "detail": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
            for err in raw_errors
        ]
        return JSONResponse(
            status_code=422,
            content={
                "type": "urn:goalx:error:validation_error",
                "title": "RequestValidationError",
                "status": 422,
                "detail": raw_errors,
                "error_code": "VALIDATION_ERROR",
                "errors": pointers,
            },
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the GoalX ASGI application."""
    resolved = settings if settings is not None else get_settings()
    # 运行指纹启动时算一次（票 06）：git_sha/dirty/config_hash/schema。
    # git 子进程只在启动跑一次;schema 探测走只读连接,库未迁移/缺席=
    # unknown——healthz 探针路径零子进程零库访问。
    try:
        fp_conn = db_connect(resolved.db_path, readonly=True)
        try:
            runtime_face = process_face(resolved, conn=fp_conn)
        finally:
            fp_conn.close()
    except sqlite3.Error:
        runtime_face = process_face(resolved)

    @asynccontextmanager
    async def lifespan(instance: FastAPI) -> AsyncGenerator[None]:
        async for _ in _run_lifespan(instance, resolved):
            yield

    app = FastAPI(
        title=resolved.app_name,
        version=resolved.app_version,
        description=OPENAPI_DESCRIPTION,
        lifespan=lifespan,
        servers=[{"url": "http://127.0.0.1:8000", "description": "Local development"}],
        license_info={"name": "MIT", "url": "https://opensource.org/licenses/MIT"},
        openapi_tags=[
            {
                "name": "system",
                "description": "Health, readiness and service identity.",
            },
            {"name": "fixtures", "description": "竞彩场次对照与赔率时序(今日页)。"},
            {
                "name": "markets",
                "description": "玩法轴读模型(进球类 ttg/crs 报价与矩阵推导概率/EV)。",
            },
            {"name": "bets", "description": "注级建议、票级回录与复盘列表。"},
            {
                "name": "pool",
                "description": "传统足彩彩池期次/对阵/分布与代采入口(14场任9)。",
            },
            {"name": "results", "description": "开奖导入、结算批跑与资金池。"},
            {
                "name": "validation",
                "description": "回测 run/指标与纸面三条件进度(验证页)。",
            },
            {
                "name": "evidence",
                "description": "LLM 线证据面：证据卡/证据链/复核队列/盲评(M3, 票 14)。",
            },
            {
                "name": "ops",
                "description": (
                    "语料与身份哨兵台、锚点覆盖矩阵、身份日账与"
                    " append-only 人工裁决账。"
                ),
            },
            {
                "name": "polymarket",
                "description": "Polymarket 公开只读影子监控（零钱包零写请求）。",
            },
        ],
    )
    app.state.settings = resolved
    app.state.runtime_face = runtime_face
    app.add_middleware(_SSEExemptGZipMiddleware, minimum_size=1024)
    _register_error_handlers(app)

    @app.get("/healthz", tags=["system"], summary="Liveness probe")
    async def health_check() -> dict[str, str]:
        """Report whether the process is alive (with startup runtime fingerprint)."""
        # 指纹字段见 run_fingerprint.process_face（票 06 运行隔离）:
        # git_sha/git_dirty/config_hash/schema_version——dirty=true 时
        # 晨检亮黄（人裁决①:照跑不拒）。
        return {"status": "ok", **app.state.runtime_face}

    @app.get(
        "/readyz",
        tags=["system"],
        summary="Readiness probe",
        responses={
            503: {
                "description": "业务库缺失/不可读或 schema 版本与部署不一致",
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {"detail": {"type": "string"}},
                            "required": ["detail"],
                        }
                    }
                },
            }
        },
    )
    def readiness_check() -> dict[str, str]:
        """
        Report whether the service can accept traffic（票 10④）。

        轻量检查：业务库存在可读 + schema 版本 == 部署迁移链末版（低/高
        都不可服务）。不做 corpus 扫描/研究库/数据新鲜度——那由晨检与页面
        降级表达。
        """
        try:
            version = verify_storage_ready(resolved.db_path)
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(status_code=503, detail=f"业务库不可读: {exc}") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _readyz_payload(app, version)

    @app.get(
        "/api/v1/status",
        tags=["system"],
        summary="Service identity",
        response_model=StatusResponse,
    )
    async def get_status() -> StatusResponse:
        """Return service name, version and environment."""
        return StatusResponse(
            app_name=resolved.app_name,
            app_version=resolved.app_version,
            environment=resolved.environment,
        )

    app.include_router(fixtures_api.router)
    app.include_router(markets_api.router)
    app.include_router(accuracy_api.router)
    app.include_router(bets_api.router)
    app.include_router(pool_api.router)
    app.include_router(results_api.router)
    app.include_router(validation_api.router)
    app.include_router(evidence_api.router)
    app.include_router(ops_api.router)
    app.include_router(polymarket_api.router)
    if resolved.web_dist_dir is not None:
        _mount_web_dist(app, resolved.web_dist_dir)
    return app


app = create_app()
