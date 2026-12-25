"""
研究目录的逐项处置读口（quant-data-repair 票 02 第三批）。

两个只读读口，都只吃研究库面 + 源T 日页目录（DuckDB ``day_catalog`` 关系）：

- :func:`catalog_dispositions`：目录里每个**非 strict** 官方 ID 一行处置——现状、
  证据状态（候选、源T 该赛事窗内有没有行）、处置类别与待核原因。证据都来自
  官方 ID 自己的名字与末次变价日、源T 日页自己登记的行，以及 v10 的登记表
  (:data:`jc_srct_identity.JC_LEAGUE_FAMILIES`)；不取任何链导入的赔率/别名/
  比分来给候选背书——比分只用来标候选与官方终态是否一致。
- :func:`phase_review`：15 项赛事里源T 标签与竞彩标签字面不同的 strict 链逐场
  列两侧证据（阶段归属复核），判「归属范围内阶段 / 范围外 / 仍待裁」。

SQL 归本包（ADR-0008）。不写库、不写语料。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

import duckdb

from goalx_backend.data import jc_srct_identity as jsi
from goalx_backend.data.leagues import scope_label_of
from goalx_backend.data.srct_identity import canonical_zh_name

DuckCon = duckdb.DuckDBPyConnection

# ---- 处置类别 ----
#: v10 落链/转 strict（登记表内的跨标签链，或阶段族探针的唯一候选）
DISP_RESOLVED_BY_V10 = "resolved_by_v10"
#: 已链但非 strict：独立赛果与链不符或未开奖——待核后再定严格资格
DISP_LINKED_CANDIDATE = "linked_candidate_pending"
#: 已链但非 strict：兜底候选开球日距末次变价 >1 天（v9/v10 都不落链）
DISP_EPOCH_CONFLICT = "epoch_conflict"
#: 官方终态=无效/取消，且源T 找不到同对阵的行——保留结算语义，不追链
DISP_VOID = "void_or_cancelled"
#: 队名在扩查窗（前 7 后 14 天）内源T 目标赛事下找不到对阵齐的行——真缺源，转票 05
DISP_SOURCE_MISSING = "source_missing"
#: 同赛事（或登记表内阶段）有单侧名字对得上的行——另一侧队名别名待补（附建议对）
DISP_ALIAS_NEEDED = "alias_needed"
#: 同赛事解析窗内多个候选——待裁
DISP_MULTI = "multi_candidate"
#: 人工裁决撤回链（cause=adjudication_withdrawn），维持
DISP_WITHDRAWN = "withdrawn_kept"
#: 候选只在登记表外的赛事标签下（真跨赛事或泛标签）——v10 待裁
DISP_CROSS_LABEL = "cross_label_unverified"
#: 唯一候选在解析窗外的扩查窗内——改期/日期偏移待核
DISP_WIDER_WINDOW = "wider_window_candidate"
#: 末次变价在待源窗内——源侧日页还不可能到，待收编
DISP_AWAITING_SOURCE = "awaiting_source"
DISP_OTHER = "other"
DISPOSITIONS: tuple[str, ...] = (
    DISP_RESOLVED_BY_V10,
    DISP_LINKED_CANDIDATE,
    DISP_EPOCH_CONFLICT,
    DISP_VOID,
    DISP_SOURCE_MISSING,
    DISP_ALIAS_NEEDED,
    DISP_MULTI,
    DISP_WITHDRAWN,
    DISP_CROSS_LABEL,
    DISP_WIDER_WINDOW,
    DISP_AWAITING_SOURCE,
    DISP_OTHER,
)

#: 阶段复核判定
#: 归属范围内阶段：源T 标签是该赛事登记的阶段/变体（词表或赛事族登记表）
PHASE_IN_SCOPE = "stage_in_scope"
#: 范围外：源T 标签属范围外赛事，又不是该赛事登记的阶段
PHASE_OUT_OF_SCOPE = "stage_out_of_scope"
#: 仍待裁：两侧都是范围内赛事却不是同一赛事，或 stage 与登记不符
PHASE_PENDING = "phase_pending"
PHASE_VERDICTS: tuple[str, ...] = (PHASE_IN_SCOPE, PHASE_OUT_OF_SCOPE, PHASE_PENDING)

#: 扩查窗（天）：末次变价日之前 / 之后——与 2026-11-28 普查同窗（改期与深夜场）
WIDER_BEFORE_DAYS = 7
WIDER_AFTER_DAYS = 14

#: 竞彩侧 15 项赛事名（官方 ID 的联赛缩写；欧冠/欧罗巴是竞彩上架名）
CORE15_JC_LEAGUES: frozenset[str] = frozenset(
    (
        "英超",
        "西甲",
        "德甲",
        "意甲",
        "法甲",
        "英冠",
        "荷甲",
        "葡超",
        "土超",
        "比甲",
        "苏超",
        "瑞超",
        "挪超",
        "欧冠",
        "欧罗巴",
    )
)

#: 词表（JC_LEAGUE_TO_CATALOG）登记的阶段标签在日页里的 stage 列取值
_VOCAB_STAGES: tuple[str, ...] = ("league",)


@dataclass(frozen=True)
class SourceCandidate:
    """源T 日页里一行候选（按队名在扩查窗内找到）。"""

    sid: str
    league: str
    kickoff: str | None
    home: str
    away: str
    home_goals: int | None
    away_goals: int | None
    stage: str | None
    drift_days: int | None  # 开球日 − 末次变价日；开球缺行=None
    swapped: bool  # 源T 主客与竞彩互倒
    same_direction: bool  # 竞彩两队名都对上（False=只对上一侧）
    name_diff: list[str]  # 靠别名或去场地标记才对上的位置（home/away）

    @property
    def in_window(self) -> bool:
        """位移在解析窗口 [0, 7] 内且带开球日。"""
        return (
            self.drift_days is not None
            and 0 <= self.drift_days <= jsi.WINDOW_MAX_DRIFT_DAYS
        )

    @property
    def in_probe_epoch(self) -> bool:
        """位移在阶段族探针/兜底的开球纪元内（[0, 1] 天）且带开球日。"""
        return (
            self.drift_days is not None
            and 0 <= self.drift_days <= jsi.REVERSED_PROBE_MAX_DRIFT_DAYS
        )


@dataclass
class Disposition:
    """一个非 strict 官方 ID 的处置行（JSONL 一行）。"""

    jc_match_id: str
    category: str
    pending_reason: str
    status: str | None
    cause: str | None
    strict: int | None
    sid: str | None
    method: str | None
    league_jc: str
    league_targets: list[str]
    home_jc: str
    away_jc: str
    last_change_date: str
    season: str
    score_check: str | None
    kickoff_date: str | None
    official: dict[str, Any] | None  # 官方终态（无效/取消/是否开奖/比分串）
    v10: dict[str, Any]  # v10 判定重放：门的结论与 strict 预计
    candidates: list[dict[str, Any]]  # 扩查窗内按队名找到的源T 行
    league_window: dict[str, Any]  # 源T 该赛事（含登记阶段）在解析窗内有没有行
    suggestions: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """JSON 形（CLI 落盘）。"""
        return asdict(self)


@dataclass
class PhaseReview:
    """一条阶段归属复核行（strict 链、两侧标签字面不同）。"""

    jc_match_id: str
    sid: str
    verdict: str
    relation: str
    league_jc: str
    league_srct: str
    stage: str | None
    last_change_date: str
    kickoff: str | None
    drift_days: int | None
    score_check: str | None
    jc_score: str | None
    srct_score: str | None
    orientation_swap: bool
    season: str
    note: str

    def as_dict(self) -> dict[str, Any]:
        """JSON 形（CLI 落盘）。"""
        return asdict(self)


def disposition_counts(rows: Sequence[Disposition]) -> dict[str, int]:
    """处置类别计数（全部类别恒在，便于前后对比）。"""
    counts = dict.fromkeys(DISPOSITIONS, 0)
    for row in rows:
        counts[row.category] += 1
    return counts


def phase_review_counts(rows: Sequence[PhaseReview]) -> dict[str, Any]:
    """阶段复核计数：按判定、按 (竞彩标签, 源T 标签, 关系)。"""
    by_verdict: dict[str, int] = dict.fromkeys(PHASE_VERDICTS, 0)
    by_pair: dict[tuple[str, str, str], int] = {}
    for row in rows:
        by_verdict[row.verdict] += 1
        key = (row.league_jc, row.league_srct, row.relation)
        by_pair[key] = by_pair.get(key, 0) + 1
    return {
        "rows": len(rows),
        "distinct_sids": len({row.sid for row in rows}),
        "by_verdict": by_verdict,
        "by_pair": [
            {"league_jc": k[0], "league_srct": k[1], "relation": k[2], "n": n}
            for k, n in sorted(by_pair.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }


# ---------------------------------------------------------------------------
# 源T 侧证据（DuckDB，各一次联查）


def _sql_literal(value: object) -> str:
    text = str(value)
    return "'" + text.replace("'", "''") + "'"


def _plain(name: str) -> str:
    return canonical_zh_name(name.strip())


def _stage_or_none(stage: object) -> str | None:
    return stage if isinstance(stage, str) and stage else None


def _score_pair(score: str | None) -> tuple[int, int] | None:
    if not score or ":" not in score:
        return None
    left, _, right = score.partition(":")
    if left.strip().isdigit() and right.strip().isdigit():
        return int(left), int(right)
    return None


def score_agrees(candidate: SourceCandidate, jc_score: str | None) -> bool | None:
    """官方结算比分与候选行在候选方向下是否一致；任一侧无比分=None。"""
    pair = _score_pair(jc_score)
    if pair is None or candidate.home_goals is None or candidate.away_goals is None:
        return None
    goals = (
        (candidate.away_goals, candidate.home_goals)
        if candidate.swapped
        else (candidate.home_goals, candidate.away_goals)
    )
    return goals == pair


_PLAIN = (
    "regexp_replace(replace(replace(trim({col}),'（','('),'）',')'),'[(]中[)]$', '')"
)


def _source_rows(
    duck_con: DuckCon,
    keys: Sequence[tuple[str, str, str, str]],
    aliases: Mapping[str, set[str]],
) -> dict[str, list[SourceCandidate]]:
    """
    每个官方 ID 在扩查窗内按队名找到的源T 行（任一侧名字对上即返回）。

    方向与两侧是否都对上在行里标；名字比对剥「(中)」场地标记并展开人工名变体。
    """
    if not keys:
        return {}
    values: list[str] = []
    original: dict[str, tuple[str, str]] = {}
    for jc, home, away, last in keys:
        original[jc] = (home, away)
        for h in (home, *sorted(aliases.get(home, ()))):
            for a in (away, *sorted(aliases.get(away, ()))):
                values.append(
                    f"({_sql_literal(jc)}, {_sql_literal(h)}, {_sql_literal(a)},"
                    + f" {_sql_literal(last)})"
                )
    plain_home = _PLAIN.format(col="home")
    plain_away = _PLAIN.format(col="away")
    values_sql = ", ".join(values)
    rows = duck_con.execute(
        f"""
        WITH keys(jc, home, away, last) AS (VALUES {values_sql}),
        c AS (
            SELECT sid, league, kickoff, home, away, home_goals, away_goals,
                   stage, day, {plain_home} AS h, {plain_away} AS a
            FROM day_catalog
        )
        SELECT k.jc, k.home, k.away, c.sid, c.league, c.kickoff, c.home, c.away,
               c.home_goals, c.away_goals, c.stage,
               date_diff('day', CAST(k.last AS DATE), CAST(c.kickoff AS DATE))
        FROM keys k JOIN c
          ON (c.h = k.home OR c.h = k.away OR c.a = k.home OR c.a = k.away)
         AND date_diff('day', CAST(k.last AS DATE),
                       coalesce(CAST(c.kickoff AS DATE), CAST(c.day AS DATE)))
             BETWEEN {-WIDER_BEFORE_DAYS} AND {WIDER_AFTER_DAYS}
        """  # noqa: S608
    ).fetchall()
    out: dict[str, dict[str, SourceCandidate]] = {}
    for (
        jc,
        k_home,
        k_away,
        sid,
        league,
        kickoff,
        home,
        away,
        hg,
        ag,
        stage,
        drift,
    ) in rows:
        jc_home, jc_away = original[str(jc)]
        h, a = _plain(str(home)), _plain(str(away))
        # 方向按**命中的键名**定（键名=竞彩名或其人工别名），名字差异另对原名标
        swapped = (a, h) == (k_home, k_away)
        same_direction = swapped or (h, a) == (k_home, k_away)
        src_home, src_away = (a, h) if swapped else (h, a)
        name_diff = [
            side
            for side, src_name, jc_name in (
                ("home", src_home, jc_home),
                ("away", src_away, jc_away),
            )
            if src_name != jc_name
        ]
        out.setdefault(str(jc), {})[str(sid)] = SourceCandidate(
            sid=str(sid),
            league=str(league),
            kickoff=kickoff.isoformat() if kickoff is not None else None,
            home=str(home),
            away=str(away),
            home_goals=None if hg is None else int(hg),
            away_goals=None if ag is None else int(ag),
            stage=_stage_or_none(stage),
            drift_days=None if kickoff is None or drift is None else int(drift),
            swapped=swapped,
            same_direction=same_direction,
            name_diff=name_diff,
        )
    return {jc: list(found.values()) for jc, found in out.items()}


def _league_window_rows(
    duck_con: DuckCon, keys: Sequence[tuple[str, str, str]]
) -> dict[str, dict[str, Any]]:
    """
    每个官方 ID 的赛事标签在解析窗内有没有源T 行。

    标签含登记表内的阶段标签；窗=[last, last+7]；返回行数、按标签计数与日期。
    """
    if not keys:
        return {}
    values = ", ".join(
        f"({_sql_literal(jc)}, {_sql_literal(league)}, {_sql_literal(last)})"
        for jc, league, last in keys
    )
    rows = duck_con.execute(
        f"""
        WITH keys(jc, league, last) AS (VALUES {values})
        SELECT k.jc, c.league,
               coalesce(CAST(c.kickoff AS DATE), CAST(c.day AS DATE)) AS d, count(*)
        FROM keys k JOIN day_catalog c ON c.league = k.league
         AND coalesce(CAST(c.kickoff AS DATE), CAST(c.day AS DATE))
             BETWEEN CAST(k.last AS DATE) AND CAST(k.last AS DATE) + INTERVAL 7 DAY
        GROUP BY 1, 2, 3
        """  # noqa: S608
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for jc, league, day, count in rows:
        bucket = out.setdefault(str(jc), {"rows": 0, "by_league": {}, "days": set()})
        bucket["rows"] += int(count)
        bucket["by_league"][str(league)] = bucket["by_league"].get(
            str(league), 0
        ) + int(count)
        bucket["days"].add(str(day))
    for bucket in out.values():
        bucket["days"] = sorted(bucket["days"])
        bucket["by_league"] = dict(sorted(bucket["by_league"].items()))
    return out


def _stage_by_sid(duck_con: DuckCon, sids: Sequence[str]) -> dict[str, str | None]:
    if not sids:
        return {}
    values = ", ".join(_sql_literal(sid) for sid in sids)
    rows = duck_con.execute(
        f"SELECT sid, any_value(stage) FROM day_catalog WHERE sid IN ({values})"  # noqa: S608
        + " GROUP BY 1"
    ).fetchall()
    return {str(sid): _stage_or_none(stage) for sid, stage in rows}


def _source_by_sid(
    duck_con: DuckCon | None, sids: Sequence[str]
) -> dict[str, tuple[str, str | None, int | None, int | None, str | None]]:
    """Sid → (联赛标签, 开球, 主队进球, 客队进球, stage)。"""
    if not sids or duck_con is None:
        return {}
    values = ", ".join(_sql_literal(sid) for sid in sids)
    rows = duck_con.execute(
        "SELECT sid, league, kickoff, home_goals, away_goals, stage FROM day_catalog"  # noqa: S608
        + f" WHERE sid IN ({values})"
    ).fetchall()
    return {
        str(sid): (
            str(league),
            kickoff.isoformat() if kickoff is not None else None,
            None if hg is None else int(hg),
            None if ag is None else int(ag),
            _stage_or_none(stage),
        )
        for sid, league, kickoff, hg, ag, stage in rows
    }


# ---------------------------------------------------------------------------
# 非 strict 官方 ID 的处置


def _official_state(
    match_id: str, finals: Mapping[str, jsi.OfficialFinal] | None
) -> dict[str, Any] | None:
    final = (finals or {}).get(match_id)
    if final is None:
        return None
    scored = final.home_goals is not None and final.away_goals is not None
    return {
        "status": final.status,
        "settled": final.settled,
        "void": final.void,
        "score": f"{final.home_goals}:{final.away_goals}" if scored else final.status,
    }


def _drift(last_change: object, kickoff: object) -> int | None:
    if not kickoff or not last_change:
        return None
    return (
        date.fromisoformat(str(kickoff)[:10])
        - date.fromisoformat(str(last_change)[:10])
    ).days


def _recent(last_change: object, as_of_day: date) -> bool:
    return date.fromisoformat(str(last_change)) > as_of_day - timedelta(
        days=jsi.PENDING_SOURCE_DAYS
    )


def _v10_of_linked(
    row: sqlite3.Row, meta: Mapping[str, Any], stage: str | None
) -> dict[str, Any]:
    """已链行的 v10 判定重放：跨标签门的结论与 strict 预计（不重跑解析器）。"""
    target = jsi.UniverseMatch(
        sid=str(row["sid"]),
        league=str(row["league_srct"]),
        home=str(row["home_srct"] or ""),
        away=str(row["away_srct"] or ""),
        season=str(row["season"]),
        kickoff_day=row["kickoff_date"],
        home_goals=None,
        away_goals=None,
        stage=stage,
    )
    verified, relation = jsi.cross_label_verified(str(row["league_jc"]), target)
    family_ok = verified and relation != "same_label"
    strict = jsi.strict_flag(
        row["tier"],
        row["score_check"],
        league_free=bool(meta.get("league_free")),
        alias_matched=bool(meta.get("alias_matched")),
        reversed_neutral=bool(meta.get(jsi.META_REVERSED_NEUTRAL)),
        family_probe=bool(meta.get(jsi.META_STAGE_FAMILY)),
        league_family_ok=family_ok,
    )
    return {
        "cross_label": relation != "same_label",
        "family_verified": verified,
        "family_relation": relation if family_ok else None,
        "family_reason": None if verified or relation == "same_label" else relation,
        "strict": strict,
    }


def _classify_linked(
    row: sqlite3.Row, meta: Mapping[str, Any], v10: Mapping[str, Any]
) -> tuple[str, str]:
    if v10["cross_label"] and not v10["family_verified"]:
        return (
            DISP_CROSS_LABEL,
            "已链但 (竞彩标签, 源T 标签) 对不在赛事族登记表（或 stage 不符）："
            + "v10 降为 ambiguous + cross_label_unverified，待核赛事归属",
        )
    if meta.get("league_free") and (
        (drift := _drift(row["last_change_date"], row["kickoff_date"])) is not None
        and drift > jsi.LEAGUE_FREE_MAX_DRIFT_DAYS
    ):
        return (
            DISP_EPOCH_CONFLICT,
            "兜底候选开球日距末次变价超过 1 天：v9/v10 都不落链"
            + "（league_free_epoch_conflict）",
        )
    if v10["strict"] == 1:
        return (
            DISP_RESOLVED_BY_V10,
            "登记表内的跨标签链：v10 以登记表+阶段证据替代比分作独立佐证，转 strict",
        )
    return (
        DISP_LINKED_CANDIDATE,
        "身份已链、非 strict：独立赛果与链不符或未开奖——待核后再定严格资格",
    )


_NO_V10: dict[str, Any] = {"probe": None, "strict": None}
_VOID_REASON = (
    "官方终态=无效/取消，源T 目标赛事窗内找不到对阵齐的行——保留结算语义，不追链"
)
_AWAITING_REASON = "末次变价在待源窗内：源侧日页尚未到，待收编"
_MISSING_REASON = (
    "扩查窗内源T 目标赛事下找不到对阵齐的行，单侧命中也不在目标赛事——"
    "真缺源或队名全异，转票 05"
)


def _fallback_verdict(
    row: sqlite3.Row, official: Mapping[str, Any] | None, as_of_day: date
) -> tuple[str, str, dict[str, Any]]:
    """没有可用候选时的去向：无效/取消 → 待源窗内 → 真缺源。"""
    if official and official["void"]:
        return DISP_VOID, _VOID_REASON, dict(_NO_V10)
    if _recent(row["last_change_date"], as_of_day):
        return DISP_AWAITING_SOURCE, _AWAITING_REASON, dict(_NO_V10)
    return DISP_SOURCE_MISSING, _MISSING_REASON, dict(_NO_V10)


def _classify_unlinked(
    row: sqlite3.Row,
    official: Mapping[str, Any] | None,
    cands: Sequence[SourceCandidate],
    as_of_day: date,
) -> tuple[str, str, dict[str, Any]]:
    """未链行（miss/ambiguous）的处置类别、待核原因与 v10 判定重放。"""
    if str(row["cause"]) == "adjudication_withdrawn":
        return (
            DISP_WITHDRAWN,
            "人工裁决撤回链（catalog_link withdraw），维持；重议走 force_link",
            dict(_NO_V10),
        )
    league_jc = str(row["league_jc"])
    targets = jsi.league_targets(league_jc)
    families = jsi.JC_LEAGUE_FAMILIES.get(league_jc, {})
    pair_rows = [c for c in cands if c.same_direction]
    same_in = [c for c in pair_rows if c.league in targets and c.in_window]
    fam_in = [c for c in pair_rows if c.league in families and c.in_probe_epoch]
    other = [c for c in pair_rows if c not in same_in and c not in fam_in]
    in_scope_single = [
        c
        for c in cands
        if not c.same_direction and c.league in (*targets, *families) and c.in_window
    ]
    verdict = _verdict_from_candidates(
        same_in, fam_in, other, in_scope_single, official["score"] if official else None
    )
    return verdict or _fallback_verdict(row, official, as_of_day)


def _verdict_from_candidates(
    same_in: Sequence[SourceCandidate],
    fam_in: Sequence[SourceCandidate],
    other: Sequence[SourceCandidate],
    in_scope_single: Sequence[SourceCandidate],
    jc_score: str | None,
) -> tuple[str, str, dict[str, Any]] | None:
    """按候选的形态定类别（没有可用候选=None，交回待源/缺源兜底）。"""
    if len(same_in) > 1:
        return DISP_MULTI, "同赛事解析窗内多个候选——待裁", dict(_NO_V10)
    if len(same_in) == 1:
        if same_in[0].name_diff:
            return (
                DISP_ALIAS_NEEDED,
                "同赛事窗内唯一候选靠人工别名/去场地标记才对上：核别名对"
                + "（jc_srct_manual_variants），补齐后随重建成链",
                dict(_NO_V10),
            )
        return (
            DISP_OTHER,
            "同赛事窗内唯一候选、名字与日期都对得上，面里仍未链——"
            + "核开球缺行/别名腿/后续裁决",
            dict(_NO_V10),
        )
    if len(fam_in) > 1:
        return DISP_MULTI, "登记表内阶段行有多个候选——待裁", dict(_NO_V10)
    if fam_in:
        agrees = score_agrees(fam_in[0], jc_score)
        return (
            DISP_RESOLVED_BY_V10,
            "唯一候选在登记表内的阶段标签下且位移 ≤1 天：v10 阶段族探针成链"
            + (
                "，结算比分相符→strict"
                if agrees
                else "，结算比分未相符/未开奖→非 strict"
            ),
            {"probe": "stage_family", "strict": 1 if agrees else 0},
        )
    return _verdict_out_of_scope(other, in_scope_single)


def _verdict_out_of_scope(
    other: Sequence[SourceCandidate], in_scope_single: Sequence[SourceCandidate]
) -> tuple[str, str, dict[str, Any]] | None:
    """同赛事/登记表内都没有对阵齐的候选：看表外标签与单侧命中。"""
    if other:
        if any(c.in_window for c in other):
            return (
                DISP_CROSS_LABEL,
                "候选只在登记表外的赛事标签下（真跨赛事或竞彩泛标签）："
                + "v10 待裁，核赛事归属后登记入表或 force_link",
                dict(_NO_V10),
            )
        return (
            DISP_WIDER_WINDOW,
            "候选在解析窗外的扩查窗内——改期/日期偏移待核",
            dict(_NO_V10),
        )
    if in_scope_single:
        return (
            DISP_ALIAS_NEEDED,
            "同赛事（或登记表内阶段）窗内只对上一侧队名——另一侧队名别名待补"
            + "（见 suggestions）",
            dict(_NO_V10),
        )
    return None


def _suggestions(
    row: sqlite3.Row, cands: Sequence[SourceCandidate]
) -> list[dict[str, str]]:
    """单侧对得上的候选给出的建议别名对（竞彩名 → 源T 名）。"""
    jc_home, jc_away = str(row["home_jc"]), str(row["away_jc"])
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for c in cands:
        if c.same_direction:
            continue
        src_home = _plain(c.away if c.swapped else c.home)
        src_away = _plain(c.home if c.swapped else c.away)
        # 对上的那一侧定建议：主队名对上=补客队名；客队名对上=补主队名
        pairs = [(jc_away, src_away) if src_home == jc_home else (jc_home, src_home)]
        for jc_name, srct_name in pairs:
            if srct_name != jc_name and (jc_name, srct_name) not in seen:
                seen.add((jc_name, srct_name))
                out.append({"jc_name": jc_name, "srct_name": srct_name, "sid": c.sid})
    return out


def catalog_dispositions(
    rconn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    finals: Mapping[str, jsi.OfficialFinal] | None = None,
    as_of: str | None = None,
) -> list[Disposition]:
    """
    非 strict 官方 ID 的逐项处置（只读）：每个 ID 一行，按 jc_match_id 定序。

    ``duck_con`` 须有 ``day_catalog`` 关系（None=不出源T 侧证据，类别按「无候选」
    走，待核原因照写）；``finals``=竞彩官方终态（:func:`jc_srct_identity.official_finals`，
    缺省不判无效/取消、也不出结算比分核对）；``as_of``=待源窗的基准日（缺省取
    面的最近构建日）。
    """
    rows = rconn.execute(
        """
        SELECT jc_match_id, sid, league_jc, league_srct, season, home_jc, away_jc,
               home_srct, away_srct, last_change_date, kickoff_date, method, tier,
               status, cause, score_check, strict, meta, built_at
        FROM jc_srct_catalog
        WHERE NOT (status = 'linked' AND strict = 1)
        ORDER BY jc_match_id
    """
    ).fetchall()
    if not rows:
        return []
    as_of_day = date.fromisoformat(
        (as_of or str(max(str(row["built_at"]) for row in rows)))[:10]
    )
    source = (
        _source_rows(
            duck_con,
            [
                (
                    str(row["jc_match_id"]),
                    str(row["home_jc"]),
                    str(row["away_jc"]),
                    str(row["last_change_date"]),
                )
                for row in rows
            ],
            jsi.load_manual_variants(rconn),
        )
        if duck_con is not None
        else {}
    )
    league_window = (
        _league_window_rows(
            duck_con,
            [
                (str(row["jc_match_id"]), label, str(row["last_change_date"]))
                for row in rows
                for label in (
                    *jsi.league_targets(str(row["league_jc"])),
                    *jsi.JC_LEAGUE_FAMILIES.get(str(row["league_jc"]), {}),
                )
            ],
        )
        if duck_con is not None
        else {}
    )
    stages = (
        _stage_by_sid(duck_con, [str(row["sid"]) for row in rows if row["sid"]])
        if duck_con is not None
        else {}
    )
    out: list[Disposition] = []
    for row in rows:
        meta = json.loads(str(row["meta"]) or "{}")
        official = _official_state(str(row["jc_match_id"]), finals)
        cands = source.get(str(row["jc_match_id"]), [])
        if row["status"] == jsi.STATUS_LINKED and row["sid"]:
            v10 = _v10_of_linked(row, meta, stages.get(str(row["sid"])))
            category, reason = _classify_linked(row, meta, v10)
        else:
            category, reason, v10 = _classify_unlinked(row, official, cands, as_of_day)
        jc_score = official["score"] if official else None
        out.append(
            Disposition(
                jc_match_id=str(row["jc_match_id"]),
                category=category,
                pending_reason=reason,
                status=row["status"],
                cause=row["cause"],
                strict=row["strict"],
                sid=None if row["sid"] is None else str(row["sid"]),
                method=row["method"],
                league_jc=str(row["league_jc"]),
                league_targets=list(jsi.league_targets(str(row["league_jc"]))),
                home_jc=str(row["home_jc"]),
                away_jc=str(row["away_jc"]),
                last_change_date=str(row["last_change_date"]),
                season=str(row["season"]),
                score_check=row["score_check"],
                kickoff_date=row["kickoff_date"],
                official=official,
                v10=v10,
                candidates=[
                    {**asdict(c), "score_agrees": score_agrees(c, jc_score)}
                    for c in cands
                ],
                league_window=league_window.get(
                    str(row["jc_match_id"]),
                    {"rows": 0, "by_league": {}, "days": []},
                ),
                suggestions=_suggestions(row, cands),
            )
        )
    return out


# ---------------------------------------------------------------------------
# 阶段归属复核（strict 链、两侧标签字面不同）


def phase_review(
    rconn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    finals: Mapping[str, jsi.OfficialFinal] | None = None,
    jc_ids: Sequence[str] | None = None,
) -> list[PhaseReview]:
    """
    15 项赛事里源T 标签与竞彩标签字面不同的 strict 链逐场复核（只读）。

    每行带两侧证据：竞彩标签、源T 日页的联赛标签与 stage 列、开球与位移、
    两侧比分；判定——``stage_in_scope``：源T 标签是该赛事登记的阶段/变体（词表
    或赛事族登记表）且 stage 相符；``stage_out_of_scope``：源T 标签属范围外
    赛事、又不是该赛事登记的阶段；``phase_pending``：两侧都是范围内赛事却不是
    同一赛事，或 stage 与登记不符。``jc_ids`` 给了只复核这些官方 ID。
    """
    rows = rconn.execute(
        """
        SELECT jc_match_id, sid, league_jc, league_srct, season, last_change_date,
               kickoff_date, score_check, meta
        FROM jc_srct_catalog
        WHERE status = 'linked' AND strict = 1 AND sid IS NOT NULL
        ORDER BY jc_match_id
    """
    ).fetchall()
    wanted = None if jc_ids is None else set(jc_ids)
    members = [
        row
        for row in rows
        if str(row["league_jc"]) in CORE15_JC_LEAGUES
        and str(row["league_srct"]) != str(row["league_jc"])
        and (wanted is None or str(row["jc_match_id"]) in wanted)
    ]
    if not members:
        return []
    source = _source_by_sid(duck_con, sorted({str(row["sid"]) for row in members}))
    out: list[PhaseReview] = []
    for row in members:
        league_jc, league_srct = str(row["league_jc"]), str(row["league_srct"])
        meta = json.loads(str(row["meta"]) or "{}")
        sid = str(row["sid"])
        _league, kickoff, hg, ag, stage = source.get(
            sid, (league_srct, row["kickoff_date"], None, None, None)
        )
        family = jsi.league_family(league_jc, league_srct)
        relation = (
            family.relation
            if family is not None
            else ("vocab" if league_srct in jsi.league_targets(league_jc) else "")
        )
        stages_ok = stage is None or stage in (
            family.stages if family is not None else _VOCAB_STAGES
        )
        final = (finals or {}).get(str(row["jc_match_id"]))
        jc_score = (
            f"{final.home_goals}:{final.away_goals}"
            if final is not None
            and final.home_goals is not None
            and final.away_goals is not None
            else (final.status if final is not None else None)
        )
        if relation and stages_ok:
            verdict = PHASE_IN_SCOPE
            note = "源T 标签是该赛事登记的阶段/变体，stage 相符——归正赛赛事"
        elif scope_label_of(league_srct) is not None:
            verdict = PHASE_PENDING
            note = (
                "两侧都是范围内赛事却不是同一赛事"
                + ("（或 stage 与登记不符）" if relation else "")
                + "——仍待裁"
            )
        else:
            verdict = PHASE_OUT_OF_SCOPE
            note = "源T 标签属范围外赛事，又不是该赛事登记的阶段——范围外"
        out.append(
            PhaseReview(
                jc_match_id=str(row["jc_match_id"]),
                sid=sid,
                verdict=verdict,
                relation=relation,
                league_jc=league_jc,
                league_srct=league_srct,
                stage=stage,
                last_change_date=str(row["last_change_date"]),
                kickoff=kickoff,
                drift_days=_drift(row["last_change_date"], kickoff),
                score_check=row["score_check"],
                jc_score=jc_score,
                srct_score=f"{hg}:{ag}" if hg is not None and ag is not None else None,
                orientation_swap=bool(meta.get("orientation_swap")),
                season=str(row["season"]),
                note=note,
            )
        )
    return out


__all__ = [
    "CORE15_JC_LEAGUES",
    "DISPOSITIONS",
    "DISP_ALIAS_NEEDED",
    "DISP_AWAITING_SOURCE",
    "DISP_CROSS_LABEL",
    "DISP_EPOCH_CONFLICT",
    "DISP_LINKED_CANDIDATE",
    "DISP_MULTI",
    "DISP_OTHER",
    "DISP_RESOLVED_BY_V10",
    "DISP_SOURCE_MISSING",
    "DISP_VOID",
    "DISP_WIDER_WINDOW",
    "DISP_WITHDRAWN",
    "PHASE_IN_SCOPE",
    "PHASE_OUT_OF_SCOPE",
    "PHASE_PENDING",
    "PHASE_VERDICTS",
    "Disposition",
    "PhaseReview",
    "SourceCandidate",
    "catalog_dispositions",
    "disposition_counts",
    "phase_review",
    "phase_review_counts",
    "score_agrees",
]
