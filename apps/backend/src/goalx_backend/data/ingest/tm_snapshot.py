"""
A1 dcaribou 冻结快照接入（feature-mining 票 08；族⑦身价轴基建）。

源 = transfermarkt-datasets 公开 R2 桶（CC0、免登录、无 WAF；已冻结：
终版数据至 2026-07-06，README/discussions/383）。八表 CSV.gz 直下 →
校验（行数窗 + 冻结日期精确核对 + 表头漂移守卫）→ 研究库 bronze 全量
替换落库（``tm_snap_*``，RESEARCH_MIGRATIONS v4）+ run 台账（append-only）。

红线：只采快照，不碰 TM 直连（profile 页/现值面归后续票）。

工程三件套（httpx + tenacity + limits）走 rate_limit.py 共享闸门
（tm_coach 同型）；R2 大文件流式落盘 + 边下边算 sha256。下载物按仓库
纪律放独立目录（``<downloads>/<table>/<table>.csv.gz``），loader 只接受
显式路径——脚本永不跑在档内。

冻结基准（2026-11-15 R2 直下实测，research/03 A1 段）：

=========================  ============  ====================  ============
表                          行数（窗）     日期列                 冻结日期
=========================  ============  ====================  ============
player_valuations           648000-672000  date                  2026-06-12
games                       87000-91000   date                  2026-07-06
appearances                 1850000-      date                  2026-06-28
                           1950000
game_lineups                3100000-      date                  2026-07-06
                           3260000
players                     49000-51500   date_of_birth          (DOB 域界)
competitions                62-68         —                     —
clubs                       780-830       —                     —
transfers                   170000-       transfer_date          —（含未来
                           182000                               租约，无冻结）
=========================  ============  ====================  ============

可重跑：sync_snapshot 对已存在且校验通过的档不重下（URL 失效时既有档
仍可整跑）；校验失败抛 SnapshotValidationError（表名+期望 vs 实得），
下载非 200 抛 SnapshotUrlError（URL+状态码）。
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from loguru import logger
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from goalx_backend.data.ingest.shell import CHROME_129_UA
from goalx_backend.db import utc_now_iso
from goalx_backend.errors import GoalxError
from goalx_backend.rate_limit import (
    RateSpec,
    SlidingWindowLimiter,
    default_limiter,
    throttle,
)

#: R2 公开桶（README 直下徽章同一 URL；CLI --base-url / 调参可覆盖）
DEFAULT_BASE_URL = "https://pub-e682421888d945d684bcae8890b0ec20.r2.dev/data"

PARSE_VERSION = "tm_snapshot_v1"

#: 礼貌限速：桶无 WAF，固定间距主导 + 滑窗加顶（rate_limit.py 语义）
REQUEST_GAP_SECONDS = 2.0
REQUEST_WINDOW = RateSpec.per_minute(30)
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_CAP_SECONDS = 60.0
DOWNLOAD_TIMEOUT = 120.0
_STREAM_CHUNK = 1 << 20  # 1 MiB
_LOAD_BATCH = 10_000
HTTP_OK = 200
HTTP_SERVER_ERROR = 500


class SnapshotUrlError(GoalxError):
    """下载 URL 失效/非 200（URL 与状态码入消息，可定位重下）。"""

    default_http_status = 400

    def __init__(self, url: str, status_code: int) -> None:
        self.url = url
        self.status_code = status_code
        super().__init__(
            f"快照下载失败: HTTP {status_code} {url}"
            + "（URL 失效或桶不可达；检查 README 徽章的最新下载地址）"
        )


class SnapshotValidationError(GoalxError):
    """校验失败（行数窗/冻结日期/表头漂移；含表名与期望 vs 实得）。"""

    default_http_status = 422


class _SnapshotTransientStatus(GoalxError):
    """5xx 瞬态（走 tenacity 重试；耗尽后折算 SnapshotUrlError）。"""

    default_http_status = 503

    def __init__(self, url: str, status_code: int) -> None:
        self.url = url
        self.status_code = status_code
        super().__init__(f"HTTP {status_code} {url}")


@dataclass(frozen=True)
class TableStat:
    """一张表的校验结果（run 台账 JSON 的原子单元）。"""

    table: str
    path: str
    sha256: str
    bytes: int
    rows: int
    min_date: str | None
    max_date: str | None


@dataclass(frozen=True)
class TableSpec:
    """
    校验规格：表头（序敏感）、行数窗、日期列、下界与冻结日（精确相等）。

    ``validate_table`` 可注入测试规格（微型 fixture 驱动单测）；缺省走
    ``_TABLE_SPECS`` 的冻结基线。
    """

    columns: tuple[str, ...]
    rows_window: tuple[int, int]
    date_column: str | None = None
    date_floor: str | None = None
    freeze_date: str | None = None  # 非空 = max(date) 必须精确等于（冻结核对）


#: 表头 = 2026-11-15 R2 档实测（列序敏感；上游改版即清晰失败）
_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "competitions": (
        "competition_id",
        "competition_code",
        "name",
        "sub_type",
        "type",
        "country_id",
        "country_name",
        "domestic_league_code",
        "confederation",
        "total_clubs",
        "url",
    ),
    "clubs": (
        "club_id",
        "club_code",
        "name",
        "domestic_competition_id",
        "total_market_value",
        "squad_size",
        "average_age",
        "foreigners_number",
        "foreigners_percentage",
        "national_team_players",
        "stadium_name",
        "stadium_seats",
        "net_transfer_record",
        "coach_name",
        "last_season",
        "filename",
        "url",
    ),
    "players": (
        "player_id",
        "first_name",
        "last_name",
        "name",
        "last_season",
        "current_club_id",
        "player_code",
        "country_of_birth",
        "city_of_birth",
        "country_of_citizenship",
        "date_of_birth",
        "sub_position",
        "position",
        "foot",
        "height_in_cm",
        "contract_expiration_date",
        "agent_name",
        "image_url",
        "international_caps",
        "international_goals",
        "current_national_team_id",
        "url",
        "current_club_domestic_competition_id",
        "current_club_name",
        "market_value_in_eur",
        "highest_market_value_in_eur",
    ),
    "player_valuations": (
        "player_id",
        "date",
        "market_value_in_eur",
        "current_club_name",
        "current_club_id",
        "player_club_domestic_competition_id",
    ),
    "games": (
        "game_id",
        "competition_id",
        "season",
        "round",
        "date",
        "home_club_id",
        "away_club_id",
        "home_club_goals",
        "away_club_goals",
        "home_club_position",
        "away_club_position",
        "home_club_manager_name",
        "away_club_manager_name",
        "stadium",
        "attendance",
        "referee",
        "url",
        "home_club_formation",
        "away_club_formation",
        "home_club_name",
        "away_club_name",
        "aggregate",
        "competition_type",
    ),
    "appearances": (
        "appearance_id",
        "game_id",
        "player_id",
        "player_club_id",
        "player_current_club_id",
        "date",
        "player_name",
        "competition_id",
        "yellow_cards",
        "red_cards",
        "goals",
        "assists",
        "minutes_played",
    ),
    "transfers": (
        "player_id",
        "transfer_date",
        "transfer_season",
        "from_club_id",
        "to_club_id",
        "from_club_name",
        "to_club_name",
        "transfer_fee",
        "market_value_in_eur",
        "player_name",
    ),
    "game_lineups": (
        "game_lineups_id",
        "date",
        "game_id",
        "player_id",
        "club_id",
        "player_name",
        "type",
        "position",
        "number",
        "team_captain",
    ),
}

#: 行数窗与冻结日期 = 2026-11-15 实测 ±安全边（冻结档重发布容忍、错档拦截）
_TABLE_SPECS: dict[str, TableSpec] = {
    "competitions": TableSpec(
        columns=_TABLE_COLUMNS["competitions"], rows_window=(62, 68)
    ),
    "clubs": TableSpec(columns=_TABLE_COLUMNS["clubs"], rows_window=(780, 830)),
    "players": TableSpec(
        columns=_TABLE_COLUMNS["players"],
        rows_window=(49_000, 51_500),
        date_column="date_of_birth",
        date_floor="1900-01-01",  # DOB 域界（非冻结语义）
    ),
    "player_valuations": TableSpec(
        columns=_TABLE_COLUMNS["player_valuations"],
        rows_window=(648_000, 672_000),
        date_column="date",
        date_floor="2000-01-01",
        freeze_date="2026-06-12",
    ),
    "games": TableSpec(
        columns=_TABLE_COLUMNS["games"],
        rows_window=(87_000, 91_000),
        date_column="date",
        date_floor="2000-01-01",
        freeze_date="2026-07-06",
    ),
    "appearances": TableSpec(
        columns=_TABLE_COLUMNS["appearances"],
        rows_window=(1_850_000, 1_950_000),
        date_column="date",
        date_floor="2010-01-01",
        freeze_date="2026-06-28",
    ),
    "transfers": TableSpec(
        columns=_TABLE_COLUMNS["transfers"],
        rows_window=(170_000, 182_000),
        date_column="transfer_date",
        date_floor="1990-01-01",  # 历史租约含未来日期（2030）：只设下界
    ),
    "game_lineups": TableSpec(
        columns=_TABLE_COLUMNS["game_lineups"],
        rows_window=(3_100_000, 3_260_000),
        date_column="date",
        date_floor="2010-01-01",
        freeze_date="2026-07-06",
    ),
}

SNAPSHOT_TABLES: tuple[str, ...] = tuple(sorted(_TABLE_SPECS))

#: bronze 计数 SQL（F1 一致性闸；表名字面量）
_BRONZE_COUNT_SQL: dict[str, str] = {
    "appearances": "SELECT COUNT(*) AS n FROM tm_snap_appearances",
    "clubs": "SELECT COUNT(*) AS n FROM tm_snap_clubs",
    "competitions": "SELECT COUNT(*) AS n FROM tm_snap_competitions",
    "game_lineups": "SELECT COUNT(*) AS n FROM tm_snap_game_lineups",
    "games": "SELECT COUNT(*) AS n FROM tm_snap_games",
    "player_valuations": "SELECT COUNT(*) AS n FROM tm_snap_player_valuations",
    "players": "SELECT COUNT(*) AS n FROM tm_snap_players",
    "transfers": "SELECT COUNT(*) AS n FROM tm_snap_transfers",
}

#: bronze 落库 SQL（研究库 v2；表名字面量——ADR-0008 静态归属审可见）
_BRONZE_DELETE_SQL: dict[str, str] = {
    "appearances": "DELETE FROM tm_snap_appearances",
    "clubs": "DELETE FROM tm_snap_clubs",
    "competitions": "DELETE FROM tm_snap_competitions",
    "game_lineups": "DELETE FROM tm_snap_game_lineups",
    "games": "DELETE FROM tm_snap_games",
    "player_valuations": "DELETE FROM tm_snap_player_valuations",
    "players": "DELETE FROM tm_snap_players",
    "transfers": "DELETE FROM tm_snap_transfers",
}
_BRONZE_INTO_SQL: dict[str, str] = {
    "appearances": "INSERT INTO tm_snap_appearances",
    "clubs": "INSERT INTO tm_snap_clubs",
    "competitions": "INSERT INTO tm_snap_competitions",
    "game_lineups": "INSERT INTO tm_snap_game_lineups",
    "games": "INSERT INTO tm_snap_games",
    "player_valuations": "INSERT INTO tm_snap_player_valuations",
    "players": "INSERT INTO tm_snap_players",
    "transfers": "INSERT INTO tm_snap_transfers",
}


def table_url(base_url: str, table: str) -> str:
    """表 → R2 直下 URL。"""
    return f"{base_url.rstrip('/')}/{table}.csv.gz"


def local_path(downloads_dir: Path, table: str) -> Path:
    """表 → 本地档路径（独立子目录，下载纪律）。"""
    return downloads_dir / table / f"{table}.csv.gz"


def _normalize_date(raw: str) -> str:
    """CSV 日期值（含时间后缀）→ ISO 日期前 10 位。"""
    return raw[:10]


@contextmanager
def _open_csv(path: Path) -> Generator[tuple[list[str], csv.DictReader[str]]]:
    """打开 gz CSV 流（上下文管理器）；返回 (表头, DictReader)。"""
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise SnapshotValidationError(f"{path.name}: 空档（无表头）")
        yield list(reader.fieldnames), reader


def _scan_dates(
    reader: csv.DictReader[str], date_column: str | None
) -> tuple[int, str | None, str | None]:
    """行数 + 日期列 min/max（日期列空 → 日期 None）。"""
    rows = 0
    min_date: str | None = None
    max_date: str | None = None
    for row in reader:
        rows += 1
        if date_column is None:
            continue
        raw = row.get(date_column) or ""
        if not raw:
            continue
        day = _normalize_date(raw)
        min_date = day if min_date is None or day < min_date else min_date
        max_date = day if max_date is None or day > max_date else max_date
    return rows, min_date, max_date


def _resolve_spec(table: str, spec: TableSpec | None) -> TableSpec:
    """规格缺省 = 冻结基线；未知表名命名失败。"""
    if spec is not None:
        return spec
    if table not in _TABLE_SPECS:
        msg = f"未知表 {table}；有效表: {', '.join(SNAPSHOT_TABLES)}"
        raise ValueError(msg)
    return _TABLE_SPECS[table]


def _sha256_of(path: Path) -> str:
    """整档 sha256（分块流式）。"""
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_STREAM_CHUNK), b""):
            sha.update(chunk)
    return sha.hexdigest()


def validate_table(
    table: str, path: Path, *, spec: TableSpec | None = None
) -> TableStat:
    """
    单表校验：表头序、行数窗、冻结日期精确核对。

    - 表头不匹配 → "columns" 错（上游改版/错档）；
    - 行数出窗 → "rows" 错（部分下载/重发布漂移）；
    - freeze_date 非空且 max(date) ≠ 冻结日 → 冻结核对错（URL 指向了
      非冻结基线的新档——需要人工重核基准，不得静默放行）。

    spec 缺省走冻结基线 ``_TABLE_SPECS``（微型 fixture 单测可注入规格）。
    """
    resolved = _resolve_spec(table, spec)
    sha = _sha256_of(path)
    with _open_csv(path) as (header, reader):
        if tuple(header) != resolved.columns:
            msg = (
                f"{table}: 表头漂移 columns 不符（期望 {len(resolved.columns)} 列 "
                f"{resolved.columns[:5]}...，实得 {len(header)} 列 "
                f"{tuple(header)[:5]}...）"
            )
            raise SnapshotValidationError(msg)
        rows, min_date, max_date = _scan_dates(reader, resolved.date_column)
    low, high = resolved.rows_window
    if not low <= rows <= high:
        raise SnapshotValidationError(
            f"{table}: rows {rows} 出窗 [{low}, {high}]"
            + "（部分下载或上游重发布——重下或重核基准）"
        )
    if resolved.date_column is not None:
        _check_date_bounds(table, resolved, min_date, max_date)
    return TableStat(
        table=table,
        path=str(path),
        sha256=sha,
        bytes=path.stat().st_size,
        rows=rows,
        min_date=min_date,
        max_date=max_date,
    )


def _check_date_bounds(
    table: str, spec: TableSpec, min_date: str | None, max_date: str | None
) -> None:
    """日期下界 + 冻结日精确核对（失败即清晰错误）。"""
    if spec.date_floor and (min_date is None or min_date < spec.date_floor):
        raise SnapshotValidationError(
            f"{table}: min date {min_date} 越下界 {spec.date_floor}"
        )
    if spec.freeze_date and max_date != spec.freeze_date:
        raise SnapshotValidationError(
            f"{table}: 冻结日期核对失败 freeze_date 期望 {spec.freeze_date}"
            + f" 实得 {max_date}（档与冻结基线不符——人工重核，不得静默放行）"
        )


def _retrying(sleeper: Callable[[float], None]) -> Retrying:
    """传输类失败指数退避（tm_coach 同型，reraise）。"""
    return Retrying(
        retry=retry_if_exception_type((httpx.TransportError, _SnapshotTransientStatus)),
        stop=stop_after_attempt(MAX_RETRIES + 1),
        wait=wait_exponential(
            multiplier=BACKOFF_BASE_SECONDS, exp_base=2, max=BACKOFF_CAP_SECONDS
        ),
        sleep=sleeper,
        reraise=True,
    )


def download_table(
    client: httpx.Client,
    *,
    table: str,
    dest_dir: Path,
    base_url: str = DEFAULT_BASE_URL,
    sleeper: Callable[[float], None] = time.sleep,
) -> Path:
    """
    流式下载一张表到独立子目录（先写临时名再原子更名）。

    sha256 由 validate_table 落库前统一计算入台账。
    三分支：4xx → SnapshotUrlError 立即失败（URL 失效是确定态，不重试）；
    5xx → tenacity 指数退避重试，耗尽后折算 SnapshotUrlError；
    传输类失败 → 同退避后 reraise。
    """
    if table not in _TABLE_SPECS:
        msg = f"未知表 {table}；有效表: {', '.join(SNAPSHOT_TABLES)}"
        raise ValueError(msg)
    url = table_url(base_url, table)
    target = dest_dir / table / f"{table}.csv.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".csv.gz.part")

    def gated() -> None:
        with client.stream(
            "GET",
            url,
            headers={"User-Agent": CHROME_129_UA},
            timeout=DOWNLOAD_TIMEOUT,
            follow_redirects=True,
        ) as response:
            if response.status_code != HTTP_OK:
                if response.status_code >= HTTP_SERVER_ERROR:
                    raise _SnapshotTransientStatus(url, response.status_code)
                raise SnapshotUrlError(url, response.status_code)
            with tmp.open("wb") as fh:
                for chunk in response.iter_bytes(_STREAM_CHUNK):
                    fh.write(chunk)

    try:
        _retrying(sleeper)(gated)
    except _SnapshotTransientStatus as exc:
        raise SnapshotUrlError(exc.url, exc.status_code) from exc
    tmp.replace(target)
    return target


def load_bronze(
    conn: sqlite3.Connection, stats: Mapping[str, TableStat]
) -> dict[str, int]:
    """
    校验过的表 → 研究库 bronze（全量替换：DELETE + 整装，逐表一事务）。

    列序取自档头（校验已守卫漂移）；空串 → NULL（SQLite 亲和列不存 ''）；
    日期列归一为 ISO 日期。返回逐表落库行数。
    """
    written: dict[str, int] = {}
    for table in sorted(stats):
        date_column = _TABLE_SPECS[table].date_column
        count = 0
        conn.execute(_BRONZE_DELETE_SQL[table])
        with _open_csv(Path(stats[table].path)) as (header, reader):
            placeholders = ", ".join("?" for _ in header)
            columns_sql = ", ".join(f'"{c}"' for c in header)
            insert_sql = (
                f"{_BRONZE_INTO_SQL[table]} ({columns_sql}) VALUES ({placeholders})"
            )
            batch: list[tuple[Any, ...]] = []
            for row in reader:
                values: list[Any] = []
                for column in header:
                    raw = row.get(column)
                    if raw is None or raw == "":
                        values.append(None)
                    elif column == date_column:
                        values.append(_normalize_date(raw))
                    else:
                        values.append(raw)
                batch.append(tuple(values))
                if len(batch) >= _LOAD_BATCH:
                    conn.executemany(insert_sql, batch)
                    count += len(batch)
                    batch = []
            if batch:
                conn.executemany(insert_sql, batch)
                count += len(batch)
        conn.commit()
        written[table] = count
        logger.info("tm_snapshot bronze {}: {} rows", table, count)
    return written


def record_run(
    conn: sqlite3.Connection,
    *,
    base_url: str,
    stats: Mapping[str, TableStat],
    written: Mapping[str, int] | None = None,
) -> int:
    """写一次同步的台账行（append-only；tables 列含逐表校验与落库数）。"""
    payload = {
        stat.table: {
            "sha256": stat.sha256,
            "bytes": stat.bytes,
            "rows": stat.rows,
            "min_date": stat.min_date,
            "max_date": stat.max_date,
            "written": (written or {}).get(stat.table),
        }
        for stat in stats.values()
    }
    cur = conn.execute(
        """
        INSERT INTO tm_snap_runs (observed_at, base_url, status, tables, created_at)
        VALUES (?, ?, 'validated', ?, ?)
        """,
        (
            utc_now_iso(),
            base_url,
            json.dumps(payload, ensure_ascii=False),
            utc_now_iso(),
        ),
    )
    if not cur.lastrowid:
        raise RuntimeError("tm_snap_runs INSERT 未产生 rowid")
    return int(cur.lastrowid)


def latest_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """最近一次同步台账（无历史返回 None）。"""
    return conn.execute(
        "SELECT * FROM tm_snap_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()


def require_validated_bronze(conn: sqlite3.Connection) -> None:
    """
    Bronze 面一致性闸（correctness F1）：桥建等消费前的 fail-loud 检查。

    load_bronze 逐表 commit（断点续跑设计）——中断留下「新/旧混合面」且
    不写台账行。本闸要求：最新台账为 validated、覆盖全部八表、逐表
    written == bronze COUNT(*)。任一不满足即 RuntimeError 拒绝（先
    ``tm-snapshot-sync`` 重建整面）。
    """
    run = latest_run(conn)
    if run is None or run["status"] != "validated":
        raise RuntimeError(
            "tm_snap bronze 面未过闸：无 validated run 台账——先 tm-snapshot-sync"
        )
    payload: dict[str, dict[str, Any]] = dict(json.loads(run["tables"]))
    problems: list[str] = []
    for table in SNAPSHOT_TABLES:
        entry = payload.get(table) or {}
        written = entry.get("written")
        if written is None:
            problems.append(f"{table}: 台账缺行")
            continue
        row = conn.execute(_BRONZE_COUNT_SQL[table]).fetchone()
        actual = int(row["n"]) if row is not None else -1
        if actual != int(written):
            problems.append(
                f"{table}: 台账 written={written} != bronze 行数={actual}"
                + "（部分落库的混合面）"
            )
    if problems:
        raise RuntimeError(
            "tm_snap bronze 面未过闸（混合面/缺表）："
            + "; ".join(problems)
            + "——重跑 tm-snapshot-sync 重建整面"
        )


def sync_snapshot(
    conn: sqlite3.Connection,
    *,
    downloads_dir: Path,
    base_url: str = DEFAULT_BASE_URL,
    tables: tuple[str, ...] = SNAPSHOT_TABLES,
    client: httpx.Client | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    limiter: SlidingWindowLimiter | None = None,
) -> dict[str, Any]:
    """
    编排入口：逐表（已存在且校验过 → 复用；否则下载→校验）→ bronze → 台账。

    校验失败在落库前 raise（半程下载档不入库）；下载档已存在且校验通过
    时零网络请求（断点/离线重跑）。
    """
    limiter = limiter or default_limiter()
    owned_client = client is None
    http = client or httpx.Client()
    stats: dict[str, TableStat] = {}
    try:
        for table in tables:
            target = local_path(downloads_dir, table)
            if target.exists():
                try:
                    stats[table] = validate_table(table, target)
                    continue
                except (SnapshotValidationError, OSError) as exc:
                    # OSError 覆盖 gzip 损坏档（BadGzipFile）——不硬崩，重下
                    logger.warning(
                        "tm_snapshot {} 既有档校验失败，重下: {}", table, exc
                    )
            if client is None:
                throttle(limiter, REQUEST_WINDOW, sleeper)
            download_table(
                http,
                table=table,
                dest_dir=downloads_dir,
                base_url=base_url,
                sleeper=sleeper,
            )
            sleeper(REQUEST_GAP_SECONDS)
            stats[table] = validate_table(table, target)
        written = load_bronze(conn, stats)
        run_id = record_run(conn, base_url=base_url, stats=stats, written=written)
        conn.commit()
    finally:
        if owned_client:
            http.close()
    return {"run_id": run_id, "tables": {t: s.rows for t, s in stats.items()}}
