"""票 13（method-audit，E-51 方向 A 兑现）：第三窗前向确认——前向评估机具。

冻结 prereg：docs/plans/method-audit-20261114/research/13-forward-confirm/prereg.md
（冻结 commit 先于任何前向读数；本脚本为冻结设计的逐字实现）。判据口径：
新周 α 存活配对的 McNemar 精确单侧检验（方向 GBM>DC），单次终读
（n 不一致格达功效目标 28 或满 26 个日历周〔2027-05-16〕，先到为准），
月度读数只落描述性面、禁判读。

三种用法：

1. 前向评估（读冻结排除集 + 前向 run 库的新周 weekly_log）::

   uv run python docs/plans/method-audit-20261114/research/13-forward-confirm/evaluate_forward.py FORWARD_DB [--as-of YYYY-MM-DD] [--force-off-schedule]

   未到期（前向面空 / n 不一致格 <28 且未越日历截止）⇒ 只出**方向盲向**
   描述性面（累计新周数、n_discordant 触发进度、两臂存活合计——修订 2：
   分臂边际可经恒等式 b=(n+alive_gbm−alive_dc)/2 逆推 b/c，故不披露），
   **不计算不打印** b/c 构成与 p 值，退出码 3；到期 ⇒ 终读（McNemar 精确
   p + 构成 + 预冻结判决词），退出码 0。月读日栅栏：n≥28 但 as-of 非月读日
   ⇒ 拒发终读（退出码 3，提示 --force-off-schedule；用则输出记 DEVIATION）。

2. 排除集冻结程序（prereg §2 逐字；幂等=同源重跑逐字节一致）::

   evaluate_forward.py --make-exclusion-set SRC_DB OUT

   源=票 12 修订 1 重跑库（两臂 latest done run 按 label 甄别），键集=
   两臂 summary.fusion_alpha.weekly_log 的（联赛, ISO 周）并集。

3. dry-run 管线冒烟（ma12 库历史尾周伪前向面）::

   evaluate_forward.py --dry-run [SRC_DB]

   用 ma12 共同面最后 10 个 ISO 周作伪前向格走完整终读路径——伪格全部
   取自冻结排除集内的历史周（**不产生任何前向读数**），全程只打印不落账。

退出码：0=终读完成 / 1=用法错误（缺参、库不存在、--as-of 非法日期）/
2=fail-loud（排除集 sha 不符、label 无 done run 或最新行非 done〔僵尸甄别〕、
weekly_log 缺席、冻结常量被篡改）/ 3=未到期或月读日栅栏拒发（描述性面，禁判读）。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import sys
from argparse import ArgumentParser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from pathlib import Path

from scipy.stats import norm

from goalx_backend.modelling.fusion import ALPHA_STEP

# --- 冻结常量（prereg-13 逐字；不得调整） --------------------------------
FREEZE_DATE = date(2026, 11, 15)  # 冻结锚=prereg 冻结 commit 作者日期（周日，ISO 2026-W46）
FIRST_FORWARD_WEEK = "2026-W47"  # 首个前向周（ISO 周一 2026-11-16 > 冻结日 ⇒ 周内开球全在冻结后）
CALENDAR_CAP = date(2027, 5, 16)  # 26 个日历周截止（2026-11-15 + 182 天，含当日）
CAP_LAST_WEEK = "2027-W19"  # 终读窗末周（cap 日所在 ISO 周；周一起算的格全在窗内）
N_TARGET_DISCORDANT = 28  # 功效目标：精确枚举 80% 功效最小 n（prereg §4 闭式复算）
PI_PLAN = 786 / 1068  # 规划胜份额（GBM 活 DC 不活 / 不一致格，E-51 读数）
DISC_RATE_PLAN = 1068 / 3898  # 规划不一致率（0.2740/格，E-51 共同面读数）
POWER_TARGET = 0.80
P_GATE = 0.05  # McNemar 精确单侧 p ≤ 0.05（恰等取过）⇒ 确认
EXCLUSION_SHA256 = (  # 冻结排除集文件 sha256（篡改即 fail-loud）
    "a6f1492a691dfbc4d558d60935e2b0a40f121e7c8244f35ebfbbf19bca090209"
)
TAIL_WEEKS_DRY_RUN = 10  # dry-run 伪前向面=ma12 共同面最后 N 个 ISO 周
VERDICT_CONFIRM = (
    "确认 ⇒ 「E-51 升级为三窗确认」：家族 C 的重开问题转 L-30 人裁（仍不自动重开）"
)
VERDICT_NOT_CONFIRM = (
    "未确认 ⇒ 「E-51 维持 candidate，本线 parked」：留门重开条件="
    "新纪元数据/协议升级/独立面信号再现（不直接关闭原则）"
)
EXCLUSION_LABELS = ("ma12-dc-era-control", "ma12-gbm-tuned")  # 冻结源两臂 label
FORWARD_LABEL_DC = "ma13-forward-dc-control"  # 前向 DC 对照臂 run label
FORWARD_LABEL_GBM = "ma13-forward-gbm-tuned"  # 前向调参 GBM 臂 run label
MONTHLY_READS = (  # 月读日（每月 15 日，双休顺延次一工作日；末日=cap 后终读兜底）
    date(2026, 12, 15),
    date(2027, 1, 15),
    date(2027, 2, 15),
    date(2027, 3, 15),
    date(2027, 4, 15),
    date(2027, 5, 17),  # 05-15 周六顺延；cap 2027-05-16（周日）后首个工作日
)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_EXCLUSION_FILE = (
    _REPO_ROOT
    / "docs/plans/method-audit-20261114/research/13-forward-confirm/exclusion-set.json"
)
DEFAULT_ARCHIVE_DB = (
    _REPO_ROOT / ".scratch/method-audit-20261114/run-artifacts/goalx-research-ma12.db"
)
_RETRO_LIST_CAP = 20  # 回溯键披露打印上限（防刷屏；总数恒打印）


# --- 精确二项/McNemar 机具（Fraction 精确有理算术） ------------------------


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X ≥ k)，X~Bin(n, p)——Fraction 精确有理算术（F4 措辞如实现）。

    组合数 math.comb 为精确整数；p 与 1−p 按其 float 值的精确二进有理展开
    参与运算，逐项乘加零中间舍入，全和只在末尾 float() 一次舍入——结果=
    精确和的正确舍入 float。运算域 n ≤ 数百（组合数 ~10^88 与 2^n 幂均在
    整数/有理精确域，无溢出；n≤300 为设计域）。
    """

    if not 0 <= k <= n:
        raise ValueError(f"二项尾参数越界：k={k}, n={n}")
    p_frac = Fraction(p)
    q_frac = 1 - p_frac
    total = sum(
        Fraction(math.comb(n, i)) * p_frac**i * q_frac ** (n - i)
        for i in range(k, n + 1)
    )
    return float(total)


