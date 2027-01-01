"""
已持有原件盘点（quant-data-repair-20261128 票 04/05）：只读，两件盘点共用读口。

- **逐键分类**（票 04）：15 项赛事母体上，已持有的源T 分析页、详情页（场地/
  名单/技统/事件/xG）、亚盘与大小盘口、赛程目录，按 (sid, 数据集, 键) 分入
  转正 / 未解析 / 有冲突 / 只适合赛后 / 缺原件；「真正缺原件」逐键清单交票 05。
- **端点盘点**（票 05）：某一项赛事逐 sid 盘 亚盘 / 大小 / 赛后技统 / xG 的
  日页声明 → 原件 → bronze → 银层，与规格冻结的缺项数对账。

时点判据按数据集各自的时间语义定，不套同一把尺（见 ``TIME_CRITERIA``）：
盘口的「初盘」是源时钟事实（``open_at``），观测晚于开球也仍是赛前事实；分析页/
名单是**取数时刻的状态**，观测不早于开球的就是赛后状态；技统/事件/xG/比分按
性质只供赛后。

全部只读：checkpoint 库以只读 URI 打开（不走 CorpusStore 的读写连接），银层
Parquet 用独立 DuckDB 连接直读（不开 corpus.duckdb——持有期会挡住写方），日页
逐页读放。SQL 里的表名归 data 域（视图/语料树 checkpoint 表，见 table_owners）。
"""

from __future__ import annotations

import gzip
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast
from zoneinfo import ZoneInfo

import duckdb

from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_market, srct_silver
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES, RAW_LABEL_TO_SCOPE
from goalx_backend.db import readonly_sqlite_uri

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# （duckdb 无 stub，同 srct_odds/srct_silver 先例）

_BJ = ZoneInfo("Asia/Shanghai")
#: 盘点用 DuckDB 资源帽（小表聚合，2 线程 2GB 足够；生产栈同机在跑）
_DUCK_THREADS = 2
_DUCK_MEMORY = "2GB"
#: 详情页两处 xG 的相容阈（同一场两页的 xG 可差在四舍五入）
_XG_TOLERANCE = 0.05

#: 逐键分类（顺序即报告里的展示序）
HELD_PROMOTED = "promoted"  # 转正：已进银层且时点合格
HELD_UNPARSED = "unparsed"  # 未解析：raw 有、银层没解析出可用内容
HELD_CONFLICT = "conflict"  # 有冲突：两源或两版本不一致
HELD_POST_MATCH_ONLY = "post_match_only"  # 只适合赛后：赛前用途不可用
HELD_MISSING_RAW = "missing_raw"  # 缺原件
HELD_CLASSES: tuple[str, ...] = (
    HELD_PROMOTED,
    HELD_UNPARSED,
    HELD_CONFLICT,
    HELD_POST_MATCH_ONLY,
    HELD_MISSING_RAW,
)
HELD_CLASS_LABELS: dict[str, str] = {
    HELD_PROMOTED: "转正",
    HELD_UNPARSED: "未解析",
    HELD_CONFLICT: "有冲突",
    HELD_POST_MATCH_ONLY: "只适合赛后",
    HELD_MISSING_RAW: "缺原件",
}

#: 盘口银层的 market → 原件所在的 raw 数据集
RAW_OF_MARKET: dict[str, str] = {
    "ah": srct.ASIANODDS_DATASET,
    "ou": srct.OVERDOWN_DATASET,
}
#: 赛后技统的原件来源：详情页（现行）与统计页（2026-10 前的旧端点）
STATS_RAW: tuple[str, ...] = (srct.DETAIL_DATASET, srct.STATS_DATASET)
#: xG 的原件来源同上两处
XG_RAW: tuple[str, ...] = STATS_RAW
#: 盘点涉及的 raw 数据集全集
RAW_DATASETS: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            srct.ANALYSIS_DATASET,
            srct.DETAIL_DATASET,
            srct.STATS_DATASET,
            srct.ASIANODDS_DATASET,
            srct.OVERDOWN_DATASET,
        )
    )
)

