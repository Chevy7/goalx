/**
 * Pure Jingcai tax-group exposure & ticket command helpers (MD-02 / Ex-1).
 *
 * Mirrors backend `betting/tax_cliff.py` rule:
 * - Tax group = max(match_code.business_date) across legs (falling back to
 *   Asia/Shanghai kickoff calendar date when business_date is absent).
 * - Two legs on the same fixture are mutually exclusive iff no 90m scoreline
 *   can satisfy both simultaneously.
 * - Paper mode never consumes live tax-free headroom.
 */

import type { UnifiedLeg } from "./basket-types";
import { SELECTION_LABELS } from "./ui";

export const TAX_FREE_THRESHOLD_CNY = 10_000;

export interface TaxLegLike {
	readonly fixture_id: number;
	readonly market_code: string;
	readonly selection_code: string;
	readonly goal_line?: number | null | undefined;
}

export interface OpenLiveTaxBetLike {
	readonly bet_id: number;
	readonly tax_group: string;
	readonly stake: number;
	readonly gross_prize: number;
	readonly legs: readonly TaxLegLike[];
}

const SHANGHAI_DATE_FMT = new Intl.DateTimeFormat("en-CA", {
	timeZone: "Asia/Shanghai",
	year: "numeric",
	month: "2-digit",
	day: "2-digit",
});

const SCORE_DETERMINED = new Set(["had", "hhad", "ttg", "crs"]);

const SAMPLE_SCORELINES: readonly (readonly [number, number])[] = (() => {
	const seen = new Set<string>();
	const out: (readonly [number, number])[] = [];
	const push = (h: number, a: number) => {
		const k = `${h}:${a}`;
		if (!seen.has(k)) {
			seen.add(k);
			out.push([h, a]);
		}
	};
	for (let h = 0; h < 8; h += 1) {
		for (let a = 0; a < 8; a += 1) {
			push(h, a);
		}
	}
	for (const [h, a] of [
		[6, 0],
		[6, 3],
		[5, 3],
		[0, 6],
		[3, 6],
		[3, 5],
		[4, 4],
		[5, 5],
		[10, 0],
		[0, 10],
	] as const) {
		push(h, a);
	}
	return out;
})();

const CRS_EXACT = new Set([
	"0:0",
	"0:1",
	"0:2",
	"0:3",
	"0:4",
	"0:5",
	"1:0",
	"1:1",
	"1:2",
	"1:3",
	"1:4",
	"1:5",
	"2:0",
	"2:1",
	"2:2",
	"2:3",
	"2:4",
	"2:5",
	"3:0",
	"3:1",
	"3:2",
	"3:3",
	"4:0",
	"4:1",
	"4:2",
	"5:0",
	"5:1",
	"5:2",
]);

function wdl(home: number, away: number): "h" | "d" | "a" {
	if (home > away) return "h";
	if (home < away) return "a";
	return "d";
}

function legHitsScore(leg: TaxLegLike, h: number, a: number): boolean {
	if (leg.market_code === "had") {
		return leg.selection_code === wdl(h, a);
	}
	if (leg.market_code === "hhad") {
		const gl = leg.goal_line ?? 0;
		return leg.selection_code === wdl(h + gl, a);
	}
	if (leg.market_code === "ttg") {
		return leg.selection_code === String(Math.min(h + a, 7));
	}
	if (leg.market_code === "crs") {
		const exact = `${h}:${a}`;
		const code = CRS_EXACT.has(exact) ? exact : `${wdl(h, a)}_other`;
		return leg.selection_code === code;
	}
	return true;
}

export function shanghaiBusinessDate(iso: string): string {
	const parsed = new Date(iso);
	if (Number.isNaN(parsed.getTime())) return iso.slice(0, 10) || "default";
	return SHANGHAI_DATE_FMT.format(parsed);
}

/** Authoritative Jingcai tax group: latest match_code business_date across legs. */
export function taxGroupForLegs(
	legs: readonly { readonly business_date?: string | null | undefined; readonly kickoff_utc: string }[],
): string {
	const dates = legs
		.map((leg) => {
			if (typeof leg.business_date === "string" && /^\d{4}-\d{2}-\d{2}$/u.test(leg.business_date)) {
				return leg.business_date;
			}
			return shanghaiBusinessDate(leg.kickoff_utc);
		})
		.sort();
	return dates[dates.length - 1] ?? "default";
}

export function areTaxLegsCompatible(a: TaxLegLike, b: TaxLegLike): boolean {
	if (a.fixture_id !== b.fixture_id) return true;
	if (
		a.market_code === b.market_code &&
		(a.goal_line ?? null) === (b.goal_line ?? null) &&
		a.selection_code === b.selection_code
	) {
		return true;
	}
	if (a.market_code === b.market_code && (a.goal_line ?? null) === (b.goal_line ?? null)) {
		return false;
	}
	if (SCORE_DETERMINED.has(a.market_code) && SCORE_DETERMINED.has(b.market_code)) {
		return SAMPLE_SCORELINES.some(([h, aGoals]) => legHitsScore(a, h, aGoals) && legHitsScore(b, h, aGoals));
	}
	return true;
}

