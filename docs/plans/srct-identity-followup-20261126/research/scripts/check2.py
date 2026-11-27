"""细看：T1 reverse / conflict / nomatch / symmetric 的行。"""

import json
from collections import Counter

import pyarrow.parquet as pq

tbl = pq.read_table("/tmp/goalx-ticket01/out/census_features.parquet").to_pylist()


def dec(r):
    out = {}
    for k, v in r.items():
        if isinstance(v, str):
            try:
                out[k] = json.loads(v)
            except Exception:  # noqa: BLE001
                out[k] = v
        else:
            out[k] = v
    return out


rows = [dec(r) for r in tbl]
cov = [r for r in rows if r["has_srct_1x2"]]


def show(r):
    return {k: r[k] for k in ("jc_match_id", "sid", "league_jc", "home_jc", "away_jc", "home_srct", "away_srct", "kickoff_date", "tier", "method",
                              "strict", "score_check", "jc_score", "srct_hg", "srct_ag", "jc_settled", "had_result", "jc_had_open", "jc_had_close",
                              "lo_votes", "t1", "sJC_close", "sT_closing", "sT_opening", "vote_fw", "vote_rv", "jc_hhad_close", "ah_line_med")}


for key in ("reverse", "conflict", "nomatch", "symmetric"):
    sel = [r for r in cov if r["t1"] == key]
    print("=" * 30, key, len(sel))
    print("score_rel:", Counter((r["score_rel"], r["score_sym"]) for r in sel))
    print("score_check:", Counter(r["score_check"] for r in sel))
    for r in sel[:40]:
        print(show(r))
