/**
 * Strictly-typed URL search parameter validators for 100% of GoalX routes (D-7.2).
 *
 * Output objects omit undefined keys cleanly for ``exactOptionalPropertyTypes``.
 * Note: Page-level ``useSearch`` / ``navigate({ search })`` wiring is delivered with
 * Wave 2's shell and route migration.
 */

type RawSearch = Record<string, unknown>;

function optionalString(raw: unknown): string | undefined {
	if (typeof raw !== "string") return undefined;
	const trimmed = raw.trim();
	return trimmed.length > 0 ? trimmed : undefined;
}

function optionalDate(raw: unknown): string | undefined {
	const value = optionalString(raw);
	if (value === undefined) return undefined;
	const match = /^(\d{4})-(\d{2})-(\d{2})$/u.exec(value);
	if (!match) return undefined;
	const year = Number(match[1]);
	const month = Number(match[2]);
	const day = Number(match[3]);
	const date = new Date(Date.UTC(year, month - 1, day));
	if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) {
		return undefined;
	}
	return value;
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
}

export function validateFixtureDetailSearch(search: RawSearch): FixtureDetailSearch {
	const out: FixtureDetailSearch = {};
	const tab = optionalEnum(search["tab"], ["summary", "odds", "matrix", "evidence", "notes"] as const);
	if (tab !== undefined) out.tab = tab;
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
}

export function validateMarketPoolSearch(search: RawSearch): MarketPoolSearch {
	const out: MarketPoolSearch = {};
	const period = optionalString(search["period"]);
	if (period !== undefined) out.period = period;
	const market = optionalEnum(search["market"], ["ttt14", "pick9"] as const);
	if (market !== undefined) out.market = market;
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
}

export function validateReviewSearch(search: RawSearch): ReviewSearch {
	const out: ReviewSearch = {};
	const tab = optionalEnum(search["tab"], ["queue", "blind"] as const);
	if (tab !== undefined) out.tab = tab;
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

export type DeskView = "triage" | "all" | "had" | "goals" | "pool" | "pool4" | "polymarket";

export interface DeskSearch {
	view?: DeskView;
	date?: string;
	league?: string;
	days?: number;
	q?: string;
	market?: MarketGoalsKind | MarketPoolKind;
	mode?: MarketHadMode;
	period?: string;
}

export function validateDeskSearch(search: RawSearch): DeskSearch {
	const out: DeskSearch = {};
	const view = optionalEnum(search["view"], ["triage", "all", "had", "goals", "pool", "pool4", "polymarket"] as const);
	if (view !== undefined) out.view = view;
	const date = optionalDate(search["date"]);
	if (date !== undefined) out.date = date;
	const league = optionalString(search["league"]);
	if (league !== undefined) out.league = league;
	const days = optionalPositiveInt(search["days"]);
	if (days !== undefined && days <= 14) out.days = days;
	const q = optionalString(search["q"]);
	if (q !== undefined) out.q = q;
	const market = optionalEnum(search["market"], ["ttg", "crs", "ttt14", "pick9"] as const);
	if (market !== undefined) out.market = market;
	const mode = optionalEnum(search["mode"], ["had", "hhad", "all"] as const);
	if (mode !== undefined) out.mode = mode;
	const period = optionalString(search["period"]);
	if (period !== undefined) out.period = period;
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
}

export function validateLabSearch(search: RawSearch): LabSearch {
	const out: LabSearch = {};
	const tab = optionalEnum(search["tab"], ["lifecycle", "calibration", "review"] as const);
	if (tab !== undefined) out.tab = tab;
	const runId = optionalPositiveInt(search["runId"]);
	if (runId !== undefined) out.runId = runId;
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
