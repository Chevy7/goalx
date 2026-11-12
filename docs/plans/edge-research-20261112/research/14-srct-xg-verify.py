"""票 14 · 源T stats 端点 xG 口径核验（只读，2026-11-13）。

三问一次钉数（输出=本票交付物 §钉数的全部机器面）：
  Q1 点球属性——源T stats 五键（EXPECTED_GOALS/XGOT/XGNON_PENAlTY/
     XGOPEN_PlAY/XGSET_PlAY）能否分辨非点球部分；
  Q2 覆盖面——联赛×季覆盖矩阵 + npxG 变体断供窗；
  Q3 与 understat 重叠面一致性——复用 corpus_gate.match_fixtures
     （gold `_understat_pairing` 同语义：名字空侧、歧义不硬配）。

数据面（全只读）：
  - corpus.duckdb（~/goalx-data/duckdb/，silver xg_observation/fixture_universe 视图，
    _meta built_at 2026-11-11/12）
  - /tmp/goalx-ro-snapshot-14.db（主库 goalx.db 的 cp 快照，只读 ATTACH）

跑法：cd <本工作树> && uv run python docs/plans/edge-research-20261112/research/14-srct-xg-verify.py
"""

from __future__ import annotations

import duckdb

from goalx_backend.data.corpus_gate import FixtureRow, HistRow, match_fixtures
from goalx_backend.data.leagues import FD_TO_LEAGUE
from goalx_backend.data.results import UNDERSTAT_LEAGUES

CORPUS = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
FACE = "/tmp/goalx-ro-snapshot-14.db"
XG_KINDS = ("EXPECTED_GOALS", "XGOT", "XGNON_PENAlTY", "XGOPEN_PlAY", "XGSET_PlAY")


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(CORPUS, read_only=True)
    con.execute(f"ATTACH '{FACE}' AS goalx (TYPE sqlite, READ_ONLY)")
    return con


# 每场五键透视：sid → {kind: (home, away)}（数值化；缺席键不在 dict）
_KIND_PIVOT = f"""
WITH kv AS (
  SELECT x.sid,
    {", ".join(f"try_cast(max(CASE WHEN t.kind='{k}' THEN t.home_value END) AS double) h_{i}, "
               f"try_cast(max(CASE WHEN t.kind='{k}' THEN t.away_value END) AS double) a_{i}"
               for i, k in enumerate(XG_KINDS))}
  FROM xg_observation x, unnest(x.stats) AS u(t)
  GROUP BY 1
)
SELECT sid, {", ".join(f"h_{i}, a_{i}" for i in range(len(XG_KINDS)))} FROM kv
"""


def q1_penalty_attribute(con: duckdb.DuckDBPyConnection) -> None:
    print("=" * 30, "Q1 点球属性", "=" * 30)
    print("-- 五键 Chinese 标签与在场场次 --")
    print(
        con.sql(
            "SELECT t.kind, any_value(t.name) AS cn, count(DISTINCT x.sid) n "
            "FROM xg_observation x, unnest(x.stats) AS u(t) "
            f"WHERE t.kind IN {XG_KINDS} GROUP BY 1 ORDER BY 3 DESC"
        ).fetchall()
    )
    print("-- 点球差分 EG−NP（逐队侧）量化分布：0 / 0.78-0.79 ×1,2,3 --")
    print(
        con.sql(
            "WITH kv AS ("
            " SELECT x.sid, try_cast(max(CASE WHEN t.kind='EXPECTED_GOALS' THEN t.home_value END) AS double) h_eg,"
            " try_cast(max(CASE WHEN t.kind='XGNON_PENAlTY' THEN t.home_value END) AS double) h_np,"
            " try_cast(max(CASE WHEN t.kind='EXPECTED_GOALS' THEN t.away_value END) AS double) a_eg,"
            " try_cast(max(CASE WHEN t.kind='XGNON_PENAlTY' THEN t.away_value END) AS double) a_np"
            " FROM xg_observation x, unnest(x.stats) AS u(t) GROUP BY x.sid"
            "), d AS ("
            " SELECT h_eg-h_np dd FROM kv WHERE h_eg IS NOT NULL AND h_np IS NOT NULL"
            " UNION ALL SELECT a_eg-a_np FROM kv WHERE a_eg IS NOT NULL AND a_np IS NOT NULL)"
            " SELECT round(dd,2) delta, count(*) n FROM d GROUP BY 1 ORDER BY n DESC LIMIT 9"
        ).fetchall()
    )
    print("-- 可加性 OP+SP≈NP（容差 0.011 吸收 2dp 贴源舍入；主队侧） --")
    print(
        con.sql(
            "WITH kv AS ("
            " SELECT x.sid, try_cast(max(CASE WHEN t.kind='XGNON_PENAlTY' THEN t.home_value END) AS double) h_np,"
            " try_cast(max(CASE WHEN t.kind='XGOPEN_PlAY' THEN t.home_value END) AS double) h_op,"
            " try_cast(max(CASE WHEN t.kind='XGSET_PlAY' THEN t.home_value END) AS double) h_sp"
            " FROM xg_observation x, unnest(x.stats) AS u(t) GROUP BY x.sid)"
            " SELECT count(*) n, count(*) FILTER (WHERE abs(h_op+h_sp-h_np)<0.011) additive"
            " FROM kv WHERE h_np IS NOT NULL"
        ).fetchall()
    )


