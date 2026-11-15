#!/usr/bin/env python3
"""票 29 · 步骤 2：双地图（残余低效热力图+超额遮蔽格清单）+覆盖账。

纯描述性零判读门（E-62 冻结原文：地图只画不判；候选格待人裁开票）：

- 地图①=逐格（联赛×赔率带×玩法×三年滑窗）mean |π_JC−π_sharp|（pp）窗均值
  十年趋势（OLS 斜率 pp/年）——热力图=数据表（league×band 斜率阵+首末窗
  对照阵+全联赛 band×window 总表）；无收窄格清单=斜率 ≥0 的格（冻结原文
  逐字）。
- 地图②=（JC−sharp）方向 vs 公众偏差方向（池面 P0 份额代理）同格对照——
  超额遮蔽格=同向且 mean|tilt| > 格抽水带（双去水法分歧带，实现层约定
  #8/#10）；E-48 位移参照带（1.41/2.12/2.50pp）并排列出（描述不设门）。

产物：``.scratch/fm29-out/`` maps_machine.json + raw-output.txt；tracked
机器账由步骤 3 落 ``reports/``。
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e62_lib as L  # noqa: E402

OUT_DIR = Path(os.environ.get("FM29_OUT", HERE.parents[4] / ".scratch" / "fm29-out"))
FACES_DIR = OUT_DIR / "faces"

PP = 100.0  # 概率 → 百分点


def load_jsonl(name: str) -> list[dict[str, Any]]:
    with (FACES_DIR / name).open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def explode_triple(rows: list[dict[str, Any]], playtype: str) -> list[dict[str, Any]]:
    """had/hhad：逐场三向爆炸为观测（带=该向 JC 收盘赔率带）。"""
    obs: list[dict[str, Any]] = []
    skipped = 0
    for r in rows:
        for i in range(3):
            band = L.odds_band(r["odds"][i])
            if band is None:
                skipped += 1
                continue
            obs.append(
                {
                    "league": r["league"],
                    "band": band,
                    "playtype": playtype,
                    "year": r["year"],
                    "abs_gap": abs(r["pi_jc"][i] - r["pi_sharp"][i]) * PP,
                    "tilt": (r["pi_jc"][i] - r["pi_sharp"][i]) * PP,
                    "vig": r["vig_band"][i] * PP,
                    "pool": r["pool"],
                    "pool_tilt": (
                        (r["pi_jc"][i] - r["pi_sharp"][i]) * PP if r["pool"] else None
                    ),
                }
            )
    globals()["_explode_skipped"] = skipped
    return obs


def explode_ttg(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """ttg：逐场逐档（该档两条 OU 界线均识别）爆炸为观测。"""
    obs: list[dict[str, Any]] = []
    skipped = 0
    for r in rows:
        for k in L.TTG_BRACKETS:
            p_sharp = r["sharp_sp"][k]
            if p_sharp is None:
                skipped += 1
                continue
            band = L.odds_band(r["sp"][k])
            if band is None:
                skipped += 1
                continue
            obs.append(
                {
                    "league": r["league"],
                    "band": band,
                    "playtype": "ttg",
                    "year": r["year"],
                    "abs_gap": abs(r["pi_jc"][k] - p_sharp) * PP,
                    "tilt": (r["pi_jc"][k] - p_sharp) * PP,
                    "vig": None,
                    "pool": r["pool"],
                    "pool_tilt": None,
                }
            )
    globals()["_explode_skipped_ttg"] = skipped
    return obs


# ---------------------------------------------------------------- 地图 ①


def build_map1(obs: list[dict[str, Any]]) -> dict[str, Any]:
    """逐格窗均值+斜率（实现层约定 #5/#6/#7）。"""
    by_cell_window: dict[tuple[str, int, str, int], list[float]] = defaultdict(list)
    for o in obs:
        w = L.window_of(o["year"])
        if w is None:
            continue
        by_cell_window[(o["league"], o["band"], o["playtype"], w)].append(o["abs_gap"])
    cells: dict[tuple[str, int, str], dict[str, Any]] = {}
    for (league, band, pt, w), vals in by_cell_window.items():
        c = cells.setdefault(
            (league, band, pt),
            {"league": league, "band": band, "playtype": pt, "windows": {}, "total_n": 0},
        )
        c["windows"][w] = {"n": len(vals), "mean_pp": sum(vals) / len(vals)}
        c["total_n"] += len(vals)
    for c in cells.values():
        valid = {
            w: v["mean_pp"]
            for w, v in c["windows"].items()
            if v["n"] >= L.N_FLOOR_CELL_WINDOW
        }
        c["valid_windows"] = {
            w: c["windows"][w] for w in valid
        }
        c["slope"] = L.series_slope(valid)
        c["no_narrowing"] = bool(c["slope"] is not None and c["slope"]["slope"] >= 0.0)
    # 全联赛 band×window 总表（十年趋势总览）
    overview: dict[tuple[str, int], dict[int, dict[str, float]]] = defaultdict(dict)
    for (league, band, pt, w), vals in by_cell_window.items():
        _ = league
        o = overview.setdefault((pt, band), {})
        o.setdefault(w, {"n": 0, "s": 0.0})
        o[w]["n"] += len(vals)
        o[w]["s"] += sum(vals)
    overview_rows = {
        f"{pt}|{band}": {
            str(w): {"n": v["n"], "mean_pp": v["s"] / v["n"]}
            for w, v in sorted(ws.items())
        }
        for (pt, band), ws in overview.items()
    }
    return {"cells": cells, "overview_band_window": overview_rows}


