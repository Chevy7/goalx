"""票 12（method-audit，L-30③）：调参 GBM α 存活验证——保存面回放分析脚本。

冻结 prereg：docs/plans/method-audit-20261114/research/12-alpha-validation/prereg.md
（冻结 commit efd7379，先于任何结果计算）。本脚本为冻结设计的逐字实现：

1. 逐周 α 经 fusion.py 既有路径（FusionState.fit_for_week / record）从 run1/run3
   保存的预测行+赛果重算（只读 DB，零新训练）；
2. golden 复现门（fail-loud）：两臂各自全周面重算存活率必须复现 26.56%/13.70
   （1e-9 容差，四舍五入到报告位数后逐位同）；不能复现＝立即停止退出码 2，
   不计算任何判据统计量（prereg 冻结词：禁止换设计自修）；
3. 门过后才计算：共同周交集面（空交集 fail-loud）上的两款主判据
   （现代窗一致性 ≥10.0pp / 周级成对符号翻转置换 p≤0.05）与描述性统计。

修订 1（2026-11-14 人裁 A）：引擎前瞻修落 weekly_log 后重跑两臂——
``--v2 [NEW_DB]`` 走确定性门（golden v2：新 run 预测行与 run1/run3 逐位
一致 + alpha_log 全周面存活率复现金值），门过在新 run 的 weekly_log
共同周交集面上执行原两款判据（逐字零改动）。

已知数据事实（实现前核查，见报告 §2）：保存行 had_probs 是**融合后**三向
（backtest.py `_record_week_predictions` 落 had_out=fuse(prefused, fair, α_w)），
引擎融合史的模型侧（prefused）未持久化——α=0 周（had≡fair）在存储面彻底
丢失模型侧信息，且 22/19 个暖机周零预测行（引擎记 α、面上不可见）。故本
DB 上 golden 门预期 fail-loud；脚本按 prereg 停止并输出核账诊断（不换设计）。

用法：uv run python docs/plans/method-audit-20261114/research/12-alpha-validation/
validate.py [--db PATH]（默认 .scratch/method-audit-20261114/run-artifacts/
goalx-research-ma08.db）
"""

from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from goalx_backend.evaluation.backtest import match_week_key
from goalx_backend.modelling.fusion import ALPHA_STEP, FusionState, alpha_survival

# --- 冻结常量（prereg-12 逐字；不得调整） --------------------------------
DC_RUN = 1  # run1=DC 对照臂（done）
GBM_RUN = 3  # run3=调参 GBM 臂（done；run2 僵尸勿用）
GOLDEN_RATES = {DC_RUN: "0.1370", GBM_RUN: "0.2656"}  # 报告位数（4dp）
GOLDEN_TOL = 1e-9
MODERN_START = date(2019, 3, 1)  # JC 变价纪元：比赛日 ≥ 此日为现代窗（恰界落现代窗）
PERM_SEED = 20261114
PERM_DRAWS = 10_000
DELTA_GATE_PP = 10.0  # 判据一：Δ ≥ 10.0 个百分点（恰等取过）
P_GATE = 0.05  # 判据二：置换 p ≤ 0.05
# 融合参数＝run params（两臂同车）：era 模式 / 窗 1000 / 冷启动 200
FUSION_MODE = "era"
FUSION_WINDOW = 1000
FUSION_MIN_SAMPLES = 200

_REPO_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_DB = (
    _REPO_ROOT / ".scratch/method-audit-20261114/run-artifacts/goalx-research-ma08.db"
)


@dataclass(frozen=True)
class PredRow:
    """一条保存的预测行（只读面）。"""

    competition: str
    match_date: str
    era: str
    ftr: str
    had: dict[str, float]
    fair: dict[str, float]


def load_predictions(conn: sqlite3.Connection, run_id: int) -> list[PredRow]:
    """单 run 全部预测行（含赛果 ftr 与 fair 三向）。"""

    cursor = conn.execute(
        "SELECT competition, match_date, era, ftr, had_probs, fair_probs "
        "FROM backtest_predictions WHERE run_id = ?",
        (run_id,),
    )
    return [
        PredRow(
            competition=comp,
            match_date=mdate,
            era=era,
            ftr=ftr,
            had=json.loads(had),
            fair=json.loads(fair),
        )
        for comp, mdate, era, ftr, had, fair in cursor
    ]


