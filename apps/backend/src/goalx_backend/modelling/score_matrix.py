"""
比分矩阵（10×10）canonical 概率表示与全玩法推导视图（ADR 0006，票 24）。

矩阵是双线预测的统一输出格式；各玩法概率一律由矩阵推导为视图，而非独立
建模——这保证同一场比赛所有玩法的隐含概率一致（奖池覆盖优化与 LEAP 融合
都需要一致的联合分布）。

- ``matrix_from_lambdas``：Poisson×Poisson + Dixon-Coles 低比分 tau 修正，
  尾部截断后归一化。
- ``ScoreMatrix``：不可变矩阵 + 玩法推导视图（had/hhad/crs/ttg/hafu 与池票
  边际复用）。半全场按 λ 半场拆分（≈0.45λ，Dixon & Robinson 1998 比例
  近似）构造上/下半场两个独立 Poisson 矩阵联合求和，作为附属视图。
- ``combination_probability``：跨场条件独立组合概率（任9 连乘）。

选项编码与 settlements/migrations 的官方网格一致（crs 28 精确比分 + 三档
「其他」，ttg 0..7+ 八档）。
"""

from __future__ import annotations

from collections.abc import Mapping
from math import exp, expm1, factorial, isfinite, lgamma, log, log1p, sqrt

from goalx_backend.markets import CRS_EXACT_SCORES

MATRIX_SIZE = 13  # canonical 网格：比分 0..12（v4 Ex-C8 扩格消除高球尾部截断）
HALF_SPLIT = 0.45  # 半场 λ 拆分比例（文献一致区间 0.44-0.46 取中）
DEFAULT_HT_RHO = -0.08  # 上半场负 DC ρ 参数 ⇒ 抬高 0:0/1:1 正相关（Ex-C8）
# HT→2H 三态条件强度乘数：(home_mult, away_mult)，领先方略保守、落后方反扑提速
HT_2H_STATE_MULTIPLIERS: dict[str, tuple[float, float]] = {
    "h": (0.94, 1.08),  # 半场主队领先：客队落后反扑
    "d": (0.98, 0.98),  # 半场平局：节奏略偏谨慎
    "a": (1.08, 0.94),  # 半场客队领先：主队落后反扑
}
Grid = tuple[tuple[float, ...], ...]

_CRS_EXACT_SET = frozenset(CRS_EXACT_SCORES)
_WDL_CODES = ("h", "d", "a")
_POOL_WDL = {"h": "3", "d": "1", "a": "0"}


def poisson_pmf(k: int, lam: float) -> float:
    """Poisson 概率质量 ``P(X=k; lam)``（纯 stdlib，矩阵构建热路径）。"""
    return exp(-lam) * lam**k / factorial(k)


def _dc_tau(h: int, a: int, lam_home: float, lam_away: float, rho: float) -> float:
    """Dixon-Coles 低比分相关性修正（仅作用于 0/1 比分格）。"""
    if h == 0 and a == 0:
        return 1.0 - lam_home * lam_away * rho
    if h == 0 and a == 1:
        return 1.0 + lam_home * rho
    if h == 1 and a == 0:
        return 1.0 + lam_away * rho
    if h == 1 and a == 1:
        return 1.0 - rho
    return 1.0


