#!/usr/bin/env python3
"""票 28 · 步骤 4：金值自测（fail-loud 复现门；任一断言失败=退出码 2）。

覆盖面：

1. devig 恒等式（1x2 Σπ≡1；二值 π∈(0,1)）+ 手算金值；
2. max-|腿| 标量化金值（含全零向量→None）；
3. E-52 LOO 分歧手算金值（3 书面板）；
4. AUC 金值（Mann-Whitney U 手算对照）；
5. 符号检验金值（binomtest 已知值）；
6. 幅度斜率 HC1 金值（小型样本闭式对照）；
7. BH 生产助手金值（step-up 单调化+占位补齐语义）；
8. tz 契约（北京 naive → Asia/Shanghai → UTC，duckdb 表达式=stdlib）；
9. **复现门**：faces gz 重载 → 步骤 3 统计全 9 格重算 → 与机器账逐位对照
   （读数可复算，#35）；经济 EV 补账同式复算对照；
10. PIT 再断言：面行全集 max(特征 ts) ≤ t_6h < kickoff、收盘 ts ≤ kickoff；
11. 独立样本再算：sid=1160227（ou）三锚/漂移/特征以独立 SQL 复算对照面行
    （装配语义防回归）。
"""

from __future__ import annotations

import gzip
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e61_lib as L  # noqa: E402
import step3_stats as S3  # noqa: E402

REPORTS = HERE.parents[1] / "reports"
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    status = "ok" if cond else "FAIL"
    print(f"  [{status}] {name}{('——' + detail) if detail and not cond else ''}")
    if not cond:
        FAILURES.append(name)


