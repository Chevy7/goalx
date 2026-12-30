import { describe, expect, test } from "vitest";
import { parlayAdviceInput } from "../features/betting/stake-advice";
import { demoProbability, mockSelection } from "../mocks/valuations";
import { slipFormPlan } from "./combo-engine";
import { jointParlayUncertainty } from "./parlay-uncertainty";

describe("jointParlayUncertainty (Ex-V4-7 single-haircut parity)", () => {
	test("two independent legs p=0.515, sigma=0.020, SP=2.08 yields EV_lower ~= +5.29%", () => {
		const est = jointParlayUncertainty([0.515, 0.515], [0.02, 0.02], { rhoStress: 0, k: 1.5 });
		const expectedP = 0.515 * 0.515;
		const expectedSigma = Math.hypot(0.515 * 0.02, 0.515 * 0.02);
		const expectedLower = expectedP - 1.5 * expectedSigma;
		expect(est.pJoint).toBeCloseTo(expectedP, 12);
		expect(est.sigmaJoint).toBeCloseTo(expectedSigma, 12);
		expect(est.pJointLower).toBeCloseTo(expectedLower, 12);
		expect(est.pJointLower * 2.08 * 2.08 - 1).toBeCloseTo(0.052939, 5);
		expect(est.pJointLower).toBeGreaterThan(0.485 * 0.485);
	});

	test("m=1 degenerates to single-leg p_lower and rhoStress increases sigma", () => {
		const one = jointParlayUncertainty([0.515], [0.02], { rhoStress: 0.4, k: 1.5 });
		expect(one.pJoint).toBeCloseTo(0.515, 12);
		expect(one.sigmaJoint).toBeCloseTo(0.02, 12);
		expect(one.pJointLower).toBeCloseTo(0.485, 12);

		const indep = jointParlayUncertainty([0.6, 0.5, 0.4], [0.02, 0.015, 0.01], { rhoStress: 0 });
		const corr = jointParlayUncertainty([0.6, 0.5, 0.4], [0.02, 0.015, 0.01], { rhoStress: 0.3 });
		expect(corr.sigmaJoint).toBeGreaterThan(indep.sigmaJoint);
		expect(corr.pJointLower).toBeLessThan(indep.pJointLower);
	});

	test("slipFormPlan, parlayAdviceInput, and demoProbability share single-haircut calculation", () => {
		const singleEv = 0.485 * 2.08 - 1;
		const plan = slipFormPlan(
			[
				{ ev: singleEv, stake: 100, pHat: 0.515, sigmaP: 0.02, odds: 2.08 },
				{ ev: singleEv, stake: 100, pHat: 0.515, sigmaP: 0.02, odds: 2.08 },
			],
			"parlay",
		);
		expect(plan.jointEv).toBeCloseTo(0.0529, 4);

		const advice = parlayAdviceInput([
			{ ev: singleEv, odds: 2.08, pHat: 0.515, sigmaP: 0.02 },
			{ ev: singleEv, odds: 2.08, pHat: 0.515, sigmaP: 0.02 },
		]);
		expect(advice.odds).toBeCloseTo(4.3264, 6);
		expect(advice.ev).toBeCloseTo(0.052939, 5);

		const v1 = mockSelection(501, "had", "h", 2.08, null, singleEv);
		const v2 = mockSelection(502, "had", "h", 2.08, null, singleEv);
		const demoP = demoProbability([
			{
				fixture_id: v1.fixture_id,
				market_code: v1.market_code,
				selection_code: v1.selection_code,
				quoted_odds: v1.quoted_odds,
				goal_line: v1.goal_line,
				valuation_id: v1.valuation_id,
			},
			{
				fixture_id: v2.fixture_id,
				market_code: v2.market_code,
				selection_code: v2.selection_code,
				quoted_odds: v2.quoted_odds,
				goal_line: v2.goal_line,
				valuation_id: v2.valuation_id,
			},
		]);
		expect(demoP).toBeCloseTo(0.265225 - 1.5 * Math.hypot(0.515 * 0.02, 0.515 * 0.02), 6);
	});

	test("rejects negative sigma with RangeError instead of clamping", () => {
		expect(() => jointParlayUncertainty([0.5, 0.5], [-0.01, 0.02])).toThrow(RangeError);
		expect(() => jointParlayUncertainty([0.5], [-0.001])).toThrow(RangeError);
	});
});
