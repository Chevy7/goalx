#!/usr/bin/env python3
"""票 18 · 步骤 2：覆盖账（prereg §3.1 前置件——判读前一次性、供给面非读数）。

产出 ``coverage.json`` + stdout 表：

- universe 对账（粗体实数：AH/OU 49,229、1x2 44,386——prereg §3.1 表逐项）；
- 逐窗锚存在率（早窗 T−10d 锚存在性 vs §3.1 粗体「约过半」对账）；
- F1 逐格 n（面 n=行可得；判读 n=面 n∩replay 赛季——供给门槛 n≥200 的
  操作面）+ n_move（F2 门槛 500）+ F3 三分位×带格 n（门槛 1,000）；
- 供给门槛机械剔除留痕（禁按 p 筛——p 在本步不存在）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e53_lib as L  # noqa: E402

OUT_DIR = Path(os.environ.get("FM18_OUT", HERE.parents[4] / ".scratch" / "fm18-out"))


def main() -> int:
    ahou = [json.loads(x) for x in (OUT_DIR / "ahou_faces.jsonl").read_text(encoding="utf-8").splitlines()]
    x2 = [json.loads(x) for x in (OUT_DIR / "x2_faces.jsonl").read_text(encoding="utf-8").splitlines()]
    audit = json.loads((OUT_DIR / "assembly_audit.json").read_text(encoding="utf-8"))

    def is_replay(season: str) -> bool:
        return season not in L.DEV_SEASONS

    cov: dict = {"built_at": audit["built_at"], "universe": {}, "windows": {}, "cells_f1": {}, "cells_f2": {}, "cells_f3": {}, "exclusions": {}}

    # ---- universe 对账（§3.1 粗体）
    for market in ("ah", "ou"):
        rows = [r for r in ahou if r["market"] == market]
        sids = {r["sid"] for r in rows}
        cov["universe"][market] = {
            "matches_with_track_events": len(sids),
            "prereg_bold_universe": 49_229,
        }
    cov["universe"]["1x2"] = {
        "matches_with_consensus_rows": len({r["sid"] for r in x2}),
        "prereg_bold_universe": 44_386,
    }

    # ---- 逐窗锚存在率（双窗界锚可得才产面行；分母=已赛 universe）
    universe_settled = audit["universe_settled"]
    for label, rows in (
        ("ah", [r for r in ahou if r["market"] == "ah"]),
        ("ou", [r for r in ahou if r["market"] == "ou"]),
        ("1x2", x2),
    ):
        per_window: dict[str, dict[str, float]] = {}
        for w, _, _ in L.WINDOWS:
            n_rows = sum(1 for r in rows if r["window"] == w)
            per_window[w] = {
                "face_rows": n_rows,
                "rate_vs_universe": round(n_rows / universe_settled, 4),
            }
        cov["windows"][label] = per_window

    # ---- F1 逐格 n（判读面：q&y&z 可得 + replay 赛季）
    for market in ("ah", "ou"):
        for w, _, _ in L.WINDOWS:
            rows = [
                r
                for r in ahou
                if r["market"] == market and r["window"] == w and r["q"] is not None and r["y"] is not None
            ]
            cov["cells_f1"][f"{market}:{w}"] = {
                "n_face": len(rows),
                "n_judged": sum(1 for r in rows if is_replay(r["season"])),
                "half_line_share_face": round(
                    len(rows) / max(1, sum(1 for r in ahou if r["market"] == market and r["window"] == w)), 4
                ),
            }
    for w, _, _ in L.WINDOWS:
        rows = [r for r in x2 if r["window"] == w]
        cov["cells_f1"][f"1x2:{w}"] = {
            "n_face": len(rows),
            "n_judged": sum(1 for r in rows if is_replay(r["season"])),
        }

    # ---- F2 n_move（事件窗非零净动（AH/OU=护栏支持净跨阶；1x2=Δπ_home≠0））
    for market in ("ah", "ou"):
        for w, _, _ in L.WINDOWS:
            rows = [
                r
                for r in ahou
                if r["market"] == market and r["window"] == w and r["supported"] and abs(r["net_steps_raw"]) > 1e-9
            ]
            cov["cells_f2"][f"{market}:{w}"] = {
                "n_move": len(rows),
                "floor": L.N_FLOOR_F2,
                "meets": len(rows) >= L.N_FLOOR_F2,
            }
    for w, _, _ in L.WINDOWS:
        rows = [r for r in x2 if r["window"] == w and abs(r["dpi_home"]) > 1e-6]
        cov["cells_f2"][f"1x2:{w}"] = {
            "n_move": len(rows),
            "floor": L.N_FLOOR_F2,
            "meets": len(rows) >= L.N_FLOOR_F2,
        }

    # ---- F3 三分位×带格 n（收盘校准面=晚窗末锚（=收盘）半线面；强度=总支持跨跃数）
    f3_excluded: dict[str, int] = {}
    for market in ("ah", "ou"):
        face = [
            r
            for r in ahou
            if r["market"] == market and r["window"] == "late" and r["q"] is not None and r["y"] is not None
        ]
        face.sort(key=lambda r: (r["n_supported_total"], r["sid"]))
        n = len(face)
        t1, t2 = n // 3, (2 * n) // 3
        for i, r in enumerate(face):
            r["tercile"] = 0 if i < t1 else (1 if i < t2 else 2)
        cells: dict[str, dict] = {}
        for ter in range(3):
            for bi, (lo, hi) in enumerate(L.CAL_BANDS):
                sub = [r for r in face if r["tercile"] == ter and lo <= r["q"] < hi]
                key = f"{market}:T{ter + 1}:b{bi + 1}"
                cells[key] = {"n": len(sub), "floor": L.N_FLOOR_F3, "meets": len(sub) >= L.N_FLOOR_F3}
                if len(sub) < L.N_FLOOR_F3:
                    f3_excluded[key] = len(sub)
        cov["cells_f3"][market] = cells
    cov["exclusions"]["f3_below_floor"] = f3_excluded
    for market in ("ah", "ou", "1x2"):
        if market == "1x2":
            cov["exclusions"][market] = {
                k: v for k, v in audit.get("1x2", {}).items() if "violation" not in k
            }
        else:
            cov["exclusions"][market] = {
                k: v for k, v in audit.get(market, {}).items() if "violation" not in k
            }

    (OUT_DIR / "coverage.json").write_text(
        json.dumps(cov, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(cov, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
