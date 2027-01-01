import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import type { FixtureResearch } from "../api/types";
import {
	bankrollQueryOptions,
	betsHistoryQueryOptions,
	betsQueryOptions,
	betsSummaryQueryOptions,
	costSummaryQueryOptions,
	executionReceiptsQueryOptions,
	paperAccountQueryOptions,
	slipsQueryOptions,
	stakeAdviceQueryOptions,
	taxGroupExposureQueryOptions,
} from "./betting/queries";
import {
	fixtureNotesQueryOptions,
	fixtureResearchQueryOptions,
	fixtureVenueRoutingQueryOptions,
	goalsMarketQueryOptions,
	noCandidateAttributionQueryOptions,
	polymarketShadowQueryOptions,
	todayFixturesQueryOptions,
} from "./desk/queries";
import { ResearchEvidencePanel, ResearchNotesPanel } from "./desk/research-context-notes-panels";
import {
	fixtureEvidenceQueryOptions,
	poolEvidenceSummaryQueryOptions,
	reviewQueueQueryOptions,
} from "./evidence/queries";
import {
	accuracyReportQueryOptions,
	backtestRunsQueryOptions,
	pricingKernelHealthQueryOptions,
	validationProgressQueryOptions,
} from "./lab/queries";
import {
	drawResultsQueryOptions,
	drawSyncStatusQueryOptions,
	opsAdjudicationsQueryOptions,
	opsAnchorsQueryOptions,
	opsIdentityLedgerQueryOptions,
	opsSentinelQueryOptions,
	pendingDrawFixturesQueryOptions,
} from "./ops/queries";
import { poolPeriodDetailQueryOptions, poolPeriodsQueryOptions, poolSyncStatusQueryOptions } from "./pool/queries";

