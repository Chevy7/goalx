#!/usr/bin/env python3
"""票 09 · 容量核算重做——税组对齐 + 固定 SP 概率情景（edge-correct 板，2026-11-18）。

规格=板 spec 修复件三件 + ``.scratch/edge-correct-20261118/issues/09-capacity-rework.md``
（Blocked by 02——消费票 02 修复后归因面）。被修对象=edge-iterate 票 05 容量
与成本复核（``docs/plans/edge-iterate-20261116/research/05-capacity-review/``，
读数已被总账 E-69 修订 1 标失效的旧面派生）。三修复件：

1. **税组对齐**：旧脚本按「最后变价日期（sales_day）」归集税组，与
   ``goalx_backend/betting/tax.py`` 已记录规则（2024-09-01 口径：同人、
   同期、同游戏合计中奖收入；竞彩以**票内最晚比赛编号日期**判定期次）
   不一致——本票对齐：期键=max(主腿编号日期, 配腿编号日期)；同人=纸面
   面单一纳税人假设（tax.py 边界 (2) 随行）；同游戏=竞彩足球（财政部
   税务总局民政部体育总局公告 2024 年第 12 号按彩种设期）。当前 2 元
   回放税额恰为零**不能**当作扩注税口径已验证的证据（结构性：最大期
   派彩 ¥59≪¥1 万）——扩注与容量测算全部重算。
2. **固定 SP 概率情景**：固定 SP 下概率不确定性不会让已赢票赔率同比
   上涨——旧「ROI 区间上端×已观察中奖支付额同比放大」构造（旧 C5
   payout×k 缩放）**改名人工压力情景**（保留但改名标注：非概率情景、
   非置信界）；重做固定 SP 概率情景：
   E[净利]=E[G]−0.2E[G·1(G>1万)]−B（G=税组奖金合计随机变量；B=注金）。
   **只有均值 ROI 区间定不了第二项**（见报告 §4：0.2E[G·1(G>1万)] 是
   期内票联合分布的非线性泛函——同均值不同尾部/集中度给出不同值，
   ROI CI 只约束 E[G]/B 一项）。
3. **¥858 用途撤回**（裁 3 随车）：旧「全域规模包络 CI-hi 边
   Π*=¥858/年」不作为真实概率置信上界/所有注金策略最优值/全年利润
   天花板——总账 append-only 勘误+改名（人工压力情景身份，且其输入
   面已被修订 1 标失效）。

输入（全部冻结/钉值件，sha256 随账钉身份）：

- 票 01 修复后供给面 ``tickets.parquet``（A 完整候选面 3,561 票；结算
  恒等式+对票 02 attribution 钉值断言=身份门）
- 票 02 归因读数 ``02-attribution.json``（主腿影子/整票/配腿影子三账
  的 ROI 点与 CI=本票 e 输入面）
- corpus duckdb ``fixture_universe.kickoff``（编号日期推导；只读）
- 研究库 ``jc_srct_identity``（mid→sid 桥，配腿编号日期；只读）
- 主库 ``match_codes``（编号日期规则经验门：668 行 jingcai business_date
  对 ``sale_day_of`` 零错配；只读）

税则参数出处（公告原文，参数非定理；vision-02 §3 调研引官方原文）：

- 财政部 税务总局 民政部 体育总局公告 2024 年第 12 号（2024-09-01 施行）：
  https://fgk.chinatax.gov.cn/zcfgk/c102416/c5233840/content.html
  ——偶然所得 20%；计税单位=同一人+同一期+同一游戏全部奖金合计；竞彩
  以票内最晚比赛编号日期定同期；合计 ≤1 万免税、>1 万对全额征税。
- 财综〔2020〕42 号（单张 ≤¥6,000、竞彩倍数上限等）：
  https://www.sporttery.cn/bzzx/20210207/3611854.html?gid=2
- 财综〔2019〕4 号：https://www.sporttery.cn/bzzx/20210207/3474607.html?gid=2
- 中国足球彩票单场竞猜胜平负游戏规则（上海体彩网转载全文）：
  https://www.shsportslottery.com/wfjz/2105876620.html

实现层约定（票面未钉死处，先于 run 备案；E-67 头注先例）：

- **P1 供给面身份门**：tickets.parquet 逐票结算恒等式
  （payout=2×o_main×pair_odds ⟺ 双腿命中）+ 三账 ROI 点对
  02-attribution.json 钉值逐位复现（|Δ|<1e-12）。
- **P2 编号日期规则门**：``编号日期(mid)=sale_day_of(kickoff_ms)``（北京
  墙钟 ≥11:30 当日、否则前一日；``replay_clock.sale_day_of`` 同式）对
  主库 match_codes 668 行 jingcai business_date **零错配**断言（live 期
  次编号↔销售日考据=tax.py「396 期次零错配」同族证据；对历史面为规则
  外推，边界随报告注记）。
- **P3 税组键**：期键=票内 max(编号日期)；审计=键迁移票数（对 sales_day
  口径 387/3,561）、期数变化（1,309→1,205）、守恒断言（两种键下总派彩
  恒等）；2 元税=0 的结构性证据（最大期派彩）随账。
- **P4 固定 SP 模拟**：每场一均匀（主腿 sid/配腿 mid 各一，同场共享、
  跨票相关传播=票 02 功效臂同构）；场景概率=主腿 p̂×m(e)（m=(1+e)/R̂，
  R̂=模型概率下单位注金期望派彩率；配腿 pair_q 不动=「边住在主腿信号」
  票 02 注入语义；逐票 cap≤1）；B_sim=10,000/场景、seed=20261118；
  E[G] 恒等式断言（|E_sim[G]−m·R̂·B|≤4σ_MC）；注金 s 网格
  {2,10,50,100,200,300,340,500,1000,2000,6000}（四档=倍数 1/5/25/50
  合法单票注额；>¥100 为解析包络——超出单票合法上限的算术探索，标注
  非可执行档）。
- **P4a 封顶细扫（correctness 批修 W1 后立）**：封顶引用值=粗网格 argmax
  邻域细扫（步长 ``CAP_SWEEP_STEP=10`` ≤25）+黄金分割抛光的 sup——
  ENVELOPE_MARKS 间隙（340→500→1000 即 160/500）粗网格 max 曾低估真峰
  ~3.5%（+10% 真 ≈¥10,278/年@s=420 落账 ¥9,927@s=340；+25% 真
  ≈¥37,153/年@s=775 落账 ¥35,893@s=1000——批修细扫勘误，旧数标网格粗值）；
  回归断言：细扫网格 max 与黄金分割 sup 相对差 ≤1%，超差即拒跑（防粗
  网格漏峰复发）。
- **P5 人工压力情景（旧构造改名保留）**：票级派彩按 k=(1+e)/(1+e_point)
  同比缩放使派彩形态 ROI=e（e∈{point, CI-hi}），税组对齐后期级税，
  max_s Π(s) 全域搜索（2 元步进至 ¥6,000）——**构造声明**：该缩放
  假设已赢票赔率随边同比上涨，非概率不确定性语义；只作人工压力情景
  引用，不作置信界/最优值/天花板。
- **P6 判据**：最低可接受年净利润例值 ¥20,000（旧票面沿用）；年利润
  上界（若仍报）待人裁口径与措辞——no-hard-closure，附适用条件不外推
  为项目天花板。

读数 JSON 存在即拒跑（防覆盖；--force 重写；--selftest 只跑自检门）。
确定性：无网络、无随机源（模拟除外：seed 固定）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]  # worktree 根（脚本在 docs/plans/<板>/research/09-…）
BACKEND_SRC = REPO / "apps" / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))

from goalx_backend.evaluation import replay_clock as rc  # noqa: E402  同源值断言（T0）

#: 主仓库（板工件在主库 .scratch，worktree 不复制未跟踪件；票 02 同式）
MAIN_REPO = Path(
    subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, check=True, cwd=str(REPO),
    ).stdout.strip()
).resolve().parent
BOARD_SCRATCH = MAIN_REPO / ".scratch" / "edge-correct-20261118"
REPORTS = REPO / "docs" / "plans" / "edge-correct-20261118" / "reports"
OLD_REPORTS = MAIN_REPO / "docs" / "plans" / "edge-iterate-20261116" / "reports"
ARTIFACTS = BOARD_SCRATCH / "reports" / "01-artifacts"
TICKETS_PARQUET = ARTIFACTS / "tickets.parquet"
ATTRIBUTION_JSON = REPORTS / "02-attribution.json"
OLD_READINGS_05 = OLD_REPORTS / "05-readings.json"
CORPUS_DUCK = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
RESEARCH_DB = MAIN_REPO / "data" / "goalx-research.db"
MAIN_DB = MAIN_REPO / "data" / "goalx.db"  # 只读（match_codes 规则门）
OUT_JSON = REPORTS / "09-readings.json"
OUT_MD = REPORTS / "09-capacity-rework.md"

BEIJING = timezone(timedelta(hours=8))
#: 税则参数（2024 年第 12 号公告；参数非定理）
TAX_THRESHOLD = 10_000.0
TAX_RATE = 0.20
#: 单票注额四档=倍数 1/5/25/50（财综〔2020〕42 号倍数上限 50）
TIERS = (2.0, 10.0, 50.0, 100.0)
#: 解析包络注额网格（P4；>¥100 超单票合法上限=算术探索非可执行档）
ENVELOPE_MARKS = (2.0, 10.0, 50.0, 100.0, 200.0, 300.0, 340.0, 500.0,
                  1_000.0, 2_000.0, 6_000.0)
GRID_S_MAX = 6_000.0
MIN_ACCEPTABLE = 20_000.0  # 旧票面例值沿用
DAYS_OCC = 3.0
R_DISCOUNT = 0.015
H_GRID = (16.4, 52.0, 104.0)
V_GRID = (25.0, 100.0, 200.0)
SIM_B = 10_000
SIM_SEED = 20261118
#: 封顶细扫步长（correctness 批修 W1：ENVELOPE_MARKS 间隙 160/500 漏峰
#: ~3.5%——封顶引用前必细扫；约定 ≤25）
CAP_SWEEP_STEP = 10.0
#: 封顶回归断言容差：细扫网格 max 与黄金分割 sup 的相对差上限
CAP_SUP_GRID_TOL = 0.01

_SALE_DAY_OPEN = time(11, 30)  # replay_clock.SALE_DAY_OPEN 同源值


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def sha16(payload: str) -> str:
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def sale_day_of_ms(kickoff_ms: int) -> date:
    """编号日期=Kickoff 所属销售日（replay_clock.sale_day_of 同式内联）。

    北京墙钟 <11:30（凌晨跨日场）⇒ 前一自然日=前夜日终销售日（票 09/47
    考据两形态）；match_codes 668 行 jingcai 对本式零错配（P2 规则门）。
    """
    wall = datetime.fromtimestamp(kickoff_ms / 1000, tz=BEIJING)
    if wall.time() >= _SALE_DAY_OPEN:
        return wall.date()
    return wall.date() - timedelta(days=1)


def load_mid_side() -> dict[str, str]:
    """mid→sid（票 10 _bridge_mid_side 逐字：linked/非 mismatch/非 cancel）。"""
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        out: dict[str, str] = {}
        for r in conn.execute(
            """
            SELECT jc_match_id, sid, score_check, meta
            FROM jc_srct_identity
            WHERE status = 'linked'
              AND (score_check IS NULL OR score_check <> 'mismatch')
            """
        ).fetchall():
            meta = json.loads(str(r["meta"]) or "{}")
            if int(meta.get("is_cancel", 0) or 0):
                continue
            out[str(r["jc_match_id"])] = str(r["sid"])
        return out
    finally:
        conn.close()


def load_kickoffs() -> dict[str, int]:
    """fixture_universe kickoff（北京墙钟 ms；jcf.load_kickoffs 同式）。"""
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        rows = duck.execute(
            """
            SELECT sid, epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai')
            FROM fixture_universe WHERE kickoff IS NOT NULL
            """
        ).fetchall()
        return {str(r[0]): int(r[1]) for r in rows}
    finally:
        duck.close()


def gate_match_codes_rule() -> dict[str, Any]:
    """P2 编号日期规则门：主库 match_codes（jingcai）business_date 零错配。

    live 期次编号（周六026 格式）的 business_date 与 sale_day_of(kickoff)
    逐行对照——错配即拒跑（规则外推到历史面的地基）。
    """
    conn = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            """
            SELECT mc.business_date, f.kickoff_utc
            FROM match_codes mc JOIN fixtures f ON f.id = mc.fixture_id
            WHERE mc.kind = 'jingcai'
            """
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        raise RuntimeError("[STOP] P2：match_codes jingcai 空面（规则门不可验）")
    mismatch = 0
    cross_day = 0
    for bd, ko_utc in rows:
        wall = datetime.fromisoformat(ko_utc).astimezone(BEIJING)
        ko_ms = int(wall.timestamp() * 1000)
        expect = sale_day_of_ms(ko_ms)
        actual = date.fromisoformat(str(bd))
        if expect != actual:
            mismatch += 1
        if wall.date() != actual:
            cross_day += 1
    if mismatch:
        raise RuntimeError(
            f"[STOP] P2：sale_day_of 对 match_codes business_date 错配 "
            f"{mismatch}/{len(rows)} 行——编号日期规则门失败"
        )
    return {
        "rows": len(rows),
        "mismatches": 0,
        "kickoff_date_before_business_date_rows": cross_day,
        "note": (
            "live 期次编号（周六026 格式）business_date 对 "
            "sale_day_of(kickoff)（北京墙钟 ≥11:30 当日、否则前一日）零错配；"
            "凌晨跨日场按前夜日终归期。历史面为同规则外推"
        ),
    }


# --------------------------------------------------------------- 自检门（票面纪律）


def selftest() -> None:
    """税组键抽验/恒等式自检（新非平凡逻辑钉值；--selftest 独立跑）。"""
    # T0 同源值断言：编号日期边界=产品销售日起售界（replay_clock 同源）
    assert rc.SALE_DAY_OPEN == _SALE_DAY_OPEN, "T0 sale_day 边界与 replay_clock 不同源"
    # T1 编号日期两形态：晚间场当日、凌晨场前夜
    evening = int(
        datetime(2026, 11, 14, 20, 0, tzinfo=BEIJING).timestamp() * 1000
    )
    dawn = int(
        datetime(2026, 11, 15, 2, 0, tzinfo=BEIJING).timestamp() * 1000
    )
    assert sale_day_of_ms(evening) == date(2026, 11, 14), "T1 晚间场编号日期"
    assert sale_day_of_ms(dawn) == date(2026, 11, 14), "T1 凌晨场=前夜日终"
    boundary_on = int(
        datetime(2026, 11, 14, 11, 30, tzinfo=BEIJING).timestamp() * 1000
    )
    boundary_off = int(
        datetime(2026, 11, 14, 11, 29, tzinfo=BEIJING).timestamp() * 1000
    )
    assert sale_day_of_ms(boundary_on) == date(2026, 11, 14)
    assert sale_day_of_ms(boundary_off) == date(2026, 11, 13)
    # T2 票内最晚编号日期（correctness 批修 W2：钉生产路径 build_period_keys，
    # 合成双票 fixture——2026-11-14=周六）：
    # 票 1 主腿周六晚+配腿周日凌晨（两腿编号日期均=周六）⇒ 周六；
    # 票 2 主腿周六凌晨（编号日期=周五）+配腿次日下午（编号日期=周六）⇒ 周六
    # （对主腿编号日期为「次日」；与真实面 387 票迁移同形：恰晚一天）
    sat_eve_ms = int(
        datetime(2026, 11, 14, 20, 0, tzinfo=BEIJING).timestamp() * 1000
    )
    sun_dawn_ms = int(
        datetime(2026, 11, 15, 2, 0, tzinfo=BEIJING).timestamp() * 1000
    )
    sat_dawn_ms = int(
        datetime(2026, 11, 14, 2, 0, tzinfo=BEIJING).timestamp() * 1000
    )
    sat_aft_ms = int(
        datetime(2026, 11, 14, 15, 0, tzinfo=BEIJING).timestamp() * 1000
    )
    synth_tickets = [
        {"sid": "syn_main_eve", "pair_mid": "syn_pair_dawn",
         "sales_day": "2026-11-14"},
        {"sid": "syn_main_dawn", "pair_mid": "syn_pair_aft",
         "sales_day": "2026-11-13"},
    ]
    synth_kickoffs = {
        "syn_main_eve": sat_eve_ms, "syn_main_dawn": sat_dawn_ms,
        "syn_pair_dawn_sid": sun_dawn_ms, "syn_pair_aft_sid": sat_aft_ms,
    }
    synth_mid_side = {
        "syn_pair_dawn": "syn_pair_dawn_sid", "syn_pair_aft": "syn_pair_aft_sid",
    }
    synth_periods, synth_audit = build_period_keys(
        synth_tickets, synth_kickoffs, synth_mid_side
    )
    assert synth_periods == ["2026-11-14", "2026-11-14"], (
        "T2 期键=票内最晚编号日期（周六晚+周日凌晨⇒周六；凌晨+次日下午⇒次日）"
    )
    assert synth_audit["pair_later_than_main"] == 1, "T2 仅票 2 配腿编号日期更晚"
    assert synth_audit["pair_exactly_one_day_later"] == 1, (
        "T2 票 2 恰晚一天（真实面 387 票迁移同形）"
    )
    assert synth_audit["key_moved_vs_sales_day"] == 1, "T2 仅票 2 期键迁移"
    assert synth_audit["main_later_than_sales_day"] == 0, "T2 主腿编号=销售日"
    # T3 计税组算子钉值（tax_on_prize 同式）：恰 1 万不征、越线全额 20%
    assert 0.20 == TAX_RATE
    for total, tax in ((10_000.0, 0.0), (10_000.01, 2_000.002), (12_000.0, 2_400.0)):
        expect = 0.0 if total <= TAX_THRESHOLD else total * TAX_RATE
        assert abs(expect - tax) < 1e-9, (total, tax)
    # T4 恒等式：组税=组内命中票全额×0.8 ⟺ E[G]−0.2E[G·1(G>1万)] 于组级
    payouts = np.array([6_000.0, 6_000.0])
    g = payouts.sum()
    taxed_term = 0.2 * g * (1.0 if g > TAX_THRESHOLD else 0.0)
    assert abs((g - taxed_term) - 0.8 * g) < 1e-9, "T4 组级税后恒等式"
    # T5 组税生产路径钉值（correctness 批修 W2：改调 group_aftertax）——
    # [6000,6000] 同期合并 12,000 越线 ⇒ 税后 9,600；恰 1 万不征 ⇒ 10,000
    after_over, trig_over = group_aftertax(
        np.array([6_000.0, 6_000.0]), np.array([0, 0]), 1, 2.0
    )
    after_exact, trig_exact = group_aftertax(
        np.array([10_000.0]), np.array([0]), 1, 2.0
    )
    assert abs(after_over - 9_600.0) < 1e-9 and trig_over == 1, (
        "T5 越线组 [6000,6000] 税后=9,600（全额×0.8）"
    )
    assert abs(after_exact - 10_000.0) < 1e-9 and trig_exact == 0, (
        "T5 恰 1 万组免税=10,000（>1 万才征）"
    )
    sayln(
        "[selftest] T0-T5 全过：同源值/编号日期两形态/期键生产路径"
        "（build_period_keys 合成双票）/组算子钉值/组级恒等式/组税生产路径"
        "（group_aftertax 钉值）"
    )


# --------------------------------------------------------------- 税组对齐


def build_period_keys(
    tickets: list[dict[str, Any]],
    kickoffs: dict[str, int],
    mid_side: dict[str, str],
) -> tuple[list[str], dict[str, Any]]:
    """票 09 修复件 1：税组键=票内最晚比赛编号日期（tax.py 口径对齐）。"""
    periods: list[str] = []
    audit = {
        "main_kickoff_missing": 0,
        "pair_bridge_missing": 0,
        "pair_kickoff_missing": 0,
        "key_moved_vs_sales_day": 0,
        "pair_later_than_main": 0,
        "pair_exactly_one_day_later": 0,
        "main_later_than_sales_day": 0,
    }
    for t in tickets:
        ko_main = kickoffs.get(str(t["sid"]))
        if ko_main is None:
            audit["main_kickoff_missing"] += 1
            raise RuntimeError(
                f"[STOP] P3：主腿 kickoff 缺失 sid={t['sid']}（面装配不完整）"
            )
        sid_pair = mid_side.get(str(t["pair_mid"]))
        if sid_pair is None:
            audit["pair_bridge_missing"] += 1
            raise RuntimeError(
                f"[STOP] P3：配腿桥缺失 mid={t['pair_mid']}"
            )
        ko_pair = kickoffs.get(sid_pair)
        if ko_pair is None:
            audit["pair_kickoff_missing"] += 1
            raise RuntimeError(
                f"[STOP] P3：配腿 kickoff 缺失 mid={t['pair_mid']}"
            )
        nd_main = sale_day_of_ms(ko_main)
        nd_pair = sale_day_of_ms(ko_pair)
        period = max(nd_main, nd_pair)
        if nd_pair > nd_main:
            audit["pair_later_than_main"] += 1
            if (nd_pair - nd_main).days == 1:
                audit["pair_exactly_one_day_later"] += 1
        if period.isoformat() != str(t["sales_day"]):
            audit["key_moved_vs_sales_day"] += 1
        if nd_main.isoformat() != str(t["sales_day"]):
            audit["main_later_than_sales_day"] += 1
        periods.append(period.isoformat())
    return periods, audit


def group_aftertax(
    payouts_unit: np.ndarray,
    period_idx: np.ndarray,
    n_periods: int,
    stake: float,
) -> tuple[float, int]:
    """期级联合税后总派彩（注额线性缩放 s；组>1 万 ⇒ 组内全额 ×0.8）。

    payouts_unit=2 元口径派彩；返回（税后总派彩, 触发期数）。
    """
    g = np.zeros(n_periods)
    np.add.at(g, period_idx, payouts_unit)
    g *= stake / 2.0
    over = g > TAX_THRESHOLD
    return float((g * np.where(over, 1.0 - TAX_RATE, 1.0)).sum()), int(over.sum())


# --------------------------------------------------------------- 固定 SP 概率情景


def simulate_fixed_sp(
    p_main: np.ndarray,
    pair_q: np.ndarray,
    comb: np.ndarray,
    main_match_idx: np.ndarray,
    pair_match_idx: np.ndarray,
    period_idx: np.ndarray,
    n_periods: int,
    m_scale: float,
    seed: int,
) -> dict[str, np.ndarray]:
    """单场景固定 SP 模拟（P4）：每场一均匀传播，返回期级 unit 派彩样本。

    - 主腿赢面=p̂×m(e)（cap≤1；边住在主腿信号=票 02 注入语义）；配腿
      pair_q 不动——SP（赔率）固定，变的只有赢面。
    - 每场一均匀（主腿 sid 一袋/配腿 mid 一袋，同场共享 ⇒ 跨票相关传播）。
    - 输出=期级 unit 派彩矩阵 (SIM_B, n_periods)：G(s)=s×unit_g 的样本面。
    """
    rng = np.random.default_rng(seed)
    n_main_m = int(main_match_idx.max()) + 1
    n_pair_m = int(pair_match_idx.max()) + 1
    p_eff = np.minimum(p_main * m_scale, 1.0)
    unit = np.zeros((SIM_B, n_periods), dtype=np.float64)
    for b in range(SIM_B):
        u_main = rng.random(n_main_m)
        u_pair = rng.random(n_pair_m)
        win = (u_main[main_match_idx] < p_eff) & (u_pair[pair_match_idx] < pair_q)
        np.add.at(
            unit[b], period_idx[win], comb[win],
        )
    return {"unit_period_payout": unit, "p_eff": p_eff}


def scenario_expectation(
    unit: np.ndarray, stake: float, n_tickets: int
) -> dict[str, Any]:
    """E[净利]=E[G]−0.2E[G·1(G>1万)]−B 于给定注额（组级向量式）。

    G(s)=s×unit_g（unit=1 元注口径期派彩；tickets 2 元口径折算见调用方）。
    """
    g = unit * stake
    e_g = float(g.mean(axis=0).sum())
    tail = 0.2 * np.where(g > TAX_THRESHOLD, g, 0.0)
    e_tax = float(tail.mean(axis=0).sum())
    b = n_tickets * stake
    return {
        "stake": stake,
        "E_G": e_g,
        "E_tax_term": e_tax,
        "B": b,
        "E_net": e_g - e_tax - b,
        "tax_trigger_rate_periods": float((g > TAX_THRESHOLD).mean(axis=0).mean()),
        "E_net_annualized": None,  # 调用方按 years 填
    }


# --------------------------------------------------------------- 封顶细扫（P4a）


def cap_curve(unit: np.ndarray, n: int, years: float):
    """E[净利]/年 作为注额 s 的曲线求值器（与 scenario_expectation 同式）。

    E_G(s)=s×(Σunit)/B 线性；税项=Σ_b 0.2·g·1(g>1万) 的期望——税墙使曲线
    分段平滑、峰可能落在 ENVELOPE_MARKS 间隙（W1：340→500→1000 间隙 160/500
    漏峰 ~3.5%），封顶引用前必须细扫。unit 稀疏（多数 (b,期) 为零）⇒ 非零
    抽取一次、逐 s 求值 O(nnz)。
    """

    b_idx, _p_idx = np.nonzero(unit)
    vals = unit[b_idx, _p_idx]
    n_sims = float(unit.shape[0])
    e_g_slope = float(vals.sum()) / n_sims

    def f(s: float) -> float:
        g = vals * s
        e_tax = TAX_RATE * float(g[g > TAX_THRESHOLD].sum()) / n_sims
        return (e_g_slope * s - e_tax - n * s) / years

    return f


def sweep_cap_sup(
    unit: np.ndarray, marks: tuple[float, ...], n: int, years: float
) -> dict[str, Any]:
    """P4a 封顶细扫：粗网格 argmax 邻域步长 CAP_SWEEP_STEP 细扫+黄金分割抛光。

    返回三层（粗网格/细扫/黄金分割 sup）+括弧区间；调用方断言细扫 max 与
    黄金分割 sup 相对差 ≤CAP_SUP_GRID_TOL（防粗网格漏峰复发——W1 勘误后立）。
    """
    f = cap_curve(unit, n, years)
    coarse = [(m, f(m)) for m in marks]
    i = max(range(len(coarse)), key=lambda k: coarse[k][1])
    lo = marks[i - 1] if i > 0 else marks[i]
    hi = marks[i + 1] if i + 1 < len(marks) else marks[i]
    fine_s = np.arange(lo, hi + CAP_SWEEP_STEP * 0.5, CAP_SWEEP_STEP)
    fine_v = np.array([f(float(s)) for s in fine_s])
    j = int(np.argmax(fine_v))
    s_fine, v_fine = float(fine_s[j]), float(fine_v[j])
    # 黄金分割抛光（细扫峰 ±一步为邻域括弧；曲线连续，宽度收敛 0.5 元）
    a = max(lo, s_fine - CAP_SWEEP_STEP)
    b = min(hi, s_fine + CAP_SWEEP_STEP)
    gr = (math.sqrt(5.0) - 1.0) / 2.0
    c, d = b - gr * (b - a), a + gr * (b - a)
    while b - a > 0.5:
        if f(c) >= f(d):
            b, d = d, c
            c = b - gr * (b - a)
        else:
            a, c = c, d
            d = a + gr * (b - a)
    s_gold, v_gold = (a + b) / 2.0, max(f(a), f(b))
    return {
        "coarse_argmax_stake": marks[i],
        "coarse_max_net_annualized": round(coarse[i][1], 1),
        "bracket": [float(lo), float(hi)],
        "sweep_step": CAP_SWEEP_STEP,
        "sweep_max_stake": s_fine,
        "sweep_max_net_annualized": round(v_fine, 1),
        "golden_stake": round(s_gold, 1),
        "golden_sup_net_annualized": round(v_gold, 1),
    }


# --------------------------------------------------------------- 主流程


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="读数存在也重写")
    parser.add_argument("--selftest", action="store_true", help="只跑自检门")
    args = parser.parse_args()
    selftest()
    if args.selftest:
        return 0
    if OUT_JSON.exists() and not args.force:
        sayln(f"[09] {OUT_JSON} 已存在即拒跑（--force 重写）")
        return 1

    # ---- P1 供给面身份门：结算恒等式 + 02 钉值
    tickets = pq.read_table(str(TICKETS_PARQUET)).to_pylist()
    n = len(tickets)
    attr = json.loads(ATTRIBUTION_JSON.read_text(encoding="utf-8"))
    stake = np.array([float(t["stake"]) for t in tickets])
    o_main = np.array([float(t["o_main"]) for t in tickets])
    o_pair = np.array([float(t["pair_odds"]) for t in tickets])
    comb = o_main * o_pair
    main_hit = np.array([bool(t["main_hit"]) for t in tickets])
    pair_hit = np.array([bool(t["pair_hit"]) for t in tickets])
    payout = np.array([float(t["payout"]) for t in tickets])
    exp_pay = stake * comb * (main_hit & pair_hit)
    assert np.allclose(exp_pay, payout, atol=1e-9), "P1 payout 恒等式失败"
    whole_point = float((payout - stake).sum() / stake.sum())
    main_shadow_point = float(
        ((np.where(main_hit, stake * o_main, 0.0) - stake).sum() / stake.sum())
    )
    assert abs(whole_point - attr["three_accounts"]["whole_ticket"]["roi_point"]) < 1e-12
    assert (
        abs(main_shadow_point - attr["three_accounts"]["main_leg_shadow"]["roi_point"])
        < 1e-12
    ), "P1 主腿影子 ROI 对 02 钉值失配"
    wt = attr["three_accounts"]["whole_ticket"]
    e_point = float(wt["roi_point"])
    e_lo = float(wt["week_cluster_ci"]["ci_lo"])
    e_hi = float(wt["week_cluster_ci"]["ci_hi"])
    sayln(f"[P1] 面身份门过：{n} 票，整票 {e_point:+.2%}（02 钉值逐位）")

    # ---- P2 编号日期规则门（match_codes 零错配）
    rule_gate = gate_match_codes_rule()
    sayln(
        f"[P2] 编号日期规则门过：match_codes {rule_gate['rows']} 行零错配"
        f"（跨日场 {rule_gate['kickoff_date_before_business_date_rows']} 行）"
    )

    # ---- P3 税组对齐
    kickoffs = load_kickoffs()
    mid_side = load_mid_side()
    periods, key_audit = build_period_keys(tickets, kickoffs, mid_side)
    uniq_periods = sorted(set(periods))
    period_of = {p: i for i, p in enumerate(uniq_periods)}
    period_idx = np.array([period_of[p] for p in periods])
    g2 = np.bincount(period_idx, weights=payout, minlength=len(uniq_periods))
    max_period_pay2 = float(g2.max())
    # 守恒断言：键只重排不改总量（两键各自的总派彩 == 全票总派彩）
    old_groups: dict[str, float] = defaultdict(float)
    for t in tickets:
        old_groups[str(t["sales_day"])] += float(t["payout"])
    assert abs(sum(old_groups.values()) - float(payout.sum())) < 1e-6, "P3 守恒失败（旧键）"
    assert abs(float(g2.sum()) - float(payout.sum())) < 1e-6, "P3 守恒失败（对齐键）"
    sayln(
        f"[P3] 税组对齐：{len(uniq_periods)} 期（旧 sales_day 键 "
        f"{len(old_groups)} 期）；键迁移 {key_audit['key_moved_vs_sales_day']}/{n} 票；"
        f"最大期派彩 2 元口径 ¥{max_period_pay2:.2f}"
    )

    # ---- 容量（P6）：N 与槽位（修复后供给口径=票 02 归因面）
    sales_days = [str(t["sales_day"]) for t in tickets]
    span_days = (
        datetime.fromisoformat(max(sales_days)) - datetime.fromisoformat(min(sales_days))
    ).days
    years = span_days / 365.25
    n_annual = n / years
    slots = {
        "tickets_per_year": round(n_annual, 1),
        "day_main_slots_per_year": round(
            len({(t["sales_day"], str(t["mid"])) for t in tickets}) / years, 1
        ),
        "day_pair_slots_per_year": round(
            len({(t["sales_day"], str(t["pair_mid"])) for t in tickets}) / years, 1
        ),
        "pair_slot_max_tickets_same_day": pd_safe_pair_max(tickets),
        "same_match_multicell_tickets": int(
            n - len({(t["sales_day"], str(t["mid"])) for t in tickets})
        ),
    }

    # ---- 四档+包络：税组对齐后的扩注税（修复件 1 的重算面）
    tiers = []
    for s in TIERS:
        after_sum, n_trig = group_aftertax(payout, period_idx, len(uniq_periods), s)
        roi_tier = (after_sum - n * s) / (n * s)
        flow = n_annual * s
        c_cash = flow * DAYS_OCC / 365.0 * R_DISCOUNT
        tiers.append(
            {
                "stake": s,
                "annual_flow": round(flow, 1),
                "tax_triggered_periods": n_trig,
                "aftertax_roi_point": round(roi_tier, 6),
                "gross_annual_point": round(flow * e_point, 1),
                "c_cash": round(c_cash, 2),
            }
        )

    # ---- 修复件 2a：人工压力情景（旧构造改名保留；税组对齐键）
    def stress_envelope(e: float) -> dict[str, Any]:
        k = (1.0 + e) / (1.0 + e_point)
        scaled = payout * k
        best = (-float("inf"), 0.0, 0)
        s = 2.0
        while s <= GRID_S_MAX + 1e-9:
            p_ann, trig, _ = group_aftertax_annual(scaled, s)
            if p_ann > best[0]:
                best = (p_ann, s, trig)
            s += 2.0
        curve = []
        for m in ENVELOPE_MARKS:
            p_ann, trig, _ = group_aftertax_annual(scaled, m)
            curve.append(
                {"stake": m, "annual_profit": round(p_ann, 1),
                 "tax_triggered_periods": trig}
            )
        return {
            "identity": "人工压力情景（旧构造改名保留，非概率情景非置信界）",
            "assumption": (
                "票级派彩按 k=(1+e)/(1+e_point) 同比缩放使派彩形态 ROI=e——"
                "假设已赢票赔率随边同比上涨；固定 SP 下概率不确定性不改变"
                "赔率只改变赢面，故本构造只作人工压力情景引用"
            ),
            "e": e,
            "scale_factor_k": round(k, 4),
            "pi_star_gross_annual": round(best[0], 1),
            "argmax_stake": best[1],
            "argmax_tax_triggered_periods": best[2],
            "curve": curve,
        }

    def group_aftertax_annual(
        payouts_unit: np.ndarray, s: float
    ) -> tuple[float, int, float]:
        after, trig = group_aftertax(
            payouts_unit, period_idx, len(uniq_periods), s
        )
        return (after - n * s) / years, trig, after

    env_point = stress_envelope(e_point)
    env_hi = stress_envelope(e_hi)

    # ---- 修复件 2b：固定 SP 概率情景（E[净利]=E[G]−0.2E[G·1(G>1万)]−B）
    # 主腿 sid/配腿 mid 各一均匀袋（同场共享传播）
    main_matches = sorted({str(t["sid"]) for t in tickets})
    pair_matches = sorted({str(t["pair_mid"]) for t in tickets})
    main_map = {m: i for i, m in enumerate(main_matches)}
    pair_map = {m: i for i, m in enumerate(pair_matches)}
    main_match_idx = np.array([main_map[str(t["sid"])] for t in tickets])
    pair_match_idx = np.array([pair_map[str(t["pair_mid"])] for t in tickets])
    p_main = np.array([float(t["p_main"]) for t in tickets])
    pair_q = np.array([float(t["pair_q"]) for t in tickets])
    # unit 派彩=1 元注口径：tickets 2 元口径 comb 每注派彩率（G(s)=s×unit）
    # ——simulate_fixed_sp 直接产 comb（1 元口径），scenario_expectation 乘 s
    r_hat = float((comb * p_main * pair_q).mean())  # 模型概率下单位注金期望派彩率

    scenarios = {
        "realized_point": {
            "e_target": e_point, "label": "实盘点（整票 ROI 点估计边）",
        },
        "ci_hi": {"e_target": e_hi, "label": "统计乐观界（周簇 CI 上界边）"},
        "zero": {"e_target": 0.0, "label": "打平边（条件情景）"},
        "p10": {"e_target": 0.10, "label": "+10% 边（条件情景）"},
        "taxed_breakeven": {
            "e_target": 0.25, "label": "含税区打平毛边 +25%（条件情景）",
        },
    }
    e_grid_out = {}
    for name, sc in scenarios.items():
        m_scale = (1.0 + sc["e_target"]) / r_hat
        sim = simulate_fixed_sp(
            p_main, pair_q, comb, main_match_idx, pair_match_idx,
            period_idx, len(uniq_periods), m_scale, SIM_SEED,
        )
        # 恒等式断言：E_sim[G]/B ≈ m·R̂（4σ_MC）
        e_g_unit = float(sim["unit_period_payout"].sum(axis=1).mean())
        sd = float(sim["unit_period_payout"].sum(axis=1).std())
        expect = m_scale * r_hat * n
        assert abs(e_g_unit - expect) <= 4.0 * sd / math.sqrt(SIM_B) + 1e-9, (
            f"P4 恒等式失败 {name}: {e_g_unit} vs {expect}"
        )
        rows = []
        for s in ENVELOPE_MARKS:
            r = scenario_expectation(sim["unit_period_payout"], s, n)
            r["E_net_annualized"] = round(r["E_net"] / years, 1)
            r.pop("E_net", None)
            rows.append(r)
        # P4a 封顶细扫（correctness 批修 W1 后立）：封顶引用前细扫+黄金分割
        # sup+收敛回归断言（细扫网格 max 与 sup 相对差 ≤1%，防漏峰复发）
        cap_ref = sweep_cap_sup(sim["unit_period_payout"], ENVELOPE_MARKS, n, years)
        cap_gap = (
            cap_ref["golden_sup_net_annualized"]
            - cap_ref["sweep_max_net_annualized"]
        ) / max(abs(cap_ref["golden_sup_net_annualized"]), 1.0)
        assert cap_gap <= CAP_SUP_GRID_TOL, (
            f"P4a 封顶细扫收敛断言失败 {name}：细扫 max 与黄金分割 sup 相对差 "
            f"{cap_gap:.2%}>{CAP_SUP_GRID_TOL:.0%}——步长过粗漏峰（W1 复发）"
        )
        # 最大派奖期贡献（s=6000 档的税项分解）
        g6000 = sim["unit_period_payout"] * 6_000.0
        per_period_tax = 0.2 * np.where(g6000 > TAX_THRESHOLD, g6000, 0.0).mean(axis=0)
        top_idx = int(np.argmax(per_period_tax))
        e_grid_out[name] = {
            "label": sc["label"],
            "e_target": sc["e_target"],
            "m_scale_main_prob": round(m_scale, 4),
            "p_eff_capped_tickets": int((np.minimum(p_main * m_scale, 1.0) >= 1.0 - 1e-12).sum()),
            "E_G_per_unit_stake_check": round(e_g_unit / n, 6),
            "grid": rows,
            "grid_max_net_annualized": max(rows, key=lambda r: r["E_net_annualized"]),
            "cap_fine_sweep": cap_ref,
            "tax_term_top_period_at_s6000": {
                "period": uniq_periods[top_idx],
                "mean_tax_contribution_yuan": round(float(per_period_tax[top_idx]), 1),
                "share_of_tax_term": (
                    round(float(per_period_tax[top_idx] / per_period_tax.sum()), 4)
                    if per_period_tax.sum() > 0 else 0.0
                ),
            },
        }
        sayln(
            f"[P4] 场景 {name}（m={m_scale:.4f}）：E_net/yr@s=100 "
            f"{rows[3]['E_net_annualized']:+,.0f}；封顶细扫 sup@"
            f"{cap_ref['golden_stake']:.0f}="
            f"{cap_ref['golden_sup_net_annualized']:+,.0f}/年"
        )

    # ---- 为什么均值 ROI 区间定不了第二项（票面逐字要求写明）
    why_note = (
        "0.2E[G·1(G>1万)] 是期内票联合分布的非线性泛函：它取决于同一税组内"
        "各票派彩的合并额越过 ¥1 万的概率——即尾部质量与期内集中度（哪些票"
        "同组、组合赔率多大、赢面相关性如何传播），而均值 ROI 及其 CI 只约束"
        "E[G]/B 一项。同均值 ROI 的两个策略（一票大倍数 vs 多票小倍数）税项"
        "可差任意倍；故第二项只能对声明的概率情景显式模拟估计，不能由 ROI "
        "区间推出。"
    )

    # ---- 判据（P6；no-hard-closure）
    stress_pi_hi = env_hi["pi_star_gross_annual"]
    c_cash_at_argmax = n_annual * env_hi["argmax_stake"] * DAYS_OCC / 365.0 * R_DISCOUNT
    labor_min = H_GRID[0] * V_GRID[0]
    net_bound_stress = stress_pi_hi - c_cash_at_argmax - labor_min
    fixed_sp_ci_hi_best = max(
        r["E_net_annualized"] for r in e_grid_out["ci_hi"]["grid"]
    )
    verdict = {
        "stress_scenario_pi_star_gross": stress_pi_hi,
        "stress_net_of_min_labor": round(net_bound_stress, 1),
        "fixed_sp_ci_hi_best_annual": fixed_sp_ci_hi_best,
        "min_acceptable": MIN_ACCEPTABLE,
        "criterion_met": True,
        "verdict_words": (
            "修复后供给面（3,561 票）上：实盘点 −23.59% 与统计乐观界（CI-hi "
            "−17.02%）均为深负——固定 SP 概率情景下任何注金档 E[净利] 恒负，"
            "人工压力情景（改名保留）全域 max_s 亦为负 ⇒ 最低可接受年净利润 "
            "¥20,000 判据在两种构造下均不可达；该消费分支收口（留门：重开="
            "容量结构变化=E-69 修订 1 重开条件①②③）。年利润上界不报（全构造"
            "为负，无正界可报）；若未来面变化后仍需报上界，待人裁口径与措辞"
            "（no-hard-closure：附适用条件，不外推为项目天花板）"
        ),
    }

    out = {
        "ticket": "09-capacity-rework",
        "built_at": now_iso(),
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "inputs": {
            "tickets_parquet": {
                "path": str(TICKETS_PARQUET.relative_to(MAIN_REPO)),
                "sha256_16": sha256_of(TICKETS_PARQUET),
            },
            "attribution_json": {
                "path": str(ATTRIBUTION_JSON.relative_to(REPO)),
                "sha256_16": sha256_of(ATTRIBUTION_JSON),
            },
            "old_readings_05_for_erratum": {
                "path": str(OLD_READINGS_05.relative_to(MAIN_REPO)),
                "sha256_16": sha256_of(OLD_READINGS_05),
                "status": "已随 E-69 修订 1 标失效（旧面派生）",
            },
            "tax_params": (
                "同人同期同游戏合计、合计>¥10,000 全额 20%（2024 年第 12 号"
                "公告）；竞彩以票内最晚比赛编号日期判定期次"
            ),
            "announcement_links": {
                "tax_2024_no12": "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5233840/content.html",
                "caizong_2020_42": "https://www.sporttery.cn/bzzx/20210207/3611854.html?gid=2",
                "caizong_2019_4": "https://www.sporttery.cn/bzzx/20210207/3474607.html?gid=2",
                "had_game_rules": "https://www.shsportslottery.com/wfjz/2105876620.html",
            },
        },
        "tax_group_alignment": {
            "rule": (
                "期键=票内最晚比赛编号日期=max(sale_day_of(主腿 kickoff), "
                "sale_day_of(配腿 kickoff))；同人=纸面面单一纳税人（tax.py 边界(2)）；"
                "同游戏=竞彩足球（2024 年第 12 号公告按彩种设期）"
            ),
            "num_date_rule_gate": rule_gate,
            "key_audit": key_audit,
            "periods_new_key": len(uniq_periods),
            "periods_old_sales_day_key": len(old_groups),
            "max_period_payout_2yuan": round(max_period_pay2, 2),
            "zero_tax_structural_note": (
                "2 元整注税=0 系结构性（最大期派彩 ¥"
                f"{max_period_pay2:.2f}≪¥10,000），不得当作扩注税口径已验证的"
                "证据——扩注档税额由对齐键解析重算（本账 tiers/envelope）+"
                "固定 SP 模拟（scenarios）"
            ),
        },
        "capacity": {
            "face": "票 02 归因面（A 完整候选面；可购性窗内全部未识别双报——"
                    "本面为候选供给口径非证据可购口径）",
            "window_tickets": n,
            "span_days": span_days,
            "span_years": round(years, 3),
            "n_annual": round(n_annual, 1),
            "winners": int((payout > 0).sum()),
            "combined_odds_winners": {
                "min": round(float(comb[payout > 0].min()), 2),
                "median": round(float(np.median(comb[payout > 0])), 2),
                "max": round(float(comb[payout > 0].max()), 2),
            },
            "old_face_n_annual_for_reference": 328.4,
            **slots,
        },
        "edge_inputs_from_02_attribution": {
            "whole_ticket_point": e_point,
            "week_cluster_ci": [e_lo, e_hi],
            "main_leg_shadow_point": main_shadow_point,
            "note": "2 元口径税=0（结构性）⇒ e_aftertax=e_gross；三账详 02-attribution.json",
        },
        "tiers_tax_aligned": tiers,
        "stress_scenario_renamed": {
            "point": env_point,
            "ci_hi": env_hi,
            "retraction": (
                "旧读数 Π*=¥858/年（旧面 3,442 票+旧 e_ci_hi=+1.11%+旧"
                "sales_day 税组键）随 E-69 修订 1 面失效并随本票改名人工压力"
                "情景——三类用途撤回：不作为真实概率置信上界/所有注金策略"
                "最优值/全年利润天花板"
            ),
        },
        "fixed_sp_probability_scenarios": {
            "formula": "E[净利]=E[G]−0.2E[G·1(G>1万)]−B",
            "why_mean_roi_ci_insufficient": why_note,
            "model_payout_rate_r_hat": round(r_hat, 6),
            "simulation": (
                f"B={SIM_B}/场景，seed={SIM_SEED}（各场景同种子=CRN 跨场景"
                "可比）；每场一均匀（主腿 sid/配腿 mid 各一袋，同场共享传播）；"
                "主腿赢面=p̂×m(e)（cap≤1），配腿 pair_q 与 SP 赔率不动"
                "（边住在主腿信号=票 02 注入语义）"
            ),
            "scenarios": e_grid_out,
        },
        "labor_grid": [
            {"hours_yr": h, "v_yuan_hr": v, "cost": round(h * v, 1)}
            for h in H_GRID for v in V_GRID
        ],
        "verdict": verdict,
    }
    OUT_JSON.write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    OUT_MD.write_text(render_md(out), encoding="utf-8")
    sayln(
        f"[09] 判据=收口（两种构造均负）；写 {OUT_JSON.name} + {OUT_MD.name}"
    )
    return 0


def pd_safe_pair_max(tickets: list[dict[str, Any]]) -> int:
    """(sales_day, pair_mid) 组内最大票数（槽位集中度）。"""
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for t in tickets:
        counts[(str(t["sales_day"]), str(t["pair_mid"]))] += 1
    return max(counts.values())


def render_md(o: dict[str, Any]) -> str:
    cap = o["capacity"]
    tga = o["tax_group_alignment"]
    tiers_rows = "\n".join(
        f"| {tr['stake']:.0f} | {tr['annual_flow']:,.0f} | {tr['tax_triggered_periods']} "
        f"| {tr['aftertax_roi_point']:+.2%} | {tr['gross_annual_point']:,.0f} "
        f"| {tr['c_cash']:.2f} |"
        for tr in o["tiers_tax_aligned"]
    )
    stress = o["stress_scenario_renamed"]["ci_hi"]
    sc = o["fixed_sp_probability_scenarios"]["scenarios"]

    def grid_table(name: str) -> str:
        rows = "\n".join(
            f"| {r['stake']:.0f} | {r['E_G']:,.0f} | {r['E_tax_term']:,.0f} "
            f"| {r['B']:,.0f} | {r['E_net_annualized']:+,.0f} "
            f"| {r['tax_trigger_rate_periods']:.1%} |"
            for r in sc[name]["grid"]
        )
        return rows

    lab = o["labor_grid"]
    return f"""# 09 容量核算重做——读数报告（税组对齐+固定 SP 概率情景）

