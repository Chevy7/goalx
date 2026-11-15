#!/usr/bin/env python3
"""票 35 · 步骤 1：复现门 + E-62 had 面原样重建（赛果字段并入，盲于判据）。

两级复现门（fail-loud，任何一门不过=立即停止，禁换设计自修——E-55/E-65
01_gate 同款）：

- **门 A（票 05/06 面金值）**：book_close_alignment face rows=8,470,926 /
  invalid_odds_rows=64 / 恰等 kickoff (sid,书) 对=20,941 / top-8×14 覆盖
  min≥0.987（meets_threshold）+ 桥 jc_srct_identity linked=29,943。
- **门 B（E-62 had 面金值，池无关字段全门）**：桥 linked 29,943 / sharp
  had 共识 43,743 场（top-8 行 349,622，地板/哨兵弃 5）/ JC had 收盘
  28,326 场 / had 面行 23,768（剔除 sharp_missing 4,558）/ had 观测
  71,304 / 欧罗巴杯 map② 两格 n·tilt·|gap|·vig·遮蔽向逐位复现。

面=E-62 步骤 1 had 臂逐字重建（``e62_lib`` 同函数同源；池面不消费=备案 1，
pool 旗恒 0；hhad/ttg 臂不消费）+ 赛果 hg/ag 字段并入（步骤 2 判据侧用）。
恒等式内检（Σπ≡1 双面，E-62 同款）。产物=``.scratch/fm35-out/``：
faces/matches_had_e66.jsonl + 35-gate.json + step1.log。

用法（worktree 根）：
uv run --no-sync python docs/plans/feature-mining-20261115/research/35-e66-europa/01_gate_face.py
"""

from __future__ import annotations

import importlib.util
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
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

import e66_lib as G  # noqa: E402
import e62_lib as L  # noqa: E402

OUT_DIR = Path(os.environ.get("FM35_OUT", HERE.parents[4] / ".scratch" / "fm35-out"))
FACES_DIR = OUT_DIR / "faces"
RESEARCH_DB = Path(os.environ.get("FM35_RESEARCH_DB", HERE.parents[4] / "data" / "goalx-research.db"))

FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str) -> bool:
    status = "PASS" if ok else "FAIL"
    print(f"  [{status}] {name}: {detail}")
    if not ok:
        FAILURES.append(f"{name}: {detail}")
    return ok


def load_step2() -> Any:
    """票 29 step2_maps 按路径装载（explode_triple/build_map2 逐字复用）。"""
    spec = importlib.util.spec_from_file_location(
        "e62_step2", HERE.parent / "29-e62-maps" / "step2_maps.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("step2_maps 装载失败")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


# ---------------- E-62 步骤 1 had 臂逐字重建（池面不消费；hg/ag 并入） ----------------


def fetch_fixtures(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, Any]]:
    """已赛 universe（比分齐+早于分析日）——E-62 step1.fetch_fixtures 逐字。"""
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
    """票 06 桥 linked 行——E-62 step1.load_bridge 逐字（本地重建库）。"""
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
    """top-8 逐向中位→简单归一 sharp 共识——E-62 step1.load_sharp_had 逐字。"""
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
        "SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away FROM book_close_alignment"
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


def fetch_jc_had_closes(
    con: duckdb.DuckDBPyConnection,
    kickoffs: dict[str, int],
) -> dict[str, dict[str, Any]]:
    """JC had 收盘（≤kickoff 末笔，同刻 source_order 后行胜）——E-62 逐字。"""
    sql = """
        SELECT match_id, goal_line, odds_h, odds_d, odds_a,
               epoch_ms(published_at) AS pms, source_order
        FROM jc_sp_change_event WHERE playtype = 'had'
        ORDER BY match_id, pms, source_order
    """  # noqa: S608 — 列名/条件全字面量
    out: dict[str, dict[str, Any]] = {}
    cur = con.execute(sql)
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
            _mid, _gl, h, d, a, pms, _so = row
            if pms is None or pms > kms or None in (h, d, a):
                continue
            rec = out.get(mid)
            if rec is None or pms >= rec["pms"]:
                out[mid] = {"pms": pms, "odds": [float(h), float(d), float(a)]}
    globals()["_audit_jc_had_rows"] = n_rows
    return out