describe("feature queryOptions factories", () => {
	test("betting queryOptions handle omitted and populated filters", () => {
		expect(betsQueryOptions().queryKey).toBeTruthy();
		expect(betsQueryOptions({ mode: "live", onlyOpen: true, enabled: false }).enabled).toBe(false);
		expect(betsQueryOptions({ mode: "paper", onlyOpen: false, enabled: true }).enabled).toBe(true);
		expect(betsSummaryQueryOptions().queryKey).toBeTruthy();
		expect(
			betsSummaryQueryOptions({
				filters: {
					mode: "live",
					start_date: "2027-01-01",
					end_date: "2027-01-31",
					competition: "E0",
					market_code: "had",
					strategy_version: "v4",
					slip_form: "single",
					status: "won",
				},
				enabled: false,
				keepPreviousData: true,
			}).enabled,
		).toBe(false);
		expect(betsHistoryQueryOptions({ limit: 25, offset: 50, enabled: false, keepPreviousData: true }).enabled).toBe(
			false,
		);
		expect(betsHistoryQueryOptions({ mode: "paper" }).queryKey).toBeTruthy();
		expect(slipsQueryOptions().queryKey).toBeTruthy();
		expect(slipsQueryOptions({ enabled: false }).enabled).toBe(false);
		expect(bankrollQueryOptions().queryKey).toBeTruthy();
		expect(bankrollQueryOptions({ enabled: false }).enabled).toBe(false);
		expect(paperAccountQueryOptions().queryKey).toBeTruthy();
		expect(paperAccountQueryOptions({ enabled: false }).enabled).toBe(false);
		expect(costSummaryQueryOptions().queryKey).toBeTruthy();
		expect(costSummaryQueryOptions({ since: "2027-01-01", enabled: false }).enabled).toBe(false);
		expect(taxGroupExposureQueryOptions().queryKey).toBeTruthy();
		expect(taxGroupExposureQueryOptions({ enabled: false }).enabled).toBe(false);
		expect(executionReceiptsQueryOptions().queryKey).toBeTruthy();
		expect(executionReceiptsQueryOptions({ enabled: false }).enabled).toBe(false);
		expect(
			stakeAdviceQueryOptions({
				payload: {
					mode: "live",
					bankroll: 10000,
					ev: 0.05,
					odds: 2.1,
					cap_fraction: 0.05,
					same_group_existing_prize: 0,
					shrinkage_factor: 0.5,
				},
				enabled: false,
			}).enabled,
		).toBe(false);
		expect(
			stakeAdviceQueryOptions({
				payload: {
					mode: "paper",
					bankroll: 10000,
					ev: 0.05,
					odds: 2.1,
					cap_fraction: 0.02,
					same_group_existing_prize: 0,
					shrinkage_factor: 0.5,
				},
			}).queryKey,
		).toBeTruthy();
	});

	test("pool, lab, desk, ops, and evidence queryOptions handle default and custom args", () => {
		expect(poolPeriodsQueryOptions().queryKey).toBeTruthy();
		expect(
			poolPeriodsQueryOptions({
				marketCode: "htft6",
				limit: 10,
				offset: 5,
				status: "on_sale",
				summaryOnly: true,
				q: "27001",
				staleTime: 1000,
				enabled: false,
				retry: false,
			}).enabled,
		).toBe(false);
		expect(poolPeriodDetailQueryOptions({ periodNo: "27001" }).queryKey).toBeTruthy();
		expect(poolPeriodDetailQueryOptions({ periodNo: "27001", marketCode: "htft6", enabled: false }).enabled).toBe(
			false,
		);
		expect(poolSyncStatusQueryOptions().queryKey).toBeTruthy();
		expect(poolSyncStatusQueryOptions({ enabled: false }).enabled).toBe(false);

		expect(todayFixturesQueryOptions({ days: 3 }).queryKey).toBeTruthy();
		expect(todayFixturesQueryOptions({ days: 1, date: "2027-01-01", enabled: false }).enabled).toBe(false);
		expect(noCandidateAttributionQueryOptions({ days: 3 }).queryKey).toBeTruthy();
		expect(noCandidateAttributionQueryOptions({ days: 1, enabled: false }).enabled).toBe(false);
		expect(goalsMarketQueryOptions({ days: 3 }).queryKey).toBeTruthy();
		expect(goalsMarketQueryOptions({ days: 1, enabled: false }).enabled).toBe(false);
		expect(fixtureResearchQueryOptions({ fixtureId: 1 }).queryKey).toBeTruthy();
		expect(fixtureResearchQueryOptions({ fixtureId: 1, asOf: "2027-01-01T00:00:00Z", enabled: false }).enabled).toBe(
			false,
		);
		expect(fixtureNotesQueryOptions({ fixtureId: 1 }).queryKey).toBeTruthy();
		expect(fixtureNotesQueryOptions({ fixtureId: 1, enabled: false }).enabled).toBe(false);
		expect(fixtureVenueRoutingQueryOptions({ fixtureId: 1 }).queryKey).toBeTruthy();
		expect(fixtureVenueRoutingQueryOptions({ fixtureId: 1, enabled: false }).enabled).toBe(false);
		expect(polymarketShadowQueryOptions().queryKey).toBeTruthy();
		expect(polymarketShadowQueryOptions({ enabled: false }).enabled).toBe(false);

		expect(pricingKernelHealthQueryOptions().queryKey).toBeTruthy();
		expect(pricingKernelHealthQueryOptions({ staleTime: 5000 }).staleTime).toBe(5000);
		expect(validationProgressQueryOptions().queryKey).toBeTruthy();
		expect(validationProgressQueryOptions({ staleTime: 5000 }).staleTime).toBe(5000);
		expect(accuracyReportQueryOptions().queryKey).toBeTruthy();
		expect(backtestRunsQueryOptions().queryKey).toBeTruthy();

		expect(opsSentinelQueryOptions().queryKey).toBeTruthy();
		expect(opsAnchorsQueryOptions().queryKey).toBeTruthy();
		expect(opsAnchorsQueryOptions(7).queryKey).toBeTruthy();
		expect(opsIdentityLedgerQueryOptions().queryKey).toBeTruthy();
		expect(opsAdjudicationsQueryOptions().queryKey).toBeTruthy();
		expect(drawResultsQueryOptions().queryKey).toBeTruthy();
		expect(drawResultsQueryOptions(1).queryKey).toBeTruthy();
		expect(pendingDrawFixturesQueryOptions().queryKey).toBeTruthy();
		expect(pendingDrawFixturesQueryOptions({ enabled: false }).enabled).toBe(false);
		expect(drawSyncStatusQueryOptions().queryKey).toBeTruthy();
		expect(drawSyncStatusQueryOptions({ enabled: false }).enabled).toBe(false);

		expect(poolEvidenceSummaryQueryOptions({ periodNo: "27001" }).queryKey).toBeTruthy();
		expect(fixtureEvidenceQueryOptions({ fixtureId: 1 }).queryKey).toBeTruthy();
		expect(reviewQueueQueryOptions().queryKey).toBeTruthy();
		expect(reviewQueueQueryOptions({ enabled: false }).enabled).toBe(false);
	});
});