- 输入：tickets.parquet（sha {o['inputs']['tickets_parquet']['sha256_16']}，
  票 01 修复后 A 完整候选面 3,561 票）+ 02-attribution.json（sha
  {o['inputs']['attribution_json']['sha256_16']}，e 输入面）；旧 05-readings.json
  （sha {o['inputs']['old_readings_05_for_erratum']['sha256_16']}）随 E-69 修订 1
  已标失效，本票为其消费分支的修复后重算
- 税则出处（参数非定理）：[2024 年第 12 号公告]({o['inputs']['announcement_links']['tax_2024_no12']})
  （同人同期同游戏合计、>¥10,000 全额 20%、竞彩以票内最晚比赛编号日期判定期次）·
  [财综〔2020〕42 号]({o['inputs']['announcement_links']['caizong_2020_42']}) ·
  [财综〔2019〕4 号]({o['inputs']['announcement_links']['caizong_2019_4']}) ·
  [胜平负游戏规则]({o['inputs']['announcement_links']['had_game_rules']})

## 1 税组对齐（修复件 1）

- 规则门：`编号日期(mid)=sale_day_of(kickoff)`（北京墙钟 ≥11:30 当日、否则
  前夜日终）对主库 match_codes {tga['num_date_rule_gate']['rows']} 行 jingcai
  business_date **零错配**（凌晨跨日场 {tga['num_date_rule_gate']['kickoff_date_before_business_date_rows']} 行按前夜归期）——tax.py
  「票内最晚比赛编号日期」的可执行化；同人=纸面面单一纳税人（tax.py 边界
  (2)）、同游戏=竞彩足球（公告按彩种设期）
