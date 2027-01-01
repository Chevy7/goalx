// correctness F3：flag→词条映射零防护——映射漂移（词条改名/删词）会整页
// 白屏（GlossaryTerm 缺词条 throw），单测钉住两映射与词典/标签集一致。
import { render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type { TodayFixture } from "../api/types";
import { GLOSSARY } from "../lib/glossary";
import { selectionSnapshot, unpricedDiagnosticReference } from "../lib/selection-valuation";
import { EligibleCard, FLAG_GLOSSARY, FLAG_LABELS, OddsButton } from "./had-quote-ui";

function unpricedHad(
	fixture_id: number,
	selection_code: "h" | "d" | "a",
	blocking_reason_code: string,
	prob: number,
	delta: number,
) {
	const clock = "2026-12-30T08:00:00Z";
	return {
		status: "unpriced" as const,
		fixture_id,
		market_code: "had" as const,
		selection_code,
		goal_line: null,
		valuation_id: `diag-${fixture_id}-${selection_code}`,
		quote_version: "q1",
		calibration_version: null,
		policy_version: "strict_change_5m",
		evidence_grade: "A_STRICT_LIVE_PIT" as const,
		model_version: "m1-joint-v1",
		data_version: "d1",
		decision_cutoff_utc: clock,
		quote_published_at_utc: clock,
		local_received_at_utc: clock,
		quote_confirmed_at_utc: clock,
		reference_anchor_at_utc: clock,
		effective_salestop_utc: "2099-12-30T10:00:00Z",
		reasons: [blocking_reason_code],
		diagnostic_reference: {
			scope: "diagnostic_only_never_actionable" as const,
			consensus_prob_point: prob,
			raw_price_delta_pct: delta,
			anchor_book_count: 2,
			blocking_reason_code,
			reference_source: null,
			outage_alert: false,
		},
	};
}

describe("flag 映射一致性", () => {
	test("FLAG_GLOSSARY 值都是词典 id，键都在 FLAG_LABELS", () => {
		const ids = new Set(GLOSSARY.map((entry) => entry.id));
		for (const [flag, id] of Object.entries(FLAG_GLOSSARY)) {
			expect(ids.has(id), `词条 ${id} 不存在（flag ${flag}）`).toBe(true);
			expect(Object.hasOwn(FLAG_LABELS, flag), `flag ${flag} 缺标签`).toBe(true);
		}
	});
});

describe("G5 Option A: DiagnosticMarketReference grayscale isolation", () => {
	test("OddsButton and EligibleCard render neutral grayscale, blocking badge, and stay disabled", () => {
		const fixture: TodayFixture = {
			fixture_id: 42,
			match_code: "周三042",
			business_date: "2026-12-30",
			competition: "英超",
			tier: "tier1",
			competition_liquidity_tier: "tier1",
			home_team: "主队",
			away_team: "客队",
			kickoff_utc: "2099-12-30T12:00:00Z",
			is_single: true,
			joined: true,
			jc_odds: { h: 2.05, d: 3.4, a: 3.8 },
			books: 2,
			eu_prob: null,
			fair_prob: { h: 0.51, d: 0.27, a: 0.22 },
			anchor_tier: "pinnacle",
			ev: null,
			flags: [],
			trajectory_selection: "h",
			trajectory_market: "had",
			lineup_confirmed: false,
			adverse_selection_trap: false,
			had_quote: {
				as_of: "2026-12-30T08:00:00Z",
				status: "valid",
				reasons: [],
				sale_state: "on_sale",
				single_eligible: true,
				eu_books: 2,
			},
			valuations: [
				unpricedHad(42, "h", "calibration_missing", 0.51, 0.0455),
				unpricedHad(42, "d", "missing_reference", 0.27, -0.082),
				unpricedHad(42, "a", "unidentifiable_for_market", 0.22, -0.164),
			],
		};

		// Certified snapshot helper MUST reject Unpriced carrying diagnostic_reference.
		expect(selectionSnapshot(fixture, "had", "h", 2.05)).toBeNull();
		expect(unpricedDiagnosticReference(fixture, "had", "h")?.blocking_reason_code).toBe("calibration_missing");

		const onPick = vi.fn();
		const { container } = render(
			<div>
				<OddsButton
					fixture={fixture}
					selection="h"
					value={2.05}
					selected={false}
					disabled={false}
					onPick={onPick}
					testid="diag-btn-h"
				/>
				<EligibleCard fixture={fixture} now={Date.parse("2026-12-30T08:00:00Z")} legs={[]} onPick={onPick} />
			</div>,
		);

		const btn = screen.getByTestId("diag-btn-h");
		expect(btn).toBeDisabled();
		expect(btn).toHaveAttribute("data-diagnostic-only", "true");
		expect(btn).toHaveClass("bg-surface-2", "border-border", "text-muted-foreground");
		expect(screen.getByTestId("diag-badge-42")).toHaveTextContent("待校准认证");
		expect(screen.getByTestId("diag-ref-42-h")).toHaveTextContent("+4.5%");
		expect(container.querySelector(".text-profit")).toBeNull();
		expect(container.querySelector(".bg-profit")).toBeNull();
		expect(container.querySelector(".border-profit")).toBeNull();
		expect(onPick).not.toHaveBeenCalled();
	});
});
