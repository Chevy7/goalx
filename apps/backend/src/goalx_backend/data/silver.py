"""
Silver builder 内核（deepen-20260928 票 05）：语料 silver 层的共同实现面。

各 builder（srct_silver / srct_odds / srct_market / jc_silver / elo_silver /
archive_538）的共同件一处住所：分区与整文件 parquet 原子写、幂等重建清理、
事件流去重核 keep_value_changes（A→B→A 保留/同值心跳丢弃/不可解时间跳行
——jc sp_change_event 与 srct odds_change_event 两表一份语义）、bronze
选取迭代（账本/载荷遍）、数值与赛季工具、数据集 meta。

磁盘布局唯一落点是 CorpusStore.silver_path()/raw_dir()（本模块只做写与
选，不拼路径）。bronze 选取的 provider/版本由调用方注入——本模块在
data 层，不 import data.ingest（层序见 pyproject importlinter）。

pyarrow 无官方 stub（srct_silver/jc_silver/elo_silver 同先例）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Protocol

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
import pyarrow as pa
import pyarrow.parquet as pq

from goalx_backend.data.corpus_store import CorpusStore

# guardian/news_event 事件行 pit_group 值域（caliber-loop 票 02）：
# strict_pit=lastModified 早于开球（版本可证）；unproven=晚于/缺失。
# 常量住本模块=data 层公共叶（evaluation 报告侧与 data.ingest 写侧共用值域）。
PIT_STRICT = "strict_pit"
PIT_UNPROVEN = "unproven"
PIT_UNMARKED = "unmarked"  # legacy 行无版本标记（票 02 前 v1 数据；报告侧单列）

# 不可解时间的排序垫底值（随后按 bad_time 跳行，序不影响结果）
UNSORTABLE_MS = 1 << 62

# 赛季 8 月界（srct_silver/elo_silver 同界）
SEASON_START_MONTH = 8
FIRST_MATERIALIZED_AT_COL = "first_materialized_at"
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)

BitemporalStatus = Literal[
    "visible",
    "legacy_unrecorded",
    "post_cutoff_observed",
    "post_cutoff_materialized",
    "invalid_timestamp",
]


def normalize_bitemporal_key_value(value: object) -> object:
    """Normalize pyarrow UTC datetimes to exact integer epoch ms for key matching."""
    if isinstance(value, datetime):
        dt = (
            value.astimezone(UTC)
            if value.tzinfo is not None
            else value.replace(tzinfo=UTC)
        )
        delta = dt - _EPOCH_UTC
        return (
            delta.days * 86_400_000
            + delta.seconds * 1_000
            + delta.microseconds // 1_000
        )
    return value


def _parse_utc_instant(value: object) -> datetime | None:
    """Parse tz-aware datetime or ISO-8601 string to UTC; reject naive/invalid."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(UTC)


def read_first_materialized_map(
    parquet_path: Path, key_columns: Sequence[str]
) -> dict[tuple[object, ...], str]:
    """
    Read existing ``first_materialized_at`` stamps keyed by ``key_columns``.

    Returns ``{}`` when the shard or column does not exist (legacy shard) —
    never fabricates a timestamp from ``observed_at`` or rebuild time.
    """
    if not key_columns or not parquet_path.is_file():
        return {}
    try:
        schema = pq.read_schema(parquet_path)
        if FIRST_MATERIALIZED_AT_COL not in schema.names:
            return {}
        if any(col not in schema.names for col in key_columns):
            return {}
        table = pq.read_table(
            parquet_path, columns=[*key_columns, FIRST_MATERIALIZED_AT_COL]
        )
    except (OSError, pa.ArrowInvalid):
        return {}
    out: dict[tuple[object, ...], str] = {}
    for row in table.to_pylist():
        stamp = row.get(FIRST_MATERIALIZED_AT_COL)
        if stamp is None:
            continue
        key = tuple(normalize_bitemporal_key_value(row.get(col)) for col in key_columns)
        stamp_str = str(stamp)
        # Preserve earliest recorded materialization stamp if duplicate keys exist.
        prev = out.get(key)
        if prev is None or stamp_str < prev:
            out[key] = stamp_str
    return out


