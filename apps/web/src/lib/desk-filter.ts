/**
 * Pure desk filter, bilingual competition search, facet counting, and dynamic
 * Venue Lens resolution (MD-06 / M-3 / Ex-3).
 */

import type { TodayFixture } from "../api/types";
import type { DeskSortKey, DeskTierFilter, DeskVenueFilter } from "./route-search";

export type VenueLens = "cross_venue" | "sporttery" | "polymarket";

export const TIER1_LEAGUES: readonly string[] = ["英超", "西甲", "德甲", "意甲", "法甲", "欧冠杯", "欧罗巴杯"];

export const CORPUS_15_LEAGUES: readonly string[] = [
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
	"欧冠杯",
	"欧罗巴杯",
];

const LEAGUE_ALIASES: Record<string, readonly string[]> = {
	英超: ["epl", "premier league", "eng"],
	西甲: ["laliga", "la liga", "esp"],
	德甲: ["bundesliga", "ger"],
	意甲: ["serie a", "seriea", "ita"],
	法甲: ["ligue 1", "ligue1", "fra"],
	欧冠杯: ["ucl", "champions league", "欧冠"],
	欧罗巴杯: ["uel", "europa league", "欧联", "欧罗巴"],
	英冠: ["efl", "championship"],
	荷甲: ["eredivisie", "ned"],
	葡超: ["primeira", "liga portugal", "por"],
	土超: ["super lig", "tur"],
	比甲: ["jupiler", "bel"],
	苏超: ["spfl", "scotland"],
	瑞超: ["allsvenskan", "瑞典超", "swe"],
	挪超: ["eliteserien", "nor"],
	日职: ["j1", "j-league"],
	美职: ["mls"],
	墨超: ["liga mx"],
};

export interface CompetitionFacet {
	readonly competition: string;
	readonly totalCount: number;
	readonly positiveEdgeCount: number;
}

export function resolveVenueLens(venue: DeskVenueFilter | undefined): VenueLens {
	if (venue === "polymarket") return "polymarket";
	if (venue === "sporttery" || venue === "single" || venue === "pool_listed") return "sporttery";
	return "cross_venue";
}

export function matchesLeagueQuery(competition: string, query: string): boolean {
	const q = query.trim().toLowerCase();
	if (!q) return true;
	if (competition.toLowerCase().includes(q)) return true;
	const aliases = LEAGUE_ALIASES[competition] ?? [];
	return aliases.some((alias) => alias.toLowerCase().includes(q));
}

export function parseLeaguesParam(raw: string | undefined): string[] {
	if (!raw) return [];
	return raw
		.split(",")
		.map((s) => s.trim())
		.filter((s) => s.length > 0);
}

export function serializeLeaguesParam(leagues: readonly string[]): string | undefined {
	const unique = Array.from(new Set(leagues.map((s) => s.trim()).filter((s) => s.length > 0)));
	return unique.length > 0 ? unique.join(",") : undefined;
}

export function hasEligibleAnchorForEdge(row: TodayFixture): boolean {
	if (row.competition_liquidity_tier !== "non_core") return true;
	return (
		row.anchor_tier !== null &&
		row.anchor_tier !== undefined &&
		row.anchor_tier !== "soft_only" &&
		row.anchor_tier !== "none"
	);
}

export function isPositiveEdgeCandidate(row: TodayFixture): boolean {
	const iv = row.ev_interval;
	if (iv?.eligible && !iv.adverse_selection_trap && iv.ev_lower > 0) return true;
	if (!hasEligibleAnchorForEdge(row)) return false;
	const pmEdge = row.polymarket_listing?.comparable_to_90m_had ? row.polymarket_listing.net_edge_500 : null;
	return pmEdge !== null && pmEdge !== undefined && pmEdge > 0;
}

export function isFixtureClosed(row: TodayFixture, nowMs: number, venue: DeskVenueFilter | undefined): boolean {
	if (row.home_goals !== null && row.home_goals !== undefined) return true;
	if (row.result_void === true) return true;
	const koMs = new Date(row.kickoff_utc).getTime();
	if (Number.isFinite(koMs) && koMs <= nowMs) return true;
	const isSportteryLens = venue === "sporttery" || venue === "single";
	if (isSportteryLens && row.had_quote?.sale_state === "stopped") return true;
	if (venue === "all" || venue === undefined) {
		const hasPm = row.polymarket_listing !== null && row.polymarket_listing !== undefined;
		if (!hasPm && row.had_quote?.sale_state === "stopped") return true;
	}
	return false;
}

export function matchesVenue(row: TodayFixture, venue: DeskVenueFilter | undefined): boolean {
	if (!venue || venue === "all") return true;
	const hasSporttery = row.sporttery_listing !== null && row.sporttery_listing !== undefined;
	const hasPm = row.polymarket_listing !== null && row.polymarket_listing !== undefined;
	if (venue === "sporttery") return hasSporttery;
	if (venue === "single") return Boolean(row.sporttery_listing?.is_single);
	if (venue === "pool_listed") return (row.pool_listings?.length ?? 0) > 0;
	if (venue === "polymarket") return hasPm;
	return hasSporttery && hasPm && Boolean(row.polymarket_listing?.comparable_to_90m_had);
}

