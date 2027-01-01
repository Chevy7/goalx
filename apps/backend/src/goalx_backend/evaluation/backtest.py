"""
回测引擎 v2（backtest-decade 票 13，ADR-0007/0011）：十年 11 联赛 walk-forward。

数据面 = gold ``match_features``（corpus duckdb 只读视图，ADR-0011 只读桥
纪律，不经运行面倒手；v1 五大三季版吃 hist_matches 的路径已退役，票 34
baseline 对照随本引擎走 gold 配对行）：

- 窗口：kickoff 北京墙钟日 ∈ [start, end]（缺省 2016-08-01 → 数据尾）；
  训练池吃 cutoff 前全部 gold 历史（窗口前场次自然充当首季热身池）；
- 按比赛周（ISO 年-周）重估：每联赛每周拟合一次时间衰减 DC，训练截止
  严格早于该周最早比赛日（``assert_no_lookahead`` 常开断言）；特征时间
  戳的 PIT 纪律在 gold 构建面把关（票 06 逐行断言）；
- 公允基准时代分层（era 字段唯一真相源，断点常量定义落 data/leagues.py
  叶子、gold 再导出）：era1（psc_proxy）= PSC→AvgC（Shin）；era2
  （trajectory）= cid177 锚收盘价（Shin，与 PSC 同为尖货收盘，方法学
  跨时代连续）→ 多书中位数共识归一（traj_cons）兜底；
  ``fair_source='psc'/'avgc'`` 语义保留为源选择器（票 34 对照 run），
  ``auto`` = 时代感知正典链；
- 卫生在引擎入口统一生效（单一取数口，不散落 if）：gold 行
  ``admin_excluded=false`` 过滤同时罩训练面与预测面（S4"训练集与对账
  集都剔除"由构造满足）；PSC 成熟度由 gold 快照承载（未成熟行 odds
  列整族置空=无基准，门=gold 构建一处）——运行时再判只可能是空集上
  的 no-op，不二次判防两套口径；
- 模拟竞彩价 = fair 赔率 × (1 − haircut)（默认 −10%，票 30 校准/票 17
  十年重估可替换）；收盘 fair 概率作定价/结算基准，也进 GBM 特征面
  （fair_h/d/a——市场最强单一特征，gbm_model 票 02；票 11 注记订正旧文
  「收盘价不进模型特征」）；DC 线只吃赛果行，不消费价格特征；
- 模拟玩法 had+hhad+ttg（2026-10-10 解锁裁决，票 15 报告+用户点头）：
  had 维持原口径（fair×(1−haircut)）；hhad/ttg 市场侧 = market-λ 联合
  反推矩阵（``joint_lambdas``，票 16 转正）——单 1X2 反推
  （goal_expectancy）在总进球维度系统性欠分散（M2 实测 ttg 桶 4/5/6
  隐含低于实际 15-40%，十年复检 −2~−3pp），其反推价制造假 edge，故
  v1 曾收窄 had-only；联合反推把 OU 信息收回（P1：Brier 0.2500 追平
  真实线、1X2 代价 0.0006）后按裁决解锁。单 1X2 反推保留为诊断工具；
- EV 阈值 τ + 1/4 Kelly（单注上限封顶）；单关 + 每周每联赛至多一笔
  2串1（取 EV 最高且不同场次的两注，按一笔联合 EV 判定）；
- 结算复用 M1 Settlement 引擎（口径统一，票 12 第 4 条）：结算内核以
  run 内整数 ref 寻址，审计面（predictions/legs JSON）键 = gold sid；
- run 维度隔离：每次运行独立 run_id（run 内确定可重放）；run params
  入档 gold 版本/构建戳/输入 digest——重放可解释。
"""

# penaltyblog 无 py.typed 存根，以下规则的第三方 unknown 在本文件放宽。
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import gzip
import hashlib
import importlib
import json
import logging
import math
import os
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy.optimize import minimize

from goalx_backend import odds_math as om
from goalx_backend import run_fingerprint as rfp
from goalx_backend.data import gold_reader, silver
from goalx_backend.data import results as data_results
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.jc_hhad_features import (
    JcHhadClose,
    build_jc_hhad_face,
    face_digest,
)

# 联赛映射/era 常量经零依赖叶子引（corpus_gate/gold 传递依赖 data.ingest，
# 分层执法 evaluation 不可达——见 data/leagues.py 模块注释）
from goalx_backend.data.leagues import ERA_TRAJECTORY, LEAGUE_TO_FD
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.sale_clock import BEIJING, INPLAY_LEAD_MS, sale_stop_ms
from goalx_backend.db import utc_now_iso
from goalx_backend.errors import GoalxError
from goalx_backend.markets import SELECTIONS, TTG_SELECTIONS
from goalx_backend.modelling.calibration import (
    CALIBRATION_KINDS,
    MIN_FIT_SAMPLES,
    Calibrator,
    make_calibrator,
)
from goalx_backend.modelling.dc_model import (
    DCArtifact,
    TrainingRow,
    TrainingRun,
    fit_dc_model,
    implementation_versions,
)
from goalx_backend.modelling.fusion import (
    FUSION_MODES,
    FusionState,
    alpha_survival,
    fuse,
)
from goalx_backend.modelling.gbm_model import (
    GBM_FEATURES,
    JC_GBM_FEATURES,
    GBMArtifact,
    GBMTuningChoice,
    feature_row,
    fit_gbm_model,
    gbm_tuning_summary,
    tune_gbm_model,
)
from goalx_backend.modelling.lag_features import LagRow, build_lag_features
from goalx_backend.modelling.residual_layer import (
    RESIDUAL_MODES,
    FeatureTuple,
    ResidualModel,
    ResidualState,
    feature_vector,
    residual_weights_summary,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.settlement import LegSpec, ResultFacts, settle_fixed_bet

logger = logging.getLogger(__name__)

# 十年窗（spec S13：2016-08→2026-10）与 11 重叠联赛（data/leagues 单一
# 真相源；2016-01~08 的 gold 历史行作首季训练热身池，不产生下注面）
DECADE_COMPETITIONS = tuple(sorted(LEAGUE_TO_FD.values()))
DECADE_START = "2016-08-01"

MARKET_MAX_GOAL_ERROR = 0.02  # 市场隐含 λ 反推的 had 拟合误差上限
HALF_STEP_EPS = 1e-9  # 半步长线判定容差（x.0/x.5 vs .25/.75）
LAM_FLOOR = 0.05  # 联合反推强度下界护栏（防零/负强度退化）
OU_LINE_MAX = 7.0  # OU 线上界（ttg 桶 7=7+ 并桶，≥7 的 over 不可分辨）
WATER_SANITY_BAND = (0.5, 1.5)  # 马来/港式水位健全带（真树 1% 分位 0.80）
_MIN_PARLAY_SINGLES = 2  # 串关需要的合格单关数
# 模拟竞彩价天花板：真实竞彩不报价超过该量级的选项（ttg 极端档最高几十），
# haircut 外推在市场隐含概率极低的尾部无效——两头（反推 λ 与 DC 模型）都
# 无法分辨该量级的概率，产生的"EV"是模型-市场尾部分歧的噪声。
DEFAULT_MAX_SIM_ODDS = 50.0
# 市场隐含概率下限：1X2 → 比分分布的反推在极低概率尾部不可辨识（不同 λ 组合
# 拟合出同一 1X2，尾部概率却相差数倍），低于该下限的选项不定价不下注。
ODDS_SANITY = 1.0  # 三向赔率下界（devig 前提；clv_decade 同用此单源）
MIN_MARKET_PROB = 0.02
HHAD_LINE_RANGE = range(-3, 4)  # 竞彩整数让球线搜索范围


@dataclass(frozen=True)
class BacktestParams:
    """一次回测的全部可调参数（落盘到 backtest_runs.params）。"""

    competitions: tuple[str, ...] = DECADE_COMPETITIONS
    # kickoff 北京墙钟日窗口（含端点）；start 前的 gold 历史行只进训练池
    start: str = DECADE_START
    end: str | None = None
    haircut: float = 0.10
    ev_threshold: float = 0.015
    kelly_fraction: float = 0.25
    ref_bankroll: float = 5000.0
    stake_cap: float = 50.0
    half_life_days: float = 365.0
    min_train_matches: int = 100
    parlay2: bool = True
    max_sim_odds: float = DEFAULT_MAX_SIM_ODDS
    # 下注玩法（2026-10-10 解锁裁决：hhad/ttg 市场侧=market-λ 联合矩阵）
    markets: tuple[str, ...] = ("had", "hhad", "ttg")
    # 公允基准来源：auto=时代感知正典链（era1 PSC→AvgC / era2 锚→共识）；
    # psc/avgc = 只用该源（票 34 分期/来源对照 run 用，跨 era 作用于配对行）
    fair_source: str = "auto"
    # 校准层（model-iterate 票 01）：off=行为不变（缺省）；temperature/
    # isotonic=按联赛 walk-forward（尾随窗内拟合、赛前冻结，作用于
    # 1X2 预测面与 had 下注侧；hhad/ttg 模型侧=比分矩阵不变）
    calibration: str = "off"
    calibration_min_samples: int = 200  # 冷启动阈值（不足即透传不校准）
    calibration_window: int = 1000  # 拟合尾随窗样本数（0=全历史）
    # 融合层（model-iterate 票 02）：off=行为不变（缺省）；global=单一 α；
    # era=两时代各自 α（窗内该时代样本不足回落全局）。p ∝ p_model^α ×
    # p_fair^(1−α)，α 尾随窗网格学习赛前冻结；作用于校准后的 1X2 三向
    fusion: str = "off"
    fusion_min_samples: int = 200  # 冷启动阈值（不足即不融合）
    fusion_window: int = 1000  # α 学习尾随窗样本数（0=全历史）
    # 判别层（票 03）：off=缺省不变；on=错价桶特征残差调整（带偏置
    # softmax + L2，walk-forward 冻结）；placebo=同管线特征错位一行
    # （安慰剂对照 run）。链序：校准→融合→判别。
    residual: str = "off"
    residual_min_samples: int = 300
    residual_window: int = 1000
    # 模型线（model-v2 票 02）：dc=缺省（Dixon-Coles）；gbm=lightgbm
    # 多分类 had-only（hhad/ttg 候选跳过计数）
    model: str = "dc"
    # 下注过滤（model-v2 票 04）：off=缺省不变；buckets=错价桶特征门控
    # 候选资格（谓词全文入 run params）；random=同接受率随机门（安慰剂）
    bet_filter: str = "off"
    # GBM 调参（method-audit 票 08）：off=缺省不调参（行为不变，G3 原判读
    # 不可扰动）；grid=prereg 冻结 9 格小网格+窗内验证尾 early stopping
    # （选择只用窗内数据，Kapoor L3；仅 model=gbm 合法——DC 对照臂不调参）
    gbm_tuning: str = "off"
    # JC hhad 收盘定价三特征（feature-mining 票 36，E-67）：off=缺省特征面
    # 逐字节同旧；on=GBM 特征面追加 JC_GBM_FEATURES 五列（覆盖概率/让球线
    # 整数/收盘三向去水，JC sp_history 盘前末笔派生——PIT 断言随车）。
    # 仅 model=gbm 合法（DC 对照臂不消费价格特征——票 08 gbm_tuning 同惯例）
    jc_features: str = "off"
    # 身份桥研究库路径（jc_features=on 必填；jc_srct_identity 只读接入）
    jc_bridge_db: str = ""
    # hhad 并列臂注册（hhad-impl I-04；spec §2.5 三硬律之二/三）：off=缺省
    # 逐字节不变；skellam/gbm_linecond=已注册但**接线未开**——过预冻结门
    # （evaluation.hhad_replay 判读词 A）前任何非 off 值 fail-closed 拒绝，
    # 接线票落地的只是此处闸门翻转+消费面挂接（run params 身份已随本参数
    # 入档，回放 run 与引擎 run 的臂身份同键）
    hhad_arm: str = "off"


@dataclass
class BacktestResult:
    """一次回测的汇总统计。"""

    run_id: int
    predictions: int = 0
    bets: int = 0
    staked: float = 0.0
    profit: float = 0.0
    skipped: dict[str, int] = field(default_factory=dict)
    # 融合 α 周级轨迹（票 02；off 融合=空），入 run summary 供存活报告
    alpha_log: list[dict[str, object]] = field(default_factory=list)
    # 判别层周级权重轨迹（票 03；off=空），入 run summary 供系数面
    residual_log: list[dict[str, object]] = field(default_factory=list)
    # GBM 调参周级日志（票 08；off 调参=空），入 run summary 供逐 era
    # 选中配置表（不同超参形态⇒不同 run 身份：params+本日志承载超参身份）
    gbm_tuning_log: list[dict[str, object]] = field(default_factory=list)

    @property
    def roi(self) -> float:
        """Flat 口径投资回报率。"""
        return self.profit / self.staked if self.staked else 0.0


@dataclass(frozen=True)
class GoldMatch:
    """gold match_features 一行的引擎投影（收盘族按候选链原样携带）。"""

    sid: str
    competition: str  # fd 联赛码
    match_date: str  # kickoff 北京墙钟日
    season: str
    home: str
    away: str
    fthg: int
    ftag: int
    era: str
    ref: int  # run 内整数寻址（结算内核）；审计面用 sid
    psc_odds: tuple[float | None, float | None, float | None]
    avgc_odds: tuple[float | None, float | None, float | None]
    # 场次级滞后面（票 02）；ou_line 供 market-λ 联合约束
    anchor_odds: tuple[float | None, float | None, float | None]  # cid177 锚收盘
    cons_probs: tuple[float | None, float | None, float | None]  # 多书中位数归一
    ou_line: float | None = None  # 仅用独立的决策切片（market-λ 联合约束）
    ou_over_water: float | None = None
    ou_under_water: float | None = None
    # W0-3 Bug 4：停售锚（SaleStop ≤ 22:00 CST）决策时点欧赔 + era1 开盘 PSH
    psh_odds: Odds3 = (None, None, None)
    salestop_anchor_odds: Odds3 = (None, None, None)
    salestop_cons_probs: Odds3 = (None, None, None)
    kickoff_iso: str | None = None
    # JC hhad 收盘三特征（票 36：jc_features=on 时随面携带；GBM 消费）
    jc: JcHhadClose | None = None
    # 错价桶特征（票 03 同源连续化；缺失=None；measure-05 起 7 维）
    features: FeatureTuple = field(default_factory=FeatureTuple)


def match_week_key(match_date: str) -> str:
    """比赛周键（ISO 年-周）。"""
    iso = date.fromisoformat(match_date).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def group_by_week(rows: Sequence[GoldMatch]) -> list[tuple[str, list[GoldMatch]]]:
    """按 ISO 比赛周分组（周内按日期排序）。"""
    weeks: dict[str, list[GoldMatch]] = {}
    for row in rows:
        weeks.setdefault(match_week_key(row.match_date), []).append(row)
    return [
        (key, sorted(week, key=lambda r: r.match_date))
        for key, week in sorted(weeks.items())
    ]


def assert_no_lookahead(train_rows: list[TrainingRow], week_dates: list[str]) -> None:
    """防前视断言（常开）：训练窗上界必须严格早于比赛周最早日期。"""
    if not train_rows or not week_dates:
        return
    latest_train = max(row.match_date for row in train_rows)
    earliest_match = min(week_dates)
    if latest_train >= earliest_match:
        raise AssertionError(
            f"look-ahead detected: train {latest_train} >= week {earliest_match}"
        )


def _ftr(fthg: int, ftag: int) -> str:
    """全场胜负（H/D/A）——随预测行落库，指标计算不回查运行面。"""
    return "H" if fthg > ftag else ("A" if fthg < ftag else "D")


def _valid_odds(
    odds: tuple[float | None, float | None, float | None],
) -> tuple[float, float, float] | None:
    """
    收盘三元组校验并收窄：全部有限且 >1.0 才可用，否则 None。

    有限性必须显式判：NaN 满足 ``nan <= 1.0 == False``（否定式放行），
    而 parquet float64 可承载 NaN（旧 sqlite REAL 面不可）——漏进 Shin
    去水会让 scipy 抛 ValueError 炸整 run（correctness F1）。
    """
    vals: list[float] = []
    for o in odds:
        if not isinstance(o, (int, float)):
            return None
        value = float(o)
        if not math.isfinite(value) or value <= 1.0:
            return None
        vals.append(value)
    return vals[0], vals[1], vals[2]


def _valid_probs(
    probs: tuple[float | None, float | None, float | None],
) -> tuple[float, float, float] | None:
    """
    已归一概率三元组校验并收窄：全部有限且 ∈(0,1) 才可用，否则 None。

    链式 ``0.0 < p < 1.0`` 对 NaN 恒 False（比较链任一 False 即 False），
    天然拒绝非有限值。
    """
    vals: list[float] = []
    for p in probs:
        if not isinstance(p, (int, float)):
            return None
        value = float(p)
        if not math.isfinite(value) or not 0.0 < value < 1.0:
            return None
        vals.append(value)
    return vals[0], vals[1], vals[2]


Odds3 = tuple[float | None, float | None, float | None]


def era_fair_probs(
    era: str,
    psc_odds: Odds3,
    avgc_odds: Odds3,
    anchor_odds: Odds3,
    cons_probs: Odds3,
    *,
    fair_source: str = "auto",
) -> tuple[dict[str, float], str] | None:
    """
    收盘公允概率（时代分层正典链 / 源选择器；ADR-0007 修订）。

    纯数据入参版，票 15 解锁报告等消费面复用（语义单一落点，不散写
    第二份链）。

    - auto：era1 = PSC→AvgC（Shin 去水）；era2 = cid177 锚收盘（Shin）→
      多书共识（traj_cons，构建侧逐书 Shin 去水→跨书均值，票 15 桥接
      口径，概率直用；早季行同列已物化但 auto 正典链不取）；
    - psc/avgc：只用该源（票 34 对照 run；跨 era 作用于配对行）。

    缺列/无效价 = 无基准返回 None。PSC 成熟度由 gold 快照承载：未成熟行
    odds 列整族置空（门=gold 构建一处，票 06），消费侧不二次判。
    """
    if fair_source not in ("auto", "psc", "avgc"):
        raise ValueError(f"未知 fair_source {fair_source!r}（合法: auto/psc/avgc）")
    candidates: tuple[tuple[Odds3, str], ...]
    if fair_source == "psc":
        candidates = ((psc_odds, "psc"),)
    elif fair_source == "avgc":
        candidates = ((avgc_odds, "avgc"),)
    elif era == ERA_TRAJECTORY:
        candidates = ((anchor_odds, "traj_anchor"), (cons_probs, "traj_cons"))
    else:
        candidates = ((psc_odds, "psc"), (avgc_odds, "avgc"))
    for quote, source in candidates:
        if source == "traj_cons":
            probs3 = _valid_probs(quote)
            if probs3 is not None:
                return dict(zip(SELECTIONS, probs3, strict=True)), source
        else:
            odds3 = _valid_odds(quote)
            if odds3 is not None:
                probs = om.shin_implied(odds3)
                return dict(zip(SELECTIONS, probs, strict=True)), source
    return None


def _is_overnight_salestop_cut(kickoff_iso: str | None) -> bool:
    """
    该场开球前 1h 是否越过竞彩停售锚 ``SaleStop``（22:00 CST）。

    典型如 03:00 CST 欧冠/五大联赛凌晨场：``kickoff - 1h = 02:00 CST > 22:00 CST``，
    决策时刻必须截断于前夜 22:00 CST，严禁使用开球收盘价穿透前视偏差。
    """
    if not kickoff_iso:
        return False
    try:
        raw = kickoff_iso.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=BEIJING)
        kickoff_ms = int(parsed.timestamp() * 1000)
    except ValueError:
        return False
    return kickoff_ms - INPLAY_LEAD_MS > sale_stop_ms(kickoff_ms)


