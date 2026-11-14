#!/usr/bin/env python3
"""E-45 U3：人气条件化（只测不押，D-06/D-07 惯例；只读）。

prereg-e45-route-a §4 冻结口径：
- gap=JC 报价隐含 − 公允锚隐含（EM-1 协议；主锚 avgc 简单归一；Shin 复读
  敏感性注记随报告——本面公允锚为 avgc 多书均值，Shin 复读=注记不作判读面）；
- 三轴分层（§4.3 冻结）：大赛窗（欧洲杯/世界杯/洲际大赛赛期日历窗 vs 常规窗）
  × 联赛档（五大/次级）× 热度带（停售赔率 <2 / 2–4 / 4–8（含8）/ >8）；
  主判读面=o≥4–8 冷门格；热门格（<2 带内 o1.5–2.0）预期不过如实写；
- 强队侧标记=当季联赛最终积分榜 Top-6（注记写死：条件测量非交易特征，
  只测不押无前视问题；作切片注记不作判读轴）；
- α=0.05 单侧（冷门格高估方向为正）；n 地板 ≥200/格；BH 族=本轮全部
  人气切片×格带（2×2×4×3=48 格，全阴/样本不足/无行 p=1.0 入族）；
  MDE₈₀=2.8016·SE 随报；三窗 E-32 口径（验证窗 BH 判读、确认窗一次性）；
- 逐票 breakeven δ=(1−oq)/o 量纲表随判读（@o=8.0 q=12% 对照）；
- 平局方向本地反向预设（§5）：预设=gap_d>0（平局带高估）；反向=异常读数。

输出：stdout（tee 到 u3-raw-output.txt）。
"""

from __future__ import annotations

import sys
from collections import defaultdict

import numpy as np

import e45_lib as L

ARCHIVED = "/Users/chevy/Desktop/code/goalx/docs/plans/autoresearch-20261107/reports"
sys.path.insert(0, ARCHIVED)
from _lib import devig, load_euro, load_jc, pair_fixtures  # noqa: E402
import _lib  # noqa: E402

_lib.LEAGUE_MAP["比利时甲级联赛"] = "比甲"  # 在库扩展（内存补映射，不改归档 _lib）


def window_of(season: str | None) -> str | None:
    if not season or len(season) < 4:
        return None
    y0 = int(season[:4])
    if y0 <= 2021:
        return "search"
    if y0 in (2022, 2023):
        return "validation"
    if y0 in (2024, 2025):
        return "confirmation"
    return None


def top6_tables(eu_rows: list[dict]) -> dict[tuple[str, str], frozenset[str]]:
    """corpus 全季赛果 → (联赛, 季) 最终积分榜 Top-6（3 分制，净胜球→进球 tie-break）。"""
    tbl: dict[tuple[str, str], dict[str, list[int]]] = defaultdict(
        lambda: defaultdict(lambda: [0, 0, 0]))  # pts, gd, gf
    for e in eu_rows:
        lg, se = e["league"], e["season"]
        if not se or e["hg"] is None:
            continue
        for team, gf, ga in ((e["home"], e["hg"], e["ag"]), (e["away"], e["ag"], e["hg"])):
            r = tbl[(lg, se)][team]
            r[0] += 3 if gf > ga else (1 if gf == ga else 0)
            r[1] += gf - ga
            r[2] += gf
    out: dict[tuple[str, str], frozenset[str]] = {}
    for k, teams in tbl.items():
        if len(teams) < 12:  # 不完整季（如 2015-16 半季/进行中季）不产 Top-6
            continue
        ranked = sorted(teams.items(), key=lambda kv: (-kv[1][0], -kv[1][1], -kv[1][2]))
        out[k] = frozenset(t for t, _ in ranked[:6])
    return out


