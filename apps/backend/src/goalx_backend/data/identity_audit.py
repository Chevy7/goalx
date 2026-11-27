"""
存量身份复核（srct-identity-followup 批 1）。

运行面 ``source_match_links`` 的方法名无法证明旧链从未走过候选自证路径
（单侧候选产别名 → 下一轮升 ``primary_key``；同 sid 派生的源T 赛果给自身
佐证）。本模块按**证据**逐链复核并出报告：

- 重解析只用字面名与**可信别名**（编排层注入的人工裁决行）：字面双侧
  同向=``names``；经人工别名双侧=``manual_alias``；仅单侧/无解/另指=
  旧链依赖来源不可证的自动别名；
- 在售链（sid 尚未进已物化全集）：已物化全集零命中时按 ``sync_fixture_links``
  同款兜底查编排层注入的当期班行（在售窗内 + 开球 ±10min 硬门），命中
  路径同名——在售不等于别名依赖；
- 独立结算佐证 = 非 ``srct`` 的正式赛果或体彩官方完场（按官方 MatchCode
  对齐）× 目标 sid 终场——比分帮助定位冲突，不单独证明身份；
- 判定：``confirmed``（独立双侧证明，保留）/ ``corroborated``（别名依赖
  但独立结算相符——**仍只是候选**，比分可作人工晋升别名的证据）/
  ``disputed``（别名依赖且独立结算不符=隔离候选）/ ``unverified``（别名
  依赖且无比分=暂留待核）。

只读不写：落盘复核走 ``sync_fixture_links(scan_all=True)`` +
``verify_link_evidence``（CLI ``identity-audit --apply``）。非自身
``srct`` 别名逐条出证（使用它的链数与判定分布），供人工裁决后经
``set_manual_alias`` 晋升。SQL 归本包（ADR-0008）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, TypedDict, cast

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping

DuckCon = mapping.DuckCon

VERDICTS = (
    "confirmed",
    "corroborated",
    "disputed",
    "unverified",
    "candidate",
    "rejected",
    "ambiguous",
    "manual",
)


class LinkReview(TypedDict):
    """单链复核行（判定+重解析路径+独立结算核对+原变体命中路径）。"""

    fixture_id: int
    sid: str | None
    home: str
    away: str
    kickoff_utc: str
    method: str | None
    state: str
    evidence: str | None
    confirmed_at: str | None
    recheck: str
    score_check: str
    verdict: str
    variants: dict[str, Any]


class AliasReview(TypedDict):
    """非自身 srct 别名出证行。"""

    team_id: int
    canonical_name: str
    alias: str
    manual_present: bool
    links_using: int
    verdicts: dict[str, int]


class AffectedReadPort(TypedDict):
    """被标记链上确曾取用源T 身份的严格消费读口。"""

    fixture_id: int
    verdict: str
    read_ports: list[str]


class InventoryReport(TypedDict):
    """存量复核报告（CLI ``identity-audit`` 输出形状）。"""

    links: list[LinkReview]
    aliases: list[AliasReview]
    summary: dict[str, int]
    degraded: bool
    applied: dict[str, object] | None
    affected_read_ports: list[AffectedReadPort]
    binding_freeze: dict[str, Any]


def _verdict(identity: mapping.SrctIdentity, recheck: str, score: str) -> str:
    """
    链判定（证据优先于当前行状态）。

    字面双侧/人工别名双侧/人工链=独立双侧证明，直接 ``confirmed``（行若尚未
    确认，``--apply`` 重解析会落确认）。其余（旧链依赖来源不可证的别名）看
    当前身份态与独立结算：既有确认随链存活=``corroborated``；候选且独立
    结算相符=``corroborated``——**仍只是候选**（比分不确认身份），但可作
    人工晋升别名的证据；不符=``disputed``（隔离）；无比分=``unverified``。
    """
    if recheck == "manual":
        return "manual"
    if recheck in ("names", "manual_alias"):
        return "confirmed"
    if identity.state == mapping.STATE_AMBIGUOUS:
        return "ambiguous"
    if identity.state == mapping.STATE_REJECTED:
        return "disputed"
    if identity.state == mapping.STATE_CONFIRMED:
        return "corroborated"
    return {"ok": "corroborated", "mismatch": "disputed"}.get(score, "unverified")


def _live_window() -> frozenset[str]:
    """在售窗：业务日 ∈ 北京当期 ±1 天（同 ``sync_fixture_links`` 缺省）。"""
    today = date.fromisoformat(fx_store.beijing_business_date())
    return frozenset(
        (today + timedelta(days=offset)).isoformat() for offset in (-1, 0, 1)
    )


def _recheck(
    index: mapping.SidIndex,
    row: sqlite3.Row,
    sid: str,
    trusted: Mapping[int, set[str]],
    *,
    live: mapping.SidIndex | None,
) -> str:
    """
    按字面名 → 可信别名 重解析，返回当前 sid 的可达路径。

    ``live``=当期班索引，仅当该场在在售窗内时传入（否则 None）：已物化全集
    零命中才查它，与 ``mapping._sync_one_fixture`` 的分发同款。
    """
    home, away = str(row["home_name"]), str(row["away_name"])
    kickoff = str(row["kickoff_utc"])
    literal = index.resolve_variants((home,), (away,), kickoff)
    if literal.sid == sid and literal.method == mapping.METHOD_PRIMARY_KEY:
        return "names"  # 字面双侧同日直证（kickoff_exact=单侧，不算）
    home_variants = (home, *sorted(trusted.get(int(row["home_team_id"]), ())))
    away_variants = (away, *sorted(trusted.get(int(row["away_team_id"]), ())))
    widened = index.resolve_variants(home_variants, away_variants, kickoff)
    if widened.sid == sid:
        return (
            "manual_alias"
            if widened.method == mapping.METHOD_PRIMARY_KEY
            else "single_side"
        )
    if literal.sid is not None:
        return "other_sid"
    if literal.candidates:
        return "ambiguous_candidates"
    if live is None or widened.sid is not None or widened.candidates:
        return "unresolved"
    return _live_recheck(live, row, sid, home_variants, away_variants)


def _live_recheck(
    live: mapping.SidIndex,
    row: sqlite3.Row,
    sid: str,
    home_variants: tuple[str, ...],
    away_variants: tuple[str, ...],
) -> str:
    """
    当期班重解析：判据与 ``mapping._sync_live_fallback`` 同款。

    命中 + 开球 ±10min 硬门；越界/另指/无解一律 ``unresolved``——生产不会落的
    链不算证明。
    """
    home, away = str(row["home_name"]), str(row["away_name"])
    kickoff = str(row["kickoff_utc"])
    hit = live.resolve_variants(home_variants, away_variants, kickoff)
    shift_row = live.row_for(hit.sid) if hit.sid else None
    if (
        hit.sid != sid
        or shift_row is None
        or abs((shift_row.kickoff_bj - fx_store.beijing_naive(kickoff)).total_seconds())
        > mapping.LIVE_KICKOFF_MAX_DRIFT_SECONDS
    ):
        return "unresolved"
    if hit.method != mapping.METHOD_PRIMARY_KEY:
        return "single_side"
    # 同 ``mapping._link_meta``：命中用的不是字面名=经可信别名
    used = (hit.home_variant, hit.away_variant)
    return "manual_alias" if used != (home, away) else "names"


def _uses_alias(
    link: LinkReview,
    fixtures: Mapping[int, sqlite3.Row],
    team_id: int,
    alias: str,
) -> bool:
    """链的变体命中路径里，``team_id`` 所在那一侧用的是 ``alias``。"""
    fixture = fixtures[link["fixture_id"]]
    return any(
        link["variants"].get(f"{side}_variant") == alias
        and int(fixture[f"{side}_team_id"]) == team_id
        for side in ("home", "away")
    )


def review_links(
    conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    trusted_aliases: Mapping[int, set[str]] | None = None,
    official_finals: Mapping[int, tuple[int, int]] | None = None,
    alias_rows: Sequence[tuple[int, str, str]] = (),
    live_rows: Iterable[mapping.UniverseRow] | None = None,
) -> InventoryReport:
    """
    全链按证据复核（只读）：逐链判定 + 非自身 srct 别名出证 + 汇总。

    ``alias_rows``=非自身 srct 别名 ``(team_id, alias, canonical_name)``
    （``team_align.nonself_srct_aliases``——别名表归 modelling，经编排层注入）。
    ``live_rows``=当期班 ``srct_shift_matches`` 投影，与 ``sync_fixture_links``
    同一份（编排层注入）：在售链的 sid 尚未进已物化全集，重解析按同款兜底
    查它。``None``=当期班未知（空≠无）：不兜底且报告降级——在售链那时的
    ``unresolved`` 不是证据结论。
    """
    trusted = trusted_aliases or {}
    fixtures = {int(r["fixture_id"]): r for r in fx_store.fixtures_with_teams(conn)}
    index: mapping.SidIndex | None = None
    live_index: mapping.SidIndex | None = None
    live_window: frozenset[str] = frozenset()
    goals: dict[str, tuple[int | None, int | None]] = {}
    if duck_con is not None:
        rows = mapping.load_universe_results(duck_con)
        index = mapping.SidIndex.build(iter(rows))
        goals = {r.sid: (r.home_goals, r.away_goals) for r in rows}
    if live_rows is not None:
        live_index = mapping.SidIndex.build(live_rows)
        live_window = _live_window()
    official = mapping.official_finals_by_fixture(conn, official_finals)
    links: list[LinkReview] = []
    for row in conn.execute(
        """
        SELECT fixture_id, source_match_id, method, status, meta, confirmed_at, evidence
        FROM source_match_links
        WHERE source = 'srct'
        ORDER BY fixture_id
        """
    ).fetchall():
        fixture = fixtures.get(int(row["fixture_id"]))
        if fixture is None:
            continue
        sid = row["source_match_id"]
        recheck = "manual"
        score = "none"
        if str(row["method"]) != mapping.METHOD_MANUAL and sid is not None and index:
            recheck = _recheck(
                index,
                fixture,
                str(sid),
                trusted,
                # 当期班档案是累积表：窗外的场不查它（生产同步从不对窗外的场兜底）
                live=(
                    live_index
                    if str(fixture["business_date"] or "") in live_window
                    else None
                ),
            )
            score = _score_check(
                conn, int(row["fixture_id"]), str(sid), goals, official
            )
        identity = mapping.identity_of(row, None)
        meta = mapping.load_meta(row["meta"])
        links.append(
            LinkReview(
                fixture_id=int(row["fixture_id"]),
                sid=sid,
                home=str(fixture["home_name"]),
                away=str(fixture["away_name"]),
                kickoff_utc=str(fixture["kickoff_utc"]),
                method=row["method"],
                state=identity.state,
                evidence=row["evidence"],
                confirmed_at=row["confirmed_at"],
                recheck=recheck,
                score_check=score,
                verdict=_verdict(identity, recheck, score),
                variants={
                    f"{side}_variant": meta[f"{side}_variant"]
                    for side in ("home", "away")
                    if meta.get(f"{side}_variant")
                },
            )
        )
    summary: dict[str, int] = dict.fromkeys(VERDICTS, 0)
    for link in links:
        summary[link["verdict"]] += 1
    aliases = [
        _alias_review(alias_row, links, fixtures, trusted) for alias_row in alias_rows
    ]
    summary["links_total"] = len(links)
    summary["aliases_untrusted"] = sum(1 for a in aliases if not a["manual_present"])
    frozen = conn.execute(
        "SELECT tag, count(*) AS n FROM team_alias_freeze GROUP BY tag ORDER BY tag"
    ).fetchall()
    return InventoryReport(
        links=links,
        aliases=aliases,
        summary=summary,
        degraded=duck_con is None or live_rows is None,
        applied=None,
        affected_read_ports=[],
        # 续修规格「冻结复审时的队名绑定和结果账」：迁移 v73 落的绑定快照
        # （结果账=draw_results，本板任何路径都不改写它）
        binding_freeze={
            "tags": {str(row["tag"]): int(row["n"]) for row in frozen},
            "results_ledger": "draw_results（未改写；修订走 ADR-0001 更正协议）",
        },
    )


def _score_check(
    conn: sqlite3.Connection,
    fixture_id: int,
    sid: str,
    goals: Mapping[str, tuple[int | None, int | None]],
    official: Mapping[int, tuple[int, int]],
) -> str:
    """独立结算 × 目标 sid 终场（ok/mismatch/none；判定走 mapping 单一谓词）。"""
    result = mapping.independent_result(conn, fixture_id) or official.get(fixture_id)
    final = goals.get(sid)
    if final is None or None in final:
        return "none"
    check = mapping.settlement_check(result, cast("tuple[int, int]", final))
    return "none" if check == "unsettled" else check


def _alias_review(
    alias_row: tuple[int, str, str],
    links: list[LinkReview],
    fixtures: Mapping[int, sqlite3.Row],
    trusted: Mapping[int, set[str]],
) -> AliasReview:
    """一条非自身 srct 别名：是否已有人工裁决行 + 使用它的链及其判定分布。"""
    team_id, alias, canonical_name = alias_row
    used = [link for link in links if _uses_alias(link, fixtures, team_id, alias)]
    tallies: dict[str, int] = dict.fromkeys(VERDICTS, 0)
    for link in used:
        tallies[link["verdict"]] += 1
    return AliasReview(
        team_id=team_id,
        canonical_name=canonical_name,
        alias=alias,
        manual_present=alias in trusted.get(team_id, ()),
        links_using=len(used),
        verdicts={k: v for k, v in tallies.items() if v},
    )
