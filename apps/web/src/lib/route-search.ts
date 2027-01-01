/**
 * Strictly-typed URL search parameter validators for 100% of GoalX routes (D-7.2).
 *
 * Output objects omit undefined keys cleanly for ``exactOptionalPropertyTypes``.
 * Note: Page-level ``useSearch`` / ``navigate({ search })`` wiring is delivered with
 * Wave 2's shell and route migration.
 */

import { isValidIsoDate } from "./ui";

type RawSearch = Record<string, unknown>;

function optionalString(raw: unknown): string | undefined {
	if (typeof raw !== "string") return undefined;
	const trimmed = raw.trim();
	return trimmed.length > 0 ? trimmed : undefined;
}

function optionalDate(raw: unknown): string | undefined {
	const value = optionalString(raw);
	return value !== undefined && isValidIsoDate(value) ? value : undefined;
}

function optionalPositiveInt(raw: unknown): number | undefined {
	if (typeof raw === "number") {
		return Number.isSafeInteger(raw) && raw > 0 ? raw : undefined;
	}
	if (typeof raw !== "string") return undefined;
	const trimmed = raw.trim();
	if (!/^[1-9]\d*$/u.test(trimmed)) return undefined;
	const num = Number(trimmed);
	return Number.isSafeInteger(num) && num > 0 ? num : undefined;
}

function optionalEnum<const T extends readonly string[]>(raw: unknown, allowed: T): T[number] | undefined {
	const value = optionalString(raw);
	return value !== undefined && (allowed as readonly string[]).includes(value) ? (value as T[number]) : undefined;
}

export function validateEmptySearch(_search: RawSearch): Record<string, never> {
	return {};
}

export interface FixturesSearch {
	date?: string;
	league?: string;
	days?: number;
	q?: string;
}

export function validateFixturesSearch(search: RawSearch): FixturesSearch {
	const out: FixturesSearch = {};
	const date = optionalDate(search["date"]);
	if (date !== undefined) out.date = date;
	const league = optionalString(search["league"]);
	if (league !== undefined) out.league = league;
	const days = optionalPositiveInt(search["days"]);
	if (days !== undefined && days <= 14) out.days = days;
	const q = optionalString(search["q"]);
	if (q !== undefined) out.q = q;
	return out;
}

export type FixtureDetailTab = "summary" | "odds" | "matrix" | "evidence" | "notes";

export interface FixtureDetailSearch {
	tab?: FixtureDetailTab;
	asOf?: string;
}

function optionalIsoTimestamp(raw: unknown): string | undefined {
	const value = optionalString(raw);
	if (value === undefined) return undefined;
	if (!/(?:Z|[+-]\d{2}:\d{2})$/u.test(value)) return undefined;
	const parsed = new Date(value);
	return Number.isNaN(parsed.getTime()) ? undefined : parsed.toISOString();
}

export function validateFixtureDetailSearch(search: RawSearch): FixtureDetailSearch {
	const out: FixtureDetailSearch = {};
	const tab = optionalEnum(search["tab"], ["summary", "odds", "matrix", "evidence", "notes"] as const);
	if (tab !== undefined) out.tab = tab;
	const asOf = optionalIsoTimestamp(search["asOf"]);
	if (asOf !== undefined) out.asOf = asOf;
	return out;
}

export type MarketHadMode = "had" | "hhad" | "all";

export interface MarketHadSearch {
	date?: string;
	league?: string;
	mode?: MarketHadMode;
}

export function validateMarketHadSearch(search: RawSearch): MarketHadSearch {
	const out: MarketHadSearch = {};
	const date = optionalDate(search["date"]);
	if (date !== undefined) out.date = date;
	const league = optionalString(search["league"]);
	if (league !== undefined) out.league = league;
	const mode = optionalEnum(search["mode"], ["had", "hhad", "all"] as const);
	if (mode !== undefined) out.mode = mode;
	return out;
}

export type MarketGoalsKind = "ttg" | "crs";

export interface MarketGoalsSearch {
	market?: MarketGoalsKind;
	date?: string;
}

