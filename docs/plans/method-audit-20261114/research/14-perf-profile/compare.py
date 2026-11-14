"""票 14 byte-match 门：切片 run vs 参考库预测行逐位比对（五列）。

五列 = match_key + (model_fingerprint, had_probs, fair_probs,
train_window_end)——票 12 prediction_identity 方面加溯源列（票 08 F3
披露的比对面）。门语义同票 12：键集全同 + 共同键值全同，不做弱化解释。

用法（worktree 根）：
    uv run python docs/plans/method-audit-20261114/research/14-perf-profile/compare.py \
        [--new-db data/ma14-perf.db] [--label ma14-perf-e0] \
        [--ref-db ~/.scratch/…/goalx-research-ma08.db] [--ref-run 3]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

REF_DB_DEFAULT = (
    "/Users/chevy/Desktop/code/goalx/.scratch/method-audit-20261114/"
    "run-artifacts/goalx-research-ma08.db"
)


def fetch_identities(
    conn: sqlite3.Connection, run_id: int, competitions: tuple[str, ...] | None = None
) -> dict[str, tuple[str, str, str, str]]:
    """预测行身份面：match_key → (fingerprint, had, fair, window_end)。

    competitions 非空=切片比对：参考库面收窄到切片联赛集（walk 按联赛
    作用域，跨联赛行与切片无因果面）——收窄后键集仍须全同，不弱化。
    """
    sql = (
        "SELECT match_key, model_fingerprint, had_probs, fair_probs, "
        "train_window_end FROM backtest_predictions WHERE run_id = ?"
    )
    params: tuple = (run_id,)
    if competitions:
        marks = ",".join("?" for _ in competitions)
        sql += f" AND competition IN ({marks})"
        params += competitions
    return {
        str(key): (str(fp), str(had), str(fair), str(end))
        for key, fp, had, fair, end in conn.execute(sql, params)
    }


def run_competitions(conn: sqlite3.Connection, run_id: int) -> tuple[str, ...]:
    """新 run 的联赛集（切片比对收窄参考面用）。"""
    return tuple(
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT competition FROM backtest_predictions"
            " WHERE run_id = ? ORDER BY competition",
            (run_id,),
        )
    )


def latest_done_run(conn: sqlite3.Connection, label: str) -> int:
    rows = conn.execute(
        "SELECT id, status FROM backtest_runs WHERE label = ? ORDER BY id", (label,)
    ).fetchall()
    done = [int(r[0]) for r in rows if str(r[1]) == "done"]
    if not done:
        raise ValueError(f"标签 {label!r} 无 done run（fail-loud）")
    return done[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--new-db", default="data/ma14-perf.db")
    parser.add_argument("--label", default="ma14-perf-e0")
    parser.add_argument("--ref-db", default=REF_DB_DEFAULT)
    parser.add_argument("--ref-run", type=int, default=3)
    args = parser.parse_args(argv)

    new_conn = sqlite3.connect(f"file:{args.new_db}?mode=ro", uri=True)
    ref_conn = sqlite3.connect(f"file:{args.ref_db}?mode=ro", uri=True)
    new_run = latest_done_run(new_conn, args.label)
    comps = run_competitions(new_conn, new_run)
    new = fetch_identities(new_conn, new_run)
    ref = fetch_identities(ref_conn, args.ref_run, competitions=comps)
    only_new = set(new) - set(ref)
    only_ref = set(ref) - set(new)
    mismatched = sorted(k for k in set(new) & set(ref) if new[k] != ref[k])
    ok = not only_new and not only_ref and not mismatched
    print(
        f"[byte-match] new_run={new_run} ({len(new)} 行) vs ref run={args.ref_run} "
        f"({len(ref)} 行): {'PASS' if ok else 'FAIL'} "
        f"仅新键 {len(only_new)} 仅旧键 {len(only_ref)} 共同键不符 {len(mismatched)}"
    )
    for key in mismatched[:3]:
        print(f"  mismatch {key}: new={new[key]} ref={ref[key]}")
    new_conn.close()
    ref_conn.close()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