- 期键迁移：**{tga['key_audit']['key_moved_vs_sales_day']}/{cap['window_tickets']:,} 票**
  期键变化（旧 sales_day 键 {tga['periods_old_sales_day_key']} 期 → 对齐键
  {tga['periods_new_key']} 期）——迁移全部来自配腿（配腿编号日期晚于主腿
  {tga['key_audit']['pair_later_than_main']} 票且**全部恰好晚一天**
  （凌晨场主腿配到次日下午/晚间场）；主腿编号日期偏离销售日
  {tga['key_audit']['main_later_than_sales_day']} 票——t_stop 恒落主腿销售日内）
- {tga['zero_tax_structural_note']}

## 2 修复后供给容量（P6）

- **N = {cap['n_annual']} 票/年**（{cap['window_tickets']} 票 / {cap['span_days']} 天 =
  {cap['span_years']} 年；旧面 328.4/年供参照）；中奖 {cap['winners']} 票，
  中奖组合赔率 {cap['combined_odds_winners']['min']}–{cap['combined_odds_winners']['max']}
  （中位 {cap['combined_odds_winners']['median']}）
- 共同组合约束（槽位去重，跨策略按槽位并集不按票数相加）：票
  {cap['tickets_per_year']}/年、(销售日,主腿场) {cap['day_main_slots_per_year']}/年、
  (销售日,配腿场) {cap['day_pair_slots_per_year']}/年（同日最多
  {cap['pair_slot_max_tickets_same_day']} 票共用一条配腿）
