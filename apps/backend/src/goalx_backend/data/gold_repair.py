"""
srct-identity-repair 批 3 Gold 重接前后差分（spec §二 批 3 完成证据）。

- **before**：现行 gold parquet（重建前原样快照入内存；digest 与审计冻结
  并排留档——输入未动则字节一致，动了如实报差异）。
- **after**：新配对面（understat 名字身份轮 + fdhist 兜底拒配闸）全量
  重建（复用生产 ``gold.build_match_features``，幂等确定性）。
- **差分三面**：逐 sid 特征列（全列对比，不只 xg——证明只有配对面动了）、
  滚动特征（``build_lag_features`` 前后各跑一遍逐 sid 比）、依赖回测
  输入（decade 面行集口径差 + 研究库既有 run 清单：历史回测版本保留
  不重算，差分即它们当日重跑会看到的输入变化）。
- **配对溯源账**：understat 逐行 match_id/源主客 team_id/路径/弃配原因
  （spec 批 3 验收「保留匹配路径与弃配原因」的落点；同输入同策略
  确定性重放，与构建面零漂移）。

审计钉死复核位（``AUDIT_REVIEW_SIDS``）：427 修正中的代表例、2 待裁、
4 fdhist 错场、3 行政误排/漏排——差分报告逐 sid 列 before/after 处置。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from goalx_backend.data import gold
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.leagues import FD_TO_LEAGUE
from goalx_backend.data.silver import dataset_digest
from goalx_backend.db import utc_now_iso
from goalx_backend.modelling.lag_features import LagRow, build_lag_features

DuckCon = duckdb.DuckDBPyConnection

#: 审计（strategy-data-atlas audit-features）冻结的 gold 面摘要——before
#: 面并排核对：输入未动则一致；gold 日频重建不改变数据字节（确定性）
AUDIT_GOLD_SHA256 = "1df6d40bce670589cdf825fa2803fd4a9b00b6580994088f7c34e1711faf768d"

#: 审计钉死的复核 sid → 处置说明（差分报告逐 sid 出 before/after）
AUDIT_REVIEW_SIDS: dict[str, str] = {
    "1149437": "审计 xG 错场例：赫塔菲–塞尔塔曾配 Deportivo–Granada",
    "1585287": "审计 xG 错场例：国米–桑普曾配 Roma–Bologna",
    "2596616": "审计 xG 错场例：奥萨苏纳–莱加内斯曾配 Mallorca–Real Madrid",
    "1915276": "2 待裁之一：维罗纳–罗马（行政比分 vs 赛场结算比分）",
    "2995512": "2 待裁之二：雷恩–巴黎（主客顺序需核）",
    "1557954": "fdhist 错场：QPR–森林曾配 Bolton–Brentford",
    "2233020": "fdhist 错场：锡瓦斯曾配 Gaziantep–Umraniyespor",
    "2233015": "fdhist 错场：加斯安泰普曾配 Sivasspor–Istanbulspor（与上行成对互换）",
    "2800322": "fdhist 错场：尼斯–梅斯曾配 Nantes–Toulouse（射门 2-2 应 22-16）",
    "2233293": "行政误排：加拉塔萨雷–费内巴切曾取 Antalyaspor–Hatayspor 判定",
    "2233206": "行政误排复核：哈塔斯堡–锡瓦斯曾取 Gaziantep–Kasimpasa 判定",
    "2233252": "行政漏排复核：开塞利–加斯安泰普在退赛区间而未标记",
}

#: 差分忽略列（版本戳随面版本推进，非数据变化）
_IGNORE_COLUMNS = frozenset({"version"})


def _read_gold_rows(
    duck: duckdb.DuckDBPyConnection, path: Path
) -> list[dict[str, Any]]:
    """Gold parquet 全列读回（dict 行；sid 唯一——单分区布局既有保证）。"""
    result = duck.execute("SELECT * FROM read_parquet(?)", [str(path)])
    names = [str(d[0]) for d in result.description]
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def _gold_parquet_path(store: CorpusStore) -> Path:
    root = store.gold_path(gold.GOLD_PROVIDER, gold.GOLD_DATASET)
    return root / "all" / "data.parquet"


def _row_diff(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """两行全列对比 → {列: {before, after}}（忽略列除外）。"""
    changes: dict[str, dict[str, Any]] = {}
    for col, new in after.items():
        if col in _IGNORE_COLUMNS:
            continue
        old = before.get(col)
        if old != new:
            changes[col] = {"before": old, "after": new}
    return changes


def _classify(changes: dict[str, dict[str, Any]]) -> str:
    """行级变化归类（报告聚合桶；一行可属多桶，主桶取首个命中）。"""
    cols = set(changes)
    if cols & {"xg_home", "xg_away", "xg_source"}:
        src = changes.get("xg_source")
        if src is not None and src["after"] is None:
            return "xg_dropped"
        return "xg_changed"
    if "admin_excluded" in cols:
        return "admin_flag_flip"
    if cols & {"psc_home", "avgc_home"} or any(c.startswith("fd_") for c in cols):
        return "fd_stats_changed"
    return "other_changed"


def _lag_rows(rows: list[dict[str, Any]]) -> list[LagRow]:
    """Gold 行 → 滚动器输入（kickoff 升序——build_lag_features 前置）。"""
    out = [
        LagRow(
            sid=str(r["sid"]),
            league=str(r["league"]),
            kickoff=str(r["kickoff"]),
            home=str(r["home"]),
            away=str(r["away"]),
            home_goals=int(r["home_goals"]),
            away_goals=int(r["away_goals"]),
            xg_home=r["xg_home"],
            xg_away=r["xg_away"],
            shots_home=r["fd_shots_home"],
            shots_away=r["fd_shots_away"],
            sot_home=r["fd_sot_home"],
            sot_away=r["fd_sot_away"],
            elo_home_pre=r["elo_home_pre"],
            elo_away_pre=r["elo_away_pre"],
        )
        for r in rows
        if r["home_goals"] is not None and r["away_goals"] is not None
    ]
    out.sort(key=lambda r: (r.kickoff, r.sid))
    return out


def _rolling_diff(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> dict[str, Any]:
    """滚动特征前后差分（decade 卫生口径=已赛且非行政判赛）。"""
    # build_lag_features 断言 kickoff 升序——按 (kickoff, sid) 定序后重切
    feats_before = build_lag_features(_lag_rows(before))
    feats_after = build_lag_features(_lag_rows(after))
    changed: dict[str, dict[str, Any]] = {}
    appeared = gone = 0
    for sid in sorted(set(feats_before) | set(feats_after)):
        old, new = feats_before.get(sid), feats_after.get(sid)
        if old is None:
            appeared += 1
            continue
        if new is None:
            gone += 1
            continue
        delta = {
            k: {"before": old[k], "after": new[k]} for k in new if old.get(k) != new[k]
        }
        if delta:
            changed[sid] = delta
    return {
        "features_compared": len(feats_before),
        "sids_changed": len(changed),
        "sids_appeared": appeared,
        "sids_gone": gone,
        "changed_by_sid": changed,
    }


def _decade_face_diff(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> dict[str, int]:
    """十年面口径差分（gold_reader.fetch_decade_rows 同谓词的行集账）。"""
    leagues = set(FD_TO_LEAGUE.values())

    def _face(rows: list[dict[str, Any]]) -> set[str]:
        return {
            str(r["sid"])
            for r in rows
            if r["home_goals"] is not None
            and r["away_goals"] is not None
            and not r["admin_excluded"]
            and str(r["league"]) in leagues
        }

    face_before = _face(before)
    face_after = _face(after)
    return {
        "rows_before": len(face_before),
        "rows_after": len(face_after),
        "entered": len(face_after - face_before),
        "left": len(face_before - face_after),
    }


def _file_sha256(path: Path) -> str:
    """整件 sha256（审计冻结口径同形——与 AUDIT_GOLD_SHA256 直接可比）。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def gold_repair_diff(  # noqa: PLR0913 三面差分装配+恢复通道注入口，参数即证据面
    store: CorpusStore,
    face: sqlite3.Connection,
    duck_con: DuckCon,
    *,
    today: date | None = None,
    backtest_runs: list[dict[str, Any]] | None = None,
    ledger: bool = True,
    before_rows: list[dict[str, Any]] | None = None,
    before_digest: str | None = None,
) -> dict[str, Any]:
    """
    批 3 差分主装配：快照 before → 重建 → 快照 after → 三面差分。

    副作用=gold parquet 被新面覆盖（生产重接动作本身）；调用方负责桥
    刷新（corpus_duckdb.build_corpus_duckdb）使消费面看到新数据。
    ``before_rows`` 注入=恢复通道（before parquet 已被覆盖后，从同输入按
    旧策略确定性重导的行集）——重建照常执行（幂等确定性，重跑=同面）。
    """
    parquet = _gold_parquet_path(store)
    if not parquet.exists():
        raise FileNotFoundError(f"gold parquet 缺席（先跑 gold-build）: {parquet}")
    provided_before = before_rows is not None
    before_file_sha = ""
    if not provided_before:
        probe = duckdb.connect()
        try:
            before_rows = _read_gold_rows(probe, parquet)
        finally:
            probe.close()
        before_file_sha = _file_sha256(parquet)
        before_digest = dataset_digest(parquet.parent.parent)

    report = gold.build_match_features(store, face, duck_con, today=today)

    after_rows = _read_gold_rows(duck_con, parquet)
    after_digest = dataset_digest(parquet.parent.parent)
    if provided_before and before_digest is None:
        before_digest = "(reconstructed)"
    by_sid_before = {str(r["sid"]): r for r in before_rows}
    by_sid_after = {str(r["sid"]): r for r in after_rows}

    changed: dict[str, dict[str, Any]] = {}
    buckets: dict[str, int] = {}
    for sid in sorted(set(by_sid_before) | set(by_sid_after)):
        old, new = by_sid_before.get(sid), by_sid_after.get(sid)
        if old is None or new is None:
            changed[sid] = {
                "bucket": "row_appeared" if new else "row_gone",
                "columns": {},
            }
            buckets[changed[sid]["bucket"]] = buckets.get(changed[sid]["bucket"], 0) + 1
            continue
        diffs = _row_diff(old, new)
        if not diffs:
            continue
        bucket = _classify(diffs)
        buckets[bucket] = buckets.get(bucket, 0) + 1
        changed[sid] = {"bucket": bucket, "columns": diffs}

    review: dict[str, Any] = {}
    for sid, note in AUDIT_REVIEW_SIDS.items():
        review[sid] = {
            "note": note,
            "before": _review_cols(by_sid_before.get(sid)),
            "after": _review_cols(by_sid_after.get(sid)),
            "diff": changed.get(sid),
        }

    rolling = _rolling_diff(before_rows, after_rows)
    decade_face = _decade_face_diff(before_rows, after_rows)
    out: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "gold_version": gold.GOLD_VERSION,
        "before": {
            "rows": len(before_rows),
            "digest": before_digest,
            "file_sha256": before_file_sha,
            "file_sha256_matches_audit_freeze": before_file_sha == AUDIT_GOLD_SHA256,
            "reconstructed": provided_before,
        },
        "after": {
            "rows": len(after_rows),
            "digest": after_digest,
            "build": {
                "fd_paired": report.fd_paired,
                "fd_fallback_refused": report.fd_fallback_refused,
                "admin_flagged": report.admin_flagged,
                "xg_understat": report.xg_understat,
                "xg_srct": report.xg_srct,
                "understat_paired": report.understat_paired,
                "understat_no_mapping": report.understat_no_mapping,
                "understat_no_candidate": report.understat_no_candidate,
                "understat_ambiguous": report.understat_ambiguous,
            },
        },
        "changed_rows": len(changed),
        "changed_buckets": buckets,
        "changed_by_sid": changed,
        "audit_review_sids": review,
        "rolling": rolling,
        # 依赖回测输入面（gold_reader 十年口径：已赛 + admin_excluded=false
        # + 11 重叠联赛）——行政翻正跨面移动行时此处显形；特征级差分见上
        "decade_face": decade_face,
        "backtest_runs": backtest_runs or [],
    }
    if ledger:
        fixtures = gold.fetch_fixtures(duck_con)
        out["understat_ledger"] = gold.understat_pairing_ledger(
            duck_con, gold.pairing_fixture_rows(fixtures)
        )
    return out


