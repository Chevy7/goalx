"""票 14b · 源T xG 两版本分层复核（只读，2026-11-13）。

用户质疑：库内采集过两代 xG 数据（detail 页 xG 与 stats 端点 xG 并存），
票 14 的覆盖矩阵与 2026-03 断供窗可能是版本混算伪象。本脚本把两版本
拆开、按抓取代次分层，各自重算覆盖矩阵，并做同场交叉对比。

三假设：
  H_mix      两版本混算伪象（覆盖矩阵/断供窗在分层后消失或变形）
  H_race     抓取时变体未上线、上游后来补了（「永久」结论错）
  H_true_gap 上游真缺（stats 端点变体真空缺）

数据面（全只读）：
  - 语料树 bronze ndjson：match_stats（stats 端点 xG 源）/ match_detail（detail 页 xG 源）
  - checkpoint 台账 /tmp/goalx-cp-14b.db（raw_artifacts.fetched_at＝权威抓取时刻）
  - corpus.duckdb fixture_universe（开球/联赛/赛季）
  - 对照：xg_observation 视图（票 14 的唯一输入，应=match_stats latest 行）

跑法：cd <本工作树> && uv run python docs/plans/edge-research-20261112/research/14b-xg-recheck.py
"""

from __future__ import annotations

import gzip
import json
import sqlite3
from collections import Counter, defaultdict

import duckdb

CORPUS_BRONZE_STATS = "/Users/chevy/goalx-data/bronze/srct/match_stats.ndjson.gz"
CORPUS_BRONZE_DETAIL = "/Users/chevy/goalx-data/bronze/srct/match_detail.ndjson.gz"
LEDGER = "/tmp/goalx-cp-14b.db"  # checkpoint.db 快照（raw_artifacts 权威抓取账）
CORPUS = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"

XG_KINDS = ("EXPECTED_GOALS", "XGOT", "XGNON_PENAlTY", "XGOPEN_PlAY", "XGSET_PlAY")


def load_fixture_meta() -> dict[str, dict[str, str]]:
    con = duckdb.connect(CORPUS, read_only=True)
    try:
        rows = con.sql(
            "SELECT sid, league, kickoff, season FROM fixture_universe"
        ).fetchall()
    finally:
        con.close()
    return {
        str(r[0]): {
            "league": str(r[1]),
            "ym": str(r[2])[:7],
            "season": str(r[3]),
        }
        for r in rows
    }


def load_ledger(dataset: str) -> dict[str, str]:
    con = sqlite3.connect(f"file:{LEDGER}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT key, fetched_at FROM raw_artifacts"
            " WHERE provider='srct' AND dataset=?",
            (dataset,),
        ).fetchall()
    finally:
        con.close()
    return {str(k): str(v)[:7] for k, v in rows}