def exact_mcnemar_p(b: int, c: int) -> float:
    """McNemar 精确单侧 p（方向 GBM>DC）。

    b=GBM 活 DC 不活的不一致格数，c=DC 活 GBM 不活；零假设下
    b ~ Bin(b+c, 0.5)，p = P(X ≥ b)。精确值恒正（最小 0.5^(b+c)），
    报告表述按 prereg §7：p<0.0001 或 4 位小数，禁印 0.0000。
    """

    if b < 0 or c < 0:
        raise ValueError(f"McNemar 计数非负：b={b}, c={c}")
    if b + c == 0:
        raise ValueError("不一致格数为零（fail-loud：终读面前置校验应拦截）")
    return binom_sf(b, b + c, 0.5)


def fmt_p(p_value: float) -> str:
    """p 报告表述（prereg §7：一律 p<x 或精确小数，禁印 0.0000）。"""

    if p_value < 1e-4:
        return f"p<0.0001（精确值 {p_value:.3e}）"
    return f"p={p_value:.4f}"


def critical_value(n: int, gate: float = P_GATE) -> int:
    """单侧精确检验临界值：最小 k 使 P(Bin(n,.5) ≥ k) ≤ gate。"""

    return next((k for k in range(0, n + 1) if binom_sf(k, n, 0.5) <= gate), n + 1)


def power_at(n: int, pi: float, gate: float = P_GATE) -> float:
    """真胜份额 π 下 n 不一致格的精确检验功效。

    临界值 >n（极小 n 下任何观测都过不了门）⇒ 永不拒绝，功效 0。
    """

    crit = critical_value(n, gate)
    return 0.0 if crit > n else binom_sf(crit, n, pi)