def q2_coverage(con: duckdb.DuckDBPyConnection) -> None:
    print("=" * 30, "Q2 覆盖面", "=" * 30)
    print("-- 联赛×季覆盖矩阵（fixtures=fixture_universe 场次；EG/NP=键在场） --")
    print(
        con.sql(
            "WITH k AS ("
            " SELECT x.sid,"
            " max(CASE WHEN t.kind='EXPECTED_GOALS' AND t.home_value IS NOT NULL THEN 1 ELSE 0 END) eg,"
            " max(CASE WHEN t.kind='XGNON_PENAlTY' AND t.home_value IS NOT NULL THEN 1 ELSE 0 END) np"
            " FROM xg_observation x, unnest(x.stats) AS u(t) GROUP BY 1)"
            " SELECT fu.league, fu.season, count(*) fixtures, sum(coalesce(k.eg,0)) eg,"
            " sum(coalesce(k.np,0)) npxg"
            " FROM fixture_universe fu LEFT JOIN k ON k.sid=fu.sid"
            " WHERE fu.season >= '2024-25'"
            " GROUP BY 1,2 ORDER BY 1,2"
        ).fetchall()
    )
    print("-- npxG 变体断供（EG 在场而 NP 缺席）：按开球月 --")
    print(
        con.sql(
            "WITH k AS ("
            " SELECT x.sid, fu.kickoff,"
            " max(CASE WHEN t.kind='EXPECTED_GOALS' THEN 1 ELSE 0 END) eg,"
            " max(CASE WHEN t.kind='XGNON_PENAlTY' THEN 1 ELSE 0 END) np"
            " FROM xg_observation x JOIN fixture_universe fu ON fu.sid=x.sid,"
            " unnest(x.stats) AS u(t) GROUP BY 1,2)"
            " SELECT strftime(kickoff,'%Y-%m') ym, count(*) n,"
            " sum(CASE WHEN eg=1 THEN 1 ELSE 0 END) eg,"
            " sum(CASE WHEN eg=1 AND np=0 THEN 1 ELSE 0 END) eg_no_np"
            " FROM k WHERE kickoff >= timestamp '2024-08-01'"
            " GROUP BY 1 HAVING sum(CASE WHEN eg=1 AND np=0 THEN 1 ELSE 0 END) > 0 ORDER BY 1"
        ).fetchall()
    )
    print("-- 断供行的抓取月（判「抓取太早」还是「上游真缺」） --")
    print(
        con.sql(
            "WITH k AS ("
            " SELECT x.sid, fu.kickoff, x.fetched_at,"
            " max(CASE WHEN t.kind='EXPECTED_GOALS' THEN 1 ELSE 0 END) eg,"
            " max(CASE WHEN t.kind='XGNON_PENAlTY' THEN 1 ELSE 0 END) np"
            " FROM xg_observation x JOIN fixture_universe fu ON fu.sid=x.sid,"
            " unnest(x.stats) AS u(t) GROUP BY 1,2,3)"
            " SELECT strftime(kickoff,'%Y-%m') ko_month, substr(fetched_at,1,7) fetch_month,"
            " count(*) n, sum(CASE WHEN eg=1 AND np=0 THEN 1 ELSE 0 END) no_np"
            " FROM k WHERE eg=1 AND kickoff >= timestamp '2025-06-01'"
            " GROUP BY 1,2 ORDER BY 1,2"
        ).fetchall()
    )


