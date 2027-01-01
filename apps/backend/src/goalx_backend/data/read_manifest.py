"""
实际读入清单（quant-data-repair 票 01）：一次构建到底读了哪些文件、哪一版。

HHAD Gold 与五玩法 Silver 的发布账此前只记数据集级的输入指纹——而且是在
构建**之后**算的 parquet 摘要——构建内部读了哪些文件没钉死：读的中途上游换
版，账上的指纹与实际所读可以对不上。本模块给构建器一把尺（data 叶子，不
含任何表名字面量——表 SQL 由属主包经 ``sql`` 参数给入，ADR-0008）：

- **读前**取清单（:class:`ReadManifest`）：逐文件 (数据集, 相对路径, 字节数,
  mtime_ns, sha256)，表类输入记 (名字, 行数, 行集逻辑摘要)，汇总成清单摘要；
- **读后**复核（:func:`parquet_drift` / :func:`prefix_unchanged` /
  :func:`rows_digest`）：字节数或 mtime 任一不同、文件增减、前缀被改写、
  行集摘要变了=「构建期间上游更新」（:class:`InputDrift`），调用方标原因让位、
  保持上一合格产物——不发布一份输入前后不一致的产物。

parquet 走 tmp+rename 原子替换（``silver.write_partition``），同路径的内容不会
被原地改写，所以读后只比 stat（字节数/mtime_ns）就够：不变即所读未变。Bronze
是 append-only 的 gzip：读口按读前的字节数封顶（``CorpusStore.iter_bronze_lines
(limit_bytes=…)``），清单记的是实际读入的那个前缀；构建期间追加的行不在清单
里，留给下一次构建，不算更新——只有前缀本身被改写才算。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from goalx_backend.db import utc_now_iso
from goalx_backend.errors import GoalxError

__all__ = [
    "CHUNK_BYTES",
    "DRIFT_NOTE",
    "MANIFEST_BASENAME",
    "MANIFEST_FILE_SCHEMA",
    "MANIFEST_SCHEMA",
    "FileEntry",
    "InputDrift",
    "ReadManifest",
    "TableEntry",
    "bronze_entry",
    "capture",
    "check_drift",
    "file_sha256",
    "mapping_digest",
    "parquet_drift",
    "parquet_entries",
    "prefix_unchanged",
    "read_manifest",
    "rows_digest",
    "write_manifest",
]

#: 流式哈希的读块（4 MiB：内存恒定，与文件大小无关）
CHUNK_BYTES = 4 * 1024 * 1024
#: 清单摘要的 hex 长度（逐文件摘要存全长）
_SUMMARY_HEX = 16
#: 产物目录里的清单旁车文件名（整份清单；``_meta.json`` 只放摘要）
MANIFEST_BASENAME = "_read_manifest.json"
#: ``_meta`` / 发布账里 ``read_manifest`` 摘要的形状版本（结构变了换号）
MANIFEST_SCHEMA = 1
#: ``_read_manifest.json`` 自身的形状版本
MANIFEST_FILE_SCHEMA = 1
#: ``ReadManifest.files`` 条目里 ``kind`` 的取值：整文件 / append-only 前缀
KIND_FILE = "file"
KIND_PREFIX = "prefix"
#: 让位原因前缀（发布账 note 的可检索锚）
DRIFT_NOTE = "deferred_input_drift"


class InputDrift(GoalxError, RuntimeError):
    """
    构建期间上游更新：输入在「读前清单」与「读后复核」之间变了。

    调用方按让位处置（发布账 ``deferred`` + 具名原因），不发布这次的产物。
    ``detail``=逐输入的差异（人读的一句话）；``changes``=机器可读的逐项清单。
    子进程里的构建器抛出后要穿过 spawn 回到父进程——只用可 pickle 的简单属性。
    """

    default_http_status = 409

    def __init__(
        self, detail: str, *, changes: dict[str, list[str]] | None = None
    ) -> None:
        # ``changes`` 可缺省：子进程里的构建器抛出后经 pickle 回到父进程，
        # 重建时只带位置参数
        super().__init__(detail)
        self.detail = detail
        self.changes = changes or {}


def _canon(value: object) -> str:
    """规范化 JSON（定键序+紧凑分隔符）：同内容必同串。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def file_sha256(path: Path, *, limit: int | None = None) -> str:
    """
    文件（或其前 ``limit`` 字节的前缀）的 sha256；流式分块，内存与文件大小无关。

    ``limit`` 大于文件实际长度=读到 EOF 为止（只哈希实际读到的字节）。
    """
    sha = hashlib.sha256()
    remaining = limit
    with path.open("rb") as fh:
        while True:
            size = CHUNK_BYTES if remaining is None else min(CHUNK_BYTES, remaining)
            if size <= 0:
                break
            chunk = fh.read(size)
            if not chunk:
                break
            sha.update(chunk)
            if remaining is not None:
                remaining -= len(chunk)
    return sha.hexdigest()


