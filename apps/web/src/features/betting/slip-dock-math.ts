import type { CompanionLegCandidate, CurrentQuote, TaxCliffEvaluation } from "../../api/types";
import { basketActions, type basketStore } from "../../lib/basket-store";
import type { UnifiedLeg } from "../../lib/basket-types";
import {
	areTaxLegsCompatible,
	computeConditionalGroupPrize,
	type OpenLiveTaxBetLike,
	taxGroupForLegs,
	unifiedLegsToTaxRefs,
} from "../../lib/tax-exposure";
import { errorText, SELECTION_LABELS } from "../../lib/ui";

export const MARKET_BADGE: Record<UnifiedLeg["market"], string> = {
	had: "HAD",
	hhad: "HHAD",
	ttg: "TTG",
	crs: "CRS",
};

export function hasDuplicateFixtures(legs: UnifiedLeg[]): boolean {
	return new Set(legs.map((leg) => leg.fixture_id)).size !== legs.length;
}

export function maxParlayCap(legs: UnifiedLeg[]): number {
	if (legs.some((leg) => leg.market === "crs")) return 4;
	if (legs.some((leg) => leg.market === "ttg")) return 6;
	return 8;
}

/** Discrete ¥2 × m (m >= 1 integer) constraint enforcement (WC-01 / Ex-A1 invariant). */
export function toDiscreteEvenStake(raw: number): number | null {
	if (!Number.isFinite(raw) || raw < 2) return null;
	const even = Math.floor(raw / 2) * 2;
	return even >= 2 ? even : null;
}

export function formatApiDetail(error: unknown): string {
	if (error && typeof error === "object" && "detail" in error) {
		const detail = (error as { detail?: unknown }).detail;
		if (typeof detail === "string") return detail;
		if (detail && typeof detail === "object" && "message" in detail) {
			return String((detail as { message: unknown }).message);
		}
		if (Array.isArray(detail) && detail.length > 0) {
			const first = detail[0];
			if (first && typeof first === "object" && "msg" in first) {
				return String((first as { msg: unknown }).msg);
			}
		}
	}
	return errorText(error);
}

export function worstZoneSeverity(zone: TaxCliffEvaluation["zone"]): number {
	if (zone === "dead_zone") return 2;
	if (zone === "above_cliff") return 1;
	return 0;
}

export function computeUnitExistingPrize(params: {
	openBets: readonly OpenLiveTaxBetLike[];
	units: UnifiedLeg[][];
	unitIndex: number;
	unitStakes: readonly number[];
	mode: "paper" | "live";
}): { taxGroup: string; existingPrize: number } {
	const { openBets, units, unitIndex, unitStakes, mode } = params;
	const unit = units[unitIndex] ?? [];
	const taxGroup = taxGroupForLegs(unit);
	if (mode !== "live") {
		return { taxGroup, existingPrize: 0 };
	}
	const unitRefs = unifiedLegsToTaxRefs(unit);
	let existing = computeConditionalGroupPrize(openBets, taxGroup, unitRefs);
	if (units.length > 1) {
		for (let j = 0; j < unitIndex; j += 1) {
			const priorStake = unitStakes[j] ?? 0;
			if (priorStake <= 0) continue;
			const prior = units[j] ?? [];
			if (taxGroupForLegs(prior) !== taxGroup) continue;
			const priorRefs = unifiedLegsToTaxRefs(prior);
			const compatible = priorRefs.every((pLeg) => unitRefs.every((uLeg) => areTaxLegsCompatible(pLeg, uLeg)));
			if (compatible) {
				const priorOdds = prior.reduce((acc, l) => acc * l.odds, 1);
				const basePrize = Math.round(2 * priorOdds * 100) / 100;
				existing += Math.round(basePrize * Math.floor(priorStake / 2) * 100) / 100;
			}
		}
	}
	return { taxGroup, existingPrize: Math.round(existing * 100) / 100 };
}

