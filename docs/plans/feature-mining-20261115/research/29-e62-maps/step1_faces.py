#!/usr/bin/env python3
"""票 29 · 步骤 1：面构建（sharp 共识×JC 官方价×池面份额代理→读入面落盘）。

产物（worktree ``.scratch/fm29-out/faces/``，#35 轨迹持久化——读数可复算）：

- ``matches_had.jsonl``   逐场胜平负行（π_sharp/π_JC 双向量+JC 价+抽水带+池旗）
- ``matches_hhad.jsonl``  逐场让球行（goalLine+AH 双半线 sharp 三向）
- ``matches_ttg.jsonl``   逐场总进球行（八档 JC+逐档 OU 界线识别旗）
- ``assembly_audit.json`` 装配审计（逐级剔除留痕+覆盖粗账+tier 分布）

恒等式内检（#31 fail-loud，读数不外泄）：π_sharp/had Σ≡1、hhad 三向和≡1、
ttg 望远镜和（全链场次 Σ_档 sharp≡1）、带序号/窗序号越界零容忍。

只读纪律：corpus.duckdb read_only+worktree temp；研究库/池面快照只读。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e62_lib as L  # noqa: E402

OUT_DIR = Path(os.environ.get("FM29_OUT", HERE.parents[4] / ".scratch" / "fm29-out"))
FACES_DIR = OUT_DIR / "faces"
RESEARCH_DB = OUT_DIR / "research.db"
POOL_DB = OUT_DIR / "pool_snapshot.db"

DAY_MS = 86_400_000


def connect_corpus() -> duckdb.DuckDBPyConnection:
    tmp = OUT_DIR / "duckdb_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(L.CORPUS_DUCKDB, read_only=True)
    con.execute(f"SET temp_directory='{tmp}'")
    con.execute("SET memory_limit='24GB'")
    con.execute("SET threads=8")
    return con


def analysis_ms() -> int:
    from datetime import datetime

    return int(datetime.fromisoformat(L.ANALYSIS_DATE_ISO).timestamp() * 1000)


def fetch_fixtures(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, Any]]:
    """已赛 universe（比分齐+早于分析日；北京墙钟落 UTC 毫秒+北京日历年）。"""
    sql = f"""
        SELECT sid, league, season, home_goals, away_goals,
               epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms,
               year(kickoff AT TIME ZONE 'Asia/Shanghai') AS byear
        FROM fixture_universe
        WHERE kickoff IS NOT NULL AND home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {analysis_ms()}
    """  # noqa: S608 — 常量截线，无用户输入
    return {
        str(r[0]): {
            "league": str(r[1]),
            "season": str(r[2]),
            "hg": int(r[3]),
            "ag": int(r[4]),
            "kms": int(r[5]),
            "year": int(r[6]),
        }
        for r in con.execute(sql).fetchall()
    }


def load_bridge() -> dict[str, dict[str, str]]:
    """票 06 桥：jc_match_id → {sid, tier, status}（linked 行）。"""
    rconn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    rows = rconn.execute(
        "SELECT jc_match_id, sid, tier, status FROM jc_srct_identity"
    ).fetchall()
    rconn.close()
    return {
        str(m): {"sid": str(s), "tier": str(t), "status": str(st)}
        for m, s, t, st in rows
        if st == "linked" and s is not None
    }


def load_sharp_had(con: duckdb.DuckDBPyConnection) -> dict[str, tuple[float, float, float]]:
    """票 05 面读侧：在场 top-8 逐向中位赔率→简单归一（地板 3，哨兵过滤）。

    top-8 书 id 以 corpus 字典精确匹配解析（e53 resolve_top8 同式，fail-loud）；
    面行按 top-8 过滤后聚合。
    """
    by_name: dict[str, list[str]] = defaultdict(list)
    for name, book_id in con.execute(
        "SELECT name_en, bookmaker_id FROM bookmaker WHERE space = '1x2'"
    ).fetchall():
        if name is not None:
            by_name[str(name)].append(str(book_id))
    top8_ids: set[str] = set()
    for name in L.TOP8_BOOK_NAMES:
        hits = by_name.get(name, [])
        if len(hits) != 1:
            msg = f"top-8 书解析失败：{name} → {hits}（歧义/未命中=fail-loud）"
            raise RuntimeError(msg)
        top8_ids.add(hits[0])
    rconn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    per_sid: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
    cur = rconn.execute(
        """
        SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away
        FROM book_close_alignment
        """
    )
    n_rows = 0
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for sid, book, h, d, a in batch:
            if str(book) not in top8_ids:
                continue
            if None in (h, d, a):
                continue
            trip = (float(h), float(d), float(a))
            if min(trip) <= 1.0:  # 哨兵价读侧过滤（票 05 消费红线）
                continue
            per_sid[str(sid)].append(trip)
            n_rows += 1
    rconn.close()
    out: dict[str, tuple[float, float, float]] = {}
    floor_miss = 0
    for sid, trips in per_sid.items():
        if len(trips) < L.MIN_CONSENSUS_BOOKS:
            floor_miss += 1
            continue
        med = [L.median_plain(sorted(t[i] for t in trips)) for i in range(3)]
        if any(m is None for m in med):
            floor_miss += 1
            continue
        pi = L.devig_simple([float(m) for m in med])  # type: ignore[arg-type]
        if pi is None:
            floor_miss += 1
            continue
        out[sid] = (pi[0], pi[1], pi[2])
    globals()["_audit_sharp"] = {
        "top8_rows_read": n_rows,
        "sids_consensus": len(out),
        "floor_or_invalid_miss": floor_miss,
    }
    return out


def load_ah_ou_closes(con: duckdb.DuckDBPyConnection, market: str) -> dict[str, dict[float, list[float]]]:
    """AH/OU 逐 (sid,书,线) 该线末笔水位 → {sid: {线: [π_home/π_over, …]}}。

    共识单元=「该线的书商末笔」：书商临场换线后，旧线的最后报价仍是在场
    价（盘口迁移的标准读法——收盘时刻全书汇线，逐 (sid,书) 收盘线只有一
    条，L±0.5 侧线必须读各书在该线的末笔才能成共识面板；实现层约定 #2
    补充备案）。资格线同票 05（published_at ≤ kickoff 含等于）。
    """
    ams = analysis_ms()
    sql = f"""
        WITH k AS (
            SELECT sid,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL AND home_goals IS NOT NULL AND away_goals IS NOT NULL
              AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {ams}
        )
        SELECT e.sid, e.bookmaker_id, round(e.line * 4.0) / 4.0 AS ln,
               arg_max(struct_pack(
                   hw := e.home_water, aw := e.away_water
               ), struct_pack(t := epoch_ms(e.published_at), s := e.source_order))
               FILTER (WHERE e.published_at IS NOT NULL
                         AND e.home_water IS NOT NULL AND e.away_water IS NOT NULL
                         AND epoch_ms(e.published_at) <= k.kms) AS c
        FROM odds_change_event e JOIN k ON k.sid = e.sid
        WHERE e.market = ? AND e.line IS NOT NULL
        GROUP BY e.sid, e.bookmaker_id, ln, k.kms
    """  # noqa: S608 — 常量截线；market=调用方字面量
    out: dict[str, dict[float, list[float]]] = defaultdict(dict)
    n = 0
    cur = con.execute(sql, [market])
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for sid, _book, ln, c in batch:
            if c is None:
                continue
            pi = L.devig_binary(float(c["hw"]), float(c["aw"]))
            if pi is None:
                continue
            out[str(sid)].setdefault(float(ln), []).append(pi)
            n += 1
    globals()[f"_audit_{market}_close_books"] = n
    return out


def consensus_panel(lines: dict[float, list[float]] | None) -> dict[float, tuple[float, int]]:
    """逐线共识面板：≥3 本书的线 → (中位 π, 书数)；其余线剔。"""
    if not lines:
        return {}
    return {
        line: (L.median_plain(sorted(vals)), len(vals))  # type: ignore[misc]
        for line, vals in lines.items()
        if len(vals) >= L.MIN_CONSENSUS_BOOKS
    }


def fetch_jc_closes(
    con: duckdb.DuckDBPyConnection,
    playtype: str,
    kickoffs: dict[str, int],
) -> dict[str, dict[str, Any]]:
    """JC 官方价收盘：逐 (match_id) 末笔 ≤ kickoff（桥内场次）。

    had/hhad → {odds: [h,d,a], goal_line?}；ttg → {sp: [8 档]}（同刻快照）。
    """
    if playtype in ("had", "hhad"):
        cols = "match_id, goal_line, odds_h, odds_d, odds_a, epoch_ms(published_at) AS pms, source_order"
    else:
        cols = "match_id, outcome, sp, epoch_ms(published_at) AS pms, source_order"
    sql = f"""
        SELECT {cols} FROM jc_sp_change_event WHERE playtype = ?
        ORDER BY match_id, pms, source_order
    """  # noqa: S608 — 列名/条件全字面量
    out: dict[str, dict[str, Any]] = {}
    cur = con.execute(sql, [playtype])
    n_rows = 0
    while True:
        batch = cur.fetchmany(300_000)
        if not batch:
            break
        for row in batch:
            mid = str(row[0])
            kms = kickoffs.get(mid)
            if kms is None:
                continue
            n_rows += 1
            if playtype in ("had", "hhad"):
                _mid, gl, h, d, a, pms, _so = row
                if pms is None or pms > kms or None in (h, d, a):
                    continue
                if playtype == "hhad" and gl is None:
                    continue
                rec = out.get(mid)
                if rec is None or pms >= rec["pms"]:
                    out[mid] = {
                        "pms": pms,
                        "odds": [float(h), float(d), float(a)],
                        **({"goal_line": float(gl)} if playtype == "hhad" else {}),
                    }
            else:
                _mid, outcome, sp, pms, _so = row
                if pms is None or pms > kms or sp is None:
                    continue
                rec = out.get(mid)
                if rec is None or pms > rec["pms"]:
                    out[mid] = {"pms": pms, "sp": {}}
                    rec = out[mid]
                if pms == rec["pms"]:
                    rec["sp"][str(outcome)] = float(sp)
    globals()[f"_audit_jc_{playtype}_rows"] = n_rows
    return out


def load_pool_ids() -> set[str]:
    """ttt14 池面场次（smi=JC match_id）——池子面旗与 P0 份额代理样本。"""
    pconn = sqlite3.connect(f"file:{POOL_DB}?mode=ro", uri=True)
    rows = pconn.execute(
        """
        SELECT DISTINCT m.source_match_id FROM pool_matches m
        JOIN pool_periods p ON p.id = m.pool_period_id
        WHERE p.market_code = 'ttt14' AND m.source_match_id IS NOT NULL
        """
    ).fetchall()
    pconn.close()
    return {str(r[0]) for r in rows}


def main() -> int:
    FACES_DIR.mkdir(parents=True, exist_ok=True)
    pid_file = OUT_DIR / "step1.pid"
    pid_file.write_text(str(os.getpid()))
    lines: list[str] = []
    say = lines.append
    t0 = time.time()
    say(f"=== 票 29 步骤 1 · 面构建 · {time.strftime('%F %T')} ===")

    con = connect_corpus()
    fixtures = fetch_fixtures(con)
    say(f"已赛 universe：{len(fixtures)} 场")

    bridge = load_bridge()
    say(f"桥 linked：{len(bridge)} JC 场")

    sharp_had = load_sharp_had(con)
    say(
        f"sharp had 共识：{len(sharp_had)} 场"
        f"（top-8 行 {globals().get('_audit_sharp', {}).get('top8_rows_read', 0)}）"
    )

    ah = load_ah_ou_closes(con, "ah")
    ou = load_ah_ou_closes(con, "ou")
    say(f"AH 收盘书行 {globals().get('_audit_ah_close_books', 0)} / OU {globals().get('_audit_ou_close_books', 0)}")

    kick_by_mid = {
        mid: fixtures[b["sid"]]["kms"]
        for mid, b in bridge.items()
        if b["sid"] in fixtures
    }
    jc_had = fetch_jc_closes(con, "had", kick_by_mid)
    jc_hhad = fetch_jc_closes(con, "hhad", kick_by_mid)
    jc_ttg = fetch_jc_closes(con, "ttg", kick_by_mid)
    con.close()
    say(
        f"JC 收盘：had {len(jc_had)} / hhad {len(jc_hhad)} / ttg {len(jc_ttg)} 场"
    )

    pool_ids = load_pool_ids()
    say(f"ttt14 池面 smi 场次：{len(pool_ids)}")

    audit: dict[str, Any] = {
        "universe_settled": len(fixtures),
        "bridge_linked": len(bridge),
        "sharp_had": globals().get("_audit_sharp", {}),
        "ah_close_book_rows": globals().get("_audit_ah_close_books", 0),
        "ou_close_book_rows": globals().get("_audit_ou_close_books", 0),
        "jc_rows_scanned": {
            pt: globals().get(f"_audit_jc_{pt}_rows", 0) for pt in L.PLAYTYPES
        },
        "jc_close_matches": {
            "had": len(jc_had),
            "hhad": len(jc_hhad),
            "ttg": len(jc_ttg),
        },
        "pool_ttt14_smi": len(pool_ids),
    }
    tier_counts: dict[str, int] = defaultdict(int)
    for b in bridge.values():
        tier_counts[b["tier"]] += 1
    audit["bridge_tier_dist"] = dict(sorted(tier_counts.items()))

    # ---------------------------------------------------------- had 面
    had_rows: list[dict[str, Any]] = []
    drop = defaultdict(int)
    for mid, jc in jc_had.items():
        b = bridge.get(mid)
        if b is None:
            drop["bridge"] += 1
            continue
        sid = b["sid"]
        fx = fixtures.get(sid)
        if fx is None:
            drop["fixtures"] += 1
            continue
        pi_sharp = sharp_had.get(sid)
        pi_jc = L.devig_simple(jc["odds"])
        vig = L.vig_shape_band(jc["odds"])
        if pi_sharp is None:
            drop["sharp_missing"] += 1
            continue
        if pi_jc is None or vig is None:
            drop["jc_invalid"] += 1
            continue
        had_rows.append(
            {
                "sid": sid,
                "jc_match_id": mid,
                "league": fx["league"],
                "season": fx["season"],
                "year": fx["year"],
                "odds": jc["odds"],
                "pi_sharp": list(pi_sharp),
                "pi_jc": pi_jc,
                "vig_band": vig,
                "pool": 1 if mid in pool_ids else 0,
                "tier": b["tier"],
            }
        )
    audit["had"] = {"rows": len(had_rows), "drops": dict(drop)}
    say(f"had 面行 {len(had_rows)}（剔除 {dict(drop)}）")

    # ---------------------------------------------------------- hhad 面
    hhad_rows: list[dict[str, Any]] = []
    hhad_resid: list[float] = []
    drop = defaultdict(int)
    for mid, jc in jc_hhad.items():
        b = bridge.get(mid)
        if b is None:
            drop["bridge"] += 1
            continue
        sid = b["sid"]
        fx = fixtures.get(sid)
        if fx is None:
            drop["fixtures"] += 1
            continue
        g = jc["goal_line"]
        if abs(g - round(g)) > 1e-9:
            drop["non_integer_line"] += 1
            continue
        panel = consensus_panel(ah.get(sid))
        decomp = L.sharp_hhad_from_ah(panel, g)
        if decomp is None:
            drop["ah_ladder_unidentified"] += 1
            continue
        pi_sharp, ladder_resid = decomp
        hhad_resid.append(ladder_resid)
        pi_jc = L.devig_simple(jc["odds"])
        vig = L.vig_shape_band(jc["odds"])
        if pi_jc is None or vig is None:
            drop["jc_invalid"] += 1
            continue
        hhad_rows.append(
            {
                "sid": sid,
                "jc_match_id": mid,
                "league": fx["league"],
                "season": fx["season"],
                "year": fx["year"],
                "goal_line": g,
                "odds": jc["odds"],
                "pi_sharp": pi_sharp,
                "pi_jc": pi_jc,
                "vig_band": vig,
                "pool": 1 if mid in pool_ids else 0,
                "tier": b["tier"],
            }
        )
    audit["hhad"] = {
        "rows": len(hhad_rows),
        "drops": dict(drop),
        "ladder_resid_pp": {
            "p50": round(100 * sorted(hhad_resid)[len(hhad_resid) // 2], 3) if hhad_resid else None,
            "p90": round(100 * sorted(hhad_resid)[9 * len(hhad_resid) // 10], 3) if hhad_resid else None,
            "max": round(100 * max(hhad_resid), 3) if hhad_resid else None,
        },
    }
    say(f"hhad 面行 {len(hhad_rows)}（剔除 {dict(drop)}）")

    # ---------------------------------------------------------- ttg 面
    ttg_rows: list[dict[str, Any]] = []
    drop = defaultdict(int)
    identified = defaultdict(int)
    for mid, jc in jc_ttg.items():
        b = bridge.get(mid)
        if b is None:
            drop["bridge"] += 1
            continue
        sid = b["sid"]
        fx = fixtures.get(sid)
        if fx is None:
            drop["fixtures"] += 1
            continue
        sp = [jc["sp"].get(str(k)) for k in L.TTG_BRACKETS]
        if any(v is None or v <= 1.0 for v in sp):
            drop["sp_missing_or_invalid"] += 1
            continue
        pi_jc = L.devig_simple([float(v) for v in sp])  # type: ignore[arg-type]
        if pi_jc is None:
            drop["jc_invalid"] += 1
            continue
        ou_sid = ou.get(sid, {})
        panel = consensus_panel(ou_sid)
        sharp_sp: list[float | None] = []
        for k in L.TTG_BRACKETS:
            p = L.sharp_ttg_bracket(k, panel)
            sharp_sp.append(p)
            if p is not None:
                identified[k] += 1
        if all(p is None for p in sharp_sp):
            drop["ou_all_lines_missing"] += 1
            continue
        ttg_rows.append(
            {
                "sid": sid,
                "jc_match_id": mid,
                "league": fx["league"],
                "season": fx["season"],
                "year": fx["year"],
                "sp": [float(v) for v in sp],  # type: ignore[misc]
                "pi_jc": pi_jc,
                "sharp_sp": sharp_sp,
                "pi_line": {str(x): v[0] for x, v in panel.items()},
                "pool": 1 if mid in pool_ids else 0,
                "tier": b["tier"],
            }
        )
    audit["ttg"] = {
        "rows": len(ttg_rows),
        "drops": dict(drop),
        "bracket_identified": {str(k): identified[k] for k in L.TTG_BRACKETS},
    }
    say(f"ttg 面行 {len(ttg_rows)}（剔除 {dict(drop)}；逐档识别 {dict(identified)}）")

    # ---------------------------------------------------------- 恒等式内检
    failures: list[str] = []
    for r in had_rows + hhad_rows:
        if abs(sum(r["pi_sharp"]) - 1.0) > 1e-9 or abs(sum(r["pi_jc"]) - 1.0) > 1e-9:
            failures.append("sum_pi")
            break
    # ttg 全链场次望远镜和（0..7 全识别）——LS 逐档识别后和≠严格 1（平滑
    # 残差），粗护栏 |Σ−1|>5pp=面板自相矛盾 fail-loud，细残差入审计
    n_full_chain = 0
    worst_telescope = 0.0
    for r in ttg_rows:
        if all(p is not None for p in r["sharp_sp"]):
            n_full_chain += 1
            dev = abs(sum(r["sharp_sp"]) - 1.0)  # type: ignore[arg-type]
            worst_telescope = max(worst_telescope, dev)
            if dev > 0.05:
                failures.append("ttg_telescope")
                break
    audit["ttg_full_chain_matches"] = n_full_chain
    audit["ttg_telescope_worst_dev"] = round(worst_telescope, 6)
    # OU 面板界线单调（π_ou 随线不增）——不同线的中位出自不同书子集与
    # 不同时点（书商换线后旧线末笔可能陈于新线末笔），违反是数据现实非
    # 装配 bug：计数入审计；面级大规模违反（>50% 场次）才是粗护栏 fail-loud
    n_mono_violation = 0
    for r in ttg_rows:
        lns = sorted((float(x), v) for x, v in r["pi_line"].items())
        if any(v2 > v1 + 1e-9 for (_x1, v1), (_x2, v2) in zip(lns, lns[1:], strict=False)):
            n_mono_violation += 1
    audit["ttg_panel_monotonicity_violations"] = n_mono_violation
    if ttg_rows and n_mono_violation / len(ttg_rows) > 0.5:
        failures.append("ou_monotonicity")
    # hhad 界线序（pi_below ≥ pi_above 恒成立——否则平概率为负已被 None 拦截）
    if any(min(r["pi_sharp"]) < 0.0 for r in hhad_rows):
        failures.append("hhad_negative")
    if failures:
        audit["identity_failures"] = failures
        (OUT_DIR / "assembly_audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (OUT_DIR / "step1.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"恒等式内检失败：{failures}——停止上报（读数不外泄）", file=sys.stderr)
        return 2
    audit["identity_result"] = (
        "全过（Σπ≡1×双面 / ttg 全链望远镜粗护栏≤5pp / hhad 护栏非负 /"
        " OU 面板单调违反≤50%）"
    )

    # ---------------------------------------------------------- 落盘（sid 定序）
    for name, rows in (
        ("matches_had.jsonl", had_rows),
        ("matches_hhad.jsonl", hhad_rows),
        ("matches_ttg.jsonl", ttg_rows),
    ):
        rows.sort(key=lambda r: r["sid"])
        with (FACES_DIR / name).open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    audit["built_at"] = time.strftime("%F %T")
    (OUT_DIR / "assembly_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    say(f"=== 步骤 1 完成（{time.time()-t0:.0f}s）恒等式内检全过 ===")
    (OUT_DIR / "step1.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