def _review_cols(row: dict[str, Any] | None) -> dict[str, Any]:
    """复核位的 before/after 投影（身份 + 变化敏感列）。"""
    if row is None:
        return {"present": False}
    keys = (
        "sid",
        "league",
        "kickoff",
        "home",
        "away",
        "xg_home",
        "xg_away",
        "xg_source",
        "admin_excluded",
        "fd_shots_home",
        "fd_shots_away",
        "fd_sot_home",
        "fd_sot_away",
        "psc_home",
        "fd_hthg",
    )
    return {"present": True, **{k: row.get(k) for k in keys}}


def write_diff_evidence(report: dict[str, Any], out_path: Path) -> None:
    """差分报告落盘（evidence 目录；JSON 确定性序列化）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # default=str：行值含 duckdb datetime（kickoff 列）——非 JSON 原生类型
    # 如实串化（生产首跑实录：缺省序列化在重建后崩，见批 3 报告事故注记）
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=1, default=str)
        + "\n",
        encoding="utf-8",
    )


#: 逐 sid 全量账的仓内证据裁剪上限（1MB pre-commit 大文件门内的安全界）
_TRIM_SAMPLE_ROWS = 100


def trim_for_repo(report: dict[str, Any]) -> dict[str, Any]:
    """
    仓内证据裁剪视图（pre-commit 1MB 大文件门）。

    逐 sid 全量账（changed_by_sid / rolling.changed_by_sid / 配对溯源
    paired / dropped）只留定序样本 + 审计钉死复核位；全量 JSON 由调用方
    另落数据侧（corpus reports/，不受仓内门约束）。
    """
    trimmed = dict(report)
    changed = report.get("changed_by_sid", {})
    if len(changed) > _TRIM_SAMPLE_ROWS:
        keep = sorted(changed)[:_TRIM_SAMPLE_ROWS]
        trimmed["changed_by_sid"] = {sid: changed[sid] for sid in keep}
        trimmed["changed_by_sid_trimmed"] = {"total": len(changed), "kept": len(keep)}
    rolling = report.get("rolling", {})
    rc = rolling.get("changed_by_sid", {})
    if len(rc) > _TRIM_SAMPLE_ROWS:
        keep = sorted(rc)[:_TRIM_SAMPLE_ROWS]
        trimmed["rolling"] = {
            **rolling,
            "changed_by_sid": {sid: rc[sid] for sid in keep},
        }
        trimmed["rolling"]["changed_by_sid_trimmed"] = {
            "total": len(rc),
            "kept": len(keep),
        }
    ledger = report.get("understat_ledger", {})
    paired = ledger.get("paired", {})
    # 浅拷贝账体再改（correctness F3：直接写共享嵌套 dict 会改穿调用方
    # report——先写全量后裁剪的现行调用序下也要守住视图契约）
    trimmed_ledger = dict(ledger)
    if paired:
        # 仓内只留审计钉死复核位的配对溯源（变化行全量在数据侧 full 件）
        trimmed_ledger["paired"] = {
            sid: meta for sid, meta in paired.items() if sid in AUDIT_REVIEW_SIDS
        }
        trimmed_ledger["paired_total"] = len(paired)
    dropped = ledger.get("dropped", [])
    if len(dropped) > _TRIM_SAMPLE_ROWS:
        trimmed_ledger["dropped"] = dropped[:_TRIM_SAMPLE_ROWS]
        trimmed_ledger["dropped_total"] = len(dropped)
    if trimmed_ledger is not ledger:
        trimmed["understat_ledger"] = trimmed_ledger
    return trimmed


def default_evidence_path() -> Path:
    """
    批 3 证据缺省落点（板 evidence 目录，与前批同布局）。

    注意：parents[5]=仓根的深度跳 + 板目录名硬编码——本模块挪位即失效
    （单批工具的可接受脆弱性，挪位时同步修）。
    """
    return (
        Path(__file__).resolve().parents[5]
        / "docs"
        / "plans"
        / "srct-identity-repair-20261121"
        / "evidence"
        / "gold-repair-batch3.json"
    )
