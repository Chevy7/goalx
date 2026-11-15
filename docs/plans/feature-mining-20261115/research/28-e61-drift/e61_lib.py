#!/usr/bin/env python3
"""票 28 · E-61 开→收漂移可预测性——共享库（冻结 prereg 逐字执行的读侧）。

规格=冻结预注册 ``research/27-osc-program-prereg.md`` E-61 段（2026-11-15
冻结；唯一规格来源）。本库零新增规格自由度；预注册未显式钉死处以「实现层
约定」逐一备案（票 18 头注先例）——共十二条，全部在读数产出前冻结，随
报告 §0 落账：

1. **面板 universe**：1x2=top-8 具名书（close_alignment.TOP8_BOOK_NAMES
   同集，票 18 §8-6 先例）；AH/OU=该 space 按覆盖场数降序 top-8
   （match_count DESC, bookmaker_id ASC——srct 侧书名匿失，名锚不存在；
   排序确定性钉死）。开盘价/特征/目标全部在面板内取。
2. **完整报价**：1x2=h,d,a 全 >1.0（哨兵价 ≤1.0 读侧过滤，票 05 消费
   红线）；AH/OU=line 非 NULL 且 home_water>0 且 away_water>0。
3. **开盘**：逐书开盘=该书盘前首笔完整报价（(t, source_order) 序最小，
   盘前=published_at ≤ kickoff 含等于——close_alignment 资格线同语义）；
   市场开盘行=面板内逐书开盘中 (t, so, book) 序最小者，其时刻=t_open。
   特征③的「开盘隐含」=该开盘行 1x2 三元组（prereg「盘前首笔完整三元组」
   逐字；开盘时点面板常为单书，中位共识不构成）。
4. **6h 窗**：t_6h=t_open+6h；面行资格=t_6h<kickoff **严格**（否则早段
   移动窗被收盘锚截断=收盘信息泄入特征面，E-06 红线；剔除计数入覆盖账）。
   6h 快照=逐书末笔完整报价 ≤ t_6h（arg_max (t, source_order)）。
5. **π 空间**：一切移动/漂移/分歧在去水 π 空间、pp 单位。1x2=简单三向
   归一；AH/OU=水位二值归一（π_home=主队覆盖 / π_over=大球；§5-18 人裁
   主锚同式，票 18 §5 先例）。经济参照 0.5pp 同空间（CLV 口径）。
6. **同书同腿（AH/OU）=同书同线同腿**：同一书两锚点 line 不一致则水位跨
   线不可比——该书该对比的贡献剔除计数（逐对比独立判定：f1 用 open↔snap
   线一致，目标用 open↔close，经济量用 snap↔close）。1x2 腿=列，天然同腿。
7. **目标漂移**：逐书 Δπ=devig(close)−devig(open) 逐腿；逐腿跨书取中位
   （top-8 中位口径）；1x2 方向目标=「对冲后三向最大漂移腿」符号（逐书
   Δπ 三腿和≡0 为精确恒等式——「对冲后」=去水归一；|Δπ| 最大腿的符号），
   幅度=该腿 |Δπ|（pp）；AH/OU=二腿（Σ≡0），方向=sign(Δπ_home)/
   sign(Δπ_over)，幅度=|Δπ|。
8. **特征① 早段移动**：逐书 own-open→6h 逐腿 Δπ（AH/OU 纚同线判定），
   逐腿跨书中位；标量化=1x2 取 max-|腿| 腿带号值 / AH/OU 取主队覆盖（或
   大球）腿带号值。own-open 锚定消跨书水平位移（开盘锚=逐书自家首笔，
   与目标漂移的开盘锚同式；prereg「开盘→6h」的逐书化）。
9. **特征② 开盘分歧**：6h 快照时点（协调票面指令；prereg 原文「开盘时」
   在 t_open 单书面板不构成分歧——不构成矛盾，为唯一可执行读法，随报告
   备案）。E-52 §1.1 逐字：逐书去水归一概率、LOO 共识=除己有效书均值、
   偏差 d=pp；标量化=books×legs 上 mean|d|。1x2 腿=三向；AH/OU=中位线
   面板（快照 line==下中位线的书；E-52 面定义无线维度，跨线面板会把
   5–15pp 线差冒充分歧——中位线同线面板为诚实移植），单「腿」=π_home。
   面板地板 ≥3 书（票 18 §3 先例；不足=分歧不构成，计数入覆盖账）。
10. **特征③ 模型-开盘分歧**：ma12 GBM 臂（run_id=2 ma12-gbm-tuned）
    had_probs vs 开盘行 1x2 去水三元组；分歧向量=model−π_open（Σ≡0），
    标量化=max-|腿| 带号值（pp）。逐场单值三市场共享（模型只产 1x2
    概率；(线,水位)→1x2 映射在任何冻结协议中不存在——票 18 §1 同款
    禁止自造映射）。
11. **统计族**（全部双侧——逐格方向未预注册，保守缺省）：方向族 AUC
    m=9（Mann-Whitney；y=1 ⇔ 漂移方向为正）；符号检验族=带号特征
    （①③×3 市场=6 格；②无号、机械不可定义）BH 以 p=1.0 占位补齐
    m=9（prereg 字面分母；m=6 敏感性口径并报）；幅度族 m=9=|漂移| 对
    格内 z 标准化特征的 OLS 斜率（HC1 稳健 t）+五分位带均值（描述面）。
    BH=生产 multiple_testing.bh_adjusted_p（step-up 单调化，票 18 对齐）。
12. **经济量级门**：可捕获漂移=带号格正确报向行（sign(f)==sign(target)
    ≠0）上 sign(f)×(特征自身腿 o_f 的 6h→收盘逐腿中位漂移) 的均值——
    6h 下注者可执行的捕获量（prereg 下注时点=开盘后 6h 内的框架语义）；
    门=>0.5pp。开→收字面变体（正确报向行 |target| 均值）随报。判决门用
    可执行口径，报告明示。

红线（prereg 逐字）：漂移=收盘−开盘同书同腿（+AH/OU 同线，头注 §6）；
收盘只做目标不做特征（E-06）——特征面全部输入 ts ≤ t_6h < kickoff
（fail-loud 断言）；一读不回头。

只读纪律：语料 duckdb 桥 read_only、temp 目录指向 worktree .scratch（家
目录树零写入）；ma12.db 只读连接（sqlite3 ro URI）。模型 PIT 断言=
train_window_end < match_date（逐行，fail-loud）。
"""

