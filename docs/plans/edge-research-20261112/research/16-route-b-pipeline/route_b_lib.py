#!/usr/bin/env python3
"""票 16 · 路线 B 事件管线共享库（接口 1–6；Seam 3 研究脚本，不进生产测试）。

规格=冻结预注册 prereg-route-b.md（2026-11-13 人裁冻结）§2/§3/§9——
全部门参数写死于本模块常量，跑时不得改（§9 清单外自由度=零）。

接口（§10）：
1. 书集清洗器 clean_bookset：在档书判定（≥2 条 1x2 pre-match 事件/书）+
   ≥50 书/场门（敏感性 30/100）+ pre-match 过滤（published_at<kickoff；
   1x2 事件流 minute 列全 NULL=无场内行、status 全 NULL=无相位可剔——
   探查钉数入覆盖账 §2）。
2. 联合+单书事件抽取器 extract_events：同步窗 W（10/5/30 min）×幅度门
   （2/3/5%）×K 门（5/10/20）→ J(t_J,d)/S(t_S,d) 事件表；60min 同向去重、
   双达门作废留痕；主/敏感性参数一次派生齐备（ARMS 矩阵，9 设定）。
3. 事件级 z 派生器 z_features：书集共识 π̄（逐书末笔简单归一等权均值）
   更新前后位移 → z_J/z_S（缺失置零）；Shin 臂一次派生。
4. 来源可靠性 r_b：先到速度（窗内移动时刻与 t_J 接近度）×月滚严格 PIT
   准确度（该书移动方向 vs 收盘净方向一致率，expanding 先验月）——逐书表，
   搜索窗内估计、留出窗只消费（§3.4）。
5. JC 时延配对器 delay_pairing/attribute_changes：jc_sp_change_event(had)
   → 每事件下一笔 d 向变价/右删失；逐笔归因去重（干净口径列并存）。
6. 报价存活面 survival_window：可成交窗 [t_J, min(下一笔 d 向变价, 停售))
   存活时长表；停售=had 轨迹末笔（pre-match 截尾；on_sale 真值面只作前向
   校验不作历史判据，§3.6/§8.8）。

实现层约定（预注册未显式钉死处，逐一备案；全文亦入覆盖账「备案」节）：
a. 窗语义 (t−W, t]：移动时刻差 ∈(0, W] 即「窗内」（分钟粒度下 W=10min
   覆盖 10 个不同分钟）；窗内按书去重计（一书多动算一本，§3.2「≥K 本」）。
b. 确认时刻=窗内第 K 本（不同书）到达时刻（PIT：t_J 时点观察者可知门已
   达）；「窗内首次达到 K 门」的机械展开（60min 去重后取首达）。
c. 双达门作废：对**原始**达门时刻跨向配对 |t_d − t_d'| ≤ W 即两向该时刻
   俱作废（先作废后 60min 去重；对每窗对称且保守），计数留痕。
d. 单书事件 60min 同向去重与联合同构（§3.2「同一构造」）；单书事件无
   作废规则（双达门语义=K 门，不适用单书面）。
e. 单书事件确认时刻=唯一达门书自身的移动时刻（无 K 门可等）。
f. z_J 两截点各自用「截点前有报价的在档书」子集（π̄(t_J) 与 π̄(t_J−W)
   书集可差）；无任何书在 t_J−W 前有报价 → z_J=None（覆盖账计非空面）。
g. JC 在报价窗=[had 首笔, 末笔)（半开，§3.6 可成交窗同式）；q(t)=末笔
   ≤t 三向简单归一；封盘占位无信号列，如实不可检。
h. had 轨迹末笔取 pre-match（t<kickoff）截尾后末笔；越界行计数入账
   （§3.6「had 轨迹末笔」的数据噪声 guard）。
i. 主事件并列（同分钟 J/S 同刻）tie-break=(t, J 先于 S, h/d/a 序)——罕见
   边界，机械钉死防随机性。
j. r_b 收盘净方向=共识 π̄ 从移动时刻到 pre-match 收盘的 argmax 位移
   （并列取 h>d>a）；先验月=expanding 全先验（「月滚」宽度未钉→备案+
   待裁，覆盖账「待裁」节）。
"""

from __future__ import annotations

import gzip
import json
import math
import sys
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))
sys.path.insert(0, str(HERE.parents[2] / "autoresearch-20261107" / "reports"))

from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402
import _lib as e08_lib  # noqa: E402  （E-08 三轮配对原样）


