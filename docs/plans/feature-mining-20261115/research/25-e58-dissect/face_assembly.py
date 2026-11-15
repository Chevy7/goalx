"""E-58 判读面装配（票 25；decade 两表 × 基线锚 × fixture 结果，全 sid join）。

A 臂锚=**开盘**（top-8 中位开盘去水；odds_change_event arg_min 自建读取，
备案 e58_common §1）；B 臂锚=**收盘**（book_close_alignment=E-55 同式）。
特征块：A 臂 W1/W2/W3=首读逐字（e58_common 复刻）；B 臂 B1/B3/B4 挂联赛
行、B5 挂 H-W3 主形态行、B2（分钟疲劳）另由 b_arm_face 装配（XI 供给面）。

join 键=sid（两面同源自 fixture_universe）；kickoff 跨钟面对账只作一致性
断言不作 join 键（tz 契约 §1 由 sid join+断言双满足）。
"""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e58_common import (  # noqa: E402
    DEV_SEASONS,
    EVAL_SEASON_MAX,
    TOP8_BOOK_NAMES,
    block_b1,
    block_b3,
    block_b4,
    block_b5,
    consensus_odds,
    devig_simple,
    next_strong,
    no_stakes,
    off_season_first,
    segment_of,
    shin_probs,
    short_rest,
)
from goalx_backend.data.close_alignment import _resolve_books  # noqa: E402

Row = dict[str, Any]

MARKET_1X2 = "1x2"


@dataclass(frozen=True)
class FaceRow:
    """判读面一行（多假设共池，特征块按假设取用；键域互不相交）。"""

    sid: str
    league: str
    season: str  # corpus season 键（窗口归属）
    kickoff: datetime  # 北京 naive（decade 面墙钟）
    stage: str
    outcome: int  # 0=主胜 1=平 2=客胜
    q: tuple[float, float, float]  # 主锚：中位去水（open 或 close）
    q_shin: tuple[float, float, float]  # Shin 敏感性臂
    n_books: int  # 共识书数（≥5 门槛已过）
    z: dict[str, float | None] = field(default_factory=dict)


@dataclass
class AssemblyAccount:
    """装配账（覆盖账原料；全程只计数不裁决）。"""

    universe_rows: int = 0
    season_excluded_2627: int = 0
    unsettled_dropped: int = 0
    no_consensus: int = 0
    context_missing: int = 0
    kickoff_tz_mismatch: int = 0
    league_rows_joined: int = 0
    scope_excluded: int = 0
    standings_null: int = 0
    rounds_missing: int = 0
    cup_rows_joined: int = 0
    hw3_nextlg_missing: int = 0
    hw3_phantom_rank: int = 0
    hw3_pairing_unsafe: int = 0
    w3_main_rows: int = 0
    w3_next_arm_rows: int = 0
    w2_cup_arm_rows: int = 0


def load_consensus_close(
    research: sqlite3.Connection, duck_con: duckdb.DuckDBPyConnection
) -> dict[str, tuple[tuple[float, float, float], tuple[float, float, float], int]]:
    """
    top-8 书收盘 → sid → (q_simple, q_shin, n_books)——E-55 load_consensus
    逐字（odds>1.0 全向筛+≥5 书门槛）。
    """
    resolved, unmatched = _resolve_books(duck_con, TOP8_BOOK_NAMES)
    if unmatched or len(resolved) != len(TOP8_BOOK_NAMES):
        raise RuntimeError(f"top-8 书解析不全：{unmatched}")
    ids = tuple(resolved.values())
    placeholders = ",".join("?" * len(ids))
    by_sid: dict[str, list[tuple[float, float, float]]] = {}
    for sid, h, d, a in research.execute(
        f"""
        SELECT sid, odds_home, odds_draw, odds_away FROM book_close_alignment
        WHERE bookmaker_id IN ({placeholders})
          AND odds_home > 1.0 AND odds_draw > 1.0 AND odds_away > 1.0
        """,  # noqa: S608 书集=模块常量解析（非用户输入）
        ids,
    ):
        by_sid.setdefault(str(sid), []).append((float(h), float(d), float(a)))
    out: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], int]] = {}
    for sid, triples in by_sid.items():
        med = consensus_odds(triples)
        if med is None:
            continue
        out[sid] = (devig_simple(*med), shin_probs(*med), len(triples))
    return out