def minimal_n_for_power(pi: float, target: float = POWER_TARGET, n_max: int = 200) -> int:
    """功效 ≥ target 的最小 n（精确枚举；prereg §4 冻结值 28 的复算器）。"""

    for n in range(1, n_max + 1):
        if power_at(n, pi) >= target:
            return n
    raise ValueError(f"n ≤ {n_max} 内无功效 ≥{target} 的 n（fail-loud）")


def closed_form_n(pi: float, gate: float = P_GATE, target: float = POWER_TARGET) -> float:
    """闭式正态近似 n₀（无连续性校正；prereg §4 过程展示用，非冻结值）。

    n₀ = (z_{1-gate}·0.5 + z_{1-target}·√(π(1-π)))² / (π−0.5)²
    """

    z_gate = float(norm.ppf(1.0 - gate))
    z_power = float(norm.ppf(target))
    return (z_gate * 0.5 + z_power * math.sqrt(pi * (1.0 - pi))) ** 2 / (pi - 0.5) ** 2


def check_frozen_constants() -> None:
    """冻结常量完整性（篡改即 fail-loud）：功效目标=规划胜份额精确枚举复算值。"""

    recomputed = minimal_n_for_power(PI_PLAN)
    if recomputed != N_TARGET_DISCORDANT:
        raise ValueError(
            f"冻结功效目标 {N_TARGET_DISCORDANT} ≠ 精确复算 {recomputed}"
            f"（π={PI_PLAN:.6f}，80% 功效）——冻结常量被篡改（fail-loud）"
        )


# --- 排除集（冻结程序：ma12 两臂 weekly_log 周键并集） --------------------


@dataclass(frozen=True)
class ExclusionSet:
    """冻结排除集：ma12 两臂 alpha_log 周键并集（prereg §2，钉死清单）。"""

    keys: frozenset[tuple[str, str]]
    n_union: int
    n_common: int
    sha256: str


def make_exclusion_payload(db_path: Path) -> dict[str, object]:
    """从 ma12 重跑库生成排除集载荷（确定性：无时间戳，重跑逐字节一致）。

    源两臂按 label 取 latest done run（僵尸 running 行勿用，票 12 甄别法）；
    键集=两臂 summary.fusion_alpha.weekly_log 的（联赛, ISO 周）并集。
    """

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        label_dc, label_gbm = EXCLUSION_LABELS
        faces: dict[str, dict[tuple[str, str], float]] = {}
        run_ids: dict[str, int] = {}
        for label in EXCLUSION_LABELS:
            faces[label], arm = weekly_log_face(conn, label)
            run_ids[label] = arm.run_id
    finally:
        conn.close()
    face_dc = faces[label_dc]
    face_gbm = faces[label_gbm]
    union = face_dc.keys() | face_gbm.keys()
    return {
        "source_db": ".scratch/method-audit-20261114/run-artifacts/goalx-research-ma12.db",
        "source_db_sha256": sha256_file(db_path),
        "procedure": (
            "evaluate_forward.py --make-exclusion-set：两臂 latest done run 的 "
            "summary.fusion_alpha.weekly_log（联赛, ISO 周）键并集（prereg-13 §2 冻结）"
        ),
        "runs": [
            {"label": label, "run_id": run_id, "n_weeks": len(faces[label])}
            for label, run_id in run_ids.items()
        ],
        "n_common": len(face_dc.keys() & face_gbm.keys()),
        "n_union": len(union),
        "only_dc": [fmt_key(k) for k in sorted(face_dc.keys() - face_gbm.keys())],
        "only_gbm": [fmt_key(k) for k in sorted(face_gbm.keys() - face_dc.keys())],
        "keys": [fmt_key(k) for k in sorted(union)],
    }


def serialize_payload(payload: dict[str, object]) -> str:
    """排除集确定性序列化（幂等字节）。"""

    return json.dumps(payload, ensure_ascii=False, indent=1) + "\n"


def sha256_file(path: Path) -> str:
    """文件 sha256（排除集与源库身份）。"""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_exclusion(path: Path, expect_sha: str = EXCLUSION_SHA256) -> ExclusionSet:
    """读冻结排除集并校验 sha256（不符=fail-loud——排除集冻结后不得改动）。"""

    if not path.exists():
        raise ValueError(f"冻结排除集缺失：{path}（fail-loud）")
    actual = sha256_file(path)
    if actual != expect_sha:
        raise ValueError(
            f"排除集 sha256 不符：文件={actual} 冻结={expect_sha}（fail-loud："
            "排除集冻结后不得随结果调整）"
        )
    payload = json.loads(path.read_text(encoding="utf-8"))
    keys = frozenset(parse_key(entry) for entry in payload["keys"])
    return ExclusionSet(
        keys=keys,
        n_union=int(payload["n_union"]),
        n_common=int(payload["n_common"]),
        sha256=actual,
    )