def shin_probs(h: float, d: float, a: float) -> tuple[float, float, float]:
    """Shin 去水（run_route_a.shin_probs 同式同算法；二分 64 轮=双精度收敛，

    与 A 线 200 轮在 float64 下同值；精确三元组 memo——逐行共识面热点）。
    """
    key = (h, d, a)
    got = _SHIN_MEMO.get(key)
    if got is not None:
        return got
    raw = [1.0 / h, 1.0 / d, 1.0 / a]
    total = sum(raw)
    if total <= 1.0 + 1e-12:
        out = (raw[0] / total, raw[1] / total, raw[2] / total)
        _SHIN_MEMO[key] = out
        return out
    sq = [r * r / total for r in raw]

    def probs_at(z: float) -> list[float]:
        return [(math.sqrt(z * z + 4.0 * (1.0 - z) * s) - z) / (2.0 * (1.0 - z)) for s in sq]

    lo, hi = 0.0, 0.9999
    if sum(probs_at(hi)) > 1.0:
        z = hi
    else:
        for _ in range(64):
            mid = (lo + hi) / 2
            if sum(probs_at(mid)) > 1.0:
                lo = mid
            else:
                hi = mid
        z = (lo + hi) / 2
    probs = probs_at(z)
    s = sum(probs)
    out = (probs[0] / s, probs[1] / s, probs[2] / s)
    if len(_SHIN_MEMO) < 2_000_000:
        _SHIN_MEMO[key] = out
    return out


_SHIN_MEMO: dict[tuple[float, float, float], tuple[float, float, float]] = {}

BEIJING = timezone(timedelta(hours=8))
CORPUS_DEFAULT = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
BRONZE_JC_DEFAULT = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"
CACHE_DIR = Path("/tmp/route_b_cache")

DIRS = ("h", "d", "a")
DIR_IDX = {"h": 0, "d": 1, "a": 2}

# ---- §3/§9 冻结参数（主设定） ------------------------------------------------
BOOK_MIN_EVENTS = 2        # 在档书：该书本场 ≥2 条 1x2 pre-match 事件（§3.2）
BOOKSET_MIN = 50           # 在档书总数门（主）；敏感性 30/100（§9）
MOVE_THR = 0.03            # 单书缩短幅度门 |Δo/o|（主）；敏感性 2%/5%
W_MIN = 10                 # 同步窗（分钟，主）；敏感性 5/30
K_GATE = 10                # 联合广度门（主）；敏感性 5/20（与 W 正交 4 臂）
DEDUP_MIN = 60             # 同向事件去重窗（分钟，§3.2 写死）
EMBARGO_DAYS = 14          # §4.1
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # §5.2（A 线同网格）

MIN_MS = 60_000
W_MAIN_MS = W_MIN * MIN_MS
DEDUP_MS = DEDUP_MIN * MIN_MS

# §10.2「主/敏感性参数一次派生齐备」：主设定 + 书集 30/100 + 幅度 2%/5% +
# W×K 正交 4 臂 = 9 设定（§9 敏感性列）。
ARMS: dict[str, dict[str, float]] = {
    "main": {"bookset": 50, "thr": 0.03, "w_min": 10, "k": 10},
    "bk30": {"bookset": 30, "thr": 0.03, "w_min": 10, "k": 10},
    "bk100": {"bookset": 100, "thr": 0.03, "w_min": 10, "k": 10},
    "thr2": {"bookset": 50, "thr": 0.02, "w_min": 10, "k": 10},
    "thr5": {"bookset": 50, "thr": 0.05, "w_min": 10, "k": 10},
    "wk5x5": {"bookset": 50, "thr": 0.03, "w_min": 5, "k": 5},
    "wk5x20": {"bookset": 50, "thr": 0.03, "w_min": 5, "k": 20},
    "wk30x5": {"bookset": 50, "thr": 0.03, "w_min": 30, "k": 5},
    "wk30x20": {"bookset": 50, "thr": 0.03, "w_min": 30, "k": 20},
}

# §2.2 同名联赛面（11；杯赛名差不桥不进；土超在 E-08 map 但不在本线域）
LEAGUE_MAP_11 = {
    "英格兰超级联赛": "英超",
    "英格兰冠军联赛": "英冠",
    "苏格兰超级联赛": "苏超",
    "西班牙甲级联赛": "西甲",
    "德国甲级联赛": "德甲",
    "意大利甲级联赛": "意甲",
    "法国甲级联赛": "法甲",
    "葡萄牙超级联赛": "葡超",
    "荷兰甲级联赛": "荷甲",
    "比利时甲级联赛": "比甲",
    "挪威超级联赛": "挪超",
}
ENGLISH_LEAGUES = ("英超", "英冠", "苏超")
SLICES: dict[str, tuple[str, ...]] = {
    "英伦合并": ENGLISH_LEAGUES,
    "E1英冠": ("英冠",),
    "E0英超": ("英超",),
    "SC0苏超": ("苏超",),
}
SEARCH_SEASONS = tuple(f"{y}-{str(y + 1)[2:]}" for y in range(2016, 2022))
VAL_SEASONS = ("2022-23", "2023-24")
CONF_SEASONS = ("2024-25", "2025-26")
WINDOW_BY_SEASON: dict[str, str] = {
    **{s: "搜索" for s in SEARCH_SEASONS},
    **{s: "验证" for s in VAL_SEASONS},
    **{s: "确认" for s in CONF_SEASONS},
}


