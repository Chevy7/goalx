import type { BetsDayBucket, BetsModeSummary, BetsSummary, BetsSummaryFilters } from "../api/goalx";
import { beijingBusinessDate } from "../lib/ui";

type SummaryLegSource = {
	readonly fixture_id: number;
	readonly market_code: string;
	readonly selection_code: string;
	readonly locked_odds: number;
	readonly actual_odds?: number | null;
	readonly competition?: string | null;
};

type SummarySource = {
	readonly id?: number;
	readonly mode: string;
	readonly purchased: boolean;
	readonly decision_stage?: string;
	readonly status: string;
	readonly settled_at: string | null;
	readonly placed_at?: string | null;
	readonly cancelled_at?: string | null;
	readonly profit: number | null;
	readonly stake: number;
	readonly actual_stake?: number | null;
	readonly strategy_version?: string | null;
	readonly clv?: number | null;
	readonly legs?: readonly SummaryLegSource[];
	readonly ev_snapshot?: { readonly ev_consensus?: number | null; readonly ev_model?: number | null } | null;
};

const round2 = (value: number): number => Math.round(value * 100) / 100;
const round6 = (value: number): number => Math.round(value * 1e6) / 1e6;

function isCommittedSettled(bet: SummarySource): boolean {
	if (bet.cancelled_at != null || bet.status === "cancelled") return false;
	const committed = bet.purchased || bet.decision_stage === "locked_paper" || bet.decision_stage === "purchased_live";
	return committed && bet.settled_at !== null;
}

export function matchesHistoryFilters<T extends SummarySource>(
	bet: T,
	filters?: BetsSummaryFilters,
	competitionByFixture?: ReadonlyMap<number, string>,
): boolean {
	if (!isCommittedSettled(bet)) return false;
	if (!filters) return true;
	if (filters.mode && bet.mode !== filters.mode) return false;
	const date = beijingBusinessDate(new Date(bet.settled_at ?? "").getTime());
	if (filters.start_date && date < filters.start_date) return false;
	if (filters.end_date && date > filters.end_date) return false;
	if (filters.status && filters.status !== "all" && bet.status !== filters.status) return false;
	if (filters.strategy_version && filters.strategy_version !== "all") {
		const sv = bet.strategy_version ?? null;
		if (filters.strategy_version === "__null__" || filters.strategy_version === "manual") {
			if (sv !== null) return false;
		} else if ((sv ?? "") !== filters.strategy_version) {
			return false;
		}
	}
	const legs = bet.legs ?? [];
	if (filters.slip_form && filters.slip_form !== "all") {
		if (filters.slip_form === "single" && legs.length !== 1) return false;
		if (filters.slip_form === "parlay" && legs.length <= 1) return false;
	}
	if (filters.market_code && filters.market_code !== "all") {
		if (filters.market_code === "parlay") {
			if (legs.length <= 1) return false;
		} else if (!legs.some((leg) => leg.market_code === filters.market_code)) {
			return false;
		}
	}
	if (filters.competition && filters.competition !== "all") {
		const hasComp = legs.some((leg) => {
			const comp = leg.competition ?? competitionByFixture?.get(leg.fixture_id);
			return comp === filters.competition;
		});
		if (!hasComp) return false;
	}
	return true;
}

export function filterSettledHistoryBets<T extends SummarySource>(
	bets: readonly T[],
	filters?: BetsSummaryFilters,
	competitionByFixture?: ReadonlyMap<number, string>,
): T[] {
	return [...bets]
		.filter((bet) => matchesHistoryFilters(bet, filters, competitionByFixture))
		.sort((a, b) => {
			const diff = new Date(b.settled_at ?? "").getTime() - new Date(a.settled_at ?? "").getTime();
			return diff !== 0 ? diff : (b.id ?? 0) - (a.id ?? 0);
		});
}