def fmt_key(key: tuple[str, str]) -> str:
    """（联赛, 周）复合键的序列化形态：``联赛|ISO周``（validate.py 同款）。"""

    return f"{key[0]}|{key[1]}"


def parse_key(entry: str) -> tuple[str, str]:
    """反解析 ``联赛|ISO周`` 复合键。"""

    comp, week = entry.split("|")
    return comp, week


# --- run 库读取（只读 URI；label 甄别僵尸行 + run 身份披露） -----------------


@dataclass(frozen=True)
class ArmRun:
    """所读 run 的身份披露（票 13 F3：读数必须可追溯到具体 run 行）。"""

    label: str
    run_id: int
    created_at: str


def weekly_log_face(
    conn: sqlite3.Connection, label: str
) -> tuple[dict[tuple[str, str], float], ArmRun]:
    """指定 label 的 latest done run 的逐周 α 面 + run 身份（weekly_log 缺席 fail-loud）。"""

    run_id = find_run_by_label(conn, label)
    (summary, created_at) = conn.execute(
        "SELECT summary, created_at FROM backtest_runs WHERE id = ?", (run_id,)
    ).fetchone()
    block = json.loads(summary).get("fusion_alpha", {})
    weekly = block.get("weekly_log") if isinstance(block, dict) else None
    if not isinstance(weekly, list) or not weekly:
        raise ValueError(
            f"label={label!r} run={run_id} 无 fusion_alpha.weekly_log（fail-loud）"
        )
    face = {
        (str(row["competition"]), str(row["week"])): float(row["alpha"]) for row in weekly
    }
    return face, ArmRun(label=label, run_id=run_id, created_at=str(created_at))


def find_run_by_label(conn: sqlite3.Connection, label: str) -> int:
    """按标签取最新 done run（僵尸甄别 fail-loud，票 12 甄别法 + 票 13 F3 收紧）。

    最新行（max id）非 done（如 running 僵尸）⇒ fail-loud 拒读：静默落回旧
    done run 会把部分写入的面当完备面读（排除集生成侧与本侧同一甄别法）。
    """

    rows = conn.execute(
        "SELECT id, status FROM backtest_runs WHERE label = ? ORDER BY id", (label,)
    ).fetchall()
    done = [int(run_id) for run_id, status in rows if str(status) == "done"]
    if not done:
        raise ValueError(f"标签 {label!r} 无 done run（fail-loud；僵尸行勿用）")
    latest_id, latest_status = rows[-1]
    if str(latest_status) != "done":
        raise ValueError(
            f"标签 {label!r} 最新 run {int(latest_id)} status={latest_status} 非 done"
            "（fail-loud 僵尸甄别：静默读旧 done run 禁止——先等在跑 run 落定或清理）"
        )
    return int(latest_id)


# --- 前向面构造与检查点 ----------------------------------------------------


@dataclass(frozen=True)
class ForwardFace:
    """前向评估面：两臂配对格 + 三类披露（历史重走/回溯/单臂）。"""

    pairs: dict[tuple[str, str], tuple[float, float]]  # key -> (α_dc, α_gbm)
    n_rewalked: int  # 排除集内历史键数（前向 run 重走历史，按冻结清单静默剔除）
    retro: list[tuple[str, str]]  # 不在排除集但周 <2026-W47（gold 回填漂移，不进面）
    single_arm: list[tuple[str, str]]  # 仅单臂有 α 的前向周键（不配对，披露）
    beyond_window: list[tuple[str, str]]  # 周 >2027-W19（终读窗外，披露）