def bj_ms(naive: datetime) -> int:
    """fixture_universe 墙钟（北京钟面 naive）→ epoch ms。"""
    return int(naive.replace(tzinfo=BEIJING).timestamp() * 1000)


def aware_ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def month_key(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=BEIJING).strftime("%Y-%m")


# ---- 数据装载（全只读） ------------------------------------------------------


@dataclass(frozen=True)
class FixtureRow:
    """srct fixture_universe 场次行（kickoff=本线唯一开球口径，§2.1）。"""

    sid: str
    league: str
    kickoff_ms: int
    season: str
    home: str
    away: str
    home_goals: int
    away_goals: int

    @property
    def day(self) -> str:
        return datetime.fromtimestamp(self.kickoff_ms / 1000, tz=BEIJING).strftime("%Y-%m-%d")


def load_fixtures(corpus: Path) -> list[FixtureRow]:
    """fixture_universe → 11 联赛已赛行（配对侧 eu_rows 的上游）。"""
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        """
        SELECT sid, league, kickoff, season, home, away, home_goals, away_goals
        FROM fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL AND kickoff IS NOT NULL
          AND league IN ('英超','英冠','苏超','西甲','德甲','意甲','法甲','葡超','荷甲','比甲','挪超')
        ORDER BY kickoff, sid
        """
    ).fetchall()
    con.close()
    return [
        FixtureRow(
            sid=str(r[0]),
            league=str(r[1]),
            kickoff_ms=bj_ms(r[2]),
            season=str(r[3]),
            home=str(r[4]).replace(" ", ""),
            away=str(r[5]).replace(" ", ""),
            home_goals=int(r[6]),
            away_goals=int(r[7]),
        )
        for r in rows
    ]


def load_jc_bronze(bronze: Path) -> list[dict[str, Any]]:
    """bronze sp_history → 11 联赛 JC had 末笔锚行（E-08 load_jc 同式；缓存）。"""
    CACHE_DIR.mkdir(exist_ok=True)
    cache = CACHE_DIR / f"jc_rows_11lg_{bronze.stat().st_size}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    out: list[dict[str, Any]] = []
    with gzip.open(bronze, "rt") as fh:
        for line in fh:
            rec = json.loads(line)
            payload = rec.get("payload") or {}
            if payload.get("isCancel"):
                continue
            oh = payload.get("oddsHistory") or {}
            had = oh.get("hadList") or []
            league = LEAGUE_MAP_11.get(str(oh.get("leagueAllName") or ""))
            if league is None or not had:
                continue
            close = had[-1]
            try:
                jc = (float(close["h"]), float(close["d"]), float(close["a"]))
                _ = datetime.strptime(str(close["updateDate"]), "%Y-%m-%d").date()
            except (KeyError, TypeError, ValueError):
                continue
            if min(jc) <= 1.0:
                continue
            raw_score = payload.get("sectionsNo999")
            score = None
            if isinstance(raw_score, str) and ":" in raw_score:
                try:
                    score = [int(raw_score.split(":")[0]), int(raw_score.split(":")[1])]
                except ValueError:
                    score = None
            out.append(
                {
                    "sid": str(rec["sid"]),
                    "league": league,
                    "home": str(oh.get("homeTeamAllName") or "").replace(" ", ""),
                    "away": str(oh.get("awayTeamAllName") or "").replace(" ", ""),
                    "date": str(close["updateDate"]),
                    "jc": list(jc),
                    "score": score,
                }
            )
    cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def pair_matches(fixtures: list[FixtureRow], jc_rows: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, Any]]:
    """E-08 三轮配对原样（_lib.pair_fixtures）：match_id → sid + 审计。"""
    import datetime as dt

    eu_rows = [
        {
            "sid": f.sid,
            "league": f.league,
            "date": dt.date.fromisoformat(f.day),
            "home": f.home,
            "away": f.away,
            "hg": f.home_goals,
            "ag": f.away_goals,
        }
        for f in fixtures
    ]
    jc_parsed = [
        {
            "sid": r["sid"],
            "league": r["league"],
            "date": dt.date.fromisoformat(r["date"]),
            "home": r["home"],
            "away": r["away"],
            "score": tuple(r["score"]) if r["score"] else None,
        }
        for r in jc_rows
    ]
    pairs, stats = e08_lib.pair_fixtures(jc_parsed, eu_rows)
    m2s = {jc["sid"]: eu["sid"] for jc, eu in pairs}
    return m2s, {k: int(v) for k, v in stats.items()}


