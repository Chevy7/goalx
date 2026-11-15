#!/usr/bin/env python3
"""票 18 · E-53 市场语言族历史回放——共享库（冻结 prereg 逐字执行的读侧）。

规格=冻结预注册 ``research/09-market-language-prereg-draft.md``（§8 2026-11-15
冻结裁决；唯一规格来源）。本库零新增规格自由度；预注册未显式钉死处以
「实现层约定」逐一备案（run_route_a.py 头注先例）——共八条+Shin 条款
处置一条（correctness 批修 I4/I6 增补），随报告落账：

1. **AH/OU 损失面定标（prereg §2 H-M1「隐含 1X2 或结算二值 log-loss，冻结
   前定标」在 §8 冻结裁决中未被逐项钉死）**：取**结算二值**——「隐含 1X2」
   需 (线,水位)→1X2 的映射，冻结协议从未给出该映射，取它=自造协议内容；
   结算二值由冻结原语（线、水位、简单归一去水）零新增映射可导出。结算二值
   的良定义面=**窗末锚中位线为半线**（x.5：结算恒二值无 push/半赢半输）；
   整数线（可能 push）与四分之一线（半赢半输——去水 π 估计的是桩加权胜率
   非 profit>0 概率，二值化偏差 pp 级 ≫ MDE 0.0007）机械剔除留痕。AH 符号
   约定=srct 正线主让（覆盖=净胜差−线>0；平衡水半线收盘覆盖率 0.4946
   实证，§5-19 B 批 0.4906 同向互证，step4 金值测试钉死）。
2. **中位数偶数面板取下中位**（保持 0.25 阶梯——冻结恒等式「净跨阶数≡首末
   中位线差/0.25」要求中位值在阶梯上；偶数面板的算术中位可落 x.125 格）。
3. **1x2 共识书数地板=3**（§8-6 top-8 中位共识；在场 top-8 书<3 时「中位
   共识」不构成共识，该锚缺席如实入覆盖账）。
4. **护栏 K=3 的落点**（§1 候选 A「线阶跨跃时 ≥K 本书同向」）：窗级事件
   （净方向≠0）须 ≥3 本书自家线净变同号（窗首/窗末锚之差）；未达标=伪台
   阶，事件折「平」（z=0、不入 n_move），计数留痕。H-M3 强度的逐跨跃级
   支持数同式计算（上一轨道变点以来 ≥3 书同号）。
5. **窗末锚概率（AH/OU）**=窗末锚各书（自家线、水位有效书）去水 π 的中位
   （书间线分散度诊断随账）；1x2=在场 top-8 书逐向中位赔率→简单归一。
6. **E-40 型拟合的 dev/replay 切分**：τ 网格 {0.05,0.10,0.20} 与 28 日
   expanding 月滚 CV 逐字沿用；dev=2015-16…2018-19 四季（1x2 面自 2016-17
   实况），标准差冻结于 dev；replay=2019-20 起至面末，28 日网格 refit
   （训练=kickoff 严格早于网格点，E-41 经验②按 settle 时刻划）。读数只在
   replay 行（dev 行只供热/选 τ，零读数外泄）。
7. **H-M1 1x2 臂特征**=(Δπ_h, Δπ_d) 标准化二元组（Δπ_a≡−Δπ_h−Δπ_d，
   ΣΔπ≡0 恒等式内检）——E-40 逐字形式（F 特征×(β_h,β_d) 约束参数化）；
   AH/OU 臂二值转置 logit(π)+θ·z（同 MAP 强收缩族）。
8. **收盘锚**=开球前末笔（``published_at ≤ kickoff`` 含等于——close_alignment
   资格线同语义；晚窗窗末锚即此锚）。
9. **Shin 双读条款处置（prereg §1 去水协议）**：主锚=简单归一（§5-18 人裁
   钉死）照用；「门余量<带位移参照值（Shin 1.41/power 2.12/OO-EPC 2.50pp）
   时强制 Shin 双读」的触发比较对象=锚差/位移类判据的 pp 门（E-48 H5 语境）
   ——本族判据为同法两端点差分构造（B 臂 Δπ、1x2 z：同一去水法在窗首/窗末
   同式入场，水位边际一阶相消）与配对 log-loss 差（nats，非 pp 位移门），
   无「门余量 pp」比较对象 ⇒ 条款不适用、不触发强制双读。触发面如实注记：
   AH/OU 收盘每书水位 overround 中位 2.66pp（p25–p75 2.11–3.80）——按锚差
   口径硬套则约四分之一面行落入 <2.12pp 参照带；该语境与判据不交。

只读纪律：语料 duckdb 桥 read_only、temp 目录指向 worktree .scratch（家
目录树零写入）；主库快照 cp 后 ro（本票只读物化件不存在依赖——票 05 面只有
1x2，本族直读事件流）。轨迹持久化（#35）：窗界锚+逐跨跃事件表逐场落盘。
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy import stats
from scipy.optimize import minimize, minimize_scalar

# ---------------------------------------------------------------- 冻结常量

CORPUS_DUCKDB = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
#: 分析日截线（UTC 2026-11-15T00:00Z=北京 08:00）——未赛场次自筛
#: （close_alignment 消费红线：kickoff_utc 早于分析日）
ANALYSIS_DATE = datetime(2026, 11, 15, 0, 0, tzinfo=UTC)

#: 窗界（相对 kickoff 的偏移，毫秒；prereg §1 候选 A 写死：
#: 早 (T−10d, T−72h] / 中 (T−72h, T−24h] / 晚 (T−24h, 收盘]）
DAY_MS = 86_400_000
BOUNDARY_OFFSETS_MS: tuple[tuple[str, int], ...] = (
    ("t10d", -10 * DAY_MS),
    ("t72h", -3 * DAY_MS),
    ("t24h", -1 * DAY_MS),
    ("close", 0),
)
WINDOWS: tuple[tuple[str, str, str], ...] = (
    ("early", "t10d", "t72h"),
    ("mid", "t72h", "t24h"),
    ("late", "t24h", "close"),
)
WINDOW_ZH = {"early": "早", "mid": "中", "late": "晚"}

#: 护栏 K=3（§8-1 冻结）
GUARDRAIL_K = 3
#: 线阶 0.25（§8-1 冻结）
LINE_STEP = 0.25
#: 供给门槛（§8-5 冻结）：F1 格 n≥200 / F2 n_move≥500 / F3 三分位×带格 n≥1,000
N_FLOOR_F1 = 200
N_FLOOR_F2 = 500
N_FLOOR_F3 = 1_000
#: BH q=0.05 族内单侧（§8-4/§8-5 冻结）；m_full=9
ALPHA = 0.05
M_FULL = 9
#: 1x2 共识书数地板（头注 §3）
MIN_CONSENSUS_BOOKS = 3
#: E-40 仪器常量（run_route_a.py 逐字）
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)
REFIT_STEP_DAYS = 28
MDE80_K = 2.802
#: §3.2 功效闭式单侧公式（z_{1−α_cell}=Bonferroni m=9 + z_{0.8}）
Z_BONF_M9 = stats.norm.ppf(1.0 - ALPHA / M_FULL)
Z80 = stats.norm.ppf(0.80)
#: dev/replay 赛季切分（头注 §6）
DEV_SEASONS = ("2015-16", "2016-17", "2017-18", "2018-19")
#: E-05 同族参照（§3.2 冻结引用）
E05_REF = 0.0087
#: 1x2 top-8 书名（close_alignment.TOP8_BOOK_NAMES 同集，§8-6 冻结）
TOP8_BOOK_NAMES: tuple[str, ...] = (
    "Bet 365",
    "Pinnacle",
    "William Hill",
    "Ladbrokes",
    "Crown",
    "Interwetten",
    "1xBet",
    "Betfair",
)
#: H-M3 价格带（实现约定：二值隐含概率三带；带界头注 §7 随报告落账）。
#: 初选边 0.35/0.65 在覆盖账实测产空外带（AH/OU 水位被做市钉在平衡附近，
#: 98% 面行 π∈[0.46,0.54]）——在读数产出前（零 H-M3 读数外泄）改为固定边
#: ±1.5pp（0.485/0.515），与 §3.4 闭式自设「带内 p≈0.5」语义一致；
#: 改版依据+初选实测留痕随报告落账。
CAL_BANDS: tuple[tuple[float, float], ...] = (
    (0.0, 0.485),
    (0.485, 0.515),
    (0.515, 1.0),
)
#: H-M3 era 敏感性分层（E-02 纪律；§5 冻结面「era/季代分层=敏感性臂非判决面」）
ERA_SPLIT_SEASON = "2020-21"
#: RW 敏感性（§8-5：随报不换主判）——联合符号翻转 maxT stepdown
RW_REPLICATES = 2_000
RW_SEED = 20261115


# ---------------------------------------------------------------- 小工具


def median_lower(vals: list[float]) -> float | None:
    """阶梯保持中位（偶数面板取下中位；头注 §2）。空面板=None。"""
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    return s[(n - 1) // 2]


def median_plain(vals: list[float]) -> float | None:
    """普通中位（连续量：水位 π 等）。"""
    return statistics.median(vals) if vals else None


def devig_binary(hw: float, aw: float) -> float | None:
    """AH/OU 两向去水（简单归一，§5-18 人裁主锚）：π_home = 1/(1+hw) 归一。

    水位=每 1 单位桩的净赢（L-29 ②：赢 +hw/输 −1 非对称式 → 十进赔率 1+hw）。
    无效水位（≤0 / 非有限）→ None（哨兵行不冒充，读侧过滤红线）。
    """
    if not (math.isfinite(hw) and math.isfinite(aw)) or hw <= 0.0 or aw <= 0.0:
        return None
    rh, ra = 1.0 / (1.0 + hw), 1.0 / (1.0 + aw)
    return rh / (rh + ra)


def devig_simple3(h: float, d: float, a: float) -> tuple[float, float, float] | None:
    """1x2 三向简单归一（goalx_backend.modelling.edge_features.devig_simple 同式；
    本地复制保持研究脚本零生产路径依赖）。哨兵价（≤1.0）→ None。"""
    if not all(math.isfinite(x) and x > 1.0 for x in (h, d, a)):
        return None
    rh, rd, ra = 1.0 / h, 1.0 / d, 1.0 / a
    total = rh + rd + ra
    return (rh / total, rd / total, ra / total)


def is_half_line(line: float) -> bool:
    """半线判定（x.5：4L≡2 mod 4；头注 §1 结算二值良定义面）。"""
    return abs(line * 4.0 - round(line * 4.0)) < 1e-9 and round(line * 4.0) % 4 == 2


def on_ladder(line: float) -> bool:
    """0.25 阶梯判定（恒等式内检前置）。"""
    return abs(line * 4.0 - round(line * 4.0)) < 1e-9


def ah_home_covered(home_goals: int, away_goals: int, line: float) -> int | None:
    """AH 结算二值：覆盖=净胜差−线>0（srct 正线主让，头注 §1）。半线必二值。"""
    m = home_goals - away_goals - line
    if abs(m) < 1e-9:
        return None  # push（整数线）——结算未定义，机械剔除留痕
    return 1 if m > 0 else 0


def ou_over_hit(home_goals: int, away_goals: int, line: float) -> int | None:
    """OU 结算二值：大球=总进球−线>0。半线必二值。"""
    m = home_goals + away_goals - line
    if abs(m) < 1e-9:
        return None
    return 1 if m > 0 else 0


def outcome_1x2(home_goals: int, away_goals: int) -> int:
    """1X2 结果（0=主胜 1=平 2=客胜）。"""
    if home_goals > away_goals:
        return 0
    if home_goals == away_goals:
        return 1
    return 2


# ---------------------------------------------------------------- 数据面：查询


def connect_corpus(tmp_dir: Path) -> duckdb.DuckDBPyConnection:
    """语料桥只读连接（temp 目录指向 worktree——家目录树零写入）。"""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(CORPUS_DUCKDB, read_only=True)
    con.execute(f"SET temp_directory='{tmp_dir}'")
    con.execute("SET memory_limit='24GB'")
    con.execute("SET threads=8")
    return con


def resolve_top8(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """top-8 书名 → bookmaker_id（close_alignment._resolve_books 同式，fail-loud）。"""
    rows = con.execute(
        "SELECT name_en, bookmaker_id FROM bookmaker WHERE space = '1x2'"
    ).fetchall()
    by_name: dict[str, list[str]] = {}
    for name, book_id in rows:
        if name is not None:
            by_name.setdefault(str(name), []).append(str(book_id))
    resolved: dict[str, str] = {}
    for name in TOP8_BOOK_NAMES:
        hits = by_name.get(name, [])
        if len(hits) != 1:
            msg = f"top-8 书解析失败：{name} → {hits}（歧义/未命中=fail-loud）"
            raise RuntimeError(msg)
        resolved[name] = hits[0]
    return resolved


def _kickoff_cte(analysis_ms: int) -> str:
    """已赛 universe CTE：kickoff 非空+比分齐+早于分析日；北京 naive 落 UTC。"""
    return f"""
        k AS (
            SELECT sid, league, season, home_goals, away_goals,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL
              AND home_goals IS NOT NULL AND away_goals IS NOT NULL
              AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {analysis_ms}
        )
    """


def analysis_ms() -> int:
    return int(ANALYSIS_DATE.timestamp() * 1000)


def fetch_ahou_anchors(
    con: duckdb.DuckDBPyConnection, market: str
) -> dict[str, dict[str, dict[str, dict[str, float | None]]]]:
    """AH/OU 四窗界锚：per (sid, book) 各界 (line, hw, aw)——published_at ≤ 边界
    （含等于，close_alignment 资格线同语义）按 (t, source_order) 后行胜。

    返回 {sid: {boundary: {book: {line,hw,aw}}}}；published_at NULL 行防御排除。
    """
    ams = analysis_ms()
    flt = "line := line, hw := home_water, aw := away_water"
    ordkey = "struct_pack(t := tms, so := source_order)"
    bounds = ",\n".join(
        f"arg_max(struct_pack({flt}), {ordkey}) FILTER (WHERE tms <= kms - {-off}) AS a_{name}"
        for name, off in BOUNDARY_OFFSETS_MS
    )
    sql = f"""
        WITH {_kickoff_cte(ams)}, ev AS (
            SELECT e.sid, e.bookmaker_id, k.kms,
                   epoch_ms(e.published_at) AS tms,
                   e.source_order, e.line, e.home_water, e.away_water
            FROM odds_change_event e JOIN k ON k.sid = e.sid
            WHERE e.market = ? AND e.published_at IS NOT NULL
        )
        SELECT sid, bookmaker_id,
               {bounds}
        FROM ev GROUP BY sid, bookmaker_id, kms
    """  # noqa: S608 — 常量插值仅边界偏移/kickoff 截线，无用户输入
    out: dict[str, dict[str, dict[str, dict[str, float | None]]]] = {}
    for sid, book, *anchors in con.execute(sql, [market]).fetchall():
        per = out.setdefault(str(sid), {name: {} for name, _ in BOUNDARY_OFFSETS_MS})
        for (name, _), a in zip(BOUNDARY_OFFSETS_MS, anchors, strict=True):
            if a is not None:
                per[name][str(book)] = {
                    "line": None if a["line"] is None else float(a["line"]),
                    "hw": None if a["hw"] is None else float(a["hw"]),
                    "aw": None if a["aw"] is None else float(a["aw"]),
                }
    return out


def stream_ahou_changepoints(
    con: duckdb.DuckDBPyConnection, market: str
) -> duckdb.DuckDBPyConnection:
    """AH/OU 线变点流（含面板首笔=书商进出场，护栏的对象面）。

    每 (sid, book) 的首个非空线观测 + 线值变化点，按 (sid, t, book) 有序返回
    游标（调用方流式消费）。"""
    ams = analysis_ms()
    sql = f"""
        WITH {_kickoff_cte(ams)}, ev AS (
            SELECT e.sid, e.bookmaker_id, epoch_ms(e.published_at) AS tms,
                   e.source_order, e.line
            FROM odds_change_event e JOIN k ON k.sid = e.sid
            WHERE e.market = ? AND e.published_at IS NOT NULL AND e.line IS NOT NULL
        )
        SELECT sid, bookmaker_id, tms, line, source_order FROM (
            SELECT sid, bookmaker_id, tms, line, source_order,
                   lag(line) OVER (PARTITION BY sid, bookmaker_id
                                   ORDER BY tms, source_order) AS prev_line
            FROM ev
        ) WHERE prev_line IS NULL OR line IS DISTINCT FROM prev_line
        ORDER BY sid, tms, bookmaker_id, source_order
    """  # noqa: S608 — 常量插值同上
    return con.execute(sql, [market])


def fetch_1x2_anchors(
    con: duckdb.DuckDBPyConnection, book_ids: list[str]
) -> dict[str, dict[str, dict[str, tuple[float, float, float]]]]:
    """1x2 四窗界锚：per (sid, top-8 书) 各界 (h,d,a) 三元组。

    返回 {sid: {boundary: {book: (h,d,a)}}}；哨兵价/缺腿三元组读侧过滤。
    """
    ams = analysis_ms()
    flt = "h := odds_home, d := odds_draw, a := odds_away"
    ordkey = "struct_pack(t := tms, so := source_order)"
    bounds = ",\n".join(
        f"arg_max(struct_pack({flt}), {ordkey}) FILTER (WHERE tms <= kms - {-off}) AS a_{name}"
        for name, off in BOUNDARY_OFFSETS_MS
    )
    sql = f"""
        WITH {_kickoff_cte(ams)}, ev AS (
            SELECT e.sid, e.bookmaker_id, k.kms,
                   epoch_ms(e.published_at) AS tms,
                   e.source_order, e.odds_home, e.odds_draw, e.odds_away
            FROM odds_change_event e JOIN k ON k.sid = e.sid
            WHERE e.market = '1x2' AND e.published_at IS NOT NULL
              AND e.bookmaker_id IN (SELECT unnest(?))
        )
        SELECT sid, bookmaker_id,
               {bounds}
        FROM ev GROUP BY sid, bookmaker_id, kms
    """  # noqa: S608 — 常量插值同上；书清单=模块常量解析
    out: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
    for sid, book, *anchors in con.execute(sql, [book_ids]).fetchall():
        per = out.setdefault(str(sid), {name: {} for name, _ in BOUNDARY_OFFSETS_MS})
        for (name, _), a in zip(BOUNDARY_OFFSETS_MS, anchors, strict=True):
            if a is not None and None not in (a["h"], a["d"], a["a"]):
                per[name][str(book)] = (float(a["h"]), float(a["d"]), float(a["a"]))
    return out


def fetch_fixtures(
    con: duckdb.DuckDBPyConnection,
) -> dict[str, dict[str, Any]]:
    """已赛 universe 行（league/season/比分/kickoff_ms）。"""
    ams = analysis_ms()
    rows = con.execute(
        f"""
        SELECT sid, league, season, home_goals, away_goals,
               epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
        FROM fixture_universe
        WHERE kickoff IS NOT NULL AND home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {ams}
        """
    ).fetchall()
    return {
        str(r[0]): {
            "league": str(r[1]),
            "season": str(r[2]),
            "hg": int(r[3]),
            "ag": int(r[4]),
            "kms": int(r[5]),
        }
        for r in rows
    }


# ---------------------------------------------------------------- 轨道与事件


@dataclass
class TrackResult:
    """一场一市场的中位线轨道读出（A 定义派生面）。"""

    #: 逐跨跃事件（t_ms, delta_steps, support_n）——delta=中位线变点阶差
    crossings: list[tuple[int, float, int]]
    #: 支持数达标（≥K）的跨跃数（H-M3 总跨阶数主读）
    n_supported: int
    n_total: int
    #: 支持跨跃的方向反转次数（H-M3 转向）
    reversals: int
    #: 轨道覆盖跨度（首笔→末笔，天）
    span_days: float | None


def build_median_track(
    changepoints: list[tuple[str, int, float]],
    kms: int,
    *,
    guardrail_k: int = GUARDRAIL_K,
) -> TrackResult:
    """中位线轨道（11 书阶梯函数 → 逐变点中位；头注 §2/§4）。

    changepoints: (book, t_ms, line)（t 升序）；同刻多书聚合为一个净跨跃。
    支持数=上一轨道变点以来自家线变号同向的书数（书商进出=0 支持的伪台阶）。
    跨跃时间归属窗（t1, t2]；轨道覆盖 pre-kickoff 全段（published_at ≤ kms
    由调用方锚资格线外再加防御：变点晚于 kms 的行不计数）。
    """
    if not changepoints:
        return TrackResult([], 0, 0, 0, None)
    book_line: dict[str, float] = {}
    # 基准面：书线在 max(上一跨跃时刻, 进场时刻) 的取值——进场本身不算「动」
    # （书商进出伪台阶=0 支持的对象面；跨跃后全量重置）
    anchor_state: dict[str, float] = {}
    crossings: list[tuple[int, float, int]] = []
    times = sorted({t for _, t, _ in changepoints})
    idx = 0
    events = changepoints
    # 轨道覆盖跨度=赛前段（t ≤ kickoff）
    pre = [t for _, t, _ in events if t <= kms]
    span_days: float | None = (pre[-1] - pre[0]) / DAY_MS if len(pre) >= 2 else None

    def med() -> float | None:
        return median_lower(list(book_line.values()))

    prev_med: float | None = None
    for t in times:
        while idx < len(events) and events[idx][1] == t:
            book, _, line = events[idx]
            if book not in book_line:
                anchor_state[book] = line  # 进场锚定（进场非动）
            book_line[book] = line
            idx += 1
        if t > kms:
            break  # 防御：in-play 泄入行不入轨道（锚资格线外的双保险）
        cur = med()
        if prev_med is None:
            prev_med = cur
            continue
        if cur is not None and prev_med is not None and cur != prev_med:
            delta = cur - prev_med
            if not on_ladder(cur) or not on_ladder(prev_med):
                msg = f"中位线落出 0.25 阶梯（{prev_med}→{cur}）——装配异常 fail-loud"
                raise RuntimeError(msg)
            same = sum(
                1
                for b, line in book_line.items()
                if b in anchor_state and (line - anchor_state[b]) * delta > 0
            )
            crossings.append((t, delta / LINE_STEP, same))
            anchor_state = dict(book_line)
            prev_med = cur
    supported = [c for c in crossings if c[2] >= guardrail_k]
    reversals = 0
    prev_dir: float | None = None
    for _, d, _ in supported:
        direction = 1.0 if d > 0 else -1.0
        if prev_dir is not None and direction != prev_dir:
            reversals += 1
        prev_dir = direction
    return TrackResult(
        crossings=crossings,
        n_supported=len(supported),
        n_total=len(crossings),
        reversals=reversals,
        span_days=span_days,
    )


def window_crossing_summary(
    track: TrackResult, t1_ms: int, t2_ms: int
) -> dict[str, Any]:
    """窗内跨跃小计（t1 < t ≤ t2）：总数/支持数/支持阶差净值（诊断+恒等式对账）。"""
    inside = [c for c in track.crossings if t1_ms < c[0] <= t2_ms]
    supported = [c for c in inside if c[2] >= GUARDRAIL_K]
    return {
        "n_crossings": len(inside),
        "n_supported": len(supported),
        "net_steps_all": sum(c[1] for c in inside),
        "net_steps_supported": sum(c[1] for c in supported),
    }


# ---------------------------------------------------------------- 面（faces）


@dataclass
class AhoFaceRow:
    """AH/OU 一场一窗读出行（结算二值面+轨道派生量）。"""

    sid: str
    league: str
    season: str
    kms: int
    market: str
    window: str
    q: float  # 窗末锚去水 π（主队覆盖/大球）
    z_steps: float  # A：净跨阶数（护栏未达标折 0）
    z_dpi: float  # B：Δπ=π_end−π_start（敏感性臂）
    y: int  # 结算二值（主队覆盖/大球）
    net_steps_raw: float  # 未折护栏的净跨阶（恒等式面）
    supported: bool
    guardrail_same: int
    n_books_end: int
    n_books_start: int
    line_end: float
    line_start: float
    # H-M2 续漂面
    cont_steps_raw: float
    cont_supported: bool


@dataclass
class X2FaceRow:
    """1x2 一场一窗读出行（B 定义主面）。"""

    sid: str
    league: str
    season: str
    kms: int
    window: str
    q: tuple[float, float, float]  # 窗末锚共识去水
    z: tuple[float, float, float]  # Δπ 三向（Σ≡0）
    y: int
    n_books_end: int
    n_books_start: int
    dpi_home: float  # H-M2 方向面（B 主侧=主胜向）
    cont_dpi_home: float


def consensus_line_and_prob(
    books: dict[str, dict[str, float | None]]
) -> tuple[float | None, float | None, int, int]:
    """锚 →（中位线, 中位去水 π, 线在场书数, 水位有效书数）。"""
    lines = [
        v["line"] for v in books.values() if v is not None and v["line"] is not None
    ]
    probs = [
        p
        for v in books.values()
        if v is not None
        for p in [devig_binary(v["hw"], v["aw"])]  # type: ignore[arg-type]
        if p is not None
    ]
    return (
        median_lower(lines),
        median_plain(probs),
        len(lines),
        len(probs),
    )


# ---------------------------------------------------------------- E-40 仪器（逐字+二值转置）


def fit_map_1x2(
    q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float
) -> tuple[np.ndarray, bool]:
    """E-40 逐字 MAP（fit_route_a.fit_map 复制——研究面零生产依赖）。

    实现层微调（备案）：目标/梯度同除 n（argmin 不变的单调重标定）——τ=0.05
    强收缩下原尺度目标函极硬，L-BFGS 线搜索 ABNORMAL；重标定后稳定收敛。
    """
    n, f = z.shape
    theta0 = np.zeros(f * 2)

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        p = probs_1x2(q, z, theta)
        eps = 1e-12
        nll = -np.log(np.clip(p[np.arange(n), y], eps, None)).sum()
        b = theta.reshape(f, 2)
        beta_sum_sq = (
            (b[:, 0] ** 2).sum()
            + (b[:, 1] ** 2).sum()
            + ((b[:, 0] + b[:, 1]) ** 2).sum()
        )
        prior = beta_sum_sq / (2.0 * tau**2)
        indicator = np.zeros((n, 3))
        indicator[np.arange(n), y] = 1.0
        resid = p - indicator
        grad = np.zeros((f, 2))
        grad[:, 0] = z.T @ (resid[:, 0] - resid[:, 2])
        grad[:, 1] = z.T @ (resid[:, 1] - resid[:, 2])
        grad[:, 0] += (b[:, 0] + (b[:, 0] + b[:, 1])) / tau**2
        grad[:, 1] += (b[:, 1] + (b[:, 0] + b[:, 1])) / tau**2
        return (nll + prior) / n, grad.ravel() / n

    result = minimize(
        objective, theta0, jac=True, method="L-BFGS-B", options={"maxiter": 500}
    )
    return result.x, bool(result.success)


def probs_1x2(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """p̂ = softmax(log q + g(z))（fit_route_a._probs 复制）。"""
    beta = theta.reshape(z.shape[1], 2)
    g = np.zeros((len(q), 3))
    g[:, 0] = z @ beta[:, 0]
    g[:, 1] = z @ beta[:, 1]
    g[:, 2] = -(z @ beta[:, 0]) - (z @ beta[:, 1])
    s = np.log(q) + g
    s -= s.max(axis=1, keepdims=True)
    p = np.exp(s)
    return p / p.sum(axis=1, keepdims=True)


def fit_map_binary(
    q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float
) -> tuple[float, bool]:
    """二值转置（头注 §7）：logit(p̂)=logit(q)+θ·z，MAP=NLL+θ²/(2τ²)。

    严格凸一维——标量黄金分割直接解（L-BFGS 在 τ=0.05 硬先验下线搜索
    ABNORMAL，实测 21/46 折；凸性由 NLL 凸+二次先验保证，区间 [-2,2]
    覆盖一切实际 θ̂（|θ|>2 对应 log-odds 位移 >2 sd·z，被 τ 先验排除）。
    """
    x = np.log(np.clip(q[:, 1] / q[:, 0], 1e-12, None))  # logit(q)
    eps = 1e-12

    def objective_scalar(theta: float) -> float:
        t = x + theta * z[:, 0]
        p1 = 1.0 / (1.0 + np.exp(-t))
        p = np.clip(np.where(y == 1, p1, 1.0 - p1), eps, None)
        return float(-np.log(p).sum() + theta * theta / (2.0 * tau**2))

    result = minimize_scalar(
        objective_scalar, bounds=(-2.0, 2.0), method="bounded",
        options={"xatol": 1e-10},
    )
    theta = float(result.x)
    # 凸性核验：端点目标必须不低于极小点
    ok = bool(
        objective_scalar(theta) <= objective_scalar(-2.0) + 1e-9
        and objective_scalar(theta) <= objective_scalar(2.0) + 1e-9
    )
    return theta, ok


def probs_binary(q: np.ndarray, z: np.ndarray, theta: float) -> np.ndarray:
    x = np.log(np.clip(q[:, 1] / q[:, 0], 1e-12, None)) + theta * z[:, 0]
    p1 = 1.0 / (1.0 + np.exp(-x))
    return np.stack([1.0 - p1, p1], axis=1)


# ---------------------------------------------------------------- 读数统计（run_route_a 逐字）


def paired_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    """主读数统计（d=prev−new，正=改善；单侧 t 主判+DM(1) 共报；E-40 逐字）。"""
    d = prev - new
    n = len(d)
    if n < 2:
        return {
            "n": n,
            "mean": float(d.mean()) if n else None,
            "p_t": 1.0,
            "note": "n<2——p=1.0 入族（E-32 修订 C）",
        }
    mean = float(d.mean())
    sd = float(np.std(d, ddof=1))
    se = sd / math.sqrt(n)
    if se == 0.0:
        return {
            "n": n,
            "mean": mean,
            "se": se,
            "p_t": 1.0,
            "note": "SE=0（d 恒同）——p=1.0 入族（E-32 修订 C）",
        }
    t = mean / se
    p_t = float(1.0 - stats.t.cdf(t, n - 1))
    e = d - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm > 0:
        dm = mean / math.sqrt(var_dm)
        p_dm = float(1.0 - stats.norm.cdf(dm))
    else:
        dm, p_dm = None, 1.0
    return {
        "n": n,
        "mean": mean,
        "sd_d": sd,
        "se": se,
        "t": t,
        "p_t": p_t,
        "dm": dm,
        "p_dm": p_dm,
        "mde80": MDE80_K * se,
    }


def rps_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    """RPS 差同口径共报（只报不判；E-40 逐字形式）。"""
    d = prev - new
    n = len(d)
    if n < 2:
        return {"n": n}
    mean = float(d.mean())
    se = float(np.std(d, ddof=1) / math.sqrt(n))
    out: dict[str, Any] = {"n": n, "mean": mean, "se": se, "mde80": MDE80_K * se}
    if se == 0.0:
        out["note"] = "SE=0"
    return out


def logloss_vec_rows(
    probs: np.ndarray, y: np.ndarray
) -> np.ndarray:
    """逐行 log-loss（probs[n,K] 行概率×结果列）。"""
    eps = 1e-12
    return -np.log(np.clip(probs[np.arange(len(y)), y], eps, None))


def rps_vec_rows(probs: np.ndarray, y: np.ndarray) -> np.ndarray:
    """逐行 RPS（有序 K 类；二值=Brier/2）。"""
    ch = np.cumsum(probs[:, :-1], axis=1)
    oh = np.cumsum(np.eye(probs.shape[1], dtype=float)[y][:, :-1], axis=1)
    return (0.5 * ((ch - oh) ** 2).sum(axis=1))


# ---------------------------------------------------------------- τ CV / 滚动 refit（fit_route_a 逐字）


def monthly_folds(
    rows: list[dict[str, Any]], start_ms: int, end_ms: int
) -> list[dict[str, Any]]:
    """28 日 expanding 前沿折（train=kickoff 严格早于折点）。"""
    folds: list[dict[str, Any]] = []
    point = start_ms
    step = REFIT_STEP_DAYS * DAY_MS
    while point + step <= end_ms:
        nxt = point + step
        folds.append(
            {
                "cut_ms": point,
                "train": [r for r in rows if r["kms"] < point],
                "eval": [r for r in rows if point <= r["kms"] < nxt],
            }
        )
        point = nxt
    return folds


def standardize(
    vals: np.ndarray,
) -> tuple[float, float]:
    """z 标准化统计量（冻结于 dev；恒定列→(0,1)）。"""
    if len(vals) < 2 or float(vals.std()) <= 0.0:
        return 0.0, 1.0
    return float(vals.mean()), float(vals.std())


# ---------------------------------------------------------------- H-M2/H-M3


def wilson_ci(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 95% CI（结构读数 CI 随报）。"""
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (center - half, center + half)