def decision_fair_probs_from_gold(
    match: GoldMatch, *, fair_source: str = "auto"
) -> tuple[dict[str, float], str] | None:
    """
    决策时点公允概率（W0-3 Bug 4：严格不穿透 ``SaleStop`` 22:00 CST）。

    - ``psc``/``avgc`` 显式诊断选择器仍按原义透传；
    - ``era2`` 优先消费 ``salestop1x2_*`` / ``salestop1x2_cons_*``；若未物化且
      当时没有可核锚点，保持缺失，不借赛前收盘价；
      跨日场缺 ``salestop1x2_*`` 宁返回 ``None`` 亦不泄漏盘后收盘价；
    - ``era1`` 跨日凌晨场禁用次日凌晨 ``PSC/AvgC`` 收盘，改取 ``PSH`` 开盘锚。
    """
    if fair_source in ("psc", "avgc"):
        return fair_probs_from_gold(match, fair_source=fair_source)
    overnight = _is_overnight_salestop_cut(match.kickoff_iso)
    result: tuple[dict[str, float], str] | None = None
    if match.era == ERA_TRAJECTORY:
        if (stop_anchor := _valid_odds(match.salestop_anchor_odds)) is not None:
            probs = om.shin_implied(stop_anchor)
            result = (dict(zip(SELECTIONS, probs, strict=True)), "salestop_anchor")
        elif (stop_cons := _valid_probs(match.salestop_cons_probs)) is not None:
            result = (dict(zip(SELECTIONS, stop_cons, strict=True)), "salestop_cons")

    elif overnight:
        if (psh := _valid_odds(match.psh_odds)) is not None:
            probs = om.shin_implied(psh)
            result = (dict(zip(SELECTIONS, probs, strict=True)), "psh_overnight")
    else:
        result = fair_probs_from_gold(match, fair_source="auto")
    return result


def fair_probs_from_gold(
    match: GoldMatch, *, fair_source: str = "auto"
) -> tuple[dict[str, float], str] | None:
    """单场 gold 行的收盘公允概率（era 正典链委托 ``era_fair_probs``）。"""
    return era_fair_probs(
        match.era,
        match.psc_odds,
        match.avgc_odds,
        match.anchor_odds,
        match.cons_probs,
        fair_source=fair_source,
    )


def simulated_jc_odds(fair_probs: dict[str, float], haircut: float) -> dict[str, float]:
    """模拟竞彩价：fair 赔率 × (1 − haircut)。"""
    return {sel: (1.0 / p) * (1.0 - haircut) for sel, p in fair_probs.items()}


def _goal_expectancy(
    prob_home: float, prob_draw: float, prob_away: float, *, max_goals: int = 10
) -> dict[str, Any]:
    """Invert 1X2 probs to Poisson (λ_h, λ_a); scipy fallback if no penaltyblog."""
    try:
        pb_models = importlib.import_module("penaltyblog.models")
    except ModuleNotFoundError:

        def _obj(x: np.ndarray[Any, np.dtype[np.float64]]) -> float:
            lam_h, lam_a = float(x[0]), float(x[1])
            if lam_h <= LAM_FLOOR or lam_a <= LAM_FLOOR:
                return 1e6
            had = ScoreMatrix.from_lambdas(lam_h, lam_a, size=max_goals).had()
            return (
                (had["h"] - prob_home) ** 2
                + (had["d"] - prob_draw) ** 2
                + (had["a"] - prob_away) ** 2
            )

        res = minimize(
            _obj,
            x0=np.array([1.3, 1.1], dtype=np.float64),
            method="L-BFGS-B",
            bounds=[(0.05, 6.0), (0.05, 6.0)],
        )
        return {
            "home_exp": float(res.x[0]),
            "away_exp": float(res.x[1]),
            "error": float(res.fun),
            "success": bool(res.success),
        }
    return dict(
        pb_models.goal_expectancy(prob_home, prob_draw, prob_away, max_goals=max_goals)
    )


def market_implied_matrix(
    fair_probs: dict[str, float],
) -> ScoreMatrix | None:
    """
    从市场 fair 1X2 反推 (λ_home, λ_away) 构造市场隐含比分矩阵。

    仅作诊断/预留工具：实测其总进球维度系统性欠分散（见模块 docstring），
    不用于定价；真实 AH/OU 收盘线解锁判定 = 票 15（报告+用户点头）。
    """
    raw = _goal_expectancy(
        fair_probs["h"], fair_probs["d"], fair_probs["a"], max_goals=10
    )
    result: dict[str, Any] = dict(raw)
    if not result["success"] or result["error"] > MARKET_MAX_GOAL_ERROR:
        return None
    return ScoreMatrix.from_lambdas(
        float(result["home_exp"]), float(result["away_exp"])
    )


def joint_lambdas(
    fair_probs: dict[str, float],
    ou_line: float,
    market_over: float,
    *,
    x0: tuple[float, float],
) -> tuple[float, float] | None:
    """
    market-λ 联合反推（转正通道，票 16→23 用户裁决 2026-10-10）：

    1X2 fair 三向 + OU 半线 P(over)（真实线水位去水）约束下 NLS 拟合
    (λh, λa)（独立泊松，ρ=0 档；x0=单 1X2 反推热启动）。目标 =
    Σ_1X2 (模型−fair)² + (模型 P(over)−市场 P(over))²，概率等权。
    失败/退化返回 None（调用方按缺口跳过，不硬配）。

    P1 实证（9,929 样本）：OU Brier 追平真实线市场（0.2500 vs 单反推
    0.2587），1X2 拟合代价 0.0006，ttg 欠分散缺口收敛——hhad/ttg 市场
    侧以此矩阵定价（票 15 解锁裁决）。
    """

    def objective(x: np.ndarray[tuple[int], np.dtype[np.float64]]) -> float:
        lam_h, lam_a = float(x[0]), float(x[1])
        if lam_h <= LAM_FLOOR or lam_a <= LAM_FLOOR:
            return 1e6
        matrix = ScoreMatrix.from_lambdas(lam_h, lam_a)
        had = matrix.had()
        model_over = sum(p for b, p in matrix.ttg().items() if float(b) > ou_line)
        err = (had["h"] - fair_probs["h"]) ** 2
        err += (had["d"] - fair_probs["d"]) ** 2
        err += (had["a"] - fair_probs["a"]) ** 2
        return err + (model_over - market_over) ** 2

    result = minimize(
        objective,
        np.array(x0, dtype=float),
        method="Nelder-Mead",
        options={"xatol": 1e-5, "fatol": 1e-10, "maxiter": 400},
    )
    if (
        not result.success
        or float(result.x[0]) <= LAM_FLOOR
        or float(result.x[1]) <= LAM_FLOOR
    ):
        return None
    return float(result.x[0]), float(result.x[1])


def pick_hhad_line(matrix: ScoreMatrix) -> int:
    """让球线近似：两侧概率最均衡的整数线（官方调线行为近似；hhad 预留）。"""
    best_line, best_gap = 0, float("inf")
    for line in HHAD_LINE_RANGE:
        probs = matrix.hhad(float(line))
        gap = abs(probs["h"] - probs["a"])
        if gap < best_gap:
            best_line, best_gap = line, gap
    return best_line