def load_odds_timelines(
    corpus: Path, sids: list[str], progress: Callable[[str], None] | None = None
) -> dict[str, dict[str, list[tuple[int, tuple[float, float, float]]]]]:
    """分块拉 srct 1x2 pre-match 轨迹（SQL 侧过滤+分块；禁全量拉内存）。

    返回 sid → bookmaker_id → [(t_ms, (h,d,a))]（时序；价行全三向 >1）。
    pre-match=published_at<kickoff（事件表 kickoff 列与 universe 侧一致，
    探查钉数入覆盖账）；status/minute 全 NULL（§2 数据面探查）。
    """
    out: dict[str, dict[str, list[tuple[int, tuple[float, float, float]]]]] = {}
    con = duckdb.connect(str(corpus), read_only=True)
    chunk = 100
    for i in range(0, len(sids), chunk):
        part = sids[i : i + chunk]
        con.execute("CREATE OR REPLACE TEMP TABLE chunk(sid VARCHAR)")
        con.executemany("INSERT INTO chunk VALUES (?)", [(s,) for s in part])
        rows = con.execute(
            """
            SELECT o.sid, o.bookmaker_id, o.published_at, o.odds_home, o.odds_draw, o.odds_away
            FROM odds_change_event o JOIN chunk c USING (sid)
            WHERE o.market = '1x2'
              AND o.published_at IS NOT NULL AND o.published_at < o.kickoff
              AND o.odds_home > 1.0 AND o.odds_draw > 1.0 AND o.odds_away > 1.0
            ORDER BY o.sid, o.bookmaker_id, o.published_at, o.source_order
            """
        ).fetchall()
        for sid, book, t, oh, od, oa in rows:
            out.setdefault(sid, {}).setdefault(str(book), []).append(
                (aware_ms(t), (float(oh), float(od), float(oa)))
            )
        if progress:
            progress(f"odds chunk {i // chunk + 1}/{(len(sids) + chunk - 1) // chunk}: cum sids={len(out)}")
    con.close()
    return out


def load_jc_traj(corpus: Path, match_ids: list[str]) -> dict[str, list[tuple[int, tuple[float, float, float]]]]:
    """corpus jc_sp_change_event(had) → match_id → [(t_ms, (h,d,a))] 时序。"""
    con = duckdb.connect(str(corpus), read_only=True)
    con.execute("CREATE TEMP TABLE mids(match_id VARCHAR)")
    con.executemany("INSERT INTO mids VALUES (?)", [(m,) for m in match_ids])
    rows = con.execute(
        """
        SELECT e.match_id, e.published_at, e.odds_h, e.odds_d, e.odds_a
        FROM jc_sp_change_event e JOIN mids m USING (match_id)
        WHERE e.playtype = 'had' AND e.published_at IS NOT NULL
          AND e.odds_h > 1.0 AND e.odds_d > 1.0 AND e.odds_a > 1.0
        ORDER BY e.match_id, e.published_at, e.source_order
        """
    ).fetchall()
    con.close()
    out: dict[str, list[tuple[int, tuple[float, float, float]]]] = {}
    for mid, t, oh, od, oa in rows:
        out.setdefault(str(mid), []).append((aware_ms(t), (float(oh), float(od), float(oa))))
    return out


# ---- 接口 1：书集清洗器 ------------------------------------------------------


@dataclass(frozen=True)
class BooksetFace:
    """一场的清洗后书集面（接口 1 产物）。"""

    onfile: dict[str, list[tuple[int, tuple[float, float, float]]]]  # 在档书轨迹
    n_raw_books: int      # ≥1 事件书数（密度审计）
    n_onfile: int         # 在档书数（≥2 事件）


def clean_bookset(timelines: dict[str, list[tuple[int, tuple[float, float, float]]]]) -> BooksetFace:
    """在档书判定（≥2 条 1x2 pre-match 事件/书）；pre-match 已在 SQL 侧过滤。"""
    onfile = {b: tl for b, tl in timelines.items() if len(tl) >= BOOK_MIN_EVENTS}
    return BooksetFace(onfile=onfile, n_raw_books=len(timelines), n_onfile=len(onfile))


class MatchConsensus:
    """一场的共识引擎：π̄(t) 截点缓存 + 逐行去水缓存（主=简单归一；Shin 臂）。"""

    def __init__(self, face: BooksetFace) -> None:
        self._times = {b: [t for t, _ in tl] for b, tl in face.onfile.items()}
        self._triples = {b: [o for _, o in tl] for b, tl in face.onfile.items()}
        self._row_devig: dict[tuple[str, int, bool], tuple[float, float, float]] = {}
        self._cache: dict[tuple[int, bool], tuple[float, float, float] | None] = {}

    def _row(self, book: str, idx: int, shin: bool) -> tuple[float, float, float]:
        key = (book, idx, shin)
        got = self._row_devig.get(key)
        if got is None:
            got = shin_probs(*self._triples[book][idx]) if shin else devig_simple(*self._triples[book][idx])
            self._row_devig[key] = got
        return got

    def at(self, cutoff_ms: int, shin: bool = False) -> tuple[float, float, float] | None:
        """π̄(cutoff)=各在档书以其 cutoff 前末笔报价去水、等权平均（约定 f）。"""
        key = (cutoff_ms, shin)
        if key in self._cache:
            return self._cache[key]
        probs: list[tuple[float, float, float]] = []
        for book, times in self._times.items():
            idx = bisect_right(times, cutoff_ms) - 1
            if idx >= 0:
                probs.append(self._row(book, idx, shin))
        out = (
            (
                sum(p[0] for p in probs) / len(probs),
                sum(p[1] for p in probs) / len(probs),
                sum(p[2] for p in probs) / len(probs),
            )
            if probs
            else None
        )
        self._cache[key] = out
        return out

    @property
    def close_cutoff(self) -> int:
        """π̄(close) 截点=书集最末笔时刻（pre-match 已滤，收盘共识口径）。"""
        return max(t for times in self._times.values() for t in times)