function maxConcurrentSum(bets: readonly OpenLiveTaxBetLike[]): number {
	const singleByFixture = new Map<number, OpenLiveTaxBetLike[]>();
	let multiTotal = 0;
	for (const bet of bets) {
		const first = bet.legs[0];
		if (bet.legs.length === 1 && first !== undefined) {
			const bucket = singleByFixture.get(first.fixture_id) ?? [];
			bucket.push(bet);
			singleByFixture.set(first.fixture_id, bucket);
		} else {
			multiTotal += bet.gross_prize;
		}
	}
	let singleTotal = 0;
	for (const fixBets of singleByFixture.values()) {
		if (fixBets.length === 1) {
			singleTotal += fixBets[0]?.gross_prize ?? 0;
			continue;
		}
		if (fixBets.every((b) => b.legs[0] !== undefined && SCORE_DETERMINED.has(b.legs[0].market_code))) {
			let best = 0;
			for (const [h, aGoals] of SAMPLE_SCORELINES) {
				let sum = 0;
				for (const b of fixBets) {
					const leg = b.legs[0];
					if (leg && legHitsScore(leg, h, aGoals)) {
						sum += b.gross_prize;
					}
				}
				if (sum > best) best = sum;
			}
			singleTotal += best;
		} else {
			singleTotal += fixBets.reduce((acc, b) => acc + b.gross_prize, 0);
		}
	}
	return Math.round((singleTotal + multiTotal) * 100) / 100;
}

/** Max concurrent live gross payout already occupied in `targetTaxGroup` compatible with `draftLegs`. */
export function computeConditionalGroupPrize(
	openBets: readonly OpenLiveTaxBetLike[],
	targetTaxGroup: string,
	draftLegs: readonly TaxLegLike[],
	excludeBetId?: number | null,
): number {
	const compatible = openBets.filter((bet) => {
		if (bet.tax_group !== targetTaxGroup) return false;
		if (excludeBetId !== null && excludeBetId !== undefined && bet.bet_id === excludeBetId) return false;
		if (draftLegs.length === 0) return true;
		return bet.legs.every((oLeg) => draftLegs.every((dLeg) => areTaxLegsCompatible(oLeg, dLeg)));
	});
	return maxConcurrentSum(compatible);
}

export function unifiedLegsToTaxRefs(legs: readonly UnifiedLeg[]): TaxLegLike[] {
	return legs.map((leg) => ({
		fixture_id: leg.fixture_id,
		market_code: leg.market,
		selection_code: leg.selection,
		goal_line: leg.goal_line ?? null,
	}));
}

function formatCommandSelection(leg: {
	market: string;
	selection: string;
	goal_line?: number | null | undefined;
}): string {
	if (leg.market === "had") {
		const lbl = SELECTION_LABELS[leg.selection as "h" | "d" | "a"] ?? leg.selection;
		return lbl === "平" ? "平" : `${lbl}`;
	}
	if (leg.market === "hhad") {
		const short = leg.selection === "h" ? "让胜" : leg.selection === "d" ? "让平" : "让负";
		const gl = leg.goal_line;
		const glStr = gl === null || gl === undefined ? "" : gl > 0 ? `(+${gl})` : `(${gl})`;
		return `${short}${glStr}`;
	}
	if (leg.market === "ttg") {
		return leg.selection === "7" ? "7+球" : `${leg.selection}球`;
	}
	if (leg.market === "crs") {
		if (leg.selection === "h_other") return "胜其他";
		if (leg.selection === "d_other") return "平其他";
		if (leg.selection === "a_other") return "负其他";
		return `比分${leg.selection}`;
	}
	return leg.selection;
}

/**
 * Format standardized offline sports-lottery shop ticket command text.
 * Example: `[竞彩建议 #12] 周六012 主胜 @1.85 × 周六019 让负(-1) @1.62 | 2串1 | 25倍 合计¥50 | 最低可买联合赔率红线 ≥2.94`
 */
export function formatTicketCommand(params: {
	betId: number;
	legs: readonly {
		match_code: string;
		market: string;
		selection: string;
		goal_line?: number | null | undefined;
		odds: number;
	}[];
	stake: number;
	walkAwayFloor?: number | null | undefined;
}): string {
	const { betId, legs, stake, walkAwayFloor } = params;
	const legPart = legs
		.map((leg) => `${leg.match_code} ${formatCommandSelection(leg)} @${leg.odds.toFixed(2)}`)
		.join(" × ");
	const ticketType = legs.length >= 2 ? `${legs.length}串1` : "单关";
	const multiple = Math.max(1, Math.floor(stake / 2));
	const floorLabel = legs.length >= 2 ? "最低可买联合赔率红线" : "最低可买赔率红线";
	const floorPart =
		walkAwayFloor !== null && walkAwayFloor !== undefined && Number.isFinite(walkAwayFloor)
			? `${floorLabel} ≥${walkAwayFloor.toFixed(2)}（低于 @${walkAwayFloor.toFixed(2)} 停打）`
			: `${floorLabel} 待核算`;
	return `[竞彩建议 #${betId}] ${legPart} | ${ticketType} | ${multiple}倍 合计¥${Math.round(stake)} | ${floorPart}`;
}
