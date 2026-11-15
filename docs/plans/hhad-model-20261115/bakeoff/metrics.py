"""票 06 聚合件：读 bakeoff/preds.parquet → readings.json（只读重聚合）。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path("/Users/chevy/Desktop/code/goalx/.scratch/hhad-model-20261115/bakeoff")


def rps_rows(probs: np.ndarray, y: np.ndarray) -> np.ndarray:
    cp = np.cumsum(probs[:, :2], axis=1)
    co = (y[:, None] <= np.arange(2)[None, :]).astype(float)
    return ((cp - co) ** 2).sum(axis=1) / 2.0


def ls_rows(probs: np.ndarray, y: np.ndarray) -> np.ndarray:
    return np.log(np.maximum(probs[np.arange(len(y)), y], 1e-15))


def main() -> None:
    df = pd.read_parquet(OUT / "preds.parquet")
    y = df["y"].to_numpy()
    n = len(df)
    full, mask = {}, {}
    for arm in ("jc", "A", "B", "C"):
        rows = df[arm].to_numpy()
        m = np.array(
            [r is not None and np.all(np.isfinite(r)) for r in rows]
        )
        arr = np.full((n, 3), np.nan)
        arr[m] = np.vstack(rows[m])
        full[arm], mask[arm] = arr, m
    report: dict[str, object] = {"universe": {
        "rows": n,
        "by_era": df.groupby("era").size().to_dict(),
        "by_season": df.groupby("season").size().to_dict(),
    }}
    mets: dict[str, object] = {}
    for arm in ("jc", "A", "B", "C"):
        m = mask[arm]
        mets[arm] = {
            "n": int(m.sum()),
            "rps": float(rps_rows(full[arm][m], y[m]).mean()),
            "logscore": float(ls_rows(full[arm][m], y[m]).mean()),
        }
    a_mask = mask["A"]
    for arm in ("jc", "B", "C"):
        m = a_mask & mask[arm]
        mets[f"{arm}_vs_A"] = {
            "n_pair": int(m.sum()),
            "delta_rps_vs_A": float(
                rps_rows(full[arm][m], y[m]).mean()
                - rps_rows(full["A"][m], y[m]).mean()
            ),
            "delta_logscore_vs_A": float(
                (ls_rows(full[arm][m], y[m]) - ls_rows(full["A"][m], y[m])).mean()
            ),
        }
    for arm in ("A", "B", "C"):
        m = mask["jc"] & mask[arm]
        mets[f"{arm}_vs_jc"] = {
            "n_pair": int(m.sum()),
            "delta_logscore": float(
                (ls_rows(full[arm][m], y[m]) - ls_rows(full["jc"][m], y[m])).mean()
            ),
        }
    by_era: dict[str, dict[str, dict[str, float]]] = {}
    for era in sorted(df["era"].unique()):
        em = (df["era"] == era).to_numpy()
        by_era[era] = {}
        for arm in ("jc", "A", "B", "C"):
            m = em & mask[arm]
            if m.sum():
                by_era[era][arm] = {
                    "n": int(m.sum()),
                    "rps": float(rps_rows(full[arm][m], y[m]).mean()),
                }
    by_season: dict[str, dict[str, float]] = {}
    for s in sorted(df["season"].unique()):
        sm = (df["season"] == s).to_numpy()
        row: dict[str, float] = {"n": int(sm.sum())}
        for arm in ("jc", "A", "B", "C"):
            m = sm & mask[arm]
            if m.sum():
                row[f"rps_{arm}"] = float(rps_rows(full[arm][m], y[m]).mean())
        by_season[str(s)] = row
    report["metrics"] = mets
    report["by_era"] = by_era
    report["by_season"] = by_season
    (OUT / "readings.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    print(json.dumps(mets, indent=2))


if __name__ == "__main__":
    main()