# ---------------------------------------------------------------- 地图 ②


def build_map2(obs_had: list[dict[str, Any]]) -> dict[str, Any]:
    """超额遮蔽格（实现层约定 #8/#9/#10；had 臂全周期聚合格）。"""
    acc: dict[tuple[str, int], dict[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    for o in obs_had:
        a = acc[(o["league"], o["band"])]
        a["n"] += 1
        a["tilt_sum"] += o["tilt"]
        a["abs_sum"] += o["abs_gap"]
        a["vig_sum"] += o["vig"]
        if o["pool"]:
            a["pool_n"] += 1
            a["pool_tilt_sum"] += o["tilt"]  # P0 份额代理偏差（半机械红线随行）
    cells: list[dict[str, Any]] = []
    for (league, band), a in sorted(acc.items()):
        n = int(a["n"])
        mean_tilt = a["tilt_sum"] / n
        mean_abs = a["abs_sum"] / n
        mean_vig = a["vig_sum"] / n
        shade_dir = L.sign(mean_tilt)
        pool_n = int(a["pool_n"])
        pool_bias = (
            a["pool_tilt_sum"] / pool_n if pool_n >= L.N_FLOOR_POOL_CELL else None
        )
        pub_dir = L.sign(pool_bias) if pool_bias is not None else 0
        same_dir = shade_dir != 0 and pub_dir != 0 and shade_dir == pub_dir
        beyond_vig = mean_abs > mean_vig
        cells.append(
            {
                "league": league,
                "band": band,
                "n": n,
                "mean_tilt_pp": mean_tilt,
                "mean_abs_gap_pp": mean_abs,
                "mean_vig_band_pp": mean_vig,
                "shade_dir": shade_dir,
                "pool_n": pool_n,
                "pool_bias_pp": pool_bias,
                "pub_dir": pub_dir,
                "same_dir": same_dir,
                "beyond_vig": beyond_vig,
                "excess_shading": bool(same_dir and beyond_vig),
                "ref_1_41": mean_abs > 1.41,  # E-48 位移参照带（描述并排，非门）
                "ref_2_50": mean_abs > 2.50,
            }
        )
    return {"cells": cells}


def main() -> int:
    t0 = time.time()
    lines: list[str] = []
    say = lines.append
    say(f"=== 票 29 步骤 2 · 双地图 · {time.strftime('%F %T')} ===")

    had = load_jsonl("matches_had.jsonl")
    hhad = load_jsonl("matches_hhad.jsonl")
    ttg = load_jsonl("matches_ttg.jsonl")
    say(f"面行：had {len(had)} / hhad {len(hhad)} / ttg {len(ttg)}")

    obs_had = explode_triple(had, "had")
    obs_hhad = explode_triple(hhad, "hhad")
    obs_ttg = explode_ttg(ttg)
    say(
        f"观测：had {len(obs_had)}（带外 {globals().get('_explode_skipped', 0)}）"
        f" / hhad {len(obs_hhad)} / ttg {len(obs_ttg)}"
        f"（档缺/带外 {globals().get('_explode_skipped_ttg', 0)}）"
    )

    map1 = build_map1(obs_had + obs_hhad + obs_ttg)
    map2 = build_map2(obs_had)

    n_cells = len(map1["cells"])
    n_slope = sum(1 for c in map1["cells"].values() if c["slope"] is not None)
    n_no_narrow = sum(1 for c in map1["cells"].values() if c["no_narrowing"])
    excess = [c for c in map2["cells"] if c["excess_shading"]]
    say(
        f"地图①：格 {n_cells}（带斜率 {n_slope}；无收窄格 {n_no_narrow}）｜"
        f"地图②：格 {len(map2['cells'])}（超额遮蔽格 {len(excess)}）"
    )

    # 覆盖账（描述性）：逐玩法逐带观测数、逐联赛行数、窗有效率
    cov: dict[str, Any] = {
        "obs_counts": {
            pt: {
                L.BAND_LABELS[b]: sum(
                    1 for o in obs if o["playtype"] == pt and o["band"] == b
                )
                for b in range(len(L.BAND_LABELS))
            }
            for pt, obs in (
                ("had", obs_had),
                ("hhad", obs_hhad),
                ("ttg", obs_ttg),
            )
        },
        "leagues": sorted({o["league"] for o in obs_had + obs_hhad + obs_ttg}),
        "pool_obs_had": sum(1 for o in obs_had if o["pool"]),
    }

    machine = {
        "built_at": time.strftime("%F %T"),
        "n_floor_cell_window": L.N_FLOOR_CELL_WINDOW,
        "n_floor_pool_cell": L.N_FLOOR_POOL_CELL,
        "min_windows_for_slope": L.MIN_WINDOWS_FOR_SLOPE,
        "window_years": {
            str(i): [L.WINDOW_START_YEARS[i], L.WINDOW_START_YEARS[i] + L.WINDOW_SPAN - 1]
            for i in range(len(L.WINDOW_START_YEARS))
        },
        "coverage": cov,
        "map1_cells": [
            serialize_map1_cell(c) for c in sorted(
                map1["cells"].values(),
                key=lambda c: (c["playtype"], c["league"], c["band"]),
            )
        ],
        "map1_overview_band_window": map1["overview_band_window"],
        "map2_cells": map2["cells"],
        "counts": {
            "cells": n_cells,
            "cells_with_slope": n_slope,
            "no_narrowing_cells": n_no_narrow,
            "map2_cells": len(map2["cells"]),
            "excess_shading_cells": len(excess),
        },
    }
    (OUT_DIR / "maps_machine.json").write_text(
        json.dumps(machine, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    say(f"=== 步骤 2 完成（{time.time()-t0:.0f}s）===")
    (OUT_DIR / "step2.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


def serialize_map1_cell(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "league": c["league"],
        "band_label": L.BAND_LABELS[c["band"]],
        "playtype": c["playtype"],
        "total_n": c["total_n"],
        "windows": {
            str(w): {"n": v["n"], "mean_pp": round(v["mean_pp"], 3)}
            for w, v in sorted(c["windows"].items())
        },
        "valid_window_means": {
            str(w): round(v["mean_pp"], 3) for w, v in sorted(c["valid_windows"].items())
        },
        "slope_pp_per_year": (round(c["slope"]["slope"], 4) if c["slope"] else None),
        "slope_windows": c["slope"]["n_windows"] if c["slope"] else None,
        "first_valid_pp": round(c["slope"]["first"], 3) if c["slope"] else None,
        "last_valid_pp": round(c["slope"]["last"], 3) if c["slope"] else None,
        "delta_pp": round(c["slope"]["delta"], 3) if c["slope"] else None,
        "no_narrowing": c["no_narrowing"],
    }


if __name__ == "__main__":
    raise SystemExit(main())
