#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""票 11 第 2 步（E-46 B 线）：htft6 回填覆盖账——主库只读计数（不跑任何判读统计量）。

红线：本脚本只做覆盖/完整性计数与字段结构盘点（预注册前允许的实测计数，
票面明文）；不算任何假设检验统计量（滚存 vs 非滚存差异、支付函数复算误差、
注数模型等一律不在本步）。

用法（仓库根）：
    uv run --no-sync python .scratch/edge-deep-20261113/research/b-line/coverage_count.py \
        [data/goalx.db]

纪律：sqlite 只读直连（主库 WAL 已 checkpoint、无长写事务——票面前提）；
对 htft6 逐期读 pool_periods/pool_states/pool_matches 与 prize_tiers JSON
（face 键 bqc），按年段（period_no 前两位）聚合。stdout 即覆盖账底稿。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter

DB = sys.argv[1] if len(sys.argv) > 1 else "data/goalx.db"
FACE = "bqc"


def main() -> None:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    rows = con.execute(
        """SELECT p.id AS pid, p.period_no, p.sales_deadline, s.sales_amount,
                  s.rollover_in, s.published_at, s.prize_tiers
           FROM pool_periods p JOIN pool_states s ON s.pool_period_id = p.id
           WHERE p.market_code='htft6' AND s.prize_tiers IS NOT NULL
           ORDER BY CAST(p.period_no AS INTEGER)"""
    ).fetchall()
    match_counts = dict(
        con.execute(
            """SELECT m.pool_period_id, COUNT(*) FROM pool_matches m
               JOIN pool_periods p ON p.id = m.pool_period_id
               WHERE p.market_code='htft6' GROUP BY m.pool_period_id"""
        ).fetchall()
    )
    n_periods_rows = con.execute(
        "SELECT COUNT(*), MIN(period_no), MAX(period_no) FROM pool_periods WHERE market_code='htft6'"
    ).fetchone()
    print("=" * 96)
    print(f"htft6 覆盖账底稿（只读直连 {DB}；读取时刻见文末指纹）")
    print("=" * 96)
    print(
        f"pool_periods(htft6) 总行数 {n_periods_rows[0]}（{n_periods_rows[1]}…{n_periods_rows[2]}）；"
        f"带官方 prize_tiers {len(rows)} 期（=带 bqc 奖级行）"
    )

    # —— 逐期结构盘点 ——
    per: list[dict] = []
    level_counter: Counter[str] = Counter()
    tiers_len_counter: Counter[int] = Counter()
    for r in rows:
        state = json.loads(r["prize_tiers"])
        face = state.get(FACE) or {}
        tiers = face.get("tiers") or []
        sale = face.get("total_sale")
        pool_after = face.get("pool_after")
        t0 = tiers[0] if tiers else {}
        per.append(
            {
                "no": r["period_no"],
                "deadline": r["sales_deadline"],
                "published_at": r["published_at"],
                "sale": sale,
                "pool_after": pool_after,
                "stake_count": t0.get("stake_count"),
                "stake_amount": t0.get("stake_amount"),
                "prize_amount": t0.get("prize_amount"),
                "n_tiers": len(tiers),
                "n_matches": match_counts.get(r["pid"], 0),
                "extra_faces": sorted(set(state) - {FACE}),
            }
        )
        for t in tiers:
            level_counter[str(t.get("level"))] += 1
        tiers_len_counter[len(tiers)] += 1

    # —— 年段表 ——
    print("\n[年段表]（年=period_no 前两位；sale=带销量；pool>0=当期开奖后奖池余额>0；"
          "W>0=一等奖有人中；matches=带完整 6 行对阵）")
    hdr = (
        f"{'年':>4} {'期数':>5} {'带销量':>6} {'pool已知':>7} {'pool>0':>6} "
        f"{'W>0':>5} {'W=0':>5} {'注数已知':>7} {'matches6':>8} {'首期':>6} {'末期':>6} {'空号洞':>6}"
    )
    print(hdr)
    by_year: dict[str, list[dict]] = {}
    for p in per:
        by_year.setdefault(p["no"][:2], []).append(p)
    tot = Counter()
    for yy in sorted(by_year, reverse=True):
        seg = by_year[yy]
        idxs = sorted(int(p["no"][2:]) for p in seg)
        gaps = sorted(set(range(1, idxs[-1] + 1)) - set(idxs))
        c = Counter(
            n=len(seg),
            sale=sum(1 for p in seg if p["sale"] is not None),
            pool_known=sum(1 for p in seg if p["pool_after"] is not None),
            pool_pos=sum(1 for p in seg if (p["pool_after"] or 0) > 0),
            w_pos=sum(1 for p in seg if (p["stake_count"] or 0) > 0),
            w_zero=sum(1 for p in seg if p["stake_count"] == 0),
            stake_known=sum(1 for p in seg if p["stake_count"] is not None),
            m6=sum(1 for p in seg if p["n_matches"] == 6),
        )
        tot.update(c)
        print(
            f"{yy:>4} {c['n']:>5} {c['sale']:>6} {c['pool_known']:>7} {c['pool_pos']:>6} "
            f"{c['w_pos']:>5} {c['w_zero']:>5} {c['stake_known']:>7} {c['m6']:>8} "
            f"{yy+ '%03d' % idxs[0]:>6} {yy+ '%03d' % idxs[-1]:>6} {len(gaps):>6}"
            + (f"  洞={gaps}" if gaps else "")
        )
    print(
        f"{'计':>4} {tot['n']:>5} {tot['sale']:>6} {tot['pool_known']:>7} {tot['pool_pos']:>6} "
        f"{tot['w_pos']:>5} {tot['w_zero']:>5} {tot['stake_known']:>7} {tot['m6']:>8}"
    )

    # —— 奖级结构 ——
    print("\n[奖级结构] level 分布=" + json.dumps(dict(level_counter), ensure_ascii=False)
          + "；每期奖级行数分布=" + json.dumps(dict(tiers_len_counter)))
    extra = [p["no"] for p in per if p["extra_faces"]]
    print(f"bqc 面外多余 face 键期数: {len(extra)}" + (f"（例 {extra[:5]}）" if extra else ""))

    # —— 字段完整性（销量/注数/奖金）——
    no_sale = [p["no"] for p in per if p["sale"] is None]
    print(f"\n[销量] total_sale=null 期数 {len(no_sale)}；年分布="
          + json.dumps(Counter(p[:2] for p in no_sale)))
    first_sale = next((p["no"] for p in per if p["sale"] is not None), None)
    print(f"  最早带销量的期: {first_sale}")
    no_stake = [p["no"] for p in per if p["stake_count"] is None]
    print(f"[注数] stake_count=null 期数 {len(no_stake)}"
          + (f"（例 {no_stake[:10]}）" if no_stake else ""))
    no_prize = [p["no"] for p in per if p["prize_amount"] is None]
    print(f"[奖金] prize_amount=null 期数 {len(no_prize)}"
          + (f"（例 {no_prize[:10]}）" if no_prize else ""))
    # 行内自洽（完整性抽查面，非判读）：单注奖金×注数=奖金总额（容 1 元舍入）
    bad_self = [
        p["no"]
        for p in per
        if p["stake_amount"] is not None
        and p["stake_count"]
        and p["prize_amount"] is not None
        and abs(p["stake_amount"] * p["stake_count"] - p["prize_amount"]) > p["stake_count"]
    ]
    print(f"[自洽] 单注×注数≠奖金总额（容 1 元/注舍入）期数 {len(bad_self)}"
          + (f"（例 {bad_self[:10]}）" if bad_self else ""))
    # states 列与 face 内 pool_after 一致性（rollover_in 列语义=当期开奖后余额）
    rj_col_mismatch = [
        r["period_no"]
        for r, p in zip(rows, per, strict=True)
        if (r["rollover_in"] or 0) != (p["pool_after"] or 0)
    ]
    print(f"[列一致] pool_states.rollover_in 与 bqc.pool_after 不一致期数 {len(rj_col_mismatch)}")
    sa_col_mismatch = [
        r["period_no"]
        for r, p in zip(rows, per, strict=True)
        if (r["sales_amount"] or 0) != (p["sale"] or 0)
    ]
    print(f"[列一致] pool_states.sales_amount 与 bqc.total_sale 不一致期数 {len(sa_col_mismatch)}"
          + (f"（例 {sa_col_mismatch[:10]}）" if sa_col_mismatch else ""))

    # —— 对阵面（kickoff 缺失跳行账）——
    m0 = [p["no"] for p in per if p["n_matches"] == 0]
    print(f"\n[对阵] pool_matches 0 行期数 {len(m0)}；年分布="
          + json.dumps(Counter(p[:2] for p in m0), ensure_ascii=False))
    m_partial = [p["no"] for p in per if 0 < p["n_matches"] < 6]
    print(f"  1–5 行（残缺）期数 {len(m_partial)}" + (f"（例 {m_partial[:10]}）" if m_partial else ""))

    # —— 滚存/非滚存分层计数（仅 n，不碰任何组间统计量）——
    # 两法并报：①E-25 字面=数值排序前驱（跨年顺延计）；②严格连续=前驱恰为 n−1
    # （年首/空号洞后继不计）。era 切片：全档 / 2011+（pool_after 判据自 11 段
    # 起有非零值）/ 16097+（销量可用起点）。
    seq = sorted(per, key=lambda p: int(p["no"]))

    def strata_counts(sub: list[dict], *, rule: str) -> Counter:
        c = Counter(ro=0, non_ro=0, excl=0, ro_sale=0, non_ro_sale=0, ro_w0=0)
        for i, p in enumerate(sub):
            if i == 0:
                c["excl"] += 1  # 首期无前驱（E-25 同款排除）
                continue
            prev = sub[i - 1]
            if rule == "strict" and int(p["no"]) - int(prev["no"]) != 1:
                c["excl"] += 1
                continue
            if (prev["pool_after"] or 0) > 0:
                c["ro"] += 1
                c["ro_sale"] += p["sale"] is not None
                c["ro_w0"] += (p["stake_count"] or 0) == 0
            else:
                c["non_ro"] += 1
                c["non_ro_sale"] += p["sale"] is not None
        return c

    eras = [
        ("全档 06001–26226", seq),
        ("2011+（11 段起 pool_after 有非零值）", [p for p in seq if p["no"] >= "11001"]),
        ("16097+（销量可用段）", [p for p in seq if p["no"] >= "16097"]),
    ]
    print("\n[分层 n]（E-25 判据=前驱 pool_after>0；只计数不算组间统计量）")
    for name, sub in eras:
        for rule in ("sorted", "strict"):
            c = strata_counts(sub, rule=rule)
            print(
                f"  {name} · {rule}：n={len(sub)} 滚存 {c['ro']}（带销量 {c['ro_sale']}）"
                f" + 非滚存 {c['non_ro']}（带销量 {c['non_ro_sale']}）；排除（首期/链断）{c['excl']}"
            )

    # pool>0 ⟺ W=0 恒等式诊断（滚存判据可靠性，era 内）
    print("\n[判据可靠性] pool_after>0 ⟺ W=0（era 内不一致计数；封顶溢出期=W>0 且 pool>0）")
    for name, sub in eras:
        w0_pool0 = [p["no"] for p in sub if (p["stake_count"] or 0) == 0 and not (p["pool_after"] or 0) > 0]
        wpos_poolpos = [p["no"] for p in sub if (p["stake_count"] or 0) > 0 and (p["pool_after"] or 0) > 0]
        print(
            f"  {name}: W=0 且 pool=0 共 {len(w0_pool0)} 期"
            + (f"（例 {w0_pool0[:8]}）" if w0_pool0 else "")
            + f"；W>0 且 pool>0 共 {len(wpos_poolpos)} 期"
            + (f"（={wpos_poolpos}）" if wpos_poolpos else "")
        )

    # —— 派奖行账（U6 标注面：官方数据直接暴露「一等奖派奖」行）——
    boost = []
    for p in per:
        state_row = next(r for r in rows if r["period_no"] == p["no"])
        tiers = (json.loads(state_row["prize_tiers"]).get(FACE) or {}).get("tiers") or []
        b = next((t for t in tiers if "派奖" in str(t.get("level"))), None)
        if b:
            boost.append(
                {
                    "no": p["no"],
                    "w": p["stake_count"],
                    "boost_prize": b.get("prize_amount"),
                    "boost_per_note": b.get("stake_amount"),
                    "sale": p["sale"],
                    "pool_after": p["pool_after"],
                }
            )
    by_y = Counter(b["no"][:2] for b in boost)
    paid = sum(b["boost_prize"] or 0 for b in boost)
    unpaid = [b["no"] for b in boost if (b["w"] or 0) == 0]
    print(
        f"\n[派奖行] 带「一等奖派奖」奖级行 {len(boost)} 期；年分布="
        + json.dumps(dict(by_y))
        + f"；派奖行实付合计 ¥{paid:,.0f}；W=0 未付 {len(unpaid)} 期={unpaid}"
    )
    for b in boost:
        print(
            f"    {b['no']}: W={b['w']:.0f} 派奖总额 ¥{b['boost_prize']:,.0f}"
            f"（单注 ¥{b['boost_per_note']:,.0f}）"
        )

    # —— 单注奖金量级（封顶适用性的字段面事实，非支付函数复算）——
    amounts = [p["stake_amount"] for p in per if p["stake_amount"]]
    ge5m = [p["no"] for p in per if (p["stake_amount"] or 0) >= 5_000_000]
    ge1w = sum(1 for p in per if (p["stake_amount"] or 0) >= 10_000)
    print(
        f"\n[单注奖金（一等奖，W>0 期）] n={len(amounts)}；最大 ¥{max(amounts):,.0f}；"
        f"≥500 万期数 {len(ge5m)}{'=' + ','.join(ge5m) if ge5m else ''}；≥1 万（税线）期数 {ge1w}"
    )

    # —— 邻期差账（空期=官方无数据的期号）——
    print("\n[空号洞]（年顶内缺失期号=官方端点返回无数据/期号未用）")
    for yy in sorted(by_year, reverse=True):
        seg = by_year[yy]
        idxs = set(int(p["no"][2:]) for p in seg)
        top = max(idxs)
        holes = sorted(set(range(1, top + 1)) - idxs)
        if holes:
            print(f"  {yy} 段: 洞={[f'{yy}{h:03d}' for h in holes]}（年顶 {yy}{top:03d}）")

    # —— goals4 / ttt14 顺车账 ——
    for mkt in ("goals4", "ttt14"):
        r2 = con.execute(
            f"""SELECT COUNT(*), MIN(period_no), MAX(period_no) FROM pool_periods
                WHERE market_code='{mkt}'"""
        ).fetchone()
        t2 = con.execute(
            f"""SELECT COUNT(*) FROM pool_periods p JOIN pool_states s
                ON s.pool_period_id=p.id WHERE p.market_code='{mkt}' AND s.prize_tiers IS NOT NULL"""
        ).fetchone()[0]
        no_t = [
            x[0]
            for x in con.execute(
                f"""SELECT p.period_no FROM pool_periods p LEFT JOIN pool_states s
                    ON s.pool_period_id=p.id WHERE p.market_code='{mkt}'
                    AND s.prize_tiers IS NULL ORDER BY CAST(p.period_no AS INTEGER)"""
            )
        ]
        print(f"\n[{mkt}] periods {r2[0]}（{r2[1]}…{r2[2]}）；带官方 prize_tiers {t2}；"
              f"无 tiers 期号={no_t}")

    # —— 指纹 ——
    fp = con.execute(
        "SELECT (SELECT MAX(id) FROM pool_periods),"
        " (SELECT MAX(pool_period_id) FROM pool_states),"
        " (SELECT COUNT(*) FROM pool_sync_runs),"
        " (SELECT MAX(observed_at) FROM pool_sync_runs)"
    ).fetchone()
    import datetime as dt

    print(f"\n[指纹] max(pool_periods.id)={fp[0]} max(pool_states.pool_period_id)={fp[1]} "
          f"pool_sync_runs {fp[2]} 行（最新 observed_at={fp[3]}）；"
          f"读取时刻 {dt.datetime.now().isoformat()}")
    con.close()


if __name__ == "__main__":
    main()