def matrix_from_lambdas(
    lam_home: float,
    lam_away: float,
    *,
    rho: float = 0.0,
    size: int = MATRIX_SIZE,
) -> Grid:
    """
    从 (λ_home, λ_away, ρ) 构造比分概率矩阵（行=主队进球，列=客队进球）。

    DC tau 修正仅调 0-0/1-0/0-1/1-1 四格；尾部按 ``size`` 截断后归一化，
    保证矩阵概率和为 1（票 24 验收）。
    """
    if lam_home <= 0 or lam_away <= 0:
        raise ValueError(f"λ 必须为正: {lam_home}, {lam_away}")
    home_pmf = [poisson_pmf(k, lam_home) for k in range(size)]
    away_pmf = [poisson_pmf(k, lam_away) for k in range(size)]
    grid: list[tuple[float, ...]] = []
    total = 0.0
    for h in range(size):
        row: list[float] = []
        for a in range(size):
            cell = home_pmf[h] * away_pmf[a] * _dc_tau(h, a, lam_home, lam_away, rho)
            if cell < 0.0:
                raise ValueError(
                    f"tau 修正产生负概率(rho={rho} 超出合理范围, 格 {h}:{a})"
                )
            row.append(cell)
            total += cell
        grid.append(tuple(row))
    if total <= 0.0:
        raise ValueError("矩阵全零, 无法归一化")
    return tuple(tuple(cell / total for cell in row) for row in grid)


def _log1p_over_x(x: float) -> float:
    """Numerically exact ``log(1 + x) / x`` near ``x = 0``."""
    if abs(x) < 1e-8:  # noqa: PLR2004
        return 1.0 - x * (0.5 - x * (1.0 / 3.0 - 0.25 * x))
    return log1p(x) / x


_GAMMA_LOG_TAIL_CUTOFF = -30.0
_GAMMA_LOG_QUAD_NODES = 49
_GAMMA_LOG_U_MIN = -25.0
_GAMMA_LOG_U_MAX = 10.0


def _u_minus_expm1(u: float) -> float:
    """Numerically accurate ``u - (exp(u) - 1)`` for small ``|u|``."""
    if abs(u) < 1e-4:  # noqa: PLR2004
        return -(u * u) * (0.5 + u * (1.0 / 6.0 + u * (1.0 / 24.0 + u / 120.0)))
    return u - expm1(u)


def _gamma_log_quadrature(kappa_pace: float) -> tuple[tuple[float, float], ...]:
    """Midpoint quadrature in ``u = log Z`` for ``Z ~ Gamma(1/kappa, kappa)``."""
    if kappa_pace <= 1e-12:  # noqa: PLR2004
        return ((1.0, 1.0),)
    shape = 1.0 / kappa_pace

    def log_kernel(u: float) -> float:
        return shape * _u_minus_expm1(u)

    # Upper bracket: u - expm1(u) <= -u^2 / 2 for u > 0.
    hi_right = min(_GAMMA_LOG_U_MAX, sqrt(-2.0 * _GAMMA_LOG_TAIL_CUTOFF / shape))
    hi_left = 0.0
    for _ in range(56):
        mid = 0.5 * (hi_left + hi_right)
        if log_kernel(mid) <= _GAMMA_LOG_TAIL_CUTOFF:
            hi_right = mid
        else:
            hi_left = mid
    u_hi = hi_right

    # Lower bracket: double until tail cutoff or floor.
    lo_left = -sqrt(-2.0 * _GAMMA_LOG_TAIL_CUTOFF / shape)
    while lo_left > _GAMMA_LOG_U_MIN and log_kernel(lo_left) > _GAMMA_LOG_TAIL_CUTOFF:
        lo_left *= 2.0
    lo_left = max(_GAMMA_LOG_U_MIN, lo_left)
    lo_right = 0.0
    if log_kernel(lo_left) <= _GAMMA_LOG_TAIL_CUTOFF:
        for _ in range(56):
            mid = 0.5 * (lo_left + lo_right)
            if log_kernel(mid) <= _GAMMA_LOG_TAIL_CUTOFF:
                lo_left = mid
            else:
                lo_right = mid
    u_lo = lo_left

    step = (u_hi - u_lo) / _GAMMA_LOG_QUAD_NODES
    raw_nodes: list[tuple[float, float]] = []
    w_sum = 0.0
    for idx in range(_GAMMA_LOG_QUAD_NODES):
        u = u_lo + (idx + 0.5) * step
        w = exp(log_kernel(u))
        raw_nodes.append((exp(u), w))
        w_sum += w
    return tuple((z, w / w_sum) for z, w in raw_nodes)