def load_consensus_open(
    duck_con: duckdb.DuckDBPyConnection,
) -> tuple[
    dict[str, tuple[tuple[float, float, float], tuple[float, float, float], int]],
    dict[str, int],
]:
    """
    top-8 书开盘 → sid → (q_simple, q_shin, n_books)——读取实现自建
    （票面指令）：per (sid,book) 盘前**首个完整三元组**（arg_min 对偶，
    备案 e58_common §1）。资格线/口径=票 05 收盘件同线。

    返回 (共识, 账)——账含事件流供给计数（only counts）。
    """
    from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES  # noqa: PLC0415

    resolved, unmatched = _resolve_books(duck_con, TOP8_BOOK_NAMES)
    if unmatched or len(resolved) != len(TOP8_BOOK_NAMES):
        raise RuntimeError(f"top-8 书解析不全：{unmatched}")
    ids = list(resolved.values())
    league_list = ",".join("'" + n.replace("'", "") + "'" for n in CORPUS_SCOPE_LEAGUES)
    cur = duck_con.execute(
        f"""
        WITH scoped AS (
            SELECT sid, league, season,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kickoff_ms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL AND league IN ({league_list})
        ), opening AS (
            SELECT e.sid, e.bookmaker_id,
                   arg_min(
                       struct_pack(
                           h := e.odds_home, d := e.odds_draw, a := e.odds_away
                       ),
                       struct_pack(
                           t := epoch_ms(e.published_at), s := e.source_order
                       )
                   ) FILTER (
                       WHERE e.published_at IS NOT NULL
                         AND e.odds_home IS NOT NULL AND e.odds_draw IS NOT NULL
                         AND e.odds_away IS NOT NULL
                         AND epoch_ms(e.published_at) <= scoped.kickoff_ms
                   ) AS open_q
            FROM odds_change_event e
            JOIN scoped ON scoped.sid = e.sid
            WHERE e.market = ? AND e.bookmaker_id IN (
                SELECT unnest(?::VARCHAR[])
            )
            GROUP BY e.sid, e.bookmaker_id
        )
        SELECT sid, bookmaker_id, open_q FROM opening
        WHERE open_q IS NOT NULL
        ORDER BY sid, bookmaker_id
        """,  # noqa: S608 表/列/联赛名全字面量与模块常量，非用户输入
        [MARKET_1X2, ids],
    )
    by_sid: dict[str, list[tuple[float, float, float]]] = {}
    n_pairs = 0
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for sid, _book, open_q in batch:
            n_pairs += 1
            by_sid.setdefault(str(sid), []).append(
                (float(open_q["h"]), float(open_q["d"]), float(open_q["a"]))
            )
    out: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], int]] = {}
    sentinel_books = 0
    for sid, triples in by_sid.items():
        valid = [t for t in triples if t[0] > 1.0 and t[1] > 1.0 and t[2] > 1.0]
        sentinel_books += len(triples) - len(valid)
        med = consensus_odds(valid)
        if med is None:
            continue
        out[sid] = (devig_simple(*med), shin_probs(*med), len(valid))
    account = {
        "open_pairs_pre_kickoff": n_pairs,
        "open_sentinel_book_dropped": sentinel_books,
        "open_sids_with_consensus": len(out),
    }
    return out, account


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def block_w1(ctx: Row) -> dict[str, float | None]:
    """H-W1 块：段位哑变量+榜位利害连续（主客各自+差，§1.1 前两行并块）。

    A 臂消费（首读冻结定义逐字——只换锚）。
    """
    seg = segment_of(ctx["round_index"], ctx["rounds_in_group"])
    z: dict[str, float | None] = {
        "seg_early": None if seg is None else 1.0 if seg == "early" else 0.0,
        "seg_late": None if seg is None else 1.0 if seg == "late" else 0.0,
        "home_rank_pre": _num(ctx["home_rank_pre"]),
        "home_title_gap": _num(ctx["home_title_gap"]),
        "home_bottom_gap": _num(ctx["home_bottom_gap"]),
        "home_rank_from_bottom": _num(ctx["home_rank_from_bottom"]),
        "away_rank_pre": _num(ctx["away_rank_pre"]),
        "away_title_gap": _num(ctx["away_title_gap"]),
        "away_bottom_gap": _num(ctx["away_bottom_gap"]),
        "away_rank_from_bottom": _num(ctx["away_rank_from_bottom"]),
    }
    z["rank_diff"] = _diff(z["home_rank_pre"], z["away_rank_pre"])
    z["title_gap_diff"] = _diff(z["home_title_gap"], z["away_title_gap"])
    z["bottom_gap_diff"] = _diff(z["home_bottom_gap"], z["away_bottom_gap"])
    z["rank_from_bottom_diff"] = _diff(
        z["home_rank_from_bottom"], z["away_rank_from_bottom"]
    )
    return z