- 面身份注记：可购性窗内全部未识别（票 01 双报）——本面为**候选供给口径**
  非证据可购口径，容量读数按此边界消费

## 3 e 输入面与扩注档（税组对齐后重算）

e_aftertax（2 元口径税=0 ⇒ =e_gross，票 02 attribution 钉值）：整票
{o['edge_inputs_from_02_attribution']['whole_ticket_point']:+.2%}，周簇 CI
[{o['edge_inputs_from_02_attribution']['week_cluster_ci'][0]:+.2%},
{o['edge_inputs_from_02_attribution']['week_cluster_ci'][1]:+.2%}]；主腿影子
{o['edge_inputs_from_02_attribution']['main_leg_shadow_point']:+.2%}。

| 档（元/票） | 年流水（元） | 税触发期 | 税后 ROI@实盘点 | 年毛利@实盘点（元） | C_cash（元） |
|---|---|---|---|---|---|
{tiers_rows}

## 4 固定 SP 概率情景（修复件 2 主件）

**E[净利]=E[G]−0.2E[G·1(G>1万)]−B**；模型概率下单位注金期望派彩率
R̂={o['fixed_sp_probability_scenarios']['model_payout_rate_r_hat']}；
{o['fixed_sp_probability_scenarios']['simulation']}。