def build_forward_face(
    face_dc: dict[tuple[str, str], float],
    face_gbm: dict[tuple[str, str], float],
    exclusion: ExclusionSet,
) -> ForwardFace:
    """前向面：两臂 weekly_log 中「不在冻结排除集且周 ≥2026-W47」的配对格。

    资格判据（prereg §2 机械补全）：周键 ≥FIRST_FORWARD_WEEK ⇔ 该周 ISO 周一
    2026-11-16 晚于冻结日 2026-11-15 ⇒ 周内开球全在冻结后；周键 <2026-W47 且
    不在排除集=gold 回填出的历史格（开球先于冻结，**非前向**，逐键披露）。
    终读窗：周键 ≤CAP_LAST_WEEK（2027-W19），窗外格披露不进门。
    """

    union = face_dc.keys() | face_gbm.keys()
    not_excluded = union - exclusion.keys
    retro = sorted(key for key in not_excluded if key[1] < FIRST_FORWARD_WEEK)
    fresh = sorted(key for key in not_excluded if key[1] >= FIRST_FORWARD_WEEK)
    pairs: dict[tuple[str, str], tuple[float, float]] = {}
    single_arm: list[tuple[str, str]] = []
    for key in fresh:
        in_dc, in_gbm = key in face_dc, key in face_gbm
        if in_dc and in_gbm:
            pairs[key] = (face_dc[key], face_gbm[key])
        else:
            single_arm.append(key)
    beyond_window = sorted(key for key in pairs if key[1] > CAP_LAST_WEEK)
    return ForwardFace(
        pairs=pairs,
        n_rewalked=len(union & exclusion.keys),
        retro=retro,
        single_arm=single_arm,
        beyond_window=beyond_window,
    )


def is_survivor(alpha: float) -> bool:
    """α 存活（α≥0.05=G3 判据，fusion.py ALPHA_STEP 同门）。"""

    return alpha >= ALPHA_STEP


def read_window(face: ForwardFace) -> list[tuple[str, str]]:
    """终读窗内的配对格键（周 ≤2027-W19）。"""

    return [key for key in face.pairs if key[1] <= CAP_LAST_WEEK]


def mcnemar_counts(face: ForwardFace) -> tuple[int, int]:
    """读窗上的 (b, c)：b=GBM 活 DC 不活，c=DC 活 GBM 不活。"""

    b = c = 0
    for key in read_window(face):
        alpha_dc, alpha_gbm = face.pairs[key]
        gbm_alive, dc_alive = is_survivor(alpha_gbm), is_survivor(alpha_dc)
        if gbm_alive and not dc_alive:
            b += 1
        elif dc_alive and not gbm_alive:
            c += 1
    return b, c


def discordant_count(face: ForwardFace) -> int:
    """读窗不一致格数（触发统计量）。

    只计数不分组——未到期路径不计算 b/c 构成（效应方向不落地），
    peeking 禁令的机械兑现（prereg §6）。
    """

    return sum(
        1
        for key in read_window(face)
        if is_survivor(face.pairs[key][0]) != is_survivor(face.pairs[key][1])
    )


def due_status(
    n_discordant: int, as_of: date, *, force_off_schedule: bool = False
) -> tuple[bool, str]:
    """检查点（prereg §6）：触发 A 只在月读日发；触发 B=越 26 周日历截止。

    月读日栅栏（F2）：n 不一致格 ≥28（量已到）但 as_of 非月读日 ⇒ 拒发终读
    ——「先到为准」的时点半边：首个 n≥28 的**月读日**即终读日（prereg §6
    检查时点=月读日）。--force-off-schedule 可离程终读，触发词记 DEVIATION
    （偏差如实标注，prereg §9）；越 cap（触发 B 兜底）不受栅栏限制。
    """

    if n_discordant >= N_TARGET_DISCORDANT:
        if as_of in MONTHLY_READS or as_of > CALENDAR_CAP:
            return True, f"触发 A：n 不一致格 {n_discordant} ≥ 功效目标 {N_TARGET_DISCORDANT}"
        if force_off_schedule:
            return True, (
                f"触发 A（DEVIATION：{as_of} 非月读日，--force-off-schedule "
                f"离程终读——偏差如实标注）：n 不一致格 {n_discordant}"
                f" ≥ 功效目标 {N_TARGET_DISCORDANT}"
            )
        return False, (
            f"月读日栅栏拒发终读：n 不一致格 {n_discordant} ≥ {N_TARGET_DISCORDANT}"
            f" 但 {as_of} 非月读日（月读日：{'、'.join(str(d) for d in MONTHLY_READS)}"
            f"）——首个 n≥28 的月读日即终读日（prereg-13 §6）；确需离程终读加 "
            "--force-off-schedule（输出记 DEVIATION）"
        )
    if as_of > CALENDAR_CAP:
        return True, f"触发 B：越 26 个日历周截止（{CALENDAR_CAP}，as-of {as_of}）"
    return False, (
        f"未到期：n 不一致格 {n_discordant} < {N_TARGET_DISCORDANT} 且 {as_of} ≤ 截止 "
        f"{CALENDAR_CAP}"
    )


