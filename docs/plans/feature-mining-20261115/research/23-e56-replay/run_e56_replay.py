#!/usr/bin/env python3
"""票 23 · E-56 赔率序列特征族·历史回放执行（冻结协议首跑，2026-11-15）。

规格=冻结预注册 research/20-odds-sequence-prereg-draft.md §1-§8（四项全照
推荐；唯一规格来源）。本脚本零新增规格自由度；实现层约定（预注册未显式
钉死处）逐一备案于本头（core 数值件=goalx_backend.evaluation.odds_sequence，
金值单测 apps/backend/tests/unit/test_odds_sequence.py）：

1. **网格（§4）**：m_full=7={H-S1×市场 1x2/ah/ou}∪{H-S2×玩法 had/hhad/
   ttg}∪{H-S3 池化}；era 分层（pre/post 2023-24，gold ERA_TRAJECTORY_SEASON
   同值）与 tier3 臂=敏感性臂不入分母；τ 由开发窗 CV 承担不乘分母。
2. **单次历史回放（§6）**：评估窗=全脸十年（2627 排除）；每行预测=28 日
   网格 expanding refit（训练=kickoff 严格早于网格点的一切已结算行——
   PIT 特征+已 settle 标签，无泄漏；E-40 rolling 同构）；首段（face 起
   28 日内、训练空）=warm-up 剔除留痕；开发窗（kickoff<2022-07-01，E-40
   搜索窗同界）只用于 τ 选择与 z 标准化冻结——主读数=全窗（§4 评估窗
   字面），开发窗外子窗读数随报（描述性不进门，防 τ 轻度双蘸）。
3. **H-S3 池化（§2）**：三腿拼接 d 向量 concat 单检（m=1）：had 腿=
   源T 1x2 共识基线+1x2 二代块→+had 块（三向，结局空间对齐）；hhad 腿=
   源T AH 二值基线+AH 块→+hhad 块（二值，JC 整数线 push=hhad 平局档行
   剔除留痕；行集=AH 面∩hhad 面——源T 线 push 已剔者为交集损失，备案）；
   ttg 腿=源T OU 二值基线+OU 块→+ttg 块（二值，源T OU 收盘线口径）。
   两步各自 τ（开发窗 CV）；读数只报 step1→step2（step0→step1=H-S1
   领地不双报）；池化 RPS 不报（三腿结局空间异构）。
4. **结算（§1.3+core 备案 4）**：AH/OU 二值=水位隐含概率侧（srct 线主让
   为正；OU home_water=大于侧）；push 行（margin−line=0）剔除留痕；hhad
   三向=JC 线（主让为负，整数线断言）调整后三向；ttg 8 档带 min(hg+ag,7)。
   结算=桥接行 join fixture_universe 比分（语料权威）。
5. **基线（§1.3）**：1x2=top-8 中位去水共识收盘（票 05 面同口径——本面
   从事件流直读 top-8 末笔 devig 后跨书中位；≥5 有效书+odds>1.0）；AH/OU=
   11 书收盘中位线锚（中位线书群的中位水位→HK 水位去水；偶数书中位
   半阶点取最近线书群，tie 取浅线）；JC=末笔（published_at, source_order
   序）简单归一（hhad 取末笔所在线；ttg 逐档末笔，缺档行如实保留 None
   ——拟合面按有效档归一，档缺席计数入覆盖账；有效档 <2→行剔除留痕）。
6. **供给门槛（§4）**：轨道锚 PIT 可得（三锚齐备主判、缺早窗降级中晚窗
   留痕——None 特征标准化后 0）；基线 ≥5 有效书；桥面 tier1/2/4+
   score_check≠mismatch+is_cancel 剔除+2627 排除；格 n≥200（E-32 地板，
   过滤后 m 双报，操作面=过滤口径 Bourgon 2010）；禁按 p 筛。
7. **fail-loud 复现门（§6）**：读数前重验桥金值（in-scope 32,648/linked
   29,943/0.9171/tier1_share 0.3248/tiers 9,724/11,137/7,189,1,893/
   mismatch 88/挂因 2,705）与票 05 面金值（8,470,926 行/invalid_odds_rows
   =64；min_cell 0.9874 由重建日志 23-bookclose-rebuild.log 当次自证）；
   #31 恒等式（Σπ≡1 全行零违例〔ttg 按有效档和〕；AH/OU 线轨道 0.125
   网格自洽违例率 ≤0.5%——0.25 主阶+偶数书中位 0.125 半阶点均合法，
   网格外值=构造 bug）。不复现=立即停止上报。
8. **一读不回头**：--stage replay 输出已存在即拒跑（无逃生门）；faces/
   coverage 幂等可重建（供给面非读数面）。长跑 nohup+PID 落盘。
9. **#35 轨迹持久化**：特征块逐场值+轨道锚表（面 parquet）+逐场 d/LL
   （读数 parquet）落盘 artifacts/——读数可复算。
10. **ttg 快照口径**：档位行按 published_at 聚合成快照（同刻同档多行取
    末序）；焦点档=快照内最低 sp 档；迁移计数=焦点档相邻快照变化次数；
    焦点档轨迹波动=末快照焦点档归一概率可用子序列 TV。had 块=变价次数+
    间隔 p25/p50/p75（小时，线性插值分位）+首末 Δπ 三向；hhad 块=线迁移
    计数+两端水位首末漂移（小数赔率差）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
import time
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy import stats as sps

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[4] / "apps" / "backend" / "src"))

from goalx_backend.evaluation import odds_sequence as osq  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
DAY_MS = 86_400_000
STEP_MS = osq.REFIT_STEP_DAYS * DAY_MS
CORPUS_DUCK = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
REPO = HERE.parents[4]
RESEARCH_DB = REPO / "data" / "goalx-research.db"
BOARD = REPO / ".scratch" / "feature-mining-20261115"
REPORTS = BOARD / "reports"
ARTIFACTS = REPORTS / "23-artifacts"
READINGS_JSON = REPORTS / "23-e56-replay-readings.json"
SHIN_ARM_JSON = REPORTS / "23-e56-replay-shin-arm.json"
FACES_AUDIT = REPORTS / "23-faces-audit.json"
COVERAGE_JSON = REPORTS / "23-coverage-account.json"
BOOKCLOSE_LOG = REPORTS / "23-bookclose-rebuild.log"

DEV_END_MS = int(datetime(2022, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
ERA_SEASON = "2023-24"
MIN_CELL_N = 200
ALPHA = 0.05
#: 家族校正 MDE 倍数（§3.2：z=Φ⁻¹(1−0.05/7)+0.84——只入功效）
MDE80_FAMILY_K = float(sps.norm.ppf(1 - 0.05 / 7) + 0.84)
SCOPE_LEAGUES = (
    "英超", "西甲", "德甲", "意甲", "法甲", "英冠", "荷甲", "葡超", "土超",
    "比甲", "苏超", "瑞超", "挪超", "欧冠杯", "欧罗巴杯",
)
TOP8_NAMES = (
    "Bet 365", "Pinnacle", "William Hill", "Ladbrokes", "Crown",
    "Interwetten", "1xBet", "Betfair",
)
FAMILY_CELLS = ("s1_1x2", "s1_ah", "s1_ou", "s2_had", "s2_hhad", "s2_ttg", "s3_pooled")
TTG_BANDS = 8

BLOCK_1X2 = tuple(
    f"{p}_{k}_{i}" for p in ("h", "a") for k in ("slope", "tv", "turn") for i in (1, 2, 3)
) + ("dens_centroid", "dens_iqr")
BLOCK_LINE = tuple(
    f"l_{k}_{i}" for k in ("slope", "tv", "turn") for i in (1, 2, 3)
) + ("dens_centroid", "dens_iqr")
BLOCK_HAD = ("n_changes", "gap_p25", "gap_p50", "gap_p75", "dpi_h", "dpi_d", "dpi_a")
BLOCK_HHAD = ("line_migrations", "dw_h", "dw_a")
BLOCK_TTG = ("focus_migrations", "focus_tv")

BRIDGE_GOLDEN: dict[str, float] = {
    "total": 32_648, "linked": 29_943, "ambiguous": 0, "miss": 2_705,
    "aligned_rate": 0.9171, "tier1_share": 0.3248,
    "tier1": 9_724, "tier2": 11_137, "tier3": 7_189, "tier4": 1_893,
    "mismatch": 88, "league_absent": 2_053, "league_day_empty": 314,
    "name_unresolved": 338,
}
BOOKCLOSE_GOLDEN: dict[str, float] = {"rows": 8_470_926, "invalid_odds_rows": 64}
#: ttg σ 情景带（§3.2 冻结；只入功效）
TTG_SIGMA_BAND = (0.05, 0.10, 0.20)


# --------------------------------------------------------------- 基础件


@dataclass(frozen=True)
class Fixture:
    """fixture_universe 投影行（kickoff=UTC ms；比分=结算权威）。"""

    league: str
    season: str
    kickoff_ms: int
    home_goals: int
    away_goals: int


@dataclass(frozen=True)
class BridgeRow:
    """桥接行（mismatch/cancel/2627/未结算已剔；tier 随行供主判/臂过滤）。"""

    jc_match_id: str
    sid: str
    tier: str


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def sha_rows(rows: list[dict[str, Any]]) -> str:
    """面内容摘要（行按 sid 排序；列名序规范）。"""
    canon = json.dumps(
        [sorted(r.items(), key=lambda kv: kv[0]) for r in sorted(rows, key=lambda r: str(r["sid"]))],
        ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def write_parquet(rows: list[dict[str, Any]], path: Path) -> None:
    """行集 → parquet（空面拒写——fail-loud）。"""
    if not rows:
        raise RuntimeError(f"空面拒写 parquet：{path}")
    cols = list(rows[0])
    table = pa.table({c: pa.array([r.get(c) for r in rows]) for c in cols})
    pq.write_table(table, path)


def read_parquet(path: Path) -> list[dict[str, Any]]:
    return pq.read_table(path).to_pylist()


# --------------------------------------------------------------- 数据装载


def load_fixtures(duck: duckdb.DuckDBPyConnection) -> dict[str, Fixture]:
    """universe 投影（scope 15 联赛；2627 排除；kickoff/比分缺席行不载）。"""
    leagues = ",".join(f"'{n}'" for n in SCOPE_LEAGUES)
    rows = duck.execute(
        f"""
        SELECT sid, league, season,
               epoch_ms(timezone('Asia/Shanghai', kickoff)) AS koms,
               home_goals, away_goals
        FROM fixture_universe
        WHERE kickoff IS NOT NULL AND league IN ({leagues})
          AND season <> '2026-27'
          AND home_goals IS NOT NULL AND away_goals IS NOT NULL
        """  # noqa: S608 联赛清单=模块常量
    ).fetchall()
    return {
        str(r[0]): Fixture(str(r[1]), str(r[2]), int(r[3]), int(r[4]), int(r[5]))
        for r in rows
    }


def resolve_top8(duck: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """top-8 书名 → bookmaker_id（space=1x2 字典精确匹配；歧义/未中=炸）。"""
    by_name: dict[str, list[str]] = {}
    for name, book_id in duck.execute(
        "SELECT name_en, bookmaker_id FROM bookmaker WHERE space = '1x2'"
    ).fetchall():
        if name:
            by_name.setdefault(str(name), []).append(str(book_id))
    out: dict[str, str] = {}
    for name in TOP8_NAMES:
        hits = by_name.get(name, [])
        if len(hits) != 1:
            raise RuntimeError(f"top-8 书解析失败：{name}→{hits}")
        out[name] = hits[0]
    return out


def stream_ah_ou(duck: duckdb.DuckDBPyConnection, market: str) -> duckdb.DuckDBPyConnection:
    """AH/OU PIT 事件流游标（线+双水全有效；ORDER BY sid, t, book）。"""
    leagues = ",".join(f"'{n}'" for n in SCOPE_LEAGUES)
    return duck.execute(
        f"""
        WITH scoped AS (
            SELECT sid, season, epoch_ms(timezone('Asia/Shanghai', kickoff)) AS koms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL AND league IN ({leagues})
              AND season <> '2026-27'
        )
        SELECT e.sid, epoch_ms(e.published_at) AS t, e.bookmaker_id,
               e.source_order, e.line, e.home_water, e.away_water
        FROM odds_change_event e JOIN scoped s ON s.sid = e.sid
        WHERE e.market = ?
          AND e.published_at IS NOT NULL AND e.line IS NOT NULL
          AND e.home_water > 0 AND e.away_water > 0
          AND epoch_ms(e.published_at) <= s.koms
        ORDER BY e.sid, t, e.source_order, e.bookmaker_id
        """,  # noqa: S608 联赛清单=模块常量
        [market],
    )


def stream_1x2(duck: duckdb.DuckDBPyConnection, top8_ids: dict[str, str]) -> duckdb.DuckDBPyConnection:
    """1x2 top-8 PIT 事件流游标（三价全 >1.0；ORDER BY sid, t, book）。"""
    leagues = ",".join(f"'{n}'" for n in SCOPE_LEAGUES)
    ids = ",".join(f"'{i}'" for i in sorted(top8_ids.values()))
    return duck.execute(
        f"""
        WITH scoped AS (
            SELECT sid, season, epoch_ms(timezone('Asia/Shanghai', kickoff)) AS koms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL AND league IN ({leagues})
              AND season <> '2026-27'
        )
        SELECT e.sid, epoch_ms(e.published_at) AS t, e.bookmaker_id,
               e.source_order, e.odds_home, e.odds_draw, e.odds_away
        FROM odds_change_event e JOIN scoped s ON s.sid = e.sid
        WHERE e.market = '1x2'
          AND e.bookmaker_id IN ({ids})
          AND e.published_at IS NOT NULL
          AND e.odds_home > 1.0 AND e.odds_draw > 1.0 AND e.odds_away > 1.0
          AND epoch_ms(e.published_at) <= s.koms
        ORDER BY e.sid, t, e.source_order, e.bookmaker_id
        """  # noqa: S608 书单/联赛清单=模块常量
    )


@dataclass(frozen=True)
class JcEvent:
    """银 JC 事件行（had/hhad 三向；ttg=sp+outcome；hhad 另带 goal_line）。"""

    t: int
    order: int
    odds_h: float | None
    odds_d: float | None
    odds_a: float | None
    sp: float | None
    outcome: str | None
    goal_line: float | None


def load_jc_events(duck: duckdb.DuckDBPyConnection, playtype: str) -> dict[str, list[JcEvent]]:
    """银 JC playtype 事件 → match_id 行袋（(published_at, source_order) 升序）。"""
    out: dict[str, list[JcEvent]] = {}
    cur = duck.execute(
        """
        SELECT match_id, epoch_ms(published_at), source_order,
               odds_h, odds_d, odds_a, sp, outcome, goal_line
        FROM jc_sp_change_event
        WHERE playtype = ?
        ORDER BY match_id, epoch_ms(published_at), source_order
        """,
        [playtype],
    )
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for mid, t, order, oh, od, oa, sp, outcome, gl in batch:
            if t is None:
                continue
            out.setdefault(str(mid), []).append(
                JcEvent(int(t), int(order), oh, od, oa, sp,
                        str(outcome) if outcome is not None else None, gl)
            )
    return out


def load_bridge(research_db: Path, fixtures: dict[str, Fixture]) -> list[BridgeRow]:
    """linked 行（mismatch 剔除留痕；cancel 剔除；fixture 面滤 2627/未结算）。"""
    conn = sqlite3.connect(f"file:{research_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT jc_match_id, sid, tier, score_check, meta
            FROM jc_srct_identity
            WHERE status = 'linked'
              AND (score_check IS NULL OR score_check <> 'mismatch')
            """
        ).fetchall()
    finally:
        conn.close()
    out: list[BridgeRow] = []
    cancels = 0
    for r in rows:
        meta = json.loads(str(r["meta"]) or "{}")
        if int(meta.get("is_cancel", 0) or 0):
            cancels += 1
            continue
        sid = str(r["sid"])
        if sid not in fixtures:
            continue
        out.append(BridgeRow(str(r["jc_match_id"]), sid, str(r["tier"])))
    sayln(f"[bridge] linked 非 mismatch {len(rows)} 行（cancel {cancels}；fixture 面内 {len(out)}）")
    return out