#: 时点判据（只写代码看不出的语义；报告随附）
TIME_CRITERIA: dict[str, str] = {
    "day_catalog.schedule": (
        "首个收录日页不晚于开球日即赛前可读；与完赛语料开球不一致=有冲突"
    ),
    "day_catalog.goals": "比分按性质只供赛后",
    "match_analysis": (
        "页是取数时刻的状态（近况/交锋/排名/后续赛程）：观测不早于开球=赛后状态"
    ),
    "match_detail.venue": (
        "场地/裁判/教练为静态项，但证据只在观测时刻起可读：观测不早于开球=赛前用途不可用"
    ),
    "match_detail.lineup": (
        "观测早于开球=赛前名单页；不早于开球=终版名单，按可读时间筛出赛前用途"
    ),
    "match_detail.tech|events|xg": "赛后事实，按性质只供赛后",
    "market_quote": "初盘是源时钟事实（open_at），观测晚于开球仍是赛前事实",
    "xg_observation": "赛后事实，按性质只供赛后；与详情页 xG 不一致=有冲突",
}

# ---- 读口：银层 Parquet（独立 DuckDB 连接直读） ----


def open_duck(root: Path) -> duckdb.DuckDBPyConnection:
    """盘点用 DuckDB 连接（2 线程、2GB、spill 落语料树 tmp；不开 corpus.duckdb）。"""
    con = duckdb.connect()
    con.execute(f"SET threads={_DUCK_THREADS}")
    con.execute(f"SET memory_limit='{_DUCK_MEMORY}'")
    con.execute("SET temp_directory = ?", [(root / "tmp").as_posix()])
    return con


def silver_glob(store: CorpusStore, dataset: str) -> str:
    """该银层数据集的 Parquet glob（绝对路径，不依赖 CWD）。"""
    return store.silver_path(srct.SRCT_PROVIDER, dataset).as_posix() + "/**/*.parquet"


def _fetch(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    params: Sequence[object],
    *,
    glob: str | None = None,
) -> list[Any]:
    """``glob`` 给了而其下没有 Parquet（数据集尚未建）→ 空结果，不炸盘点。"""
    if glob is not None and not any(Path(glob.split("/**/")[0]).rglob("*.parquet")):
        return []
    return con.execute(sql, list(params)).fetchall()


def load_universe(
    con: duckdb.DuckDBPyConnection, glob: str
) -> dict[str, tuple[str, str, datetime]]:
    """完赛语料 → sid → (赛事, 赛季, 开球[北京 naive 墙钟])。"""
    return {
        str(sid): (str(competition), str(season), cast("datetime", kickoff))
        for sid, competition, season, kickoff in _fetch(
            con,
            """
            SELECT sid, competition, season, kickoff
            FROM read_parquet(?, hive_partitioning = true)
            WHERE kickoff IS NOT NULL
            """,
            [glob],
            glob=glob,
        )
    }


def load_catalog_scope(
    con: duckdb.DuckDBPyConnection, glob: str
) -> dict[str, tuple[str, datetime | None, str | None, bool]]:
    """
    轻量赛程里赛事标签落在 15 项的 sid（含已进完赛语料的）。

    → sid → (赛事[规范名], 开球, 首个收录日, 有比分)。目录保留原始标签（如
    「瑞典超」），按规范名与已登记同义原标签一起筛。
    """
    labels = sorted(set(CORPUS_SCOPE_LEAGUES) | set(RAW_LABEL_TO_SCOPE))
    return {
        str(sid): (
            RAW_LABEL_TO_SCOPE.get(str(league), str(league)),
            cast("datetime | None", kickoff),
            cast("str | None", first_day),
            home_goals is not None and away_goals is not None,
        )
        for sid, league, kickoff, first_day, home_goals, away_goals in _fetch(
            con,
            """
            SELECT sid, any_value(league) AS league, any_value(kickoff) AS kickoff,
                   any_value(first_day) AS first_day,
                   any_value(home_goals) AS home_goals,
                   any_value(away_goals) AS away_goals
            FROM read_parquet(?, hive_partitioning = true)
            WHERE league IN (SELECT unnest(?))
            GROUP BY sid
            """,
            [glob, labels],
            glob=glob,
        )
    }


def load_analysis(
    con: duckdb.DuckDBPyConnection, glob: str
) -> dict[str, tuple[datetime, bool]]:
    """分析页银层 → sid → (观测时刻, 是否有内容)。"""
    return {
        str(sid): (
            datetime.fromtimestamp(float(observed_ms) / 1000.0, tz=UTC),
            any(value is not None and int(value) > 0 for value in rest),
        )
        for sid, observed_ms, *rest in _fetch(
            con,
            """
            SELECT sid, epoch_ms(observed_at), recent_home, recent_away,
                   h2h, odds_compare_asian,
                   odds_compare_eu, standings_home, standings_away, future_home,
                   future_away
            FROM read_parquet(?, hive_partitioning = true)
            """,
            [glob],
            glob=glob,
        )
    }


