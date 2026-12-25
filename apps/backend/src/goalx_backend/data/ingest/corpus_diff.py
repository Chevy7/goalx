"""
Silver 欧赔前后差分（票 04）：重定年/重物化前后逐行比对 odds_change_event。

两侧各 2.7 亿行，直接整表全外连接会把内存顶爆，所以分两步：

1. **逐 sid 指纹**（两侧各一次全扫，内存=每 sid 一行）：行数 + 逐行哈希的和与
   异或（与行序无关）。两侧指纹相同即整场不变，不必再看行；同时带出该 sid 的
   远期行数（源时钟早于开球 300 天以上——复审 173 个异常 sid 的口径）。
2. **变了味的 sid 才做行级全外连接**（按 sid 分块）：稳定键
   (sid, bookmaker_id, market, source_order, line_raw) 不含 published_at，所以
   重定年的行落在同一键上，能单独归成「重定年」而不是一删一增。

行级去向（两侧都在的键）：重定年（published_at 变）/ 价格或水位变 / 仅观测时刻
变 / 仅归属变（开球、赛事、赛季）/ 不变；只在一侧：新增 / 删除（隔离或去重）。
整场只在一侧：新增场 / 删除场。只读：两侧都按 Parquet 直读，不开 corpus.duckdb。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import duckdb

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# （duckdb 无 stub，同 srct_odds/srct_silver 先例）

#: 差分涉及的层（CLI ``--layer``）
LAYERS: tuple[str, ...] = ("odds", "gold", "elo")

#: DuckDB 资源帽（同机生产栈在跑：2 线程、2GB，超出部分落 temp）
DUCK_THREADS = 2
DUCK_MEMORY = "2GB"
#: 行级差分每块的 sid 数（一块两侧各约百万行级，连接在 2GB 内）
DEFAULT_CHUNK_SIDS = 300
#: 远期行阈（天）：源时钟早于开球这么多天以上
FAR_DAYS = 300

#: 稳定键（不含 published_at——重定年的行要落在同一键上）
ODDS_KEY: tuple[str, ...] = ("bookmaker_id", "market", "source_order", "line_raw")
#: 价格/水位（「价格或水位变」比对的面）
ODDS_VALUE: tuple[str, ...] = (
    "odds_home",
    "odds_draw",
    "odds_away",
    "kelly_home",
    "kelly_draw",
    "kelly_away",
    "line",
    "home_water",
    "away_water",
)
#: 逐行指纹覆盖的全部列（除 sid 外整行；键列也在内）
_FINGERPRINT_COLUMNS: tuple[str, ...] = (
    "bookmaker_id",
    "market",
    "published_at",
    "observed_at",
    "source_order",
    "kickoff",
    *ODDS_VALUE,
    "minute",
    "score",
    "status",
)

#: 行级去向（顺序即报告展示序）
KIND_ADDED = "added"  # 新增（旧无新有）
KIND_REMOVED = "removed"  # 删除（旧有新无：隔离或去重）
KIND_REDATED = "redated"  # 重定年（published_at 变）
KIND_VALUE = "value_changed"  # 价格或水位变
KIND_OBSERVED = "observed_changed"  # 仅观测时刻变
KIND_META = "meta_changed"  # 仅归属变（开球/赛事/赛季）
KIND_UNCHANGED = "unchanged"  # 不变
ROW_KINDS: tuple[str, ...] = (
    KIND_ADDED,
    KIND_REMOVED,
    KIND_REDATED,
    KIND_VALUE,
    KIND_OBSERVED,
    KIND_META,
    KIND_UNCHANGED,
)

#: 整场去向
SID_ADDED = "sid_added"  # 新侧才有（预期主要是旧四列恢复的场）
SID_REMOVED = "sid_removed"  # 旧侧才有
SID_UNCHANGED = "sid_unchanged"  # 指纹相同
SID_CHANGED = "sid_changed"  # 两侧都有、指纹不同
SID_KINDS: tuple[str, ...] = (SID_ADDED, SID_REMOVED, SID_UNCHANGED, SID_CHANGED)


@dataclass(frozen=True)
class Fingerprint:
    """一个 sid 在一侧的整场指纹。"""

    n: int
    h_sum: int
    h_xor: int
    far_rows: int
    competition: str
    season: str

    def same(self, other: Fingerprint) -> bool:
        """两侧行数与两个哈希都相同（行序无关）即整场不变。"""
        return (
            self.n == other.n
            and self.h_sum == other.h_sum
            and self.h_xor == other.h_xor
        )


def open_duck(temp_dir: Path) -> duckdb.DuckDBPyConnection:
    """差分用 DuckDB 连接（独立库：两侧 Parquet 直读，不开 corpus.duckdb）。"""
    temp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads={DUCK_THREADS}")
    con.execute(f"SET memory_limit='{DUCK_MEMORY}'")
    con.execute("SET temp_directory = ?", [temp_dir.as_posix()])
    return con


def parquet_glob(path: str | Path) -> str:
    """数据集目录 → Parquet glob（绝对路径，不依赖 CWD）。"""
    return Path(path).resolve().as_posix() + "/**/*.parquet"


def dataset_meta(path: str | Path) -> dict[str, Any]:
    """数据集 ``_meta.json`` 里的版本与构建戳（缺席/坏体=空 dict）。"""
    try:
        loaded: object = json.loads(
            (Path(path) / "_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def _distinct(left: str, right: str, column: str) -> str:
    return left + "." + column + " IS DISTINCT FROM " + right + "." + column


_FINGERPRINT_SQL = f"""
SELECT sid, count(*) AS n,
       sum(CAST(h AS HUGEINT)) AS h_sum,
       bit_xor(h) AS h_xor,
       count(*) FILTER (
           WHERE kickoff IS NOT NULL AND published_at IS NOT NULL
             AND date_diff('millisecond', published_at, kickoff)
                 > CAST(? AS BIGINT) * 86400000
       ) AS far_rows,
       any_value(competition) AS competition,
       any_value(season) AS season