def block_w2(home: Row, away: Row) -> dict[str, float | None]:
    """H-W2 块：密集度连续+短休/休赛哑变量（主客两侧+不对称差）。"""

    def side(row: Row, name: str) -> dict[str, float | None]:
        dsp = row["days_since_prev"]
        return {
            f"{name}_m7": float(row["matches_prev_7d"]),
            f"{name}_m14": float(row["matches_prev_14d"]),
            f"{name}_short_rest": float(short_rest(dsp)),
            f"{name}_off_season": float(off_season_first(dsp)),
        }

    h, a = side(home, "home"), side(away, "away")
    return {
        **h,
        **a,
        "m7_diff": h["home_m7"] - a["away_m7"],
        "m14_diff": h["home_m14"] - a["away_m14"],
        "short_rest_diff": h["home_short_rest"] - a["away_short_rest"],
    }


def block_w3(
    ctx: Row,
    home: Row,
    away: Row,
    elo_z_home: float | None,
    elo_z_away: float | None,
    *,
    cup_next_home: int = 0,
    cup_next_away: int = 0,
) -> dict[str, float | None]:
    """H-W3 块：留力指示=无利害×下强（主客各侧+对称差，§2 H-W3）。"""
    ns_h = no_stakes(ctx["home_title_gap"], ctx["home_rank_from_bottom"])
    ns_a = no_stakes(ctx["away_title_gap"], ctx["away_rank_from_bottom"])
    strong_h = next_strong(
        home["nextlg_opponent_rank_now"], elo_z_home, cup_next=cup_next_home
    )
    strong_a = next_strong(
        away["nextlg_opponent_rank_now"], elo_z_away, cup_next=cup_next_away
    )
    hold_h = None if ns_h is None or strong_h is None else float(ns_h * strong_h)
    hold_a = None if ns_a is None or strong_a is None else float(ns_a * strong_a)
    return {
        "hold_home": hold_h,
        "hold_away": hold_a,
        "hold_diff": _diff(hold_h, hold_a),
    }


def cup_next_flag(sched: Row) -> int | None:
    """next 杯 phase∈{knockout,final} 且 next_days_gap≤3（1/0；无 next=None）。"""
    if sched["next_stage"] is None or sched["next_days_gap"] is None:
        return None
    if str(sched["next_stage"]) == "league":
        return 0
    phase = sched["next_cup_phase"]
    return 1 if phase in ("knockout", "final") and float(sched["next_days_gap"]) <= 3.0 else 0