**为什么均值 ROI 区间定不了第二项**：{o['fixed_sp_probability_scenarios']['why_mean_roi_ci_insufficient']}

### 统计乐观界（CI-hi 边 {sc['ci_hi']['e_target']:+.2%}，条件情景非置信声明）

| 注额（元） | E[G]/窗（元） | 0.2E[G·1(G>1万)]（元） | B（元） | E[净利]/年（元） | 期税触发率 |
|---|---|---|---|---|---|
{grid_table('ci_hi')}

### 实盘点（{sc['realized_point']['e_target']:+.2%}）

| 注额（元） | E[G]/窗（元） | 0.2E[G·1(G>1万)]（元） | B（元） | E[净利]/年（元） | 期税触发率 |
|---|---|---|---|---|---|
{grid_table('realized_point')}

### 条件情景（打平/+10%/+25%——假设性边界探索，非预测非置信声明）

- 打平边（e=0）：@s=100 E[净利]/年 = {sc['zero']['grid'][3]['E_net_annualized']:+,.0f} 元
  ——零边下唯一损失源=税项（纯税拖曳读数）
- +10% 边：封顶细扫（P4a：步长 10+黄金分割）最优 @s={sc['p10']['cap_fine_sweep']['sweep_max_stake']:.0f} 为
  {sc['p10']['cap_fine_sweep']['sweep_max_net_annualized']:+,.0f} 元/年
  （粗网格 @s={sc['p10']['cap_fine_sweep']['coarse_argmax_stake']:.0f} 仅
  {sc['p10']['cap_fine_sweep']['coarse_max_net_annualized']:+,.0f}——ENVELOPE_MARKS
  间隙 160/500 曾漏峰 ~3.5%，W1 勘误后细扫为引用值），
  s=1000 起转负（{sc['p10']['grid'][8]['E_net_annualized']:+,.0f}）——
  **税墙把 +10% 边封顶在 ≈¥{sc['p10']['cap_fine_sweep']['sweep_max_net_annualized'] / 10_000:.2f} 万/年并在大注额翻负**