from __future__ import annotations

import math
import os
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

# ---------------------------------------------------------------- 冻结常量

_REPO = Path(__file__).resolve().parents[5]
#: 逐场面行（142,188 行，~8.6MB gz）——超过 pre-commit check-added-large-files
#: 1000KB 仓规上限，不入 git：落 worktree .scratch 本地工作记忆
#: （step1 确定性重建≈2.5 分钟+step4 独立样本验证替代 #35 逐行追踪；
#: 机器账/统计读数全部 tracked）。FM28_FACES 可重定向。
FACES_GZ = Path(
    os.environ.get("FM28_FACES", _REPO / ".scratch" / "fm28-out" / "28-e61-faces.jsonl.gz")
)

CORPUS_DUCKDB = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
#: 模型预测面（ma12 两臂，只读）：特征③用 GBM 臂 run_id=2（ma12-gbm-tuned）
MA12_DB = (
    "/Users/chevy/Desktop/code/goalx/.scratch/method-audit-20261114/"
    "run-artifacts/goalx-research-ma12.db"
)
GBM_RUN_ID = 2

#: 分析日截线（UTC 2026-11-15T00:00Z=北京 08:00；票 18 同款）
ANALYSIS_DATE = datetime(2026, 11, 15, 0, 0, tzinfo=UTC)

HOUR6_MS = 6 * 3_600_000
#: 面板书数地板（②分歧/中位共识可用性；票 18 §3 先例）
MIN_PANEL = 3
#: BH q=0.05（prereg m_full=9）
ALPHA = 0.05
M_FULL = 9
#: 经济量级门（可捕获漂移 > 0.5pp；prereg 逐字）
ECON_GATE_PP = 0.5
#: 1x2 top-8 具名书（e53_lib.TOP8_BOOK_NAMES 同集）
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
MARKETS: tuple[str, ...] = ("ah", "ou", "1x2")
FEATURES: tuple[str, ...] = ("f1_early_move", "f2_open_dispersion", "f3_model_divergence")

EPS = 1e-12

# ---------------------------------------------------------------- 小工具


def analysis_ms() -> int:
    return int(ANALYSIS_DATE.timestamp() * 1000)


