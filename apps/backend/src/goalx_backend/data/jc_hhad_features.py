"""
JC hhad 收盘定价特征面（feature-mining 票 36，E-67；prereg-33 冻结件）。

票 33 载体判定改判候选（「JC 结算线收盘定价水平」=+0.0466 nats 条件
增量，源特异经判别臂）的变现检验通道：三特征（prereg 字面）——

- ① ``jc_hhad_cover`` = q_h/(q_h+q_a) 覆盖概率（票 33 同式：三向简单
  归一后剔平局二值侧）；
- ② ``jc_hhad_line`` = JC 让球线整数（末笔所在线，整数性为资格条件）；
- ③ ``jc_hhad_qh/qd/qa`` = JC hhad 收盘三向概率（去水=简单归一，
  E-27 主锚纪律，票 23 §5 JC 基线同式）。

**PIT（prereg：PIT=各自盘前末笔，决策时点可得）**：特征源 = JC 银层
``jc_sp_change_event``（playtype='hhad'）中 ``published_at ≤ kickoff``
的末笔（(published_at, source_order) 序，票 23 同款决胜规则）；资格行
= 整数盘口 + 三价全 >1.0（票 33 ``_hhad_face`` 同滤）。机械断言：产出
行 ``as_of_ms ≤ kickoff_ms`` 违例即构建失败（gold ``_assert_no_lookahead``
同款防线，测试钉死）——恰开球放行（源侧收盘快照惯例，资格线 ≤ kickoff）。

**身份桥**：JC ``match_id`` → 源T ``sid`` 经研究库 ``jc_srct_identity``
（票 06 面，只读接入）。准入 = 票 33 主判面同滤：``status='linked'`` 且
``score_check`` 非 mismatch 且非 cancel 且 tier∈{tier1,tier2,tier4}
（tier3=分歧敏感性臂不入，票 23 §4）。同一 sid 被 JC 多场认领（改期
双挂，票 06 合法形态）时先剔弱认领（league_free / 非 strict，仍有强认领
时），再取盘前末笔 as_of 较晚者（真收盘状态），并列按 ``jc_match_id`` 升序
——确定性规则，审计计数可见，被丢弃的认领逐条留名。开球取 fixture_universe，
缺席的 sid（只在轻量赛程 day_catalog 的场）回退其 kickoff。

消费面=回测引擎 GBM 特征面（``backtest.BacktestParams.jc_features='on'``
，票 08 惯例：off=行为逐字节同旧；DC 对照臂不消费价格特征）。本模块
零写入（内存面），jc_sp_change_event SQL 归属 data（ADR-0008 属主）。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from goalx_backend.data import read_manifest
from goalx_backend.db import readonly_sqlite_uri
from goalx_backend.odds_math import normalized_implied

# 特征列名唯一落点（gbm_model.JC_GBM_FEATURES 同源引用；run params 记录）
JC_HHAD_FEATURE_KEYS: tuple[str, ...] = (
    "jc_hhad_cover",
    "jc_hhad_line",
    "jc_hhad_qh",
    "jc_hhad_qd",
    "jc_hhad_qa",
)
# 桥准入 tier（票 33 主判面同滤：tier3 分歧敏感性臂不入）
BRIDGE_TIERS: tuple[str, ...] = ("tier1", "tier2", "tier4")

#: 重复 sid 决胜被丢弃认领的留名上限（审计列表有界；总数另计）
DUP_SID_DROPPED_LIMIT = 50

DuckCon = duckdb.DuckDBPyConnection

_TICK_BATCH_ROWS = 200_000


@dataclass(frozen=True)
class JcTick:
    """银层 hhad 一笔事件（published_at 序中的原始行）。"""

    t_ms: int
    order: int
    odds_h: float | None
    odds_d: float | None
    odds_a: float | None
    goal_line: float | None


@dataclass(frozen=True)
class JcHhadClose:
    """一场的 JC hhad 盘前末笔三特征（五标量列 + PIT 时戳）。"""

    cover: float  # ① q_h/(q_h+q_a)（票 33 同式）
    line: float  # ② 末笔整数让球线
    qh: float  # ③ 三向去水（简单归一）
    qd: float
    qa: float
    as_of_ms: int  # 末笔 published_at（断言 ≤ kickoff）

    def flipped(self) -> JcHhadClose:
        """
        归一到规范 sid 方向（续修批 2）。

        JC 售向与源T 主客互倒时，H/A 概率与让球符号同时翻正，平局保持
        平；PIT 时戳不变。
        """
        denom = self.qh + self.qa
        return JcHhadClose(
            cover=self.qa / denom,
            line=-self.line,
            qh=self.qa,
            qd=self.qd,
            qa=self.qh,
            as_of_ms=self.as_of_ms,
        )

    def feature_dict(self) -> dict[str, float | None]:
        """五特征列平铺（GBM feature_row 直并；键=JC_HHAD_FEATURE_KEYS）。"""
        return {
            JC_HHAD_FEATURE_KEYS[0]: self.cover,
            JC_HHAD_FEATURE_KEYS[1]: self.line,
            JC_HHAD_FEATURE_KEYS[2]: self.qh,
            JC_HHAD_FEATURE_KEYS[3]: self.qd,
            JC_HHAD_FEATURE_KEYS[4]: self.qa,
        }


@dataclass(frozen=True)
class _QualifyingTick:
    """资格行收窄值（票 33 ``_hhad_face`` 同滤后的非空面）。"""

    t_ms: int
    order: int
    odds_h: float
    odds_d: float
    odds_a: float
    goal_line: float


def _qualifying(tick: JcTick, kickoff_ms: int) -> _QualifyingTick | None:
    """资格行（票 33 ``_hhad_face`` 同滤）：整数盘口+三价全 >1.0+盘前。"""
    oh, od, oa = tick.odds_h, tick.odds_d, tick.odds_a
    if oh is None or od is None or oa is None:
        return None
    if any(not math.isfinite(o) or o <= 1.0 for o in (oh, od, oa)):
        return None
    if tick.goal_line is None or not float(tick.goal_line).is_integer():
        return None
    if tick.t_ms > kickoff_ms:
        return None
    return _QualifyingTick(
        t_ms=tick.t_ms,
        order=tick.order,
        odds_h=oh,
        odds_d=od,
        odds_a=oa,
        goal_line=float(tick.goal_line),
    )


def hhad_close_from_events(
    ticks: list[JcTick], kickoff_ms: int
) -> tuple[JcHhadClose, int] | None:
    """
    一场 JC 事件袋 → 盘前末笔三特征。

    返回 (特征, 资格行数)；零资格行 None。末笔 = 资格行按
    (published_at, source_order) 升序末位（票 23 §5 末笔语义）。PIT 机械
    断言：末笔 as_of ≤ kickoff，违例即 AssertionError（防线，测试钉死）。
    """
    valid = sorted(
        (q for q in (_qualifying(t, kickoff_ms) for t in ticks) if q is not None),
        key=lambda q: (q.t_ms, q.order),
    )
    if not valid:
        return None
    last = valid[-1]
    if last.t_ms > kickoff_ms:
        raise AssertionError(
            f"JC hhad 特征 PIT 违例：as_of={last.t_ms} > kickoff={kickoff_ms}"
        )
    qh, qd, qa = normalized_implied((last.odds_h, last.odds_d, last.odds_a))
    denom = qh + qa
    return (
        JcHhadClose(
            cover=qh / denom,
            line=last.goal_line,
            qh=qh,
            qd=qd,
            qa=qa,
            as_of_ms=last.t_ms,
        ),
        len(valid),
    )


def load_hhad_ticks(duck_con: DuckCon) -> dict[str, list[JcTick]]:
    """银层 hhad 事件 → match_id 行袋（(published_at, source_order) 升序）。"""
    out: dict[str, list[JcTick]] = {}
    cur = duck_con.execute(
        """
        SELECT match_id, epoch_ms(published_at), source_order,
               odds_h, odds_d, odds_a, goal_line
        FROM jc_sp_change_event
        WHERE playtype = 'hhad'
        ORDER BY match_id, epoch_ms(published_at), source_order
        """
    )
    while True:
        batch = cur.fetchmany(_TICK_BATCH_ROWS)
        if not batch:
            break
        for mid, t_ms, order, oh, od, oa, gl in batch:
            if t_ms is None:
                continue
            out.setdefault(str(mid), []).append(
                JcTick(int(t_ms), int(order), oh, od, oa, gl)
            )
    return out


_FIXTURE_KICKOFF_SQL = """
SELECT sid, epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai')
FROM fixture_universe
WHERE kickoff IS NOT NULL
"""
#: 轻量赛程回退（同站点墙钟口径）：只为传入的 sid 取，不整表进内存
_CATALOG_KICKOFF_SQL = """
SELECT sid, epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai')
FROM day_catalog
WHERE kickoff IS NOT NULL AND sid IN (SELECT unnest(?))
"""


def load_kickoffs(
    duck_con: DuckCon, *, fallback_sids: Iterable[str] = ()
) -> dict[str, int]:
    """
    开球北京墙钟 ms（sid → ms）：fixture_universe 优先（票 23 同式）。

    ``fallback_sids`` 里在深度赛程取不到开球的 sid 回退轻量赛程
    ``day_catalog`` 的 kickoff（同一连接、同一墙钟口径）——杯赛决赛中立场
    等只在轻量赛程的场由此能进面；PIT 断言（as_of ≤ kickoff）对回退场
    同样生效。轻量赛程视图缺席（未建/夹具）时不回退。
    """
    kickoffs = {
        str(r[0]): int(r[1]) for r in duck_con.execute(_FIXTURE_KICKOFF_SQL).fetchall()
    }
    missing = sorted(set(fallback_sids) - kickoffs.keys())
    if not missing:
        return kickoffs
    try:
        extra = duck_con.execute(_CATALOG_KICKOFF_SQL, [missing]).fetchall()
    except duckdb.CatalogException:
        return kickoffs
    for sid, t_ms in extra:
        kickoffs.setdefault(str(sid), int(t_ms))
    return kickoffs


def load_bridge_links(bridge_path: Path) -> tuple[dict[str, str], dict[str, int]]:
    """
    目录严格准入链接（批 5 版本化读口切换，只读研究库）：match_id → sid。

    v1 桥（``jc_srct_identity``）冻结退役（last_build 2026-11-15 面保留
    不再重建）；读口切 ``jc_srct_catalog``（全联赛身份面）。准入=目录
    strict 闸 + 票 33 主判面同滤：linked ∧ 非 mismatch/unsettled（批 2
    终态闸——赛中截面不入 gold/replay 标签面）∧ 非 cancel ∧ tier1·2·4
    （tier3 单侧推导不入）∧ **strict=1**（tier4/league_free 派生链须
    结算比分佐证，批 1 语义）；审计计数含各排除分支。
    """
    links, _swapped, _weak, audit = load_bridge_claims(bridge_path)
    return links, audit


#: 目录已链行（准入面读的就是这一组；摘要与 ``_read_bridge_rows`` 同一筛选）
_BRIDGE_LINKED_SQL = (
    "SELECT jc_match_id, sid, tier, score_check, strict, meta, method"
    " FROM jc_srct_catalog WHERE status = 'linked'"
)


def bridge_rows_digest(bridge_path: Path) -> tuple[int, str]:
    """
    目录已链行的逻辑摘要 (行数, sha256)——HHAD Gold 实际读入的身份面版本。

    单独一个只读读事务；构建前取一次、写盘前复核一次，两次不同=构建期间目录
    被重建（:mod:`goalx_backend.data.read_manifest`）。行序按 jc_match_id 定，
    同一版目录必同摘要。
    """
    conn = sqlite3.connect(readonly_sqlite_uri(bridge_path), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")
        return read_manifest.rows_digest(
            conn, f"{_BRIDGE_LINKED_SQL} ORDER BY jc_match_id"
        )
    finally:
        conn.close()


def _read_bridge_rows(
    bridge_path: Path, *, allowed_sids: frozenset[str] | None = None
) -> tuple[list[sqlite3.Row], set[str]]:
    """
    同一连接、同一读事务内读目录的已链行与换向集。

    分两个连接读，目录在两次读之间重建提交时，行会被纳入而不翻、或被翻而
    刚失去标记——准入集与换向集必须出自同一份快照。
    """
    conn = sqlite3.connect(readonly_sqlite_uri(bridge_path), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")
        clause = (
            " AND sid IN (SELECT value FROM json_each(?))"
            if allowed_sids is not None
            else ""
        )
        params = (json.dumps(sorted(allowed_sids)),) if allowed_sids is not None else ()
        rows = conn.execute(_BRIDGE_LINKED_SQL + clause, params).fetchall()
        swapped = {
            str(row[0])
            for row in conn.execute(
                """
                SELECT jc_match_id FROM jc_srct_catalog
                WHERE status='linked'
                  AND (? IS NULL OR sid IN (SELECT value FROM json_each(?)))
                  AND json_extract(meta, '$.orientation_swap')=1
            """,
                (params * 2 if params else (None, None)),
            )
        }
    finally:
        conn.close()
    return rows, swapped


def load_bridge_sets(
    bridge_path: Path,
    *,
    allowed_sids: frozenset[str] | None = None,
) -> tuple[dict[str, str], set[str], dict[str, int]]:
    """目录准入链、换向集与审计计数（同一快照；不带弱认领集的旧形状）。"""
    rows, swapped = _read_bridge_rows(bridge_path, allowed_sids=allowed_sids)
    links, _weak, audit = _admit_bridge_rows(rows)
    return links, swapped, audit


def load_bridge_claims(
    bridge_path: Path,
) -> tuple[dict[str, str], set[str], frozenset[str], dict[str, int]]:
    """
    目录准入链、换向集、弱认领集与审计计数（同一快照；HHAD 面构建用）。

    弱认领=准入链里 ``meta.league_free``（跨赛事兜底）或 strict=0（只可能是
    人工裁决链）的官方 ID——重复 sid 决胜时先于 as_of 比较被剔。
    """
    rows, swapped = _read_bridge_rows(bridge_path)
    links, weak, audit = _admit_bridge_rows(rows)
    return links, swapped, weak, audit


def _note_weak(weak: set[str], mid: str, r: sqlite3.Row, meta: dict[str, Any]) -> None:
    """弱认领登记：league_free 或 strict=0（同 sid 决胜时先于 as_of 被剔）。"""
    if meta.get("league_free") or not int(r["strict"] or 0):
        weak.add(mid)


def _admit_bridge_rows(
    rows: Sequence[sqlite3.Row],
) -> tuple[dict[str, str], frozenset[str], dict[str, int]]:
    """准入判定：目录行 → (准入链, 弱认领集, 各排除分支的审计计数)。"""
    audit: dict[str, int] = {
        "bridge_linked": 0,
        "bridge_mismatch": 0,
        "bridge_unsettled": 0,
        "bridge_cancel": 0,
        "bridge_tier3_excluded": 0,
        "bridge_strict_excluded": 0,
        "bridge_included": 0,
        "bridge_orientation_unknown": 0,
    }
    links: dict[str, str] = {}
    weak: set[str] = set()
    for r in rows:
        audit["bridge_linked"] += 1
        manual = str(r["method"]) == "manual_adjudicated"
        meta = json.loads(str(r["meta"]) or "{}")
        if meta.get("orientation_unknown"):
            # 主客方向无法由球队身份判定 → 从依赖方向的模型输入隔离
            audit["bridge_orientation_unknown"] += 1
            continue
        if int(meta.get("is_cancel", 0) or 0):
            audit["bridge_cancel"] += 1
            continue
        if manual:
            # 人工裁决恒可（spec §一「尊重人工覆盖」）：盖过 mismatch/
            # unsettled/strict/岁组排除——裁定的就是这些分歧本身
            audit["bridge_included"] += 1
            mid = str(r["jc_match_id"])
            links[mid] = str(r["sid"])
            _note_weak(weak, mid, r, meta)
            continue
        if r["score_check"] == "mismatch":
            audit["bridge_mismatch"] += 1
            continue
        if r["score_check"] == "unsettled":
            audit["bridge_unsettled"] += 1
            continue
        tier = str(r["tier"])
        if tier not in BRIDGE_TIERS:
            audit["bridge_tier3_excluded"] += 1
            continue
        if not int(r["strict"] or 0):
            audit["bridge_strict_excluded"] += 1
            continue
        audit["bridge_included"] += 1
        mid = str(r["jc_match_id"])
        links[mid] = str(r["sid"])
        _note_weak(weak, mid, r, meta)
    return links, frozenset(weak), audit


def load_bridge_swapped(bridge_path: Path) -> set[str]:
    """售向与规范 sid 主客互倒的 JC match_id 集（``meta.orientation_swap``）。"""
    return _read_bridge_rows(bridge_path)[1]


#: 重复 sid 决胜的丢弃原因（审计 ``dup_sid_dropped`` 条目的 reason）
DROP_WEAK_CLAIM = "weak_claim"
DROP_NOT_LATEST = "not_latest"


def _resolve_duplicate_sid(
    candidates: list[tuple[str, JcHhadClose]],
    weak: frozenset[str] = frozenset(),
) -> tuple[str, JcHhadClose, list[tuple[str, str]]]:
    """
    同 sid 多 JC 场决胜：取 as_of 较晚者，并列 jc_match_id 升序。

    先剔弱认领（``weak``：league_free / 非 strict）——仍有强认领时弱认领
    不参与比较（它们与强认领抢同一 sid，多半是跨赛事兜底挂错了场，如
    杯赛 ID 挂到同比分的联赛场）；全是弱认领时照旧比 as_of。返回
    (胜出 mid, 特征, 被丢弃的 (mid, 原因) 列表——按 mid 升序)。
    """
    strong = [kv for kv in candidates if kv[0] not in weak]
    prefer_strong = bool(strong)
    pool = strong if prefer_strong else candidates
    latest = max(close.as_of_ms for _, close in pool)
    winner_mid = min(kv[0] for kv in pool if kv[1].as_of_ms == latest)
    dropped = sorted(
        (
            mid,
            DROP_WEAK_CLAIM if prefer_strong and mid in weak else DROP_NOT_LATEST,
        )
        for mid, _ in candidates
        if mid != winner_mid
    )
    close_by_mid = dict(candidates)
    return winner_mid, close_by_mid[winner_mid], dropped


def _record_dropped(
    sid: str, dropped_here: list[tuple[str, str]], dropped: list[dict[str, str]]
) -> int:
    """被丢弃认领留名（列表有界，先到先留；总数不截断）；返回本 sid 的丢弃数。"""
    for mid, reason in dropped_here:
        if len(dropped) < DUP_SID_DROPPED_LIMIT:
            dropped.append({"sid": sid, "jc_match_id": mid, "reason": reason})
    return len(dropped_here)


def build_jc_hhad_face(
    duck_con: DuckCon, bridge_path: Path
) -> tuple[dict[str, JcHhadClose], dict[str, Any]]:
    """
    全量面：sid → 盘前末笔三特征 + 覆盖账。

    逐场机械 PIT 断言（as_of ≤ kickoff，违例炸构建）+ 末 sweep 复核；
    确定性：输入行序固定（SQL ORDER BY），同输入同面（digest 一致，
    票 33 faces 双跑同款纪律）。mid 维度见 ``build_jc_hhad_face_full``
    （hhad-impl I-03 gold 接线用）。
    """
    face, _, audit = build_jc_hhad_face_full(duck_con, bridge_path)
    return face, audit


def build_jc_hhad_face_full(
    duck_con: DuckCon, bridge_path: Path
) -> tuple[dict[str, JcHhadClose], dict[str, str], dict[str, Any]]:
    """
    全量面超集：face + 逐 sid 的决胜 JC match_id（gold 接线挂 singleList 旗用）。

    决胜 mid 与 face 同源同规则（重复 sid 先剔弱认领，再取 as_of 较晚者，
    并列 ``jc_match_id`` 升序）——旗与特征不脱钩。主客方向归一在决胜前
    逐链完成（``meta.orientation_swap`` 的链 H/A 与让球符号同翻）。审计另带
    ``dup_sid_dropped_total`` 与有界的 ``dup_sid_dropped``（被丢弃的
    (sid, jc_match_id, 原因)，最多 ``DUP_SID_DROPPED_LIMIT`` 条）。
    """
    links, swapped, weak, counts = load_bridge_claims(bridge_path)
    kickoffs = load_kickoffs(duck_con, fallback_sids=links.values())
    ticks_by_mid = load_hhad_ticks(duck_con)
    audit: dict[str, Any] = dict(counts)
    audit |= {
        "kickoffs": len(kickoffs),
        "hhad_match_ids": len(ticks_by_mid),
        "bridge_no_events": 0,
        "no_valid_tick": 0,
        "kickoff_absent": 0,
        "dup_sid_resolved": 0,
        "orientation_flips": 0,
    }
    by_sid: dict[str, list[tuple[str, JcHhadClose]]] = {}
    for mid, sid in links.items():
        raw = ticks_by_mid.get(mid)
        if not raw:
            audit["bridge_no_events"] += 1
            continue
        kickoff_ms = kickoffs.get(sid)
        if kickoff_ms is None:
            audit["kickoff_absent"] += 1
            continue
        built = hhad_close_from_events(raw, kickoff_ms)
        if built is None:
            audit["no_valid_tick"] += 1
            continue
        close, n_valid = built
        if mid in swapped:  # 售向与规范 sid 互倒 → 归一到 sid 方向
            close = close.flipped()
            audit["orientation_flips"] += 1
        audit.setdefault("valid_ticks_total", 0)
        audit["valid_ticks_total"] += n_valid
        by_sid.setdefault(sid, []).append((mid, close))
    face: dict[str, JcHhadClose] = {}
    mid_of_sid: dict[str, str] = {}
    dropped_total = 0
    dropped: list[dict[str, str]] = []
    for sid, candidates in sorted(by_sid.items()):
        dropped_here: list[tuple[str, str]] = []
        if len(candidates) == 1:
            mid, close = candidates[0]
        else:
            audit["dup_sid_resolved"] += 1
            mid, close, dropped_here = _resolve_duplicate_sid(candidates, weak)
        kickoff_ms = kickoffs[sid]
        if close.as_of_ms > kickoff_ms:  # 末 sweep 复核（防线双保险）
            raise AssertionError(
                f"JC hhad 面 PIT 违例：sid={sid} as_of={close.as_of_ms}"
                + f" > kickoff={kickoff_ms}"
            )
        face[sid] = close
        mid_of_sid[sid] = mid
        dropped_total += _record_dropped(sid, dropped_here, dropped)
    audit["dup_sid_dropped_total"] = dropped_total
    audit["dup_sid_dropped"] = dropped
    audit["face_size"] = len(face)
    audit["face_pit_violations"] = 0  # 违例即炸，到这必为 0（占位入账）
    return face, mid_of_sid, audit


def face_digest(face: dict[str, JcHhadClose]) -> str:
    """面内容摘要（sid 排序 + 列规范 JSON；双跑确定性对勘用，票 33 同款）。"""
    rows = [
        {"sid": sid, **close.feature_dict(), "as_of_ms": close.as_of_ms}
        for sid, close in sorted(face.items())
    ]
    canon = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def face_rows(face: dict[str, JcHhadClose]) -> list[dict[str, Any]]:
    """面 → 行集（parquet 持久化用；定序=sid 升序）。"""
    return [
        {"sid": sid, **close.feature_dict(), "as_of_ms": close.as_of_ms}
        for sid, close in sorted(face.items())
    ]