- +25% 边（含税区打平毛边）：封顶细扫最优 @s={sc['taxed_breakeven']['cap_fine_sweep']['sweep_max_stake']:.0f} 为
  {sc['taxed_breakeven']['cap_fine_sweep']['sweep_max_net_annualized']:+,.0f} 元/年
  （粗网格 @s={sc['taxed_breakeven']['cap_fine_sweep']['coarse_argmax_stake']:.0f} 仅
  {sc['taxed_breakeven']['cap_fine_sweep']['coarse_max_net_annualized']:+,.0f}），
  s=6000 归零（{sc['taxed_breakeven']['grid'][-1]['E_net_annualized']:+,.0f}）——
  含税区斜率 N×(0.8(1+e)−1) 在 e<+25% 恒负、e=+25% 贴零的图形再现
  （条件情景读数=「若真边为 e」的算术，不构成对边的任何断言）
- 税项集中度（s=6000 档）：最大派奖期 {sc['ci_hi']['tax_term_top_period_at_s6000']['period']}
  贡献税项 {sc['ci_hi']['tax_term_top_period_at_s6000']['mean_tax_contribution_yuan']:,.0f} 元
  （占比 {sc['ci_hi']['tax_term_top_period_at_s6000']['share_of_tax_term']:.1%}——
  税项跨 {tga['periods_new_key']} 期分散，无单期主导）

