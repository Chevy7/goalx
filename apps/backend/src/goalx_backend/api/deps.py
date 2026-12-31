"""
API 共享依赖：请求级 SQLite 连接。

运行面库迁移由部署方/CLI 执行；研究库纯幂等 CREATE 链，连接时即席
迁移——票 07②。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request

from goalx_backend.config import Settings, get_settings
from goalx_backend.db import connect, connect_research


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """Open a per-request connection (WAL 支持并发读写)。"""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    conn = connect(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def get_writable_peers_db(request: Request) -> Iterator[sqlite3.Connection]:
    """跨域写端点专用连接（仅当确实需写 reference/catalog 从库时使用）。"""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    conn = connect(settings.db_path, writable_peers=True)
    try:
        yield conn
    finally:
        conn.close()


def get_readonly_db(request: Request) -> Iterator[sqlite3.Connection]:
    """GET 端点只读连接（PRAGMA query_only=ON + busy_timeout=15000）。"""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    conn = connect(settings.db_path, readonly=True)
    try:
        yield conn
    finally:
        conn.close()


def get_research_db(request: Request) -> Iterator[sqlite3.Connection]:
    """
    请求级研究库连接（票 07②）：backtest 表读面。

    与运行面库分文件——研究长跑与运营写入互不占写锁。
    """
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    conn = connect_research(settings.research_db_path)
    try:
        yield conn
    finally:
        conn.close()


def get_readonly_research_db(request: Request) -> Iterator[sqlite3.Connection]:
    """研究库 GET 只读连接（首开缺库时回退建库迁移，保持隔离守卫语义）。"""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    if not settings.research_db_path.exists():
        init_conn = connect_research(settings.research_db_path)
        init_conn.close()
    conn = connect_research(settings.research_db_path, readonly=True)
    try:
        yield conn
    finally:
        conn.close()


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]
WritablePeersDbDep = Annotated[sqlite3.Connection, Depends(get_writable_peers_db)]
ReadOnlyDbDep = Annotated[sqlite3.Connection, Depends(get_readonly_db)]
ResearchDbDep = Annotated[sqlite3.Connection, Depends(get_research_db)]
ReadOnlyResearchDbDep = Annotated[sqlite3.Connection, Depends(get_readonly_research_db)]
