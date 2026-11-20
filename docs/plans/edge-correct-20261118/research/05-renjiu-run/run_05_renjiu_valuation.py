#!/usr/bin/env python3
# 票 05（edge-correct-20261118）：任九/14场冻结政策直接支付估值——跑数件。
#
# 协议源=docs/plans/edge-correct-20261118/prereg/05-renjiu-policy.md（§0-§9，
# §9 冻结 2026-11-20「全按推荐」）——逐字执行，零协议自由度。
#
# 三政策：π₁ 均匀（E-25 金值对账）/π₂ 市场概率固定（JC had 停售末笔基本归一化，
# 加权随机子形）/π₃ 温和混合（逐腿权=均匀与市场权算术平均）。解析臂
# g_t=e₉(v₁..v₁₄)/2002，不烧模拟票（模拟仅 G1b 收敛门/G4c 结算对照/§6 路径面）。
# 支付五件：§3a 稀释精确式（W'=W+w、F'=P+0.64·2K、封顶取整内联）/§3b 计税=
# tax.py 逐字（同人+任九+票内最晚编号日期逐票归组，组内合计；旧口径按注计税
# 只作 T1 敏感性臂）/§3c 封顶 500 万+floor 取元+派奖注入进 G2 残差带+void v≡1
# （E-39 字面：void 场即剔除 ⇒ 全解窗 void≡0，差异账登记）/§3d 18070/18128 排除
# 实证锚、U/L 区间构造不填零/§3e 滚存递推登记账（R≡0 基线+翻转检测）。
#
# 判读词（§9 冻结）：乐观收益界=max(主变体, U 变体) CI95 上界（主税口径）≤0 ⇒
# 停止相应政策；区间跨零 ⇒ 记未识别，不外推整个任九关闭。实单恒 0。
#
# 数据面（全只读，零写任何生产表；票 04 先例 immutable=1 直读）：
# - 主库 data/goalx.db；bronze ~/goalx-data/bronze/jc/sp_history.ndjson.gz（活追加
#   文件，跑内 digest 钉快照——E-72 F3 先例）；duckdb corpus（read_only）。
#
# 只读研究脚本（E-39/E-72 先例 reports-only）。stdout 全量=05-raw-output.txt；
# 任何数字可由 05-machine-ledger.json+种子重算。

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import itertools
import json
import math
import os
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import numpy as np

