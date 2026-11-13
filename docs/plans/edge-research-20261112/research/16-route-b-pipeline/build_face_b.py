#!/usr/bin/env python3
"""票 16 · 路线 B 特征面②装配+覆盖账（Seam 3 研究脚本；不产读数不消费窗口）。

规格=冻结预注册 prereg-route-b.md（2026-11-13 人裁冻结）§2/§3/§4/§10——
本驱动实现 §10.7 覆盖账（判读前置件）并落 §10.1–6 事件面缓存（/tmp，可复算）。

数据面（全只读）：
- corpus duckdb（~/goalx-data/duckdb/corpus.duckdb，env GOALX_CORPUS 可覆写）：
  srct odds_change_event（1x2 1.85 亿行——SQL 侧过滤+100 sid 分块，禁全量拉
  内存）/ fixture_universe（kickoff+赛果+赛季）/ jc_sp_change_event(had)；
- bronze JC SP 史（~/goalx-data/bronze/jc/sp_history.ndjson.gz）：E-08 三轮
  配对的 JC 侧（名字+比分自举）；
- 运行库快照 /tmp/goalx-ro-snapshot-16.db（只读 cp，票面专用名）：本票仅
  审计 on_sale 真值面可达性（前向校验面，不作历史判据，§3.6/§8.8）。

场次域：11 联赛同名面配对（§2.2）→ 事件抽取限英伦三联赛（§8.10 搜索空间
边界：非英伦联赛不判读、不抽事件面）；窗归属=kickoff 所在赛季（§4.1）；
embargo=窗界两侧 14 日（界=相邻窗末/首 kickoff 中点，A 线先例）。

产物：
- docs/plans/edge-research-20261112/reports/16-route-b-coverage.json（机器账）；
- /tmp/route_b_cache/b_face_events.json.gz（事件面缓存：9 臂事件+z+主事件
  JC 锚场——fit_route_b.py 消费面；大中间产物不入库，票面验收）；
- /tmp/route_b_cache/b_rb_table.json（r_b 逐书×月表，接口 4）；
- stdout 摘要（reports/16-route-b-coverage.md 素材）。

模式：--smoke N=英伦配对面头 N 场端到端冒烟（管线可执行+计数对账，不产读数）；
缺省=全量装配。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import statistics
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import route_b_lib as rb  # noqa: E402
from route_b_lib import (  # noqa: E402
    ARMS,
    DIRS,
    DIR_IDX,
    EMBARGO_DAYS,
    ENGLISH_LEAGUES,
    SLICES,
    WINDOW_BY_SEASON,
    BooksetFace,
    MatchConsensus,
    RbAccumulator,
    assert_invariants,
    attribute_changes,
    build_jc_face,
    clean_bookset,
    delay_pairing,
    extract_events,
    jc_change_rows,
    load_fixtures,
    load_jc_bronze,
    load_jc_traj,
    load_odds_timelines,
    pair_matches,
    pick_main_event,
    quantiles,
    survival_window,
    z_features,
    z_j_derivable,
)

REPORTS_DIR = HERE.parents[1] / "reports"
DAY_MS = 86_400_000
SEARCH_SEASONS = rb.SEARCH_SEASONS
VAL_SEASONS = rb.VAL_SEASONS
CONF_SEASONS = rb.CONF_SEASONS
JC_HAD_LEAGUES = tuple(rb.LEAGUE_MAP_11.values())


def season_window(season: str) -> str | None:
    w = WINDOW_BY_SEASON.get(season)
    return w if w in ("搜索", "验证", "确认") else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default=os.environ.get("GOALX_CORPUS", str(rb.CORPUS_DEFAULT)))
    parser.add_argument("--bronze", default=str(rb.BRONZE_JC_DEFAULT))
    parser.add_argument("--face-snapshot", default="/tmp/goalx-ro-snapshot-16.db")
    parser.add_argument("--smoke", type=int, default=0, help=">0=英伦配对面头 N 场端到端冒烟")
    args = parser.parse_args()
    corpus = Path(args.corpus)
    t0 = datetime.now(tz=rb.BEIJING)
    say = print

    # ---- 配对（11 联赛；E-08 三轮原样） --------------------------------------
    fixtures = load_fixtures(corpus)
    jc_rows = load_jc_bronze(Path(args.bronze))
    m2s, pair_stats = pair_matches(fixtures, jc_rows)
    fx_by_sid = {f.sid: f for f in fixtures}
    jc_row_by_mid = {r["sid"]: r for r in jc_rows}

    # §8.3 分母复算：11 联赛 JC had 场按首笔年月→窗（配对前的 JC 面全量）
    con = duckdb.connect(str(corpus), read_only=True)
    first_events = con.execute(
        """
        SELECT match_id, league, min(published_at) AS ft
        FROM jc_sp_change_event WHERE playtype='had'
          AND league IN ('英超','英冠','苏超','西甲','德甲','意甲','法甲','葡超','荷甲','比甲','挪超')
        GROUP BY 1, 2
        """
    ).fetchall()
    con.close()
    jc_by_win: Counter[str] = Counter()
    jc_by_win_en: Counter[str] = Counter()
    for _mid, league, ft in first_events:
        y = ft.year + (1 if ft.month >= 7 else 0)  # 赛季年（首笔年月近似，prereg §8.3 同法）
        season = f"{y - 1}-{str(y)[2:]}"
        w = WINDOW_BY_SEASON.get(season)
        if w is None:
            continue
        jc_by_win[w] += 1
        if league in ENGLISH_LEAGUES:
            jc_by_win_en[w] += 1

    # 英伦配对面（事件抽取域=入窗场次；2015/16 热身与 2026/27 未入窗不抽
    # ——B 线 z 为事件时刻信息、无热身史需求，§4.1 窗外不入面）
    s2m = {sid: mid for mid, sid in m2s.items()}
    english_paired = [
        fx
        for sid, mid in s2m.items()
        if (fx := fx_by_sid.get(sid)) is not None
        and fx.league in ENGLISH_LEAGUES
        and season_window(fx.season) is not None
    ]
    english_paired.sort(key=lambda f: (f.kickoff_ms, f.sid))
    # embargo 界（相邻窗末/首 kickoff 中点；A 线先例 头注 §2）
    def kicks(seasons: tuple[str, ...]) -> list[int]:
        return [f.kickoff_ms for f in english_paired if f.season in seasons]

    k_search, k_val, k_conf = kicks(SEARCH_SEASONS), kicks(VAL_SEASONS), kicks(CONF_SEASONS)
    boundaries = [(max(k_search) + min(k_val)) / 2, (max(k_val) + min(k_conf)) / 2]
    embargo_ms = EMBARGO_DAYS * DAY_MS

    if args.smoke:
        # 冒烟切片自首个全覆盖季（2017-18）起——2016/17 srct 书集面部分覆盖
        # （345/1160 场有 1x2 事件），头部多为无书集面，端到端冒烟取有面场次
        pool = [f for f in english_paired if f.season >= "2017-18"]
        english_paired = pool[: args.smoke]
        say(f"[smoke] 截取英伦配对面（入窗、2017-18 起）头 {len(english_paired)} 场（起 {english_paired[0].season}）")

    domain_sids = [f.sid for f in english_paired]
    say(
        f"[pair] 11 联赛 JC 行 {pair_stats['jc_rows']} / universe {pair_stats['eu_rows']}"
        f" → 配对 {len(m2s)}（{pair_stats}）"
    )
    say(
        f"[pair] §8.3 分母复算（JC had 首笔年月）：11 联赛 "
        f"{dict(jc_by_win)}（prereg：搜索 16053/验证 3336/确认 4243）；英伦 "
        f"{dict(jc_by_win_en)}（prereg：5014/1026/1123）"
    )
    say(f"[pair] 英伦配对面（事件抽取域）n={len(english_paired)}；embargo 界 {[datetime.fromtimestamp(b / 1000, tz=rb.BEIJING).isoformat() for b in boundaries]}")

    # ---- JC 轨迹 + srct 轨迹（分块） ----------------------------------------
    jc_traj = load_jc_traj(corpus, [s2m[f.sid] for f in english_paired])
    say(f"[jc] had 轨迹载入 {len(jc_traj)} 场（配对 {len(english_paired)}；缺失 {len(english_paired) - len(jc_traj)}）")

    timelines = load_odds_timelines(corpus, domain_sids, progress=lambda m: say(f"[odds] {m}"))

    # ---- 逐场装配（接口 1–6） -------------------------------------------------
    # 行级缓存限主臂（读数面与全部事件敏感性样本的主设定）；其余臂落逐场计数
    # （§10.2「一次派生齐备」=派生与可派生性入账，非行级落盘——注册读数族
    # 不含 W×K/bk/thr 臂的行级面，见覆盖账「备案」节）。
    rb_acc = RbAccumulator()
    fit_rows: list[dict[str, Any]] = []      # 主臂事件行 + JC 锚场（fit_route_b 消费）
    arm_match_counts: dict[tuple[str, str], dict[str, int]] = {}  # (sid, arm) → J/S/z 非空计数
    per_match: list[dict[str, Any]] = []
    audit_totals: Counter[str] = Counter()
    jc_close_mismatch = 0
    jc_post_kickoff_rows = 0

    for i, fx in enumerate(english_paired):
        moves_cache: dict[float, dict[str, list[rb.Move]]] = {}  # 逐场（同 thr 跨臂共享）
        window = season_window(fx.season)
        embargoed = any(abs(fx.kickoff_ms - b) < embargo_ms for b in boundaries) if window else False
        mid = s2m[fx.sid]
        tl = timelines.get(fx.sid, {})
        face = clean_bookset(tl)
        engine = MatchConsensus(face)
        jcf = build_jc_face(jc_traj.get(mid, []), fx.kickoff_ms)
        jc_post_kickoff_rows += jcf.n_post_kickoff
        # 跨面一致性审计：corpus had 末笔三向 vs bronze close 三向
        brow = jc_row_by_mid.get(mid)
        if jcf.rows and brow is not None:
            if tuple(jcf.rows[-1][1]) != tuple(brow["jc"]):
                jc_close_mismatch += 1
        meta = {
            "sid": fx.sid,
            "match_id": mid,
            "league": fx.league,
            "season": fx.season,
            "window": window,
            "embargoed": embargoed,
            "kickoff_ms": fx.kickoff_ms,
            "n_raw_books": face.n_raw_books,
            "n_onfile": face.n_onfile,
            "jc_rows": len(jcf.rows),
        }
        per_match.append(meta)
        if not face.onfile:
            continue
        changes = jc_change_rows(jcf)
        main_arm_events = None
        for arm, cfg in ARMS.items():
            events, audit = extract_events(
                fx.sid, face, arm,
                bookset_min=int(cfg["bookset"]), thr=float(cfg["thr"]),
                w_min=int(cfg["w_min"]), k=int(cfg["k"]),
                moves_cache=moves_cache,
            )
            for key, v in audit.items():
                audit_totals[f"{arm}.{key}"] += v
            w_ms = int(cfg["w_min"]) * rb.MIN_MS
            if arm == "main":
                main_arm_events = events
                if window == "搜索" and not embargoed:  # r_b 估计面=搜索窗（§3.4）
                    rb_acc.add_match(face, engine, fx.sid, rb.MOVE_THR)
                assert_invariants(face, events, fx.kickoff_ms, cfg)
            main_ev = pick_main_event(events)
            counts: Counter[str] = Counter()
            for ev in events:
                is_main = main_ev is not None and (ev.etype, ev.t, ev.direction) == (main_ev.etype, main_ev.t, main_ev.direction)
                if arm != "main":
                    # 非主臂：可派生性计数（不计值——注册读数族不含其行级面）
                    if ev.etype == "J":
                        counts["J"] += 1
                        counts["zJ_nn"] += int(z_j_derivable(engine, ev, w_ms))
                    else:
                        counts["S"] += 1
                        counts["zS_nn"] += 1
                    continue
                z = z_features(engine, ev, w_ms, shin=is_main)  # Shin 臂只派生主事件面
                if ev.etype == "J":
                    counts["J"] += 1
                    counts["zJ_nn"] += int(z["z_J"] is not None)
                else:
                    counts["S"] += 1
                    counts["zS_nn"] += int(z["z_S"] is not None)
                row: dict[str, Any] = {
                    "sid": fx.sid, "arm": arm, "etype": ev.etype, "t_ms": ev.t,
                    "direction": ev.direction, "n_movers": len(ev.movers),
                    "movers": list(ev.movers) if ev.etype == "J" else [],
                    "is_main": is_main,
                    **z,
                }
                # 主臂：JC 锚场（q(t)/收盘锚/共识锚/执行价——拟合面与存活面消费）
                q_odds = jcf.quote_at(ev.t)
                close_odds = jcf.rows[-1][1] if jcf.rows else None
                cons = engine.at(ev.t)
                d = delay_pairing(ev, jcf)
                attributed = attribute_changes(
                    [e for e in events if e.etype == "J"], changes
                ).get(ev.t) if ev.etype == "J" else None
                if ev.etype == "J":
                    d = delay_pairing(ev, jcf, attributed)
                surv = survival_window(ev, jcf)
                fit_rows.append(
                    {
                        **row,
                        "window": window,
                        "embargoed": embargoed,
                        "league": fx.league,
                        "season": fx.season,
                        "kickoff_ms": fx.kickoff_ms,
                        "outcome": 0 if fx.home_goals > fx.away_goals else (1 if fx.home_goals == fx.away_goals else 2),
                        "q_odds": list(q_odds) if q_odds else None,
                        "jc_close_odds": list(close_odds) if close_odds else None,
                        "consensus_t": list(cons) if cons else None,
                        **{f"delay_{k2}": v2 for k2, v2 in d.items()},
                        **{f"surv_{k2}": v2 for k2, v2 in surv.items()},
                    }
                )
            arm_match_counts[(fx.sid, arm)] = dict(counts)
        if window == "搜索" and not embargoed and main_arm_events:
            rb_acc.add_speeds(
                [e for e in main_arm_events if e.etype == "J"], rb.W_MAIN_MS
            )
        if (i + 1) % 500 == 0:
            say(f"[face] {i + 1}/{len(english_paired)} 场装配完成")

    # ---- r_b 表（接口 4）+ on_sale 前向面可达性审计 ---------------------------
    rb_table = rb_acc.table()
    rb.CACHE_DIR.mkdir(exist_ok=True)
    (rb.CACHE_DIR / "b_rb_table.json").write_text(
        json.dumps(rb_table, ensure_ascii=False), encoding="utf-8"
    )
    on_sale_audit = {"note": "on_sale 真值面=前向一致性校验，不作历史判据（§3.6/§8.8）"}
    try:
        face_conn = sqlite3.connect(f"file:{args.face_snapshot}?mode=ro", uri=True)
        on_sale_audit["sale_statuses_rows"] = face_conn.execute(
            "SELECT count(*) FROM sale_statuses"
        ).fetchone()[0]
        on_sale_audit["sale_statuses_had_rows"] = face_conn.execute(
            "SELECT count(*), min(observed_at), max(observed_at) FROM sale_statuses WHERE market_code='had'"
        ).fetchone()
        face_conn.close()
    except sqlite3.Error as exc:
        on_sale_audit["error"] = str(exc)

    # ---- 覆盖账聚合（接口 7） -------------------------------------------------
    account: dict[str, Any] = {
        "built_at": datetime.now(tz=rb.BEIJING).isoformat(timespec="seconds"),
        "mode": f"smoke(head {args.smoke})" if args.smoke else "full",
        "prereg": "docs/plans/edge-research-20261112/prereg-route-b.md（2026-11-13 冻结）",
        "pairing": {
            "jc_rows_11lg": pair_stats["jc_rows"],
            "universe_rows": pair_stats["eu_rows"],
            "paired": len(m2s),
            "pair_rate_vs_jc": round(len(m2s) / max(pair_stats["jc_rows"], 1), 4),
            "rounds": pair_stats,
            "jc_had_first_event_windows_11lg": dict(jc_by_win),
            "jc_had_first_event_windows_english": dict(jc_by_win_en),
            "english_paired": len(english_paired),
            "jc_traj_missing": len(english_paired) - len(jc_traj),
            "jc_close_mismatch_vs_bronze": jc_close_mismatch,
            "jc_post_kickoff_rows": jc_post_kickoff_rows,
        },
        "bookset_gate_pass_counts": {
            arm: audit_totals[f"{arm}.bookset_gate_pass"] for arm in ARMS
        },
        "slices": {},
        "audit_totals": dict(audit_totals),
        "rb_table_n": len(rb_table),
        "on_sale_forward_surface": on_sale_audit,
    }
    # srct 书集面逐季覆盖审计（2016/17 部分覆盖等数据实况如实入账）
    season_cov: dict[str, dict[str, int]] = {}
    for m in per_match:
        slot = season_cov.setdefault(m["season"], {"paired": 0, "with_odds": 0})
        slot["paired"] += 1
        slot["with_odds"] += int(m["n_raw_books"] > 0)
    account["srct_coverage_by_season_english"] = dict(sorted(season_cov.items()))

    # 逐切片×逐窗：配对面/书集密度/事件面/z 非空/时延配对/存活面 + §4.3 门槛
    meta_by_sid = {m["sid"]: m for m in per_match}
    fit_main = [r for r in fit_rows if r["arm"] == "main"]
    for name, leagues in SLICES.items():
        sids = {m["sid"] for m in per_match if m["league"] in leagues}
        slice_meta = [m for m in per_match if m["league"] in leagues]
        slice_rows = [r for r in fit_main if r["sid"] in sids]
        windows_out: dict[str, Any] = {}
        for window in ("搜索", "验证", "确认"):
            wm = [m for m in slice_meta if m["window"] == window]
            wm_rd = [m for m in wm if not m["embargoed"]]
            wr = [r for r in slice_rows if r["window"] == window and not r["embargoed"]]
            joint = [r for r in wr if r["etype"] == "J"]
            single = [r for r in wr if r["etype"] == "S"]
            main_rows = [r for r in wr if r["is_main"]]
            main_j = [r for r in main_rows if r["etype"] == "J"]
            main_s = [r for r in main_rows if r["etype"] == "S"]
            exec_windows = [r for r in joint if r["surv_executable"]]
            survive = [r["surv_survive_min"] for r in exec_windows]
            no_follow_15 = [r for r in joint if not r["delay_followed"] or (r["delay_delta_min"] or 0) > 15]
            j_sids = {r["sid"] for r in joint}
            windows_out[window] = {
                "paired_matches": len(wm),
                "paired_matches_reading_face": len(wm_rd),
                "embargoed_dropped": len(wm) - len(wm_rd),
                "bookset_density_onfile": quantiles([float(m["n_onfile"]) for m in wm]),
                "gate_pass_50": sum(1 for m in wm if m["n_onfile"] >= 50),
                "gate_pass_30": sum(1 for m in wm if m["n_onfile"] >= 30),
                "gate_pass_100": sum(1 for m in wm if m["n_onfile"] >= 100),
                "joint_events": len(joint),
                "single_events": len(single),
                "matches_with_joint_events": len(j_sids),
                "joint_event_match_coverage": round(len(j_sids) / len(wm_rd), 4) if wm_rd else None,
                "main_events": len(main_rows),
                "main_event_types": {"J": len(main_j), "S": len(main_s)},
                "main_events_with_q": sum(1 for r in main_rows if r["q_odds"] is not None),
                "main_events_with_q_by_type": {
                    "J": sum(1 for r in main_j if r["q_odds"] is not None),
                    "S": sum(1 for r in main_s if r["q_odds"] is not None),
                },
                "main_event_hours_before_kickoff": quantiles(
                    [(r["kickoff_ms"] - r["t_ms"]) / 3.6e6 for r in main_rows]
                ),
                "z_J_nonnull_all_events": sum(1 for r in joint if r["z_J"] is not None),
                "z_S_nonnull_all_events": sum(1 for r in single if r["z_S"] is not None),
                "z_J_nonnull_main_events": sum(1 for r in main_j if r["z_J"] is not None),
                "jc_delay_joint": {
                    "n": len(joint),
                    "on_sale_at_t": sum(1 for r in joint if r["delay_jc_on_sale_at_t"]),
                    "followed": sum(1 for r in joint if r["delay_followed"]),
                    "censored": sum(1 for r in joint if r["delay_jc_on_sale_at_t"] and not r["delay_followed"]),
                    "followed_clean": sum(1 for r in joint if r["delay_followed_clean"]),
                },
                "jc_delay_single": {
                    "n": len(single),
                    "on_sale_at_t": sum(1 for r in single if r["delay_jc_on_sale_at_t"]),
                    "followed": sum(1 for r in single if r["delay_followed"]),
                },
                "survival_joint": {
                    "executable": len(exec_windows),
                    "not_executable": len(joint) - len(exec_windows),
                    "not_executable_reasons": dict(
                        Counter(r["surv_reason"] for r in joint if not r["surv_executable"])
                    ),
                    "survive_min_median": round(statistics.median(survive), 2) if survive else None,
                    "survive_ge_5min": sum(1 for s in survive if s >= 5.0),
                    "no_follow_15min_rate": round(len(no_follow_15) / len(joint), 4) if joint else None,
                },
            }
        search = windows_out["搜索"]
        # §4.3 门槛（读数面=embargo 后）：搜索窗配对 ≥200 且联合主事件面 ≥100。
        # 有效判读样本=主事件且 q(t) 在场（§3.1：无在报价不进主读数样本）——
        # verdict 以有效面判（with_q 口径）；抽取面原值并列供对账。
        j_main_q = search["main_events_with_q_by_type"]["J"]
        account["slices"][name] = {
            "windows": windows_out,
            "entry_threshold": {
                "search_paired_reading_face": search["paired_matches_reading_face"],
                "search_joint_main_events_extracted": search["main_event_types"]["J"],
                "search_joint_main_events_with_q": j_main_q,
                "met_200": search["paired_matches_reading_face"] >= 200,
                "met_100_joint_extracted": search["main_event_types"]["J"] >= 100,
                "met_100_joint_with_q": j_main_q >= 100,
                "verdict": (
                    "进读数族"
                    if search["paired_matches_reading_face"] >= 200 and j_main_q >= 100
                    else "规格注册不判读（§6.6：门槛未达——主读数面以 with_q 有效面判，缺口如实入账）"
                ),
            },
            # §5.3 次读数前置门（搜索窗机械校验：中位 ≥5min 且 15min 未跟率 ≥5%）
            "secondary_gate_check_search": {
                "median_survive_min": search["survival_joint"]["survive_min_median"],
                "no_follow_15min_rate": search["survival_joint"]["no_follow_15min_rate"],
                "met": (
                    (search["survival_joint"]["survive_min_median"] or 0) >= 5.0
                    and (search["survival_joint"]["no_follow_15min_rate"] or 0) >= 0.05
                ),
            },
        }

    # 敏感性臂事件计数（逐臂×逐窗联合/单书面+可派生性；主设定外的派生齐备证明）
    arm_counts: dict[str, dict[str, dict[str, int]]] = {}
    for arm in ARMS:
        arm_counts[arm] = {}
        for window in ("搜索", "验证", "确认"):
            sids_w = {m["sid"] for m in per_match if m["window"] == window and not m["embargoed"]}
            agg = Counter()
            for (sid, a), c in arm_match_counts.items():
                if a == arm and sid in sids_w:
                    agg.update(c)
            arm_counts[arm][window] = {
                "J": agg["J"], "S": agg["S"],
                "zJ_nonnull": agg["zJ_nn"], "zS_nonnull": agg["zS_nn"],
            }
    account["arm_event_counts"] = arm_counts

    # ---- 落盘 -----------------------------------------------------------------
    rb.CACHE_DIR.mkdir(exist_ok=True)
    payload = {
        "built_at": account["built_at"],
        "mode": account["mode"],
        "per_match": per_match,
        "fit_rows": fit_rows,
        "audit_totals": dict(audit_totals),
    }
    with gzip.open(rb.CACHE_DIR / "b_face_events.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    if not args.smoke:
        REPORTS_DIR.mkdir(exist_ok=True)
        out = REPORTS_DIR / "16-route-b-coverage.json"
        out.write_text(json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8")
        say(f"coverage JSON → {out}")
    say(f"face cache → {rb.CACHE_DIR / 'b_face_events.json.gz'}（fit_rows={len(fit_rows)}）")
    say(f"r_b 表 → {rb.CACHE_DIR / 'b_rb_table.json'}（{len(rb_table)} 行）")
    say(f"装配耗时 {(datetime.now(tz=rb.BEIJING) - t0).total_seconds():.0f}s")

    # stdout 摘要（md 报告素材）
    say("== 配对审计 ==")
    say(json.dumps(account["pairing"], ensure_ascii=False))
    say("== 逐切片×逐窗主设定覆盖 ==")
    for name, entry in account["slices"].items():
        say(f"--- {name} ---")
        for window, w in entry["windows"].items():
            say(
                f"{window}: 配对 {w['paired_matches']}（读面 {w['paired_matches_reading_face']}"
                f"/embargo {w['embargoed_dropped']}） 密度 {w['bookset_density_onfile']}"
                f" 门50/30/100={w['gate_pass_50']}/{w['gate_pass_30']}/{w['gate_pass_100']}"
                f" J={w['joint_events']} S={w['single_events']}"
                f" 主事件={w['main_events']}{w['main_event_types']}"
                f" 主事件q在场={w['main_events_with_q']}{w['main_events_with_q_by_type']}"
                f" 距开球h={w['main_event_hours_before_kickoff']}"
                f" zJ非空(全/主)={w['z_J_nonnull_all_events']}/{w['z_J_nonnull_main_events']}"
                f" 时延J on_sale/follow/cens={w['jc_delay_joint']['on_sale_at_t']}/{w['jc_delay_joint']['followed']}/{w['jc_delay_joint']['censored']}"
                f" 存活J exec={w['survival_joint']['executable']}"
                f" med={w['survival_joint']['survive_min_median']}min"
                f" 15min未跟率={w['survival_joint']['no_follow_15min_rate']}"
            )
        say(f"门槛判定：{entry['entry_threshold']}")
        say(f"次读数前置门（搜索窗）：{entry['secondary_gate_check_search']}")
    say("== 敏感性臂事件计数（读面） ==")
    say(json.dumps(account["arm_event_counts"], ensure_ascii=False))
    say("== 审计总量（主臂） ==")
    say(json.dumps({k: v for k, v in audit_totals.items() if k.startswith("main.")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
