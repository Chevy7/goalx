#!/usr/bin/env python3
"""E-55 复现门（读数前置，fail-loud；prereg 19-motivation §6）。

四道门全过才放行读数；任何一门不过=立即停止上报（禁止换设计自修，
prereg-12 同款）：

1. 票 07 金值：decade_derive_state 三行数（universe/context/schedule）
   + crosscheck n_baseline=22,182 且七字段偏差全零（与主库
   prematch_standings 2023+ 段）+ PIT 审计全行 pit_max_info_kickoff
   < kickoff−12h（两表持久化面复核）+ rows_digest 幂等（同 now 双跑
   逐字节一致；幂等跑件=.scratch/22-e55-replay/run_idempotence.py）。
2. 票 05 金值：book_close_alignment face rows=8,470,926（票 05 验收面
   账=兄弟 worktree fm17 同锚重建值）+ invalid_odds_rows=64 +
   top-8×14 覆盖 min ≥0.987（meets_threshold）。
3. 供给面在位：decade 两表行数>0、book_close_state 水印在案。
4. 面水印落账：rebuilt_at/watermark 随门账 JSON 落盘（读数引用钉值）。

用法：uv run --no-sync python docs/plans/feature-mining-20261115/research/22-e55-replay/01_gate.py \
        --research-db data/goalx-research.db \
        --main-db /path/to/main/goalx.db \
        --crosscheck-json .scratch/22-e55-replay/decade-context-rebuild.json \
        --idempotence-json .scratch/22-e55-replay/idempotence.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e55_common import TOP8_BOOK_NAMES  # noqa: E402

from goalx_backend.data.close_alignment import _resolve_books  # noqa: E402
from goalx_backend.data import corpus_duckdb  # noqa: E402
from goalx_backend.data.decade_context import INFO_CUTOFF_HOURS  # noqa: E402

# 票 07 金值（prereg §6 + 02-inventory corpus 账）
GOLD_UNIVERSE_ROWS = 49_239
GOLD_CONTEXT_ROWS = 49_239
GOLD_SCHEDULE_ROWS = 98_478
GOLD_CROSSCHECK_BASELINE = 22_182
# 票 05 金值（prereg §6：8.47M/≥0.987/64）
GOLD_BOOK_CLOSE_ROWS = 8_470_926
GOLD_INVALID_ODDS_ROWS = 64
GOLD_COVERAGE_MIN = 0.987

FAILURES: list[str] = []
NOTES: list[str] = []


def check(name: str, ok: bool, detail: str) -> bool:
    status = "PASS" if ok else "FAIL"
    print(f"  [{status}] {name}: {detail}")
    if not ok:
        FAILURES.append(f"{name}: {detail}")
    return ok


def gate_decade(research: sqlite3.Connection, cross: dict, idem: dict) -> dict:
    print("== 门 1：票 07 十年重算件金值 ==")
    state = research.execute(
        "SELECT stats FROM decade_derive_state WHERE face = 'decade_context'"
    ).fetchone()
    if state is None:
        check("decade_derive_state", False, "无行——先跑 decade-context")
        return {}
    stats = json.loads(str(state["stats"]))
    check(
        "三行数 universe",
        stats["universe_rows"] == GOLD_UNIVERSE_ROWS,
        f"universe_rows={stats['universe_rows']}（金值 {GOLD_UNIVERSE_ROWS}）",
    )
    check(
        "三行数 context",
        stats["context_rows"] == GOLD_CONTEXT_ROWS,
        f"context_rows={stats['context_rows']}（金值 {GOLD_CONTEXT_ROWS}）",
    )
    check(
        "三行数 schedule",
        stats["schedule_rows"] == GOLD_SCHEDULE_ROWS,
        f"schedule_rows={stats['schedule_rows']}（金值 {GOLD_SCHEDULE_ROWS}）",
    )
    cc = cross.get("crosscheck_prematch_standings", {})
    check(
        "crosscheck 22,182 段",
        cc.get("n_baseline") == GOLD_CROSSCHECK_BASELINE,
        f"n_baseline={cc.get('n_baseline')} n_compared={cc.get('n_compared')}"
        f"（金值 {GOLD_CROSSCHECK_BASELINE}）",
    )
    devs = cc.get("deviations", {})
    check(
        "crosscheck 零偏差",
        bool(devs) and all(v == 0 for v in devs.values()),
        f"deviations={devs}",
    )
    # PIT 审计：两表全行 pit_max_info_kickoff < kickoff − 12h（严格，含窗界）
    window = timedelta(hours=INFO_CUTOFF_HOURS)
    bad_ctx = research.execute(
        """
        SELECT COUNT(*) FROM decade_match_context
        WHERE pit_max_info_kickoff IS NOT NULL
          AND pit_max_info_kickoff >= datetime(kickoff, ?)
        """,
        (f"-{INFO_CUTOFF_HOURS} hours",),
    ).fetchone()[0]
    bad_sched = research.execute(
        """
        SELECT COUNT(*) FROM decade_team_schedule
        WHERE pit_max_info_kickoff IS NOT NULL
          AND pit_max_info_kickoff >= datetime(kickoff, ?)
        """,
        (f"-{INFO_CUTOFF_HOURS} hours",),
    ).fetchone()[0]
    check(
        "PIT 审计（两表全行）",
        bad_ctx == 0 and bad_sched == 0,
        f"context 违例 {bad_ctx} / schedule 违例 {bad_sched}（窗 {INFO_CUTOFF_HOURS}h 严格）",
    )
    check(
        "rows_digest 幂等",
        idem.get("idempotent") is True and idem.get("digest_run1") == stats["rows_digest"],
        f"双跑一致={idem.get('idempotent')}；持久面 digest={stats['rows_digest'][:16]}…"
        f"（幂等件与持久面同 now 同值）",
    )
    return {
        "decade_stats": {k: stats[k] for k in (
            "face_version", "universe_rows", "context_rows", "schedule_rows",
            "rows_digest", "rebuilt_at", "standings_scope_excluded",
            "season_boundary_keyed_rows", "cup_rows", "league_rows",
            "standings_null_cup", "unsettled_rows", "next_fixture_semantics",
        )},
        "crosscheck": {
            k: cc.get(k) for k in (
                "n_baseline", "n_compared", "mine_only", "baseline_only",
                "baseline_only_boundary_keyed", "deviations",
                "baseline_rebuilt_at",
            )
        },
    }


def gate_book_close(research: sqlite3.Connection, duck_con) -> dict:
    print("== 门 2：票 05 收盘对齐件金值 ==")
    state = research.execute(
        "SELECT watermark_observed_at, last_full_run_at, stats"
        " FROM book_close_state"
    ).fetchone()
    if state is None:
        check("book_close_state", False, "无行——先跑 book-close-align --full")
        return {}
    stats = json.loads(str(state["stats"]))
    rows = research.execute("SELECT COUNT(*) FROM book_close_alignment").fetchone()[0]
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
    # 覆盖率账：top-8×14 min cell ≥0.987（close_alignment.coverage_account 同式）
    from goalx_backend.data.close_alignment import coverage_account  # noqa: PLC0415

    account = coverage_account(research, duck_con)
    min_cell = account.get("min_cell", {})
    check(
        "top-8×14 覆盖 ≥0.987",
        bool(account.get("meets_threshold"))
        and float(min_cell.get("coverage", 0.0)) >= GOLD_COVERAGE_MIN,
        f"min_cell={min_cell} meets={account.get('meets_threshold')}",
    )
    return {
        "book_close_state": {
            "watermark_observed_at": state["watermark_observed_at"],
            "last_full_run_at": state["last_full_run_at"],
            "stats": stats,
        },
        "coverage_min_cell": min_cell,
        "face_rows": rows,
        "invalid_odds_rows": invalid,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument("--main-db", default="")
    parser.add_argument("--crosscheck-json", required=True)
    parser.add_argument("--idempotence-json", required=True)
    parser.add_argument("--out", default=str(HERE.parents[1] / "reports" / "22-gate.json"))
    args = parser.parse_args()

    cross = json.loads(Path(args.crosscheck_json).read_text(encoding="utf-8"))
    idem = json.loads(Path(args.idempotence_json).read_text(encoding="utf-8"))
    research = sqlite3.connect(f"file:{args.research_db}?mode=ro", uri=True)
    research.row_factory = sqlite3.Row
    try:
        report: dict[str, object] = {
            "gate_run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "crosscheck_source": args.crosscheck_json,
            "idempotence_source": args.idempotence_json,
        }
        print("== 门 0：供给面在位 ==")
        check("crosscheck JSON", "crosscheck_prematch_standings" in cross,
              "decade-context CLI 账在案" if "crosscheck_prematch_standings" in cross
              else "缺 crosscheck_prematch_standings——重跑 decade-context --crosscheck")
        report.update(gate_decade(research, cross, idem))
        with corpus_duckdb.reader() as duck_con:
            if duck_con is None:
                check("corpus duckdb 桥", False, "reader 降级——无法出覆盖率账")
                report["book_close"] = {}
            else:
                report.update(gate_book_close(research, duck_con))
    finally:
        research.close()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if FAILURES:
        print(f"\n== 复现门 FAIL（{len(FAILURES)} 项）——停止上报，禁自修 ==")
        for f in FAILURES:
            print(f"  - {f}")
        raise SystemExit(1)
    print("\n== 复现门全过：读数放行 ==")
    print(f"门账落盘：{out}")


if __name__ == "__main__":
    main()