def group_rows_by_week(
    rows: list[PredRow],
) -> list[tuple[str, list[PredRow]]]:
    """按（联赛, ISO 周）分组并按周键排序；周内按（日期, 比赛键）排序。"""

    weeks: dict[str, list[PredRow]] = {}
    for row in sorted(rows, key=lambda r: (r.match_date, _stable_key(r))):
        weeks.setdefault(_week_id(row), []).append(row)
    return [(key, week) for key, week in sorted(weeks.items())]


def _stable_key(row: PredRow) -> str:
    """周内并列日期的稳定次序（引擎按日期排；并列时取确定性次序）。"""

    return json.dumps([row.era, row.ftr, row.had, row.fair], sort_keys=True)


def _week_id(row: PredRow) -> str:
    """(competition, ISO 周) 复合键。"""

    return f"{row.competition}|{match_week_key(row.match_date)}"


def _group_by_competition(rows: list[PredRow]) -> dict[str, list[PredRow]]:
    """按联赛分桶（联赛作用域状态机的公共入口）。"""

    by_competition: dict[str, list[PredRow]] = {}
    for row in rows:
        by_competition.setdefault(row.competition, []).append(row)
    return by_competition


def replay_alpha_face(rows: list[PredRow]) -> list[dict[str, object]]:
    """逐周 α 重算：联赛作用域 walk，走 fusion.py 既有 FusionState 路径。

    与引擎 `_walk_competition` 同构：周序=ISO 周键升序；每周先
    fit_for_week（暖机=历史 ≥200 行；era 模式窗 1000、时代样本 ≥30 否则
    回落全局），α 非 None 才入账；随后本周行入史。模型侧=保存行 had_probs
    （保存面可得的最佳近似——引擎真模型侧 prefused 未持久化，见模块注）。
    已知二阶近似：周 era 取自预测行（引擎取自周内全部 in_window 场，含
    后被跳过场次——两种取法在时代边界的混杂周可能分叉，golden 门兜底）。
    """

    alpha_log: list[dict[str, object]] = []
    for competition, comp_rows in sorted(_group_by_competition(rows).items()):
        state = FusionState(
            mode=FUSION_MODE, window=FUSION_WINDOW, min_samples=FUSION_MIN_SAMPLES
        )
        for week_rows in (week for _, week in group_rows_by_week(comp_rows)):
            eras = {row.era for row in week_rows}
            week_era = next(iter(eras)) if len(eras) == 1 else "mixed"
            alpha = state.fit_for_week(week_era)
            if alpha is not None:
                alpha_log.append(
                    {
                        "competition": competition,
                        "week": match_week_key(week_rows[0].match_date),
                        "era": week_era,
                        "alpha": alpha,
                    }
                )
            for row in week_rows:
                state.record(row.had, row.fair, row.ftr, row.era)
    return alpha_log


def golden_gate(alpha_log: list[dict[str, object]], golden: str) -> tuple[bool, str]:
    """复现门：全周面重算存活率（alpha_survival 4dp）与冻结金值逐位同。"""

    stats = alpha_survival(alpha_log)
    rate = float(stats.get("survival_rate", 0.0))
    formatted = f"{rate:.4f}"
    ok = formatted == golden and abs(rate - float(golden)) <= GOLDEN_TOL
    return ok, (
        f"n_weeks={stats.get('n_weeks', 0)} survival={formatted} (golden={golden}, "
        f"tol={GOLDEN_TOL:g})"
    )


def engine_summary(conn: sqlite3.Connection, run_id: int) -> dict[str, object]:
    """run summary 的 fusion_alpha 块（核账诊断对照，只读）。"""

    (summary,) = conn.execute(
        "SELECT summary FROM backtest_runs WHERE id = ?", (run_id,)
    ).fetchone()
    block = json.loads(summary).get("fusion_alpha", {})
    return block if isinstance(block, dict) else {}