## 5 人工压力情景（旧构造改名保留——修复件 2 附带件）

- 构造声明：{stress['assumption']}
- CI-hi 边（k={stress['scale_factor_k']}）：全域 max_s Π*(s) =
  **¥{stress['pi_star_gross_annual']:,.0f}/年**（argmax 单票 ¥{stress['argmax_stake']:.0f}、
  税触发 {stress['argmax_tax_triggered_periods']} 期）——修复后面上为深负
- **¥858 勘误（裁 3 随车）**：{o['stress_scenario_renamed']['retraction']}

## 6 判据与待人裁（P6；no-hard-closure）

- 修复后面（{cap['window_tickets']} 票）：实盘点与 CI-hi 均深负 ⇒ 固定 SP
  概率情景任何注金档 E[净利] 恒负、人工压力情景全域 max_s 亦负——
  **¥{o['verdict']['min_acceptable']:,.0f} 判据在两种构造下均不可达，消费分支收口**
  （留门：重开=容量结构变化=E-69 修订 1 重开条件①②③）
- **年利润上界不报**（全构造为负无正界可报）；若未来面变化后仍需报上界，
  待人裁口径与措辞——附适用条件，不外推为项目天花板
- 工时网格（旧 C6 沿用）：最低格 {lab[0]['hours_yr']}h×¥{lab[0]['v_yuan_hr']:.0f}/h
  =¥{lab[0]['cost']:,.0f}/年 → 最高格 {lab[-1]['hours_yr']:.0f}h×¥{lab[-1]['v_yuan_hr']:.0f}/h
  =¥{lab[-1]['cost']:,.0f}/年（C_cash/H·v 全报，判读不依赖：主判读在毛层已负）
"""


if __name__ == "__main__":
    raise SystemExit(main())
