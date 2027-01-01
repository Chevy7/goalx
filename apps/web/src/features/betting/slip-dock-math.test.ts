import { beforeEach, expect, test } from "vitest";
import type { CompanionLegCandidate } from "../../api/types";
import { basketActions, basketStore } from "../../lib/basket-store";
import type { UnifiedLeg } from "../../lib/basket-types";
import {
	applyQuotesToLegs,
	buildParlayOptimizeLegs,
	computeUnitExistingPrize,
	formatApiDetail,
	hasDuplicateFixtures,
	maxParlayCap,
	stageCompanionCandidate,
	toDiscreteEvenStake,
	worstZoneSeverity,
} from "./slip-dock-math";

function makeLeg(overrides: Partial<UnifiedLeg> = {}): UnifiedLeg {
	return {
		fixture_id: 1,
		match_code: "周日001",
		business_date: "2027-01-01",
		home_team: "主队",
		away_team: "客队",
		kickoff_utc: "2027-01-01T12:00:00Z",
		market: "had",
		selection: "h",
		label: "主胜",
		odds: 2.0,
		single_eligible: true,
		request_id: "r1",
		...overrides,
	};
}

function makeCandidate(overrides: Partial<CompanionLegCandidate> = {}): CompanionLegCandidate {
	return {
		fixture_id: 10,
		match_code: "周日010",
		business_date: "2027-01-01",
		home_team: "阿森纳",
		away_team: "切尔西",
		kickoff_utc: "2027-01-01T15:00:00Z",
		market_code: "had",
		selection_code: "h",
		odds: 2.1,
		is_single: true,
		goal_line: null,
		valuation: {
			p_hat: 0.52,
			sigma_p: 0.02,
			ev_point: 0.09,
			ev_lower: 0.04,
			ev_upper: 0.14,
			eligible: true,
			parlay_eligible: true,
			reasons: [],
			quote_version: "v1",
			p_lower: 0.48,
			p_upper: 0.56,
		},
		...overrides,
	} as CompanionLegCandidate;
}

beforeEach(() => {
	basketActions.clearUnifiedLegs();
});

test("slip-dock-math covers stake rounding, caps, duplicate check, and zone severity", () => {
	expect(hasDuplicateFixtures([makeLeg({ fixture_id: 1 }), makeLeg({ fixture_id: 1, request_id: "r2" })])).toBe(true);
	expect(hasDuplicateFixtures([makeLeg({ fixture_id: 1 }), makeLeg({ fixture_id: 2, request_id: "r2" })])).toBe(false);
	expect(maxParlayCap([makeLeg({ market: "crs" })])).toBe(4);
	expect(maxParlayCap([makeLeg({ market: "ttg" })])).toBe(6);
	expect(maxParlayCap([makeLeg({ market: "had" })])).toBe(8);
	expect(toDiscreteEvenStake(Number.NaN)).toBeNull();
	expect(toDiscreteEvenStake(1)).toBeNull();
	expect(toDiscreteEvenStake(5.9)).toBe(4);
	expect(worstZoneSeverity("dead_zone")).toBe(2);
	expect(worstZoneSeverity("above_cliff")).toBe(1);
	expect(worstZoneSeverity("tax_free")).toBe(0);
});

test("formatApiDetail parses string, object message, validation array, and fallback", () => {
	expect(formatApiDetail({ detail: "字符串错误" })).toBe("字符串错误");
	expect(formatApiDetail({ detail: { message: "对象错误" } })).toBe("对象错误");
	expect(formatApiDetail({ detail: [{ msg: "字段缺失" }] })).toBe("字段缺失");
	expect(formatApiDetail(new Error("fallback err"))).toBe("Error: fallback err");
});

test("computeUnitExistingPrize handles paper mode and multi-unit live accumulation", () => {
	const u1 = [makeLeg({ fixture_id: 1, odds: 2.0, request_id: "u1" })];
	const u2 = [makeLeg({ fixture_id: 2, odds: 3.0, request_id: "u2" })];
	expect(
		computeUnitExistingPrize({
			openBets: [],
			units: [u1, u2],
			unitIndex: 1,
			unitStakes: [100, 100],
			mode: "paper",
		}).existingPrize,
	).toBe(0);
	expect(
		computeUnitExistingPrize({
			openBets: [],
			units: [u1, u2],
			unitIndex: 1,
			unitStakes: [100, 100],
			mode: "live",
		}).existingPrize,
	).toBe(200);
});

test("applyQuotesToLegs updates matching odds and preserves request_id", () => {
	const legs = [makeLeg({ fixture_id: 1, selection: "h", odds: 2.0, request_id: "keep-id" })];
	const updated = applyQuotesToLegs(legs, [
		{ fixture_id: 1, selection_code: "h", server_odds: 2.35, snapshot_id: 1, observed_at: "2027-01-01T10:00:00Z" },
		{ fixture_id: 2, selection_code: "h", server_odds: 1.9, snapshot_id: 2, observed_at: "2027-01-01T10:00:00Z" },
	]);
	expect(updated[0]?.odds).toBe(2.35);
	expect(updated[0]?.request_id).toBe("keep-id");

	const ignored = applyQuotesToLegs(legs, [
		{ fixture_id: 1, selection_code: "h", server_odds: 0.9, snapshot_id: 3, observed_at: "2027-01-01T10:00:00Z" },
	]);
	expect(ignored[0]?.odds).toBe(2.0);
});

test("buildParlayOptimizeLegs skips unvalued legs and emits valued legs", () => {
	const cand = makeCandidate();
	const out = buildParlayOptimizeLegs([makeLeg({ valuation: null }), makeLeg({ valuation: cand.valuation })]);
	expect(out).toHaveLength(1);
	expect(out[0]?.p_hat).toBe(0.52);
});

test("stageCompanionCandidate stages had, hhad, and ttg/crs candidates into parlay", () => {
	stageCompanionCandidate(makeCandidate({ market_code: "had", selection_code: "h" }), basketStore.getSnapshot());
	expect(basketStore.getSnapshot().hadLegs).toHaveLength(1);

	stageCompanionCandidate(
		makeCandidate({ fixture_id: 11, market_code: "hhad", selection_code: "d", goal_line: 1 }),
		basketStore.getSnapshot(),
	);
	expect(basketStore.getSnapshot().hhadLegs).toHaveLength(1);

	stageCompanionCandidate(
		makeCandidate({ fixture_id: 12, market_code: "ttg", selection_code: "2" }),
		basketStore.getSnapshot(),
	);
	expect(basketStore.getSnapshot().goalsLegs).toHaveLength(1);
	expect(basketStore.getSnapshot().slipForm).toBe("parlay");
});
