#!/usr/bin/env python3
"""E-15 阵容线重开跑数（edge-correct-20261118 E-15 执行件，2026-11-20）。

规格=冻结预注册 docs/plans/edge-correct-20261118/prereg/e15-reopen.md
（§9 冻结 2026-11-20 人裁「全按推荐」）——**逐字执行，零协议自由度**。
消费账（§1）/两窗制 D=2019/20–2021/22、H=2022/23–2023/24（§2）/H1 残差
断点式 D_r+BH m₁=6 按场聚类（§3）/H2 可购保守 EV+证据三分双报（§4）/
门=Parked 三件+两窗一读+判读词五支（§5）。H0 不重跑（§2 写死）。

实现层约定（原票 02/prereg 未显式钉死处=重开必要补则，逐一备案于本头；
prereg §3 已钉死者不在此列）：

1. **主键/去重**：sid；bronze 同 sid 多行按 latest-wins starters 非空
   口径（11b 回补件 INSERT OR REPLACE 语义，build_rotation_face.load_xi_face
   同款）；特征单元=(sid, side)。
2. **消费账行集**（§1）：先验池 P=silver match_detail⋈fixture_universe
   季 ∈ {2016-17..2018-19}∪{2024-25..2026-27} 全部 sid（全联赛，含安慰剂
   臂与完备性排除行——「全部行视为已触及」逐字；silver md 现状=10-23
   解析状态，2024-25 XI 计数与 H0 报告逐位一致已核）；新数据 N=corpus
   E0/E1 死区五季 2019/20–2023/24 已赛∩bronze XI 面；744=corpus 2024-25
   E0/E1 已赛 ∩ silver 无 XI ∩ bronze 现 XI（实测精确复现）；T2 审计=744
   sid 集对（现代窗无 XI 安慰剂臂∪无赛前 1x2 完备性排除行集）求交，
   **无论结果默认维持 P 池**（§1 保守裁定），只为留痕。行集身份
   digest=sorted sid 集 sha256 钉死。
3. **ROT5（票 02 主口径）**：基线=该队**同联赛**此前 5 场 XI 出场率加权
   ——出场计数降序取 11 人为基线 XI（并列 tie-break：最近出场降序、
   pid 升序，确定性）；ROT=11−|XI_cur∩基线|。「此前 5 场」链=E-70 4c
   同款（同季+逐链 ≤45 天）+PIT 完赛判据（链场 kickoff+2h ≤ 公布窗中点
   ⇒ kickoff ≤ 当场 kickoff−3h；同赛日进行中场不可观测不入）；链空/被
   边界截断=None（结构性缺失，覆盖账单列 prev_boundary_truncated，不填
   零）。ROT1=前 1 场（票 02 稳健口径，伴随臂）。
4. **KEY（票 02）**：滚动射手榜=该队该季已完赛场进球事件累计（PIT 同
   ROT5）。事件源=bronze payload.events 的 goalword 格式（「入球 X」「点球
   X」；带 (助攻: 无类型词的 2022/23 混合格式不认——换人反序变体同形，
   零误报优先）；进球者名→pid 经该场 XI∪bench 名单归一匹配（去空格；
   歧义/未匹配丢弃+计数）。**榜可信门（双 90%）**：该队该季截至中点已
   完赛场中「goalword 检出进球数==corpus 该场进球数」场占比 ≥90% 且
   累计可解析进球占 corpus 累计进球 ≥90%——不满足=该侧该季 KEY=None
   （榜不可信；实测死区段覆盖 0-5% ⇒ 全季不可判，如实落账）。top3=榜
   前三（进球降序、pid 升序）；KEY=1{top3 任一 pid ∉ XI}。
5. **GK（票 02）**：「前 5 场主力门将」识别=1 号衣启发式（XI 行无位置
   字段，1 号=门将惯例唯一可用信号；备菜单侧 ~50% 场首发无 1 号=轮换
   门将穿他号，如实降供给）——前 5 场链中穿 1 号首发 ≥3 次（过半场次）
   的众数 pid 为主力门将（并列取最近穿 1 者）；GK=1{主力 pid ∉ XI}；
   <3 次=None（无主力门将可判）。
6. **公布带**：分时代（E-70 修复件 5 同源）——死区五季全部落 −60 带
   （带中点 m=−60；公布窗=[m−30,m+30]=[−90,−30]、左邻=[m−90,m−30]=
   [−150,−90]、右邻=[m+30,−10]=[−30,−10] 窄带如实披露；T1 一手文本
   挂账，主口径照跑）。
7. **边界价（H0 口径同源）**：共识=corpus odds_change_event market='1x2'
   每书「边界前最后一条」（arg_min 于 mb≥B 的最小 mb）跨书中位（无最低
   书数门=H0 同款，逐边界书数随账披露）；JC=bronze sp_history hadList
   ≤边界时刻末笔（hadList 首笔晚于边界=该边界缺失⇒场出局）。边界集
   {−150,−90,−30,−10}（主读）∪{−270,−210,−150,−130}（伪窗=整体平移
   −120min）∪{−60}（t_dec=H2 决策时点=公布窗中点）。
8. **守卫（分时代版）**：0 < kickoff−JC 末笔 ≤ 带宽 60+30=90min；末笔
   ≥kickoff=PIT 违例弃用（E-70 同款）。
9. **残差断点式**：r(o,b)=ln j(o,b)−ln c(o,b)；逐窗 Δr=Σ_o|r(窗末)−r(窗
   始)|（三向 L1，H0 移动测度残差化）；D_r=Δr(公布)−(Δr(左邻)+Δr(右邻))/2。
10. **H1 幅度族（BH m₁=6 写死）**：{ROT5 双侧差（x=ROT5_h−ROT5_a，场级
    一行）、KEY 主侧、KEY 客侧、GK 主侧、GK 客侧（场级一行）、三层任一
    非零复合（x=1{ROT>0∨KEY∨GK}，主客侧对称入样=每场两行，聚类于场）}
    ——单变量 OLS、双侧 t（df=G−2）、SE 按场聚类三明治（校正因子
    G/(G−1)·(N−1)/(N−K)；E-41 教训②）；臂可判行=0 或 x 零方差=移出族
    不消耗 BH 自由度（E-70 先例）。方向假说（重轮换方不利）次要预注册
    只报不主判：y_dir=Δr(重侧胜格)−Δr(轻侧胜格)（公布窗内）、
    x=|ROT5_重−ROT5_轻|，ROT5 差=0 场不入。
11. **安慰剂/敏感性臂（只报不判）**：时间平移安慰剂=伪窗（整体 −120min）
    同口径 D_r 六臂；守卫误分类敏感性=逐场逆概率加权 w=1/(1−p_i)（p_i=
    分时代误分类概率，E-70 公式同源；√w 缩放加权 OLS+加权聚类三明治）。
12. **H2**：可购桶=北京墙钟开球 hour∈[18,24)（原可购面 46% 语义；凌晨场
    剔除出 H2、保留作机制对照）；可购性双报=主判面文档规则假设桶+伴随
    账 sale_statuses 实证三分（历史窗全部 unidentified 如实披露——
    sale_statuses 2026-09-13 起与死区窗零交集，E-69 修订 1 同款读数，
    不填默认）；q=共识保守界（各书 t_dec 末笔基本归一隐含概率**逐向下
    界** min_b——最不利书；伴随=共识中位基本归一）；EV=q(o*)·j(o*)−1
    （j=t_dec 末笔 JC had）；幅度臂 o*=三向 argmax EV（max≤0 不出票）、
    方向臂 o*=非重轮换方胜格（h/a 中 EV 大者；重侧=ROT5 大侧，并列不
    出票）；注额 2 元整注名义；期级税=同人同期同游戏合并（全部臂命中
    注按 sale_day 归集 tax_on_prize 逐字——05-renjiu prereg §3b 同源；
    2 元注毛奖=o×2 结构性低于 1 万免征线，税恒 0 如实披露）；结算=
    corpus 赛果三向（桥 sid 直连）。分层=|ΔROT5| D 窗三分位 Q33/Q66
    （KEY/GK 供给未达下预期差单层化=ROT5 双侧差，H1 主臂同源）；
    m₂=4 臂={Q33,Q66}×{幅度,方向}（D 窗清单钉死：臂 D 窗可出票行=0 移
    出）；判读=开球日区块 bootstrap（B=10,000，seed=20261118+1000×臂
    idx 派生，逐臂记录）CI 下界+White RC 族校正 p（中心化 max-t、同
    区块联合重抽）。
13. **供给门槛（§2）**：H1 面逐窗 ≥200；H2 面=H1 面∩可购桶 H 窗 ≥200；
    不达标=「无法识别（供给未达）」分立落账+MDE₈₀ 功效注记
    （MDE₈₀=2.8·σ_d/√n，σ_d 锚=D 窗 D_r 实测 sd）——不降门不硬凑。
14. **机器账**：三件套（报告 md+raw-output.txt+machine-ledger.json）；
    run 级 digest=五输入（corpus/bronze srct/bronze jc/研究库快照/主库
    快照）sha256+P/N/744 行集 digest+seed 表；一切数字可由机器账+种子
    复算（E-60 先例）。
15. **correctness 批修追加（2026-11-20；判词层零翻案、两窗一读不回头——
    已落账读数 JSON 零回改，全部 append-only 备案）**：①BH 分母 m>len(p)
    按「缺席臂=已剔除」约定——缺席臂不占秩、族分母 m 显式保留（m<len(p)
    =参数错误具名 ValueError；F2，防潜在索引越界）；②goalword 捕获名以
    决策词后缀（取消|确认|复审|有效|无效）结尾 ⇒ 拒绝（VAR/裁判流程行
    非射手名——F6；已落账覆盖分子含此类行高估 ~1.4-2.1×，判词方向不变，
    机器账附录注记）；③coverage 死区逐季 XI 覆盖率断言（单季 <50% 且
    兄妹季 ≥95% ⇒ fail-loud 拒跑要求谱系注记——F1；2019-20 732 场
    pre-fix partial 行〔starters=18/18、bench=0/0〕教训：本跑数当时无此
    断言，若在场会在 coverage stage 拦截，报告 §10 备案）；④逐边界共识
    书数 n_books 分位摘要入 coverage audit（F9）。

数据面全只读（corpus read_only/bronze 只读/快照 ro）；快照输入
=/tmp/rotation-face/{goalx-research-ro.db（2026-11-17 桥）,goalx-ro.db
（2026-11-18 16:53 主库，=11b 面重建同源）}。stage：selftest / coverage
（消费账+供给账）/ dev（D 窗切点+m₂+σ_d 冻结）/ read（H 窗一读，产物
存在即拒跑）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy import stats as sps

HERE = Path(__file__).resolve().parent
BACKEND_SRC = HERE.parents[4] / "apps" / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))

from goalx_backend.betting.tax import tax_on_prize  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
CORPUS_DEFAULT = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
BRONZE_SRCT_DEFAULT = Path.home() / "goalx-data" / "bronze" / "srct" / "match_detail.ndjson.gz"
BRONZE_JC_DEFAULT = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"
SILVER_MD_DEFAULT = Path.home() / "goalx-data" / "silver" / "srct" / "match_detail" / "data.parquet"
SILVER_FU_DEFAULT = Path.home() / "goalx-data" / "silver" / "srct" / "fixture_universe"
RESEARCH_DEFAULT = Path("/tmp/rotation-face/goalx-research-ro.db")
MAIN_DEFAULT = Path("/tmp/rotation-face/goalx-ro.db")
CACHE = HERE / "_cache"

GB_LEAGUES = ("英超", "英冠")
#: 两窗制（prereg §2）：D=死区前三季（新开发窗）、H=死区后两季（留出一读）
D_SEASONS = ("2019-20", "2020-21", "2021-22")
H_SEASONS = ("2022-23", "2023-24")
#: 死区五季=唯一确认性新数据 N（prereg §1）
N_SEASONS = D_SEASONS + H_SEASONS
#: 先验池 P 季（silver 宇宙，全联赛；prereg §1）
P_SEASONS = ("2016-17", "2017-18", "2018-19", "2024-25", "2025-26", "2026-27")
MODERN_SEASONS = ("2024-25", "2025-26", "2026-27")
#: 边界（kickoff 前分钟；−60 带死区五季）
BOUNDARY_MIN = (270, 210, 150, 130, 90, 60, 30, 10)
T_DEC_MIN = 60  # 公布窗中点=−60min（H2 决策时点）
#: 主读三窗（公布窗 [−90,−30]、左邻 [−150,−90]、右邻 [−30,−10]）
WINDOWS_MAIN = ((150, 90), (90, 30), (30, 10))
#: 伪窗=主读三窗整体平移 −120min（安慰剂臂）
WINDOWS_PLACEBO = ((270, 210), (210, 150), (150, 130))
#: prev-XI/ROT 链边界（E-70 4c 同款）
PREV_MAX_GAP_DAYS = 45
#: PIT 完赛窗：链场 kickoff+2h ≤ 公布中点 ⇒ kickoff ≤ 当场−3h
FINISHED_LEAD_MIN = 180
#: 守卫带宽（−60 带+30）
GUARD_MAX_MIN = 90
#: 可购桶（北京墙钟开球时点）
PURCH_HOUR_LO, PURCH_HOUR_HI = 18, 24
#: XI 公布带分时代中心（E-70 修复件 5 同源）
XI_ANNOUNCE_75_MIN_SEASON: dict[str, str] = {"英超": "2024-25", "英冠": "2025-26"}
XI_BAND_JITTER_MIN = 30
#: H2 bootstrap
BOOT_B = 10_000
SEED_BASE = 20261118
#: H1/H2 供给门槛（prereg §2）
ENTRY_THRESHOLD = 200
#: MDE₈₀ 系数（双侧 5%、80% 功效：z_.975+z_.80=1.96+0.84）
MDE80_K = 2.8
#: BH 族规模（prereg §3 写死）
M1_FAMILY = 6
ALPHA = 0.05
#: 死区逐季 XI 覆盖率断言阈（correctness F1）：单季 <50% 且兄妹季全 ≥95%
#: =谱系缺口形态（2019-20 732 场 pre-fix partial 行教训）⇒ fail-loud
XI_COVER_FLOOR = 0.50
XI_COVER_SIBLING_MIN = 0.95

OUT_COVERAGE = HERE / "e15-coverage.json"
OUT_DEV = HERE / "e15-dev-frozen.json"
OUT_READINGS = HERE / "e15-readings.json"
OUT_RAW = HERE / "e15-raw-output.txt"

ARMS_MAIN = ("ROT5双侧差", "KEY主侧", "KEY客侧", "GK主侧", "GK客侧", "三层复合")


# --------------------------------------------------------------- 纪录


@dataclass(frozen=True)
class XiSide:
    """一侧首发（pid 集+号码表+名字表；GK/KEY 件）。"""

    pids: frozenset[str]
    num_by_pid: dict[str, str]
    name_by_pid: dict[str, str]


@dataclass(frozen=True)
class XiRow:
    """一场 XI 事实行（latest-wins 11+11）。"""

    sid: str
    home: XiSide
    away: XiSide
    events: tuple[str, ...]


@dataclass(frozen=True)
class AdjEntry:
    """同联赛邻场索引行。"""

    kickoff_ms: int
    sid: str
    side: str
    season: str


@dataclass
class SideFeature:
    """一侧三层特征（None=不可判/供给缺）。"""

    rot5: int | None = None
    rot1: int | None = None
    key: int | None = None
    gk: int | None = None
    truncated: bool = False


@dataclass
class FaceRow:
    """H1/H2 面一场行。"""

    sid: str
    league: str
    season: str
    window: str  # D | H
    kickoff_ms: int
    guard_min: float
    purchasable: bool
    outcome: int  # 0=h 1=d 2=a
    home: str
    away: str
    sf_h: SideFeature
    sf_a: SideFeature
    guard_ok: bool  # 守卫合格=H1/H2 主面成员；False=机制对照臂（凌晨场为主）
    d_r: float | None
    d_r_placebo: float | None
    dir_y: float | None  # 方向臂 y（重侧−轻侧胜格残差变动，公布窗内）
    dir_x: float | None  # 方向臂 x（|ROT5_重−ROT5_轻|）
    ipw_w: float | None  # 逆概率权重（守卫误分类敏感性臂；p≥0.99=None 剔除）
    jc_dec: tuple[float, float, float] | None = None  # t_dec 末笔 JC had
    q_cons: tuple[float, float, float] | None = None  # 逐向下界（主口径）
    q_med: tuple[float, float, float] | None = None  # 中位基本归一（伴随）
    sale_day: str = ""


def fold_team_name(name: str) -> str:
    """(中) 中立场标记剥除（brf 同款）。"""
    return name[: -len("(中)")] if name.endswith("(中)") else name


def norm_name(name: str) -> str:
    """KEY 名字归一（去全/半角空格）。"""
    return (name or "").replace(" ", "").replace("　", "").strip()


def to_ms(dt: Any) -> int:
    """aware/naive datetime → epoch ms（naive 视作北京墙钟）。"""
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BEIJING)
        return int(dt.timestamp() * 1000)
    return int(dt)


# --------------------------------------------------------------- 消费账行集（§1）


def sid_set_digest(sids: set[str]) -> str:
    """行集身份 digest（sorted sid 换行 join 的 sha256）。"""
    return hashlib.sha256("\n".join(sorted(sids)).encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def input_digests(args: argparse.Namespace) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for attr, label in (
        ("corpus", "corpus"),
        ("bronze_srct", "bronze-srct"),
        ("bronze_jc", "bronze-jc"),
        ("research", "research-snapshot"),
        ("main", "main-snapshot"),
    ):
        p = Path(getattr(args, attr))
        out[label] = {
            "path": str(p),
            "size_bytes": p.stat().st_size,
            "sha256": sha256_file(p),
        }
    return out


def load_consumption_sets(
    corpus: Path, silver_md: Path, silver_fu: Path, xi: dict[str, XiRow]
) -> dict[str, Any]:
    """P 池/N 集/744 构造+T2 审计（prereg §1；消费账先行件）。"""
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        """
        SELECT sid, league, season, kickoff, home, away, home_goals, away_goals
        FROM match_features
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND admin_excluded = false AND kickoff IS NOT NULL
          AND league IN ('英超','英冠') AND season BETWEEN '2019-20' AND '2024-25'
        """
    ).fetchall()
    con.close()
    dead: dict[str, tuple[str, str, int, str, str, int]] = {}
    for sid, lg, se, ko, h, a, hg, ag in rows:
        dead[str(sid)] = (
            str(se),
            str(lg),
            to_ms(ko),
            str(h),
            str(a),
            (0 if int(hg) > int(ag) else 1 if int(hg) == int(ag) else 2),
        )
    n_set = {sid for sid in dead if dead[sid][0] in N_SEASONS and sid in xi}
    sid_2425 = {sid for sid in dead if dead[sid][0] == "2024-25"}

    con = duckdb.connect()
    p_rows = con.execute(
        f"""
        SELECT m.sid, f.season,
               CASE WHEN m.home_starters=11 AND m.away_starters=11 THEN 1 ELSE 0 END
        FROM read_parquet('{silver_md}') m
        JOIN read_parquet('{silver_fu}/**/*.parquet', hive_partitioning=true) f USING(sid)
        WHERE f.season IN ('2016-17','2017-18','2018-19','2024-25','2025-26','2026-27')
        """
    ).fetchall()
    con.close()
    p_set = {str(r[0]) for r in p_rows}
    silver_modern_noxi = {str(r[0]) for r in p_rows if r[1] in MODERN_SEASONS and r[2] == 0}

    # 744：2024-25 E0/E1 已赛 ∩ silver 无 XI（10-23 解析状态）∩ bronze 现 XI
    rec744 = sid_2425 & silver_modern_noxi & set(xi)
    # T2 审计（h0_breakpoint 完备性判据同口径）：无赛前 1x2 轨迹行集
    con = duckdb.connect(str(corpus), read_only=True)
    excl = con.execute(
        """
        SELECT DISTINCT e.sid FROM odds_change_event e
        JOIN match_features m ON e.sid = m.sid
        WHERE e.market='1x2' AND e.published_at < e.kickoff
          AND m.league IN ('英超','英冠') AND m.season BETWEEN '2019-20' AND '2024-25'
        """
    ).fetchall()
    con.close()
    with_1x2 = {str(r[0]) for r in excl}
    t2_excluded_2425 = {s for s in sid_2425 if s not in with_1x2}
    t2_union = silver_modern_noxi | t2_excluded_2425
    t2_hit = rec744 & t2_union
    return {
        "prior_pool_P": {
            "seasons": list(P_SEASONS),
            "n_sids": len(p_set),
            "digest": sid_set_digest(p_set),
            "note": "全联赛 silver 宇宙（含安慰剂臂与完备性排除行）——旧读数消费面（§1）",
        },
        "new_data_N": {
            "seasons": list(N_SEASONS),
            "domain": "E0/E1",
            "n_sids": len(n_set),
            "digest": sid_set_digest(n_set),
            "per_season": dict(sorted(Counter(dead[s][0] for s in n_set).items())),
        },
        "recovered_744": {
            "definition": "corpus 2024-25 E0/E1 已赛 ∩ silver 无 XI ∩ bronze 现 XI",
            "n_sids": len(rec744),
            "digest": sid_set_digest(rec744),
            "disposition": "保守入先验池 P（§9 冻结 1）",
        },
        "t2_audit": {
            "modern_placebo_noxi_n": len(silver_modern_noxi),
            "excluded_2425_no_1x2_n": len(t2_excluded_2425),
            "intersect_with_744": len(t2_hit),
            "rule": "prereg §8 T2：无论交集结果默认维持 P 池（审计只为留痕）",
        },
        "_n_set": n_set,
        "_dead": dead,
        "_rec744": rec744,
    }


# --------------------------------------------------------------- XI 面装载


def load_xi_face(bronze: Path) -> dict[str, XiRow]:
    """bronze srct → sid→XiRow（latest-wins 11+11；缓存 JSON）。"""
    CACHE.mkdir(exist_ok=True)
    cache = CACHE / f"xi_face_e15_{bronze.stat().st_size}.json"
    if cache.exists():
        raw = json.loads(cache.read_text(encoding="utf-8"))
        return {
            sid: XiRow(
                sid=sid,
                home=XiSide(
                    pids=frozenset(r["h"]["pids"]),
                    num_by_pid=r["h"]["num"],
                    name_by_pid=r["h"]["name"],
                ),
                away=XiSide(
                    pids=frozenset(r["a"]["pids"]),
                    num_by_pid=r["a"]["num"],
                    name_by_pid=r["a"]["name"],
                ),
                events=tuple(r["ev"]),
            )
            for sid, r in raw.items()
        }
    rows: dict[str, XiRow] = {}
    with gzip.open(bronze, "rt") as fh:
        for line in fh:
            rec = json.loads(line)
            payload = rec.get("payload") or {}
            lu = payload.get("lineup") or {}
            hs, as_ = lu.get("home_starters") or [], lu.get("away_starters") or []
            if len(hs) != 11 or len(as_) != 11:
                continue

            def _side(sq: list[dict[str, Any]]) -> XiSide:
                return XiSide(
                    pids=frozenset(str(p["pid"]) for p in sq if p.get("pid")),
                    num_by_pid={
                        str(p["pid"]): str(p.get("num") or "") for p in sq if p.get("pid")
                    },
                    name_by_pid={
                        str(p["pid"]): str(p.get("name") or "") for p in sq if p.get("pid")
                    },
                )

            ev = payload.get("events") or []
            rows[str(rec.get("sid"))] = XiRow(
                sid=str(rec.get("sid")),
                home=_side(hs),
                away=_side(as_),
                events=tuple(e for e in ev if isinstance(e, str)),
            )
    cache.write_text(
        json.dumps(
            {
                sid: {
                    "h": {
                        "pids": sorted(r.home.pids),
                        "num": r.home.num_by_pid,
                        "name": r.home.name_by_pid,
                    },
                    "a": {
                        "pids": sorted(r.away.pids),
                        "num": r.away.num_by_pid,
                        "name": r.away.name_by_pid,
                    },
                    "ev": list(r.events),
                }
                for sid, r in rows.items()
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return rows


# --------------------------------------------------------------- 特征三层（§3）


def xi_band_low_high(league: str, season: str) -> tuple[float, float]:
    """分时代公布带 (low, high)（E-70 修复件 5 同源）。"""
    center = 75.0 if season >= XI_ANNOUNCE_75_MIN_SEASON.get(league, "\uffff") else 60.0
    return (center - XI_BAND_JITTER_MIN, center + XI_BAND_JITTER_MIN)


def xi_misclass_prob(guard_min_value: float, league: str, season: str) -> float:
    """P(XI 公布晚于末笔|守卫合格)（IPW 敏感性臂输入；E-70 公式同源）。"""
    low, high = xi_band_low_high(league, season)
    if guard_min_value <= low:
        return 0.0
    return min(1.0, (guard_min_value - low) / (high - low))


def prior_links(
    stream_keys: list[tuple[int, str]],
    stream: list[AdjEntry],
    pos: int,
    season: str,
    kickoff_ms: int,
    xi: dict[str, XiRow],
    *,
    need: int = 5,
) -> tuple[list[AdjEntry], bool]:
    """同联赛近 need 场链（E-70 4c：同季+逐链 ≤45 天；PIT 完赛 ≤kickoff−3h）。

    返回 (纳入链（近→远），truncated)；链场必须 XI 在库（XI 在场相邻场
    语义）。stream_keys=预计算 (kickoff_ms, sid) 列表（bisect 用）。
    """
    links: list[AdjEntry] = []
    truncated = False
    gap_ms = PREV_MAX_GAP_DAYS * 86_400_000
    anchor_ms = kickoff_ms
    for e in reversed(stream[:pos]):
        if kickoff_ms - e.kickoff_ms < FINISHED_LEAD_MIN * 60_000:
            continue  # 同赛日进行中/未及完赛窗——PIT 不可观测，跳过不置截断
        if e.season != season:
            truncated = truncated or not links
            break  # 更早只会更跨季
        if anchor_ms - e.kickoff_ms > gap_ms:
            if not links:
                truncated = True
            break
        if e.sid not in xi:
            continue
        links.append(e)
        anchor_ms = e.kickoff_ms
        if len(links) >= need:
            break
    return links, truncated


def rot_value(cur: frozenset[str], links: list[AdjEntry], xi: dict[str, XiRow]) -> int | None:
    """ROT（出场率加权基线 XI；ROT5=5 场链、ROT1=截到 1 场，共用件）。

    基线=出场计数降序取 11（并列：最近出场降序、pid 升序）；ROT=11−|∩|。
    """
    if not links:
        return None
    counts: dict[str, int] = {}
    last_seen: dict[str, int] = {}
    for rank, e in enumerate(links):  # 近→远；rank 小=更近
        side = xi[e.sid].home if e.side == "home" else xi[e.sid].away
        for pid in side.pids:
            counts[pid] = counts.get(pid, 0) + 1
            last_seen.setdefault(pid, -rank)
    baseline = sorted(counts, key=lambda p: (-counts[p], -last_seen.get(p, 0), p))[:11]
    return 11 - len(cur & frozenset(baseline))


def gk_value(cur: frozenset[str], links: list[AdjEntry], xi: dict[str, XiRow]) -> int | None:
    """GK=1 号衣众数启发式（头注 5）：链中穿 1 号 ≥3 次的众数 pid；<3 次=None。"""
    if not links:
        return None
    wear: Counter[str] = Counter()
    last_worn: dict[str, int] = {}
    for rank, e in enumerate(links):
        side = xi[e.sid].home if e.side == "home" else xi[e.sid].away
        for pid, num in side.num_by_pid.items():
            if num == "1":
                wear[pid] += 1
                last_worn.setdefault(pid, -rank)
    if not wear:
        return None
    main_gk = sorted(wear, key=lambda p: (-wear[p], -last_worn.get(p, 0), p))[0]
    if wear[main_gk] < 3:
        return None
    return int(main_gk not in cur)


GOAL_RE = re.compile(r"(?:入球|点球)\s*([^(:：]+?)(?=\s*(?:\(.*|$))")
#: goalword 决策词后缀（correctness F6）：「入球取消」「入球复审」等 VAR/裁判
#: 流程行的捕获名以这些词结尾（含整词=决策行）——非射手名，拒绝入覆盖分子
#: 与射手榜（零误报优先；已落账覆盖分子含此类行高估 ~1.4-2.1×，判词不变）
GOAL_DECISION_SUFFIXES = ("取消", "确认", "复审", "有效", "无效")


def _rejects_decision_word(name: str) -> bool:
    """捕获名以决策词结尾 ⇒ 判为 VAR/裁判流程行非射手名（correctness F6）。"""
    return any(name.endswith(w) for w in GOAL_DECISION_SUFFIXES)


def parse_goal_scorers(events: tuple[str, ...]) -> list[str]:
    """goalword 格式进球射手名（「入球 X」「点球 X」；混合格式不认——头注 4；
    决策词后缀行拒绝——头注 15②/correctness F6）。"""
    out: list[str] = []
    for e in events:
        m = GOAL_RE.search(e)
        if not m:
            continue
        name = m.group(1).strip()
        if name and not _rejects_decision_word(name):
            out.append(name)
    return out


class ScorerBoard:
    """季×队滚动射手榜（PIT 前缀查询）+榜可信门（双 90%）。"""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    def add_match(
        self,
        season: str,
        team: str,
        kickoff_ms: int,
        sid: str,
        goals_by_pid: dict[str, int],
        corpus_goals: int,
    ) -> None:
        self.entries[(season, fold_team_name(team))].append(
            {
                "kickoff_ms": kickoff_ms,
                "sid": sid,
                "goals": goals_by_pid,
                "parsed_n": sum(goals_by_pid.values()),
                "corpus_n": corpus_goals,
            }
        )

    def finalize(self) -> None:
        for lst in self.entries.values():
            lst.sort(key=lambda r: (r["kickoff_ms"], r["sid"]))
        self._keys = {
            k: [r["kickoff_ms"] for r in lst] for k, lst in self.entries.items()
        }

    def credible_top3(
        self, season: str, team: str, cutoff_ms: int
    ) -> tuple[tuple[str, ...], bool] | None:
        """截至 cutoff 的榜可信 top3 pid（None=榜不可信；((),False)=榜空）。"""
        key = (season, fold_team_name(team))
        lst = self.entries.get(key)
        if not lst:
            return None
        idx = bisect_left(self._keys[key], cutoff_ms)
        head = lst[:idx]
        if not head:
            return ((), False)
        n_match = sum(1 for r in head if r["parsed_n"] == r["corpus_n"])
        parsed = sum(r["parsed_n"] for r in head)
        corpus = sum(r["corpus_n"] for r in head)
        if n_match / len(head) < 0.90 or (corpus > 0 and parsed / corpus < 0.90):
            return None
        totals: Counter[str] = Counter()
        for r in head:
            totals.update(r["goals"])
        return (tuple(sorted(totals, key=lambda p: (-totals[p], p))[:3]), True)

    _keys: dict[tuple[str, str], list[int]]


def key_value(cur: frozenset[str], top3: tuple[str, ...]) -> int | None:
    """KEY=1{榜 top3 任一 pid ∉ XI}（榜空=结构性无射手数据=None）。"""
    if not top3:
        return None
    return int(any(p not in cur for p in top3))


# --------------------------------------------------------------- 价格面（§3）


def load_jc_had_series(bronze: Path) -> dict[str, list[tuple[int, tuple[float, float, float]]]]:
    """bronze jc → jc_match_id → hadList 时间序（latest-wins per match；isCancel 跳过）。"""
    CACHE.mkdir(exist_ok=True)
    cache = CACHE / f"jc_had_series_{bronze.stat().st_size}.json"
    if cache.exists():
        raw = json.loads(cache.read_text(encoding="utf-8"))
        return {mid: [(int(t), tuple(odds)) for t, odds in lst] for mid, lst in raw.items()}
    latest: dict[str, Any] = {}
    with gzip.open(bronze, "rt") as fh:
        for line in fh:
            rec = json.loads(line)
            payload = rec.get("payload") or {}
            if payload.get("isCancel"):
                continue
            latest[str(rec["sid"])] = payload
    out: dict[str, list[tuple[int, tuple[float, float, float]]]] = {}
    for mid, payload in latest.items():
        had = (payload.get("oddsHistory") or {}).get("hadList") or []
        series: list[tuple[int, tuple[float, float, float]]] = []
        for tick in had:
            try:
                t_ms = to_ms(
                    datetime.strptime(
                        f"{tick['updateDate']} {tick['updateTime']}", "%Y-%m-%d %H:%M:%S"
                    )
                )
                odds = (float(tick["h"]), float(tick["d"]), float(tick["a"]))
            except (KeyError, TypeError, ValueError):
                continue
            if min(odds) <= 1.0:
                continue
            series.append((t_ms, odds))
        if series:
            series.sort(key=lambda x: x[0])
            out[mid] = series
    cache.write_text(
        json.dumps(
            {mid: [[t, list(o)] for t, o in lst] for mid, lst in out.items()},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return out


def jc_price_at(
    series: list[tuple[int, tuple[float, float, float]]], t_ms: int
) -> tuple[float, float, float] | None:
    """≤t_ms 末笔 had 三向（首笔晚于 t=缺失）。"""
    i = bisect_left([t for t, _o in series], t_ms + 1) - 1
    if i < 0:
        return None
    return series[i][1]


def _basic_norm(odds: tuple[float, ...]) -> tuple[float, ...]:
    inv = [1.0 / o for o in odds]
    s = sum(inv)
    return tuple(v / s for v in inv)  # type: ignore[return-value]


def _min_norm_probs(odds_list: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    """逐向下界（最不利书）：min_b p̂_b(o)（基本归一隐含概率）。"""
    normed = [_basic_norm(o) for o in odds_list]
    return tuple(min(n[i] for n in normed) for i in range(3))  # type: ignore[return-value]


def load_consensus_boundaries(corpus: Path, sids: list[str]) -> dict[str, dict[str, Any]]:
    """corpus 1x2 → sid → {边界: {median, n_books, min_norm, med_norm}}。

    边界价=每书「边界前最后一条」（arg_min 于 mb≥B 的最小 mb，H0 口径）。
    """
    CACHE.mkdir(exist_ok=True)
    tag = hashlib.sha256(",".join(sorted(sids)).encode()).hexdigest()[:16]
    cache = CACHE / f"e15_cons_bounds_{tag}_{corpus.stat().st_size}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    con = duckdb.connect(str(corpus), read_only=True)
    con.execute("CREATE TEMP TABLE want_sids(sid VARCHAR)")
    con.executemany("INSERT INTO want_sids VALUES (?)", [(s,) for s in sids])
    selects = ",\n       ".join(
        f"arg_min(odds_{o}, CASE WHEN mb>={b} THEN mb END) AS {o}{b}"
        for b in BOUNDARY_MIN
        for o in ("home", "draw", "away")
    )
    rows = con.execute(
        f"""
        WITH ev AS (
          SELECT e.sid, e.bookmaker_id,
                 date_diff('second', e.published_at, e.kickoff)/60.0 mb,
                 e.odds_home, e.odds_draw, e.odds_away
          FROM odds_change_event e JOIN want_sids w ON e.sid = w.sid
          WHERE e.market='1x2' AND e.published_at < e.kickoff
            AND e.odds_home > 1.0 AND e.odds_draw > 1.0 AND e.odds_away > 1.0
        )
        SELECT sid, bookmaker_id, {selects}
        FROM ev GROUP BY sid, bookmaker_id
        """
    ).fetchall()
    con.close()
    per_sid_book: dict[str, list[dict[str, tuple[float, float, float]]]] = defaultdict(list)
    for row in rows:
        bounds: dict[str, tuple[float, float, float]] = {}
        for i_b, b in enumerate(BOUNDARY_MIN):
            h, d, a = row[2 + 3 * i_b], row[3 + 3 * i_b], row[4 + 3 * i_b]
            if h is not None and d is not None and a is not None:
                bounds[str(b)] = (float(h), float(d), float(a))
        if bounds:
            per_sid_book[str(row[0])].append(bounds)
    out: dict[str, dict[str, Any]] = {}
    for sid, books in per_sid_book.items():
        b_entry: dict[str, Any] = {}
        for b in BOUNDARY_MIN:
            key = str(b)
            odds_list = [bk[key] for bk in books if key in bk]
            if not odds_list:
                continue
            med = tuple(float(np.median([o[i] for o in odds_list])) for i in range(3))
            b_entry[key] = {
                "median": med,
                "n_books": len(odds_list),
                "min_norm": _min_norm_probs(odds_list),
                "med_norm": _basic_norm(med),  # type: ignore[arg-type]
            }
        if b_entry:
            out[sid] = b_entry
    cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def load_bridge(research: str | Path) -> dict[str, str]:
    """桥 tier1/2/4 linked（E0/E1）→ sid→jc_match_id（brf 同款）。"""
    con = sqlite3.connect(f"file:{research}?mode=ro", uri=True)
    rows = con.execute(
        """
        SELECT sid, jc_match_id FROM jc_srct_identity
        WHERE status='linked' AND tier IN ('tier1','tier2','tier4')
          AND league_srct IN ('英超','英冠')
        """
    ).fetchall()
    con.close()
    return {str(sid): str(jc) for sid, jc in rows if sid is not None}


# --------------------------------------------------------------- 残差断点式（§3）


def window_delta_r(
    j: dict[int, tuple[float, float, float] | None],
    c: dict[int, tuple[float, float, float] | None],
    w_start: int,
    w_end: int,
) -> float | None:
    """单窗三向 L1 残差变幅（边界键=提前分钟；任侧缺/None=None）。"""
    if j.get(w_start) is None or j.get(w_end) is None or c.get(w_start) is None or c.get(w_end) is None:
        return None
    return float(
        sum(
            abs(
                (math.log(j[w_end][i]) - math.log(c[w_end][i]))
                - (math.log(j[w_start][i]) - math.log(c[w_start][i]))
            )
            for i in range(3)
        )
    )


def compute_d_r(
    j_bounds: dict[int, tuple[float, float, float] | None],
    c_bounds: dict[int, tuple[float, float, float] | None],
    windows: tuple[tuple[int, int], ...],
) -> float | None:
    """D_r=公布窗 Δr−两邻窗均值（windows 序=(左邻,公布,右邻)；缺任边界=None）。"""
    deltas = [window_delta_r(j_bounds, c_bounds, s, e) for s, e in windows]
    if any(d is None for d in deltas):
        return None
    left, pub, right = (d for d in deltas if d is not None)
    return pub - (left + right) / 2.0


# --------------------------------------------------------------- 统计件


def ols_cluster(
    y: np.ndarray, x: np.ndarray, groups: np.ndarray
) -> dict[str, Any]:
    """单变量 OLS+场聚类三明治 SE+双侧 t（df=G−2；斜率 MDE₈₀ 附注）。"""
    n = len(y)
    if n < 3:
        return {"n": n, "slope": None, "se": None, "t": None, "p": None, "df": None}
    xm, ym = float(np.mean(x)), float(np.mean(y))
    sxx = float(np.sum((x - xm) ** 2))
    if sxx <= 0:
        return {"n": n, "slope": None, "se": None, "t": None, "p": None, "df": None,
                "note": "x 零方差——移出 BH 族"}
    slope = float(np.sum((x - xm) * (y - ym)) / sxx)
    intercept = ym - slope * xm
    resid = y - (intercept + slope * x)
    xg = np.column_stack([np.ones(n), x])
    xtx_inv = np.linalg.inv(xg.T @ xg)
    meat = np.zeros((2, 2))
    uniq = np.unique(groups)
    for g in uniq:
        mask = groups == g
        xg_s, ug = xg[mask], resid[mask].reshape(-1, 1)
        meat += xg_s.T @ ug @ ug.T @ xg_s
    n_clusters = int(len(uniq))
    if n_clusters < 3:
        return {"n": n, "slope": slope, "se": None, "t": None, "p": None, "df": None,
                "note": "聚类数 <3——SE 不可估"}
    corr = n_clusters / (n_clusters - 1) * (n - 1) / (n - 2)
    vcov = xtx_inv @ meat @ xtx_inv * corr
    se = float(math.sqrt(max(vcov[1, 1], 0.0)))
    if se <= 0:
        return {"n": n, "slope": slope, "se": 0.0, "t": None, "p": None,
                "df": n_clusters - 2, "note": "se=0（完全拟合退化）"}
    t_stat = slope / se
    df = n_clusters - 2
    p = float(2 * sps.t.sf(abs(t_stat), df))
    return {
        "n": int(n), "slope": slope, "se": se, "t": float(t_stat), "p": p, "df": int(df),
        "slope_mde80": MDE80_K * se,
    }


def bh_adjust(pvals: dict[str, float], m: int | None = None) -> dict[str, float]:
    """BH step-up（E-70 rra 同款实现，族分母显式；correctness F2 约定）。

    **缺席臂=已剔除约定**：m 为显式族分母，可大于在场 p 数（m>len(pvals)
    合法——缺席臂不占秩、只在场 p 参与排序，分母仍按声明族规模 m 放大；
    E-15 落账读数的 m₁=6 写死、臂级供给剔除 3 ⇒ 有效 m=3=len(pvals) 未触
    发旧实现的索引越界路径，本修复为防未来组合错位）。m<len(pvals)=参数
    错误，具名 ValueError。
    """
    m = m or len(pvals)
    if m < len(pvals):
        raise ValueError(
            f"bh_adjust: 族分母 m={m} < 在场 p 数 {len(pvals)}——参数错误"
            "（m 应=写死族规模或省略；缺席臂=已剔除不占秩）"
        )
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(len(items) - 1, -1, -1):
        key, p = items[i]
        running = min(running, p * m / (i + 1), 1.0)
        adj[key] = running
    return adj


def block_bootstrap_ci(
    values: np.ndarray, days: np.ndarray, seed: int, b_reps: int = BOOT_B
) -> dict[str, Any]:
    """开球日区块 bootstrap 均值 CI（判读对象，prereg §4）。"""
    uniq_days = np.unique(days)
    by_day = {d: values[days == d] for d in uniq_days}
    day_means = np.array([by_day[d].mean() for d in uniq_days])
    day_cnt = np.array([len(by_day[d]) for d in uniq_days])
    rng = np.random.default_rng(seed)
    n_days = len(uniq_days)
    stats = np.empty(b_reps)
    for b in range(b_reps):
        idx = rng.integers(0, n_days, n_days)
        stats[b] = float(np.sum(day_means[idx] * day_cnt[idx]) / np.sum(day_cnt[idx]))
    return {
        "mean": float(np.mean(values)),
        "ci_lo": float(np.quantile(stats, 0.025)),
        "ci_hi": float(np.quantile(stats, 0.975)),
        "n": int(len(values)),
        "n_blocks": int(n_days),
        "seed": seed,
        "b": b_reps,
    }


def white_rc(
    arm_values: dict[str, np.ndarray], arm_days: dict[str, np.ndarray], seed: int, b_reps: int
) -> dict[str, Any]:
    """White Reality Check（中心化 max-t，开球日区块联合重抽）。

    T_k=√n_k·V̄_k/σ̂_k；Z_k^b=√n_k^b(V̄_k^b−V̄_k)/σ̂_k^b；对每臂报 stepwise
    RC p：第一名（max T_k）p=share(max_j Z_j^b ≥ 0)、其后臂单调不降
    （本实现单步版：p_k=share(max_j Z_j^b ≥ T_k−max_j T_j)，对第一名退化
    为标准 RC）——备案为 White RC 的 stepdown 单步近似。
    """
    names = sorted(arm_values)
    obs_v = {k: float(np.mean(arm_values[k])) for k in names}

    def _t(vals: np.ndarray, center: float) -> float:
        sd = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0
        if sd <= 0:
            return 0.0
        return math.sqrt(len(vals)) * (float(np.mean(vals)) - center) / sd

    obs_t = {k: _t(arm_values[k], 0.0) for k in names}
    all_days = sorted({float(d) for k in names for d in np.unique(arm_days[k])})
    by_arm_day: dict[str, dict[float, np.ndarray]] = {}
    for k in names:
        m: dict[float, list[float]] = defaultdict(list)
        for v, d in zip(arm_values[k], arm_days[k]):
            m[float(d)].append(float(v))
        by_arm_day[k] = {d: np.array(vs) for d, vs in m.items()}
    rng = np.random.default_rng(seed)
    n_days = len(all_days)
    best = max(names, key=lambda k: obs_t[k])
    exceeds: dict[str, int] = {k: 0 for k in names}
    for _b in range(b_reps):
        picked = [all_days[i] for i in rng.integers(0, n_days, n_days)]
        boot_t: dict[str, float] = {}
        for k in names:
            segs = [by_arm_day[k][d] for d in picked if d in by_arm_day[k]]
            vals = np.concatenate(segs) if segs else np.array([0.0])
            boot_t[k] = _t(vals, obs_v[k])
        mx = max(boot_t.values())
        for k in names:
            if mx - boot_t[k] >= obs_t[k] - obs_t[best]:
                exceeds[k] += 1
    return {
        "obs_mean": obs_v,
        "obs_t": obs_t,
        "p_rc": {k: exceeds[k] / b_reps for k in names},
        "seed": seed,
        "b": b_reps,
        "note": "White RC 中心化 max-t（开球日区块联合重抽；stepdown 单步近似，第一名=标准 RC）",
    }


# --------------------------------------------------------------- 面装配


_XI: dict[str, XiRow] = {}
_DEAD_META: dict[str, tuple[str, str, int, str, str, int]] = {}
_CORPUS_GOALS: dict[str, tuple[int, int]] = {}


def build_scorer_board() -> tuple[ScorerBoard, dict[str, int]]:
    """死区五季+2024-25 E0/E1 XI 场进球解析→榜（榜门=头注 4 双 90%）。"""
    board = ScorerBoard()
    unmatched = 0
    for sid, x in _XI.items():
        meta = _DEAD_META.get(sid)
        if meta is None:
            continue
        season, _lg, kickoff_ms, home, away, _oc = meta
        scorers = parse_goal_scorers(x.events)
        name_to_pid: dict[str, list[str]] = defaultdict(list)
        for side in (x.home, x.away):
            for pid, nm in side.name_by_pid.items():
                if nm:
                    name_to_pid[norm_name(nm)].append(pid)
        goals_by_pid: dict[str, int] = {}
        for name in scorers:
            cands = name_to_pid.get(norm_name(name), [])
            if len(cands) != 1:
                unmatched += 1
                continue
            goals_by_pid[cands[0]] = goals_by_pid.get(cands[0], 0) + 1
        con_g = _CORPUS_GOALS.get(sid)
        if con_g is None:
            continue
        board.add_match(season, home, kickoff_ms, sid, goals_by_pid, con_g[0])
        board.add_match(season, away, kickoff_ms, sid, goals_by_pid, con_g[1])
    board.finalize()
    return board, {"scorer_unmatched_or_ambiguous": unmatched}


def assemble_face(
    args: argparse.Namespace, digests: dict[str, dict[str, Any]], say: Any
) -> tuple[dict[str, list[FaceRow]], dict[str, Any]]:
    """消费账+特征+价格面装配（coverage/dev/read 共用；边界价缓存）。"""
    consumption = load_consumption_sets(
        Path(args.corpus), Path(args.silver_md), Path(args.silver_fu), _XI
    )
    global _DEAD_META
    _DEAD_META = consumption["_dead"]
    n_set = consumption["_n_set"]
    say(
        f"[consumption] P={consumption['prior_pool_P']['n_sids']} sid"
        f" N={consumption['new_data_N']['n_sids']}（{consumption['new_data_N']['per_season']}）"
        f" 744={consumption['recovered_744']['n_sids']}"
        f" T2 交集={consumption['t2_audit']['intersect_with_744']}"
    )
    con = duckdb.connect(str(args.corpus), read_only=True)
    for sid, hg, ag in con.execute(
        """
        SELECT sid, home_goals, away_goals FROM match_features
        WHERE league IN ('英超','英冠') AND season BETWEEN '2019-20' AND '2024-25'
          AND home_goals IS NOT NULL AND admin_excluded=false
        """
    ).fetchall():
        _CORPUS_GOALS[str(sid)] = (int(hg), int(ag))
    con.close()

    board, scorer_counts = build_scorer_board()
    say(f"[scorers] 榜构造：unmatched/ambiguous={scorer_counts['scorer_unmatched_or_ambiguous']}")

    con = duckdb.connect(str(args.corpus), read_only=True)
    sched_rows = con.execute(
        """
        SELECT sid, league, season, kickoff, home, away FROM match_features
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND admin_excluded = false AND kickoff IS NOT NULL
          AND league IN ('英超','英冠') AND season BETWEEN '2019-20' AND '2024-25'
        ORDER BY kickoff, sid
        """
    ).fetchall()
    con.close()
    team_stream: dict[tuple[str, str], list[AdjEntry]] = defaultdict(list)
    for sid, lg, se, ko, h, a in sched_rows:
        if str(sid) not in _DEAD_META:
            continue
        _se, lg2, ms, home, away, _oc = _DEAD_META[str(sid)]
        team_stream[(str(lg), fold_team_name(home))].append(
            AdjEntry(ms, str(sid), "home", str(se))
        )
        team_stream[(str(lg), fold_team_name(away))].append(
            AdjEntry(ms, str(sid), "away", str(se))
        )
    stream_keys: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for key, lst in team_stream.items():
        lst.sort(key=lambda e: (e.kickoff_ms, e.sid))
        stream_keys[key] = [(e.kickoff_ms, e.sid) for e in lst]

    bridge = load_bridge(args.research)
    jc_series = load_jc_had_series(Path(args.bronze_jc))
    cons = load_consensus_boundaries(Path(args.corpus), sorted(n_set))

    rows_by_window: dict[str, list[FaceRow]] = {"D": [], "H": []}
    supply: dict[str, Counter] = defaultdict(Counter)
    for sid in sorted(n_set, key=lambda s: (_DEAD_META[s][2], s)):
        season, league, kickoff_ms, home, away, outcome = _DEAD_META[sid]
        window = "D" if season in D_SEASONS else "H"
        x = _XI[sid]
        mid_ms = kickoff_ms - T_DEC_MIN * 60_000  # 公布窗中点=−60min
        b = supply[f"{window}|{season}"]
        sfs: dict[str, SideFeature] = {}
        for side_name, team, cur in (("h", home, x.home), ("a", away, x.away)):
            key = (league, fold_team_name(team))
            stream = team_stream.get(key, [])
            pos = (
                bisect_left(stream_keys[key], (kickoff_ms, sid)) if key in stream_keys else 0
            )
            links5, trunc = prior_links(
                stream_keys.get(key, []), stream, pos, season, kickoff_ms, _XI, need=5
            )
            sf = SideFeature(truncated=trunc)
            sf.rot5 = rot_value(cur.pids, links5, _XI)
            sf.rot1 = rot_value(cur.pids, links5[:1], _XI)
            sf.gk = gk_value(cur.pids, links5, _XI)
            board_res = board.credible_top3(season, team, mid_ms)
            sf.key = key_value(cur.pids, board_res[0]) if board_res is not None else None
            sfs[side_name] = sf
            b["sides"] += 1
            b["rot5_ok"] += int(sf.rot5 is not None)
            b["rot1_ok"] += int(sf.rot1 is not None)
            b["gk_ok"] += int(sf.gk is not None)
            b["gk_value1"] += int(sf.gk == 1)
            b["key_ok"] += int(sf.key is not None)
            b["key_value1"] += int(sf.key == 1)
            b["truncated_sides"] += int(trunc)
            b["key_board_incredible"] += int(board_res is None)
        # —— 价格面（PIT→边界→守卫→D_r；守卫外场保留作机制对照，§3 原口径）
        jc_mid = bridge.get(sid)
        series = jc_series.get(jc_mid) if jc_mid else None
        if series is None:
            b["jc_missing"] += 1
            continue
        guard_min = (kickoff_ms - series[-1][0]) / 60_000
        if guard_min <= 0:
            b["pit_violation"] += 1
            continue
        guard_ok = guard_min <= GUARD_MAX_MIN
        cb = cons.get(sid, {})
        j_bounds: dict[int, tuple[float, float, float] | None] = {}
        c_bounds: dict[int, tuple[float, float, float] | None] = {}
        complete = True
        for bd in (270, 210, 150, 130, 90, 30, 10):
            j_bounds[bd] = jc_price_at(series, kickoff_ms - bd * 60_000)
            c_bounds[bd] = cb.get(str(bd), {}).get("median")
            if j_bounds[bd] is None or c_bounds[bd] is None:
                complete = False
        jp60 = jc_price_at(series, mid_ms)
        c60 = cb.get(str(T_DEC_MIN))
        d_r = compute_d_r(j_bounds, c_bounds, WINDOWS_MAIN) if complete else None
        d_rp = compute_d_r(j_bounds, c_bounds, WINDOWS_PLACEBO) if complete else None
        # —— 方向臂（重侧−轻侧胜格残差变动，公布窗内）
        dir_y = dir_x = None
        rot_diff = (
            sfs["h"].rot5 - sfs["a"].rot5
            if sfs["h"].rot5 is not None and sfs["a"].rot5 is not None
            else None
        )
        if rot_diff not in (None, 0) and None not in (j_bounds[90], j_bounds[30], c_bounds[90], c_bounds[30]):
            heavy_i, light_i = (0, 2) if rot_diff > 0 else (2, 0)

            def _dr(i: int) -> float:
                return (math.log(j_bounds[30][i]) - math.log(c_bounds[30][i])) - (
                    math.log(j_bounds[90][i]) - math.log(c_bounds[90][i])
                )

            dir_y = _dr(heavy_i) - _dr(light_i)
            dir_x = float(abs(rot_diff))
        purch = (
            PURCH_HOUR_LO
            <= datetime.fromtimestamp(kickoff_ms / 1000, tz=BEIJING).hour
            < PURCH_HOUR_HI
        )
        p_mis = xi_misclass_prob(guard_min, league, season)
        ipw = 1.0 / (1.0 - p_mis) if p_mis < 0.99 else None  # p≥0.99 权重爆炸——臂内剔除+计数
        rows_by_window[window].append(
            FaceRow(
                sid=sid,
                league=league,
                season=season,
                window=window,
                kickoff_ms=kickoff_ms,
                guard_min=guard_min,
                purchasable=purch,
                outcome=outcome,
                home=home,
                away=away,
                sf_h=sfs["h"],
                sf_a=sfs["a"],
                guard_ok=guard_ok,
                d_r=d_r,
                d_r_placebo=d_rp,
                dir_y=dir_y,
                dir_x=dir_x,
                ipw_w=ipw,
                jc_dec=jp60,
                q_cons=c60["min_norm"] if c60 else None,
                q_med=c60["med_norm"] if c60 else None,
                sale_day=datetime.fromtimestamp(kickoff_ms / 1000, tz=BEIJING).strftime(
                    "%Y-%m-%d"
                ),
            )
        )
        if guard_ok:
            b["h1_face"] += 1
            b["h1_face_d_r"] += int(d_r is not None)
            b["h2_face"] += int(purch)
            b["h2_face_d_r"] += int(purch and d_r is not None)
        else:
            # 守卫外=机制对照臂（凌晨场停售远早于公布为主；晚间 JC 静止场同桶披露）
            b["mech_rows"] += 1
            b["mech_d_r"] += int(d_r is not None)
            b["mech_late_night_d_r"] += int(not purch and d_r is not None)
            b["mech_evening_d_r"] += int(purch and d_r is not None)
    # 死区逐季 XI 覆盖率底数（correctness F1 断言输入；coverage stage 消费）
    played_per_season: Counter = Counter(
        v[0] for v in consumption["_dead"].values() if v[0] in N_SEASONS
    )
    xi_per_season: Counter = Counter(consumption["_dead"][s][0] for s in n_set)
    xi_cover = {
        se: {
            "xi": int(xi_per_season.get(se, 0)),
            "played": int(played_per_season.get(se, 0)),
        }
        for se in N_SEASONS
    }
    # 逐边界共识书数分位摘要（correctness F9：n_books 分布出口；
    # 逐 sid 原始件在 _cache/e15_cons_bounds_*.json——已落账读数不回改）
    n_books_by_bound: dict[str, list[int]] = defaultdict(list)
    for sid_bounds in cons.values():
        for b_min, entry in sid_bounds.items():
            n_books_by_bound[str(b_min)].append(int(entry["n_books"]))
    n_books_quantiles = {
        b: {
            "n_sids": len(vals),
            "min": int(np.min(vals)),
            "q25": round(float(np.quantile(vals, 0.25)), 2),
            "median": float(np.quantile(vals, 0.5)),
            "q75": round(float(np.quantile(vals, 0.75)), 2),
            "max": int(np.max(vals)),
        }
        for b, vals in sorted(n_books_by_bound.items(), key=lambda kv: int(kv[0]))
    }
    audit: dict[str, Any] = {
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "consumption": {k: v for k, v in consumption.items() if not k.startswith("_")},
        "input_digests": digests,
        "supply": {k: dict(v) for k, v in sorted(supply.items())},
        "scorer_unmatched": scorer_counts["scorer_unmatched_or_ambiguous"],
        "xi_cover_per_season": xi_cover,
        "n_books_quantiles": n_books_quantiles,
    }
    return rows_by_window, audit


# --------------------------------------------------------------- 覆盖账（coverage）


def _safe_mean(vals: list[Any]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    return float(np.mean(clean)) if clean else None


def assert_xi_lineage_coverage(
    xi_per_season: dict[str, int], played_per_season: dict[str, int]
) -> dict[str, float]:
    """死区逐季 XI 覆盖率断言（correctness F1；fail-loud）。

    单季覆盖率 <XI_COVER_FLOOR(50%) 而兄妹季全 ≥XI_COVER_SIBLING_MIN(95%)
    =谱系缺口形态（非全季性源缺失）——典型=2019-20 的 732 场 pre-fix partial
    垃圾行（latest-wins starters=18/18、bench=0/0，不属 11b 空 lineup 回补
    targets、raw 100% 在档）：E-15 重开跑数（2026-11-20）当时无此断言
    （2019-20 实测 21.5% vs 兄妹季 98.7-100%），入库后同输入复跑会在
    coverage stage 被本断言拦截（报告 §10 备案「若当时在场会拦截」）。
    拦截=SystemExit：要求先落谱系注记（上游回补票+是否补读人裁）再放行。
    """
    rates = {
        se: xi_per_season.get(se, 0) / max(1, played_per_season.get(se, 0))
        for se in played_per_season
        if se in N_SEASONS
    }
    for se, rate in sorted(rates.items()):
        siblings = [v for s, v in rates.items() if s != se]
        if (
            rate < XI_COVER_FLOOR
            and siblings
            and all(v >= XI_COVER_SIBLING_MIN for v in siblings)
        ):
            per_season_txt = "，".join(
                f"{s}:{v:.1%}" for s, v in sorted(rates.items())
            )
            raise SystemExit(
                f"XI 谱系缺口形态（correctness F1 fail-loud）：{se} XI 覆盖率 "
                f"{rate:.1%}（{xi_per_season.get(se, 0)}/"
                f"{played_per_season.get(se, 0)}）<50% 而兄妹季全 ≥95%"
                f"（逐季：{per_season_txt}）——"
                "先落谱系注记（上游回补票+是否补读人裁）方可继续，"
                "不得静默放行单季供给缺口"
            )
    return rates


def stage_coverage(args: argparse.Namespace, say: Any) -> dict[str, Any]:
    digests = input_digests(args)
    rows, audit = assemble_face(args, digests, say)
    # KEY goalword 覆盖（T4 同件：死区段进球事件可解析覆盖）
    con = duckdb.connect(str(args.corpus), read_only=True)
    per_season_corpus = {
        str(se): int(g)
        for se, g in con.execute(
            """
            SELECT season, sum(home_goals+away_goals) FROM match_features
            WHERE league IN ('英超','英冠') AND season BETWEEN '2019-20' AND '2024-25'
              AND home_goals IS NOT NULL AND admin_excluded=false GROUP BY 1
            """
        ).fetchall()
    }
    con.close()
    parsed: Counter = Counter()
    for sid, x in _XI.items():
        if sid in _DEAD_META:
            parsed[_DEAD_META[sid][0]] += len(parse_goal_scorers(x.events))
    audit["key_goalword_cover"] = {
        se: {
            "parsed_goalword": int(parsed.get(se, 0)),
            "corpus_goals": per_season_corpus.get(se, 0),
            "cover": round(parsed.get(se, 0) / max(1, per_season_corpus.get(se, 0)), 4),
        }
        for se in (*N_SEASONS, "2024-25")
    }
    thresholds: dict[str, Any] = {}
    for w, rows_w in rows.items():
        face = [r for r in rows_w if r.guard_ok]
        h1 = sum(1 for r in face if r.d_r is not None)
        h2 = sum(1 for r in face if r.d_r is not None and r.purchasable)
        thresholds[w] = {
            "n_face": len(face),
            "h1_face_d_r": h1,
            "h1_met": h1 >= ENTRY_THRESHOLD,
            "h2_face": h2,
            "h2_met": h2 >= ENTRY_THRESHOLD,
        }
    audit["entry_thresholds"] = thresholds
    audit["mechanism_contrast"] = {
        w: {
            "face_purchasable_d_r_mean": _safe_mean(
                [r.d_r for r in rows_w if r.guard_ok and r.purchasable and r.d_r is not None]
            ),
            "face_purchasable_n": sum(
                1 for r in rows_w if r.guard_ok and r.purchasable and r.d_r is not None
            ),
            "mech_late_night_d_r_mean": _safe_mean(
                [
                    r.d_r
                    for r in rows_w
                    if not r.guard_ok and not r.purchasable and r.d_r is not None
                ]
            ),
            "mech_late_night_n": sum(
                1
                for r in rows_w
                if not r.guard_ok and not r.purchasable and r.d_r is not None
            ),
            "mech_evening_d_r_mean": _safe_mean(
                [
                    r.d_r
                    for r in rows_w
                    if not r.guard_ok and r.purchasable and r.d_r is not None
                ]
            ),
            "mech_evening_n": sum(
                1 for r in rows_w if not r.guard_ok and r.purchasable and r.d_r is not None
            ),
            "note": "守卫结构性剔除凌晨场（JC 前夜收市后无变价 ⇒ 末笔提前量>90min）——"
            "守卫外场（信息在、执行受限）保留作机制对照（§3 原口径），不进 H1/H2 主面",
        }
        for w, rows_w in rows.items()
    }
    audit["guard_minutes_quartiles"] = {
        w: [float(v) for v in np.quantile([r.guard_min for r in rows_w if r.guard_ok], (0.25, 0.5, 0.75))]
        if any(r.guard_ok for r in rows_w)
        else None
        for w, rows_w in rows.items()
    }
    # 死区逐季 XI 覆盖率断言（correctness F1：单季 <50% 且兄妹季 ≥95% ⇒
    # fail-loud 要求谱系注记——2019-20 732 场 partial 行教训，头注 15③）
    xi_cover = audit["xi_cover_per_season"]
    cover_rates = assert_xi_lineage_coverage(
        {se: d["xi"] for se, d in xi_cover.items()},
        {se: d["played"] for se, d in xi_cover.items()},
    )
    for se in xi_cover:
        xi_cover[se]["cover"] = round(cover_rates[se], 4)
    say(
        "== 死区逐季 XI 覆盖率（F1 断言过）== "
        + " ".join(f"{se}:{cover_rates[se]:.1%}" for se in sorted(cover_rates))
    )
    say("== 供给门槛 ==")
    for w, t in thresholds.items():
        say(
            f"  {w}: 面 n={t['n_face']} H1(D_r 齐)={t['h1_face_d_r']}"
            f" {'≥' if t['h1_met'] else '<'}200；H2(∩可购)={t['h2_face']}"
            f" {'≥' if t['h2_met'] else '<'}200"
        )
    OUT_COVERAGE.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    say(f"coverage JSON → {OUT_COVERAGE}")
    return audit


# --------------------------------------------------------------- D 窗冻结（dev）


def _dist(vals: list[Any]) -> dict[str, Any]:
    if not vals:
        return {"n": 0}
    arr = np.array([float(v) for v in vals])
    return {
        "n": int(len(arr)),
        "mean": float(arr.mean()),
        "sd": float(arr.std(ddof=1)) if len(arr) > 1 else 0.0,
        "min": float(arr.min()),
        "max": float(arr.max()),
    }


def stage_dev(args: argparse.Namespace, say: Any) -> dict[str, Any]:
    if not OUT_COVERAGE.exists():
        raise SystemExit("缺 coverage 产物——dev 必须以覆盖账先行（prereg §2 供给门槛）")
    digests = input_digests(args)
    rows, _audit = assemble_face(args, digests, say)
    dev_rows = [r for r in rows["D"] if r.guard_ok]
    d_r_vals = [r.d_r for r in dev_rows if r.d_r is not None]
    if len(d_r_vals) < ENTRY_THRESHOLD:
        raise SystemExit(
            f"D 窗 H1 面 {len(d_r_vals)}<200——供给未达，dev 拒跑（「无法识别」路径由 coverage 落账）"
        )
    sigma_d = float(np.std(d_r_vals, ddof=1))
    dev_h2 = [
        r
        for r in dev_rows
        if r.purchasable
        and r.d_r is not None
        and r.sf_h.rot5 is not None
        and r.sf_a.rot5 is not None
        and r.jc_dec is not None
        and r.q_cons is not None
    ]
    absdiff = np.array(
        [abs(r.sf_h.rot5 - r.sf_a.rot5) for r in dev_h2], dtype=float)  # type: ignore[operator]
    q33 = float(np.quantile(absdiff, 1 / 3)) if len(absdiff) else None
    q66 = float(np.quantile(absdiff, 2 / 3)) if len(absdiff) else None
    manifest: dict[str, Any] = {}
    for thr_name, thr in (("Q33", q33), ("Q66", q66)):
        if thr is None:
            continue
        amp_n = sum(1 for r in dev_h2 if abs(r.sf_h.rot5 - r.sf_a.rot5) >= thr)  # type: ignore[operator]
        dir_n = sum(
            1
            for r in dev_h2
            if abs(r.sf_h.rot5 - r.sf_a.rot5) >= thr and r.sf_h.rot5 != r.sf_a.rot5  # type: ignore[operator]
        )
        manifest[f"{thr_name}|幅度"] = {"threshold": thr, "dev_rows": amp_n}
        manifest[f"{thr_name}|方向"] = {"threshold": thr, "dev_rows": dir_n}
    frozen = {
        "frozen_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "input_digests": digests,
        "sigma_d_dev": sigma_d,
        "n_dev_d_r": len(d_r_vals),
        "d_r_mean": float(np.mean(d_r_vals)),
        "d_r_quartiles": [float(v) for v in np.quantile(d_r_vals, (0.25, 0.5, 0.75))],
        "h2_cutpoints": {"q33": q33, "q66": q66, "n_dev_h2_rows": len(dev_h2)},
        "m2_manifest": {k: v for k, v in manifest.items() if v["dev_rows"] > 0},
        "m2_dropped": {k: v for k, v in manifest.items() if v["dev_rows"] <= 0},
        "mde80_note": f"MDE₈₀=2.8·σ_d/√n（σ_d={sigma_d:.6f} 锚 D 窗实测；read 按 H 窗 n 落账）",
        "exploratory_feature_dist": {
            "rot5_home": _dist([r.sf_h.rot5 for r in dev_rows if r.sf_h.rot5 is not None]),
            "rot5_away": _dist([r.sf_a.rot5 for r in dev_rows if r.sf_a.rot5 is not None]),
            "rot5_diff": _dist(
                [
                    r.sf_h.rot5 - r.sf_a.rot5
                    for r in dev_rows
                    if r.sf_h.rot5 is not None and r.sf_a.rot5 is not None
                ]
            ),
            "gk_home": _dist([r.sf_h.gk for r in dev_rows if r.sf_h.gk is not None]),
            "key_home": _dist([r.sf_h.key for r in dev_rows if r.sf_h.key is not None]),
        },
    }
    OUT_DEV.write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    say(f"dev 冻结件 → {OUT_DEV}")
    say(
        f"  σ_d={sigma_d:.6f}（n={len(d_r_vals)}）；H2 切点 Q33={q33} Q66={q66}"
        f"（D 窗可购面 n={len(dev_h2)}）"
    )
    say(f"  m₂ 清单={list(frozen['m2_manifest'])}（剔除 {list(frozen['m2_dropped'])}）")
    return frozen


# --------------------------------------------------------------- H 窗一读（read）


def arm_samples(rows: list[FaceRow]) -> dict[str, tuple[list[float], list[float], list[str]]]:
    """六臂样本（y=D_r；x=臂特征；cluster=sid）。复合臂两行/场（对称入样）。"""
    out: dict[str, tuple[list[float], list[float], list[str]]] = {}
    base = [r for r in rows if r.d_r is not None]
    both = [
        r for r in base if r.sf_h.rot5 is not None and r.sf_a.rot5 is not None
    ]
    out["ROT5双侧差"] = (
        [float(r.d_r) for r in both],
        [float(r.sf_h.rot5 - r.sf_a.rot5) for r in both],  # type: ignore[operator]
        [r.sid for r in both],
    )
    for label, side_attr, feat_attr in (
        ("KEY主侧", "sf_h", "key"),
        ("KEY客侧", "sf_a", "key"),
        ("GK主侧", "sf_h", "gk"),
        ("GK客侧", "sf_a", "gk"),
    ):
        sel = [r for r in base if getattr(getattr(r, side_attr), feat_attr) is not None]
        out[label] = (
            [float(r.d_r) for r in sel],  # type: ignore[misc]
            [float(getattr(getattr(r, side_attr), feat_attr)) for r in sel],
            [r.sid for r in sel],
        )
    ys: list[float] = []
    xs: list[float] = []
    cs: list[str] = []
    for r in base:
        for sf in (r.sf_h, r.sf_a):
            if sf.rot5 is None or sf.key is None or sf.gk is None:
                continue
            ys.append(float(r.d_r))  # type: ignore[misc]
            xs.append(float(int(sf.rot5 > 0 or sf.key > 0 or sf.gk > 0)))
            cs.append(r.sid)
    out["三层复合"] = (ys, xs, cs)
    return out


def _reg(ys: list[float], xs: list[float], cs: list[str]) -> dict[str, Any]:
    if not ys:
        return {"n": 0}
    return ols_cluster(np.array(ys), np.array(xs), np.array(cs))


def stage_read(args: argparse.Namespace, say: Any) -> dict[str, Any]:
    if OUT_READINGS.exists():
        raise SystemExit("e15-readings.json 已存在——两窗一读不回头（prereg §5；重跑=违约）")
    if not OUT_DEV.exists():
        raise SystemExit("缺 dev 冻结件——read 必须以 D 窗冻结为前提（两窗一读次序）")
    frozen = json.loads(OUT_DEV.read_text(encoding="utf-8"))
    digests = input_digests(args)
    for label, d in digests.items():
        want = frozen.get("input_digests", {}).get(label, {}).get("sha256")
        if want is not None and want != d["sha256"]:
            raise SystemExit(
                f"输入 digest 漂移：{label} dev={want[:16]}… 本刻={d['sha256'][:16]}…——拒绝读数"
            )
    rows, _audit = assemble_face(args, digests, say)
    h_rows = [r for r in rows["H"] if r.guard_ok]
    results: dict[str, Any] = {
        "read_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "mode": "两窗一读（prereg §5）：H 窗全部注册读数一次消费",
        "input_digests": digests,
        "thresholds": {},
        "h1": {},
        "h1_bh": {},
        "h1_placebo": {},
        "h1_ipw": {},
        "h1_direction_minor": {},
        "h2": {},
    }
    h1_n = sum(1 for r in h_rows if r.d_r is not None)
    h2_n = sum(1 for r in h_rows if r.d_r is not None and r.purchasable)
    results["thresholds"] = {
        "h1_face_d_r": h1_n,
        "h1_met": h1_n >= ENTRY_THRESHOLD,
        "h2_face": h2_n,
        "h2_met": h2_n >= ENTRY_THRESHOLD,
    }
    sigma_d = float(frozen["sigma_d_dev"])
    mde = MDE80_K * sigma_d / math.sqrt(h1_n) if h1_n else None
    say(
        f"== H 窗门槛：H1 面={h1_n} {'≥' if h1_n >= 200 else '<'}200；"
        f"H2 面={h2_n} {'≥' if h2_n >= 200 else '<'}200 =="
    )
    if h1_n < ENTRY_THRESHOLD:
        results["verdict_h1"] = {
            "word": "无法识别（供给未达）",
            "mde80": mde,
            "sigma_d_anchor": sigma_d,
        }
        say(f"== H1 判读=无法识别（供给未达）；MDE₈₀={mde}（σ_d={sigma_d:.6f} 锚 D 窗）==")
        OUT_READINGS.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        return results
    # —— H1 六臂（BH）
    samples = arm_samples(h_rows)
    placebo_map = {r.sid: r.d_r_placebo for r in h_rows}
    ipw_map = {r.sid: r.ipw_w for r in h_rows}
    dropped: list[str] = []
    pvals: dict[str, float] = {}
    for arm in ARMS_MAIN:
        ys, xs, cs = samples[arm]
        reg = _reg(ys, xs, cs)
        results["h1"][arm] = reg
        if reg.get("p") is not None:
            pvals[arm] = float(reg["p"])
        else:
            dropped.append(arm)
            say(f"  [臂级供给剔除] {arm} n={reg.get('n')}——{reg.get('note', 'p 不可算')}")
            continue
        say(
            f"  H1[{arm}] n={reg['n']} slope={reg['slope']:+.6f} se={reg['se']:.6f}"
            f" t={reg['t']:+.3f} p={reg['p']:.4f}"
        )
        # 安慰剂（伪窗 D_r，同臂样本；只报不判）
        keep = [i for i, s in enumerate(cs) if placebo_map[s] is not None]
        if keep:
            results["h1_placebo"][arm] = _reg(
                [float(placebo_map[cs[i]]) for i in keep],  # type: ignore[arg-type]
                [xs[i] for i in keep],
                [cs[i] for i in keep],
            )
        # IPW（√w 加权 OLS+加权聚类三明治；只报不判；p≥0.99 行剔除+计数）
        if len(set(xs)) >= 2:
            keep_ipw = [i for i, s in enumerate(cs) if ipw_map[s] is not None]
            if keep_ipw:
                sw = np.sqrt(np.array([ipw_map[cs[i]] for i in keep_ipw]))  # type: ignore[arg-type]
                results["h1_ipw"][arm] = _reg(
                    (np.array([ys[i] for i in keep_ipw]) * sw).tolist(),
                    (np.array([xs[i] for i in keep_ipw]) * sw).tolist(),
                    [cs[i] for i in keep_ipw],
                )
                results["h1_ipw"][arm]["ipw_dropped_p_ge_099"] = len(cs) - len(keep_ipw)
    eff_m = M1_FAMILY - len(dropped)
    adj = bh_adjust(pvals, m=eff_m) if pvals else {}
    survivors = sorted(k for k, v in adj.items() if v < ALPHA)
    results["h1_bh"] = {
        "family": f"m₁=6 写死（prereg §3）；臂级供给剔除 {len(dropped)}（{dropped}）→ 有效 m={eff_m}",
        "pvals": pvals,
        "adj": adj,
        "survivors": survivors,
    }
    say(f"== BH（有效 m={eff_m}）：{ {k: round(v, 4) for k, v in adj.items()} } 存活={survivors} ==")
    # —— 方向次要臂（只报不判）
    dy = [r.dir_y for r in h_rows if r.dir_y is not None and r.dir_x is not None]
    dx = [r.dir_x for r in h_rows if r.dir_y is not None and r.dir_x is not None]
    dc = [r.sid for r in h_rows if r.dir_y is not None and r.dir_x is not None]
    results["h1_direction_minor"] = _reg(dy, dx, dc)
    say(f"  方向臂（次要，只报不判）：n={results['h1_direction_minor'].get('n')}"
        f" slope={results['h1_direction_minor'].get('slope')}"
        f" p={results['h1_direction_minor'].get('p')}")
    # —— H2（面达标才判读）
    if h2_n >= ENTRY_THRESHOLD:
        q33 = frozen["h2_cutpoints"]["q33"]
        q66 = frozen["h2_cutpoints"]["q66"]
        manifest = frozen["m2_manifest"]
        h2_rows = [
            r
            for r in h_rows
            if r.purchasable
            and r.d_r is not None
            and r.sf_h.rot5 is not None
            and r.sf_a.rot5 is not None
            and r.jc_dec is not None
            and r.q_cons is not None
        ]
        arm_evs: dict[str, np.ndarray] = {}
        arm_days: dict[str, np.ndarray] = {}
        arm_detail: dict[str, Any] = {}
        seed_table: dict[str, int] = {}
        tax_records: list[tuple[str, float]] = []  # (sale_day, 毛奖)——全臂同日合并计税
        for a_idx, (name, spec) in enumerate(sorted(manifest.items())):
            thr_name, direction = name.split("|")
            thr = spec["threshold"]
            evs: list[float] = []
            days: list[float] = []
            hits = 0
            total = 0
            pnl = 0.0
            for r in h2_rows:
                ad = abs(r.sf_h.rot5 - r.sf_a.rot5)  # type: ignore[operator]
                if ad < thr:
                    continue
                if direction == "方向":
                    if r.sf_h.rot5 == r.sf_a.rot5:  # type: ignore[operator]
                        continue
                    heavy_home = (r.sf_h.rot5 - r.sf_a.rot5) > 0  # type: ignore[operator]
                    cand = (2, 0) if heavy_home else (0, 2)
                    eves = [r.q_cons[i] * r.jc_dec[i] - 1 for i in cand]  # type: ignore[index]
                    o_star = cand[int(np.argmax(eves))]
                else:
                    # 幅度臂=「had 三向逐格取 max EV」逐字（argmax 于全负 EV 同样
                    # 出票——EV≤0 过滤非 prereg 规则；run1 曾加过滤=实现偏差，
                    # 修正重跑留痕 e15-readings-void-run1.json）
                    o_star = int(np.argmax([r.q_cons[i] * r.jc_dec[i] - 1 for i in range(3)]))  # type: ignore[index]
                evs.append(r.q_cons[o_star] * r.jc_dec[o_star] - 1)  # type: ignore[index]
                days.append(r.kickoff_ms / 86_400_000)
                total += 1
                won = r.outcome == o_star
                hits += int(won)
                gross = r.jc_dec[o_star] * 2  # type: ignore[index]
                pnl += (gross - 2) if won else -2.0
                if won:
                    tax_records.append((r.sale_day, gross))
            seed = SEED_BASE + 1000 * a_idx
            seed_table[name] = seed
            if evs:
                vals, dys = np.array(evs), np.array(days)
                ci = block_bootstrap_ci(vals, dys, seed)
                arm_evs[name] = vals
                arm_days[name] = dys
                arm_detail[name] = {
                    **ci,
                    "realized": {
                        "bets": total,
                        "hits": hits,
                        "hit_rate": hits / total if total else None,
                        "pnl_before_tax": pnl,
                        "per_bet_pnl": pnl / total if total else None,
                    },
                }
            else:
                arm_detail[name] = {"n": 0, "note": "H 窗零出票——臂级无法识别"}
        rc = white_rc(arm_evs, arm_days, SEED_BASE + 9, BOOT_B) if arm_evs else {}
        # 期级税（同人同期同游戏=全臂命中注同 sale_day 合并；tax.py 逐字）
        day_prize: dict[str, float] = defaultdict(float)
        for sd, gross in tax_records:
            day_prize[sd] += gross
        tax_total = sum(tax_on_prize(v)[0] for v in day_prize.values())
        results["h2"] = {
            "cutpoints": {"q33": q33, "q66": q66},
            "m2_manifest": manifest,
            "seed_table": seed_table,
            "arms": arm_detail,
            "white_rc": rc,
            "tax": {
                "day_groups": len(day_prize),
                "tax_total": tax_total,
                "note": "期级税=同人同期同游戏合并（全部臂命中注按 sale_day 归集，tax.py 逐字）；"
                "2 元整注毛奖=o×2 结构性低于 1 万免征线，预期恒 0（如实披露）",
            },
            "purchasability_dual_report": {
                "main_face": "文档规则假设桶（18-23 点开球）——历史窗唯一可执行口径",
                "companion": "sale_statuses 实证三分：窗内全部 unidentified（sale_statuses 2026-09-13 起，"
                "与死区历史窗零交集）——双报披露不填默认（E-69 修复口径）",
                "label": "可购假设下纸面 EV",
            },
        }
        say("== H2 ==")
        for name, d in arm_detail.items():
            if d.get("n"):
                say(
                    f"  {name}: EV={d['mean']:+.6f} CI[{d['ci_lo']:+.6f},{d['ci_hi']:+.6f}]"
                    f" n={d['n']}（注 {d['realized']['bets']} 命中 {d['realized']['hits']}）；"
                    f"RC p={rc.get('p_rc', {}).get(name)}"
                )
        say(f"  期级税合计={tax_total}（{len(day_prize)} 个 sale_day 组）")
    else:
        mde_h2 = MDE80_K * sigma_d / math.sqrt(h2_n) if h2_n else None
        results["h2"] = {
            "word": "无法识别（供给未达）",
            "h2_face": h2_n,
            "mde80_if_judged": mde_h2,
            "note": "H2 面=H1∩可购 <200——不降门不硬凑（§9 冻结 2 已知悉接受，如实落账）",
        }
        say(f"== H2 判读=无法识别（供给未达，面={h2_n}<200）==")
    results["mde80_h1"] = mde
    OUT_READINGS.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    say(f"readings JSON → {OUT_READINGS}")
    return results


# --------------------------------------------------------------- selftest


def selftest() -> None:
    # 1) ROT 基线（出场次数 desc/最近出场 desc/pid asc）+链截断+PIT 完赛窗
    kick = to_ms(datetime(2022, 3, 1, 22, 0))
    core = frozenset(f"c{i}" for i in range(9))
    xi_map: dict[str, XiRow] = {}
    stream: list[AdjEntry] = []

    def _mk(sid: str, days: int, season: str, home_pids: frozenset[str]) -> None:
        xi_map[sid] = XiRow(
            sid,
            XiSide(home_pids, {p: "9" for p in home_pids}, {p: f"n{p}" for p in home_pids}),
            XiSide(frozenset(f"a{i}" for i in range(11)), {}, {}),
            (),
        )
        stream.append(AdjEntry(kick - days * 86_400_000, sid, "home", season))

    _mk("m0", 0, "2021-22", core | {"p1", "p2"})  # 同赛日（PIT 不可观测）
    _mk("m1", 7, "2021-22", core | {"p1", "p2"})
    _mk("m2", 14, "2021-22", core | {"p1", "x1"})
    _mk("m3", 60, "2021-22", core | {"p1", "p2"})  # >45 天（病态链截断）
    _mk("m4", 100, "2020-21", core | {"p1", "p2"})  # 跨季截断
    stream.sort(key=lambda e: (e.kickoff_ms, e.sid))
    keys = [(e.kickoff_ms, e.sid) for e in stream]
    cur = core | {"p1", "new1"}
    links, trunc = prior_links(keys, stream, len(stream), "2021-22", kick, xi_map, need=5)
    # m3（同季 46 天>45）与 m4（跨季）被挡——links 非空不置截断（E-70 语义）
    assert trunc is False and [e.sid for e in links] == ["m1", "m2"]
    # 链=m1,m2：counts p1=2、core=2、p2=1(m1)、x1=1(m2)——p2 与 x1 并列 1 次，
    # tie-break 最近出场（p2 在 m1=-7d 近于 x1 m2=-14d）⇒ 基线=core∪{p1,p2}
    assert rot_value(cur, links, xi_map) == 1, rot_value(cur, links, xi_map)
    assert rot_value(cur, links[:1], xi_map) == 1  # ROT1：m1 基线=core+p1+p2
    # 链空且季前有邻场（跨季）⇒ truncated=True（截断≠真无）
    only_old = [e for e in stream if e.sid == "m4"]
    links4, trunc4 = prior_links(
        [(e.kickoff_ms, e.sid) for e in only_old], only_old, 1, "2021-22", kick, xi_map, need=5
    )
    assert links4 == [] and trunc4 is True

    # 2) GK num=1 众数（≥3 次才算主力）
    gk_stream: list[AdjEntry] = []
    xi_gk: dict[str, XiRow] = {}
    for i in range(5):
        keeper = "gkA" if i < 3 else "gkB"
        pids = core | {keeper, f"f{i}"}
        xi_gk[f"g{i}"] = XiRow(
            f"g{i}",
            XiSide(pids, {keeper: "1", **{p: "9" for p in core | {f"f{i}"}}}, {}),
            XiSide(frozenset(), {}, {}),
            (),
        )
        gk_stream.append(AdjEntry(kick - (i + 1) * 7 * 86_400_000, f"g{i}", "home", "2021-22"))
    gk_stream.sort(key=lambda e: (e.kickoff_ms, e.sid))
    gk_keys = [(e.kickoff_ms, e.sid) for e in gk_stream]
    links_g, _t = prior_links(gk_keys, gk_stream, len(gk_stream), "2021-22", kick, xi_gk, need=5)
    assert gk_value(core | {"gkA"}, links_g, xi_gk) == 0  # 主力 gkA（3 次）在 XI
    assert gk_value(core | {"gkC"}, links_g, xi_gk) == 1  # 主力 gkA 缺席
    short = links_g[:2]
    assert gk_value(core | {"gkA"}, short, xi_gk) is None  # <3 次=无主力可判

    # 3) KEY 解析+榜可信门+top3
    assert parse_goal_scorers(("39' 入球 克里斯 (助攻: 罗维)", "63' 点球 格兰特")) == ["克里斯", "格兰特"]
    assert parse_goal_scorers(("51' 埃文斯 (助攻:布拉迪)",)) == []
    # 3b) 决策词后缀拒绝（correctness F6：VAR/裁判流程行非射手名——
    #     「入球取消」等实捕获例；覆盖分子高估 ~1.4-2.1× 的来源）
    assert parse_goal_scorers(("10' I.萨尔 入球取消", "63' 点球 格兰特")) == ["格兰特"]
    assert parse_goal_scorers(("40' 费斯 入球复审", "52' 入球 判定有效")) == []
    board = ScorerBoard()
    board.add_match("2021-22", "甲", kick - 10 * 86_400_000, "s1", {"p1": 2, "p2": 1}, 3)
    board.add_match("2021-22", "甲", kick - 5 * 86_400_000, "s2", {"p1": 1}, 5)  # 覆盖 1/5
    board.finalize()
    assert board.credible_top3("2021-22", "甲", kick - 3 * 86_400_000) is None  # 场占比 1/2<90%
    board2 = ScorerBoard()
    board2.add_match("2021-22", "甲", kick - 10 * 86_400_000, "s1", {"p1": 2, "p2": 1}, 3)
    board2.add_match("2021-22", "甲", kick - 5 * 86_400_000, "s2", {"p1": 1}, 1)
    board2.finalize()
    t3 = board2.credible_top3("2021-22", "甲", kick - 3 * 86_400_000)
    assert t3 is not None and t3[0] == ("p1", "p2")
    assert key_value(frozenset({"p1"}), t3[0]) == 1
    assert key_value(frozenset({"p1", "p2", "z"}), ("p1",)) == 0

    # 4) 边界末笔/D_r 金值
    j = {150: (2.0, 3.0, 4.0), 90: (2.0, 3.0, 4.0), 30: (2.2, 3.0, 3.8), 10: (2.2, 3.0, 3.8)}
    c = {150: (2.0, 3.0, 4.0), 90: (2.0, 3.0, 4.0), 30: (2.0, 3.0, 4.0), 10: (2.0, 3.0, 4.0)}
    d = compute_d_r(j, c, WINDOWS_MAIN)
    assert abs(d - (math.log(1.1) + math.log(4 / 3.8))) < 1e-12, d
    assert compute_d_r({k: v for k, v in j.items() if k != 30}, c, WINDOWS_MAIN) is None

    # 5) OLS 聚类 SE（复合臂形态：每场两行 y 相同=相关行——不聚类低估 SE，
    #    E-41 教训②方向）
    y = np.array([1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0, 5.0, 5.0])
    x = np.array([0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0])
    r1 = ols_cluster(y, x, np.array(list("aabbccddee")))
    r2 = ols_cluster(y, x, np.array(list("abcdefghij")))
    assert abs(r1["slope"] - 2.5) < 1e-9
    assert (
        r1["se"] is not None and r2["se"] is not None and r1["se"] > r2["se"]
    ), (r1["se"], r2["se"])
    # 完美拟合→se=0 退化（p=None 备案）
    r3 = ols_cluster(np.array([0.0, 1.0, 2.0, 3.0]), np.array([0.0, 1.0, 2.0, 3.0]),
                     np.array(["a", "b", "c", "d"]))
    assert r3["se"] == 0.0 and r3["p"] is None

    # 6) BH（rra 同款金值）
    adj = bh_adjust({"a": 0.01, "b": 0.04, "c": 0.03}, m=3)
    assert abs(adj["a"] - 0.03) < 1e-12 and abs(adj["b"] - 0.04) < 1e-12 and abs(adj["c"] - 0.04) < 1e-12
    # 6b) BH「缺席臂=已剔除」约定（correctness F2）：m>len(p) 合法（缺席臂
    #     不占秩、分母=显式 m）——rank3 0.04×6/3=0.08、rank2 0.03×6/2=0.09
    #     取 step-up min=0.08、rank1 0.01×6/1=0.06；m<len(p)=具名 ValueError
    adj6 = bh_adjust({"a": 0.01, "b": 0.04, "c": 0.03}, m=6)
    assert (
        abs(adj6["a"] - 0.06) < 1e-12
        and abs(adj6["b"] - 0.08) < 1e-12
        and abs(adj6["c"] - 0.08) < 1e-12
    ), adj6
    # 落账读数复算形态：p={0.2464, 0.4184, 0.5724} m=6 ⇒ 全部封顶 1.0
    adj_e15 = bh_adjust(
        {"ROT5双侧差": 0.5723595318848432, "GK主侧": 0.24641612780950906,
         "GK客侧": 0.41844228725200017},
        m=6,
    )
    assert all(v == 1.0 for v in adj_e15.values()), adj_e15
    try:
        bh_adjust({"a": 0.01, "b": 0.02}, m=1)
        raise AssertionError("bh_adjust m<len(p) 未具名报错")
    except ValueError:
        pass

    # 7) q 下界/EV/税/边界末笔
    n1 = _basic_norm((2.0, 3.0, 4.0))
    n2 = _basic_norm((2.5, 3.5, 3.0))
    assert abs(sum(n1) - 1.0) < 1e-12
    mn = _min_norm_probs([(2.0, 3.0, 4.0), (2.5, 3.5, 3.0)])
    assert all(abs(mn[i] - min(n1[i], n2[i])) < 1e-12 for i in range(3))
    assert math.isfinite(mn[2] * 3.9 - 1)
    assert tax_on_prize(9999.0)[0] == 0.0
    assert tax_on_prize(10001.0)[0] == 2000.2  # >1 万全额 20%
    jc_s = [(1000, (2.0, 3.0, 4.0)), (2000, (2.1, 3.1, 4.1))]
    assert jc_price_at(jc_s, 1500) == (2.0, 3.0, 4.0)
    assert jc_price_at(jc_s, 999) is None
    assert jc_price_at(jc_s, 2000) == (2.1, 3.1, 4.1)

    # 8) bootstrap 复现（同 seed 同 CI）
    vals = np.array([1.0, 2.0, 3.0, 4.0, -1.0, 0.5])
    dys = np.array([1.0, 1.0, 2.0, 2.0, 3.0, 3.0])
    a1 = block_bootstrap_ci(vals, dys, 20261118, b_reps=500)
    a2 = block_bootstrap_ci(vals, dys, 20261118, b_reps=500)
    assert a1 == a2 and a1["n"] == 6 and a1["n_blocks"] == 3

    # 9) 分时代误分类（−60 带死区）
    assert abs(xi_misclass_prob(60.0, "英超", "2021-22") - 0.5) < 1e-12
    assert xi_misclass_prob(30.0, "英冠", "2022-23") == 0.0

    # 10) fold/norm
    assert fold_team_name("桑德兰(中)") == "桑德兰" and norm_name("若奥 卡罗尔") == "若奥卡罗尔"

    # 11) 死区 XI 谱系覆盖断言（correctness F1：单季 <50% 且兄妹季 ≥95%
    #     ⇒ fail-loud；2019-20 形态=200/932=21.5% vs 兄妹季 ≥98.7%）
    rates_ok = assert_xi_lineage_coverage(
        {"2019-20": 928, "2020-21": 921}, {"2019-20": 932, "2020-21": 932}
    )
    assert rates_ok["2019-20"] > 0.99
    try:
        assert_xi_lineage_coverage(
            {"2019-20": 200, "2020-21": 928}, {"2019-20": 932, "2020-21": 932}
        )
        raise AssertionError("单季谱系缺口形态未被 fail-loud 拦截")
    except SystemExit as exc:
        assert "correctness F1 fail-loud" in str(exc)
    # 全季同低=全季性源缺失形态（非单季谱系缺口）⇒ 不拦（如实走供给账）
    rates_all = assert_xi_lineage_coverage(
        {"2019-20": 100, "2020-21": 100}, {"2019-20": 932, "2020-21": 932}
    )
    assert rates_all["2019-20"] < 0.50

    print(
        "selftest: 11 组断言全过（ROT 基线/链截断+PIT/GK 众数/KEY 解析与榜门"
        "+决策词拒绝/D_r 金值/OLS 聚类 SE/BH+缺席臂约定/q 下界+税/边界末笔/"
        "bootstrap 复现/分时代带/XI 谱系覆盖断言）"
    )


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "coverage", "dev", "read"), required=True)
    parser.add_argument("--corpus", default=os.environ.get("GOALX_CORPUS", str(CORPUS_DEFAULT)))
    parser.add_argument("--bronze-srct", default=str(BRONZE_SRCT_DEFAULT))
    parser.add_argument("--bronze-jc", default=str(BRONZE_JC_DEFAULT))
    parser.add_argument("--silver-md", default=str(SILVER_MD_DEFAULT))
    parser.add_argument("--silver-fu", default=str(SILVER_FU_DEFAULT))
    parser.add_argument("--research", default=str(RESEARCH_DEFAULT))
    parser.add_argument("--main", default=str(MAIN_DEFAULT))
    args = parser.parse_args()
    if args.stage == "selftest":
        selftest()
        return
    for attr in ("corpus", "bronze_srct", "bronze_jc", "silver_md", "research", "main"):
        if not Path(getattr(args, attr)).exists():
            raise SystemExit(f"输入缺文件：{attr}={getattr(args, attr)}")
    global _XI
    _XI = load_xi_face(Path(args.bronze_srct))
    lines: list[str] = []
    say = lines.append
    say(
        f"=== E-15 阵容线重开跑数 · stage={args.stage} · "
        f"{datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ==="
    )
    if args.stage == "coverage":
        stage_coverage(args, say)
    elif args.stage == "dev":
        stage_dev(args, say)
    else:
        stage_read(args, say)
    OUT_RAW.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