def print_face_disclosure(face: ForwardFace) -> None:
    """面构成披露（前向评估与终读共用）。"""

    print(
        f"[face] 配对格 {len(read_window(face))}（窗外格 {len(face.beyond_window)}"
        " 披露不进门）；排除集内历史键 "
        f"{face.n_rewalked}（重走，剔除）；回溯键 {len(face.retro)}"
        f"（gold 回填，不进面）；单臂键 {len(face.single_arm)}（不配对，披露）"
    )
    if face.retro:
        for key in face.retro[:_RETRO_LIST_CAP]:
            print(f"  回溯 {fmt_key(key)}")
        if len(face.retro) > _RETRO_LIST_CAP:
            print(f"  …共 {len(face.retro)} 个（上限 {_RETRO_LIST_CAP}，全量见 run 面）")


def describe_accrual(face: ForwardFace, n_discordant: int, as_of: date, reason: str) -> None:
    """未到期/月读描述性面（prereg §6+修订 2：方向盲向，禁判读）。

    只披露三量：累计新周数（读窗配对格数）、n 不一致格、两臂存活合计。
    **不分臂披露存活边际**——alive_gbm−alive_dc=b−c，配合 n 可经恒等式
    b=(n+alive_gbm−alive_dc)/2 逆推 b/c（修订 2 缘由：原「不可逆推」命题
    为假），三量面下 (b,c) 不可解，触发进度可见而效应方向不可见
    （peeking 禁令的机械兑现）。
    """

    window = read_window(face)
    alive_pooled = sum(
        1 for k in window for alpha in face.pairs[k] if is_survivor(alpha)
    )
    print_face_disclosure(face)
    print(
        f"[accrual] 截至 {as_of}：累计新周数（配对格）{len(window)}；"
        f"n 不一致格 {n_discordant}（目标 {N_TARGET_DISCORDANT}；"
        f"规划不一致率 {DISC_RATE_PLAN:.4f}/格）；两臂存活合计 {alive_pooled}"
        "（不分臂——方向盲向面，修订 2）"
    )
    print(f"[status] {reason}；描述性面，禁判读（prereg-13 §6 月读纪律+修订 2）")


def run_terminal_read(face: ForwardFace, trigger: str) -> int:
    """终读（单次）：McNemar 精确单侧 p + 构成 + 预冻结判决词。返回退出码 0。"""

    b, c = mcnemar_counts(face)
    n_disc = b + c
    if n_disc == 0:
        print("[STOP] 终读面不一致格为 0（无法检验）——如实上报协调者，不判读（fail-loud）")
        return 2
    window = read_window(face)
    both_alive = sum(
        1 for k in window if is_survivor(face.pairs[k][0]) and is_survivor(face.pairs[k][1])
    )
    neither_alive = len(window) - n_disc - both_alive
    p_value = exact_mcnemar_p(b, c)
    print(f"[terminal] 终读（{trigger}）——单次终读，读后本线闭面（prereg-13 §5）")
    print_face_disclosure(face)
    print(f"[mcnemar] b（GBM 活 DC 不活）={b}；c（DC 活 GBM 不活）={c}；n=b+c={n_disc}")
    print(
        f"[mcnemar] 构成：一致格 {len(window) - n_disc}"
        f"（双双活 {both_alive} / 双双不活 {neither_alive}）"
    )
    print(
        f"[mcnemar] 精确单侧 p=P(Bin({n_disc},0.5) ≥ {b})={fmt_p(p_value)}"
        f"（门 ≤{P_GATE}，恰等取过）⇒ {'PASS' if p_value <= P_GATE else 'FAIL'}"
    )
    verdict = VERDICT_CONFIRM if p_value <= P_GATE else VERDICT_NOT_CONFIRM
    print(f"\n[verdict] {verdict}")
    _print_league_descriptives(face)
    return 0