def classify_bitemporal_visibility(
    observed_at: object,
    first_materialized_at: object,
    cutoff: object,
) -> BitemporalStatus:
    """
    Classify bi-temporal point-in-time visibility at ``cutoff``.

    Explicitly separates ``first_materialized_at is None`` (``legacy_unrecorded``)
    from post-cutoff materializations (``post_cutoff_materialized``).
    """
    cutoff_dt = _parse_utc_instant(cutoff)
    if cutoff_dt is None:
        return "invalid_timestamp"
    if first_materialized_at is None:
        return "legacy_unrecorded"
    obs_dt = _parse_utc_instant(observed_at)
    mat_dt = _parse_utc_instant(first_materialized_at)
    if obs_dt is None or mat_dt is None:
        return "invalid_timestamp"
    if obs_dt > cutoff_dt:
        return "post_cutoff_observed"
    if mat_dt > cutoff_dt:
        return "post_cutoff_materialized"
    return "visible"


def is_bitemporal_visible(
    observed_at: object,
    first_materialized_at: object,
    cutoff: object,
) -> bool:
    """Return True iff ``observed_at <= cutoff AND first_materialized_at <= cutoff``."""
    return (
        classify_bitemporal_visibility(observed_at, first_materialized_at, cutoff)
        == "visible"
    )


def filter_bitemporal_rows(
    rows: Iterable[Mapping[str, object]],
    cutoff: object,
    *,
    observed_col: str = "observed_at",
    materialized_col: str = FIRST_MATERIALIZED_AT_COL,
) -> list[dict[str, object]]:
    """Return rows strictly visible under bi-temporal cutoff semantics."""
    return [
        dict(row)
        for row in rows
        if is_bitemporal_visible(
            row.get(observed_col), row.get(materialized_col), cutoff
        )
    ]


class KeepCounters(Protocol):
    """keep_value_changes 的记账面（bad_time_rows/heartbeat_dropped 两计数）。"""

    bad_time_rows: int
    heartbeat_dropped: int


def keep_value_changes[R](
    rows: list[R],
    report: KeepCounters,
    *,
    time_of: Callable[[R], int | None],
    order_of: Callable[[R], int],
    value_of: Callable[[R], tuple[object, ...]],
    account_row: Callable[[R], None] | None = None,
) -> list[R]:
    """
    事件流去重核（两表一份语义）：值组与上一保留行全等的行丢弃。

    按 (published_ms, source_order) 升序（不可解时间垫底），A→B→A 保留、
    首条自然保留、末条同值心跳丢弃；不可解时间行不落事件（bad_time 记账）。
    account_row 对每个可解时间行调用（含随后被心跳丢弃的行——行级坏值
    口径由调用方注入；jc 形态无此面则缺省不调）。
    """

    def _sort_key(row: R) -> tuple[int, int]:
        published = time_of(row)
        return (
            published if published is not None else UNSORTABLE_MS,
            order_of(row),
        )

    rows.sort(key=_sort_key)
    kept: list[R] = []
    last_values: tuple[object, ...] | None = None
    for row in rows:
        if time_of(row) is None:
            report.bad_time_rows += 1
            continue
        if account_row is not None:
            account_row(row)
        values = value_of(row)
        if values == last_values:
            report.heartbeat_dropped += 1
            continue
        last_values = values
        kept.append(row)
    return kept


def season_of(kickoff: datetime) -> str:
    """开球 → 赛季键（8 月界切，目录名安全形 "2025-26"）。"""
    year = kickoff.year if kickoff.month >= SEASON_START_MONTH else kickoff.year - 1
    return f"{year}-{(year + 1) % 100:02d}"