def main() -> None:
    jc_rows = load_jc()
    eu_rows = load_euro()
    pairs, pstats = pair_fixtures(jc_rows, eu_rows)
    print("== E-45 U3：人气条件化 JC gap（只测不押；avgc 简单归一主锚）==")
    print(f"配对：{pstats}")

    top6 = top6_tables(eu_rows)
    n_top6_seasons = len(top6)
    print(f"强队侧标签（当季最终积分榜 Top-6）：{n_top6_seasons} 个联赛×季表已写死"
          f"（≥12 队全季才产表；注记=条件测量非交易特征，无前视问题）")

    obs = []  # (sid, window, major, tier, band, dir, gap, has_top6)
    drop = defaultdict(int)
    for jc, eu in pairs:
        w = window_of(eu["season"])
        if w is None:
            drop["窗外季(2026-27/无季)"] += 1
            continue
        if eu["avgc_h"] is None or min(x or 0 for x in eu["avgc"]) <= 1.0:
            drop["无 avgc 锚"] += 1
            continue
        pi_jc_raw = (1.0 / jc["jc"][0], 1.0 / jc["jc"][1], 1.0 / jc["jc"][2])
        z_jc = sum(pi_jc_raw)
        pi_avgc = devig(eu["avgc"])
        if pi_avgc is None:
            drop["avgc devig 失败"] += 1
            continue
        date = str(eu["kickoff"])[:10]
        major = L.major_window(date)
        tier = L.league_tier(eu["league"])
        t6 = top6.get((eu["league"], eu["season"]))
        has_top6 = bool(t6 and (eu["home"] in t6 or eu["away"] in t6))
        for i, (dname, o) in enumerate((("h", jc["jc"][0]), ("d", jc["jc"][1]), ("a", jc["jc"][2]))):
            obs.append({"sid": jc["sid"], "window": w,
                        "major": "大赛窗" if major else "常规窗",
                        "major_name": major or "",
                        "tier": tier, "band": L.heat_band(o), "dir": dname,
                        "gap": pi_jc_raw[i] / z_jc - pi_avgc[i],
                        "o": o, "has_top6": has_top6})
    print(f"观测（场×方向）：{len(obs)}；弃：{dict(drop)}")
    major_names = defaultdict(int)
    for o_ in obs:
        if o_["major_name"]:
            major_names[o_["major_name"]] += 1
    print("大赛窗观测构成（场×方向）：", dict(sorted(major_names.items())) or "空——欧洲杯/世界杯赛期国内联赛停摆，仅 1 月洲际杯窗与联赛重叠")

    # ---- 基线层：同格无条件 gap（E-06 收盘公允锚地基对照层）----
    print("\n-- 基线层：无条件 gap=π_jc−π_avgc（band×方向，全窗 pooled；对照层）--")
    print(f"{'带':<5}{'方向':<4}{'n':>7}{'gap̄':>9}{'±se':>8}{'z':>7}{'MDE80':>8}")
    for band in ("<2", "2-4", "4-8", ">8"):
        for d in ("h", "d", "a"):
            sub = [o_ for o_ in obs if o_["band"] == band and o_["dir"] == d]
            m, s, n = L.clustered_mean([(o_["sid"], o_["gap"]) for o_ in sub])
            z = m / s if s and s > 0 else float("nan")
            print(f"{band:<5}{d:<4}{n:>7}{m*100:>+9.3f}{s*100:>8.3f}{z:>7.2f}"
                  f"{L.MDE80_K*s*100 if s == s else float('nan'):>8.3f}")

    # ---- 主面：三轴切片（大赛窗×联赛档×热度带×方向）----
    cells = [(maj, tier, band, d)
             for maj in ("常规窗", "大赛窗") for tier in ("五大", "次级")
             for band in ("<2", "2-4", "4-8", ">8") for d in ("h", "d", "a")]
    fam_val: list[tuple[str, float]] = []
    detail = {}
    print("\n-- 主面：条件 gap 切片（z 单侧正向=JC 高估方向；α=0.05；验证窗 BH 族=48 格）--")
    for w in ("search", "validation", "confirmation"):
        print(f"\n[{w}]（判读=validation；n 地板 200/格）")
        print(f"{'切片':<26}{'n':>6}{'gap̄':>9}{'±se':>8}{'z':>7}{'MDE80':>8}{'强队侧占比':>10}")
        for maj, tier, band, d in cells:
            sub = [o_ for o_ in obs if o_["window"] == w and o_["major"] == maj
                   and o_["tier"] == tier and o_["band"] == band and o_["dir"] == d]
            m, s, n = L.clustered_mean([(o_["sid"], o_["gap"]) for o_ in sub])
            z = m / s if s and s > 0 else float("nan")
            top6_share = float(np.mean([o_["has_top6"] for o_ in sub])) if sub else float("nan")
            eid = f"{maj}|{tier}|{band}|{d}"
            detail[(eid, w)] = {"n": n, "m": m, "se": s, "z": z, "top6": top6_share}
            if w == "validation":
                fam_val.append((eid, z if (s == s and n >= 200) else float("nan")))
            flag = "" if n >= 200 else " n<地板"
            print(f"{eid:<26}{n:>6}{m*100:>+9.3f}{s*100:>8.3f}{z:>7.2f}"
                  f"{L.MDE80_K*s*100 if s == s else float('nan'):>8.3f}{top6_share:>10.3f}{flag}")

    bh_pass = L.bh_family(fam_val, alpha=0.05)
    print(f"\nBH 族=48 格轮级单家族；验证窗存活：{sorted(bh_pass) if bh_pass else '无'}")
    if bh_pass:
        print("[confirmation 一次性消费]（幸存格）")
        for eid in sorted(bh_pass):
            dd = detail[(eid, "confirmation")]
            ok = dd["n"] >= 200 and dd["z"] == dd["z"]
            verdict = ("存活" if ok and dd["z"] > 1.6449 else
                       "死" if dd["n"] > 0 else "无行（无法识别）")
            print(f"  {eid}: n={dd['n']} gap̄={dd['m']*100:+.3f}pp z={dd['z']:+.2f} "
                  f"MDE80={L.MDE80_K*dd['se']*100 if dd['se']==dd['se'] else float('nan'):.3f}pp → {verdict}")
    else:
        print("[confirmation 不消费]：验证窗 BH 零存活")

    # ---- 逐票 breakeven δ 量纲表 ----
    print("\n-- 逐票 breakeven δ=(1−oq)/o=1/o−q 量纲表（红线 2：禁 pp vs 抽水直比）--")
    print("q\\o    " + "".join(f"{o:>9.1f}" for o in (1.5, 2.0, 4.0, 6.0, 8.0, 12.0, 20.0)))
    for q in (0.05, 0.08, 0.10, 0.12, 0.125, 0.15, 0.25, 0.40, 0.55):
        cellsq = []
        for o in (1.5, 2.0, 4.0, 6.0, 8.0, 12.0, 20.0):
            d = 1.0 / o - q
            if d > 1e-12:
                cellsq.append(f"{100*d:>+8.2f}%")
            elif abs(d) <= 1e-12:
                cellsq.append(f"{'打平0':>8}")
            else:
                cellsq.append(f"{'已翻正':>8}")
        print(f"{q:<7.3f}" + "".join(f"{c:>9}" for c in cellsq))
    print("注：δ>0=该票按 q 为真概率时税前已正 EV；@o=8.0 需 q>12.50% 翻正（prereg 例："
          "q=12% 起需 +0.50pp；预注册引用的 0.9pp 系其自举例，量纲表以本表机械值为准）")

    # ---- 平局方向本地反向预设 ----
    print("\n-- 平局方向本地反向预设（§5：预设=平局带高估 gap_d>0；反向=异常读数不翻案）--")
    for band in ("<2", "2-4", "4-8", ">8"):
        dd = detail.get((f"常规窗|五大|{band}|d", "validation"))
        if dd and dd["n"] >= 200:
            note = "同向（高估）" if dd["m"] > 0 else "反向（低估，文献方向）→ 异常读数记录，不翻案"
            print(f"  常规窗|五大|{band}|d: n={dd['n']} gap̄={dd['m']*100:+.3f}pp z={dd['z']:+.2f} → {note}")


if __name__ == "__main__":
    main()
