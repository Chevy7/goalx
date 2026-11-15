#!/usr/bin/env python3
"""票 29 · E-62 残余低效与意图地图——共享库（冻结 prereg 逐字执行的读侧）。

规格=冻结预注册 ``research/27-osc-program-prereg.md`` E-62 段（2026-11-15
协调者冻结，用户定向）：「①残余低效地图=逐格（联赛×赔率带×玩法×三年
滑窗）|JC−sharp 共识| 均值十年趋势——无收窄格=效率浪潮未洗到处，出热力图
+格清单；②意图偏离地图=（JC−sharp）方向相对公众偏差方向（池面份额代理）
的超额遮蔽格——过度遮蔽=垄断定价痕迹。产出=两图+候选格清单，本票不产
判决，候选格经人裁后按 L-30 开假设票」。

**本票纯描述性：零判读门零判决词**（forking paths 防线：地图只画不判）。
本库零规格自由度；冻结协议未显式钉死处按 e53_lib 先例以「实现层约定」
逐一备案（共十条，随报告落账）：

1. **sharp 共识（had 臂）=票 05 面原样重建**：worktree 研究库
   ``book-close-align --full`` 重建（资格线 ``published_at ≤ kickoff`` 含
   等于、最后完整三元组、同刻 ``source_order`` 后行胜——票 05 冻结口径），
   读侧=在场 top-8 书逐向中位赔率→简单归一去水（哨兵价 ≤1.0 与缺腿读侧
   过滤=票 05 消费红线；书数地板 3=e53 §3 同则）。**中位取普通中位**（连续
   赔率量纲，非 e53 AH 线阶梯的下中位——那是 0.25 阶梯恒等式的配套，此处
   无阶梯约束）。
2. **玩法臂（hhad/ttg）sharp 锚=AH/OU 全书逐线末笔共识×阶梯恒等最小二乘**：
   AH/OU 空间书（srct:ah:* 17 书/srct:ou:* 17 书，name_en 全 NULL——top-8
   是 1x2 空间构造，AH/OU 无名可对），逐 (sid,书,线) 该线末笔水位（资格线
   同票 05 ``published_at ≤ kickoff`` 含等于；书商临场换线后旧线末笔仍是在
   场价——盘口迁移的标准读法，若只取逐 (sid,书) 收盘线则全书汇线后侧线
   面板为空，实测不可行），**逐线共识=quote 过该线的书（≥3 本）水位去水
   中位**。AH/OU 做市机制=全书向单一共识线收敛（实测逐 (sid,书) 收盘线
   高度集中，远离共识线的目标线常零书在场）——半线直查（π_ah(L±0.5)）
   实测仅 50 场可识别，故恒等式改为**阶梯窗口最小二乘**（仍在整数格点
   恒等式内，零建模自由度，只是把「哪几条线入场」交给面板实际报价）：
   - hhad：JC goalLine ``g``（主队口径，胜 ⇔ m+g>0，m=净胜差）⇔ srct 线
     ``L=−g``（正线主让，覆盖 ⇔ m−L>0；实测符号对照 g=−1 ↔ AH 共识线
     中位 +0.5、g=+1 ↔ −0.5）。未知量 (a,b)=(P(m≥L), P(m≥L+1))，下邻域
     线系数表（π=α·a+β·b）：L−0.5→(1,0)、L−0.25→(0.75,0.25)、L→
     (0.5,0.5)（四分线=相邻两半线各半注的覆盖概率线性混合；上线侧引入
     P(m≥L+2) 第三未知量故不入 hhad 系统）。≥2 条不同系数线→加权 LS
     （权=书数）；护栏 0≤b≤a≤1 否则弃（面板自相矛盾留痕）。三向：
     胜=b、平=a−b、负=1−a。
   - ttg：档 k（1..6）未知量 (u,v,w)=(P(T≥k),P(T≥k+1),P(T≥k+2))，线窗
     [k−0.5,k+0.5] 系数表：k−0.5→(1,0,0)、k−0.25→(0.75,0.25,0)、k→
     (0.5,0.5,0)、k+0.25→(0.25,0.25,0.5)、k+0.5→(0,0,1)；P(T=k)=u−v；
     护栏 1≥u≥v≥w≥0。档 0=1−π_ou(0.5)（单线，u≡1）；档 7=π_ou(6.5)
     （单线）。**逐档独立取识别**：窗内 ≥2 条不同系数线（或单线档该线
     在场）才产观测——缺线档剔除入覆盖账，不插值不外推（OU 线只挂期望
     总分邻域，中间档可识别/两端档结构性缺锚，如实入覆盖账）。
   - OU 水位侧读法：ou 市场 home_water=大球侧（e53 §5-19 同读）。
3. **JC 官方价=corpus.duckdb ``jc_sp_change_event``**（bronze jc 档银面
   物化）：逐 (match_id,玩法) 收盘=``published_at ≤ kickoff``（桥 sid 的
   开球时刻）末笔——had/hhad 取完整三元组，ttg 取同刻快照八档 sp；had/
   hhad/ttg 各自玩法内简单归一去水。身份=票 06 桥（jc-srct-identity 重建，
   status=linked 行，tier 不筛——读侧全量+按 tier 入覆盖账供人裁）。
4. **赔率带（格轴）=JC 收盘口径十进制赔率七带**：[1.0,1.5)/[1.5,2.0)/
   [2.0,2.5)/[2.5,3.5)/[3.5,5.0)/[5.0,8.0)/[8.0,∞)——E-01 价格带族同精神
   （带界先验钉死，PIT：不随读数调界）。观测单位=逐场逐向（had/hhad 三向
   各自成观测；ttg 八档各自成观测）。
5. **三年滑窗=日历年三元组** [Y,Y+2]（北京墙钟年），Y=2016..2023 共 8 窗
   （窗心 2017..2024）；窗均值只用窗内观测（PIT：趋势用截至该窗信息——
   每窗均值零未来泄漏；斜率=窗均值序列的汇总描述，不回写任何窗）。
6. **格窗供给地板 n≥30**（描述性地图的空格防线；e53 N_FLOOR_F1=200 是
   判据门，本票零门——30 只防 3 注格冒充地图色块，入账不判读）；斜率需
   ≥4 个有效窗（8 窗序列的最小可斜率点数）。
7. **趋势斜率=OLS** 窗均值对窗心年回归（pp/年）；**无收窄格=斜率 ≥0 的格**
   （冻结原文逐字——含斜率恰 0 与正值；不设「显著」修饰，描述性）。
8. **抽水带（超额遮蔽幅度参照）=双去水法分歧带**：逐场逐向
   ``|π_简单归一 − π_等额去水|`` 的格均值——纯抽水形态（proportional vs
   equal-margin）能造成的去水位最大位移带，只吃 JC 该玩法自身价格（零外
   部常数）；等额去水=逐向减 (overround−1)/K 再截 0 重归一（K=玩法向数，
   经典 equal-margin 法）。E-48/E-53 位移参照带（Shin 1.41/power 2.12/
   OO-EPC 2.50pp）随报告并排展示供人裁对照，不作门。
9. **池面公众份额代理=P0 投影**（E-27 冻结先例）：ttt14 池场次（快照只读）
   ×JC had 收盘去水=σ_pub；**公众偏差方向=sign(σ_pub−π_sharp) 格均值**
   ——E-23 同面先例（n=13,785）。红线随行：σ_pub 由 JC 价投影，与遮蔽
   (π_JC−π_sharp) 同源——**方向对照在池子面上是半机械的**（JC 定价结构
   ≫人群行为的注记=E-23 机制注记原文）；超额遮蔽格的实质判别量=幅度
   越带，方向列如实随表并排，判决性解读留人裁。**份额代理≠公众真实购票
   份额**（E-25 红线逐字）。池子面供给地板同 n≥30。
10. **超额遮蔽格（冻结原文操作化）**=「遮蔽方向与公众偏差同向且幅度>
    抽水带」：同向=格均值遮蔽倾 tilde=mean(π_JC−π_sharp) 与池子面偏差
    均值同号且均非零；幅度=mean|π_JC−π_sharp| > 格抽水带（第 8 条）。仅
    had 臂（池面只有胜平负）。全周期聚合格（地图②无窗轴——冻结原文只给
    窗轴于地图①）。

只读纪律：corpus.duckdb 桥 read_only、temp 目录指向 worktree .scratch、
主库（goalx.db）只读快照 cp 后读（池面三表）。主库零写入。
"""