export function summarizeBets(
	bets: readonly SummarySource[],
	filters?: BetsSummaryFilters,
	competitionByFixture?: ReadonlyMap<number, string>,
): BetsSummary {
	const activeBets = bets.filter((bet) => bet.cancelled_at == null && bet.status !== "cancelled");
	const allSettled = activeBets.filter(isCommittedSettled);
	const competitions = new Set<string>();
	const markets = new Set<string>();
	const strategyVersions = new Set<string>();
	let hasUnversioned = false;
	for (const bet of allSettled) {
		for (const leg of bet.legs ?? []) {
			markets.add(leg.market_code);
			const comp = leg.competition ?? competitionByFixture?.get(leg.fixture_id);
			if (comp) competitions.add(comp);
		}
		if (bet.strategy_version == null) {
			hasUnversioned = true;
		} else {
			strategyVersions.add(bet.strategy_version);
		}
	}

	const face = (mode: "paper" | "live"): BetsModeSummary => {
		const scoped = activeBets.filter((bet) => bet.mode === mode && (!filters?.mode || filters.mode === mode));
		const settled = scoped.filter((bet) => matchesHistoryFilters(bet, filters, competitionByFixture));
		const buckets = new Map<string, BetsDayBucket>();
		let decidedStake = 0;
		const clvByDecision = new Map<string, number>();

		for (const bet of settled) {
			const date = beijingBusinessDate(new Date(bet.settled_at ?? "").getTime());
			const bucket =
				buckets.get(date) ??
				({
					date,
					settled_n: 0,
					won_n: 0,
					decided_n: 0,
					pnl: 0,
					sum_ev_consensus: 0,
					n_ev_consensus: 0,
					sum_ev_model: 0,
					n_ev_model: 0,
				} satisfies BetsDayBucket);
			bucket.settled_n += 1;
			if (bet.status === "won") bucket.won_n += 1;
			if (bet.status !== "void") {
				bucket.decided_n += 1;
				decidedStake += bet.actual_stake ?? bet.stake;
			}
			bucket.pnl += bet.profit ?? 0;
			const consensus = bet.ev_snapshot?.ev_consensus ?? null;
			if (consensus !== null) {
				bucket.sum_ev_consensus += consensus;
				bucket.n_ev_consensus += 1;
			}
			const model = bet.ev_snapshot?.ev_model ?? null;
			if (model !== null) {
				bucket.sum_ev_model += model;
				bucket.n_ev_model += 1;
			}
			buckets.set(date, bucket);

			if (bet.clv != null) {
				const legSig = [...(bet.legs ?? [])]
					.map((l) => `${l.fixture_id}:${l.market_code}:${l.selection_code}:${l.actual_odds ?? l.locked_odds}`)
					.sort()
					.join("|");
				const dKey = `${mode}::${legSig}::${bet.placed_at ?? bet.id ?? ""}`;
				if (!clvByDecision.has(dKey)) {
					clvByDecision.set(dKey, bet.clv);
				}
			}
		}

		const days = [...buckets.values()]
			.map((bucket) => ({
				...bucket,
				pnl: round2(bucket.pnl),
				sum_ev_consensus: round6(bucket.sum_ev_consensus),
				sum_ev_model: round6(bucket.sum_ev_model),
			}))
			.sort((a, b) => (a.date < b.date ? -1 : 1));

		const totalPnl = round2(days.reduce((acc, day) => acc + day.pnl, 0));
		let running = 0;
		let peak = 0;
		let maxDd = 0;
		for (const day of days) {
			running += day.pnl;
			peak = Math.max(peak, running);
			maxDd = Math.max(maxDd, peak - running);
		}
		const clvVals = [...clvByDecision.values()];
		const clvN = clvVals.length;
		const avgClv = clvN > 0 ? round6(clvVals.reduce((a, b) => a + b, 0) / clvN) : null;
		const clvBeatRate = clvN > 0 ? round6(clvVals.filter((v) => v > 0).length / clvN) : null;

		return {
			mode,
			bets_n: scoped.length,
			open_n: scoped.filter((bet) => bet.status === "open").length,
			settled_n: settled.length,
			won_n: days.reduce((acc, day) => acc + day.won_n, 0),
			decided_n: days.reduce((acc, day) => acc + day.decided_n, 0),
			total_pnl: totalPnl,
			stake_settled: round2(settled.reduce((acc, bet) => acc + (bet.actual_stake ?? bet.stake), 0)),
			roi_stake_weighted: decidedStake > 0 ? round6(totalPnl / decidedStake) : null,
			max_drawdown: round2(maxDd),
			avg_clv: avgClv,
			clv_beat_rate: clvBeatRate,
			clv_n: clvN,
			sum_ev_consensus: round6(days.reduce((acc, day) => acc + day.sum_ev_consensus, 0)),
			n_ev_consensus: days.reduce((acc, day) => acc + day.n_ev_consensus, 0),
			sum_ev_model: round6(days.reduce((acc, day) => acc + day.sum_ev_model, 0)),
			n_ev_model: days.reduce((acc, day) => acc + day.n_ev_model, 0),
			days,
		};
	};
	return {
		paper: face("paper"),
		live: face("live"),
		competitions: [...competitions].sort(),
		markets: [...markets].sort(),
		strategy_versions: [...strategyVersions].sort(),
		has_unversioned_strategy: hasUnversioned,
	};
}