def forensic_reconciliation(
    rows: list[PredRow], summary: dict[str, object]
) -> str:
    """门失败时的核账诊断：保存面与引擎 α 面的差距逐项对账。

    依据：暖机周（历史 ≥200 行）保存行 had≡fair ⇔ 引擎周 α=0（had 为融合后
    三向）；冷启动周 α 未施加，保存行=校准后模型侧（≠fair）。零预测行的暖机
    周引擎记 α 但面上不可见。
    """

    by_competition = _group_by_competition(rows)
    history_counts: dict[str, int] = {comp: 0 for comp in by_competition}
    warm_diff = warm_same = cold_diff = cold_same = 0
    for competition in sorted(by_competition):
        for _, week_rows in group_rows_by_week(by_competition[competition]):
            warm = history_counts[competition] >= FUSION_MIN_SAMPLES
            differs = any(_had_differs_fair(row) for row in week_rows)
            if warm and differs:
                warm_diff += 1
            elif warm:
                warm_same += 1
            elif differs:
                cold_diff += 1
            else:
                cold_same += 1
            history_counts[competition] += len(week_rows)
    n_weeks = int(summary.get("n_weeks", 0))
    zeros = int(summary.get("alpha_histogram", {}).get("0.0", 0))
    surv = n_weeks - zeros
    return (
        f"  保存面：暖机行周 {warm_diff + warm_same}（可检 α>0 {warm_diff} / had≡fair "
        f"{warm_same}）+ 冷启动行周 {cold_diff + cold_same}（had≠fair {cold_diff}）；"
        f"引擎面：n_weeks={n_weeks} 存活 {surv} / α=0 {zeros} →"
        f" 零行不可见暖机周 {n_weeks - (warm_diff + warm_same)}"
        f"（其中存活 {surv - warm_diff} / α=0 {zeros - warm_same}）"
    )


def _had_differs_fair(row: PredRow) -> bool:
    """保存行融合后三向与 fair 三向是否可区分（α=0 检测的存储面代理）。"""

    return any(abs(row.had[s] - row.fair[s]) > 1e-9 for s in ("h", "d", "a"))


def common_face(
    log_dc: list[dict[str, object]], log_gbm: list[dict[str, object]]
) -> dict[tuple[str, str], tuple[float, float]]:
    """两臂共同（联赛, 周）交集面：{(comp, week): (α_dc, α_gbm)}；空交集 fail-loud。"""

    face_dc = {
        (str(e["competition"]), str(e["week"])): float(e["alpha"]) for e in log_dc
    }
    face_gbm = {
        (str(e["competition"]), str(e["week"])): float(e["alpha"]) for e in log_gbm
    }
    common = {k: (face_dc[k], face_gbm[k]) for k in face_dc.keys() & face_gbm.keys()}
    if not common:
        raise ValueError("两臂共同周交集面为空（fail-loud）")
    return common


def window_membership(days: set[str], week_key: str) -> str:
    """周的窗口归属：周内最早比赛日 ≥2019-03-01 ⇒ modern。

    恰界落现代窗（比赛日=2019-03-01 计入 modern）；跨界周（周内含边界前
    比赛日）按最早比赛日归老窗。零行周（引擎记 α、两臂均无预测行——
    weekly_log 面合法成员，如全周场次被跳过的国际比赛周）无面内比赛日，
    回退 ISO 周一作该周最早可能比赛日（确定性、臂对称）。
    """

    if days:
        earliest = min(date.fromisoformat(d) for d in days)
    else:
        year, week = week_key.split("-W")
        earliest = date.fromisocalendar(int(year), int(week), 1)
    return "modern" if earliest >= MODERN_START else "old"


def face_days(rows: list[PredRow]) -> dict[tuple[str, str], set[str]]:
    """（联赛, 周）→ 该周两臂并集比赛日（窗口归属用，臂对称）。"""

    days: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        comp, week = _week_id(row).split("|")
        days.setdefault((comp, week), set()).add(row.match_date)
    return days


def survival_rate(alphas: list[float]) -> float:
    """α 存活率（α≥0.05=G3 判据，fusion.py ALPHA_STEP 同门）。"""

    if not alphas:
        raise ValueError("存活率分母为空（fail-loud）")
    return sum(1 for a in alphas if a >= ALPHA_STEP) / len(alphas)


def permutation_p_value(deltas: np.ndarray) -> float:
    """周级成对符号翻转置换：p=P(Δ_perm≥Δ_obs)（种子 20261114，10,000 次）。

    每周以 0.5 概率交换两臂标签 ⇔ 该周差值变号；确定性（同种子同 p）。
    """

    if deltas.size == 0:
        raise ValueError("置换面为空（fail-loud）")
    rng = np.random.default_rng(PERM_SEED)
    signs = rng.integers(0, 2, size=(PERM_DRAWS, deltas.size), dtype=np.int8) * 2 - 1
    perm_deltas = signs @ deltas / deltas.size
    observed = deltas.mean()
    return float((perm_deltas >= observed).sum() / PERM_DRAWS)


