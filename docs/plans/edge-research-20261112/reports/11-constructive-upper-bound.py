#!/usr/bin/env python3
# 票 11（edge-research-20261112）：路线 C 首轮门——可构造上限侦察 + 支付函数
# 复算 + 人群设定敏感性（限投研究票，不做策略收益推断、不构票回测）。
#
# 三个验收件（对 spec User Story 16/17/18，总账 E-39 假设 H-C1/H-C2/H-C3）：
#
# 1. 可构造上限（H-C1）：真实期次上，事前可构造的整票乘积上界
#    max ∏(fair_i/share_i)（9/14 腿）。**方法=逐腿 argmax 精确最大**（不是
#    仅上界）：一张票每场恰一向 → 单腿取 max_o p_io/q_io；14 腿票=14 个
#    腿最大值连乘；任9=按腿最大值降序取前 9 连乘（腿间可分⇐选择集与
#    逐腿选择独立可分）。票 06 修正口径（betting/pool_strategy.cold_candidates
#    同族：整票 EV 增益 ⟺ 单腿比值比较）。
#    fair 锚=sporttery had 收盘（bronze jc 档，sid 直连优先/名字匹配兜底）
#    + corpus match_features 收盘（mf 档，avgc 优先 psc 回落）——**票 30
#    重建机器直用**（匹配器 sid 子样本验证吻合率 1.000，报告带验证行）。
#    收盘锚 PIT 已验证（三轴 review 2026-11-13）：sid 直连子样本
#    n=10,217，末笔 updateDate/updateTime 无一晚于开球日（日粒度
#    0 违例，最晚样本落开球日 23:18 北京钟）。库内 kickoff_utc 为
#    日粒度（16:00Z≡北京日界，占 10,823/10,835）——小时级时刻验证
#    数据面不可得（如需更细须引入真实开球时刻源）。
#    share=人群模型份额（份额代理）：库内实测份额仅 4 期（源B死后）、
#    P0 投影仅 242 fixtures PIT——全量份额只能按人群设定代理，
#    **份额代理 ≠ 公众真实购票份额**，边界全程标注。
# 2. 支付函数（H-C2）：官方真实支付结构（04 号研究卡官方原文定版：
#    返奖 65%=当期奖金 64%+调节基金 1%；任九单级=当期奖金 100%+奖池和
#    调节基金转入+单注 500 万截断；14 场两级=一级当期 70%+奖池/调节基金
#    转入、二级 30%）对 prize_tiers 逐期复算，误差分布钉数。
# 3. 人群设定敏感性（H-C3）：≥2 个低维人群设定（S0 市场镜面/S1 投票外推
#    shift/S2 注数面可行域 shift 角点/S3 复式均匀混合）下：上限侦察读数
#    是否翻转 + 样本外（train≤2022 / test≥2023）中奖注数 W1/W2 与派彩 d1
#    的解释力（quasi-Poisson 过离散口径，票 30 修订 C1 同法）。
#    过离散 L（复式捆绑的 E[W] 乘法抬升，票 30「水平抬升」参数）以
#    train 拟合 L̂=ΣW1/ΣE1[fair] 进入门读数（EV_ub/L̂）与 OOS 模型族。
#
# 只读纪律（票 06/30 先例）：sqlite 主库走文件级快照 cp 后只读，duckdb
# read_only，bronze ndjson 只读，全程零写任何库。stdout 全部钉进
# 11-first-gate.md（原始输出另存 11-raw-output.txt）。
#
# 用法：uv run python 11-constructive-upper-bound.py [snapshot.db]
#   snapshot.db 默认 /tmp/goalx-ro-snapshot.db（cp data/goalx.db 而来）。

from __future__ import annotations

import datetime as dt
import gzip
import json
import math
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import numpy as np