@dataclass(frozen=True)
class FileEntry:
    """
    一个被读入的文件：(数据集, 相对路径, 字节数, mtime_ns, sha256, 读法)。

    ``dataset``=数据集标签（如 ``silver:srct/odds_change_event``）；
    ``kind=prefix`` 的 append-only 文件 ``size``/``sha256`` 只盖实际读入的
    前缀（见模块头），其余为整文件。
    """

    dataset: str
    rel: str
    size: int
    mtime_ns: int
    sha256: str
    kind: str = KIND_FILE


@dataclass(frozen=True)
class TableEntry:
    """一个被读入的表类输入：(名字, 行数, 行集逻辑摘要)。"""

    name: str
    rows: int
    sha256: str


@dataclass(frozen=True)
class ReadManifest:
    """一次构建对一组输入的实际读入清单（若干数据集的文件 + 若干表）。"""

    label: str
    taken_at: str
    files: tuple[FileEntry, ...]
    tables: tuple[TableEntry, ...] = ()
    #: 声明为输入、取清单时却一个可读文件都没有的数据集（空读具名）
    absent: tuple[str, ...] = ()

    def digest(self) -> str:
        """
        清单摘要（16 hex）。

        逐条目 (读法, 数据集, 相对路径, 字节数, mtime_ns, sha256) 的规范化 JSON
        再 sha256；空读的数据集也入摘要。
        """
        payload = [
            [
                entry.kind,
                entry.dataset,
                entry.rel,
                entry.size,
                entry.mtime_ns,
                entry.sha256,
            ]
            for entry in self.files
        ] + [["t", entry.name, entry.rows, entry.sha256] for entry in self.tables]
        return hashlib.sha256(
            _canon([sorted(self.absent), payload]).encode()
        ).hexdigest()[:_SUMMARY_HEX]

    def files_of(self, dataset: str) -> list[FileEntry]:
        """某个数据集的读前条目（读后复核用）。"""
        return [entry for entry in self.files if entry.dataset == dataset]

    def datasets(self) -> dict[str, dict[str, object]]:
        """按数据集聚合的读入账：文件数、字节数、是否空读（一个可读文件都没有=缺可读版本）。"""
        out: dict[str, dict[str, object]] = {}
        for dataset in sorted(
            {entry.dataset for entry in self.files} | set(self.absent)
        ):
            entries = self.files_of(dataset)
            out[dataset] = {
                "files": len(entries),
                "bytes": sum(entry.size for entry in entries),
                # 空读具名：这个数据集此刻一个可读文件都没有（缺可读版本）
                "state": "read" if entries else "empty",
            }
        return out

    def summary(self) -> dict[str, Any]:
        """入 ``_meta`` / 发布账的摘要（整份清单在旁车文件里，不塞进 meta）。"""
        return {
            "schema": MANIFEST_SCHEMA,
            "label": self.label,
            "digest": self.digest(),
            "taken_at": self.taken_at,
            "files": len(self.files),
            "bytes": sum(entry.size for entry in self.files),
            "datasets": self.datasets(),
            "tables": [
                {"name": entry.name, "rows": entry.rows} for entry in self.tables
            ],
            "absent": sorted(self.absent),
        }

    def to_dict(self) -> dict[str, Any]:
        """整份清单（旁车文件体）。"""
        return {
            "schema": MANIFEST_FILE_SCHEMA,
            **self.summary(),
            "files": [
                {
                    "dataset": entry.dataset,
                    "rel": entry.rel,
                    "size": entry.size,
                    "mtime_ns": entry.mtime_ns,
                    "sha256": entry.sha256,
                    "kind": entry.kind,
                }
                for entry in self.files
            ],
            "tables": [
                {"name": entry.name, "rows": entry.rows, "sha256": entry.sha256}
                for entry in self.tables
            ],
        }

    @classmethod
    def from_dict(cls, payload: object) -> ReadManifest:
        """旁车文件体 → 清单（形状版本不识/体坏抛 ValueError）。"""
        if not isinstance(payload, dict):
            raise ValueError("读入清单体须为 JSON 对象")
        data = cast("dict[str, object]", payload)
        if data.get("schema") != MANIFEST_FILE_SCHEMA:
            raise ValueError(f"读入清单形状版本不识：{data.get('schema')!r}")
        raw_files, raw_tables = data.get("files"), data.get("tables")
        if not isinstance(raw_files, list) or not isinstance(raw_tables, list):
            raise ValueError("读入清单缺 files/tables")
        file_items = [
            cast("dict[str, object]", item) for item in cast("list[object]", raw_files)
        ]
        table_items = [
            cast("dict[str, object]", item) for item in cast("list[object]", raw_tables)
        ]
        raw_absent = data.get("absent", ())
        absent_items = (
            cast("list[object]", raw_absent)
            if isinstance(raw_absent, list)
            else cast("tuple[object, ...]", ())
        )
        try:
            return cls(
                label=str(data["label"]),
                taken_at=str(data["taken_at"]),
                files=tuple(
                    FileEntry(
                        dataset=str(item["dataset"]),
                        rel=str(item["rel"]),
                        size=int(cast("int | str", item["size"])),
                        mtime_ns=int(cast("int | str", item["mtime_ns"])),
                        sha256=str(item["sha256"]),
                        kind=str(item.get("kind", KIND_FILE)),
                    )
                    for item in file_items
                ),
                tables=tuple(
                    TableEntry(
                        name=str(item["name"]),
                        rows=int(cast("int | str", item["rows"])),
                        sha256=str(item["sha256"]),
                    )
                    for item in table_items
                ),
                absent=tuple(str(name) for name in absent_items),
            )
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("读入清单条目形状非法") from exc


