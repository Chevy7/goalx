"""E-64 JC 陈盘猎手——共享纯函数库（feature-mining 票 31；prereg-29 E-64 段冻结件）。

零协议改动：阈值/窗口/格结构/判决门照 prereg-29 冻结值。prereg 未显式
钉死处（实现层约定）逐条备案于此头——「未列项随先例」：

1. **时间轴**：一切时点=绝对时刻（UTC 毫秒 int）。探明口径（票 31 ①步）：
   JC ``published_at``=updateDate+updateTime 北京钟固定 UTC+8、**秒级**粒度
   （98.4% 行秒位非零）；sharp ``odds_change_event.published_at``=源T
   **分钟级**粒度（10 万样本秒位非零=0）；两侧 ``kickoff`` 同一北京墙钟
   （odds 面 tz-aware 与 fixture_universe naive 逐行差=0）。跨流比较一律
   用绝对时刻，同分钟并列由 JC 秒位消解（JC 变价 12:03:45 晚于 sharp
   12:03:00 ⇒ 下注时点 12:03:00 时该变价尚未发生——PIT 成立）。
2. **市场维度=had 单市场**（prereg「滞后桶×市场×幅度档 m_full=9」：3×3=9
   ⇒ 市场维退化为单值）。sharp 锚=top-8 书 1x2 事件流（源T space='1x2'
   字典精确匹配，E-55 ``_resolve_books`` 同则），JC 下注面=had（胜平负）
   ——与 1x2 腿直对应；hhad 需欧亚转换（E-63 prereg-28 管辖），不入族。
3. **top-8 中位轨迹**：逐事件时点重算「每书最新有效报价」的逐向中位赔率
   （odds>1.0 三腿全过才入中位——E-55 面消费红线；**≥5 书**才出轨迹点
   ——top-8 中位共识可得门槛随 E-55 ``CONSENSUS_MIN_BOOKS=5`` 冻结值）；
   中位→去水=简单归一 ``devig_simple``（E-55 主锚同式；Shin=敏感性臂不设）。
   前向填充无中途过期（一书一旦报过价即以最新价常驻中位——as-of 中位
   共识的标准语义，E-55 收盘面 avgc→中位同构）；初始化回看=开球前 7 日
   （仅取初值，幅度事件只认完成观测落 [T−6h, T−30min] 窗内者）。
4. **移动事件**：相邻轨迹点 i−1→i，完成观测 t_i∈[T−6h, T−30min]，两窗点
   皆有效（≥5 书）；逐腿 |Δp| 入幅度档。幅度档=**不交三档** [1,2)/[2,5)/
   [5,∞) pp（嵌套档会使同一注落多格伪复制——E-08 复盘教训「机械膨胀」；
   「三档」读作档位切分，档界=冻结的 1/2/5pp）。
5. **移动方向腿**：只押 Δp>0 的腿（sharp 概率上行腿；下行腿在 JC 陈价上
   押注=按更高隐含买贬值腿，结构性负 EV 且无 JC lay 面，非猎手语义）。
6. **JC 陈盘确认与下注时点**：JC 价「自移动前未变」=（t_prev, t_bet] 内
   无 JC had 变价事件，且下注时点 t_bet 前最后一笔 JC 价的落价时刻 ≤t_prev。
   **t_bet=移动后首个 sharp 轨迹时点**（该场 top-8 事件流在 t_move 后的下
   一个时点——JC 同价心跳已被银层丢弃、确认只能来自「经过时间+JC 流静默
   」；下一 union 流事件若是 JC 变价则陈盘破、同样无注，两读法同收敛）。
   **可售护栏**：t_bet≤T−30min（prereg 移动窗上界=协调者认定的最后可动
   作时刻；竞彩停售时刻表不存在=02-inventory 已知缺口，晚于 T−30min 的
   确认点无法区分「陈盘」与「已收笔」——E-08 复盘「无跟随先排除已收笔」
   教训，机械护墙）。
7. **信号符号与量纲**：可下注信号=**移动后 sharp 公平对 JC 陈价的估值
   EV > 名义抽水带×缓冲 = 0.117**，即 EV@sharp=p_new·o_jc−1>0.117（o=
   JC 陈价、p_new=移动后 sharp 公平；等价 p_new/q−1>0.117，q=裸隐含）。
   方向=sharp 公平显著高于 JC 隐含——只有该向的价差才是猎手语义（打慢
   书）；反向（q−p>带）=按远超公平的价买腿=E-09 已杀死的逆向选择构造
   （−51.2%），非本票假设。**量纲裁定**：prereg「JC 旧隐含与移动后
   sharp 公平价的差 > 名义抽水带（13%）×缓冲（0.9）」若按概率 pp 直比
   读，十年 1,334 例陈盘确认面上限仅 +7.2pp（裸隐含口径）/+10.5pp（去水
   口径）——永不过 11.7pp 带=规则空转；且「X pp vs Y% 抽水」直比句式
   为总账 2026-11-12 人裁明令禁用（概率百分点的价值随赔率变化）。故差
   取**单位注收益率刻度**（与主统计量「逐注 EV 扣 13% 抽水」同刻度、与
   E-09 EV=o·p_pin−1 同式），阈值数值 13%×0.9 照冻结不动。四读数供给
   校准账随覆盖账落盘（reports/31-coverage.json signal_readings）——
   pp 两读数供给=0、反向读数=E-09 已杀方向，唯收益率读数非空（n=39）。
8. **逐注 EV（扣 13% 抽水）**：单位注实现净值 EV_i=o_jc·I(赢)−1，o=JC
   陈价（实际赔率，13% 抽水已含在报价内——总账 2026-11-12 人裁「实际
   竞彩 SP 的 op−1 已含水钱，读数不重复扣一次抽水」；「扣 13%」由按实际
   赔率结算自动满足）。信号门槛 0.117≈名义抽水带×0.9 与此同口径（裸隐含
   过带=去水后仍有裕度的保守屏）。
9. **格族与 BH**：9 格=滞后桶（<15min / 15–60min 含界 / >60min；lag=
   t_bet−t_move）×幅度档，m_full=9，BH 用库内 ``bh_adjusted_p``
   （本票无预注册供给地板——不设跑后过滤，E-32 修订 C；raw p 与 adj p
   双报）。p=单侧 add-one bootstrap p（B=10,000，全局种子 20261115，
   格按字典序遍历——确定性金值可复现）；门=95% percentile CI 下界>0
   **且** adj≤0.05（repo EV 门双侧 5% 惯例，总账「检验侧别」行）。
10. **赛果**：fixture_universe home_goals/away_goals（源T 权威）；判负改判
    等已知差异随桥面 score_check 注记透传，不做跑后剔除（非预注册过滤）。
11. **收敛率（E-06 红线合规）**：下注后 JC 是否跟进=只做观测（下一笔 JC
    had 变价的有无/方向/时距），不进任何门。
12. **一读不回头**：02_coverage 只产 n 账（盲于赛果）；03_replay 唯一一次
    读数。脚本确定性：同输入同输出（无墙钟入读数；run_at 仅落报告元数据）。
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Any

import numpy as np

# —— 冻结常数（prereg-29 E-64 段） ——
WINDOW_START_HOURS = 6.0  # 移动窗下界 T−6h
WINDOW_END_MINUTES = 30.0  # 移动窗上界 T−30min（=可售护栏线，备案 6）
MAG_BIN_EDGES: tuple[float, float, float] = (1.0, 2.0, 5.0)  # 三档 [1,2)/[2,5)/[5,∞) pp（入参=pp 刻度）
EDGE_BAND = 0.13  # 名义抽水带
EDGE_BUFFER = 0.9  # 缓冲
EDGE_THRESHOLD = EDGE_BAND * EDGE_BUFFER  # 0.117
LAG_BUCKET_EDGES_MIN = (15.0, 60.0)  # <15 / 15–60 含界 / >60
M_FULL = 9
ALPHA = 0.05
BOOTSTRAP_B = 10_000
BOOTSTRAP_SEED = 20261115

# —— 实现层约定常数（备案 2/3/6） ——
CONSENSUS_MIN_BOOKS = 5  # E-55 冻结值随行
TOP8_BOOK_NAMES: tuple[str, ...] = (
    "Bet 365",
    "Pinnacle",
    "William Hill",
    "Ladbrokes",
    "Crown",
    "Interwetten",
    "1xBet",
    "Betfair",
)
LOOKBACK_DAYS = 7  # 轨迹初始化回看（备案 3）
MIN_ODDS = 1.0  # 有效报价线（E-55 消费红线）
LEGS: tuple[str, ...] = ("h", "d", "a")
MAG_BINS: tuple[str, ...] = ("1-2pp", "2-5pp", "5pp+")
LAG_BINS: tuple[str, ...] = ("lag<15m", "15-60m", "lag>60m")
MS_MIN = 60_000
MS_HOUR = 3_600_000
MS_DAY = 86_400_000


def devig_simple(h: float, d: float, a: float) -> tuple[float, float, float]:
    """三向简单归一去水（E-55 e55_common 同式；goalx_backend.modelling.edge_features 同源）。"""
    inv_h, inv_d, inv_a = 1.0 / h, 1.0 / d, 1.0 / a
    total = inv_h + inv_d + inv_a
    return inv_h / total, inv_d / total, inv_a / total


def median3(vals: list[float]) -> float:
    """三点中位（偶数取均值）——逐向中位赔率（E-55 consensus_odds 同式）。"""
    xs = sorted(vals)
    n = len(xs)
    return xs[n // 2] if n % 2 else 0.5 * (xs[n // 2 - 1] + xs[n // 2])


def magnitude_bin(delta_pp: float) -> str | None:
    """幅度档（不交三档；未过 1pp 带=None——不构成移动事件）。"""
    lo, mid, hi = MAG_BIN_EDGES
    if delta_pp < lo:
        return None
    if delta_pp < mid:
        return MAG_BINS[0]
    if delta_pp < hi:
        return MAG_BINS[1]
    return MAG_BINS[2]


def lag_bucket(lag_ms: int) -> str:
    """滞后桶（15–60min 含界）。"""
    lo, hi = LAG_BUCKET_EDGES_MIN
    lag_min = lag_ms / MS_MIN
    if lag_min < lo:
        return LAG_BINS[0]
    if lag_min <= hi:
        return LAG_BINS[1]
    return LAG_BINS[2]


# —— sharp top-8 中位轨迹（备案 3） ——


@dataclass(frozen=True)
class TrajPoint:
    """一个 sharp 轨迹时点：中位赔率三元组 + 去水概率。"""

    t: int  # UTC ms
    odds: tuple[float, float, float]
    probs: tuple[float, float, float]
    n_books: int


def build_trajectory(
    events: list[tuple[int, str, float, float, float]],
) -> list[TrajPoint]:
    """
    top-8 事件流 → 中位轨迹。

    events=(t_ms, book_id, h, d, a) 任意序；同书同刻多行取行序最后一条
    （调用侧保证 (t, book) 确定序）。逐事件时点重算 as-of 中位（前向填
    充、≥5 书才出点）；无效行（任腿 ≤1.0）不更新该书状态。
    """
    if not events:
        return []
    events = sorted(events, key=lambda e: (e[0], e[1]))
    state: dict[str, tuple[float, float, float]] = {}
    points: list[TrajPoint] = []
    i = 0
    n = len(events)
    while i < n:
        t = events[i][0]
        while i < n and events[i][0] == t:
            _, book, h, d, a = events[i]
            if h > MIN_ODDS and d > MIN_ODDS and a > MIN_ODDS:
                state[book] = (h, d, a)
            i += 1
        if len(state) >= CONSENSUS_MIN_BOOKS:
            odds = tuple(
                median3([triple[k] for triple in state.values()]) for k in range(3)
            )
            points.append(
                TrajPoint(
                    t=t,
                    odds=(odds[0], odds[1], odds[2]),  # noqa: RUF034 (tuple 显式)
                    probs=devig_simple(odds[0], odds[1], odds[2]),
                    n_books=len(state),
                )
            )
    return points


@dataclass(frozen=True)
class MoveEvent:
    """一条上行腿移动事件（备案 4/5：只押 Δp>0 腿；幅度=该腿单步变动）。"""

    idx_prev: int
    idx_move: int
    leg: str
    delta_pp: float
    p_new: float  # 移动后（t_move 观测）sharp 公平
    mag_bin: str


def detect_moves(traj: list[TrajPoint], kickoff_ms: int) -> list[MoveEvent]:
    """窗内上行腿移动事件（完成观测 t_move∈[T−6h, T−30min]）。"""
    w_start = kickoff_ms - int(WINDOW_START_HOURS * MS_HOUR)
    w_end = kickoff_ms - int(WINDOW_END_MINUTES * MS_MIN)
    moves: list[MoveEvent] = []
    for i in range(1, len(traj)):
        if traj[i].t < w_start or traj[i].t > w_end:
            continue
        for k, leg in enumerate(LEGS):
            delta = traj[i].probs[k] - traj[i - 1].probs[k]
            if delta <= 0:
                continue
            mag = magnitude_bin(delta * 100.0)
            if mag is None:
                continue
            moves.append(
                MoveEvent(
                    idx_prev=i - 1,
                    idx_move=i,
                    leg=leg,
                    delta_pp=delta * 100.0,
                    p_new=traj[i].probs[k],
                    mag_bin=mag,
                )
            )
    return moves


# —— JC had 事件面（备案 6：同刻并列取 source_order 最后） ——


@dataclass(frozen=True)
class JcFace:
    """一场 JC had 变价轨迹（collapse 后：逐时刻有效价）。"""

    jc_match_id: str
    times: list[int]  # 升序 UTC ms（去重后）
    triples: list[tuple[float, float, float]]  # 与 times 对齐（该刻末笔有效价）


def build_jc_face(
    jc_match_id: str,
    events: list[tuple[int, int, float, float, float]],
) -> JcFace:
    """(t, source_order, h, d, a) 任意序 → 逐时刻末笔有效价轨迹。"""
    if not events:
        return JcFace(jc_match_id, [], [])
    events = sorted(events, key=lambda e: (e[0], e[1]))
    times: list[int] = []
    triples: list[tuple[float, float, float]] = []
    for t, _so, h, d, a in events:
        if times and times[-1] == t:
            triples[-1] = (h, d, a)
        else:
            times.append(t)
            triples.append((h, d, a))
    return JcFace(jc_match_id, times, triples)


# —— 猎手下注发射（PIT 断言内嵌，fail-loud） ——


@dataclass(frozen=True)
class Bet:
    """一注猎手信号（全部字段 PIT 于 t_bet）。"""

    jc_match_id: str
    sid: str
    leg: str
    t_prev: int
    t_move: int
    t_bet: int
    odds: float  # JC 陈价（腿）
    q_implied: float  # 1/odds（裸隐含，含水）
    p_new: float  # 移动后 sharp 公平（t_move 观测）
    edge_ret_pct: float  # EV@sharp=(p_new·o−1)×100（信号刻度，备案 7）
    delta_pp: float  # 移动幅度
    mag_bin: str
    lag_ms: int


def emit_bets(
    sid: str,
    traj: list[TrajPoint],
    jc: JcFace,
    kickoff_ms: int,
    stats: dict[str, int] | None = None,
    pool: list[tuple[float, float, float]] | None = None,
) -> list[Bet]:
    """
    猎手规则：每条上行移动事件 → 首个 JC 未变确认点下注（信号过带才发）。

    stats（可选漏斗计数，供覆盖账；不影响发射）：confirm_point_missing /
    past_deadline / jc_pre_missing / jc_changed / signal_not_passed / bets。
    pool（可选）：陈盘确认面逐例 (p_new, o_leg, p_jc_devig_leg) 收集
    （信号门前——四读数供给校准用，n 面盲于赛果）。

    PIT 断言（任意违例=ValueError，红线 fail-loud）：
    - t_prev < t_move < t_bet ≤ T−30min；
    - 下注时点前最后一笔 JC 价落价时刻 ≤ t_prev（陈盘自移动前未变的
      可证面）且 (t_prev, t_bet] 内 JC 流零事件；
    - 信号用 sharp 概率=t_move 观测值（≤t_bet）；JC 价=t_bet 前末笔。
    """

    def bump(key: str) -> None:
        if stats is not None:
            stats[key] = stats.get(key, 0) + 1

    deadline = kickoff_ms - int(WINDOW_END_MINUTES * MS_MIN)
    bets: list[Bet] = []
    if not jc.times:
        return bets
    for mv in detect_moves(traj, kickoff_ms):
        t_prev = traj[mv.idx_prev].t
        t_move = traj[mv.idx_move].t
        idx_bet = mv.idx_move + 1
        if idx_bet >= len(traj):
            bump("confirm_point_missing")
            continue  # 窗内再无确认点
        t_bet = traj[idx_bet].t
        if t_bet > deadline:
            bump("past_deadline")
            continue  # 可售护栏（备案 6）
        # JC 状态：t_prev 前末笔（含 t_prev 刻），且 (t_prev, t_bet] 静默
        idx_pre = bisect_right(jc.times, t_prev) - 1
        if idx_pre < 0:
            bump("jc_pre_missing")
            continue  # 移动前无 JC 价
        idx_at_bet = bisect_right(jc.times, t_bet) - 1
        if idx_at_bet != idx_pre:
            bump("jc_changed")
            continue  # JC 已变（含移动前到下注间任意变价）——陈盘破
        odds = jc.triples[idx_pre][LEGS.index(mv.leg)]
        if odds <= MIN_ODDS:
            bump("jc_odds_invalid")
            continue
        if pool is not None:
            pool.append(
                (mv.p_new, odds, devig_simple(*jc.triples[idx_pre])[LEGS.index(mv.leg)])
            )
        edge_ret = mv.p_new * odds - 1.0  # EV@sharp（备案 7 信号刻度）
        if edge_ret <= EDGE_THRESHOLD:
            bump("signal_not_passed")
            continue
        bump("bets")
        # —— PIT 断言（发射前） ——
        if not t_prev < t_move < t_bet <= deadline:
            raise ValueError(f"PIT 违例：时序 {t_prev=} {t_move=} {t_bet=} {deadline=}")
        if idx_at_bet != idx_pre or jc.times[idx_pre] > t_prev:
            raise ValueError("PIT 违例：JC 陈盘确认失败")
        bets.append(
            Bet(
                jc_match_id=jc.jc_match_id,
                sid=sid,
                leg=mv.leg,
                t_prev=t_prev,
                t_move=t_move,
                t_bet=t_bet,
                odds=odds,
                q_implied=1.0 / odds,
                p_new=mv.p_new,
                edge_ret_pct=edge_ret * 100.0,
                delta_pp=mv.delta_pp,
                mag_bin=mv.mag_bin,
                lag_ms=t_bet - t_move,
            )
        )
    return bets


# —— 主统计量（备案 8/9） ——


def realized_ev(odds: float, leg: str, home_goals: int, away_goals: int) -> float:
    """单位注实现净值（扣 13% 抽水=按实际赔率结算，备案 8）。"""
    outcome = "h" if home_goals > away_goals else ("d" if home_goals == away_goals else "a")
    return odds - 1.0 if outcome == leg else -1.0


def bootstrap_cell(
    evs: np.ndarray,
    *,
    rng: np.random.Generator,
    b: int = BOOTSTRAP_B,
) -> dict[str, float]:
    """格 bootstrap：均值、95/90 percentile CI、单侧 add-one p、t 统计量。"""
    n = int(evs.size)
    mean = float(evs.mean())
    if n == 0:
        return {"n": 0, "ev_mean": float("nan")}
    draws = rng.choice(evs, size=(b, n), replace=True).mean(axis=1)
    lo95, hi95 = np.percentile(draws, [2.5, 97.5])
    lo90 = float(np.percentile(draws, 5.0))
    n_nonpos = int((draws <= 0.0).sum())
    p_one = (1 + n_nonpos) / (b + 1)
    se = float(evs.std(ddof=1)) / np.sqrt(n) if n > 1 else float("nan")
    t_stat = mean / se if se and np.isfinite(se) and se > 0 else float("nan")
    return {
        "n": n,
        "ev_mean": mean,
        "ci95_lo": float(lo95),
        "ci95_hi": float(hi95),
        "ci90_lo": lo90,
        "p_one_sided_boot": p_one,
        "t_stat": t_stat,
    }


def cluster_bootstrap_cell(
    evs: np.ndarray,
    match_ids: np.ndarray,
    *,
    rng: np.random.Generator,
    b: int = BOOTSTRAP_B,
) -> dict[str, float]:
    """按场聚类 bootstrap（敏感性臂，非门）：重抽场、格均值按抽中场池重算。"""
    uniq, inv = np.unique(match_ids, return_inverse=True)
    m = int(uniq.size)
    n = int(evs.size)
    if n == 0 or m == 0:
        return {"n": 0, "ev_mean": float("nan"), "ci95_lo": float("nan"), "ci95_hi": float("nan")}
    # 逐场 (count, sum) → 重抽场后按注数加权还原格均值
    counts = np.bincount(inv, minlength=m).astype(np.float64)
    sums = np.bincount(inv, weights=evs, minlength=m)
    picks = rng.integers(0, m, size=(b, m))
    means = sums[picks].sum(axis=1) / counts[picks].sum(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {
        "n": n,
        "n_matches": m,
        "ev_mean": float(evs.mean()),
        "ci95_lo": float(lo),
        "ci95_hi": float(hi),
    }


def cell_key(bet: Bet) -> tuple[str, str]:
    """格键（滞后桶, 幅度档）——市场=had 固定（备案 2）。"""
    return lag_bucket(bet.lag_ms), bet.mag_bin


def bh_adjusted_p(pairs: list[tuple[str, float]]) -> dict[str, float]:
    """BH step-up（库内 evaluation.multiple_testing.bh_adjusted_p 同式；本库
    自含以保研究脚本可独立加载——数值恒等有金值测试钉）。"""
    m = len(pairs)
    if not m:
        return {}
    ranked = sorted(pairs, key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m, 0, -1):
        key, p = ranked[i - 1]
        running = min(running, 1.0, p * m / i)
        adj[key] = running
    return adj


def verdict_from_cells(cells: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any]:
    """判决词两向（prereg-29 逐字）：任一格 95% CI 下界>0 且 BH adj≤0.05 ⇒
    「陈盘猎手候选」；全阴 ⇒「JC 迟钝不可剥削（抽水后）」归档留门。

    BH 族=传入全族（空格 p=1.0 占位——m_full=9 占位形态，E-48/multiple_testing
    同约定；占位垫底不改真实候选秩次，adj 按族尺寸 m 齐次缩放）。"""
    pairs = [
        (
            f"{lag}|{mag}",
            stats["p_one_sided_boot"] if stats.get("n", 0) > 0 else 1.0,
        )
        for (lag, mag), stats in cells.items()
    ]
    adj = bh_adjusted_p(pairs) if pairs else {}
    winners: list[str] = []
    for (lag, mag), stats in cells.items():
        if stats.get("n", 0) == 0:
            continue
        key = f"{lag}|{mag}"
        ci_lo = stats.get("ci95_lo")
        if ci_lo is not None and ci_lo > 0.0 and adj.get(key, 1.0) <= ALPHA:
            winners.append(key)
    if winners:
        word = "陈盘猎手候选（转 CLV 验证票）"
    else:
        word = "全阴——JC 迟钝不可剥削（抽水后），归档留门（重开=JC 调价机制变化）"
    return {"verdict": word, "winners": winners, "adj_p": adj}