def q3_understat_consistency(con: duckdb.DuckDBPyConnection) -> None:
    print("=" * 30, "Q3 understat 重叠面一致性", "=" * 30)
    # 语料侧 fixture 行（gold 同法：名满侧）
    fixtures = [
        FixtureRow(
            sid=str(r[0]),
            league=str(r[1]),
            kickoff_day=str(r[2])[:10],
            goals_home=int(r[3]),
            goals_away=int(r[4]),
            home=str(r[5]),
            away=str(r[6]),
        )
        for r in con.sql(
            "SELECT sid, league, kickoff, home_goals, away_goals, home, away"
            " FROM fixture_universe ORDER BY kickoff, sid"
        ).fetchall()
    ]
    # understat 侧（gold `_fetch_understat` 同 SQL 面 + npxg 列；名字空侧）
    code_to_cn = {slug: FD_TO_LEAGUE[fd] for fd, slug in UNDERSTAT_LEAGUES.items()}
    codes = ",".join(f"'{c}'" for c in UNDERSTAT_LEAGUES.values())
    under: list[tuple[HistRow, tuple[float, float, float, float]]] = []
    for r in con.sql(
        f"""
        SELECT league, strftime(CAST(datetime_utc AS TIMESTAMP), '%Y-%m-%d'),
               goals_home, goals_away, xg_home, xg_away, npxg_home, npxg_away
        FROM goalx.understat_matches
        WHERE league IN ({codes}) AND CAST(season AS INTEGER) >= 2024
          AND xg_home IS NOT NULL AND xg_away IS NOT NULL
          AND npxg_home IS NOT NULL AND npxg_away IS NOT NULL
          AND goals_home IS NOT NULL AND goals_away IS NOT NULL
        ORDER BY league, 2, goals_home, goals_away
        """
    ).fetchall():
        under.append(
            (
                HistRow(
                    league_key=code_to_cn.get(str(r[0]), str(r[0])),
                    match_date=str(r[1]),
                    home="",
                    away="",
                    goals_home=int(r[2]),
                    goals_away=int(r[3]),
                    psc_home=None,
                    psc_draw=None,
                    psc_away=None,
                ),
                (float(r[4]), float(r[5]), float(r[6]), float(r[7])),
            )
        )
    matched = match_fixtures(fixtures, [h for h, _ in under])
    print(f"-- 配对：understat 行 {len(under)}，配对 {len(matched.pairs)}，"
          f"gaps {len(matched.gaps)}，歧义 {len(matched.ambiguous)} --")
    # srct 五键 by sid
    kinds: dict[str, dict[str, tuple[float, float]]] = {}
    for r in con.sql(_KIND_PIVOT).fetchall():
        kinds[str(r[0])] = {
            XG_KINDS[i]: (r[1 + 2 * i], r[2 + 2 * i]) for i in range(len(XG_KINDS))
        }
    by_id = {id(h): v for h, v in under}
    # (sid, 联赛, srct EG 主/客, srct NP 主/客, under xg 主/客, under npxg 主/客)
    rows: list[tuple[str, str, tuple[float, float], tuple[float, float],
                     tuple[float, float], tuple[float, float]]] = []
    for fixture, hist in matched.pairs:
        ks = kinds.get(fixture.sid)
        if ks is None:
            continue
        eg, np_ = ks.get("EXPECTED_GOALS"), ks.get("XGNON_PENAlTY")
        if eg is None or np_ is None or None in eg or None in np_:
            continue
        u = by_id[id(hist)]
        rows.append((fixture.sid, fixture.league, eg, np_, (u[0], u[1]), (u[2], u[3])))
    print(f"-- 双侧齐备（srct EG+NP 与 understat xg+npxg 都在场）: {len(rows)} 场 --")

    def stats(pairs: list[tuple[float, float]]) -> str:
        n = len(pairs)
        if n == 0:
            return "n=0"
        ds = [a - b for a, b in pairs]
        mae = sum(abs(d) for d in ds) / n
        med = sorted(ds)[n // 2]
        ma = sum(a for a, _ in pairs) / n
        mb = sum(b for _, b in pairs) / n
        va = sum((a - ma) ** 2 for a, _ in pairs) / n
        vb = sum((b - mb) ** 2 for _, b in pairs) / n
        cov = sum((a - ma) * (b - mb) for a, b in pairs) / n
        return (f"n={n} pearson={cov/(va*vb)**0.5:.4f} "
                f"MAE={mae:.3f} medDiff={med:+.3f} meanA={ma:.3f} meanB={mb:.3f}")

    print("-- A：srct NP vs understat npxg（两侧同为去点球；主+客队侧池） --")
    print(stats([p for r in rows for p in ((r[3][0], r[5][0]), (r[3][1], r[5][1]))]))
    print("-- B：srct EG vs understat xg（两侧同为含点球，对照组） --")
    print(stats([p for r in rows for p in ((r[2][0], r[4][0]), (r[2][1], r[4][1]))]))
    print("-- 抽样 10 场（sid 联赛 | srct EG/NP 主队侧 | under xg/npxg 主队侧） --")
    for r in rows[:: max(1, len(rows) // 10)][:10]:
        print(f"  {r[0]} {r[1]} srct EG={r[2][0]:.2f} NP={r[3][0]:.2f} | "
              f"under xg={r[4][0]:.2f} npxg={r[5][0]:.2f}")


def main() -> None:
    con = connect()
    try:
        q1_penalty_attribute(con)
        q2_coverage(con)
        q3_understat_consistency(con)
    finally:
        con.close()


if __name__ == "__main__":
    main()
