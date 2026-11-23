"""
JC 终态与官方结算对账（srct-identity-repair 批 2）。

区分赛中截面、终场与官方结算（spec §二 批 2）：审计坐实的三族污染——
①170 例早收口冲突（收口拍把开球后 ≤120 分钟的响应当终态，全缺开奖
组合）；②88 例桥比分冲突（86 例即①的中途截面 + 2 例意甲行政判罚——
竞彩结算与体育判罚各自为真）；③GOALS4 错键/HTFT6 日精度（归
``ingest/zucai_official.py`` 治愈通道，非本模块）。本模块产四节证据
（纯读，写 JSON 归档由 CLI 负责）：

- ``finalize_conflicts``：运行库 DrawResult × JC 末版 Bronze 逐场对账
  （170 复现口径）+ 逐场去向；
- ``bridge_conflicts``：冻结基线 88 例 × 新面（终态闸后）另表核对
  （86 unsettled / 2 行政判罚）；
- ``settled_mismatches``：终态闸后仍 mismatch 的真冲突逐例（行政判罚
  钉 2 例，余为 90 分钟/加时口径差与错对阵首售——进复核）；
- ``dual_claims``：双挂 23 sid 逐对重售凭证（无效重售/同分重售/结算
  分歧复核/错对阵复核四族）。

表 SQL 归属：运行库 draw_results/match_codes/fixtures 与研究库
jc_srct_catalog 均为 data 域（ADR-0008 同域直查；面读口走
``jc_srct_identity.catalog_detail_rows``）。
"""

from __future__ import annotations

import gzip
import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Any, cast

import duckdb

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.jc_srct_identity import (
    JC_PROVIDER,
    JC_SP_DATASET,
    jc_result_published,
)

#: 审计钉的两例意甲行政判罚（spec 反例回归族；判决可溯源 CONI/FIGC，
#: 见 strategy-data-atlas audit-corpus）。id → 判罚事实注记。
ADMIN_JUDGMENT_NOTES = {
    "1000832": "维罗纳–罗马 2020-09-20：竞彩结算 0:0，意足协判罗马 0:3 负",
    "83809": "萨索洛–佩斯卡拉 2016-08-29：竞彩结算 2:1，意奥委会判 0:3",
}

#: spec 回归钉：sid 1130588 双挂（80817 无效场次 / 80932 3–1 两笔销售分别留存）
DUAL_CLAIM_PIN_SID = "1130588"

#: 收口拍赛中截面的抓取窗上限（分钟）——audit-controls 实测 170/170 落在
#: 开球后 120 分钟内，窗内且无开奖组合 = 早收口途中截面
IN_PLAY_CAPTURE_WINDOW_MIN = 120

#: 冻结基线 linked×mismatch 例数（spec/audit 钉值；另表核对段的分母）
BASELINE_CONFLICT_COUNT = 88

#: finalize 段合法去向族白名单（CLI 验收闸消费——未知族=判读失守）
KNOWN_DISPOSITIONS = frozenset(
    {"in_play_snapshot", "unsettled_snapshot_late_capture", "settled_conflict_review"}
)

#: audit-controls 冻结晨读的早收口冲突数（2026-11-21 北京上午切片）。
#: 结算补拍上线后现读数只会更小（终态版落地即消解冲突）——两数并排
#: 留档，防"复现漂移"误读（Spec 轴 S1）。
AUDIT_FROZEN_CONFLICTS = 170

DuckCon = duckdb.DuckDBPyConnection


def _parse_score(score: object) -> tuple[int, int] | None:
    """``'H:A'`` → (H, A)；状态串（无效场次/取消）/空/坏值 None。"""
    if not isinstance(score, str) or ":" not in score:
        return None
    try:
        home, away = (int(part) for part in score.split(":")[:2])
    except ValueError:
        return None
    return home, away