# ---- 接口 2：联合+单书事件抽取器 ---------------------------------------------


@dataclass(frozen=True)
class Move:
    """一笔达标缩短移动（单书、单向）。"""

    t: int                 # 移动时刻（新价发布时刻）
    book: str
    direction: str         # h/d/a
    o_prev: tuple[float, float, float]
    o_new: tuple[float, float, float]


@dataclass
class Event:
    """J 或 S 事件（一场一臂一行；主事件由 build 层选）。"""

    etype: str             # "J" | "S"
    t: int                 # 事件时刻（J=窗内首达 K 门；S=唯一达门书移动时刻）
    direction: str
    arm: str
    sid: str = ""
    movers: list[str] = field(default_factory=list)            # J：触发窗内达门书
    mover_times: dict[str, int] = field(default_factory=dict)  # J：各达门书窗内首动时刻
    lone_book: str = ""                                         # S：唯一达门书
    o_prev: tuple[float, float, float] | None = None            # S：触发对旧价
    o_new: tuple[float, float, float] | None = None             # S：触发对新价


def _qualifying_moves(face: BooksetFace, thr: float) -> dict[str, list[Move]]:
    """相邻事件对 ×三向 → 达幅度门的缩短移动（§3.2 单书移动定义）。"""
    moves: dict[str, list[Move]] = {d: [] for d in DIRS}
    for book, tl in face.onfile.items():
        for (t0, o0), (t1, o1) in zip(tl, tl[1:]):
            for d in DIRS:
                i = DIR_IDX[d]
                if o1[i] < o0[i] and (o0[i] - o1[i]) / o0[i] >= thr:
                    moves[d].append(Move(t=t1, book=book, direction=d, o_prev=o0, o_new=o1))
    for d in DIRS:
        moves[d].sort(key=lambda m: (m.t, m.book))
    return moves


def _scan_windows(moves: list[Move], w_ms: int) -> list[tuple[int, set[str]]]:
    """双指针滑窗：每个**不同**移动时刻的窗内 (t, 达门书集合)（约定 a/b）。

    同分钟多书移动在分钟粒度上不可分（观察者于 t 分钟看到全部同刻移动）
    ——窗态按合并后时刻求值：同 t 的连续移动只发末笔状态（中间态是
    逐笔推进的产物，非可观测态）。
    """
    out: list[tuple[int, set[str]]] = []
    counts: Counter[str] = Counter()
    left = 0
    for right, mv in enumerate(moves):
        counts[mv.book] += 1
        while moves[left].t <= mv.t - w_ms:  # (t−W, t] 左开
            counts[moves[left].book] -= 1
            if counts[moves[left].book] == 0:
                del counts[moves[left].book]
            left += 1
        if right + 1 == len(moves) or moves[right + 1].t != mv.t:
            out.append((mv.t, set(counts)))
    return out


def _dedup_60(moments: list[int]) -> list[int]:
    """同向 60min 去重（合并为同一事件，取首达时刻；§3.2 写死）。"""
    kept: list[int] = []
    for t in sorted(moments):
        if kept and t - kept[-1] < DEDUP_MS:
            continue
        kept.append(t)
    return kept