def season_of_kickoff_or_day(kickoff: datetime | None, day: str) -> str:
    """开球缺行退业务日的季轴（srct_silver 目录构建与桥装载共用，防漂移）。"""
    if kickoff is not None:
        return season_of(kickoff)
    fallback = date.fromisoformat(day)
    return season_of(datetime(fallback.year, fallback.month, fallback.day))


def to_float(value: object) -> float | None:
    """数值化容错（贴源串/数值均可；失败 None）。"""
    if value is None:
        return None
    try:
        return float(str(value))
    except ValueError:
        return None


def tmp_name() -> str:
    """Parquet tmp 名（掺 pid：08:10 定拍与人工全量并发时不共用 tmp 交错撕裂）。"""
    return f"data.parquet.{os.getpid()}.tmp"


def write_partition(
    part: Path, rows: list[dict[str, object]], schema: pa.Schema
) -> None:
    """一分区一 parquet 文件（tmp 原子替换；排序已在上游统一完成）。"""
    part.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=schema)
    tmp = part / tmp_name()
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(part / "data.parquet")


def write_dataset_file(
    root: Path, rows: list[dict[str, object]], schema: pa.Schema
) -> None:
    """整数据集一 parquet（tmp 原子替换；单文件数据集共用舞步）。"""
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / tmp_name()
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), tmp, compression="zstd")
    tmp.replace(root / "data.parquet")


class StreamingDatasetFile:
    """单文件 Parquet 流式写入器（分批落行组，关闭时原子替换）。"""

    def __init__(
        self,
        root: Path,
        schema: pa.Schema,
        chunk_rows: int = 20_000,
        *,
        first_materialized_at: str | None = None,
        stamp_key_columns: Sequence[str] = (),
    ) -> None:
        self._root = root
        self._schema = schema
        self._chunk_rows = max(1, chunk_rows)
        self._tmp = root / tmp_name()
        self._buffer: list[dict[str, object]] = []
        self._writer: pq.ParquetWriter | None = None
        self._rows_written = 0
        self._first_materialized_at = first_materialized_at
        self._stamp_key_columns = tuple(stamp_key_columns)
        self._existing_stamps: dict[tuple[object, ...], str] | None = None

    def _stamp_row(self, row: dict[str, object]) -> None:
        if self._first_materialized_at is None:
            return
        if row.get(FIRST_MATERIALIZED_AT_COL) is not None:
            return
        if self._existing_stamps is None:
            self._existing_stamps = read_first_materialized_map(
                self._root / "data.parquet", self._stamp_key_columns
            )
        if self._stamp_key_columns:
            key = tuple(
                normalize_bitemporal_key_value(row.get(col))
                for col in self._stamp_key_columns
            )
            row[FIRST_MATERIALIZED_AT_COL] = self._existing_stamps.get(
                key, self._first_materialized_at
            )
        else:
            row[FIRST_MATERIALIZED_AT_COL] = self._first_materialized_at

    def append(self, row: Mapping[str, object]) -> None:
        """追加一行；缓冲区满 ``chunk_rows`` 自动落一个 row group。"""
        entry = dict(row)
        self._stamp_row(entry)
        self._buffer.append(entry)
        if len(self._buffer) >= self._chunk_rows:
            self._flush()

    def extend(self, rows: Iterable[Mapping[str, object]]) -> None:
        """批量追加多行。"""
        for row in rows:
            self.append(row)

    def _ensure_writer(self) -> pq.ParquetWriter:
        if self._writer is None:
            self._root.mkdir(parents=True, exist_ok=True)
            self._writer = pq.ParquetWriter(self._tmp, self._schema, compression="zstd")
        return self._writer

    def _flush(self) -> None:
        if not self._buffer:
            return
        writer = self._ensure_writer()
        writer.write_table(pa.Table.from_pylist(self._buffer, schema=self._schema))
        self._rows_written += len(self._buffer)
        self._buffer.clear()

    def close(self) -> int:
        """冲缓冲、关句柄并原子替换 ``data.parquet``，返回总行数。"""
        try:
            self._flush()
            writer = self._ensure_writer()
            if self._rows_written == 0:
                writer.write_table(pa.Table.from_pylist([], schema=self._schema))
            writer.close()
            self._writer = None
            self._tmp.replace(self._root / "data.parquet")
            return self._rows_written
        except BaseException:
            self.abort()
            raise

    def abort(self) -> None:
        """尽力关句柄并删除本轮临时文件（正式文件零触碰）。"""
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
            self._writer = None
        with contextlib.suppress(OSError):
            self._tmp.unlink(missing_ok=True)
        self._buffer.clear()