def _nb_pmf_vector(
    lam: float,
    kappa: float,
    log_rising: list[float],
    log_fact: list[float],
    size: int,
) -> list[float]:
    """Negative Binomial PMF vector ``NB(mean=lam, disp=kappa)`` for ``0..size-1``."""
    log_lam = log(lam)
    log_denom = log1p(kappa * lam)
    log_base = -lam * _log1p_over_x(kappa * lam)
    return [
        exp(log_base + log_rising[k] - k * log_denom + k * log_lam - log_fact[k])
        for k in range(size)
    ]


def _decoupled_nb_raw_grid(
    lam_home: float,
    lam_away: float,
    *,
    kappa_pace: float,
    kappa_ind: float,
    size: int,
) -> list[list[float]]:
    """Build unnormalized ``Gamma(kappa_pace)``-mixed independent ``NB(kappa_ind)``."""
    log_fact = [lgamma(k + 1) for k in range(size)]
    log_rising = [0.0] * size
    for k in range(1, size):
        log_rising[k] = log_rising[k - 1] + log1p((k - 1) * kappa_ind)
    raw = [[0.0] * size for _ in range(size)]
    nodes = ((1.0, 1.0),) if kappa_pace == 0.0 else _gamma_log_quadrature(kappa_pace)
    for z, weight in nodes:
        h_pmf = _nb_pmf_vector(z * lam_home, kappa_ind, log_rising, log_fact, size)
        a_pmf = _nb_pmf_vector(z * lam_away, kappa_ind, log_rising, log_fact, size)
        for h in range(size):
            wh = weight * h_pmf[h]
            row = raw[h]
            for a in range(size):
                row[a] += wh * a_pmf[a]
    return raw


def _normalize_raw_grid(
    raw: list[list[float]],
    lam_home: float,
    lam_away: float,
    *,
    rho: float,
    gamma_diag: float,
    size: int,
) -> Grid:
    """Apply DC tau + high-draw diagonal multiplier and normalize a raw grid."""
    grid: list[tuple[float, ...]] = []
    total = 0.0
    for h in range(size):
        row: list[float] = []
        for a in range(size):
            diag_mult = (1.0 + gamma_diag) if (h == a and h >= 2) else 1.0  # noqa: PLR2004
            cell = raw[h][a] * _dc_tau(h, a, lam_home, lam_away, rho) * diag_mult
            if cell < 0.0:
                raise ValueError(
                    f"tau 修正产生负概率(rho={rho} 超出合理范围, 格 {h}:{a})"
                )
            row.append(cell)
            total += cell
        grid.append(tuple(row))
    if total <= 0.0:
        raise ValueError("矩阵全零, 无法归一化")
    return tuple(tuple(cell / total for cell in row) for row in grid)


def _validate_dispersion_params(
    lam_home: float,
    lam_away: float,
    overdispersion: float,
    independent_overdispersion: float,
    gamma_diag: float,
) -> None:
    if lam_home <= 0.0 or lam_away <= 0.0:
        raise ValueError(f"λ 必须为正: {lam_home}, {lam_away}")
    if not isfinite(overdispersion) or overdispersion < 0.0:
        raise ValueError(f"overdispersion 必须为非负有限数: {overdispersion}")
    if not isfinite(independent_overdispersion) or independent_overdispersion < 0.0:
        raise ValueError(
            f"independent_overdispersion 必须为非负有限数: {independent_overdispersion}"
        )
    if not isfinite(gamma_diag) or gamma_diag < 0.0:
        raise ValueError(f"gamma_diag 必须为非负有限数: {gamma_diag}")


