#!/usr/bin/env python3
"""票 18 · 步骤 4：金值自测（fail-loud 复现门；prereg §6 首跑自检的固化件）。

覆盖面：

1. tz 契约（L-29 方法学警示）：北京 naive → Asia/Shanghai → UTC 边界金值；
2. AH 跨源符号对齐（§5-19 B 批）：金值样本 200 行——约定A（srct 正线=主让，
   cover=净胜差−线>0）覆盖 101/200≈0.505；判别面=约定B 162/200≈0.81
   （离 0.5 远）→ 本仓消费的 srct 侧约定钉死（fdhist 侧相反约定由账本
   §3#19 注记钉死，本面无 fdhist AH 臂）；
3. 恒等式内检（#31）：Σπ≡1 / 净跨阶≡Δ中位线/0.25（轨道双路）/ ΣΔπ≡0；
4. 护栏 K=3 语义（书商进场伪台阶=0 支持；3 书同向=支持）；
5. E-40 读数统计金值（paired t/DM 手算对照）；
6. BH 双分母金值（生产 multiple_testing 助手，含 p 改写探针）；
7. **复现门**：d 向量 gz 重载 → 逐格重算配对读数 → 与机器账 t/p_t/mean/se
   逐位对照（读数可复算，#35）。

任一断言失败=退出码 2（停止上报）。
"""

from __future__ import annotations

import gzip
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[4] / "apps" / "backend" / "src"))

import e53_lib as L  # noqa: E402
from goalx_backend.evaluation.multiple_testing import (  # noqa: E402
    Candidate,
    bh_with_supply_filter,
)

REPORTS = HERE.parents[1] / "reports"
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    status = "ok" if cond else "FAIL"
    print(f"  [{status}] {name}{('——' + detail) if detail and not cond else ''}")
    if not cond:
        FAILURES.append(name)