describe("ResearchEvidencePanel and ResearchNotesPanel branches", () => {
	test("renders confirmed, expected, missing lineup, endogenous features, and notes states", async () => {
		const baseResearch: Partial<FixtureResearch> = {
			fixture_id: 1,
			half_npxg_card: {
				lineup_status: "confirmed",
				lineup_value_drop_pct: 4.5,
				home_lineup: [{ name: "A", is_starter: true }],
				away_lineup: [],
				home_h1_npxg: 0.72,
				home_h2_npxg: 0.85,
				home_red_minutes: 15,
				away_h1_npxg: 0.4,
				away_h2_npxg: 0.55,
				away_red_minutes: null,
				injuries: ["萨卡"],
				home_rest_days: 4.2,
				away_rest_days: 3.1,
				weather_summary: "微雨",
				motivation_note: "争冠",
			},
			endogenous_features: {
				venue_name: "Emirates Stadium",
				stadium_cluster: "51.55:-0.11",
				away_travel_km: 120.4,
				home_rest_hours: 96,
				away_rest_hours: 72,
				rest_diff_hours: 24,
				referee_name: "Michael Oliver",
				referee_prior_matches: 30,
				referee_penalty_rate: 0.31,
				referee_red_card_rate: 0.14,
			},
		};

		const { rerender } = render(<ResearchEvidencePanel data={baseResearch as FixtureResearch} />);
		expect(screen.getByText("官方首发已确认")).toBeInTheDocument();
		expect(screen.getByTestId("endogenous-features-card")).toHaveTextContent("+24h");

		const expectedResearch: Partial<FixtureResearch> = {
			fixture_id: 2,
			half_npxg_card: {
				lineup_status: "expected",
				lineup_value_drop_pct: null,
				home_lineup: [],
				away_lineup: [],
				home_h1_npxg: null,
				home_h2_npxg: null,
				home_red_minutes: null,
				away_h1_npxg: null,
				away_h2_npxg: null,
				away_red_minutes: 10,
				injuries: [],
				home_rest_days: null,
				away_rest_days: null,
				weather_summary: null,
				motivation_note: null,
			},
			endogenous_features: {
				venue_name: null,
				stadium_cluster: null,
				away_travel_km: null,
				home_rest_hours: null,
				away_rest_hours: null,
				rest_diff_hours: -12,
				referee_name: null,
				referee_prior_matches: null,
				referee_penalty_rate: null,
				referee_red_card_rate: null,
			},
		};

		rerender(<ResearchEvidencePanel data={expectedResearch as FixtureResearch} />);
		expect(screen.getByText(/预计首发/)).toBeInTheDocument();
		expect(screen.getByTestId("endogenous-features-card")).toHaveTextContent("-12h");

		rerender(<ResearchEvidencePanel data={{ fixture_id: 3 } as FixtureResearch} />);
		expect(screen.getByText(/未获取/)).toBeInTheDocument();

		const onKind = vi.fn();
		const onBody = vi.fn();
		const onSubmit = vi.fn();
		const { rerender: rerenderNotes } = render(
			<ResearchNotesPanel
				asOf="2027-01-01T00:00:00Z"
				noteKind="prematch"
				noteBody="test"
				noteError="保存失败"
				isSaving
				isPending
				notes={undefined}
				onKindChange={onKind}
				onBodyChange={onBody}
				onSubmit={onSubmit}
			/>,
		);
		expect(screen.getByText(/回放态/)).toBeInTheDocument();
		expect(screen.getByText("保存失败")).toBeInTheDocument();
		expect(screen.getByText("读取笔记中…")).toBeInTheDocument();

		rerenderNotes(
			<ResearchNotesPanel
				asOf={null}
				noteKind="postmatch"
				noteBody="复盘结论"
				noteError={null}
				isSaving={false}
				isPending={false}
				notes={[
					{
						id: 1,
						fixture_id: 1,
						note_kind: "postmatch",
						body: "主队下半场体能下降",
						created_at: "2027-01-01T12:00:00Z",
					},
				]}
				onKindChange={onKind}
				onBodyChange={onBody}
				onSubmit={onSubmit}
			/>,
		);
		expect(screen.getByText("主队下半场体能下降")).toBeInTheDocument();
		const user = userEvent.setup();
		await user.click(screen.getByTestId("note-submit-btn"));
		expect(onSubmit).toHaveBeenCalledTimes(1);

		rerenderNotes(
			<ResearchNotesPanel
				asOf={null}
				noteKind="prematch"
				noteBody=""
				noteError={null}
				isSaving={false}
				isPending={false}
				notes={[]}
				onKindChange={onKind}
				onBodyChange={onBody}
				onSubmit={onSubmit}
			/>,
		);
		expect(screen.getByText("本场暂无人工研判笔记。")).toBeInTheDocument();
	});
});