def overdispersed_matrix_from_lambdas(
    lam_home: float,
    lam_away: float,
    *,
    rho: float = 0.0,
    overdispersion: float = 0.0,
    independent_overdispersion: float = 0.0,
    gamma_diag: float = 0.0,
    size: int = MATRIX_SIZE,
) -> Grid:
    """
    Gamma 混合双变量负二项过离散比分矩阵 + 解耦独立过离散 + 高平局对角膨胀扩展核。

    - ``overdispersion == 0``、``independent_overdispersion == 0`` 且
      ``gamma_diag == 0`` 时严格退化为 :func:`matrix_from_lambdas`；
    - ``overdispersion = kappa_pace >= 0`` 为共享 Gamma 潜变量方差（``r=1/kappa``）；
    - ``independent_overdispersion = kappa_ind >= 0`` 为主客单边独立负二项过离散
      （``0.0`` 时与现行共享 Gamma 核逐位一致；``> 0`` 时增厚强弱悬殊单边大胜尾部
      而不强制捆绑抬升高比分平局协方差）；
    - ``gamma_diag >= 0`` 仅对 ``h == a >= 2`` 的高比分平局格乘以 ``1 + gamma_diag``。
    """
    _validate_dispersion_params(
        lam_home, lam_away, overdispersion, independent_overdispersion, gamma_diag
    )
    if independent_overdispersion > 0.0:
        raw = _decoupled_nb_raw_grid(
            lam_home,
            lam_away,
            kappa_pace=overdispersion,
            kappa_ind=independent_overdispersion,
            size=size,
        )
        return _normalize_raw_grid(
            raw, lam_home, lam_away, rho=rho, gamma_diag=gamma_diag, size=size
        )
    if overdispersion == 0.0 and gamma_diag == 0.0:
        return matrix_from_lambdas(lam_home, lam_away, rho=rho, size=size)

    lam_sum = lam_home + lam_away
    log_h = log(lam_home)
    log_a = log(lam_away)
    log_denom = log1p(overdispersion * lam_sum)
    log_base = -lam_sum * _log1p_over_x(overdispersion * lam_sum)
    log_fact = [lgamma(k + 1) for k in range(size)]
    max_total = 2 * (size - 1)
    log_rising = [0.0] * (max_total + 1)
    for k in range(1, max_total + 1):
        log_rising[k] = log_rising[k - 1] + log1p((k - 1) * overdispersion)

    grid: list[tuple[float, ...]] = []
    total = 0.0
    for h in range(size):
        row: list[float] = []
        for a in range(size):
            k = h + a
            log_pmf = (
                log_base
                + log_rising[k]
                - k * log_denom
                + h * log_h
                + a * log_a
                - log_fact[h]
                - log_fact[a]
            )
            diag_mult = (1.0 + gamma_diag) if (h == a and h >= 2) else 1.0  # noqa: PLR2004
            cell = exp(log_pmf) * _dc_tau(h, a, lam_home, lam_away, rho) * diag_mult
            if cell < 0.0:
                raise ValueError(
                    f"tau 修正产生负概率(rho={rho} 超出合理范围, 格 {h}:{a})"
                )
            row.append(cell)
            total += cell
        grid.append(tuple(row))
    if total <= 0.0:
        raise ValueError("矩阵全零, 无法归一化")
    return tuple(tuple(cell / total for cell in row) for row in grid)


def _outcome_sign(h: int, a: int) -> str:
    """胜平负符号（接受让球线平移后的比较）。"""
    if h > a:
        return "h"
    if h < a:
        return "a"
    return "d"


def _resolve_half_split(half_split: float | tuple[float, float]) -> tuple[float, float]:
    """Validate scalar or asymmetric ``(alpha_home, alpha_away)`` half split."""
    if isinstance(half_split, tuple):
        if len(half_split) != 2:  # noqa: PLR2004
            raise ValueError(f"half_split 元组长度必须为 2: {half_split}")
        alpha_h, alpha_a = float(half_split[0]), float(half_split[1])
    else:
        alpha_h = alpha_a = float(half_split)
    if (
        not isfinite(alpha_h)
        or not isfinite(alpha_a)
        or not (0.0 < alpha_h < 1.0)
        or not (0.0 < alpha_a < 1.0)
    ):
        raise ValueError(f"half_split 必须严格位于 (0, 1): {half_split}")
    return alpha_h, alpha_a