def _fmt_pp(value: float) -> str:
    """百分点格式（报告口径）。"""

    return f"{value * 100:+.2f}pp"


def _fmt_p(p_value: float) -> str:
    """置换 p 的报告表述（表述层统一，correctness 批修 F2）。

    0/10,000 次越线时经验 p 的截断显示「0.0000」有歧义——统一表述为
    p<0.0001 并附 add-one 上界（(0+1)/(10000+1)）。统计量与判据比较
    （p_value ≤ 门）不受表述影响。
    """

    count = int(round(p_value * PERM_DRAWS))
    if count == 0:
        return "p<0.0001（0/10,000，add-one ≤1/10001）"
    return f"p={p_value:.4f}（{count}/{PERM_DRAWS}）"


def criteria_core(
    log_dc: list[dict[str, object]],
    log_gbm: list[dict[str, object]],
    rows_dc: list[PredRow],
    rows_gbm: list[PredRow],
) -> int:
    """两款主判据+描述性+判决词（冻结口径，v1/v2 共用判据核）。返回退出码。"""

    face = common_face(log_dc, log_gbm)
    days = face_days(rows_dc + rows_gbm)
    weeks = {
        key: {
            "alpha_dc": pair[0],
            "alpha_gbm": pair[1],
            "window": window_membership(days.get(key) or set(), key[1]),
            "league": key[0],
        }
        for key, pair in face.items()
    }
    deltas_all = np.array(
        [
            (1.0 if w["alpha_gbm"] >= ALPHA_STEP else 0.0)
            - (1.0 if w["alpha_dc"] >= ALPHA_STEP else 0.0)
            for w in weeks.values()
        ]
    )
    delta_obs = float(deltas_all.mean())
    modern = [w for w in weeks.values() if w["window"] == "modern"]
    old = [w for w in weeks.values() if w["window"] == "old"]
    surv_modern_dc = survival_rate([w["alpha_dc"] for w in modern])
    surv_modern_gbm = survival_rate([w["alpha_gbm"] for w in modern])
    delta_modern = surv_modern_gbm - surv_modern_dc
    p_value = permutation_p_value(deltas_all)

    zero_row = [key for key in face if not days.get(key)]
    zero_modern = sum(1 for key in zero_row if weeks[key]["window"] == "modern")
    print(
        f"\n[face] 共同周 {len(weeks)}（modern {len(modern)} / old {len(old)}；"
        f"零行周 {len(zero_row)} 其中现代窗 {zero_modern}）"
    )
    print(
        f"[criterion-1] 现代窗（≥{MODERN_START}）：GBM {surv_modern_gbm:.4f} vs "
        f"DC {surv_modern_dc:.4f}，Δ={_fmt_pp(delta_modern)} "
        f"（门 ≥{DELTA_GATE_PP:.1f}pp，恰等取过）⇒ "
        f"{'PASS' if delta_modern * 100 >= DELTA_GATE_PP else 'FAIL'}"
    )
    print(
        f"[criterion-2] 置换（seed={PERM_SEED}, {PERM_DRAWS} 次）：Δ_obs(共同面)="
        f"{_fmt_pp(delta_obs)}，{_fmt_p(p_value)}（门 ≤{P_GATE}）⇒ "
        f"{'PASS' if p_value <= P_GATE else 'FAIL'}"
    )
    both = (delta_modern * 100 >= DELTA_GATE_PP) and (p_value <= P_GATE)
    print(
        f"\n[verdict] {'方向 A：「调参增益为真技能增益候选」' if both else '方向 B：「Δ 为选择噪声/分区伪影」'}"
    )
    _descriptives(weeks, old, delta_obs)
    return 0


def run_analysis(conn: sqlite3.Connection) -> int:
    """v1 主流程（保存面回放）：重算 → golden 门 →（门过才）判据。返回退出码。"""

    rows_by_run = {run: load_predictions(conn, run) for run in (DC_RUN, GBM_RUN)}
    faces = {run: replay_alpha_face(rows) for run, rows in rows_by_run.items()}
    failures: list[str] = []
    for run in (DC_RUN, GBM_RUN):
        ok, report_line = golden_gate(faces[run], GOLDEN_RATES[run])
        print(f"[golden] run={run}: {'PASS' if ok else 'FAIL'} {report_line}")
        if not ok:
            failures.append(f"run={run}: {report_line}")
    if failures:
        print(
            "\n[STOP] golden 复现门未过（prereg 冻结 fail-loud）：立即停止，"
            "不计算判据统计量；核账诊断如下（详见报告 §2）。"
        )
        for run in (DC_RUN, GBM_RUN):
            summary = engine_summary(conn, run)
            print(f"run={run} 核账：")
            print(forensic_reconciliation(rows_by_run[run], summary))
        return 2

    return criteria_core(
        faces[DC_RUN], faces[GBM_RUN], rows_by_run[DC_RUN], rows_by_run[GBM_RUN]
    )