from __future__ import annotations

import math
import statistics
from typing import Any

# ---------------------------------------------------------------- 冻结常量

CORPUS_DUCKDB = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
#: 分析日截线（UTC 2026-11-15T00:00Z=北京 08:00；e53 同日同线）
ANALYSIS_DATE_ISO = "2026-11-15T00:00:00+00:00"

#: top-8 书名（close_alignment.TOP8_BOOK_NAMES 同集，票 05 冻结面）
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

#: 1x2/AH/OU 共识书数地板（e53 §3 同则）
MIN_CONSENSUS_BOOKS = 3

#: 赔率带（实现层约定 #4）：[下界, 上界) 左闭右开，末带开上界
ODDS_BANDS: tuple[tuple[float, float], ...] = (
    (1.0, 1.5),
    (1.5, 2.0),
    (2.0, 2.5),
    (2.5, 3.5),
    (3.5, 5.0),
    (5.0, 8.0),
    (8.0, math.inf),
)
BAND_LABELS: tuple[str, ...] = (
    "[1.0,1.5)",
    "[1.5,2.0)",
    "[2.0,2.5)",
    "[2.5,3.5)",
    "[3.5,5.0)",
    "[5.0,8.0)",
    "[8.0,∞)",
)

#: 三年滑窗（实现层约定 #5）：日历年三元组 Y..Y+2，Y=2016..2023
WINDOW_START_YEARS: tuple[int, ...] = tuple(range(2016, 2024))
WINDOW_SPAN = 3