def parquet_entries(root: Path | None, *, dataset: str) -> list[FileEntry]:
    """
    一个 Silver 数据集目录下全部 parquet 的读前清单（按相对路径定序）。

    文件集与 DuckDB 视图的 ``{目录}/**/*.parquet`` glob 同一口径。目录缺席=
    空清单（调用方据 ``datasets()[..]["state"]`` 看到空读）。
    """
    if root is None or not root.exists():
        return []
    entries: list[FileEntry] = []
    for path in sorted(root.glob("**/*.parquet"), key=lambda p: p.as_posix()):
        if not path.is_file():
            continue  # 并发删除竞态：读前就没了的不算读过
        stat = path.stat()
        entries.append(
            FileEntry(
                dataset=dataset,
                rel=path.relative_to(root).as_posix(),
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
                sha256=file_sha256(path),
            )
        )
    return entries


def bronze_entry(path: Path, *, dataset: str) -> FileEntry | None:
    """
    一个 append-only Bronze 文件的读前条目：此刻的字节数即本次读入的前缀长度。

    返回的 ``size`` 交给读口封顶（``iter_bronze_lines(limit_bytes=…)``）。文件
    缺席=None（调用方记空读）。
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    return FileEntry(
        dataset=dataset,
        rel=path.name,
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        sha256=file_sha256(path, limit=stat.st_size),
        kind=KIND_PREFIX,
    )


def parquet_drift(
    root: Path | None, before: Iterable[FileEntry], *, dataset: str
) -> list[str]:
    """
    读后复核 parquet 文件集相对读前清单的变化（逐项描述；空=未变）。

    只比 stat——字节数/mtime_ns 任一不同=被换版；清单外的新文件=新增；清单里
    已不在的=被删。任一项出现都意味着构建期间的各次读取可能看到了不同的版本。
    """
    current: dict[str, tuple[int, int]] = {}
    if root is not None and root.exists():
        for path in root.glob("**/*.parquet"):
            if path.is_file():
                stat = path.stat()
                current[path.relative_to(root).as_posix()] = (
                    stat.st_size,
                    stat.st_mtime_ns,
                )
    changes: list[str] = []
    known = {entry.rel: entry for entry in before}
    for rel, entry in sorted(known.items()):
        now = current.get(rel)
        if now is None:
            changes.append(f"{dataset}/{rel}: removed during build")
        elif now != (entry.size, entry.mtime_ns):
            changes.append(
                f"{dataset}/{rel}: replaced during build"
                + f" (size {entry.size}->{now[0]}, mtime_ns {entry.mtime_ns}->{now[1]})"
            )
    changes.extend(
        f"{dataset}/{rel}: added during build"
        for rel in sorted(set(current) - set(known))
    )
    return changes


def prefix_unchanged(path: Path, entry: FileEntry) -> bool:
    """读后复核 append-only 文件：所读前缀逐字节未变（追加不算，前缀被改写才算变）。"""
    try:
        if path.stat().st_size < entry.size:
            return False  # 变短=被截断重写
    except OSError:
        return False
    return file_sha256(path, limit=entry.size) == entry.sha256


def rows_digest(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[object] = (),
    *,
    batch: int = 5000,
) -> tuple[int, str]:
    """
    一次查询的结果集逻辑摘要 (行数, sha256)：表类输入的「版本」。

    行值规范化后逐行入 sha256——NULL、字节数、非基本类型各有定形，同内容必同
    摘要。``sql`` 由属主包给（本叶子不含任何表名字面量，ADR-0008）；调用方
    须保证行序确定（ORDER BY）。读两次比对=「两次读之间表变没变」。
    """
    sha = hashlib.sha256()
    count = 0
    for row in conn.execute(sql, params):
        sha.update(_canon([_cell(value) for value in tuple(row)]).encode())
        count += 1
    return count, sha.hexdigest()


def _cell(value: object) -> object:
    """行值 → 可规范化 JSON 的定形。"""
    if value is None or isinstance(value, (int, float, str)):
        return value
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    return str(value)


def mapping_digest(items: Iterable[tuple[str, object]]) -> tuple[int, str]:
    """内存映射（键 → 值）的逻辑摘要 (条数, sha256)：注入式输入（覆写表等）的版本。"""
    sha = hashlib.sha256()
    count = 0
    for key, value in sorted(items):
        sha.update(_canon([key, value]).encode())
        count += 1
    return count, sha.hexdigest()


def write_manifest(root: Path, manifest: ReadManifest) -> Path:
    """整份清单落旁车文件（产物目录的 ``_read_manifest.json``；tmp+rename 原子写）。"""
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f"{MANIFEST_BASENAME}.{os.getpid()}.tmp"
    try:
        tmp.write_text(
            json.dumps(manifest.to_dict(), ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
        tmp.replace(root / MANIFEST_BASENAME)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return root / MANIFEST_BASENAME


def read_manifest(root: Path) -> ReadManifest | None:
    """产物目录的读入清单旁车（缺席/坏体=None；形状版本不识抛 ValueError）。"""
    try:
        payload: object = json.loads((root / MANIFEST_BASENAME).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return ReadManifest.from_dict(payload)


def check_drift(label: str, checks: Mapping[str, Callable[[], list[str]]]) -> None:
    """读后复核：逐项变化入 :class:`InputDrift`；无变化即返回。"""
    changes: dict[str, list[str]] = {}
    for name, check in checks.items():
        found = check()
        if found:
            changes[name] = found
    if changes:
        detail = "; ".join(
            f"{name}: {'; '.join(items)}" for name, items in changes.items()
        )
        raise InputDrift(f"{DRIFT_NOTE}: {label}: {detail}", changes=changes)


def capture(
    label: str,
    files: Sequence[FileEntry],
    *,
    tables: Sequence[TableEntry] = (),
    absent: Sequence[str] = (),
    taken_at: str | None = None,
) -> ReadManifest:
    """
    取清单（构建器读输入之前调）：记下取数时刻。

    ``taken_at`` 缺省取当下；构建器传自己的构建戳进来——同输入同戳的两次
    构建清单才逐字节相同（下游按 ``_meta`` 比对产物）。
    """
    return ReadManifest(
        label=label,
        taken_at=taken_at or utc_now_iso(),
        files=tuple(files),
        tables=tuple(tables),
        absent=tuple(absent),
    )