def _descriptives(
    weeks: dict[tuple[str, str], dict[str, object]],
    old: list[dict[str, object]],
    delta_obs: float,
) -> None:
    """描述性（不进门）：league 级同向占比 / 老窗 Δ / 分位与门槛线构成。"""

    leagues = sorted({w["league"] for w in weeks.values()})
    same_direction = 0
    print("[descriptive] league 级 Δ：")
    for league in leagues:
        members = [w for w in weeks.values() if w["league"] == league]
        delta_league = survival_rate([w["alpha_gbm"] for w in members]) - survival_rate(
            [w["alpha_dc"] for w in members]
        )
        same = (delta_league > 0) == (delta_obs > 0) and delta_league != 0
        same_direction += same
        print(
            f"  {league}: n={len(members)} Δ={_fmt_pp(delta_league)}"
            f"{'（同向）' if same else ''}"
        )
    print(
        f"  同向占比 {same_direction}/{len(leagues)} "
        f"= {same_direction / len(leagues):.1%}"
    )
    surv_old_dc = survival_rate([w["alpha_dc"] for w in old])
    surv_old_gbm = survival_rate([w["alpha_gbm"] for w in old])
    print(
        f"[descriptive] 老窗（<{MODERN_START}）n={len(old)}：GBM {surv_old_gbm:.4f} vs "
        f"DC {surv_old_dc:.4f}，Δ={_fmt_pp(surv_old_gbm - surv_old_dc)}"
    )
    for label, key in (("DC", "alpha_dc"), ("GBM", "alpha_gbm")):
        alphas = np.array([float(w[key]) for w in weeks.values()])
        at_line = int((alphas == ALPHA_STEP).sum())
        above = int((alphas > ALPHA_STEP).sum())
        zeros = int((alphas == 0).sum())
        quantiles = np.percentile(alphas, [5, 50, 95])
        print(
            f"[descriptive] {label} 共同面 α：p05/p50/p95="
            f"{quantiles[0]:.2f}/{quantiles[1]:.2f}/{quantiles[2]:.2f}；"
            f"存活构成=恰在 0.05 线 {at_line} 周 / 线上 {above} 周 / 零 {zeros} 周"
        )


def _fetch_prediction_identities(
    conn: sqlite3.Connection, run_id: int
) -> dict[str, tuple[str, str, str]]:
    """预测行身份面：match_key → (model_fingerprint, had_probs, fair_probs)。"""

    return {
        str(key): (str(fp), str(had), str(fair))
        for key, fp, had, fair in conn.execute(
            "SELECT match_key, model_fingerprint, had_probs, fair_probs "
            "FROM backtest_predictions WHERE run_id = ?",
            (run_id,),
        )
    }


def prediction_identity(
    conn_new: sqlite3.Connection,
    run_new: int,
    conn_ref: sqlite3.Connection,
    run_ref: int,
) -> tuple[bool, str]:
    """确定性门第一腿：新/旧 run 预测行逐位一致（键集+指纹+两概率面）。

    修订 1 冻结词：model_fingerprint/had_probs/fair_probs 全同；不一致=
    停止上报，禁止放宽解释（不做「仅共同键一致」类弱化）。
    """

    new = _fetch_prediction_identities(conn_new, run_new)
    ref = _fetch_prediction_identities(conn_ref, run_ref)
    only_new = set(new) - set(ref)
    only_ref = set(ref) - set(new)
    mismatched = sum(1 for k in set(new) & set(ref) if new[k] != ref[k])
    ok = not only_new and not only_ref and mismatched == 0
    return ok, (
        f"new={len(new)} ref={len(ref)} 仅新键 {len(only_new)} 仅旧键 "
        f"{len(only_ref)} 共同键不符 {mismatched}"
    )


