"""
Gold 特征面构建器（backtest-decade B 相，spec User Story 6-12）。

语料树 ``gold/goalx/match_features``：fixture 粒度一行一场、特征列平铺
（_meta 版本戳 + 输入 silver digest 钉死；确定性排序 → 字节级幂等重建，
silver 同款舞步）。输入全经 duckdb 只读桥（silver 视图 + goalx.* ATTACH
只读）；gold 写入只落语料树 parquet，运行面永不写（ADR-0011）。

**时代分层（era 常量唯一落点，下游只读 era 字段）**：断点 = 1x2 轨迹
起点 2023/24（实测 2023-24 起步 115 场/2024-25 全季 4,491 场）。
- ``psc_proxy``（2023-24 前）：欧赔收盘正典 = fdhist PSC（收盘代理）/
  PSH（开盘）/AvgC，经 corpus_gate.match_fixtures v3 名字身份配对。
- ``trajectory``（2023-24 起）：正典 = 语料轨迹派生收盘。两族配对可得
  时并存，era 字段声明哪族是正典（era 对照量化留给 D 相，PSC≠轨迹末价
  的已知局限不在 gold 逐场调和）。

**轨迹收盘族全时代物化（票 15，autoresearch §4.1#1）**：``close1x2_*``
六列不再按 era 门控——1x2 轨迹在场（2016-17 起）的场次一律物化，早季
行（era1）获得共识三列作为稳健锚消费面（EM-1 复算/H8 重扫），era 正典
声明不变。共识口径 = 桥接票（edge-audit 21）语义：逐书 ``published_at
≤ kickoff`` 末笔（并列按 ``(published_at, source_order)`` 决胜）→ 逐书
Shin 去水（``odds_math.shin_implied`` 单一真相源）→ 跨书均值；零资格
书整组留空（绝不为 0）。

**PIT 纪律（无前视断言，违规即构建失败）**：逐行 ``pit_max_ms`` = 所用
PIT 类输入（轨迹收盘与 1h/24h 切片的 published_at）最大值，断言晚于
开球即失败——恰开球行放行（源侧收盘快照惯例，资格线与生产
``clv.srct_closing_prob`` 同为 ≤ kickoff，票 15 对齐）。非 PIT 类输入
的防前视面：market_quote 初/终盘组=页面定义的盘前价（latest 组不进
特征）；fdhist PSC 族=定义在收盘时点；xG/比分/半场技统=赛后观测
（标签侧，列名自明，决策面禁用）。
价格面无统一准入谓词（与新闻面单一真相源 ingest/news_pit.``pit_admitted``
分面，票 11 互指注记）：本段逐行断言（各源纪元纪律）+ quote_evidence/
srct_asof 的 as-of 读侧重放即价格面的 PIT 防线。

**卫生接线（A4/A5 单一取数口，不散写第二份语义）**：行政判赛命中 →
``admin_excluded=true`` 且不消费该 hist 行任何特征；fdhist 全族 odds 列
经 ``psc_mature`` 成熟度门（同一 CSV 回填滞后，未成熟=暂定置空；today
入 _meta 审计）。引擎训练集过滤 = 票 14（C 相），gold 只标不改。

**xG 源纪律**：Understat（2014+，xg 总值）主源、源T stats
（xg_observation，2024/25+）近代源；单场严禁混源——一行一源
（``xg_source`` 标记，主源优先），配对缺席诚实留空不补（2023/24
非五大缺口即留空）。understat 配对（批 3 起）= 双侧真名经学习映射
（≥5 票）走名字身份轮 + **禁比分+日期兜底**——无双侧可信身份不入
Gold（审计 427 错场根因即旧空名侧兜底）；fdhist 兜底保留但遇已知
双方名冲突拒配（4 错场全走兜底）。

pyarrow 无官方 stub（同 silver 先例）。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import duckdb
import pyarrow as pa

from goalx_backend.data import far_rows, read_manifest
from goalx_backend.data.corpus_gate import (
    ANCHOR_BOOK,
    FD_TO_LEAGUE,
    LEAGUE_TO_FD,
    UNDERSTAT_VOTE_MIN,
    FixtureRow,
    HistRow,
    PairingPolicy,
    match_fixtures,
)
from goalx_backend.data.corpus_store import (
    GOLD_DATASET,
    GOLD_PROVIDER,
    CorpusStore,
)
from goalx_backend.data.hygiene import admin_exclusions, is_admin_excluded, psc_mature
from goalx_backend.data.ingest.srct_market import MARKET_AH
from goalx_backend.data.ingest.srct_odds import (
    NO_SHARP_AH_ANCHOR,
    SHARP_AH_ANCHOR_CASCADE,
    SHARP_AH_ANCHOR_CIDS,
    SPACE_AH,
    beijing_ms,
    select_sharp_ah_anchor,
)
from goalx_backend.data.leagues import (
    ERA_PSC_PROXY,
    ERA_TRAJECTORY,
    ERA_TRAJECTORY_SEASON,
)
from goalx_backend.data.results import UNDERSTAT_LEAGUES
from goalx_backend.data.sale_clock import (
    BEIJING,
    INPLAY_LEAD_MS,
    SALE_DAY_CLOSE,
    SALE_DAY_OPEN,
    sale_stop_ms,
)
from goalx_backend.data.silver import (
    dataset_digest,
    write_dataset_meta,
    write_partition,
)
from goalx_backend.db import table_exists, utc_now_iso
from goalx_backend.odds_math import shin_implied

# 数据集身份 GOLD_PROVIDER/GOLD_DATASET 唯一落点=corpus_store（防环，见其注释）
# v2（票 15）：close1x2_cons_* 三列改桥接口径（逐书 Shin→跨书均值，≤ 开球
# 资格线）且全时代物化——era2 行数值相对 v1（中位数 1/odds 归一）有语义变更
# v3（srct-identity-repair 批 3）：配对身份面语义变更——understat 主源补
# 真名走名字身份轮（≥5 票双语映射、禁比分+日期兜底），fdhist 兜底遇已知
# 双方名冲突拒配；错配行（审计 427+2/4+行政误排）随之修正或隔离
GOLD_VERSION = "gold_features_v5"

# ---- 时代分层常量（spec 实现决策：集中一处，下游只读 era 字段）----
# 定义落零依赖叶子 data/leagues.py（票 13：evaluation 下层经叶子引，本模块
# 传递依赖 data.ingest 对分层执法不可达），顶部再导出=公共面不变

# 轨迹切片窗（开球前）：1h / 24h
SLICE_1H_MS = 3_600_000
SLICE_24H_MS = 86_400_000
# 轨迹锚：1x2 = 门②同锚（corpus_gate.ANCHOR_BOOK 单一真相源）；AH = 尖锐锚级联
# （cid47 平博 → cid3 皇冠 → cid31 利记，严禁 cid8 软锚）。
E1X2_ANCHOR = ANCHOR_BOOK
_SHARP_AH_IDS_SQL = ", ".join(
    f"'srct:{SPACE_AH}:{cid}'" for cid in SHARP_AH_ANCHOR_CIDS
)
#: 切片读口的锚书面（取价语句与其远期行记账共用同一份字面量）。整体带外层
#: 括号：它要和外层条件以 AND 相接，裸的 `(…) OR (…)` 会把后面的条件只粘到
#: 后一支上（远期行隔离曾因此只对 AH 臂生效——test_far_rows 钉住）
_ANCHOR_SCOPE_SQL = (
    f"((e.market = '1x2' AND e.bookmaker_id = '{E1X2_ANCHOR}')"
    f" OR (e.market = 'ah' AND e.bookmaker_id IN ({_SHARP_AH_IDS_SQL})))"
)
# understat 主源赛季下界（2014+ 语料窗内全量取）；源T stats xG 近代源
# 稳定季下界（story 10：2024/25+，早季缺口诚实留空不补）
UNDERSTAT_SEASON_MIN = 2014
SRCT_XG_SEASON_MIN = "2024-25"

DuckCon = duckdb.DuckDBPyConnection


def _f64(name: str) -> pa.Field:
    return pa.field(name, pa.float64())


def _i32(name: str) -> pa.Field:
    return pa.field(name, pa.int32())


_SCHEMA = pa.schema(
    [
        # 身份 + 标签（home/away_goals 与半场/技统 = 赛后观测，标签侧）
        pa.field("sid", pa.string()),
        pa.field("league", pa.string()),
        pa.field("kickoff", pa.timestamp("ms")),  # 北京墙钟 naive（同 universe）
        pa.field("season", pa.string()),
        pa.field("home", pa.string()),
        pa.field("away", pa.string()),
        pa.field("home_goals", pa.int16()),
        pa.field("away_goals", pa.int16()),
        pa.field("stage", pa.string()),
        pa.field("era", pa.string()),  # psc_proxy / trajectory（正典声明）
        pa.field("admin_excluded", pa.bool_()),
        pa.field("pit_max_ms", pa.int64()),  # PIT 类输入最大时间戳（无则 None）
        # Elo（票 78 elo_self 赛前值，sid 直连）
        _f64("elo_home_pre"),
        _f64("elo_away_pre"),
        # xG（标签侧；一行一源，严禁混源）
        _f64("xg_home"),
        _f64("xg_away"),
        pa.field("xg_source", pa.string()),  # understat / srct / None
        # fdhist 欧赔（era1 正典；配对行；成熟度门内整族置空）
        _f64("psc_home"),
        _f64("psc_draw"),
        _f64("psc_away"),
        _f64("psh_home"),
        _f64("psh_draw"),
        _f64("psh_away"),
        _f64("avgc_home"),
        _f64("avgc_draw"),
        _f64("avgc_away"),
        # fdhist 26 扩展列（S12：O/U 均值开收 + 亚盘均值两端点 + 标签侧技统）
        _f64("fd_avg_ou_over"),
        _f64("fd_avg_ou_under"),
        _f64("fd_avgc_ou_over"),
        _f64("fd_avgc_ou_under"),
        _f64("fd_ah_line"),
        _f64("fd_avg_ah_home"),
        _f64("fd_avg_ah_away"),
        _f64("fd_ahc_line"),
        _f64("fd_avgc_ah_home"),
        _f64("fd_avgc_ah_away"),
        pa.field("fd_hthg", pa.int16()),
        pa.field("fd_htag", pa.int16()),
        pa.field("fd_htr", pa.string()),
        pa.field("fd_referee", pa.string()),
        pa.field("fd_shots_home", pa.int16()),
        pa.field("fd_shots_away", pa.int16()),
        pa.field("fd_sot_home", pa.int16()),
        pa.field("fd_sot_away", pa.int16()),
        pa.field("fd_corners_home", pa.int16()),
        pa.field("fd_corners_away", pa.int16()),
        pa.field("fd_fouls_home", pa.int16()),
        pa.field("fd_fouls_away", pa.int16()),
        pa.field("fd_yellow_home", pa.int16()),
        pa.field("fd_yellow_away", pa.int16()),
        pa.field("fd_red_home", pa.int16()),
        pa.field("fd_red_away", pa.int16()),
        # 轨迹派生欧赔收盘（全时代轨迹在场即物化，票 15；era2 正典/era1
        # 稳健锚面；cid177 锚原值 + 逐书 Shin→跨书均值共识）
        _i32("close1x2_books"),
        _f64("close1x2_h"),
        _f64("close1x2_d"),
        _f64("close1x2_a"),
        _f64("close1x2_cons_h"),
        _f64("close1x2_cons_d"),
        _f64("close1x2_cons_a"),
        # W0-3 Bug 4：竞彩停售锚（SaleStop ≤ 22:00 CST）决策时点欧赔切片
        _f64("salestop1x2_h"),
        _f64("salestop1x2_d"),
        _f64("salestop1x2_a"),
        _f64("salestop1x2_cons_h"),
        _f64("salestop1x2_cons_d"),
        _f64("salestop1x2_cons_a"),
        # 临场切片（1x2 锚 + AH 锚轨迹，开球前 1h/24h 时点报价）
        _f64("q1h1x2_h"),
        _f64("q1h1x2_d"),
        _f64("q1h1x2_a"),
        _f64("q24h1x2_h"),
        _f64("q24h1x2_d"),
        _f64("q24h1x2_a"),
        _f64("q1hah_line"),
        _f64("q1hah_home_water"),
        _f64("q1hah_away_water"),
        _f64("q24hah_line"),
        _f64("q24hah_home_water"),
        _f64("q24hah_away_water"),
        # AH/OU 收盘族（market_quote 盘1；中位数共识 + 分歧度 + cid47→3→31 尖锐锚）
        _i32("ah_n_books"),
        _f64("ah_open_line_med"),
        _f64("ah_close_line_med"),
        _f64("ah_line_drift"),
        _f64("ah_close_dispersion"),
        _f64("ah_close_home_water_med"),
        _f64("ah_close_away_water_med"),
        pa.field("ah_anchor_bookmaker_id", pa.string()),
        pa.field("ah_anchor_tier", pa.string()),
        pa.field("ah_slice_anchor_bookmaker_id", pa.string()),
        pa.field("ah_slice_anchor_tier", pa.string()),
        _f64("ah_anchor_open_line"),
        _f64("ah_anchor_close_line"),
        _f64("ah_anchor_drift"),
        _f64("ah_anchor_close_home_water"),
        _f64("ah_anchor_close_away_water"),
        _f64("stop_ou_line"),
        _f64("stop_ou_home_water"),
        _f64("stop_ou_away_water"),
        _i32("ou_n_books"),
        _f64("ou_open_line_med"),
        _f64("ou_close_line_med"),
        _f64("ou_line_drift"),
        _f64("ou_close_dispersion"),
        _f64("ou_close_over_water_med"),
        _f64("ou_close_under_water_med"),
        # 相位计数（多庄页矩阵变价事件；early/pre=盘前两态，inplay=场内）
        _i32("ah_n_early"),
        _i32("ah_n_pre"),
        _i32("ah_n_inplay"),
        _i32("ou_n_early"),
        _i32("ou_n_pre"),
        _i32("ou_n_inplay"),
        pa.field("version", pa.string()),
    ]
)


@dataclass
class GoldBuildReport:
    """一次 match_features 重物化报告（CLI/审计面）。"""

    gold_version: str = GOLD_VERSION
    built_at: str = ""
    rows: int = 0
    era_psc_proxy_rows: int = 0
    era_trajectory_rows: int = 0
    fd_paired: int = 0
    fd_immature: int = 0  # 配对行被成熟度门截走（odds 族整族置空）
    fd_fallback_refused: int = 0  # 兜底命中但已知双方名冲突拒配（批 3）
    admin_flagged: int = 0
    xg_understat: int = 0
    xg_srct: int = 0
    # understat 配对面（批 3 名字身份轮；全部 via_name，弃配三桶分列）
    understat_paired: int = 0
    understat_no_mapping: int = 0  # 队名未学得映射（票数不足）——诚实留空
    understat_no_candidate: int = 0  # 已映射但无比分/日期±3 候选（含 2 待裁）
    understat_ambiguous: int = 0
    elo_rows: int = 0
    close1x2_rows: int = 0
    # 逐季覆盖率（票 15 验收）：season → fixtures=共识在场场次 /
    # books=贡献书数（去重）/ quotes=贡献（sid, 书）对数
    close1x2_coverage: dict[str, dict[str, int]] = field(default_factory=dict)
    market_ah_rows: int = 0
    market_ou_rows: int = 0
    pit_rows: int = 0  # pit_max_ms 非空行（断言覆盖面）
    maturity_today: str = ""
    input_digests: dict[str, str] = field(default_factory=dict)
    face_inputs: dict[str, int] = field(default_factory=dict)
    #: 读侧隔离的远期行（``far_rows.IsolationLedger.report``：行数/sid 总数/有界
    #: sid 清单；零隔离=显式的 0）——收盘因隔离整组变空时，报告上能看出为什么
    isolated_far: dict[str, object] = field(default_factory=dict)
    #: 实际读入清单摘要（读了哪些文件、哪一版；整份在产物目录
    #: ``_read_manifest.json``）——拿不到时为空 dict（降级早退）
    read_manifest: dict[str, Any] = field(default_factory=dict)
    degraded: str | None = None


def fetch_fixtures(con: DuckCon) -> list[dict[str, Any]]:
    """fixture_universe 全量（含 hive 分区 season；era 与身份的底座）。"""
    rows = con.execute(
        """
        SELECT sid, league, kickoff, season, home, away,
               home_goals, away_goals, stage
        FROM fixture_universe
        WHERE kickoff IS NOT NULL
        ORDER BY kickoff, sid
        """
    ).fetchall()
    return [
        {
            "sid": str(r[0]),
            "league": str(r[1]),
            "kickoff": r[2],
            "season": str(r[3]),
            "home": str(r[4]),
            "away": str(r[5]),
            "home_goals": r[6],
            "away_goals": r[7],
            "stage": r[8],
        }
        for r in rows
    ]


# 收盘流式扫描批大小（票 15）：真树 1x2 资格收盘 ≈8.5M（sid, 书）对，
# 批式取行 + sid 分组流式聚合控内存（批内 ~10 万行 ≈ 数十 MB）。
_CLOSE_BATCH_ROWS = 100_000


class _CloseAcc:
    """单 sid 收盘累加器：(sid, bookmaker_id) 流序喂数，组末 finalize。"""

    def __init__(self) -> None:
        self.entry: dict[str, Any] = {}
        self._sums = [0.0, 0.0, 0.0]
        self._books = 0
        self._stop_sums = [0.0, 0.0, 0.0]
        self._stop_books = 0
        self.pit_ms: int | None = None
        self.coverage_books: set[str] = set()

    def add(self, book: str, close_q: dict[str, Any]) -> None:
        """一书的资格收盘：pit 面记账 + 锚原值 + 有效书 Shin 概率累加。"""
        t = close_q["t"]
        if t is not None and (self.pit_ms is None or t > self.pit_ms):
            self.pit_ms = t
        if book == E1X2_ANCHOR:
            self.entry["close1x2_h"] = close_q["h"]
            self.entry["close1x2_d"] = close_q["d"]
            self.entry["close1x2_a"] = close_q["a"]
        odds3 = (close_q["h"], close_q["d"], close_q["a"])
        if all(o is not None and o > 1.0 for o in odds3):
            probs = shin_implied(odds3)
            for i in range(3):
                self._sums[i] += probs[i]
            self._books += 1
            self.coverage_books.add(book)

    def add_salestop(self, book: str, stop_q: dict[str, Any]) -> None:
        """一书的 SaleStop（≤22:00 CST）快照：锚原值 + 逐书 Shin 共识累加。"""
        if book == E1X2_ANCHOR:
            self.entry["salestop1x2_h"] = stop_q["h"]
            self.entry["salestop1x2_d"] = stop_q["d"]
            self.entry["salestop1x2_a"] = stop_q["a"]
        odds3 = (stop_q["h"], stop_q["d"], stop_q["a"])
        if all(o is not None and o > 1.0 for o in odds3):
            probs = shin_implied(odds3)
            for i in range(3):
                self._stop_sums[i] += probs[i]
            self._stop_books += 1

    def finalize(self) -> tuple[dict[str, Any], int]:
        """组末落账：补书数/共识均值/SaleStop 共识/pit；返回 (特征条目, 贡献书数)。"""
        if self._books:
            n = self._books
            self.entry["close1x2_books"] = n
            self.entry["close1x2_cons_h"] = self._sums[0] / n
            self.entry["close1x2_cons_d"] = self._sums[1] / n
            self.entry["close1x2_cons_a"] = self._sums[2] / n
        if self._stop_books:
            ns = self._stop_books
            self.entry["salestop1x2_cons_h"] = self._stop_sums[0] / ns
            self.entry["salestop1x2_cons_d"] = self._stop_sums[1] / ns
            self.entry["salestop1x2_cons_a"] = self._stop_sums[2] / ns
        if self.pit_ms is not None:
            self.entry["pit_ms"] = self.pit_ms
        return self.entry, self._books


def _stream_close_groups(
    cur: duckdb.DuckDBPyConnection, absorb: Callable[[str, str, _CloseAcc], None]
) -> None:
    """收盘行流批式扫描：(sid, bookmaker_id) 序分组，组切换时回调 absorb。"""
    sid_cur = ""
    season_cur = ""
    acc: _CloseAcc | None = None
    while True:
        batch = cur.fetchmany(_CLOSE_BATCH_ROWS)
        if not batch:
            break
        for sid, book, season, close_q, stop_q in batch:
            if acc is None or sid != sid_cur:
                if acc is not None:
                    absorb(sid_cur, season_cur, acc)
                sid_cur, season_cur, acc = sid, season, _CloseAcc()
            if close_q is not None:  # None=该书零资格行（占位行，不入收盘面）
                acc.add(book, close_q)
            if stop_q is not None:
                acc.add_salestop(book, stop_q)
    if acc is not None:
        absorb(sid_cur, season_cur, acc)


def _trajectory_close(
    con: DuckCon,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, int]]]:
    """
    轨迹派生欧赔收盘（全时代，票 15 桥接口径）。

    逐书 ``published_at ≤ kickoff`` 末笔（arg_max 按
    ``(published_at, source_order)``——同刻并列后行胜，与 corpus_gate 门②
    取序及生产 ``clv.srct_closing_prob`` 资格线一致）→ 逐书 Shin 去水
    （``odds_math.shin_implied``）→ 跨书均值。锚（cid177）另存原值三元组
    （有效性不过滤，随行如实）；``pit_ms`` = 资格收盘最大 published_at。
    返回（sid → 特征条目, 逐季覆盖率）；零资格书 sid 不入条目（整组
    NULL，绝不为 0）。流序按 (sid, bookmaker_id) 定序——浮点累加顺序
    确定，幂等重建字节级一致。

    远期行（``published_at`` 早于开球 300 天以上，被回推一年的赛后价）读侧
    隔离，不参与末笔决胜：某书只剩远期行即零资格书（:mod:`goalx_backend.data.
    far_rows`）。隔离行数经 ``report`` 带出（``isolated_far``，gold _meta 入档）。
    """
    far = far_rows.far_predicate("epoch_ms(e.published_at)", "kickoffs.kickoff_ms")
    cur = con.execute(
        f"""
        WITH {_kickoffs_cte()},
        per_book AS (
            SELECT e.sid, e.bookmaker_id,
                   arg_max(
                       struct_pack(
                           h := e.odds_home, d := e.odds_draw, a := e.odds_away,
                           t := epoch_ms(e.published_at)
                       ),
                       struct_pack(
                           t := epoch_ms(e.published_at), o := e.source_order
                       )
                   ) FILTER (WHERE epoch_ms(e.published_at)
                                 <= kickoffs.kickoff_ms
                                 AND NOT {far}) AS close_q,
                   arg_max(
                       struct_pack(
                           h := e.odds_home, d := e.odds_draw, a := e.odds_away,
                           t := epoch_ms(e.published_at)
                       ),
                       struct_pack(
                           t := epoch_ms(e.published_at), o := e.source_order
                       )
                   ) FILTER (WHERE epoch_ms(e.published_at)
                                 <= kickoffs.sale_stop_ms
                                 AND NOT {far}) AS stop_q,
                   any_value(kickoffs.season) AS season
            FROM odds_change_event e
            JOIN kickoffs ON kickoffs.sid = e.sid
            WHERE e.market = '1x2'
            GROUP BY e.sid, e.bookmaker_id
        )
        SELECT sid, bookmaker_id, season, close_q, stop_q
        FROM per_book
        ORDER BY sid, bookmaker_id
        """  # noqa: S608 表名/列名全字面量；锚 id=模块常量
    )
    out: dict[str, dict[str, Any]] = {}
    season_books: dict[str, set[str]] = {}
    season_fixtures: dict[str, int] = {}
    season_quotes: dict[str, int] = {}

    def _absorb(sid: str, season: str, acc: _CloseAcc) -> None:
        """一个 sid 组的累加结果落账（条目 + 逐季覆盖计数）。"""
        entry, n_books = acc.finalize()
        if n_books:
            season_fixtures[season] = season_fixtures.get(season, 0) + 1
            season_quotes[season] = season_quotes.get(season, 0) + n_books
            season_books.setdefault(season, set()).update(acc.coverage_books)
        if entry:
            out[sid] = entry

    _stream_close_groups(cur, _absorb)
    _note_far_rows(con, "AND e.market = '1x2'", where="gold trajectory close")
    coverage = {
        season: {
            "fixtures": season_fixtures.get(season, 0),
            "books": len(books),
            "quotes": season_quotes.get(season, 0),
        }
        for season, books in season_books.items()
    }
    return out, coverage


def _kickoffs_cte() -> str:
    """全量场次 kickoff + sale_stop_ms CTE（单一真相源=data.sale_clock）。"""
    open_min = SALE_DAY_OPEN.hour * 60 + SALE_DAY_OPEN.minute
    close_hour = SALE_DAY_CLOSE.hour
    return f"""
        kickoffs AS (
            SELECT sid, season,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kickoff_ms,
                   CASE
                       WHEN EXTRACT(HOUR FROM kickoff) * 60
                            + EXTRACT(MINUTE FROM kickoff) >= {open_min}
                       THEN LEAST(
                           epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai')
                               - {INPLAY_LEAD_MS},
                           epoch_ms((DATE_TRUNC('day', kickoff)
                                     + INTERVAL '{close_hour} hours')
                                    AT TIME ZONE 'Asia/Shanghai')
                       )
                       ELSE LEAST(
                           epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai')
                               - {INPLAY_LEAD_MS},
                           epoch_ms((DATE_TRUNC('day', kickoff) - INTERVAL '1 day'
                                     + INTERVAL '{close_hour} hours')
                                    AT TIME ZONE 'Asia/Shanghai')
                       )
                   END AS sale_stop_ms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL
        )
    """  # noqa: S608 — 常量源自 data.sale_clock 模块


def _note_far_rows(con: DuckCon, scope: str, *, where: str) -> None:
    """
    这一读口实际读到的输入面里被隔离的远期行，逐 sid 记账（开球口径=收盘同款 CTE）。

    取价语句里远期行已被 ``NOT`` 滤掉，这里单独数一遍只为把它具名带出——
    没有这一步，一场的收盘因隔离整组变空时，报告上只看得到「少了」而不知道
    为什么。``scope``=模块内字面量的附加筛选（与取价语句同文）。
    """
    far = far_rows.far_predicate("epoch_ms(e.published_at)", "kickoffs.kickoff_ms")
    rows = con.execute(
        f"""
        WITH {_kickoffs_cte()}
        SELECT e.sid, count(*) FROM odds_change_event e
        JOIN kickoffs ON kickoffs.sid = e.sid
        WHERE {far} {scope}
        GROUP BY e.sid
        """  # noqa: S608 表名全字面量；scope=模块常量
    ).fetchall()
    for sid, count in rows:
        far_rows.note_isolated(str(sid), int(count), where=where)


def _record_slice_pair(
    out: dict[str, dict[str, Any]],
    sid: str,
    pairs: tuple[tuple[str, Any], ...],
    *,
    is_1x2: bool,
) -> None:
    entry = out.setdefault(sid, {"features": {}, "pit": None})
    pits = [int(q["t"]) for _, q in pairs if q is not None and q["t"] is not None]
    if pits:
        entry["pit"] = max(entry["pit"] or 0, *pits)
    fields = ("h", "d", "a") if is_1x2 else ("line", "home_water", "away_water")
    for prefix, q in pairs:
        if q is None:
            continue
        entry["features"][f"{prefix}_{fields[0]}"] = q["v1"]
        entry["features"][f"{prefix}_{fields[1]}"] = q["v2"]
        entry["features"][f"{prefix}_{fields[2]}"] = q["v3"]


def _anchor_slices(con: DuckCon) -> dict[str, dict[str, Any]]:
    """
    锚轨迹临场切片（全时代；1x2 锚轨迹 2023/24 起、早时代自然为空）。

    1x2 cid177 与 AH 尖锐级联锚（47 → 3 → 31，禁用 8），B 级源端时钟。
    1X2 取停售前 1h。AH 取开球前 1h 与停售较早者。长窗均为开球前 24h。
    末价（arg_max ≤ 界点，含等于。同刻并列按
    source_order 决胜）。条目 = {"features": 特征列, "pit": 最大 published_at}。
    """
    anchor_scope = _ANCHOR_SCOPE_SQL
    far = far_rows.far_predicate("epoch_ms(e.published_at)", "kickoffs.kickoff_ms")
    rows = con.execute(
        f"""
        WITH {_kickoffs_cte()}
        SELECT e.sid, e.market, e.bookmaker_id,
               arg_max(struct_pack(v1 := e.odds_home, v2 := e.odds_draw,
                                   v3 := e.odds_away, t := epoch_ms(e.published_at)),
                       struct_pack(t := epoch_ms(e.published_at), o := e.source_order))
                   FILTER (WHERE epoch_ms(e.published_at)
                               <= kickoffs.sale_stop_ms - {SLICE_1H_MS}) AS q1h,
               arg_max(struct_pack(v1 := e.odds_home, v2 := e.odds_draw,
                                   v3 := e.odds_away, t := epoch_ms(e.published_at)),
                       struct_pack(t := epoch_ms(e.published_at), o := e.source_order))
                   FILTER (WHERE epoch_ms(e.published_at)
                               <= kickoffs.kickoff_ms - {SLICE_24H_MS}) AS q24h,
               arg_max(struct_pack(v1 := e.line, v2 := e.home_water,
                                   v3 := e.away_water, t := epoch_ms(e.published_at)),
                       struct_pack(t := epoch_ms(e.published_at), o := e.source_order))
                   FILTER (WHERE epoch_ms(e.published_at)
                               <= LEAST(kickoffs.sale_stop_ms,
                                  kickoffs.kickoff_ms - {SLICE_1H_MS})) AS q1h_ah,
               arg_max(struct_pack(v1 := e.line, v2 := e.home_water,
                                   v3 := e.away_water, t := epoch_ms(e.published_at)),
                       struct_pack(t := epoch_ms(e.published_at), o := e.source_order))
                   FILTER (WHERE epoch_ms(e.published_at)
                               <= kickoffs.kickoff_ms - {SLICE_24H_MS}) AS q24h_ah
        FROM odds_change_event e
        JOIN kickoffs ON kickoffs.sid = e.sid
        WHERE {anchor_scope} AND NOT {far}
        GROUP BY e.sid, e.market, e.bookmaker_id
        """  # noqa: S608 锚 id/窗常量=模块常量
    ).fetchall()
    _note_far_rows(con, f"AND {anchor_scope}", where="gold anchor slices")
    out: dict[str, dict[str, Any]] = {}
    ah_candidates: dict[str, dict[str, tuple[Any, Any]]] = {}
    for sid, market, bookmaker_id, q1h, q24h, q1h_ah, q24h_ah in rows:
        sid_s = str(sid)
        if market == "1x2":
            _record_slice_pair(
                out, sid_s, (("q1h1x2", q1h), ("q24h1x2", q24h)), is_1x2=True
            )
        elif q1h_ah is not None or q24h_ah is not None:
            cid = str(bookmaker_id).rsplit(":", 1)[-1]
            ah_candidates.setdefault(sid_s, {})[cid] = (q1h_ah, q24h_ah)
    for sid_s, by_cid in ah_candidates.items():
        bm, tier, chosen = select_sharp_ah_anchor(by_cid)
        if chosen is not None:
            _record_slice_pair(
                out,
                sid_s,
                (("q1hah", chosen[0]), ("q24hah", chosen[1])),
                is_1x2=False,
            )
            out[sid_s]["features"]["ah_slice_anchor_bookmaker_id"] = bm
            out[sid_s]["features"]["ah_slice_anchor_tier"] = tier
    return out


def _decision_slices(con: DuckCon) -> dict[str, dict[str, Any]]:
    """B-only OU opening triplet from a single sharp book, never latest/close."""
    out = _anchor_slices(con)
    if not any(
        row[0] == "open_at" for row in con.execute("DESCRIBE market_quote").fetchall()
    ):
        return out
    rows = con.execute(f"""
        WITH {_kickoffs_cte()}
        SELECT m.sid, struct_pack(v1:=open_line,v2:=open_home_water,
            v3:=open_away_water,t:=epoch_ms(open_at)) AS q
        FROM market_quote m JOIN kickoffs k ON k.sid=m.sid
        WHERE market='ou' AND multi='盘1' AND cid IN ('47','3','31')
          AND epoch_ms(open_at)<=k.sale_stop_ms AND isfinite(open_at)
          AND isfinite(open_line) AND open_line>0
          AND isfinite(open_home_water) AND open_home_water>0
          AND isfinite(open_away_water) AND open_away_water>0
        QUALIFY row_number() OVER(PARTITION BY m.sid
            ORDER BY CASE cid WHEN '47' THEN 0 WHEN '3' THEN 1 ELSE 2 END,
            open_at DESC, observed_at ASC)=1
    """).fetchall()  # noqa: S608 - fixed shared kickoff CTE
    for sid, quote in rows:
        _record_slice_pair(out, str(sid), (("stop_ou", quote),), is_1x2=False)
    return out


def _market_family(
    con: DuckCon,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """
    AH/OU 收盘族（market_quote 盘1 行，全时代）。

    多书中位数终盘线/水、初→终漂移、分歧度（终盘线样本标准差），以及按
    ``cid47 -> cid3 -> cid31`` 优先级选出的尖锐亚盘锚（绝不拿 ``cid8`` 充当）。
    """
    anchor_cols = ",\n               ".join(
        f"any_value(struct_pack(ol := open_line, cl := close_line,"
        f" hw := close_home_water, aw := close_away_water))"
        f" FILTER (WHERE cid = '{cid}') AS anchor_{cid}"
        for cid, _ in SHARP_AH_ANCHOR_CASCADE
    )
    rows = con.execute(
        f"""
        SELECT sid, market,
               count(DISTINCT cid) AS n_books,
               median(close_line) AS close_line_med,
               stddev_samp(close_line) AS close_dispersion,
               median(open_line) AS open_line_med,
               median(close_home_water) AS close_home_water_med,
               median(close_away_water) AS close_away_water_med,
               {anchor_cols}
        FROM market_quote
        WHERE multi = '盘1' AND close_line IS NOT NULL
        GROUP BY sid, market
        """  # noqa: S608 cid 锚=模块常量
    ).fetchall()
    ah: dict[str, dict[str, Any]] = {}
    ou: dict[str, dict[str, Any]] = {}
    for (
        sid,
        market,
        n_books,
        close_med,
        disp,
        open_med,
        hw_med,
        aw_med,
        *anchor_vals,
    ) in rows:
        base: dict[str, Any] = {
            "n_books": int(n_books),
            "open_line_med": open_med,
            "close_line_med": close_med,
            "line_drift": (
                close_med - open_med
                if close_med is not None and open_med is not None
                else None
            ),
            "close_dispersion": disp,
        }
        if market == MARKET_AH:
            base["close_home_water_med"] = hw_med
            base["close_away_water_med"] = aw_med
            by_cid = {
                cid: val
                for (cid, _), val in zip(
                    SHARP_AH_ANCHOR_CASCADE, anchor_vals, strict=True
                )
            }
            anchor_id, anchor_tier, anchor = select_sharp_ah_anchor(by_cid)
            base["anchor_bookmaker_id"] = anchor_id
            base["anchor_tier"] = anchor_tier or NO_SHARP_AH_ANCHOR
            if anchor is not None:
                base["anchor_open_line"] = anchor["ol"]
                base["anchor_close_line"] = anchor["cl"]
                base["anchor_close_home_water"] = anchor["hw"]
                base["anchor_close_away_water"] = anchor["aw"]
                if anchor["cl"] is not None and anchor["ol"] is not None:
                    base["anchor_drift"] = anchor["cl"] - anchor["ol"]
            ah[str(sid)] = base
        else:
            base["close_over_water_med"] = hw_med
            base["close_under_water_med"] = aw_med
            ou[str(sid)] = base
    return ah, ou


def _phase_counts(con: DuckCon) -> dict[str, dict[str, int]]:
    """
    多庄页矩阵变价事件的相位计数（early/pre 盘前两态、inplay 场内）。

    内层键 = 最终列名（{market}_n_{phase}），装配侧直接 merge。不经 CTE
    别名（表名静态归属审只认登记表，JOIN fixture_universe 直接内联）。
    """
    rows = con.execute(
        """
        SELECT e.sid, e.market,
               count(*) FILTER (WHERE e.status = 'early'
                                  AND epoch_ms(e.published_at)
                                      < epoch_ms(fu.kickoff
                                                 AT TIME ZONE 'Asia/Shanghai')),
               count(*) FILTER (WHERE e.status = 'pre'
                                  AND epoch_ms(e.published_at)
                                      < epoch_ms(fu.kickoff
                                                 AT TIME ZONE 'Asia/Shanghai')),
               count(*) FILTER (WHERE e.status = 'inplay')
        FROM odds_change_event e
        JOIN fixture_universe fu ON fu.sid = e.sid AND fu.kickoff IS NOT NULL
        WHERE e.market IN ('ah', 'ou') AND e.status IN ('early', 'pre', 'inplay')
        GROUP BY e.sid, e.market
        """
    ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for sid, market, n_early, n_pre, n_inplay in rows:
        entry = out.setdefault(str(sid), {})
        mkt = str(market)
        entry[f"{mkt}_n_early"] = int(n_early)
        entry[f"{mkt}_n_pre"] = int(n_pre)
        entry[f"{mkt}_n_inplay"] = int(n_inplay)
    return out


def _elo_rows(con: DuckCon) -> dict[str, tuple[float, float]]:
    rows = con.execute(
        "SELECT sid, elo_home_pre, elo_away_pre FROM elo_self"
    ).fetchall()
    return {str(r[0]): (float(r[1]), float(r[2])) for r in rows if r[1] is not None}


def _srct_xg_rows(con: DuckCon) -> dict[str, tuple[float, float]]:
    """
    源T stats xG（近代源；sid 直连零映射风险）。

    季下界 2024/25（story 10 源纪律：源T stats xG 此季起稳定；早季缺口
    诚实留空，understat 主源覆盖）。`_unknown` 孤儿分区显式排除——hive
    分区串字典序 '_unknown' ≥ '2024-25'，不排则季门对孤儿 fail-open
    （correctness-review 2026-10-08 F1）。
    """
    rows = con.execute(
        f"""
        SELECT sid, xg_home, xg_away FROM xg_observation
        WHERE season >= '{SRCT_XG_SEASON_MIN}' AND season <> '_unknown'
          AND has_xg AND xg_home IS NOT NULL AND xg_away IS NOT NULL
        """  # noqa: S608 季下界/孤儿分区=模块常量
    ).fetchall()
    return {str(r[0]): (float(r[1]), float(r[2])) for r in rows}


# fdhist 配对取回列（odds 两族 + 标签侧面；配对经 match_fixtures v3）。
# 三个命名组即三段处置：欧赔三族（schema 同名、成熟度门）、fd odds 族
# （fd_ 前缀、成熟度门）、标签侧（fd_ 前缀、明示改名映射、不过门）
_HIST_EURO = (
    "psc_home",
    "psc_draw",
    "psc_away",
    "psh_home",
    "psh_draw",
    "psh_away",
    "avgc_home",
    "avgc_draw",
    "avgc_away",
)
_HIST_FD_ODDS = (
    "avg_ou_over",
    "avg_ou_under",
    "avgc_ou_over",
    "avgc_ou_under",
    "ah_line",
    "avg_ah_home",
    "avg_ah_away",
    "ahc_line",
    "avgc_ah_home",
    "avgc_ah_away",
)
_HIST_STATS: tuple[tuple[str, str], ...] = (  # (源列, gold 列)——显式映射
    ("hthg", "fd_hthg"),
    ("htag", "fd_htag"),
    ("htr", "fd_htr"),
    ("referee", "fd_referee"),
    ("shots_home", "fd_shots_home"),
    ("shots_away", "fd_shots_away"),
    ("shots_on_target_home", "fd_sot_home"),
    ("shots_on_target_away", "fd_sot_away"),
    ("corners_home", "fd_corners_home"),
    ("corners_away", "fd_corners_away"),
    ("fouls_home", "fd_fouls_home"),
    ("fouls_away", "fd_fouls_away"),
    ("yellow_home", "fd_yellow_home"),
    ("yellow_away", "fd_yellow_away"),
    ("red_home", "fd_red_home"),
    ("red_away", "fd_red_away"),
)
_HIST_COLUMNS = _HIST_EURO + _HIST_FD_ODDS + tuple(src for src, _ in _HIST_STATS)


def _fetch_fdhists(
    con: DuckCon | sqlite3.Connection,
) -> list[tuple[HistRow, dict[str, Any]]]:
    """
    运行面 hist_matches（11 重叠联赛、语料窗起、定序）。

    支持直接从标准库 ``sqlite3.Connection``（单进程单 libsqlite3）或 DuckDB
    连接读取，输出行序与解包语义逐位一致。
    """
    codes = ",".join(f"'{code}'" for code in LEAGUE_TO_FD.values())
    columns = ", ".join(
        (
            "competition",
            "match_date",
            "home_team",
            "away_team",
            "fthg",
            "ftag",
            *_HIST_COLUMNS,
        )
    )
    if isinstance(con, sqlite3.Connection):
        from goalx_backend.data.results import hist_all_dicts  # noqa: PLC0415

        allowed = set(LEAGUE_TO_FD.values())
        matched = [
            d
            for d in hist_all_dicts(con)
            if str(d.get("competition", "")) in allowed
            and str(d.get("match_date", ""))[:10] >= "2016-01-01"
            and d.get("fthg") is not None
            and d.get("ftag") is not None
        ]
        matched.sort(
            key=lambda d: (
                str(d.get("match_date", "")),
                str(d.get("competition", "")),
                str(d.get("home_team", "")),
                str(d.get("away_team", "")),
            )
        )
        rows = [
            (
                d.get("competition"),
                d.get("match_date"),
                d.get("home_team"),
                d.get("away_team"),
                d.get("fthg"),
                d.get("ftag"),
                *(d.get(c) for c in _HIST_COLUMNS),
            )
            for d in matched
        ]
    else:
        rows = []
        for sql in (
            f"""
            SELECT {columns}
            FROM hist_matches
            WHERE competition IN ({codes}) AND match_date >= '2016-01-01'
              AND fthg IS NOT NULL AND ftag IS NOT NULL
            ORDER BY match_date, competition, home_team, away_team
            """,  # noqa: S608
            f"""
            SELECT {columns}
            FROM goalx.hist_matches
            WHERE competition IN ({codes}) AND match_date >= '2016-01-01'
              AND fthg IS NOT NULL AND ftag IS NOT NULL
            ORDER BY match_date, competition, home_team, away_team
            """,  # noqa: S608
        ):
            try:
                rows = con.execute(sql).fetchall()
                break
            except duckdb.CatalogException:
                continue
    out: list[tuple[HistRow, dict[str, Any]]] = []
    for r in rows:
        if r[4] is None or r[5] is None:
            continue
        hist = HistRow(
            league_key=str(r[0]),
            match_date=str(r[1])[:10],
            home=str(r[2]),
            away=str(r[3]),
            goals_home=int(r[4]),
            goals_away=int(r[5]),
            psc_home=r[6],
            psc_draw=r[7],
            psc_away=r[8],
        )
        out.append((hist, {c: r[6 + i] for i, c in enumerate(_HIST_COLUMNS)}))
    return out


def fetch_understat(
    con: DuckCon | sqlite3.Connection,
) -> list[tuple[HistRow, tuple[float, float], dict[str, Any]]]:
    """
    Understat xG 主源行 → (HistRow 带双侧真名, (xg_home, xg_away), 溯源)。

    支持直接从标准库 ``sqlite3.Connection``（单进程单 libsqlite3）或 DuckDB
    连接读取，输出行序与解包语义逐位一致。
    """
    code_to_cn = {code: FD_TO_LEAGUE[fd] for fd, code in UNDERSTAT_LEAGUES.items()}
    codes = ",".join(f"'{code}'" for code in UNDERSTAT_LEAGUES.values())
    if isinstance(con, sqlite3.Connection):
        from goalx_backend.db import table_exists  # noqa: PLC0415

        if not table_exists(con, "understat_matches"):
            return []
        query = f"""
        SELECT league,
               COALESCE(
                   strftime('%Y-%m-%d', datetime_utc),
                   substr(trim(datetime_utc), 1, 10)
               ) AS d,
               home_team, away_team, goals_home, goals_away, xg_home, xg_away,
               match_id, home_team_id, away_team_id
        FROM understat_matches
        WHERE league IN ({codes}) AND CAST(season AS INTEGER) >= {UNDERSTAT_SEASON_MIN}
          AND xg_home IS NOT NULL AND xg_away IS NOT NULL
          AND goals_home IS NOT NULL AND goals_away IS NOT NULL
        ORDER BY league, d, goals_home, goals_away, home_team, away_team,
                 match_id
        """  # noqa: S608 联盟码/赛季下界=模块常量；match_id UNIQUE=全序
        rows = con.execute(query).fetchall()
    else:
        query = f"""
        SELECT league,
               strftime(CAST(datetime_utc AS TIMESTAMP), '%Y-%m-%d') AS d,
               home_team, away_team, goals_home, goals_away, xg_home, xg_away,
               match_id, home_team_id, away_team_id
        FROM goalx_catalog.understat_matches
        WHERE league IN ({codes}) AND CAST(season AS INTEGER) >= {UNDERSTAT_SEASON_MIN}
          AND xg_home IS NOT NULL AND xg_away IS NOT NULL
          AND goals_home IS NOT NULL AND goals_away IS NOT NULL
        ORDER BY league, d, goals_home, goals_away, home_team, away_team,
                 match_id
        """  # noqa: S608 联盟码/赛季下界=模块常量；match_id UNIQUE=全序
        try:
            rows = con.execute(query).fetchall()
        except duckdb.CatalogException:
            return []
    out: list[tuple[HistRow, tuple[float, float], dict[str, Any]]] = []
    for league, day, home, away, gh, ga, xh, xa, mid, hid, aid in rows:
        out.append(
            (
                HistRow(
                    league_key=code_to_cn.get(str(league), str(league)),
                    match_date=str(day),
                    home=str(home or ""),
                    away=str(away or ""),
                    goals_home=int(gh),
                    goals_away=int(ga),
                    psc_home=None,
                    psc_draw=None,
                    psc_away=None,
                ),
                (float(xh), float(xa)),
                {
                    "match_id": str(mid),
                    "home_team": str(home or ""),
                    "away_team": str(away or ""),
                    "home_team_id": None if hid is None else str(hid),
                    "away_team_id": None if aid is None else str(aid),
                },
            )
        )
    return out


def _fd_feature_row(ext: dict[str, Any], *, mature: bool) -> dict[str, Any]:
    """
    配对 hist 扩展列 → gold 特征列。

    未成熟 = odds 族（欧赔三族 + fd odds 族）整族置空；标签侧面（半场/
    技统/裁判）不过成熟度门。列名：欧赔三族与 schema 同名，其余 fd_ 前缀。
    """
    row: dict[str, Any] = {}
    for key in _HIST_EURO:
        row[key] = ext[key] if mature else None
    for key in _HIST_FD_ODDS:
        row[f"fd_{key}"] = ext[key] if mature else None
    for src_col, gold_col in _HIST_STATS:
        row[gold_col] = ext[src_col]
    return row


def _assert_no_lookahead(rows: list[tuple[int, dict[str, Any]]]) -> None:
    """
    PIT 纪律断言：pit_max_ms 非空行须不晚于开球，晚于即构建失败。

    恰开球（== kickoff）放行——源侧收盘快照惯例（资格线 published_at
    ≤ kickoff，与生产 ``clv.srct_closing_prob`` 一致，票 15 对齐）；前视
    = 严格晚于开球的输入。
    """
    bad = [
        (row["sid"], row.get("pit_max_ms"), kickoff_ms)
        for kickoff_ms, row in rows
        if row.get("pit_max_ms") is not None and row["pit_max_ms"] > kickoff_ms
    ]
    if bad:
        raise AssertionError(
            "gold PIT violation（特征输入时间戳晚于开球）: "
            + "; ".join(f"sid={sid} pit={pit} kickoff={k}" for sid, pit, k in bad[:5])
        )


def _input_digest(store: CorpusStore, provider: str, dataset: str) -> str:
    """数据集 parquet 摘要（silver 内核同款；_meta 钉输入用）。"""
    return dataset_digest(store.silver_path(provider, dataset))


_INPUT_DATASETS: tuple[tuple[str, str], ...] = (
    ("srct", "fixture_universe"),
    ("srct", "market_quote"),
    ("srct", "odds_change_event"),
    ("srct", "xg_observation"),
    ("elo", "elo_self"),
)

# ---- 实际读入清单（quant-data-repair 票 01）----
#: 清单标签（``_meta`` / 发布账 ``read_manifest.label``）
MANIFEST_LABEL = "gold:goalx/match_features"


def _manifest_silver() -> dict[str, tuple[str, str]]:
    """Silver 输入的清单数据集键 → (provider, dataset)。"""
    return {f"silver:{p}/{d}": (p, d) for p, d in _INPUT_DATASETS}


#: 运行面三表的逻辑摘要取数（表归 data；行序按主键定，同一版表必同摘要）
_FACE_DIGEST_SQL: tuple[tuple[str, str], ...] = (
    ("face:hist_matches", "SELECT * FROM hist_matches ORDER BY id"),
    ("face:understat_matches", "SELECT * FROM understat_matches ORDER BY id"),
    ("face:admin_match_exclusions", "SELECT * FROM admin_match_exclusions ORDER BY id"),
)
#: 清单数据集键 → 表名（在场探测用）
_FACE_TABLES = {
    "face:hist_matches": "hist_matches",
    "face:understat_matches": "understat_matches",
    "face:admin_match_exclusions": "admin_match_exclusions",
}


def _face_rows_digest(
    face: sqlite3.Connection, name: str, sql: str
) -> tuple[int, str] | None:
    """Compute ``(rows, sha256)`` for SQLite face table or Parquet ``hist_matches``."""
    if table_exists(face, _FACE_TABLES[name]):
        return read_manifest.rows_digest(face, sql)
    if name == "face:hist_matches":
        from goalx_backend.data import results as rs_store  # noqa: PLC0415

        pq = rs_store.hist_matches_parquet_path(face)
        if pq is not None and pq.is_file():
            rows = sorted(rs_store.hist_all_dicts(face), key=lambda r: int(r["id"]))
            blob = json.dumps(
                rows, ensure_ascii=False, sort_keys=True, default=str
            ).encode("utf-8")
            return len(rows), hashlib.sha256(blob).hexdigest()
    return None


def _capture_read_manifest(
    store: CorpusStore, face: sqlite3.Connection, *, taken_at: str
) -> read_manifest.ReadManifest:
    """
    读前清单：五个输入 Silver 数据集 + 运行面三表。

    Silver 逐文件 (相对路径, 字节数, mtime_ns, sha256)，运行面表记行集逻辑
    摘要。一个可读文件都没有的数据集计进 ``absent``。
    运行面缺表不在这里报：缺表由各自的读口 fail-closed（如 ``admin_exclusions``），
    清单只记在场的表。
    """
    files: list[read_manifest.FileEntry] = []
    absent: list[str] = []
    for label, (provider, dataset) in _manifest_silver().items():
        entries = read_manifest.parquet_entries(
            store.silver_path(provider, dataset), dataset=label
        )
        if entries:
            files.extend(entries)
        else:
            absent.append(label)
    tables: list[read_manifest.TableEntry] = []
    for name, sql in _FACE_DIGEST_SQL:
        digest_pair = _face_rows_digest(face, name, sql)
        if digest_pair is not None:
            rows, digest = digest_pair
            tables.append(read_manifest.TableEntry(name=name, rows=rows, sha256=digest))
    return read_manifest.capture(
        MANIFEST_LABEL,
        files,
        tables=tables,
        absent=absent,
        taken_at=taken_at,
    )


def _drift_checks(
    store: CorpusStore, face: sqlite3.Connection, manifest: read_manifest.ReadManifest
) -> dict[str, Callable[[], list[str]]]:
    """逐输入的复核函数（读前条目 → 逐项变化；空=未变）：构建器与消费者复核共用。"""
    checks: dict[str, Callable[[], list[str]]] = {}
    for label, (provider, dataset) in _manifest_silver().items():
        root = store.silver_path(provider, dataset)
        before = manifest.files_of(label)
        checks[label] = lambda root=root, before=before, label=label: (
            read_manifest.parquet_drift(root, before, dataset=label)
        )
    recorded = {entry.name: entry for entry in manifest.tables}
    for name, sql in _FACE_DIGEST_SQL:
        if name not in recorded:
            continue  # 读前就不在场的表：由读口自己 fail-closed
        checks[name] = lambda name=name, sql=sql, was=recorded[name]: (
            []
            if _face_rows_digest(face, name, sql) == (was.rows, was.sha256)
            else [f"{name}: changed during build"]
        )
    return checks


def verify_inputs_unchanged(
    store: CorpusStore, face: sqlite3.Connection
) -> dict[str, object]:
    """
    消费者复核（只读）：盘上 Gold 记的读入清单与现有输入是否一致。

    「Gold 记的摘要和实际所读 Silver 一致」的机读答案。``consistent=None``=
    这份 Gold 没有清单旁车（逐场留痕之前建的），无从核对。
    """
    recorded = read_manifest.read_manifest(store.gold_path(GOLD_PROVIDER, GOLD_DATASET))
    if recorded is None:
        return {"consistent": None, "recorded": None, "diff": {}}
    diff = {
        name: found
        for name, check in _drift_checks(store, face, recorded).items()
        if (found := check())
    }
    return {"consistent": not diff, "recorded": recorded.summary(), "diff": diff}


def _fd_pairing(
    fixture_rows: list[FixtureRow],
    fdhists: list[tuple[HistRow, dict[str, Any]]],
    exclusions: list[Any],
    maturity: date,
) -> tuple[dict[str, dict[str, Any]], set[str], int, int, int]:
    """
    Fdhist 配对（v3 名字身份轮；输入定序=SQL ORDER BY，交错语义无忧）。

    批 3 起兜底配对遇已知双方名冲突拒配（审计 4 错场全走兜底；拒配行
    连同其特征不入面，待人工/后续证据复核）。命中排除表 → 标记 fixture
    且不消费该行任何特征（行政判赛：比分是真的、盘面从未真正交易）。
    返回 (特征列 by sid, admin 标记 sid 集, 配对数, 未成熟数, 拒配数)。
    """
    ext_by_id = {id(h): ext for h, ext in fdhists}
    matched = match_fixtures(
        fixture_rows,
        [h for h, _ in fdhists],
        policy=PairingPolicy(refuse_conflicting_fallback=True),
    )
    fd_by_sid: dict[str, dict[str, Any]] = {}
    admin_sids: set[str] = set()
    immature = 0
    for fixture, hist in matched.pairs:
        if is_admin_excluded(
            hist.league_key, hist.home, hist.away, hist.match_date, exclusions
        ):
            admin_sids.add(fixture.sid)
            continue
        mature = psc_mature(hist.match_date, today=maturity)
        fd_by_sid[fixture.sid] = _fd_feature_row(ext_by_id[id(hist)], mature=mature)
        immature += 0 if mature else 1
    return (
        fd_by_sid,
        admin_sids,
        len(fd_by_sid),
        immature,
        len(matched.fallback_refused),
    )


# understat 主源配对策略（批 3）：双语映射 ≥5 票（错票难连攒）、禁兜底
# ——「唯一可信双方身份或显式经审定映射方可入 Gold」（spec 批 3 验收）
UNDERSTAT_PAIRING_POLICY = PairingPolicy(
    vote_min=UNDERSTAT_VOTE_MIN, allow_fallback=False
)


def _names_mapped(hist: HistRow, links: dict[tuple[str, str], set[str]]) -> bool:
    """Hist 行双侧名是否都已学得映射（弃配原因分列的判据，账/配对共用）。"""
    league = FD_TO_LEAGUE.get(hist.league_key, hist.league_key)
    return bool(hist.home and hist.away) and all(
        (league, name) in links for name in (hist.home, hist.away)
    )


def _understat_pairing(
    fixture_rows: list[FixtureRow],
    under_rows: list[tuple[HistRow, tuple[float, float], dict[str, Any]]],
) -> tuple[dict[str, tuple[float, float]], dict[str, int]]:
    """
    Understat 主源配对（名字身份轮，禁兜底；歧义不硬配）。

    返回 (sid → (xg_home, xg_away), 弃配原因账)。未学得映射的队名（票数
    不足/名字缺失）与已映射无候选（含审计 2 待裁：行政比分/主客顺序
    与语料不一致）分列——两者都诚实留空，xg 回退源T 或 NULL 不硬凑。
    逐行溯源（match_id/源 team_id/路径）见 ``understat_pairing_ledger``。
    """
    counts = {
        "understat_paired": 0,
        "understat_ambiguous": 0,
        "understat_no_mapping": 0,
        "understat_no_candidate": 0,
    }
    if not under_rows:
        return {}, counts
    under_by_id = {id(h): xg for h, xg, _ in under_rows}
    matched = match_fixtures(
        fixture_rows, [h for h, _, _ in under_rows], policy=UNDERSTAT_PAIRING_POLICY
    )
    counts["understat_paired"] = len(matched.pairs)
    counts["understat_ambiguous"] = len(matched.ambiguous)
    for hist in matched.gaps:
        # 歧义桶已映射（候选来自映射）不重分类；缺口行按双侧是否已学得
        # 映射分列弃配原因
        bucket = (
            "understat_no_candidate"
            if _names_mapped(hist, matched.name_links)
            else "understat_no_mapping"
        )
        counts[bucket] += 1
    return (
        {fixture.sid: under_by_id[id(hist)] for fixture, hist in matched.pairs},
        counts,
    )


def understat_pairing_ledger(
    duck_con: DuckCon, fixture_rows: list[FixtureRow]
) -> dict[str, Any]:
    """
    Understat 配对溯源账（批 3 验收「保留 match_id/匹配路径/弃配原因」）。

    同输入同策略确定性重放构建面（``fetch_understat`` + 主源策略）——
    逐行 match_id/源主客与 team_id/路径（via_name）/弃配原因
    （no_mapping/no_candidate/ambiguous）+ 配对行 sid 映射。
    """
    under_rows = fetch_understat(duck_con)
    if not under_rows:
        return {"rows": 0, "paired": {}, "dropped": []}
    provenance = {id(h): meta for h, _, meta in under_rows}
    matched = match_fixtures(
        fixture_rows, [h for h, _, _ in under_rows], policy=UNDERSTAT_PAIRING_POLICY
    )
    paired = {fixture.sid: provenance[id(hist)] for fixture, hist in matched.pairs}
    links = matched.name_links
    ambiguous_ids = {id(h) for h in matched.ambiguous}
    dropped: list[dict[str, Any]] = []
    for hist in [*matched.gaps, *matched.ambiguous]:
        reason = (
            "ambiguous"
            if id(hist) in ambiguous_ids
            else "no_candidate"
            if _names_mapped(hist, links)
            else "no_mapping"
        )
        dropped.append({**provenance[id(hist)], "reason": reason})
    dropped.sort(key=lambda d: (d["reason"], str(d["match_id"])))
    return {"rows": len(under_rows), "paired": paired, "dropped": dropped}


@dataclass(frozen=True)
class _Sources:
    """装配所需的全部特征源（一次取数，逐场查表）。"""

    fd_by_sid: dict[str, dict[str, Any]]
    admin_sids: set[str]
    elo: dict[str, tuple[float, float]]
    understat_by_sid: dict[str, tuple[float, float]]
    srct_xg: dict[str, tuple[float, float]]
    close1x2: dict[str, dict[str, Any]]
    slices: dict[str, dict[str, Any]]
    ah_family: dict[str, dict[str, Any]]
    ou_family: dict[str, dict[str, Any]]
    phases: dict[str, dict[str, int]]


def _attach_trajectory(row: dict[str, Any], src: _Sources) -> int | None:
    """
    轨迹族装载：收盘族（全时代，轨迹在场即物化）+ 双锚 1h/24h 切片。

    收盘族不再按 era 门控（票 15）：era1 行轨迹在场同样获得共识三列
    （稳健锚消费面），era 字段的正典声明不变。切片全时代（AH 锚轨迹
    2016 起在档，早时代 1x2 侧自然为空）。返回该行 PIT 类输入最大时间戳。
    """
    sid = row["sid"]
    pit: int | None = None
    if sid in src.close1x2:
        entry = src.close1x2[sid]
        row.update({k: v for k, v in entry.items() if k != "pit_ms"})
        pit = entry.get("pit_ms")
    slice_entry = src.slices.get(sid)
    if slice_entry is not None:
        row.update(slice_entry["features"])
        slice_pit = slice_entry["pit"]
        if slice_pit is not None:
            pit = slice_pit if pit is None else max(pit, slice_pit)
    return pit


def _assemble_row(f: dict[str, Any], src: _Sources) -> dict[str, Any]:
    """一场 → gold 特征行（各族平铺合并；era 决定收盘族，切片全时代）。"""
    sid = f["sid"]
    era = ERA_TRAJECTORY if f["season"] >= ERA_TRAJECTORY_SEASON else ERA_PSC_PROXY
    row: dict[str, Any] = {
        "sid": sid,
        "league": f["league"],
        "kickoff": f["kickoff"],
        "season": f["season"],
        "home": f["home"],
        "away": f["away"],
        "home_goals": f["home_goals"],
        "away_goals": f["away_goals"],
        "stage": f["stage"],
        "era": era,
        "admin_excluded": sid in src.admin_sids,
        "version": GOLD_VERSION,
    }
    if sid in src.elo:
        row["elo_home_pre"], row["elo_away_pre"] = src.elo[sid]
    if sid in src.understat_by_sid:  # 主源优先，一行一源（严禁混源）
        row["xg_home"], row["xg_away"] = src.understat_by_sid[sid]
        row["xg_source"] = "understat"
    elif sid in src.srct_xg:
        row["xg_home"], row["xg_away"] = src.srct_xg[sid]
        row["xg_source"] = "srct"
    row.update(src.fd_by_sid.get(sid, {}))
    row["pit_max_ms"] = _attach_trajectory(row, src)
    # close_* and phase counts are post-cutoff diagnostics only. Suppress
    # terminal Asian features altogether for matches sold the previous night.
    kickoff_ms = int(f["kickoff"].replace(tzinfo=BEIJING).timestamp() * 1000)
    if sale_stop_ms(kickoff_ms) < kickoff_ms - INPLAY_LEAD_MS:
        return row
    if sid in src.ah_family:
        row.update({f"ah_{k}": v for k, v in src.ah_family[sid].items()})
    if sid in src.ou_family:
        row.update({f"ou_{k}": v for k, v in src.ou_family[sid].items()})
    row.update(src.phases.get(sid, {}))
    return row


def _tally(rows: list[dict[str, Any]], report: GoldBuildReport) -> None:
    """装配后从行集派生报告计数（era/覆盖面；不在装配循环里散加）。"""
    report.rows = len(rows)
    report.era_psc_proxy_rows = sum(1 for r in rows if r["era"] == ERA_PSC_PROXY)
    report.era_trajectory_rows = sum(1 for r in rows if r["era"] == ERA_TRAJECTORY)
    report.elo_rows = sum(1 for r in rows if r.get("elo_home_pre") is not None)
    report.xg_understat = sum(1 for r in rows if r.get("xg_source") == "understat")
    report.xg_srct = sum(1 for r in rows if r.get("xg_source") == "srct")
    report.close1x2_rows = sum(1 for r in rows if r.get("close1x2_books"))
    report.market_ah_rows = sum(1 for r in rows if r.get("ah_n_books"))
    report.market_ou_rows = sum(1 for r in rows if r.get("ou_n_books"))
    report.pit_rows = sum(1 for r in rows if r.get("pit_max_ms") is not None)


def _pairing_name(name: str) -> str:
    """
    配对名归一：去中立场标记「(中)」后缀。

    审计 fdhist 错场复核同法——场地标记非球队身份（745 场带标）；只影响
    配对键，gold 输出面主客列不变。
    """
    return name.removesuffix("(中)")


def pairing_fixture_rows(fixtures: list[dict[str, Any]]) -> list[FixtureRow]:
    """配对面 fixture 行（build 与批 3 差分账共用，单一转换口）。"""
    return [
        FixtureRow(
            sid=f["sid"],
            league=f["league"],
            kickoff_day=str(f["kickoff"])[:10],
            goals_home=int(f["home_goals"]),
            goals_away=int(f["away_goals"]),
            home=_pairing_name(f["home"]),
            away=_pairing_name(f["away"]),
            season=f["season"],
        )
        for f in fixtures
    ]


def build_match_features(
    store: CorpusStore,
    face: sqlite3.Connection,
    duck_con: DuckCon,
    *,
    today: date | None = None,
) -> GoldBuildReport:
    """
    全量重算并物化 gold match_features（幂等；确定性排序 → 字节级一致）。

    输入面：silver 视图（fixture_universe/market_quote/odds_change_event/
    xg_observation/elo_self）+ 运行面只读（hist_matches/understat_matches/
    admin_match_exclusions——缺表经 hygiene fail-closed 抛错）。
    """
    maturity = today if today is not None else date.today()
    report = GoldBuildReport(
        built_at=utc_now_iso(), maturity_today=maturity.isoformat()
    )
    # 读前清单：任何输入都还没读，先把各输入此刻的版本量下来（取数时刻=构建戳）
    inputs = _capture_read_manifest(store, face, taken_at=report.built_at)
    exclusions = admin_exclusions(face)
    try:
        fixtures = fetch_fixtures(duck_con)
    except (duckdb.CatalogException, duckdb.IOException) as exc:
        # 空语料（视图缺席或残留视图指向已清空的 silver）= 合法初生态，
        # 降级报告；其余输入视图缺席不降级——fail-loud（先跑齐 silver 命令）。
        # 降级同时清掉上一成功构建的 parquet：否则 CLI 随后重建 duckdb 桥
        # 会把陈旧快照挂回 match_features 视图，静默服务旧数据
        # （correctness-review 2026-10-08 F2/F3）
        report.degraded = f"fixture_universe view unusable: {exc}"
        root = store.gold_path(GOLD_PROVIDER, GOLD_DATASET)
        (root / "all" / "data.parquet").unlink(missing_ok=True)
        write_dataset_meta(
            root, {"gold_version": GOLD_VERSION, "degraded": report.degraded}
        )
        return report

    fixture_rows = pairing_fixture_rows(fixtures)
    fdhists = _fetch_fdhists(face)
    under_rows = fetch_understat(face)
    fd_by_sid, admin_sids, paired, immature, fd_refused = _fd_pairing(
        fixture_rows, fdhists, exclusions, maturity
    )
    understat_by_sid, understat_counts = _understat_pairing(fixture_rows, under_rows)
    ah_family, ou_family = _market_family(duck_con)
    # 远期行隔离发生在下面各读口里：用账本接住，随报告与 _meta 具名带出
    with far_rows.isolation_ledger() as isolation:
        close1x2, close1x2_coverage = _trajectory_close(duck_con)
        sources = _Sources(
            fd_by_sid=fd_by_sid,
            admin_sids=admin_sids,
            elo=_elo_rows(duck_con),
            understat_by_sid=understat_by_sid,
            srct_xg=_srct_xg_rows(duck_con),
            close1x2=close1x2,
            slices=_decision_slices(duck_con),
            ah_family=ah_family,
            ou_family=ou_family,
            phases=_phase_counts(duck_con),
        )
    report.isolated_far = isolation.report()
    report.close1x2_coverage = close1x2_coverage
    rows = [_assemble_row(f, sources) for f in fixtures]
    report.fd_paired = paired
    report.fd_immature = immature
    report.fd_fallback_refused = fd_refused
    report.admin_flagged = len(admin_sids)
    report.understat_paired = understat_counts["understat_paired"]
    report.understat_ambiguous = understat_counts["understat_ambiguous"]
    report.understat_no_mapping = understat_counts["understat_no_mapping"]
    report.understat_no_candidate = understat_counts["understat_no_candidate"]
    # 运行面输入无 digest 可钉（sqlite 表），行数入档审计——面变更致 gold
    # 漂移时可由本字段暴露（spec S6 可追溯）
    report.face_inputs = {
        "hist_matches_rows": len(fdhists),
        "understat_rows": len(under_rows),
        "admin_exclusions": len(exclusions),
    }
    _tally(rows, report)
    _assert_no_lookahead([(beijing_ms(r["kickoff"]), r) for r in rows])

    rows.sort(key=lambda r: (r["kickoff"], r["sid"]))
    root = store.gold_path(GOLD_PROVIDER, GOLD_DATASET)
    # 读后复核在写盘之前：构建期间上游换版/运行面表被改=输入前后不一致，
    # 不发布（抛 InputDrift，调用方让位）——盘上一份好 Gold 保持可读
    read_manifest.check_drift(MANIFEST_LABEL, _drift_checks(store, face, inputs))
    write_partition(root / "all", rows, _SCHEMA)
    report.read_manifest = inputs.summary()
    read_manifest.write_manifest(root, inputs)
    report.input_digests = {
        f"{p}/{d}": _input_digest(store, p, d) for p, d in _INPUT_DATASETS
    }
    write_dataset_meta(
        root,
        {
            "gold_version": GOLD_VERSION,
            "built_at": report.built_at,
            "rows": report.rows,
            "era": {
                ERA_PSC_PROXY: report.era_psc_proxy_rows,
                ERA_TRAJECTORY: report.era_trajectory_rows,
            },
            # 收盘共识逐季覆盖率（票 15 验收面：逐季书数/场次，树侧留档）
            "close1x2_coverage": report.close1x2_coverage,
            "maturity_today": report.maturity_today,
            "input_digests": report.input_digests,
            "face_inputs": report.face_inputs,
            # 读侧隔离的远期行（票 01）：零隔离也落显式的 0——「查过为零」可辨
            "isolated_far": report.isolated_far,
            "read_manifest": report.read_manifest,
            "partitioning": "single",
        },
    )
    return report
