"""Three-venue routing and listing assembly helpers for fixture routes."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Query, Request

from goalx_backend.api.deps import ReadOnlyDbDep, get_db
from goalx_backend.api.fixture_schemas import (
    HadQuoteVerdictView,
    JingcaiRoutingCardView,
    PolymarketRoutingCardView,
    PoolRoutingCardView,
    ThreeVenueRoutingView,
    VenueFilter,
    resolve_as_of,
)
from goalx_backend.api.polymarket import (
    build_fixture_synthesis_view,
)
from goalx_backend.betting import (
    live_pricing,
    parlay_optimizer,
    pool_strategy,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    mapping,
    quote_evidence,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import polymarket_replay as pmr
from goalx_backend.data import pool as pool_store
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.data.leagues import (
    classify_competition_liquidity_tier,
)
from goalx_backend.data.quote_evidence import (
    DEFAULT_FRESHNESS_SECONDS,
    DEFAULT_PAIR_GAP_SECONDS,
    bind_quote_reads,
)
from goalx_backend.data.today import (
    PolymarketVenueSummary,
    PoolVenueListing,
    SelectionTriple,
    TodayFixtureView,
)
from goalx_backend.markets import SELECTIONS
from goalx_backend.models import IsoTimestamp

DbDep = Annotated[sqlite3.Connection, Depends(get_db)]
_resolve_as_of = resolve_as_of


def _attach_venue_listings(  # noqa: C901, PLR0912
    db: sqlite3.Connection,
    duck_con: quote_evidence.DuckCon | None,
    rows: list[TodayFixtureView],
    *,
    moment_iso: str,
) -> None:
    if not rows:
        return
    fids = [r.fixture_id for r in rows]
    pool_map = pool_store.pool_listings_for_fixtures(db, fids)
    pm_raw = pm.read_polymarket_shadow_rows(
        duck_con, fixture_ids=fids, as_of=moment_iso
    )
    pm_by_fid: dict[int, list[dict[str, object]]] = {}
    all_pm_home_ids: list[str] = []
    for entry in pm_raw:
        fid_raw = entry.get("fixture_id")
        if fid_raw is not None:
            pm_by_fid.setdefault(int(fid_raw), []).append(entry)
            if (
                str(entry.get("contract_semantics")) == "90m_3way"
                and entry.get("outcome") == "h"
            ):
                all_pm_home_ids.append(str(entry["market_id"]))
    moment_dt_obj = fx_store.kickoff_to_utc(moment_iso) or datetime.now(tz=UTC)
    pm_hist_map = (
        pm.read_polymarket_orderbook_history(
            duck_con,
            market_ids=list(dict.fromkeys(all_pm_home_ids)),
            as_of=moment_iso,
            since_utc=(moment_dt_obj - timedelta(hours=24)).isoformat(
                timespec="seconds"
            ),
        )
        if all_pm_home_ids
        else {}
    )
    for row in rows:
        raw_pools = pool_map.get(row.fixture_id, ())
        if raw_pools:
            row.pool_listings = [
                PoolVenueListing.model_validate(item) for item in raw_pools
            ]
        pm_entries = pm_by_fid.get(row.fixture_id)
        if pm_entries:
            # Anchor firewall (MD-07 / Ex-5): never compute PM net_edge from
            # soft-only or missing anchors on non_core fixtures.
            has_sharp_anchor = row.anchor_tier in (
                "pinnacle",
                "crown_fallback",
                "sbobet_fallback",
            )
            allow_edge = (
                row.competition_liquidity_tier != "non_core" or has_sharp_anchor
            )
            fair_map: dict[str, float] | None = None
            src_prob = (
                row.fair_prob if not allow_edge else (row.fair_prob or row.eu_prob)
            )
            if allow_edge and src_prob is not None:
                fair_map = {
                    k: v
                    for k, v in (
                        ("h", src_prob.h),
                        ("d", src_prob.d),
                        ("a", src_prob.a),
                    )
                    if v is not None
                }
            lag_sec: float | None = None
            lag_status = "no_sharp_jump"
            pm_home_ids = [
                str(r["market_id"])
                for r in pm_entries
                if str(r.get("contract_semantics")) == "90m_3way"
                and r.get("outcome") == "h"
            ]
            if pm_home_ids and row.trajectory_24h:
                pm_pts: list[tuple[datetime, float]] = []
                for mid in pm_home_ids:
                    for snap in pm_hist_map.get(mid, ()):
                        fill = pmr.simulate_vwap_fill(snap.asks, 500.0)
                        if fill.vwap_price is not None:
                            pm_pts.append((snap.observed_at, fill.vwap_price))
                sharp_pts = [
                    (t_dt, pt.sharp_prob)
                    for pt in row.trajectory_24h
                    if pt.sharp_prob is not None
                    and (t_dt := fx_store.kickoff_to_utc(pt.t)) is not None
                ]
                lag_sec, lag_status = pmr.compute_sharp_lead_lag(
                    sharp_pts, pm_pts, as_of_utc=moment_dt_obj
                )
            elif not pm_home_ids:
                lag_status = "semantic_isolated"
            syn = build_fixture_synthesis_view(
                pm_entries,
                fair_probs_90m=fair_map,
                lag_seconds=lag_sec,
                lag_status=lag_status,
            )
            if syn is not None:
                best_out: Literal["h", "d", "a"] | None
                if syn.best_outcome == "h":
                    best_out = "h"
                elif syn.best_outcome == "d":
                    best_out = "d"
                elif syn.best_outcome == "a":
                    best_out = "a"
                else:
                    best_out = None
                row.polymarket_listing = PolymarketVenueSummary(
                    market_count=syn.market_count,
                    primary_semantics=syn.primary_semantics,
                    comparable_to_90m_had=syn.comparable_to_90m_had,
                    best_outcome=best_out,
                    best_side_label=syn.best_side_label,
                    vwap_500_price=syn.best_vwap_500,
                    total_top5_depth_usdc=syn.total_top5_depth_usdc,
                    net_edge_500=syn.best_net_edge_500,
                    lag_seconds=syn.lag_seconds,
                    lag_status=syn.lag_status,
                    observed_at=syn.observed_at,
                )


def _filter_rows_by_venue(
    rows: list[TodayFixtureView], venue: VenueFilter
) -> list[TodayFixtureView]:
    if venue == "all":
        return rows
    if venue == "sporttery":
        return [r for r in rows if r.sporttery_listing is not None]
    if venue == "single":
        return [
            r
            for r in rows
            if r.sporttery_listing is not None and r.sporttery_listing.is_single
        ]
    if venue == "pool_listed":
        return [r for r in rows if bool(r.pool_listings)]
    if venue == "polymarket":
        return [r for r in rows if r.polymarket_listing is not None]
    return [
        r
        for r in rows
        if r.sporttery_listing is not None
        and r.polymarket_listing is not None
        and r.polymarket_listing.comparable_to_90m_had
    ]


def _build_jingcai_routing_card(
    db: sqlite3.Connection,
    fixture_id: int,
    detail: sqlite3.Row,
    moment: str,
) -> JingcaiRoutingCardView:
    raw_mc = detail["match_code"]
    raw_bdate = detail["business_date"]
    if raw_mc is None:
        return JingcaiRoutingCardView(
            listed=False,
            sale_state="not_listed",
            note="本场未开列竞彩固定赔率",
        )
    is_single = bool(detail["is_single"])
    sale_row = fx_store.latest_sale_status_asof(db, fixture_id, "had", moment)
    sale_state = str(sale_row["sale_state"]) if sale_row is not None else "unknown"
    had_raw = fx_store.latest_odds_by_selection_asof(
        db, fixture_id, "had", "sporttery", moment
    )
    had_map = {sel: val[0] for sel, val in had_raw.items() if sel in SELECTIONS}
    had_odds = (
        SelectionTriple(**{s: had_map.get(s) for s in SELECTIONS}) if had_map else None
    )
    hhad_raw = fx_store.latest_odds_by_selection_asof(
        db, fixture_id, "hhad", "sporttery", moment
    )
    hhad_ev = fx_store.latest_odds_evidence_asof(
        db, fixture_id, "hhad", moment, source="sporttery"
    )
    hhad_line = today.extract_goal_line(hhad_ev)
    hhad_map = {sel: val[0] for sel, val in hhad_raw.items() if sel in SELECTIONS}
    hhad_odds = (
        SelectionTriple(**{s: hhad_map.get(s) for s in SELECTIONS})
        if hhad_map
        else None
    )

    cross_route: Literal["direct", "dominant_synthetic_route"] | None = None
    cross_adv: float | None = None
    if (
        len(had_map) == 3  # noqa: PLR2004
        and len(hhad_map) == 3  # noqa: PLR2004
        and hhad_line in (-1.0, 1.0)
    ):
        gl: parlay_optimizer.CrossPoolGoalLine = -1 if hhad_line == -1.0 else 1
        best_dom: parlay_optimizer.CrossPoolDominanceResult | None = None
        for side in ("h", "a"):
            res = parlay_optimizer.check_cross_pool_dominance(
                fixture_id=fixture_id,
                goal_line=gl,
                direct_side=side,
                had_odds=had_map,
                hhad_odds=hhad_map,
                budget_yuan=100,
            )
            if best_dom is None or res.advantage_yuan > best_dom.advantage_yuan:
                best_dom = res
        if best_dom is not None:
            cross_route = best_dom.recommended_route
            cross_adv = round(best_dom.advantage_yuan, 2)

    if sale_state == "stopped":
        advice = "已过 22:00 SaleStop 停售，竞彩不可交易"
    elif cross_route == "dominant_synthetic_route" and cross_adv is not None:
        advice = f"跨池合成占优（较直购多返 ¥{cross_adv:.2f}/百元）"
    elif is_single:
        advice = "支持单关；仍须以税后 EV_lower > 0 与尖锐盘不逆向恶化为准"
    else:
        advice = "非单固需 2串1 配腿，优先关注跨期免税计税组与错时期权"
    return JingcaiRoutingCardView(
        listed=True,
        sale_state=sale_state,
        is_single=is_single,
        business_date=str(raw_bdate) if raw_bdate is not None else None,
        had_odds=had_odds,
        hhad_goal_line=hhad_line,
        hhad_odds=hhad_odds,
        cross_pool_route=cross_route,
        cross_pool_advantage_yuan=cross_adv,
        parlay_advice=advice,
        note=(
            "在售（对庄固定赔率，严守 SaleStop 与 ¥2 偶数元规则）"
            if sale_state == "on_sale"
            else advice
        ),
    )


def _build_pool_routing_card(
    db: sqlite3.Connection,
    fixture_id: int,
    moment: str,
    *,
    expected_total_goals: float | None = None,
) -> PoolRoutingCardView:
    listings = pool_store.pool_listings_for_fixtures(db, [fixture_id]).get(
        fixture_id, []
    )
    if not listings:
        return PoolRoutingCardView(listed=False, note="未列入当期传统足彩奖池名单")
    games = sorted({str(item["game"]) for item in listings})
    primary = next(
        (item for item in listings if item["game"] in ("pick9", "ttt14")),
        listings[0],
    )
    game = str(primary["game"])
    period_no = str(primary["period"])
    raw_slot = primary["slot_no"]
    if isinstance(raw_slot, bool) or not isinstance(raw_slot, (int, str)):
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            note="已列期但场序无效",
        )
    match_seq = int(raw_slot)
    pid = pool_store.pool_period_id(db, game, period_no)
    if pid is None:
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            match_seq=match_seq,
            note="已列期但期次元数据暂缺",
        )
    views = pool_store.match_views(db, pid, moment)
    target = next((v for v in views if v.match_seq == match_seq), None)
    if target is None:
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            match_seq=match_seq,
            note="已列期但对阵快照暂缺",
        )
    pool_to_had = {"3": "h", "1": "d", "0": "a", "h": "h", "d": "d", "a": "a"}
    shares_map = {
        pool_to_had[sel.code]: float(sel.share)
        for sel in target.selections
        if sel.code in pool_to_had and sel.share is not None and sel.share > 0.0
    }
    probs_map = {
        pool_to_had[sel.code]: float(sel.prob)
        for sel in target.selections
        if sel.code in pool_to_had and sel.prob is not None
    }
    share_source = next(
        (sel.share_source for sel in target.selections if sel.share_source != "none"),
        "none",
    )
    if set(probs_map) != set(SELECTIONS) or set(shares_map) != set(SELECTIONS):
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            match_seq=match_seq,
            share_source=share_source,
            note="公众份额或概率尚未齐备，待实测或 P1 结构份额到位后再作排平判定",
        )
    ann = pool_strategy.classify_anti_draw_split(
        probs_map,
        shares_map,
        match_seq=match_seq,
        expected_total_goals=expected_total_goals,
    )
    return PoolRoutingCardView(
        listed=True,
        games=games,
        period_no=period_no,
        match_seq=match_seq,
        share_source=share_source,
        p_over_s=SelectionTriple(
            h=round(ann.r_h, 3), d=round(ann.r_d, 3), a=round(ann.r_a, 3)
        ),
        anti_draw_verdict=ann.verdict,
        recommended_digit_code=ann.recommended_digit_code,
        is_ghost_favorite=ann.is_ghost_favorite,
        advice=ann.reason,
        note=f"{game} 第 {period_no} 期 #{match_seq}（份额源：{share_source}）",
    )


def _resolve_maker_status(
    kickoff_utc: str,
    moment_dt: datetime,
    max_abs_velocity_pp_per_15m: float | None,
) -> str:
    has_velocity_pull = (
        max_abs_velocity_pp_per_15m is not None
        and max_abs_velocity_pp_per_15m >= _VELOCITY_PULL_THRESHOLD_PP
    )
    ko_dt = fx_store.kickoff_to_utc(kickoff_utc)
    if ko_dt is not None:
        mins_to_ko = (ko_dt - moment_dt).total_seconds() / 60.0
        if 55.0 <= mins_to_ko <= 80.0:  # noqa: PLR2004
            return "lineup_window_pull"
        if mins_to_ko < 0.0:
            return "unavailable"
    return "velocity_pull" if has_velocity_pull else "active_quoting"


def _build_polymarket_routing_card(
    duck_con: quote_evidence.DuckCon | None,
    fixture_id: int,
    kickoff_utc: str,
    moment: str,
    moment_dt: datetime,
    *,
    fair_probs_90m: Mapping[str, float] | None = None,
    max_abs_velocity_pp_per_15m: float | None = None,
) -> PolymarketRoutingCardView:
    raw_rows = pm.read_polymarket_shadow_rows(
        duck_con, fixture_id=fixture_id, as_of=moment
    )
    if not raw_rows:
        return PolymarketRoutingCardView(
            listed=False,
            lag_status="unavailable",
            maker_status="unavailable",
            note="本场尚无已录制 Polymarket 合约快照",
        )
    syn = pmr.synthesize_90m_3way_group(raw_rows, fair_probs_90m=fair_probs_90m)
    merge_edge: float | None = None
    ref_notional = 500.0
    notional_tol = 0.01
    for band in syn.overround_ladder:
        if (
            abs(band.notional_usdc - ref_notional) < notional_tol
            and band.merge_arb_edge is not None
        ):
            merge_edge = band.merge_arb_edge
            break
    maker_status = _resolve_maker_status(
        kickoff_utc, moment_dt, max_abs_velocity_pp_per_15m
    )

    if not syn.comparable_to_90m_had:
        note = f"非 90m_3way（{syn.primary_semantics}）已按语义锁隔离"
        lag_status = "semantic_isolated"
    elif merge_edge is not None and merge_edge > 0.0:
        note = f"检测到三向合并套利空间 +{merge_edge * 100:.2f}pp（扣费后）"
        lag_status = "no_sharp_jump"
    else:
        note = f"已收录 {len(raw_rows)} 条 90m_3way 合约（只读影子监控）"
        lag_status = "no_sharp_jump"
    return PolymarketRoutingCardView(
        listed=True,
        market_count=len(raw_rows),
        primary_semantics=syn.primary_semantics,
        comparable_to_90m_had=syn.comparable_to_90m_had,
        best_channel=syn.best_side_label,
        best_vwap_500=syn.best_vwap_500,
        net_edge_500=syn.best_net_edge_500,
        lag_seconds=None,
        lag_status=lag_status,
        maker_status=maker_status,
        merge_arb_edge=merge_edge,
        note=note,
    )


_VELOCITY_PULL_THRESHOLD_PP = 1.2


def build_fixture_venue_routing_view(
    request: Request,
    fixture_id: int,
    db: ReadOnlyDbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO);默认当前时刻")
    ] = None,
) -> ThreeVenueRoutingView:
    """Build three-venue strategy routing view for a fixture."""
    detail = fx_store.fixture_detail(db, fixture_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    moment_dt, moment = _resolve_as_of(as_of)
    ko_str = str(detail["kickoff_utc"])
    jingcai = _build_jingcai_routing_card(db, fixture_id, detail, moment)
    sid = mapping.srct_sid_for_fixture_strict(db, fixture_id, as_of=moment)
    comp_tier = classify_competition_liquidity_tier(str(detail["competition_name"]))
    with corpus_duckdb.reader(settings) as duck_con:
        kernel_had, kernel_matrix, kernel_tau, kernel_vel = (
            live_pricing.solve_fixture_routing_kernel(
                db,
                duck_con,
                fixture_id=fixture_id,
                sid=sid,
                kickoff_utc=ko_str,
                competition_tier=comp_tier,
                as_of=moment_dt,
            )
        )
        sharp_had = kernel_had if kernel_matrix is not None else None
        pm_card = _build_polymarket_routing_card(
            duck_con,
            fixture_id,
            ko_str,
            moment,
            moment_dt,
            fair_probs_90m=sharp_had,
            max_abs_velocity_pp_per_15m=kernel_vel,
        )
    pool_card = _build_pool_routing_card(
        db, fixture_id, moment, expected_total_goals=kernel_tau
    )

    primary: Literal["jingcai", "pool", "polymarket", "none"] = "none"
    reason = "三大场域暂无明显可执行正边际信号，保持观望"
    if pm_card.merge_arb_edge is not None and pm_card.merge_arb_edge > 0.0:
        primary = "polymarket"
        reason = f"Polymarket 三向合并套利 +{pm_card.merge_arb_edge * 100:.2f}pp"
    elif (
        jingcai.listed
        and jingcai.sale_state == "on_sale"
        and jingcai.cross_pool_route == "dominant_synthetic_route"
    ):
        primary = "jingcai"
        reason = "竞彩跨池合成占优，优先评估在售合成通道"
    elif pool_card.listed and (
        pool_card.anti_draw_verdict == "anti_draw_split_30"
        or pool_card.is_ghost_favorite
    ):
        primary = "pool"
        reason = (
            "传统足彩触发排平 30 双选优势"
            if pool_card.anti_draw_verdict == "anti_draw_split_30"
            else "传统足彩提示虚热豪门鬼场，宜弃选或防冷"
        )
    elif pm_card.listed and pm_card.comparable_to_90m_had:
        primary = "polymarket"
        reason = "Polymarket 具备可比 90m_3way 流动性（支持只读影子观察）"
    elif jingcai.listed and jingcai.sale_state == "on_sale":
        primary = "jingcai"
        reason = "仅竞彩在售，按税后 EV_lower 与配腿规则决策"

    raw_mc = detail["match_code"]
    return ThreeVenueRoutingView(
        fixture_id=fixture_id,
        match_code=str(raw_mc) if raw_mc is not None else None,
        home_team=str(detail["home_team"]),
        away_team=str(detail["away_team"]),
        competition=str(detail["competition_name"]),
        kickoff_utc=ko_str,
        as_of=moment,
        recommended_primary_venue=primary,
        summary_reason=reason,
        jingcai=jingcai,
        pool=pool_card,
        polymarket=pm_card,
    )


def build_had_quote_verdict_view(
    fixture_id: int,
    db: DbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="决策时点(UTC ISO);默认现在")
    ] = None,
    freshness_seconds: Annotated[
        float, Query(ge=0, description="源新鲜度上限(秒),工程初值300")
    ] = DEFAULT_FRESHNESS_SECONDS,
    max_pair_gap_seconds: Annotated[
        float, Query(ge=0, description="两源时差上限(秒),工程初值300")
    ] = DEFAULT_PAIR_GAP_SECONDS,
) -> HadQuoteVerdictView:
    """Evaluate point-in-time HAD quote evidence verdict for a fixture."""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    with corpus_duckdb.reader() as duck_con:
        # 票 07：请求域构造 reader（sid 解析注入）
        moment = as_of or datetime.now(UTC).isoformat(timespec="seconds")
        verdict = bind_quote_reads(
            db,
            duck_con,
            # 身份边界（批 1）：只认判定时刻已确认的身份（as-of）
            mapping.confirmed_sid_resolver(db, as_of=moment),
        ).adjudicate_had_quote(
            fixture_id,
            moment,
            freshness_seconds=freshness_seconds,
            max_pair_gap_seconds=max_pair_gap_seconds,
        )
    return HadQuoteVerdictView(
        fixture_id=verdict.fixture_id,
        as_of=verdict.as_of,
        kickoff_utc=verdict.kickoff_utc,
        status=verdict.status,
        reasons=verdict.reasons,
        sale_state=verdict.sale_state,
        single_eligible=verdict.single_eligible,
        jc_odds=verdict.jc_odds,
        jc_source_updated_at=verdict.jc_source_updated_at,
        jc_age_seconds=verdict.jc_age_seconds,
        jc_observed_at=verdict.jc_observed_at,
        jc_observed_age_seconds=verdict.jc_observed_age_seconds,
        sale_observed_at=verdict.sale_observed_at,
        sale_age_seconds=verdict.sale_age_seconds,
        eu_books=verdict.eu_books,
        eu_probabilities=verdict.eu_probabilities,
        eu_fair_odds=verdict.eu_fair_odds,
        eu_source_updated_at=verdict.eu_source_updated_at,
        eu_age_seconds=verdict.eu_age_seconds,
        pair_gap_seconds=verdict.pair_gap_seconds,
        sources=verdict.sources,
    )