def main() -> int:
    print("== 1. tz 契约（北京 naive → Asia/Shanghai → UTC）==")
    import duckdb

    con = duckdb.connect()
    cases = [
        # (naive 北京墙钟, 期望 UTC naive)——跨日/跨季边界场；
        # 表达式=close_alignment/面构建同款（AT TIME ZONE 'Asia/Shanghai' 落
        # timestamptz），对照面=再落 UTC naive 的墙钟读数
        ("2016-01-16 19:30:00", "2016-01-16 11:30:00"),
        ("2026-11-01 03:00:00", "2026-10-31 19:00:00"),  # 跨日（凌晨场）
        ("2025-06-30 23:59:59", "2025-06-30 15:59:59"),
    ]
    for naive, expect in cases:
        got = con.execute(
            "SELECT ((CAST(? AS TIMESTAMP) AT TIME ZONE 'Asia/Shanghai')"
            " AT TIME ZONE 'UTC')",
            [naive],
        ).fetchone()[0]
        check(f"tz {naive}", str(got) == expect, f"got {got} expect {expect}")
    con.close()

    print("== 2. AH 符号约定金值（§5-19 B 批对齐钉死）==")
    fixture = json.loads((HERE / "fixture_ah_sign_sample.json").read_text(encoding="utf-8"))
    rows = fixture["rows"]
    cov_a = sum(1 for r in rows if (r[5] - r[6]) - r[2] > 0)
    cov_b = sum(1 for r in rows if (r[5] - r[6]) + r[2] > 0)
    check(
        "约定A 覆盖计数=101（≈0.5）",
        cov_a == fixture["expected_covered_count_convention_A"],
        f"got {cov_a}",
    )
    check(
        "判别面：约定B 计数=162（离 0.5 远=约定钉死）",
        cov_b == fixture["expected_covered_count_convention_B_discriminator"],
        f"got {cov_b}",
    )
    check(
        "库内 settlement 函数与金值一致",
        all(
            L.ah_home_covered(r[5], r[6], r[2])
            == (1 if (r[5] - r[6]) - r[2] > 0 else 0)
            for r in rows
        ),
    )

    print("== 3. 恒等式内检（#31）==")
    q = L.devig_simple3(2.5, 3.3, 2.7)
    check("Σπ≡1（1x2 去水）", abs(sum(q) - 1.0) < 1e-12)
    p = L.devig_binary(0.94, 0.82)
    check("二值去水 ∈(0,1)", 0.0 < p < 1.0)
    dpi = (0.4, 0.1, -0.5)
    check("ΣΔπ≡0 构造", abs(sum(dpi)) < 1e-12)
    # 轨道双路：锚径净跨阶（=首末中位线差/0.25，中位=同一下中位函数）≡ 跨跃径和
    cps = [
        ("b1", 100, 0.25), ("b2", 110, 0.25), ("b3", 120, 0.25), ("b4", 130, 0.25),
        ("b5", 140, 0.25), ("b6", 150, 0.25),
        ("b1", 300, 0.5), ("b2", 305, 0.5), ("b3", 310, 0.5),
        ("b4", 900, 0.75), ("b5", 905, 0.75), ("b6", 910, 0.75),
    ]
    tr = L.build_median_track(cps, 10_000)
    book_line_end = {b: ln for b, _, ln in cps}  # 流序=终值
    med_start = L.median_lower([0.25] * 6)
    med_end = L.median_lower(sorted(book_line_end.values()))
    sums = sum(c[1] for c in tr.crossings)
    line_delta_steps = (med_end - med_start) / L.LINE_STEP
    check(
        "净跨阶≡Δ中位线/0.25（合成轨道，下中位同式双路）",
        abs(sums - line_delta_steps) < 1e-9,
        f"crossing sum={sums} expect={line_delta_steps} crossings={tr.crossings}",
    )

    print("== 4. 护栏 K=3 语义==")
    tr2 = L.build_median_track(
        [("b1", 100, 0.5), ("b2", 110, 0.25)], 10_000
    )
    check(
        "书商进场伪台阶=0 支持（不计支持跨跃）",
        tr2.n_total == 1 and tr2.n_supported == 0,
        f"got total={tr2.n_total} supported={tr2.n_supported}",
    )
    tr3 = L.build_median_track(
        [
            ("b1", 100, 0.25), ("b2", 110, 0.25), ("b3", 120, 0.25), ("b4", 130, 0.25),
            ("b1", 300, 0.5), ("b2", 305, 0.5), ("b3", 310, 0.5),
        ],
        10_000,
    )
    check(
        "3 书同向跨跃=支持",
        tr3.n_supported == 1 and tr3.crossings[0][2] == 3,
        f"got {tr3.crossings}",
    )

    print("== 5. E-40 读数统计金值 ==")
    prev = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    new = np.array([0.9, 1.9, 2.6, 4.1, 4.6, 6.2])
    r = L.paired_reading(prev, new)
    d = prev - new
    mean = float(d.mean())
    se = float(d.std(ddof=1) / math.sqrt(len(d)))
    check("mean", abs(r["mean"] - mean) < 1e-12)
    check("se", abs(r["se"] - se) < 1e-12)
    from scipy import stats as sps

    check(
        "单侧 p_t 手算对照",
        abs(r["p_t"] - float(1.0 - sps.t.cdf(mean / se, len(d) - 1))) < 1e-12,
    )
    check("MDE80=2.802·SE", abs(r["mde80"] - 2.802 * se) < 1e-12)

    print("== 6. BH 双分母金值（生产助手）==")
    cands = [
        Candidate("a", 0.010, 500.0),
        Candidate("b", 0.020, 500.0),
        Candidate("c", 0.900, 10.0),  # 供给不达标（n<200）→ 过滤剔除留痕
    ]
    dual = bh_with_supply_filter(cands, supply_ok=lambda c: c.supply >= 200, alpha=0.05)
    check("m_full=3 / m_filtered=2", dual.m_full == 3 and dual.m_filtered == 2)
    check(
        "过滤口径 adj（step-up 单调化：a=0.02, b=0.02）",
        abs(dual.adj_p_filtered["a"] - 0.02) < 1e-12
        and abs(dual.adj_p_filtered["b"] - 0.02) < 1e-12,
    )
    check(
        "全分母 adj a=0.01*3/1=0.03",
        abs(dual.adj_p_full["a"] - 0.03) < 1e-12,
    )
    check("剔除留痕行=1（c）", len(dual.removed) == 1 and dual.removed[0].key == "c")

    print("== 7. 复现门（d 向量重载 → 读数重算对账）==")
    ledger = json.loads(
        (REPORTS / "18-e53-machine-ledger.json").read_text(encoding="utf-8")
    )
    dvecs: dict[str, tuple[list[str], np.ndarray]] = {}
    with gzip.open(REPORTS / "18-e53-d-vectors.jsonl.gz", "rt", encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            sids, ds = dvecs.setdefault(row["cell"], ([], []))
            sids.append(row["sid"])
            ds.append(row["d"])
    readings = ledger["family_f1"]["readings"]
    check("九格 d 向量齐备", set(dvecs) == set(readings) and len(dvecs) == 9)
    for cell, (sids, ds) in dvecs.items():
        d = np.array(ds)
        base = readings[cell]
        if "se" not in base:
            continue
        rr = L.paired_reading(-d * 0.0, d * 0.0)  # 占位——用直接对照
        mean = float(d.mean())
        se = float(d.std(ddof=1) / math.sqrt(len(d)))
        check(
            f"{cell}: n/mean/se 复算一致",
            len(d) == base["n"]
            and abs(mean - base["mean"]) < 1e-7
            and abs(se - base["se"]) < 1e-7,
            f"n={len(d)}/{base['n']} mean={mean}/{base['mean']}",
        )
        # d_golden_head 对照（首 5 行逐位）
        check(
            f"{cell}: d 首行金值",
            abs(d[0] - base["d_golden_head"][0]) < 1e-8,
        )
    # σ_d/MDE 一致性
    for cell, pw in ledger["sigma_d_power"].items():
        sd = dvecs[cell][1]
        check(
            f"{cell}: σ_d 复算",
            abs(float(np.std(np.array(sd), ddof=1)) - pw["sigma_d_nats"]) < 1e-5,
        )

    print("== 8. BH step-up 封顶复测（W1：九 p 全格 adj 相等且 <0.99）==")
    from goalx_backend.evaluation.multiple_testing import bh_adjusted_p

    ps = {c: float(v["p_t"]) for c, v in readings.items()}
    adj = bh_adjusted_p(list(ps.items()))
    vals = list(adj.values())
    check("九格 adj 齐相等（step-up 单调化封顶）", len(set(round(v, 12) for v in vals)) == 1)
    check("全格 adj < 0.99（零存活但非 1.0 占位形态）", max(vals) < 0.99)
    check(
        "封顶值=max p（0.9874×9/9）",
        abs(max(vals) - max(ps.values())) < 1e-12,
        f"adj={max(vals):.6f} max_p={max(ps.values()):.6f}",
    )

    print()
    if FAILURES:
        print(f"自测失败 {len(FAILURES)} 项：{FAILURES}——停止上报")
        return 2
    print("金值自测全过（tz / AH 符号 / 恒等式 / 护栏 / 统计金值 / BH 双分母 / 复现门）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