def load_bronze_evidence(
    store: CorpusStore, ids: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """
    指定 JC 比赛ID集的末版 Bronze 证据（latest-per-sid 扫一遍）。

    每行：``score``/``settled``（开奖组合佐证）/``fetched_at``/
    ``sale_from``·``sale_to``（五玩法变价日窗，北京日）。
    """
    want = set(ids)
    latest: dict[str, dict[str, object]] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        parsed: object = json.loads(line)
        if not isinstance(parsed, dict):
            continue
        row = cast("dict[str, object]", parsed)
        sid = str(row.get("sid") or "")
        if sid in want:
            latest[sid] = row  # 后行胜出
    out: dict[str, dict[str, Any]] = {}
    for sid, row in latest.items():
        payload = cast("dict[str, Any]", row.get("payload") or {})
        odds = cast("dict[str, Any]", payload.get("oddsHistory") or {})
        days = {
            str(entry.get("updateDate"))
            for key in ("hadList", "hhadList", "ttgList", "crsList", "hafuList")
            for entry in cast("list[dict[str, Any]]", odds.get(key) or [])
            if entry.get("updateDate")
        }
        score = payload.get("sectionsNo999")
        # 退款/无效终态串（无数字比分）单列——spec「退款状态单列」；
        # None/空=无信息（不算终态）
        terminal_status = (
            score.strip() or None
            if isinstance(score, str) and ":" not in score and score.strip()
            else None
        )
        out[sid] = {
            "score": score,
            "terminal_status": terminal_status,
            "settled": jc_result_published(payload),
            "is_cancel": bool(payload.get("isCancel")),
            "fetched_at": row.get("fetched_at"),
            "sale_from": min(days) if days else None,
            "sale_to": max(days) if days else None,
        }
    return out


def _minutes_between(later: object, earlier: object) -> float | None:
    """两 ISO 时刻差（分钟；坏值 None）。"""
    try:
        delta = datetime.fromisoformat(str(later)) - datetime.fromisoformat(
            str(earlier)
        )
    except (TypeError, ValueError):
        return None
    return delta.total_seconds() / 60.0


def finalize_conflicts_section(
    run_conn: sqlite3.Connection, store: CorpusStore
) -> dict[str, Any]:
    """
    170 复现：DrawResult × JC 末版逐场对账（audit-controls 口径）。

    分母链：draw_results 总数 → 有竞彩源 ID（match_codes jingcai）→ 非作废
    且末版 sectionsNo999 可解析 → 与正式标签不一致 = 冲突。逐场去向：
    ``in_play_snapshot``（无开奖组合+开球后 ≤120min 抓取——终态未到，
    标签以 DrawResult 为准）；其余冲突单列供复核。
    """
    rows = run_conn.execute(
        """
        SELECT mc.source_match_id AS mid, d.fixture_id AS fixture_id,
               d.home_goals, d.away_goals, d.void AS void, d.source AS dr_source,
               f.kickoff_utc AS kickoff_utc
        FROM draw_results d
        JOIN match_codes mc ON mc.fixture_id = d.fixture_id AND mc.kind = 'jingcai'
        LEFT JOIN fixtures f ON f.id = d.fixture_id
        """
    ).fetchall()
    ids = {str(row["mid"]) for row in rows}
    evidence = load_bronze_evidence(store, ids)
    section: dict[str, Any] = {
        "draw_results_total": int(
            run_conn.execute("SELECT COUNT(*) FROM draw_results").fetchone()[0]
        ),
        "with_jc_id": len(rows),
        "void_draw_rows": 0,
        "no_bronze_evidence": 0,
        "parseable": 0,
        "conflicts": 0,
        "conflicts_missing_settlement": 0,
        "conflicts_within_120min": 0,
        "audit_frozen_conflicts": AUDIT_FROZEN_CONFLICTS,
        "dispositions": {},
        "items": [],
    }
    for row in rows:
        mid = str(row["mid"])
        ev = evidence.get(mid)
        if ev is None:
            section["no_bronze_evidence"] += 1
            continue
        if row["void"]:
            section["void_draw_rows"] += 1
            continue
        jc_score = _parse_score(ev.get("score"))
        if jc_score is None:
            continue
        section["parseable"] += 1
        official = (row["home_goals"], row["away_goals"])
        if jc_score == official:
            continue
        section["conflicts"] += 1
        delta = _minutes_between(ev.get("fetched_at"), row["kickoff_utc"])
        missing = not ev["settled"]
        if missing:
            section["conflicts_missing_settlement"] += 1
            # within_120 只数缺佐证行（audit 口径=170/170 缺组合且 ≤120min；
            # 已结算真冲突的抓取时距无此语义——correctness F2 闸语义配套）
            if delta is not None and 0 <= delta <= IN_PLAY_CAPTURE_WINDOW_MIN:
                section["conflicts_within_120min"] += 1
        if missing and delta is not None and 0 <= delta <= IN_PLAY_CAPTURE_WINDOW_MIN:
            disposition = "in_play_snapshot"
        elif missing:
            disposition = "unsettled_snapshot_late_capture"
        else:
            disposition = "settled_conflict_review"
        section["dispositions"][disposition] = (
            section["dispositions"].get(disposition, 0) + 1
        )
        section["items"].append(
            {
                "jc_match_id": mid,
                "fixture_id": row["fixture_id"],
                "kickoff_utc": row["kickoff_utc"],
                "snapshot_score": ev.get("score"),
                "official_score": (
                    f"{row['home_goals']}:{row['away_goals']}"
                    if row["home_goals"] is not None
                    else None
                ),
                "draw_source": row["dr_source"],
                "capture_delta_min": round(delta, 1) if delta is not None else None,
                "settlement_published": ev["settled"],
                "disposition": disposition,
            }
        )
    return section


def _kickoff_map(
    run_conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    sids: set[str],
) -> dict[str, str]:
    """
    源T sid → 开球 UTC ISO（day_catalog kickoff；无桥视图时空 dict 降级）。

    duck TIMESTAMP 字面量无时区后缀——day_catalog 的 kickoff 是**站点
    墙钟（北京）naive**（批 1 schema 注释钉死），补 ``+08:00`` 才能与
    aware fetched_at 相减。
    """
    if duck_con is None or not sids:
        return {}
    rows = duck_con.execute(
        "SELECT sid, kickoff FROM day_catalog WHERE list_contains(?, sid)",
        [sorted(sids)],
    ).fetchall()
    return {
        str(row[0]): f"{row[1]}+08:00" if "+" not in str(row[1]) else str(row[1])
        for row in rows
        if row[1]
    }


def _catalog_goals(duck_con: DuckCon | None) -> dict[str, tuple[int, int]]:
    """day_catalog sid → 源T 终场（True 分双向另表/真冲突两节共用）。"""
    if duck_con is None:
        return {}
    rows = duck_con.execute(
        "SELECT sid, home_goals, away_goals FROM day_catalog"
    ).fetchall()
    return {
        str(row[0]): (int(row[1]), int(row[2]))
        for row in rows
        if row[1] is not None and row[2] is not None
    }


#: 冻结基线行内位置（批 0 底稿钉死：官方ID、是否在旧Silver、sid、旧桥
#: 状态、tier、比分核验、未连原因——与批 1 reconcile 同源同序）
_BASE_STATUS, _BASE_SCORE_CHECK = 3, 5


def bridge_conflicts_section(
    run_conn: sqlite3.Connection,
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
    baseline_rows: list[list[object]],
) -> dict[str, Any]:
    """
    88 另表：冻结基线 linked×mismatch 逐例 × 终态闸后新面状态。

    族判读按当前证据：``in_play_mid_capture``（终态仍未采集——非身份
    冲突）/``settled_agree``（结算补拍落地后与源T 终场一致——中途截面
    已证为真）/``settled_conflict_review``（已结算仍分歧，非行政判罚族）
    /``admin_judgment``（钉 2 例意甲判罚，各自为真）。交叉账=DrawResult
    ×源T 终场（audit-corpus 61/61 口径，与 JC 快照无关）。
    """
    baseline_ids = [
        str(row[0])
        for row in baseline_rows
        if row[_BASE_STATUS] == "linked" and row[_BASE_SCORE_CHECK] == "mismatch"
    ]
    if not baseline_ids:
        return {
            "baseline_conflicts": 0,
            "families": {},
            "draw_result_cross_check": {},
            "items": [],
        }
    evidence = load_bronze_evidence(store, baseline_ids)
    face = {
        str(row[0]): row
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid, score_check, kickoff_date
            FROM jc_srct_catalog WHERE jc_match_id IN ({})
            """.format(",".join("?" for _ in baseline_ids)),  # noqa: S608 — 占位符拼列
            baseline_ids,
        )
    }
    draw_rows = {
        str(row["mid"]): row
        for row in run_conn.execute(
            """
            SELECT mc.source_match_id AS mid, d.home_goals, d.away_goals,
                   d.void AS void, d.source AS dr_source
            FROM draw_results d
            JOIN match_codes mc ON mc.fixture_id = d.fixture_id
                AND mc.kind = 'jingcai'
            """
        )
    }
    kickoffs = _kickoff_map(
        run_conn, duck_con, {str(row[1]) for row in face.values() if row[1]}
    )
    goals = _catalog_goals(duck_con)
    section: dict[str, Any] = {
        "baseline_conflicts": len(baseline_ids),
        "families": {
            "in_play_mid_capture": 0,
            "settled_agree": 0,
            "settled_conflict_review": 0,
            "admin_judgment": 0,
        },
        "draw_result_cross_check": {"linked": 0, "srct_agree": 0},
        "items": [],
    }
    for mid in sorted(baseline_ids):
        ev = evidence.get(mid, {})
        face_row = face.get(mid)
        settled = bool(ev.get("settled"))
        admin = mid in ADMIN_JUDGMENT_NOTES
        new_check = face_row[2] if face_row else None
        if admin:
            family = "admin_judgment"
        elif not settled:
            family = "in_play_mid_capture"
        elif new_check == "ok":
            family = "settled_agree"
        else:
            family = "settled_conflict_review"
        section["families"][family] += 1
        item: dict[str, Any] = {
            "jc_match_id": mid,
            "sid": face_row[1] if face_row else None,
            "jc_score": ev.get("score"),
            "settlement_published": settled,
            "capture_delta_min": None,
            "new_score_check": new_check,
            "family": family,
        }
        if admin:
            item["admin_note"] = ADMIN_JUDGMENT_NOTES[mid]
        if face_row is not None and face_row[1]:
            ko = kickoffs.get(str(face_row[1]))
            item["capture_delta_min"] = (
                round(v, 1)
                if (v := _minutes_between(ev.get("fetched_at"), ko)) is not None
                and v >= 0
                else None
            )
        draw = draw_rows.get(mid)
        if draw is not None and not draw["void"]:
            srct = goals.get(str(face_row[1])) if face_row is not None else None
            section["draw_result_cross_check"]["linked"] += 1
            if srct is not None and srct == (
                draw["home_goals"],
                draw["away_goals"],
            ):
                section["draw_result_cross_check"]["srct_agree"] += 1
        section["items"].append(item)
    return section


def settled_mismatches_section(
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
) -> dict[str, Any]:
    """
    终态闸后的真冲突逐例（有开奖佐证且与源T 终场不一致）。

    家族：``admin_judgment``（钉 2 例）；``uniform_evidenced``（票 16：
    佐证=uniform 官方完场而非 bronze 开奖组合——对账基准与归档截面分
    列，单列不藏，correctness F3：裁决队列引用本工件作证据）；余下为
    杯赛 90 分钟结算 vs 源T 含加时终场的口径差与双挂首售（错对阵/旧
    结算）——``review`` 待人工（批 5 裁决通道）。逐例带源T 终场与双挂
    标记。
    """
    face = {
        str(row[0]): row
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid, league_jc, home_jc, away_jc, kickoff_date
            FROM jc_srct_catalog
            WHERE status='linked' AND score_check='mismatch'
            """
        )
    }
    evidence = load_bronze_evidence(store, face)
    dual_claimed = {
        str(row[0])
        for row in rconn.execute(
            """
            SELECT jc_match_id FROM jc_srct_catalog
            WHERE status='linked' AND sid IN (
                SELECT sid FROM jc_srct_catalog
                WHERE status='linked' GROUP BY sid HAVING count(*) > 1
            )
            """
        )
    }
    goals = _catalog_goals(duck_con)
    section: dict[str, Any] = {"total": 0, "families": {}, "items": []}
    for mid in sorted(face):
        ev = evidence.get(mid)
        if ev is None:
            continue  # bronze 缺证据行：防御跳过（mismatch 面行必有 bronze 末版）
        face_row = face[mid]
        sid = str(face_row[1])
        srct = goals.get(sid)
        family = "admin_judgment" if mid in ADMIN_JUDGMENT_NOTES else "review"
        if not ev["settled"]:
            # 终态闸后 mismatch 的佐证也可能是 uniform 官方完场（票 16：
            # 面上 settled 依据 meta.settle_evidence）——单列不藏，静默丢
            # 会让裁决队列的证据指针悬空（correctness F3）
            family = "uniform_evidenced"
        section["families"][family] = section["families"].get(family, 0) + 1
        item: dict[str, Any] = {
            "jc_match_id": mid,
            "sid": sid,
            "league_jc": face_row[2],
            "match": f"{face_row[3]} v {face_row[4]}",
            "kickoff_date": face_row[5],
            # uniform 佐证行的 bronze 比分是归档截面（非终场）——不作
            # settled 分数报，截面单列（票 16）
            "jc_settled_score": ev.get("score") if ev["settled"] else None,
            "srct_final_score": f"{srct[0]}:{srct[1]}" if srct else None,
            "dual_claim_first_sale": mid in dual_claimed,
            "family": family,
        }
        if mid in ADMIN_JUDGMENT_NOTES:
            item["admin_note"] = ADMIN_JUDGMENT_NOTES[mid]
        if family == "uniform_evidenced":
            item["settle_evidence"] = "uniform"
            item["jc_archive_score"] = ev.get("score")
        section["items"].append(item)
    section["total"] = len(section["items"])
    return section


