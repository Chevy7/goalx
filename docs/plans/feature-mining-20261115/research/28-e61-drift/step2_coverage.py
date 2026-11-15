#!/usr/bin/env python3
"""票 28 · 步骤 2：覆盖账（三市场供给面+漂移幅度分布，读数前置件）。

产物：``reports/28-e61-coverage.json``（tracked）+ stdout 摘要。
全部为供给面描述（零判读门——判读族在步骤 3）。
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import e61_lib as L  # noqa: E402

REPORTS = HERE.parents[1] / "reports"


def qtl(vals: list[float], ps: tuple[float, ...]) -> list[float | None]:
    if not vals:
        return [None] * len(ps)
    a = np.asarray(vals)
    return [round(float(np.quantile(a, p)), 4) for p in ps]


def main() -> int:
    rows: list[dict] = []
    with gzip.open(L.FACES_GZ, "rt") as fh:
        for line in fh:
            rows.append(json.loads(line))
    print(f"面行 {len(rows)}")

    out: dict = {"total_rows": len(rows)}
    for market in L.MARKETS:
        mr = [r for r in rows if r["market"] == market]
        m: dict = {"face_rows": len(mr)}
        f1 = [r for r in mr if r["f1"]]
        f2 = [r for r in mr if r["f2"] is not None]
        f3 = [r for r in mr if r["f3"]]
        tgt = [r for r in mr if r["tgt"]]
        m["avail"] = {
            "f1": len(f1),
            "f2": len(f2),
            "f3": len(f3),
            "tgt": len(tgt),
            "model": sum(1 for r in mr if r["model"]),
        }
        mags = [r["tgt"]["mag"] for r in tgt]
        d6mags_valid = [abs(r["d6_vec"][r["tgt"]["leg"]]) for r in tgt if r["d6_vec"]]
        m["drift_mag_pp"] = {
            "p25/p50/p75/p90/max": qtl(mags, (0.25, 0.5, 0.75, 0.9, 1.0)),
            "mean": round(float(np.mean(mags)), 4) if mags else None,
            "gt_0p5pp": int(sum(v > 0.5 for v in mags)),
            "gt_2pp": int(sum(v > 2.0 for v in mags)),
        }
        m["d6_mag_pp"] = {
            "median": round(float(np.median(d6mags_valid)), 4) if d6mags_valid else None
        }
        # 逐特征×目标共同面（步骤 3 判读格供给）
        cells: dict = {}
        for fname in ("f1", "f2", "f3"):
            both = [r for r in mr if r[fname] and r["tgt"]]
            signed = [r for r in both if fname != "f2"]
            cells[fname] = {
                "n_direction": len(both),
                "n_sign": len(signed),
                "n_magnitude": len(both),
            }
        m["cells_supply"] = cells
        # 面板规模/同线折减/开盘提前量
        for key in ("f1_n", "f2_n", "tgt_n"):
            vals = [r[key] for r in mr if r.get(key) is not None]
            m[f"{key}_dist"] = {
                "median": float(np.median(vals)) if vals else None,
                "p25": float(np.quantile(vals, 0.25)) if vals else None,
                "p75": float(np.quantile(vals, 0.75)) if vals else None,
            }
        lead_h = [
            (r["kms"] - r["t_open"]) / 3_600_000.0 for r in mr
        ]
        m["open_lead_hours"] = {
            "median": round(float(np.median(lead_h)), 1),
            "p10": round(float(np.quantile(lead_h, 0.10)), 1),
            "p90": round(float(np.quantile(lead_h, 0.90)), 1),
        }
        # 6h 时点距 kickoff（特征窗完整性面）
        to_kick = [(r["kms"] - r["t_6h"]) / 3_600_000.0 for r in mr]
        m["t6h_to_kickoff_hours"] = {
            "median": round(float(np.median(to_kick)), 1),
            "p10": round(float(np.quantile(to_kick, 0.10)), 1),
        }
        out[market] = m

    audit = json.loads((REPORTS / "28-e61-assembly-audit.json").read_text())
    out["assembly_audit"] = audit
    # 非半线注记不需要（E-61 无结算面）；结果盲 universe 差额对账
    out["universe_note"] = {
        "universe_kickoff_only": audit["universe"],
        "ah_sids_with_panel_quotes": audit["ah"]["sid_total"],
        "x2_sids_with_top8_quotes": audit["1x2"]["sid_total"],
        "model_gbm_rows": audit["model_rows"],
    }
    (REPORTS / "28-e61-coverage.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1)
    )
    for market in L.MARKETS:
        m = out[market]
        print(
            f"{market}: 面 {m['face_rows']} | f1 {m['avail']['f1']} f2 {m['avail']['f2']} "
            f"f3 {m['avail']['f3']} tgt {m['avail']['tgt']} | 漂移幅度中位 "
            f"{m['drift_mag_pp']['p25/p50/p75/p90/max'][1]}pp"
        )
    print("覆盖账 → reports/28-e61-coverage.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