HERE = Path(__file__).resolve().parent
RUN_DIR = HERE
MAIN_REPO = Path("/Users/chevy/Desktop/code/goalx")
MAIN_DB = os.environ.get("GOALX_DB", str(MAIN_REPO / "data" / "goalx.db"))
BRONZE = str(Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz")
DUCK = os.environ.get("GOALX_CORPUS", str(Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"))
E25_SCRIPT = str(MAIN_REPO / ".scratch/autoresearch-20261107/reports/06-h7-rollover-ev-replay.py")

# —— 冻结常量（prereg §1-§7）——
P_RJ9 = (1.0 / 3.0) ** 9          # 均匀单注命中概率 = 1/19683（§2 特例）
C14_9 = math.comb(14, 9)          # 2002
STAKE = 2.0                       # 元/基本注
PRIZE_RATE = 0.64                 # 当期奖金率（§3a/G2，E-39 复算器同值）
CAP_PER_NOTE = 5_000_000.0        # §3c 单注封顶
TAX_FREE, TAX_RATE = 10_000.0, 0.20   # §3b tax.py 字面
K_MAIN, K_UNIT = 10, 1            # §4：名义 20 元/期 + 单注机制对照
MAIN_SEED = 20261118              # §7 主 seed
B_BOOT, L_BOOT = 10_000, 8        # §6：B=10,000、L=8 连续期块
BOOT_LS = (8, 4, 16)              # 主 8；L∈{4,16} 敏感性只报不判
DEFECT_PERIODS = ("18070", "18128")                     # §0 剔除（票 04 考据）
DEFECT_REP = {"18070": 641.0, "18128": 756.0}           # §3d 报道注数（T3 待复核存证）

# —— E-39 匹配器（11-constructive-upper-bound.py 逐字复用）——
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
    ("奥格斯", "奥格斯堡"), ("勒沃库森", "勒沃库森"), ("法兰克", "法兰克福"),
    ("汉诺威", "汉诺威96"), ("不莱梅", "云达不莱梅"),
]:
    NICK.setdefault(_a, _b)
LG_FIX = {"欧冠": "欧冠杯", "欧罗巴": "欧罗巴杯"}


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


# —— 解析件（§2/§3/§4）——
def elementary_k(x: list[float], k: int) -> float:
    """e_k(x)=Σ_{|S|=k}∏_{i∈S}x_i，DP 精确（E-39 elementary_9 同型泛化）。"""
    e = [1.0] + [0.0] * k
    for xi in x:
        for j in range(k, 0, -1):
            e[j] += e[j - 1] * xi
    return e[k]


def tax_net(gross: float) -> float:
    """τ_net 逐字=goalx_backend/betting/tax.py::tax_on_prize 的净到账支。"""
    if gross <= TAX_FREE:
        return gross
    tax = round(gross * TAX_RATE, 2)
    return round(gross - tax, 2)


def d_prime(pool: float, w_pub: float, w: int, k: int) -> float:
    """§3a：d'=floor(min(F'/W', 5×10⁶))；F'=P+0.64·2K；W'=W+w。w=0∧W=0 ⇒ 0。"""
    denom = w_pub + w
    if denom <= 0:
        return 0.0
    return float(math.floor(min((pool + PRIZE_RATE * STAKE * k) / denom, CAP_PER_NOTE)))


def binom_pmf(n: int, j: int, p: float) -> float:
    if p <= 0.0:
        return 1.0 if j == 0 else 0.0
    if p >= 1.0:
        return 1.0 if j == n else 0.0
    return math.comb(n, j) * (p ** j) * ((1.0 - p) ** (n - j))


def e_tau_grouped(
    groups: list[tuple[float, float]], pool: float, w_pub: float, k: int,
    *, old_tax_arm: bool = False,
) -> tuple[float, float]:
    """E[τ_net(G_t)] 与 E[G_t]（§3a+§3b+§4：分组精确二项和，τ 后置）。

    groups=[(r_g, h_g)]：r_g=P(随机基本注税组=g)、h_g=P(命中|税组=g)。
    注 iid（税组,命中）：P(W=w)=Binom(K,g_t)、命中注税组 q_g=r_g·h_g/g_t、
    w_g|W=w ~ Binom(w, q_g)。主口径 τ=组内合计；old_tax_arm=按注计税（T1 臂）。
    """
    g_t = sum(r * h for r, h in groups)
    if g_t <= 0.0:
        return 0.0, 0.0
    q = [r * h / g_t for r, h in groups]
    e_tau = e_g = 0.0
    for w in range(k + 1):
        pw = binom_pmf(k, w, g_t)
        if pw <= 0.0:
            continue
        d = d_prime(pool, w_pub, w, k)
        e_g += pw * w * d
        acc = 0.0
        for qg in q:
            for j in range(w + 1):
                pj = binom_pmf(w, j, qg)
                if pj <= 0.0:
                    continue
                acc += pj * (j * tax_net(d) if old_tax_arm else tax_net(j * d))
        e_tau += pw * acc
    return e_tau, e_g


def derive_seed(arm: str) -> int:
    return int.from_bytes(hashlib.sha256(f"{MAIN_SEED}|{arm}".encode()).digest()[:8], "big") % (2**63)


def fmt_pct(x: float) -> str:
    return f"{100 * x:+.4f}%"


def main() -> None:
    t0 = dt.datetime.now()
    print("=" * 78)
    print("票 05 · 任九/14场冻结政策直接支付估值（prereg §0-§9 冻结件，2026-11-20）")
    print(f"主库: {MAIN_DB}（immutable=1 ro）| bronze: {BRONZE} | duckdb: read_only")
    print(f"主 seed={MAIN_SEED} | K 主={K_MAIN}（20 元/期）+单注对照={K_UNIT} | 实单恒 0")
    print("=" * 78)

    # ================= Stage A：digest + 装载 + 匹配 + 窗 =================
    print("\n[A1) 双 digest（跑前钉死；bronze=活追加文件，E-72 F3 先例钉跑内快照）]")
    h_b = hashlib.sha256()
    with open(BRONZE, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h_b.update(chunk)
    bronze_digest = h_b.hexdigest()[:16]
    print(f"  bronze sha256/16 = {bronze_digest}")

    con = sqlite3.connect(f"file:{MAIN_DB}?immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    h_db = hashlib.sha256()
    db_rows = con.execute(
        """select p.id, p.period_no, s.published_at, s.prize_tiers
           from pool_periods p join pool_states s on s.pool_period_id = p.id
           where p.market_code='ttt14'
           order by cast(p.period_no as integer)"""
    ).fetchall()
    for r in db_rows:
        h_db.update(f"{r['period_no']}|{r['published_at']}|".encode())
        h_db.update(hashlib.sha256((r["prize_tiers"] or "").encode()).digest())
    pm_rows = con.execute(
        "select pool_period_id, match_seq, source_match_id, league, kickoff_utc, "
        "home_team, away_team from pool_matches order by pool_period_id, match_seq"
    ).fetchall()
    for r in pm_rows:
        h_db.update(
            f"PM|{r['pool_period_id']}|{r['match_seq']}|{r['source_match_id']}|"
            f"{r['kickoff_utc']}|{r['home_team']}|{r['away_team']}|".encode()
        )
    main_digest = h_db.hexdigest()[:16]
    print(f"  主库 canonical sha256/16 = {main_digest}（ttt14 {len(db_rows)} 期 + pool_matches {len(pm_rows)} 行）")

    print("\n[A2) 装载 bronze jc sp_history（π₂ 概率源 + Y_t sid 直连 + E-39 名配源）]")
    jc: dict[str, dict] = {}
    by_day_jc: dict[str, list[dict]] = defaultdict(list)
    n_had_notes = 0
    with gzip.open(BRONZE, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            p = r["payload"]
            oh = p.get("oddsHistory") or {}
            hl = oh.get("hadList") or []
            n_had_notes += len(hl)
            j = {
                "home": (oh.get("homeTeamAllName") or "").replace(" ", ""),
                "away": (oh.get("awayTeamAllName") or "").replace(" ", ""),
                "had": hl,
                "cancel": bool(p.get("isCancel")),
                "score": p.get("sectionsNo999"),
            }
            jc[str(r["sid"])] = j
            day = (hl[-1].get("updateDate") or "")[:10] if hl else ""
            if day:
                by_day_jc[day].append(j)
    print(f"  行/场={len(jc)}（prereg 起草 72,151 场 2026-11-18 计）| had 笔={n_had_notes}（起草 302,284）")

    print("\n[A3) 装载 duckdb corpus match_features（E-39 兜底同源；read_only）]")
    dcon = duckdb.connect(DUCK, read_only=True)
    mf_rows = dcon.sql(
        """select league, home, away, kickoff, home_goals, away_goals
           from match_features where admin_excluded = 0 and home_goals is not null"""
    ).fetchall()
    dcon.close()
    by_day_mf: dict[str, list[tuple]] = defaultdict(list)
    for lg, h, a, ko, hg, ag in mf_rows:
        by_day_mf[ko.date().isoformat()].append(
            (h.replace(" ", ""), a.replace(" ", ""), ko, int(hg), int(ag), LG_FIX.get(lg, lg))
        )
    print(f"  mf 行={len(mf_rows)}（kickoff=北京钟 naive 小时级：名配锚+π₂ 停售钟）")

    print("\n[A4) 主库期次面（ttt14 prize_tiers 非空）+ JC 编号面（match_codes，tax.py 同源）]")
    periods = [r for r in db_rows if r["prize_tiers"] is not None]
    byp: dict[str, list[tuple]] = defaultdict(list)
    for r in pm_rows:
        byp[str(r["pool_period_id"])].append(
            (str(r["source_match_id"]) if r["source_match_id"] else None,
             r["league"], (r["home_team"] or "").replace(" ", ""),
             (r["away_team"] or "").replace(" ", ""), (r["kickoff_utc"] or "")[:10])
        )
    code_date: dict[str, tuple[str, str]] = {}
    for r in con.execute(
        "select source_match_id, business_date, code from match_codes where kind='jingcai'"
    ):
        code_date[str(r["source_match_id"])] = (r["business_date"] or "", r["code"] or "")
    con.close()
    print(f"  prize_tiers 非空期={len(periods)} | match_codes 编号面={len(code_date)} 场（2026-09-12+ 现值窗）")

    # —— E-39 匹配器（逐字）——
    def resolve(smi, lg, home, away, d0):
        """E-39 resolve 逐字（jc-sid → jc-name → mf），返回 (src, outcome|None) 或 None。"""
        if smi and smi in jc:
            j = jc[smi]
            if j["cancel"] or not j["score"] or ":" not in str(j["score"]):
                return ("jc-sid", None)
            hg, ag = str(j["score"]).split(":")
            return ("jc-sid", 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2))
        h2, a2 = NICK.get(home, home), NICK.get(away, away)
        cs = [j for dd in days(d0) for j in by_day_jc.get(dd, [])
              if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
        if len(cs) == 1:
            j = cs[0]
            if j["cancel"] or not j["score"] or ":" not in str(j["score"]):
                return ("jc-name", None)
            hg, ag = str(j["score"]).split(":")
            return ("jc-name", 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2))
        lg2 = LG_FIX.get(lg, lg)
        ms = [m for dd in days(d0) for m in by_day_mf.get(dd, [])
              if sim_ok(h2, m[0]) and sim_ok(a2, m[1]) and m[5] == lg2]
        if len(ms) == 1:
            m = ms[0]
            return ("mf", 0 if m[3] > m[4] else (1 if m[3] == m[4] else 2))
        return None

    print("\n[A5) 期级组装（Y_t 全解 / π₂ 停售末笔 devig / 税组日期 / 奖面取数）+ G3 门]")
    # G3 门（E-39 同法）：sid 直连子样本上名字匹配吻合率
    val_total = val_yield = val_hit = 0
    for r in periods:
        for smi, lg, h, a, d in byp.get(str(r["id"]), []):
            if not (smi and smi in jc):
                continue
            val_total += 1
            h2, a2 = NICK.get(h, h), NICK.get(a, a)
            cs = [j for dd in days(d) for j in by_day_jc.get(dd, [])
                  if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
            if len(cs) == 1:
                val_yield += 1
                val_hit += 1 if cs[0] is jc[smi] else 0
    g3_rate = val_hit / max(1, val_yield)
    print(f"  [G3] sid 直连子样本 n={val_total}：名字匹配产出 {val_yield}，吻合 {val_hit}/{val_yield}"
          f" = {g3_rate:.3f}（门=1.000）")

    ledger_rows: list[dict] = []
    state_by_no = {}
    for r in periods:
        no = r["period_no"]
        state = json.loads(r["prize_tiers"])
        state_by_no[no] = state
        sfc = state.get("sfc") or {}
        tiers = sfc.get("tiers") or []
        rj_face = state.get("rj") or {}
        rj_amounts = state.get("rj_amounts") or {}
        rj_rows = [t for t in tiers if "任选9场" in str(t.get("level") or "")]
        shape = "live" if (not rj_rows and rj_face.get("tiers")) else "v2"
        dup_ok = True
        if shape == "v2" and len(rj_rows) > 1:
            dup_ok = len({(t.get("stake_count"), t.get("prize_amount")) for t in rj_rows}) == 1
        if shape == "v2":
            first = rj_rows[0] if rj_rows else None
            w_pub = float(first.get("stake_count") or 0.0) if first else None
            p_pub = float(first.get("prize_amount") or 0.0) if first else None
            s_sale = rj_amounts.get("total_sale")
            pool_after = rj_amounts.get("pool_after")
        else:
            lt = [t for t in (rj_face.get("tiers") or []) if "任选9场" in str(t.get("level") or "")]
            first = lt[0] if lt else None
            w_pub = float(first.get("stake_count") or 0.0) if first else None
            p_pub = float(first.get("prize_amount") or 0.0) if first else None
            s_sale = rj_face.get("total_sale")
            pool_after = rj_face.get("pool_after")
        ledger_rows.append({
            "period_no": no, "pid": str(r["id"]), "shape": shape,
            "S_t": float(s_sale) if s_sale else None,
            "W_t": w_pub, "P_t": p_pub,
            "rj_pool_after": float(pool_after or 0.0),
            "dup_ok": dup_ok, "year": int("20" + no[:2]),
            "matches": byp.get(str(r["id"]), []),
        })
    by_no = {r["period_no"]: r for r in ledger_rows}
    dup_bad = [r["period_no"] for r in ledger_rows if not r["dup_ok"]]
    print(f"  期级行={len(ledger_rows)}（V2 {sum(1 for r in ledger_rows if r['shape']=='v2')}"
          f" + live {sum(1 for r in ledger_rows if r['shape']=='live')}）"
          f" | V2 双行不一致={len(dup_bad)}（误差账；取首行=prereg/E-25 字面）")

    print("\n[A6) W-mkt 构建（全解∩SP）+ 剔除账 + 覆盖分域账（窗纪律：先冻结覆盖账再跑读数）]")
    n_no_roster = n_not14 = n_unres = n_sp_miss = 0
    clock_src: Counter = Counter()
    taxdate_src: Counter = Counter()
    for r in ledger_rows:
        ms = r["matches"]
        if not ms:
            n_no_roster += 1
            r["wmkt_drop"] = "no-roster"
            continue
        if len(ms) != 14:
            n_not14 += 1
            r["wmkt_drop"] = "not-14"
            continue
        outs, probs, tax_dates, td_srcs = [], [], [], []
        y_ok = sp_ok = True
        for smi, lg, h, a, d0 in ms:
            res = resolve(smi, lg, h, a, d0)
            if res is None or res[1] is None:
                y_ok = False   # void/cancel/未解 ⇒ E-39 字面剔除（差异账：void≡0 于全解窗）
                break
            outs.append(res[1])
            probs.append(None)
            cand = jc[smi] if (smi and smi in jc) else None
            if cand is None:
                h2, a2 = NICK.get(h, h), NICK.get(a, a)
                cs = [j for dd in days(d0) for j in by_day_jc.get(dd, [])
                      if sim_ok(h2, j["home"]) and sim_ok(a2, j["away"])]
                if len(cs) == 1:
                    cand = cs[0]
            h2, a2 = NICK.get(h, h), NICK.get(a, a)
            mlist = [m for dd in days(d0) for m in by_day_mf.get(dd, [])
                     if sim_ok(h2, m[0]) and sim_ok(a2, m[1]) and m[5] == LG_FIX.get(lg, lg)]
            mko = mlist[0][2] if len(mlist) == 1 else None
            # —— 税组日期（§3b）：JC 编号日期 → kickoff 北京日期（mf 小时级名配优先；
            #    kickoff_utc 存储日+1=北京开球日兜底〔E-39 16:00Z≡北京日界注记；
            #    200 场名配验证 193/200 +1、7/200 +0——近似不确定性随账披露〕）
            if smi and smi in code_date:
                tax_dates.append(code_date[smi][0])
                td_srcs.append("jc-code")
            elif mko is not None:
                tax_dates.append(mko.date().isoformat())
                td_srcs.append("kickoff-bj-mf")
            else:
                tax_dates.append((dt.date.fromisoformat(d0) + dt.timedelta(days=1)).isoformat())
                td_srcs.append("kickoff-utc+1")
            # —— π₂ SP 面：JC had 停售末笔（§1 截断钟=该场停售〔开赛时刻〕，
            #    北京钟 published_at 排序取末）+ 基本归一化
            if not sp_ok:
                continue
            odds3 = None
            if cand is not None and cand["had"]:
                if mko is not None:
                    t_stop = f"{mko.date().isoformat()} {mko.strftime('%H:%M:%S')}"
                    clock_src["mf-hourly"] += 1
                else:
                    d_bj = (dt.date.fromisoformat(d0) + dt.timedelta(days=1)).isoformat()
                    t_stop = f"{d_bj} 23:59:59"
                    clock_src["ko-day-end"] += 1
                best = None
                for c in cand["had"]:
                    pub = f"{c.get('updateDate') or ''} {c.get('updateTime') or ''}"
                    if pub <= t_stop and (best is None or pub > best[0]):
                        best = (pub, c)
                if best is not None:
                    try:
                        odds3 = (float(best[1]["h"]), float(best[1]["d"]), float(best[1]["a"]))
                    except (KeyError, ValueError, TypeError):
                        odds3 = None
            p3 = devig(*odds3) if odds3 else None
            if p3 is None:
                sp_ok = False   # 该期从 W-mkt 剔除（§1 腿级缺面），保留 Y_t/税组（π₁ 用）
            else:
                probs[-1] = p3
        if not y_ok:
            n_unres += 1
            r["wmkt_drop"] = "unresolved"
            continue
        r["Y_t"] = outs
        r["tax_dates"] = tax_dates
        taxdate_src.update(td_srcs)   # 计数只入全解期（未全解期部分场不污染披露）
        if not sp_ok:
            n_sp_miss += 1
            r["wmkt_drop"] = "sp-missing"
            continue
        r["p_i"] = probs
        r["void_mask"] = [0] * 14   # E-39 字面：void/取消即剔除 ⇒ 全解窗 void≡0（§3c 差异账）
        r["wmkt_drop"] = None
    n_defect_in_mkt = sum(1 for r in ledger_rows
                          if r.get("wmkt_drop") is None and r["period_no"] in DEFECT_PERIODS)
    for r in ledger_rows:
        if r.get("wmkt_drop") is None and r["period_no"] in DEFECT_PERIODS:
            r["wmkt_drop"] = "defect-period"

    w_full = [r for r in ledger_rows
              if r["S_t"] and r["S_t"] > 0 and r["W_t"] is not None
              and r["P_t"] and r["P_t"] > 0
              and r["period_no"] not in DEFECT_PERIODS]
    n_w0_expect0 = sum(1 for r in ledger_rows
                       if r["S_t"] and r["S_t"] > 0 and r["W_t"] is not None
                       and r["period_no"] not in DEFECT_PERIODS
                       and not (r["P_t"] and r["P_t"] > 0))
    if n_w0_expect0:
        print(f"  [fail-loud] W-full 内 P_t 缺/零期 {n_w0_expect0}（票 04 census：真实 W=0 样本内零期）")
        sys.exit(1)
    w_mkt = [r for r in ledger_rows if r.get("wmkt_drop") is None]
    print(f"  W-full = {len(w_full)} 期（全任九可读 {len(ledger_rows)} − 缺陷 {len(DEFECT_PERIODS)}；"
          f"W=0 期={sum(1 for r in w_full if r['W_t'] == 0)}=真实零中奖样本内零期〔票 04〕）")
    print(f"  剔除账：无名单 {n_no_roster} | 名单≠14 {n_not14} | 未全解 {n_unres} | 缺 SP {n_sp_miss}"
          f" | 缺陷期在全解∩SP 内 {n_defect_in_mkt}")
    print(f"  W-mkt = {len(w_mkt)} 期（E-39 参考全解 357 期〔2026-11-12 快照〕为上界——跑时重数）")
    print(f"  π₂ 停售钟源 {dict(clock_src)} | 税组日期源 {dict(taxdate_src)}")
    yf = Counter(r["year"] for r in w_full)
    ym = Counter(r["year"] for r in w_mkt)
    print("  [覆盖·年份] " + "；".join(
        f"{y}: full {yf.get(y, 0)}/mkt {ym.get(y, 0)}" for y in sorted(set(yf) | set(ym))))
    sales = np.array([r["S_t"] for r in w_full])
    q_sale = np.percentile(sales, [33.3, 66.7])
    def band(s: float) -> str:
        return "低" if s <= q_sale[0] else ("中" if s <= q_sale[1] else "高")
    bf = Counter(band(r["S_t"]) for r in w_full)
    bm = Counter(band(r["S_t"]) for r in w_mkt)
    print(f"  [覆盖·销量带]（三分位 ¥{q_sale[0]:,.0f}/¥{q_sale[1]:,.0f}）"
          + "；".join(f"{b}: full {bf.get(b, 0)}/mkt {bm.get(b, 0)}" for b in "低中高"))
    lgf: Counter = Counter()
    lgm: Counter = Counter()
    for r in w_full:
        for m in r["matches"]:
            lgf[m[1]] += 1
    for r in w_mkt:
        for m in r["matches"]:
            lgm[m[1]] += 1
    top_lg = sorted(lgf, key=lambda x: -lgf[x])[:6]
    print("  [覆盖·联赛带 top6] " + "；".join(
        f"{lg}: full {lgf[lg]}/mkt {lgm.get(lg, 0)}" for lg in top_lg))
    # Y_t 锚档分布（E-39 同款披露）
    anch = Counter()
    for r in w_mkt:
        n_jc = 0
        for smi, lg, h, a, d0 in r["matches"]:
            if smi and smi in jc:
                n_jc += 1
        anch["jc14" if n_jc == 14 else ("mixed" if n_jc else "name/mf")] += 1
    print(f"  [Y_t 锚档] {dict(anch)}")

    # ================= 引擎件（先定义后用） =================
    def policy_weights(r: dict, i: int, pol: str) -> np.ndarray:
        """逐腿三结果权重（§1）：π₁ 1/3；π₂ p_i；π₃ (1/3+p_i)/2。"""
        if pol == "pi1":
            return np.array([1 / 3, 1 / 3, 1 / 3])
        p3 = r["p_i"][i]
        if pol == "pi2":
            return np.array(p3)
        return np.array([(1 / 3 + p) / 2 for p in p3])

    def realized_v(r: dict, pol: str) -> list[float]:
        """v_i=w_i(y_i)（§2：政策放在实现结果上的权重）；π₁ 全 1/3。"""
        if pol == "pi1":
            return [1 / 3] * 14
        return [float(policy_weights(r, i, pol)[r["Y_t"][i]]) for i in range(14)]

    def build_groups(r: dict, v: list[float]) -> list[tuple[float, float]]:
        """税组结构 [(r_g, h_g)]（§3b 逐票归组）。

        r_g=P(随机基本注税组=g)=C_g/2002（C_g=最晚日期恰为 g 的 9 子集计数）；
        h_g=P(命中|税组=g)=E_g/C_g（E_g=e₉(≤d)−e₉(<d) 受限加权和）。
        P(命中∧组g)=E_g/2002 ⇒ g_t=Σ r_g·h_g=e₉/2002（§2 恒等）。
        无名单期（编号日期缺）：期号归组兜底=单税组（差异账计数）。
        """
        if not r.get("tax_dates"):
            return [(1.0, elementary_k(v, 9) / C14_9)]
        dts = r["tax_dates"]
        groups = []
        for dcur in sorted(set(dts)):
            mask = [i for i in range(14) if dts[i] <= dcur]
            mask_prev = [i for i in range(14) if dts[i] < dcur]
            e_all = elementary_k([v[i] for i in mask], 9) if len(mask) >= 9 else 0.0
            e_prev = elementary_k([v[i] for i in mask_prev], 9) if len(mask_prev) >= 9 else 0.0
            c_g = math.comb(len(mask), 9) - math.comb(len(mask_prev), 9)
            if c_g > 0:
                groups.append((c_g / C14_9, (e_all - e_prev) / c_g))
        return groups or [(1.0, elementary_k(v, 9) / C14_9)]

    def settle_trial(rng: np.random.Generator, r: dict, pol: str, k: int) -> float:
        """G4c 独立结算器：抽 k 张真实基本注（均匀 9/14 选场+政策权逐腿抽结果），
        命中→d'（§3a 精确式）→票内最晚编号日期归组（§3b）→组内合计 τ。返回税后净。"""
        pot = r["P_t"] + PRIZE_RATE * STAKE * k
        tickets = []
        w = 0
        for _ in range(k):
            sel = rng.choice(14, size=9, replace=False)
            hit = True
            for i in sel:
                if pol == "pi1":
                    if int(rng.integers(0, 3)) != r["Y_t"][int(i)]:
                        hit = False
                        break
                else:
                    wts = policy_weights(r, int(i), pol)
                    pick = rng.choice(3, p=wts / wts.sum())
                    if pick != r["Y_t"][int(i)]:
                        hit = False
                        break
            tickets.append((tuple(int(i) for i in sel), hit))
            w += int(hit)
        if w == 0:
            return 0.0
        d = math.floor(min(pot / (r["W_t"] + w), CAP_PER_NOTE))
        nets: dict[str, float] = defaultdict(float)
        for sel, hit in tickets:
            if hit:
                nets[max(r["tax_dates"][i] for i in sel)] += d
        return sum(tax_net(g) for g in nets.values())

    def gf_e_tau(groups, pool: float, w_pub: float, k: int) -> float:
        """G4b 独立实现：注级 (税组,命中) 生成函数逐注卷积→精确分布→E[Σ_g τ(w_g·d')]。"""
        cur: dict[tuple, float] = {(0,) * len(groups): 1.0}
        for _ in range(k):
            nxt: dict[tuple, float] = defaultdict(float)
            for st, p in cur.items():
                for gi, (rg, hg) in enumerate(groups):
                    for hit in (0, 1):
                        st2 = list(st)
                        st2[gi] += hit
                        nxt[tuple(st2)] += p * rg * (hg if hit else 1 - hg)
            cur = dict(nxt)
        e = 0.0
        for st, p in cur.items():
            d = d_prime(pool, w_pub, sum(st), k)
            e += p * sum(tax_net(j * d) for j in st)
        return e

    # ================= Stage B：金值四门 =================
    print("\n" + "=" * 78)
    print("[B) 金值四门 G1-G4（fail-loud：任一不过停跑修链，零读数外泄）]")
    print("=" * 78)

    # ---- B1 G1：E-25 金值门 ----
    print("\n[B1) G1 · E-25 金值门（锚1 算法逐位 + 锚3 MC 收敛 + 锚2 存证双读数）]")

    def e25_replica(state: dict):
        """E-25 任九面计算路径逐字复刻（06-h7-rollover-ev-replay.py:111-158）。"""
        sfc = state.get("sfc") or {}
        rows_j = sfc.get("tiers") or []
        rj_tier = next((t for t in rows_j if "任选9场" in str(t.get("level") or "")), None)
        rj_state = state.get("rj") or {}
        rj_sale = (rj_state.get("total_sale")
                   or (state.get("rj_amounts") or {}).get("total_sale"))
        if rj_tier and rj_sale and rj_sale > 0:
            prize, count = rj_tier.get("prize_amount"), rj_tier.get("stake_count")
            rj_ev = P_RJ9 * (prize / count) / STAKE if count and prize else 0.0
            return rj_ev, float(rj_sale)
        if rj_state.get("tiers"):
            rj_ev2 = 0.0
            for t in rj_state.get("tiers") or []:
                prize, count = t.get("prize_amount"), t.get("stake_count")
                if prize is None:
                    continue
                if count and count > 0 and "一" in str(t.get("level") or ""):
                    rj_ev2 += P_RJ9 * (prize / count)
            if rj_sale and rj_sale > 0:
                return rj_ev2 / STAKE, float(rj_sale)
        return None, None

    def gross_arm(state: dict):
        """本票均匀毛臂（独立实现，关稀释/税/封顶三开关；同 SQL 同取首行规则）。"""
        sfc = state.get("sfc") or {}
        rows_j = sfc.get("tiers") or []
        rj_rows = [t for t in rows_j if "任选9场" in str(t.get("level") or "")]
        rj_state = state.get("rj") or {}
        rj_sale = (rj_state.get("total_sale")
                   or (state.get("rj_amounts") or {}).get("total_sale"))
        if rj_rows:
            if not (rj_sale and rj_sale > 0):
                return None, None
            first = rj_rows[0]
            prize, count = first.get("prize_amount"), first.get("stake_count")
            if count and prize:
                return P_RJ9 * (prize / count) / STAKE, float(rj_sale)
            return 0.0, float(rj_sale)
        if rj_state.get("tiers"):
            if not (rj_sale and rj_sale > 0):
                return None, None
            # E-25 live 分支逐字：「一」in level 行累计（今日 live 行 level=「任选9场」
            # 无「一」⇒ ev=0）。主口径 live 期取 rj 块「任选9场」行（非 0）——§5 锚4
            # 差异账逐项列期数，毛臂跟 E-25 字面（G1 门对象）。
            ev = sum(P_RJ9 * (t.get("prize_amount", 0) / t.get("stake_count"))
                     for t in rj_state["tiers"]
                     if t.get("stake_count") and t.get("prize_amount")
                     and "一" in str(t.get("level") or "")) / STAKE
            return ev, float(rj_sale)
        return None, None

    n_pair = n_bit = diff_live = 0
    for r in ledger_rows:
        ev_a, sale_a = e25_replica(state_by_no[r["period_no"]])
        ev_b, sale_b = gross_arm(state_by_no[r["period_no"]])
        if (ev_a is None) != (ev_b is None):
            print(f"  [G1-FAIL] 收录不一致 {r['period_no']}: E-25 {ev_a} vs 毛臂 {ev_b}")
            sys.exit(1)
        if ev_a is None:
            continue
        n_pair += 1
        if not (abs(ev_a - ev_b) <= 1e-12 * max(1.0, abs(ev_a)) and sale_a == sale_b):
            print(f"  [G1-FAIL] 逐位不一致 {r['period_no']}: {ev_a} vs {ev_b}")
            sys.exit(1)
        n_bit += 1
        if r["shape"] == "live" and (r["W_t"] or 0) > 0:
            diff_live += 1
    print(f"  [G1a] E-25 复刻 vs 本票毛臂：{n_pair} 期收录一致，逐位一致 {n_bit}/{n_pair}"
          f"（含 live 字面 ev=0 的 {diff_live} 期→§5 锚4 差异账）")
    if n_bit != n_pair:
        sys.exit(1)
    e25_path = RUN_DIR / "05-e25-rerun-today.txt"
    proc = subprocess.run([sys.executable, E25_SCRIPT, MAIN_DB],
                          capture_output=True, text=True, timeout=600)
    e25_path.write_text(proc.stdout, encoding="utf-8")
    for ln in (x for x in proc.stdout.splitlines() if "任9" in x):
        print(f"  [G1a-存证] E-25 原脚本今日运行（{e25_path.name}）：{ln.strip()}")
    if proc.returncode != 0:
        print("  [G1-FAIL] E-25 原脚本运行失败")
        sys.exit(1)
    rng_g1b = np.random.default_rng(derive_seed("g1b-mc-uniform"))
    n_mc_per = 100
    draws = n_mc_per * len(w_full)
    picks = rng_g1b.integers(0, 3, size=(n_mc_per, len(w_full), 9))
    hits = int((picks == 0).all(axis=2).sum())
    emp = hits / draws
    se = math.sqrt(P_RJ9 * (1 - P_RJ9) / draws)
    z_g1b = (emp - P_RJ9) / se
    print(f"  [G1b] MC 均匀票（{n_mc_per}/期×{len(w_full)} 期={draws} 抽注）："
          f"emp={emp:.6e} theory={P_RJ9:.6e} |z|={abs(z_g1b):.2f}（门<3）")
    if abs(z_g1b) >= 3.0:
        print("  [G1-FAIL] MC 未收敛到 1/19683")
        sys.exit(1)

    # ---- B2 G2：支付函数复算门 ----
    print("\n[B2) G2 · 支付函数复算门（|P_t−0.64·S_t|/P_t 中位≤1%；残差带=滚存/调节基金/派奖注入）]")
    errs, over = [], []
    for r in w_full:
        if r["P_t"] and r["P_t"] > 0 and r["W_t"] and r["W_t"] > 0:
            e = abs(r["P_t"] - PRIZE_RATE * r["S_t"]) / r["P_t"]
            errs.append(e)
            r["fund_check"] = e
            if e > 0.01:
                over.append((r["period_no"], round(e, 6)))
    errs = np.array(errs)
    g2_med = float(np.median(errs))
    g2_le1 = float((errs <= 0.01).mean())
    print(f"  n={len(errs)} | 中位={g2_med:.6%} | ≤1% 占比={g2_le1:.4f} | 超差期={len(over)}"
          f"（误差账前 5：{over[:5]}）")
    if g2_med > 0.01:
        print("  [G2-FAIL] 中位超 1%")
        sys.exit(1)

    # ---- B3 G4：独立结算门 ----
    print("\n[B3) G4 · 独立结算门（E-71 精神三支：单注枚举/生成函数/MC 逐票结算）]")
    worst_e9 = 0.0
    for r in w_mkt:
        v = realized_v(r, "pi2")
        brute = sum(math.prod(v[i] for i in S)
                    for S in itertools.combinations(range(14), 9))
        worst_e9 = max(worst_e9, abs(elementary_k(v, 9) - brute) / max(brute, 1e-300))
    print(f"  [G4a] e₉ DP vs 2002 子集暴力枚举（π₂ 实现权，W-mkt 全期）：最大相对差 {worst_e9:.2e}")
    if worst_e9 > 1e-12:
        print("  [G4-FAIL] e₉ 两径不一致")
        sys.exit(1)
    worst_g4 = 0.0
    g4_debug = None
    for r in w_mkt[:80]:
        v = realized_v(r, "pi2")
        groups = build_groups(r, v)
        e1, _ = e_tau_grouped(groups, r["P_t"], r["W_t"], K_MAIN)
        e2 = gf_e_tau(groups, r["P_t"], r["W_t"], K_MAIN)
        rel = abs(e1 - e2) / max(abs(e1), 1e-9)
        if rel > worst_g4:
            worst_g4 = rel
            g4_debug = (r["period_no"], e1, e2, rel, groups, r["P_t"], r["W_t"])
    print(f"  [G4b] 分组二项和 DP vs 注级生成函数独立展开（{min(80, len(w_mkt))} 期）："
          f"最大相对差 {worst_g4:.2e}")
    if worst_g4 > 1e-9:
        print(f"  [G4-FAIL] 分组解析两径不一致。最差期明细：no={g4_debug[0]} "
              f"e_dp={g4_debug[1]:.6e} e_gf={g4_debug[2]:.6e} rel={g4_debug[3]:.3e} "
              f"P={g4_debug[5]} W={g4_debug[6]} groups={g4_debug[4]}")
        sys.exit(1)
    rng_g4c = np.random.default_rng(derive_seed("g4c-settle-mc"))
    # c1：命中子集组分布 MC——π₂/π₃ 的 g_t~1e-8 级（期望命中/2,000 试验 <1e-3 次），
    #     逐票 MC 不可行（稀疏事件如实记录）；改为从命中子集分布（∝∏v）直接抽子集，
    #     检验「命中注的税组分布 q_g」环节（解析最易错处）。
    subs = list(itertools.combinations(range(14), 9))
    worst_q = 0.0
    for r in w_mkt[:60]:
        v = realized_v(r, "pi2")
        w_sub = np.array([math.prod(v[i] for i in S) for S in subs])
        p_sub = w_sub / w_sub.sum()
        draw_idx = rng_g4c.choice(len(subs), size=100_000, p=p_sub)
        dts = r["tax_dates"]
        sub_gmax = np.array([max(dts[i] for i in S) for S in subs])
        emp = Counter(sub_gmax[draw_idx].tolist())
        groups = build_groups(r, v)
        g_t = sum(rg * hg for rg, hg in groups)
        # 与 build_groups 同过滤：只对照 c_g>0 的日期组（此前日期的 9 子集计数=0）
        gi = 0
        for dcur in sorted(set(dts)):
            mask = [i for i in range(14) if dts[i] <= dcur]
            mask_prev = [i for i in range(14) if dts[i] < dcur]
            c_g = math.comb(len(mask), 9) - math.comb(len(mask_prev), 9)
            if c_g <= 0:
                continue
            rg, hg = groups[gi]
            gi += 1
            q_ana = rg * hg / g_t
            q_emp = emp.get(dcur, 0) / 100_000
            se_q = math.sqrt(max(q_ana * (1 - q_ana), 1e-9) / 100_000)
            worst_q = max(worst_q, abs(q_emp - q_ana) / max(se_q, 1e-6))
    print(f"  [G4c1] 命中子集税组分布 MC（60 期×100,000 抽子集，p∝∏v）vs 解析 q_g："
          f"max |Δq|/SE={worst_q:.2f}（门<4；π₂/π₃ 逐票 MC 因 g_t~1e-8 稀疏不可行，如实记录）")
    if worst_q >= 4.0:
        print("  [G4-FAIL] 命中子集组分布偏离解析")
        sys.exit(1)
    # c2：π₁（g_t=1/19683）逐票结算 MC——唯一 MC 可行的政策（期望命中 ~10/期）
    worst_z = 0.0
    for r in w_mkt[:12]:
        vals = np.array([settle_trial(rng_g4c, r, "pi1", K_MAIN) for _ in range(20_000)])
        e_ana, _ = e_tau_grouped(build_groups(r, [1 / 3] * 14), r["P_t"], r["W_t"], K_MAIN)
        z = (vals.mean() - e_ana) / math.sqrt(max(vals.var(), 1e-12) / len(vals))
        worst_z = max(worst_z, abs(z))
    print(f"  [G4c2] π₁ MC 逐票独立结算器（12 期×20,000 试验）vs 解析 E[τ_net]："
          f"max|z|={worst_z:.2f}（门<4）")
    if worst_z >= 4.0:
        print("  [G4-FAIL] MC 结算器偏离解析")
        sys.exit(1)

    # ================= Stage C：主读数 =================
    print("\n" + "=" * 78)
    print("[C) 主读数：三政策解析臂（§4 主估值式；E[τ] 分组二项和逐项、τ 后置）]")
    print("=" * 78)

    def run_policy(rows: list[dict], pol: str, k: int, *, old_tax: bool = False):
        out = []
        n_single = 0
        for r in rows:
            v = realized_v(r, pol)
            groups = build_groups(r, v)
            if len(groups) == 1:
                n_single += 1
            e_tau, e_g = e_tau_grouped(groups, r["P_t"], r["W_t"], k, old_tax_arm=old_tax)
            out.append({
                "period_no": r["period_no"], "year": r["year"], "S_t": r["S_t"],
                "g_t": sum(rg * hg for rg, hg in groups),
                "E_tau": e_tau, "E_G": e_g,
            })
        v_bar = sum(o["E_tau"] for o in out) / (STAKE * k * len(out)) - 1.0
        return out, v_bar, n_single

    res: dict[str, dict] = {}
    print(f"\n[C1) π₁ 均匀 · W-full（{len(w_full)} 期；单税组兜底=无名单+未全解期）]")
    for k, tag in ((K_MAIN, "K10"), (K_UNIT, "K1")):
        rows_out, v, n1 = run_policy(w_full, "pi1", k)
        _, v_old, _ = run_policy(w_full, "pi1", k, old_tax=True)
        res[f"pi1|wfull|{tag}"] = {"V": v, "V_old": v_old, "rows": rows_out, "n_single_group": n1}
        print(f"  K={k:2d}：V̄(主税)={fmt_pct(v)} | 旧口径按注税臂（T1 待核）={fmt_pct(v_old)}"
              f" | Σ E[τ_net]={sum(o['E_tau'] for o in rows_out):,.0f} 元 | Σ E[G]={sum(o['E_G'] for o in rows_out):,.0f} 元")

    print(f"\n[C2) 三政策同窗对照 · W-mkt（{len(w_mkt)} 期）")
    for pol in ("pi1", "pi2", "pi3"):
        for k, tag in ((K_MAIN, "K10"), (K_UNIT, "K1")):
            rows_out, v, n1 = run_policy(w_mkt, pol, k)
            _, v_old, _ = run_policy(w_mkt, pol, k, old_tax=True)
            res[f"{pol}|wmkt|{tag}"] = {"V": v, "V_old": v_old, "rows": rows_out,
                                        "n_single_group": n1}
            g_mean = float(np.mean([o["g_t"] for o in rows_out]))
            print(f"  {pol} K={k:2d}：V̄(主税)={fmt_pct(v)} | 旧税臂={fmt_pct(v_old)}"
                  f" | 窗均 g_t={g_mean:.6e}（π₁ 理论 {P_RJ9:.6e}）")

    d_v = res["pi1|wmkt|K10"]["V"] - res["pi1|wfull|K10"]["V"]
    print(f"\n[C3) 均匀双窗差（W-full vs W-mkt 覆盖选择性账，随报）：Δ={fmt_pct(d_v)}")

    print("\n[C4) 销量加权伴随臂（§4：只报不判）")
    for key in ("pi1|wfull|K10", "pi1|wmkt|K10", "pi2|wmkt|K10", "pi3|wmkt|K10"):
        rows_out = res[key]["rows"]
        wsum = sum(o["S_t"] for o in rows_out)
        res[key]["V_weighted"] = (sum(o["E_tau"] * o["S_t"] for o in rows_out) / wsum
                                  / (STAKE * K_MAIN) - 1.0)
        print(f"  {key}: 加权 V̄={fmt_pct(res[key]['V_weighted'])}"
              f"（未加权 {fmt_pct(res[key]['V'])}）")

    print("\n[C5) 滚存递推登记账（§3e：R≡0 基线 + 翻转事件检测）]")
    r_nonzero = [r["period_no"] for r in ledger_rows if r.get("rj_pool_after", 0) > 0]
    flips = []
    for r in w_full:
        if not (r["P_t"] and r["W_t"] is not None and r["W_t"] >= 0):
            continue
        r0 = r["P_t"] - min(r["P_t"], CAP_PER_NOTE * r["W_t"])
        for w_edge in (0, K_MAIN):
            w1 = r["W_t"] + w_edge
            f1 = r["P_t"] + PRIZE_RATE * STAKE * K_MAIN
            r1 = f1 - min(f1, CAP_PER_NOTE * w1)
            if abs(r0 - r1) > 0.5:
                flips.append((r["period_no"], w_edge, round(r0, 2), round(r1, 2)))
    print(f"  rj pool_after>0 期={len(r_nonzero)}（R≡0 基线{'成立' if not r_nonzero else '违例：' + str(r_nonzero[:5])}）"
          f"；翻转事件（W_t=0→W'>0 或 fund/W 跨 5M 边界）={len(flips)}（预期 0）{flips[:5]}")

    # ================= Stage D：敏感性带 =================
    print("\n" + "=" * 78)
    print("[D) 敏感性带（§3d U/L 区间 + §3b 税时代臂（已内联 V_old）+ §6 L 敏感性）]")
    print("=" * 78)
    base_rows = res["pi1|wfull|K10"]["rows"]
    base_tau_sum = sum(o["E_tau"] for o in base_rows)
    for tag, w_mode in (("U", "zero"), ("L", "reported")):
        extra = []
        for pn in DEFECT_PERIODS:
            r = by_no[pn]
            w_a = 0.0 if w_mode == "zero" else DEFECT_REP[pn]
            pool_hat = PRIZE_RATE * r["S_t"]     # F̂=0.64·S_t（§3d：公告派彩 0 无从取观测值）
            e_tau, _ = e_tau_grouped([(1.0, P_RJ9)], pool_hat, w_a, K_MAIN)
            extra.append({"period_no": pn, "year": r["year"], "S_t": r["S_t"],
                          "g_t": P_RJ9, "E_tau": e_tau, "E_G": e_tau, "assumed_W": w_a})
        rows_uv = sorted(base_rows + extra, key=lambda o: int(o["period_no"]))
        # 连续期块按期号序构造（缺陷期嵌入 2018 年位——不得 append 尾部，
        # 否则 L=8 块切分的尾期截断会整块丢弃 U/L 增量行）
        v_uv = sum(o["E_tau"] for o in rows_uv) / (STAKE * K_MAIN * len(rows_uv)) - 1.0
        res[f"pi1|wfull+defect|K10|{tag}"] = {"V": v_uv, "rows": rows_uv}
        wdesc = "W=0 我方独中" if w_mode == "zero" else "W=报道注数（T3 待复核）"
        print(f"  {tag} 变体（{wdesc}）：V^{tag}={fmt_pct(v_uv)}"
              f"（两期 E[τ] 增量 {sum(o['E_tau'] for o in extra) - 0:,.0f} 元计入；T={len(rows_uv)}）")
    print("  税时代臂（T1 待核）= C1/C2 的 V_old 列（旧口径按注计税），只报不判。")

    # ================= Stage E：不确定性 + MC 路径面 =================
    print("\n" + "=" * 78)
    print(f"[E) 不确定性（§6：连续期块 bootstrap L={L_BOOT} B={B_BOOT} seed={MAIN_SEED} 派生；"
          "消除选票噪声不制造独立样本）]")
    print("=" * 78)

    def block_boot(rows_out, l_blk, b, arm):
        etas = np.array([o["E_tau"] for o in rows_out])
        n_blk = len(etas) // l_blk
        blocks = etas[: n_blk * l_blk].reshape(n_blk, l_blk)
        rng = np.random.default_rng(derive_seed(arm))
        idx = rng.integers(0, n_blk, size=(b, n_blk))
        return blocks[idx].mean(axis=(1, 2))

    def unit_boot(rows_out, b, arm):
        etas = np.array([o["E_tau"] for o in rows_out])
        rng = np.random.default_rng(derive_seed(arm))
        return etas[rng.integers(0, len(etas), size=(b, len(etas)))].mean(axis=1)

    cis: dict[str, dict] = {}
    boot_keys = ("pi1|wfull|K10", "pi1|wmkt|K10", "pi2|wmkt|K10", "pi3|wmkt|K10",
                 "pi1|wfull+defect|K10|U", "pi1|wfull+defect|K10|L")
    print("  （块=期号序非重叠 L=8；T mod L 尾期不入块——主臂 1626 期尾丢 2、"
          "U/L 窗 1628 期尾丢 4，标准截断惯例随账披露）")
    for key in boot_keys:
        m = block_boot(res[key]["rows"], L_BOOT, B_BOOT, f"boot|{key}")
        lo, hi = np.percentile(m, [2.5, 97.5]) / (STAKE * K_MAIN) - 1.0
        mu = float(m.mean() / (STAKE * K_MAIN) - 1.0)
        cis[key] = {"lo": float(lo), "hi": float(hi), "mu": mu}
        print(f"  [{key}] 连续期块 CI95=[{fmt_pct(lo)}, {fmt_pct(hi)}]"
              f"（bootstrap 中心 {fmt_pct(mu)}；点估计 {fmt_pct(res[key]['V'])}）")
    for key in ("pi1|wfull|K10", "pi2|wmkt|K10", "pi3|wmkt|K10"):
        m = unit_boot(res[key]["rows"], B_BOOT, f"boot-unit|{key}")
        lo, hi = np.percentile(m, [2.5, 97.5]) / (STAKE * K_MAIN) - 1.0
        cis[key]["unit_lo"], cis[key]["unit_hi"] = float(lo), float(hi)
        print(f"  [{key}] 按期单元伴随 CI95=[{fmt_pct(lo)}, {fmt_pct(hi)}]")
    for l_s in BOOT_LS:
        if l_s == L_BOOT:
            continue
        key = "pi1|wfull|K10"
        m = block_boot(res[key]["rows"], l_s, B_BOOT, f"boot-L{l_s}|{key}")
        lo, hi = np.percentile(m, [2.5, 97.5]) / (STAKE * K_MAIN) - 1.0
        print(f"  [{key}] L={l_s} 敏感性（只报不判）CI95=[{fmt_pct(lo)}, {fmt_pct(hi)}]")

    print("\n  [最大派奖期贡献 / P(窗内≥1 命中) / 命中次数分布（MC，§2 用途②）]")
    paths: dict[str, dict] = {}
    for key in ("pi1|wfull|K10", "pi2|wmkt|K10", "pi3|wmkt|K10"):
        rows_out = res[key]["rows"]
        etas = np.array([o["E_tau"] for o in rows_out])
        tot = etas.sum()
        imax = int(np.argmax(np.abs(etas)))
        p_none = float(np.prod([(1.0 - o["g_t"]) ** K_MAIN for o in rows_out]))
        rng_mc = np.random.default_rng(derive_seed(f"paths|{key}"))
        gs = np.array([o["g_t"] for o in rows_out])
        n_mc = 10_000
        total_hits = rng_mc.binomial(K_MAIN, gs, size=(n_mc, len(gs))).sum(axis=1)
        dist = Counter(total_hits.tolist())
        entry = {
            "max_period": rows_out[imax]["period_no"],
            "max_share": float(abs(etas[imax]) / abs(tot)) if tot else 0.0,
            "max_E_tau": float(etas[imax]),
            "p_at_least_one": 1.0 - p_none,
            "hit_dist": {str(k2): v / n_mc for k2, v in sorted(dist.items()) if k2 <= 5},
        }
        paths[key] = entry
        print(f"  [{key}] |E[τ]| 最大期 {entry['max_period']}"
              f"（份额 {entry['max_share']:.2%}，E[τ]={etas[imax]:+,.0f} 元）"
              f"；P(窗内≥1 命中)={entry['p_at_least_one']:.4f}")
        print(f"    命中次数分布（MC {n_mc} 路）：P(0)={dist.get(0, 0) / n_mc:.4f}"
              f" P(1)={dist.get(1, 0) / n_mc:.4f} P(2)={dist.get(2, 0) / n_mc:.4f}"
              f" P(≥3)={sum(v for k2, v in dist.items() if k2 >= 3) / n_mc:.4f}"
              f" max={int(total_hits.max())}")

    # ================= Stage F：判读词（§6 冻结逐字） =================
    print("\n" + "=" * 78)
    print("[F) 判读词渲染（§6/§9 冻结逐字；主税口径；一切读数=历史纸面政策支付）]")
    print("=" * 78)
    verdicts: dict[str, str] = {}
    for key in ("pi1|wfull|K10", "pi1|wmkt|K10", "pi2|wmkt|K10", "pi3|wmkt|K10"):
        u_key = "pi1|wfull+defect|K10|U"
        u_hi = cis[u_key]["hi"] if key.startswith("pi1|wfull") else cis[key]["hi"]
        opt = max(cis[key]["hi"], u_hi)
        lo, hi = cis[key]["lo"], cis[key]["hi"]
        print(f"  [{key}] 主 CI95=[{fmt_pct(lo)}, {fmt_pct(hi)}]"
              f"｜乐观收益界=max(主,U)CI95 上界={fmt_pct(opt)}")
        if opt <= 0:
            verdicts[key] = "停止相应政策（乐观收益界≤0）"
            print(f"    ⇒ 乐观收益界 ≤0：**停止相应政策**（{key}）")
        elif lo <= 0.0 <= hi:
            verdicts[key] = "未识别（区间跨零，不外推整个任九关闭）"
            print("    ⇒ 区间跨零：**记未识别，不外推整个任九关闭**（政策级读数不外推为游戏级结论）")
        else:
            verdicts[key] = "CI95 下界>0：处置待人裁（≠自动开实单；实单恒 0）"
            print("    ⇒ CI95 下界>0：处置待人裁（谈容量语义，≠自动开实单；实单恒 0）——本票不预设正向判读词")
    print("\n  一切读数=历史纸面政策支付（实单恒 0；E-22 修正口径：禁任何「池面转正」表述）。")

    # ================= Stage G：机器账 =================
    print("\n" + "=" * 78)
    print("[G) 机器账三件套（§7：md + raw-output.txt + machine-ledger.json）]")
    print("=" * 78)
    pl_by_no: dict[str, dict] = {}
    period_lines = []
    for r in ledger_rows:
        line = {
            "period_no": r["period_no"], "shape": r["shape"], "S_t": r["S_t"],
            "W_t": r["W_t"], "P_t": r["P_t"], "fund_check": r.get("fund_check"),
            "dup_ok": r["dup_ok"], "void_mask": r.get("void_mask"),
            "rj_pool_after": r.get("rj_pool_after"), "wmkt_drop": r.get("wmkt_drop"),
            "v14": None, "g_t": {}, "E_tau": {}, "block_id": None,
        }
        if r.get("wmkt_drop") is None:
            line["v14"] = [round(x, 6) for x in realized_v(r, "pi2")]
            line["Y_t"] = r["Y_t"]
            line["tax_dates"] = r["tax_dates"]
        pl_by_no[r["period_no"]] = line
        period_lines.append(line)
    for key in ("pi1|wfull|K10", "pi1|wmkt|K10", "pi2|wmkt|K10", "pi3|wmkt|K10",
                "pi1|wfull|K1", "pi2|wmkt|K1", "pi3|wmkt|K1"):
        if key not in res:
            continue
        short = key.split("|")[0] + ("|full" if "wfull" in key else "|mkt")
        for o in res[key]["rows"]:
            tgt = pl_by_no.get(o["period_no"])
            if tgt is None:
                continue
            tgt["g_t"][short] = o["g_t"]
            tgt["E_tau"][key] = {"E_tau": o["E_tau"], "E_G": o["E_G"]}
    for bi, o in enumerate(res["pi1|wfull|K10"]["rows"]):
        pl_by_no[o["period_no"]]["block_id"] = bi // L_BOOT

    machine = {
        "run": {
            "ticket": "edge-correct-20261118/issues/05（跑数票）",
            "prereg": "docs/plans/edge-correct-20261118/prereg/05-renjiu-policy.md §9（2026-11-20 冻结，全按推荐）",
            "run_at": t0.isoformat(timespec="seconds"),
            "main_seed": MAIN_SEED,
            "seeds": {
                "g1b-mc-uniform": derive_seed("g1b-mc-uniform"),
                "g4c-settle-mc": derive_seed("g4c-settle-mc"),
                "boot": {k: derive_seed(f"boot|{k}") for k in boot_keys},
                "paths": {k: derive_seed(f"paths|{k}") for k in paths},
            },
            "digests": {
                "bronze_jc_sha256_16": bronze_digest,
                "main_db_canonical_sha256_16": main_digest,
                "duckdb_mf_rows": len(mf_rows),
                "note": "主库 immutable=1 直读（票 04 先例）；bronze 活追加文件钉跑内快照（E-72 F3）",
            },
            "windows": {
                "w_full": len(w_full), "w_mkt": len(w_mkt),
                "defect_excluded": list(DEFECT_PERIODS),
                "drops": {"no_roster": n_no_roster, "not_14": n_not14,
                          "unresolved_void_or_cancel": n_unres, "sp_missing": n_sp_miss,
                          "defect_period_in_fullsolve_sp": n_defect_in_mkt},
            },
            "gates": {
                "G1": {"pairs": n_pair, "bitwise_ok": n_bit,
                       "live_e25_literal_zero": diff_live, "mc_z": z_g1b},
                "G2": {"median_rel_err": g2_med, "le1pct_share": g2_le1,
                       "over_periods": over[:20], "n": int(len(errs))},
                "G3": {"n_sid": val_total, "name_yield": val_yield, "hit_rate": g3_rate},
                "G4": {"e9_dp_vs_brute_relmax": worst_e9,
                       "gf_vs_dp_relmax": worst_g4,
                       "hit_subset_group_mc_max_z": worst_q,
                       "pi1_settle_mc_max_abs_z": worst_z},
            },
            "coverage": {
                "by_year_full": dict(sorted(yf.items())),
                "by_year_mkt": dict(sorted(ym.items())),
                "sale_terciles": [float(x) for x in q_sale],
                "band_full": dict(bf), "band_mkt": dict(bm),
                "top_leagues": {lg: [lgf[lg], lgm.get(lg, 0)] for lg in top_lg},
                "y_anchor": dict(anch),
            },
            "sp_clock_sources": dict(clock_src),
            "tax_date_sources": dict(taxdate_src),
            "single_group_fallback_periods": {
                k2: res[k2]["n_single_group"] for k2 in res if "n_single_group" in res[k2]
            },
            "readings": {k2: {kk: vv for kk, vv in v2.items() if kk != "rows"}
                         for k2, v2 in res.items()},
            "cis": cis,
            "paths": paths,
            "rollover": {"rj_pool_after_nonzero": r_nonzero, "flip_events": flips},
            "e25_diff_account": {
                "live_periods_e25_literal_ev0_with_W_gt0": diff_live,
                "note": "E-25 live 分支「一」in level 漏今日 level=任选9场 行 ⇒ 字面 ev=0；本票主口径 live 期取 rj 块「任选9场」行（非 0）——§5 锚4 差异账逐项列期数",
                "e25_totals": {"archive_2026_11_08": 1624, "today_prize_tiers": len(periods)},
            },
            "tax_group_diff": {
                "no_roster_single_group_periods": n_no_roster,
                "note": "无名单期编号日期缺 ⇒ 期号归组兜底（单税组）；主口径=票内最晚编号日期逐票归组（tax.py 字面）",
            },
            "verdicts": verdicts,
        },
        "periods": period_lines,
    }
    ledger_path = RUN_DIR / "05-machine-ledger.json"
    ledger_path.write_text(
        json.dumps(machine, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    print(f"  机器账 {ledger_path.name}（run 级+期级 {len(period_lines)} 行）")
    print(f"\n[完] 用时 {(dt.datetime.now() - t0).total_seconds():.0f}s；判读与边界见 reports/05-renjiu-policy-valuation.md")


if __name__ == "__main__":
    main()
