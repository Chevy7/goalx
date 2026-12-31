/**
 * Zero-jump right context dock Inspector for the focused fixture (MD-03 / M-3).
 *
 * Fetches /api/v1/fixtures/{id}/research with active asOf isolation, shows
 * 5-clock freshness, Top-5 sharp books vs venue odds, lineup/injury summary,
 * quick HAD pick buttons (hard-disabled in PIT replay), and lossless deep-link
 * carrying lastDeskSearch.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { fetchFixtureResearch, fetchFixtureVenueRouting } from "../../api/goalx";
import { ThreeVenueRoutingCard } from "../../components/data/three-venue-routing-card";
import {
	DiagnosticBadge,
	EligibilityBadge,
	isPickable,
	OddsButton,
	oddsText,
	SELECTIONS,
} from "../../components/had-quote-ui";
import { useHadBasket } from "../../features/betting";
import { fixtureResearchKey, fixtureVenueRoutingKey } from "../../lib/query-keys";
import {
	type DiagnosticMarketReference,
	formatDiagnosticDelta,
	formatDiagnosticReference,
	unpricedDiagnosticReference,
} from "../../lib/selection-valuation";
import { pct, SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";
import { useNow } from "../../lib/use-now";
import { useWorkstation } from "../../lib/workstation-store";

function clockAgeLabel(seconds: number | null | undefined): string {
	if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
	if (seconds < 90) return `${Math.round(seconds)}s`;
	return `${Math.round(seconds / 60)}m`;
}

export function FixtureInspectorDock() {
	const workstation = useWorkstation();
	const focused = workstation.focusedFixture;
	const activeAsOf = workstation.activeAsOf;
	const now = useNow();

	const researchQuery = useQuery({
		queryKey: fixtureResearchKey(focused?.fixture_id ?? 0, activeAsOf ?? undefined),
		queryFn: () => fetchFixtureResearch(focused?.fixture_id ?? 0, activeAsOf ?? undefined),
		enabled: focused !== null,
		staleTime: 15_000,
	});
	const venueRoutingQuery = useQuery({
		queryKey: fixtureVenueRoutingKey(focused?.fixture_id ?? 0, activeAsOf ?? undefined),
		queryFn: () => fetchFixtureVenueRouting(focused?.fixture_id ?? 0, activeAsOf ?? undefined),
		enabled: focused !== null,
		staleTime: 15_000,
	});

	const data = researchQuery.data;
	const basket = useHadBasket(now, []);

	if (!focused) {
		return (
			<p className="rounded-md border border-dashed border-border p-3 leading-relaxed text-muted-foreground">
				在作战台点击任意行或按 <kbd className="rounded border border-border px-1">j</kbd> /{" "}
				<kbd className="rounded border border-border px-1">k</kbd> 移动焦点，即可零跳转速览五时钟、Top-5
				尖锐书与快捷选注。
			</p>
		);
	}

	const canPick = Boolean(data && isPickable(data, now) && !activeAsOf);
	const topBooks = (data?.books ?? []).slice(0, 5);
	const fixtureLinkSearch = activeAsOf ? { asOf: activeAsOf } : {};

	return (
		<div data-testid="dock-focused-fixture" className="space-y-3 text-xs">
			<div className="space-y-1.5 rounded-md border border-border bg-card p-3">
				<div className="flex items-center justify-between gap-2">
					<span className={`font-mono text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
						{focused.match_code || "国际场"}
					</span>
					{focused.competition ? (
						<span className="rounded bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground">
							{focused.competition}
						</span>
					) : null}
				</div>
				<p className="text-sm font-medium text-foreground">
					{focused.home_team} vs {focused.away_team}
				</p>
				{data ? (
					<div className="flex flex-wrap items-center gap-1.5 pt-0.5">
						<EligibilityBadge quote={data.had_quote} />
						{data.anchor_tier ? (
							<span className="rounded border border-border bg-surface-1 px-1.5 py-0.5 text-[10px] text-muted-foreground">
								{data.anchor_tier === "pinnacle"
									? "平博尖锐锚"
									: data.anchor_tier === "none" || data.anchor_tier === "soft_only"
										? "仅观察（无尖锐锚）"
										: data.anchor_tier}
							</span>
						) : null}
					</div>
				) : null}
			</div>

			{researchQuery.isPending ? (
				<div className="space-y-2 rounded-md border border-border bg-card p-3" data-testid="inspector-loading">
					<div className="h-4 w-3/4 animate-pulse rounded bg-muted" />
					<div className="h-14 animate-pulse rounded bg-muted" />
				</div>
			) : data ? (
				<>
					{/* 5-clock freshness */}
					{data.had_quote ? (
						<div
							className={`rounded-md border border-border bg-card p-2.5 ${TABULAR_NUMS}`}
							data-testid="inspector-clocks"
						>
							<p className="mb-1 text-[11px] font-medium text-foreground">五时钟新鲜度</p>
							<div className="grid grid-cols-2 gap-1 text-[11px] text-muted-foreground">
								<span>观测：{clockAgeLabel(data.had_quote.jc_observed_age_seconds)}</span>
								<span>未变：{clockAgeLabel(data.had_quote.jc_age_seconds)}</span>
								<span>售卖：{clockAgeLabel(data.had_quote.sale_age_seconds)}</span>
								<span>欧赔：{clockAgeLabel(data.had_quote.eu_age_seconds)}</span>
							</div>
						</div>
					) : null}

					{/* Fair prob & quick picks */}
					<div className="space-y-2 rounded-md border border-border bg-card p-2.5">
						<div className="flex items-center justify-between">
							<span className="text-[11px] font-medium text-foreground">统一公平概率与快捷选注</span>
							{activeAsOf ? <span className="text-[10px] text-warning">回放态锁定</span> : null}
						</div>
						{data.fair_prob ? (
							<p className={`text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
								{SELECTIONS.map((sel) => `${SELECTION_LABELS[sel]} ${pct(data.fair_prob?.[sel], 1)}`).join(" · ")}
							</p>
						) : null}
						{(() => {
							const hadDiags = SELECTIONS.map((sel) => ({
								sel,
								ref: unpricedDiagnosticReference(data, "had", sel),
							})).filter(
								(entry): entry is { sel: (typeof SELECTIONS)[number]; ref: DiagnosticMarketReference } =>
									entry.ref !== null,
							);
							const primaryDiag = hadDiags[0]?.ref ?? null;
							if (!primaryDiag) return null;
							return (
								<div
									data-testid="inspector-diagnostic-ref"
									className={`space-y-1 rounded border border-border bg-surface-2 p-2 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}
								>
									<div className="flex items-center justify-between gap-1">
										<DiagnosticBadge reference={primaryDiag} testid="inspector-blocking-badge" />
										<span>{primaryDiag.anchor_book_count} 锚 · 只读诊断</span>
									</div>
									<div className="flex flex-wrap gap-1.5">
										{hadDiags.map(({ sel, ref }) => (
											<span key={sel} title={formatDiagnosticReference(ref)}>
												{SELECTION_LABELS[sel]}{" "}
												{ref.consensus_prob_point !== null && ref.consensus_prob_point !== undefined
													? `${(ref.consensus_prob_point * 100).toFixed(1)}%`
													: "—"}{" "}
												({formatDiagnosticDelta(ref.raw_price_delta_pct)})
											</span>
										))}
									</div>
								</div>
							);
						})()}
						<div className="flex gap-1.5">
							{SELECTIONS.map((sel) => (
								<OddsButton
									key={sel}
									fixture={data}
									selection={sel}
									value={data.jc_odds[sel]}
									selected={basket.legs.some((leg) => leg.fixture_id === data.fixture_id && leg.selection === sel)}
									disabled={!canPick}
									onPick={basket.pick}
									testid={`inspector-pick-${data.fixture_id}-${sel}`}
								/>
							))}
						</div>
					</div>

					{/* Three-venue routing comparison (PEVE-10 / Ex-E10, compact read-only) */}
					<ThreeVenueRoutingCard routing={venueRoutingQuery.data} compact />

					{/* Top-5 sharp books */}
					{topBooks.length > 0 ? (
						<div
							className={`rounded-md border border-border bg-card p-2.5 ${TABULAR_NUMS}`}
							data-testid="inspector-books"
						>
							<p className="mb-1.5 text-[11px] font-medium text-foreground">Top-{topBooks.length} 欧赔对照</p>
							<div className="space-y-1 text-[11px]">
								<div className="flex justify-between font-medium text-foreground">
									<span>竞彩</span>
									<span className="font-mono">
										{oddsText(data.jc_odds.h)} / {oddsText(data.jc_odds.d)} / {oddsText(data.jc_odds.a)}
									</span>
								</div>
								{topBooks.map((book) => (
									<div key={book.book} className="flex justify-between text-muted-foreground">
										<span className="truncate pr-2">{book.name || book.book.split(":").pop()}</span>
										<span className="font-mono">
											{oddsText(book.odds.h)} / {oddsText(book.odds.d)} / {oddsText(book.odds.a)}
										</span>
									</div>
								))}
							</div>
						</div>
					) : null}

					{/* Lineup / injury summary */}
					{data.half_npxg_card ? (
						<div className="rounded-md border border-border bg-card p-2.5 text-[11px]" data-testid="inspector-lineup">
							<p className="font-medium text-foreground">
								阵容：
								{data.half_npxg_card.lineup_status === "confirmed"
									? "官方首发已确认"
									: data.half_npxg_card.lineup_status === "expected"
										? "预计首发"
										: "待 -75m 首发"}
							</p>
							{data.half_npxg_card.injuries && data.half_npxg_card.injuries.length > 0 ? (
								<p className="mt-0.5 text-muted-foreground">
									伤停：{data.half_npxg_card.injuries.slice(0, 3).join("、")}
								</p>
							) : null}
						</div>
					) : null}
				</>
			) : null}

			<Link
				to="/fixtures/$id"
				params={{ id: String(focused.fixture_id) }}
				search={fixtureLinkSearch}
				data-testid="inspector-open-research"
				className="inline-flex w-full items-center justify-center rounded-md border border-primary bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90"
			>
				打开五联深研 →
			</Link>
		</div>
	);
}