#: 格窗供给地板（实现层约定 #6）
N_FLOOR_CELL_WINDOW = 30
#: 斜率最小有效窗数（实现层约定 #6）
MIN_WINDOWS_FOR_SLOPE = 4

#: 池子面（公众份额代理）供给地板（实现层约定 #9）
N_FLOOR_POOL_CELL = 30

#: ttg 八档与 OU 半线界（实现层约定 #2）：档 k 界线 k−0.5 与 k+0.5
TTG_BRACKETS: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7)
OU_HALF_LINES: tuple[float, ...] = tuple(k + 0.5 for k in range(7))  # 0.5..6.5

#: 玩法臂（格轴第三维）
PLAYTYPES: tuple[str, ...] = ("had", "hhad", "ttg")

PLAYTYPE_ZH = {"had": "胜平负", "hhad": "让球胜平负", "ttg": "总进球"}


# ---------------------------------------------------------------- 去水与价算


def devig_simple(odds: list[float]) -> list[float] | None:
    """K 向简单归一去水（proportional；e53 devig_simple3 的 K 向推广）。

    哨兵价（≤1.0）/缺腿/非有限值 → None（读侧过滤红线，不冒充）。
    """
    if not odds or not all(math.isfinite(o) and o > 1.0 for o in odds):
        return None
    raw = [1.0 / o for o in odds]
    total = sum(raw)
    return [r / total for r in raw]


def devig_equal_margin(odds: list[float]) -> list[float] | None:
    """K 向等额去水（equal-margin，实现层约定 #8 抽水带的第二法）。

    逐向减 (overround−1)/K，负值截 0 后重归一；哨兵价同上 → None。
    """
    pi = devig_simple(odds)
    if pi is None:
        return None
    k = len(odds)
    over = sum(1.0 / o for o in odds)
    cut = [max(0.0, (1.0 / o) - (over - 1.0) / k) for o in odds]
    total = sum(cut)
    if total <= 0.0:
        return None
    return [c / total for c in cut]


def vig_shape_band(odds: list[float]) -> list[float] | None:
    """抽水形态带（实现层约定 #8）：逐向 |π_简单归一 − π_等额去水|。

    纯抽水（两去水法形态差）在去水位能造成的最大位移——只吃该玩法自身
    价格，零外部常数。哨兵价 → None。
    """
    p_simple = devig_simple(odds)
    p_equal = devig_equal_margin(odds)
    if p_simple is None or p_equal is None:
        return None
    return [abs(a - b) for a, b in zip(p_simple, p_equal, strict=True)]


def devig_binary(hw: float, aw: float) -> float | None:
    """两向水位去水（e53 devig_binary 同式）：π_home=1/(1+hw) 归一。

    无效水位（≤0/非有限）→ None（哨兵行不冒充）。
    """
    if not (math.isfinite(hw) and math.isfinite(aw)) or hw <= 0.0 or aw <= 0.0:
        return None
    rh, ra = 1.0 / (1.0 + hw), 1.0 / (1.0 + aw)
    return rh / (rh + ra)


def median_plain(vals: list[float]) -> float | None:
    """普通中位（连续量：赔率/概率），空面板=None。"""
    return statistics.median(vals) if vals else None


