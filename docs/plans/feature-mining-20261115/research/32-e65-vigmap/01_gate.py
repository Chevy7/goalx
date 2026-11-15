#!/usr/bin/env python3
"""E-65 复现门（读数前置，fail-loud；票 32 跑前重建钉值）。

三金值 + 验收线全过才放行格构造；任何一门不过=立即停止（禁换设计
自修，E-55 01_gate 同款）：

1. 票 05 金值：book_close_alignment face rows=8,470,926（本 worktree
   ``book-close-align --full`` 同锚重建值）+ invalid_odds_rows=64；
2. 边界组真树：published_at == kickoff 恰等 (sid, 书) 对=20,941
   （close_alignment 模块头/10-bookmaker-divergence §边界口径注记同值）；
3. top-8×14 覆盖 min ≥0.987（meets_threshold，票 05 验收面）+ 桥面
   在位（jc_srct_identity linked>0 + 状态行在案）。

门账落盘 reports/32-gate.json（读数引用钉值）。

用法（worktree 根）：
uv run --no-sync python docs/plans/feature-mining-20261115/research/32-e65-vigmap/01_gate.py \
    --research-db data/goalx-research.db
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e65_common import (  # noqa: E402
    GOLD_BOOK_CLOSE_ROWS,
    GOLD_COVERAGE_MIN,
    GOLD_EQUAL_KICKOFF_PAIRS,
    GOLD_INVALID_ODDS_ROWS,
)

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data.close_alignment import coverage_account  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str) -> bool:
    status = "PASS" if ok else "FAIL"
    print(f"  [{status}] {name}: {detail}")
    if not ok:
        FAILURES.append(f"{name}: {detail}")
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument(
        "--out",
        default=str(HERE.parents[1] / "reports" / "32-gate.json"),
    )
    args = parser.parse_args()

    research = sqlite3.connect(f"file:{args.research_db}?mode=ro", uri=True)
    research.row_factory = sqlite3.Row
    report: dict[str, object] = {
        "gate_run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "research_db": args.research_db,
        "gold": {
            "book_close_rows": GOLD_BOOK_CLOSE_ROWS,
            "invalid_odds_rows": GOLD_INVALID_ODDS_ROWS,
            "equal_kickoff_pairs": GOLD_EQUAL_KICKOFF_PAIRS,
            "coverage_min": GOLD_COVERAGE_MIN,
        },
    }
    try:
        print("== 门 1：票 05 收盘对齐件金值 ==")
        state = research.execute(
            "SELECT watermark_observed_at, last_full_run_at, stats FROM book_close_state"
        ).fetchone()
        if state is None:
            check("book_close_state", False, "无行——先跑 book-close-align --full")
        else:
            stats = json.loads(str(state["stats"]))
            rows = research.execute(
                "SELECT COUNT(*) FROM book_close_alignment"
            ).fetchone()[0]
            check(
                "face rows 8.47M",
                rows == GOLD_BOOK_CLOSE_ROWS,
                f"rows={rows}（金值 {GOLD_BOOK_CLOSE_ROWS}；差 {rows - GOLD_BOOK_CLOSE_ROWS}）",
            )
            invalid = research.execute(
                """
                SELECT COUNT(*) FROM book_close_alignment
                WHERE odds_home <= 1.0 OR odds_draw <= 1.0 OR odds_away <= 1.0
                """
            ).fetchone()[0]
            check(
                "invalid_odds_rows=64",
                invalid == GOLD_INVALID_ODDS_ROWS,
                f"invalid_odds_rows={invalid}（金值 {GOLD_INVALID_ODDS_ROWS}）",
            )
            report["book_close_state"] = {
                "watermark_observed_at": state["watermark_observed_at"],
                "last_full_run_at": state["last_full_run_at"],
                "stats": stats,
                "face_rows": rows,
                "invalid_odds_rows": invalid,
            }

        print("== 门 2：恰等 kickoff 边界组真树 ==")
        equal_ko = research.execute(
            """
            SELECT COUNT(*) FROM book_close_alignment
            WHERE published_at = kickoff_utc
            """
        ).fetchone()[0]
        check(
            "equal-kickoff pairs=20,941",
            equal_ko == GOLD_EQUAL_KICKOFF_PAIRS,
            f"pairs={equal_ko}（金值 {GOLD_EQUAL_KICKOFF_PAIRS}）",
        )
        report["equal_kickoff_pairs"] = equal_ko

        print("== 门 3：top-8×14 覆盖 + 桥面在位 ==")
        settings = get_settings()
        bridge = settings.corpus_root / "duckdb" / "corpus.duckdb"
        if not bridge.exists():
            check("corpus.duckdb", False, f"语料桥不存在：{bridge}")
        else:
            duck_con = duckdb.connect(str(bridge), read_only=True)
            try:
                apply_resource_limits(duck_con, settings.corpus_root / "tmp")
                account = coverage_account(research, duck_con)
                min_cell = account.get("min_cell", {})
                check(
                    "top-8×14 覆盖 ≥0.987",
                    bool(account.get("meets_threshold"))
                    and float(min_cell.get("coverage", 0.0)) >= GOLD_COVERAGE_MIN,
                    f"min_cell={min_cell} meets={account.get('meets_threshold')}",
                )
                report["coverage_min_cell"] = min_cell
                report["coverage_face"] = account["face"]
            finally:
                duck_con.close()
        bridge_state = research.execute(
            "SELECT last_build_at, stats FROM jc_srct_identity_state WHERE id = 1"
        ).fetchone()
        if bridge_state is None:
            check("jc_srct_identity_state", False, "无行——先跑 jc-srct-identity")
        else:
            linked = research.execute(
                "SELECT COUNT(*) FROM jc_srct_identity WHERE status = 'linked'"
            ).fetchone()[0]
            check(
                "桥面 linked>0",
                linked > 0,
                f"linked={linked}（状态行在案）",
            )
            report["bridge"] = {
                "last_build_at": bridge_state["last_build_at"],
                "linked": linked,
                "stats": json.loads(str(bridge_state["stats"])),
            }
    finally:
        research.close()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if FAILURES:
        print(f"\n== 复现门 FAIL（{len(FAILURES)} 项）——停止读数，禁自修 ==")
        for f in FAILURES:
            print(f"  - {f}")
        raise SystemExit(1)
    print("\n== 复现门全过：格构造放行 ==")
    print(f"门账落盘：{out}")


if __name__ == "__main__":
    main()