export function buildCompetitionFacets(rows: readonly TodayFixture[]): CompetitionFacet[] {
	const map = new Map<string, { total: number; edge: number }>();
	for (const row of rows) {
		const prev = map.get(row.competition) ?? { total: 0, edge: 0 };
		prev.total += 1;
		if (isPositiveEdgeCandidate(row)) prev.edge += 1;
		map.set(row.competition, prev);
	}
	return Array.from(map.entries())
		.map(([competition, counts]) => ({
			competition,
			totalCount: counts.total,
			positiveEdgeCount: counts.edge,
		}))
		.sort(
			(a, b) =>
				b.positiveEdgeCount - a.positiveEdgeCount ||
				b.totalCount - a.totalCount ||
				a.competition.localeCompare(b.competition, "zh-CN"),
		);
}

function liquidityRank(row: TodayFixture): number {
	const tierScore =
		row.competition_liquidity_tier === "tier1"
			? 300
			: row.competition_liquidity_tier === "corpus_secondary"
				? 200
				: 100;
	const anchorScore =
		row.anchor_tier === "pinnacle"
			? 40
			: row.anchor_tier === "crown_fallback"
				? 30
				: row.anchor_tier === "sbobet_fallback"
					? 20
					: row.anchor_tier === "soft_only"
						? 10
						: 0;
	return tierScore + anchorScore + (row.books ?? 0);
}

export interface DeskFilterInput {
	readonly venue?: DeskVenueFilter | undefined;
	readonly tier?: DeskTierFilter | undefined;
	readonly leagues?: readonly string[] | undefined;
	readonly hideClosed?: boolean | undefined;
	readonly onlyEdge?: boolean | undefined;
	readonly sort?: DeskSortKey | undefined;
	readonly q?: string | undefined;
	readonly nowMs: number;
}

export interface DeskFilterResult {
	readonly rows: TodayFixture[];
	readonly collapsedClosedCount: number;
	readonly facets: CompetitionFacet[];
}

export function applyDeskFilters(sourceRows: readonly TodayFixture[], input: DeskFilterInput): DeskFilterResult {
	const venue = input.venue ?? "all";
	const tier = input.tier ?? "all";
	const selectedLeagues = new Set(input.leagues ?? []);
	const hideClosed = input.hideClosed !== false;
	const onlyEdge = input.onlyEdge === true;
	const sort = input.sort ?? "ev_lower";
	const q = (input.q ?? "").trim().toLowerCase();

	const venueMatched = sourceRows.filter((row) => matchesVenue(row, venue));
	const facets = buildCompetitionFacets(venueMatched);

	let collapsedClosedCount = 0;
	const filtered: TodayFixture[] = [];

	for (const row of venueMatched) {
		if (tier === "tier1" && row.competition_liquidity_tier !== "tier1") continue;
		if (tier === "corpus15" && row.competition_liquidity_tier === "non_core") continue;
		if (selectedLeagues.size > 0 && !selectedLeagues.has(row.competition)) continue;
		if (q) {
			const hay = `${row.match_code ?? ""} ${row.competition} ${row.home_team} ${row.away_team}`.toLowerCase();
			if (!hay.includes(q) && !matchesLeagueQuery(row.competition, q)) continue;
		}
		if (onlyEdge && !isPositiveEdgeCandidate(row)) continue;
		if (hideClosed && isFixtureClosed(row, input.nowMs, venue)) {
			collapsedClosedCount += 1;
			continue;
		}
		filtered.push(row);
	}

	const sorted = [...filtered].sort((a, b) => {
		if (sort === "ev_lower") {
			const ea = a.ev_interval?.ev_lower ?? Number.NEGATIVE_INFINITY;
			const eb = b.ev_interval?.ev_lower ?? Number.NEGATIVE_INFINITY;
			if (ea !== eb) return eb - ea;
		} else if (sort === "drift") {
			const da = a.stale_line?.drift !== null && a.stale_line?.drift !== undefined ? Math.abs(a.stale_line.drift) : -1;
			const db = b.stale_line?.drift !== null && b.stale_line?.drift !== undefined ? Math.abs(b.stale_line.drift) : -1;
			if (da !== db) return db - da;
		} else if (sort === "liquidity") {
			const la = liquidityRank(a);
			const lb = liquidityRank(b);
			if (la !== lb) return lb - la;
		}
		return (
			a.kickoff_utc.localeCompare(b.kickoff_utc) || (a.match_code ?? "").localeCompare(b.match_code ?? "", "zh-CN")
		);
	});

	return { rows: sorted, collapsedClosedCount, facets };
}
