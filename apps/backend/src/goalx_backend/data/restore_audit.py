"""
srct-identity-repair 批 4 恢复对账（spec §二 批 4 验收证据件）。

四面对账（恢复 CLI 前后各跑一次，证据件即前后差）：

- **jc_sp 五玩法**：bronze latest 非空玩法面 × silver 物化面逐组差
  （``jc_silver.sp_coverage_report``——审计基线 646/675/675/72,193/72,075）；
- **首发（match_detail）**：bronze latest 双侧恰 11 人场 × silver 同规则
  计数（审计基线 44,023 vs 19,044，差 24,979=24,302 未齐+677 无行）；
- **Elo（elo_self）**：面水位 + universe 缺行窗（审计基线 678 场无 Elo）
  + 双初始 1500 场数（审计异常 204 场）；
- **Understat**：sync 台账逐 run 对账——连续失败（批 4 时点 17 次）逐个
  具名（source_offline 外部缺档），不可重建字段报最后成功日+受影响赛事。

只读复算（SQLite mode=ro / parquet / bronze 流式），不发任何网络请求。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
# （pyarrow 无官方 stub，同 jc_silver/srct_market 先例）

from __future__ import annotations

import json
import sqlite3
from typing import Any

import duckdb
import pyarrow.parquet as pq

from goalx_backend.config import Settings
from goalx_backend.data import silver as silver_mod
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc_silver, srct
from goalx_backend.db import connect, utc_now_iso

#: 审计冻结基线（audit-features §2/§4，2026-11-21 冻结切片）
AUDIT_XI_BRONZE_COMPLETE = 44_023
AUDIT_XI_SILVER_COMPLETE = 19_044
AUDIT_XI_DIFF = 24_979
AUDIT_ELO_MISSING_WINDOW = 678
AUDIT_ELO_BOTH_INITIAL = 204

#: Understat 源站离线活体证据（2026-11-21 批 4 探针；17 连失败根因）
UNDERSTAT_OFFLINE_NOTE = (
    "getLeagueData 全五联赛返回 HTTP 200 首页维护页"
    "（<!DOCTYPE html>，正文 'We will come back soon'，暖会话无 PHPSESSID）"
    "——源站侧停机，非客户端故障；每日定拍自愈重试，恢复即续采"
)

_XI_COMPLETE = 11  # 审计口径：双侧首发恰 11 人（srct_prematch 同数）
_ELO_LAST_SUCCESS_KICKOFF = "2026-09-21"  # 审计：赛前 Elo 最后一场（北京日）
_UNDERSTAT_FIVE_LEAGUES = ("英超", "西甲", "意甲", "德甲", "法甲")


def _lineup_face(store: CorpusStore) -> dict[str, Any]:
    """首发面：bronze latest 双侧恰 11 人 vs silver 同规则（含分组差）。"""
    latest = silver_mod.latest_bronze_rows(
        store,
        srct.SRCT_PROVIDER,
        srct.DETAIL_DATASET,
        srct.BRONZE_VERSIONS[srct.DETAIL_DATASET],
    )
    bronze_complete: set[str] = set()
    for sid, bronze in latest.items():
        payload = bronze.get("payload")
        lineup = payload.get("lineup") if isinstance(payload, dict) else None
        if not isinstance(lineup, dict):
            continue
        if (
            len(lineup.get("home_starters") or []) == _XI_COMPLETE
            and len(lineup.get("away_starters") or []) == _XI_COMPLETE
        ):
            bronze_complete.add(str(sid))
    parquet = (
        store.silver_path(srct.SRCT_PROVIDER, srct.DETAIL_DATASET) / "data.parquet"
    )
    silver_rows: dict[str, tuple[int, int]] = {}
    silver_meta: dict[str, Any] = {}
    if parquet.exists():
        table = pq.read_table(
            parquet, columns=["sid", "home_starters", "away_starters"]
        )
        for sid, hs, as_ in zip(
            table.column("sid").to_pylist(),
            table.column("home_starters").to_pylist(),
            table.column("away_starters").to_pylist(),
            strict=True,
        ):
            silver_rows[str(sid)] = (int(hs), int(as_))
        meta_path = parquet.parent / "_meta.json"
        if meta_path.exists():
            silver_meta = json.loads(meta_path.read_text())
    silver_complete = {
        sid
        for sid, (hs, as_) in silver_rows.items()
        if hs == _XI_COMPLETE and as_ == _XI_COMPLETE
    }
    silver_incomplete = bronze_complete - silver_complete  # 已采未物化（未齐/无行）
    return {
        "bronze_complete_xi": len(bronze_complete),
        "silver_complete_xi": len(silver_complete),
        "silver_rows": len(silver_rows),
        "diff_uncollected": len(silver_incomplete),
        "sample_uncollected": sorted(silver_incomplete)[:5],
        "silver_built_at": str(silver_meta.get("built_at", "")),
        "audit_baseline": {
            "bronze": AUDIT_XI_BRONZE_COMPLETE,
            "silver": AUDIT_XI_SILVER_COMPLETE,
            "diff": AUDIT_XI_DIFF,
        },
    }


def _elo_face(
    store: CorpusStore, duck_con: duckdb.DuckDBPyConnection
) -> dict[str, Any]:
    """Elo 面：水位 + universe 缺行窗 + 双初始 1500 异常计数。"""
    root = store.silver_path("elo", "elo_self")
    meta: dict[str, Any] = {}
    rows = 0
    both_initial = 0
    elo_sids: set[str] = set()
    parquet = root / "all" / "data.parquet"
    if (root / "_meta.json").exists():
        meta = json.loads((root / "_meta.json").read_text())
    if parquet.exists():
        elo_sids = {
            str(r[0])
            for r in duck_con.execute(
                f"SELECT sid FROM read_parquet('{parquet}')"  # noqa: S608  本地 parquet 路径
            ).fetchall()
        }
        rows = len(elo_sids)
        initial_row = duck_con.execute(
            f"""
            SELECT count(*) FROM read_parquet('{parquet}')
            WHERE elo_home_pre = 1500 AND elo_away_pre = 1500
            """  # noqa: S608  本地 parquet 路径
        ).fetchone()
        both_initial = int(initial_row[0]) if initial_row else 0
    universe = duck_con.execute(
        """
        SELECT sid, kickoff, home_goals, away_goals FROM fixture_universe
        """
    ).fetchall()
    missing = [
        (str(r[0]), str(r[1])[:10]) for r in universe if str(r[0]) not in elo_sids
    ]
    return {
        "rows": rows,
        "built_at": str(meta.get("built_at", "")),
        "warmup_rows": meta.get("warmup_rows"),
        "universe_rows": len(universe),
        "universe_missing": len(missing),
        "universe_missing_sample": sorted(missing, key=lambda m: m[1])[:5],
        "both_initial_1500": both_initial,
        "audit_baseline_missing": AUDIT_ELO_MISSING_WINDOW,
        "audit_baseline_both_initial": AUDIT_ELO_BOTH_INITIAL,
    }


def _understat_face(conn: sqlite3.Connection) -> dict[str, Any]:
    """Understat 台账：逐 run 对账（最后成功日/失败具名/受影响赛事）。"""
    from goalx_backend.db import table_exists  # noqa: PLC0415

    if not table_exists(conn, "understat_sync_runs"):
        return {
            "last_success": None,
            "consecutive_failures": 0,
            "failed_runs": [],
            "affected_matches_since_last_success": 0,
        }
    rows = conn.execute(
        """
        SELECT id, observed_at, matches, results, failed, seasons
        FROM understat_sync_runs ORDER BY id
        """
    ).fetchall()
    last_ok = None
    failed_runs: list[dict[str, Any]] = []
    for r in rows:
        statuses: dict[str, int] = {}
        for entry in json.loads(str(r["seasons"]) or "[]"):
            status = str(entry.get("status"))
            statuses[status] = statuses.get(status, 0) + 1
        if int(r["failed"]) == 0 and int(r["matches"]) > 0:
            last_ok = {"id": int(r["id"]), "observed_at": str(r["observed_at"])}
            failed_runs = []  # 只报「最后成功之后」的连续失败
            continue
        if last_ok is not None:
            failed_runs.append(
                {
                    "id": int(r["id"]),
                    "observed_at": str(r["observed_at"]),
                    "failed": int(r["failed"]),
                    "league_statuses": statuses,
                }
            )
    return {
        "runs_total": len(rows),
        "last_success": last_ok,
        "consecutive_failed": len(failed_runs),
        "failed_runs": failed_runs[:20],
        "offline_note": UNDERSTAT_OFFLINE_NOTE,
        "rebuildable": False,
        "recovery": "源站恢复后每日定拍自愈（understat-sync 09:20）",
    }


def build_restore_audit(settings: Settings) -> dict[str, Any]:
    """批 4 恢复对账证据件（只读复算；恢复前后各跑一次即前后差）。"""
    store = CorpusStore(settings.corpus_root)
    conn = connect(settings.db_path, readonly=True)
    try:
        bridge = settings.corpus_root / "duckdb" / "corpus.duckdb"
        duck_con = (
            duckdb.connect(str(bridge), read_only=True) if bridge.exists() else None
        )
        try:
            report: dict[str, Any] = {
                "generated_at": utc_now_iso(),
                "jc_sp": jc_silver.sp_coverage_report(store),
                "lineup": _lineup_face(store),
                "elo": (
                    _elo_face(store, duck_con)
                    if duck_con is not None
                    else {"degraded": "corpus.duckdb absent"}
                ),
                "understat": _understat_face(conn),
            }
            if duck_con is not None:
                last_ok = report["understat"]["last_success"]
                since = (
                    str(last_ok["observed_at"])[:10]
                    if last_ok
                    else _ELO_LAST_SUCCESS_KICKOFF
                )
                five = "', '".join(_UNDERSTAT_FIVE_LEAGUES)
                # 联赛名/日期=模块常量与台账读数（非用户输入）
                affected_row = duck_con.execute(
                    f"""
                    SELECT count(*) FROM fixture_universe
                    WHERE league IN ('{five}')
                      AND kickoff >= CAST('{since}' AS TIMESTAMP)
                    """  # noqa: S608  常量与台账读数
                ).fetchone()
                report["understat"]["affected_matches_since_last_success"] = (
                    int(affected_row[0]) if affected_row else 0
                )
        finally:
            if duck_con is not None:
                duck_con.close()
    finally:
        conn.close()
        store.close()
    return report
