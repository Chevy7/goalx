"""
E-69 候选集与决策时钟修复件（edge-correct 票 01，2026-11-18）。

被修对象=真实 SP 历史支付回放（edge-iterate 票 10/04）的三层实现错误，
修复判据=板 spec 裁 1 冻结的五条不变性门（回归门=本模块单测，断言面
「输入变换 → 输出集合不变」）：

- **赛果替换不变性（门 1）**：AH 二值目标的标签过滤（push 行
  ``settle_binary→None`` 即删）不得迁移进 JC 出票候选——``ah_face_row``
  的 ``keep_push=True``（缺省）走盘比分行保留（``outcome=None`` 哨兵：
  永不入训练流、仅入预测/候选面）；``keep_push=False`` 为已废止旧语义，
  仅存于回归对照。
- **决策时刻冻结（门 3）+ 前缀不变性（门 2）**：人裁 2026-11-18——
  决策时刻=固定截止时刻（JC 停售锚；票 47 先例 ``probe_sale_stops``：
  决策锚=竞彩停售非开球），不得取「事后最后一条变价」。``sale_stop_ms``
  为 kickoff 的纯函数（墙钟两形态：晚间场临场停售提前量、凌晨场前夜
  日终停售）；一切价格/特征/资格/停售状态截断到 ``t_dec``，SP=≤t_dec
  末笔（``sp_tick_at_or_before``）；配腿资格只看构造窗与 ≤t_dec 数据
  （旧「此后无更新 ⇒ 停售」臆断废止）。
- **可购性未识别=双报（门 4）**：人裁 2026-11-18——无实际销售状态证据
  （``sale_statuses`` 观测族）的行标 ``unidentified``，不得默认停售/在售；
  主读数剔除、伴随面单列（``split_by_purchasability``）。证据按
  (mid, market_code) 市场维取数（``market_purchasability_at``）：hhad 主腿
  /had 配腿各取本玩法观测，跨玩法状态不串味；同 timestamp 判别态冲突 ⇒
  unidentified（显式并列规则，非字典序决胜）。
- **特征可得时间 ≤ t_dec 逐行证明（门 5）**：面行携带
  ``feature_time_ms``（消费事件时戳上界），决策行经
  ``partition_time_proven`` 逐行证明或标注排除。

墙钟考据（票 09/票 47）：销售日窗≈北京 11:30–22:00（产品
``data/fixtures.py`` 缺省界同源）；晚间场临场停售提前量 ≤1h（probe 166
行显式停售最小档）；凌晨跨日场=前夜日终下架。纯函数零 SQL/IO（数据
装配在研究脚本层）；数值件=``odds_sequence``（票 23 同源）。
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from itertools import pairwise
from typing import Any

import numpy as np

from goalx_backend.evaluation import odds_sequence as osq

BEIJING = timezone(timedelta(hours=8))

#: 销售日起售界（票 09 考据 ~11:30；fixtures.SALE_WINDOW_DEFAULT_OPEN 同源值）
SALE_DAY_OPEN = time(11, 30)
#: 销售日收市界（票 09 考据 ~22:00；fixtures.SALE_WINDOW_DEFAULT_CLOSE 同源值）
SALE_DAY_CLOSE = time(22, 0)
#: 晚间场临场停售提前量（票 09 probe：显式停售提前量最小档 ≤1h）
INPLAY_LEAD_MS = 3_600_000

_DAY_MS = 86_400_000
#: 收盘书门槛（票 23 基线 ≥5 有效书同值）
_MIN_CLOSE_BOOKS = 5
#: 中位线群匹配容差
_LINE_TOL = 1e-9
#: hhad 面最少合格变价数（票 23 ``_hhad_face`` 同值）
_MIN_VALID_TICKS = 2

#: 可购性状态（门 4）：实际销售状态证据驱动的三分
type PurchasabilityState = str
#: 证据观测行 (observed_ms, state)——state ∈ {on_sale, stopped,
#: not_on_sale, unknown}（产品 sale_statuses CHECK 值域）
type SaleObservation = tuple[int, str]
#: had 事件行 (t_ms, order, odds_h, odds_d, odds_a)——升序
type HadTick = tuple[int, int, float, float, float]
#: hhad 事件行 (t_ms, order, odds_h, odds_d, odds_a, goal_line)——升序
type HhadTick = tuple[int, int, float | None, float | None, float | None, float | None]
#: AH/OU 事件行 (t_ms, book, line, home_water, away_water)——升序
type AhEvent = tuple[int, str, float, float, float]

_HAD_CELLS = ("h", "d", "a")


def sale_day_of(kickoff_ms: int) -> date:
    """Kickoff 所属销售日（北京墙钟 <起售界 ⇒ 前一自然日=凌晨场前夜销售）。"""
    wall = datetime.fromtimestamp(kickoff_ms / 1000, tz=BEIJING)
    if wall.time() >= SALE_DAY_OPEN:
        return wall.date()
    return wall.date() - timedelta(days=1)


def sale_stop_ms(kickoff_ms: int) -> int:
    """
    固定停售锚 t_stop（kickoff 的纯函数；票 47 先例=决策锚）。

    = min(开球 − 临场提前量, 销售日 22:00 收市)。两形态（票 47 设计）：
    晚间场（同销售日开球）取开球−1h；跨收市/凌晨场取前夜 22:00 日终。
    本锚 ≤ 名义收市与开球−1h（名义界）；实际逐场停售时点以销售状态证据
    层判定（门 4 purchasability_at）——不声明与实际停售的恒不等关系
    （个别场可先于名义锚停售）。
    """
    sale_day = sale_day_of(kickoff_ms)
    close_ms = int(
        datetime.combine(sale_day, SALE_DAY_CLOSE, tzinfo=BEIJING).timestamp() * 1000
    )
    return min(kickoff_ms - INPLAY_LEAD_MS, close_ms)


def sp_tick_at_or_before(
    ticks: Sequence[tuple[int, Any]], t_ms: int
) -> tuple[int, Any] | None:
    """≤t_ms 的末笔（SP=≤t_stop 末笔；前缀不变：未来记录天然不可见）。"""
    times = [tk[0] for tk in ticks]
    i = bisect.bisect_right(times, t_ms) - 1
    if i < 0:
        return None
    return ticks[i]


def _norm_hhad_tick(
    tk: HhadTick,
) -> tuple[int, int, float, float, float, float] | None:
    """合格变价（票 23 ``_hhad_face`` 同滤）：整数线+三价全有效 >1.0。"""
    t, order, oh, od, oa, goal_line = tk
    if goal_line is None or oh is None or od is None or oa is None:
        return None
    prices = (float(oh), float(od), float(oa))
    if any(not math.isfinite(o) or o <= 1.0 for o in prices):
        return None
    if not float(goal_line).is_integer():
        return None
    return t, order, prices[0], prices[1], prices[2], float(goal_line)


def ah_face_row(
    fixture: Mapping[str, Any],
    events: Sequence[AhEvent],
    *,
    as_of_ms: int | None = None,
    keep_push: bool = True,
) -> dict[str, Any] | None:
    """
    源T AH 面·单场行（票 23 ``build_face_ah_ou`` flush 的 as-of 重制）。

    与冻结件唯一差异族：①事件按 ``as_of_ms``（缺省=不早于开球的全部
    盘前事件）截断——决策时钟口径；②``keep_push=True``（缺省）走盘行
    保留 ``outcome=None``（门 1：标签过滤不迁移进候选），False=已废止
    旧语义（push 删行，仅存回归对照）。行不构造（返回 None）当且仅当
    赛前数据可得性不足（无事件 / 收盘书 <5）——与比分无关。
    """
    kickoff_ms = int(fixture["kickoff_ms"])
    cap = kickoff_ms if as_of_ms is None else min(as_of_ms, kickoff_ms)
    usable = [e for e in events if e[0] <= cap]
    if not usable:
        return None
    close_by_book: dict[str, tuple[float, float, float]] = {}
    for _t, book, line, hw, aw in usable:  # 升序=末笔胜出
        close_by_book[book] = (float(line), float(hw), float(aw))
    if len(close_by_book) < _MIN_CLOSE_BOOKS:
        return None
    closes = list(close_by_book.values())  # (line, hw, aw) 每书收盘
    book_lines = [c[0] for c in closes]
    med_line = float(np.median(book_lines))
    at_line = [c for c in closes if abs(c[0] - med_line) < _LINE_TOL]
    if not at_line:  # 偶数书中位半阶点：最近线书群（tie 取浅线；票 23 同款）
        deeper = [ln for ln in book_lines if ln > med_line]
        shallower = [ln for ln in book_lines if ln < med_line]
        nearest = min(deeper) if deeper else max(shallower)
        at_line = [c for c in closes if abs(c[0] - nearest) < _LINE_TOL]
    p_side = osq.devig2_hk(
        float(np.median([c[1] for c in at_line])),
        float(np.median([c[2] for c in at_line])),
    )[0]
    hg, ag = int(fixture["home_goals"]), int(fixture["away_goals"])
    outcome = osq.settle_binary(hg - ag, med_line)
    if outcome is None and not keep_push:
        return None  # 旧语义（已废止）：走盘删行——结果依赖，仅回归对照存续
    track = osq.build_median_track([(t, b, ln) for t, b, ln, _, _ in usable])
    centroid, iqr = osq.density_features(
        [(t - kickoff_ms) / _DAY_MS for t, *_ in usable]
    )
    row: dict[str, Any] = {
        "sid": str(fixture["sid"]),
        "league": str(fixture["league"]),
        "season": str(fixture["season"]),
        "kickoff_ms": kickoff_ms,
        "tier": None,
        "outcome": outcome,
        "q_side": min(max(p_side, 1e-6), 1 - 1e-6),
        "close_line": med_line,
        "dens_centroid": centroid,
        "dens_iqr": iqr,
        "feature_time_ms": max(t for t, *_ in usable),
        "n_close_books": len(close_by_book),
    }
    row.update(_morphology(track, kickoff_ms, "l"))
    row.update(_anchors(track, kickoff_ms, "l"))
    return row


def _morphology(
    track: Sequence[tuple[int, float]], kickoff_ms: int, prefix: str
) -> dict[str, float | None]:
    """单轨道形态件（票 23 ``_morphology_features`` 同式）。"""
    feats: dict[str, float | None] = {}
    s1, s2, s3 = osq.slopes_from_anchors(list(track), kickoff_ms)
    (
        feats[f"{prefix}_slope_1"],
        feats[f"{prefix}_slope_2"],
        feats[f"{prefix}_slope_3"],
    ) = (
        s1,
        s2,
        s3,
    )
    for wi, (start, end) in enumerate(osq.WINDOWS_MS, start=1):
        series = osq.window_series(list(track), kickoff_ms + start, kickoff_ms + end)
        feats[f"{prefix}_tv_{wi}"] = osq.total_variation(series)
        feats[f"{prefix}_turn_{wi}"] = float(osq.turn_count(series))
    return feats


def _anchors(
    track: Sequence[tuple[int, float]], kickoff_ms: int, prefix: str
) -> dict[str, float | None]:
    """轨道锚表列（票 23 ``_anchor_columns`` 同式；值+观测时刻）。"""
    out: dict[str, float | None] = {}
    names = ("10d", "72h", "24h", "close")
    for name, off in zip(names, osq.ANCHOR_BOUNDARIES_MS, strict=True):
        boundary = kickoff_ms + off
        out[f"{prefix}_a_{name}"] = osq.anchor_value(list(track), boundary)
        out[f"{prefix}_at_{name}"] = max(
            (t for t, _ in track if t <= boundary), default=None
        )
    return out


def hhad_face_row(
    fixture: Mapping[str, Any],
    ticks: Sequence[HhadTick],
    *,
    jc_match_id: str = "",
    tier: str = "",
    as_of_ms: int | None = None,
) -> dict[str, Any] | None:
    """
    JC hhad 面·单场行（票 23 ``_hhad_face`` 的 as-of 重制）。

    合格变价=整数线+三价全 >1.0+``t ≤ as_of``（缺省截到开球）；<2 笔
    合格 ⇒ None（赛前可得性）。SP=末笔原始三价（``o_h/o_d/o_a``，
    决策时点可购价）；z2 特征（线迁移/两端水位漂移）按同一截断面计算。
    ``outcome`` 为 JC 整数线三向（0/1/2；1=让球平格）——标签层映射由
    legs 构造处理。
    """
    kickoff_ms = int(fixture["kickoff_ms"])
    cap = kickoff_ms if as_of_ms is None else min(as_of_ms, kickoff_ms)
    valid = [
        n
        for n in (_norm_hhad_tick(tk) for tk in ticks if tk[0] <= cap)
        if n is not None
    ]
    if len(valid) < _MIN_VALID_TICKS:
        return None
    migrations = sum(1 for a, b in pairwise(valid) if a[5] != b[5])
    last = valid[-1]
    q = osq.devig3(float(last[2]), float(last[3]), float(last[4]))
    qs = osq.shin_probs((float(last[2]), float(last[3]), float(last[4])))
    line = float(last[5])
    hg, ag = int(fixture["home_goals"]), int(fixture["away_goals"])
    return {
        "sid": str(fixture["sid"]),
        "jc_match_id": jc_match_id,
        "tier": tier,
        "league": str(fixture["league"]),
        "season": str(fixture["season"]),
        "kickoff_ms": kickoff_ms,
        "outcome": osq.outcome_hhad(hg, ag, line),
        "q_h": q[0],
        "q_d": q[1],
        "q_a": q[2],
        "qs_h": qs[0],
        "qs_d": qs[1],
        "qs_a": qs[2],
        "o_h": float(last[2]),
        "o_d": float(last[3]),
        "o_a": float(last[4]),
        "last_line": line,
        "line_migrations": float(migrations),
        "dw_h": float(last[2]) - float(valid[0][2]),
        "dw_a": float(last[4]) - float(valid[0][4]),
        "sp_time_ms": int(last[0]),
        "feature_time_ms": int(last[0]),
    }


def candidate_keys(
    s1_rows: Sequence[Mapping[str, Any]],
    s2_rows: Sequence[Mapping[str, Any]],
    *,
    tiers: Sequence[str] | None = None,
) -> frozenset[tuple[str, str]]:
    """
    候选比赛集合（(sid, jc_match_id) 对键；s1∩s2 联接+tier 滤）。

    门 1 断言面：输入变换=仅换最终比分 → 集合不变（``ah_face_row``
    keep_push 缺省语义下联接成员资格=纯赛前数据条件）。
    """
    s1_sids = {str(r["sid"]) for r in s1_rows}
    keys: set[tuple[str, str]] = set()
    for r in s2_rows:
        if tiers is not None and str(r.get("tier", "")) not in tiers:
            continue
        sid = str(r["sid"])
        if sid in s1_sids:
            keys.add((sid, str(r["jc_match_id"])))
    return frozenset(keys)


def decision_snapshot(
    fixture: Mapping[str, Any], hhad_ticks: Sequence[HhadTick]
) -> dict[str, Any]:
    """
    单场决策快照（门 3 断言面：冻结时刻+全量截断的一致打包）。

    t_dec=``sale_stop_ms``（纯于 kickoff）；SP=≤t_dec 末笔合格变价；
    ``inputs_time_max_ms``=本场全部消费时戳上界（逐行证明件，恒 ≤ t_dec
    ——无 SP 时=0 表示「无任何 ≤t_dec 消费」）。前缀不变性：追加未来
    hhad 记录不改写本快照任何字段。
    """
    kickoff_ms = int(fixture["kickoff_ms"])
    t_dec = sale_stop_ms(kickoff_ms)
    valid = [
        n
        for n in (_norm_hhad_tick(tk) for tk in hhad_ticks if tk[0] <= t_dec)
        if n is not None
    ]
    if not valid:
        return {
            "sid": str(fixture["sid"]),
            "t_dec_ms": t_dec,
            "sp": None,
            "inputs_time_max_ms": 0,
        }
    last = valid[-1]
    q = osq.devig3(float(last[2]), float(last[3]), float(last[4]))
    return {
        "sid": str(fixture["sid"]),
        "t_dec_ms": t_dec,
        "sp": {
            "t_ms": int(last[0]),
            "o_h": float(last[2]),
            "o_d": float(last[3]),
            "o_a": float(last[4]),
            "line": float(last[5]),
            "q_h": q[0],
            "q_d": q[1],
            "q_a": q[2],
        },
        "inputs_time_max_ms": int(last[0]),
    }


def pair_leg(
    day_index: Mapping[str, Sequence[str]],
    had: Mapping[str, Sequence[HadTick]],
    stops: Mapping[str, int],
    day: str,
    t_dec: int,
    own_mid: str,
) -> tuple[str, str, float, float] | None:
    """
    机械配腿（C5 结构保留；时钟修复版）。

    候选=同北京开球日、非同场、**构造停售锚 ≥ t_dec**（配腿在其停售
    前仍售）且有 ≤t_dec 合格 had 三价的 JC 场；定价=≤t_dec 末笔三价
    简单归一的最大格。并列决胜=归一概率大者，再并列 (match_id, 格序
    h<d<a) 字典序最小（票 10 C5 同款）。与旧实现的差异=资格不读「此
    后有无更新」（前缀反例根因），只读构造窗与 ≤t_dec 数据。
    """
    best: tuple[float, str, int, float, str] | None = None
    for mid in day_index.get(day, ()):
        if mid == own_mid:
            continue
        if stops.get(mid, -1) < t_dec:
            continue  # 构造窗：配腿停售锚早于决策时点 ⇒ 不在售（非臆断）
        ticks = had.get(mid, ())
        times = [tk[0] for tk in ticks]
        i = bisect.bisect_right(times, t_dec) - 1
        if i < 0:
            continue
        _, _, oh, od, oa = ticks[i]
        prices = (float(oh), float(od), float(oa))
        if any(not math.isfinite(o) or o <= 1.0 for o in prices):
            continue
        inv = tuple(1.0 / o for o in prices)
        s = sum(inv)
        for ci, cell in enumerate(_HAD_CELLS):
            cand = (inv[ci] / s, mid, ci, prices[ci], cell)
            if best is None or (-cand[0], cand[1], cand[2]) < (
                -best[0],
                best[1],
                best[2],
            ):
                best = cand
    if best is None:
        return None
    qc, mid, _ci, odds, cell = best
    return mid, cell, odds, qc


def purchasability_at(
    observations: Sequence[SaleObservation], t_ms: int
) -> PurchasabilityState:
    """
    可购性分类（门 4）：实际销售状态证据驱动，不默认停售/在售。

    仅消费 ``observed_ms ≤ t_ms`` 的观测（未来观测不可见=前缀不变）；
    无 ≤t_ms 观测 ⇒ ``unidentified``。判读最晚时刻的观测群：判别态
    （on_sale/stopped）唯一 ⇒ ``evidenced_on_sale`` / ``evidenced_stopped``；
    **同 timestamp 判别态冲突**（on_sale 与 stopped 同刻并存）⇒
    ``unidentified``（显式并列规则：证据不明不升级——prereg「可购性
    证不出 ⇒ 记无法识别」；不按字典序决胜）；其余态
    （not_on_sale/unknown）无判别力 ⇒ ``unidentified``。
    """
    seen = [o for o in observations if o[0] <= t_ms]
    if not seen:
        return "unidentified"
    last_t = max(o[0] for o in seen)
    discriminative = {o[1] for o in seen if o[0] == last_t} & {
        "on_sale",
        "stopped",
    }
    if discriminative == {"on_sale"}:
        return "evidenced_on_sale"
    if discriminative == {"stopped"}:
        return "evidenced_stopped"
    return "unidentified"


def market_purchasability_at(
    evidence: Mapping[tuple[str, str], Sequence[SaleObservation]],
    mid: str,
    market_code: str,
    t_ms: int,
) -> PurchasabilityState:
    """
    门 4 市场维取数：从 ``(mid, market_code)`` 键证据表取本玩法观测再分类。

    销售状态按玩法独立：hhad 主腿/had 配腿各取本玩法行（F1 修复——
    crs/ttg 等其它玩法状态不串味）；比赛级 market_code IS NULL 行不作
    特定玩法证据；本玩法无观测 ⇒ ``unidentified``（不跨市场借证、
    不升级）。
    """
    return purchasability_at(evidence.get((mid, market_code), ()), t_ms)


def split_by_purchasability(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """
    双报拆分：主面=evidenced_on_sale；伴随面=unidentified；剔除=evidenced_stopped。

    人裁 2026-11-18：「可购性未识别」=双报（主读数剔除 + 伴随面单列其
    读数）——本函数即其拆分机。
    """
    main_face = [
        dict(r) for r in rows if r.get("purchasability") == "evidenced_on_sale"
    ]
    companion_face = [
        dict(r) for r in rows if r.get("purchasability") == "unidentified"
    ]
    dropped = [
        dict(r)
        for r in rows
        if r.get("purchasability") not in ("evidenced_on_sale", "unidentified")
    ]
    return main_face, companion_face, dropped


def partition_time_proven(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    门 5 拆分：``inputs_time_max_ms ≤ t_dec_ms`` 逐行证明，或标注排除。

    排除行携带 ``exclusion="feature_time_gt_t_dec"``（源T 部分报价/序列
    特征用到决策时点之后的问题行——修复管线中应恒为空：面构造层已按
    as_of 截断；本函数是消费端防线与逐行证明件）。
    """
    clean: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for r in rows:
        if int(r["inputs_time_max_ms"]) <= int(r["t_dec_ms"]):
            clean.append(dict(r))
        else:
            out = dict(r)
            out["exclusion"] = "feature_time_gt_t_dec"
            excluded.append(out)
    return clean, excluded