def _project_hafu_ft_marginals(
    probs: dict[str, float],
    target_ft: Mapping[str, float],
) -> dict[str, float]:
    """Align 3×3 ``hafu`` FT column marginals onto ``target_ft`` via IPF scaling."""
    projected: dict[str, float] = {}
    for ft in _WDL_CODES:
        target = max(0.0, float(target_ft.get(ft, 0.0)))
        if target == 0.0:
            for ht in _WDL_CODES:
                projected[f"{ht}{ft}"] = 0.0
            continue
        col_sum = sum(probs[f"{ht}{ft}"] for ht in _WDL_CODES)
        if col_sum > 0.0:
            scale = target / col_sum
            for ht in _WDL_CODES:
                projected[f"{ht}{ft}"] = probs[f"{ht}{ft}"] * scale
        else:
            for ht in _WDL_CODES:
                projected[f"{ht}{ft}"] = target if ht == ft else 0.0
    total = sum(projected.values())
    if total > 0.0 and total != 1.0:
        projected = {k: v / total for k, v in projected.items()}
    return projected


class ScoreMatrix:
    """一场比赛的 canonical 10×10 比分概率矩阵与全玩法推导视图。"""

    def __init__(self, grid: Grid, *, lam_home: float, lam_away: float) -> None:
        """Wrap a grid produced by :func:`matrix_from_lambdas`."""
        self.grid = grid
        self.lam_home = lam_home
        self.lam_away = lam_away
        self._size = len(grid)

    @classmethod
    def from_lambdas(
        cls,
        lam_home: float,
        lam_away: float,
        *,
        rho: float = 0.0,
        size: int = MATRIX_SIZE,
    ) -> ScoreMatrix:
        """Construct from Poisson intensities (see :func:`matrix_from_lambdas`)."""
        return cls(
            matrix_from_lambdas(lam_home, lam_away, rho=rho, size=size),
            lam_home=lam_home,
            lam_away=lam_away,
        )

    @classmethod
    def from_overdispersed(
        cls,
        lam_home: float,
        lam_away: float,
        *,
        rho: float = 0.0,
        overdispersion: float = 0.0,
        independent_overdispersion: float = 0.0,
        gamma_diag: float = 0.0,
        size: int = MATRIX_SIZE,
    ) -> ScoreMatrix:
        """Construct from decoupled Gamma-pace / independent-NB + diagonal inflation."""
        return cls(
            overdispersed_matrix_from_lambdas(
                lam_home,
                lam_away,
                rho=rho,
                overdispersion=overdispersion,
                independent_overdispersion=independent_overdispersion,
                gamma_diag=gamma_diag,
                size=size,
            ),
            lam_home=lam_home,
            lam_away=lam_away,
        )

    def cell(self, home: int, away: int) -> float:
        """P(主队进 home 球, 客队进 away 球)。"""
        if home >= self._size or away >= self._size:
            return 0.0
        return self.grid[home][away]

    # --- 固定赔率玩法视图 ---

    def had(self) -> dict[str, float]:
        """胜平负三格聚合。"""
        probs: dict[str, float] = dict.fromkeys(_WDL_CODES, 0.0)
        for h in range(self._size):
            for a in range(self._size):
                probs[_outcome_sign(h, a)] += self.grid[h][a]
        return probs

    def hhad(self, goal_line: float) -> dict[str, float]:
        """
        整数让球线三向（h/d/a，无 push；goal_line 为主队让球数，-1 即让 1 球）。

        仅限整数线：半步长线经 ``int(h + goal_line)`` 截断会把 x.5 的
        让球质量错记进平局格——半线赢盘概率用 ``cover_prob``。
        """
        probs: dict[str, float] = dict.fromkeys(_WDL_CODES, 0.0)
        for h in range(self._size):
            for a in range(self._size):
                probs[_outcome_sign(int(h + goal_line), a)] += self.grid[h][a]
        return probs

    def cover_prob(self, goal_line: float) -> float:
        """
        主队赢盘概率（任意半步长线；goal_line 为主让，-1 即让 1 球）。

        P(净胜球 + goal_line > 0)——半线无 push、整数线不含平局退款质量
        （退款另计），与亚洲盘主队侧语义一致（票 15 解锁对照用）。
        """
        return sum(
            self.grid[h][a]
            for h in range(self._size)
            for a in range(self._size)
            if h + goal_line - a > 0
        )

    def crs(self) -> dict[str, float]:
        """精确比分视图：官方 28 精确格 + 胜/平/负其他三档。"""
        probs: dict[str, float] = {f"{h}:{a}": 0.0 for h, a in CRS_EXACT_SCORES}
        probs |= dict.fromkeys(("h_other", "d_other", "a_other"), 0.0)
        for h in range(self._size):
            for a in range(self._size):
                code = (
                    f"{h}:{a}"
                    if (h, a) in _CRS_EXACT_SET
                    else (f"{_outcome_sign(h, a)}_other")
                )
                probs[code] += self.grid[h][a]
        return probs

    def ttg(self) -> dict[str, float]:
        """总进球八档视图（0..7+，「7+」归并尾部）。"""
        probs: dict[str, float] = {str(n): 0.0 for n in range(8)}
        for h in range(self._size):
            for a in range(self._size):
                probs[str(min(h + a, 7))] += self.grid[h][a]
        return probs

    def hafu(
        self,
        *,
        half_split: float | tuple[float, float] = HALF_SPLIT,
        rho_ht: float = DEFAULT_HT_RHO,
    ) -> dict[str, float]:
        """
        半全场九格视图（半场结果×全场结果），对全场边缘精确闭合。

        上半场引入负 Dixon-Coles ``rho_ht`` 抬高 0:0/1:1 低比分平局正相关，
        下半场按半场领先/平局/落后三态乘数调制进攻强度，随后以当前
        ``ScoreMatrix.had()`` 为目标列边缘执行确定性 IPF 比例缩放（误差 < 1e-9）。
        """
        alpha_h, alpha_a = _resolve_half_split(half_split)
        lam_h1 = max(1e-9, self.lam_home * alpha_h)
        lam_a1 = max(1e-9, self.lam_away * alpha_a)
        lam_h2_base = max(1e-9, self.lam_home * (1.0 - alpha_h))
        lam_a2_base = max(1e-9, self.lam_away * (1.0 - alpha_a))
        # 安全截断负 rho_ht，确保四个低比分 tau 修正系数均 >= 0.05
        safe_rho_ht = rho_ht
        if safe_rho_ht < 0.0:
            lim_01 = -0.95 / max(lam_h1, 1e-9)
            lim_10 = -0.95 / max(lam_a1, 1e-9)
            safe_rho_ht = max(safe_rho_ht, lim_01, lim_10)
        elif safe_rho_ht > 0.0:
            lim_00 = 0.95 / max(lam_h1 * lam_a1, 1e-9)
            safe_rho_ht = min(safe_rho_ht, lim_00, 0.95)
        half = matrix_from_lambdas(lam_h1, lam_a1, rho=safe_rho_ht, size=self._size)
        second_by_state = {
            st: matrix_from_lambdas(lam_h2_base * mh, lam_a2_base * ma, size=self._size)
            for st, (mh, ma) in HT_2H_STATE_MULTIPLIERS.items()
        }
        probs: dict[str, float] = {
            f"{x}{y}": 0.0 for x in _WDL_CODES for y in _WDL_CODES
        }
        size = self._size
        for h1 in range(size):
            for a1 in range(size):
                half_code = _outcome_sign(h1, a1)
                p1 = half[h1][a1]
                second = second_by_state[half_code]
                for h2 in range(size):
                    h_ft = h1 + h2
                    sec_row = second[h2]
                    for a2 in range(size):
                        full_code = _outcome_sign(h_ft, a1 + a2)
                        probs[f"{half_code}{full_code}"] += p1 * sec_row[a2]
        return _project_hafu_ft_marginals(probs, self.had())

    # --- 池票边际（票 24：ttt14/pick9 三值；goals4 档位；htft6 复用 hafu）---

    def pool_wdl(self) -> dict[str, float]:
        """任9/14 场单场三值边际（官方编码 3=胜 1=平 0=负）。"""
        had = self.had()
        return {_POOL_WDL[code]: prob for code, prob in had.items()}

    def goals4_bands(self) -> dict[str, float]:
        """
        goals4 档位边际（h0..h3/a0..a3，3+ 聚尾；票 10 单源）。

        由 :meth:`goals4_joint` 的行和/列和导出——"联合的边缘和==档位边际"
        是结构不变量而非仅测试约定。报告路线 D 红线：主客档相关（同一比分
        矩阵），连乘口径错误；同场联合一律用 :meth:`goals4_joint`。
        """
        joint = self.goals4_joint()
        bands: dict[str, float] = {}
        for home, row in joint.items():
            bands[home] = sum(row.values())
        for away in next(iter(joint.values())):
            bands[away] = sum(row[away] for row in joint.values())
        return bands

    def goals4_joint(self) -> dict[str, dict[str, float]]:
        """
        goals4 同场联合（比分矩阵格聚合，票 10 人裁决）。

        ``joint["h{i}"]["a{j}"] = P(主队 i 档 且 客队 j 档)``（16 格，3+
        聚尾）。边缘和恒等于 :meth:`goals4_bands`（一致性测试钉死）——
        主客档同出一张矩阵，联合 ≠ 边际连乘。
        """
        joint: dict[str, dict[str, float]] = {
            f"h{i}": {f"a{j}": 0.0 for j in range(4)} for i in range(4)
        }
        for home_goals, row in enumerate(self.grid):
            for away_goals, p in enumerate(row):
                joint[f"h{min(home_goals, 3)}"][f"a{min(away_goals, 3)}"] += p
        return joint

    def pool_margin(
        self,
        market_code: str,
        *,
        goal_line: float = 0.0,
        half_split: float | tuple[float, float] = HALF_SPLIT,
    ) -> dict[str, float]:
        """
        池票玩法的单场边际分布。

        goals4=档位边际（票 10：原 crs 精确比分形状与"档位边际"语义不符，
        对齐 goals4_bands；crs 视图本身不动，另按需取用）；htft6 透传标量或
        主客非对称 ``half_split``。
        """
        if market_code in ("ttt14", "pick9"):
            return self.pool_wdl()
        if market_code == "goals4":
            return self.goals4_bands()
        if market_code == "htft6":
            return self.hafu(half_split=half_split)
        if market_code == "hhad":
            return self.hhad(goal_line)
        raise ValueError(f"未知池票/玩法边际: {market_code}")


def combination_probability(
    picks: Mapping[str, str], marginals: Mapping[str, Mapping[str, float]]
) -> float:
    """
    跨场条件独立组合概率（任9 连乘）。

    ``picks`` 把每场（match key）映射到所选选项编码；``marginals`` 提供每场
    的单场边际分布。任一场的选项不在边际内时概率记 0（组合不可能命中）。
    """
    prob = 1.0
    for match_key, selection in picks.items():
        prob *= marginals[match_key].get(selection, 0.0)
    return prob