def main() -> int:
    FACES_DIR.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    say = lines.append
    t0 = time.time()
    say(f"=== 票 35 步骤 1 · 复现门+面重建 · {time.strftime('%F %T')} ===")

    report: dict[str, Any] = {
        "gate_run_at": time.strftime("%F %T"),
        "research_db": str(RESEARCH_DB),
        "pool_face": "not_consumed（E-25 红线随行标注；E-62 池列不在复现门）",
    }

    rconn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)

    # ------------------------------------------------ 门 A：票 05/06 面金值
    print("== 门 A：票 05/06 面金值 ==")
    rows = rconn.execute("SELECT COUNT(*) FROM book_close_alignment").fetchone()[0]
    check("face rows 8.47M", rows == G.GOLD_BOOK_CLOSE_ROWS, f"rows={rows}（金值 {G.GOLD_BOOK_CLOSE_ROWS}）")
    invalid = rconn.execute(
        """
        SELECT COUNT(*) FROM book_close_alignment
        WHERE odds_home <= 1.0 OR odds_draw <= 1.0 OR odds_away <= 1.0
        """
    ).fetchone()[0]
    check("invalid_odds_rows=64", invalid == G.GOLD_INVALID_ODDS_ROWS, f"invalid={invalid}（金值 {G.GOLD_INVALID_ODDS_ROWS}）")
    equal_ko = rconn.execute(
        "SELECT COUNT(*) FROM book_close_alignment WHERE published_at = kickoff_utc"
    ).fetchone()[0]
    check(
        "equal-kickoff pairs=20,941",
        equal_ko == G.GOLD_EQUAL_KICKOFF_PAIRS,
        f"pairs={equal_ko}（金值 {G.GOLD_EQUAL_KICKOFF_PAIRS}）",
    )
    linked = rconn.execute(
        "SELECT COUNT(*) FROM jc_srct_identity WHERE status = 'linked'"
    ).fetchone()[0]
    check("桥 linked=29,943", linked == G.E62_GOLD_FACE["bridge_linked"], f"linked={linked}（金值 {G.E62_GOLD_FACE['bridge_linked']}）")
    report["gate_a"] = {
        "book_close_rows": rows,
        "invalid_odds_rows": invalid,
        "equal_kickoff_pairs": equal_ko,
        "bridge_linked": linked,
    }
    rconn.close()

    # 覆盖账（独立复算，E-65 门 3 同则）
    from goalx_backend.config import get_settings  # noqa: E402
    from goalx_backend.data.close_alignment import coverage_account  # noqa: E402
    from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

    settings = get_settings()
    duck_con = duckdb.connect(str(settings.corpus_root / "duckdb" / "corpus.duckdb"), read_only=True)
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    rconn2 = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    account = coverage_account(rconn2, duck_con)
    rconn2.close()
    min_cell = account.get("min_cell", {})
    check(
        "top-8×14 覆盖 ≥0.987",
        bool(account.get("meets_threshold")) and float(min_cell.get("coverage", 0.0)) >= G.GOLD_COVERAGE_MIN,
        f"min_cell={min_cell} meets={account.get('meets_threshold')}",
    )
    report["gate_a"]["coverage_min_cell"] = min_cell
    duck_con.close()

    # ------------------------------------------------ 面重建（E-62 had 臂逐字）
    con = connect_corpus()
    fixtures = fetch_fixtures(con)
    say(f"已赛 universe：{len(fixtures)} 场")
    bridge = load_bridge()
    say(f"桥 linked：{len(bridge)} JC 场")
    sharp_had = load_sharp_had(con)
    sharp_audit = dict(globals().get("_audit_sharp", {}))
    say(f"sharp had 共识：{sharp_audit.get('sids_consensus', 0)} 场（top-8 行 {sharp_audit.get('top8_rows_read', 0)}）")
    kick_by_mid = {
        mid: fixtures[b["sid"]]["kms"]
        for mid, b in bridge.items()
        if b["sid"] in fixtures
    }
    jc_had = fetch_jc_had_closes(con, kick_by_mid)
    con.close()
    say(f"JC 收盘：had {len(jc_had)} 场")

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
                "hg": fx["hg"],
                "ag": fx["ag"],
                "odds": jc["odds"],
                "pi_sharp": list(pi_sharp),
                "pi_jc": pi_jc,
                "vig_band": vig,
                "pool": 0,  # 池面不消费（备案 1）；恒 0 旗保持 E-62 面形状
                "tier": b["tier"],
            }
        )
    say(f"had 面行 {len(had_rows)}（剔除 {dict(drop)}）")

    # 恒等式内检（E-62 同款 fail-loud）
    for r in had_rows:
        if abs(sum(r["pi_sharp"]) - 1.0) > 1e-9 or abs(sum(r["pi_jc"]) - 1.0) > 1e-9:
            msg = "恒等式内检失败：Σπ≠1——停止上报（读数不外泄）"
            raise RuntimeError(msg)

    # 落盘（sid 定序=E-62 同款，保证下游求和序=金值复现序）
    had_rows.sort(key=lambda r: r["sid"])
    face_path = FACES_DIR / "matches_had_e66.jsonl"
    with face_path.open("w", encoding="utf-8") as fh:
        for r in had_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # ------------------------------------------------ 门 B：E-62 金值复现
    print("== 门 B：E-62 had 面金值（池无关字段全门） ==")
    gold = G.E62_GOLD_FACE
    check("桥 linked", linked == gold["bridge_linked"], f"{linked}（金值 {gold['bridge_linked']}）")
    check(
        "sharp had 共识场",
        sharp_audit.get("sids_consensus") == gold["sharp_had_sids"],
        f"{sharp_audit.get('sids_consensus')}（金值 {gold['sharp_had_sids']}；地板/哨兵弃 {sharp_audit.get('floor_or_invalid_miss')}）",
    )
    check(
        "sharp top-8 面行",
        sharp_audit.get("top8_rows_read") == gold["sharp_top8_rows"],
        f"{sharp_audit.get('top8_rows_read')}（金值 {gold['sharp_top8_rows']}）",
    )
    check(
        "JC had 收盘场",
        len(jc_had) == gold["jc_had_close_matches"],
        f"{len(jc_had)}（金值 {gold['jc_had_close_matches']}）",
    )
    check(
        "had 面行",
        len(had_rows) == gold["had_rows"],
        f"{len(had_rows)}（金值 {gold['had_rows']}）",
    )
    check(
        "had 剔除 sharp_missing",
        drop.get("sharp_missing", 0) == gold["had_drop_sharp_missing"],
        f"{drop.get('sharp_missing', 0)}（金值 {gold['had_drop_sharp_missing']}；全剔除 {dict(drop)}）",
    )

    step2 = load_step2()
    obs_had = step2.explode_triple(had_rows, "had")
    check(
        "had 观测",
        len(obs_had) == gold["had_obs"],
        f"{len(obs_had)}（金值 {gold['had_obs']}）",
    )
    map2 = step2.build_map2(obs_had)
    europa = {c["band"]: c for c in map2["cells"] if c["league"] == G.LEAGUE}
    for band, cell_gold in G.E62_GOLD_EUROPA_CELLS.items():
        got = europa.get(band)
        if got is None:
            check(f"欧罗巴 {L.BAND_LABELS[band]} 格", False, "map② 缺格")
            continue
        ok = (
            got["n"] == cell_gold["n"]
            and abs(got["mean_tilt_pp"] - cell_gold["mean_tilt_pp"]) < 1e-9
            and abs(got["mean_abs_gap_pp"] - cell_gold["mean_abs_gap_pp"]) < 1e-9
            and abs(got["mean_vig_band_pp"] - cell_gold["mean_vig_band_pp"]) < 1e-9
            and got["shade_dir"] == cell_gold["shade_dir"]
        )
        check(
            f"欧罗巴 {L.BAND_LABELS[band]} 格金值",
            ok,
            f"n={got['n']}/{cell_gold['n']} tilt={got['mean_tilt_pp']:.6f}/{cell_gold['mean_tilt_pp']:.6f} "
            f"|gap|={got['mean_abs_gap_pp']:.6f}/{cell_gold['mean_abs_gap_pp']:.6f} "
            f"vig={got['mean_vig_band_pp']:.6f}/{cell_gold['mean_vig_band_pp']:.6f} "
            f"dir={got['shade_dir']}/{cell_gold['shade_dir']}",
        )

    report["gate_b"] = {
        "sharp_had": sharp_audit,
        "jc_had_rows_scanned": globals().get("_audit_jc_had_rows", 0),
        "jc_had_close_matches": len(jc_had),
        "had_rows": len(had_rows),
        "had_drops": dict(drop),
        "had_obs": len(obs_had),
        "europa_map2_cells": {
            str(band): {
                k: europa[band][k]
                for k in ("n", "mean_tilt_pp", "mean_abs_gap_pp", "mean_vig_band_pp", "shade_dir")
            }
            for band in G.E62_GOLD_EUROPA_CELLS
        },
        "identity_result": "全过（Σπ≡1 双面）",
    }
    report["face_path"] = str(face_path)
    report["built_at"] = time.strftime("%F %T")

    (OUT_DIR / "35-gate.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (OUT_DIR / "step1.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if FAILURES:
        print(f"\n== 复现门 FAIL（{len(FAILURES)} 项）——停止读数，禁自修 ==")
        for f in FAILURES:
            print(f"  - {f}")
        return 2
    print(f"\n== 复现门全过（{time.time()-t0:.0f}s）：fade 格构造放行 ==")
    print(f"门账落盘：{OUT_DIR / '35-gate.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
