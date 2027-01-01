"""
CorpusStore 语料树（ADR-0011 决策 1/2）：raw 压缩件+sha256 与独立 checkpoint。

repo 外独立数据资产树（默认 ~/goalx-data/，路径经 config 覆盖），与运行面
SQLite 互不相扰：爬虫状态不进运行面 runs 表族，运行面也永不写语料树。
目录树 = raw/ + bronze/ + silver/ + gold/（feature 预留，schema 归模型图）+
duckdb/ + checkpoint.db（本模块自持表 SQL，ADR-0008）。

raw 落盘约定：每响应 gzip 原样字节 + 内容 sha256，路径
``raw/{provider}/{dataset}/{key}{ext}.gz``；checkpoint 行记 sha/path/bytes，
(provider, dataset, key) 唯一——断点续传与零重抓都查这一张表。发布次序
台账写事务先于正式替换、commit 在替换后（同 key 跨进程按数据集目录
flock 互斥、同序完成，boundary-hardening 票 03 + report-audit-20261104
票 11）：锁竞争在改正式文件之前失败；中断落在线程窗口时重跑会重抓该条
并幂等覆盖，同内容重写无害。

bronze 落盘约定（切片 12）：每数据集一文件
``bronze/{provider}/{dataset}.ndjson.gz``，NDJSON(gzip) append-only，行 =
信封（provider/dataset/sid/fetched_at/parser_version/raw_sha）+ payload；
解析失败不写行（raw 已 100% 留档，缺口由采集统计量化）。

夜班台账（切片 13）：srct_day_status（日级 done/not_found——done 只由夜班
干净跑完一日报，日页 raw 在而状态缺 = 中断日，次夜仍 pending 续传）+
srct_night_summaries（每夜请求/新增/吸收/失败摘要，晨检一眼健康度）；
季深度判定（票 18）：srct_season_depth（season PK，老季浅深/全深跨夜
持久，夜班直读不重探）。
"""

from __future__ import annotations

import contextlib
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import uuid
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal, NamedTuple, cast

import psutil

from goalx_backend.db import (
    open_checkpoint_sqlite,
    readonly_sqlite_uri,
    resolve_checkpoint_db_path,
    table_exists,
    utc_now_iso,
)


@dataclass(frozen=True, slots=True)
class ShiftScopeSupply:
    """当期班 srct_shift_matches 的 in_scope 供给水位只读快照。"""

    total_rows: int
    in_scope_new: int
    out_scope_new: int
    latest_in_scope_at: str | None
    latest_beat_at: str | None


def srct_shift_watermark(corpus_root: Path) -> str:
    """Read-only watermark over shift match & raw artifact tables."""
    ckpt_path = resolve_checkpoint_db_path(corpus_root)
    if not ckpt_path.exists():
        return "missing"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            f"{ckpt_path.resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=5.0,
        )
        parts: list[str] = []
        if table_exists(conn, "srct_shift_matches"):
            r = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(last_beat_at), ''), "
                "COALESCE(MAX(first_seen_at), ''), COALESCE(SUM(beats), 0) "
                "FROM srct_shift_matches"
            ).fetchone()
            parts.append(f"ss:{r[0]}:{r[1]}:{r[2]}:{r[3]}")
        if table_exists(conn, "jc_shift_matches"):
            r = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(last_seen_at), ''), "
                "COALESCE(MAX(first_seen_at), ''), COALESCE(SUM(beats), 0), "
                "COALESCE(SUM(finalized), 0) FROM jc_shift_matches"
            ).fetchone()
            parts.append(f"js:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}")
        if table_exists(conn, "raw_artifacts"):
            r = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(fetched_at), '') FROM raw_artifacts"
            ).fetchone()
            cnt = int(r[0]) if r is not None else 0
            max_fetched = str(r[1]) if r is not None else ""
            parts.append(f"ra:{cnt}:{max_fetched}")
        return "|".join(parts)
    except sqlite3.Error:
        return "unavailable"
    finally:
        if conn is not None:
            conn.close()


# checkpoint 表：本模块自持（语料树独立 SQLite，不进运行面 migrations）
_RAW_ARTIFACTS_SQL = """
CREATE TABLE IF NOT EXISTS raw_artifacts (
    provider TEXT NOT NULL,
    dataset TEXT NOT NULL,
    key TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    path TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (provider, dataset, key)
)
"""
# 切片 13 夜班台账：日级状态（done=该日 collect 干净跑完；not_found=日页
# 伪 200 留痕防夜夜重试）与每夜摘要（窗口外非跑不落行）
_SRCT_DAY_STATUS_SQL = """
CREATE TABLE IF NOT EXISTS srct_day_status (
    date TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    recorded_at TEXT NOT NULL
)
"""
_SRCT_NIGHT_SUMMARIES_SQL = """
CREATE TABLE IF NOT EXISTS srct_night_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    night_date TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    stop_reason TEXT NOT NULL,
    dates_attempted INTEGER NOT NULL,
    dates_done INTEGER NOT NULL,
    dates_not_found INTEGER NOT NULL,
    pending_before INTEGER NOT NULL,
    pending_after INTEGER NOT NULL,
    requests INTEGER NOT NULL,
    raw_new INTEGER NOT NULL,
    parsed_ok INTEGER NOT NULL,
    bronze_repaired INTEGER NOT NULL,
    xg_matches INTEGER NOT NULL,
    parse_failed_count INTEGER NOT NULL,
    failed_count INTEGER NOT NULL,
    failed_json TEXT NOT NULL,
    budget_cap INTEGER NOT NULL
)
"""
# 票 18 老季深度判定：跨夜持久不重探；shallow→full 升深=合法状态迁移
_SRCT_SEASON_DEPTH_SQL = """
CREATE TABLE IF NOT EXISTS srct_season_depth (
    season TEXT PRIMARY KEY,
    depth TEXT NOT NULL,
    probed_at TEXT NOT NULL
)
"""
# 票 18 月度探针账（2026-10-02 用户裁决加密采样）：老季每月首个有场次日
# 全深探一日；空场月不记账（零证据≠无数据）。判定=任一月有证据即 full，
# 全部 12 月干净零证据才 shallow
_SRCT_SEASON_PROBE_MONTHS_SQL = """
CREATE TABLE IF NOT EXISTS srct_season_probe_months (
    season TEXT NOT NULL,
    month TEXT NOT NULL,
    PRIMARY KEY (season, month)
)
"""
# 票 71 JC 当期拍：matchId 建档（kickoff 取自 calculator 发现响应；收口
# 判据=开球已过而裸键 raw 缺——fixedBonus 存档永在，赛后任意时点可收）。
# 批 2 结算补拍列：settled=末版响应已见开奖组合（终态到齐停补拍）；
# settle_tries=补拍累计次数（有界重试，改期/长尾不无限烧请求）
_JC_SHIFT_MATCHES_SQL = """
CREATE TABLE IF NOT EXISTS jc_shift_matches (
    match_id TEXT PRIMARY KEY,
    league TEXT NOT NULL DEFAULT '',
    home TEXT NOT NULL DEFAULT '',
    away TEXT NOT NULL DEFAULT '',
    kickoff_utc TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT,
    beats INTEGER NOT NULL DEFAULT 0,
    finalized INTEGER NOT NULL DEFAULT 0,
    code TEXT,
    settled INTEGER NOT NULL DEFAULT 0,
    settle_tries INTEGER NOT NULL DEFAULT 0
)
"""
# 票 67 JC 回填日账（done 日不重枚举——十年一轮后真零请求心跳的前提）
_JC_BACKFILL_DAYS_SQL = """
CREATE TABLE IF NOT EXISTS jc_backfill_days (
    day TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    recorded_at TEXT NOT NULL
)
"""
# 留案票 01③ 深端点补欠完成账：day+端点集指纹——done 日全深端点已齐则记账，
# 夜班候选扫描不再对 3,960 done 日 × 5 端点做 has() 点查；端点集扩容
# （注册表加新深端点）指纹失配自动重开补采（真缺口不丢）
_SRCT_DEEP_BACKFILL_DAYS_SQL = """
CREATE TABLE IF NOT EXISTS srct_deep_backfill_days (
    day TEXT PRIMARY KEY,
    endpoints TEXT NOT NULL,
    recorded_at TEXT NOT NULL
)
"""
# 票 65 当期班：sid 建档（联赛/开球/scope 资格——开售拍顺带取自 1x2d meta）；
# 拍去重不在此表（raw checkpoint 键 @open/@daily-*/@close 即台账，has() 即判）
_SRCT_SHIFT_MATCHES_SQL = """
CREATE TABLE IF NOT EXISTS srct_shift_matches (
    sid TEXT PRIMARY KEY,
    league TEXT NOT NULL DEFAULT '',
    home TEXT NOT NULL DEFAULT '',
    away TEXT NOT NULL DEFAULT '',
    kickoff_utc TEXT,
    in_scope INTEGER NOT NULL DEFAULT 0,
    capture_reason TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    beats INTEGER NOT NULL DEFAULT 0,
    last_beat_at TEXT
)
"""
# 票 79 卫报语料：游标断点（单行状态机：backfill 深翻页锚定 to-date
# 防新文插入漂移；daily 日增量）+ 免费层 500/日请求账本（404 也记 1）
_GUARDIAN_SYNC_STATE_SQL = """
CREATE TABLE IF NOT EXISTS guardian_sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    phase TEXT NOT NULL DEFAULT 'backfill',
    from_date TEXT NOT NULL DEFAULT '1999-01-01',
    to_date TEXT NOT NULL DEFAULT '',
    page INTEGER NOT NULL DEFAULT 1,
    last_completed_date TEXT,
    total_articles INTEGER NOT NULL DEFAULT 0,
    boundary TEXT,
    updated_at TEXT NOT NULL
)
"""
# 2026-09-27 追加列（跨进程断点续跑需要持久化末篇发布日；存量表 ALTER 补列）
_GUARDIAN_BOUNDARY_ALTER_SQL = (
    "ALTER TABLE guardian_sync_state ADD COLUMN boundary TEXT"
)
# 2026-11-01 追加列（票 05 发现面补缺）：JC 当期拍行带竞彩编号——bfdata
# 编号直连的本地侧键（编号是 JC 侧身份，matchId 是 calculator 内部 id）
_JC_CODE_ALTER_SQL = "ALTER TABLE jc_shift_matches ADD COLUMN code TEXT"
# srct-identity-repair 批 2 追加列：结算补拍状态（老 checkpoint 库升级）
_JC_SETTLED_ALTER_SQL = (
    "ALTER TABLE jc_shift_matches ADD COLUMN settled INTEGER NOT NULL DEFAULT 0"
)
_JC_SETTLE_TRIES_ALTER_SQL = (
    "ALTER TABLE jc_shift_matches ADD COLUMN settle_tries INTEGER NOT NULL DEFAULT 0"
)


def _ensure_boundary_column(conn: sqlite3.Connection) -> None:
    """幂等补齐 boundary 列（PRAGMA 探测，老 checkpoint 库升级）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(guardian_sync_state)")}
    if "boundary" not in cols:
        conn.execute(_GUARDIAN_BOUNDARY_ALTER_SQL)


_SHIFT_CAPTURE_REASON_ALTER_SQL = (
    "ALTER TABLE srct_shift_matches ADD COLUMN capture_reason TEXT NOT NULL DEFAULT ''"
)


def _ensure_shift_capture_reason_column(conn: sqlite3.Connection) -> None:
    """幂等补齐 srct_shift_matches.capture_reason 列（Ticket 13；老库升级）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(srct_shift_matches)")}
    if "capture_reason" not in cols:
        conn.execute(_SHIFT_CAPTURE_REASON_ALTER_SQL)


def _ensure_jc_code_column(conn: sqlite3.Connection) -> None:
    """幂等补齐 jc_shift_matches.code 列（票 05；老 checkpoint 库升级）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(jc_shift_matches)")}
    if "code" not in cols:
        conn.execute(_JC_CODE_ALTER_SQL)


def _ensure_jc_settle_columns(conn: sqlite3.Connection) -> None:
    """幂等补齐 jc_shift_matches 结算补拍列（批 2；老 checkpoint 库升级）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(jc_shift_matches)")}
    if "settled" not in cols:
        conn.execute(_JC_SETTLED_ALTER_SQL)
    if "settle_tries" not in cols:
        conn.execute(_JC_SETTLE_TRIES_ALTER_SQL)


def _ensure_remat_token_column(conn: sqlite3.Connection) -> None:
    """
    幂等补齐 srct_remat_lock.run_token 列（票 02；老 checkpoint 库升级）。

    锁行带 run_token：release 只删自己那轮——过期夺取后迟到的旧持有者
    误删不了新持有者的锁（P1-2 第二半）。DDL 字面量非密钥。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(srct_remat_lock)")}
    if "run_token" not in cols:
        conn.execute("ALTER TABLE srct_remat_lock ADD COLUMN run_token TEXT")


_GUARDIAN_REQUEST_DAYS_SQL = """
CREATE TABLE IF NOT EXISTS guardian_request_days (
    day TEXT PRIMARY KEY,
    requests INTEGER NOT NULL DEFAULT 0
)
"""
# 票 17 新闻 PIT 前向夜拍：单行游标（窗起+页码断点、保守完整日标记）+
# 逐拍摘要行（晨检/双轨报告数源；同夜重试按 beat_date 累加）
_NEWS_PIT_STATE_SQL = """
CREATE TABLE IF NOT EXISTS news_pit_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    window_from TEXT NOT NULL DEFAULT '',
    page INTEGER NOT NULL DEFAULT 1,
    last_full_day TEXT,
    total_articles INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