def close(a: float | None, b: float | None, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol


def main() -> int:
    print("== 1. devig 恒等式与金值 ==")
    p3 = L.devig_simple3(2.0, 3.5, 4.0)
    check("1x2 Σπ≡1", abs(sum(p3) - 1.0) < 1e-12)
    # 手算：1/2=.5, 1/3.5≈.2857142857, 1/4=.25 → 归一
    ex = 0.5 + 1 / 3.5 + 0.25
    check("1x2 金值", close(p3[0], 0.5 / ex, 1e-12) and close(p3[2], 0.25 / ex, 1e-12))
    check("哨兵价→None", L.devig_simple3(1.0, 3.5, 4.0) is None)
    pb = L.devig_binary(0.98, 0.88)
    rh, ra = 1 / 1.98, 1 / 1.88
    check("二值金值", close(pb, rh / (rh + ra), 1e-12))
    check("二值区间", 0.0 < pb < 1.0)
    check("无效水位→None", L.devig_binary(0.0, 0.88) is None)

    print("== 2. max-|腿| 标量化 ==")
    check("金值", L.scalarize_maxleg((0.1, -0.3, 0.2)) == (1, -0.3))
    check("全零→None", L.scalarize_maxleg((0.0, 0.0, 0.0)) is None)
    check("空→None", L.scalarize_maxleg([]) is None)

    print("== 3. E-52 LOO 分歧金值 ==")
    # 3 书单腿：π=(0.4, 0.5, 0.6)。d=π_b−mean(其他两书)：
    # 0.4−0.55=−0.15 / 0.5−0.50=0 / 0.6−0.45=+0.15 → mean|d|=0.10→10pp
    disp = L.loo_dispersion({"a": (0.4,), "b": (0.5,), "c": (0.6,)})
    check("手算 mean|d|", close(disp[0], 10.0, 1e-9))
    check("面板地板 <3→None", L.loo_dispersion({"a": (0.4,), "b": (0.5,)}) is None)

    print("== 4. AUC 金值 ==")
    f = np.array([0.9, 0.8, 0.7, 0.3, 0.2, 0.1])
    y = np.array([1, 1, -1, 1, -1, -1])
    a = S3.auc_reading(f, y)
    # 手算：x1={0.9,0.8,0.3}, x0={0.7,0.2,0.1}；U=胜对数：
    # 0.9>三、0.8>三、0.3>2（0.2,0.1）→ U=8/9
    check("AUC=8/9", close(a["auc"], 8 / 9, 1e-6), str(a["auc"]))

    print("== 5. 符号检验金值 ==")
    s = S3.sign_reading(np.array([0.5, -0.5, 0.5, 0.5, 0.5]), np.array([1, -1, 1, -1, 1]))
    # k=4, n=5 → 双侧二项 p=2·P(X≥4)=2·(5+1)/32=0.375
    check("k=4/n=5", s["k"] == 4 and s["n"] == 5)
    check("p=0.375", close(s["p"], 0.375, 1e-12))
    check("零特征行剔除", S3.sign_reading(np.array([0.0, 1.0]), np.array([1, -1]))["n"] == 1)

    print("== 6. 幅度斜率 HC1 金值 ==")
    f = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    mag = np.array([2.0, 2.2, 2.6, 3.4, 3.8])
    sl = S3.slope_reading(f, mag)
    z = (f - f.mean()) / f.std()
    beta = float(np.polyfit(z, mag, 1)[0])
    check("OLS 斜率=闭式", close(sl["slope_pp_per_sd"], beta, 1e-6))
    # HC1 手算
    x = np.column_stack([np.ones(5), z])
    resid = mag - x @ np.array([np.linalg.lstsq(x, mag, rcond=None)[0][0], beta])
    meat = x.T @ ((resid**2)[:, None] * x)
    bread = np.linalg.inv(x.T @ x)
    hc1 = bread @ meat @ bread * 5 / 3
    check("HC1 se=闭式", close(sl["se"], math.sqrt(hc1[1, 1]), 1e-6))

    print("== 7. BH 生产助手金值 ==")
    adj = L.bh_adjust([("a", 0.01), ("b", 0.04), ("c", 0.03)])
    # 排序 p=(.01,.03,.04) m=3：adj= min(1, .04·3/3)=.04 → c=.04；
    # b=min(.04, .03·3/2=.045)=.04；a=min(.04, .01·3/1=.03)=.03
    check("step-up 单调化", close(adj["a"], 0.03, 1e-12) and close(adj["b"], 0.04, 1e-12)
          and close(adj["c"], 0.04, 1e-12))
    adj9 = L.bh_adjust([("a", 0.01), ("b", 1.0), ("c", 1.0), ("d", 1.0)])
    check("p=1 占位不改真实候选秩次", close(adj9["a"], 0.04, 1e-12))

    print("== 8. tz 契约 ==")
    import duckdb

    con = duckdb.connect()
    got = con.execute(
        "SELECT epoch_ms(TIMESTAMP '2016-01-15 19:30' AT TIME ZONE 'Asia/Shanghai')"
    ).fetchone()[0]
    want = int(
        datetime(2016, 1, 15, 19, 30, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp() * 1000
    )
    check("北京 naive→UTC 与 stdlib 一致", int(got) == want, f"{got} vs {want}")
    con.close()

    print("== 9. 复现门（faces gz → 全 9 格重算 vs 机器账）==")
    rows = [json.loads(l) for l in gzip.open(L.FACES_GZ, "rt")]
    ledger = json.loads((REPORTS / "28-e61-stats.json").read_text())
    cells = {}
    for market in L.MARKETS:
        mr = [r for r in rows if r["market"] == market]
        for fname in ("f1", "f2", "f3"):
            both = [
                r for r in mr
                if S3.fvalue(r, fname) is not None and r["tgt"]
            ]
            f = np.array([S3.fvalue(r, fname) for r in both])  # type: ignore[arg-type]
            y = np.array([r["tgt"]["sgn"] for r in both])
            mag = np.array([r["tgt"]["mag"] for r in both])
            cells[f"{fname}:{market}"] = {
                "n": len(both),
                "auc_p": S3.auc_reading(f, y)["p"],
                "sign_p": S3.sign_reading(f, y)["p"] if fname != "f2" else None,
                "slope_p": S3.slope_reading(f, mag)["p"],
            }
    for key, rec in cells.items():
        c = ledger["cells"][key]
        okn = rec["n"] == c["n_direction"]
        oka = close(rec["auc_p"], c["auc"]["p"], 1e-12)
        oks = rec["sign_p"] is None or close(rec["sign_p"], c["sign"]["p"], 1e-12)
        oksl = close(rec["slope_p"], c["slope"]["p"], 1e-12)
        check(f"复现 {key}", okn and oka and oks and oksl,
              f"n={rec['n']}/{c['n_direction']} auc={rec['auc_p']}/{c['auc']['p']}")
    # 经济 EV 补账复算
    ev = json.loads((REPORTS / "28-e61-econ-ev.json").read_text())
    for fname in ("f1", "f3"):
        for market in L.MARKETS:
            mr = [r for r in rows if r["market"] == market]
            vals2 = []
            for r in mr:
                v = S3.fvalue(r, fname)
                if v is None or r["tgt"] is None or r["d6_vec"] is None:
                    continue
                vals2.append(
                    np.sign(v) * r["d6_vec"][int(r[fname]["leg"]) if market == "1x2" else 0]
                )
            got_ev = ev["unconditional_ev"][f"{fname}:{market}"]
            check(
                f"EV 复现 {fname}:{market}",
                got_ev["n"] == len(vals2)
                and close(got_ev["unconditional_ev_pp"], float(np.mean(vals2)), 1e-4),
            )

    print("== 10. PIT 再断言（面行全集）==")
    viol = sum(
        1 for r in rows
        if not (r["t_max_feat"] <= r["t_6h"] < r["kms"] and r["t_close_max"] <= r["kms"])
    )
    check("特征 ts ≤ t_6h < kickoff / 收盘 ts ≤ kickoff 零违例", viol == 0, f"{viol} 行")

    print("== 11. 独立样本再算（sid=1160227 ou，独立 SQL）==")
    con = duckdb.connect(L.CORPUS_DUCKDB, read_only=True)
    con.execute("SET threads=2")
    sid, book = "1160227", "srct:ou:22"
    kms = con.execute(
        "SELECT epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') FROM fixture_universe WHERE sid=?",
        [sid],
    ).fetchone()[0]
    fr = con.execute(
        """
        SELECT epoch_ms(published_at) t, line, home_water, away_water
        FROM odds_change_event
        WHERE sid=? AND bookmaker_id=? AND market='ou' AND published_at IS NOT NULL
          AND epoch_ms(published_at) <= ? AND line IS NOT NULL
          AND home_water>0 AND away_water>0
        ORDER BY t, source_order LIMIT 1
        """,
        [sid, book, kms],
    ).fetchone()
    lr = con.execute(
        """
        SELECT epoch_ms(published_at) t, line, home_water, away_water
        FROM odds_change_event
        WHERE sid=? AND bookmaker_id=? AND market='ou' AND published_at IS NOT NULL
          AND epoch_ms(published_at) <= ? AND line IS NOT NULL
          AND home_water>0 AND away_water>0
        ORDER BY t DESC, source_order DESC LIMIT 1
        """,
        [sid, book, kms],
    ).fetchone()
    con.close()
    drift = 100.0 * (L.devig_binary(lr[2], lr[3]) - L.devig_binary(fr[2], fr[3]))  # type: ignore[arg-type]
    face = next(
        r for r in rows if r["sid"] == sid and r["market"] == "ou"
    )
    check("同线单书漂移符号=面行中位符号", (drift > 0) == (face["tgt_vec"][0] > 0))
    check("单书漂移量级合理（|·|<8pp）", abs(drift) < 8.0, str(drift))
    check("面行同线单书落位", face["tgt_n"] >= 1 and face["f1_n"] >= 1)

    print()
    if FAILURES:
        print(f"FAIL：{len(FAILURES)} 项——{FAILURES}")
        return 2
    print("金值自测全过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