def extract_events(
    sid: str,
    face: BooksetFace,
    arm: str,
    *,
    bookset_min: int,
    thr: float,
    w_min: int,
    k: int,
    moves_cache: dict[float, dict[str, list[Move]]] | None = None,
) -> tuple[list[Event], dict[str, int]]:
    """一场一臂的事件抽取（接口 2；全 §3.2 规则内嵌）。

    双达门作废（约定 c）：原始达门时刻跨向 |Δt|≤W 俱废，计数入审计；
    然后逐向 60min 去重；单书面同构去重、无作废（约定 d/e）。书集门不足
    即本臂无事件（gate 计数由调用方入账）。
    """
    w_ms = int(w_min) * MIN_MS
    audit = {
        "n_onfile": face.n_onfile,
        "bookset_gate_pass": int(face.n_onfile >= bookset_min),
        "moves_qualifying": 0,
        "gate_moments_raw": 0,
        "voided_dual_gate": 0,
        "single_moments_raw": 0,
    }
    if face.n_onfile < bookset_min:
        return [], audit
    if moves_cache is not None and thr in moves_cache:
        moves = moves_cache[thr]
    else:
        moves = _qualifying_moves(face, thr)
        if moves_cache is not None:
            moves_cache[thr] = moves
    audit["moves_qualifying"] = sum(len(v) for v in moves.values())
    scans = {d: _scan_windows(moves[d], w_ms) for d in DIRS}
    raw_gates = {
        d: [t for t, books in scans[d] if len(books) >= k] for d in DIRS
    }
    audit["gate_moments_raw"] = sum(len(v) for v in raw_gates.values())
    # 双达门作废：跨向配对（约定 c）
    voided: dict[str, set[int]] = {d: set() for d in DIRS}
    for d1, d2 in (("h", "d"), ("h", "a"), ("d", "a")):
        for t1 in raw_gates[d1]:
            for t2 in raw_gates[d2]:
                if abs(t1 - t2) <= w_ms:
                    voided[d1].add(t1)
                    voided[d2].add(t2)
    audit["voided_dual_gate"] = sum(len(v) for v in voided.values())
    books_at = {d: {t: books for t, books in scans[d]} for d in DIRS}
    events: list[Event] = []
    for d in DIRS:
        for t in _dedup_60([t for t in raw_gates[d] if t not in voided[d]]):
            books = books_at[d][t]
            first_move = {
                m.book: m.t for m in reversed(moves[d]) if m.book in books and t - w_ms < m.t <= t
            }
            events.append(
                Event(etype="J", t=t, direction=d, arm=arm, sid=sid,
                      movers=sorted(books), mover_times=first_move)
            )
    # 单书对照（§3.2：同一窗内恰好仅 1 本达门书）
    for d in DIRS:
        singles = {t: books for t, books in scans[d] if len(books) == 1}
        audit["single_moments_raw"] += len(singles)
        lone_by_t = {m.t: m for m in moves[d]}
        for t in _dedup_60(sorted(singles)):
            m = lone_by_t[t]
            events.append(
                Event(etype="S", t=t, direction=d, arm=arm, sid=sid,
                      lone_book=m.book, o_prev=m.o_prev, o_new=m.o_new)
            )
    events.sort(key=lambda e: (e.t, 0 if e.etype == "J" else 1, DIR_IDX[e.direction]))
    return events, audit


def pick_main_event(events: list[Event]) -> Event | None:
    """主事件=每场首个达门事件（联合或单书均可，类型留痕；§3.2 一场一读）。

    events 已按 (t, J 先于 S, h/d/a) 排序（约定 i tie-break）。
    """
    return events[0] if events else None


# ---- 接口 3：事件级 z 派生器 -------------------------------------------------


def z_features(engine: MatchConsensus, ev: Event, w_ms: int, shin: bool = False) -> dict[str, float | None]:
    """z_J（联合：共识位移 d 向分量）或 z_S（单书同构）；Shin 臂按需派生。

    缺失=None（调用方置零入样本——§3.3 置零规则在拟合面装配层执行）。
    shin=False 跳过 Shin 变体（热点优化：Shin 臂读数只消主事件面，§5.4）。
    """
    i = DIR_IDX[ev.direction]
    out: dict[str, float | None] = {"z_J": None, "z_S": None, "z_J_shin": None, "z_S_shin": None}
    if ev.etype == "J":
        post, pre = engine.at(ev.t), engine.at(ev.t - w_ms)
        if post is not None and pre is not None:
            out["z_J"] = post[i] - pre[i]
        if shin:
            post_s, pre_s = engine.at(ev.t, shin=True), engine.at(ev.t - w_ms, shin=True)
            if post_s is not None and pre_s is not None:
                out["z_J_shin"] = post_s[i] - pre_s[i]
    else:
        assert ev.o_prev is not None and ev.o_new is not None
        out["z_S"] = devig_simple(*ev.o_new)[i] - devig_simple(*ev.o_prev)[i]
        if shin:
            out["z_S_shin"] = shin_probs(*ev.o_new)[i] - shin_probs(*ev.o_prev)[i]
    return out


def z_j_derivable(engine: MatchConsensus, ev: Event, w_ms: int) -> bool:
    """z_J 可派生性判定（不计值——非主臂计数专用；两截点均有书有报价）。"""
    return engine.at(ev.t) is not None and engine.at(ev.t - w_ms) is not None


# ---- 接口 5/6：JC 时延配对 + 报价存活面 --------------------------------------


@dataclass(frozen=True)
class JcFace:
    """一场 JC had 轨迹的读数前置件（接口 5/6 共用底座）。"""

    rows: list[tuple[int, tuple[float, float, float]]]  # pre-match 截尾后时序
    kickoff_ms: int
    n_post_kickoff: int  # 越界行数（约定 h guard，审计留痕）

    @property
    def first_t(self) -> int | None:
        return self.rows[0][0] if self.rows else None

    @property
    def stop_sale(self) -> int | None:
        """停售=had 轨迹末笔（pre-match 截尾后；§3.6 + 约定 h）。"""
        return self.rows[-1][0] if self.rows else None

    def quote_at(self, t: int) -> tuple[float, float, float] | None:
        """t 时刻在报价（末笔 ≤t）；在报价窗 [首笔, 末笔) 半开（约定 g）。"""
        if not self.rows or t < self.first_t or t >= self.stop_sale:
            return None
        times = [rt for rt, _ in self.rows]
        idx = bisect_right(times, t) - 1
        return self.rows[idx][1] if idx >= 0 else None

    def next_d_change(self, t: int, direction: str) -> int | None:
        """t 后首笔 d 向变价时刻（对照 t 时刻在报价的 d 分量；None=删失）。"""
        q = self.quote_at(t)
        if q is None:
            return None
        i = DIR_IDX[direction]
        for rt, odds in self.rows:
            if rt > t and odds[i] != q[i]:
                return rt
        return None  # 右删失：至收笔无 d 向跟随（§3.5 E-08 干净口径）