"""
_NEWS_PIT_BEATS_SQL = """
CREATE TABLE IF NOT EXISTS news_pit_beats (
    beat_date TEXT PRIMARY KEY,
    observed_at TEXT NOT NULL,
    window_from TEXT NOT NULL,
    window_to TEXT NOT NULL,
    pages INTEGER NOT NULL,
    requests INTEGER NOT NULL,
    articles INTEGER NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""
# 票 11 增量物化状态（单行状态机）：高水位=上次成功 remat 快照时的
# raw_artifacts 最大 rowid（行级提交序，判据 rowid > 水位即"上次未见"——
# fetched_at 秒级定宽会有同秒竞态：快照末秒内后提交的行会被时间戳判据
# 永久漏掉；INSERT OR IGNORE 不改行、后写行 rowid 单调，提交序判据无此
# 窗口）。watermark 列只作人读审计面（对应快照时点 max fetched_at）。
# bronze_sid_counts=各数据集 (版本, sid 行数) 快照——计数与水位加账不平
# 即"无 raw 佐证的 bronze 变动"（中断回补/外部重建脚本），增量不可解，
# 落全量兜底
_SRCT_REMAT_STATE_SQL = """
CREATE TABLE IF NOT EXISTS srct_remat_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    watermark TEXT NOT NULL,
    last_rowid INTEGER NOT NULL,
    bronze_sid_counts TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    pending_repairs TEXT NOT NULL DEFAULT '[]',
    repair_seq INTEGER NOT NULL DEFAULT 0
)
"""
# remat 互斥锁（odds-read-switch 票 03 correctness F1）：单行持锁——拍后
# 增量钩子与 08:10 全量并发时，护栏全量 ~3h 内每 30min 拍都会再起全量
# （水位只随整轮成功推进），N×并发全量互删分区；started_at 超窗视为
# 持锁进程已死（全量实测 ~3h，天花板 6h）。run_token（票 02）=本轮
# 身份，release 匹配才删——过期夺取后迟到的旧持有者删不掉新锁
_SRCT_REMAT_LOCK_SQL = """
CREATE TABLE IF NOT EXISTS srct_remat_lock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    holder_pid INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    run_token TEXT
)
"""
# 锁接管审计（票 11，append-only）：锁行本体被覆写，接管凭据（谁/何时/
# 旧值/原因）必须另有账面——无痕抢占不可审计
_SRCT_REMAT_LOCK_TAKEOVERS_SQL = """
CREATE TABLE IF NOT EXISTS srct_remat_lock_takeovers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    taken_at TEXT NOT NULL,
    new_holder_pid INTEGER NOT NULL,
    new_holder_run_token TEXT,
    old_holder_pid INTEGER,
    old_started_at TEXT,
    old_run_token TEXT,
    reason TEXT NOT NULL
)
"""


def _ensure_takeovers_token_column(conn: sqlite3.Connection) -> None:
    """幂等补齐 takeovers.new_holder_run_token 列（首版表已在库时升级）。"""
    cols = {
        row[1] for row in conn.execute("PRAGMA table_info(srct_remat_lock_takeovers)")
    }
    if "new_holder_run_token" not in cols:
        conn.execute(
            "ALTER TABLE srct_remat_lock_takeovers ADD COLUMN new_holder_run_token TEXT"
        )


def _ensure_remat_state_repair_columns(conn: sqlite3.Connection) -> None:
    """幂等补齐 srct_remat_state 的 pending_repairs / repair_seq 列（老库升级）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(srct_remat_state)")}
    if "pending_repairs" not in cols:
        conn.execute(
            "ALTER TABLE srct_remat_state "
            "ADD COLUMN pending_repairs TEXT NOT NULL DEFAULT '[]'"
        )
    if "repair_seq" not in cols:
        conn.execute(
            "ALTER TABLE srct_remat_state "
            "ADD COLUMN repair_seq INTEGER NOT NULL DEFAULT 0"
        )


def _parse_pending_repairs(raw: object) -> list[dict[str, object]]:
    """边界单次解析 srct_remat_state.pending_repairs JSON 列表。"""
    if raw is None or raw == "":
        return []
    parsed = json.loads(str(raw))
    if not isinstance(parsed, list):
        msg = "srct_remat_state.pending_repairs must decode to a JSON list"
        raise ValueError(msg)
    out: list[dict[str, object]] = []
    for item in parsed:
        if not isinstance(item, Mapping):
            continue
        seq_raw = item.get("seq")
        provider = item.get("provider")
        dataset = item.get("dataset")
        key = item.get("key")
        if (
            isinstance(seq_raw, int)
            and not isinstance(seq_raw, bool)
            and isinstance(provider, str)
            and isinstance(dataset, str)
            and isinstance(key, str)
        ):
            out.append(
                {
                    "seq": seq_raw,
                    "provider": provider,
                    "dataset": dataset,
                    "key": key,
                }
            )
    return out


# U11 票 13 lottery.gov.cn 公告列表页周拍（薄面）：逐拍摘要（news_pit_beats
# 同形，缺周可见面；同日重试按 beat_date 累加计数、最新状态覆盖）+
# 已知条目账（新条目 diff 的单一真相源；entry_key=公告详情 URL path）
_LOTTERY_GOV_BEATS_SQL = """
CREATE TABLE IF NOT EXISTS lottery_gov_beats (
    beat_date TEXT PRIMARY KEY,
    observed_at TEXT NOT NULL,
    requests INTEGER NOT NULL,
    status TEXT NOT NULL,
    new_entries INTEGER NOT NULL,
    total_entries INTEGER NOT NULL,
    updated_at TEXT NOT NULL
)
"""
_LOTTERY_GOV_ENTRIES_SQL = """
CREATE TABLE IF NOT EXISTS lottery_gov_entries (
    entry_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    publish_date TEXT,
    first_seen_at TEXT NOT NULL
)
"""
# live 锚定 sid 的末次发射分区（票 03 correctness F2）：当期班行跨拍改档
# （league/kickoff 漂移）时旧分区无从从现行数据推导——sidecar 记末次
# 发射分区，增量触及集并入迁出，防跨分区残留分叉
_SRCT_LIVE_SID_PARTITIONS_SQL = """
CREATE TABLE IF NOT EXISTS srct_live_sid_partitions (
    sid TEXT PRIMARY KEY,
    season TEXT NOT NULL,
    competition TEXT NOT NULL,
    emitted_at TEXT NOT NULL
)
"""
# Bronze sid 索引：解析层防重（_bronze_sids 原全量解压 bronze GB 级 ~10 分钟/
# 每日一次）的 O(1) 载体——append_bronze 同步 upsert；anchor=文件 size:mtime，
# 外部改动（文件被删/旧代码进程直写）触发整体重扫，保住"文件即真相"自愈
_BRONZE_SIDS_SQL = """
CREATE TABLE IF NOT EXISTS bronze_sids (
    provider TEXT NOT NULL,
    dataset TEXT NOT NULL,
    sid TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    PRIMARY KEY (provider, dataset, sid)
)
"""
_BRONZE_SID_BACKFILL_SQL = """
CREATE TABLE IF NOT EXISTS bronze_sid_backfill (
    provider TEXT NOT NULL,
    dataset TEXT NOT NULL,
    sids INTEGER NOT NULL,
    anchor TEXT NOT NULL,
    backfilled_at TEXT NOT NULL,
    PRIMARY KEY (provider, dataset)
)
"""
# 损坏压缩件隔离审计账（W0-2 规则 R1）：损坏原件字节原样移入 quarantine/，
# 本表记录原始/隔离路径、完好前缀行数、本地 raw 重放补差行数与原因
_CORRUPT_ARCHIVE_QUARANTINE_SQL = """
CREATE TABLE IF NOT EXISTS corrupt_archive_quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    layer TEXT NOT NULL CHECK (layer IN ('bronze', 'raw')),
    provider TEXT NOT NULL,
    dataset TEXT NOT NULL,
    artifact_key TEXT NOT NULL,
    original_path TEXT NOT NULL,
    quarantine_path TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    intact_rows INTEGER NOT NULL DEFAULT 0,
    replayed_rows INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    quarantined_at TEXT NOT NULL
)
"""
# 调度器作业运行水位（D-5 内嵌 APScheduler 3.11 启动/休眠唤醒幂等补跑）
_DATASET_WATERMARKS_SQL = """
CREATE TABLE IF NOT EXISTS dataset_watermarks (
    job_key TEXT PRIMARY KEY,
    last_started_at TEXT,
    last_succeeded_at TEXT,
    last_status TEXT NOT NULL DEFAULT 'never',
    last_error TEXT,
    missed_runs INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
"""
# checkpoint 建表单处登记（票 02 前 ensure_tree 与 _checkpoint 双抄两处；
# 现两路共用本序列；新表 = 加一条 DDL 常量 + 入本元组）
_CHECKPOINT_TABLE_SQL = (
    _RAW_ARTIFACTS_SQL,
    _SRCT_DAY_STATUS_SQL,
    _SRCT_NIGHT_SUMMARIES_SQL,
    _SRCT_SEASON_DEPTH_SQL,
    _SRCT_SEASON_PROBE_MONTHS_SQL,
    _SRCT_SHIFT_MATCHES_SQL,
    _JC_SHIFT_MATCHES_SQL,
    _JC_BACKFILL_DAYS_SQL,
    _SRCT_DEEP_BACKFILL_DAYS_SQL,
    _GUARDIAN_SYNC_STATE_SQL,
    _GUARDIAN_REQUEST_DAYS_SQL,
    _NEWS_PIT_STATE_SQL,
    _NEWS_PIT_BEATS_SQL,
    _BRONZE_SIDS_SQL,
    _BRONZE_SID_BACKFILL_SQL,
    _SRCT_REMAT_STATE_SQL,
    _SRCT_REMAT_LOCK_SQL,
    _SRCT_REMAT_LOCK_TAKEOVERS_SQL,
    _SRCT_LIVE_SID_PARTITIONS_SQL,
    _LOTTERY_GOV_BEATS_SQL,
    _LOTTERY_GOV_ENTRIES_SQL,
    _CORRUPT_ARCHIVE_QUARANTINE_SQL,
    _DATASET_WATERMARKS_SQL,
)
_TABLE_NAME_RE = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+)")


def checkpoint_table_names() -> tuple[str, ...]:
    """已登记 checkpoint 表名（数据集注册表规格核对面；顺序=建表顺序）。"""
    names: list[str] = []
    for ddl in _CHECKPOINT_TABLE_SQL:
        match = _TABLE_NAME_RE.match(ddl.strip())
        if match is None:  # 建表格式漂移会让核对面无声缩水——失败即炸
            msg = f"checkpoint DDL 缺表名（格式漂移？）：{ddl.strip()[:60]}"
            raise AssertionError(msg)
        names.append(match.group(1))
    return tuple(names)


def _create_checkpoint_tables(conn: sqlite3.Connection) -> None:
    """建全部 checkpoint 表 + 老库 boundary 补列（幂等）。"""
    for ddl in _CHECKPOINT_TABLE_SQL:
        conn.execute(ddl)
    _ensure_boundary_column(conn)
    _ensure_shift_capture_reason_column(conn)
    _ensure_jc_code_column(conn)
    _ensure_jc_settle_columns(conn)
    _ensure_remat_token_column(conn)
    _ensure_takeovers_token_column(conn)
    _ensure_remat_state_repair_columns(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_raw_artifacts_fetched_at "
        "ON raw_artifacts(fetched_at)"
    )
    conn.commit()


# 持锁者身份判据（票 11，correctness F1 定案）：写锁行的进程在写的时刻
# 必已在运行——create_time 早于行内 started_at 即"它就是持锁者"（pid 在
# 活进程间唯一，无需路径启发式）；晚于则持锁者已死、pid 被新进程复用。
# +1s 容差盖 started_at 的 timespec="seconds" 截断；同秒复用落在 alive
# 侧=退回时龄判据（错等可接受，误抢活锁不可接受）。
def _lock_holder_state(
    holder_pid: int, started_at: datetime
) -> Literal["dead_pid", "foreign_pid", "alive"]:
    """
    持锁 pid 三态（票 11）：``dead_pid`` / ``foreign_pid`` / ``alive``。

    死 pid=NoSuchProcess/Zombie（已终未收尸，不可能还在建 silver）；
    foreign=pid 存在但创建晚于锁行（复用证据）；两者都=持锁者必死，可
    提前接管。探不到（权限等 psutil.Error）按活：误抢活锁不可接受，
    宁可退回时龄判据（fail-safe 方向=旧行为）。
    """
    try:
        proc = psutil.Process(holder_pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return "dead_pid"
        created = proc.create_time()
    except psutil.NoSuchProcess:
        return "dead_pid"
    except psutil.Error:
        return "alive"
    return "alive" if created < started_at.timestamp() + 1.0 else "foreign_pid"


_NIGHT_SUMMARY_COLUMNS = (
    "night_date",
    "started_at",
    "ended_at",
    "stop_reason",
    "dates_attempted",
    "dates_done",
    "dates_not_found",
    "pending_before",
    "pending_after",
    "requests",
    "raw_new",
    "parsed_ok",
    "bronze_repaired",
    "xg_matches",
    "parse_failed_count",
    "failed_count",
    "failed_json",
    "budget_cap",
)
# Gold 特征面数据集身份（backtest-decade B 相）：落本模块供 corpus_duckdb
# 视图注册与 data/gold.py 构建器共用——gold.py 引 corpus_gate（配对器），
# corpus_gate 引 corpus_duckdb，常量放 gold.py 会成环（2026-10-08）
GOLD_PROVIDER = "goalx"
GOLD_DATASET = "match_features"
# hhad-impl I-03：JC hhad 收盘 gold 接线面（spec §3 P0 #2）——数据集身份
# 唯一落点在此（match_features 同则，防环见上注）
GOLD_JC_HHAD_DATASET = "jc_hhad_close"

_TREE_SUBDIRS = ("raw", "bronze", "silver", "gold", "duckdb", "quarantine")


@dataclass(frozen=True)
class BronzeHealReport:
    """Bronze 损坏隔离与本地 raw 零网络补差结果（W0-2 规则 R1）。"""

    provider: str
    dataset: str
    healed: bool
    quarantine_path: str | None = None
    intact_rows: int = 0
    replayed_rows: int = 0
    corrupt_raw_skipped: int = 0
    raw_mtime_fallbacks: int = 0
    error: str | None = None


@dataclass(frozen=True)
class RawRef:
    """一条 raw 工件的定位（sha 对 gunzip 后的原始响应字节）。"""

    sha256: str
    path: Path
    byte_size: int


class RawArtifact(NamedTuple):
    """水位后 raw 工件行（票 11 增量判据的消费面形状；键可带拍键后缀）。"""

    key: str
    sha256: str
    fetched_at: str


def _shift_rows(conn: sqlite3.Connection) -> dict[str, dict[str, object]]:
    """``srct_shift_matches`` 全表 → sid 映射（常规读口与只读点查同一份行形状）。"""
    rows = conn.execute("SELECT * FROM srct_shift_matches")
    return {str(row["sid"]): dict(row) for row in rows}


class _PrefixReader:
    """
    只放行底层文件前若干字节的只读包装（gzip 解压器的输入端）。

    append-only 的 bronze 按读前量定的前缀封顶：解压到前缀末尾即见 EOF，
    读取途中追加的行进不来（实际读入清单见 data.read_manifest）。
    """

    __slots__ = ("_raw", "_remaining")

    def __init__(self, raw: IO[bytes], limit: int) -> None:
        self._raw = raw
        self._remaining = max(0, limit)

    def read(self, size: int | None = -1) -> bytes:
        """读至多 ``size`` 字节，且不超过前缀剩余；前缀读尽后恒回空。"""
        if self._remaining <= 0:
            return b""
        if size is None or size < 0:
            size = self._remaining
        chunk = self._raw.read(min(size, self._remaining))
        self._remaining -= len(chunk)
        return chunk


@dataclass(slots=True)
class _BronzePrefixIndex:
    """Bronze 完好前缀的轻量信封索引（避免整文件驻留内存）。"""

    intact_rows: int = 0
    exact: set[tuple[str, str, str, str]] = field(default_factory=set)
    max_ts_by_sid_ver: dict[tuple[str, str], float] = field(default_factory=dict)
    error: str | None = None
    expected_ver: str | None = None

    def record_envelope(self, env: Mapping[str, object]) -> None:
        self.intact_rows += 1
        sid = env.get("sid")
        if sid is None:
            return
        sid_s = str(sid)
        ver = str(env.get("parser_version") or "")
        sha = str(env.get("raw_sha") or "")
        fetched_at = str(env.get("fetched_at") or "")
        self.exact.add((sid_s, ver, sha, fetched_at))
        parsed_ts = _parse_utc_ts(fetched_at) if fetched_at else 0.0
        prev = self.max_ts_by_sid_ver.get((sid_s, ver))
        if prev is None or parsed_ts > prev:
            self.max_ts_by_sid_ver[(sid_s, ver)] = parsed_ts

    def can_skip_pre_read(
        self,
        base_sid: str,
        key: str,
        ts: str,
        parsed_ts: float,
        ledger_sha: str | None,
    ) -> bool:
        if self.expected_ver is None:
            return False
        if ledger_sha and (base_sid, self.expected_ver, ledger_sha, ts) in self.exact:
            return True
        max_intact = self.max_ts_by_sid_ver.get((base_sid, self.expected_ver))
        return max_intact is not None and (
            parsed_ts < max_intact or (parsed_ts == max_intact and "@" in key)
        )

    def should_skip_rebuilt(
        self,
        base_sid: str,
        key: str,
        ver: str,
        body_sha: str,
        ts: str,
        parsed_ts: float,
    ) -> bool:
        if (base_sid, ver, body_sha, ts) in self.exact:
            return True
        max_intact = self.max_ts_by_sid_ver.get((base_sid, ver))
        return max_intact is not None and (
            parsed_ts < max_intact or (parsed_ts == max_intact and "@" in key)
        )


def _parse_utc_ts(value: str) -> float:
    """ISO 时间串 → UTC epoch 秒（naive 按 UTC 解释；异常回退 0.0）。"""
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


class CorpusStore:
    """语料树句柄：目录树 + raw 落盘 + checkpoint。"""

    def __init__(self, root: Path, *, checkpoint_path: Path | None = None) -> None:
        self.root = Path(root)
        self._explicit_checkpoint_path = (
            Path(checkpoint_path) if checkpoint_path is not None else None
        )
        self._conn: sqlite3.Connection | None = None
        self._bronze_sid_cache: dict[tuple[str, str, str], set[str]] = {}
        # 缓存就位时的文件身份锚（size:mtime）——命中时复核，外部替换
        # bronze 文件即弃缓存重扫（跨进程重建不再被本进程旧 sid 集掩盖）
        self._bronze_sid_anchor_cache: dict[tuple[str, str], str] = {}

    @property
    def checkpoint_path(self) -> Path:
        """Checkpoint SQLite 路径（v2 路由 catalog.sqlite，否则 checkpoint.db）。"""
        if self._explicit_checkpoint_path is not None:
            return self._explicit_checkpoint_path
        return resolve_checkpoint_db_path(self.root)

    def ensure_tree(self) -> None:
        """建目录树与 checkpoint 表（幂等）。"""
        for sub in _TREE_SUBDIRS:
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self._checkpoint()

    def _checkpoint(self) -> sqlite3.Connection:
        # WAL + busy_timeout：支持 srct-night 与 24/7 srct-shift 并发短事务不撞锁
        if self._conn is None:
            self.root.mkdir(parents=True, exist_ok=True)
            conn, is_v2_catalog = open_checkpoint_sqlite(self.checkpoint_path)
            if not is_v2_catalog:
                _create_checkpoint_tables(conn)
            self._conn = conn
        return self._conn

    def has(self, provider: str, dataset: str, key: str) -> bool:
        """该 (provider, dataset, key) 是否已抓完（断点续传查询）。"""
        row = (
            self._checkpoint()
            .execute(
                "SELECT 1 FROM raw_artifacts WHERE provider=? AND dataset=? AND key=?",
                (provider, dataset, key),
            )
            .fetchone()
        )
        return row is not None

    def raw_dir(self, provider: str, dataset: str) -> Path:
        """Raw 数据集目录（布局唯一落点；raw_path 与计数走此）。"""
        return self.root / "raw" / provider / dataset

    def raw_keys(self, provider: str, dataset: str) -> list[str]:
        """该数据集全部 raw 工件键（升序；批 1 全赛事目录枚举用）。"""
        rows = (
            self._checkpoint()
            .execute(
                """
            SELECT key FROM raw_artifacts
            WHERE provider=? AND dataset=? ORDER BY key
            """,
                (provider, dataset),
            )
            .fetchall()
        )
        return [str(row["key"]) for row in rows]

    def raw_dataset_rowids(
        self, provider: str, dataset: str
    ) -> list[tuple[int, str, str]]:
        """Return ``(rowid, key, sha256)`` ordered by ``rowid ASC`` for watermarks."""
        rows = (
            self._checkpoint()
            .execute(
                """
                SELECT rowid, key, sha256 FROM raw_artifacts
                WHERE provider=? AND dataset=?
                ORDER BY rowid ASC
                """,
                (provider, dataset),
            )
            .fetchall()
        )
        return [
            (int(row["rowid"]), str(row["key"]), str(row["sha256"] or ""))
            for row in rows
        ]

    def raw_path(self, provider: str, dataset: str, key: str, *, ext: str = "") -> Path:
        """Raw 工件约定路径（不保证已存在）。"""
        return self.raw_dir(provider, dataset) / f"{key}{ext}.gz"

    @staticmethod
    def silver_dir(root: Path, provider: str, dataset: str) -> Path:
        """Silver 数据集根纯路径计算（只读消费无需打开 checkpoint.db）。"""
        return Path(root) / "silver" / provider / dataset

    @staticmethod
    def gold_dir(root: Path, provider: str, dataset: str) -> Path:
        """Gold 数据集根纯路径计算（只读消费无需打开 checkpoint.db）。"""
        return Path(root) / "gold" / provider / dataset

    def silver_path(self, provider: str, dataset: str) -> Path:
        """Silver 数据集根（布局唯一落点：{provider}/{dataset} 分区树）。"""
        return self.silver_dir(self.root, provider, dataset)

    def gold_path(self, provider: str, dataset: str) -> Path:
        """Gold 数据集根（布局唯一落点；B 相特征面，schema 归 data/gold.py）。"""
        return self.gold_dir(self.root, provider, dataset)

    def dataset_inventory(self) -> dict[str, Any]:
        """
        语料树弱指纹（票 06：运行指纹）——计数+字节数，不做全内容哈希。

        raw 走 checkpoint 聚合（provider×dataset 行数/字节/最新抓取戳，
        十万级 raw 文件不重walk）；bronze/silver/gold 走树 walk 计数；
        duckdb 只记在场（派生视图文件——CREATE OR REPLACE VIEW 重写即
        变字节，内容哈希=重建噪声非输入信号，正确性审查 F1；其身份由
        源树清单+git 承担）。mtime 不入指纹（拷贝触碰即变，非内容信号）。

        确定性纪律（fail-closed）：checkpoint 聚合不吞 OperationalError
        ——锁竞争静默降级成 raw:None 会让同一棵树两次指纹不同还无从分辨
        （正确性审查 F3），宁可让调用方重试。树 walk 对瞬时文件
        （.part/.tmp 落盘中间态、并发删除竞态）逐文件容错跳过（F5）。
        """
        inventory: dict[str, Any] = {}
        rows = (
            self._checkpoint()
            .execute(
                """
                SELECT provider, dataset, COUNT(*) AS n,
                       COALESCE(SUM(byte_size), 0) AS bytes,
                       MAX(fetched_at) AS latest
                FROM raw_artifacts GROUP BY provider, dataset
                """
            )
            .fetchall()
        )
        inventory["raw"] = {
            f"{r['provider']}/{r['dataset']}": {
                "files": int(r["n"]),
                "bytes": int(r["bytes"]),
                "latest_fetched_at": r["latest"],
            }
            for r in rows
        }
        for sub in ("bronze", "silver", "gold"):
            files = 0
            total = 0
            for path in (self.root / sub).rglob("*"):
                if path.name.endswith((".part", ".tmp")):
                    continue  # 落盘中间态，非稳定输入
                try:
                    if path.is_file():
                        files += 1
                        total += path.stat().st_size
                except OSError:
                    continue  # 并发删除竞态：宁可少计一个文件不炸整份报告
            inventory[sub] = {"files": files, "bytes": total}
        duck = self.root / "duckdb" / "corpus.duckdb"
        inventory["duckdb"] = {"present": duck.exists()}
        return inventory

    def ingest_raw(
        self, provider: str, dataset: str, key: str, body: bytes, *, ext: str = ""
    ) -> RawRef:
        """
        gzip+sha256 落盘并记 checkpoint（幂等：重写同内容无害）。

        台账行随覆写更新（correctness F1，2026-11-02）：@gap-* 类每日槽
        键会以不同体重写——ledger 的 sha/fetched_at 必须跟盘上最新体，
        否则 verify_raw 误报腐化、取证时间错档。首写键（内容恒定）行为
        与 INSERT OR IGNORE 时代逐位一致。

        发布互斥（boundary-hardening 票 03，P1-3）：写 tmp→台账写事务→
        replace→记账 commit 同序完成后才返回——旧实现文件序与台账序可交叉
        （A 落盘→B 落盘+B 记账→A 记账=盘上 B 体、台账 A sha）。粒度=数据集
        目录 flock（同 key 必同目录；临界段毫秒级，对采集限速零感知，也免
        按 key 锁文件让 raw 树 inode 翻倍）。tmp 名带随机后缀：同名 .part
        双班竞态根除（票 03），失败自清，SIGKILL 残留由树 walk 的
        .part 跳过容忍。

        台账先行（票 11③）：checkpoint 的 BEGIN IMMEDIATE 在正式替换
        **之前**取——常见锁竞争（checkpoint busy）在改正式文件之前失败，
        官方字节零触碰。残余窗口=replace 后未 commit 即崩溃（进程级，非
        锁竞争）：文件新/台账旧 sha，verify_raw 如实报腐化，同键重写一次
        即收敛（不回滚文件：重放落盘比恢复旧体可靠）。
        """
        sha = hashlib.sha256(body).hexdigest()
        path = self.raw_path(provider, dataset, key, ext=ext)
        path.parent.mkdir(parents=True, exist_ok=True)
        # flock 目录用 fd（数据集目录稳定存在，目标文件每次 replace 换
        # inode 不能锁本体）；kernel 在持锁进程死亡时自动释放，无过期治理。
        # 同进程勿嵌套/并发调同数据集 ingest_raw——flock 按 open file
        # description 计，同进程两个 fd 互斥会自死锁（correctness F3；
        # 现有调用方全是逐 key 串行循环）
        lock_fd = os.open(path.parent, os.O_RDONLY)
        own_txn = False  # 本路径是否已开台账写事务（rollback 只管自己的）
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.part")
            try:
                with (
                    tmp.open("wb") as raw_fh,
                    gzip.GzipFile(fileobj=raw_fh, mode="wb", mtime=0) as fh,
                ):
                    fh.write(body)
                # 台账写事务先于正式替换（票 11③）；已持事务=嵌套调用或
                # 前序失败残留半开事务——fail-fast 不静默兼容（本路径
                # commit/rollback 只管自己开的事务，不代管外层半写）
                conn = self._checkpoint()
                if conn.in_transaction:
                    raise RuntimeError(
                        "ingest_raw 拒绝在未提交 checkpoint 事务上继续"
                        + "（嵌套调用，或前序失败残留半开事务）"
                    )
                conn.execute("BEGIN IMMEDIATE")
                own_txn = True
                tmp.replace(path)
                conn.execute(
                    """
                    INSERT INTO raw_artifacts
                        (provider, dataset, key, sha256, path, byte_size, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(provider, dataset, key) DO UPDATE SET
                        sha256 = excluded.sha256,
                        path = excluded.path,
                        byte_size = excluded.byte_size,
                        fetched_at = excluded.fetched_at
                    """,
                    (provider, dataset, key, sha, str(path), len(body), utc_now_iso()),
                )
                conn.commit()
            except BaseException:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                if own_txn:
                    # 自己开的未提交台账事务让位；非本路径事务（fail-fast
                    # 前抛）不代管——外层半写归属其调用方
                    with contextlib.suppress(Exception):
                        self._checkpoint().rollback()
                raise
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        return RawRef(sha256=sha, path=path, byte_size=len(body))

    def read_raw(
        self, provider: str, dataset: str, key: str, *, ext: str = ""
    ) -> bytes:
        """读回 raw 原始字节（断点续传时本地重解析，零网络）。"""
        path = self.raw_path(provider, dataset, key, ext=ext)
        return gzip.decompress(path.read_bytes())

    def raw_sha(self, provider: str, dataset: str, key: str) -> str | None:
        """Checkpoint 中该工件的 sha256（无记录 None；信封回溯对账用）。"""
        row = (
            self._checkpoint()
            .execute(
                """
            SELECT sha256 FROM raw_artifacts
            WHERE provider=? AND dataset=? AND key=?
            """,
                (provider, dataset, key),
            )
            .fetchone()
        )
        return None if row is None else str(row["sha256"])

    def raw_fetched_at(self, provider: str, dataset: str, key: str) -> str | None:
        """Checkpoint 中该工件的原抓取时刻（无记录 None；补写 bronze 的时刻源）。"""
        row = (
            self._checkpoint()
            .execute(
                """
            SELECT fetched_at FROM raw_artifacts
            WHERE provider=? AND dataset=? AND key=?
            """,
                (provider, dataset, key),
            )
            .fetchone()
        )
        return None if row is None else str(row["fetched_at"])

    def raw_fetched_at_map(self, provider: str, dataset: str) -> dict[str, str]:
        """批量加载指定数据集 ``key -> fetched_at``（避免逐文件查库）。"""
        rows = (
            self._checkpoint()
            .execute(
                """
            SELECT key, fetched_at FROM raw_artifacts
            WHERE provider=? AND dataset=?
            """,
                (provider, dataset),
            )
            .fetchall()
        )
        return {str(r["key"]): str(r["fetched_at"]) for r in rows if r["fetched_at"]}

    def verify_raw(
        self, provider: str, dataset: str, key: str, *, ext: str = ""
    ) -> bool:
        """Gunzip 后 sha 与 checkpoint 对账（冒烟验收用）。"""
        row = (
            self._checkpoint()
            .execute(
                """
            SELECT sha256 FROM raw_artifacts
            WHERE provider=? AND dataset=? AND key=?
            """,
                (provider, dataset, key),
            )
            .fetchone()
        )
        if row is None:
            return False
        body = self.read_raw(provider, dataset, key, ext=ext)
        return hashlib.sha256(body).hexdigest() == row["sha256"]

    def bronze_path(self, provider: str, dataset: str) -> Path:
        """Bronze 工件约定路径（每数据集一文件，NDJSON(gzip) append-only）。"""
        return self.root / "bronze" / provider / f"{dataset}.ndjson.gz"

    def bronze_shard_path(self, provider: str, dataset: str, month: str) -> Path:
        """高频铜层月度分片路径（``{dataset}.{YYYY-MM}.ndjson.gz``）。"""
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            msg = f"Invalid bronze shard month (expected YYYY-MM): {month!r}"
            raise ValueError(msg)
        return self.root / "bronze" / provider / f"{dataset}.{month}.ndjson.gz"

    @staticmethod
    def _bronze_utc_month(fetched_at: object) -> str:
        """Resolve UTC ``YYYY-MM`` shard key from envelope ``fetched_at``."""
        if not isinstance(fetched_at, str) or not fetched_at.strip():
            msg = (
                "Bronze monthly shard requires non-empty ISO timestamp "
                f"'fetched_at', got {fetched_at!r}"
            )
            raise ValueError(msg)
        dt = datetime.fromisoformat(fetched_at)
        dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        return dt.strftime("%Y-%m")

    def _bronze_shard_paths(self, provider: str, dataset: str) -> list[Path]:
        """Return chronologically sorted monthly shard files for ``dataset``."""
        parent = self.root / "bronze" / provider
        if not parent.is_dir():
            return []
        pattern = re.compile(rf"^{re.escape(dataset)}\.(\d{{4}}-\d{{2}})\.ndjson\.gz$")
        matched: list[tuple[str, Path]] = []
        for entry in parent.iterdir():
            if not entry.is_file():
                continue
            found = pattern.fullmatch(entry.name)
            if found is not None:
                matched.append((found.group(1), entry))
        matched.sort(key=lambda item: item[0])
        return [path for _, path in matched]

    def _bronze_files(self, provider: str, dataset: str) -> list[Path]:
        """Return ``[legacy single file if present] + [sorted YYYY-MM shards]``."""
        legacy = self.bronze_path(provider, dataset)
        files = [legacy] if legacy.exists() else []
        files.extend(self._bronze_shard_paths(provider, dataset))
        return files

    @staticmethod
    def _serialize_gzip_member(rows: list[dict[str, object]]) -> bytes:
        payload_bytes = "".join(
            json.dumps(row, ensure_ascii=False) + "\n" for row in rows
        ).encode("utf-8")
        member_buf = io.BytesIO()
        with gzip.GzipFile(fileobj=member_buf, mode="wb", mtime=0) as fh:
            fh.write(payload_bytes)
        return member_buf.getvalue()

    @staticmethod
    def _append_gzip_member_file(path: Path, member: bytes) -> None:
        with path.open("ab") as raw_fh:
            fd = raw_fh.fileno()
            orig_size = os.fstat(fd).st_size
            try:
                raw_fh.write(member)
                raw_fh.flush()
                os.fsync(fd)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, orig_size)
                    os.fsync(fd)
                raise

    def append_bronze(
        self,
        provider: str,
        dataset: str,
        rows: list[dict[str, object]],
        *,
        attested_repair_key: str | None = None,
        shard_monthly: bool = False,
    ) -> int:
        """
        Bronze NDJSON(gzip) 追加一批信封行；返回写入行数。

        append-only：不查重不改写（重跑由 checkpoint 上游拦截；解析器升版
        重物化时按 parser_version 取最新行，归 silver 层）。gzip 追加 =
        新起 member，读取侧透明拼接。

        ``shard_monthly=True`` 时按每行 ``fetched_at`` 的 UTC ``YYYY-MM``
        写入月度分片 ``{dataset}.{YYYY-MM}.ndjson.gz``，绝不搬迁/修改/删除
        存量单文件 ``{dataset}.ndjson.gz``。

        ``attested_repair_key`` 非空时，先校验 ``raw_artifacts`` 原件存在并预记
        ``pending_repairs``（覆盖 fsync 后进程硬死窗口），再于 ``bronze_sids``
        更新的同一 SQLite 事务内原子刷新补写序号（根除追加成功但未记补写账的夹缝）。
        """
        if not rows:
            return 0
        pre_seq: int | None = None
        if attested_repair_key is not None:
            pre_seq = self.record_bronze_repair(provider, dataset, attested_repair_key)
        targets: list[tuple[Path, bytes]] = []
        existing_shards = self._bronze_shard_paths(provider, dataset)
        effective_shard = shard_monthly or bool(existing_shards)
        max_existing_month = (
            existing_shards[-1].name.split(".")[-3] if existing_shards else None
        )
        if effective_shard:
            grouped: dict[str, list[dict[str, object]]] = {}
            for row in rows:
                fetched_at = row.get("fetched_at")
                if (
                    not shard_monthly
                    and max_existing_month is not None
                    and (not isinstance(fetched_at, str) or not fetched_at.strip())
                ):
                    row_month = max_existing_month
                else:
                    row_month = self._bronze_utc_month(fetched_at)
                month = (
                    max(row_month, max_existing_month)
                    if max_existing_month is not None
                    else row_month
                )
                grouped.setdefault(month, []).append(row)
            for month in sorted(grouped):
                targets.append(
                    (
                        self.bronze_shard_path(provider, dataset, month),
                        self._serialize_gzip_member(grouped[month]),
                    )
                )
        else:
            targets.append(
                (
                    self.bronze_path(provider, dataset),
                    self._serialize_gzip_member(rows),
                )
            )
        parent = targets[0][0].parent
        parent.mkdir(parents=True, exist_ok=True)
        # 跨进程互斥：与 heal_corrupt_bronze 共享同一把父目录 flock
        # （避免锁不同 inode 导致 RPO=0 隔离原件被并发追加污染）。
        lock_fd = os.open(parent, os.O_RDONLY)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            for path, member in targets:
                self._append_gzip_member_file(path, member)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        index_rows = [
            (provider, dataset, str(row["sid"]), str(row["parser_version"]))
            for row in rows
            if row.get("sid") is not None and row.get("parser_version") is not None
        ]
        if index_rows or attested_repair_key is not None:
            self._commit_bronze_index_and_repair(
                provider,
                dataset,
                index_rows,
                attested_repair_key=attested_repair_key,
                pre_seq=pre_seq,
            )
        return len(rows)

    def _commit_bronze_index_and_repair(
        self,
        provider: str,
        dataset: str,
        index_rows: list[tuple[str, str, str, str]],
        *,
        attested_repair_key: str | None,
        pre_seq: int | None,
    ) -> None:
        conn = self._checkpoint()
        conn.execute("BEGIN IMMEDIATE")
        try:
            anchor: str | None = None
            if index_rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO bronze_sids VALUES (?, ?, ?, ?)",
                    index_rows,
                )
                anchor = self.bronze_anchor(provider, dataset)
                conn.execute(
                    "INSERT OR REPLACE INTO bronze_sid_backfill VALUES (?, ?, ?, ?, ?)",
                    (provider, dataset, -1, anchor, utc_now_iso()),
                )
            if attested_repair_key is not None:
                self._refresh_pending_repair_in_txn(
                    conn,
                    provider=provider,
                    dataset=dataset,
                    key=attested_repair_key,
                    replace_seq=pre_seq,
                )
            conn.commit()
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            raise
        if anchor is not None:
            self._bronze_sid_anchor_cache[(provider, dataset)] = anchor
        for _, _, sid, version in index_rows:
            cached = self._bronze_sid_cache.get((provider, dataset, version))
            if cached is not None:
                cached.add(sid)

    def clear_raw_artifact(self, provider: str, dataset: str, key: str) -> None:
        """清除单个 raw 工件的 checkpoint 缓存登记（允许后续受控重抓）。"""
        conn = self._checkpoint()
        conn.execute(
            "DELETE FROM raw_artifacts WHERE provider=? AND dataset=? AND key=?",
            (provider, dataset, key),
        )
        conn.commit()

    def _record_quarantine(  # noqa: PLR0913 - 审计账字段显式传参
        self,
        *,
        layer: Literal["bronze", "raw"],
        provider: str,
        dataset: str,
        artifact_key: str,
        original_path: Path,
        quarantine_path: Path,
        byte_size: int,
        reason: str,
        intact_rows: int = 0,
        replayed_rows: int = 0,
    ) -> None:
        conn = self._checkpoint()
        conn.execute(
            """
            INSERT INTO corrupt_archive_quarantine
                (layer, provider, dataset, artifact_key, original_path,
                 quarantine_path, byte_size, intact_rows, replayed_rows,
                 reason, quarantined_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                layer,
                provider,
                dataset,
                artifact_key,
                str(original_path),
                str(quarantine_path),
                byte_size,
                intact_rows,
                replayed_rows,
                reason[:300],
                utc_now_iso(),
            ),
        )
        conn.commit()

    def quarantine_records(
        self, *, layer: str | None = None, limit: int = 100
    ) -> list[dict[str, object]]:
        """查询损坏隔离审计账（新→旧）。"""
        conn = self._checkpoint()
        if layer is None:
            rows = conn.execute(
                "SELECT * FROM corrupt_archive_quarantine ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM corrupt_archive_quarantine
                WHERE layer=? ORDER BY id DESC LIMIT ?
                """,
                (layer, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def _query_checkpoint_if_present(
        self, table: str, sql: str, params: tuple[object, ...] = ()
    ) -> list[dict[str, object]] | None:
        """Read-only checkpoint query with busy_timeout; returns None if absent."""
        if not self.checkpoint_path.exists():
            return None
        uri = readonly_sqlite_uri(self.checkpoint_path)
        try:
            conn = sqlite3.connect(uri, uri=True)
        except sqlite3.Error:
            return None
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            conn.row_factory = sqlite3.Row
            if not table_exists(conn, table):
                return None
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def quarantine_records_if_present(
        self, *, layer: str | None = None, limit: int = 50
    ) -> list[dict[str, object]] | None:
        """Read-only quarantine audit query without creating DB or running DDL."""
        if layer is None:
            return self._query_checkpoint_if_present(
                "corrupt_archive_quarantine",
                "SELECT * FROM corrupt_archive_quarantine ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        return self._query_checkpoint_if_present(
            "corrupt_archive_quarantine",
            "SELECT * FROM corrupt_archive_quarantine "
            "WHERE layer=? ORDER BY id DESC LIMIT ?",
            (layer, limit),
        )

    def quarantine_counts_if_present(self) -> dict[str, int] | None:
        """Return exact total/bronze/raw quarantine counts without row cap."""
        rows = self._query_checkpoint_if_present(
            "corrupt_archive_quarantine",
            "SELECT layer, COUNT(*) AS n "
            "FROM corrupt_archive_quarantine GROUP BY layer",
        )
        if rows is None:
            return None
        counts = {"total": 0, "bronze": 0, "raw": 0}
        for row in rows:
            layer = str(row.get("layer") or "")
            raw_n = row.get("n")
            n = (
                int(raw_n)
                if isinstance(raw_n, int) and not isinstance(raw_n, bool)
                else 0
            )
            counts["total"] += n
            if layer in ("bronze", "raw"):
                counts[layer] += n
        return counts

    def dataset_watermarks_if_present(self) -> list[dict[str, object]] | None:
        """Read-only scheduler watermark query without creating DB or running DDL."""
        return self._query_checkpoint_if_present(
            "dataset_watermarks",
            "SELECT * FROM dataset_watermarks ORDER BY job_key",
        )

    def quarantine_raw(
        self,
        provider: str,
        dataset: str,
        key: str,
        *,
        ext: str = "",
        reason: str,
    ) -> Path | None:
        """
        将损坏 raw 压缩件字节原样移入隔离区并清除 checkpoint 登记。

        严禁直接静默删除/覆写唯一现场证据（W0-2 规则 R1）。
        """
        path = self.raw_path(provider, dataset, key, ext=ext)
        quarantine_path: Path | None = None
        if path.parent.exists():
            lock_fd = os.open(path.parent, os.O_RDONLY)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                if path.exists():
                    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                    qdir = self.root / "quarantine" / "raw" / provider / dataset
                    qdir.mkdir(parents=True, exist_ok=True)
                    quarantine_path = (
                        qdir / f"{key}{ext}.{ts}.{uuid.uuid4().hex[:6]}.gz"
                    )
                    byte_size = path.stat().st_size
                    shutil.move(str(path), str(quarantine_path))
                    self._record_quarantine(
                        layer="raw",
                        provider=provider,
                        dataset=dataset,
                        artifact_key=key,
                        original_path=path,
                        quarantine_path=quarantine_path,
                        byte_size=byte_size,
                        reason=reason,
                    )
                self.clear_raw_artifact(provider, dataset, key)
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
        else:
            self.clear_raw_artifact(provider, dataset, key)
        return quarantine_path

    def scan_bronze_prefix(
        self, provider: str, dataset: str
    ) -> tuple[list[str], str | None]:
        """
        逐行流式校验 Bronze gzip 流（串联存量单文件与月度分片），保留全部完好行前缀。

        返回 ``(完好行列表, 错误描述或 None)``；文件不存在视为完好空流。
        """
        files = self._bronze_files(provider, dataset)
        if not files:
            return [], None
        legacy = self.bronze_path(provider, dataset)
        has_legacy_and_shards = files[0] == legacy and len(files) > 1
        legacy_hashes: set[bytes] = set()
        intact: list[str] = []
        for path in files:
            is_legacy = path == legacy
            try:
                with gzip.open(path, mode="rb") as fh:
                    for raw_line in fh:
                        if not raw_line.strip():
                            continue
                        text = raw_line.decode("utf-8").rstrip("\r\n")
                        parsed = json.loads(text)
                        if not isinstance(parsed, dict):
                            return (
                                intact,
                                "ValueError: bronze line is not a JSON object",
                            )
                        if has_legacy_and_shards:
                            digest = self._bronze_line_digest(text)
                            if is_legacy:
                                legacy_hashes.add(digest)
                            elif digest in legacy_hashes:
                                continue
                        intact.append(text)
            except (
                EOFError,
                OSError,
                zlib.error,
                UnicodeDecodeError,
                ValueError,
            ) as exc:
                return intact, f"{type(exc).__name__}: {exc}"
        return intact, None

    @staticmethod
    def _scan_single_bronze_file_index(
        path: Path, *, expected_ver: str | None = None
    ) -> _BronzePrefixIndex:
        """Scan one Bronze `.ndjson.gz` file into an isolated `_BronzePrefixIndex`."""
        idx = _BronzePrefixIndex(expected_ver=expected_ver)
        if not path.exists():
            return idx
        try:
            with gzip.open(path, mode="rb") as fh:
                for raw_line in fh:
                    if not raw_line.strip():
                        continue
                    text = raw_line.decode("utf-8").rstrip("\r\n")
                    parsed = json.loads(text)
                    if not isinstance(parsed, dict):
                        idx.error = "ValueError: bronze line is not a JSON object"
                        return idx
                    idx.record_envelope(parsed)
        except (EOFError, OSError, zlib.error, UnicodeDecodeError, ValueError) as exc:
            idx.error = f"{type(exc).__name__}: {exc}"
        return idx

    def _scan_bronze_prefix_index(
        self,
        provider: str,
        dataset: str,
        *,
        expected_ver: str | None = None,
    ) -> _BronzePrefixIndex:
        """流式校验全部 Bronze 文件（存量单文件+月分片），仅留信封索引。"""
        idx = _BronzePrefixIndex(expected_ver=expected_ver)
        for path in self._bronze_files(provider, dataset):
            file_idx = self._scan_single_bronze_file_index(
                path, expected_ver=expected_ver
            )
            idx.intact_rows += file_idx.intact_rows
            idx.exact.update(file_idx.exact)
            for key, max_ts in file_idx.max_ts_by_sid_ver.items():
                prev = idx.max_ts_by_sid_ver.get(key)
                if prev is None or max_ts > prev:
                    idx.max_ts_by_sid_ver[key] = max_ts
            if file_idx.error is not None and idx.error is None:
                idx.error = file_idx.error
        return idx

    @staticmethod
    def _copy_intact_prefix_lines(
        path: Path, gz_out: gzip.GzipFile, intact_rows: int
    ) -> None:
        """流式拷贝前 ``intact_rows`` 条非空完好行到输出 gzip（永不触碰损坏尾）。"""
        if intact_rows <= 0:
            return
        copied = 0
        with gzip.open(path, mode="rb") as fh:
            for raw_line in fh:
                if not raw_line.strip():
                    continue
                gz_out.write(raw_line.rstrip(b"\r\n") + b"\n")
                copied += 1
                if copied >= intact_rows:
                    return

    def _raw_entries_for_heal(
        self, provider: str, dataset: str, raw_ext: str
    ) -> dict[str, tuple[Path, str | None, int | float, str | None]]:
        """收集本地 raw 目录与台账全部 (key -> (path, fetched_at, rowid, sha256))。"""
        conn = self._checkpoint()
        ledger: dict[str, tuple[Path, str, int, str | None]] = {
            str(r["key"]): (
                Path(str(r["path"])),
                str(r["fetched_at"]),
                int(r["rowid"]),
                str(r["sha256"]) if r["sha256"] else None,
            )
            for r in conn.execute(
                """
                SELECT rowid, key, path, fetched_at, sha256 FROM raw_artifacts
                WHERE provider=? AND dataset=?
                """,
                (provider, dataset),
            ).fetchall()
        }
        entries: dict[str, tuple[Path, str | None, int | float, str | None]] = {}
        raw_dir = self.raw_dir(provider, dataset)
        suffix = f"{raw_ext}.gz"
        if raw_dir.exists():
            for file_path in sorted(raw_dir.iterdir()):
                if not file_path.is_file():
                    continue
                name = file_path.name
                if name.endswith((".part", ".tmp")) or not name.endswith(suffix):
                    continue
                key = name.removesuffix(suffix)
                if key in ledger:
                    _, fetched_at, rowid, sha = ledger[key]
                    entries[key] = (file_path, fetched_at, rowid, sha)
                else:
                    entries[key] = (file_path, None, float("inf"), None)
        for key, (path, fetched_at, rowid, sha) in ledger.items():
            if key not in entries and path.exists():
                entries[key] = (path, fetched_at, rowid, sha)
        return entries

    def _heal_candidates(
        self, provider: str, dataset: str, raw_ext: str
    ) -> list[
        tuple[tuple[float, bool, float, str], float, str, Path, str, str, str | None]
    ]:
        entries = self._raw_entries_for_heal(provider, dataset, raw_ext)
        candidates: list[
            tuple[
                tuple[float, bool, float, str], float, str, Path, str, str, str | None
            ]
        ] = []
        for key, (raw_file, fetched_at, rowid, ledger_sha) in entries.items():
            parsed_ts = _parse_utc_ts(fetched_at) if fetched_at else 0.0
            if fetched_at and parsed_ts > 0.0:
                ts, provenance = fetched_at, "raw_artifacts"
            else:
                try:
                    mtime = raw_file.stat().st_mtime
                except OSError:
                    continue
                ts = datetime.fromtimestamp(mtime, tz=UTC).isoformat(timespec="seconds")
                parsed_ts = _parse_utc_ts(ts)
                provenance = "raw_mtime"
            sort_key = (parsed_ts, "@" not in key, float(rowid), key)
            candidates.append(
                (sort_key, parsed_ts, key, raw_file, ts, provenance, ledger_sha)
            )
        candidates.sort(key=lambda item: item[0])
        return candidates

    def _stream_replayed_candidates(  # noqa: PLR0913
        self,
        provider: str,
        dataset: str,
        gz_out: gzip.GzipFile,
        *,
        candidates: list[
            tuple[
                tuple[float, bool, float, str], float, str, Path, str, str, str | None
            ]
        ],
        raw_ext: str,
        prefix: _BronzePrefixIndex,
        global_exact: set[tuple[str, str, str, str]],
        replay_fn: Callable[[str, bytes, str, str], dict[str, object] | None],
    ) -> tuple[int, int, int]:
        """按时间序流式重放目标分片缺失键，直写 ``gz_out``（恒定内存）。"""
        replayed_rows = 0
        corrupt_raw_skipped = 0
        raw_mtime_fallbacks = 0
        for (
            _sort_key,
            parsed_ts,
            key,
            raw_file,
            ts,
            provenance,
            ledger_sha,
        ) in candidates:
            base_sid = key.split("@", 1)[0]
            if (
                prefix.expected_ver is not None
                and ledger_sha
                and (base_sid, prefix.expected_ver, ledger_sha, ts) in global_exact
            ):
                continue
            if prefix.can_skip_pre_read(base_sid, key, ts, parsed_ts, ledger_sha):
                continue
            try:
                body = gzip.decompress(raw_file.read_bytes())
            except (EOFError, OSError, zlib.error) as raw_exc:
                corrupt_raw_skipped += 1
                self.quarantine_raw(
                    provider,
                    dataset,
                    key,
                    ext=raw_ext,
                    reason=f"bronze_heal: {type(raw_exc).__name__}: {raw_exc}",
                )
                continue
            rebuilt = replay_fn(key, body, ts, provenance)
            if rebuilt is None:
                continue
            ver = str(rebuilt.get("parser_version") or "")
            body_sha = str(rebuilt.get("raw_sha") or hashlib.sha256(body).hexdigest())
            if (base_sid, ver, body_sha, ts) in global_exact:
                continue
            if prefix.should_skip_rebuilt(base_sid, key, ver, body_sha, ts, parsed_ts):
                continue
            if provenance == "raw_mtime":
                raw_mtime_fallbacks += 1
            gz_out.write((json.dumps(rebuilt, ensure_ascii=False) + "\n").encode())
            exact_key = (base_sid, ver, body_sha, ts)
            prefix.exact.add(exact_key)
            global_exact.add(exact_key)
            replayed_rows += 1
        return replayed_rows, corrupt_raw_skipped, raw_mtime_fallbacks

    def _quarantine_and_swap_bronze_locked(
        self, provider: str, stem_label: str, path: Path, tmp_path: Path
    ) -> tuple[Path, int]:
        """持锁硬链/拷贝隔离损坏原件，再原子替换 ``path``（永不缺席）。"""
        ts_tag = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        qdir = self.root / "quarantine" / "bronze" / provider
        qdir.mkdir(parents=True, exist_ok=True)
        quarantine_path = (
            qdir / f"{stem_label}.{ts_tag}.{uuid.uuid4().hex[:6]}.ndjson.gz"
        )
        orig_size = path.stat().st_size
        try:
            os.link(path, quarantine_path)
        except OSError:
            shutil.copy2(path, quarantine_path)
        tmp_path.replace(path)
        return quarantine_path, orig_size

    def _partition_candidates_by_corrupt_bronze(
        self,
        provider: str,
        dataset: str,
        raw_ext: str,
        *,
        legacy: Path,
        has_shards: bool,
        corrupt_paths: set[Path],
    ) -> dict[
        Path,
        list[
            tuple[
                tuple[float, bool, float, str], float, str, Path, str, str, str | None
            ]
        ],
    ]:
        grouped: dict[
            Path,
            list[
                tuple[
                    tuple[float, bool, float, str],
                    float,
                    str,
                    Path,
                    str,
                    str,
                    str | None,
                ]
            ],
        ] = {path: [] for path in corrupt_paths}
        all_candidates = self._heal_candidates(provider, dataset, raw_ext)
        if not has_shards:
            if legacy in grouped:
                grouped[legacy] = all_candidates
            return grouped
        fallback_target = sorted(grouped)[-1] if grouped else None
        for cand in all_candidates:
            ts = cand[4]
            month_shard = self.bronze_shard_path(
                provider, dataset, self._bronze_utc_month(ts)
            )
            if month_shard in grouped:
                grouped[month_shard].append(cand)
            elif legacy in grouped and not month_shard.exists():
                grouped[legacy].append(cand)
            elif fallback_target is not None:
                grouped[fallback_target].append(cand)
        return grouped

    def _heal_one_corrupt_bronze_file(  # noqa: PLR0913
        self,
        provider: str,
        dataset: str,
        target_path: Path,
        file_idx: _BronzePrefixIndex,
        *,
        candidates: list[
            tuple[
                tuple[float, bool, float, str], float, str, Path, str, str, str | None
            ]
        ],
        raw_ext: str,
        global_exact: set[tuple[str, str, str, str]],
        replay_fn: (Callable[[str, bytes, str, str], dict[str, object] | None] | None),
    ) -> tuple[Path, int, int, int]:
        tmp_path = target_path.with_name(
            f"{target_path.name}.{uuid.uuid4().hex[:8]}.heal.tmp"
        )
        replayed = corrupt_raw = mtime_fb = 0
        stem_label = target_path.name.removesuffix(".ndjson.gz")
        try:
            with tmp_path.open("wb") as out_fh:
                with gzip.GzipFile(fileobj=out_fh, mode="wb", mtime=0) as gz_out:
                    self._copy_intact_prefix_lines(
                        target_path, gz_out, file_idx.intact_rows
                    )
                    if replay_fn is not None:
                        replayed, corrupt_raw, mtime_fb = (
                            self._stream_replayed_candidates(
                                provider,
                                dataset,
                                gz_out,
                                candidates=candidates,
                                raw_ext=raw_ext,
                                prefix=file_idx,
                                global_exact=global_exact,
                                replay_fn=replay_fn,
                            )
                        )
                out_fh.flush()
                os.fsync(out_fh.fileno())
            quarantine_path, orig_size = self._quarantine_and_swap_bronze_locked(
                provider, stem_label, target_path, tmp_path
            )
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise
        self._record_quarantine(
            layer="bronze",
            provider=provider,
            dataset=dataset,
            artifact_key=stem_label,
            original_path=target_path,
            quarantine_path=quarantine_path,
            byte_size=orig_size,
            intact_rows=file_idx.intact_rows,
            replayed_rows=replayed,
            reason=file_idx.error or "corrupt_bronze",
        )
        return quarantine_path, replayed, corrupt_raw, mtime_fb

    def heal_corrupt_bronze(
        self,
        provider: str,
        dataset: str,
        *,
        raw_ext: str = "",
        replay_fn: (
            Callable[[str, bytes, str, str], dict[str, object] | None] | None
        ) = None,
        expected_parser_version: str | None = None,
    ) -> BronzeHealReport:
        """
        检测并零网络流式自愈损坏的 Bronze gzip 流（支持存量单文件与月度分片）。

        全程持有与 ``append_bronze`` 相同的父目录 ``LOCK_EX``；先扫描全部完好与损坏分片
        建立全局精确信封集合，仅隔离并修复损坏文件，完好月分片零重写且绝不回放到旧单文件。
        """
        legacy = self.bronze_path(provider, dataset)
        parent = legacy.parent
        if not parent.is_dir() or not self._bronze_files(provider, dataset):
            return BronzeHealReport(provider=provider, dataset=dataset, healed=False)
        lock_fd = os.open(parent, os.O_RDONLY)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            files = self._bronze_files(provider, dataset)
            if not files:
                return BronzeHealReport(
                    provider=provider, dataset=dataset, healed=False
                )
            scanned = [
                (
                    path,
                    self._scan_single_bronze_file_index(
                        path, expected_ver=expected_parser_version
                    ),
                )
                for path in files
            ]
            total_intact = sum(f_idx.intact_rows for _, f_idx in scanned)
            corrupt = [
                (path, f_idx) for path, f_idx in scanned if f_idx.error is not None
            ]
            if not corrupt:
                return BronzeHealReport(
                    provider=provider,
                    dataset=dataset,
                    healed=False,
                    intact_rows=total_intact,
                )
            global_exact: set[tuple[str, str, str, str]] = set()
            for _, f_idx in scanned:
                global_exact.update(f_idx.exact)
            has_shards = any(path != legacy for path in files)
            grouped_candidates = (
                self._partition_candidates_by_corrupt_bronze(
                    provider,
                    dataset,
                    raw_ext,
                    legacy=legacy,
                    has_shards=has_shards,
                    corrupt_paths={p for p, _ in corrupt},
                )
                if replay_fn is not None
                else {}
            )
            total_replayed = total_corrupt_raw = total_mtime_fb = 0
            last_quarantine: Path | None = None
            first_error = corrupt[0][1].error
            for c_path, c_idx in corrupt:
                q_path, rep, craw, mfb = self._heal_one_corrupt_bronze_file(
                    provider,
                    dataset,
                    c_path,
                    c_idx,
                    candidates=grouped_candidates.get(c_path, []),
                    raw_ext=raw_ext,
                    global_exact=global_exact,
                    replay_fn=replay_fn,
                )
                last_quarantine = q_path
                total_replayed += rep
                total_corrupt_raw += craw
                total_mtime_fb += mfb
            self.reset_bronze_index(provider, dataset)
            return BronzeHealReport(
                provider=provider,
                dataset=dataset,
                healed=True,
                quarantine_path=(
                    str(last_quarantine) if last_quarantine is not None else None
                ),
                intact_rows=total_intact,
                replayed_rows=total_replayed,
                corrupt_raw_skipped=total_corrupt_raw,
                raw_mtime_fallbacks=total_mtime_fb,
                error=first_error,
            )
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def bronze_anchor(self, provider: str, dataset: str) -> str:
        """Bronze 文件身份锚（单文件沿用 size:mtime，含分片时串联全部文件）。"""
        files = self._bronze_files(provider, dataset)
        if not files:
            return ""
        legacy = self.bronze_path(provider, dataset)
        if len(files) == 1 and files[0] == legacy:
            try:
                stat = legacy.stat()
            except OSError:
                return ""
            return f"{stat.st_size}:{stat.st_mtime_ns}"
        parts: list[str] = []
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            parts.append(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}")
        return "|".join(parts)

    def bronze_sids(self, provider: str, dataset: str, parser_version: str) -> set[str]:
        """
        该数据集指定解析器版本已落 bronze 的 sid 集（防重/回补判断）。

        载体=checkpoint 表（append_bronze 同步 upsert）；台账 anchor 与文件
        stat 不符（首次访问/外部改动）→ 流式重扫重建，此后进程内缓存。
        缓存命中复核文件锚——外部替换 bronze 文件（重建脚本）即时弃缓存
        重扫，不再被本进程旧 sid 集掩盖（correctness-review 2026-10-07）。
        """
        cache_key = (provider, dataset, parser_version)
        cached = self._bronze_sid_cache.get(cache_key)
        if cached is not None:
            if self.bronze_anchor(
                provider, dataset
            ) == self._bronze_sid_anchor_cache.get((provider, dataset)):
                return cached
            for key in [
                k for k in self._bronze_sid_cache if k[:2] == (provider, dataset)
            ]:
                del self._bronze_sid_cache[key]
        conn = self._checkpoint()
        anchor = self.bronze_anchor(provider, dataset)
        row = conn.execute(
            "SELECT anchor FROM bronze_sid_backfill WHERE provider=? AND dataset=?",
            (provider, dataset),
        ).fetchone()
        if row is None or row["anchor"] != anchor:
            self._backfill_bronze_sids(provider, dataset, anchor)
        sids = {
            str(r["sid"])
            for r in conn.execute(
                """
                SELECT sid FROM bronze_sids
                WHERE provider=? AND dataset=? AND parser_version=?
                """,
                (provider, dataset, parser_version),
            )
        }
        self._bronze_sid_cache[cache_key] = sids
        self._bronze_sid_anchor_cache[(provider, dataset)] = anchor
        return sids

    def _backfill_bronze_sids(self, provider: str, dataset: str, anchor: str) -> None:
        """按当前文件全量重建索引（外部改动/首次访问；幂等）。"""
        for key in [k for k in self._bronze_sid_cache if k[:2] == (provider, dataset)]:
            del self._bronze_sid_cache[key]
        self._bronze_sid_anchor_cache[(provider, dataset)] = anchor
        index_rows: list[tuple[str, str, str, str]] = []
        for line in self.iter_bronze_lines(provider, dataset):
            envelope = json.loads(line)
            sid = envelope.get("sid")
            version = envelope.get("parser_version")
            if sid is not None and version is not None:
                index_rows.append((provider, dataset, str(sid), str(version)))
        conn = self._checkpoint()
        conn.execute(
            "DELETE FROM bronze_sids WHERE provider=? AND dataset=?",
            (provider, dataset),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO bronze_sids VALUES (?, ?, ?, ?)",
            index_rows,
        )
        conn.execute(
            "INSERT OR REPLACE INTO bronze_sid_backfill VALUES (?, ?, ?, ?, ?)",
            (provider, dataset, len(index_rows), anchor, utc_now_iso()),
        )
        conn.commit()

    def reset_bronze_index(self, provider: str, dataset: str) -> None:
        """
        外部重建 bronze 文件后的索引强制失效（表+双缓存同清）。

        缓存命中本就复核文件锚（外部替换自动弃缓存重扫），此方法供重建
        脚本显式声明"文件已被外部换过"：清 checkpoint 索引表 + 进程内
        两级缓存，下次访问按新文件全量重扫，不依赖调用方的缓存状态。
        """
        for key in [k for k in self._bronze_sid_cache if k[:2] == (provider, dataset)]:
            del self._bronze_sid_cache[key]
        self._bronze_sid_anchor_cache.pop((provider, dataset), None)
        conn = self._checkpoint()
        conn.execute(
            "DELETE FROM bronze_sids WHERE provider=? AND dataset=?",
            (provider, dataset),
        )
        conn.execute(
            "DELETE FROM bronze_sid_backfill WHERE provider=? AND dataset=?",
            (provider, dataset),
        )
        conn.commit()

    def read_bronze(
        self, provider: str, dataset: str, *, limit_bytes: int | None = None
    ) -> list[dict[str, object]]:
        """
        读回全部 bronze 行（透明串联存量单文件与月度分片；测试/对账用）。

        ``limit_bytes``=只读前这么多字节：append-only 文件按读前量定的
        前缀封顶，读取途中追加的行不进本次结果（实际读入清单见
        :mod:`goalx_backend.data.read_manifest`）。
        """
        files = self._bronze_files(provider, dataset)
        if not files:
            return []
        legacy = self.bronze_path(provider, dataset)
        if len(files) == 1 and files[0] == legacy:
            with legacy.open("rb") as fh:
                raw = fh.read() if limit_bytes is None else fh.read(limit_bytes)
            return [
                json.loads(line)
                for line in gzip.decompress(raw).decode("utf-8").splitlines()
                if line
            ]
        return [
            json.loads(line)
            for line in self.iter_bronze_lines(
                provider, dataset, limit_bytes=limit_bytes
            )
        ]

    @staticmethod
    def _bronze_envelope_dedupe_key(line: str) -> tuple[str, str, str, str] | None:
        """Extract ``(sid, fetched_at, parser_version, raw_sha)`` when present."""
        try:
            parsed = json.loads(line)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        raw_sha = parsed.get("raw_sha")
        if raw_sha is None:
            return None
        return (
            str(parsed.get("sid") or ""),
            str(parsed.get("fetched_at") or ""),
            str(parsed.get("parser_version") or ""),
            str(raw_sha),
        )

    @staticmethod
    def _bronze_line_digest(line: str) -> bytes:
        """Exact full-line blake2b digest for legacy-to-shard overlap dedup."""
        return hashlib.blake2b(line.encode("utf-8"), digest_size=16).digest()

    def iter_bronze_lines(
        self, provider: str, dataset: str, *, limit_bytes: int | None = None
    ) -> Iterator[str]:
        """
        逐行流式读 bronze NDJSON 原文（内存有界遍历；文件不存在静默空）。

        透明按序串联 ``[存量单文件（若存在）] + [按 UTC YYYY-MM 排序的月度分片]``。
        仅当存量单文件与月度分片同时存在时，按整行 ``blake2b`` 摘要消除跨存量/
        分片的逐字重复；同一文件内或分片间的同 ``raw_sha`` 多书商/重写信封全量保留。
        """
        files = self._bronze_files(provider, dataset)
        if not files:
            return
        legacy = self.bronze_path(provider, dataset)
        has_legacy_and_shards = files[0] == legacy and len(files) > 1
        legacy_hashes: set[bytes] = set()
        remaining = limit_bytes
        for path in files:
            if remaining is not None and remaining <= 0:
                break
            is_legacy = path == legacy
            with path.open("rb") as raw:
                stream: IO[bytes] = (
                    raw
                    if remaining is None
                    else cast("IO[bytes]", _PrefixReader(raw, remaining))
                )
                with gzip.open(stream, mode="rt", encoding="utf-8") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        text = line.rstrip("\n")
                        if has_legacy_and_shards:
                            digest = self._bronze_line_digest(text)
                            if is_legacy:
                                legacy_hashes.add(digest)
                            elif digest in legacy_hashes:
                                continue
                        yield text
                if remaining is not None:
                    remaining -= raw.tell()

    def set_day_status(self, date: str, status: str) -> None:
        """记/改一日状态（done / not_found；夜班台账，幂等覆盖）。"""
        self._checkpoint().execute(
            """
            INSERT OR REPLACE INTO srct_day_status (date, status, recorded_at)
            VALUES (?, ?, ?)
            """,
            (date, status, utc_now_iso()),
        )
        self._checkpoint().commit()

    def day_status_dates(self, status: str) -> set[str]:
        """该状态的全部日期（夜班 pending 计算排除集）。"""
        rows = self._checkpoint().execute(
            "SELECT date FROM srct_day_status WHERE status=?", (status,)
        )
        return {str(row["date"]) for row in rows}

    def season_depths(self) -> dict[str, str]:
        """季深度判定全表（票 18：夜班跨夜直读不重探）。"""
        rows = self._checkpoint().execute("SELECT season, depth FROM srct_season_depth")
        return {str(row["season"]): str(row["depth"]) for row in rows}

    def set_season_depth(self, season: str, depth: str) -> None:
        """记/升一季深度（full/shallow；同值重写无害）。"""
        self._checkpoint().execute(
            """
            INSERT OR REPLACE INTO srct_season_depth (season, depth, probed_at)
            VALUES (?, ?, ?)
            """,
            (season, depth, utc_now_iso()),
        )
        self._checkpoint().commit()

    def season_probe_months(self, season: str) -> set[str]:
        """该季已探月集（票 18 月度采样：有场次的探针日才记账）。"""
        rows = self._checkpoint().execute(
            "SELECT month FROM srct_season_probe_months WHERE season=?", (season,)
        )
        return {str(row["month"]) for row in rows}

    def add_season_probe_month(self, season: str, month: str) -> None:
        """记一探针月（幂等）。"""
        self._checkpoint().execute(
            """
            INSERT OR IGNORE INTO srct_season_probe_months (season, month)
            VALUES (?, ?)
            """,
            (season, month),
        )
        self._checkpoint().commit()

    def upsert_shift_match(self, row: Mapping[str, object]) -> None:
        """当期班 sid 建档/刷新（票 65/Ticket 13；键=sid，开售拍后随拍更新计数）。"""
        columns = (
            "sid",
            "league",
            "home",
            "away",
            "kickoff_utc",
            "in_scope",
            "capture_reason",
            "beats",
            "last_beat_at",
        )
        normalized = dict(row)
        normalized.setdefault("capture_reason", "")
        values = tuple(normalized.get(c) for c in columns)
        updates = ",".join(f"{c}=excluded.{c}" for c in columns if c != "sid")
        self._checkpoint().execute(
            # 列名来自模块常量元组，非用户输入；first_seen_at 插入盖戳、
            # 更新保留（不在 DO UPDATE 集）
            "INSERT INTO srct_shift_matches (first_seen_at,"  # noqa: S608
            + f"{','.join(columns)}) VALUES (?,{','.join('?' for _ in columns)})"
            + f" ON CONFLICT(sid) DO UPDATE SET {updates}",
            (utc_now_iso(), *values),
        )
        self._checkpoint().commit()

    def upsert_jc_shift_match(self, row: Mapping[str, object]) -> None:
        """JC 当期拍 matchId 建档/刷新（票 71；同 srct_shift_matches 形态）。"""
        columns = (
            "match_id",
            "league",
            "home",
            "away",
            "kickoff_utc",
            "beats",
            "last_seen_at",
            "finalized",
            "code",
            "settled",
            "settle_tries",
        )
        defaulted = ("settled", "settle_tries")  # 旧调用点缺省 0（NOT NULL 列）
        values = tuple(
            (row.get(c) or 0) if c in defaulted else row.get(c) for c in columns
        )
        updates = ",".join(f"{c}=excluded.{c}" for c in columns if c != "match_id")
        self._checkpoint().execute(
            # 列名来自模块常量元组，非用户输入；first_seen_at 插入盖戳、更新保留
            "INSERT INTO jc_shift_matches (first_seen_at,"  # noqa: S608
            + f"{','.join(columns)}) VALUES (?,{','.join('?' for _ in columns)})"
            + f" ON CONFLICT(match_id) DO UPDATE SET {updates}",
            (utc_now_iso(), *values),
        )
        self._checkpoint().commit()

    def jc_shift_matches(self) -> dict[str, dict[str, object]]:
        """JC 当期拍建档全表（matchId → 行；拍决策/收口判据事实源）。"""
        rows = self._checkpoint().execute("SELECT * FROM jc_shift_matches")
        return {str(row["match_id"]): dict(row) for row in rows}

    def set_jc_backfill_day(self, day: str, status: str = "done") -> None:
        """记 JC 回填一日状态（done=该日 mid 全采；幂等覆盖）。"""
        self._checkpoint().execute(
            """
            INSERT OR REPLACE INTO jc_backfill_days (day, status, recorded_at)
            VALUES (?, ?, ?)
            """,
            (day, status, utc_now_iso()),
        )
        self._checkpoint().commit()

    def jc_backfill_days(self, status: str = "done") -> set[str]:
        """JC 回填该状态的全部日期。"""
        rows = self._checkpoint().execute(
            "SELECT day FROM jc_backfill_days WHERE status=?", (status,)
        )
        return {str(row["day"]) for row in rows}

    def set_srct_deep_day(self, day: str, endpoints: str) -> None:
        """深端点补欠完成账（day+端点集指纹；幂等覆盖）。"""
        self._checkpoint().execute(
            """
            INSERT OR REPLACE INTO srct_deep_backfill_days
                (day, endpoints, recorded_at)
            VALUES (?, ?, ?)
            """,
            (day, endpoints, utc_now_iso()),
        )
        self._checkpoint().commit()

    def srct_deep_days(self, endpoints: str) -> set[str]:
        """该端点集指纹下已补齐的 done 日（候选扫描排除集）。"""
        rows = self._checkpoint().execute(
            "SELECT day FROM srct_deep_backfill_days WHERE endpoints = ?",
            (endpoints,),
        )
        return {str(row["day"]) for row in rows}

    def shift_matches(self) -> dict[str, dict[str, object]]:
        """当期班建档全表（sid → 行；拍决策的联赛/开球/scope 事实源）。"""
        return _shift_rows(self._checkpoint())

    def shift_matches_if_present(self) -> dict[str, dict[str, object]] | None:
        """
        当期班全表的只读点查：库文件与表都在才返回，缺一返回 None（未知）。

        返回同 ``shift_matches``；``None``=未知，空≠无。不经 ``_checkpoint``
        ——它会 ``mkdir`` 并幂等建表，只读报表不得在语料树里留下目录、库文件
        或 DDL。只开不建：``mode=rw`` 不带 create，库文件不在（或打不开）即
        返回 None，不会把它建成空库——不做「先探在不在、再开」的预检，那两步
        之间库被删时缺省的 connect 会把它建回来；开了也不建表。

        只把「打不开」（``connect`` 抛错，如路径上是个目录）收成 None。连得上
        却读不了——库**损坏**（垃圾头：第一条查询才抛 ``sqlite3.DatabaseError``）
        或被别的连接持锁（``BEGIN EXCLUSIVE``：查询等到超时抛
        ``sqlite3.OperationalError``）——照常抛 ``sqlite3.Error``，由调用方兜：
        ``tasks._live_mapping_rows`` 把它收成同一个未知（None），并把异常原文
        记进告警。不在这里吞——本模块不记日志，吞掉后「库坏了 / 被锁」与
        「库不在」在告警里就分不出来了。
        """
        if not self.checkpoint_path.is_file():
            return None
        try:
            conn = sqlite3.connect(readonly_sqlite_uri(self.checkpoint_path), uri=True)
        except sqlite3.OperationalError:
            return None
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            if not table_exists(conn, "srct_shift_matches"):
                return None
            return _shift_rows(conn)
        finally:
            conn.close()

    def shift_match(self, sid: str) -> dict[str, object] | None:
        """当期班单场点读（新 sid 拍决策——全表重读随班线性涨，留案票 01④）。"""
        row = (
            self._checkpoint()
            .execute("SELECT * FROM srct_shift_matches WHERE sid = ?", (sid,))
            .fetchone()
        )
        return dict(row) if row is not None else None

    def shift_matches_out_of_scope(self) -> list[dict[str, object]]:
        """当期班建档中判为非 CorpusScope 的行（in_scope=0；范围重评扫描入口）。"""
        rows = self._checkpoint().execute(
            "SELECT * FROM srct_shift_matches WHERE in_scope=0"
        )
        return [dict(row) for row in rows]

    def shift_scope_supply_if_present(
        self, *, since_iso: str
    ) -> ShiftScopeSupply | None:
        """
        只读点查当期班 in_scope 供给水位（库文件或表缺席返回 None；损坏上抛）。

        错误语义同 ``shift_matches_if_present``：仅连接失败或表未建返回 None，
        已建表上的读取/DatabaseError 损坏照常上抛，不静默折成空健康态。
        """
        if not self.checkpoint_path.exists():
            return None
        try:
            conn = sqlite3.connect(readonly_sqlite_uri(self.checkpoint_path), uri=True)
        except sqlite3.OperationalError:
            return None
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            if not table_exists(conn, "srct_shift_matches"):
                return None
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_rows,
                    COALESCE(
                        SUM(CASE WHEN in_scope = 1 AND first_seen_at >= ?
                            THEN 1 ELSE 0 END),
                        0
                    ) AS in_scope_new,
                    COALESCE(
                        SUM(CASE WHEN in_scope = 0 AND first_seen_at >= ?
                            THEN 1 ELSE 0 END),
                        0
                    ) AS out_scope_new,
                    MAX(
                        CASE WHEN in_scope = 1 THEN first_seen_at END
                    ) AS latest_in_scope_at,
                    MAX(COALESCE(last_beat_at, first_seen_at)) AS latest_beat_at
                FROM srct_shift_matches
                """,
                (since_iso, since_iso),
            ).fetchone()
            if row is None:
                return None
            return ShiftScopeSupply(
                total_rows=int(row["total_rows"] or 0),
                in_scope_new=int(row["in_scope_new"] or 0),
                out_scope_new=int(row["out_scope_new"] or 0),
                latest_in_scope_at=(
                    str(row["latest_in_scope_at"])
                    if row["latest_in_scope_at"]
                    else None
                ),
                latest_beat_at=(
                    str(row["latest_beat_at"]) if row["latest_beat_at"] else None
                ),
            )
        finally:
            conn.close()

    def shift_matches_missing_capture_reason(self) -> list[dict[str, object]]:
        """已入范围但缺 capture_reason 的存量行（升级幂等回填入口）。"""
        rows = self._checkpoint().execute(
            "SELECT * FROM srct_shift_matches WHERE in_scope=1 AND capture_reason=''"
        )
        return [dict(row) for row in rows]

    def set_shift_scope(
        self, sid: str, in_scope: int, *, capture_reason: str | None = None
    ) -> None:
        """
        只改一行的范围旗与捕获原因（范围重评专用）。

        不走整行 upsert：重评从快照读行，若期间另一拍已推进该行的 beats/
        last_beat_at，整行写回会把那次推进盖掉（correctness I5）。
        """
        if capture_reason is None:
            self._checkpoint().execute(
                "UPDATE srct_shift_matches SET in_scope=? WHERE sid=?", (in_scope, sid)
            )
        else:
            self._checkpoint().execute(
                "UPDATE srct_shift_matches SET in_scope=?, capture_reason=?"
                " WHERE sid=?",
                (in_scope, capture_reason, sid),
            )
        self._checkpoint().commit()

    def record_night_summary(self, row: Mapping[str, object]) -> None:
        """落一夜摘要行（键 = _NIGHT_SUMMARY_COLUMNS；晨检口径）。"""
        columns = ",".join(_NIGHT_SUMMARY_COLUMNS)
        marks = ",".join("?" for _ in _NIGHT_SUMMARY_COLUMNS)
        self._checkpoint().execute(
            # 列名/占位来自模块常量元组，非用户输入
            f"INSERT INTO srct_night_summaries ({columns}) VALUES ({marks})",  # noqa: S608
            tuple(row[column] for column in _NIGHT_SUMMARY_COLUMNS),
        )
        self._checkpoint().commit()

    def night_summaries_if_present(
        self, limit: int = 20
    ) -> list[dict[str, object]] | None:
        """只读点查夜班摘要（不建库不建表；库/表缺席返回 None）。"""
        return self._query_checkpoint_if_present(
            "srct_night_summaries",
            "SELECT * FROM srct_night_summaries "
            "ORDER BY night_date DESC, id DESC LIMIT ?",
            (limit,),
        )

    def night_summaries(self, limit: int = 20) -> list[dict[str, object]]:
        """
        最近的夜班摘要（新→旧；CLI --list / 晨检用）。

        按日期排序而非插入序：跨午夜长班晚落行会让 id 序与夜序背离
        （票 12 晨检误导源）；同夜多班按 id 新→旧。
        """
        rows = self._checkpoint().execute(
            """
            SELECT * FROM srct_night_summaries ORDER BY night_date DESC, id DESC LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]

    def raw_artifacts_since(
        self, provider: str, datasets: tuple[str, ...], last_rowid: int
    ) -> dict[str, list[RawArtifact]]:
        """
        提交序高水位之后的 raw 工件（票 11 增量判据）。

        dataset → [RawArtifact]（fetched_at 升序）。
        last_rowid=上次快照的 max(rowid)；rowid 表插入序单调、INSERT OR
        IGNORE 不占新 rowid，`rowid > 水位` 精确等价"上次快照后提交"。
        last_rowid=0 = 全部历史。sha 变化不经此判据（silver 消费 bronze，
        raw sha 漂移若无 bronze 变动对 silver 零影响；bronze 变动由计数
        护栏兜住）。
        """
        if not datasets:
            return {}
        marks = ",".join("?" for _ in datasets)
        rows = self._checkpoint().execute(
            # dataset 值经参数绑定，非拼接（S608 豁免注释同库内先例）
            "SELECT dataset, key, sha256, fetched_at FROM raw_artifacts "  # noqa: S608
            + f"WHERE provider=? AND dataset IN ({marks}) AND rowid > ? "
            + "ORDER BY fetched_at, rowid",
            (provider, *datasets, last_rowid),
        )
        out: dict[str, list[RawArtifact]] = {}
        for row in rows:
            out.setdefault(str(row["dataset"]), []).append(
                RawArtifact(
                    key=str(row["key"]),
                    sha256=str(row["sha256"]),
                    fetched_at=str(row["fetched_at"]),
                )
            )
        return out

    def raw_artifacts_high_water(self, provider: str) -> tuple[int, str]:
        """当前 (max rowid, max fetched_at) 快照（remat 起点锚；空表 0/空串）。"""
        row = (
            self._checkpoint()
            .execute(
                # 字面量拼接（pyright 禁隐式串接），参数绑定；S608 豁免同库内先例
                "SELECT MAX(rowid) AS rid, MAX(fetched_at) AS ts FROM raw_artifacts "  # noqa: S608
                + "WHERE provider=?",
                (provider,),
            )
            .fetchone()
        )
        if row is None or row["rid"] is None:
            return 0, ""
        return int(row["rid"]), str(row["ts"] or "")

    def bronze_sid_count(self, provider: str, dataset: str, parser_version: str) -> int:
        """该数据集指定版本已落 bronze 的 sid 行数（计数护栏用；不建集）。"""
        row = (
            self._checkpoint()
            .execute(
                """
            SELECT COUNT(*) AS n FROM bronze_sids
            WHERE provider=? AND dataset=? AND parser_version=?
            """,
                (provider, dataset, parser_version),
            )
            .fetchone()
        )
        return int(row["n"]) if row else 0

    def prematch_snapshot_face(self, since_iso: str) -> dict[str, object]:
        """
        赛前拍快照计数面（autoresearch 票 14 晨检项数源）。

        只认源T match_detail_prematch 数据集（独立复核 W1 分表）的
        ``@pre-`` 拍键（ingest.srct_prematch.prematch_key 同源——LIKE
        模式由 test_ingest_srct_prematch 钉死防漂移）；recent=水线
        fetched_at ≥ since_iso 的拍数；空面如实零。
        """
        row = (
            self._checkpoint()
            .execute(
                """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN fetched_at >= ? THEN 1 ELSE 0 END) AS recent,
                   MAX(fetched_at) AS latest
            FROM raw_artifacts
            WHERE provider='srct' AND dataset='match_detail_prematch'
              AND key LIKE '%@pre-%'
            """,
                (since_iso,),
            )
            .fetchone()
        )
        if row is None or row["total"] == 0:
            return {"total": 0, "recent": 0, "latest_fetched_at": None}
        return {
            "total": int(row["total"]),
            "recent": int(row["recent"] or 0),
            "latest_fetched_at": str(row["latest"]) if row["latest"] else None,
        }

    def remat_state(self) -> dict[str, object] | None:
        """增量物化状态行（无行=从未跑过，调用方走全量兜底）。"""
        row = (
            self._checkpoint()
            .execute("SELECT * FROM srct_remat_state WHERE id = 1")
            .fetchone()
        )
        return None if row is None else dict(row)

    def raw_artifact_count_between(self, provider: str, start: str, end: str) -> int:
        """
        [start, end) 内某 provider 新落库的 raw 工件数。

        Odds API 外呼的独立对账口径（与 credit 预留行并读）。
        """
        row = (
            self._checkpoint()
            .execute(
                """
            SELECT count(*) FROM raw_artifacts
            WHERE provider = ? AND fetched_at >= ? AND fetched_at < ?
            """,
                (provider, start, end),
            )
            .fetchone()
        )
        return int(row[0])

    def latest_raw_fetched_at(self) -> str | None:
        """语料树最新工件抓取时刻（晨检 36h 新鲜面；空树 None）。"""
        row = (
            self._checkpoint()
            .execute("SELECT MAX(fetched_at) FROM raw_artifacts")
            .fetchone()
        )
        return str(row[0]) if row and row[0] else None

    @staticmethod
    def extract_pending_repairs(
        state: Mapping[str, object] | None,
        *,
        provider: str,
        datasets: tuple[str, ...],
    ) -> tuple[dict[str, list[str]], int]:
        """
        从 remat_state 快照提取待增量消化的本地 raw→bronze 补写键及消费序号。

        仅纳入已登记在 ``datasets`` 的条目；``consumed_seq`` 取快照时刻的
        ``repair_seq``，保证运行期间并发追加的更高序号补写不会被尾步覆盖丢失。
        """
        if state is None:
            return {}, 0
        raw_seq = state.get("repair_seq", 0)
        consumed_seq = (
            int(raw_seq)
            if isinstance(raw_seq, int) and not isinstance(raw_seq, bool)
            else 0
        )
        wanted = frozenset(datasets)
        grouped: dict[str, list[str]] = {}
        seen: set[tuple[str, str]] = set()
        for item in _parse_pending_repairs(state.get("pending_repairs")):
            if item["provider"] != provider:
                continue
            ds = str(item["dataset"])
            key = str(item["key"])
            if ds in wanted and (ds, key) not in seen:
                seen.add((ds, key))
                grouped.setdefault(ds, []).append(key)
        return grouped, consumed_seq

    @staticmethod
    def _refresh_pending_repair_in_txn(
        conn: sqlite3.Connection,
        *,
        provider: str,
        dataset: str,
        key: str,
        replace_seq: int | None = None,
    ) -> int | None:
        """在调用方已持有的写事务内写入/刷新一条 pending_repairs 序号。"""
        row = conn.execute(
            "SELECT pending_repairs, repair_seq FROM srct_remat_state WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        items = [
            item
            for item in _parse_pending_repairs(row["pending_repairs"])
            if replace_seq is None or int(cast("int", item["seq"])) != replace_seq
        ]
        next_seq = int(row["repair_seq"] or 0) + 1
        items.append(
            {
                "seq": next_seq,
                "provider": provider,
                "dataset": dataset,
                "key": key,
            }
        )
        conn.execute(
            "UPDATE srct_remat_state SET pending_repairs = ?, repair_seq = ? "
            "WHERE id = 1",
            (json.dumps(items, ensure_ascii=False), next_seq),
        )
        return next_seq

    def record_bronze_repair(self, provider: str, dataset: str, key: str) -> int | None:
        """
        登记一次有 raw_artifacts 原件佐证的本地 Bronze 补写（如 @open 扩围补写）。

        前置不变量：``raw_artifacts`` 必须已存在 ``(provider, dataset, key)``，
        严禁无 raw 原件佐证的外部写入借此绕过 srct-remat 计数护栏。尚无
        ``srct_remat_state``（首轮全量前）时零动作返回 ``None``。
        """
        if not self.has(provider, dataset, key):
            msg = (
                "record_bronze_repair requires existing raw_artifacts row: "
                f"{provider}/{dataset}/{key}"
            )
            raise ValueError(msg)
        conn = self._checkpoint()
        conn.execute("BEGIN IMMEDIATE")
        try:
            next_seq = self._refresh_pending_repair_in_txn(
                conn, provider=provider, dataset=dataset, key=key
            )
            if next_seq is None:
                conn.rollback()
                return None
            conn.commit()
            return next_seq
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            raise

    def upsert_remat_state(
        self,
        watermark: str,
        last_rowid: int,
        bronze_sid_counts: str,
        *,
        consumed_repair_seq: int | None = None,
    ) -> None:
        """
        覆写增量物化状态（单行；仅在整轮成功后调用——失败不推进水位）。

        ``consumed_repair_seq`` 非空时仅裁剪 ``seq <= consumed_repair_seq`` 的已消化
        补写项，保留本轮运行期间并发追加的新补写项供下一轮增量触及。
        """
        conn = self._checkpoint()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT pending_repairs, repair_seq FROM srct_remat_state WHERE id = 1"
            ).fetchone()
            if row is None:
                remaining_json = "[]"
                cur_seq = 0
            else:
                cur_seq = int(row["repair_seq"] or 0)
                cutoff = cur_seq if consumed_repair_seq is None else consumed_repair_seq
                remaining = [
                    item
                    for item in _parse_pending_repairs(row["pending_repairs"])
                    if int(cast("int", item["seq"])) > cutoff
                ]
                remaining_json = json.dumps(remaining, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO srct_remat_state
                    (id, watermark, last_rowid, bronze_sid_counts, updated_at,
                     pending_repairs, repair_seq)
                VALUES (1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    watermark=excluded.watermark,
                    last_rowid=excluded.last_rowid,
                    bronze_sid_counts=excluded.bronze_sid_counts,
                    updated_at=excluded.updated_at,
                    pending_repairs=excluded.pending_repairs,
                    repair_seq=excluded.repair_seq
                """,
                (
                    watermark,
                    last_rowid,
                    bronze_sid_counts,
                    utc_now_iso(),
                    remaining_json,
                    cur_seq,
                ),
            )
            conn.commit()
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            raise

    def try_acquire_remat_lock(
        self, *, stale_after_seconds: float, run_token: str
    ) -> dict[str, object] | None:
        """
        Remat 互斥锁：空闲/可夺取则持锁并返回 None，占用返回持锁行。

        原子性（boundary-hardening 票 02，P1-2）：检查+写入同在一条
        BEGIN IMMEDIATE 短事务内——SELECT 与 UPSERT 分离时两个连接可
        同时读到无锁并双双获锁。run_token=本轮身份，release 匹配才删。
        fail-closed：锁表读写异常向上抛——锁态未知不放行。

        夺取判据（票 11）：时龄超 ``stale_after_seconds``（天花板须大于
        全量实测时长）之外，持锁 pid 已死或 pid 已被复用（create_time
        晚于锁行）也立即夺取——OOM SIGKILL 留驻的死锁行不再空等 6h。
        每次夺取（含时龄路径）同事务写 srct_remat_lock_takeovers 审计行
        （谁/何时/旧值/原因）。pid 活着且先于锁行创建=持锁者本尊，仍按
        龄判：同秒 pid 复用的残余模糊交给时龄天花板兜底，不提前抢。
        """
        now = datetime.now(UTC)
        conn = self._checkpoint()
        # BEGIN IMMEDIATE 抢写锁（默认 5s busy 等待）；失败即向上抛（fail-closed）
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                """
                SELECT holder_pid, started_at, run_token
                FROM srct_remat_lock WHERE id = 1
                """
            ).fetchone()
            takeover_reason: str | None = None
            if row is not None and row["run_token"] != run_token:
                started = datetime.fromisoformat(str(row["started_at"]))
                if (now - started).total_seconds() > stale_after_seconds:
                    takeover_reason = "stale_age"
                else:
                    state = _lock_holder_state(int(row["holder_pid"]), started)
                    if state == "alive":
                        conn.rollback()
                        return dict(row)
                    takeover_reason = state  # dead_pid / foreign_pid 提前接管
            if takeover_reason is not None:  # 同 token 重取/首次获锁无旧值可审
                # reason 只在有旧行的分支置值——此处 row 必非 None
                old = cast("sqlite3.Row", row)
                conn.execute(
                    """
                    INSERT INTO srct_remat_lock_takeovers
                        (taken_at, new_holder_pid, new_holder_run_token,
                         old_holder_pid, old_started_at, old_run_token, reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now.isoformat(timespec="seconds"),
                        os.getpid(),
                        run_token,
                        int(old["holder_pid"]),
                        str(old["started_at"]),
                        old["run_token"],
                        takeover_reason,
                    ),
                )
            conn.execute(
                """
                INSERT INTO srct_remat_lock (id, holder_pid, started_at, run_token)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    holder_pid=excluded.holder_pid,
                    started_at=excluded.started_at,
                    run_token=excluded.run_token
                """,
                (os.getpid(), now.isoformat(timespec="seconds"), run_token),
            )
            conn.commit()
            return None
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass  # 回滚失败不掩盖原始异常
            raise

    def release_remat_lock(self, run_token: str) -> None:
        """
        释放本轮 remat 锁（幂等；调用方 finally 必达）。

        只删 run_token 匹配的行：过期夺取后迟到的旧持有者 release 删 0
        行，新持有者的锁不受影响（票 02）。
        """
        conn = self._checkpoint()
        conn.execute(
            "DELETE FROM srct_remat_lock WHERE id = 1 AND run_token = ?",
            (run_token,),
        )
        conn.commit()

    def live_sid_partitions(self) -> dict[str, tuple[str, str]]:
        """Live 锚定 sid → 末次发射分区（票 03 F2 迁出推导面）。"""
        rows = (
            self._checkpoint()
            .execute("SELECT sid, season, competition FROM srct_live_sid_partitions")
            .fetchall()
        )
        return {str(r["sid"]): (str(r["season"]), str(r["competition"])) for r in rows}

    def upsert_live_sid_partitions(
        self, partitions: dict[str, tuple[str, str]]
    ) -> None:
        """覆写 live 锚定 sid 的末次发射分区（成功轮后调用）。"""
        conn = self._checkpoint()
        conn.executemany(
            """
            INSERT INTO srct_live_sid_partitions (sid, season, competition, emitted_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(sid) DO UPDATE SET
                season=excluded.season, competition=excluded.competition,
                emitted_at=excluded.emitted_at
            """,
            [
                (sid, season, competition, utc_now_iso())
                for sid, (season, competition) in partitions.items()
            ],
        )
        conn.commit()
        self._checkpoint().commit()

    def guardian_state(self) -> dict[str, object]:
        """卫报语料游标状态（无行=初生默认：backfill 自 1999-01-01 起）。"""
        row = (
            self._checkpoint()
            .execute("SELECT * FROM guardian_sync_state WHERE id = 1")
            .fetchone()
        )
        if row is None:
            return {
                "phase": "backfill",
                "from_date": "1999-01-01",
                "to_date": "",
                "page": 1,
                "last_completed_date": None,
                "total_articles": 0,
                "boundary": None,
            }
        return dict(row)

    def upsert_guardian_state(self, row: Mapping[str, object]) -> None:
        """整行覆写游标状态（票 79；键集与 guardian_state 默认行一致）。"""
        columns = (
            "phase",
            "from_date",
            "to_date",
            "page",
            "last_completed_date",
            "total_articles",
            "boundary",
        )
        self._checkpoint().execute(
            # 列名来自模块常量，非用户输入
            "INSERT INTO guardian_sync_state (id,"  # noqa: S608
            + f"{','.join(columns)},updated_at)"
            + f" VALUES (1,{','.join('?' for _ in columns)},?)"
            + " ON CONFLICT(id) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in columns)
            + ",updated_at=excluded.updated_at",
            (*tuple(row.get(c) for c in columns), utc_now_iso()),
        )
        self._checkpoint().commit()

    def guardian_requests(self, day: str) -> int:
        """该 UTC 日已用请求数（预算闸门查询）。"""
        row = (
            self._checkpoint()
            .execute("SELECT requests FROM guardian_request_days WHERE day = ?", (day,))
            .fetchone()
        )
        return int(row["requests"]) if row else 0

    def increment_guardian_requests(self, day: str) -> int:
        """记账 +1 并返回当日新计数（404 也记 1，propline 同型）。"""
        cur = self._checkpoint().execute(
            """
            INSERT INTO guardian_request_days (day, requests) VALUES (?, 1)
            ON CONFLICT(day) DO UPDATE SET requests = requests + 1
            """,
            (day,),
        )
        self._checkpoint().commit()
        del cur
        return self.guardian_requests(day)

    # ---- 票 17 新闻 PIT 前向夜拍（游标 + 逐拍摘要） ----

    _NEWS_PIT_STATE_COLUMNS = (
        "window_from",
        "page",
        "last_full_day",
        "total_articles",
    )

    def news_pit_state(self) -> dict[str, object]:
        """夜拍游标（无行=初生默认：首拍窗由 seam_start 推导）。"""
        row = (
            self._checkpoint()
            .execute("SELECT * FROM news_pit_state WHERE id = 1")
            .fetchone()
        )
        if row is None:
            return {
                "window_from": "",
                "page": 1,
                "last_full_day": None,
                "total_articles": 0,
            }
        return dict(row)

    def upsert_news_pit_state(self, row: Mapping[str, object]) -> None:
        """整行覆写夜拍游标（键集与 news_pit_state 默认行一致）。"""
        columns = self._NEWS_PIT_STATE_COLUMNS
        self._checkpoint().execute(
            "INSERT INTO news_pit_state (id,"  # noqa: S608
            + f"{','.join(columns)},updated_at)"
            + f" VALUES (1,{','.join('?' for _ in columns)},?)"
            + " ON CONFLICT(id) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in columns)
            + ",updated_at=excluded.updated_at",
            (*tuple(row.get(c) for c in columns), utc_now_iso()),
        )
        self._checkpoint().commit()

    def record_news_pit_beat(self, row: Mapping[str, object]) -> None:
        """
        逐拍摘要落账（票 17；同夜重试按 beat_date 累加计数、最新状态覆盖）。

        window_from 合并在 Python 侧完成（独立复核 F4）：保最早**非空**值
        ——no_key 行窗起尚未推导为空串，SQL MIN 会把该夜窗起钉成空；
        计数累加（断点续拍的页/文章是同一夜的进度，不是新观测面）。
        """
        beat_date = str(row["beat_date"])
        conn = self._checkpoint()
        existing = conn.execute(
            "SELECT window_from FROM news_pit_beats WHERE beat_date = ?",
            (beat_date,),
        ).fetchone()
        merged = str(row["window_from"])
        if existing is not None:
            prior = str(existing["window_from"] or "")
            if not merged or (prior and prior < merged):
                merged = prior or merged
        conn.execute(
            """
            INSERT INTO news_pit_beats
                (beat_date, observed_at, window_from, window_to,
                 pages, requests, articles, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(beat_date) DO UPDATE SET
                observed_at = excluded.observed_at,
                window_from = excluded.window_from,
                window_to = excluded.window_to,
                pages = news_pit_beats.pages + excluded.pages,
                requests = news_pit_beats.requests + excluded.requests,
                articles = news_pit_beats.articles + excluded.articles,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (
                beat_date,
                str(row["observed_at"]),
                merged,
                str(row["window_to"]),
                int(cast("int", row["pages"])),
                int(cast("int", row["requests"])),
                int(cast("int", row["articles"])),
                str(row["status"]),
                utc_now_iso(),
            ),
        )
        conn.commit()

    def news_pit_beat(self, beat_date: str) -> dict[str, object] | None:
        """单拍摘要行（无=该夜未拍）。"""
        row = (
            self._checkpoint()
            .execute("SELECT * FROM news_pit_beats WHERE beat_date = ?", (beat_date,))
            .fetchone()
        )
        return dict(row) if row is not None else None

    def news_pit_beats(self, limit: int = 20) -> list[dict[str, object]]:
        """最近 N 夜拍摘要（新→旧；晨检/双轨报告数源）。"""
        rows = (
            self._checkpoint()
            .execute(
                "SELECT * FROM news_pit_beats ORDER BY beat_date DESC LIMIT ?", (limit,)
            )
            .fetchall()
        )
        return [dict(row) for row in rows]

    def news_pit_beat_dates(self) -> set[str]:
        """全部拍夜日期集（缺夜检测用；表 ≤1 行/夜，量级无害）。"""
        rows = (
            self._checkpoint()
            .execute("SELECT beat_date FROM news_pit_beats")
            .fetchall()
        )
        return {str(row["beat_date"]) for row in rows}

    # ---- U11 票 13：lottery.gov.cn 公告列表页周拍（薄面）----

    def record_lottery_gov_beat(self, row: Mapping[str, object]) -> None:
        """逐拍摘要落账（同日重试按 beat_date 累加请求计数、最新状态覆盖）。"""
        conn = self._checkpoint()
        conn.execute(
            """
            INSERT INTO lottery_gov_beats
                (beat_date, observed_at, requests, status,
                 new_entries, total_entries, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(beat_date) DO UPDATE SET
                observed_at = excluded.observed_at,
                requests = lottery_gov_beats.requests + excluded.requests,
                status = excluded.status,
                new_entries = lottery_gov_beats.new_entries + excluded.new_entries,
                total_entries = excluded.total_entries,
                updated_at = excluded.updated_at
            """,
            (
                str(row["beat_date"]),
                str(row["observed_at"]),
                int(cast("int", row["requests"])),
                str(row["status"]),
                int(cast("int", row["new_entries"])),
                int(cast("int", row["total_entries"])),
                utc_now_iso(),
            ),
        )
        conn.commit()

    def lottery_gov_beats(self, limit: int = 8) -> list[dict[str, object]]:
        """最近 N 拍摘要（新→旧；晨检缺周可见面数源）。"""
        rows = (
            self._checkpoint()
            .execute(
                "SELECT * FROM lottery_gov_beats ORDER BY beat_date DESC LIMIT ?",
                (limit,),
            )
            .fetchall()
        )
        return [dict(row) for row in rows]

    def lottery_gov_known_entries(self) -> set[str]:
        """已知条目键集（新条目 diff 的快照基线；表量级=公告存档条数，无害）。"""
        rows = (
            self._checkpoint().execute("SELECT entry_key FROM lottery_gov_entries")
        ).fetchall()
        return {str(row["entry_key"]) for row in rows}

    def insert_lottery_gov_entries(
        self, entries: Mapping[str, Mapping[str, object]], *, first_seen_at: str
    ) -> int:
        """条目账追加（INSERT OR IGNORE；返回新插入行数=拍内新条目数）。"""
        conn = self._checkpoint()
        before = conn.total_changes
        for key, entry in entries.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO lottery_gov_entries
                    (entry_key, title, publish_date, first_seen_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    key,
                    str(entry["title"]),
                    str(entry["publish_date"]) if entry.get("publish_date") else None,
                    first_seen_at,
                ),
            )
        conn.commit()
        return conn.total_changes - before

    def get_watermark(self, job_key: str) -> dict[str, object] | None:
        """读取单个调度作业的运行水位（未跑过返回 None）。"""
        row = (
            self._checkpoint()
            .execute(
                "SELECT * FROM dataset_watermarks WHERE job_key = ?",
                (job_key,),
            )
            .fetchone()
        )
        return dict(row) if row is not None else None

    def list_watermarks(self) -> dict[str, dict[str, object]]:
        """读取全部调度作业运行水位，键为 `job_key`。"""
        rows = self._checkpoint().execute("SELECT * FROM dataset_watermarks").fetchall()
        return {str(row["job_key"]): dict(row) for row in rows}

    def recover_orphaned_running_watermarks(
        self, *, recovered_at: str | None = None
    ) -> list[str]:
        """Mark stale `running` watermarks left by prior crashes as `interrupted`."""
        ts = recovered_at or utc_now_iso()
        conn = self._checkpoint()
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT job_key FROM dataset_watermarks WHERE last_status = 'running'"
            ).fetchall()
            keys = [str(row["job_key"]) for row in rows]
            if keys:
                conn.execute(
                    """
                    UPDATE dataset_watermarks
                    SET last_status = 'interrupted',
                        last_error = 'interrupted by prior process exit',
                        updated_at = ?
                    WHERE last_status = 'running'
                    """,
                    (ts,),
                )
            conn.commit()
            return keys
        except BaseException:
            conn.rollback()
            raise

    def record_job_start(self, job_key: str, *, started_at: str) -> None:
        """记录调度作业启动时刻（状态置 `running`）。"""
        conn = self._checkpoint()
        conn.execute(
            """
            INSERT INTO dataset_watermarks
                (job_key, last_started_at, last_status, updated_at)
            VALUES (?, ?, 'running', ?)
            ON CONFLICT(job_key) DO UPDATE SET
                last_started_at = excluded.last_started_at,
                last_status = 'running',
                updated_at = excluded.updated_at
            """,
            (job_key, started_at, utc_now_iso()),
        )
        conn.commit()

    def record_job_finish(
        self,
        job_key: str,
        *,
        status: str,
        finished_at: str,
        error: str | None = None,
        missed_runs_delta: int = 0,
    ) -> None:
        """记录调度作业结束状态；仅 `status == 'ok'` 推进 `last_succeeded_at`。"""
        conn = self._checkpoint()
        succeeded_at = finished_at if status == "ok" else None
        conn.execute(
            """
            INSERT INTO dataset_watermarks (
                job_key,
                last_succeeded_at,
                last_status,
                last_error,
                missed_runs,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_key) DO UPDATE SET
                last_succeeded_at = COALESCE(
                    excluded.last_succeeded_at, dataset_watermarks.last_succeeded_at
                ),
                last_status = excluded.last_status,
                last_error = excluded.last_error,
                missed_runs = dataset_watermarks.missed_runs + excluded.missed_runs,
                updated_at = excluded.updated_at
            """,
            (job_key, succeeded_at, status, error, missed_runs_delta, utc_now_iso()),
        )
        conn.commit()

    def __enter__(self) -> CorpusStore:
        """进入上下文时返回句柄（退出自动关闭 checkpoint 连接）。"""
        return self

    def __exit__(self, *_exc: object) -> None:
        """退出上下文时关闭 checkpoint 连接。"""
        self.close()

    def close(self) -> None:
        """关 checkpoint 连接（树文件保留）。"""
        if self._conn is not None:
            self._conn.close()
            self._conn = None
