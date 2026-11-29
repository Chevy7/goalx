"""
存量身份复核（srct-identity-followup 批 1）。

运行面 ``source_match_links`` 的方法名无法证明旧链从未走过候选自证路径
（单侧候选产别名 → 下一轮升 ``primary_key``；同 sid 派生的源T 赛果给自身
佐证）。本模块按**证据**逐链复核并出报告：

- 重解析只用字面名与**可信别名**（编排层注入的人工裁决行）：字面双侧
  同向=``names``；经人工别名双侧=``manual_alias``；仅单侧/无解/另指=
  旧链依赖来源不可证的自动别名；
- 在售链（sid 尚未进已物化全集）：已物化全集零命中时查编排层注入的
  当期班行，判据与生产同步同一份（``mapping.default_live_window`` 定窗、
  ``mapping.resolve_live`` 带开球硬门），命中路径同名——在售不等于别名依赖；
- 独立结算佐证 = 非 ``srct`` 的正式赛果或体彩官方完场（按官方 MatchCode
  对齐）× 目标 sid 终场——比分帮助定位冲突，不单独证明身份；
- 判定：``confirmed``（独立双侧证明，保留）/ ``corroborated``（别名依赖
  但独立结算相符——**仍只是候选**，比分可作人工晋升别名的证据）/
  ``disputed``（别名依赖且独立结算不符=隔离候选）/ ``unverified``（别名
  依赖且无比分=暂留待核）/ ``live_unresolved``（库里按字面名确认、按当前
  输入复现不出：当期班查不到/另指/开球越界，或全集里出现了同名场——
  不依赖别名，不以在售窗为条件；是只读路径赶在生产同步下一拍之前的
  过渡读数：按当前输入，那一拍会撤链或改指）。

赛事门（quant-data-repair 票 02）：重解析路径另看两侧赛事标签
（``mapping.competition_verdict``）——两个不同赛事的同名同日对是
``competition_conflict``（候选），与生产同步同一判据；每行带 ``competition``
判定（归一后同一赛事=same / 冲突=conflict / 标签缺失或不可比=unknown）。

不经重解析的行各有明确路径、不落缺省值（人工链 / 歧义行 / 没有可重解析的
全集：桥缺席或全集读空），规则只见 :func:`_recheck_path`。

只读不写：落盘复核走 ``sync_fixture_links(scan_all=True)`` +
``verify_link_evidence``（CLI ``identity-audit --apply``）。非自身
``srct`` 别名逐条出证（使用它的链数与判定分布），供人工裁决后经
``set_manual_alias`` 晋升。SQL 归本包（ADR-0008）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, TypedDict, cast

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping

DuckCon = mapping.DuckCon

VERDICTS = (
    "confirmed",
    "corroborated",
    "disputed",
    "unverified",
    "live_unresolved",
    "candidate",
    "rejected",
    "ambiguous",
    "manual",
    "not_rechecked",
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
    #: 两侧赛事标签的判定（``same`` / ``conflict`` / ``unknown``，判据见
    #: ``mapping.competition_verdict``；没有可重解析的全集或无 sid=``unknown``）
    competition: str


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


#: 不经重解析的路径 → 判定（路径的含义与判定次序见 :func:`_recheck_path`）
_UNRECHECKED_PATHS = {
    "manual": "manual",
    "no_sid": "ambiguous",
    "not_rechecked": "not_rechecked",
}


def _recheck_path(
    row: sqlite3.Row,
    fixture: sqlite3.Row,
    index: mapping.SidIndex | None,
    trusted: Mapping[int, set[str]],
    *,
    live: mapping.SidIndex | None,
    competition: str,
) -> str:
    """
    链行的 ``recheck``：不经重解析的三条路径之一，或 :func:`_recheck` 的结果。

    三条不经重解析的路径按下面的次序判定，规则只在这里说一遍（判定取
    :data:`_UNRECHECKED_PATHS`）：

    - ``manual``：人工链（``method='manual'``）。路径只由它落下——重解析得不出
      「人工」，所以 ``manual`` 判定不会落到别的行上；
    - ``no_sid``：歧义行，``source_match_id`` 为空，无从重解析；
    - ``not_rechecked``：没有可重解析的全集（``index`` 为 ``None``），没复核的
      非人工链。两种来由：语料桥缺席；桥在而比赛全集读空、库里有依赖它的链
      （与生产同步同一份判据 ``mapping.empty_universe_degraded``——那一拍按降级
      零动作，这里同样不重解析）。只表示没复核，不是证据结论，不进
      ``unverified``。

    前两条不依赖全集，所以排在它之前：没有可重解析的全集时人工链仍是
    ``manual``、歧义行仍是 ``ambiguous``。其余行按字面名 → 可信别名 重解析，
    ``live`` 的传法见 :func:`_recheck`。
    """
    if str(row["method"]) == mapping.METHOD_MANUAL:
        return "manual"
    sid = row["source_match_id"]
    if sid is None:
        return "no_sid"
    if index is None:
        return "not_rechecked"
    return _recheck(
        index, fixture, str(sid), trusted, live=live, competition=competition
    )


def _verdict(
    identity: mapping.SrctIdentity,
    recheck: str,
    score: str,
    *,
    live_unresolved: bool = False,
) -> str:
    """
    链判定（证据优先于当前行状态）。

    字面双侧/人工别名双侧/人工链=独立双侧证明，直接 ``confirmed``（行若尚未
    确认，``--apply`` 重解析会落确认）。其余（旧链依赖来源不可证的别名）看
    当前身份态与独立结算：既有确认随链存活=``corroborated``；候选且独立
    结算相符=``corroborated``——**仍只是候选**（比分不确认身份），但可作
    人工晋升别名的证据；不符=``disputed``（隔离）；无比分=``unverified``。
    ``live_unresolved``=库里按字面名确认、按当前输入复现不出的链（判据见
    :func:`_is_live_unresolved`）：它不依赖别名，不混进「别名依赖」桶。
    不经重解析的三条路径见 :data:`_UNRECHECKED_PATHS`，不走下面的证据分支。
    """
    if recheck in _UNRECHECKED_PATHS:
        return _UNRECHECKED_PATHS[recheck]
    # 双侧同名而开球纪元/赛事对不上=待核（须独立证据），不算证明
    if recheck in _DIRECT_VERDICTS:
        return _DIRECT_VERDICTS[recheck]
    if identity.state == mapping.STATE_AMBIGUOUS:
        return "ambiguous"
    if identity.state == mapping.STATE_REJECTED:
        return "disputed"
    if identity.state == mapping.STATE_CONFIRMED:
        return "live_unresolved" if live_unresolved else "corroborated"
    return {"ok": "corroborated", "mismatch": "disputed"}.get(score, "unverified")


#: 重解析路径 → 不看身份态与比分的直接判定（证明 / 开球冲突）
_DIRECT_VERDICTS = {
    "names": "confirmed",
    "manual_alias": "confirmed",
    "kickoff_conflict": "candidate",
    "competition_conflict": "candidate",
}
#: 重解析仍能独立证明当前链的路径：字面双侧 / 人工别名双侧
_PROVEN_PATHS = frozenset(
    path for path, verdict in _DIRECT_VERDICTS.items() if verdict == "confirmed"
)


def _is_live_unresolved(row: sqlite3.Row, recheck: str) -> bool:
    """
    库里按字面名确认（``evidence=names``）、按当前输入复现不出的链。

    复现不出=重解析路径不在 ``names`` / ``manual_alias`` 之列：``other_sid``
    （全集另指）、``ambiguous_candidates``（同名多场）、``single_side``（只剩
    单侧）、``unresolved``（无解——当期班查不到/开球越界，或业务日已出在售
    窗不再兜底）。不以在售窗为条件：窗外的字面确认链同样不是别名依赖，落进
    ``corroborated`` 会让那一桶混入与别名无关的链。
    """
    return row["evidence"] == "names" and recheck not in _PROVEN_PATHS


def _competition_of(
    index: mapping.SidIndex | None, sid: object, competition: str
) -> str:
    """两侧赛事标签的判定（``mapping.competition_verdict``）；行不在索引=未知。"""
    if index is None or sid is None:
        return "unknown"
    universe = index.row_for(str(sid))
    if universe is None:
        return "unknown"
    return mapping.competition_verdict(competition, universe.league)


def _proven_or_conflict(
    index: mapping.SidIndex,
    hit: mapping.Resolution,
    home: str,
    away: str,
    fixture_kickoff_utc: str,
    competition: str,
) -> str:
    """
    命中当前 sid 的重解析路径；开球纪元或赛事对不上则是冲突路径。

    路径取字面双侧同日直证 / 人工别名双侧 / 单侧之一。与生产落链同一判据
    （``mapping.kickoff_conflicts`` / ``mapping.competition_verdict``）：同名
    同日而开球差出自动校准上限、或两侧归一后是两个不同赛事，都是跨赛事错配
    的形态，没有独立证据不算证明——否则审计报 ``confirmed`` 而同步落的是
    候选。判定次序同 ``mapping.identity_of``：开球纪元先于赛事。
    """
    universe = index.row_for(hit.sid) if hit.sid is not None else None
    if universe is None:
        return mapping.link_evidence(hit, home, away) or "single_side"
    if mapping.kickoff_conflicts(universe, fixture_kickoff_utc):
        return "kickoff_conflict"
    if mapping.competition_verdict(competition, universe.league) == "conflict":
        return "competition_conflict"
    return mapping.link_evidence(hit, home, away) or "single_side"


def _recheck(
    index: mapping.SidIndex,
    row: sqlite3.Row,
    sid: str,
    trusted: Mapping[int, set[str]],
    *,
    live: mapping.SidIndex | None,
    competition: str,
) -> str:
    """
    按字面名 → 可信别名 重解析，返回当前 sid 的可达路径。

    ``live``=当期班索引，仅当该场在在售窗内时传入（否则 None）：已物化全集
    零命中才查它，分发与 ``mapping._sync_one_fixture`` 同序。命中判据与证据
    命名都取自 mapping（``resolve_live`` / ``link_evidence``），本模块不留抄本。
    """
    home, away = str(row["home_name"]), str(row["away_name"])
    kickoff = str(row["kickoff_utc"])
    literal = index.resolve_variants((home,), (away,), kickoff)
    if literal.sid == sid and literal.method == mapping.METHOD_PRIMARY_KEY:
        return _proven_or_conflict(index, literal, home, away, kickoff, competition)
    home_variants, away_variants = mapping.name_variants(row, trusted)
    widened = index.resolve_variants(home_variants, away_variants, kickoff)
    if widened.sid == sid:
        return _proven_or_conflict(index, widened, home, away, kickoff, competition)
    if literal.sid is not None:
        return "other_sid"
    if literal.candidates:
        return "ambiguous_candidates"
    # 已物化全集零命中才查当期班（同 ``_sync_one_fixture`` 的分发）
    universe_miss = widened.sid is None and not widened.candidates
    if live is not None and universe_miss:
        hit, within_gate = mapping.resolve_live(
            live, home_variants, away_variants, kickoff
        )
        # 越界/另指/无解：生产不会落的链不算证明（赛事对不上同理，与同步同判据）
        if (
            within_gate
            and hit.sid == sid
            and (_competition_of(live, sid, competition) != "conflict")
        ):
            return mapping.link_evidence(hit, home, away) or "single_side"
    return "unresolved"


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
    同一份（编排层注入）：在售链的 sid 尚未进已物化全集，重解析按生产同步
    同一份判据（窗、开球硬门、证据名）查它。``None``=当期班未知（空≠无）：
    不兜底且报告降级——在售链那时的 ``unresolved`` 不是证据结论。
    ``duck_con`` 缺席（语料桥未建）同样降级（各行的路径见
    :func:`_recheck_path`）；桥在而比赛全集读空、库里有依赖它的链时也是——
    判据与生产同步同一份（``mapping.empty_universe_degraded``）：同一份输入
    同步按降级零动作，这里就不逐行给出「下一拍会撤链 / 改指」的读数。
    """
    trusted = trusted_aliases or {}
    fixtures = {int(r["fixture_id"]): r for r in fx_store.fixtures_with_teams(conn)}
    index: mapping.SidIndex | None = None
    live_index: mapping.SidIndex | None = None
    goals: dict[str, tuple[int | None, int | None]] = {}
    universe_untrusted = False
    if duck_con is not None:
        rows = mapping.load_universe_results(duck_con)
        # 全集读空而库里有依赖它的链——与生产同步同一份判据
        # （``mapping.empty_universe_degraded``）：那一拍按降级零动作，这里同样
        # 不逐行重解析，``index`` 留 None、各行走 ``_recheck_path`` 里不经重解析的
        # 路径（判定 ``not_rechecked``），报告 ``degraded``
        universe_untrusted = mapping.empty_universe_degraded(conn, rows) is not None
        if not universe_untrusted:
            index = mapping.SidIndex.build(iter(rows))
            goals = {r.sid: (r.home_goals, r.away_goals) for r in rows}
    if live_rows is not None:
        live_index = mapping.SidIndex.build(live_rows)
    # 在售窗与生产同步缺省同一函数；只看业务日与当期，与当期班读不读得到无关
    # （读不到时报告降级）
    live_window = mapping.default_live_window(
        date.fromisoformat(fx_store.beijing_business_date())
    )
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
        in_live_window = str(fixture["business_date"] or "") in live_window
        recheck = _recheck_path(
            row,
            fixture,
            index,
            trusted,
            # 当期班档案是累积表：窗外的场不查它（生产同步从不对窗外的场兜底）
            live=live_index if in_live_window else None,
            competition=str(fixture["competition_name"]),
        )
        # 不经重解析的路径没有独立结算可核：判定与比分都只认真重解析过的行
        # （``_recheck`` 的返回值不在 ``_UNRECHECKED_PATHS`` 里）
        score = (
            "none"
            if recheck in _UNRECHECKED_PATHS
            else _score_check(conn, int(row["fixture_id"]), str(sid), goals, official)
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
                verdict=_verdict(
                    identity,
                    recheck,
                    score,
                    live_unresolved=_is_live_unresolved(row, recheck),
                ),
                variants={
                    f"{side}_variant": meta[f"{side}_variant"]
                    for side in ("home", "away")
                    if meta.get(f"{side}_variant")
                },
                competition=_competition_verdict(
                    row, index, live_index, in_live_window, fixture
                ),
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
        degraded=duck_con is None or live_rows is None or universe_untrusted,
        applied=None,
        affected_read_ports=[],
        # 续修规格「冻结复审时的队名绑定和结果账」：迁移 v73 落的绑定快照
        # （结果账=draw_results，本板任何路径都不改写它）
        binding_freeze={
            "tags": {str(row["tag"]): int(row["n"]) for row in frozen},
            "results_ledger": "draw_results（未改写；修订走 ADR-0001 更正协议）",
        },
    )


def _competition_verdict(
    row: sqlite3.Row,
    index: mapping.SidIndex | None,
    live_index: mapping.SidIndex | None,
    in_live_window: bool,
    fixture: sqlite3.Row,
) -> str:
    """链行两侧赛事标签的判定：先看已物化全集里的目标行，没有再看当期班。"""
    competition = str(fixture["competition_name"])
    primary = _competition_of(index, row["source_match_id"], competition)
    if primary != "unknown" or not in_live_window:
        return primary
    return _competition_of(live_index, row["source_match_id"], competition)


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