export function validateMarketGoalsSearch(search: RawSearch): MarketGoalsSearch {
	const out: MarketGoalsSearch = {};
	const market = optionalEnum(search["market"], ["ttg", "crs"] as const);
	if (market !== undefined) out.market = market;
	const date = optionalDate(search["date"]);
	if (date !== undefined) out.date = date;
	return out;
}

export type MarketPoolKind = "ttt14" | "pick9";

export interface MarketPoolSearch {
	period?: string;
	market?: MarketPoolKind;
	poolGame?: MarketPoolKind;
}

export function validateMarketPoolSearch(search: RawSearch): MarketPoolSearch {
	const out: MarketPoolSearch = {};
	const period = optionalString(search["period"]);
	if (period !== undefined) out.period = period;
	const market = optionalEnum(search["market"], ["ttt14", "pick9"] as const);
	if (market !== undefined) out.market = market;
	const poolGame = optionalEnum(search["poolGame"], ["ttt14", "pick9"] as const);
	if (poolGame !== undefined) out.poolGame = poolGame;
	return out;
}

export interface MarketPool4Search {
	period?: string;
}

export function validateMarketPool4Search(search: RawSearch): MarketPool4Search {
	const out: MarketPool4Search = {};
	const period = optionalString(search["period"]);
	if (period !== undefined) out.period = period;
	return out;
}

export type AccountModeFilter = "paper" | "live" | "all";
export type HistoryRangeFilter = "7d" | "30d" | "90d" | "all";

export interface HistorySearch {
	mode?: AccountModeFilter;
	range?: HistoryRangeFilter;
	competition?: string;
}

export function validateHistorySearch(search: RawSearch): HistorySearch {
	const out: HistorySearch = {};
	const mode = optionalEnum(search["mode"], ["paper", "live", "all"] as const);
	if (mode !== undefined) out.mode = mode;
	const range = optionalEnum(search["range"], ["7d", "30d", "90d", "all"] as const);
	if (range !== undefined) out.range = range;
	const competition = optionalString(search["competition"]);
	if (competition !== undefined) out.competition = competition;
	return out;
}

export interface GlossarySearch {
	q?: string;
}

export function validateGlossarySearch(search: RawSearch): GlossarySearch {
	const out: GlossarySearch = {};
	const q = optionalString(search["q"]);
	if (q !== undefined) out.q = q;
	return out;
}

export type ReviewTab = "queue" | "blind";

export interface ReviewSearch {
	tab?: ReviewTab;
	fixtureId?: number;
}

export function validateReviewSearch(search: RawSearch): ReviewSearch {
	const out: ReviewSearch = {};
	const tab = optionalEnum(search["tab"], ["queue", "blind"] as const);
	if (tab !== undefined) out.tab = tab;
	const fixtureId = optionalPositiveInt(search["fixtureId"]);
	if (fixtureId !== undefined) out.fixtureId = fixtureId;
	return out;
}

export type BetsStatusFilter = "open" | "settled" | "all";

export interface BetsSearch {
	mode?: AccountModeFilter;
	status?: BetsStatusFilter;
}

export function validateBetsSearch(search: RawSearch): BetsSearch {
	const out: BetsSearch = {};
	const mode = optionalEnum(search["mode"], ["paper", "live", "all"] as const);
	if (mode !== undefined) out.mode = mode;
	const status = optionalEnum(search["status"], ["open", "settled", "all"] as const);
	if (status !== undefined) out.status = status;
	return out;
}

export type ValidationTab = "progress" | "backtests" | "clv";

export interface ValidationSearch {
	runId?: number;
	tab?: ValidationTab;
}

export function validateValidationSearch(search: RawSearch): ValidationSearch {
	const out: ValidationSearch = {};
	const runId = optionalPositiveInt(search["runId"]);
	if (runId !== undefined) out.runId = runId;
	const tab = optionalEnum(search["tab"], ["progress", "backtests", "clv"] as const);
	if (tab !== undefined) out.tab = tab;
	return out;
}

