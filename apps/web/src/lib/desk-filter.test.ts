import { describe, expect, it } from "vitest";
import type { TodayFixture } from "../api/types";
import {
	applyDeskFilters,
	buildCompetitionFacets,
	matchesLeagueQuery,
	parseLeaguesParam,
	resolveVenueLens,
	serializeLeaguesParam,
} from "./desk-filter";

function makeRow(overrides: Partial<TodayFixture> & { fixture_id: number }): TodayFixture {
	return {
		match_code: `周六00${overrides.fixture_id}`,
		business_date: "2026-12-27",
		competition: "英超",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		home_team: "主队",
		away_team: "客队",
		kickoff_utc: "2026-12-27T18:00:00Z",
		is_single: true,
		joined: true,
		jc_odds: { h: 2.0, d: 3.3, a: 3.5 },
		jc_updated_at: "2026-12-27T10:00:00Z",
		books: 6,
		eu_prob: { h: 0.45, d: 0.27, a: 0.28 },
		fair_prob: { h: 0.46, d: 0.27, a: 0.27 },
		anchor_tier: "pinnacle",
		ev: { h: 0.02, d: -0.1, a: -0.05 },
		flags: [],
		had_quote: {
			as_of: "2026-12-27T10:00:00Z",
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			eu_books: 6,
		},
		trajectory_24h: [],
		trajectory_selection: "h",
		trajectory_market: "had",
		sporttery_listing: {
			match_code: `周六00${overrides.fixture_id}`,
			business_date: "2026-12-27",
			is_single: true,
			sale_stop_utc: "2026-12-27T14:00:00Z",
			had_odds: { h: 2.0, d: 3.3, a: 3.5 },
		},
		pool_listings: [],
		polymarket_listing: null,
		lineup_confirmed: false,
		adverse_selection_trap: false,
		...overrides,
	};
}