#: hhad 下邻域线系数表（offset 相对 L=−g）：π=α·a+β·b，
#: (a,b)=(P(m≥L), P(m≥L+1))——四分线=相邻两半线各半注的线性混合
HHAD_LADDER_COEFFS: tuple[tuple[float, tuple[float, float]], ...] = (
    (-0.5, (1.0, 0.0)),
    (-0.25, (0.75, 0.25)),
    (0.0, (0.5, 0.5)),
)

#: ttg 档 k 线窗 [k−0.5, k+0.5] 系数表：π=α·u+β·v+γ·w，
#: (u,v,w)=(P(T≥k), P(T≥k+1), P(T≥k+2))
TTG_LADDER_COEFFS: tuple[tuple[float, tuple[float, float, float]], ...] = (
    (-0.5, (1.0, 0.0, 0.0)),
    (-0.25, (0.75, 0.25, 0.0)),
    (0.0, (0.5, 0.5, 0.0)),
    (0.25, (0.25, 0.25, 0.5)),
    (0.5, (0.0, 0.0, 1.0)),
)


def weighted_ls(
    eqs: list[tuple[tuple[float, ...], float, float]],
) -> tuple[float, ...] | None:
    """加权最小二乘（正规方程直解，2–3 未知数；系数秩亏/奇异 → None）。

    ``eqs`` = [(系数向量, 观测 π, 权=书数)]。系数向量两两不同是秩≥2 的
    必要条件（调用侧保证）。
    """
    k = len(eqs[0][0]) if eqs else 0
    if k not in (2, 3) or len(eqs) < k:
        return None
    ata = [[0.0] * k for _ in range(k)]
    atb = [0.0] * k
    for coeffs, obs, weight in eqs:
        for i in range(k):
            atb[i] += weight * coeffs[i] * obs
            for j in range(k):
                ata[i][j] += weight * coeffs[i] * coeffs[j]
    if k == 2:
        det = ata[0][0] * ata[1][1] - ata[0][1] * ata[1][0]
        if abs(det) < 1e-12:
            return None
        return (
            (atb[0] * ata[1][1] - atb[1] * ata[0][1]) / det,
            (ata[0][0] * atb[1] - ata[1][0] * atb[0]) / det,
        )
    # 3×3 Cramer
    def det3(m: list[list[float]]) -> float:
        return (
            m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
        )

    det = det3(ata)
    if abs(det) < 1e-12:
        return None
    out = []
    for col in range(3):
        m = [row[:] for row in ata]
        for r in range(3):
            m[r][col] = atb[r]
        out.append(det3(m) / det)
    return (out[0], out[1], out[2])


def sharp_hhad_from_ah(
    line_panel: dict[float, tuple[float, int]],
    goal_line: float,
) -> tuple[list[float], float] | None:
    """hhad 三向 sharp 公平（实现层约定 #2 阶梯窗口 LS）。

    ``line_panel`` = {AH 线: (共识 π_home, 书数)}（该书 ≥3 的线才入）。
    JC ``goal_line`` g ⇔ srct 线 L=−g；下邻域 {L−0.5, L−0.25, L} ≥2 条
    不同系数线 → LS 解 (a,b)；护栏 0≤b≤a≤1 否则 None（留痕在调用侧）。
    返回 (三向 [胜=P(m>L)=b, 平=P(m=L)=a−b, 负=1−a], LS 最大线残差)——
    残差=面板自洽性诊断（非门；陈度偏离是跨线时点效应，面板内不可见）。
    """
    big_line = -goal_line
    eqs: list[tuple[tuple[float, ...], float, float]] = []
    for off, coeffs in HHAD_LADDER_COEFFS:
        hit = line_panel.get(round(big_line + off, 2))
        if hit is None:
            continue
        pi, n_books = hit
        eqs.append((coeffs, pi, float(n_books)))
    if len({e[0] for e in eqs}) < 2:
        return None
    sol = weighted_ls(eqs)
    if sol is None:
        return None
    a, b = sol
    if not (0.0 <= b <= a <= 1.0):
        return None
    max_resid = 0.0
    for coeffs, obs, _w in eqs:
        pred = sum(c * p for c, p in zip(coeffs, sol, strict=True))
        max_resid = max(max_resid, abs(pred - obs))
    return [b, a - b, 1.0 - a], max_resid