# 数据面路径与兄弟脚本 build_face.py 同惯例：Path.home() 定位、GOALX_CORPUS
# 可覆写（跑数环境无 /Users/chevy 假设）。
BRONZE = str(Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz")
DUCK = os.environ.get("GOALX_CORPUS", str(Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"))
DB = sys.argv[1] if len(sys.argv) > 1 else "/tmp/goalx-ro-snapshot.db"

# —— 票 30 冻结常量（直用）——
NICK: dict[str, str] = {}
for _a, _b in [
    ("曼城", "曼彻斯特城"), ("曼联", "曼彻斯特联"), ("皇马", "皇家马德里"),
    ("马竞技", "马德里竞技"), ("社会", "皇家社会"), ("莱切城", "莱切斯特城"),
    ("国米", "国际米兰"), ("米兰", "AC米兰"), ("狼队", "伍尔弗汉普顿"),
    ("西汉姆", "西汉姆联"), ("斯托克", "斯托克城"), ("加的夫", "加迪夫城"),
    ("维拉", "阿斯顿维拉"), ("热刺", "托特纳姆热刺"), ("那不勒", "那不勒斯"),
    ("塞维利", "塞维利亚"), ("博洛尼", "博洛尼亚"), ("彼得堡", "彼得伯勒联"),
    ("米德尔", "米德尔斯堡"), ("谢周三", "谢菲尔德星期三"), ("普利茅", "普利茅斯"),
    ("比利亚", "比利亚雷亚尔"), ("拉斯帕", "拉斯帕尔马斯"), ("阿拉维", "阿拉维斯"),
    ("希洪", "希洪竞技"), ("拉科", "拉科鲁尼亚"), ("格拉纳", "格拉纳达"),
    ("巴黎", "巴黎圣日耳曼"), ("尤文", "尤文图斯"), ("巴萨", "巴塞罗那"),
    ("奥萨苏", "奥萨苏纳"), ("毕尔巴", "毕尔巴鄂竞技"), ("埃因霍", "埃因霍温"),
    ("圣日尔", "巴黎圣日尔曼"), ("拜仁", "拜仁慕尼黑"), ("多特", "多特蒙德"),
    ("沙尔克", "沙尔克04"), ("霍芬海", "霍芬海姆"), ("因戈尔", "因戈尔施塔特"),
    ("达姆施", "达姆施塔特"), ("沃尔夫", "沃尔夫斯堡"), ("门兴", "门兴格拉德巴赫"),
    ("奥格斯", "奥格斯堡"), ("勒沃库森", "勒沃库森"), ("法兰克福", "法兰克福"),
    ("汉诺威", "汉诺威96"), ("不莱梅", "云达不莱梅"),
]:
    NICK.setdefault(_a, _b)
LG_FIX = {"欧冠": "欧冠杯", "欧罗巴": "欧罗巴杯"}

# —— 官方支付结构定版（04 号研究卡卡 4 官方原文；出处=国家体彩中心/陕西体彩
#    任九规则 + 新浪/搜狐 14 场规则双源，见研究卡出处行）——
CURRENT_PRIZE_RATE = 0.64   # 当期奖金 = 销量 64%（另 1% 调节基金，合计返奖 65%）
TIER1_SHARE_14 = 0.70       # 14 场：一级 = 当期奖金 70% + 奖池/调节基金转入
TIER2_SHARE_14 = 0.30       # 14 场：二级 = 当期奖金 30%
CAP_PER_NOTE = 5_000_000.0  # 单注（含派奖）封顶 ¥500 万
POOL_RETURN_RATE = 0.65     # 票 06 固定系数（对照线 L0 用）
BREAKEVEN_L0 = 1.0 / POOL_RETURN_RATE  # 1.5385（单次抽水近似口径的对照线）
C14_9 = math.comb(14, 9)  # C(14,9)=2002

# —— 人群份额设定（S=share proxy；全部标注：份额代理≠公众真实购票份额）——
# S1 极点 = E-23/E-24 投票口径行为层注数面外推（票 30 P1：δ_F>0=热门低配）。
# S2 = 票 30 修订 C2 注数面 2D 可行域（δ_D∈[0,8pp]×δ_F∈[−8,−5.5]pp）角点+中点。
# S3 = 复式均匀混合：边际向 1/3 收缩 m=0.2（复式票据跨向摊开的低维代理）。
S1_POINT = (0.067, 0.049)
S2_CORNERS = [(0.0, -0.055), (0.08, -0.055), (0.0, -0.08), (0.08, -0.08)]
S2_MID = (0.04, -0.0675)
MIX_M = 0.2


def lcs_len(a: str, b: str) -> int:
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            if k > best:
                best = k
    return best


def sim_ok(pool_n: str, src_n: str) -> bool:
    if pool_n == src_n:
        return True
    if len(pool_n) >= 2 and len(src_n) >= 2 and (
        src_n.startswith(pool_n) or pool_n.startswith(src_n)
        or src_n.endswith(pool_n) or pool_n.endswith(src_n)
    ):
        return True
    need = 2 if len(pool_n) <= 2 else min(len(pool_n), 3)
    return len(pool_n) <= 4 and lcs_len(pool_n, src_n) >= need


def days(d0: str):
    for off in (-1, 0, 1):
        yield (dt.date.fromisoformat(d0) + dt.timedelta(days=off)).isoformat()


def devig(h: float, d: float, a: float) -> tuple[float, float, float] | None:
    if min(h, d, a) <= 1.0:
        return None
    inv = np.array([1.0 / h, 1.0 / d, 1.0 / a])
    s = inv.sum()
    if s <= 0 or not np.isfinite(s):
        return None
    return float(inv[0] / s), float(inv[1] / s), float(inv[2] / s)


def shift(f, d_d: float, d_f: float):
    """票 30 M-behav 平移（冻结）：平局 +δD、热门(argmax) −δF、冷门吸收余量；
    截断 [0.01,0.98] 后归一。δ_F>0=热门低配（E-23 投票同向）。"""
    q = list(f)
    fav = int(np.argmax(f))
    if fav == 1:
        q[1] = f[1] + d_d - d_f
        others = [0, 2]
    else:
        q[1] = f[1] + d_d
        q[fav] = f[fav] - d_f
        others = [i for i in (0, 2) if i != fav]
    resid = (d_d - d_f) / len(others)
    for i in others:
        q[i] = f[i] - resid
    q = [max(0.01, min(0.98, x)) for x in q]
    s = sum(q)
    return tuple(x / s for x in q)


def mix_uniform(q, m: float = MIX_M):
    return tuple((1 - m) * x + m / 3.0 for x in q)


def quasi_phi(w: np.ndarray, e: np.ndarray) -> float:
    mask = e > 0
    n = int(mask.sum())
    if n < 2:
        return float("nan")
    return float(((w[mask] - e[mask]) ** 2 / e[mask]).sum() / (n - 1))


def elementary_9(x: list[float]) -> float:
    """e_9(x) = Σ_{|S|=9} ∏_{i∈S} x_i（均匀选场假设下随机票全对概率×C(14,9)）。
    DP 实现（多项式系数递推），等价于 Σ over C(14,9)=2002 个 9-子集。"""
    e = [1.0] + [0.0] * 9
    for xi in x:
        for k in range(9, 0, -1):
            e[k] += e[k - 1] * xi
    return e[9]


def main() -> None:
    print("=" * 78)
    print("票 11 · 路线 C 首轮门：可构造上限侦察 + 支付函数复算 + 人群设定敏感性")
    print("快照:", DB, "| duckdb: read_only | bronze: 只读 | 零写任何库")
    print("=" * 78)

    # ------------------------------------------------ 1) 三源装载（票 30 机器）
    jc: dict[str, dict] = {}
    by_day_jc: dict[str, list[dict]] = defaultdict(list)
    with gzip.open(BRONZE, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            p = r["payload"]
            oh = p.get("oddsHistory") or {}
            hl = oh.get("hadList") or []
            if not hl:
                continue
            c = hl[-1]
            try:
                odds = (float(c["h"]), float(c["d"]), float(c["a"]))
            except (KeyError, ValueError, TypeError):
                continue
            j = {
                "home": (oh.get("homeTeamAllName") or "").replace(" ", ""),
                "away": (oh.get("awayTeamAllName") or "").replace(" ", ""),
                "date": (c.get("updateDate") or "")[:10],
                "score": p.get("sectionsNo999"),
                "odds": odds,
                "cancel": bool(p.get("isCancel")),
            }
            jc[str(r["sid"])] = j
            by_day_jc[j["date"]].append(j)

    dcon = duckdb.connect(DUCK, read_only=True)
    mf_rows = dcon.sql(
        """select league, home, away, cast(kickoff as date), home_goals, away_goals,
                  coalesce(avgc_home, psc_home) h, coalesce(avgc_draw, psc_draw) d,
                  coalesce(avgc_away, psc_away) a
           from match_features
           where admin_excluded = 0 and home_goals is not null"""
    ).fetchall()
    dcon.close()
    by_day_mf: dict[str, list[tuple]] = defaultdict(list)
    for lg, h, a, d, hg, ag, oh_, od_, oa_ in mf_rows:
        if oh_ is None or oh_ <= 1 or od_ is None or od_ <= 1 or oa_ is None or oa_ <= 1:
            continue
        by_day_mf[d.isoformat()].append(
            (h.replace(" ", ""), a.replace(" ", ""), (float(oh_), float(od_), float(oa_)),
             int(hg), int(ag), LG_FIX.get(lg, lg))
        )

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    periods = con.execute(
        """select p.id, p.period_no, s.prize_tiers, s.rollover_in
           from pool_periods p join pool_states s on s.pool_period_id = p.id
           where p.market_code = 'ttt14' and s.prize_tiers is not null
           order by cast(p.period_no as integer)"""
    ).fetchall()
    mrows = con.execute(
        "select pool_period_id, source_match_id, league, home_team, away_team, kickoff_utc "
        "from pool_matches"
    ).fetchall()
    n_goals4 = con.execute(
        """select count(*) from pool_periods p join pool_states s on s.pool_period_id = p.id
           where p.market_code = 'goals4' and s.prize_tiers is not null"""
    ).fetchone()[0]
    n_measured = con.execute(
        "select count(distinct pool_period_id) from public_shares"
    ).fetchone()[0]
    con.close()
    byp: dict[int, list[tuple]] = defaultdict(list)
    for pid, smi, lg, h, a, ko in mrows:
        byp[pid].append(
            (str(smi) if smi else None, lg, (h or "").replace(" ", ""),
             (a or "").replace(" ", ""), (ko or "")[:10])
        )

    def resolve(smi, lg, home, away, d0):
        if smi and smi in jc:
            j = jc[smi]
            f = devig(*j["odds"])
            if f is None:
                return None
            if j["cancel"] or not j["score"] or ":" not in str(j["score"]):
                return ("jc-sid", f, None)
            hg, ag = str(j["score"]).split(":")
            return ("jc-sid", f, 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2))
        h2, a2 = NICK.get(home, home), NICK.get(away, away)
        cs = [j for dd in days(d0) for j in by_day_jc.get(dd, [])
              if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
        if len(cs) == 1:
            j = cs[0]
            f = devig(*j["odds"])
            if f is None:
                return None
            if j["cancel"] or not j["score"] or ":" not in str(j["score"]):
                return ("jc-name", f, None)
            hg, ag = str(j["score"]).split(":")
            return ("jc-name", f, 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2))
        lg2 = LG_FIX.get(lg, lg)
        ms = [m for dd in days(d0) for m in by_day_mf.get(dd, [])
              if sim_ok(h2, m[0]) and sim_ok(a2, m[1]) and m[5] == lg2]
        if len(ms) == 1:
            m = ms[0]
            f = devig(*m[2])
            if f is None:
                return None
            return ("mf", f, 0 if m[3] > m[4] else (1 if m[3] == m[4] else 2))
        return None

    # 匹配器验证行（票 30 同法：sid 直连子样本上名字匹配吻合率）
    val_total = val_yield = val_hit = 0
    for pid, rows in byp.items():
        for smi, lg, h, a, d in rows:
            if not (smi and smi in jc):
                continue
            val_total += 1
            h2, a2 = NICK.get(h, h), NICK.get(a, a)
            cs = [j for dd in days(d) for j in by_day_jc.get(dd, [])
                  if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
            if len(cs) == 1:
                val_yield += 1
                val_hit += 1 if cs[0] is jc[smi] else 0

    # ------------------------------------------- 2) 期次组装（票 30 纳入门 + 任9 面）
    sample: list[dict] = []
    drop_list = drop_unres = drop_tier = 0
    for r in periods:
        state = json.loads(r["prize_tiers"])
        sfc = state.get("sfc") or {}
        sale = sfc.get("total_sale")
        if not sale or sale <= 0:
            drop_tier += 1
            continue
        tiers = sfc.get("tiers") or []
        seen = set()
        dedup: list[dict] = []
        for t in tiers:
            key = (t.get("level"), t.get("stake_count"), t.get("stake_amount"), t.get("prize_amount"))
            if key in seen:
                continue
            seen.add(key)
            dedup.append(t)
        w1 = w2 = prize1 = prize2 = 0.0
        rj_w = rj_prize = 0.0
        for t in dedup:
            lvl = str(t.get("level") or "")
            if "派奖" in lvl:
                continue
            cnt = float(t.get("stake_count") or 0.0)
            amt = float(t.get("prize_amount") or 0.0)
            if "任" in lvl or "9" in lvl:
                rj_w, rj_prize = cnt, amt
            elif "一" in lvl:
                w1, prize1 = cnt, amt
            elif "二" in lvl:
                w2, prize2 = cnt, amt
        rjf = state.get("rj") or {}
        if not rj_prize and rjf.get("tiers"):
            t9 = rjf["tiers"][-1]
            rj_w = float(t9.get("stake_count") or 0.0)
            rj_prize = float(t9.get("prize_amount") or 0.0)
        rj_sale = (rjf.get("total_sale") or (state.get("rj_amounts") or {}).get("total_sale") or 0.0)
        ms = byp.get(r["id"], [])
        if len(ms) != 14:
            drop_list += 1
            continue
        legs, srcs = [], []
        bad = False
        for smi, lg, h, a, d in ms:
            res = resolve(smi, lg, h, a, d)
            if res is None:
                bad = True
                break
            src, f, o = res
            if o is None:
                bad = True
                break
            legs.append((f, o))
            srcs.append(src)
        if bad:
            drop_unres += 1
            continue
        n_jc = sum(1 for s in srcs if s.startswith("jc"))
        sample.append(
            {
                "no": r["period_no"],
                "sale": sale, "pool_after": float(r["rollover_in"] or 0.0),
                "w1": w1, "w2": w2, "prize1": prize1, "prize2": prize2,
                "rj_w": rj_w, "rj_prize": rj_prize, "rj_sale": float(rj_sale),
                "legs": legs, "draws": sum(1 for _, o in legs if o == 1),
                "anchor": "jc" if n_jc == 14 else ("mf" if n_jc == 0 else "mixed"),
                "year": int("20" + r["period_no"][:2]),
            }
        )
    # 滚存链：前驱期 pool_after + 前驱封顶溢出（实测两点：①18121 封顶 1 注 500 万，
    # 溢出 ¥966 万实滚入 18122 一级奖池而端点 pool_after=0——官方 poolBalanceAfterDraw
    # 不含封顶溢出；②W1=0 期的未中出基金已含在 pool_after 内——溢出顶加仅对
    # 「前驱有中奖人（W1>0）」计，否则双计。期号连续才可信。）
    for i, p in enumerate(sample):
        prev_ok = i > 0 and int(sample[i - 1]["no"]) + 1 == int(p["no"])
        if prev_ok:
            prev = sample[i - 1]
            overflow = (max(0.0, TIER1_SHARE_14 * CURRENT_PRIZE_RATE * prev["sale"] - prev["prize1"])
                        if prev["w1"] > 0 else 0.0)
            p["rollover_in"] = prev["pool_after"] + overflow
        else:
            p["rollover_in"] = 0.0
        p["chain_ok"] = prev_ok

    print("\n[0) 覆盖账]")
    print("  prize_tiers 对账：ttt14 %d 期 + goals4 %d 期 = %d 期（账面 1,738 口径）"
          % (len(periods), n_goals4, len(periods) + n_goals4))
    print("  份额面缺口：实测 public_shares 仅 %d 期（源B死后零采集，E-27）；"
          "P0 投影面（JC had 隐含）库内仅 242 fixtures PIT——全量份额=人群模型代理" % n_measured)
    print("  剔除：奖级缺销量 %d | 名单≠14 场 %d | 场未全解/取消 %d"
          % (drop_tier, drop_list, drop_unres))
    print("  重建全解期 n=%d（n_场=%d）；任9 面可用（奖池>0 且销量>0）n=%d"
          % (len(sample), 14 * len(sample),
             sum(1 for p in sample if p["rj_prize"] > 0 and p["rj_sale"] > 0)))
    print("  [匹配器验证] sid 直连子样本 n=%d：名字匹配产出 %d（%.1f%%），与 sid 真值吻合 %d/%d（%.3f）"
          % (val_total, val_yield, 100.0 * val_yield / max(1, val_total),
             val_hit, val_yield, val_hit / max(1, val_yield)))
    by_year = Counter(p["year"] for p in sample)
    print("  分年：" + "；".join("%s:%d" % (y, c) for y, c in sorted(by_year.items())))
    print("  锚档：jc %d | mf %d | mixed %d"
          % (sum(1 for p in sample if p["anchor"] == "jc"),
             sum(1 for p in sample if p["anchor"] == "mf"),
             sum(1 for p in sample if p["anchor"] == "mixed")))

    # ------------------------------------------- 3) 支付函数逐期复算（H-C2）
    print("\n[1) 支付函数复算]（官方原文定版：任九单级=64% 当期+奖池/调节基金转入+500 万截断；"
          "14 场两级=70/30+转入+截断）")
    # 任9：pred_fund = 0.64×rj_sale（官方 V2 未下发任9滚存面——pool_after 全 0，
    # 复算口径=无转入；实际含转入/调节基金的差额进误差账）。
    rj_errs, rj_cap_hits, rj_n = [], 0, 0
    rj_werrs = []
    for p in sample:
        if p["rj_prize"] <= 0 or p["rj_sale"] <= 0 or p["rj_w"] <= 0:
            continue
        fund_pred = CURRENT_PRIZE_RATE * p["rj_sale"]
        if fund_pred / p["rj_w"] > CAP_PER_NOTE:
            rj_cap_hits += 1
            fund_pred = min(fund_pred, CAP_PER_NOTE * p["rj_w"])
        rj_n += 1
        rj_errs.append(abs(fund_pred - p["rj_prize"]) / p["rj_prize"])
        rj_werrs.append(p["rj_prize"] / p["rj_w"])
    rj_errs = np.array(rj_errs)
    print("  任9：n=%d（W>0）；奖池复现误差中位 %.4f%% p90 %.4f%% 最大 %.4f%%；≤1%% 占比 %.3f；"
          "复算触发封顶 %d 期"
          % (rj_n, 100 * np.median(rj_errs), 100 * np.percentile(rj_errs, 90),
             100 * rj_errs.max(), float((rj_errs <= 0.01).mean()), rj_cap_hits))
    print("    实测每注派彩 d9：中位 ¥%.0f p10 ¥%.0f p90 ¥%.0f（任9 面实付）"
          % (np.median(rj_werrs), np.percentile(rj_werrs, 10), np.percentile(rj_werrs, 90)))
    # 14 场二级（30%，无转入）：pred2 = 0.192×sale
    t2_errs = []
    for p in sample:
        if p["prize2"] > 0:
            t2_errs.append(
                abs(TIER2_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] - p["prize2"]) / p["prize2"])
    t2_errs = np.array(t2_errs)
    print("  14场二级：n=%d；0.192×sale 复现误差中位 %.4f%% p90 %.4f%%；≤1%% 占比 %.3f"
          % (len(t2_errs), 100 * np.median(t2_errs), 100 * np.percentile(t2_errs, 90),
             float((t2_errs <= 0.01).mean())))
    # 14 场一级（70%+转入−封顶溢出回池）：三口径复算——
    # (a) 裸链（前驱 pool_after）；(b) 封顶溢出顶加链（前驱 W1>0 且未付尽）；
    # (c) 无滚存子样本（链内且转入=0：纯 0.448×sale 结构本体）。
    plain_chain_in = {}
    for i, p in enumerate(sample):
        plain_chain_in[id(p)] = (sample[i - 1]["pool_after"]
                                 if p["chain_ok"] else 0.0)

    def report_t1(tag, errs, worst):
        if len(errs) == 0:
            print("  14场一级[%s]：无样本" % tag)
            return
        print("  14场一级[%s]：n=%d；(0.448×sale+转入)∧封顶 复现误差中位 %.4f%% p90 %.4f%% "
              "最大 %.4f%%；≤1%% 占比 %.3f"
              % (tag, len(errs), 100 * np.median(errs), 100 * np.percentile(errs, 90),
                 100 * errs.max(), float((errs <= 0.01).mean())))
        print("    最差 3 期（期号|误差）：" + "；".join(
            "%s|%.2f%%" % (no, 100 * e) for e, no in sorted(worst, reverse=True)[:3]))

    # (a) 裸链
    errs_a, worst_a = [], []
    for p in sample:
        if p["prize1"] <= 0 or not p["chain_ok"]:
            continue
        pred1_unc = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + plain_chain_in[id(p)]
        pred1 = min(pred1_unc, CAP_PER_NOTE * max(p["w1"], 1.0))
        err = abs(pred1 - p["prize1"]) / max(p["prize1"], 1.0)
        errs_a.append(err)
        worst_a.append((err, p["no"]))
    report_t1("裸链 pool_after", np.array(errs_a), worst_a)
    # (b) 顶加链（当前 p["rollover_in"] 已含门控顶加）
    errs_b, worst_b = [], []
    for p in sample:
        if p["prize1"] <= 0 or not p["chain_ok"]:
            continue
        pred1_unc = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
        pred1 = min(pred1_unc, CAP_PER_NOTE * max(p["w1"], 1.0))
        err = abs(pred1 - p["prize1"]) / max(p["prize1"], 1.0)
        errs_b.append(err)
        worst_b.append((err, p["no"]))
    report_t1("封顶溢出顶加链", np.array(errs_b), worst_b)
    # (c) 无滚存子样本
    errs_c, worst_c = [], []
    for p in sample:
        if p["prize1"] <= 0 or not p["chain_ok"] or p["rollover_in"] > 0:
            continue
        pred1 = min(TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"],
                    CAP_PER_NOTE * max(p["w1"], 1.0))
        err = abs(pred1 - p["prize1"]) / max(p["prize1"], 1.0)
        errs_c.append(err)
        worst_c.append((err, p["no"]))
    report_t1("无滚存子样本(纯0.448×sale)", np.array(errs_c), worst_c)
    obs_cap = sum(1 for p in sample
                  if 0 < p["prize1"] and p["prize1"] / max(p["w1"], 1.0) >= CAP_PER_NOTE * 0.999)
    print("    实测封顶命中（每注≈500 万）：%d 期；W1=0（一级无人中，基金滚存）：%d 期"
          % (obs_cap, sum(1 for p in sample if p["w1"] == 0)))

    # ------------------------------------------- 4) 盈亏线（R_eff）
    print("\n[2) 盈亏线]（R_eff=该奖级可竞争奖池/该玩法销量；单张全对票只竞争一级奖池）")
    r14_fund = np.array([(TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]) / p["sale"]
                         for p in sample])
    r14_real = np.array([p["prize1"] / p["sale"] for p in sample])
    r9_real = np.array([p["rj_prize"] / p["rj_sale"] if p["rj_sale"] > 0 else np.nan for p in sample])
    print("  任9：R_eff^fund 恒 0.64（官方未下发任9滚存面）；R_eff^real 中位 %.4f p10 %.4f p90 %.4f"
          % (np.nanmedian(r9_real), np.nanpercentile(r9_real, 10), np.nanpercentile(r9_real, 90)))
    print("    → 任9 盈亏线 1/0.64 = %.4f（票 06 固定线 %.4f 只作对照，两线均报）"
          % (1 / CURRENT_PRIZE_RATE, BREAKEVEN_L0))
    print("  14场一级：R_eff^fund 中位 %.4f p10 %.4f p90 %.4f（含滚存转入，事前可预见）；"
          "R_eff^real 中位 %.4f p10 %.4f p90 %.4f（含封顶实付）"
          % (np.median(r14_fund), np.percentile(r14_fund, 10), np.percentile(r14_fund, 90),
             np.median(r14_real), np.percentile(r14_real, 10), np.percentile(r14_real, 90)))
    ro = [x for x, p in zip(r14_fund, sample) if plain_chain_in[id(p)] > 0]
    print("    → 14场一级线（fund 口径）中位 1/R = %.4f p10 %.4f；真滚存期（前驱 pool_after>0）"
          "%d 期中位线 %.4f（顶加链口径的溢出微顶不计入滚存期判定）"
          % (1 / np.median(r14_fund), 1 / np.percentile(r14_fund, 90), len(ro),
             1 / np.median(ro) if ro else float("nan")))

    # ------------------------------------------- 5) 可构造上限侦察（H-C1）
    print("\n[3) 可构造上限侦察] max ∏(fair/share)（逐腿 argmax 精确最大；9/14 腿）")
    print("  方法：单腿取 max_o p/q；14 腿=14 个腿最大值连乘；任9=腿最大值降序前 9 连乘"
          "（可分性⇒精确最大，非仅上界）")
    # T0：无份额假设的可证上界——任何票 E[payout] ≤ P_hit × min(奖池, 500 万截断)，
    # 取 max-P_hit 票（逐腿 argmax p；任9=前 9 大 p）。若 T0 全期不过线 ⇒ 无条件关门。
    t0_14, t0_9 = [], []
    for p in sample:
        fund14 = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
        pmaxes = sorted((max(f) for f, _ in p["legs"]), reverse=True)
        t0_14.append(float(np.prod(pmaxes)) * min(fund14, CAP_PER_NOTE) / 2.0 - 1.0)
        t0_9.append(float(np.prod(pmaxes[:9])) * min(CURRENT_PRIZE_RATE * p["rj_sale"], CAP_PER_NOTE) / 2.0 - 1.0)
    t0_14, t0_9 = np.array(t0_14), np.array(t0_9)
    print("  [T0 封顶感知无假设上界]（E[payout]≤P_hit×min(基金,500 万)，份额模型无关）")
    print("    14腿：EV_ub 中位 %+.4g p90 %+.4g 最大 %+.4g | >0 %d 期（打平即关门判据）"
          % (np.median(t0_14), np.percentile(t0_14, 90), t0_14.max(), int((t0_14 > 0).sum())))
    print("    任9 ：EV_ub 中位 %+.4g p90 %+.4g 最大 %+.4g | >0 %d 期"
          % (np.median(t0_9), np.percentile(t0_9, 90), t0_9.max(), int((t0_9 > 0).sum())))
    print("    （T0 是极度宽松的上界：忽略同中人数分彩——其过线只说明不能无条件关门，"
          "判读权在份额设定面）")

    settings: list[tuple[str, tuple]] = [
        ("S0 镜面(q=fair)", ("mirror", None)),
        ("S1 投票外推(+6.7pp,+4.9pp)", ("shift", S1_POINT)),
        ("S2a 可行域角点(0,-5.5pp)", ("shift", S2_CORNERS[0])),
        ("S2b 可行域角点(8,-5.5pp)", ("shift", S2_CORNERS[1])),
        ("S2c 可行域角点(0,-8pp)", ("shift", S2_CORNERS[2])),
        ("S2d 可行域角点(8,-8pp)", ("shift", S2_CORNERS[3])),
        ("S2mid 可行域中点(4,-6.75pp)", ("shift", S2_MID)),
        ("S3 复式混合(m=0.2 @S2mid)", ("mix", S2_MID)),
    ]

    def crowd_shares(f, spec):
        kind, point = spec
        if kind == "mirror":
            return f
        q = shift(f, point[0], point[1])
        if kind == "mix":
            q = mix_uniform(q)
        return q

    gate_rows = []
    for name, spec in settings:
        ratios14, ratios9, evs9, evs14 = [], [], [], []
        gm_leg = []       # 腿最大比值的几何均值（14 腿口径）——截断(clip)伪迹可见性
        ev9_unif, ev9_fav = [], []  # max-P 票在两种选场分布假设下的精确结构 EV
        for p in sample:
            fund14 = (TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]) / p["sale"]
            legmax, mypick_x, mypick_p = [], [], []
            for f, _o in p["legs"]:
                q = crowd_shares(f, spec)
                r = [f[k] / q[k] if q[k] > 0 else float("inf") for k in range(3)]
                legmax.append(max(r))
                o_star = int(np.argmax(f))
                mypick_x.append(q[o_star])
                mypick_p.append(f[o_star])
            r14 = float(np.prod(legmax))
            r9 = float(np.prod(sorted(legmax, reverse=True)[:9]))
            ratios14.append(r14)
            ratios9.append(r9)
            evs14.append(fund14 * r14 - 1.0)
            evs9.append(CURRENT_PRIZE_RATE * r9 - 1.0)
            gm_leg.append(float(np.exp(np.mean(np.log(legmax)))))
            # 任9 精确结构（对 max-P 票，条件在自选票面向量 x=q(o*)）：
            # EV = 0.64 × ∏_T p / P_randwin − 1；P_randwin 按选场分布假设两档：
            # 均匀（e_9(x)/C）vs 热门装载（w_S ∝ ∏_{i∈S} maxf——权重可因子化，
            # Σ w_S∏x_S = e_9(x·maxf)/e_9(maxf)）
            order = sorted(range(14), key=lambda i: -mypick_p[i])[:9]
            prod_p = float(np.prod([mypick_p[i] for i in order]))
            prand_unif = elementary_9(mypick_x) / C14_9
            maxf = [max(f) for f, _ in p["legs"]]
            prand_fav = (elementary_9([x * m for x, m in zip(mypick_x, maxf)])
                         / elementary_9(maxf))
            ev9_unif.append(CURRENT_PRIZE_RATE * prod_p / prand_unif - 1.0)
            ev9_fav.append(CURRENT_PRIZE_RATE * prod_p / prand_fav - 1.0)
        ratios14, ratios9 = np.array(ratios14), np.array(ratios9)
        evs9, evs14 = np.array(evs9), np.array(evs14)
        gate_rows.append((name, ratios14, ratios9, evs14, evs9, np.array(ev9_unif)))
        print("  [%s]" % name)
        print("    14腿：max∏ 中位 %.4g p90 %.4g 最大 %.4g（腿几何均值中位 %.3f）| "
              "EV_ub=fund14×max∏−1 中位 %+.4g 最大 %+.4g | 过固定线(>%.4f) %d 期 | 过fund线(EV>0) %d 期"
              % (np.median(ratios14), np.percentile(ratios14, 90), ratios14.max(),
                 float(np.median(gm_leg)),
                 np.median(evs14), evs14.max(), BREAKEVEN_L0,
                 int((ratios14 > BREAKEVEN_L0).sum()), int((evs14 > 0).sum())))
        print("    任9 ：max∏ 中位 %.4g p90 %.4g 最大 %.4g | EV_ub=0.64×max∏−1 中位 %+.4g "
              "最大 %+.4g | 过固定线 %d 期 | 过fund线(1/0.64) %d 期"
              % (np.median(ratios9), np.percentile(ratios9, 90), ratios9.max(),
                 np.median(evs9), evs9.max(), int((ratios9 > BREAKEVEN_L0).sum()),
                 int((ratios9 > 1 / CURRENT_PRIZE_RATE).sum())))
        print("    任9 精确结构 EV（max-P 票；选场分布两档假设）：均匀选场中位 %+.4g p90 %+.4g | "
              "热门装载选场中位 %+.4g——选场分布=未识别维，两档只括弧不判定（[4) 任9 面]检验均匀档）"
              % (np.median(ev9_unif), np.percentile(ev9_unif, 90), np.median(ev9_fav)))

    # ------------------------------------------- 6) 人群设定样本外解释力（H-C3）
    print("\n[4) 人群设定样本外解释力] train ≤2022 / test ≥2023；三观测面：14场 W1/W2、"
          "任9 W_rj（均匀选场假设检验面）、派彩 d1/d9")
    train = [p for p in sample if p["year"] <= 2022]
    test = [p for p in sample if p["year"] >= 2023]
    print("  train n=%d（ΣN=%.0f 注）test n=%d（ΣN=%.0f 注）"
          % (len(train), sum(p["sale"] / 2 for p in train),
             len(test), sum(p["sale"] / 2 for p in test)))

    def predicted(periods_, qfun, lift=1.0):
        e1s, e2s, e9s, e9fs = [], [], [], []
        for p in periods_:
            prod1 = 1.0
            sumrel = 0.0
            xs, maxfs = [], []
            for f, o in p["legs"]:
                q = qfun(f)
                qo = q[o]
                prod1 *= qo
                sumrel += (1 - qo) / qo
                xs.append(qo)
                maxfs.append(max(q))
            n = p["sale"] / 2.0
            e1s.append(lift * n * prod1)
            e2s.append(lift * n * prod1 * sumrel)
            # 任9 面：随机票全对概率（x=realized 口径——预测观测中奖注数）；
            # 选场分布两档：均匀 e_9(x)/C 与热门装载 e_9(x·maxq)/e_9(maxq)
            n9 = p["rj_sale"] / 2.0
            e9s.append(lift * n9 * elementary_9(xs) / C14_9)
            e9fs.append(lift * n9 * elementary_9([x * m for x, m in zip(xs, maxfs)])
                        / elementary_9(maxfs))
        return np.array(e1s), np.array(e2s), np.array(e9s), np.array(e9fs)

    def evaluate(tag, periods_, qfun, lift=1.0):
        e1, e2, e9, e9f = predicted(periods_, qfun, lift)
        w1 = np.array([p["w1"] for p in periods_], dtype=float)
        w2 = np.array([p["w2"] for p in periods_], dtype=float)
        w9 = np.array([p["rj_w"] for p in periods_], dtype=float)
        r1 = w1.sum() / e1.sum()
        r2 = w2.sum() / e2.sum()
        r9 = w9.sum() / e9.sum() if e9.sum() > 0 else float("nan")
        r9f = w9.sum() / e9f.sum() if e9f.sum() > 0 else float("nan")
        phi1 = max(quasi_phi(w1, e1), 1.0)
        phi2 = max(quasi_phi(w2, e2), 1.0)
        phi9 = max(quasi_phi(w9, e9), 1.0)
        z1 = (w1.sum() - e1.sum()) / math.sqrt(phi1 * e1.sum())
        z2 = (w2.sum() - e2.sum()) / math.sqrt(phi2 * e2.sum())
        z9 = (w9.sum() - e9.sum()) / math.sqrt(phi9 * e9.sum())
        z9f = (w9.sum() - e9f.sum()) / math.sqrt(max(quasi_phi(w9, e9f), 1.0) * e9f.sum())
        lmae1, bias1, lmae9, bias9 = [], [], [], []
        for p, e1p, e9p in zip(periods_, e1, e9):
            if p["w1"] > 0 and e1p > 0:
                fund1_pred = TIER1_SHARE_14 * CURRENT_PRIZE_RATE * p["sale"] + p["rollover_in"]
                d_pred = min(fund1_pred / e1p, CAP_PER_NOTE)
                d_act = p["prize1"] / p["w1"]
                lr = math.log(max(d_pred, 1.0)) - math.log(max(d_act, 1.0))
                lmae1.append(abs(lr))
                bias1.append(lr)
            if p["rj_w"] > 0 and e9p > 0:
                fund9_pred = CURRENT_PRIZE_RATE * p["rj_sale"]
                d_pred9 = min(fund9_pred / e9p, CAP_PER_NOTE)
                d_act9 = p["rj_prize"] / p["rj_w"]
                lr9 = math.log(max(d_pred9, 1.0)) - math.log(max(d_act9, 1.0))
                lmae9.append(abs(lr9))
                bias9.append(lr9)
        print("  [%-16s] 14场 R1=%.3f(z=%+.2f,φ₁=%.0f) R2=%.3f(z=%+.2f,φ₂=%.0f) | "
              "任9 Rrj均匀=%.3f(z=%+.2f) 热门装载=%.3f(z=%+.2f,φ₉=%.0f) | "
              "d1 MAE/bias=%.3f/%+.3f(n=%d) d9 MAE/bias=%.3f/%+.3f(n=%d)"
              % (tag, r1, z1, phi1, r2, z2, phi2, r9, z9, r9f, z9f, phi9,
                 float(np.mean(lmae1)) if lmae1 else float("nan"),
                 float(np.mean(bias1)) if bias1 else float("nan"), len(lmae1),
                 float(np.mean(lmae9)) if lmae9 else float("nan"),
                 float(np.mean(bias9)) if bias9 else float("nan"), len(lmae9)))
        return r1, r2, r9

    fair = lambda f: f  # noqa: E731
    evaluate("M-fair train参照", train, fair)
    evaluate("M-fair test", test, fair)
    evaluate("M-behav投票 test", test, lambda f: shift(f, *S1_POINT))
    # 过离散 L：train 上 M-fair 的 ΣW1/ΣE1（票 30「水平抬升」参数，复式捆绑代理）
    e1_tr, _, e9_tr, _ = predicted(train, fair)
    w1_tr = np.array([p["w1"] for p in train], dtype=float)
    L_hat = float(w1_tr.sum() / e1_tr.sum())
    L9_hat = float(np.array([p["rj_w"] for p in train], float).sum() / e9_tr.sum())
    print("  train 拟合：L̂(14场)=%.3f | L̂(任9均匀)=%.3f（M-fair 水平抬升=复式捆绑+选场集中代理）"
          % (L_hat, L9_hat))
    evaluate("M-L(fair×L̂1) test", test, fair, lift=L_hat)
    # train 拟合 2D shift（quasi deviance 网格 0.01 步；范围 ±12pp 看边界解）
    w1_trf = np.array([p["w1"] for p in train], float)
    w2_trf = np.array([p["w2"] for p in train], float)
    w9_trf = np.array([p["rj_w"] for p in train], float)
    grid = np.arange(-0.12, 0.121, 0.01)
    best = (None, float("inf"))
    for d_d in np.arange(0.0, 0.121, 0.01):
        for d_f in grid:
            e1, e2, e9, _e9f = predicted(train, lambda f, dd=d_d, df=d_f: shift(f, dd, df))
            phi1 = max(quasi_phi(w1_trf, e1), 1.0)
            phi2 = max(quasi_phi(w2_trf, e2), 1.0)
            phi9 = max(quasi_phi(w9_trf, e9), 1.0)
            dev = ((w1_trf - e1) ** 2 / np.maximum(e1, 1e-9)).sum() / phi1
            dev += ((w2_trf - e2) ** 2 / np.maximum(e2, 1e-9)).sum() / phi2
            dev += ((w9_trf - e9) ** 2 / np.maximum(e9, 1e-9)).sum() / phi9
            if dev < best[1]:
                best = ((float(d_d), float(d_f)), float(dev))
    d_hat = best[0]
    at_edge = abs(abs(d_hat[1]) - 0.12) < 1e-9 or abs(d_hat[0] - 0.12) < 1e-9
    print("  train 拟合：2D shift δ̂=(%+.3f, %+.3f)（quasi deviance 三面联合网格，±12pp）%s"
          % (d_hat[0], d_hat[1], "←边界解（族想要更极端，shift 族退化信号）" if at_edge else ""))
    evaluate("M-shift2D test", test, lambda f: shift(f, *d_hat))
    evaluate("M-shift2D+L test", test, lambda f: shift(f, *d_hat), lift=L_hat)
    evaluate("S2mid test", test, lambda f: shift(f, *S2_MID))
    evaluate("S3-mix test", test, lambda f: mix_uniform(shift(f, *S2_MID)))

    # ------------------------------------------- 7) 门读数翻转账 + L 修正
    print("\n[5) 门读数敏感性汇总]（H-C1 读数是否跨设定翻转；L̂ 修正=EV_ub/L̂）")
    for name, ratios14, ratios9, evs14, evs9, ev9_unif in gate_rows:
        print("  %-28s 14腿 EV_ub>0 %4d/%d | 任9 EV_ub>0 %4d/%d | 任9 精确(均匀选场)>0 %4d/%d | "
              "14腿 EV_ub/L̂>0 %4d | 任9 EV_ub/L̂>0 %4d"
              % (name, int((evs14 > 0).sum()), len(sample), int((evs9 > 0).sum()), len(sample),
                 int((ev9_unif > 0).sum()), len(sample),
                 int((evs14 / L_hat > 0).sum()), int((evs9 / L_hat > 0).sum())))

    print("\n[完] 判词与适用边界见 11-first-gate.md（本脚本一切 EV 读数=标注人群设定下的"
          "模型读数，非策略收益推断；份额代理≠公众真实购票份额）。")


if __name__ == "__main__":
    main()
