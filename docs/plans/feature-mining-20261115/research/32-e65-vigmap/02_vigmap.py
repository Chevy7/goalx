#!/usr/bin/env python3
"""E-65 有效抽水地图——格构造与产出（票 32；prereg-29 E-65 段）。

**纯描述性零判读门零判决词**：不跑任何判据；「最低抽水格」清单只列
不开票（候选格待人裁——E-62 同款 forking paths 防线）。

数据面（票面）：

- JC 各玩法价：silver ``jc_sp_change_event``（bronze sp_history 同源
  事件流）逐 (match_id, playtype[, 档位]) 轨迹**末笔有效值**=最终 SP
  （备案 1）；
- sharp top-8 中位收盘共识：研究库 ``book_close_alignment``（票 05 面
  重建，01_gate 金值放行）——场级准入 ≥5 书（odds>1.0 全向筛）+ 公平
  参照（归一和=1）；sharp 侧账面和（中位三元组 Σ 隐含−1）另作单行
  背景参照行（描述性）；
- 赛果：fixture_universe goals（未赛/缺果行剔除，备案 4）。

产出（reports/，全部标注描述性·禁判读）：

- ``32-vig-cells.csv``——全格（玩法×赔率带×联赛×年，任意 n 不藏）；
- ``32-vig-map.json``——三张合并边际表（玩法×带/玩法×联赛/玩法×年）
  + 最低抽水格 top20（n≥200 展示地板，中位 vig 升序=偏离名义 13%
  最负在前）+ md 表片段 + 头部背景参照；
- ``32-coverage.json``——机械供给门覆盖账（逐门计数，只报不裁）。

用法（worktree 根，01_gate 全过后）：
uv run --no-sync python docs/plans/feature-mining-20261115/research/32-e65-vigmap/02_vigmap.py \
    --research-db data/goalx-research.db
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
from loguru import logger

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e65_common import (  # noqa: E402
    ANALYSIS_DAY,
    BAND_LABELS,
    NOMINAL_VIG,
    PLAYTYPES,
    SUPPLY_N_FLOOR,
    TTG_OUTCOMES,
    TOP8_BOOK_NAMES,
    band_of,
    book_vig,
    cell_key,
    cell_stats,
    favourite_odds,
    meets_consensus_gate,
    meets_display_floor,
    parse_cancel,
    year_of,
)

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data.close_alignment import _resolve_books  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

STREAM_BATCH = 200_000
HEAT_CHARS = "▁▂▃▄▅▆▇█"

Row = dict[str, Any]


def heat_bars(devs: list[float]) -> list[str]:
    """偏离度 → 组内秩位八级块字符（纯秩位编码，无判读语义）。"""
    order = sorted(range(len(devs)), key=lambda i: devs[i])
    rank = [0.0] * len(devs)
    for pos, idx in enumerate(order):
        rank[idx] = pos / max(len(devs) - 1, 1)
    return [HEAT_CHARS[min(int(r * len(HEAT_CHARS)), len(HEAT_CHARS) - 1)] for r in rank]


def pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def dev_pp(x: float) -> str:
    return f"{(x - NOMINAL_VIG) * 100:+.2f}pp"


def load_jc_final_sp(
    duck_con: duckdb.DuckDBPyConnection,
) -> tuple[dict[str, dict[str, Row]], int]:
    """
    silver 事件流 → (match_id → playtype → 最终 SP 行)。

    had/hhad：轨迹末笔 h/d/a 全 >1.0 的三元组（goal_line 随行注记）；
    ttg：八档各取末笔 sp>1.0，组装成一行（八档齐备由调用侧裁）。
    返回 (面, silver 场数)。
    """
    cur = duck_con.execute(
        """
        SELECT match_id, playtype, outcome, goal_line,
               odds_h, odds_d, odds_a, sp
        FROM jc_sp_change_event
        ORDER BY match_id, playtype, outcome NULLS FIRST,
                 published_at, source_order
        """
    )
    face: dict[str, dict[str, Row]] = {}
    matches: set[str] = set()
    while True:
        batch = cur.fetchmany(STREAM_BATCH)
        if not batch:
            break
        for mid, playtype, outcome, goal_line, oh, od, oa, sp in batch:
            mid_s, pt_s = str(mid), str(playtype)
            matches.add(mid_s)
            shelf = face.setdefault(mid_s, {})
            if pt_s in ("had", "hhad"):
                if oh is None or od is None or oa is None:
                    continue
                if not (float(oh) > 1.0 and float(od) > 1.0 and float(oa) > 1.0):
                    continue
                shelf[pt_s] = {  # 末笔有效胜出（流序即轨迹序）
                    "odds": (float(oh), float(od), float(oa)),
                    "goal_line": None if goal_line is None else float(goal_line),
                }
            elif pt_s == "ttg" and outcome is not None:
                if sp is None or float(sp) <= 1.0:
                    continue
                row = shelf.setdefault("ttg", {"sp_by_outcome": {}})
                row["sp_by_outcome"][str(outcome)] = float(sp)
    return face, len(matches)


def load_bridge(research: sqlite3.Connection) -> dict[str, Row]:
    """jc_srct_identity linked 行 → jc_match_id → {sid, league, tier, meta}。"""
    out: dict[str, Row] = {}
    for r in research.execute(
        """
        SELECT jc_match_id, sid, league_srct, tier, score_check, meta
        FROM jc_srct_identity WHERE status = 'linked'
        """
    ):
        out[str(r["jc_match_id"])] = {
            "sid": str(r["sid"]),
            "league": str(r["league_srct"]),
            "tier": r["tier"],
            "score_check": r["score_check"],
            "meta": r["meta"],
        }
    return out


def load_consensus(
    research: sqlite3.Connection, duck_con: duckdb.DuckDBPyConnection
) -> tuple[dict[str, int], dict[str, float]]:
    """
    top-8 收盘 → (sid → 有效书数, sid → sharp 中位账面和)。

    有效书=三元组全 >1.0（票 05 消费红线读侧自筛）；≥5 书=共识准入。
    sharp 中位账面和=逐向中位赔率的 Σ 隐含（背景参照行原料，描述性）。
    """
    resolved, unmatched = _resolve_books(duck_con, TOP8_BOOK_NAMES)
    if unmatched or len(resolved) != len(TOP8_BOOK_NAMES):
        raise RuntimeError(f"top-8 书解析不全：{unmatched}")
    ids = tuple(resolved.values())
    marks = ",".join("?" * len(ids))
    by_sid: dict[str, list[tuple[float, float, float]]] = {}
    for sid, h, d, a in research.execute(
        f"""
        SELECT sid, odds_home, odds_draw, odds_away FROM book_close_alignment
        WHERE bookmaker_id IN ({marks})
          AND odds_home > 1.0 AND odds_draw > 1.0 AND odds_away > 1.0
        """,  # noqa: S608 书集=模块常量解析（非用户输入）
        ids,
    ):
        by_sid.setdefault(str(sid), []).append((float(h), float(d), float(a)))
    n_books: dict[str, int] = {}
    booksum: dict[str, float] = {}

    def med(xs: list[float]) -> float:
        s = sorted(xs)
        n = len(s)
        return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])

    for sid, triples in by_sid.items():
        n_books[sid] = len(triples)
        mh = med([t[0] for t in triples])
        md = med([t[1] for t in triples])
        ma = med([t[2] for t in triples])
        booksum[sid] = 1.0 / mh + 1.0 / md + 1.0 / ma - 1.0
    return n_books, booksum


def load_fixtures(duck_con: duckdb.DuckDBPyConnection) -> dict[str, Row]:
    """fixture_universe → sid → {league, season, kickoff(北京 naive ISO), goals}。"""
    out: dict[str, Row] = {}
    for sid, league, season, kickoff, hg, ag in duck_con.execute(
        """
        SELECT sid, league, season, kickoff, home_goals, away_goals
        FROM fixture_universe
        """
    ).fetchall():
        out[str(sid)] = {
            "league": str(league),
            "season": str(season),
            "kickoff": str(kickoff),
            "settled": hg is not None and ag is not None,
        }
    return out


def assemble(
    research_db: str,
) -> tuple[list[Row], dict[str, int], dict[str, Any]]:
    """装配判读行（玩法级）+ 覆盖账 + 背景参照原料。全机械门只计数。"""
    research = sqlite3.connect(f"file:{research_db}?mode=ro", uri=True)
    research.row_factory = sqlite3.Row
    settings = get_settings()
    duck_con = duckdb.connect(
        str(settings.corpus_root / "duckdb" / "corpus.duckdb"), read_only=True
    )
    acc: dict[str, int] = Counter()
    try:
        apply_resource_limits(duck_con, settings.corpus_root / "tmp")
        jc_face, silver_matches = load_jc_final_sp(duck_con)
        bridge = load_bridge(research)
        for status, n in Counter(
            str(r["status"]) for r in research.execute(
                "SELECT status FROM jc_srct_identity"
            )
        ).items():
            acc[f"bridge_{status}"] = n
        n_books, sharp_booksum = load_consensus(research, duck_con)
        fixtures = load_fixtures(duck_con)
    finally:
        duck_con.close()
        research.close()
    acc["silver_matches"] = silver_matches
    acc["bridge_linked"] = len(bridge)

    rows: list[Row] = []
    seen_sid_pt: dict[tuple[str, str], str] = {}
    for mid in sorted(jc_face):
        link = bridge.get(mid)
        if link is None:
            acc["not_linked_dropped"] += 1
            continue
        if parse_cancel(link["meta"]):
            acc["cancel_dropped"] += 1
            continue
        sid = link["sid"]
        fix = fixtures.get(sid)
        if fix is None:
            acc["fixture_missing"] += 1
            continue
        kickoff = fix["kickoff"]
        if kickoff[:10] >= ANALYSIS_DAY:
            acc["future_dropped"] += 1
            continue
        if not fix["settled"]:
            acc["unsettled_dropped"] += 1
            continue
        if not meets_consensus_gate(n_books.get(sid, 0)):
            acc["no_consensus_dropped"] += 1
            continue
        year = year_of(kickoff)
        league = fix["league"]
        if league != link["league"]:
            acc["league_label_mismatch"] += 1  # canonical（fixture）为准，只计数
        for pt in PLAYTYPES:
            sp = jc_face[mid].get(pt)
            goal_line: float | None = None
            if pt in ("had", "hhad"):
                if sp is None:
                    acc[f"{pt}_invalid_dropped"] += 1
                    continue
                odds = sp["odds"]
                goal_line = sp.get("goal_line")
            else:
                buckets = (sp or {}).get("sp_by_outcome", {})
                if set(buckets) != set(TTG_OUTCOMES):
                    acc["ttg_invalid_dropped"] += 1
                    continue
                odds = tuple(buckets[o] for o in TTG_OUTCOMES)
            key = (sid, pt)
            if key in seen_sid_pt:
                acc["multi_claim_dedup"] += 1
                continue
            seen_sid_pt[key] = mid
            rows.append(
                {
                    "sid": sid,
                    "jc_match_id": mid,
                    "playtype": pt,
                    "league": league,
                    "year": year,
                    "odds": odds,
                    "goal_line": goal_line,
                    "n_books": n_books.get(sid, 0),
                    "tier": link["tier"],
                    "score_check": link["score_check"],
                }
            )
    for pt in PLAYTYPES:
        acc[f"{pt}_rows"] = sum(1 for r in rows if r["playtype"] == pt)
    # 桥消费红线（jc_srct_identity 消费红线注记）：全部 tier 纳入——tier
    # 构成与 score_check mismatch 计数入覆盖账，读侧信任度留人裁
    for tier, n in Counter(str(r["tier"]) for r in rows).items():
        acc[f"rows_tier_{tier or 'none'}"] = n
    acc["rows_score_check_mismatch"] = sum(
        1 for r in rows if r["score_check"] == "mismatch"
    )
    # sharp 背景参照原料（判读行同场集；描述性单行）
    sharp_ref = [sharp_booksum[r["sid"]] for r in rows if r["sid"] in sharp_booksum]
    return rows, dict(acc), sharp_ref


def build_cells(rows: list[Row]) -> dict[tuple[str, str, str, int], list[float]]:
    """行 → 格（玩法×赔率带×联赛×年）→ vig 列表。"""
    cells: dict[tuple[str, str, str, int], list[float]] = {}
    for r in rows:
        vig = book_vig(r["odds"])
        band = band_of(favourite_odds(r["odds"]))
        cells.setdefault(cell_key(r["playtype"], band, r["league"], r["year"]), []).append(vig)
    return cells


def _md_table(
    title: str, header: list[str], lines: list[list[str]], devs_for_heat: list[float] | None
) -> str:
    heat = heat_bars(devs_for_heat) if devs_for_heat is not None else None
    out = [f"### {title}", "", "| " + " | ".join(header) + " |",
           "|" + "|".join(["---"] * len(header)) + " |"]
    for i, line in enumerate(lines):
        cells = list(line)
        if heat is not None:
            cells.append(heat[i])
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def marginal(
    cells: dict[tuple[str, str, str, int], list[float]],
    key_ix: tuple[int, ...],
    names: tuple[str, ...],
    sort_key: Any = None,
) -> list[Row]:
    """格 → 指定轴合并的边际行（vig 逐行重聚，非格统计平均）。"""
    merged: dict[tuple[str, ...], list[float]] = {}
    for key, vigs in cells.items():
        merged.setdefault(tuple(key[i] for i in key_ix), []).extend(vigs)
    if sort_key is None:
        sort_key = lambda k: tuple(str(x) for x in k)  # noqa: E731
    out = []
    for key in sorted(merged, key=sort_key):
        stats = cell_stats(merged[key])
        out.append({**dict(zip(names, key, strict=True)), **stats})
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument(
        "--out-dir", default=str(HERE.parents[1] / "reports")
    )
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows, acc, sharp_ref = assemble(args.research_db)
    cells = build_cells(rows)
    logger.info(
        "E-65 面装配：{} 行（{} 格）；覆盖账 {} 项", len(rows), len(cells), len(acc)
    )

    # —— 全格 CSV（任意 n 不藏） ——
    csv_path = out_dir / "32-vig-cells.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(
            [
                "playtype", "band", "league", "year", "n",
                "vig_mean", "vig_median", "vig_p25", "vig_p75",
                "dev13_mean_pp", "dev13_median_pp",
            ]
        )
        for key in sorted(
            cells, key=lambda k: (k[0], BAND_LABELS.index(k[1]), k[2], k[3])
        ):
            stats = cell_stats(cells[key])
            writer.writerow(
                [
                    key[0], key[1], key[2], key[3], stats["n"],
                    f"{stats['mean']:.6f}", f"{stats['median']:.6f}",
                    f"{stats['p25']:.6f}", f"{stats['p75']:.6f}",
                    f"{(stats['mean'] - NOMINAL_VIG) * 100:.3f}",
                    f"{(stats['median'] - NOMINAL_VIG) * 100:.3f}",
                ]
            )

    # —— 边际表（展示地板 n≥200） ——
    def floor(rs: list[Row]) -> list[Row]:
        return [r for r in rs if meets_display_floor(int(r["n"]))]

    t_band = floor(
        marginal(
            cells,
            (0, 1),
            ("playtype", "band"),
            sort_key=lambda k: (k[0], BAND_LABELS.index(k[1])),
        )
    )
    t_league = floor(marginal(cells, (0, 2), ("playtype", "league")))
    t_year = floor(marginal(cells, (0, 3), ("playtype", "year")))

    def lines_of(rs: list[Row], key_names: tuple[str, ...]) -> tuple[list[list[str]], list[float]]:
        lines = [
            [
                *(str(r[k]) for k in key_names),
                str(int(r["n"])),
                pct(float(r["mean"])),
                pct(float(r["median"])),
                pct(float(r["p25"])),
                pct(float(r["p75"])),
                dev_pp(float(r["median"])),
            ]
            for r in rs
        ]
        devs = [float(r["median"]) - NOMINAL_VIG for r in rs]
        return lines, devs

    frag: dict[str, str] = {}
    for name, title, table, keys in (
        ("t_band", "玩法×赔率带", t_band, ("playtype", "band")),
        ("t_league", "玩法×联赛", t_league, ("playtype", "league")),
        ("t_year", "玩法×年", t_year, ("playtype", "year")),
    ):
        lines, devs = lines_of(table, keys)
        frag[name] = _md_table(
            f"{title}（联赛×年/带×年/带×联赛 分别合并；n≥{SUPPLY_N_FLOOR} 展示地板；"
            "热力=中位 vig 偏离名义 13% 组内秩位 ▁低…█高）",
            [*keys, "n", "均值", "中位", "p25", "p75", "中位−13%", "热力"],
            lines,
            devs,
        )

    # —— 最低抽水格 top20（全格 n≥200；中位 vig 升序=偏离名义 13% 最负在前） ——
    cell_rows = []
    for key, vigs in cells.items():
        stats = cell_stats(vigs)
        cell_rows.append(
            {"playtype": key[0], "band": key[1], "league": key[2],
             "year": key[3], **stats}
        )
    eligible = [c for c in cell_rows if meets_display_floor(int(c["n"]))]
    lowest = sorted(eligible, key=lambda c: (float(c["median"]), c["playtype"], c["band"], c["league"], int(c["year"])))[:20]
    low_lines = [
        [
            c["playtype"], c["band"], c["league"], str(int(c["year"])),
            str(int(c["n"])), pct(float(c["median"])),
            f"{pct(float(c['p25']))}–{pct(float(c['p75']))}",
            dev_pp(float(c["median"])),
        ]
        for c in lowest
    ]
    frag["lowest"] = _md_table(
        f"最低抽水格 top20（玩法×赔率带×联赛×年全格 n≥{SUPPLY_N_FLOOR}，中位 vig 升序"
        "=偏离名义 13% 最负在前；描述性·禁判读·候选格待人裁开票）",
        ["玩法", "赔率带", "联赛", "年", "n", "中位", "p25–p75", "中位−13%"],
        low_lines,
        None,
    )

    # —— 落盘 ——
    sharp_stats = cell_stats(sharp_ref) if sharp_ref else None
    payload = {
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "analysis_day": ANALYSIS_DAY,
        "nominal_vig": NOMINAL_VIG,
        "display_floor": SUPPLY_N_FLOOR,
        "coverage": acc,
        "rows_total": len(rows),
        "cells_total": len(cells),
        "cells_ge_floor": len(eligible),
        "sharp_booksum_ref": sharp_stats,  # 背景参照：sharp 中位账面和分布（同场集）
        "lowest_cells": lowest,
        "md_fragments": frag,
        "marginals": {
            "band": t_band,
            "league": t_league,
            "year": t_year,
        },
    }
    (out_dir / "32-vig-map.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "32-coverage.json").write_text(
        json.dumps(
            {"run_at": payload["run_at"], "coverage": acc,
             "rows_total": len(rows), "cells_total": len(cells)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    logger.info(
        "E-65 产出落盘：{}（cells={}，≥地板 {}）",
        out_dir, len(cells), len(eligible),
    )


if __name__ == "__main__":
    main()