# --------------------------------------------------------------- 源T 面构造


def _morphology_features(
    track: list[tuple[int, float]], kickoff_ms: int, prefix: str
) -> dict[str, float | None]:
    """单轨道形态件：斜率×3+窗 TV×3+窗转折×3（§1.1 前三行）。"""
    feats: dict[str, float | None] = {}
    s1, s2, s3 = osq.slopes_from_anchors(track, kickoff_ms)
    feats[f"{prefix}_slope_1"], feats[f"{prefix}_slope_2"], feats[f"{prefix}_slope_3"] = s1, s2, s3
    for wi, (start, end) in enumerate(osq.WINDOWS_MS, start=1):
        series = osq.window_series(track, kickoff_ms + start, kickoff_ms + end)
        feats[f"{prefix}_tv_{wi}"] = osq.total_variation(series)
        feats[f"{prefix}_turn_{wi}"] = float(osq.turn_count(series))
    return feats


def _anchor_columns(
    track: list[tuple[int, float]], kickoff_ms: int, prefix: str
) -> dict[str, float | None]:
    """轨道锚表列（值+观测时刻；#35 持久化——锚时刻=边界前最后事件时刻）。"""
    out: dict[str, float | None] = {}
    names = ("10d", "72h", "24h", "close")
    for name, off in zip(names, osq.ANCHOR_BOUNDARIES_MS, strict=True):
        boundary = kickoff_ms + off
        out[f"{prefix}_a_{name}"] = osq.anchor_value(track, boundary)
        out[f"{prefix}_at_{name}"] = max((t for t, _ in track if t <= boundary), default=None)
    return out


