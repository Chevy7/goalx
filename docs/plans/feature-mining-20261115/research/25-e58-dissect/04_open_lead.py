#!/usr/bin/env python3
"""E-58 开盘锚提前量分位账（correctness F4 补账；只读供给面，零判读）。

开盘=per (sid,book) 盘前首个完整三元组（备案 e58_common §1 同查询）；
lead = kickoff − 首笔 published_at（小时）。分位 p1/p25/p50/p75/p99 +
<2h/<6h 占比落 ``reports/25-open-anchor-lead.json``——「首笔开盘价离
开球多远」的供给画像（时点优势检验的锚时点威胁度评估原料）。

用法：uv run --no-sync python docs/plans/feature-mining-20261115/research/25-e58-dissect/04_open_lead.py
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e58_common import TOP8_BOOK_NAMES  # noqa: E402

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data.close_alignment import _resolve_books  # noqa: E402
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES  # noqa: E402

MARKET_1X2 = "1x2"


def main() -> None:
    out_path = HERE.parents[1] / "reports" / "25-open-anchor-lead.json"
    settings = get_settings()
    bridge = settings.corpus_root / "duckdb" / "corpus.duckdb"
    con = duckdb.connect(str(bridge), read_only=True)
    try:
        resolved, unmatched = _resolve_books(con, TOP8_BOOK_NAMES)
        if unmatched:
            raise SystemExit(f"top-8 书解析失败：{unmatched}")
        ids = list(resolved.values())
        league_list = ",".join(
            "'" + n.replace("'", "") + "'" for n in CORPUS_SCOPE_LEAGUES
        )
        rows = con.execute(
            f"""
            WITH scoped AS (
                SELECT sid,
                       epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kickoff_ms
                FROM fixture_universe
                WHERE kickoff IS NOT NULL AND league IN ({league_list})
            ), opening AS (
                SELECT e.sid, e.bookmaker_id,
                       scoped.kickoff_ms AS kickoff_ms,
                       min(epoch_ms(e.published_at)) FILTER (
                           WHERE e.published_at IS NOT NULL
                             AND e.odds_home IS NOT NULL AND e.odds_draw IS NOT NULL
                             AND e.odds_away IS NOT NULL
                             AND epoch_ms(e.published_at) <= scoped.kickoff_ms
                       ) AS first_ms,
                       max(epoch_ms(e.published_at)) FILTER (
                           WHERE e.published_at IS NOT NULL
                             AND e.odds_home IS NOT NULL AND e.odds_draw IS NOT NULL
                             AND e.odds_away IS NOT NULL
                             AND epoch_ms(e.published_at) <= scoped.kickoff_ms
                       ) AS last_ms
                FROM odds_change_event e
                JOIN scoped ON scoped.sid = e.sid
                WHERE e.market = ? AND e.bookmaker_id IN (
                    SELECT unnest(?::VARCHAR[])
                )
                GROUP BY e.sid, e.bookmaker_id, scoped.kickoff_ms
            )
            SELECT kickoff_ms - first_ms, last_ms - first_ms
            FROM opening WHERE first_ms IS NOT NULL
            """,  # noqa: S608 表/列/联赛名全字面量与模块常量，非用户输入
            [MARKET_1X2, ids],
        ).fetchall()
    finally:
        con.close()

    leads = np.array([r[0] for r in rows], dtype=np.float64)
    spans = np.array([r[1] for r in rows], dtype=np.float64)
    # lead 只能构造为正（资格线 published_at ≤ kickoff）——负值即查询事故
    if leads.size == 0 or float(leads.min()) < 0:
        raise SystemExit("lead 非法（空集或负值）——fail-loud")
    hours = leads / 3_600_000.0
    span_hours = spans / 3_600_000.0
    report = {
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "population": "top-8 × scope14 per (sid,book) 盘前首个完整三元组",
        "n_pairs": int(hours.size),
        "lead_hours_quantiles": {
            "p1": round(float(np.percentile(hours, 1)), 2),
            "p25": round(float(np.percentile(hours, 25)), 2),
            "p50": round(float(np.percentile(hours, 50)), 2),
            "p75": round(float(np.percentile(hours, 75)), 2),
            "p99": round(float(np.percentile(hours, 99)), 2),
        },
        "share_lt_hours": {
            "lt2h": round(float((hours < 2.0).mean()), 6),
            "lt6h": round(float((hours < 6.0).mean()), 6),
        },
        "quote_span_hours_quantiles": {
            "p50": round(float(np.percentile(span_hours, 50)), 2),
        },
        "note": "lead=kickoff−首笔 published_at；span=末笔−首笔（同书盘前报价带）",
    }
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"落盘：{out_path}")


if __name__ == "__main__":
    main()
