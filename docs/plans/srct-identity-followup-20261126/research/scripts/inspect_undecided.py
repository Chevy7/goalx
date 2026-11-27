"""细看：未判/不定/不可比行、T2 开盘假反向 7 行、T1 conflict 行的落点；F × 比分关系。"""

import json
from collections import Counter

import pyarrow.parquet as pq

rows = pq.read_table("/tmp/goalx-ticket01/out/census_rows_real.parquet").to_pylist()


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


rows = [dec(r) for r in rows]
cov = [r for r in rows if r["has_srct_1x2"]]


def show(r):
    return {k: r.get(k) for k in ("jc_match_id", "league_jc", "season", "kickoff_date", "home_jc", "away_jc", "home_srct", "away_srct", "tier", "strict",
                                  "score_check", "jc_score", "srct_hg", "srct_ag", "score_rel", "n_had", "jc_had_close", "jc_hhad_close", "t1", "t1_votes",
                                  "t2_close", "t2_close_e", "t2_open", "t2_open_e", "t3", "ah_line", "F", "F_by", "F_gap_days")}


print("== F × score_rel × score_sym ==")
for k, n in sorted(Counter((r["F"], r["score_rel"], r["score_sym"]) for r in cov).items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]), str(kv[0][2]))):
    print("  ", k, n)
print("== F × score_check(现有) ==")
print(dict(Counter((r["F"], r["score_check"]) for r in cov)))
print("== F × tier ==")
print(dict(Counter((r["F"], r["tier"]) for r in cov)))
print("== F by competition ==")
for k, n in sorted(Counter((r["srct_comp"], r["F"]) for r in cov).items()):
    print("  ", k, n)
print("== F by season ==")
for k, n in sorted(Counter((r["season"], r["F"]) for r in cov).items()):
    print("  ", k, n)
print("== T1=conflict → F ==", dict(Counter((r["t1"], r["F"], r["F_by"]) for r in cov if r["t1"] == "conflict")))
print("== T1=symmetric/no_lo/nomatch → F ==")
print(dict(Counter((r["t1"], r["F"], r["F_by"]) for r in cov if r["t1"] in ("symmetric", "no_lo", "nomatch", "stale"))))
print("== T2 open reverse (real) ==")
for r in cov:
    if r["t2_open"] == "reverse":
        print("  ", show(r))
print("== F=undecidable ==")
for r in cov:
    if r["F"] == "undecidable":
        print("  ", show(r))
print("== F=inconclusive ==")
for r in cov:
    if r["F"] == "inconclusive":
        print("  ", show(r))
print("== F=not_comparable (前 15) ==")
n = 0
for r in cov:
    if r["F"] == "not_comparable":
        print("  ", show(r))
        n += 1
        if n >= 15:
            break
print("not_comparable jc_score:", dict(Counter(r["jc_score"] for r in cov if r["F"] == "not_comparable")))