def build_jc_face(traj: list[tuple[int, tuple[float, float, float]]], kickoff_ms: int) -> JcFace:
    rows = sorted((t, o) for t, o in traj if t < kickoff_ms)
    return JcFace(rows=rows, kickoff_ms=kickoff_ms, n_post_kickoff=len(traj) - len(rows))


def jc_change_rows(face: JcFace) -> list[tuple[int, tuple[str, ...]]]:
    """JC 变价行（与前行三向任一分量不同）→ (t, 变化向集)。"""
    out: list[tuple[int, tuple[str, ...]]] = []
    for (t0, o0), (t1, o1) in zip(face.rows, face.rows[1:]):
        changed = tuple(d for d in DIRS if o1[DIR_IDX[d]] != o0[DIR_IDX[d]])
        if changed:
            out.append((t1, changed))
    return out


def attribute_changes(
    j_events: list[Event], changes: list[tuple[int, tuple[str, ...]]]
) -> dict[int, list[tuple[int, tuple[str, ...]]]]:
    """归因去重（§3.5 L-09 防御）：每笔 JC 变价只归因于其之前最近的联合事件。"""
    by_t: dict[int, list[tuple[int, tuple[str, ...]]]] = {ev.t: [] for ev in j_events}
    gates = sorted(by_t)
    for ct, dirs in changes:
        idx = bisect_right(gates, ct) - 1
        if idx >= 0:
            by_t[gates[idx]].append((ct, dirs))
    return by_t


def delay_pairing(ev: Event, jcf: JcFace, attributed: list[tuple[int, tuple[str, ...]]] | None = None) -> dict[str, Any]:
    """接口 5：每事件下一笔 d 向变价/删失（逐事件口径）+ 归因去重干净口径列。

    followed_clean=归因到本事件的 JC 变价行中存在 d 向变价（§3.5 干净口径；
    dirs=该行相对其前行的实际变化向集）。
    """
    t_c = jcf.next_d_change(ev.t, ev.direction)
    q = jcf.quote_at(ev.t)
    clean = None
    if attributed is not None:
        i = DIR_IDX[ev.direction]
        clean = any(i in {DIR_IDX[c] for c in dirs} for _ct, dirs in attributed)
    return {
        "t_ms": ev.t,
        "etype": ev.etype,
        "direction": ev.direction,
        "jc_on_sale_at_t": q is not None,
        "t_follow": t_c,
        "followed": t_c is not None,
        "delta_min": (t_c - ev.t) / MIN_MS if t_c is not None else None,
        "followed_clean": clean,
    }


def survival_window(ev: Event, jcf: JcFace) -> dict[str, Any]:
    """接口 6：可成交窗 [t_J, min(下一笔 d 向变价, 停售)) 存活时长表。"""
    q = jcf.quote_at(ev.t)
    stop = jcf.stop_sale
    if q is None or stop is None or ev.t >= stop:
        reason = "未开售" if (jcf.first_t is not None and ev.t < jcf.first_t) else (
            "无JC轨迹" if not jcf.rows else "已停售"
        )
        return {
            "t_ms": ev.t,
            "etype": ev.etype,
            "executable": False,
            "reason": reason,
            "survive_min": None,
        }
    t_c = jcf.next_d_change(ev.t, ev.direction)
    end = min(t_c, stop) if t_c is not None else stop
    return {
        "t_ms": ev.t,
        "etype": ev.etype,
        "executable": True,
        "reason": "",
        "end_ms": end,
        "ended_by": "d_change" if (t_c is not None and t_c <= stop) else "stop_sale",
        "survive_min": (end - ev.t) / MIN_MS,
    }


# ---- 接口 4：来源可靠性 r_b --------------------------------------------------