def build_face_1x2(
    duck: duckdb.DuckDBPyConnection, top8_ids: dict[str, str]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """H-S1 1x2 面：top-8 中位概率轨道块（20 特征）+共识收盘基线（三向）。"""
    fixtures = load_fixtures(duck)
    audit = {"universe": len(fixtures), "no_events": 0, "baseline_lt5": 0, "rows": 0}
    rows: list[dict[str, Any]] = []
    events: list[tuple[int, str, float, float]] = []
    cur_sid: str | None = None
    t0 = time.time()

    def flush(sid: str) -> None:
        fx = fixtures.get(sid)
        if fx is None:
            return
        if not events:
            audit["no_events"] += 1
            return
        close_by_book: dict[str, tuple[float, float]] = {}
        close_odds_by_book: dict[str, tuple[float, float, float]] = {}
        for t, book, ph, pa, oh, od, oa in events:  # 升序=末笔胜出
            close_by_book[book] = (ph, pa)
            close_odds_by_book[book] = (oh, od, oa)
        if len(close_by_book) < 5:
            audit["baseline_lt5"] += 1
            return
        mh = float(np.median([v[0] for v in close_by_book.values()]))
        ma = float(np.median([v[1] for v in close_by_book.values()]))
        md = max(1.0 - mh - ma, 1e-6)
        total = mh + md + ma
        track_h = osq.build_median_track([(t, b, ph) for t, b, ph, *_ in events])
        track_a = osq.build_median_track([(t, b, pa) for t, b, _, pa, *_ in events])
        centroid, iqr = osq.density_features(
            [(t - fx.kickoff_ms) / DAY_MS for t, *_ in events]
        )
        row: dict[str, Any] = {
            "sid": sid, "league": fx.league, "season": fx.season,
            "kickoff_ms": fx.kickoff_ms, "tier": None,
            "outcome": osq.outcome_1x2(fx.home_goals, fx.away_goals),
            "q_h": mh / total, "q_d": md / total, "q_a": ma / total,
            "dens_centroid": centroid, "dens_iqr": iqr,
        }
        # Shin 臂锚（§1 去水协议：逐书 Shin→跨书中位，与主锚同构只换去水）
        shin_by_book = [osq.shin_probs(v) for v in close_odds_by_book.values()]
        sh = float(np.median([v[0] for v in shin_by_book]))
        sa = float(np.median([v[2] for v in shin_by_book]))
        sd_ = max(1.0 - sh - sa, 1e-6)
        stotal = sh + sd_ + sa
        row.update(qs_h=sh / stotal, qs_d=sd_ / stotal, qs_a=sa / stotal)
        row.update(_morphology_features(track_h, fx.kickoff_ms, "h"))
        row.update(_morphology_features(track_a, fx.kickoff_ms, "a"))
        row.update(_anchor_columns(track_h, fx.kickoff_ms, "h"))
        row.update(_anchor_columns(track_a, fx.kickoff_ms, "a"))
        rows.append(row)
        audit["rows"] += 1

    cur = stream_1x2(duck, top8_ids)
    while True:
        batch = cur.fetchmany(100_000)
        if not batch:
            break
        for sid, t, book, _order, oh, od, oa in batch:
            if sid != cur_sid:
                if cur_sid is not None:
                    flush(cur_sid)
                cur_sid = str(sid)
                events = []
            ph, _pd, pa = osq.devig3(float(oh), float(od), float(oa))
            events.append((int(t), str(book), ph, pa, float(oh), float(od), float(oa)))
    if cur_sid is not None:
        flush(cur_sid)
    sayln(f"[face s1_1x2] {audit}（{time.time() - t0:.0f}s）")
    return rows, audit


def build_face_ah_ou(
    duck: duckdb.DuckDBPyConnection, market: str
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """H-S1 AH/OU 面：11 书中位线轨道块（11 特征）+收盘中位线锚基线（二值）。"""
    fixtures = load_fixtures(duck)
    audit = {"universe": len(fixtures), "no_events": 0, "baseline_lt5": 0,
             "push": 0, "tv_identity_violations": 0, "rows": 0}
    rows: list[dict[str, Any]] = []
    events: list[tuple[int, str, float, float, float]] = []
    cur_sid: str | None = None
    t0 = time.time()

    def flush(sid: str) -> None:
        fx = fixtures.get(sid)
        if fx is None:
            return
        if not events:
            audit["no_events"] += 1
            return
        close_by_book: dict[str, tuple[float, float, float]] = {}
        for t, book, line, hw, aw in events:  # 升序=末笔胜出
            close_by_book[book] = (line, hw, aw)
        if len(close_by_book) < 5:
            audit["baseline_lt5"] += 1
            return
        closes = list(close_by_book.values())
        med_line = float(np.median([c[0] for c in closes]))
        at_line = [c for c in closes if abs(c[0] - med_line) < 1e-9]
        if not at_line:  # 偶数书中位半阶点：最近线书群（tie 取浅线）
            deeper = [c[0] for c in closes if c[0] > med_line]
            shallower = [c[0] for c in closes if c[0] < med_line]
            nearest = min(deeper) if deeper else max(shallower)
            at_line = [c for c in closes if abs(c[0] - nearest) < 1e-9]
        p_side = osq.devig2_hk(
            float(np.median([c[1] for c in at_line])),
            float(np.median([c[2] for c in at_line])),
        )[0]
        margin = (
            fx.home_goals - fx.away_goals if market == "ah" else fx.home_goals + fx.away_goals
        )
        outcome = osq.settle_binary(margin, med_line)
        if outcome is None:
            audit["push"] += 1
            return
        track = osq.build_median_track([(t, b, line) for t, b, line, _, _ in events])
        if not osq.tv_line_steps_identity(track):
            audit["tv_identity_violations"] += 1
        centroid, iqr = osq.density_features(
            [(t - fx.kickoff_ms) / DAY_MS for t, *_ in events]
        )
        row: dict[str, Any] = {
            "sid": sid, "league": fx.league, "season": fx.season,
            "kickoff_ms": fx.kickoff_ms, "tier": None,
            "outcome": outcome,
            "q_side": min(max(p_side, 1e-6), 1 - 1e-6),
            "close_line": med_line,
            "dens_centroid": centroid, "dens_iqr": iqr,
        }
        row.update(_morphology_features(track, fx.kickoff_ms, "l"))
        row.update(_anchor_columns(track, fx.kickoff_ms, "l"))
        rows.append(row)
        audit["rows"] += 1

    cur = stream_ah_ou(duck, market)
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for sid, t, book, _order, line, hw, aw in batch:
            if sid != cur_sid:
                if cur_sid is not None:
                    flush(cur_sid)
                cur_sid = str(sid)
                events = []
            events.append((int(t), str(book), float(line), float(hw), float(aw)))
    if cur_sid is not None:
        flush(cur_sid)
    sayln(f"[face {market}] {audit}（{time.time() - t0:.0f}s）")
    return rows, audit


# --------------------------------------------------------------- JC 面构造


def _had_face(
    br: BridgeRow, fx: Fixture, raw: list[JcEvent], audit: dict[str, int]
) -> dict[str, Any] | None:
    """had：变价次数+间隔分位+首末 Δπ（7 特征）；末笔三向基线。"""
    valid = [
        e for e in raw
        if e.odds_h is not None and e.odds_d is not None and e.odds_a is not None
        and e.odds_h > 1.0 and e.odds_d > 1.0 and e.odds_a > 1.0
        and e.t <= fx.kickoff_ms
    ]
    audit["invalid_event_rows"] += len(raw) - len(valid)
    if len(valid) < 2:
        audit["pit_empty"] += 1
        return None
    first = osq.devig3(valid[0].odds_h, valid[0].odds_d, valid[0].odds_a)
    last = osq.devig3(valid[-1].odds_h, valid[-1].odds_d, valid[-1].odds_a)
    last_shin = osq.shin_probs(
        (float(valid[-1].odds_h), float(valid[-1].odds_d), float(valid[-1].odds_a))
    )
    ts = [e.t for e in valid]
    gaps_h = [(b - a) / 3_600_000 for a, b in zip(ts, ts[1:], strict=False)]
    row: dict[str, Any] = {
        "sid": br.sid, "jc_match_id": br.jc_match_id, "tier": br.tier,
        "league": fx.league, "season": fx.season, "kickoff_ms": fx.kickoff_ms,
        "outcome": osq.outcome_1x2(fx.home_goals, fx.away_goals),
        "q_h": last[0], "q_d": last[1], "q_a": last[2],
        "qs_h": last_shin[0], "qs_d": last_shin[1], "qs_a": last_shin[2],
        "n_changes": float(len(valid)),
        "dpi_h": last[0] - first[0], "dpi_d": last[1] - first[1],
        "dpi_a": last[2] - first[2],
    }
    if gaps_h:
        q25, q50, q75 = np.percentile(gaps_h, [25, 50, 75])
        row.update(gap_p25=float(q25), gap_p50=float(q50), gap_p75=float(q75))
    else:
        row.update(gap_p25=None, gap_p50=None, gap_p75=None)
    return row


def _hhad_face(
    br: BridgeRow, fx: Fixture, raw: list[JcEvent], audit: dict[str, int]
) -> dict[str, Any] | None:
    """hhad：线迁移计数+两端水位首末漂移（3 特征）；末笔线三向基线。"""
    valid = [
        e for e in raw
        if e.goal_line is not None and float(e.goal_line).is_integer()
        and e.odds_h is not None and e.odds_d is not None and e.odds_a is not None
        and e.odds_h > 1.0 and e.odds_d > 1.0 and e.odds_a > 1.0
        and e.t <= fx.kickoff_ms
    ]
    audit["invalid_event_rows"] += len(raw) - len(valid)
    if len(valid) < 2:
        audit["pit_empty"] += 1
        return None
    migrations = sum(
        1 for a, b in zip(valid, valid[1:], strict=False) if a.goal_line != b.goal_line
    )
    last = valid[-1]
    q = osq.devig3(last.odds_h, last.odds_d, last.odds_a)
    qs = osq.shin_probs((float(last.odds_h), float(last.odds_d), float(last.odds_a)))
    line = float(last.goal_line)
    return {
        "sid": br.sid, "jc_match_id": br.jc_match_id, "tier": br.tier,
        "league": fx.league, "season": fx.season, "kickoff_ms": fx.kickoff_ms,
        "outcome": osq.outcome_hhad(fx.home_goals, fx.away_goals, line),
        "q_h": q[0], "q_d": q[1], "q_a": q[2],
        "qs_h": qs[0], "qs_d": qs[1], "qs_a": qs[2],
        "last_line": line, "line_migrations": float(migrations),
        "dw_h": float(last.odds_h) - float(valid[0].odds_h),
        "dw_a": float(last.odds_a) - float(valid[0].odds_a),
    }


def _ttg_face(
    br: BridgeRow, fx: Fixture, raw: list[JcEvent], audit: dict[str, int]
) -> dict[str, Any] | None:
    """ttg：焦点档迁移+焦点档轨迹波动（2 特征）；逐档末笔归一基线（8 类）。"""
    valid = [
        e for e in raw
        if e.sp is not None and e.sp > 1.0 and e.outcome is not None
        and e.t <= fx.kickoff_ms
    ]
    audit["invalid_event_rows"] += len(raw) - len(valid)
    if not valid:
        audit["pit_empty"] += 1
        return None
    last_by_band: dict[int, float] = {}
    for e in valid:  # 升序=末笔胜出
        last_by_band[int(str(e.outcome))] = float(e.sp)
    if len(last_by_band) < 2:
        audit["baseline_invalid"] += 1
        return None
    inv = {b: 1.0 / o for b, o in last_by_band.items()}
    s = sum(inv.values())
    bands_sorted = sorted(last_by_band)
    shin8 = osq.shin_probs([last_by_band[b] for b in bands_sorted])
    shin_by_band = dict(zip(bands_sorted, shin8, strict=True))
    snaps: dict[int, dict[int, float]] = {}
    for e in valid:
        snaps.setdefault(e.t, {})[int(str(e.outcome))] = float(e.sp)
    snap_list = [snaps[t] for t in sorted(snaps)]
    focus = [min(b, key=lambda x: b[x]) for b in snap_list if b]
    migrations = sum(1 for a, b in zip(focus, focus[1:], strict=False) if a != b)
    final_focus = focus[-1]
    track = [b[final_focus] / sum(b.values()) for b in snap_list if final_focus in b]
    row: dict[str, Any] = {
        "sid": br.sid, "jc_match_id": br.jc_match_id, "tier": br.tier,
        "league": fx.league, "season": fx.season, "kickoff_ms": fx.kickoff_ms,
        "outcome": osq.ttg_band(fx.home_goals, fx.away_goals),
        "focus_migrations": float(migrations),
        "focus_tv": osq.total_variation(track),
        "n_bands": len(last_by_band),
    }
    for band in range(TTG_BANDS):
        row[f"q_{band}"] = inv[band] / s if band in inv else None
        row[f"qs_{band}"] = shin_by_band.get(band)
    if len(last_by_band) < TTG_BANDS:
        audit["partial_bands"] = audit.get("partial_bands", 0) + 1
    return row


def build_face_jc(
    duck: duckdb.DuckDBPyConnection,
    playtype: str,
    fixtures: dict[str, Fixture],
    bridge: list[BridgeRow],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """H-S2 JC playtype 面（§1.2 块；末笔基线；桥 tier 随行）。"""
    events_by_mid = load_jc_events(duck, playtype)
    audit: dict[str, int] = {"bridge_rows": len(bridge), "no_events": 0, "pit_empty": 0,
                             "baseline_invalid": 0, "invalid_event_rows": 0, "rows": 0}
    builder = {"had": _had_face, "hhad": _hhad_face, "ttg": _ttg_face}[playtype]
    rows: list[dict[str, Any]] = []
    t0 = time.time()
    for br in bridge:
        fx = fixtures[br.sid]
        raw = events_by_mid.get(br.jc_match_id)
        if not raw:
            audit["no_events"] += 1
            continue
        row = builder(br, fx, raw, audit)
        if row is not None:
            rows.append(row)
            audit["rows"] += 1
    sayln(f"[face s2_{playtype}] {audit}（{time.time() - t0:.0f}s）")
    return rows, audit


# --------------------------------------------------------------- H-S3 腿构造


def build_leg_faces(
    source_faces: dict[str, list[dict[str, Any]]],
    jc_faces: dict[str, list[dict[str, Any]]],
) -> dict[str, tuple[list[dict[str, Any]], dict[str, int]]]:
    """H-S3 三腿：源T 基线+源T 块（z1）→+JC 块（z2）；tier 随行（头注 §3）。"""
    legs: dict[str, tuple[list[dict[str, Any]], dict[str, int]]] = {}
    # had 腿（三向同结局）
    had_by_sid = {r["sid"]: r for r in jc_faces["s2_had"]}
    rows: list[dict[str, Any]] = []
    for s1 in source_faces["s1_1x2"]:
        s2 = had_by_sid.get(s1["sid"])
        if s2 is None:
            continue
        row: dict[str, Any] = {
            "sid": s1["sid"], "jc_match_id": s2["jc_match_id"], "tier": s2["tier"],
            "league": s1["league"], "season": s1["season"], "kickoff_ms": s1["kickoff_ms"],
            "outcome": s1["outcome"],
            "q_h": s1["q_h"], "q_d": s1["q_d"], "q_a": s1["q_a"],
            "qs_h": s1["qs_h"], "qs_d": s1["qs_d"], "qs_a": s1["qs_a"],
        }
        for f in BLOCK_1X2:
            row[f"z1_{f}"] = s1[f]
        for f in BLOCK_HAD:
            row[f"z2_{f}"] = s2[f]
        rows.append(row)
    legs["s3_had"] = (rows, {"rows": len(rows)})
    # hhad 腿（二值；JC 整数线 push=hhad 平局档行剔除留痕）
    ah_by_sid = {r["sid"]: r for r in source_faces["s1_ah"]}
    rows = []
    push_jc = 0
    for s2 in jc_faces["s2_hhad"]:
        s1 = ah_by_sid.get(s2["sid"])
        if s1 is None:
            continue
        if s2["outcome"] == 1:  # 调整后=0（整数线）⟺ push
            push_jc += 1
            continue
        row = {
            "sid": s1["sid"], "jc_match_id": s2["jc_match_id"], "tier": s2["tier"],
            "league": s1["league"], "season": s1["season"], "kickoff_ms": s1["kickoff_ms"],
            "outcome": 1 if s2["outcome"] == 0 else 0,
            "q_side": s1["q_side"],
        }
        for f in BLOCK_LINE:
            row[f"z1_{f}"] = s1[f]
        for f in BLOCK_HHAD:
            row[f"z2_{f}"] = s2[f]
        rows.append(row)
    legs["s3_hhad"] = (rows, {"rows": len(rows), "jc_line_push": push_jc})
    # ttg 腿（二值；源T OU 收盘线口径——outcome 复用 s1_ou 结算）
    ou_by_sid = {r["sid"]: r for r in source_faces["s1_ou"]}
    rows = []
    for s2 in jc_faces["s2_ttg"]:
        s1 = ou_by_sid.get(s2["sid"])
        if s1 is None:
            continue
        row = {
            "sid": s1["sid"], "jc_match_id": s2["jc_match_id"], "tier": s2["tier"],
            "league": s1["league"], "season": s1["season"], "kickoff_ms": s1["kickoff_ms"],
            "outcome": s1["outcome"],
            "q_side": s1["q_side"],
        }
        for f in BLOCK_LINE:
            row[f"z1_{f}"] = s1[f]
        for f in BLOCK_TTG:
            row[f"z2_{f}"] = s2[f]
        rows.append(row)
    legs["s3_ttg"] = (rows, {"rows": len(rows)})
    return legs


# --------------------------------------------------------------- faces/coverage 阶段


def stage_faces(duck: duckdb.DuckDBPyConnection) -> None:
    """建九面（6 判读面+3 腿面）并持久化（幂等重建；供给面非读数面）。"""
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    top8 = resolve_top8(duck)
    fixtures = load_fixtures(duck)
    bridge = load_bridge(RESEARCH_DB, fixtures)
    faces: dict[str, list[dict[str, Any]]] = {}
    audits: dict[str, dict[str, int]] = {}
    cells: list[tuple[str, Any, dict[str, int]]] = [
        ("s1_1x2", *build_face_1x2(duck, top8)),
        ("s1_ah", *build_face_ah_ou(duck, "ah")),
        ("s1_ou", *build_face_ah_ou(duck, "ou")),
    ]
    for playtype in ("had", "hhad", "ttg"):
        rows, audit = build_face_jc(duck, playtype, fixtures, bridge)
        cells.append((f"s2_{playtype}", rows, audit))
    for name, rows, audit in cells:
        faces[name] = rows
        audits[name] = audit
        write_parquet(rows, ARTIFACTS / f"{name}.parquet")
        sayln(f"[faces] {name}: {len(rows)} 行 → parquet（digest {sha_rows(rows)}）")
    for leg, (rows, audit) in build_leg_faces(faces, faces).items():
        faces[leg] = rows
        audits[leg] = audit
        write_parquet(rows, ARTIFACTS / f"{leg}.parquet")
        sayln(f"[faces] {leg}: {len(rows)} 行 → parquet（digest {sha_rows(rows)}）")
    FACES_AUDIT.write_text(
        json.dumps(
            {
                "built_at": now_iso(),
                "digests": {k: sha_rows(v) for k, v in faces.items()},
                "row_counts": {k: len(v) for k, v in faces.items()},
                "audits": audits,
                "top8_ids": top8,
            },
            ensure_ascii=False, indent=2, default=str,
        ),
        encoding="utf-8",
    )
    sayln(f"[faces] 审计落账 {FACES_AUDIT}")


def stage_coverage(duck: duckdb.DuckDBPyConnection) -> None:
    """覆盖账（判读前置件 §3.1）：逐格 n/era/桥 split/锚可得/σ 情景带。"""
    faces = {p.stem: read_parquet(p) for p in sorted(ARTIFACTS.glob("*.parquet"))}
    audit = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    account: dict[str, Any] = {"built_at": now_iso(), "cells": {}, "bridge": {}, "power": {}}
    era_split = lambda rows: {  # noqa: E731
        "pre": sum(1 for r in rows if str(r["season"]) < ERA_SEASON),
        "post": sum(1 for r in rows if str(r["season"]) >= ERA_SEASON),
    }
    for name, rows in faces.items():
        tiers = {"tier1": 0, "tier2": 0, "tier3": 0, "tier4": 0}
        for r in rows:
            t = r.get("tier")
            if t in tiers:
                tiers[t] += 1
        anchor_keys = [k for k in rows[0] if k.endswith("_a_10d")] if rows else []
        cell: dict[str, Any] = {
            "n": len(rows), "era": era_split(rows), "tiers": tiers,
            "seasons": sorted({str(r["season"]) for r in rows}),
            "anchors_10d_available": (
                sum(1 for r in rows if any(r.get(k) is not None for k in anchor_keys))
                if anchor_keys else None
            ),
        }
        account["cells"][name] = cell
    # 桥 tier×玩法分布（面侧）+断供注记（研究库 per_league miss）
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        miss = conn.execute(
            """
            SELECT league_jc, cause, COUNT(*) n FROM jc_srct_identity
            WHERE status = 'miss' GROUP BY league_jc, cause ORDER BY n DESC
            """
        ).fetchall()
        per_league_linked = conn.execute(
            "SELECT league_jc, COUNT(*) n FROM jc_srct_identity WHERE status='linked' GROUP BY 1"
        ).fetchall()
    finally:
        conn.close()
    account["bridge"] = {
        "miss_by_league_cause": [
            {str(r["league_jc"]): str(r["cause"]), "n": int(r["n"])} for r in miss
        ],
        "linked_by_league": {str(r["league_jc"]): int(r["n"]) for r in per_league_linked},
    }
    # 1x2 era 口径钉值（universe per season 有 1x2 事件的 scope 场）
    leagues = ",".join(f"'{n}'" for n in SCOPE_LEAGUES)
    per_season = duck.execute(
        f"""
        WITH scoped AS (
            SELECT sid, season FROM fixture_universe
            WHERE kickoff IS NOT NULL AND league IN ({leagues}) AND season <> '2026-27'
        )
        SELECT s.season, COUNT(DISTINCT e.sid)
        FROM odds_change_event e JOIN scoped s ON s.sid = e.sid
        WHERE e.market = '1x2'
        GROUP BY s.season ORDER BY s.season
        """  # noqa: S608 联赛清单=模块常量
    ).fetchall()
    account["universe_1x2_by_season"] = {str(r[0]): int(r[1]) for r in per_season}
    # σ_d 外推锚 + ttg σ 情景带（只入功效；§3.2）
    n_ttg = account["cells"].get("s2_ttg", {}).get("n", 0)
    account["power"] = {
        "sigma_d_anchor_e40": 0.037,
        "ttg_sigma_band_mde80_family": {
            str(sig): MDE80_FAMILY_K * sig / math.sqrt(n_ttg) if n_ttg else None
            for sig in TTG_SIGMA_BAND
        },
        "mde80_family_k": MDE80_FAMILY_K,
    }
    COVERAGE_JSON.write_text(
        json.dumps(account, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[coverage] 覆盖账落账 {COVERAGE_JSON}")
    for name, cell in account["cells"].items():
        sayln(f"  {name}: n={cell['n']} era={cell['era']} tiers={cell['tiers']}")


# --------------------------------------------------------------- 管线（E-40 仪器）


def _fit_predict(
    q_tr: np.ndarray, z_tr: np.ndarray, y_tr: np.ndarray,
    q_seg: np.ndarray, z_seg: np.ndarray, tau: float, binary: bool,
) -> np.ndarray:
    """段内拟合+预测（softmax 多类 / logistic 二值；未收敛=炸——fail-loud）。"""
    if binary:
        theta, ok = osq.fit_map_binary(q_tr[:, 0], z_tr, y_tr, tau)
        if not ok:
            raise RuntimeError(f"binary MAP 未收敛（n={len(y_tr)} tau={tau}）")
        return osq.probs_binary(q_seg[:, 0], z_seg, theta)
    theta, ok = osq.fit_map_softmax(q_tr, z_tr, y_tr, tau)
    if not ok:
        raise RuntimeError(f"softmax MAP 未收敛（n={len(y_tr)} tau={tau}）")
    return osq.probs_softmax(q_seg, z_seg, theta.reshape(z_tr.shape[1], -1))


def _seg_ll(
    p_seg: np.ndarray, y_seg: np.ndarray, binary: bool,
    q_seg: np.ndarray,
) -> np.ndarray:
    """段内逐行 log-loss（二值 p=向量；多类 p=矩阵）。"""
    eps = 1e-12
    if binary:
        picked = np.where(y_seg == 1, p_seg, 1.0 - p_seg)
        return -np.log(np.clip(picked, eps, None))
    return -np.log(np.clip(p_seg[np.arange(len(y_seg)), y_seg], eps, None))


def _q_matrix(rows: list[dict[str, Any]], q_cols: tuple[str, ...]) -> np.ndarray:
    """
    基线概率矩阵（多类：None 档=0 填充后行归一——ttg 缺档行归一到有效档；
    二值单列：q 本身即概率，禁归一〔除以自身≡1.0 的破坏性恒等〕——
    clip 到 [ε, 1−ε] 保 logit 有限）。
    """
    q = np.array(
        [[0.0 if r.get(c) is None else float(r[c]) for c in q_cols] for r in rows]
    )
    if q.shape[1] > 1:
        q = q / q.sum(axis=1, keepdims=True)
        return np.maximum(q, 1e-15)  # log 稳定（缺档列 0→ε；Σπ 门在面列上另检）
    return np.clip(q, 1e-9, 1.0 - 1e-9)


def run_steps(
    rows: list[dict[str, Any]],
    q_cols: tuple[str, ...],
    steps: list[tuple[str, ...]],
    binary: bool,
    force_tau: float | None = None,
) -> dict[str, Any]:
    """
    单元格管线：逐步（累积特征块）τ CV（开发窗）+28 日网格 expanding 预测。

    返回 {taus, tau_cv, ll: 每步逐行 LL（warm-up=nan）, warmup_n, k, y, q}。
    步 0=基线（p=q，零参数）。
    """
    rows2 = sorted(rows, key=lambda r: (int(r["kickoff_ms"]), str(r["sid"])))
    k = np.array([int(r["kickoff_ms"]) for r in rows2], dtype=np.int64)
    y = np.array([int(r["outcome"]) for r in rows2], dtype=np.int64)
    q = _q_matrix(rows2, q_cols)
    dev_mask = k < DEV_END_MS
    face_start = int(k[0])
    eps = 1e-12
    ll_base = (
        -np.log(np.clip(np.where(y == 1, q[:, 0], 1.0 - q[:, 0]), eps, None))
        if binary
        else -np.log(np.clip(q[np.arange(len(y)), y], eps, None))
    )
    lls: list[np.ndarray] = [ll_base]
    probs: list[np.ndarray] = [q]  # 步 0=基线（p=q）
    taus: dict[str, float] = {}
    tau_cv: dict[str, dict[str, float]] = {}
    cuts_all = osq.monthly_cut_points(face_start, int(k[-1]))
    warmup_n = int(np.sum(k < cuts_all[0] + STEP_MS))
    for feats in steps:
        dev_rows = [rows2[i] for i in np.nonzero(dev_mask)[0]]
        std = osq.Standardizer.fit(dev_rows, feats)
        z = osq.design_matrix(rows2, std, feats)
        # τ CV：开发窗内 28 日折（train=kickoff<cut；eval=[cut, cut+28d)）
        cv_cuts = [
            c for c in osq.monthly_cut_points(face_start, DEV_END_MS - STEP_MS)
            if c > face_start
        ]
        if force_tau is not None:
            best = float(force_tau)  # 臂口径：τ 沿用主口径冻结值（§1 去水协议臂）
            means = {}
        else:
            means = {}
            for tau in osq.TAU_GRID:
                losses: list[float] = []
                for c in cv_cuts:
                    hi = bisect_left(k, c)
                    hi2 = bisect_left(k, c + STEP_MS)
                    if hi == 0 or hi >= hi2:
                        continue
                    p = _fit_predict(q[:hi], z[:hi], y[:hi], q[hi:hi2], z[hi:hi2], tau, binary)
                    losses.extend(_seg_ll(p, y[hi:hi2], binary, q[hi:hi2]).tolist())
                if not losses:
                    raise RuntimeError("τ CV 无 eval 损失——装配面异常")
                means[tau] = float(np.mean(losses))
            best = min(means, key=lambda t: (means[t], t))  # 并列取更小 τ
        tau_key = "+".join(feats)[:40] or "base"
        taus[tau_key] = best
        tau_cv[tau_key] = means
        # rolling：全窗 28 日网格（首段 warm-up=nan；概率同步留档供 RPS 共报）
        ll = np.full(len(rows2), np.nan)
        p_rows = np.full_like(q, np.nan)
        for c in cuts_all:
            hi = bisect_left(k, c)
            hi2 = bisect_left(k, min(c + STEP_MS, int(k[-1]) + 1))
            if hi == 0 or hi >= hi2:
                continue
            p = _fit_predict(q[:hi], z[:hi], y[:hi], q[hi:hi2], z[hi:hi2], best, binary)
            ll[hi:hi2] = _seg_ll(p, y[hi:hi2], binary, q[hi:hi2])
            p_rows[hi:hi2] = p[:, None] if binary else p
        assert not np.isnan(ll[k >= cuts_all[0] + STEP_MS]).any(), "rolling 网格覆盖异常"
        lls.append(ll)
        probs.append(p_rows)
    return {
        "rows": rows2, "k": k, "y": y, "q": q, "lls": lls, "probs": probs,
        "taus": taus, "tau_cv": tau_cv, "warmup_n": warmup_n, "binary": binary,
    }


def reading_dict(
    prev: np.ndarray, new: np.ndarray, k: np.ndarray, seasons: list[str],
    p_prev: np.ndarray | None, p_new: np.ndarray | None, y: np.ndarray,
) -> dict[str, Any]:
    """主读数装配（全窗主判+era 臂+开发窗外描述+RPS 共报）。"""
    mask = ~np.isnan(prev) & ~np.isnan(new)
    r = osq.paired_reading(prev[mask], new[mask])
    d = prev[mask] - new[mask]
    eras = np.array([s >= ERA_SEASON for s in seasons])[mask]
    out: dict[str, Any] = {
        "n": int(mask.sum()),
        "primary": {
            "n": r.n, "mean": r.mean, "se": r.se, "t": r.t_stat, "p_t": r.p_t,
            "dm": r.dm, "p_dm": r.p_dm, "mde80": r.mde80, "note": r.note,
        },
        "era_arm": {},
        "post_dev_descriptive": None,
    }
    for label, m in (("pre", ~eras), ("post", eras)):
        if int(m.sum()) >= 2:
            rr = osq.paired_reading(prev[mask][m], new[mask][m])
            out["era_arm"][label] = {
                "n": rr.n, "mean": rr.mean, "se": rr.se, "p_t": rr.p_t,
            }
    post = mask & (k >= DEV_END_MS)
    if int(post.sum()) >= 2:
        rr = osq.paired_reading(prev[post], new[post])
        out["post_dev_descriptive"] = {
            "n": rr.n, "mean": rr.mean, "se": rr.se, "p_t": rr.p_t,
        }
    if p_prev is not None and p_new is not None:
        idx = np.nonzero(mask)[0]
        pp, pn, yy = p_prev[idx], p_new[idx], y[idx]
        good = ~np.isnan(pp).any(axis=1) & ~np.isnan(pn).any(axis=1)
        if binary_probs(pp):
            pp2 = np.stack([1.0 - pp[:, 0], pp[:, 0]], axis=1)
            pn2 = np.stack([1.0 - pn[:, 0], pn[:, 0]], axis=1)
            pp, pn = pp2, pn2
        rps_d = osq.rps_vec_multiclass(pp[good], yy[good]) - osq.rps_vec_multiclass(
            pn[good], yy[good]
        )
        rr = osq.paired_reading(rps_d, np.zeros_like(rps_d))
        out["rps"] = {"n": rr.n, "mean": rr.mean, "se": rr.se, "mde80": rr.mde80}
    out["sigma_d_observed"] = float(np.std(d, ddof=1)) if r.n and r.n > 1 else None
    return out


def binary_probs(p: np.ndarray) -> bool:
    """概率矩阵列数=1 ⇔ 二值（RPS 共报折成两列）。"""
    return p.shape[1] == 1


# --------------------------------------------------------------- fail-loud 门


def gate_bridge() -> None:
    """门①：桥金值逐位复现（研究库只读重算）。"""
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity").fetchone()[0])
        linked = int(
            conn.execute("SELECT COUNT(*) FROM jc_srct_identity WHERE status='linked'").fetchone()[0]
        )
        ambiguous = int(
            conn.execute("SELECT COUNT(*) FROM jc_srct_identity WHERE status='ambiguous'").fetchone()[0]
        )
        mismatch = int(
            conn.execute("SELECT COUNT(*) FROM jc_srct_identity WHERE score_check='mismatch'").fetchone()[0]
        )
        tiers = dict(
            conn.execute(
                "SELECT tier, COUNT(*) FROM jc_srct_identity WHERE status='linked' GROUP BY tier"
            ).fetchall()
        )
        causes = dict(
            conn.execute(
                "SELECT cause, COUNT(*) FROM jc_srct_identity WHERE status='miss' AND cause IS NOT NULL GROUP BY cause"
            ).fetchall()
        )
        rows_bc = int(conn.execute("SELECT COUNT(*) FROM book_close_alignment").fetchone()[0])
        invalid_bc = int(
            conn.execute(
                "SELECT COUNT(*) FROM book_close_alignment WHERE odds_home <= 1.0 OR odds_draw <= 1.0 OR odds_away <= 1.0"
            ).fetchone()[0]
        )
    finally:
        conn.close()
    obs = {
        "total": total, "linked": linked, "ambiguous": ambiguous,
        "miss": total - linked - ambiguous, "mismatch": mismatch,
        "aligned_rate": round(linked / total, 4) if total else 0.0,
        "tier1_share": round(tiers.get("tier1", 0) / linked, 4) if linked else 0.0,
        **{t: tiers.get(t, 0) for t in ("tier1", "tier2", "tier3", "tier4")},
        **{c: causes.get(c, 0) for c in ("league_absent", "league_day_empty", "name_unresolved")},
    }
    for key, gold in BRIDGE_GOLDEN.items():
        if obs.get(key) != gold:
            raise RuntimeError(f"门①桥金值不复现：{key} obs={obs.get(key)} gold={gold}")
    sayln(f"[gate①] 桥金值 15 项逐位复现 ✓（{obs['linked']}/{obs['total']}={obs['aligned_rate']}）")
    if rows_bc != int(BOOKCLOSE_GOLDEN["rows"]) or invalid_bc != int(
        BOOKCLOSE_GOLDEN["invalid_odds_rows"]
    ):
        raise RuntimeError(
            f"门②票 05 面金值不复现：rows={rows_bc} invalid={invalid_bc}"
        )
    if BOOKCLOSE_LOG.exists():
        text = BOOKCLOSE_LOG.read_text(encoding="utf-8")
        if '"coverage": 0.9874' not in text:
            raise RuntimeError("门② min_cell 0.9874 未在重建日志自证（重跑 book-close-align）")
        sayln("[gate②] 票 05 面 8,470,926 行/invalid 64/min_cell 0.9874 ✓")
    else:
        raise RuntimeError(f"缺重建日志 {BOOKCLOSE_LOG}（复现门自证件）")


def gate_identities() -> None:
    """门③：#31 恒等式（Σπ≡1；AH/OU TV 线阶自洽≤0.5% 违例）。"""
    audit = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    for market in ("ah", "ou"):
        v = int(audit["audits"][f"s1_{market}"]["tv_identity_violations"])
        n = int(audit["row_counts"][f"s1_{market}"])
        if n and v / n > 0.005:
            raise RuntimeError(f"门③ TV 0.125 网格自洽违例率 {v}/{n} >0.5%")
        sayln(f"[gate③] s1_{market} TV/0.125 网格违例 {v}/{n}（≤0.5% ✓）")
    violations = 0
    checked = 0
    for name, q_cols in (
        ("s1_1x2", ("q_h", "q_d", "q_a")), ("s2_had", ("q_h", "q_d", "q_a")),
        ("s2_hhad", ("q_h", "q_d", "q_a")),
        ("s2_ttg", tuple(f"q_{i}" for i in range(TTG_BANDS))),
    ):
        rows = read_parquet(ARTIFACTS / f"{name}.parquet")
        for r in rows:
            vals = [r[c] for c in q_cols if r.get(c) is not None]
            checked += 1
            if not vals or abs(math.fsum(vals) - 1.0) > 1e-9:
                violations += 1
    if violations:
        raise RuntimeError(f"门③ Σπ≡1 违例 {violations}/{checked}")
    sayln(f"[gate③] Σπ≡1 零违例（{checked} 行 ×4 面 ✓）")


# --------------------------------------------------------------- replay 阶段


def _tier_filter(rows: list[dict[str, Any]], include_tier3: bool) -> list[dict[str, Any]]:
    if include_tier3:
        return rows
    return [r for r in rows if r.get("tier") in (None, "tier1", "tier2", "tier4")]


def _cell_specs() -> dict[str, dict[str, Any]]:
    """七格+三腿的（q 列/块/二值位）规格（§1-§4 映射）。"""
    return {
        "s1_1x2": {"q": ("q_h", "q_d", "q_a"), "steps": [BLOCK_1X2], "binary": False},
        "s1_ah": {"q": ("q_side",), "steps": [BLOCK_LINE], "binary": True},
        "s1_ou": {"q": ("q_side",), "steps": [BLOCK_LINE], "binary": True},
        "s2_had": {"q": ("q_h", "q_d", "q_a"), "steps": [BLOCK_HAD], "binary": False},
        "s2_hhad": {"q": ("q_h", "q_d", "q_a"), "steps": [BLOCK_HHAD], "binary": False},
        "s2_ttg": {
            "q": tuple(f"q_{i}" for i in range(TTG_BANDS)),
            "steps": [BLOCK_TTG], "binary": False,
        },
        "s3_had": {
            "q": ("q_h", "q_d", "q_a"),
            "steps": [
                tuple(f"z1_{f}" for f in BLOCK_1X2),
                tuple(f"z1_{f}" for f in BLOCK_1X2) + tuple(f"z2_{f}" for f in BLOCK_HAD),
            ],
            "binary": False,
        },
        "s3_hhad": {
            "q": ("q_side",),
            "steps": [tuple(f"z1_{f}" for f in BLOCK_LINE), tuple(f"z1_{f}" for f in BLOCK_LINE) + tuple(f"z2_{f}" for f in BLOCK_HHAD)],
            "binary": True,
        },
        "s3_ttg": {
            "q": ("q_side",),
            "steps": [tuple(f"z1_{f}" for f in BLOCK_LINE), tuple(f"z1_{f}" for f in BLOCK_LINE) + tuple(f"z2_{f}" for f in BLOCK_TTG)],
            "binary": True,
        },
    }


def _run_reading(name: str, rows: list[dict[str, Any]], include_tier3: bool) -> dict[str, Any]:
    """单格管线+读数（RPS 共报——ttg 8 类臂除外=DM 共报，§2）。"""
    spec = _cell_specs()[name]
    rows = _tier_filter(rows, include_tier3)
    run = run_steps(rows, spec["q"], [tuple(s) for s in spec["steps"]], spec["binary"])
    prev, new = run["lls"][-2], run["lls"][-1]
    seasons = [str(r["season"]) for r in run["rows"]]
    p_prev = p_new = None
    if name != "s2_ttg":  # ttg 8 类臂=多类 log-loss+DM 共报（RPS 不报）
        p_prev, p_new = run["probs"][0], run["probs"][-1]
    rd = reading_dict(prev, new, run["k"], seasons, p_prev, p_new, run["y"])
    rd["tau"] = dict(run["taus"])
    rd["tau_cv"] = run["tau_cv"]
    rd["warmup_n"] = run["warmup_n"]
    rd["n_face"] = len(rows)
    _persist_cell_readout(name, run, include_tier3)
    return rd


def _persist_cell_readout(name: str, run: dict[str, Any], include_tier3: bool) -> None:
    """#35：逐场 d/LL 落盘（读数可复算）。"""
    rows = run["rows"]
    prev, new = run["lls"][-2], run["lls"][-1]
    out = [
        {
            "sid": r["sid"], "tier": r.get("tier"), "season": r["season"],
            "kickoff_ms": int(r["kickoff_ms"]),
            "ll_prev": None if np.isnan(a) else float(a),
            "ll_new": None if np.isnan(b) else float(b),
            "d": None if (np.isnan(a) or np.isnan(b)) else float(a - b),
        }
        for r, a, b in zip(rows, prev, new, strict=True)
    ]
    suffix = "_tier1234" if include_tier3 else ""
    write_parquet(out, ARTIFACTS / f"readout_{name}{suffix}.parquet")


def stage_replay() -> None:
    """读数（一读不回头：输出已存在即拒跑）。"""
    if READINGS_JSON.exists():
        raise SystemExit(f"一读不回头：{READINGS_JSON} 已存在，拒跑")
    gate_bridge()
    gate_identities()
    faces = {p.stem: read_parquet(p) for p in sorted(ARTIFACTS.glob("s*.parquet"))
             if not p.stem.startswith("readout")}
    results: dict[str, Any] = {"built_at": now_iso(), "cells": {}, "arms": {}}
    for name in ("s1_1x2", "s1_ah", "s1_ou", "s2_had", "s2_hhad", "s2_ttg"):
        sayln(f"== 格 {name}（主判 tier1/2/4）==")
        results["cells"][name] = _run_reading(name, faces[name], include_tier3=False)
        sayln(
            f"  n={results['cells'][name]['n']} "
            f"Δ={results['cells'][name]['primary']['mean']} "
            f"p_t={results['cells'][name]['primary']['p_t']}"
        )
    # H-S3 三腿+池化（concat d 单检）
    leg_d: list[np.ndarray] = []
    leg_meta: dict[str, Any] = {}
    for leg in ("s3_had", "s3_hhad", "s3_ttg"):
        sayln(f"== 腿 {leg} ==")
        rd = _run_reading(leg, faces[leg], include_tier3=False)
        leg_meta[leg] = rd
        ro = read_parquet(ARTIFACTS / f"readout_{leg}.parquet")
        leg_d.append(np.array([r["d"] for r in ro if r["d"] is not None]))
        sayln(f"  n={rd['n']} Δ={rd['primary']['mean']} p_t={rd['primary']['p_t']}")
    pooled_prev = np.concatenate([np.zeros_like(d) for d in leg_d])
    r = osq.paired_reading(np.concatenate(leg_d), pooled_prev)
    results["cells"]["s3_pooled"] = {
        "n": int(r.n), "primary": {
            "n": r.n, "mean": r.mean, "se": r.se, "t": r.t_stat, "p_t": r.p_t,
            "dm": r.dm, "p_dm": r.p_dm, "mde80": r.mde80, "note": r.note,
        },
        "sigma_d_observed": float(np.std(np.concatenate(leg_d), ddof=1)),
        "legs": leg_meta,
        "note": "池化=三腿 d concat 单检（§2 H-S3 池化；RPS 不报——结局空间异构）",
    }
    sayln(f"== s3_pooled n={r.n} Δ={r.mean} p_t={r.p_t} ==")
    # 敏感性臂：tier1/2/3/4 全量（分歧以 tier1/2/4 为准）
    for name in ("s2_had", "s2_hhad", "s2_ttg", "s3_had", "s3_hhad", "s3_ttg"):
        sayln(f"== tier3 臂 {name}（tier1/2/3/4 全量）==")
        results["arms"][f"{name}_tier1234"] = _run_reading(name, faces[name], include_tier3=True)
    # 池化 tier1234 臂（三腿 concat，同款单检）
    pooled_d3: list[np.ndarray] = []
    for leg in ("s3_had", "s3_hhad", "s3_ttg"):
        ro = read_parquet(ARTIFACTS / f"readout_{leg}_tier1234.parquet")
        pooled_d3.append(np.array([r["d"] for r in ro if r["d"] is not None]))
    r3 = osq.paired_reading(np.concatenate(pooled_d3), np.zeros(sum(d.size for d in pooled_d3)))
    results["arms"]["s3_pooled_tier1234"] = {
        "n": int(r3.n), "p_t": r3.p_t, "mean": r3.mean, "se": r3.se,
    }
    # BH 双报（m_full=7 与过滤后 m；操作面=过滤口径）
    pvals = {c: results["cells"][c]["primary"]["p_t"] for c in FAMILY_CELLS}
    ns = {c: results["cells"][c]["n"] for c in FAMILY_CELLS}
    filtered = {c: p for c, p in pvals.items() if ns[c] >= MIN_CELL_N}
    adj_full = osq.bh_adjust(pvals, m=len(FAMILY_CELLS))
    adj_filtered = osq.bh_adjust(filtered)
    results["bh"] = {
        "alpha_one_sided": ALPHA,
        "m_full": len(FAMILY_CELLS),
        "pvals": pvals, "adj_m_full": adj_full,
        "filtered_family": {
            "m": len(filtered), "pvals": filtered, "adj": adj_filtered,
            "dropped_n_lt_200": [c for c in pvals if ns[c] < MIN_CELL_N],
        },
        "survivors_filtered": sorted(
            c for c, v in adj_filtered.items() if v < ALPHA
        ),
    }
    # 功效（只入功效不入判据）：观测 σ_d + 家族 MDE + ttg 情景带
    results["power"] = {
        c: {
            "sigma_d": results["cells"][c].get("sigma_d_observed"),
            "mde80_family": (
                MDE80_FAMILY_K * results["cells"][c]["primary"]["se"]
                if results["cells"][c]["primary"]["se"] else None
            ),
        }
        for c in FAMILY_CELLS
    }
    results["power"]["ttg_sigma_band_mde80_family"] = {
        str(sig): MDE80_FAMILY_K * sig / math.sqrt(ns["s2_ttg"]) for sig in TTG_SIGMA_BAND
    }
    READINGS_JSON.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[replay] 读数落账 {READINGS_JSON}")
    sayln(f"[replay] BH（过滤口径 m={len(filtered)}）存活：{results['bh']['survivors_filtered'] or '无'}")


# --------------------------------------------------------------- Shin 臂（§1 去水协议）


def stage_shin_arm() -> None:
    """
    Shin 敏感性臂（只报不判）：q 换 Shin 去水重出主读数。

    特征不变、τ 沿用主口径冻结值（readings JSON 已落账）；二值水位格
    （AH/OU/hhad 腿/ttg 腿）无臂——协议臂挂「赔率向量去水」面。主读数
    JSON 不回写（一读不回头）。
    """
    readings = json.loads(READINGS_JSON.read_text(encoding="utf-8"))
    faces = {
        p.stem: read_parquet(p)
        for p in sorted(ARTIFACTS.glob("s*.parquet"))
        if not p.stem.startswith("readout")
    }
    specs = {
        "s1_1x2": ("qs_h", "qs_d", "qs_a"),
        "s2_had": ("qs_h", "qs_d", "qs_a"),
        "s2_hhad": ("qs_h", "qs_d", "qs_a"),
        "s2_ttg": tuple(f"qs_{i}" for i in range(TTG_BANDS)),
        "s3_had": ("qs_h", "qs_d", "qs_a"),
    }
    out: dict[str, Any] = {
        "built_at": now_iso(),
        "note": "只报不判（§1 去水协议臂；E-40 §5.3 同构）；τ 沿用主口径冻结值；特征不变；主读数不回写",
        "cells": {},
    }
    for name, q_cols in specs.items():
        spec = _cell_specs()[name]
        rows = _tier_filter(faces[name], include_tier3=False)
        tau_ref = (
            readings["cells"][name]["tau"]
            if name != "s3_had"
            else readings["cells"]["s3_pooled"]["legs"]["s3_had"]["tau"]
        )
        taus = sorted({float(v) for v in tau_ref.values()})
        if len(taus) != 1:
            raise RuntimeError(f"{name} 主口径 τ 非唯一：{taus}")
        run = run_steps(
            rows, q_cols, [tuple(x) for x in spec["steps"]], spec["binary"],
            force_tau=taus[0],
        )
        prev, new = run["lls"][-2], run["lls"][-1]
        mask = ~np.isnan(prev) & ~np.isnan(new)
        r = osq.paired_reading(prev[mask], new[mask])
        out["cells"][name] = {
            "n": int(mask.sum()), "mean": r.mean, "se": r.se, "t": r.t_stat,
            "p_t": r.p_t, "dm": r.dm, "p_dm": r.p_dm, "tau": taus[0],
        }
        sayln(
            f"== Shin 臂 {name}: n={mask.sum()} Δ={r.mean:+.6f} p_t={r.p_t:.4g} =="
        )
    SHIN_ARM_JSON.write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[shin-arm] 落账 {SHIN_ARM_JSON}（只报不判）")


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage", choices=("faces", "coverage", "replay", "shin-arm"), required=True
    )
    args = parser.parse_args()
    sayln(f"=== 票 23 E-56 回放 · stage={args.stage} · {now_iso()} ===")
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        if args.stage == "faces":
            stage_faces(duck)
        elif args.stage == "coverage":
            stage_coverage(duck)
        elif args.stage == "shin-arm":
            stage_shin_arm()
        else:
            stage_replay()
    finally:
        duck.close()


if __name__ == "__main__":
    main()