FROM (
    SELECT sid, competition, season, kickoff, published_at,
           hash({", ".join(_FINGERPRINT_COLUMNS)}) AS h
    FROM read_parquet(?, hive_partitioning = true)
)
GROUP BY sid
"""  # noqa: S608 列清单是模块常量，无输入拼接


def odds_fingerprints(
    con: duckdb.DuckDBPyConnection, glob: str
) -> dict[str, Fingerprint]:
    """一侧全扫 → sid → 整场指纹（含远期行数）。"""
    out: dict[str, Fingerprint] = {}
    for sid, n, h_sum, h_xor, far_rows, competition, season in con.execute(
        _FINGERPRINT_SQL, [FAR_DAYS, glob]
    ).fetchall():
        out[str(sid)] = Fingerprint(
            n=int(n),
            h_sum=int(h_sum),
            h_xor=int(h_xor),
            far_rows=int(far_rows or 0),
            competition=str(competition or ""),
            season=str(season or ""),
        )
    return out


def classify_sids(
    before: dict[str, Fingerprint], after: dict[str, Fingerprint]
) -> dict[str, tuple[str, Fingerprint | None, Fingerprint | None]]:
    """逐 sid 整场去向（纯计算）：sid → (去向, 旧指纹, 新指纹)。"""
    out: dict[str, tuple[str, Fingerprint | None, Fingerprint | None]] = {}
    for sid in sorted(before.keys() | after.keys()):
        old, new = before.get(sid), after.get(sid)
        if old is None:
            out[sid] = (SID_ADDED, None, new)
        elif new is None:
            out[sid] = (SID_REMOVED, old, None)
        else:
            out[sid] = (SID_UNCHANGED if old.same(new) else SID_CHANGED, old, new)
    return out


#: 键相等条件（line_raw 可空，用 IS NOT DISTINCT FROM）
_JOIN_ON = (
    " AND ".join(
        f"b.{column} = a.{column}" for column in ODDS_KEY if column != "line_raw"
    )
    + " AND b.line_raw IS NOT DISTINCT FROM a.line_raw"
)

#: 「价格或水位变」判定（任一列不同）
_VALUE_CHANGED = " OR ".join(_distinct("b", "a", c) for c in ODDS_VALUE)

_ROW_DIFF_SQL = f"""
SELECT coalesce(b.sid, a.sid) AS sid,
       CASE
           WHEN b.sid IS NULL THEN '{KIND_ADDED}'
           WHEN a.sid IS NULL THEN '{KIND_REMOVED}'
           WHEN b.published_at IS DISTINCT FROM a.published_at THEN '{KIND_REDATED}'
           WHEN {_VALUE_CHANGED} THEN '{KIND_VALUE}'
           WHEN b.observed_at IS DISTINCT FROM a.observed_at THEN '{KIND_OBSERVED}'
           WHEN b.kickoff IS DISTINCT FROM a.kickoff
             OR b.competition IS DISTINCT FROM a.competition
             OR b.season IS DISTINCT FROM a.season THEN '{KIND_META}'
           ELSE '{KIND_UNCHANGED}'
       END AS kind,
       count(*) AS n