def kelly_stake(
    prob: float, odds: float, params: BacktestParams
) -> tuple[float, float]:
    """1/Kelly 注额：返回 (stake, 全额 Kelly 比例)；EV≤0 返回 (0, 0)。"""
    ev = prob * odds - 1.0
    if ev <= 0.0 or odds <= 1.0:
        return 0.0, 0.0
    full = ev / (odds - 1.0)
    stake = min(params.kelly_fraction * full * params.ref_bankroll, params.stake_cap)
    return round(stake, 2), full


@dataclass
class _Candidate:
    """一笔候选单关（结算前）。"""

    match_ref: int  # 结算内核寻址（run 内唯一）
    match_key: str  # gold sid（审计面）
    market_code: str
    selection_code: str
    odds: float
    model_prob: float
    bucket: FeatureTuple = field(default_factory=FeatureTuple)  # 票 04 门控
    goal_line: float | None = None

    @property
    def ev(self) -> float:
        return self.model_prob * self.odds - 1.0


def fetch_decade_matches(
    duck_con: duckdb.DuckDBPyConnection,
    params: BacktestParams,
    jc_face: dict[str, JcHhadClose] | None = None,
) -> tuple[list[GoldMatch], list[LagRow], str | None, str, int, dict[str, int]]:
    """
    Gold 引擎行集 → GoldMatch 投影 + LagRow 集（票 02 滞后面）。

    视图缺席（未建桥/空语料）= 合法初生态，返回 (空集, None, "missing", 0)
    由 run params 如实标注，不冒充零过滤数据；重复 sid 已在取数侧去重
    （计数返回入档，保持预测/下注/审计三面身份一致）。jc_face（票 36：
    jc_features=on 时调用方构建）随行挂 GoldMatch.jc——GBM 消费，DC 侧
    不读；末位返回 JC 面覆盖账（face 缺席=空 dict）。
    """
    rows, version, view_status, duplicates = gold_reader.fetch_decade_rows(
        duck_con, params.competitions, end=params.end
    )
    matches: list[GoldMatch] = []
    lag_rows: list[LagRow] = []
    for ref, row in enumerate(rows):
        (
            sid,
            _league,
            day,
            season,
            home,
            away,
            fthg,
            ftag,
            era,
            *odds_cols,
            ou_line,
            ou_over_water,
            ou_under_water,
            _ah_line_drift,
            _ou_line_drift,
            _ah_n_pre,
            _ah_home_water,
            q1h_h,
            q1h_d,
            q1h_a,
            q24h_h,
            q24h_d,
            q24h_a,
            kickoff_iso,
            xg_home,
            xg_away,
            shots_home,
            shots_away,
            sot_home,
            sot_away,
            elo_home_pre,
            elo_away_pre,
            psh_h,
            psh_d,
            psh_a,
            stop_h,
            stop_d,
            stop_a,
            stop_cons_h,
            stop_cons_d,
            stop_cons_a,
            _row_version,
        ) = row
        close = (odds_cols[6], odds_cols[7], odds_cols[8])  # cid177 锚收盘
        stop_anchor = (stop_h, stop_d, stop_a)
        stop_cons = (stop_cons_h, stop_cons_d, stop_cons_a)
        overnight = _is_overnight_salestop_cut(str(kickoff_iso))
        # Gold carries terminal (post-decision) Asian lines, not a SaleStop
        # observation. They remain available for ex-post attribution only.
        move_ref: Odds3 = stop_anchor
        lag_rows.append(
            LagRow(
                sid=str(sid),
                league=str(_league),
                kickoff=str(kickoff_iso),
                home=str(home),
                away=str(away),
                home_goals=int(fthg),
                away_goals=int(ftag),
                xg_home=_f(xg_home),
                xg_away=_f(xg_away),
                shots_home=int(shots_home) if shots_home is not None else None,
                shots_away=int(shots_away) if shots_away is not None else None,
                sot_home=int(sot_home) if sot_home is not None else None,
                sot_away=int(sot_away) if sot_away is not None else None,
                elo_home_pre=_f(elo_home_pre),
                elo_away_pre=_f(elo_away_pre),
            )
        )
        matches.append(
            GoldMatch(
                sid=str(sid),
                competition=LEAGUE_TO_FD[str(_league)],
                match_date=str(day),
                season=str(season),
                home=str(home),
                away=str(away),
                fthg=int(fthg),
                ftag=int(ftag),
                era=str(era),
                ref=ref,
                psc_odds=(odds_cols[0], odds_cols[1], odds_cols[2]),
                avgc_odds=(odds_cols[3], odds_cols[4], odds_cols[5]),
                anchor_odds=close,
                cons_probs=(odds_cols[9], odds_cols[10], odds_cols[11]),
                psh_odds=(psh_h, psh_d, psh_a),
                salestop_anchor_odds=stop_anchor,
                salestop_cons_probs=stop_cons,
                kickoff_iso=str(kickoff_iso),
                ou_line=_f(ou_line),
                ou_over_water=_f(ou_over_water),
                ou_under_water=_f(ou_under_water),
                features=FeatureTuple(
                    late_move_h=None
                    if overnight
                    else _late_move((q1h_h, q1h_d, q1h_a), move_ref),
                    late_move24_h=_late_move((q24h_h, q24h_d, q24h_a), move_ref),
                ),
                jc=None if jc_face is None else jc_face.get(str(sid)),
            )
        )
    jc_coverage = (
        {
            "gold_rows": len(matches),
            "jc_features_hit": sum(1 for m in matches if m.jc is not None),
        }
        if jc_face is not None
        else {}
    )
    return matches, lag_rows, version, view_status, duplicates, jc_coverage


def _f(value: float | None) -> float | None:
    """特征列原值透传（None/非有限=缺失——correctness F1 同款 NaN 守卫）。"""
    if value is None or not math.isfinite(float(value)):
        return None
    return float(value)


def _late_move(
    early: tuple[float | None, float | None, float | None],
    close: tuple[float | None, float | None, float | None],
) -> float | None:
    """切片→收盘的主队概率位移（比例 devig 两端同法；缺端→None）。"""
    probs = []
    for odds in (early, close):
        valid = [o for o in odds if o is not None and math.isfinite(float(o))]
        if len(valid) != len(odds) or any(float(o) <= ODDS_SANITY for o in valid):
            return None  # 缺端/NaN/≤1：无位移（否定式守卫会放 NaN，F1 类）
        inv = [1.0 / float(o) for o in valid]
        total = sum(inv)
        if not math.isfinite(total) or total <= 0:
            return None
        probs.append(inv[0] / total)
    return probs[1] - probs[0]


def market_side_matrix(
    match: GoldMatch, fair_probs: dict[str, float]
) -> ScoreMatrix | None:
    """
    hhad/ttg 市场侧比分矩阵（票 23 解锁裁决落地）。

    market-λ 联合反推（1X2 fair + OU 半线水位去水 P(over)），x0=单 1X2
    反推热启动；无干净 OU 线/水位越带/反推失败 → None（该场 hhad/ttg 无
    市场侧不下注，had 不受影响）。
    """
    usable = _usable_ou(match)
    if usable is None:
        return None
    line, over_water, under_water = usable
    single = market_implied_matrix(fair_probs)
    if single is None:
        return None
    joint = joint_lambdas(
        fair_probs,
        line,
        two_way_devig(over_water, under_water),
        x0=(single.lam_home, single.lam_away),
    )
    if joint is None:
        return None
    return ScoreMatrix.from_lambdas(joint[0], joint[1])


def _usable_ou(match: GoldMatch) -> tuple[float, float, float] | None:
    """
    可用 OU（半线 x.5 无 push、水位健全带内）→ (线, over 水, under 水)。

    四分线/整数线（push 面）/线≥桶分辨率/水位越带/缺列 → None。
    """
    line = match.ou_line
    if line is None or not math.isfinite(line) or line >= OU_LINE_MAX:
        return None
    if (
        abs(line * 2 - round(line * 2)) >= HALF_STEP_EPS
        or abs(line - round(line)) < HALF_STEP_EPS
    ):
        return None  # 四分线 / 整数线（push 面）
    over_w = match.ou_over_water
    under_w = match.ou_under_water
    lo, hi = WATER_SANITY_BAND
    if (
        over_w is None
        or under_w is None
        or not (
            math.isfinite(over_w)
            and lo <= over_w <= hi
            and math.isfinite(under_w)
            and lo <= under_w <= hi
        )
    ):
        return None
    return line, float(over_w), float(under_w)


def two_way_devig(over_water: float, under_water: float) -> float:
    """OU 双向比例去水（马来/港式水位→欧赔 1+w；票 15 同式转引擎单一落点）。"""
    inv_over = 1.0 / (1.0 + over_water)
    inv_under = 1.0 / (1.0 + under_water)
    return inv_over / (inv_over + inv_under)


def _market_side_candidates(
    market_matrix: ScoreMatrix,
    model_matrix: ScoreMatrix,
    params: BacktestParams,
    match: GoldMatch,
) -> list[_Candidate]:
    """
    Hhad + ttg 候选（市场侧=market-λ 矩阵，模型侧=DC 矩阵）。

    - hhad：整数让球线=pick_hhad_line(market_matrix)（两侧均衡近似官方
      调线；三向 h/d/a，settlement 口径 home+goal_line）；
    - ttg：八档 0..7+；
    - 模拟价 = (1/p_mkt)×(1−haircut)；护栏（MIN_MARKET_PROB/max_sim_
      odds）逐 selection 与 had 同式。
    """
    candidates: list[_Candidate] = []
    if "hhad" in params.markets:
        line = pick_hhad_line(market_matrix)
        market_view = market_matrix.hhad(float(line))
        model_view = model_matrix.hhad(float(line))
        for sel in SELECTIONS:
            jc_odds = (1.0 / market_view[sel]) * (1.0 - params.haircut)
            if 1.0 / jc_odds >= MIN_MARKET_PROB and jc_odds <= params.max_sim_odds:
                candidates.append(
                    _Candidate(
                        match.ref,
                        match.sid,
                        "hhad",
                        sel,
                        jc_odds,
                        model_view[sel],
                        goal_line=float(line),
                        bucket=match.features,
                    )
                )
    if "ttg" in params.markets:
        market_view = market_matrix.ttg()
        model_view = model_matrix.ttg()
        for bucket in TTG_SELECTIONS:
            jc_odds = (1.0 / market_view[bucket]) * (1.0 - params.haircut)
            if 1.0 / jc_odds >= MIN_MARKET_PROB and jc_odds <= params.max_sim_odds:
                candidates.append(
                    _Candidate(
                        match.ref,
                        match.sid,
                        "ttg",
                        bucket,
                        jc_odds,
                        model_view[bucket],
                        bucket=match.features,
                    )
                )
    return candidates


def _candidates_for_match(
    matrix: ScoreMatrix | None,
    jc_had: dict[str, float],
    params: BacktestParams,
    match: GoldMatch,
    *,
    market_matrix: ScoreMatrix | None = None,
    had_probs: dict[str, float] | None = None,
) -> list[_Candidate]:
    """
    一场比赛的全部候选单关（had 常开；hhad/ttg 需市场侧联合矩阵）。

    had_probs=校准后的 1X2 三向（票 01：预测面与下注面同源校准）；
    None=未校准透传（含 hhad/ttg 模型侧=原始比分矩阵，不进校准）。
    """
    candidates: list[_Candidate] = []
    if "had" in params.markets:
        if had_probs is not None:
            had = had_probs
        elif matrix is not None:
            had = matrix.had()
        else:
            raise RuntimeError("had 候选缺少 calibrated had_probs 与比分矩阵")
        for sel in SELECTIONS:
            market_prob = 1.0 / jc_had[sel]
            if market_prob >= MIN_MARKET_PROB and jc_had[sel] <= params.max_sim_odds:
                candidates.append(
                    _Candidate(
                        match.ref,
                        match.sid,
                        "had",
                        sel,
                        jc_had[sel],
                        had[sel],
                        bucket=match.features,
                    )
                )
    if (
        matrix is not None
        and market_matrix is not None
        and ("hhad" in params.markets or "ttg" in params.markets)
    ):
        candidates.extend(_market_side_candidates(market_matrix, matrix, params, match))
    return candidates


@dataclass(frozen=True)
class _WeekContext:
    """一周下注上下文（结算与落库共享）。"""

    run_id: int
    competition: str
    placed_week: str
    results: dict[int, ResultFacts]