def sharp_ttg_bracket(
    k: int, line_panel: dict[float, tuple[float, int]]
) -> float | None:
    """ttg 档 k sharp 公平（实现层约定 #2 逐档独立窗口 LS）。

    档 0=1−π_ou(0.5)（u≡1 单线）；档 7=π_ou(6.5)（单线）；档 1..6=窗
    [k−0.5,k+0.5] ≥2 条不同系数线 → LS 解 (u,v,w)，P(T=k)=u−v，护栏
    1≥u≥v≥w≥0。
    """
    if k < 0 or k > 7:
        return None
    if k == 0:
        hit = line_panel.get(0.5)
        if hit is None:
            return None
        return max(0.0, 1.0 - hit[0])
    if k == 7:
        hit = line_panel.get(6.5)
        if hit is None:
            return None
        return max(0.0, hit[0])
    eqs: list[tuple[tuple[float, ...], float, float]] = []
    for off, coeffs in TTG_LADDER_COEFFS:
        hit = line_panel.get(round(k + off, 2))
        if hit is None:
            continue
        pi, n_books = hit
        eqs.append((coeffs, pi, float(n_books)))
    if len(eqs) < 2:
        return None
    # 列剪枝：未被任何入场线触碰的未知量（如窗内无 +0.25/+0.5 线时的 w）
    # 先剔——否则正规方程对未触碰列奇异；剪后秩亏由 weighted_ls 拦截
    active = [
        j for j in range(3) if any(e[0][j] != 0.0 for e in eqs)
    ]
    if len(active) < 2 or len({e[0] for e in eqs}) < len(active):
        return None
    reduced = [
        (tuple(e[0][j] for j in active), e[1], e[2]) for e in eqs
    ]
    sol = weighted_ls(reduced)
    if sol is None:
        return None
    full = [0.0, 0.0, 0.0]
    for pos, j in enumerate(active):
        full[j] = sol[pos]
    u, v, w = full
    if not (0.0 <= w <= v <= u <= 1.0):
        return None
    return u - v


# ---------------------------------------------------------------- 格构造


def odds_band(odds: float) -> int | None:
    """赔率 → 带序号（实现层约定 #4，左闭右开）。

    带外（≤1.0 哨兵价/非有限）→ None——与 ``devig_simple`` 的 ``o > 1.0``
    准入同线（close_alignment「odds ≤ 1.0=哨兵」红线同一语义）。
    """
    if not math.isfinite(odds) or odds <= 1.0:
        return None
    for i, (lo, hi) in enumerate(ODDS_BANDS):
        if lo <= odds < hi:
            return i
    return None


def window_of(year: int) -> int | None:
    """日历年 → 三年窗序号（窗 Y 覆盖 Y..Y+2）。窗外 → None。"""
    for i, y in enumerate(WINDOW_START_YEARS):
        if y <= year <= y + WINDOW_SPAN - 1:
            return i
    return None


def window_center(i: int) -> int:
    """窗心年（斜率回归的 x 轴）。"""
    return WINDOW_START_YEARS[i] + 1


def ols_slope(xs: list[float], ys: list[float]) -> float | None:
    """OLS 斜率（描述性汇总；<2 点=None）。"""
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0.0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx


def cell_key(league: str, band: int, playtype: str) -> tuple[str, int, str]:
    """格键（联赛×赔率带×玩法）。"""
    return (league, band, playtype)


def series_slope(window_means: dict[int, float]) -> dict[str, Any] | None:
    """窗均值序列 → 趋率描述（实现层约定 #6/§7）。

    有效窗（n≥地板）≥4 才产斜率；返回 {slope, n_windows, first, last,
    delta}（first/last=首末有效窗均值，delta=末−首，单位 pp 由调用侧换算）。
    """
    items = sorted((w, m) for w, m in window_means.items() if m is not None)
    if len(items) < MIN_WINDOWS_FOR_SLOPE:
        return None
    xs = [float(window_center(w)) for w, _ in items]
    ys = [m for _, m in items]
    slope = ols_slope(xs, ys)
    if slope is None:
        return None
    return {
        "slope": slope,
        "n_windows": len(items),
        "first": items[0][1],
        "last": items[-1][1],
        "delta": items[-1][1] - items[0][1],
    }


def sign(x: float) -> int:
    """符号（+1/−1/0；浮点护栏 1e-12）。"""
    if x > 1e-12:
        return 1
    if x < -1e-12:
        return -1
    return 0