def delete_partition_dir(part: Path) -> bool:
    """
    删一个分区目录（文件清空→rmdir；父季目录随空收走）。

    remove_stale 与增量触及集定向清理（票 11 srct_remat）共用的删除核。
    返回是否实际删除（目录不存在=幂等 False）。
    """
    if not part.exists():
        return False
    for file in part.iterdir():
        file.unlink()
    part.rmdir()
    season_dir = part.parent
    if season_dir.is_dir() and not any(season_dir.iterdir()):
        season_dir.rmdir()
    return True


def remove_stale(root: Path, target: set[Path]) -> int:
    """删除不在目标集里的旧分区（重建幂等的清理半边；silver 各数据集共用）。"""
    removed = 0
    if not root.exists():
        return removed
    for season_dir in sorted(root.iterdir()):
        if not season_dir.is_dir():
            continue  # _meta.json 等文件不动
        for part in sorted(season_dir.iterdir()):
            if part.is_dir() and part not in target and delete_partition_dir(part):
                removed += 1
        if season_dir.is_dir() and not any(season_dir.iterdir()):
            season_dir.rmdir()
    return removed


def write_dataset_meta(root: Path, meta: dict[str, object]) -> None:
    """数据集 _meta.json（空语料也要落——建库即审计；silver 各数据集共用）。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def read_dataset_meta(root: Path) -> dict[str, object]:
    """
    数据集 ``_meta.json`` 的零依赖读口（缺席/坏体/非对象体=空 dict，如实入档）。

    与 write_dataset_meta 成对，住本叶子（零 ingest 依赖）：evaluation 等
    importlinter 分层在 data.ingest 之下的消费面经此读 silver/gold 数据集的
    版本戳——data/publications.dataset_meta 同义但传递依赖 ingest，对下层不可达。
    """
    try:
        meta: object = json.loads((root / "_meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(meta, dict):
        return {}
    return {str(key): value for key, value in meta.items()}


def parquet_num_rows(parquet_path: Path) -> int:
    """无锁读取单文件 Parquet footer 总行数（缺席或损坏返回 0）。"""
    if not parquet_path.is_file():
        return 0
    try:
        return int(pq.read_metadata(parquet_path).num_rows)
    except (OSError, pa.ArrowInvalid):
        return 0


def read_parquet_sid_scores(
    parquet_path: Path, sids: Collection[str]
) -> dict[str, tuple[int, int]]:
    """无锁点查单文件 Parquet 中指定 sid 集的非空 (home_goals, away_goals)。"""
    target = sorted({str(s) for s in sids if s})
    if not target or not parquet_path.is_file():
        return {}
    try:
        table = pq.read_table(
            parquet_path,
            columns=["sid", "home_goals", "away_goals"],
            filters=[("sid", "in", target)],
        )
    except (OSError, pa.ArrowInvalid):
        return {}
    out: dict[str, tuple[int, int]] = {}
    for row in table.to_pylist():
        sid = row.get("sid")
        hg = row.get("home_goals")
        ag = row.get("away_goals")
        if sid is not None and hg is not None and ag is not None:
            out[str(sid)] = (int(hg), int(ag))
    return out


def dataset_digest(root: Path) -> str:
    """
    数据集 parquet 摘要。

    排序遍 ``**/data.parquet`` 相对路径+字节入 sha256（16 hex）；gate⑤
    报告与 gold _meta 钉输入共用一份（跨次比对 = 重建幂等佐证）。
    """
    sha = hashlib.sha256()
    for part in sorted(root.glob("**/data.parquet")) if root.exists() else []:
        sha.update(part.relative_to(root).as_posix().encode())
        sha.update(part.read_bytes())
    return sha.hexdigest()[:16]


def latest_bronze_rows(
    store: CorpusStore, provider: str, dataset: str, version: str
) -> dict[str, dict[str, object]]:
    """
    指定解析器版本的 bronze 行，key→最新（append-only 后行胜出）。

    silver builder 共用的选取口径：重复抓取选一份轨迹、旧 parser_version
    行一律不可见。**全量物化**——仅限有界数据集（15.5K 行级）；odds/
    handicap 大数据集走 latest_bronze_ledger + 流式遍。
    """
    latest: dict[str, dict[str, object]] = {}
    for line in store.iter_bronze_lines(provider, dataset):
        row = json.loads(line)
        if row.get("parser_version") != version:
            continue
        latest[str(row["sid"])] = row
    return latest


def latest_bronze_ledger(
    store: CorpusStore, provider: str, dataset: str, version: str
) -> dict[str, int]:
    """
    选轨信封账本：sid → 选中行号。

    选取口径与 latest_bronze_rows 全同（指定 parser_version、后行胜出）
    但零物化——流式过 bronze 只留每 sid 一个行号，载荷逐行即弃；内存=
    每 sid 一条 int，与语料总量无关。载荷遍按行号精确命中选中行。
    """
    ledger: dict[str, int] = {}
    for lineno, line in enumerate(store.iter_bronze_lines(provider, dataset)):
        found = _ENVELOPE_PREFIX_RE.match(line)
        if found is not None:
            if (
                found.group("provider") != provider
                or found.group("dataset") != dataset
                or found.group("version") != version
            ):
                continue
            ledger[found.group("sid")] = lineno
            continue
        row = json.loads(line)
        if row.get("parser_version") == version and row.get("sid") is not None:
            ledger[str(row["sid"])] = lineno
    return ledger


# 信封前缀形状（append_bronze 的 json.dumps 定键序输出）：sid 与
# parser_version 都在 payload 之前——前缀命中即可零 json.loads 判行归属，
# GB 级 bronze 增量扫描只解析命中行（票 11；实测 odds_1x2d 全 json.loads
# 遍 ~5 分钟 vs 前缀扫描 ~1 分钟）。格式漂移（键序变动）自动落 json.loads
# 慢路径，正确性不依赖序列化形状。
_ENVELOPE_PREFIX_RE = re.compile(
    r'^\{"provider": "(?P<provider>[^"]*)", "dataset": "(?P<dataset>[^"]*)", '
    + r'"sid": "(?P<sid>[^"]*)", "fetched_at": "[^"]*", '
    + r'"parser_version": "(?P<version>[^"]*)"'
)


def latest_bronze_ledger_filtered(
    store: CorpusStore,
    provider: str,
    dataset: str,
    version: str,
    wanted: set[str],
) -> dict[str, int]:
    """
    过滤版选轨账本：仅 wanted 中 sid 进账本（后行胜出语义不变）。

    与 latest_bronze_ledger 的唯一差异=非目标行零 json.loads——前缀正则判
    (provider, dataset, sid, version)，四处任一不符（或 wanted 不含）即跳过；
    前缀不匹配的行落 json.loads 慢路径兜底（未来键序漂移只慢不错）。
    """
    ledger: dict[str, int] = {}
    for lineno, line in enumerate(store.iter_bronze_lines(provider, dataset)):
        found = _ENVELOPE_PREFIX_RE.match(line)
        if found is not None:
            if (
                found.group("provider") != provider
                or found.group("dataset") != dataset
                or found.group("version") != version
                or found.group("sid") not in wanted
            ):
                continue
            ledger[found.group("sid")] = lineno
            continue
        row = json.loads(line)  # 慢路径：键序/格式漂移行
        if row.get("parser_version") == version and str(row.get("sid")) in wanted:
            ledger[str(row["sid"])] = lineno
    return ledger


def iter_bronze_envelopes_for_sids(
    store: CorpusStore,
    provider: str,
    dataset: str,
    version: str,
    wanted: set[str],
) -> Iterator[dict[str, object]]:
    """
    Wanted sid 集的 bronze 信封流（文件序=抓取序；票 05 批量重放源）。

    单遍全文件扫（GB 级 ~10s 量级）：调用方一次请求集全摊销——内存由
    调用方按需持有（流式逐信封 yield，不攒整表）。前缀正则判行归属
    （同账本扫描口径），不匹配行落 json.loads 慢路径。
    """
    for line in store.iter_bronze_lines(provider, dataset):
        matched = _ENVELOPE_PREFIX_RE.match(line)
        if matched is not None:
            if (
                matched.group("provider") == provider
                and matched.group("dataset") == dataset
                and matched.group("version") == version
                and matched.group("sid") in wanted
            ):
                yield json.loads(line)
            continue
        row = json.loads(line)  # 慢路径：键序/格式漂移行
        if row.get("parser_version") == version and str(row.get("sid")) in wanted:
            yield row


def iter_latest_bronze_envelopes(
    store: CorpusStore,
    provider: str,
    dataset: str,
    version: str,
) -> Iterator[dict[str, object]]:
    """
    选轨信封流（latest_bronze_rows 的零物化版，gold-rebuild 内存收口票 04）。

    两遍法：pass1=latest_bronze_ledger（sid→选中行号）；pass2=iter_selected_rows
    （命中行号才 json.loads）。选轨口径与 latest_bronze_rows 全同（指定
    parser_version、后行胜出），唯一分叉=sid 为 null 的行按账本口径跳过
    （票 11 语义；latest_bronze_rows 会以 "None" 键收编——collector 恒写
    str sid，仅手改 bronze 可达，correctness 2026-11-06 裁决=账本口径）；
    内存=账本+单信封，与语料总量无关——GB 级载荷选轨不再整表装 Python
    dict（旧路 ~3.2GB 实录）。
    """
    ledger = latest_bronze_ledger(store, provider, dataset, version)
    for _sid, row in iter_selected_rows(store, provider, dataset, ledger):
        yield row


def bronze_envelopes_for_sid(
    store: CorpusStore, provider: str, dataset: str, version: str, sid: str
) -> list[dict[str, object]]:
    """
    该 sid 的全部当前版本 bronze 信封（文件序=抓取序；票 04 读侧可见性源）。

    最新视图 silver 每 sid 只保留最新信封，历史时点重放（as-of）从本表选
    ``fetched_at <= as_of`` 的可见信封——bronze 追加不删，重放跨再物化稳定。
    单 sid 查询用；批查走 iter_bronze_envelopes_for_sids 一次摊销。
    """
    return list(
        iter_bronze_envelopes_for_sids(store, provider, dataset, version, {sid})
    )


def iter_selected_rows(
    store: CorpusStore, provider: str, dataset: str, ledger: dict[str, int]
) -> Iterator[tuple[str, dict[str, object]]]:
    """
    信封账本的载荷遍：yield (sid, 选中 bronze 行)。

    命中行号才 json.loads、单行即弃（内存=单行）。需原文透传的 spill 遍
    不走这里（零解析写回保字节），见 srct_odds._spill_selected。
    """
    want = {lineno: sid for sid, lineno in ledger.items()}
    for lineno, line in enumerate(store.iter_bronze_lines(provider, dataset)):
        sid = want.get(lineno)
        if sid is not None:
            yield sid, json.loads(line)