def load_detail(con: duckdb.DuckDBPyConnection, glob: str) -> dict[str, DetailRow]:
    """详情页银层 → sid → 一行（见 DetailRow）。"""
    return {
        str(sid): DetailRow(
            observed_at=datetime.fromtimestamp(float(observed_ms) / 1000.0, tz=UTC),
            tech_rows=int(tech_rows or 0),
            events=int(events or 0),
            starters=bool(starters),
            has_xg=bool(has_xg),
            xg_home=cast("float | None", xg_home),
            xg_away=cast("float | None", xg_away),
            static=bool(static),
        )
        for (
            sid,
            observed_ms,
            tech_rows,
            events,
            starters,
            has_xg,
            xg_home,
            xg_away,
            static,
        ) in _fetch(
            con,
            """
            SELECT sid, epoch_ms(observed_at), tech_rows, events,
                   home_starters > 0 AND away_starters > 0, has_xg, xg_home, xg_away,
                   coalesce(venue, '') <> '' OR coalesce(referee, '') <> ''
                   OR coalesce(home_coach, '') <> '' OR coalesce(away_coach, '') <> ''
            FROM read_parquet(?, hive_partitioning = true)
            """,
            [glob],
            glob=glob,
        )
    }


def load_xg(
    con: duckdb.DuckDBPyConnection, glob: str
) -> dict[str, tuple[bool, float | None, float | None]]:
    """XG 观测银层（统计页来源）→ sid → (有 xG, 主, 客)。"""
    return {
        str(sid): (
            bool(has_xg),
            cast("float | None", xg_home),
            cast("float | None", xg_away),
        )
        for sid, has_xg, xg_home, xg_away in _fetch(
            con,
            """
            SELECT sid, has_xg, xg_home, xg_away
            FROM read_parquet(?, hive_partitioning = true)
            """,
            [glob],
            glob=glob,
        )
    }


def load_quote_markets(
    con: duckdb.DuckDBPyConnection, glob: str
) -> dict[str, set[str]]:
    """盘口银层 → sid → 有的 market 集（ah/ou）。"""
    out: dict[str, set[str]] = defaultdict(set)
    for sid, market in _fetch(
        con,
        """
        SELECT DISTINCT sid, market FROM read_parquet(?, hive_partitioning = true)
        WHERE market IN ('ah', 'ou')
        """,
        [glob],
        glob=glob,
    ):
        out[str(sid)].add(str(market))
    return out


# ---- 读口：checkpoint（只读 URI）与日页原件 ----