@dataclass
class RbAccumulator:
    """搜索窗内 r_b 估计累积器（逐书×月；留出窗只消费，§3.4）。"""

    moves: list[dict[str, Any]] = field(default_factory=list)  # book/t/month/direction/agree
    speeds: dict[str, list[float]] = field(default_factory=dict)  # book → 窗内接近度样本

    def add_match(self, face: BooksetFace, engine: MatchConsensus, sid: str, thr: float) -> None:
        """收录一场全部达标移动（主门 3%）+ 收盘净方向一致标记（约定 j）。"""
        moves = _qualifying_moves(face, thr)
        if not any(moves.values()):
            return
        close = engine.at(engine.close_cutoff)
        for d in DIRS:
            for m in moves[d]:
                i = DIR_IDX[d]
                pre = engine.at(m.t)
                agree = None
                if pre is not None and close is not None:
                    shift = [close[j] - pre[j] for j in range(3)]
                    best = max(range(3), key=lambda j: (shift[j], -j))  # 并列取 h>d>a
                    agree = int(best == i)
                self.moves.append(
                    {"book": m.book, "t": m.t, "month": month_key(m.t), "direction": d,
                     "sid": sid, "agree": agree}
                )

    def add_speeds(self, j_events: list[Event], w_ms: int) -> None:
        """J 事件触发窗内各达门书的先到速度（1−|t_move−t_J|/W，§3.4）。"""
        for ev in j_events:
            if ev.etype != "J":
                continue
            for book, t_move in ev.mover_times.items():
                closeness = 1.0 - (ev.t - t_move) / w_ms
                self.speeds.setdefault(book, []).append(max(0.0, min(1.0, closeness)))

    def table(self) -> list[dict[str, Any]]:
        """逐书×月表：expanding 先验准确率 × 先验先到速度均值 → r_b（约定 j）。"""
        by_book: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for m in self.moves:
            if m["agree"] is None:
                continue
            by_book.setdefault(m["book"], {}).setdefault(m["month"], []).append(m)
        out: list[dict[str, Any]] = []
        for book, months in sorted(by_book.items()):
            month_keys = sorted(months)
            for i, mk in enumerate(month_keys):
                prior = [m for prior_mk in month_keys[:i] for m in months[prior_mk]]
                if not prior:
                    continue
                acc = sum(m["agree"] for m in prior) / len(prior)
                speeds = self.speeds.get(book, [])
                speed = float(sum(speeds) / len(speeds)) if speeds else None
                out.append(
                    {
                        "book": book,
                        "month": mk,
                        "n_moves_month": len(months[mk]),
                        "n_prior_moves": len(prior),
                        "acc_prior": acc,
                        "speed_prior_mean": speed,
                        "r_b": speed * acc if speed is not None else None,
                    }
                )
        return out


# ---- 自检（assert 型；票面任务 4） -------------------------------------------

def assert_invariants(
    face: BooksetFace,
    events: list[Event],
    kickoff_ms: int,
    arm_cfg: dict[str, float],
) -> None:
    """抽取不变量：PIT 时序/去重/门参数回读/双达门（违例即抛）。"""
    w_ms = int(arm_cfg["w_min"]) * MIN_MS
    k = int(arm_cfg["k"])
    thr = float(arm_cfg["thr"])
    moves = _qualifying_moves(face, thr)
    for ev in events:
        assert ev.t < kickoff_ms, f"PIT 违例：事件时刻 ≥ kickoff（{ev}）"
        if ev.etype == "J":
            books = {m.book for m in moves[ev.direction] if ev.t - w_ms < m.t <= ev.t}
            assert len(books) >= k, f"门参数回读失败：窗内书 {len(books)} < K={k}（{ev}）"
            assert set(ev.movers) == books, f"movers 与窗内达门书集合不一致（{ev}）"
        else:
            books = {m.book for m in moves[ev.direction] if ev.t - w_ms < m.t <= ev.t}
            assert len(books) == 1 and books == {ev.lone_book}, (
                f"单书事件窗内书数 {len(books)} ≠ 1（{ev}；窗内={books}）"
            )
    # 去重不变量：同向同类事件两两间距 ≥60min
    seen: dict[tuple[str, str], int] = {}
    for ev in sorted(events, key=lambda e: e.t):
        key = (ev.etype, ev.direction)
        if key in seen:
            assert ev.t - seen[key] >= DEDUP_MS, f"60min 去重违例（{key}）"
        seen[key] = ev.t
    # 双达门：存活 J 事件跨向不落在同窗（|Δt| ≤ W 均已被作废）
    j_by_dir = {d: [e.t for e in events if e.etype == "J" and e.direction == d] for d in DIRS}
    for d1, d2 in (("h", "d"), ("h", "a"), ("d", "a")):
        for t1 in j_by_dir[d1]:
            for t2 in j_by_dir[d2]:
                assert abs(t1 - t2) > w_ms, "双达门作废违例：跨向存活 J 事件同窗"


def quantiles(xs: list[float], qs: tuple[float, ...] = (0.1, 0.5, 0.9)) -> dict[str, float]:
    """覆盖账分位数（线性插值；空→NaN）。"""
    if not xs:
        return {f"p{int(q * 100)}": math.nan for q in qs}
    s = sorted(xs)

    def at(q: float) -> float:
        pos = q * (len(s) - 1)
        lo = int(math.floor(pos))
        hi = min(lo + 1, len(s) - 1)
        frac = pos - lo
        return float(s[lo] * (1 - frac) + s[hi] * frac)

    return {f"p{int(q * 100)}": at(q) for q in qs}
