#!/usr/bin/env python3
"""票 10 特征面①装配+派生+覆盖账（Seam 3 研究脚本，不进生产测试）。

数据面（全只读）：
- corpus duckdb（~/goalx-data/duckdb/corpus.duckdb，env GOALX_CORPUS 可覆写）：
  gold match_features 视图（身份/赛果/赛季/admin 卫生）+ xg_observation schema
  （③b 审计用）；
- 运行面快照 sqlite（--face，缺省 /tmp/goalx-ro-snapshot.db——只读约定先
  cp 主库，见票面）：understat_matches（① npxG 主口径）+ 表 schema（③b）；
- bronze JC SP 史（~/goalx-data/bronze/jc/sp_history.ndjson.gz）：
  latest-per-matchId → had 末笔三向+末笔时刻+队名+比分（② 锚装配；
  E-01 研究同源口径）。

产物：
- docs/plans/edge-research-20261112/reports/10-feature-surface-1.coverage.json
  （机器账：逐切片×逐窗×逐特征可派生/留空计数 + 配对/锚审计 + ③b 门槛判定）；
- stdout 摘要表（人读报告素材，钉进 reports/10-feature-surface-1.md）。

切片（预注册 §4.3）：英伦合并（英超+英冠+苏超，主）/ E1 英冠 / E0 英超 /
SC0 苏超——逐切片独立派生（体键=队名、联赛域=切片域）。EM 三窗按赛季：
搜索 2016/17–2021/22 / 验证 2022/23–2023/24 / 确认 2024/25–2025/26；
2015/16=热身（不入窗）、2026/27=未入窗。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from goalx_backend.modelling.edge_features import (  # noqa: E402
    NPXG_SOURCE_UNDERSTAT,
    EdgeFace,
    EdgeRow,
    UnderstatRow,
    UniverseFixture,
    build_edge_features,
    pair_understat_npxg,
)

BEIJING = timezone(timedelta(hours=8))
CORPUS_DEFAULT = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
BRONZE_JC_DEFAULT = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"
REPORTS_DIR = HERE.parents[1] / "reports"
CACHE = HERE / "_cache"

ENGLISH_LEAGUES = ("英超", "英冠", "苏超")
SLICES: dict[str, tuple[str, ...]] = {
    "英伦合并": ("英超", "英冠", "苏超"),
    "E1英冠": ("英冠",),
    "E0英超": ("英超",),
    "SC0苏超": ("苏超",),
}
UNDERSTAT_LEAGUE_MAP = {  # understat 联盟码 → 语料中文联赛（data.results 同表）
    "epl": "英超",
    "la_liga": "西甲",
    "serie_a": "意甲",
    "bundesliga": "德甲",
    "ligue_1": "法甲",
}
JC_LEAGUE_MAP = {  # JC leagueAllName → 语料中文联赛（E-01 研究口径转录）
    "英格兰超级联赛": "英超",
    "英格兰冠军联赛": "英冠",
    "苏格兰超级联赛": "苏超",
}
WINDOW_BY_SEASON: dict[str, str] = {
    **{f"{y}-{str(y + 1)[2:]}": "搜索" for y in range(2016, 2022)},
    "2022-23": "验证",
    "2023-24": "验证",
    "2024-25": "确认",
    "2025-26": "确认",
}
FEATURES_2 = ("surprise_diff_hl10", "surprise_diff_hl6", "surprise_diff_hl20", "surprise_diff_season")
FEATURES_3A = (
    "npxg_adj_for_short_diff",
    "npxg_adj_against_short_diff",
    "npxg_adj_for_long_diff",
    "npxg_adj_against_long_diff",
)


@dataclass(frozen=True)
class FixtureLite:
    """universe 场次（gold match_features 投影）。"""

    sid: str
    league: str
    kickoff_ms: int
    day: str
    season: str
    home: str
    away: str
    home_goals: int
    away_goals: int


@dataclass(frozen=True)
class JcAnchor:
    """一场 JC had SP 末笔锚（配对候选）。"""

    match_id: str
    league: str
    home: str
    away: str
    day: str
    score: tuple[int, int] | None
    odds: tuple[float, float, float]
    published_ms: int


def bj_ms(naive: datetime | str) -> int:
    """北京墙钟（datetime/ISO 串）→ epoch ms（与 gold kickoff 同钟面）。"""
    if isinstance(naive, str):
        naive = datetime.fromisoformat(naive)
    return int(naive.replace(tzinfo=BEIJING).timestamp() * 1000)


def load_fixtures(corpus: Path) -> list[FixtureLite]:
    """gold match_features → 英伦三联赛已赛行（admin 卫生入口同 gold_reader）。"""
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        """
        SELECT sid, league, kickoff, season, home, away, home_goals, away_goals
        FROM match_features
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND admin_excluded = false AND league IN ('英超','英冠','苏超')
          AND kickoff IS NOT NULL
        ORDER BY kickoff, sid
        """
    ).fetchall()
    con.close()
    out = []
    for sid, league, kickoff, season, home, away, hg, ag in rows:
        ms = bj_ms(kickoff)
        out.append(
            FixtureLite(
                sid=str(sid),
                league=str(league),
                kickoff_ms=ms,
                day=datetime.fromtimestamp(ms / 1000, tz=BEIJING).strftime("%Y-%m-%d"),
                season=str(season),
                home=str(home).replace(" ", ""),
                away=str(away).replace(" ", ""),
                home_goals=int(hg),
                away_goals=int(ag),
            )
        )
    return out


def load_understat(face: sqlite3.Connection) -> list[UnderstatRow]:
    """运行面快照 understat_matches → ① 配对侧（npxG 双侧齐备行；限英伦
    联赛域=universe——映射面其余联赛与英伦 fixture 联赛键恒不配，过滤使
    覆盖账键 understat_rows_english 名实一致，review 2026-11-13）。"""
    rows = face.execute(
        """
        SELECT league, datetime_utc, goals_home, goals_away, npxg_home, npxg_away
        FROM understat_matches
        WHERE npxg_home IS NOT NULL AND npxg_away IS NOT NULL
          AND goals_home IS NOT NULL AND goals_away IS NOT NULL
          AND is_result = 1
        """
    ).fetchall()
    out = []
    for league, dt, gh, ga, nh, na in rows:
        league_cn = UNDERSTAT_LEAGUE_MAP.get(str(league))
        if league_cn is None or league_cn not in ENGLISH_LEAGUES:
            continue
        out.append(
            UnderstatRow(
                league=league_cn,
                day=str(dt)[:10],  # UTC 日（gold 同法：±1 窗吸收北京/UTC 日差）
                goals_home=int(gh),
                goals_away=int(ga),
                npxg_home=float(nh),
                npxg_away=float(na),
            )
        )
    return out


def load_jc_bronze(bronze: Path) -> list[JcAnchor]:
    """bronze sp_history → 英伦 JC had 末笔锚（latest-per-matchId；缓存 JSON）。"""
    CACHE.mkdir(exist_ok=True)
    cache_file = CACHE / f"jc_anchors_{bronze.stat().st_size}.json"
    if cache_file.exists():
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return [
            JcAnchor(
                match_id=r["match_id"],
                league=r["league"],
                home=r["home"],
                away=r["away"],
                day=r["day"],
                score=tuple(r["score"]) if r["score"] else None,
                odds=tuple(r["odds"]),
                published_ms=r["published_ms"],
            )
            for r in raw
        ]
    latest: dict[str, dict[str, Any]] = {}
    # append 序已验证（三轴 review 2026-11-13）：bronze 全量 69,820 sid /
    # 73,914 行——逐 sid 文件序逐记录末笔时刻单调不降、单记录 hadList
    # 内部时间序、末记录末笔=全史最大末笔，三项各 0 违例 → 后行胜出
    # = 最新快照成立（违例才需改按时间戳取末笔）。
    with gzip.open(bronze, "rt") as fh:
        for line in fh:
            rec = json.loads(line)
            payload = rec.get("payload") or {}
            if payload.get("isCancel"):
                continue
            latest[str(rec["sid"])] = payload  # append-only 后行胜出
    anchors: list[JcAnchor] = []
    for match_id, payload in latest.items():
        oh = payload.get("oddsHistory") or {}
        league = JC_LEAGUE_MAP.get(str(oh.get("leagueAllName") or ""))
        had = oh.get("hadList") or []
        if league is None or not had:
            continue
        close = had[-1]
        try:
            odds = (float(close["h"]), float(close["d"]), float(close["a"]))
            published = datetime.strptime(
                f"{close['updateDate']} {close['updateTime']}", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=BEIJING)
        except (KeyError, TypeError, ValueError):
            continue
        if min(odds) <= 1.0:
            continue
        score = None
        raw_score = payload.get("sectionsNo999")
        if isinstance(raw_score, str) and ":" in raw_score:
            try:
                score = (int(raw_score.split(":")[0]), int(raw_score.split(":")[1]))
            except ValueError:
                score = None
        anchors.append(
            JcAnchor(
                match_id=match_id,
                league=league,
                home=str(oh.get("homeTeamAllName") or "").replace(" ", ""),
                away=str(oh.get("awayTeamAllName") or "").replace(" ", ""),
                day=str(close["updateDate"]),
                score=score,
                odds=odds,
                published_ms=int(published.timestamp() * 1000),
            )
        )
    anchors.sort(key=lambda a: (a.day, a.league, a.home, a.away))
    cache_file.write_text(
        json.dumps(
            [
                {
                    "match_id": a.match_id,
                    "league": a.league,
                    "home": a.home,
                    "away": a.away,
                    "day": a.day,
                    "score": list(a.score) if a.score else None,
                    "odds": list(a.odds),
                    "published_ms": a.published_ms,
                }
                for a in anchors
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return anchors


def _names_agree(a: str, b: str) -> bool:
    """名字一致性（E-01 研究同式：全等或 ≥2 字前缀包含）。"""
    if a == b:
        return True
    return len(a) >= 2 and len(b) >= 2 and (a.startswith(b) or b.startswith(a))


def _window_days(day: str) -> list[str]:
    """日期 ±1（北京钟面日差吸收——JC 末笔 updateDate≈停售日）。"""
    anchor = datetime.fromisoformat(day).date()
    return [(anchor + timedelta(days=d)).isoformat() for d in (-1, 0, 1)]


def pair_jc_anchors(
    fixtures: list[FixtureLite], anchors: list[JcAnchor]
) -> tuple[dict[str, JcAnchor], Counter[str]]:
    """
    JC 锚 → sid 配对（corpus_gate v3 名字身份轮思想的 JC 版）。

    JC=全称（布赖顿/伍尔弗汉普顿）、gold=srct 短名（布莱顿/狼队）——
    前缀匹配不可用，名字映射须学得：

    - 轮 A（比分+日±1 唯一）：真 match 必在 gold 全集内且带同比分 →
      窗口内唯一候选即真（无名字先验也可配）；配对副产品=名字票
      （jc 名 ↔ gold 名，双向 ≥2 票入选）。
    - 轮 B（别名+比分+日±1 唯一）：轮 A 歧义残案用学得别名过滤后唯一才配。
    - 轮 C（别名+日±1 唯一，无比分锚）：score 缺席锚的兜底（双侧别名
      ≥2 票才用）。
    """
    by_day: dict[tuple[str, str], list[FixtureLite]] = {}
    for fx in fixtures:
        by_day.setdefault((fx.league, fx.day), []).append(fx)
    used: set[str] = set()
    rounds: Counter[str] = Counter()

    def candidates(anchor: JcAnchor, days: list[str]) -> list[FixtureLite]:
        """(联赛, 日∈days, 比分相等) 的未占用 gold 候选。"""
        if anchor.score is None:
            return []
        return [
            fx
            for day in days
            for fx in by_day.get((anchor.league, day), [])
            if fx.sid not in used and (fx.home_goals, fx.away_goals) == anchor.score
        ]

    votes: Counter[tuple[str, str]] = Counter()  # (jc 名, gold 名) 双向票
    paired: dict[str, JcAnchor] = {}
    pending: list[tuple[JcAnchor, list[FixtureLite]]] = []
    # 轮 A：比分+日±1 唯一即配（真 match 必在候选内——gold=全量场次集）
    for anchor in anchors:
        pool = candidates(anchor, _window_days(anchor.day))
        if len(pool) == 1:
            fx = pool[0]
            used.add(fx.sid)
            paired[fx.sid] = anchor
            rounds["score_day_unique"] += 1
            votes[(anchor.home, fx.home)] += 1
            votes[(anchor.away, fx.away)] += 1
        else:
            pending.append((anchor, pool))
            rounds["ambiguous_or_noscore"] += 1
    # 轮 B：学得别名（≥2 票）过滤歧义池
    aliases: dict[str, set[str]] = {}
    for (jc_name, gold_name), count in votes.items():
        if count >= 2:
            aliases.setdefault(jc_name, set()).add(gold_name)

    def alias_ok(jc_name: str, gold_name: str) -> bool:
        return gold_name in aliases.get(jc_name, set()) or _names_agree(jc_name, gold_name)

    paired_anchor_ids: set[str] = set()
    for anchor, pool in pending:
        if anchor.score is None or not pool:
            continue
        filtered = [
            fx
            for fx in pool
            if alias_ok(anchor.home, fx.home) and alias_ok(anchor.away, fx.away)
        ]
        if len(filtered) == 1:
            used.add(filtered[0].sid)
            paired[filtered[0].sid] = anchor
            paired_anchor_ids.add(anchor.match_id)
            rounds["alias_score"] += 1
    # 轮 C：无比分锚——双侧**学得**别名（≥2 票，不用前缀兜底）+日±1 唯一
    for anchor, _ in pending:
        if anchor.score is not None or anchor.match_id in paired_anchor_ids:
            continue
        days = _window_days(anchor.day)
        pool = [
            fx
            for day in days
            for fx in by_day.get((anchor.league, day), [])
            if fx.sid not in used
            and fx.home in aliases.get(anchor.home, set())
            and fx.away in aliases.get(anchor.away, set())
        ]
        if len(pool) == 1:
            used.add(pool[0].sid)
            paired[pool[0].sid] = anchor
            rounds["alias_noscore"] += 1
    rounds["paired_total"] = len(paired)
    return paired, rounds


def build_rows(
    fixtures: list[FixtureLite],
    npxg_by_sid: dict[str, tuple[float, float]],
    anchors_by_sid: dict[str, JcAnchor],
) -> tuple[list[EdgeRow], Counter[str]]:
    """universe+① npxg+② 锚 → EdgeRow 集（PIT 前置滤：末笔≥kickoff 的锚弃）。"""
    rows: list[EdgeRow] = []
    audit: Counter[str] = Counter()
    for fx in fixtures:
        npxg = npxg_by_sid.get(fx.sid)
        anchor = anchors_by_sid.get(fx.sid)
        sp_kwargs: dict[str, Any] = {}
        if anchor is not None:
            if anchor.published_ms >= fx.kickoff_ms:
                audit["anchor_pit_dropped"] += 1  # 预注册 §2② 严格 PIT
            else:
                sp_kwargs = {
                    "sp_h": anchor.odds[0],
                    "sp_d": anchor.odds[1],
                    "sp_a": anchor.odds[2],
                    "q_published_ms": anchor.published_ms,
                }
        rows.append(
            EdgeRow(
                sid=fx.sid,
                league=fx.league,
                kickoff_ms=fx.kickoff_ms,
                season=fx.season,
                home=fx.home,
                away=fx.away,
                home_goals=fx.home_goals,
                away_goals=fx.away_goals,
                npxg_home=npxg[0] if npxg else None,
                npxg_away=npxg[1] if npxg else None,
                npxg_source=NPXG_SOURCE_UNDERSTAT if npxg else None,
                **sp_kwargs,
            )
        )
    return rows, audit


def derive_slice(
    fixtures: list[FixtureLite],
    npxg_by_sid: dict[str, tuple[float, float]],
    anchors_by_sid: dict[str, JcAnchor],
    leagues: tuple[str, ...],
) -> tuple[dict[str, EdgeFace], Counter[str]]:
    """一个切片联赛域的行集派生（体键=队名，域=切片联赛）。"""
    universe = [fx for fx in fixtures if fx.league in leagues]
    rows, audit = build_rows(universe, npxg_by_sid, anchors_by_sid)
    faces = build_edge_features(sorted(rows, key=lambda r: (r.kickoff_ms, r.sid)))
    audit["universe_rows"] = len(rows)
    return faces, audit


def coverage_account(
    fixtures: list[FixtureLite],
    faces: dict[str, EdgeFace],
    npxg_by_sid: dict[str, tuple[float, float]],
    anchors_by_sid: dict[str, JcAnchor],
) -> dict[str, Any]:
    """逐窗×逐特征可派生/留空/置零计数（判读前置件；口径=锚备/样本计数，
    不以数值 0.0 冒充置零——真 0 差与退回①在计数层可分）。"""
    by_window: dict[str, dict[str, Any]] = {}
    for window in ("搜索", "验证", "确认", "热身2015-16", "未入窗2026-27"):
        by_window[window] = {"n": 0, "anchored": 0, "npxg_paired": 0, "features": {}}
    for fx in fixtures:
        face = faces.get(fx.sid)
        if face is None:
            continue
        window = WINDOW_BY_SEASON.get(
            fx.season,
            "热身2015-16" if fx.season == "2015-16" else "未入窗2026-27",
        )
        bucket = by_window[window]
        bucket["n"] += 1
        if fx.sid in anchors_by_sid:
            bucket["anchored"] += 1
        if fx.sid in npxg_by_sid:
            bucket["npxg_paired"] += 1
        decay_ok = (
            face.surprise_anchored_home >= 3 and face.surprise_anchored_away >= 3
        )
        season_ok = face.surprise_season_home >= 6 and face.surprise_season_away >= 6
        for name in FEATURES_2:
            entry = bucket["features"].setdefault(name, {"derivable": 0, "zero_fallback": 0})
            ok = decay_ok if name != "surprise_diff_season" else season_ok
            entry["derivable" if ok else "zero_fallback"] += 1
        short_ok = face.adj_samples_home > 0 and face.adj_samples_away > 0
        long_ok = face.adj_season_home >= 6 and face.adj_season_away >= 6
        for name in FEATURES_3A:
            is_long = "long" in name
            if is_long:
                entry = bucket["features"].setdefault(
                    name, {"derivable": 0, "blank": 0, "zero_fallback": 0}
                )
                if not short_ok:
                    entry["blank"] += 1
                elif long_ok:
                    entry["derivable"] += 1
                else:
                    entry["zero_fallback"] += 1
            else:
                entry = bucket["features"].setdefault(name, {"derivable": 0, "blank": 0})
                entry["derivable" if short_ok else "blank"] += 1
    return by_window


def audit_nonpenalty_goals(corpus: Path, face: sqlite3.Connection) -> dict[str, Any]:
    """③b 机械审计：库内非点球进球直读列扫描（≥70% 门槛判定）。"""
    sources: dict[str, list[str]] = {}
    sources["understat_matches"] = [
        r[1] for r in face.execute("PRAGMA table_info(understat_matches)").fetchall()
    ]
    con = duckdb.connect(str(corpus), read_only=True)
    sources["xg_observation"] = [r[0] for r in con.execute("DESCRIBE xg_observation").fetchall()]
    sources["match_features"] = [r[0] for r in con.execute("DESCRIBE match_features").fetchall()]
    con.close()
    pattern = re.compile(r"penalt|np_goal|npg|goals_np", re.IGNORECASE)
    hits = {
        src: [c for c in cols if pattern.search(c)] for src, cols in sources.items()
    }
    direct_columns = {src: cols for src, cols in hits.items() if cols}
    # 机械门槛：无可直读列 → 可派生覆盖率=0%（绝不以总进球硬减，User Story 15）
    derivable_rate = 0.0 if not direct_columns else None
    threshold_met = derivable_rate is not None and derivable_rate >= 0.70
    return {
        "scanned_sources": sources,
        "pattern": r"penalt|np_goal|npg|goals_np",
        "direct_column_hits": direct_columns,
        "derivable_rate": derivable_rate,
        "threshold_70pct": threshold_met,
        "verdict": "规格注册不判读（数据面前置未满足）" if not threshold_met else "进读数族",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--face", default="/tmp/goalx-ro-snapshot.db", help="运行面快照 sqlite")
    parser.add_argument("--corpus", default=os.environ.get("GOALX_CORPUS", str(CORPUS_DEFAULT)))
    parser.add_argument("--bronze", default=str(BRONZE_JC_DEFAULT))
    args = parser.parse_args()
    corpus = Path(args.corpus)

    fixtures = load_fixtures(corpus)
    face = sqlite3.connect(f"file:{args.face}?mode=ro", uri=True)
    face.row_factory = sqlite3.Row
    understat_rows = load_understat(face)
    paired_npxg = pair_understat_npxg(
        [UniverseFixture(f.sid, f.league, f.day, f.home_goals, f.away_goals) for f in fixtures],
        understat_rows,
    )
    anchors = load_jc_bronze(Path(args.bronze))
    anchors_by_sid, pair_rounds = pair_jc_anchors(fixtures, anchors)

    epl_fixtures = [f for f in fixtures if f.league == "英超"]
    account: dict[str, Any] = {
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "universe": {
            "rows": len(fixtures),
            "by_league": dict(Counter(f.league for f in fixtures)),
        },
        "npxg_pairing": {
            "understat_rows_english": len(understat_rows),
            "paired_sids": len(paired_npxg),
            "epl_fixture_rows": len(epl_fixtures),
            "pair_rate_vs_epl": round(len(paired_npxg) / max(len(epl_fixtures), 1), 4),
        },
        "jc_anchor_pairing": {
            "bronze_anchors_english": len(anchors),
            "paired_sids": len(anchors_by_sid),
            "rounds": dict(pair_rounds),
        },
        "slices": {},
        "nonpenalty_audit": audit_nonpenalty_goals(corpus, face),
    }
    for name, leagues in SLICES.items():
        faces, audit = derive_slice(fixtures, paired_npxg, anchors_by_sid, leagues)
        account["slices"][name] = {
            "audit": dict(audit),
            "windows": coverage_account(
                [f for f in fixtures if f.league in leagues], faces, paired_npxg, anchors_by_sid
            ),
        }
        # 切片进入判读门槛（§4.3）：搜索窗 JC SP 末笔齐备+赛果在库 ≥200 场
        search = account["slices"][name]["windows"]["搜索"]
        account["slices"][name]["entry_threshold_200"] = {
            "search_window_anchored": search["anchored"],
            "met": search["anchored"] >= 200,
        }
    face.close()

    REPORTS_DIR.mkdir(exist_ok=True)
    out = REPORTS_DIR / "10-feature-surface-1.coverage.json"
    out.write_text(json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"coverage JSON → {out}")
    print(json.dumps(account["npxg_pairing"], ensure_ascii=False))
    print(json.dumps(account["jc_anchor_pairing"], ensure_ascii=False))
    print(json.dumps(account["nonpenalty_audit"]["direct_column_hits"], ensure_ascii=False))
    print(json.dumps(account["nonpenalty_audit"]["verdict"], ensure_ascii=False))
    for name, entry in account["slices"].items():
        print(f"--- {name} ---")
        for window, bucket in entry["windows"].items():
            feats = {
                k.split("diff")[-1] or k: v
                for k, v in bucket["features"].items()
            }
            print(
                f"{window}: n={bucket['n']} anchored={bucket['anchored']} "
                f"npxg={bucket['npxg_paired']} feats={json.dumps(feats, ensure_ascii=False)}"
            )
        print(f"entry_threshold_200: {entry['entry_threshold_200']}")


if __name__ == "__main__":
    main()