def open_checkpoint_readonly(store: CorpusStore) -> sqlite3.Connection:
    """Checkpoint 库只读连接（query_only；不走 CorpusStore 的读写连接与建表）。"""
    conn = sqlite3.connect(readonly_sqlite_uri(store.checkpoint_path), uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def raw_presence(
    conn: sqlite3.Connection, datasets: Sequence[str]
) -> dict[str, set[str]]:
    """台账里这些 raw 数据集 → 数据集 → 裸 sid 集（拍键剥后缀归 sid）。"""
    out: dict[str, set[str]] = defaultdict(set)
    placeholders = ", ".join("?" for _ in datasets)
    for dataset, key in conn.execute(
        f"""
        SELECT dataset, key FROM raw_artifacts
        WHERE provider = ? AND dataset IN ({placeholders})
        """,  # noqa: S608 placeholders 数量即参数
        [srct.SRCT_PROVIDER, *datasets],
    ):
        out[str(dataset)].add(str(key).partition("@")[0])
    return out


def bronze_index_fresh(store: CorpusStore, conn: sqlite3.Connection) -> dict[str, bool]:
    """Bronze 索引与文件是否同步（锚=size:mtime）。"""
    # 不同步=索引可能缺最近追加的行，调用方改扫 bronze 文件
    out: dict[str, bool] = {}
    datasets = list(RAW_DATASETS)
    placeholders = ", ".join("?" for _ in datasets)
    for dataset, anchor in conn.execute(
        f"""
        SELECT dataset, anchor FROM bronze_sid_backfill
        WHERE provider = ? AND dataset IN ({placeholders})
        """,  # noqa: S608 placeholders 数量即参数
        [srct.SRCT_PROVIDER, *datasets],
    ):
        out[str(dataset)] = str(anchor) == store.bronze_anchor(
            srct.SRCT_PROVIDER, str(dataset)
        )
    return out


def bronze_presence(
    store: CorpusStore,
    conn: sqlite3.Connection,
    datasets: Sequence[str],
    wanted: set[str],
) -> tuple[dict[str, set[str]], dict[str, bool]]:
    """
    这些数据集在 wanted sid 上的 bronze 有行情况。

    返回 (数据集 → sid 集, 数据集 → 索引是否同步)。索引与文件同步时读索引（不扫
    bronze）；不同步的数据集改为流式扫该 bronze 文件（只读、内存=命中信封）——
    不替生产重建索引。
    """
    fresh = bronze_index_fresh(store, conn)
    present: dict[str, set[str]] = defaultdict(set)
    indexed = [name for name in datasets if fresh.get(name)]
    if indexed:
        placeholders = ", ".join("?" for _ in indexed)
        for dataset, sid in conn.execute(
            f"""
            SELECT dataset, sid FROM bronze_sids
            WHERE provider = ? AND dataset IN ({placeholders})
            """,  # noqa: S608 placeholders 数量即参数
            [srct.SRCT_PROVIDER, *indexed],
        ):
            if str(sid) in wanted:
                present[str(dataset)].add(str(sid))
    for name in datasets:
        if fresh.get(name):
            continue
        for env in silver.iter_bronze_envelopes_for_sids(
            store, srct.SRCT_PROVIDER, name, srct.BRONZE_VERSIONS[name], wanted
        ):
            present[name].add(str(env["sid"]))
    return present, fresh


def day_page_lines(store: CorpusStore, wanted: set[str]) -> dict[str, srct.DayLine]:
    """归档日页里这些 sid 的行 → sid → 行（同一 sid 多页优先取「完」的那页）。"""
    out: dict[str, srct.DayLine] = {}
    if not wanted:
        return out
    folder = store.raw_dir(srct.SRCT_PROVIDER, srct.DAY_DATASET)
    for path in sorted(folder.glob("*.htm.gz")):
        with gzip.open(path, "rb") as handle:
            html = srct.decode_day_page(handle.read())
        for line in srct.parse_day_page_lines(html):
            if line.sid not in wanted:
                continue
            seen = out.get(line.sid)
            if seen is None or (seen.status != "完" and line.status == "完"):
                out[line.sid] = line
    return out


# ---- 证据形状与逐键分类（纯计算） ----


@dataclass(frozen=True)
class DetailRow:
    """详情页银层一行里盘点用得到的列。"""

    observed_at: datetime
    tech_rows: int
    events: int
    starters: bool  # 双侧首发齐
    has_xg: bool
    xg_home: float | None
    xg_away: float | None
    static: bool  # 场地/裁判/教练任一非空


@dataclass
class HeldEvidence:
    """一个 sid 上各数据集的已持有证据（读口装配后的形状）。"""

    kickoff: datetime | None  # 开球（北京 naive 墙钟）
    in_universe: bool
    catalog: tuple[datetime | None, str | None, bool] | None = (
        None  # (目录开球, 首个收录日, 有比分)
    )
    analysis: tuple[datetime, bool] | None = None  # (观测, 有内容)
    detail: DetailRow | None = None
    xg: tuple[bool, float | None, float | None] | None = None
    quotes: set[str] = field(default_factory=set[str])
    raw: set[str] = field(default_factory=set[str])
    bronze: set[str] = field(default_factory=set[str])


@dataclass
class CorpusFaces:
    """一次盘点读到的全部面（各银层数据集、原件台账、bronze 索引）。"""

    catalog: dict[str, tuple[str, datetime | None, str | None, bool]]
    analysis: dict[str, tuple[datetime, bool]]
    detail: dict[str, DetailRow]
    xg: dict[str, tuple[bool, float | None, float | None]]
    quotes: dict[str, set[str]]
    raw: dict[str, set[str]]
    bronze: dict[str, set[str]]
    bronze_fresh: dict[str, bool]


def held_population(
    universe: dict[str, tuple[str, str, datetime]],
    catalog: dict[str, tuple[str, datetime | None, str | None, bool]],
) -> dict[str, tuple[str, str, datetime | None]]:
    """母体 = 完赛语料 ∪ 轻量赛程的范围内补集（补集成员无完赛语料行，赛季留空）。"""
    population: dict[str, tuple[str, str, datetime | None]] = dict(universe)
    for sid, (competition, kickoff, _first_day, _has_goals) in catalog.items():
        population.setdefault(sid, (competition, "", kickoff))
    return population


def load_corpus_faces(
    store: CorpusStore, universe: dict[str, tuple[str, str, datetime]]
) -> tuple[CorpusFaces, dict[str, tuple[str, str, datetime | None]]]:
    """读齐各银层面与原件/bronze 台账（全部只读）；连同母体一起返回。"""
    ro = open_checkpoint_readonly(store)
    duck = open_duck(store.root)
    try:
        catalog = load_catalog_scope(
            duck, silver_glob(store, srct_silver.CATALOG_DATASET)
        )
        population = held_population(universe, catalog)
        bronze, fresh = bronze_presence(store, ro, RAW_DATASETS, set(population))
        return (
            CorpusFaces(
                catalog=catalog,
                analysis=load_analysis(duck, silver_glob(store, srct.ANALYSIS_DATASET)),
                detail=load_detail(duck, silver_glob(store, srct.DETAIL_DATASET)),
                xg=load_xg(duck, silver_glob(store, srct_silver.XG_DATASET)),
                quotes=load_quote_markets(
                    duck, silver_glob(store, srct_market.MARKET_DATASET)
                ),
                raw=raw_presence(ro, RAW_DATASETS),
                bronze=bronze,
                bronze_fresh=fresh,
            ),
            population,
        )
    finally:
        duck.close()
        ro.close()


def evidence_of(
    sid: str, kickoff: datetime | None, in_universe: bool, faces: CorpusFaces
) -> HeldEvidence:
    """读到的各面 → 该 sid 的证据。"""
    catalog = faces.catalog.get(sid)
    return HeldEvidence(
        kickoff=kickoff,
        in_universe=in_universe,
        catalog=catalog[1:] if catalog is not None else None,
        analysis=faces.analysis.get(sid),
        detail=faces.detail.get(sid),
        xg=faces.xg.get(sid),
        quotes=faces.quotes.get(sid, set[str]()),
        raw={name for name, sids in faces.raw.items() if sid in sids},
        bronze={name for name, sids in faces.bronze.items() if sid in sids},
    )


def raw_endpoint_of(dataset: str, key: str) -> str | None:
    """(银层数据集, 键) → 原件端点（赛程目录的原件是按日日页，不按 sid，None）。"""
    if dataset == "match_analysis":
        return srct.ANALYSIS_DATASET
    if dataset == "match_detail":
        return srct.DETAIL_DATASET
    if dataset == "market_quote":
        return RAW_OF_MARKET.get(key)
    if dataset == "xg_observation":
        return srct.STATS_DATASET
    return None


def _unparsed_detail(raw_name: str, ev: HeldEvidence) -> str:
    return (
        "bronze 缺行（坏页/解析失败）" if raw_name not in ev.bronze else "silver 无行"
    )


def _at_or_after(observed: datetime, kickoff: datetime | None) -> bool:
    """观测时刻不早于开球（银层带时区、完赛语料 naive，都按北京墙钟解读）。"""
    if kickoff is None:
        return True
    aware = kickoff.replace(tzinfo=_BJ) if kickoff.tzinfo is None else kickoff
    return observed >= aware


def _xg_close(left: float | None, right: float | None) -> bool:
    return left is None or right is None or abs(left - right) < _XG_TOLERANCE


#: 详情页的键 → (是否赛后事实, 可用性取法)；场地/名单按可读时间判，其余按性质
class _Emitter(Protocol):
    def __call__(
        self, dataset: str, key: str, verdict: str, detail: str = ""
    ) -> None: ...


#: 详情页的键 → 是否赛后事实；场地/名单按可读时间判，其余按性质
_DETAIL_KEYS: tuple[tuple[str, bool], ...] = (
    ("venue", False),
    ("lineup", False),
    ("tech", True),
    ("events", True),
    ("xg", True),
)


def _classify_catalog(emit: _Emitter, ev: HeldEvidence) -> None:
    """赛程目录（原件是按日的日页，不按 sid 键；只看银层与时点）。"""
    if ev.catalog is None:
        if ev.in_universe:
            emit(
                "day_catalog", "schedule", HELD_CONFLICT, "完赛语料有而 day_catalog 无"
            )
        return
    catalog_kickoff, first_day, has_goals = ev.catalog
    same_kickoff = (
        catalog_kickoff is None
        or ev.kickoff is None
        or catalog_kickoff.replace(tzinfo=None) == ev.kickoff.replace(tzinfo=None)
    )
    if not same_kickoff:
        emit("day_catalog", "schedule", HELD_CONFLICT, "开球与完赛语料不一致")
    elif (
        first_day is not None
        and ev.kickoff is not None
        and first_day > ev.kickoff.strftime("%Y-%m-%d")
    ):
        emit("day_catalog", "schedule", HELD_POST_MATCH_ONLY, "首个收录日页晚于开球日")
    else:
        emit("day_catalog", "schedule", HELD_PROMOTED)
    if has_goals:
        emit("day_catalog", "goals", HELD_POST_MATCH_ONLY)
    elif ev.in_universe:
        emit("day_catalog", "goals", HELD_CONFLICT, "完赛语料有比分而目录无比分")


def _classify_analysis(emit: _Emitter, ev: HeldEvidence) -> None:
    """分析页：取数时刻的状态——观测不早于开球就是赛后状态。"""
    raw_name = srct.ANALYSIS_DATASET
    if raw_name not in ev.raw:
        emit("match_analysis", "analysis", HELD_MISSING_RAW)
    elif ev.analysis is None:
        emit(
            "match_analysis", "analysis", HELD_UNPARSED, _unparsed_detail(raw_name, ev)
        )
    elif not ev.analysis[1]:
        emit("match_analysis", "analysis", HELD_UNPARSED, "页无内容")
    elif _at_or_after(ev.analysis[0], ev.kickoff):
        emit(
            "match_analysis",
            "analysis",
            HELD_POST_MATCH_ONLY,
            "取数不早于开球（赛后状态）",
        )
    else:
        emit("match_analysis", "analysis", HELD_PROMOTED)


def _classify_detail(emit: _Emitter, ev: HeldEvidence) -> None:
    """详情页：场地 / 名单 / 技统 / 事件 / xG。"""
    detail_raw = srct.DETAIL_DATASET in ev.raw
    row = ev.detail
    for key, post_match in _DETAIL_KEYS:
        if not detail_raw:
            emit("match_detail", key, HELD_MISSING_RAW)
            continue
        if row is None:
            emit(
                "match_detail",
                key,
                HELD_UNPARSED,
                _unparsed_detail(srct.DETAIL_DATASET, ev),
            )
            continue
        usable = {
            "venue": row.static,
            "lineup": row.starters,
            "tech": row.tech_rows > 0,
            "events": row.events > 0,
            "xg": row.has_xg,
        }[key]
        if not usable:
            emit("match_detail", key, HELD_UNPARSED, "页无该项内容")
        elif post_match:
            emit("match_detail", key, HELD_POST_MATCH_ONLY, "赛后事实")
        elif _at_or_after(row.observed_at, ev.kickoff):
            detail = (
                "终版名单，可读时间晚于开球" if key == "lineup" else "取数不早于开球"
            )
            emit("match_detail", key, HELD_POST_MATCH_ONLY, detail)
        else:
            emit("match_detail", key, HELD_PROMOTED)


def _classify_market(emit: _Emitter, ev: HeldEvidence) -> None:
    """盘口：初盘是源时钟事实，进了银层即转正。"""
    for market in ("ah", "ou"):
        raw_name = RAW_OF_MARKET[market]
        if raw_name not in ev.raw:
            emit("market_quote", market, HELD_MISSING_RAW)
        elif market not in ev.quotes:
            emit("market_quote", market, HELD_UNPARSED, _unparsed_detail(raw_name, ev))
        else:
            emit("market_quote", market, HELD_PROMOTED)


def _classify_xg(emit: _Emitter, ev: HeldEvidence) -> None:
    """XG 观测（统计页来源）：赛后事实；与详情页 xG 不一致=有冲突。"""
    stats_raw = srct.STATS_DATASET
    if stats_raw not in ev.raw:
        emit("xg_observation", "xg", HELD_MISSING_RAW)
    elif ev.xg is None:
        emit("xg_observation", "xg", HELD_UNPARSED, _unparsed_detail(stats_raw, ev))
    elif not ev.xg[0]:
        emit("xg_observation", "xg", HELD_UNPARSED, "统计页无 xG")
    elif (
        ev.detail is not None
        and ev.detail.has_xg
        and not (
            _xg_close(ev.xg[1], ev.detail.xg_home)
            and _xg_close(ev.xg[2], ev.detail.xg_away)
        )
    ):
        emit("xg_observation", "xg", HELD_CONFLICT, "与详情页 xG 不一致")
    else:
        emit("xg_observation", "xg", HELD_POST_MATCH_ONLY)


def classify_sid(
    sid: str, competition: str, season: str, ev: HeldEvidence
) -> list[dict[str, object]]:
    """一个 sid → 逐 (数据集, 键) 的分类行；时点判据见 ``TIME_CRITERIA``。"""
    out: list[dict[str, object]] = []

    def emit(dataset: str, key: str, verdict: str, detail: str = "") -> None:
        out.append(
            {
                "sid": sid,
                "competition": competition,
                "season": season,
                "dataset": dataset,
                "key": key,
                "class": verdict,
                "detail": detail,
            }
        )

    _classify_catalog(emit, ev)
    if not ev.in_universe:
        return out  # 轻量补集：深端点从未在采集范围内，只盘赛程目录
    _classify_analysis(emit, ev)
    _classify_detail(emit, ev)
    _classify_market(emit, ev)
    _classify_xg(emit, ev)
    return out


def classify_held(
    population: dict[str, tuple[str, str, datetime | None]],
    faces: CorpusFaces,
    universe_keys: set[str],
) -> list[dict[str, object]]:
    """
    母体逐 sid → 全部逐键分类行（sid 升序）。

    ``universe_keys``=有完赛语料行的 sid（其余是轻量补集成员）。
    """
    keys: list[dict[str, object]] = []
    for sid in sorted(population):
        competition, season, kickoff = population[sid]
        ev = evidence_of(sid, kickoff, sid in universe_keys, faces)
        keys.extend(classify_sid(sid, competition, season, ev))
    return keys


def _nested(counter: Counter[tuple[str, str]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = defaultdict(dict)
    for (outer, verdict), count in sorted(counter.items()):
        out[outer][verdict] = count
    return dict(out)


def summarize_held(
    keys: Sequence[dict[str, object]], population_size: int, faces: CorpusFaces
) -> dict[str, object]:
    """逐键结果 → 汇总（纯计算）：按类、按数据集×类、按赛事×类的计数与判据说明。"""
    by_class: Counter[str] = Counter(str(row["class"]) for row in keys)
    by_dataset: Counter[tuple[str, str]] = Counter(
        (str(row["dataset"]), str(row["class"])) for row in keys
    )
    by_competition: Counter[tuple[str, str]] = Counter(
        (str(row["competition"]), str(row["class"])) for row in keys
    )
    return {
        "population": population_size,
        "keys": len(keys),
        "classes": HELD_CLASS_LABELS,
        "by_class": {name: by_class[name] for name in HELD_CLASSES},
        "by_dataset": _nested(by_dataset),
        "by_competition": _nested(by_competition),
        "time_criteria": TIME_CRITERIA,
        "bronze_index_fresh": dict(sorted(faces.bronze_fresh.items())),
        "raw_sids": {name: len(sids) for name, sids in sorted(faces.raw.items())},
    }


def missing_raw_rows(keys: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    """「真正缺原件」逐键清单（交票 05 补采母体）：端点、缺在哪一层。"""
    rows: list[dict[str, object]] = []
    for row in keys:
        if row["class"] != HELD_MISSING_RAW:
            continue
        endpoint = raw_endpoint_of(str(row["dataset"]), str(row["key"]))
        if endpoint is None:
            continue
        rows.append(
            {
                "sid": row["sid"],
                "competition": row["competition"],
                "season": row["season"],
                "dataset": row["dataset"],
                "key": row["key"],
                "endpoint": endpoint,
                "missing_at": "raw",
            }
        )
    return rows


# ---- 端点盘点（纯计算） ----

#: 端点名 → 一句话用途说明
ENDPOINT_USES: dict[str, str] = {
    "ah": "亚盘多庄页：初/即时/终三组盘口与水位",
    "ou": "大小球多庄页：同上",
    "stats": "赛后技统（详情页 tech 行；旧端点=统计页 47 键）",
    "xg": "xG（统计页或详情页）",
}


def _flag(value: bool) -> int:
    return 1 if value else 0


def endpoint_states(
    population: Mapping[str, tuple[str, str, datetime | None]],
    lines: dict[str, srct.DayLine],
    faces: CorpusFaces,
) -> list[dict[str, object]]:
    """
    母体逐 sid → 四端点的 [日页声明, 原件, bronze, 银层]（1/0）。

    日页对技统/xG 无声明，记 None。

    日页声明取归档完场页的亚让/进球数列（该页展示的收盘线；空=源站未给盘口线）。
    """
    states: list[dict[str, object]] = []
    for sid in sorted(population):
        competition, season, kickoff = population[sid]
        raw = {name for name, sids in faces.raw.items() if sid in sids}
        bronze = {name for name, sids in faces.bronze.items() if sid in sids}
        detail = faces.detail.get(sid)
        xg = faces.xg.get(sid)
        quotes = faces.quotes.get(sid, set[str]())
        line = lines.get(sid)
        stats_raw = any(name in raw for name in STATS_RAW)
        stats_bronze = any(name in bronze for name in STATS_RAW)
        states.append(
            {
                "sid": sid,
                "competition": competition,
                "season": season,
                "kickoff": kickoff.isoformat() if kickoff is not None else None,
                "ah": [
                    None if line is None else _flag(bool(line.hdp)),
                    _flag(RAW_OF_MARKET["ah"] in raw),
                    _flag(RAW_OF_MARKET["ah"] in bronze),
                    _flag("ah" in quotes),
                ],
                "ou": [
                    None if line is None else _flag(bool(line.ou)),
                    _flag(RAW_OF_MARKET["ou"] in raw),
                    _flag(RAW_OF_MARKET["ou"] in bronze),
                    _flag("ou" in quotes),
                ],
                "stats": [
                    None,
                    _flag(stats_raw),
                    _flag(stats_bronze),
                    _flag(detail is not None and detail.tech_rows > 0),
                ],
                "xg": [
                    None,
                    _flag(stats_raw),
                    _flag(stats_bronze),
                    _flag(
                        (xg is not None and xg[0])
                        or (detail is not None and detail.has_xg)
                    ),
                ],
                "day_status": line.status if line is not None else None,
                "lines": {"ah": line.hdp, "ou": line.ou} if line is not None else None,
            }
        )
    return states


def summarize_endpoints(
    states: Sequence[dict[str, object]], competition: str, expected_missing: int | None
) -> dict[str, object]:
    """逐 sid 端点态 → 汇总：各层有/缺、链路断在哪一层、与规格冻结缺项数的对账。"""
    total = len(states)
    endpoints: dict[str, dict[str, object]] = {}
    for name, use in ENDPOINT_USES.items():
        declared = raw = bronze = silver = 0
        with_line = 0
        chain: Counter[str] = Counter()
        patterns: Counter[str] = Counter()
        for state in states:
            flags = cast("list[int | None]", state[name])
            if flags[0] is not None:
                with_line += 1
                declared += flags[0]
            raw += int(flags[1] or 0)
            bronze += int(flags[2] or 0)
            silver += int(flags[3] or 0)
            if not flags[1]:
                chain["no_raw"] += 1
            elif not flags[2]:
                chain["raw_without_bronze"] += 1
            elif not flags[3]:
                chain["bronze_without_silver"] += 1
            else:
                chain["silver"] += 1
            patterns["".join("-" if flag is None else str(flag) for flag in flags)] += 1
        cell: dict[str, object] = {
            "use": use,
            "declared": declared,
            "with_day_line": with_line,
            "raw": raw,
            "bronze": bronze,
            "silver": silver,
            "silver_missing": total - silver,
            "chain": dict(chain),
            "patterns": dict(sorted(patterns.items())),
        }
        if expected_missing is not None:
            cell["expected_missing"] = expected_missing
            cell["reconciled"] = total - silver == expected_missing
        endpoints[name] = cell
    return {
        "competition": competition,
        "population": total,
        "columns": ["declared", "raw", "bronze", "silver"],
        "endpoints": endpoints,
    }