export type DeskView = "tape" | "triage" | "pool";
export type DeskVenueFilter = "all" | "sporttery" | "single" | "pool_listed" | "polymarket" | "dual";
export type DeskTierFilter = "all" | "tier1" | "corpus15";
export type DeskMarketGroup = "had_hhad" | "goals";
export type DeskWindowMode = "6h" | "24h" | "72h" | "day";
export type DeskSortKey = "ev_lower" | "kickoff" | "drift" | "liquidity";
export type DeskPoolGame = "ttt14_pick9" | "ttt14" | "pick9" | "goals4" | "htft6";

export interface DeskSearch {
	view?: DeskView;
	venue?: DeskVenueFilter;
	tier?: DeskTierFilter;
	leagues?: string;
	marketGroup?: DeskMarketGroup;
	window?: DeskWindowMode;
	date?: string;
	league?: string;
	days?: number;
	hideClosed?: boolean;
	onlyEdge?: boolean;
	sort?: DeskSortKey;
	q?: string;
	poolGame?: DeskPoolGame;
	market?: MarketGoalsKind | MarketPoolKind;
	mode?: MarketHadMode;
	period?: string;
	asOf?: string;
}

function optionalBoolean(raw: unknown): boolean | undefined {
	if (typeof raw === "boolean") return raw;
	if (raw === "true" || raw === "1") return true;
	if (raw === "false" || raw === "0") return false;
	return undefined;
}

export function validateDeskSearch(search: RawSearch): DeskSearch {
	const out: DeskSearch = {};
	const rawView = optionalString(search["view"]);
	if (rawView === "tape" || rawView === "triage" || rawView === "pool") {
		out.view = rawView;
	} else if (rawView === "all") {
		out.view = "tape";
	} else if (rawView === "had") {
		out.view = "tape";
		out.venue = "sporttery";
		out.marketGroup = "had_hhad";
	} else if (rawView === "goals") {
		out.view = "tape";
		out.venue = "sporttery";
		out.marketGroup = "goals";
	} else if (rawView === "polymarket") {
		out.view = "tape";
		out.venue = "polymarket";
	} else if (rawView === "pool4") {
		out.view = "pool";
		out.poolGame = "goals4";
	}

	const venue = optionalEnum(search["venue"], [
		"all",
		"sporttery",
		"single",
		"pool_listed",
		"polymarket",
		"dual",
	] as const);
	if (venue !== undefined) out.venue = venue;

	const tier = optionalEnum(search["tier"], ["all", "tier1", "corpus15"] as const);
	if (tier !== undefined) out.tier = tier;

	const leagues = optionalString(search["leagues"]);
	const league = optionalString(search["league"]);
	if (leagues !== undefined) {
		out.leagues = leagues;
	} else if (league !== undefined) {
		out.leagues = league;
	}
	if (league !== undefined) out.league = league;

	const marketGroup = optionalEnum(search["marketGroup"], ["had_hhad", "goals"] as const);
	if (marketGroup !== undefined) out.marketGroup = marketGroup;

	const windowMode = optionalEnum(search["window"], ["6h", "24h", "72h", "day"] as const);
	if (windowMode !== undefined) out.window = windowMode;

	const date = optionalDate(search["date"]);
	if (date !== undefined) out.date = date;

	const days = optionalPositiveInt(search["days"]);
	if (days !== undefined && days <= 14) out.days = days;

	const hideClosed = optionalBoolean(search["hideClosed"]);
	if (hideClosed !== undefined) out.hideClosed = hideClosed;

	const onlyEdge = optionalBoolean(search["onlyEdge"]);
	if (onlyEdge !== undefined) out.onlyEdge = onlyEdge;

	const sort = optionalEnum(search["sort"], ["ev_lower", "kickoff", "drift", "liquidity"] as const);
	if (sort !== undefined) out.sort = sort;

	const q = optionalString(search["q"]);
	if (q !== undefined) out.q = q;

	const poolGame = optionalEnum(search["poolGame"], ["ttt14_pick9", "ttt14", "pick9", "goals4", "htft6"] as const);
	if (poolGame !== undefined) out.poolGame = poolGame;

	const market = optionalEnum(search["market"], ["ttg", "crs", "ttt14", "pick9"] as const);
	if (market !== undefined) out.market = market;

	const mode = optionalEnum(search["mode"], ["had", "hhad", "all"] as const);
	if (mode !== undefined) out.mode = mode;

	const period = optionalString(search["period"]);
	if (period !== undefined) out.period = period;

	const asOf = optionalIsoTimestamp(search["asOf"]);
	if (asOf !== undefined) out.asOf = asOf;
	return out;
}