def weekly_log_face(conn: sqlite3.Connection, run_id: int) -> list[dict[str, object]]:
    """新 run summary 的逐周 α 轨迹（修订 1 前瞻修载体；缺席 fail-loud）。"""

    (summary,) = conn.execute(
        "SELECT summary FROM backtest_runs WHERE id = ?", (run_id,)
    ).fetchone()
    block = json.loads(summary).get("fusion_alpha", {})
    weekly = block.get("weekly_log") if isinstance(block, dict) else None
    if not isinstance(weekly, list) or not weekly:
        raise ValueError(f"run={run_id} summary 无 fusion_alpha.weekly_log（fail-loud）")
    return weekly


def find_run_by_label(conn: sqlite3.Connection, label: str) -> int:
    """按标签取最新 done run（研究库 run 甄别：僵尸 running 行勿用）。"""

    rows = conn.execute(
        "SELECT id, status FROM backtest_runs WHERE label = ? ORDER BY id", (label,)
    ).fetchall()
    done = [int(run_id) for run_id, status in rows if str(status) == "done"]
    if not done:
        raise ValueError(f"标签 {label!r} 无 done run（fail-loud；僵尸行勿用）")
    return done[-1]


def run_v2_analysis(conn_new: sqlite3.Connection, conn_ref: sqlite3.Connection) -> int:
    """修订 1 主流程：确定性门（golden v2）→（门过才）判据核。返回退出码。"""

    new_runs = {
        DC_RUN: find_run_by_label(conn_new, "ma12-dc-era-control"),
        GBM_RUN: find_run_by_label(conn_new, "ma12-gbm-tuned"),
    }
    failures: list[str] = []
    for arm in (DC_RUN, GBM_RUN):
        ok, detail = prediction_identity(
            conn_new, new_runs[arm], conn_ref, arm
        )
        print(
            f"[identity] arm={'DC' if arm == DC_RUN else 'GBM'} "
            f"new_run={new_runs[arm]} vs ref run={arm}: "
            f"{'PASS' if ok else 'FAIL'} {detail}"
        )
        if not ok:
            failures.append(f"arm={arm}: {detail}")
    faces: dict[int, list[dict[str, object]]] = {}
    rows_by_run: dict[int, list[PredRow]] = {}
    for arm in (DC_RUN, GBM_RUN):
        rows_by_run[arm] = load_predictions(conn_new, new_runs[arm])
        faces[arm] = weekly_log_face(conn_new, new_runs[arm])
        ok, report_line = golden_gate(faces[arm], GOLDEN_RATES[arm])
        print(f"[golden-v2] arm={arm}: {'PASS' if ok else 'FAIL'} {report_line}")
        if not ok:
            failures.append(f"arm={arm}: {report_line}")
    if failures:
        print(
            "\n[STOP] 确定性门（golden v2）未过（prereg 修订 1 fail-loud）："
            "立即停止，不计算判据统计量，保留现场数据上报协调者。"
        )
        return 2
    return criteria_core(
        faces[DC_RUN], faces[GBM_RUN], rows_by_run[DC_RUN], rows_by_run[GBM_RUN]
    )


def main(argv: list[str] | None = None) -> int:
    """CLI 入口（只读 DB；退出码 0=门过出全套读数，2=门败 fail-loud 停止）。

    缺省=v1 保存面回放（历史记录路径）；``--v2 [NEW_DB]``=修订 1 重跑路径
    （新库缺省 data/goalx-research-ma12.db，确定性门后走同款判据核）。
    """

    args = list(sys.argv[1:] if argv is None else argv)
    db_arg = DEFAULT_DB
    new_db_arg = _REPO_ROOT / "data/goalx-research-ma12.db"
    v2 = False
    rest = list(args)
    if rest and rest[0] == "--v2":
        v2 = True
        rest = rest[1:]
        if rest and not rest[0].startswith("--"):
            new_db_arg = Path(rest[0])
            rest = rest[1:]
    if rest and rest[0] == "--db":
        if len(rest) < 2:
            print("[ERROR] --db 需要一个路径参数", file=sys.stderr)
            return 1
        db_arg = Path(rest[1])
    for path in (db_arg, new_db_arg) if v2 else (db_arg,):
        if not path.exists():
            print(f"[ERROR] run 库不存在：{path}", file=sys.stderr)
            return 1
    conn = sqlite3.connect(f"file:{db_arg}?mode=ro", uri=True)
    try:
        if not v2:
            return run_analysis(conn)
        conn_new = sqlite3.connect(f"file:{new_db_arg}?mode=ro", uri=True)
        try:
            return run_v2_analysis(conn_new, conn)
        finally:
            conn_new.close()
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