export function applyQuotesToLegs(legs: readonly UnifiedLeg[], quotes: readonly CurrentQuote[]): UnifiedLeg[] {
	return legs.map((leg) => {
		const hit = quotes.find(
			(q) => q.fixture_id === leg.fixture_id && q.selection_code.toLowerCase() === leg.selection.toLowerCase(),
		);
		if (!hit || hit.server_odds <= 1) return leg;
		return {
			...leg,
			odds: hit.server_odds,
			// Preserve leg.request_id verbatim (WC-01 / Ex-A1 stable idempotency invariant)
		};
	});
}

export function buildParlayOptimizeLegs(legs: readonly UnifiedLeg[]) {
	return legs.flatMap((leg) => {
		const val = leg.valuation;
		if (!val || !leg.business_date || !leg.kickoff_utc || val.p_hat <= 0 || val.p_hat >= 1) return [];
		return [
			{
				leg_ref: leg.request_id,
				fixture_id: leg.fixture_id,
				business_date: leg.business_date,
				home_team: leg.home_team,
				away_team: leg.away_team,
				kickoff_utc: leg.kickoff_utc,
				menu_batch_id: val.quote_version || "active",
				market_code: leg.market,
				selection_code: leg.selection,
				odds: leg.odds,
				p_hat: val.p_hat,
				sigma_p: val.sigma_p,
				goal_line: leg.goal_line ?? null,
				sharp_velocity_pp_per_15m: 0,
				is_open: true,
				parlay_eligible: val.parlay_eligible,
				adverse_selection_trap: val.reasons.includes("adverse_selection_stale_trap"),
				anchor_tier: "none" as const,
			},
		];
	});
}

export function stageCompanionCandidate(
	cand: CompanionLegCandidate,
	basket: ReturnType<typeof basketStore.getSnapshot>,
): void {
	const reqId = `companion-${cand.fixture_id}-${cand.market_code}-${cand.selection_code}-${cand.goal_line ?? 0}`;
	const selLabel =
		SELECTION_LABELS[cand.selection_code.toLowerCase() as keyof typeof SELECTION_LABELS] ?? cand.selection_code;
	if (cand.market_code === "had") {
		const sel = cand.selection_code.toLowerCase();
		if (sel === "h" || sel === "d" || sel === "a") {
			basketActions.setHadLegs([
				...basket.hadLegs.filter((l) => l.fixture_id !== cand.fixture_id),
				{
					fixture_id: cand.fixture_id,
					match_code: cand.match_code,
					business_date: cand.business_date,
					home_team: cand.home_team,
					away_team: cand.away_team,
					kickoff_utc: cand.kickoff_utc,
					selection: sel,
					odds: cand.odds,
					single_eligible: cand.is_single,
					request_id: reqId,
					valuation: cand.valuation,
				},
			]);
		}
	} else if (cand.market_code === "hhad") {
		basketActions.toggleHhadLeg({
			fixture_id: cand.fixture_id,
			match_code: cand.match_code,
			business_date: cand.business_date,
			home_team: cand.home_team,
			away_team: cand.away_team,
			kickoff_utc: cand.kickoff_utc,
			market: "hhad",
			selection: cand.selection_code.toLowerCase(),
			goal_line: cand.goal_line ?? null,
			label: `让球${(cand.goal_line ?? 0) > 0 ? `+${cand.goal_line}` : (cand.goal_line ?? 0)} ${selLabel}`,
			odds: cand.odds,
			single_eligible: cand.is_single,
			valuation: cand.valuation,
			request_id: reqId,
		});
	} else if (cand.market_code === "ttg" || cand.market_code === "crs") {
		basketActions.setGoalsLegs([
			...basket.goalsLegs.filter((l) => l.fixture_id !== cand.fixture_id),
			{
				fixture_id: cand.fixture_id,
				match_code: cand.match_code,
				business_date: cand.business_date,
				home_team: cand.home_team,
				away_team: cand.away_team,
				kickoff_utc: cand.kickoff_utc,
				market: cand.market_code,
				selection: cand.selection_code,
				label: `${cand.market_code.toUpperCase()} ${cand.selection_code}`,
				odds: cand.odds,
				ev: cand.valuation.ev_lower,
				valuation: cand.valuation,
				request_id: reqId,
			},
		]);
	}
	basketActions.setSlipForm("parlay");
}