/**
 * Sanitize DeskSearch keys so view-specific query params never leak across
 * `/desk` tabs or back from `/fixtures/$id`.
 */
export function sanitizeDeskSearchForView(search: DeskSearch, targetView?: DeskView): DeskSearch {
	const view: DeskView = targetView ?? search.view ?? "tape";
	const out: DeskSearch = { view };
	if (search.asOf !== undefined) out.asOf = search.asOf;

	if (view === "pool") {
		if (search.poolGame !== undefined) out.poolGame = search.poolGame;
		if (search.market === "ttt14" || search.market === "pick9") out.market = search.market;
		if (search.period !== undefined) out.period = search.period;
		return out;
	}

	if (view === "triage") {
		return out;
	}

	if (search.venue !== undefined) out.venue = search.venue;
	if (search.tier !== undefined) out.tier = search.tier;
	if (search.leagues !== undefined) out.leagues = search.leagues;
	if (search.league !== undefined) out.league = search.league;
	if (search.marketGroup !== undefined) out.marketGroup = search.marketGroup;
	if (search.window !== undefined) out.window = search.window;
	if (search.date !== undefined) out.date = search.date;
	if (search.days !== undefined) out.days = search.days;
	if (search.hideClosed !== undefined) out.hideClosed = search.hideClosed;
	if (search.onlyEdge !== undefined) out.onlyEdge = search.onlyEdge;
	if (search.sort !== undefined) out.sort = search.sort;
	if (search.q !== undefined) out.q = search.q;
	if (search.mode !== undefined) out.mode = search.mode;
	if (search.market === "ttg" || search.market === "crs") out.market = search.market;
	return out;
}

export type PortfolioTab = "lifecycle" | "history" | "ledger" | "attribution";

export interface PortfolioSearch {
	tab?: PortfolioTab;
	mode?: AccountModeFilter;
	status?: BetsStatusFilter;
	range?: HistoryRangeFilter;
	competition?: string;
}

export function validatePortfolioSearch(search: RawSearch): PortfolioSearch {
	const out: PortfolioSearch = {};
	const tab = optionalEnum(search["tab"], ["lifecycle", "history", "ledger", "attribution"] as const);
	if (tab !== undefined) out.tab = tab;
	const mode = optionalEnum(search["mode"], ["paper", "live", "all"] as const);
	if (mode !== undefined) out.mode = mode;
	const status = optionalEnum(search["status"], ["open", "settled", "all"] as const);
	if (status !== undefined) out.status = status;
	const range = optionalEnum(search["range"], ["7d", "30d", "90d", "all"] as const);
	if (range !== undefined) out.range = range;
	const competition = optionalString(search["competition"]);
	if (competition !== undefined) out.competition = competition;
	return out;
}

export type LabTab = "lifecycle" | "calibration" | "review";

export interface LabSearch {
	tab?: LabTab;
	runId?: number;
	fixtureId?: number;
}

export function validateLabSearch(search: RawSearch): LabSearch {
	const out: LabSearch = {};
	const tab = optionalEnum(search["tab"], ["lifecycle", "calibration", "review"] as const);
	if (tab !== undefined) out.tab = tab;
	const runId = optionalPositiveInt(search["runId"]);
	if (runId !== undefined) out.runId = runId;
	const fixtureId = optionalPositiveInt(search["fixtureId"]);
	if (fixtureId !== undefined) out.fixtureId = fixtureId;
	return out;
}

export type OpsTab = "sentinel" | "anchors" | "adjudication";

export interface OpsSearch {
	tab?: OpsTab;
}

export function validateOpsSearch(search: RawSearch): OpsSearch {
	const out: OpsSearch = {};
	const tab = optionalEnum(search["tab"], ["sentinel", "anchors", "adjudication"] as const);
	if (tab !== undefined) out.tab = tab;
	return out;
}