def load_stats_bronze() -> tuple[dict[str, dict[str, object]], dict[str, int]]:
    """
    match_stats bronze → per-sid latest 行的键面 + 结构计数。

    同 sid 多行（重解析）时校验各行键面一致（同 raw 页应同键面）；
    latest 行按文件序最后一条（append 语义）。
    """
    per_sid: dict[str, list[dict[str, object]]] = defaultdict(list)
    counts = {
        "rows": 0,
        "parser_v1_legacy": 0,
        "multi_row_sids": 0,
        "sids_rows_disagree_kinds": 0,
        "bronze_vs_ledger_month_mismatch": 0,
    }
    with gzip.open(CORPUS_BRONZE_STATS, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            counts["rows"] += 1
            if r["parser_version"] == "srct_bronze_v1":
                counts["parser_v1_legacy"] += 1
            kinds = frozenset(
                str(s["kind"]) for s in r["payload"].get("stats", []) if s.get("kind")
            )
            per_sid[str(r["sid"])].append({"kinds": kinds, "fetched": str(r["fetched_at"])[:7]})
    out: dict[str, dict[str, object]] = {}
    for sid, rows in per_sid.items():
        if len(rows) > 1:
            counts["multi_row_sids"] += 1
            if len({r["kinds"] for r in rows}) > 1:
                counts["sids_rows_disagree_kinds"] += 1
        out[sid] = rows[-1]  # latest（build_xg_observations 同语义）
    return out, counts


def load_detail_bronze() -> dict[str, dict[str, object]]:
    """match_detail bronze → per-sid latest 行：has_xg / xG 行名（版本二＝detail 页源）。"""
    per_sid: dict[str, list[dict[str, object]]] = defaultdict(list)
    with gzip.open(CORPUS_BRONZE_DETAIL, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            payload = r["payload"]
            tech = payload.get("tech", [])
            xg_names = [
                str(t["name"])
                for t in tech
                if "xg" in str(t["name"]).lower() or "预期进球" in str(t["name"])
            ]
            per_sid[str(r["sid"])].append(
                {
                    "has_xg": bool(payload.get("has_xg")),
                    "xg_names": tuple(sorted(xg_names)),
                    "fetched": str(r["fetched_at"])[:7],
                }
            )
    return {sid: rows[-1] for sid, rows in per_sid.items()}


def season_of(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{y}-{(y + 1) % 100:02d}" if m >= 8 else f"{y - 1}-{y % 100:02d}"


def main() -> None:
    fix = load_fixture_meta()
    ledger_stats = load_ledger("match_stats")
    ledger_detail = load_ledger("match_detail")
    stats_bronze, cnt = load_stats_bronze()
    detail_bronze = load_detail_bronze()

    print("=" * 28, "A0 结构账（版本代次与一致性）", "=" * 28)
    print(f"match_stats bronze: rows={cnt['rows']} sids={len(stats_bronze)}")
    print(f"  parser_v1 遗留行={cnt['parser_v1_legacy']}（15 sid，均另有 srct_stats_v1 行）")
    print(f"  多行 sid={cnt['multi_row_sids']}，行间键面不一致 sid={cnt['sids_rows_disagree_kinds']}")
    mism = sum(
        1
        for sid, r in stats_bronze.items()
        if sid in ledger_stats and r["fetched"] != ledger_stats[sid]
    )
    print(f"  bronze fetched_at 月 vs 台账月不一致 sid={mism}（bronze 重解析盖时间戳面）")
    print(f"match_detail bronze: sids={len(detail_bronze)}")
    print(
        f"  detail xg 行名谱系: {Counter(r['xg_names'] for r in detail_bronze.values() if r['xg_names']).most_common(8)}"
    )

    # ---- A1 stats 源（xg_observation 同源）: 键覆盖×开球月, 按抓取代次分层 ----
    print("=" * 28, "A1 stats 源：EG/NP 覆盖×开球月（按抓取代次分层）", "=" * 28)
    # cell: (fetch_month) -> {ym: [n, eg, np]}
    by_fetch: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    allm: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for sid, row in stats_bronze.items():
        f = fix.get(sid)
        if f is None:
            continue
        kinds = row["kinds"]
        eg = int("EXPECTED_GOALS" in kinds)
        np_ = int("XGNON_PENAlTY" in kinds)
        fm = ledger_stats.get(sid, "?")
        by_fetch[fm][f["ym"]][0] += 1
        by_fetch[fm][f["ym"]][1] += eg
        by_fetch[fm][f["ym"]][2] += np_
        allm[f["ym"]][0] += 1
        allm[f["ym"]][1] += eg
        allm[f["ym"]][2] += np_
    print("-- 全代次合并（应复现票 14 Q2）--")
    for ym in sorted(m for m in allm if m >= "2024-08"):
        n, eg, np_ = allm[ym]
        print(f"  {ym}: n={n} EG={eg} NP={np_}")
    for fm in sorted(by_fetch):
        print(f"-- 仅 {fm} 代次抓取的页 --")
        for ym in sorted(m for m in by_fetch[fm] if m >= "2024-08"):
            n, eg, np_ = by_fetch[fm][ym]
            print(f"  {ym}: n={n} EG={eg} NP={np_}")

    # ---- A2 同场两版本交叉（stats EG/NP vs detail has_xg）×月 ----
    print("=" * 28, "A2 同场两版本交叉（stats vs detail）×开球月", "=" * 28)
    # 2x2 per ym: (stats_eg, stats_np, detail_xg)
    cross: dict[str, list[int]] = defaultdict(lambda: [0] * 6)
    for sid, srow in stats_bronze.items():
        f = fix.get(sid)
        d = detail_bronze.get(sid)
        if f is None or d is None:
            continue
        kinds = srow["kinds"]
        eg, np_ = "EXPECTED_GOALS" in kinds, "XGNON_PENAlTY" in kinds
        dxg = bool(d["has_xg"])
        c = cross[f["ym"]]
        c[0] += 1
        c[1] += int(eg)
        c[2] += int(np_)
        c[3] += int(dxg)
        c[4] += int(eg and not dxg)  # stats 有而 detail 无
        c[5] += int(dxg and not eg)  # detail 有而 stats 无
    print("-- 2024-08 起逐月: n / statsEG / statsNP / detailXG / EG-only / detail-only --")
    for ym in sorted(m for m in cross if m >= "2024-08"):
        c = cross[ym]
        print(f"  {ym}: {c[0]} / {c[1]} / {c[2]} / {c[3]} / {c[4]} / {c[5]}")

    # ---- A3 E1 英冠：两版本各自季覆盖 ----
    print("=" * 28, "A3 E1 英冠：stats vs detail 各自季覆盖", "=" * 28)
    e1: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    # season -> [fixtures, stats_np_double, detail_xg]
    e1_fix: Counter = Counter()
    for sid, f in fix.items():
        if f["league"] != "英冠":
            continue
        e1_fix[f["season"]] += 1
    for sid, srow in stats_bronze.items():
        f = fix.get(sid)
        if f is None or f["league"] != "英冠":
            continue
        kinds = srow["kinds"]
        d = detail_bronze.get(sid)
        cell = e1[f["season"]]
        cell[0][0] += 1
        if "XGNON_PENAlTY" in kinds:
            cell[0][1] += 1
        if d is not None and d["has_xg"]:
            cell[1][0] += 0  # placeholder
    # detail 面单独
    det_e1: Counter = Counter()
    det_e1_n: Counter = Counter()
    for sid, d in detail_bronze.items():
        f = fix.get(sid)
        if f is None or f["league"] != "英冠":
            continue
        det_e1_n[f["season"]] += 1
        if d["has_xg"]:
            det_e1[f["season"]] += 1
    for season in sorted(e1_fix):
        c = e1[season][0]
        print(
            f"  {season}: fixtures={e1_fix[season]} stats页在库={c[0]} statsNP={c[1]}"
            f" | detail页在库={det_e1_n[season]} detailXG={det_e1[season]}"
        )

    # ---- A4 2026-03 断供窗：两版本×代次细目 + 变体共移 ----
    print("=" * 28, "A4 2026-03 断供窗细目", "=" * 28)
    mar: Counter = Counter()
    mar_detail: Counter = Counter()
    for sid, srow in stats_bronze.items():
        f = fix.get(sid)
        if f is None or f["ym"] != "2026-03":
            continue
        kinds = srow["kinds"]
        fm = ledger_stats.get(sid, "?")
        key = (
            fm,
            "EG" if "EXPECTED_GOALS" in kinds else "-",
            "NP" if "XGNON_PENAlTY" in kinds else "-",
            any(k in kinds for k in ("XGOT", "XGOPEN_PlAY", "XGSET_PlAY")) and "V" or "-",
        )
        mar[key] += 1
        d = detail_bronze.get(sid)
        if d is not None:
            mar_detail[(fm, "detailXG" if d["has_xg"] else "detail-")] += 1
    print("-- 2026-03: (抓取月, EG, NP, 其他变体) -> 场数 --")
    for k in sorted(mar):
        print(f"  {k}: {mar[k]}")
    print("-- 2026-03: (抓取月, detail xG) -> 场数（detail 页在库场） --")
    for k in sorted(mar_detail):
        print(f"  {k}: {mar_detail[k]}")

    # ---- A4b 断供行分键模式（EG 在而 NP 缺的行，XGOT/OP/SP 各自在不在） ----
    print("=" * 28, "A4b 断供行分键模式", "=" * 28)
    gap_pat: dict[str, Counter] = defaultdict(Counter)
    for sid, row in stats_bronze.items():
        f = fix.get(sid)
        if f is None or f["ym"] < "2024-08":
            continue
        kinds = row["kinds"]
        if "EXPECTED_GOALS" in kinds and "XGNON_PENAlTY" not in kinds:
            pat = ",".join(
                "Y" if k in kinds else "N" for k in ("XGOT", "XGOPEN_PlAY", "XGSET_PlAY")
            )
            gap_pat[f["ym"]][pat] += 1
    for ym in sorted(gap_pat):
        print(f"  {ym}: {dict(gap_pat[ym])}  (XGOT,OP,SP)")

    # ---- A4c E1 逐月与断供窗缺口场数 ----
    print("=" * 28, "A4c E1 英冠逐月 n/EG/NP", "=" * 28)
    e1m: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for sid, row in stats_bronze.items():
        f = fix.get(sid)
        if f is None or f["league"] != "英冠" or f["ym"] < "2024-08":
            continue
        kinds = row["kinds"]
        e1m[f["ym"]][0] += 1
        e1m[f["ym"]][1] += int("EXPECTED_GOALS" in kinds)
        e1m[f["ym"]][2] += int("XGNON_PENAlTY" in kinds)
    for ym in sorted(e1m):
        print(f"  {ym}: {e1m[ym]}")

    # ---- A4d 当期（2026-09/10/11 开球）缺 NP 行的联赛分布 ----
    print("=" * 28, "A4d 当期缺 NP 行联赛分布", "=" * 28)
    race_league: Counter = Counter()
    for sid, row in stats_bronze.items():
        f = fix.get(sid)
        if f is None or f["ym"] < "2026-09":
            continue
        kinds = row["kinds"]
        if "EXPECTED_GOALS" in kinds and "XGNON_PENAlTY" not in kinds:
            race_league[(f["ym"], f["league"])] += 1
    for k in sorted(race_league):
        print(f"  {k}: {race_league[k]}")

    # ---- A5 变体与 EG 同进同出（stats 源全量） ----
    print("=" * 28, "A5 变体共移（stats 源，全量 2024-08 起）", "=" * 28)
    nomove = Counter()
    for sid, row in stats_bronze.items():
        f = fix.get(sid)
        if f is None or f["ym"] < "2024-08":
            continue
        kinds = row["kinds"]
        eg = "EXPECTED_GOALS" in kinds
        np_ = "XGNON_PENAlTY" in kinds
        any_var = any(k in kinds for k in ("XGOT", "XGOPEN_PlAY", "XGSET_PlAY"))
        if np_ and not eg:
            nomove["NP_without_EG"] += 1
        if any_var and not eg:
            nomove["variant_without_EG"] += 1
        if eg and not np_ and f["ym"] >= "2024-08":
            nomove[f"EG_no_NP"] += 1
    print(f"  NP 在而 EG 缺: {nomove['NP_without_EG']}")
    print(f"  其他变体在而 EG 缺: {nomove['variant_without_EG']}")
    print(f"  EG 在而 NP 缺（断供行，票 14 计 720）: {nomove['EG_no_NP']}")
    # detail 源的 xG 行名谱系里是否出现过非点球字样
    names = Counter()
    for d in detail_bronze.values():
        for n in d["xg_names"]:
            names[n] += 1
    print(f"  detail 源 xG 行名全集: {dict(names)}")


if __name__ == "__main__":
    main()
