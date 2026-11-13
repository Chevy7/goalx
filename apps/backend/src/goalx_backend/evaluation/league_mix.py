"""
U11 信号③ 自动腿：JC 联赛构成漂移周读（edge-deep 票 13，E-49）。

E-36 重扫唤醒信号③「联赛分布变化」的读数仪（census §d 缺口 D）——
CorpusScope 固定 15 赛事假设的 rolling 校验面：JC 宇宙
（``match_codes(kind='jingcai')`` ∩ CorpusScope 15 联赛，经
``data.fixtures.jc_fixtures_by_competition_window`` 属主查询——ADR-0008）
按 ISO 周桶产构成分布读数。

读数（周拍，window_key=ISO 周键）：读数周往回 13 个 ISO 周（一季，
平滑赛季间歇）的联赛构成 vs **corpus 基期**（窗前全部已结算史——h8
基线同款「窗前全部史」语义）；统计量=类别 PSI（``contraction.
psi_categorical``，四信号族同仪器），阈 0.25 严格 >（``psi_exceeds``）。
夏窗构成偏移为预期形态（比赛间歇勿虚警——黄态语义走覆盖门）。

红线（spec U11 US22「非 EV 面」）：监测读数不当搜索手段（E-34）、不进
三窗、不产候选——只落 ``edge_observations``（scanner='league-mix'），
永不写 ``edge_findings``。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES
from goalx_backend.evaluation import contraction, edge_scan
from goalx_backend.evaluation.anchor_sentinel import iso_week_of_kickoff

#: 读数面身份（edge_observations 的 scanner 键）
SCANNER = "league-mix"

#: JC 宇宙联赛域（CorpusScope 15——定义落点 data/leagues.py）
SCOPE_LEAGUES: tuple[str, ...] = CORPUS_SCOPE_LEAGUES

# ---- 冻结常量 ----
WINDOW_WEEKS = 13  # 构成窗=读数周往回 13 个 ISO 周（一季）
MIN_N = 100  # 窗/基期覆盖地板（两侧各判）
PSI_THRESHOLD = contraction.PSI_THRESHOLD  # 0.25 严格 >（四信号族同阈）

#: 读数三态（黄=覆盖不足不判门；红=构成漂移=信号③唤醒读数）
STATUS_OK = "ok"
STATUS_INSUFFICIENT = "insufficient"
STATUS_DRIFT = "drift"

#: 覆盖不足注记（比赛周供给间歇预期形态——勿虚警）
SUPPLY_NOTE = "供给不足-黄（比赛周/夏窗供给间歇预期形态；勿虚警）宁缺毋假。"


def mix_window(iso_year: int, iso_week: int) -> dict[str, Any]:
    """
    构成窗（纯）：读数周往回 ``WINDOW_WEEKS`` 个 ISO 周（北京墙钟半开）。

    from=（读数周−12）周周一 00:00，to=读数周次周一 00:00（半开）；
    ``to`` 锚 fromisocalendar（跨年周钉死）。界串=UTC（kickoff_utc 恒带
    +00:00 偏移字典序可比——corr-F1；anchor_sentinel.week_fixtures 同式）。
    改名自 ``week_window``：与 h8_drift.week_window 同名异构（本处 dict
    界 vs 彼处 tuple 日期），同名易误用（轴1-P2）。
    """
    monday = date.fromisocalendar(iso_year, iso_week, 1)
    start_monday = monday - timedelta(weeks=WINDOW_WEEKS - 1)
    next_monday = monday + timedelta(weeks=1)
    # 北京周一 00:00 两端 → UTC 界串（CST 固定偏移无 DST；锚窗比较的是恒
    # +00:00 的 kickoff_utc——产 +08:00 串会把两端各系统性后移 8 小时）
    start_utc = datetime(
        start_monday.year, start_monday.month, start_monday.day, tzinfo=fx_store.CST
    ).astimezone(UTC)
    end_utc = datetime(
        next_monday.year, next_monday.month, next_monday.day, tzinfo=fx_store.CST
    ).astimezone(UTC)
    return {
        "from": start_utc.isoformat(),
        "to": end_utc.isoformat(),
        "weeks": WINDOW_WEEKS,
    }


def _count_by_competition(rows: list[sqlite3.Row]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        name = str(row["competition_name"])
        counts[name] = counts.get(name, 0) + 1
    return counts


def compute_league_mix_week(
    conn: sqlite3.Connection, iso_year: int, iso_week: int
) -> dict[str, Any]:
    """
    周读：13 ISO 周窗构成 vs corpus 基期（窗前全部史）类别 PSI。

    周桶=北京墙钟日历周（``anchor_sentinel.iso_week_of_kickoff`` 同口径）；
    分母=JC ∩ CorpusScope 15（非竞彩场/scope 外联赛不入面）。覆盖不足
    （窗或基期 n<地板）=黄不判门。
    """
    window_key = f"{iso_year}-W{iso_week:02d}"
    window = mix_window(iso_year, iso_week)
    window_rows = fx_store.jc_fixtures_by_competition_window(
        conn,
        competitions=SCOPE_LEAGUES,
        kickoff_from_iso=window["from"],
        kickoff_to_iso=window["to"],
    )
    baseline_rows = fx_store.jc_fixtures_by_competition_window(
        conn,
        competitions=SCOPE_LEAGUES,
        kickoff_from_iso="2000-01-01T00:00:00+00:00",
        kickoff_to_iso=window["from"],
    )
    window_counts = _count_by_competition(window_rows)
    baseline_counts = _count_by_competition(baseline_rows)
    n_window = sum(window_counts.values())
    n_baseline = sum(baseline_counts.values())
    # ISO 周桶（读数的逐周构成面；周键→联赛计数）
    weekly_buckets: dict[str, dict[str, int]] = {}
    for row in window_rows:
        year, week = iso_week_of_kickoff(str(row["kickoff_utc"]))
        key = f"{year}-W{week:02d}"
        name = str(row["competition_name"])
        weekly_buckets.setdefault(key, {})
        weekly_buckets[key][name] = weekly_buckets[key].get(name, 0) + 1
    report: dict[str, Any] = {
        "face": "league-mix-weekly",
        "iso_year": iso_year,
        "iso_week": iso_week,
        "window_key": window_key,
        "window": {"from": window["from"], "to": window["to"], "weeks": WINDOW_WEEKS},
        "baseline": {
            "to": window["from"],
            "note": "corpus 基期=窗前全部已结算史（h8 基线同款语义）",
        },
        "coverage": {"n_window": n_window, "n_baseline": n_baseline, "floor": MIN_N},
        "window_counts": dict(sorted(window_counts.items())),
        "baseline_counts": dict(sorted(baseline_counts.items())),
        "weekly_buckets": {
            key: dict(sorted(week.items()))
            for key, week in sorted(weekly_buckets.items())
        },
        "gate": {"psi_threshold": PSI_THRESHOLD, "window_weeks": WINDOW_WEEKS},
    }
    if n_window < MIN_N:
        report["status"] = STATUS_INSUFFICIENT
        report["note"] = f"窗内 JC∩Scope 场次不足（{n_window}<{MIN_N}）。{SUPPLY_NOTE}"
        return report
    if n_baseline < MIN_N:
        report["status"] = STATUS_INSUFFICIENT
        report["note"] = (
            f"基期覆盖不足（{n_baseline}<{MIN_N}，位移无锚可依）。宁缺毋假。"
        )
        return report
    psi = contraction.psi_categorical(baseline_counts, window_counts)
    crossed = contraction.psi_exceeds(psi)
    movers = sorted(
        (
            {
                "competition": name,
                "share_win": round(window_counts.get(name, 0) / n_window, 4),
                "share_base": round(baseline_counts.get(name, 0) / n_baseline, 4),
                "delta_win_minus_base": round(
                    window_counts.get(name, 0) / n_window
                    - baseline_counts.get(name, 0) / n_baseline,
                    4,
                ),
            }
            for name in sorted(set(window_counts) | set(baseline_counts))
        ),
        key=lambda mover: -abs(float(mover["delta_win_minus_base"])),
    )
    report.update(
        {
            "psi": round(psi, 6),
            "crossed": crossed,
            "status": STATUS_DRIFT if crossed else STATUS_OK,
            "top_movers": movers[:5],
        }
    )
    return report


def land_week(conn: sqlite3.Connection, report: dict[str, Any]) -> None:
    """
    留痕：``edge_observations``（scanner='league-mix'，同周键 REPLACE）。

    红线接线：本读数面**无 findings 落账路径**（越门=信号③唤醒读数，
    人裁消费——rescan_signals/晨检只读，不产候选）。
    """
    edge_scan.record_observation(conn, SCANNER, str(report["window_key"]), report)
    conn.commit()


def latest_league_mix_face(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """读面：最新周读观测行（晨检/四信号面消费；无行=None——未首跑不绿冒充）。"""
    row = conn.execute(
        """
        SELECT window_key, payload, created_at FROM edge_observations
        WHERE scanner = ?
        ORDER BY window_key DESC LIMIT 1
        """,
        (SCANNER,),
    ).fetchone()
    if row is None:
        return None
    return {
        "window_key": str(row[0]),
        "created_at": str(row[2]),
        "payload": json.loads(str(row[1])),
    }


def latest_window_keys(conn: sqlite3.Connection, *, limit: int = 2) -> list[str]:
    """读面：最新 k 个周读 window_key（字典序=年-周单调；晨检缺周探测用）。"""
    rows = conn.execute(
        """
        SELECT window_key FROM edge_observations
        WHERE scanner = ? ORDER BY window_key DESC LIMIT ?
        """,
        (SCANNER, limit),
    ).fetchall()
    return [str(row[0]) for row in rows]


__all__ = [
    "MIN_N",
    "PSI_THRESHOLD",
    "SCANNER",
    "SCOPE_LEAGUES",
    "STATUS_DRIFT",
    "STATUS_INSUFFICIENT",
    "STATUS_OK",
    "SUPPLY_NOTE",
    "WINDOW_WEEKS",
    "compute_league_mix_week",
    "land_week",
    "latest_league_mix_face",
    "latest_window_keys",
    "mix_window",
]