FROM (SELECT * FROM read_parquet(?, hive_partitioning = true)
      WHERE sid IN (SELECT unnest(?))) AS b
FULL OUTER JOIN (SELECT * FROM read_parquet(?, hive_partitioning = true)
      WHERE sid IN (SELECT unnest(?))) AS a
  ON b.sid = a.sid AND {_JOIN_ON}
GROUP BY 1, 2
"""  # noqa: S608 列清单与去向码是模块常量，无输入拼接


def season_glob(root: str | Path, season: str | None) -> str:
    """数据集某一赛季分区的 Parquet glob（赛季未知/缺席=整个数据集）。"""
    base = Path(root).resolve().as_posix()
    return base + (f"/season={season}/**/*.parquet" if season else "/**/*.parquet")


def odds_row_diff(
    con: duckdb.DuckDBPyConnection, before: str, after: str, sids: list[str]
) -> dict[str, dict[str, int]]:
    """这些 sid 行级全外连接 → sid → 各去向行数（两侧各扫一次给定的 glob）。"""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for sid, kind, n in con.execute(
        _ROW_DIFF_SQL, [before, sids, after, sids]
    ).fetchall():
        out[str(sid)][str(kind)] += int(n)
    return out


def diff_odds(
    con: duckdb.DuckDBPyConnection,
    before: str | Path,
    after: str | Path,
    *,
    chunk_sids: int = DEFAULT_CHUNK_SIDS,
) -> tuple[dict[str, Any], list[dict[str, object]]]:
    """
    Silver 欧赔前后差分 → (汇总, 逐 sid 明细行)。

    逐 sid 行带两侧行数、远期行数与各去向行数；汇总给整场去向、行级去向、按
    赛事/赛季的分布，以及远期行的前后对照（复审 173 个异常 sid 的验收面）。
    """
    old_glob, new_glob = parquet_glob(before), parquet_glob(after)
    sides = classify_sids(
        odds_fingerprints(con, old_glob), odds_fingerprints(con, new_glob)
    )
    # 变了的场按（旧赛季分区, 新赛季分区）归组、组内再按 sid 分块：每块只扫所在的
    # 赛季分区而不是整个数据集（sid 不是分区键，按 sid 过滤无法跳过别的赛季）
    groups: dict[tuple[str | None, str | None], list[str]] = defaultdict(list)
    for sid, (kind, old, new) in sides.items():
        if kind == SID_CHANGED:
            old_season = cast("Fingerprint", old).season or None
            new_season = cast("Fingerprint", new).season or None
            groups[(old_season, new_season)].append(sid)
    detailed: dict[str, dict[str, int]] = {}
    for (old_season, new_season), sids in sorted(
        groups.items(), key=lambda item: (str(item[0][0]), str(item[0][1]))
    ):
        for start in range(0, len(sids), chunk_sids):
            detailed.update(
                odds_row_diff(
                    con,
                    season_glob(before, old_season),
                    season_glob(after, new_season),
                    sids[start : start + chunk_sids],
                )
            )
    rows: list[dict[str, object]] = []
    for sid, (verdict, old, new) in sides.items():
        counts = detailed.get(sid, {})
        if verdict == SID_ADDED:
            counts = {KIND_ADDED: int(cast("Fingerprint", new).n)}
        elif verdict == SID_REMOVED:
            counts = {KIND_REMOVED: int(cast("Fingerprint", old).n)}
        elif verdict == SID_UNCHANGED:
            counts = {
                KIND_UNCHANGED: int(cast("Fingerprint", old).n)
            }  # 指纹相同=整场逐行不变
        anchor = new or old
        row: dict[str, object] = {
            "sid": sid,
            "verdict": verdict,
            "competition": anchor.competition if anchor is not None else "",
            "season": anchor.season if anchor is not None else "",
            "n_before": old.n if old is not None else 0,
            "n_after": new.n if new is not None else 0,
            "far_before": old.far_rows if old is not None else 0,
            "far_after": new.far_rows if new is not None else 0,
        }
        for kind in ROW_KINDS:
            row[kind] = int(counts.get(kind, 0))
        rows.append(row)
    return summarize_odds(rows, before=before, after=after), rows


def summarize_odds(
    rows: list[dict[str, object]], *, before: str | Path, after: str | Path
) -> dict[str, Any]:
    """逐 sid 明细 → 汇总（纯计算）。"""
    sids: Counter[str] = Counter[str]()
    totals: Counter[str] = Counter[str]()
    by_season: dict[str, Counter[str]] = defaultdict(Counter[str])
    by_competition: dict[str, Counter[str]] = defaultdict(Counter[str])
    far: Counter[str] = Counter[str]()
    outliers: list[dict[str, object]] = []
    for row in rows:
        verdict = str(row["verdict"])
        sids[verdict] += 1
        totals["n_before"] += int(cast("int", row["n_before"]))
        totals["n_after"] += int(cast("int", row["n_after"]))
        for kind in ROW_KINDS:
            totals[kind] += int(cast("int", row[kind]))
        season, competition = str(row["season"]), str(row["competition"])
        for kind in (KIND_ADDED, KIND_REMOVED, KIND_REDATED, KIND_VALUE):
            by_season[season][kind] += int(cast("int", row[kind]))
            by_competition[competition][kind] += int(cast("int", row[kind]))
        far_before, far_after = (
            int(cast("int", row["far_before"])),
            int(cast("int", row["far_after"])),
        )
        far["rows_before"] += far_before
        far["rows_after"] += far_after
        far["sids_before"] += far_before > 0
        far["sids_after"] += far_after > 0
        far["sids_resolved"] += far_before > 0 and far_after == 0
        far["sids_new_far"] += far_before == 0 and far_after > 0
        if far_before or far_after:
            outliers.append(
                {
                    "sid": row["sid"],
                    "competition": competition,
                    "season": season,
                    "far_before": far_before,
                    "far_after": far_after,
                }
            )
    return {
        "layer": "odds",
        "before": str(before),
        "after": str(after),
        "meta_before": dataset_meta(before),
        "meta_after": dataset_meta(after),
        "far_days": FAR_DAYS,
        "sids": {kind: sids[kind] for kind in SID_KINDS},
        "rows": {key: totals[key] for key in ("n_before", "n_after", *ROW_KINDS)},
        "by_season": {
            name: dict(sorted(cell.items())) for name, cell in sorted(by_season.items())
        },
        "by_competition": {
            name: dict(sorted(cell.items()))
            for name, cell in sorted(by_competition.items())
        },
        "far_rows": dict(far),
        "outlier_sids": outliers,
    }


# ---- 键控小表差分（Gold 特征面 / 自算 Elo：一行一场，全外连接可整表做） ----

#: 各层的键列与不参与比对的列（版本戳随构建变，逐行必变，单列报告）
KEYED_LAYERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "gold": ("sid", ("version",)),
    "elo": ("sid", ("version",)),
}


def table_columns(con: duckdb.DuckDBPyConnection, glob: str) -> list[str]:
    """该数据集的列名（按文件序）。"""
    return [
        str(row[0])
        for row in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [glob]
        ).fetchall()
    ]


def diff_keyed(
    con: duckdb.DuckDBPyConnection,
    layer: str,
    before: str | Path,
    after: str | Path,
) -> tuple[dict[str, Any], list[dict[str, object]]]:
    """
    键控表前后差分（Gold 特征 / 自算 Elo）→ (汇总, 有变动的键明细)。

    逐键去向：新增场 / 删除场（入样变动）/ 有列变 / 不变。两侧都有的键逐列比对
    （NULL 安全），列出变了的列；两侧 schema 不同的列单列，不参与比对。
    """
    key, skip = KEYED_LAYERS[layer]
    old_glob, new_glob = parquet_glob(before), parquet_glob(after)
    old_cols, new_cols = table_columns(con, old_glob), table_columns(con, new_glob)
    shared = [c for c in new_cols if c in old_cols and c != key and c not in skip]
    changed_expr = ", ".join(
        f"CASE WHEN a.{c} IS DISTINCT FROM b.{c} THEN '{c}' END" for c in shared
    )
    differs = " OR ".join(_distinct("b", "a", c) for c in shared) or "FALSE"
    sql = f"""
    SELECT coalesce(b.{key}, a.{key}) AS k,
           CASE WHEN b.{key} IS NULL THEN '{KIND_ADDED}'
                WHEN a.{key} IS NULL THEN '{KIND_REMOVED}'
                WHEN {differs} THEN 'changed' ELSE '{KIND_UNCHANGED}' END AS kind,
           concat_ws(',', {changed_expr}) AS changed_columns
    FROM (SELECT * FROM read_parquet(?, hive_partitioning = true)) AS b
    FULL OUTER JOIN (SELECT * FROM read_parquet(?, hive_partitioning = true)) AS a
      ON b.{key} = a.{key}
    """  # noqa: S608 列名取自两侧 Parquet schema，参数走占位符
    kinds: Counter[str] = Counter[str]()
    by_column: Counter[str] = Counter[str]()
    detail: list[dict[str, object]] = []
    for key_value, kind, changed_columns in con.execute(
        sql, [old_glob, new_glob]
    ).fetchall():
        kinds[str(kind)] += 1
        if kind == KIND_UNCHANGED:
            continue
        # 整场新增/删除时两侧列天然「不同」，不算列变——列变只计两侧都在的键
        columns = (
            [c for c in str(changed_columns or "").split(",") if c]
            if kind == "changed"
            else []
        )
        by_column.update(columns)
        detail.append(
            {"key": str(key_value), "kind": str(kind), "changed_columns": columns}
        )
    summary: dict[str, Any] = {
        "layer": layer,
        "before": str(before),
        "after": str(after),
        "meta_before": dataset_meta(before),
        "meta_after": dataset_meta(after),
        "keys": {
            kind: kinds[kind]
            for kind in (KIND_ADDED, KIND_REMOVED, "changed", KIND_UNCHANGED)
        },
        "changed_columns": dict(sorted(by_column.items())),
        "columns_only_before": [c for c in old_cols if c not in new_cols],
        "columns_only_after": [c for c in new_cols if c not in old_cols],
        "compared_columns": shared,
        "detail_rows": len(detail),
    }
    return summary, detail


def diff_layer(
    layer: str,
    before: str | Path,
    after: str | Path,
    *,
    temp_dir: Path,
    chunk_sids: int = DEFAULT_CHUNK_SIDS,
) -> tuple[dict[str, Any], list[dict[str, object]]]:
    """一层前后差分的入口（只读；两侧都按 Parquet 直读）。"""
    if layer not in (*LAYERS,):
        raise ValueError(f"未知层 {layer!r}（可选：{', '.join(LAYERS)}）")
    con = open_duck(temp_dir)
    try:
        if layer == "odds":
            return diff_odds(con, before, after, chunk_sids=chunk_sids)
        return diff_keyed(con, layer, before, after)
    finally:
        con.close()
