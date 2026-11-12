"""
特征面①派生（edge-research-20261112 票 10，预注册批准版 §2/§3/§10）。

A 线「表现与市场预期差」的 z 变量面——全部从既有数据派生（不采购）：

- **① npxG 派生列**：understat 真 npxG（teams.history 去点球口径）经
  gold ``_understat_pairing`` 同法 sid 配对（联赛+比分+开球日±1 唯一
  候选，名字空侧、歧义不硬配），来源标记 ``npxg_source='understat_history'``；
  无主口径覆盖（E1/SC0 等）诚实留空 null（预注册 §3：gold xg 列含点球
  不冒充 npxG、不静默回填）。
- **② 结果意外**：积分意外_j = 实际积分 − (3·q_胜 + q_平)，q=**该场
  自身**的赛前 JC had SP 末笔三向简单归一（严格 PIT：末笔时刻早于该场
  kickoff）。聚合窗（写死）：主窗=跨季连续指数衰减半衰期 10 场；敏感性
  窗=半衰期 6 / 20 / 当季累计无衰减。进入特征=主队−客队差。
- **③a 对手调整 npxG/npxGA**：对手防守/进攻强度（截至该场前半衰期
  10 场衰减平均 npxGA/npxG ÷ 所属联赛 expanding 场均值）与主客系数 v
  （联赛级主场/客场 npxG 速率比，当季累计；<50 场联赛样本 v=1）校正后
  的 adj 值；短层=半衰期 10 场衰减均值，长层=当季累计均值（≥6 场，
  不足置零）。4 个差特征。

**衰减权重约定**：第 k 场过去比赛（按全部已赛场次计龄，k=1 最近）权重
= 0.5^(k/半衰期)；锚缺失/npxG 缺失场不入值（分子分母同步收缩，§8.5）
但仍占龄位。

**PIT 纪律**：某场的特征只用 kickoff 日**严格早于**该场的同队比赛（同日
互不可见——快照先于入窗，lag_features 先例）；当场的赛前锚（SP 末笔）
由断言保证时刻严格早于 kickoff。纯确定性函数；体键=队名（切片联赛域内
跨联赛/跨季连续，英伦合并切片下 E0↔E1 升降级不裂史）。

**留空/置零语义（区别钉死）**：② 无 npxG 依赖、锚备场次 <3（或当季
<6）→ 0.0（置零退回①，预注册 §8.5）；③a 无任何 npxG 样本史 → None
（诚实留空，模型层贡献置零），有样本史但当季 <6 → 长层 0.0（中性）。

消费面=研究脚本（Seam 3 拟合器）；本模块不 import data 域（duckdb/
sqlite 取数归研究脚本装配层），保持纯函数可测（spec Testing Decisions
Seam 2）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

# ---- 预注册写死常量（§2；跑时不得改）----
SURPRISE_HALF_LIFE = 10.0  # ② 主窗半衰期（与生产 lag_features LAG_WINDOW=10 对齐）
SURPRISE_SENSITIVITY_HALF_LIVES = (6.0, 20.0)  # ② 敏感性窗
MIN_ANCHORED_SURPRISE = 3  # ② 锚备场次下限（<3 置零退回①，§8.5）
SEASON_MIN_SAMPLES = 6  # 当季累计窗样本下限（<6 置零，COD 字面形态）
ADJ_HALF_LIFE = 10.0  # ③a 短层/对手强度窗半衰期（与 ② 主窗对齐）
VENUE_MIN_SEASON_MATCHES = 50  # v 系数联赛当季样本下限（<50 → v=1）
NPXG_SOURCE_UNDERSTAT = "understat_history"  # 唯一主口径来源标记（§3.1）

SURPRISE_HALF_LIVES: tuple[float, ...] = (
    SURPRISE_HALF_LIFE,
    *SURPRISE_SENSITIVITY_HALF_LIVES,
)
_EPOCH = date(1970, 1, 1)


@dataclass(frozen=True)
class EdgeRow:
    """
    特征面①一行（研究脚本装配后的最小投影）。

    kickoff_ms / q_published_ms 须同一钟面（北京墙钟 ms）——PIT 断言在
    本模块内机械执行。npxg_* 为 ① 配对产物（双侧成对）；sp_* 为该场
    JC had SP 末笔三向原值（q 的简单归一在本模块做，口径可测）。
    """

    sid: str
    league: str
    kickoff_ms: int
    season: str
    home: str
    away: str
    home_goals: int
    away_goals: int
    npxg_home: float | None = None
    npxg_away: float | None = None
    npxg_source: str | None = None
    sp_h: float | None = None  # JC had SP 末笔（该场自身赛前锚）
    sp_d: float | None = None
    sp_a: float | None = None
    q_published_ms: int | None = None


@dataclass(frozen=True)
class EdgeFace:
    """一场的特征面①快照（差特征 + 覆盖账计数；计数=快照时刻历史样本量）。"""

    sid: str
    npxg_source: str | None
    # ② 结果意外差（主队−客队；置零=锚备不足退回①）
    surprise_diff_hl10: float
    surprise_diff_hl6: float
    surprise_diff_hl20: float
    surprise_diff_season: float
    # ③a 对手调整 npxG 差（None=无 npxG 主口径覆盖，诚实留空）
    npxg_adj_for_short_diff: float | None
    npxg_adj_against_short_diff: float | None
    npxg_adj_for_long_diff: float | None
    npxg_adj_against_long_diff: float | None
    # 覆盖账计数（快照时刻；主队/客队各自历史）
    surprise_anchored_home: int
    surprise_anchored_away: int
    surprise_season_home: int
    surprise_season_away: int
    adj_samples_home: int
    adj_samples_away: int
    adj_season_home: int
    adj_season_away: int


@dataclass(frozen=True)
class UniverseFixture:
    """① 配对侧一（universe 场次投影：身份+比分+开球日）。"""

    sid: str
    league: str  # 与 UnderstatRow 同键空间（调用方负责映射）
    day: str  # YYYY-MM-DD
    goals_home: int
    goals_away: int


@dataclass(frozen=True)
class UnderstatRow:
    """① 配对侧二（understat 场次投影；league 已映射到 universe 键空间）。"""

    league: str
    day: str
    goals_home: int
    goals_away: int
    npxg_home: float
    npxg_away: float


def devig_simple(h: float, d: float, a: float) -> tuple[float, float, float]:
    """三向 SP 简单归一去水（1/o 归一——E-27 人裁主锚纪律）。"""
    inv_h, inv_d, inv_a = 1.0 / h, 1.0 / d, 1.0 / a
    total = inv_h + inv_d + inv_a
    return inv_h / total, inv_d / total, inv_a / total


def _decay_rate(half_life: float) -> float:
    """半衰期（场）→ 每场衰减因子 r（第 k 龄权重 w_k=r^k）。"""
    return 0.5 ** (1.0 / half_life)


def _day_of(kickoff_ms: int) -> str:
    """kickoff_ms（墙钟 ms 口径）→ 日键（同钟面字符串日，供批次切分）。"""
    return (_EPOCH + timedelta(days=kickoff_ms // 86_400_000)).isoformat()


@dataclass
class _DecayAcc:
    """
    指数衰减累计器（按场次数计龄）。

    ``add(v)``=带值场入史（新值权重 r^1，既有值整体推高一龄）；``skip()``
    =无值场入史（仅推龄——分子分母同步收缩，不冒充 0 进均值，§8.5）。
    两者互斥：一场要么 add 要么 skip。
    """

    decay: float
    s: float = 0.0
    w: float = 0.0
    n: int = 0

    def add(self, value: float) -> None:
        """带值场入史。"""
        self.s = self.decay * (self.s + value)
        self.w = self.decay * (self.w + 1.0)
        self.n += 1

    def skip(self) -> None:
        """无值场入史（占龄不入值）。"""
        self.s *= self.decay
        self.w *= self.decay

    def mean(self) -> float | None:
        """衰减加权均值（零样本 None）。"""
        return self.s / self.w if self.w > 0.0 else None


def _decay_acc(half_life: float = ADJ_HALF_LIFE) -> _DecayAcc:
    """衰减累计器工厂（缺省半衰期=③a 短层）。"""
    return _DecayAcc(_decay_rate(half_life))


@dataclass
class _TeamState:
    """一队（体键=队名）的全部滚动累计。"""

    surprise: dict[float, _DecayAcc] = field(
        default_factory=lambda: {h: _decay_acc(h) for h in SURPRISE_HALF_LIVES}
    )
    surprise_season: dict[str, tuple[float, int]] = field(default_factory=dict)
    raw_for: _DecayAcc = field(default_factory=_decay_acc)  # 对手强度消费的裸 npxG 速率
    raw_against: _DecayAcc = field(default_factory=_decay_acc)
    adj_for: _DecayAcc = field(default_factory=_decay_acc)
    adj_against: _DecayAcc = field(default_factory=_decay_acc)
    adj_for_season: dict[str, tuple[float, int]] = field(default_factory=dict)
    adj_against_season: dict[str, tuple[float, int]] = field(default_factory=dict)


@dataclass
class _LeagueState:
    """一联赛的 npxG 覆盖累计（expanding 全史场均 + 当季主客速率）。"""

    covered: int = 0
    sum_npxg: float = 0.0  # 双侧合计（场均口径=每 (队,场) 观测）
    season: dict[str, tuple[int, float, float]] = field(default_factory=dict)

    def mean_per_match(self) -> float | None:
        """联赛场均 npxG（=场均 npxGA——同总量的两种观测口径）。"""
        return self.sum_npxg / (2.0 * self.covered) if self.covered else None

    def venue_ratio(self, season: str, min_matches: int) -> float:
        """当季主场/客场 npxG 速率比（<min_matches 或速率缺 → 1.0）。"""
        n, sum_home, sum_away = self.season.get(season, (0, 0.0, 0.0))
        if n < min_matches or sum_home <= 0.0 or sum_away <= 0.0:
            return 1.0
        return sum_home / sum_away

    def absorb(self, season: str, npxg_home: float, npxg_away: float) -> None:
        """一场 npxG 覆盖场入账（expanding + 当季主客）。"""
        self.covered += 1
        self.sum_npxg += npxg_home + npxg_away
        n, sum_home, sum_away = self.season.get(season, (0, 0.0, 0.0))
        self.season[season] = (n + 1, sum_home + npxg_home, sum_away + npxg_away)


def _assert_rows_valid(rows: list[EdgeRow]) -> None:
    """输入契约断言（fail-loud）：定序、sid 唯一、SP PIT、配对完整性。"""
    seen: set[str] = set()
    prev_ms: int | None = None
    for row in rows:
        if row.sid in seen:
            raise ValueError(f"sid 重复：{row.sid}")
        seen.add(row.sid)
        if prev_ms is not None and row.kickoff_ms < prev_ms:
            raise ValueError(f"输入未按 kickoff_ms 升序（{row.sid}）——严格 PIT 被破坏")
        prev_ms = row.kickoff_ms
        _assert_row_anchors(row)


def _assert_row_anchors(row: EdgeRow) -> None:
    """单行锚断言：SP 三向齐备且严格赛前、价合法；npxG 双侧成对。"""
    if row.sp_h is not None or row.sp_d is not None or row.sp_a is not None:
        if row.sp_h is None or row.sp_d is None or row.sp_a is None:
            raise ValueError(f"{row.sid}: SP 三向须齐备或整组缺席")
        if row.q_published_ms is None:
            raise ValueError(f"{row.sid}: SP 在场而末笔时刻缺席（PIT 不可断言）")
        # 预注册 §2②：严格 PIT——末笔时刻早于该场 kickoff（恰开球不放行）
        if row.q_published_ms >= row.kickoff_ms:
            raise ValueError(f"{row.sid}: SP 末笔时刻不早于 kickoff（前视锚）")
        if min(row.sp_h, row.sp_d, row.sp_a) <= 1.0:
            raise ValueError(f"{row.sid}: SP 三向存在 ≤1.0 的非法价")
    if (row.npxg_home is None) != (row.npxg_away is None):
        raise ValueError(f"{row.sid}: npxG 须双侧成对或整组缺席（不拆对）")


def _points(home_goals: int, away_goals: int) -> tuple[float, float]:
    """主客积分（胜 3 平 1 负 0）。"""
    if home_goals > away_goals:
        return 3.0, 0.0
    if home_goals < away_goals:
        return 0.0, 3.0
    return 1.0, 1.0


def _surprise_values(row: EdgeRow) -> tuple[float | None, float | None]:
    """一场的（主, 客）积分意外（SP 缺席 → 双侧 None）。"""
    if row.sp_h is None or row.sp_d is None or row.sp_a is None:
        return None, None
    q_h, q_d, q_a = devig_simple(row.sp_h, row.sp_d, row.sp_a)
    pts_h, pts_a = _points(row.home_goals, row.away_goals)
    return pts_h - (3.0 * q_h + q_d), pts_a - (3.0 * q_a + q_d)


def _season_mean(
    store: dict[str, tuple[float, int]], season: str, min_samples: int
) -> float | None:
    """当季累计均值（≥min_samples 才非 None；置零语义归调用方）。"""
    total, n = store.get(season, (0.0, 0))
    return total / n if n >= min_samples else None


@dataclass(frozen=True)
class _SurpriseSide:
    """一队的 ② 四窗快照（置零=锚备不足退回①）+ 锚备计数。"""

    hl10: float
    hl6: float
    hl20: float
    season: float
    anchored_n: int
    season_n: int


def _surprise_side(team: _TeamState, season: str) -> _SurpriseSide:
    """一队的 ② 四窗值（衰减窗锚备 <3 / 当季 <6 → 置零）。"""
    windows: dict[float, float] = {}
    for half_life in SURPRISE_HALF_LIVES:
        acc = team.surprise[half_life]
        mean = acc.mean()
        windows[half_life] = (
            mean if mean is not None and acc.n >= MIN_ANCHORED_SURPRISE else 0.0
        )
    season_mean = _season_mean(team.surprise_season, season, SEASON_MIN_SAMPLES)
    return _SurpriseSide(
        hl10=windows[SURPRISE_HALF_LIFE],
        hl6=windows[SURPRISE_SENSITIVITY_HALF_LIVES[0]],
        hl20=windows[SURPRISE_SENSITIVITY_HALF_LIVES[1]],
        season=season_mean if season_mean is not None else 0.0,
        anchored_n=team.surprise[SURPRISE_HALF_LIFE].n,
        season_n=team.surprise_season.get(season, (0.0, 0))[1],
    )


def _long_value(season_mean: float | None, has_coverage: bool) -> float | None:
    """长层语义：当季 ≥6 取均值；不足但有覆盖史 → 0.0；无样本史 → None。"""
    if season_mean is not None:
        return season_mean
    return 0.0 if has_coverage else None


def _state(teams: dict[str, _TeamState], name: str) -> _TeamState:
    """取/建一队状态。"""
    return teams.setdefault(name, _TeamState())


def _snapshot(row: EdgeRow, teams: dict[str, _TeamState]) -> EdgeFace:
    """一场的特征面快照（只读既有状态——同日批次互不可见的前半步）。"""
    home = _state(teams, row.home)
    away = _state(teams, row.away)
    hs = _surprise_side(home, row.season)
    as_ = _surprise_side(away, row.season)
    h_short_for = home.adj_for.mean()
    h_short_against = home.adj_against.mean()
    a_short_for = away.adj_for.mean()
    a_short_against = away.adj_against.mean()
    h_covered = h_short_for is not None or h_short_against is not None
    a_covered = a_short_for is not None or a_short_against is not None
    h_long_for = _long_value(
        _season_mean(home.adj_for_season, row.season, SEASON_MIN_SAMPLES), h_covered
    )
    h_long_against = _long_value(
        _season_mean(home.adj_against_season, row.season, SEASON_MIN_SAMPLES),
        h_covered,
    )
    a_long_for = _long_value(
        _season_mean(away.adj_for_season, row.season, SEASON_MIN_SAMPLES), a_covered
    )
    a_long_against = _long_value(
        _season_mean(away.adj_against_season, row.season, SEASON_MIN_SAMPLES),
        a_covered,
    )
    return EdgeFace(
        sid=row.sid,
        npxg_source=row.npxg_source,
        surprise_diff_hl10=hs.hl10 - as_.hl10,
        surprise_diff_hl6=hs.hl6 - as_.hl6,
        surprise_diff_hl20=hs.hl20 - as_.hl20,
        surprise_diff_season=hs.season - as_.season,
        npxg_adj_for_short_diff=_diff(h_short_for, a_short_for),
        npxg_adj_against_short_diff=_diff(h_short_against, a_short_against),
        npxg_adj_for_long_diff=_diff(h_long_for, a_long_for),
        npxg_adj_against_long_diff=_diff(h_long_against, a_long_against),
        surprise_anchored_home=hs.anchored_n,
        surprise_anchored_away=as_.anchored_n,
        surprise_season_home=hs.season_n,
        surprise_season_away=as_.season_n,
        adj_samples_home=home.adj_for.n,
        adj_samples_away=away.adj_for.n,
        adj_season_home=home.adj_for_season.get(row.season, (0.0, 0))[1],
        adj_season_away=away.adj_for_season.get(row.season, (0.0, 0))[1],
    )


def _diff(home: float | None, away: float | None) -> float | None:
    """对照差（任一侧缺 → None——诚实留空不冒充）。"""
    if home is None or away is None:
        return None
    return home - away


def _adj_side(
    npxg_for: float,
    npxg_against: float,
    opp: _TeamState,
    v_j: float,
    league_mean: float,
) -> tuple[float, float] | None:
    """单侧 adj（对手强度÷联赛均值 × 主客系数 v_j 校正；守卫失败 None）。"""
    opp_def = opp.raw_against.mean()
    opp_att = opp.raw_for.mean()
    if opp_def is None or opp_att is None:
        return None
    def_opp = opp_def / league_mean
    att_opp = opp_att / league_mean
    if def_opp <= 0.0 or att_opp <= 0.0 or v_j <= 0.0:
        return None
    return npxg_for / (def_opp * v_j), npxg_against / (att_opp * v_j)


def _adj_values(
    row: EdgeRow,
    teams: dict[str, _TeamState],
    leagues: dict[str, _LeagueState],
    *,
    venue_min_matches: int,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """
    一场的（主侧, 客侧）(adj_for, adj_against)（§2③a）。

    侧间独立：一侧 adj 只依赖其对手的赛前状态——对手无 npxG 速率史只
    废该侧，不连坐（§2 逐侧定义）。主队 v_j=v（联赛主/客速率比），客队
    v_j=1/v（客场归一）。联赛均值/比分守卫失败 → 双侧 None。
    """
    if row.npxg_home is None or row.npxg_away is None:
        return None, None
    league = _league_state(leagues, row.league)
    league_mean = league.mean_per_match()
    if league_mean is None or league_mean <= 0.0:
        return None, None
    v = league.venue_ratio(row.season, venue_min_matches)
    home_adj = _adj_side(
        row.npxg_home, row.npxg_away, _state(teams, row.away), v, league_mean
    )
    away_adj = _adj_side(
        row.npxg_away, row.npxg_home, _state(teams, row.home), 1.0 / v, league_mean
    )
    return home_adj, away_adj


def _league_state(leagues: dict[str, _LeagueState], league: str) -> _LeagueState:
    """取/建一联赛状态。"""
    return leagues.setdefault(league, _LeagueState())


def _absorb_surprise(team: _TeamState, season: str, surprise: float | None) -> None:
    """② 入史：三窗 add/skip + 当季累计。"""
    for half_life in SURPRISE_HALF_LIVES:
        acc = team.surprise[half_life]
        if surprise is None:
            acc.skip()
        else:
            acc.add(surprise)
    if surprise is not None:
        total, n = team.surprise_season.get(season, (0.0, 0))
        team.surprise_season[season] = (total + surprise, n + 1)


def _absorb_raw(
    home: _TeamState,
    away: _TeamState,
    npxg_home: float | None,
    npxg_away: float | None,
) -> None:
    """裸 npxG 速率入史（配对观测：双侧成对才 add，整场缺则双侧 skip）。"""
    accs = (home.raw_for, home.raw_against, away.raw_for, away.raw_against)
    if npxg_home is None or npxg_away is None:
        for acc in accs:
            acc.skip()
        return
    home.raw_for.add(npxg_home)
    home.raw_against.add(npxg_away)
    away.raw_for.add(npxg_away)
    away.raw_against.add(npxg_home)


def _absorb_adj(
    home: _TeamState,
    away: _TeamState,
    season: str,
    adj_h: tuple[float, float] | None,
    adj_a: tuple[float, float] | None,
) -> None:
    """③a adj 入史（侧独立：无 adj 侧仅占龄 skip；有侧 add + 当季累计）。"""
    for team, adj in ((home, adj_h), (away, adj_a)):
        if adj is None:
            team.adj_for.skip()
            team.adj_against.skip()
            continue
        team.adj_for.add(adj[0])
        team.adj_against.add(adj[1])
        total_f, n_f = team.adj_for_season.get(season, (0.0, 0))
        total_a, n_a = team.adj_against_season.get(season, (0.0, 0))
        team.adj_for_season[season] = (total_f + adj[0], n_f + 1)
        team.adj_against_season[season] = (total_a + adj[1], n_a + 1)


def _absorb_row(
    row: EdgeRow,
    teams: dict[str, _TeamState],
    leagues: dict[str, _LeagueState],
    surprise_h: float | None,
    surprise_a: float | None,
    adj_h: tuple[float, float] | None,
    adj_a: tuple[float, float] | None,
) -> None:
    """一场入史（值已在同批推导阶段算好——读的是批前状态）。"""
    home = _state(teams, row.home)
    away = _state(teams, row.away)
    _absorb_surprise(home, row.season, surprise_h)
    _absorb_surprise(away, row.season, surprise_a)
    _absorb_raw(home, away, row.npxg_home, row.npxg_away)
    _absorb_adj(home, away, row.season, adj_h, adj_a)
    if row.npxg_home is not None and row.npxg_away is not None:
        _league_state(leagues, row.league).absorb(
            row.season, row.npxg_home, row.npxg_away
        )


def _absorb_batch(
    batch: list[EdgeRow],
    teams: dict[str, _TeamState],
    leagues: dict[str, _LeagueState],
    *,
    venue_min_matches: int,
) -> None:
    """一批（同日）入史：先全体推导（读批前状态）再全体更新（同日互不可见）。"""
    derived = [
        (
            row,
            *_surprise_values(row),
            *_adj_values(row, teams, leagues, venue_min_matches=venue_min_matches),
        )
        for row in batch
    ]
    for row, surprise_h, surprise_a, adj_h, adj_a in derived:
        _absorb_row(row, teams, leagues, surprise_h, surprise_a, adj_h, adj_a)


def build_edge_features(
    rows: list[EdgeRow],
    *,
    venue_min_matches: int = VENUE_MIN_SEASON_MATCHES,
) -> dict[str, EdgeFace]:
    """
    行集（kickoff_ms 升序，调用方保证）→ sid → 特征面①快照。

    同 kickoff **日** 批次：先全体快照再全体入史（同日互不可见，保守
    PIT——lag_features 先例）。确定性：同输入同输出。
    """
    _assert_rows_valid(rows)
    teams: dict[str, _TeamState] = {}
    leagues: dict[str, _LeagueState] = {}
    faces: dict[str, EdgeFace] = {}
    batch: list[EdgeRow] = []
    batch_day: str | None = None
    for row in rows:
        day = _day_of(row.kickoff_ms)
        if batch_day is not None and day != batch_day:
            _absorb_batch(batch, teams, leagues, venue_min_matches=venue_min_matches)
            batch = []
        batch_day = day
        batch.append(row)
        faces[row.sid] = _snapshot(row, teams)
    return faces


def _nearby_days(day: str) -> tuple[str, ...]:
    """日期 ±1（跨源日期基准吸收窗，gold 同法）。"""
    anchor = date.fromisoformat(day)
    return tuple((anchor + timedelta(days=delta)).isoformat() for delta in (-1, 1))


def _candidates(
    by_key: dict[tuple[str, int, int, str], list[str]],
    league: str,
    goals_home: int,
    goals_away: int,
    days: tuple[str, ...],
    used: set[str],
) -> list[str]:
    """(联赛, 比分, 日∈days) 的未占用候选 sid。"""
    return [
        sid
        for day in days
        for sid in by_key.get((league, goals_home, goals_away, day), [])
        if sid not in used
    ]


def pair_understat_npxg(
    fixtures: list[UniverseFixture], under_rows: list[UnderstatRow]
) -> dict[str, tuple[float, float]]:
    """
    Understat npxG → sid 配对（gold ``_understat_pairing`` 同法）。

    名字空侧口径：联赛 + 比分 + 开球日锚定——精确日唯一候选优先，
    ±1 日窗唯一候选兜底；精确日歧义即弃（窗口不救，match_fixtures
    语义）；understat 行按 (日, 联赛, 比分) 定序交错处理，fixture
    一对一（used 集）。返回 sid → (npxg_home, npxg_away)。
    """
    by_key: dict[tuple[str, int, int, str], list[str]] = {}
    for fx in fixtures:
        by_key.setdefault((fx.league, fx.goals_home, fx.goals_away, fx.day), []).append(
            fx.sid
        )
    used: set[str] = set()
    paired: dict[str, tuple[float, float]] = {}
    for under in sorted(
        under_rows, key=lambda r: (r.day, r.league, r.goals_home, r.goals_away)
    ):
        exact = _candidates(
            by_key, under.league, under.goals_home, under.goals_away, (under.day,), used
        )
        if len(exact) == 1:
            used.add(exact[0])
            paired[exact[0]] = (under.npxg_home, under.npxg_away)
            continue
        if len(exact) > 1:  # 精确日歧义 → 窗口不救
            continue
        window = _candidates(
            by_key,
            under.league,
            under.goals_home,
            under.goals_away,
            _nearby_days(under.day),
            used,
        )
        if len(window) == 1:
            used.add(window[0])
            paired[window[0]] = (under.npxg_home, under.npxg_away)
    return paired
