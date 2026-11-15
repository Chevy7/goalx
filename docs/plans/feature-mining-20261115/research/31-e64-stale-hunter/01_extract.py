#!/usr/bin/env python3
"""E-64 陈盘猎手——抽取件（票 31 ①；corpus 只读→.scratch 工作面）。

输入（全部只读）：
- corpus duckdb（``~/goalx-data/duckdb/corpus.duckdb`` READ_ONLY）：源T
  ``odds_change_event``（1x2×top-8）、``fixture_universe``（开球/赛果）、
  JC ``jc_sp_change_event``（had 全轨迹）；
- 研究库桥面 ``jc_srct_identity``（票 06，本地拷贝自 fm23 构建面）。

输出（``.scratch/31-e64/extract/``，幂等可重跑）：
- ``linked.parquet``：linked (jc_match_id, sid, tier, score_check, season,
  league_jc) × kickoff/goals（epoch ms + 原值）；
- ``sharp_events.parquet``：top-8 1x2 事件（[kickoff−7d, kickoff−30min]，
  t/kickoff epoch ms；初始化回看=备案 3）；
- ``jc_had.parquet``：JC had 变价全轨迹（epoch ms）；
- ``extract_account.json``：行数/过滤账。

用法：uv run --no-sync python docs/plans/feature-mining-20261115/research/31-e64-stale-hunter/01_extract.py \
        [--corpus-duckdb ~/goalx-data/duckdb/corpus.duckdb] \
        [--research-db data/goalx-research.db] [--out .scratch/31-e64/extract]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent

# top-8 解析结果（①步探针 2026-11-15 逐名唯一命中；E-55 _resolve_books 同则）
TOP8_BOOK_IDS: tuple[str, ...] = (
    "srct:1x2:281",  # Bet 365
    "srct:1x2:177",  # Pinnacle
    "srct:1x2:115",  # William Hill
    "srct:1x2:82",  # Ladbrokes
    "srct:1x2:545",  # Crown
    "srct:1x2:104",  # Interwetten
    "srct:1x2:1047",  # 1xBet
    "srct:1x2:2",  # Betfair
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--corpus-duckdb", default=str(Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb")
    )
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument("--out", default=".scratch/31-e64/extract")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    rconn = sqlite3.connect(f"file:{args.research_db}?mode=ro", uri=True)
    linked_rows = rconn.execute(
        """
        select jc_match_id, sid, tier, score_check, season, league_jc
        from jc_srct_identity
        where status = 'linked' and sid is not null
        order by jc_match_id
        """
    ).fetchall()
    state_row = rconn.execute(
        "select last_build_at, stats from jc_srct_identity_state"
    ).fetchone()
    rconn.close()
    print(f"linked rows: {len(linked_rows)}")

    con = duckdb.connect(args.corpus_duckdb, read_only=True)
    con.execute("create temp table linked(jc_match_id varchar, sid varchar, tier varchar, score_check varchar, season varchar, league_jc varchar)")
    con.executemany("insert into linked values (?, ?, ?, ?, ?, ?)", linked_rows)

    ph = ",".join(f"'{b}'" for b in TOP8_BOOK_IDS)
    account: dict[str, object] = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "bridge_state": {"rebuilt_at": state_row[0], "stats": json.loads(state_row[1])}
        if state_row
        else None,
        "top8_book_ids": list(TOP8_BOOK_IDS),
    }

    # —— linked × fixture_universe（kickoff/赛果；epoch ms） ——
    con.execute(f"""
        copy (
            select l.*, f.kickoff as kickoff_naive, f.home_goals, f.away_goals,
                   cast(epoch_ms(cast(f.kickoff as timestamp with time zone)) as bigint) as kickoff_ms
            from linked l join fixture_universe f on f.sid = l.sid
        ) to '{out_dir / "linked.parquet"}' (format parquet)
    """)
    n_linked_face = con.execute(
        "select count(*) from read_parquet(?)", [str(out_dir / "linked.parquet")]
    ).fetchone()[0]
    n_goals_missing = con.execute(
        "select count(*) from read_parquet(?) where home_goals is null or away_goals is null",
        [str(out_dir / "linked.parquet")],
    ).fetchone()[0]
    account["linked_face_rows"] = int(n_linked_face)
    account["linked_goals_missing"] = int(n_goals_missing)

    # —— sharp top-8 1x2 事件（[k−7d, k−30min]） ——
    con.execute(f"""
        copy (
            select e.sid, e.bookmaker_id,
                   cast(epoch_ms(e.published_at) as bigint) as t_ms,
                   e.odds_home, e.odds_draw, e.odds_away, e.source_order
            from odds_change_event e
            join (
                select distinct k.sid, cast(f.kickoff as timestamp with time zone) as kickoff
                from (select distinct sid from linked) k join fixture_universe f on f.sid = k.sid
            ) kk on kk.sid = e.sid
            where e.market = '1x2' and e.bookmaker_id in ({ph})
              and e.published_at >= kk.kickoff - interval 7 day
              and e.published_at <= kk.kickoff - interval 30 minute
        ) to '{out_dir / "sharp_events.parquet"}' (format parquet)
    """)
    n_sharp, n_sharp_sids = con.execute(
        "select count(*), count(distinct sid) from read_parquet(?)", [str(out_dir / "sharp_events.parquet")]
    ).fetchone()
    account["sharp_events_rows"] = int(n_sharp)
    account["sharp_events_sids"] = int(n_sharp_sids)

    # —— JC had 全轨迹（linked jc_match_id） ——
    con.execute(f"""
        copy (
            select j.match_id,
                   cast(epoch_ms(j.published_at) as bigint) as t_ms,
                   j.source_order, j.odds_h, j.odds_d, j.odds_a, j.kickoff
            from jc_sp_change_event j
            join (select distinct jc_match_id from linked) l on l.jc_match_id = j.match_id
            where j.playtype = 'had'
        ) to '{out_dir / "jc_had.parquet"}' (format parquet)
    """)
    n_jc, n_jc_matches = con.execute(
        "select count(*), count(distinct match_id) from read_parquet(?)", [str(out_dir / "jc_had.parquet")]
    ).fetchone()
    account["jc_had_rows"] = int(n_jc)
    account["jc_had_matches"] = int(n_jc_matches)

    con.close()
    (out_dir / "extract_account.json").write_text(
        json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in account.items() if k != "bridge_state"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