def assemble_face(
    research_db: str,
    duck_con: duckdb.DuckDBPyConnection,
    *,
    anchor: str = "close",
) -> tuple[dict[str, list[FaceRow]], dict[str, int], dict[str, float], dict[str, list[FaceRow]], dict[str, Any]]:
    """
    装配判读面（读数窗=评估窗内基线可得行=1718–2526；2627 排除）。

    anchor="open"（A 臂）| "close"（B 臂/E-55 同式）。
    返回 (faces, 装配账, Elo 开发窗冻结统计量, 敏感性臂行集, 锚供给账)。
    faces={"W1": 联赛行（携 W1/W2/B1/B3/B4 键域）, "W2": 同 W1,
    "W3": 主形态行（携 W3/B5 键域）}；臂={"W3_next_arm", "W2_cup_arm"}。
    """
    research = sqlite3.connect(f"file:{research_db}?mode=ro", uri=True)
    research.row_factory = sqlite3.Row
    acc = AssemblyAccount()
    try:
        fixtures = duck_con.execute(
            """
            SELECT sid, league, season, kickoff, home_goals, away_goals, stage
            FROM fixture_universe
            """
        ).fetchall()
        acc.universe_rows = len(fixtures)
        if anchor == "open":
            consensus, anchor_account = load_consensus_open(duck_con)
        else:
            consensus = load_consensus_close(research, duck_con)
            anchor_account = {"anchor": "close"}
        ctx_by_sid = {
            str(r["sid"]): dict(r)
            for r in research.execute(
                "SELECT * FROM decade_match_context"
            )
        }
        sched_by_key = {
            (str(r["sid"]), str(r["side"])): dict(r)
            for r in research.execute("SELECT * FROM decade_team_schedule")
        }
    finally:
        research.close()

    rows_w1: list[FaceRow] = []
    rows_w3_main: list[FaceRow] = []
    rows_w2_cup: list[FaceRow] = []
    # 联赛候选（ctx/home/away/fix 四元组；W1/W2/B1/B3/B4 特征即席，W3 二遍组装）
    cands: list[tuple[Row, Row, Row, Any, int]] = []
    elo_dev_vals: list[float] = []

    for f in fixtures:
        sid, league, season, kickoff, hg, ag, stage = (
            str(f[0]), str(f[1]), str(f[2]), f[3], f[4], f[5], str(f[6])
        )
        if season > EVAL_SEASON_MAX:
            acc.season_excluded_2627 += 1
            continue
        if hg is None or ag is None:
            acc.unsettled_dropped += 1
            continue
        cons = consensus.get(sid)
        if cons is None:
            acc.no_consensus += 1
            continue
        q, q_shin, n_books = cons
        outcome = 0 if hg > ag else 1 if hg == ag else 2
        hrow = sched_by_key.get((sid, "home"))
        arow = sched_by_key.get((sid, "away"))
        ctx = ctx_by_sid.get(sid)
        if hrow is None or arow is None or ctx is None:
            acc.context_missing += 1
            continue
        if datetime.fromisoformat(ctx["kickoff"]) != datetime.fromisoformat(
            str(kickoff)
        ):
            # tz 契约（§1）：decade 北京 naive 与 corpus 墙钟同源应逐行一致
            acc.kickoff_tz_mismatch += 1
        base = dict(
            sid=sid, league=league, season=season, stage=stage,
            outcome=outcome, q=q, q_shin=q_shin, n_books=n_books,
        )
        ko = datetime.fromisoformat(ctx["kickoff"])
        if stage != "league":
            # 杯行：无榜语义——只进 H-W2 杯赛注记臂（密集度物理口径）
            acc.cup_rows_joined += 1
            rows_w2_cup.append(
                FaceRow(kickoff=ko, z=block_w2(hrow, arow), **base)
            )
            continue
        if ctx["scope_flag"] is not None:
            acc.scope_excluded += 1
            continue
        if ctx["home_rank_pre"] is None:
            acc.standings_null += 1
            continue
        if ctx["round_index"] is None or not ctx["rounds_in_group"]:
            acc.rounds_missing += 1
            continue
        acc.league_rows_joined += 1
        # 键域互不相交——联赛行同体携 W1+W2+B1+B3+B4 五块（各自取键；
        # 教训 #36 绊线在 02_dissect.run_hypothesis 首行 z 零方差 fail-loud）
        rows_w1.append(
            FaceRow(
                kickoff=ko,
                z={
                    **block_w1(ctx),
                    **block_w2(hrow, arow),
                    **block_b1(ctx),
                    **block_b3(ctx, hrow, arow),
                    **block_b4(ctx, hrow, arow),
                },
                **base,
            )
        )

        has_nextlg = (
            hrow["nextlg_days_gap"] is not None and arow["nextlg_days_gap"] is not None
        )
        rank_ok = (
            hrow["nextlg_opponent_rank_now"] is not None
            and arow["nextlg_opponent_rank_now"] is not None
        )
        if not has_nextlg:
            acc.hw3_nextlg_missing += 1
        elif not rank_ok:
            acc.hw3_phantom_rank += 1
        elif hrow["next_pairing_pit_safe"] == 0:
            acc.hw3_pairing_unsafe += 1
        else:
            cands.append((ctx, hrow, arow, base, ko))
            if season in DEV_SEASONS:
                for r in (hrow, arow):
                    if r["nextlg_opponent_elo_now"] is not None:
                        elo_dev_vals.append(float(r["nextlg_opponent_elo_now"]))

    # Elo 高档冻结统计量（开发窗 H-W3 主形态面；首读备案 e55_common §4 逐字）
    elo_mean = float(sum(elo_dev_vals) / len(elo_dev_vals)) if elo_dev_vals else None
    elo_sd = (
        float(
            (sum((v - elo_mean) ** 2 for v in elo_dev_vals) / (len(elo_dev_vals) - 1)) ** 0.5
        )
        if len(elo_dev_vals) > 1
        else None
    )
    frozen: dict[str, float] = {
        "elo_dev_mean": float(elo_mean) if elo_mean is not None else float("nan"),
        "elo_dev_sd": float(elo_sd) if elo_sd is not None else float("nan"),
        "elo_dev_n": float(len(elo_dev_vals)),
    }

    def elo_z(row: Row) -> float | None:
        v = row["nextlg_opponent_elo_now"]
        if v is None or elo_mean is None or not elo_sd or elo_sd <= 0:
            return None
        return (float(v) - elo_mean) / elo_sd

    for ctx, hrow, arow, base, ko in cands:
        z_h, z_a = elo_z(hrow), elo_z(arow)
        rows_w3_main.append(
            FaceRow(
                kickoff=ko,
                z={
                    **block_w3(ctx, hrow, arow, z_h, z_a),
                    **block_b5(hrow, arow),
                },
                **base,
            )
        )

    faces = {"W1": rows_w1, "W2": rows_w1, "W3": rows_w3_main}
    arms = {"W3_next_arm": [], "W2_cup_arm": rows_w2_cup}
    account = acc.__dict__.copy()
    account["w3_main_rows"] = len(rows_w3_main)
    account["w3_next_arm_rows"] = 0  # next_* 臂非本票注册形态（E-58 不跑）
    account["w2_cup_arm_rows"] = len(rows_w2_cup)
    return faces, account, frozen, arms, anchor_account