def median_lower(vals: list[float]) -> float | None:
    """下中位（AH/OU 中位线面板取阶梯值；空面板=None）。"""
    if not vals:
        return None
    s = sorted(vals)
    return s[(len(s) - 1) // 2]


def median_plain(vals: list[float]) -> float | None:
    """普通中位（连续量：π、Δπ 等）。"""
    return statistics.median(vals) if vals else None


def devig_binary(hw: float, aw: float) -> float | None:
    """AH/OU 二值去水（简单归一，§5-18 主锚；水位=净赢，十进=1+hw）。

    π=主队覆盖（ah）/大球（ou）。无效水位（≤0/非有限）→ None。
    """
    if not (math.isfinite(hw) and math.isfinite(aw)) or hw <= 0.0 or aw <= 0.0:
        return None
    rh, ra = 1.0 / (1.0 + hw), 1.0 / (1.0 + aw)
    return rh / (rh + ra)


def devig_simple3(h: float, d: float, a: float) -> tuple[float, float, float] | None:
    """1x2 三向简单归一（哨兵价 ≤1.0 → None；e53_lib 同式）。"""
    if not all(math.isfinite(x) and x > 1.0 for x in (h, d, a)):
        return None
    rh, rd, ra = 1.0 / h, 1.0 / d, 1.0 / a
    total = rh + rd + ra
    return (rh / total, rd / total, ra / total)


def scalarize_maxleg(vec: tuple[float, ...] | list[float]) -> tuple[int, float] | None:
    """三向（广义 K 腿）标量化：max-|·| 腿的（腿序号, 带号值）。

    全零向量 → None（该行不入方向面）。二腿面调用方直接传单腿值+固定腿号。
    """
    if not vec:
        return None
    best = max(range(len(vec)), key=lambda i: abs(vec[i]))
    if abs(vec[best]) < EPS:
        return None
    return best, float(vec[best])


def loo_dispersion(book_probs: dict[str, tuple[float, ...]]) -> tuple[float, int] | None:
    """E-52 §1.1 LOO 分歧水平：books×legs 上 mean|d|（pp）+面板书数。

    book_probs: {book: 逐腿 π}（已各自归一）；面板 <MIN_PANEL → None。
    LOO 共识=除己书均值（E-52 逐字——去自身防机械自相关）。
    """
    books = list(book_probs)
    if len(books) < MIN_PANEL:
        return None
    nleg = len(next(iter(book_probs.values())))
    devs: list[float] = []
    for b in books:
        others = [o for o in books if o != b]
        for j in range(nleg):
            loo = sum(book_probs[o][j] for o in others) / len(others)
            devs.append(abs(book_probs[b][j] - loo))
    return 100.0 * sum(devs) / len(devs), len(books)


# ---------------------------------------------------------------- 语料桥


def connect_corpus(tmp_dir: Path) -> duckdb.DuckDBPyConnection:
    """语料桥只读连接（temp 目录指向 worktree——家目录树零写入）。"""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(CORPUS_DUCKDB, read_only=True)
    con.execute(f"SET temp_directory='{tmp_dir}'")
    con.execute("SET memory_limit='24GB'")
    con.execute("SET threads=8")
    return con


def resolve_panel_1x2(con: duckdb.DuckDBPyConnection) -> list[str]:
    """1x2 top-8 具名书 → bookmaker_id（fail-loud，e53_lib 同式）。"""
    rows = con.execute(
        "SELECT name_en, bookmaker_id FROM bookmaker WHERE space = '1x2'"
    ).fetchall()
    by_name: dict[str, list[str]] = {}
    for name, book_id in rows:
        if name is not None:
            by_name.setdefault(str(name), []).append(str(book_id))
    out: list[str] = []
    for name in TOP8_BOOK_NAMES:
        hits = by_name.get(name, [])
        if len(hits) != 1:
            msg = f"top-8 书解析失败：{name} → {hits}（歧义/未命中=fail-loud）"
            raise RuntimeError(msg)
        out.append(hits[0])
    return out


def resolve_panel_ahou(con: duckdb.DuckDBPyConnection, space: str) -> list[str]:
    """AH/OU 面板：覆盖场数降序 top-8（头注 §1——名锚不存在，确定性钉死）。"""
    rows = con.execute(
        "SELECT bookmaker_id FROM bookmaker WHERE space = ? "
        "ORDER BY match_count DESC NULLS LAST, bookmaker_id ASC LIMIT 8",
        [space],
    ).fetchall()
    if len(rows) != 8:
        msg = f"{space} 面板解析失败：仅 {len(rows)} 书"
        raise RuntimeError(msg)
    return [str(r[0]) for r in rows]


def fetch_fixture_kms(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """universe（结果盲——E-61 不消费比分）：kickoff 非空+早于分析日。"""
    ams = analysis_ms()
    rows = con.execute(
        f"""
        SELECT sid, epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
        FROM fixture_universe
        WHERE kickoff IS NOT NULL
          AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {ams}
        """
    ).fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


# ---------------------------------------------------------------- 锚拉取 SQL

#: 1x2 锚值 struct 字段（完整=三向 >1.0，查询内联过滤）
_X2_FIELDS = "h := odds_home, d := odds_draw, a := odds_away"
_X2_WHERE = "odds_home > 1.0 AND odds_draw > 1.0 AND odds_away > 1.0"
#: AH/OU 锚值 struct 字段（完整=line 非空+两水 >0）
_AHOU_FIELDS = "line := line, hw := home_water, aw := away_water"
_AHOU_WHERE = "line IS NOT NULL AND home_water > 0.0 AND away_water > 0.0"


def fetch_market_anchors(
    con: duckdb.DuckDBPyConnection,
    market: str,
    panel: list[str],
) -> dict[str, dict[str, Any]]:
    """一市场三锚拉取：逐 (sid, book) 开盘/6h 快照/收盘 + 市场开盘行。

    返回 {sid: {"t_open": int, "open_row": {...}|None, "books": {
    book: {"open": {...}, "snap": {...}|None, "close": {...}}}}}。
    盘前=tms ≤ kms（含等于）；6h 快照=tms ≤ t_open+6h；收盘=末笔完整。
    published_at NULL 行防御排除。全部信息 PIT 界内由查询边界保证（step1
    另做面级断言）。
    """
    ams = analysis_ms()
    if market == "1x2":
        fields, where, raw = _X2_FIELDS, _X2_WHERE, "e.odds_home, e.odds_draw, e.odds_away"
        ob_fields = "h := ob.h, d := ob.d, a := ob.a"
    else:
        fields, where, raw = (
            _AHOU_FIELDS,
            _AHOU_WHERE,
            "e.line, e.home_water, e.away_water",
        )
        ob_fields = "line := ob.line, hw := ob.hw, aw := ob.aw"
    key = "struct_pack(t := tms, so := source_order)"
    sql = f"""
        WITH k AS (
            SELECT sid, epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL
              AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {ams}
        ), ev AS (
            SELECT e.sid, e.bookmaker_id, k.kms,
                   epoch_ms(e.published_at) AS tms, e.source_order, {raw}
            FROM odds_change_event e JOIN k ON e.sid = k.sid
            WHERE e.market = ? AND e.published_at IS NOT NULL
              AND epoch_ms(e.published_at) <= k.kms
              AND e.bookmaker_id IN (SELECT unnest(?))
              AND {where}
        ), opens AS (
            SELECT sid, bookmaker_id,
                   arg_min(struct_pack({fields}, t := tms, so := source_order),
                           {key}) AS ob
            FROM ev GROUP BY sid, bookmaker_id
        ), mkt AS (
            SELECT sid, min(ob.t) AS t_open,
                   arg_min(struct_pack(book := bookmaker_id, {ob_fields},
                                       t := ob.t, so := ob.so),
                           struct_pack(t := ob.t, so := ob.so,
                                       b := bookmaker_id)) AS open_row
            FROM opens GROUP BY sid
        ), snaps AS (
            SELECT e.sid, e.bookmaker_id,
                   arg_max(struct_pack({fields}, t := e.tms), {key}) AS sb
            FROM ev e JOIN mkt m ON e.sid = m.sid
            WHERE e.tms <= m.t_open + {HOUR6_MS}
            GROUP BY e.sid, e.bookmaker_id
        ), closes AS (
            SELECT sid, bookmaker_id,
                   arg_max(struct_pack({fields}, t := tms), {key}) AS cb
            FROM ev GROUP BY sid, bookmaker_id
        )
        SELECT o.sid, o.bookmaker_id, m.t_open, m.open_row, o.ob, s.sb, c.cb
        FROM opens o
        JOIN mkt m ON o.sid = m.sid
        LEFT JOIN snaps s ON o.sid = s.sid AND o.bookmaker_id = s.bookmaker_id
        LEFT JOIN closes c ON o.sid = c.sid AND o.bookmaker_id = c.bookmaker_id
    """  # noqa: S608 — 常量插值仅市场字段/6h 常量/截线，无用户输入
    out: dict[str, dict[str, Any]] = {}
    cur = con.execute(sql, [market, panel])
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for sid, book, t_open, open_row, ob, sb, cb in batch:
            sid_s, book_s = str(sid), str(book)
            per = out.setdefault(
                sid_s, {"t_open": int(t_open), "open_row": None, "books": {}}
            )
            if per["t_open"] != int(t_open):  # 同 sid 聚合行——防御一致性
                msg = f"t_open 不一致（{sid_s}）——装配异常 fail-loud"
                raise RuntimeError(msg)
            if open_row is not None and per["open_row"] is None:
                per["open_row"] = {
                    "book": str(open_row["book"]),
                    **{
                        kk: None if open_row[kk] is None else float(open_row[kk])
                        for kk in _struct_keys(market)
                    },
                    "t": int(open_row["t"]),
                }
            per["books"][book_s] = {
                "open": _struct_vals(ob, market),
                "snap": _struct_vals(sb, market) if sb is not None else None,
                "close": _struct_vals(cb, market) if cb is not None else None,
            }
    return out


def _struct_keys(market: str) -> tuple[str, ...]:
    return ("h", "d", "a") if market == "1x2" else ("line", "hw", "aw")


def _struct_vals(st: Any, market: str) -> dict[str, float | None]:
    """锚 struct → dict（市场腿值+时刻 t/序 so——PIT 证据列消费 t）。"""
    if st is None:
        return {}
    out: dict[str, float | None] = {
        kk: (None if st[kk] is None else float(st[kk])) for kk in _struct_keys(market)
    }
    for kk in ("t", "so"):
        if kk in st:
            out[kk] = None if st[kk] is None else int(st[kk])
    return out


# ---------------------------------------------------------------- 模型臂（只读）


def load_gbm_probs() -> dict[str, dict[str, float]]:
    """ma12 GBM 臂 had_probs（{sid: {"h":..,"d":..,"a":..}}，只读 URI）。

    PIT 断言：train_window_end < match_date 逐行（fail-loud）。
    """
    import json
    import sqlite3

    con = sqlite3.connect(f"file:{MA12_DB}?mode=ro", uri=True)
    out: dict[str, dict[str, float]] = {}
    n_bad = 0
    try:
        rows = con.execute(
            "SELECT match_key, match_date, train_window_end, had_probs "
            "FROM backtest_predictions WHERE run_id = ?",
            (GBM_RUN_ID,),
        ).fetchall()
    finally:
        con.close()
    for mk, mdate, twe, probs_json in rows:
        if twe is not None and mdate is not None and str(twe) >= str(mdate):
            n_bad += 1
            continue
        p = json.loads(str(probs_json))
        out[str(mk)] = {kk: float(p[kk]) for kk in ("h", "d", "a")}
    if n_bad:
        msg = f"模型 PIT 断言违例 {n_bad} 行（train_window_end ≥ match_date）"
        raise RuntimeError(msg)
    return out


# ---------------------------------------------------------------- 面行装配


def ahou_leg_prob(vals: dict[str, float | None]) -> float | None:
    """AH/OU 锚 → π_home（主队覆盖/大球；头注 §5）。"""
    if "line" not in vals:
        return None
    return devig_binary(vals.get("hw", 0.0) or 0.0, vals.get("aw", 0.0) or 0.0)


def leg_probs(market: str, vals: dict[str, float | None]) -> tuple[float, ...] | None:
    """锚值 → 逐腿 π 元组（1x2 三向 / AH/OU 单腿 π_home）。"""
    if market == "1x2":
        p = devig_simple3(vals.get("h", 0.0) or 0.0, vals.get("d", 0.0) or 0.0,
                          vals.get("a", 0.0) or 0.0)
        return None if p is None else p
    p = ahou_leg_prob(vals)
    return None if p is None else (p,)


def same_line(a: dict[str, float | None] | None, b: dict[str, float | None] | None) -> bool:
    """AH/OU 两锚同线判定（头注 §6；None 锚 → False）。"""
    if not a or not b or a.get("line") is None or b.get("line") is None:
        return False
    return abs(a["line"] - b["line"]) < 1e-9  # type: ignore[operator]


# ---------------------------------------------------------------- BH（生产助手）


def bh_adjust(pairs: list[tuple[str, float]]) -> dict[str, float]:
    """BH step-up 单调化（生产 multiple_testing 助手——票 18 对齐）。"""
    import sys

    backend_src = str(Path(__file__).resolve().parents[4] / "apps" / "backend" / "src")
    if backend_src not in sys.path:
        sys.path.insert(0, backend_src)
    from goalx_backend.evaluation.multiple_testing import bh_adjusted_p

    return bh_adjusted_p(pairs)
