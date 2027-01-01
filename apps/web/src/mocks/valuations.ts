import type { LegRef, PricedSelection } from "../api/types";
import { jointParlayUncertainty } from "../lib/parlay-uncertainty";

// Synthetic prices for UI interaction tests. The mock exchange only resolves references it issued.
const book = new Map<string, PricedSelection>();
export function mockSelection(
	...[fixture_id, market_code, selection_code, quoted_odds, goal_line = null, ev = 0.05, single_eligible = true]: [
		fixture_id: number,
		market_code: LegRef["market_code"],
		selection_code: string,
		quoted_odds: number,
		goal_line?: number | null,
		ev?: number,
		single_eligible?: boolean,
	]
): PricedSelection {
	const valuation_id = [
		"demo",
		fixture_id,
		market_code,
		selection_code,
		quoted_odds,
		goal_line,
		ev,
		single_eligible,
	].join("-");
	const clock = "2026-12-26T10:00:00Z";
	const p_lower = (1 + ev) / quoted_odds;
	const p_hat = p_lower + 0.03;
	const v: PricedSelection = {
		status: "priced",
		identifiable: true,
		evidence_grade: "A_STRICT_LIVE_PIT",
		fixture_id,
		market_code,
		selection_code,
		quoted_odds,
		goal_line,
		valuation_id,
		reasons: [],
		single_eligible,
		parlay_eligible: true,
		quote_version: "synthetic-v1",
		calibration_version: "synthetic-calibration",
		model_version: "demo",
		data_version: "sample",
		policy_version: "strict_change_5m",
		p_hat,
		p_lower,
		p_feasible_min: p_hat,
		sigma_p: 0.02,
		ev_lower: ev,
		ev_point: p_hat * quoted_odds - 1,
		ev_upper: ev + 0.1 * quoted_odds,
		decision_cutoff_utc: clock,
		quote_published_at_utc: clock,
		local_received_at_utc: clock,
		quote_confirmed_at_utc: clock,
		reference_anchor_at_utc: clock,
		effective_salestop_utc: "2099-12-26T10:10:00Z",
	};
	book.set(valuation_id, v);
	return v;
}

export function demoProbability(legs: LegRef[]): number | null {
	if (legs.length === 0) return null;
	const probs: number[] = [];
	const sigmas: number[] = [];
	for (const leg of legs) {
		const v = book.get(leg.valuation_id);
		if (
			!v ||
			v.fixture_id !== leg.fixture_id ||
			v.market_code !== leg.market_code ||
			v.selection_code !== leg.selection_code ||
			v.quoted_odds !== leg.quoted_odds ||
			v.goal_line !== (leg.goal_line ?? null)
		)
			return null;
		probs.push(v.p_hat);
		sigmas.push(v.sigma_p);
	}
	return jointParlayUncertainty(probs, sigmas).pJointLower;
}