def binom_two_sided_p(k: int, n: int) -> float:
    """H0: p=0.5 双侧精确二项 p（H-M2 结构读数）。"""
    if n == 0:
        return 1.0
    return float(stats.binomtest(k, n, 0.5, alternative="two-sided").pvalue)


# ---------------------------------------------------------------- RW 敏感性（随报不换主判）


def rw_stepdown_signflip(
    cell_stats: dict[str, dict[str, Any]],
    cell_dvecs: dict[str, tuple[np.ndarray, np.ndarray]],
    *,
    replicates: int = RW_REPLICATES,
    seed: int = RW_SEED,
) -> dict[str, Any]:
    """Romano–Wolf stepdown 敏感性（联合符号翻转 maxT；§8-5 随报不换主判）。

    cell_stats: {cell: {"t": t_obs}}（单侧改善 t 统计量，行按 kickoff 时序）；
    cell_dvecs: {cell: (sid, d)}——同场跨格共享翻转（同场跨窗/跨市场相关的
    保留）。零分布=逐场独立等概率符号翻转（H0 下 d 对称的随机化近似——
    近似性如实随账，敏感性定位非主判）。stepdown 单调化：p_rw(j_l)=
    max_{l'≤l}(1+#{Q_{l'}^b ≥ T_(l')})/(B+1)，Q_l^b=max_{k≥l} T_(k)^b。
    """
    rng = np.random.default_rng(seed)
    cells = sorted(cell_stats, key=lambda c: -cell_stats[c]["t"])
    t_obs = np.array([cell_stats[c]["t"] for c in cells])
    # 逐格 d 向量与场键（翻转按场：同场同号——同场跨窗/跨市场相关保留）
    universe = sorted({s for c in cells for s in cell_dvecs[c][0]})
    uidx = {s: i for i, s in enumerate(universe)}
    flip_idx = {
        c: np.array([uidx[s] for s in cell_dvecs[c][0]]) for c in cells
    }
    # 逐复制生成全部格的翻转 t（向量化）
    t_all = np.zeros((replicates, len(cells)))
    for r in range(replicates):
        signs = rng.choice([-1.0, 1.0], size=len(universe))
        for j, c in enumerate(cells):
            d = cell_dvecs[c][1]
            s = signs[flip_idx[c]]
            m = float((s * d).mean())
            se = float(np.std(s * d, ddof=1) / math.sqrt(len(d)))
            t_all[r, j] = m / se if se > 0 else 0.0
    # stepdown（按 t_obs 降序的 cells 序）：Q_l^b = max_{k≥l} T_(k)^b
    suffix_max = np.maximum.accumulate(t_all[:, ::-1], axis=1)[:, ::-1]
    p_rw_running = 0.0
    p_rw: dict[str, float] = {}
    for l in range(len(cells)):
        q_l = suffix_max[:, l]
        p_l = (1 + int((q_l >= t_obs[l]).sum())) / (replicates + 1)
        p_rw_running = max(p_rw_running, p_l)
        p_rw[cells[l]] = float(min(1.0, p_rw_running))
    return {
        "method": "Romano-Wolf stepdown（联合符号翻转 maxT，B=%d，seed=%d）——敏感性随报不换主判（§8-5）"
        % (replicates, seed),
        "p_rw": p_rw,
        "survivors_rw": sorted(c for c, p in p_rw.items() if p <= ALPHA),
    }


# ---------------------------------------------------------------- 恒等式内检（#31，fail-loud）


def identity_checks(audit: dict[str, Any]) -> list[str]:
    """首跑自检（§6：任何一项不过=停止上报）。返回失败清单（空=全过）。

    逐键在顶层与各市场嵌套 dict（ah/ou/1x2）双扫——计数器在嵌套层累计
    （step1 装配路径），顶层扫全部面防漏。
    """
    failures: list[str] = []

    def total(key: str) -> int:
        n = int(audit.get(key, 0) or 0)
        for sub in audit.values():
            if isinstance(sub, dict):
                n += int(sub.get(key, 0) or 0)
        return n

    for key, label in (
        ("sum_pi_violations", "Σπ≡1"),
        ("identity_net_steps_violations", "净跨阶≡Δ中位线/0.25"),
        ("off_ladder_medians", "中位线落阶梯外"),
        ("dpi_sum_violations", "ΣΔπ≡0"),
    ):
        n = total(key)
        if n > 0:
            failures.append(f"{label} 违例 {n} 次")
    return failures