def _print_league_descriptives(face: ForwardFace) -> None:
    """终读描述性（不进门）：league 级存活与不一致构成。"""

    print("[descriptive] league 级：")
    for league in sorted({key[0] for key in face.pairs}):
        members = [k for k in read_window(face) if k[0] == league]
        if not members:
            continue
        alive_dc = sum(1 for k in members if is_survivor(face.pairs[k][0]))
        alive_gbm = sum(1 for k in members if is_survivor(face.pairs[k][1]))
        b_l = sum(
            1
            for k in members
            if is_survivor(face.pairs[k][1]) and not is_survivor(face.pairs[k][0])
        )
        c_l = sum(
            1
            for k in members
            if is_survivor(face.pairs[k][0]) and not is_survivor(face.pairs[k][1])
        )
        print(
            f"  {league}: n={len(members)} DC 存活 {alive_dc} / GBM 存活 {alive_gbm}"
            f" / 不一致 +{b_l}−{c_l}"
        )


def run_forward(db_path: Path, as_of: date, *, force_off_schedule: bool = False) -> int:
    """前向评估主流程：排除集校验 → 前向面 → 检查点 →（到期才）终读。"""

    check_frozen_constants()
    exclusion = load_exclusion(_EXCLUSION_FILE)
    print(
        f"[exclusion] 冻结排除集 {len(exclusion.keys)} 键"
        f"（并集 {exclusion.n_union} / 共同 {exclusion.n_common}，sha256 校验 PASS）"
    )
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        face_dc, arm_dc = weekly_log_face(conn, FORWARD_LABEL_DC)
        face_gbm, arm_gbm = weekly_log_face(conn, FORWARD_LABEL_GBM)
    finally:
        conn.close()
    print(
        f"[arms] {arm_dc.label} ← run {arm_dc.run_id}（created {arm_dc.created_at}）；"
        f"{arm_gbm.label} ← run {arm_gbm.run_id}（created {arm_gbm.created_at}）"
    )
    face = build_forward_face(face_dc, face_gbm, exclusion)
    if not face.pairs:
        print_face_disclosure(face)  # 空面前向面也要披露回溯/单臂键（漂移守则）
        note = (
            "——已越 26 周日历截止而前向面为空：数据面异常，上报协调者"
            if as_of > CALENDAR_CAP
            else ""
        )
        print(f"[status] 未到期——前向配对格 0{note}（诚实输出，不判读）")
        return 3
    n_disc = discordant_count(face)
    due, reason = due_status(n_disc, as_of, force_off_schedule=force_off_schedule)
    if not due:
        describe_accrual(face, n_disc, as_of, reason)
        return 3
    return run_terminal_read(face, reason)


def run_make_exclusion_set(src_db: Path, out_path: Path) -> int:
    """排除集冻结程序（幂等：同源库重跑逐字节一致）。"""

    payload = make_exclusion_payload(src_db)
    out_path.write_text(serialize_payload(payload), encoding="utf-8")
    print(f"[exclusion-set] 写出 {out_path}")
    print(
        f"[exclusion-set] 并集 {payload['n_union']} 键"
        f"（DC 独有 {len(payload['only_dc'])} / GBM 独有 {len(payload['only_gbm'])}"
        f" / 共同 {payload['n_common']}）；sha256={sha256_file(out_path)}"
    )
    return 0