def _settle_and_store(
    conn: sqlite3.Connection,
    ctx: _WeekContext,
    *,
    kind: str,
    stake: float,
    legs: list[_Candidate],
    kelly: float,
) -> float:
    """用 M1 Settlement 引擎结算一注并落库；返回 profit。"""
    specs = [
        LegSpec(
            fixture_id=leg.match_ref,
            market_code=leg.market_code,
            selection_code=leg.selection_code,
            locked_odds=leg.odds,
            goal_line=leg.goal_line,
        )
        for leg in legs
    ]
    outcome = settle_fixed_bet(stake, specs, ctx.results)
    if not outcome.settled:
        raise RuntimeError("回测注单出现未结算状态(历史赛果应完整)")
    profit = round(outcome.profit, 2)
    conn.execute(
        """
        INSERT INTO backtest_bets
        (run_id, kind, competition, placed_week, stake, legs, ev, kelly,
         status, payout, profit, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ctx.run_id,
            kind,
            ctx.competition,
            ctx.placed_week,
            stake,
            json.dumps(
                [
                    {
                        "match_key": leg.match_key,
                        "market_code": leg.market_code,
                        "selection_code": leg.selection_code,
                        "odds": leg.odds,
                        "model_prob": leg.model_prob,
                        "goal_line": leg.goal_line,
                    }
                    for leg in legs
                ],
                ensure_ascii=False,
            ),
            round((legs[0].ev if kind == "single" else _parlay_ev(legs)), 6),
            round(kelly, 6),
            outcome.status,
            round(outcome.payout, 2),
            profit,
            json.dumps(
                {
                    "notes": outcome.notes,
                    "legs": [
                        {"hit": leg.hit, "void": leg.void} for leg in outcome.legs
                    ],
                },
                ensure_ascii=False,
            ),
        ),
    )
    return profit


def _parlay_ev(legs: list[_Candidate]) -> float:
    """串关联合 EV（一笔）：∏p × ∏o − 1。"""
    prob = 1.0
    odds = 1.0
    for leg in legs:
        prob *= leg.model_prob
        odds *= leg.odds
    return prob * odds - 1.0


@dataclass
class _CalibrationState:
    """
    联赛作用域校准状态（票 01：walk-forward 冻结协议的载体）。

    历史只累积**原始**（未校准）三向，防校准套校准漂移；本周预测用
    上周及更早历史拟合后冻结（本周赛果不进拟合=PIT）。
    """

    calibrator: Calibrator
    history: list[tuple[dict[str, float], str]] = field(default_factory=list)

    def fit_for_week(self, params: BacktestParams) -> Calibrator | None:
        """热身充分→尾随窗拟合返回冻结校准器；冷启动→None（透传）。"""
        if len(self.history) < params.calibration_min_samples:
            return None
        window = (
            self.history[-params.calibration_window :]
            if params.calibration_window > 0
            else self.history
        )
        self.calibrator.fit(window)
        return self.calibrator

    def record(self, had: dict[str, float], ftr: str) -> None:
        """一场的原始三向+赛果入史（本周冻结完毕后调用）。"""
        self.history.append((had, ftr))


@dataclass
class _WeekLayers:
    """一周冻结的模型层变换（校准器+融合 α+判别模型；None=透传）。"""

    calibrator: Calibrator | None = None
    alpha: float | None = None
    residual: ResidualModel | None = None

    def prefused(self, had: dict[str, float]) -> dict[str, float]:
        """原始三向 → 校准（融合阶段的输入表示）。"""
        return self.calibrator.apply(had) if self.calibrator is not None else had

    def fused(
        self, had: dict[str, float], fair_probs: dict[str, float]
    ) -> dict[str, float]:
        """原始三向 → 校准 → 融合（判别前的链头；全透传时恒等）。"""
        out = self.prefused(had)
        if self.alpha is not None:
            out = fuse(out, fair_probs, self.alpha)
        return out

    def finalize(
        self, fused: dict[str, float], features: np.ndarray
    ) -> dict[str, float]:
        """融合后三向 → 判别调整（判别透传时恒等）。"""
        if self.residual is None:
            return fused
        return self.residual.apply(fused, features)


@dataclass
class _LayerState:
    """
    联赛作用域模型层状态（票 01 校准 + 票 02 融合 + 票 03 判别，同冻结协议）。

    prepare_week 拟合冻结挂 current（本周赛果不进拟合=PIT）；record 在
    本周全部预测落库后入史。校准历史=原始三向（防套娃漂移）；融合
    历史=融合前（校准后）三向——训练输入阶段与应用输入阶段一致
    （report-audit-20261027 票 01）；判别历史=（特征, 融合后三向, 赛果）。
    """

    cal: _CalibrationState | None
    fusion: FusionState | None
    residual: ResidualState | None
    current: _WeekLayers = field(default_factory=_WeekLayers)

    def prepare_week(
        self,
        params: BacktestParams,
        week_era: str,
        result: BacktestResult,
        *,
        competition: str,
        week_key: str,
    ) -> None:
        """拟合本周冻结层挂 current；冷启动计数（单位=周）。"""

        def skip_week(key: str) -> None:
            result.skipped[key] = result.skipped.get(key, 0) + 1

        calibrator = None
        if self.cal is not None:
            calibrator = self.cal.fit_for_week(params)
            if calibrator is None:
                skip_week("calibration_cold_weeks")
        alpha = None
        if self.fusion is not None:
            alpha = self.fusion.fit_for_week(week_era)
            if alpha is None:
                skip_week("fusion_cold_weeks")
            else:
                self.fusion.log_week(
                    {
                        "competition": competition,
                        "week": week_key,
                        "era": week_era,
                        "alpha": alpha,
                    }
                )
        residual_model = None
        if self.residual is not None:
            residual_model = self.residual.fit_for_week()
            if residual_model is None:
                skip_week("residual_cold_weeks")
        self.current = _WeekLayers(
            calibrator=calibrator, alpha=alpha, residual=residual_model
        )

    def record(
        self,
        had_raw: dict[str, float],
        had_prefused: dict[str, float],
        had_fused: dict[str, float],
        fair_probs: dict[str, float],
        ftr: str,
        era: str,
        features: np.ndarray,
    ) -> None:
        """
        一场入史（本周冻结完毕后调用；features 供判别层学习）。

        融合史=融合前（校准后）三向 had_prefused——与 fuse() 的应用
        输入同阶段（训练/应用输入空间一致，report-audit-20261027 票 01）。
        """
        if self.cal is not None:
            self.cal.record(had_raw, ftr)
        if self.fusion is not None:
            self.fusion.record(had_prefused, fair_probs, ftr, era)
        if self.residual is not None:
            self.residual.record(features, had_fused, ftr)


def _model_probs(
    match: GoldMatch,
    model: _ModelSide,
    fair_probs: dict[str, float],
) -> tuple[ScoreMatrix | None, dict[str, float]] | None:
    """模型侧预测（GBM 无矩阵；DC ρ 越界 → None 计跳过）。"""
    if model.gbm is not None:
        feats = feature_row(
            model.gbm.lag_face.get(match.sid, {}),
            fair_probs,
            match.features._asdict(),
            jc=None if match.jc is None else match.jc.feature_dict(),
        )
        return None, model.gbm.artifact.predict(feats)
    if model.artifact is None:
        raise ValueError("dc/gbm 工件双双缺席（walk 层接线错误）")
    artifact = model.artifact
    try:
        matrix = artifact.predict(match.home, match.away)
    except ValueError:
        # 小训练池 ρ 数值越界 → 该场不产生预测/候选
        return None
    return matrix, matrix.had()


def _provenance(model: _ModelSide) -> tuple[str, str]:
    """预测行溯源（指纹+训练窗尾；GBM 优先）。"""
    if model.gbm is not None:
        gbm = model.gbm
        return gbm.artifact.data_fingerprint, gbm.artifact.train_window_end
    if model.artifact is None:
        raise ValueError("dc/gbm 工件双双缺席（walk 层接线错误）")
    artifact = model.artifact
    return artifact.data_fingerprint, artifact.train_window_end


def _record_week_predictions(
    conn: sqlite3.Connection,
    run_id: int,
    week_rows: list[GoldMatch],
    model: _ModelSide,
    params: BacktestParams,
    result: BacktestResult,
    layer_state: _LayerState,
) -> dict[int, list[_Candidate]]:
    """逐场落预测行并构造候选单关；返回 ref → candidates。"""

    def skip(key: str) -> None:
        result.skipped[key] = result.skipped.get(key, 0) + 1

    candidates_by_match: dict[int, list[_Candidate]] = {}
    trained_teams = model.artifact.teams if model.artifact is not None else None
    for match in week_rows:
        if trained_teams is not None and (
            match.home not in trained_teams or match.away not in trained_teams
        ):
            skip("untrained_teams")
            continue
        # W0-3 Bug 4：决策时点定价/特征/选注统一使用 ≤ SaleStop 基准，
        # 与收盘 CLV 基准（fair_probs_from_gold）严格分离。
        fair = decision_fair_probs_from_gold(match, fair_source=params.fair_source)
        if fair is None or fair[1] == "psh_overnight":
            skip("no_fair_baseline")
            continue
        fair_probs, source = fair
        # Existing SQLite CHECK records the provider family. Record the
        # decision clock in run_params and never mislabel PSH as a close.
        fair_source = {
            "salestop_anchor": "traj_anchor",
            "salestop_cons": "traj_cons",
        }.get(source, source)
        fingerprint, window_end = _provenance(model)
        predicted = _model_probs(match, model, fair_probs)
        if predicted is None:
            skip("predict_failed")
            continue
        matrix, had = predicted
        features = feature_vector(match.features)
        had_fused = layer_state.current.fused(had, fair_probs)
        had_out = layer_state.current.finalize(had_fused, features)
        ftr = _ftr(match.fthg, match.ftag)
        conn.execute(
            """
            INSERT INTO backtest_predictions
            (run_id, match_key, competition, season, match_date,
             home_team, away_team, era, ftr, had_probs, fair_probs,
             fair_source, model_fingerprint, train_window_end)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id,match_key) DO NOTHING
            """,
            (
                run_id,
                match.sid,
                match.competition,
                match.season,
                match.match_date,
                match.home,
                match.away,
                match.era,
                ftr,
                json.dumps(had_out),
                json.dumps(fair_probs),
                fair_source,
                fingerprint,
                window_end,
            ),
        )
        result.predictions += 1
        # 融合史存融合前（校准后）三向（训练/应用同输入空间，票 01）；
        # 判别史存融合后（判别前）三向——判别不学在自己的输出上
        layer_state.record(
            had,
            layer_state.current.prefused(had),
            had_fused,
            fair_probs,
            ftr,
            match.era,
            features,
        )
        jc_had = simulated_jc_odds(fair_probs, params.haircut)
        market_matrix = None
        if matrix is None:
            if "hhad" in params.markets or "ttg" in params.markets:
                skip("gbm_no_matrix_skips")  # GBM had-only 诚实范围
        elif "hhad" in params.markets or "ttg" in params.markets:
            market_matrix = market_side_matrix(match, fair_probs)
            if market_matrix is None:
                skip("no_market_side")  # 无干净 OU 线/联合反推失败
        candidates_by_match[match.ref] = _candidates_for_match(
            matrix,
            jc_had,
            params,
            match,
            market_matrix=market_matrix,
            # 未冻结时 had_out 即原始三向，直传语义不变
            had_probs=had_out,
        )
    return candidates_by_match


LATE_MOVE_EPS = 0.005  # 临场位移死区（小于此视为市场未动）
BUCKET_FILTER_PREDICATE = (
    "had: late_move_h 与 selection 同号（H→pos/A→neg）或 |late_move_h|<0.005；"
    "hhad/ttg: ah_line_drift 与 late_move_h 同号（线移与价移一致）"
)


def _bucket_gate(cand: _Candidate) -> bool:
    """错价桶门控谓词（票 04；全文入 run params 可复现）。"""
    b = cand.bucket
    if cand.market_code == "had":
        move = b.late_move_h
        if move is None:
            return False
        if cand.selection_code == "h":
            return move > LATE_MOVE_EPS
        if cand.selection_code == "a":
            return move < -LATE_MOVE_EPS
        return abs(move) < LATE_MOVE_EPS  # d：市场未动
    drift = b.ah_line_drift
    move = b.late_move_h
    if drift is None or move is None:
        return False
    return drift * move > 0  # 线移与主队价移同号


def _random_gate(cand: _Candidate) -> bool:
    """
    同注量随机门（sid+selection 哈希 < 阈值；确定性）。

    标定口径=对齐 buckets 臂注量（附录⑨勘误：此前 docstring 写"同接受
    率"，门控对齐的是注量；两臂接受率相等是票面不变量，见下方标定注）。
    """
    digest = hashlib.sha256(
        f"{cand.match_key}:{cand.market_code}:{cand.selection_code}".encode()
    ).digest()
    return digest[0] < RANDOM_GATE_THRESHOLD


# 标定于 buckets 门真树实测接受率 2.17%（4188/193333，run=14）——
# 两臂同接受率是票面不变量（不对齐=门槛削减收益冒充特征收益）
RANDOM_GATE_THRESHOLD = 21  # 标定两轮：对齐 buckets 臂注量（run=14 4188 注）


def _place_week_bets(
    conn: sqlite3.Connection,
    ctx: _WeekContext,
    candidates_by_match: dict[int, list[_Candidate]],
    params: BacktestParams,
    result: BacktestResult,
) -> None:
    """单关下注（EV ≥ τ + 1/4 Kelly 封顶）+ 每周每联赛至多一笔 2串1。"""
    gate: Callable[[_Candidate], bool] | None = None
    if params.bet_filter == "buckets":
        gate = _bucket_gate
    elif params.bet_filter == "random":
        gate = _random_gate
    qualified: list[_Candidate] = []
    for match_candidates in candidates_by_match.values():
        for cand in match_candidates:
            if gate is not None and not gate(cand):
                result.skipped["bet_filter_rejected"] = (
                    result.skipped.get("bet_filter_rejected", 0) + 1
                )
                continue
            stake, kelly = kelly_stake(cand.model_prob, cand.odds, params)
            if cand.ev < params.ev_threshold or stake <= 0:
                continue
            qualified.append(cand)
            profit = _settle_and_store(
                conn, ctx, kind="single", stake=stake, legs=[cand], kelly=kelly
            )
            result.bets += 1
            result.staked += stake
            result.profit += profit
    if not params.parlay2 or len(qualified) < _MIN_PARLAY_SINGLES:
        return
    ordered = sorted(qualified, key=lambda c: c.ev, reverse=True)
    first = ordered[0]
    second = next((c for c in ordered[1:] if c.match_ref != first.match_ref), None)
    if second is None:
        return
    legs = [first, second]
    joint_prob = first.model_prob * second.model_prob
    joint_odds = first.odds * second.odds
    stake, kelly = kelly_stake(joint_prob, joint_odds, params)
    if _parlay_ev(legs) < params.ev_threshold or stake <= 0:
        return
    profit = _settle_and_store(
        conn, ctx, kind="parlay2", stake=stake, legs=legs, kelly=kelly
    )
    result.bets += 1
    result.staked += stake
    result.profit += profit


VALID_MARKETS = frozenset({"had", "hhad", "ttg"})
VALID_MODELS = ("dc", "gbm")
VALID_BET_FILTERS = ("off", "buckets", "random")
# 票 08 调参档位：off=缺省不变；grid=prereg 冻结 9 格（gbm_model 常量即冻结值）
VALID_GBM_TUNINGS = ("off", "grid")
# 票 36 JC 特征档位：off=缺省特征面不变；on=GBM 面+JC_GBM_FEATURES
VALID_JC_FEATURES = ("off", "on")
# hhad 并列臂枚举（hhad-impl I-04 注册面；消费接线未开——见 BacktestParams.hhad_arm 注）
VALID_HHAD_ARMS = ("off", "skellam", "gbm_linecond")


def _validate_gbm_tuning(params: BacktestParams) -> None:
    """GBM 调参档 fail-loud（票 08：档位值+模型线匹配，开跑前拒绝）。"""
    if params.gbm_tuning not in VALID_GBM_TUNINGS:
        raise ValueError(
            f"未知 GBM 调参档 {params.gbm_tuning!r}（合法: {list(VALID_GBM_TUNINGS)}）"
        )
    if params.gbm_tuning != "off" and params.model != "gbm":
        raise ValueError("gbm_tuning 仅 model=gbm 可用（票 08：DC 对照臂同车不调参）")


def _validate_jc_features(params: BacktestParams) -> None:
    """JC 特征档 fail-loud（票 36：档位值+模型线匹配+桥路径必填）。"""
    if params.jc_features not in VALID_JC_FEATURES:
        raise ValueError(
            f"未知 JC 特征档 {params.jc_features!r}（合法: {list(VALID_JC_FEATURES)}）"
        )
    if params.jc_features == "on":
        if params.model != "gbm":
            raise ValueError(
                "jc_features=on 仅 model=gbm 可用（票 36：DC 对照臂不消费价格特征）"
            )
        if not params.jc_bridge_db:
            raise ValueError("jc_features=on 须填 jc_bridge_db（jc_srct_identity 桥）")


def _validate_hhad_arm(params: BacktestParams) -> None:
    """Hhad 并列臂 fail-loud（hhad-impl I-04：枚举合法+接线闸门）。"""
    if params.hhad_arm not in VALID_HHAD_ARMS:
        raise ValueError(
            f"未知 hhad 并列臂 {params.hhad_arm!r}（合法: {list(VALID_HHAD_ARMS)}）"
        )
    if params.hhad_arm != "off":
        raise ValueError(
            f"hhad_arm={params.hhad_arm!r} 接线未开：预冻结门"
            + "（evaluation.hhad_replay，prereg=docs/plans/hhad-model-"
            + "20261115/spec.md §4）判读词 A 落地前 fail-closed"
            + "（spec §2.5 三硬律之二）"
        )


def _validate_layer_params(params: BacktestParams) -> None:
    """模型层参数 fail-loud（correctness F2：开跑前拒绝，不半路炸 run）。"""
    if params.calibration not in CALIBRATION_KINDS:
        raise ValueError(
            f"未知校准 {params.calibration!r}（合法: {list(CALIBRATION_KINDS)}）"
        )
    if params.fusion not in FUSION_MODES:
        raise ValueError(f"未知融合 {params.fusion!r}（合法: {list(FUSION_MODES)}）")
    if params.residual not in RESIDUAL_MODES:
        raise ValueError(
            f"未知判别层 {params.residual!r}（合法: {list(RESIDUAL_MODES)}）"
        )
    if params.model not in VALID_MODELS:
        raise ValueError(f"未知模型线 {params.model!r}（合法: {list(VALID_MODELS)}）")
    _validate_gbm_tuning(params)
    _validate_jc_features(params)
    _validate_hhad_arm(params)
    if params.bet_filter not in VALID_BET_FILTERS:
        raise ValueError(
            f"未知下注过滤 {params.bet_filter!r}（合法: {list(VALID_BET_FILTERS)}）"
        )
    for enabled, min_samples, window, name in (
        (
            params.calibration != "off",
            params.calibration_min_samples,
            params.calibration_window,
            "calibration",
        ),
        (
            params.fusion != "off",
            params.fusion_min_samples,
            params.fusion_window,
            "fusion",
        ),
        (
            params.residual != "off",
            params.residual_min_samples,
            params.residual_window,
            "residual",
        ),
    ):
        if not enabled:
            continue
        if min_samples < MIN_FIT_SAMPLES:
            raise ValueError(
                f"{name}_min_samples 须 ≥{MIN_FIT_SAMPLES}（拟合最少样本）"
            )
        if window < 0 or window == 1:
            raise ValueError(f"{name}_window 须为 0（全历史）或 ≥2")


def _validate_window(params: BacktestParams) -> None:
    """窗口日期+玩法+模型层 fail-loud（坏值不得静默变成零候选/静默前视）。"""
    invalid = set(params.markets) - VALID_MARKETS
    if invalid:
        raise ValueError(f"未知玩法 {sorted(invalid)}（合法: {sorted(VALID_MARKETS)}）")
    _validate_layer_params(params)
    for name, value in (("start", params.start), ("end", params.end)):
        if value is None:
            continue
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{name}={value!r} 非法：须零填充 YYYY-MM-DD") from exc


@dataclass(frozen=True)
class _ModelSide:
    """模型侧二选一捆（dc 工件或 gbm 周上下文）。"""

    artifact: DCArtifact | None = None
    gbm: _GbmWeek | None = None


@dataclass(frozen=True)
class _GbmWeek:
    """一周 GBM 侧上下文（工件 + lag 面 + 训练史引用）。"""

    artifact: GBMArtifact
    lag_face: dict[str, dict[str, float | None]]
    pool: list[tuple[dict[str, float | None], str]]


class _WeekFitFailed(GoalxError):
    """周拟合失败（样本不足/数值不可辨识）——walk 层计数跳过。"""

    default_http_status = 500


def _fit_week_model(
    params: BacktestParams,
    competition: str,
    pool: list[TrainingRow],
    gbm_pool: list[tuple[dict[str, float | None], str]],
    cutoff: str,
    *,
    week_key: str,
    week_era: str,
) -> tuple[DCArtifact | None, GBMArtifact | None, dict[str, object] | None]:
    """
    按模型线拟合本周工件（dc=DC；gbm=lightgbm，票 08 可选窗内调参）。

    调参轮第三返回值=逐周调参日志行（off 调参=None）：池不足门槛回退
    历史固定形态（fallback=True，拟合行为与 off 逐字节同旧）；胜出配置
    按 best_iteration 定轮数在全池复拟合（prereg §1.2）。票 36：
    jc_features=on 时 GBM 特征面=GBM_FEATURES+JC_GBM_FEATURES（off 缺省
    同旧），调参与复拟合同面。
    """
    feature_names: tuple[str, ...] = (
        GBM_FEATURES + JC_GBM_FEATURES if params.jc_features == "on" else GBM_FEATURES
    )
    try:
        if params.model == "gbm":
            if params.gbm_tuning != "grid":
                return (
                    None,
                    fit_gbm_model(
                        gbm_pool,
                        train_window_end=cutoff,
                        feature_names=feature_names,
                    ),
                    None,
                )
            entry: dict[str, object] = {
                "week": week_key,
                "competition": competition,
                "era": week_era,
                "n_pool": len(gbm_pool),
                "fallback": False,
            }
            choice: GBMTuningChoice | None = tune_gbm_model(
                gbm_pool, feature_names=feature_names
            )
            if choice is None:
                entry["fallback"] = True
                artifact = fit_gbm_model(
                    gbm_pool, train_window_end=cutoff, feature_names=feature_names
                )
                return None, artifact, entry
            entry |= {
                "learning_rate": choice.learning_rate,
                "num_leaves": choice.num_leaves,
                "min_data_in_leaf": choice.min_data_in_leaf,
                "best_iteration": choice.best_iteration,
                "val_logloss": round(choice.val_logloss, 6),
            }
            artifact = fit_gbm_model(
                gbm_pool,
                train_window_end=cutoff,
                learning_rate=choice.learning_rate,
                num_leaves=choice.num_leaves,
                min_data_in_leaf=choice.min_data_in_leaf,
                num_boost_round=choice.best_iteration,
                feature_names=feature_names,
            )
            return None, artifact, entry
        return (
            fit_dc_model(
                pool,
                competition=competition,
                half_life_days=params.half_life_days,
            ),
            None,
            None,
        )
    except ValueError as exc:
        raise _WeekFitFailed(str(exc)) from exc


def _gbm_pool_advance(
    params: BacktestParams,
    lag_face: dict[str, dict[str, float | None]] | None,
    row: GoldMatch,
    gbm_pool: list[tuple[dict[str, float | None], str]],
) -> bool:
    """
    GBM 训练史与 DC 池同步推进（票 02：cutoff 前场次入 gbm_pool）。

    返回该行是否进了 gbm_pool（有公平基准才算样本）——调用方据此记折成员
    （GBM 线的折成员=实际进样本的行，而非 walk 训练池全体）。
    """
    if params.model != "gbm" or lag_face is None:
        return False
    # W0-3 Bug 4 / 审查 W6：训练与预测统一使用 ≤ SaleStop 决策基准，防前视偏差
    fair = decision_fair_probs_from_gold(row, fair_source=params.fair_source)
    if fair is None:
        return False
    gbm_pool.append(
        (
            feature_row(
                lag_face.get(row.sid, {}),
                fair[0],
                row.features._asdict(),
                jc=None if row.jc is None else row.jc.feature_dict(),
            ),
            _ftr(row.fthg, row.ftag),
        )
    )
    return True


def _advance_training(
    params: BacktestParams,
    lag_face: dict[str, dict[str, float | None]] | None,
    row: GoldMatch,
    pool: list[TrainingRow],
    gbm_pool: list[tuple[dict[str, float | None], str]],
    members: list[GoldMatch],
) -> None:
    """
    一场入训练池：DC 行、GBM 样本与折成员同一游标推进。

    折成员=模型线实际拟合所用的行——DC 线=训练池全体；GBM 线=其中有
    公平基准、进了 gbm_pool 的行（``_gbm_pool_advance`` 的样本准入）。
    """
    pool.append(
        TrainingRow(
            match_date=row.match_date,
            home_team=row.home,
            away_team=row.away,
            fthg=row.fthg,
            ftag=row.ftag,
        )
    )
    if params.model != "gbm" or _gbm_pool_advance(params, lag_face, row, gbm_pool):
        members.append(row)


# ---- 训练折留痕（qdr2 票 01：折可独立回读） ----
# 此前每折只余预测行上的 model_fingerprint/train_window_end（成员只有哈希、
# thin_train/fit_failed 的周一行都没有），折不可独立回读。现每个决策周一折
# 落 backtest_folds（研究库 v13，append-only）：训练截止、成员清单、成员数、
# 模型身份、特征/标签/输入版本、拒绝理由。

#: 成员清单 sidecar 子目录（语料树 reports/ 下——anchor_sentinel/quality_gate
#: 同一约定：报告产物落 ``store.root / "reports" / ...``）
FOLD_MEMBERS_SUBDIR = "backtest-folds/members"
#: 成员清单形状版本（sidecar 首行 ``{"schema": N}``；结构变了换号）
FOLD_MEMBERS_SCHEMA = 1
#: ``input_versions`` JSON 的形状版本（结构变了换号）
FOLD_INPUT_VERSIONS_SCHEMA = 1
#: 拟合标签的赛果真来源：gold match_features 的 home/away_goals 逐行取自
#: silver fixture_universe（data/gold.py fetch_fixtures→_assemble_row），
#: gold _meta.input_digests 以本键钉其内容摘要
LABEL_SOURCE_DATASET = "srct/fixture_universe"
#: 成员清单单元的列序（sidecar 每行=按此序的 JSON 数组）
_MEMBER_KEYS = ("match_date", "home", "away", "fthg", "ftag", "sid")
#: 逐场标签版本 sidecar 子目录（quant-data-repair 票 01：成员清单旁，同一套
#: 内容寻址舞步——逐场明细不进 SQLite 行，折行只留指针）
FOLD_LABELS_SUBDIR = "backtest-folds/labels"
#: 逐场标签版本清单形状版本（sidecar 首行 ``{"schema": N, "keys": [...]}``）
FOLD_LABELS_SCHEMA = 1
#: 标签版本单元的列序；``result``=运行面正式赛果事实及其派生读数（无已确认链=None）
_LABEL_KEYS = (
    "match_date",
    "home",
    "away",
    "sid",
    "fthg",
    "ftag",
    "label_sha",
    "result",
)
#: sidecar gzip 级别：成员行实测 6 级与缺省 9 级压缩比相同（约 5.6x）、快三倍
_MEMBERS_GZIP_LEVEL = 6
#: 调参周进 GBM 模型身份的超参键（gbm_tuning_log 行的子集）
_GBM_IDENTITY_KEYS = (
    "learning_rate",
    "num_leaves",
    "min_data_in_leaf",
    "best_iteration",
)


def _canonical_json(value: object) -> str:
    """规范化 JSON（定键序+紧凑分隔符）：同内容必同串，供摘要与列内 JSON。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def feature_version(params: BacktestParams, versions: Mapping[str, str]) -> str:
    """
    特征定义版本（折级显式特征版本）：模型线消费的特征定义+实现版本的摘要。

    只钉**定义**不钉数据——追加数据不变；特征列集/公平链/实现或依赖版本
    变了必变。DC 线只吃赛果行（身份+比分=TrainingRow 列）；GBM 线=
    GBM_FEATURES（jc_features=on 追加 JC_GBM_FEATURES）+ 按 fair_source
    正典链派生的公平概率。特征代码本身的重构由 run params 的
    run_fingerprint.git 解释（implementation_versions 只到包版本）。
    """
    spec: dict[str, object] = {"model": params.model}
    if params.model == "gbm":
        spec["features"] = list(
            GBM_FEATURES + JC_GBM_FEATURES
            if params.jc_features == "on"
            else GBM_FEATURES
        )
        spec["fair_source"] = params.fair_source
    else:
        spec["features"] = [f.name for f in fields(TrainingRow)]
    spec["versions"] = dict(versions)
    return hashlib.sha256(_canonical_json(spec).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class _FoldProvenance:
    """
    Run 级折溯源（见 ``_fold_provenance``）：各折共用的版本戳与 sidecar 根。

    ``label_base``=数据集级标签版本（各折同一份）；``label_facts``=成员 sid 在
    运行面的正式赛果事实（逐场标签版本的运行面侧证据，没有的 sid 不入）——
    逐场那一份随折成员不同，在 ``_record_fold`` 里按折落 sidecar。
    """

    root: Path  # 语料树根（members_ref 的相对基准）
    versions: dict[str, str]
    feature_version: str
    label_base: dict[str, Any]
    input_versions: str  # 规范化 JSON
    label_facts: Mapping[str, data_results.LabelFacts] = field(default_factory=dict)


@dataclass(frozen=True)
class _Fold:
    """一个决策折的身份与成员（训练截止时刻的快照）。"""

    run_id: int
    competition: str
    week_key: str
    cutoff: str  # 训练截止日（周最早比赛日−1）
    members: tuple[GoldMatch, ...]  # 模型线实际拟合所用的行


def _fold_provenance(
    store: CorpusStore,
    params: BacktestParams,
    gold_version: str | None,
    meta: Mapping[str, Any],
    label_facts: Mapping[str, data_results.LabelFacts],
) -> _FoldProvenance:
    """
    Run 级折溯源（开跑时读一次，各折共用）：本次运行实际读到的各输入版本。

    ``input_versions``=gold _meta（版本/构建戳/行数/成熟度基准日）+ gold 构建时
    钉的各输入 silver 内容摘要 + 运行时盘上各输入 silver 的 _meta（版本戳/
    构建戳——可能晚于 gold 构建所读的那一版，二者分列不混）+ 特征定义版本 +
    实现版本。运行库发布账（build_publications）如实置 null：evaluation 层
    在 importlinter 分层下不可达 data.publications（传递依赖 data.ingest），
    本 run 未读，不编造。拿不到的键一律 null（空语料/视图缺席/缺 _meta）。

    ``label_version``（数据集级，既有键不动）=拟合标签所依据的赛果快照：回测
    读的是 gold 快照里的比分行，gold _meta 的 srct/fixture_universe 内容摘要是
    「这一版赛果数据」的标识（赛果更正后 silver 重建→gold 重建→摘要必变）。
    逐场的标签版本另记（``label_version.per_match`` 指向内容寻址 sidecar，
    见 :func:`_fold_label_version`）：每个成员应用当时的比分 + 运行面正式赛果
    事实（来源/作废/发布/本机首见/修订数，有已确认链才有）各算一个内容摘要。
    """
    digests = meta.get("input_digests")
    gold_digests = dict(digests) if isinstance(digests, dict) else None
    # 盘上 Silver 的现行版本戳——是 run 开走时盘上的状态，不一定就是 gold 构建时
    # 读的那一版（两者分列：gold 读过的记在 gold_input_digests）
    silver_meta: dict[str, dict[str, object] | None] = {}
    for key in sorted(gold_digests or {}):
        provider, _, dataset = str(key).partition("/")
        current = silver.read_dataset_meta(store.silver_path(provider, dataset))
        silver_meta[str(key)] = current or None
    versions = implementation_versions()
    feature = feature_version(params, versions)
    gold_version = gold_version or (
        str(meta["gold_version"]) if meta.get("gold_version") is not None else None
    )
    # 与 run params 的 gold_version/gold_built_at 同口径（行集版本优先，退 _meta）
    gold = {
        "gold_version": gold_version,
        "built_at": meta.get("built_at"),
        "maturity_today": meta.get("maturity_today"),
        "rows": meta.get("rows"),
    }
    label = {
        "level": "dataset",
        "source": LABEL_SOURCE_DATASET,
        "digest": (gold_digests or {}).get(LABEL_SOURCE_DATASET),
        "gold_version": gold_version,
        "gold_built_at": meta.get("built_at"),
    }
    input_versions = {
        "schema": FOLD_INPUT_VERSIONS_SCHEMA,
        "gold": gold,
        "gold_input_digests": gold_digests,
        "silver_meta_on_disk": silver_meta,
        "feature_version": feature,
        "implementation": versions,
    }
    return _FoldProvenance(
        root=store.root,
        versions=versions,
        feature_version=feature,
        label_base=label,
        input_versions=_canonical_json(input_versions),
        label_facts=label_facts,
    )


def _members_payload(rows: Sequence[GoldMatch]) -> bytes:
    """
    折成员清单规范化字节（sidecar 原文=其 gzip；``members_sha256``=本字节 sha256）。

    JSONL：首行形状版本头，其后一行一成员，按 (match_date, home, away, sid)
    定序；单元=按 ``_MEMBER_KEYS`` 列序的 JSON 数组（比分=应用当时的标签）。
    """
    ordered = sorted(rows, key=lambda m: (m.match_date, m.home, m.away, m.sid))
    lines = [_canonical_json({"schema": FOLD_MEMBERS_SCHEMA})]
    lines += [
        json.dumps(
            [m.match_date, m.home, m.away, m.fthg, m.ftag, m.sid],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for m in ordered
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _write_sidecar(subdir: str, root: Path, payload: bytes, digest: str) -> str:
    """
    折证据清单落盘（内容寻址），返回相对 ``root`` 的路径。

    文件名=清单字节 sha256：同内容必同文件，跨 run 的同锚折共用一份（追加
    数据后重跑，较早折零增量）。已有同摘要文件即跳过（字节必同）。先落盘后
    插行：本函数正常返回时文件已在最终路径（tmp+rename 原子写，rename 前文件
    内容刷盘；目录项不额外 fsync——折行到逐联赛 checkpoint 才提交，真丢了
    目录项读口报 FileNotFoundError 而非静默），任何写盘失败在此上抛——该折
    不留行。gzip 头 mtime=0：同内容同字节，sidecar 自身可逐字节比对。
    """
    rel = Path("reports") / subdir / digest[:2] / f"{digest}.jsonl.gz"
    path = root / rel
    if path.exists():
        return rel.as_posix()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("wb") as fh:
            fh.write(gzip.compress(payload, compresslevel=_MEMBERS_GZIP_LEVEL, mtime=0))
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return rel.as_posix()


def _write_members_sidecar(root: Path, payload: bytes, digest: str) -> str:
    """成员清单 sidecar（:func:`_write_sidecar` 的成员目录版）。"""
    return _write_sidecar(FOLD_MEMBERS_SUBDIR, root, payload, digest)


def _first_seen_by_cutoff(first_seen_at: str | None, cutoff: str) -> bool | None:
    """本机首见是否不晚于训练截止日（首见缺席=None；按 UTC 日期比，取不上的不猜）。"""
    if not first_seen_at:
        return None
    return first_seen_at[:10] <= cutoff


def _label_cell(
    member: GoldMatch, facts: data_results.LabelFacts | None, cutoff: str
) -> dict[str, Any]:
    """
    一个成员的标签版本：应用当时的比分 + 运行面正式赛果事实 → 内容寻址摘要。

    ``label_sha`` 只盖**事实本身**（sid、比分、正式赛果的来源/作废/发布/首见/
    修订数）——不含折的截止、也不含 gold 构建戳：同一份事实在任何折、任何次
    重建下都是同一个版本，跨 run 比对才有意义。``result`` 里另带两个派生读数
    （比分与正式赛果是否一致、首见是否不晚于截止），不入摘要。
    """
    core: list[Any] = [member.sid, member.fthg, member.ftag]
    if facts is not None:
        core += [
            facts.fixture_id,
            facts.source,
            facts.void,
            facts.published_at,
            facts.first_seen_at,
            facts.created_at,
            facts.revisions,
            facts.home_goals,
            facts.away_goals,
        ]
    result: dict[str, Any] | None = None
    if facts is not None:
        result = {
            "fixture_id": facts.fixture_id,
            "home_goals": facts.home_goals,
            "away_goals": facts.away_goals,
            "source": facts.source,
            "void": facts.void,
            "published_at": facts.published_at,
            "first_seen_at": facts.first_seen_at,
            "created_at": facts.created_at,
            "revisions": facts.revisions,
            "score_matches": (facts.home_goals, facts.away_goals)
            == (
                member.fthg,
                member.ftag,
            ),
            "first_seen_by_cutoff": _first_seen_by_cutoff(facts.first_seen_at, cutoff),
        }
    return {
        "match_date": member.match_date,
        "home": member.home,
        "away": member.away,
        "sid": member.sid,
        "fthg": member.fthg,
        "ftag": member.ftag,
        "label_sha": hashlib.sha256(_canonical_json(core).encode()).hexdigest()[:16],
        "result": result,
    }


def _fold_label_version(prov: _FoldProvenance, fold: _Fold) -> str:
    """
    一折的 ``label_version``：数据集级键原样 + ``per_match`` 指向逐场标签版本 sidecar。

    sidecar 与成员清单同行序（(match_date, home, away, sid)），内容寻址——
    同成员同比分同事实的折跨 run 共用一份；``per_match.digest``=各成员
    ``label_sha`` 按行序再摘要，不读文件也能比两折的逐场标签版本是否全同。
    """
    ordered = sorted(fold.members, key=lambda m: (m.match_date, m.home, m.away, m.sid))
    cells = [_label_cell(m, prov.label_facts.get(m.sid), fold.cutoff) for m in ordered]
    lines = [_canonical_json({"schema": FOLD_LABELS_SCHEMA, "keys": _LABEL_KEYS})]
    lines += [
        json.dumps(
            [cell[key] for key in _LABEL_KEYS],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for cell in cells
    ]
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    sha256 = hashlib.sha256(payload).hexdigest()
    shas = "\n".join(str(cell["label_sha"]) for cell in cells)
    return _canonical_json(
        {
            **prov.label_base,
            "per_match": {
                "schema": FOLD_LABELS_SCHEMA,
                "ref": _write_sidecar(FOLD_LABELS_SUBDIR, prov.root, payload, sha256),
                "sha256": sha256,
                "n": len(cells),
                "with_result_facts": sum(1 for cell in cells if cell["result"]),
                "digest": hashlib.sha256(shas.encode()).hexdigest()[:16],
            },
        }
    )


def _record_fold(
    conn: sqlite3.Connection,
    prov: _FoldProvenance,
    fold: _Fold,
    *,
    status: str,
    reason: str | None = None,
    data_fingerprint: str | None = None,
    model_fingerprint: str | None = None,
) -> None:
    """
    一个决策折落一行（fit / thin_train / fit_failed 都落；未拟合折带 reason）。

    先写 sidecar 再插行（``_write_members_sidecar`` 失败即上抛，不留无
    sidecar 的行）。write-once：UNIQUE(run_id, competition, week_key) 撞键
    不动既有行——同 run 重走同内容幂等；成员不同=改写历史，fail-loud。
    ``train_window_start/end``=成员实际比赛日上下界（非 cutoff）。
    ``label_version``=数据集级键 + 逐场标签版本 sidecar 指针（两个 sidecar
    都先于行落盘）。
    """
    members = fold.members
    payload = _members_payload(members)
    digest = hashlib.sha256(payload).hexdigest()
    members_ref = _write_members_sidecar(prov.root, payload, digest)
    label_version = _fold_label_version(prov, fold)
    cur = conn.execute(
        """
        INSERT INTO backtest_folds
            (run_id, competition, week_key, status, cutoff, train_window_start,
             train_window_end, n_train, data_fingerprint, model_fingerprint,
             feature_version, label_version, input_versions, members_sha256,
             members_ref, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (run_id, competition, week_key) DO NOTHING
        """,
        (
            fold.run_id,
            fold.competition,
            fold.week_key,
            status,
            fold.cutoff,
            min((m.match_date for m in members), default=None),
            max((m.match_date for m in members), default=None),
            len(members),
            data_fingerprint,
            model_fingerprint,
            prov.feature_version,
            label_version,
            prov.input_versions,
            digest,
            members_ref,
            reason,
            utc_now_iso(),
        ),
    )
    if cur.rowcount == 0:
        existing = conn.execute(
            """
            SELECT members_sha256 FROM backtest_folds
            WHERE run_id = ? AND competition = ? AND week_key = ?
            """,
            (fold.run_id, fold.competition, fold.week_key),
        ).fetchone()
        if existing is None or str(existing[0]) != digest:
            where = f"run={fold.run_id} {fold.competition} {fold.week_key}"
            raise RuntimeError(
                f"backtest_folds 折已存在且成员不同（write-once 拒绝改写）：{where}"
            )


def _fold_model_fingerprint(
    artifact: DCArtifact | None,
    gbm: _GbmWeek | None,
    tuning_entry: Mapping[str, object] | None,
    versions: Mapping[str, str],
) -> str | None:
    """
    折的模型身份：训练数据指纹+模型配置+实现版本。

    与 ``data_fingerprint`` 分列——同数据不同配置是不同模型。DC 复用生产
    工件身份公式（``TrainingRun.artifact_id``：数据指纹+半衰期+bootstrap
    数+seed+实现版本；回测折无 bootstrap → n_bootstrap=0/seed=0，与同数据
    无 bootstrap 的生产工件同身份）。GBM 侧工件无身份公式，按同构定义：
    数据指纹（含特征集）+本周生效超参（调参周=胜出配置；固定形态=代码
    常量，不入）+实现版本。
    """
    if gbm is not None:
        spec: dict[str, object] = {
            "model": "gbm",
            "data_fingerprint": gbm.artifact.data_fingerprint,
            "versions": dict(versions),
        }
        if tuning_entry is not None and not tuning_entry.get("fallback"):
            spec["tuning"] = {key: tuning_entry.get(key) for key in _GBM_IDENTITY_KEYS}
        return hashlib.sha256(_canonical_json(spec).encode()).hexdigest()
    if artifact is None:
        return None
    return TrainingRun(base=artifact, versions=dict(versions)).artifact_id()


def _record_tuning_entry(result: BacktestResult, entry: dict[str, object]) -> None:
    """票 08：调参日志行入账——回退周计数留痕（非跳周，拟合照常）。"""
    if entry.get("fallback"):
        result.skipped["gbm_tuning_fallback_weeks"] = (
            result.skipped.get("gbm_tuning_fallback_weeks", 0) + 1
        )
    result.gbm_tuning_log.append(entry)


def _walk_competition(  # noqa: PLR0913 walk 入口面：联赛行集+参数+结果+滞后面+折溯源各一
    conn: sqlite3.Connection,
    run_id: int,
    competition: str,
    comp_rows: list[GoldMatch],
    params: BacktestParams,
    result: BacktestResult,
    lag_face: dict[str, dict[str, float | None]] | None = None,
    *,
    fold_prov: _FoldProvenance,
) -> None:
    """
    单联赛 walk-forward：训练池推进 + 周重估 + 预测/下注 + 每折落账。

    每个决策周（含 thin_train / fit_failed）落一行 backtest_folds（折成员
    见 ``_advance_training``）。窗口前的周不产生决策，不落折。
    """
    pool: list[TrainingRow] = []
    gbm_pool: list[tuple[dict[str, float | None], str]] = []  # GBM 特征-赛果史
    members: list[GoldMatch] = []  # 折成员（截止时刻的快照）
    ptr = 0
    # 校准/融合状态按联赛作用域（票 01/02：联赛逐个走全十年，跨联赛
    # 共享状态会用 A 联赛晚年校准 B 联赛早年=时序泄漏）；历史=本联赛
    # 周内累积；融合 α 轨迹入 result 供 run summary 落档
    layer_state = _LayerState(
        cal=(
            _CalibrationState(make_calibrator(params.calibration))
            if params.calibration != "off"
            else None
        ),
        fusion=(
            FusionState(
                mode=params.fusion,
                window=params.fusion_window,
                min_samples=params.fusion_min_samples,
            )
            if params.fusion != "off"
            else None
        ),
        residual=(
            ResidualState(
                mode=params.residual,
                window=params.residual_window,
                min_samples=params.residual_min_samples,
            )
            if params.residual != "off"
            else None
        ),
    )
    # ponytail: 每周全池重拟合（~11 联赛×~540 周，小时级 CLI 跑）；
    # 周间增量拟合是缓存投机，量级不适配再议
    for week_key, week_rows in group_by_week(comp_rows):
        week_dates = [m.match_date for m in week_rows]
        first_day = min(week_dates)
        # walk-forward cutoff 三份同构实现之一（票 11 注记，本处=周最早日−1）：
        # 研究面 xg_compare._weekly_walk_forward=开球时刻严格<，生产
        # dc_model.train_competition=as_of 当日（含）——三处口径差异是有意
        # 为之（各面数据语义不同，method-audit spec Out of Scope 裁不收敛），
        # 改动须三处同审。
        cutoff = (date.fromisoformat(first_day) - timedelta(days=1)).isoformat()
        while ptr < len(comp_rows) and comp_rows[ptr].match_date <= cutoff:
            _advance_training(params, lag_face, comp_rows[ptr], pool, gbm_pool, members)
            ptr += 1
        # 窗口门逐场施加（correctness F4）：整周跳过会丢跨 start 周内的
        # 窗口内场次；cutoff 仍按整周最早日算（窗口前行也不在训练池——
        # 同周比赛一律晚于 cutoff）
        in_window = [m for m in week_rows if m.match_date >= params.start]
        pre_start = len(week_rows) - len(in_window)
        if pre_start:
            result.skipped["pre_start_matches"] = (
                result.skipped.get("pre_start_matches", 0) + pre_start
            )
        if not in_window:
            continue
        # 截止时刻的折成员快照（元组=与后续推进隔离）
        fold = _Fold(run_id, competition, week_key, cutoff, tuple(members))
        # GBM consumes only market-qualified, PIT-valid rows. Its replay
        # membership must refer to exactly the sample used for this decision.
        n_effective = len(fold.members)
        if n_effective < params.min_train_matches:
            result.skipped["thin_train_weeks"] = (
                result.skipped.get("thin_train_weeks", 0) + 1
            )
            _record_fold(
                conn,
                fold_prov,
                fold,
                status="thin_train",
                reason=(
                    f"训练池 {n_effective} 行 < min_train_matches"
                    f" {params.min_train_matches}"
                ),
            )
            continue
        assert_no_lookahead(pool, week_dates)
        # 本周冻结层（票 01 校准 + 票 02 融合；era 混杂周记 mixed）——
        # era 先于拟合算（票 08：调参日志行需要周 era）
        week_eras = {m.era for m in in_window}
        week_era = next(iter(week_eras)) if len(week_eras) == 1 else "mixed"
        try:
            artifact, gbm_artifact, tuning_entry = _fit_week_model(
                params,
                competition,
                pool,
                gbm_pool,
                cutoff,
                week_key=week_key,
                week_era=week_era,
            )
        except _WeekFitFailed as exc:
            result.skipped["fit_failed_weeks"] = (
                result.skipped.get("fit_failed_weeks", 0) + 1
            )
            _record_fold(conn, fold_prov, fold, status="fit_failed", reason=str(exc))
            continue
        if tuning_entry is not None:
            _record_tuning_entry(result, tuning_entry)
        results = {
            m.ref: ResultFacts(home_goals=m.fthg, away_goals=m.ftag) for m in in_window
        }
        layer_state.prepare_week(
            params, week_era, result, competition=competition, week_key=week_key
        )
        gbm_week = (
            _GbmWeek(artifact=gbm_artifact, lag_face=lag_face or {}, pool=gbm_pool)
            if gbm_artifact is not None
            else None
        )
        model = _ModelSide(artifact=artifact, gbm=gbm_week)
        # 拟合折先于预测行落账（数据指纹与预测行 model_fingerprint 同值，可 join）
        _record_fold(
            conn,
            fold_prov,
            fold,
            status="fit",
            data_fingerprint=_provenance(model)[0],
            model_fingerprint=_fold_model_fingerprint(
                artifact, gbm_week, tuning_entry, fold_prov.versions
            ),
        )
        candidates_by_match = _record_week_predictions(
            conn,
            run_id,
            in_window,
            model,
            params,
            result,
            layer_state,
        )
        _place_week_bets(
            conn,
            _WeekContext(run_id, competition, week_key, results),
            candidates_by_match,
            params,
            result,
        )
    if layer_state.fusion is not None:
        result.alpha_log.extend(layer_state.fusion.alpha_log)
    if layer_state.residual is not None:
        result.residual_log.extend(layer_state.residual.weights_log)


def run_backtest(
    conn: sqlite3.Connection,
    duck_con: duckdb.DuckDBPyConnection,
    store: CorpusStore,
    params: BacktestParams,
    *,
    label: str,
    fingerprint_conn: sqlite3.Connection | None = None,
    members_root: Path | None = None,
) -> BacktestResult:
    """
    执行一次完整回测（run 维度隔离，同参数重跑产生新 run）。

    结算实时完成（历史赛果已知）；逐注记录 EV/Kelly/盈亏，走与纸面/实盘
    相同的 ``settle_fixed_bet`` 代码路径。数据面 = gold 快照：run params
    入档 gold 版本/构建戳/输入 digest 与成熟度基准日（gold 构建侧钉的
    口径，非 run 日）——重放差异由该组字段解释。

    ``members_root``=折成员清单 sidecar 的落盘根（缺省=语料树根）。期末
    隔离复算从语料树读 gold/silver 却不得往里写：同成员集的 sidecar 已在
    树里时内容寻址会静默跳过，成员不同就会落进生产语料——所以重跑另指
    一个根，读与写分开。只改 sidecar 落点，不动折账行。

    conn = 研究库连接（票 07② 人裁决①：backtest 表物理独立于运行面库，
    组合根注入；fingerprint_conn = 运行面库连接，供运行指纹 db 面描述
    系统身份，并供折成员读正式赛果事实（逐场标签版本的运行面侧证据，只读）
    ——缺席时两者都退用 conn。事务粒度（票 07②）：running
    行先提交（其他连接中途可见），逐联赛一短事务（回测进行中运行面库
    写入不被占——研究库分文件后更是零竞争面）。
    """
    _validate_window(params)
    jc_face: dict[str, JcHhadClose] | None = None
    jc_block: dict[str, Any] = {}
    if params.jc_features == "on":
        jc_face, jc_audit = build_jc_hhad_face(duck_con, Path(params.jc_bridge_db))
        jc_block = {
            "jc_gbm_features": list(JC_GBM_FEATURES),
            "jc_hhad_face": jc_audit | {"digest": face_digest(jc_face)},
        }
    matches, lag_rows, gold_version, view_status, duplicates, jc_coverage = (
        fetch_decade_matches(duck_con, params, jc_face=jc_face)
    )
    lag_rows.sort(key=lambda r: (r.kickoff, r.sid))  # 严格 lag 前提（升序）
    lag_face = build_lag_features(lag_rows)  # sid→滞后特征（票 02 旁路）
    # meta 后读（correctness F6）：行集与 _meta 两次独立读之间发生 gold
    # 重建时，版本不一致=溯源已漂移，警告暴露（独占窗口纪律下不应发生）
    meta = gold_reader.read_gold_meta(store)
    if (
        gold_version is not None
        and meta.get("gold_version") is not None
        and gold_version != meta.get("gold_version")
    ):
        logger.warning(
            "gold 版本漂移（行集 %s ≠ _meta %s）：重建与读取交错",
            gold_version,
            meta.get("gold_version"),
        )
    run_params = asdict(params) | {
        # 票 34：合成价实验明确标注，不得称真实陈盘回放；实现/依赖版本入档
        "price_model": "simulated_jc",
        "trajectory_clock": "source_published_by_sale_stop",
        "evidence_grade": (
            EvidenceGrade.BENCHMARK.value
            if params.fair_source != "auto"
            or params.jc_features == "on"
            or any(m.era != ERA_TRAJECTORY for m in matches)
            else EvidenceGrade.SOURCE.value
        ),
        "can_promote": False,
        "versions": implementation_versions(),
        "data_source": "gold/match_features",
        "gold_view": view_status,
        "gold_rows": len(matches),
        "gold_duplicate_sids": duplicates,
        "gold_version": gold_version or meta.get("gold_version"),
        "gold_built_at": meta.get("built_at"),
        "gold_maturity_today": meta.get("maturity_today"),
        "gold_input_digests": meta.get("input_digests"),
        # 票 36：JC 特征面覆盖账（on 臂；off=空 dict 不入档）
        **({"jc_hhad_coverage": jc_coverage} if jc_coverage else {}),
        **jc_block,
        # 票 06：运行指纹（git/deps/db/corpus 四面），隔离复现可对工件倒推输入
        "run_fingerprint": rfp.build_run_fingerprint(
            conn=fingerprint_conn if fingerprint_conn is not None else conn,
            store=store,
        ),
    }
    cur = conn.execute(
        """
        INSERT INTO backtest_runs (label, params, status, created_at)
        VALUES (?, ?, 'running', ?)
        """,
        (label, json.dumps(run_params, ensure_ascii=False), utc_now_iso()),
    )
    run_id = int(cur.lastrowid or 0)
    # running 先提交（票 07②）：进度面对其他连接即刻可见，不与后续计算
    # 同处一个跨全程长事务
    conn.commit()
    result = BacktestResult(run_id=run_id)
    try:
        by_comp: dict[str, list[GoldMatch]] = {}
        for match in matches:
            by_comp.setdefault(match.competition, []).append(match)
        # 折溯源在行走前读定（行集与 _meta 已读毕）：各折共用同一份版本戳。
        # 正式赛果事实按成员 sid 一次取齐（已确认链才作数；运行面没有这两张
        # 表=空表，逐场标签只余 gold 快照里的比分）
        label_facts = data_results.draw_result_facts_for_sids(
            fingerprint_conn if fingerprint_conn is not None else conn,
            [m.sid for m in matches],
        )
        fold_prov = _fold_provenance(store, params, gold_version, meta, label_facts)
        if members_root is not None:
            fold_prov = replace(fold_prov, root=members_root)
        for competition, comp_rows in by_comp.items():
            _walk_competition(
                conn,
                run_id,
                competition,
                comp_rows,
                params,
                result,
                lag_face=lag_face,
                fold_prov=fold_prov,
            )
            # 逐联赛 checkpoint 提交（票 07②）：单联赛一短事务
            conn.commit()
        conn.execute(
            """
            UPDATE backtest_runs
            SET status = 'done', finished_at = ?, summary = ? WHERE id = ?
            """,
            (
                utc_now_iso(),
                json.dumps(
                    {
                        "predictions": result.predictions,
                        "bets": result.bets,
                        "staked": round(result.staked, 2),
                        "profit": round(result.profit, 2),
                        # 同值双键（票 02 命名债）：metrics 体系 roi=等权，
                        # 本值是投入加权——新键正名，旧键并存写供存量读方
                        "roi": round(result.roi, 6),
                        "roi_stake_weighted": round(result.roi, 6),
                        "skipped": result.skipped,
                    }
                    | (
                        # 票 12 修订 1（人裁 A）：逐周 α 轨迹随聚合块落
                        # summary（weekly_log，含 α=0 周）——票 12 首跑证实
                        # 聚合面不落逐周行则 α 轨迹在保存面上不可重算
                        # （had_probs 为融合后三向，模型侧未持久化）
                        {
                            "fusion_alpha": alpha_survival(result.alpha_log)
                            | {"weekly_log": result.alpha_log}
                        }
                        if result.alpha_log
                        else {}
                    )
                    | (
                        {"residual": residual_weights_summary(result.residual_log)}
                        if result.residual_log
                        else {}
                    )
                    | (
                        # 票 08 correctness-review F2：逐周调参日志行按 prereg
                        # §5 承诺落 summary（weekly_log）——与 alpha_log 不进
                        # summary 的先例相反，票面承诺优先；聚合块照旧
                        {
                            "gbm_tuning": gbm_tuning_summary(result.gbm_tuning_log)
                            | {"weekly_log": result.gbm_tuning_log}
                        }
                        if result.gbm_tuning_log
                        else {}
                    ),
                    ensure_ascii=False,
                ),
                run_id,
            ),
        )
        conn.commit()
    except BaseException:
        # 中途失败：已提交的逐联赛行保留（与既有语义一致——失败前从未回滚
        # 过），run 标 failed 由读者判不完整。BaseException（correctness F3）：
        # running 先提交后，Ctrl-C（KeyboardInterrupt）也必须把 run 落到
        # failed——否则留下永久 running 僵尸行（SIGKILL 仍不可拦，读面按
        # created_at 陈旧度识别）
        conn.execute(
            "UPDATE backtest_runs SET status = 'failed', finished_at = ? WHERE id = ?",
            (utc_now_iso(), run_id),
        )
        conn.commit()
        raise
    return result


# 研究库历史回填（票 07②）：四表保 id 搬运；表名字面量（归属闸）；
# 字面量拼接只为行宽（同 model_layers 先例）。ON CONFLICT(id) DO NOTHING
# 只忽略主键撞号（correctness F5：OR IGNORE 会连 CHECK/NOT NULL 违反一并
# 静默吞）——SELECT 侧 WHERE true 是 SQLite 对带 SELECT 的 upsert 的
# 解析要求
_RESEARCH_BACKFILL_SQL: tuple[tuple[str, str], ...] = (
    (
        "backtest_runs",
        "INSERT INTO research.backtest_runs SELECT * FROM backtest_runs"  # noqa: S608
        + " WHERE true ON CONFLICT(id) DO NOTHING",
    ),
    (
        "backtest_predictions",
        "INSERT INTO research.backtest_predictions"  # noqa: S608
        + " SELECT * FROM backtest_predictions WHERE true"
        + " ON CONFLICT(id) DO NOTHING",
    ),
    (
        "backtest_bets",
        "INSERT INTO research.backtest_bets SELECT * FROM backtest_bets"  # noqa: S608
        + " WHERE true ON CONFLICT(id) DO NOTHING",
    ),
    (
        "backtest_metrics",
        "INSERT INTO research.backtest_metrics"  # noqa: S608
        + " SELECT * FROM backtest_metrics WHERE true"
        + " ON CONFLICT(id) DO NOTHING",
    ),
)


def backfill_research(
    conn: sqlite3.Connection, research_db_path: Path
) -> dict[str, int]:
    """
    运行面库 backtest 历史一次性搬入研究库（票 07② 人裁决①）。

    conn = 运行面库连接；研究库 ATTACH 为 research。id 保序（报告/工件
    引用的 run id 不漂移）；ON CONFLICT(id) 幂等可重跑。搬运后运行面库
    旧行只读留存。列形漂移（运行面新列而研究库 DDL 未跟）与历史行违反
    研究库 CHECK/NOT NULL 都会在此处声性报错而非静默截断（F5）。

    撞号守卫：研究库已有与运行面库不同源的 run（先跑过新回测——自增
    id 与历史 id 重叠但内容不同，或 id 不在历史集内）时直接拒绝，提示
    清空研究库重跑（一次性迁移，正常路径先 backfill 后回测；纯重跑的
    镜像行放行）。

    原子性（correctness F4）：守卫与四表搬运同处一个 BEGIN IMMEDIATE
    事务（对全部 attached 库取写锁）——并发新回测要么在守卫前落
    running 行（守卫看到不同源行→拒绝），要么 busy 等待清晰报错；
    守卫 SELECT 与搬运 INSERT 之间无窗口。代价：搬运期间并发回测会
    撞写锁报错——一次性迁移时段属可接受（清晰失败优于静默丢行）。
    """
    conn.execute("ATTACH ? AS research", (str(research_db_path),))
    copied: dict[str, int] = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        foreign = conn.execute(
            "SELECT COUNT(*) FROM research.backtest_runs AS r"  # noqa: S608
            + " WHERE NOT EXISTS (SELECT 1 FROM backtest_runs AS s"
            + " WHERE s.id = r.id AND s.label = r.label"
            + " AND s.created_at = r.created_at)"
        ).fetchone()
        if int(foreign[0]) > 0:
            raise RuntimeError(
                f"研究库存在 {int(foreign[0])} 条与运行面库不同源的 run——"
                + "先跑过新回测会与历史 id 撞号静默丢行；"
                + "请清空研究库后重跑本命令，再跑新回测"
            )
        for table, sql in _RESEARCH_BACKFILL_SQL:
            cur = conn.execute(sql)
            copied[table] = max(cur.rowcount, 0)
        conn.commit()
    finally:
        if conn.in_transaction:
            conn.rollback()
        conn.execute("DETACH research")
    return copied


def run_summary(conn: sqlite3.Connection, run_id: int) -> dict[str, Any] | None:
    """读取一次 run 的 summary JSON。"""
    row = conn.execute(
        "SELECT summary FROM backtest_runs WHERE id = ?", (run_id,)
    ).fetchone()
    if row is None or row["summary"] is None:
        return None
    summary: object = json.loads(row["summary"])
    if not isinstance(summary, dict):
        raise ValueError(
            f"backtest_runs.summary 不是 JSON object: {type(summary).__name__}"
        )
    return dict(summary)


#: ``fold_rows`` 每行的键序（JSON 列 label_version/input_versions 已解析为 dict）
_FOLD_ROW_KEYS = (
    "run_id",
    "competition",
    "week_key",
    "status",
    "cutoff",
    "train_window_start",
    "train_window_end",
    "n_train",
    "data_fingerprint",
    "model_fingerprint",
    "feature_version",
    "label_version",
    "input_versions",
    "members_sha256",
    "members_ref",
    "reason",
    "created_at",
)


def fold_rows(conn: sqlite3.Connection, run_id: int) -> list[dict[str, Any]]:
    """
    一次 run 的训练折账（按赛事/周定序；JSON 列已解析）。

    每行=一个决策周的一折（``run_summary`` 旁边的既有报告读口）：状态
    （fit / thin_train / fit_failed）、训练截止 ``cutoff``、成员数 ``n_train``、
    成员摘要与 sidecar 路径、特征/标签/输入版本；未拟合折带 ``reason``。
    成员清单经 ``read_fold_members`` 复原；fit 折的 ``data_fingerprint`` 与
    该周预测行的 ``model_fingerprint`` 同值（按赛事+周 join）。
    """
    rows: list[dict[str, Any]] = []
    for row in conn.execute(
        """
        SELECT run_id, competition, week_key, status, cutoff, train_window_start,
               train_window_end, n_train, data_fingerprint, model_fingerprint,
               feature_version, label_version, input_versions, members_sha256,
               members_ref, reason, created_at
        FROM backtest_folds WHERE run_id = ? ORDER BY competition, week_key
        """,
        (run_id,),
    ):
        item = {key: row[key] for key in _FOLD_ROW_KEYS}
        item["label_version"] = json.loads(str(row["label_version"]))
        item["input_versions"] = json.loads(str(row["input_versions"]))
        rows.append(item)
    return rows


def read_fold_members(
    store: CorpusStore, fold: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """
    按 ``members_ref`` 复原一折的成员清单（``fold_rows`` 的一行）。

    读 sidecar（相对语料树根）、校验解压字节的 sha256=``members_sha256``、
    按形状版本头解释；文件缺席抛 FileNotFoundError，摘要不符/形状版本不识
    抛 RuntimeError——证据坏了就报，不静默返回残缺清单。返回行按
    (match_date, home, away, sid) 定序，键=match_date/home/away/fthg/ftag/sid
    （比分=该折拟合当时应用的标签）。
    """
    path = store.root / str(fold["members_ref"])
    raw = gzip.decompress(path.read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    if digest != str(fold["members_sha256"]):
        raise RuntimeError(
            f"成员清单摘要不符：记 {fold['members_sha256']} 算 {digest}（{path}）"
        )
    lines = raw.decode("utf-8").splitlines()
    header: object = json.loads(lines[0]) if lines else None
    schema = header.get("schema") if isinstance(header, dict) else None
    if schema != FOLD_MEMBERS_SCHEMA:
        raise RuntimeError(f"成员清单形状版本不识：{schema!r}（{path}）")
    members: list[dict[str, Any]] = []
    for line in lines[1:]:
        cells = json.loads(line)
        if not isinstance(cells, list) or len(cells) != len(_MEMBER_KEYS):
            raise RuntimeError(f"成员清单行形状非法：{line!r}（{path}）")
        members.append(dict(zip(_MEMBER_KEYS, cells, strict=True)))
    return members


def folds_with_member(
    research: sqlite3.Connection, store: CorpusStore, sid: str
) -> list[dict[str, Any]]:
    """
    成员里含这一场的训练折（研究库 ``backtest_folds`` × 成员清单 sidecar；只读）。

    错链定位用（quant-data-repair 票 02）：折成员按源T sid 记，链撤了折不会
    自己走——这些折的拟合用过该场，是否受错链影响由人按链的性质裁。成员清单
    内容寻址，同一份 sidecar 跨 run 共用，按路径缓存只读一次；清单缺席或
    损坏的折抛上来（证据坏了就报，不静默略过）。
    """
    folds = research.execute(
        """
        SELECT run_id, competition, week_key, status, cutoff, n_train,
               members_sha256, members_ref, created_at
        FROM backtest_folds
        ORDER BY run_id, competition, week_key
        """
    ).fetchall()
    hits: list[dict[str, Any]] = []
    seen: dict[str, bool] = {}
    for row in folds:
        ref = str(row["members_ref"])
        if ref not in seen:
            seen[ref] = any(
                member["sid"] == sid for member in read_fold_members(store, row)
            )
        if seen[ref]:
            hits.append(
                {
                    "run_id": int(row["run_id"]),
                    "competition": str(row["competition"]),
                    "week_key": str(row["week_key"]),
                    "status": str(row["status"]),
                    "cutoff": str(row["cutoff"]),
                    "n_train": int(row["n_train"]),
                    "members_sha256": str(row["members_sha256"]),
                    "created_at": str(row["created_at"]),
                }
            )
    return hits


def read_fold_labels(
    store: CorpusStore, fold: Mapping[str, Any]
) -> list[dict[str, Any]] | None:
    """
    按 ``label_version.per_match`` 复原一折的逐场标签版本（``fold_rows`` 的一行）。

    与成员清单同行序（(match_date, home, away, sid)），逐行对应
    ``read_fold_members`` 的成员；键=match_date/home/away/sid/fthg/ftag/label_sha/
    result——``label_sha``=该成员所用标签的内容寻址版本（应用当时的比分 +
    运行面正式赛果事实），``result``=正式赛果事实及派生读数（没有已确认链
    =None）。读 sidecar、校验解压字节的 sha256=``per_match.sha256``、按形状
    版本头解释、条数对 ``per_match.n``；文件缺席抛 FileNotFoundError，摘要
    不符/形状版本不识/条数不符抛 RuntimeError——证据坏了就报，不返回残缺清单。
    ``None``=该折没有逐场标签版本（逐场留痕之前的旧行）：不猜，如实留空。
    """
    version = fold.get("label_version")
    per_match = version.get("per_match") if isinstance(version, Mapping) else None
    if not isinstance(per_match, Mapping):
        return None
    path = store.root / str(per_match["ref"])
    raw = gzip.decompress(path.read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    if digest != str(per_match["sha256"]):
        raise RuntimeError(
            f"逐场标签版本摘要不符：记 {per_match['sha256']} 算 {digest}（{path}）"
        )
    lines = raw.decode("utf-8").splitlines()
    header: object = json.loads(lines[0]) if lines else None
    schema = header.get("schema") if isinstance(header, dict) else None
    if schema != FOLD_LABELS_SCHEMA:
        raise RuntimeError(f"逐场标签版本形状版本不识：{schema!r}（{path}）")
    labels: list[dict[str, Any]] = []
    for line in lines[1:]:
        cells = json.loads(line)
        if not isinstance(cells, list) or len(cells) != len(_LABEL_KEYS):
            raise RuntimeError(f"逐场标签版本行形状非法：{line!r}（{path}）")
        labels.append(dict(zip(_LABEL_KEYS, cells, strict=True)))
    if len(labels) != int(per_match["n"]):
        raise RuntimeError(
            f"逐场标签版本条数不符：记 {per_match['n']} 读 {len(labels)}（{path}）"
        )
    return labels
