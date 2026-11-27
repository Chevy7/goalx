"""未覆盖总体（源T 无 1x2 的已链行）的暴露面：按 名字方向 × 比分关系 × 联赛 分层；估计「对称比分里测不出的帧反转」规模。"""

import json
from collections import Counter, defaultdict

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
unc = [r for r in rows if not r["has_srct_1x2"]]
print("uncovered linked rows:", len(unc), "covered:", len(rows) - len(unc))


def bucket(r):
    """行的比分证据类别（只用已结算/面判 ok 的数字比分）。"""
    settled = r["score_check"] in ("ok", "mismatch")
    rel, sym = r["score_rel"], r["score_sym"]
    if r["jc_score"] in ("无效场次",) or (rel == "none"):
        return "无比分(无效/未结算/源缺)"
    if not settled:
        return "无比分(无效/未结算/源缺)"
    if rel == "equal":
        return "比分相符·非对称" if not sym else "比分相符·对称"
    if rel == "mirror":
        return "比分镜像·非对称" if not sym else "比分镜像·对称(=相符)"
    return "比分不符(既非相符也非镜像)"


def comp_group(lg):
    cups_intl = {"日天皇杯", "亚洲杯", "奥运女足", "奥运男足", "世预赛", "德超杯", "意超杯", "亚运女足", "亚运男足", "世界杯", "世界杯20",
                 "女世界杯", "欧洲杯", "欧国联", "欧预赛", "亚预赛", "非预赛", "美洲杯", "非洲杯", "金杯赛", "东南亚锦", "东亚锦", "女东亚锦",
                 "女亚洲杯", "女欧洲杯", "联合会杯", "俱世界杯", "国冠杯", "俱乐部赛", "国际赛", "中国杯", "麒麟杯", "中美洲杯", "波罗杯",
                 "智利甲级联赛附加赛", "Copa America Qualification", "Concacaf Nations League", "Play-offs 1/2", "杯赛", "J.League Asia Challenge"}
    domestic_cup = {"英足总杯", "英联赛杯", "英社区盾", "英锦标赛", "苏格兰", "苏足总杯", "苏联赛杯", "意大利杯", "法国杯", "法联赛杯", "法超杯",
                    "德国杯", "荷兰杯", "荷超杯", "葡萄牙杯", "葡联赛杯", "葡超杯", "西班牙", "西国王杯", "西超杯", "比利时杯", "比超杯", "俄罗斯杯",
                    "俄超杯", "挪威杯", "挪超杯", "瑞典杯", "澳大利亚杯", "澳杯", "公开赛杯", "中北美冠", "亚冠精英", "亚冠乙", "解放者杯",
                    "俱乐部杯", "南美", "智利杯", "智超杯", "墨西哥杯", "墨超杯", "墨冠杯", "巴西杯", "圣保罗锦", "韩国杯", "日联赛杯", "日超杯",
                    "优胜者杯", "欧超杯", "欧协联"}
    if lg in cups_intl:
        return "国家队/洲际/中立场杯赛"
    if lg in domestic_cup:
        return "国内杯赛/超级杯"
    return "联赛/附"


print("== 联赛分组 × 是否覆盖 ==")
grp = Counter((comp_group(r["league_jc"]), "covered" if r["has_srct_1x2"] else "uncovered") for r in rows)
for k, n in sorted(grp.items()):
    print("  ", k, n)
print("uncovered leagues:", len({r["league_jc"] for r in unc}))

print("== 未覆盖：名字方向 × 比分证据 ==")
ct = Counter((r["n_name"], bucket(r)) for r in unc)
for k, n in sorted(ct.items(), key=lambda kv: (kv[0][0], -kv[1])):
    print("  ", k, n)

print("== 未覆盖 N=same × 比分镜像·非对称（=已检出的帧反转/改判候选）==")
for r in unc:
    if r["n_name"] == "same" and bucket(r) == "比分镜像·非对称":
        print("  ", r["jc_match_id"], r["league_jc"], r["season"], r["kickoff_date"], r["home_jc"], r["away_jc"], "|", r["home_srct"], r["away_srct"], "| jc", r["jc_score"], "srct", f"{r['srct_hg']}:{r['srct_ag']}", "| v6_swap", r["v6_swap"], r["tier"], r["method"])
print("== 未覆盖 N=reversed × 比分证据 ==")
print(dict(Counter(bucket(r) for r in unc if r["n_name"] == "reversed")))
print("== 未覆盖 N=unknown ==")
for r in unc:
    if r["n_name"] == "unknown":
        print("  ", r["jc_match_id"], r["league_jc"], r["home_jc"], r["away_jc"], "|", r["home_srct"], r["away_srct"], r["tier"], r["method"], r["score_rel"])

# 估计：按联赛看 N=same 行里「帧反转检出率」与「不可测数」
print("== 按联赛：N=same 行的 检出 / 可测 / 不可测（比分对称或无比分）==")
by_lg = defaultdict(Counter)
for r in unc:
    if r["n_name"] != "same":
        continue
    b = bucket(r)
    by_lg[r["league_jc"]][b] += 1
det_lg = {lg: c["比分镜像·非对称"] for lg, c in by_lg.items() if c["比分镜像·非对称"]}
for lg in sorted(by_lg, key=lambda l: -det_lg.get(l, 0))[:400]:
    c = by_lg[lg]
    det = c["比分镜像·非对称"]
    ok_nonsym = c["比分相符·非对称"]
    hidden = c["比分相符·对称"] + c["无比分(无效/未结算/源缺)"] + c["比分镜像·对称(=相符)"] + c["比分不符(既非相符也非镜像)"]
    if det or lg in ("日天皇杯", "世预赛", "奥运男足", "亚冠精英", "英足总杯", "德国杯", "意大利杯", "法国杯", "荷兰杯", "西国王杯", "日联赛杯", "世界杯", "欧洲杯", "亚冠乙", "解放者杯", "巴西杯", "美职", "日职"):
        print(f"   {lg:12s} 检出={det} 可测相符(非对称)={ok_nonsym} 不可测={hidden}  合计={sum(c.values())}")
tot_det = sum(c["比分镜像·非对称"] for c in by_lg.values())
tot_ok = sum(c["比分相符·非对称"] for c in by_lg.values())
tot_hidden = sum(c["比分相符·对称"] + c["无比分(无效/未结算/源缺)"] + c["比分镜像·对称(=相符)"] + c["比分不符(既非相符也非镜像)"] for c in by_lg.values())
print(f"合计 N=same: 检出镜像非对称={tot_det} 相符非对称={tot_ok} 不可测={tot_hidden}")