def run_dry_run(src_db: Path) -> int:
    """dry-run 管线冒烟：ma12 历史尾周伪前向面走完整终读路径。

    伪前向格=ma12 共同面最后 TAIL_WEEKS_DRY_RUN 个 ISO 周的全部配对格——
    构造上全部取自冻结排除集内的历史周（不可能触及真前向周），终读机具
    全程只打印不落账；输出无证据资格（历史面，票 12 已消费）。
    """

    print("[DRY-RUN] 管线冒烟——伪前向面=ma12 历史尾周（冻结排除集成员，非前向读数，不落账）")
    check_frozen_constants()
    exclusion = load_exclusion(_EXCLUSION_FILE)
    conn = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    try:
        label_dc, label_gbm = EXCLUSION_LABELS
        face_dc, arm_dc = weekly_log_face(conn, label_dc)
        face_gbm, arm_gbm = weekly_log_face(conn, label_gbm)
    finally:
        conn.close()
    print(
        f"[arms] {arm_dc.label} ← run {arm_dc.run_id}（created {arm_dc.created_at}）；"
        f"{arm_gbm.label} ← run {arm_gbm.run_id}（created {arm_gbm.created_at}）"
    )
    common = face_dc.keys() & face_gbm.keys()
    tail_weeks = set(sorted({key[1] for key in common})[-TAIL_WEEKS_DRY_RUN:])
    pseudo_pairs = {
        key: (face_dc[key], face_gbm[key]) for key in common if key[1] in tail_weeks
    }
    leaked = [key for key in pseudo_pairs if key not in exclusion.keys]
    if leaked:
        raise ValueError(f"dry-run 伪前向格泄漏真前向键 {len(leaked)} 个（fail-loud）")
    pseudo_face = ForwardFace(
        pairs=pseudo_pairs,
        n_rewalked=0,
        retro=[],
        single_arm=[],
        beyond_window=[key for key in pseudo_pairs if key[1] > CAP_LAST_WEEK],
    )
    print(
        f"[DRY-RUN] 伪前向面 {len(pseudo_pairs)} 格，全部 ∈ 冻结排除集"
        f"（{len(pseudo_pairs)}/{len(pseudo_pairs)} 校验 PASS）"
    )
    trigger = "DRY-RUN 强制终读——真实路径按 prereg §5 检查点触发，此处仅冒烟"
    code = run_terminal_read(pseudo_face, trigger)
    print("[DRY-RUN] 冒烟完成——零前向读数零落账（输出仅为机具验证，无证据资格）")
    return code


def _run_checked(action: str, runner: Callable[[], int]) -> int:
    """执行子流程并统一 fail-loud 语义（ValueError → 退出码 2）。"""

    try:
        return runner()
    except ValueError as exc:
        print(f"[STOP] {action}：{exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    """CLI 入口（只读 DB；退出码 0/1/2/3 见模块注）。"""

    parser = ArgumentParser(description="票 13 前向确认评估机具（prereg-13 冻结实现）")
    parser.add_argument("forward_db", nargs="?", help="前向 run 库路径（前向评估模式）")
    parser.add_argument("--as-of", help="评估日（YYYY-MM-DD，缺省今天；检查点判读用）")
    parser.add_argument(
        "--force-off-schedule",
        action="store_true",
        help="离程终读（非月读日 n≥28 时越过月读日栅栏；输出记 DEVIATION，偏差如实报告）",
    )
    parser.add_argument(
        "--make-exclusion-set",
        nargs=2,
        metavar=("SRC_DB", "OUT"),
        help="排除集冻结程序（ma12 库 → JSON，幂等）",
    )
    parser.add_argument(
        "--dry-run",
        nargs="?",
        const=str(DEFAULT_ARCHIVE_DB),
        help="管线冒烟（缺省 ma12 档案库；历史尾周伪前向面，不落账）",
    )
    args = parser.parse_args(argv)

    if args.make_exclusion_set:
        src, out = (Path(p) for p in args.make_exclusion_set)
        if not src.exists():
            print(f"[ERROR] 源库不存在：{src}", file=sys.stderr)
            return 1
        return _run_checked("排除集生成", lambda: run_make_exclusion_set(src, out))
    if args.dry_run:
        src = Path(args.dry_run)
        if not src.exists():
            print(f"[ERROR] 源库不存在：{src}", file=sys.stderr)
            return 1
        return _run_checked("dry-run", lambda: run_dry_run(src))
    if not args.forward_db:
        print(
            "[ERROR] 前向评估模式需要 FORWARD_DB（或用 --make-exclusion-set / --dry-run）",
            file=sys.stderr,
        )
        return 1
    db_path = Path(args.forward_db)
    if not db_path.exists():
        print(f"[ERROR] 前向 run 库不存在：{db_path}", file=sys.stderr)
        return 1
    # F5：--as-of 解析进受检区（用法错误 [ERROR] 干净退出 1，不裸 traceback）
    try:
        as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    except ValueError as exc:
        print(
            f"[ERROR] --as-of 非法日期（YYYY-MM-DD）：{args.as_of!r}（{exc}）",
            file=sys.stderr,
        )
        return 1
    return _run_checked(
        "前向评估",
        lambda: run_forward(db_path, as_of, force_off_schedule=args.force_off_schedule),
    )


if __name__ == "__main__":
    raise SystemExit(main())