describe("desk-filter pure helpers (MD-06 / Ex-3)", () => {
	it("resolves dynamic Venue Lenses from venue filter", () => {
		expect(resolveVenueLens(undefined)).toBe("cross_venue");
		expect(resolveVenueLens("all")).toBe("cross_venue");
		expect(resolveVenueLens("dual")).toBe("cross_venue");
		expect(resolveVenueLens("sporttery")).toBe("sporttery");
		expect(resolveVenueLens("single")).toBe("sporttery");
		expect(resolveVenueLens("pool_listed")).toBe("sporttery");
		expect(resolveVenueLens("polymarket")).toBe("polymarket");
	});

	it("supports bilingual competition alias matching and param round-trip", () => {
		expect(matchesLeagueQuery("英超", "EPL")).toBe(true);
		expect(matchesLeagueQuery("欧冠杯", "ucl")).toBe(true);
		expect(matchesLeagueQuery("德甲", "bundesliga")).toBe(true);
		expect(matchesLeagueQuery("英超", "serie a")).toBe(false);
		expect(parseLeaguesParam("英超, 德甲 ,")).toEqual(["英超", "德甲"]);
		expect(serializeLeaguesParam(["英超", "英超", "西甲"])).toBe("英超,西甲");
		expect(serializeLeaguesParam([])).toBeUndefined();
	});

	it("folds closed fixtures, computes facets, filters edge/tier/venue, and sorts", () => {
		const nowMs = new Date("2026-12-27T12:00:00Z").getTime();
		const rows = [
			makeRow({
				fixture_id: 1,
				competition: "英超",
				books: 10,
				ev_interval: {
					selection: "h",
					market_code: "had",
					ev_point: 0.04,
					ev_lower: 0.02,
					ev_upper: 0.06,
					sigma_p: 0.01,
					eligible: true,
					adverse_selection_trap: false,
				},
				stale_line: {
					as_of: "2026-12-27T11:55:00Z",
					jc_last_move: "2026-12-27T09:00:00Z",
					minutes_since_move: 175,
					drift: 0.03,
				},
			}),
			makeRow({
				fixture_id: 2,
				competition: "英超",
				kickoff_utc: "2026-12-27T09:00:00Z",
				home_goals: 2,
				away_goals: 1,
			}),
			makeRow({
				fixture_id: 3,
				competition: "西甲",
				sporttery_listing: null,
				match_code: null,
				polymarket_listing: {
					market_count: 3,
					primary_semantics: "90m_3way",
					comparable_to_90m_had: true,
					best_outcome: "h",
					best_side_label: "Home Yes",
					vwap_500_price: 0.44,
					total_top5_depth_usdc: 8000,
					net_edge_500: 0.015,
					lag_seconds: -45,
					lag_status: "pm_leads",
					observed_at: "2026-12-27T11:59:00Z",
				},
			}),
		];

		const facets = buildCompetitionFacets(rows);
		expect(facets[0]).toEqual({ competition: "英超", totalCount: 2, positiveEdgeCount: 1 });
		expect(facets[1]).toEqual({ competition: "西甲", totalCount: 1, positiveEdgeCount: 1 });

		const hiddenClosed = applyDeskFilters(rows, { nowMs, hideClosed: true, sort: "ev_lower" });
		expect(hiddenClosed.collapsedClosedCount).toBe(1);
		expect(hiddenClosed.rows.map((r) => r.fixture_id)).toEqual([1, 3]);

		const onlyPm = applyDeskFilters(rows, { nowMs, venue: "polymarket", hideClosed: true });
		expect(onlyPm.rows.map((r) => r.fixture_id)).toEqual([3]);

		const onlyDual = applyDeskFilters(rows, { nowMs, venue: "dual", hideClosed: true });
		expect(onlyDual.rows).toHaveLength(0);

		const onlyEdge = applyDeskFilters(rows, { nowMs, onlyEdge: true, hideClosed: true });
		expect(onlyEdge.rows.map((r) => r.fixture_id)).toEqual([1, 3]);

		expect(applyDeskFilters(rows, { nowMs, venue: "single", hideClosed: true }).rows.map((r) => r.fixture_id)).toEqual([
			1,
		]);
		expect(applyDeskFilters(rows, { nowMs, venue: "pool_listed", hideClosed: true }).rows).toHaveLength(0);
		expect(applyDeskFilters(rows, { nowMs, tier: "tier1", hideClosed: true }).rows).toHaveLength(2);
		expect(
			applyDeskFilters(rows, { nowMs, tier: "corpus15", q: "epl", hideClosed: true }).rows.map((r) => r.fixture_id),
		).toEqual([1]);
		expect(applyDeskFilters(rows, { nowMs, sort: "drift", hideClosed: true }).rows[0]?.fixture_id).toBe(1);
		expect(applyDeskFilters(rows, { nowMs, sort: "liquidity", hideClosed: true }).rows[0]?.fixture_id).toBe(1);
		expect(applyDeskFilters(rows, { nowMs, sort: "kickoff", hideClosed: true }).rows).toHaveLength(2);
	});

	it("handles secondary/other liquidity tiers, fallback anchor tiers, leagues filter, and pm_leads sort", () => {
		const nowMs = new Date("2026-12-27T12:00:00Z").getTime();
		const extraRows: TodayFixture[] = [
			makeRow({
				fixture_id: 11,
				competition: "荷甲",
				competition_liquidity_tier: "corpus_secondary",
				anchor_tier: "crown_fallback",
				books: 4,
				sporttery_listing: null,
				had_quote: {
					as_of: "2026-12-27T10:00:00Z",
					status: "valid",
					reasons: [],
					sale_state: "stopped",
					single_eligible: false,
					eu_books: 4,
				},
			}),
			makeRow({
				fixture_id: 12,
				competition: "友谊赛",
				competition_liquidity_tier: "non_core",
				anchor_tier: "sbobet_fallback",
				books: 3,
				ev_interval: {
					selection: "h",
					market_code: "had",
					ev_point: 0.01,
					ev_lower: -0.02,
					ev_upper: 0.04,
					sigma_p: 0.01,
					eligible: false,
					adverse_selection_trap: false,
				},
			}),
			makeRow({
				fixture_id: 13,
				competition: "日职",
				competition_liquidity_tier: "non_core",
				anchor_tier: "soft_only",
				books: 2,
			}),
			makeRow({
				fixture_id: 14,
				competition: "中超",
				competition_liquidity_tier: "non_core",
				anchor_tier: "none",
				books: 1,
				flags: ["stopped"],
				polymarket_listing: {
					market_count: 3,
					primary_semantics: "90m_3way",
					comparable_to_90m_had: true,
					best_outcome: "d",
					best_side_label: "Draw Yes",
					vwap_500_price: 0.3,
					total_top5_depth_usdc: 500,
					net_edge_500: -0.01,
					lag_seconds: 10,
					lag_status: "aligned",
					observed_at: "2026-12-27T11:59:00Z",
				},
			}),
		];

		// Row 11 is stopped with no PM listing -> folded; row 14 has PM listing -> kept
		const filtered = applyDeskFilters(extraRows, { nowMs, hideClosed: true, sort: "liquidity" });
		expect(filtered.collapsedClosedCount).toBe(1);
		expect(filtered.rows.map((r) => r.fixture_id)).toEqual([12, 13, 14]);

		const byLeague = applyDeskFilters(extraRows, { nowMs, hideClosed: false, leagues: ["荷甲", "中超"] });
		expect(byLeague.rows.map((r) => r.fixture_id)).toEqual([11, 14]);

		const byTierNon15 = applyDeskFilters(extraRows, { nowMs, hideClosed: false, tier: "all" });
		expect(byTierNon15.rows).toHaveLength(4);
		expect(applyDeskFilters(extraRows, { nowMs, hideClosed: false, sort: "drift" }).rows).toHaveLength(4);
		expect(applyDeskFilters(extraRows, { nowMs, hideClosed: false, sort: "ev_lower" }).rows).toHaveLength(4);

		// Anchor firewall: non_core fixture with soft_only anchor must NOT count as positive edge even with PM net_edge_500 > 0
		const nonCoreSoft = makeRow({
			fixture_id: 15,
			competition_liquidity_tier: "non_core",
			anchor_tier: "soft_only",
			ev_interval: null,
			polymarket_listing: {
				market_count: 3,
				primary_semantics: "90m_3way",
				comparable_to_90m_had: true,
				best_outcome: "h",
				best_side_label: "Home Yes",
				vwap_500_price: 0.4,
				total_top5_depth_usdc: 5000,
				net_edge_500: 0.05,
				lag_seconds: 15,
				lag_status: "followed",
				observed_at: "2026-12-27T11:59:00Z",
			},
		});
		expect(applyDeskFilters([nonCoreSoft], { nowMs, hideClosed: false, onlyEdge: true }).rows).toHaveLength(0);
	});
});