def _dual_claim_verdict(rows: list[dict[str, Any]]) -> str:
    """双挂一对的去向判定（证据规则固定，不可解释进复核）。"""
    first, second = rows[0], rows[1]
    first_void = (
        not first["settlement_published"] and _parse_score(first["jc_score"]) is None
    )
    second_settled = second["settlement_published"]
    sequential = (
        first["sale_to"] is not None
        and second["sale_from"] is not None
        and first["sale_to"] <= second["sale_from"]
    )
    pairing_differs = (first["home"], first["away"]) != (second["home"], second["away"])
    first_score = _parse_score(first["jc_score"])
    second_score = _parse_score(second["jc_score"])
    if pairing_differs:
        return "pairing_differs_review"
    if first_void and second_settled and sequential:
        return "void_resale"
    if (
        first["settlement_published"]
        and second_settled
        and first_score is not None
        and first_score == second_score
        and sequential
    ):
        return "duplicate_resale"
    if first["settlement_published"] and second_settled and first_score != second_score:
        return "settlement_differs_review"
    return "unexplained_review"


def dual_claims_section(
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
) -> dict[str, Any]:
    """
    双挂 23 sid 逐对重售凭证（spec story 5：两套菜单保留、按 sid 计一次）。

    每对按变价窗排序后判族：无效重售（首售无效场次）/ 同分重售（改期或
    更正后同结算）/ 结算分歧复核 / 错对阵复核（首售对阵与重售不一致——
    单侧推导疑错链）。spec 钉 sid 1130588 须落 ``void_resale``。
    """
    by_sid: dict[str, list[sqlite3.Row]] = {}
    for row in rconn.execute(
        """
        SELECT jc_match_id, sid, home_jc, away_jc, kickoff_date, last_change_date,
               tier, score_check, strict
        FROM jc_srct_catalog WHERE status='linked' AND sid IS NOT NULL
        """
    ):
        by_sid.setdefault(str(row["sid"]), []).append(row)
    dual = {sid: rows for sid, rows in by_sid.items() if len(rows) > 1}
    ids = {str(row["jc_match_id"]) for rows in dual.values() for row in rows}
    evidence = load_bronze_evidence(store, ids)
    catalog_meta: dict[str, dict[str, Any]] = {}
    if duck_con is not None and dual:
        # IN 列表=占位符拼接（无外部输入进 SQL 文本），值全参数化
        meta_rows = duck_con.execute(
            """
            SELECT sid, first_day, appearances FROM day_catalog
            WHERE list_contains(?, sid)
            """,
            [sorted(dual)],
        ).fetchall()
        for row in meta_rows:
            catalog_meta[str(row[0])] = {
                "first_day": row[1],
                "appearances": row[2],
            }
    section: dict[str, Any] = {
        "dual_claim_sids": len(dual),
        "families": {},
        "pin_check": {},
        "items": [],
    }
    for sid in sorted(dual):
        rows = sorted(dual[sid], key=lambda r: str(r["jc_match_id"]))
        pair: list[dict[str, Any]] = []
        for row in rows:
            mid = str(row["jc_match_id"])
            ev = evidence.get(mid, {})
            pair.append(
                {
                    "jc_match_id": mid,
                    "home": row["home_jc"],
                    "away": row["away_jc"],
                    "kickoff_date": row["kickoff_date"],
                    "tier": row["tier"],
                    "score_check": row["score_check"],
                    "strict": row["strict"],
                    "jc_score": ev.get("score"),
                    "terminal_status": ev.get("terminal_status"),
                    "settlement_published": bool(ev.get("settled")),
                    "sale_from": ev.get("sale_from"),
                    "sale_to": ev.get("sale_to"),
                }
            )
        pair.sort(key=lambda r: (r["sale_from"] or "", r["jc_match_id"]))
        verdict = _dual_claim_verdict(pair)
        section["families"][verdict] = section["families"].get(verdict, 0) + 1
        meta = catalog_meta.get(sid)
        section["items"].append(
            {
                "sid": sid,
                "verdict": verdict,
                "catalog_first_day": meta["first_day"] if meta else None,
                "catalog_appearances": meta["appearances"] if meta else None,
                "sales": pair,
            }
        )
        if sid == DUAL_CLAIM_PIN_SID:
            section["pin_check"] = {"sid": sid, "expect": "void_resale", "got": verdict}
    return section


def settlement_audit_report(
    run_conn: sqlite3.Connection,
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
    *,
    baseline_rows: list[list[object]],
) -> dict[str, Any]:
    """批 2 四节证据总装（纯读；JSON 归档/判读由 CLI 层负责）。"""
    return {
        "finalize_conflicts": finalize_conflicts_section(run_conn, store),
        "bridge_conflicts": bridge_conflicts_section(
            run_conn, rconn, store, duck_con, baseline_rows
        ),
        "settled_mismatches": settled_mismatches_section(rconn, store, duck_con),
        "dual_claims": dual_claims_section(rconn, store, duck_con),
    }


def load_baseline_rows(path: str) -> list[list[object]]:
    """冻结基线 jsonl.gz → 逐行 list（与批 1 reconcile CLI 同源同序）。"""
    rows: list[list[object]] = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            rows.append(cast("list[object]", json.loads(line)))
    return rows
