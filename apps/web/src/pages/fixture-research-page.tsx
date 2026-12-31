import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { createFixtureNote, fetchFixtureNotes, fetchFixtureResearch, fetchFixtureVenueRouting } from "../api/goalx";
import { AppShell } from "../components/app-shell";
import { MultiMarketTimelineChart } from "../components/charts/multi-market-timeline-chart";
import type { TimelineWindow } from "../components/charts/multi-market-timeline-option";
import { CrossVenueHedgeCalculator } from "../components/data/cross-venue-hedge-calculator";
import { PitTimeMachineBar } from "../components/data/pit-time-machine-bar";
import { type MatrixCrsCellQuote, ScoreMatrixHeatmap } from "../components/data/score-matrix-heatmap";
import { PolymarketSynthesisPanel, SemanticOrderbookLadder } from "../components/data/semantic-orderbook-ladder";
import { ThreeVenueRoutingCard } from "../components/data/three-venue-routing-card";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import {
	DiagnosticBadge,
	EligibilityBadge,
	euObservedAt,
	evText,
	isPickable,
	kickoffInfo,
	localTime,
	minutesAgo,
	OddsButton,
	oddsText,
	SELECTIONS,
} from "../components/had-quote-ui";
import { StatusToast } from "../components/status-toast";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { UnifiedSlipDock, useHadBasket } from "../features/betting";
import { EvidenceChainSection } from "../features/evidence";
import { basketActions, newRequestId, useBasket } from "../lib/basket-store";
import {
	type BookGroupTier,
	classifyBookGroup,
	computeBookDevig,
	computeOddsMovement,
	sortBooksByGroup,
} from "../lib/book-devig";
import { fixtureNotesKey, fixtureResearchKey, fixtureVenueRoutingKey } from "../lib/query-keys";
import { type DeskSearch, type FixtureDetailTab, sanitizeDeskSearchForView } from "../lib/route-search";
import {
	blockingReasonLabel,
	eligible,
	formatDiagnosticDelta,
	formatDiagnosticReference,
	formatValuation,
	selectionSnapshot,
	unpricedDiagnosticReference,
} from "../lib/selection-valuation";
import { pct, SELECTION_LABELS, TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";
import { useWorkstation, workstationActions } from "../lib/workstation-store";

const RESEARCH_TABS: readonly { key: FixtureDetailTab; shortcut: string; label: string }[] = [
	{ key: "summary", shortcut: "1", label: "总览比价" },
	{ key: "odds", shortcut: "2", label: "赔率时序" },
	{ key: "matrix", shortcut: "3", label: "定价核矩阵" },
	{ key: "evidence", shortcut: "4", label: "首发与证据链" },
	{ key: "notes", shortcut: "5", label: "研判笔记" },
];

const NOTE_KIND_LABELS: Record<string, string> = {
	prematch: "赛前判断",
	postmatch: "赛后复盘",
};

const BOOK_GROUP_LABELS: Record<BookGroupTier, string> = {
	sharp: "尖锐锚",
	mainstream: "主流",
	other: "软书/其他",
};

const CRS_OTHER_LABELS: Record<string, string> = {
	h_other: "胜其他",
	d_other: "平其他",
	a_other: "负其他",
};

function bookLabel(book: { book: string; name?: string | null }): string {
	return book.name || bookName(book.book);
}

function bookName(source: string): string {
	const parts = source.split(":");
	return parts[parts.length - 1] || source;
}

function gapText(seconds: number): string {
	if (seconds < 90) return `${Math.round(seconds)}s`;
	if (seconds < 5400) return `${Math.round(seconds / 60)}分钟`;
	return `${(seconds / 86400).toFixed(1)}天`;
}

function clockMinutes(seconds: number | null | undefined): string {
	if (seconds === null || seconds === undefined) return "—";
	return `${Math.round(seconds / 60)}分钟前`;
}

function isEditableTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	const tag = target.tagName;
	return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export function FixtureResearchPage() {
	const { id } = useParams({ from: "/fixtures/$id" });
	const search = useSearch({ from: "/fixtures/$id" });
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const workstation = useWorkstation();
	const rawBasket = useBasket();

	const activeTab: FixtureDetailTab = search.tab ?? "summary";
	const asOf = search.asOf ?? null;

	useEffect(() => {
		workstationActions.setActiveAsOf(asOf);
		return () => {
			workstationActions.setActiveAsOf(null);
		};
	}, [asOf]);

	// Keyboard 1..5 tab switching (guarded against editable targets and modifiers).
	useEffect(() => {
		function onKeyDown(event: KeyboardEvent) {
			if (isEditableTarget(event.target) || event.metaKey || event.ctrlKey || event.altKey) return;
			const found = RESEARCH_TABS.find((t) => t.shortcut === event.key);
			if (!found) return;
			event.preventDefault();
			void navigate({
				to: "/fixtures/$id",
				params: { id },
				search: { ...search, tab: found.key },
			});
		}
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, [id, navigate, search]);

	const fixtureId = Number(id);
	const [timelineWindow, setTimelineWindow] = useState<TimelineWindow>("all");
	const [noteKind, setNoteKind] = useState<"prematch" | "postmatch">("prematch");
	const [noteBody, setNoteBody] = useState("");
	const [noteError, setNoteError] = useState<string | null>(null);

	const research = useQuery({
		queryKey: fixtureResearchKey(fixtureId, asOf ?? undefined),
		queryFn: () => fetchFixtureResearch(fixtureId, asOf ?? undefined),
		retry: false,
	});
	const venueRouting = useQuery({
		queryKey: fixtureVenueRoutingKey(fixtureId, asOf ?? undefined),
		queryFn: () => fetchFixtureVenueRouting(fixtureId, asOf ?? undefined),
		enabled: Number.isFinite(fixtureId) && fixtureId > 0,
		retry: false,
	});

	// Persist lastFixtureId only when the fixture resolves cleanly; clear stale id on 404.
	useEffect(() => {
		if (research.data) {
			workstationActions.setLastFixtureId(id);
		} else if (
			research.isError &&
			typeof research.error === "object" &&
			research.error !== null &&
			"status" in research.error &&
			Number((research.error as { status: unknown }).status) === 404 &&
			workstation.lastFixtureId === id
		) {
			workstationActions.setLastFixtureId(null);
		}
	}, [id, research.data, research.error, research.isError, workstation.lastFixtureId]);

	const notesQuery = useQuery({
		queryKey: fixtureNotesKey(fixtureId, asOf ?? undefined),
		queryFn: () => fetchFixtureNotes(fixtureId, asOf ?? undefined),
		enabled: activeTab === "notes",
	});
	const addNoteMutation = useMutation({
		mutationFn: () => createFixtureNote(fixtureId, { note_kind: noteKind, body: noteBody.trim() }),
		onSuccess: () => {
			setNoteBody("");
			setNoteError(null);
			void queryClient.invalidateQueries({ queryKey: fixtureNotesKey(fixtureId, asOf ?? undefined) });
		},
		onError: () => {
			setNoteError("笔记保存失败，请确认内容非空且后端可用。");
		},
	});

	const now = useNow();
	const data = research.data;
	const canPick = Boolean(data && isPickable(data, now) && !asOf);
	const basket = useHadBasket(now, [], (_fixture, selection) => {
		const probability = data?.fair_prob?.[selection] ?? data?.consensus?.probability[selection];
		return probability === null || probability === undefined
			? null
			: {
					value: probability,
					source: "research:consensus",
					at: euObservedAt(data?.had_quote),
				};
	});

	const kickoff = data ? kickoffInfo(data.kickoff_utc, asOf ? new Date(asOf).getTime() : now) : undefined;
	const jcAge = data ? minutesAgo(data.jc_updated_at, asOf ? new Date(asOf).getTime() : now) : null;
	const backSearch: DeskSearch = sanitizeDeskSearchForView(
		(workstation.lastDeskSearch as DeskSearch | null) ?? { view: "tape" },
	);

	function updateAsOf(nextAsOf: string | null) {
		const next: { tab?: FixtureDetailTab; asOf?: string } = { ...search };
		if (nextAsOf) {
			next.asOf = nextAsOf;
		} else {
			delete next.asOf;
		}
		void navigate({ to: "/fixtures/$id", params: { id }, search: next });
	}

	function toggleResearchGoalsLeg(opts: {
		market: "ttg" | "crs";
		code: string;
		odds: number;
		label: string;
		evValue: number | null;
	}) {
		const { market, code, odds, label, evValue } = opts;
		if (!data || asOf) return;
		const exists = rawBasket.goalsLegs.some(
			(l) => l.fixture_id === data.fixture_id && l.market === market && l.selection === code,
		);
		if (exists) {
			basketActions.setGoalsLegs(
				rawBasket.goalsLegs.filter(
					(l) => !(l.fixture_id === data.fixture_id && l.market === market && l.selection === code),
				),
			);
			return;
		}
		const valuation = selectionSnapshot(data, market, code, odds);
		if (data.valuations !== undefined && (!valuation || !eligible(valuation, now))) return;
		basketActions.setGoalsLegs([
			...rawBasket.goalsLegs,
			{
				fixture_id: data.fixture_id,
				match_code: data.match_code ?? `场次#${data.fixture_id}`,
				business_date: data.business_date,
				home_team: data.home_team,
				away_team: data.away_team,
				kickoff_utc: data.kickoff_utc,
				market,
				selection: code,
				label,
				odds,
				ev: valuation?.ev_lower ?? evValue,
				valuation,
				request_id: newRequestId(),
			},
		]);
	}

	function toggleResearchHhadLeg(sel: "h" | "d" | "a", odds: number) {
		if (!data?.hhad_quote || asOf) return;
		const line = data.hhad_quote.goal_line ?? 0;
		const lineText = line > 0 ? `+${line}` : String(line);
		const valuation = selectionSnapshot(data, "hhad", sel, odds, data.hhad_quote.goal_line);
		if (!valuation || !eligible(valuation, now)) return;
		const reqId = `research-hhad-${data.fixture_id}-${sel}-${line}`;
		basketActions.toggleHhadLeg({
			fixture_id: data.fixture_id,
			match_code: data.match_code ?? `场次#${data.fixture_id}`,
			business_date: data.business_date,
			home_team: data.home_team,
			away_team: data.away_team,
			kickoff_utc: data.kickoff_utc,
			market: "hhad",
			selection: sel,
			goal_line: data.hhad_quote.goal_line ?? null,
			label: `让球${lineText} ${SELECTION_LABELS[sel]}`,
			odds,
			single_eligible: valuation.single_eligible,
			valuation,
			request_id: reqId,
		});
	}

	const crsQuotesMap: Record<string, MatrixCrsCellQuote> = {};
	for (const item of data?.crs_quote?.selections ?? []) {
		crsQuotesMap[item.code] = { odds: item.odds ?? null, ev_lower: item.ev_lower ?? null };
	}
	const selectedCrsCodes = new Set(
		rawBasket.goalsLegs.filter((l) => l.fixture_id === fixtureId && l.market === "crs").map((l) => l.selection),
	);
	const canPickCrs = Boolean(
		data &&
			!asOf &&
			(data.valuations === undefined
				? data.crs_quote?.pickable === true
				: data.valuations.some((v) => v.market_code === "crs" && eligible(v, now))),
	);
	const canPickTtg = Boolean(
		data &&
			!asOf &&
			(data.valuations === undefined
				? data.ttg_quote?.pickable === true
				: data.valuations.some((v) => v.market_code === "ttg" && eligible(v, now))),
	);
	const canPickHhad = Boolean(
		data &&
			!asOf &&
			(data.valuations === undefined
				? data.hhad_quote?.pickable === true
				: data.valuations.some((v) => v.market_code === "hhad" && eligible(v, now))),
	);

	const jcHadDevig = data ? computeBookDevig(data.jc_odds, null) : null;
	const jcHhadDevig = data?.hhad_quote ? computeBookDevig(data.hhad_quote.odds, null) : null;
	const sortedBooks = sortBooksByGroup(data?.books ?? []);

	return (
		<AppShell title="单场深研" dockSlip={<UnifiedSlipDock />} onExitAsOf={() => updateAsOf(null)}>
			<div className="pb-24">
				<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
					<nav className="text-sm" aria-label="返回">
						<Link
							to="/desk"
							search={backSearch}
							data-testid="back-to-desk"
							className="text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
						>
							← 返回作战台
						</Link>
					</nav>
					<PitTimeMachineBar asOf={asOf} onChange={updateAsOf} kickoffUtc={data?.kickoff_utc} />
				</div>

				{basket.message ? <StatusToast testid="fixtures-message">{basket.message}</StatusToast> : null}

				{research.isPending ? (
					<div data-testid="research-loading" className="space-y-4">
						<span className="sr-only">加载研究视图…</span>
						<div className="h-8 w-72 animate-pulse rounded bg-muted" />
						<div className="h-40 animate-pulse rounded-lg bg-muted" />
					</div>
				) : null}

				{research.isError
					? (() => {
							const status =
								typeof research.error === "object" && research.error !== null && "status" in research.error
									? Number((research.error as { status: unknown }).status)
									: 0;
							return status === 404 ? (
								<EmptyState
									variant="no-data"
									message="找不到这场研究视图。"
									hint="场次可能不存在、已下架，或尚未入库。"
									action={{ label: "返回作战台", onClick: () => window.history.back() }}
								/>
							) : (
								<EmptyState
									variant="backend-unavailable"
									message="连不上本地后端，研究视图加载失败。"
									hint="请确认本地 API 服务已启动，或前往语料与哨兵工作区检查运行状态后重试。"
									action={{ label: "重试", onClick: () => void research.refetch() }}
								/>
							);
						})()
					: null}

				{data ? (
					<div data-testid="research-page" className="space-y-4">
						{/* Sticky top decision summary header */}
						<header
							className="sticky top-12 z-20 rounded-lg border border-border bg-surface-1/95 p-3.5 backdrop-blur-xs"
							data-testid="research-header"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<div>
									<h2 className="text-base font-medium">
										{data.home_team} <span className="text-muted-foreground">vs</span> {data.away_team}
										<span className="ml-2 text-xs font-normal text-muted-foreground">
											{data.match_code ? `${data.match_code} · ` : "国际场 · "}
											{data.competition}
											{data.tier === "tier1" ? (
												<span className="ml-1 rounded border border-border px-1 text-[11px]">T1</span>
											) : null}
										</span>
									</h2>
									<p
										className={`mt-0.5 text-xs ${TABULAR_NUMS} ${kickoff?.urgent ? "font-medium text-warning" : "text-muted-foreground"}`}
									>
										开赛 {localTime(data.kickoff_utc)}（北京）· {kickoff?.text ?? "—"}
										{jcAge === null ? null : (
											<span className={jcAge > 30 ? "text-warning" : ""}> · 竞彩调盘 {jcAge}m 前</span>
										)}
										{data.joined ? null : " · 未接入欧赔"}
									</p>
								</div>

								<div className="flex flex-wrap items-center gap-2">
									<EligibilityBadge quote={data.had_quote} />
									<div className="flex items-center gap-1">
										{SELECTIONS.map((sel) => (
											<OddsButton
												key={sel}
												fixture={data}
												selection={sel}
												value={data.jc_odds[sel]}
												selected={basket.legs.some(
													(leg) => leg.fixture_id === data.fixture_id && leg.selection === sel,
												)}
												disabled={!canPick}
												onPick={basket.pick}
												testid={`pick-${data.fixture_id}-${sel}`}
											/>
										))}
									</div>
									{!canPick ? (
										<span className="text-[11px] text-muted-foreground">
											{asOf ? "PIT 回放态已锁定选注" : "停售/已开赛/证据未知时不可选注"}
										</span>
									) : null}
								</div>
							</div>
						</header>

						{/* 5-panel URL-synced tab strip */}
						<nav aria-label="深研五联面板" data-testid="research-tabs" className="flex flex-wrap gap-1.5 text-xs">
							{RESEARCH_TABS.map((t) => {
								const active = activeTab === t.key;
								return (
									<Link
										key={t.key}
										to="/fixtures/$id"
										params={{ id }}
										search={{ ...search, tab: t.key }}
										aria-current={active ? "page" : undefined}
										data-testid={`research-tab-${t.key}`}
										className={
											active
												? "inline-flex items-center gap-1.5 rounded-md border border-primary bg-primary px-3 py-1.5 font-medium text-primary-foreground"
												: "inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-3 py-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
										}
									>
										<kbd className="rounded border border-current/25 px-1 font-mono text-[10px]">{t.shortcut}</kbd>
										<span>{t.label}</span>
									</Link>
								);
							})}
						</nav>

						{/* Panel 1: Summary & cross-venue comparison */}
						{activeTab === "summary" ? (
							<div className="space-y-4" data-testid="research-panel-summary">
								<div className="grid gap-4 lg:grid-cols-2">
									<section
										aria-labelledby="research-consensus-heading"
										className="rounded-lg border border-border p-4"
										data-testid="research-consensus"
									>
										<h3 id="research-consensus-heading" className="mb-2 text-sm font-medium">
											<GlossaryTerm id="eu-consensus">统一公允锚与去水共识</GlossaryTerm>
										</h3>
										{data.fair_prob ? (
											<p className={`mb-1.5 text-sm font-medium text-foreground ${TABULAR_NUMS}`}>
												公平概率：
												{SELECTIONS.map((sel) => (
													<span key={sel} className="mr-3">
														{SELECTION_LABELS[sel]} {pct(data.fair_prob?.[sel], 1)}
													</span>
												))}
											</p>
										) : null}
										{data.consensus ? (
											<>
												<p className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
													共识：
													{SELECTIONS.map((sel) => (
														<span key={sel} className="mr-3">
															{SELECTION_LABELS[sel]} {pct(data.consensus?.probability[sel], 1)}
														</span>
													))}
												</p>
												<p className="mt-1 text-xs text-muted-foreground">
													<GlossaryTerm id="books">books</GlossaryTerm> {data.consensus.books} 家三向均价 → Shin 去水 ·
													锚等级 {data.anchor_tier ?? "missing"}
													{data.consensus.low_confidence ? (
														<span
															className="ml-1.5 rounded bg-warning/10 px-1.5 py-0.5 text-foreground"
															data-testid="consensus-low-confidence"
														>
															<GlossaryTerm id="low-confidence" />
														</span>
													) : null}
												</p>
											</>
										) : (
											<p className="text-sm text-muted-foreground">共识不可得——三向报价不全或无欧赔。</p>
										)}
									</section>

									<section
										aria-labelledby="research-model-heading"
										className="rounded-lg border border-border bg-surface-1 p-4"
										data-testid="research-model"
									>
										<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
											<h3 id="research-model-heading" className="text-sm font-medium">
												<GlossaryTerm id="model-prob">基础 DC 模型（参考诊断位）</GlossaryTerm>
											</h3>
											<span
												data-testid="model-diagnostic-badge"
												className="rounded border border-border bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground"
											>
												参考诊断（不驱动准入）
											</span>
										</div>
										{data.model ? (
											<>
												<p className={`${TABULAR_NUMS} text-sm`}>
													{SELECTIONS.map((sel) => (
														<span key={sel} className="mr-3">
															{SELECTION_LABELS[sel]} {pct(data.model?.probability[sel], 1)}
														</span>
													))}
												</p>
												<p className={`${TABULAR_NUMS} mt-1 text-sm`}>
													<span className="mr-1.5 text-muted-foreground">诊断 EV</span>
													{data.model.ev
														? SELECTIONS.map((sel) => {
																const value = data.model?.ev?.[sel];
																return value === null || value === undefined ? (
																	<span key={sel} className="mr-1.5 text-muted-foreground">
																		—
																	</span>
																) : (
																	<span key={sel} className={`mr-1.5 text-muted-foreground`}>
																		{SELECTION_LABELS[sel]} {evText(value)}
																	</span>
																);
															})
														: "—"}
												</p>
												<p className="mt-1 text-xs text-muted-foreground">
													{data.model.model_version} · 前瞻技能尚未独立越过尖锐收盘锚，仅作方向对照。
												</p>
											</>
										) : (
											<p className="text-sm text-muted-foreground" data-testid="research-model-missing">
												暂无模型预测——模型每日对五大联赛在售场次生成。
											</p>
										)}
									</section>
								</div>

								{/* Three-venue routing comparison card (PEVE-10 / Ex-E10, read-only) */}
								<ThreeVenueRoutingCard routing={venueRouting.data} />

								{/* Polymarket synthesis + orderbooks + read-only hedge calc */}
								<section
									aria-labelledby="research-polymarket-heading"
									className="space-y-3 rounded-lg border border-border p-4"
									data-testid="research-panel-polymarket"
								>
									<h3 id="research-polymarket-heading" className="text-sm font-medium">
										Polymarket 微观结构与合约语义锁
									</h3>
									{data.polymarket_synthesis ? (
										<PolymarketSynthesisPanel synthesis={data.polymarket_synthesis} />
									) : null}
									{data.polymarket_shadow && data.polymarket_shadow.length > 0 ? (
										<div className="space-y-3">
											{data.polymarket_shadow.map((market) => (
												<SemanticOrderbookLadder key={market.market_id} market={market} />
											))}
										</div>
									) : (
										<p className="text-xs text-muted-foreground" data-testid="polymarket-unmapped-line">
											本场无已确认关联 Polymarket 合约
										</p>
									)}
									<CrossVenueHedgeCalculator
										markets={data.polymarket_shadow ?? []}
										defaultLockedOdds={data.jc_odds.h ?? 2.1}
									/>
								</section>
							</div>
						) : null}

						{/* Panel 2: Per-book odds & Multi-market timeline */}
						{activeTab === "odds" ? (
							<div className="space-y-4" data-testid="research-panel-odds">
								{data.had_quote ? (
									<p
										className="rounded-lg border border-border bg-surface-1 px-3 py-2 text-xs text-muted-foreground"
										data-testid="research-clocks"
									>
										五时钟：确认观测 {clockMinutes(data.had_quote.jc_observed_age_seconds)} · 价格未变{" "}
										{clockMinutes(data.had_quote.jc_age_seconds)} · 销售确认{" "}
										{clockMinutes(data.had_quote.sale_age_seconds)} · 欧赔观测{" "}
										{clockMinutes(data.had_quote.eu_age_seconds)} · 两源时差{" "}
										{data.had_quote.pair_gap_seconds === null || data.had_quote.pair_gap_seconds === undefined
											? "—"
											: gapText(data.had_quote.pair_gap_seconds)}
										（分钟前；判定口径=价格未变 300s，其余仅记录；两源时差对 corpus 链=出版时滞口径可跨日，非实时钟）
									</p>
								) : null}

								<section
									aria-labelledby="research-timeline-heading"
									className="rounded-lg border border-border p-4"
									data-testid="research-panel-timeline"
								>
									<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
										<h3 id="research-timeline-heading" className="text-sm font-medium">
											多市场时序轨迹
											<span className="ml-2 text-xs font-normal text-muted-foreground">
												平博尖锐锚 / 皇冠共识 / 竞彩 SP / Polymarket ($500 VWAP)
											</span>
										</h3>
										<fieldset className="flex gap-1 text-xs" aria-label="时间窗切换">
											{(
												[
													["all", "全程"],
													["24h", "24h"],
													["2h", "临场 2h"],
												] as const
											).map(([win, label]) => (
												<button
													key={win}
													type="button"
													onClick={() => setTimelineWindow(win)}
													aria-pressed={timelineWindow === win}
													data-testid={`timeline-window-${win}`}
													className={
														timelineWindow === win
															? "rounded border border-primary bg-primary px-2 py-0.5 text-primary-foreground"
															: "rounded border border-border bg-card px-2 py-0.5 text-muted-foreground hover:bg-muted"
													}
												>
													{label}
												</button>
											))}
										</fieldset>
									</div>
									<MultiMarketTimelineChart
										points={data.timeline ?? []}
										anchors={data.timeline_anchors ?? []}
										window={timelineWindow}
									/>
								</section>

								<section aria-labelledby="research-books-heading">
									<h3 id="research-books-heading" className="mb-2 text-sm font-medium">
										逐书赔率明细（<span className={TABULAR_NUMS}>{sortedBooks.length}</span> 家 · 三向等比例去水偏差）
									</h3>
									{sortedBooks.length === 0 ? (
										<p className="rounded-lg border border-dashed border-border p-4 text-sm text-muted-foreground">
											暂无欧赔逐书报价。
										</p>
									) : (
										<div className="overflow-x-auto rounded-lg border border-border" data-testid="research-books">
											<Table data-density="compact">
												<TableHeader>
													<TableRow>
														<TableHead>来源 / 分组</TableHead>
														<TableHead>主胜</TableHead>
														<TableHead>平</TableHead>
														<TableHead>客胜</TableHead>
														<TableHead>返还率</TableHead>
														<TableHead>捕获（北京）</TableHead>
													</TableRow>
												</TableHeader>
												<TableBody>
													<TableRow data-testid="research-jc-row" className="bg-surface-1/60">
														<TableCell className="whitespace-nowrap font-medium">
															<span>竞彩（投注价）</span>
															<span className="ml-1.5 rounded border border-border px-1 py-0.5 text-[10px] font-normal text-muted-foreground">
																{(data.had_quote?.single_eligible ?? data.is_single) ? "单固" : "非单固"}
															</span>
														</TableCell>
														{SELECTIONS.map((sel) => (
															<TableCell key={sel} className={TABULAR_NUMS}>
																{oddsText(data.jc_odds[sel])}
															</TableCell>
														))}
														<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
															{jcHadDevig?.returnRate !== null && jcHadDevig?.returnRate !== undefined
																? `${(jcHadDevig.returnRate * 100).toFixed(1)}%`
																: "—"}
														</TableCell>
														<TableCell className="text-xs text-muted-foreground">
															{data.jc_updated_at ? localTime(data.jc_updated_at) : "—"}
														</TableCell>
													</TableRow>
													{data.hhad_quote ? (
														<TableRow data-testid="research-jc-hhad-row" className="bg-surface-1/40">
															<TableCell className="whitespace-nowrap font-medium">
																<span>
																	竞彩 HHAD（
																	{(data.hhad_quote.goal_line ?? 0) > 0
																		? `+${data.hhad_quote.goal_line}`
																		: (data.hhad_quote.goal_line ?? 0)}
																	）
																</span>
																<span className="ml-1.5 rounded border border-border px-1 py-0.5 text-[10px] font-normal text-muted-foreground">
																	{data.hhad_quote.single_eligible ? "单固" : "非单固"}
																</span>
															</TableCell>
															{SELECTIONS.map((sel) => (
																<TableCell key={sel} className={TABULAR_NUMS}>
																	{oddsText(data.hhad_quote?.odds[sel])}
																</TableCell>
															))}
															<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
																{jcHhadDevig?.returnRate !== null && jcHhadDevig?.returnRate !== undefined
																	? `${(jcHhadDevig.returnRate * 100).toFixed(1)}%`
																	: "—"}
															</TableCell>
															<TableCell className="text-xs text-muted-foreground">
																{data.hhad_quote.updated_at ? localTime(data.hhad_quote.updated_at) : "—"}
															</TableCell>
														</TableRow>
													) : null}
													{sortedBooks.map((book) => {
														const analysis = computeBookDevig(book.odds, data.consensus?.probability ?? null);
														const tierGroup = classifyBookGroup(
															book.book,
															book.name,
															(book as { tier_group?: BookGroupTier }).tier_group ?? null,
														);
														const openTriple = (
															book as { open_odds?: { h?: number | null; d?: number | null; a?: number | null } | null }
														).open_odds;
														return (
															<TableRow key={book.book} data-testid="research-book-row">
																<TableCell className="whitespace-nowrap" title={book.book}>
																	<span>{bookLabel(book)}</span>
																	<span
																		className={`ml-1.5 rounded px-1 py-0.5 text-[10px] ${
																			tierGroup === "sharp"
																				? "bg-info/10 font-medium text-info"
																				: "bg-surface-2 text-muted-foreground"
																		}`}
																	>
																		{BOOK_GROUP_LABELS[tierGroup]}
																	</span>
																</TableCell>
																{SELECTIONS.map((sel) => {
																	const odds = book.odds[sel];
																	const flag = analysis.flagged[sel];
																	const move = computeOddsMovement(openTriple?.[sel], odds);
																	return (
																		<TableCell key={sel} className={TABULAR_NUMS} data-testid={`book-odds-${sel}`}>
																			{odds === null || odds === undefined ? (
																				"—"
																			) : (
																				<span className="inline-flex items-center gap-1">
																					{flag ? (
																						<span className="rounded bg-warning/10 px-1 text-foreground">
																							{odds.toFixed(2)}
																							<span className="ml-1 text-xs">{flag === "up" ? "↑" : "↓"}</span>
																						</span>
																					) : (
																						<span>{odds.toFixed(2)}</span>
																					)}
																					{move ? (
																						<span
																							title={`初盘 ${openTriple?.[sel]?.toFixed(2)} → 现盘 ${odds.toFixed(2)}`}
																							className="text-[10px] text-muted-foreground"
																						>
																							{move.direction === "down" ? "↘" : "↗"}
																						</span>
																					) : null}
																				</span>
																			)}
																		</TableCell>
																	);
																})}
																<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
																	{analysis.complete && analysis.returnRate !== null
																		? `${(analysis.returnRate * 100).toFixed(1)}%`
																		: "缺项不评"}
																</TableCell>
																<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
																	{book.captured_at ? localTime(book.captured_at) : "—"}
																</TableCell>
															</TableRow>
														);
													})}
												</TableBody>
											</Table>
										</div>
									)}
								</section>
							</div>
						) : null}

						{/* Panel 3: PricingKernel waterfall, 7×7 ScoreMatrix & in-place HHAD / TTG / CRS picking */}
						{activeTab === "matrix" ? (
							<section
								aria-labelledby="research-matrix-heading"
								className="space-y-4 rounded-lg border border-border p-4"
								data-testid="research-panel-matrix"
							>
								<h3 id="research-matrix-heading" className="text-sm font-medium">
									定价核瀑布与 7×7 ScoreMatrix / Skellam 全玩法选注台
								</h3>
								{data.kernel_lab ? (
									<ScoreMatrixHeatmap
										grid7x7={data.kernel_lab.grid_7x7}
										skellamMargins={data.kernel_lab.skellam_margins}
										hhadGoalLine={data.kernel_lab.hhad_goal_line}
										lamHome={data.kernel_lab.lam_home}
										lamAway={data.kernel_lab.lam_away}
										rho={data.kernel_lab.rho}
										alphaHt={data.kernel_lab.alpha_ht}
										htSource={data.kernel_lab.ht_source}
										sigmaP={data.kernel_lab.sigma_p}
										waterfall={data.kernel_lab.waterfall ?? []}
										crsQuotes={Object.keys(crsQuotesMap).length > 0 ? crsQuotesMap : undefined}
										selectedCrsCodes={selectedCrsCodes}
										canPickCrs={canPickCrs}
										pickDisabledReason={
											asOf ? "PIT 回放态已锁定选注" : !canPickCrs ? "当前场次已停售或无 CRS 挂牌" : undefined
										}
										onToggleCrs={(code, quote) => {
											if (quote.odds && quote.odds > 1) {
												toggleResearchGoalsLeg({
													market: "crs",
													code,
													odds: quote.odds,
													label: `比分 ${code}`,
													evValue: quote.ev_lower,
												});
											}
										}}
									/>
								) : (
									<p className="text-xs text-muted-foreground">暂无定价核矩阵——待市场隐含快照或模型预测入库。</p>
								)}

								{/* HHAD quick pick strip */}
								{data.hhad_quote ? (
									<div
										data-testid="research-hhad-strip"
										className="space-y-2 rounded-md border border-border bg-surface-1 p-3 text-xs"
									>
										<div className="flex flex-wrap items-center justify-between gap-2">
											<span className="font-medium text-foreground">
												HHAD 让球胜平负（让球线{" "}
												{(data.hhad_quote.goal_line ?? 0) > 0
													? `+${data.hhad_quote.goal_line}`
													: (data.hhad_quote.goal_line ?? 0)}
												）
											</span>
											<span className="text-[11px] text-muted-foreground">
												{data.hhad_quote.single_eligible ? "支持单关" : "仅限串关"}
											</span>
										</div>
										<div className="grid grid-cols-3 gap-2">
											{SELECTIONS.map((sel) => {
												const odds = data.hhad_quote?.odds[sel] ?? null;

												const inBasket = rawBasket.hhadLegs.some(
													(l) => l.fixture_id === data.fixture_id && l.selection === sel,
												);
												const row = selectionSnapshot(data, "hhad", sel, odds ?? 0, data.hhad_quote?.goal_line);
												const diag = !row
													? unpricedDiagnosticReference(data, "hhad", sel, data.hhad_quote?.goal_line)
													: null;
												const evLow =
													row?.ev_lower ??
													(data.valuations === undefined ? (data.hhad_quote?.ev_lower?.[sel] ?? null) : null);
												const allowed = canPickHhad && (data.valuations === undefined || (!!row && eligible(row, now)));
												const positive = allowed && evLow !== null && evLow > 0;
												return (
													<button
														key={sel}
														type="button"
														title={row ? formatValuation(row) : diag ? formatDiagnosticReference(diag) : undefined}
														data-testid={`pick-hhad-${sel}`}
														data-diagnostic-only={diag ? "true" : undefined}
														aria-pressed={inBasket}
														disabled={!allowed || odds === null || odds <= 1}
														onClick={() => odds !== null && toggleResearchHhadLeg(sel, odds)}
														className={`flex items-center justify-between rounded border px-2.5 py-1.5 ${TABULAR_NUMS} ${
															inBasket
																? "border-primary bg-primary text-primary-foreground"
																: positive
																	? "border-profit/50 bg-card font-medium text-profit hover:bg-muted"
																	: diag
																		? "border-border bg-surface-2 text-muted-foreground"
																		: "border-border bg-card text-foreground hover:bg-muted"
														} disabled:cursor-not-allowed disabled:opacity-50`}
													>
														<span className="flex items-center gap-1">
															<span>让{SELECTION_LABELS[sel]}</span>
															{diag ? <DiagnosticBadge reference={diag} /> : null}
														</span>
														<span className="font-mono">
															{odds ? `@${odds.toFixed(2)}` : "—"}
															{evLow !== null
																? ` (${evLow >= 0 ? "+" : ""}${(evLow * 100).toFixed(2)}%)`
																: diag
																	? ` (${formatDiagnosticDelta(diag.raw_price_delta_pct)})`
																	: ""}
														</span>
													</button>
												);
											})}
										</div>
									</div>
								) : null}

								{/* TTG 8-band compact pick strip */}
								{data.ttg_quote && (data.ttg_quote.selections ?? []).length > 0 ? (
									<div
										data-testid="research-ttg-strip"
										className="space-y-2 rounded-md border border-border bg-surface-1 p-3 text-xs"
									>
										<span className="font-medium text-foreground">TTG 总进球（0–7+ 球就地选注）</span>
										<div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 lg:grid-cols-8">
											{(data.ttg_quote.selections ?? []).map((sel) => {
												const odds = sel.odds ?? null;
												const evLow = sel.ev_lower ?? null;
												const inBasket = rawBasket.goalsLegs.some(
													(l) => l.fixture_id === data.fixture_id && l.market === "ttg" && l.selection === sel.code,
												);
												const row = selectionSnapshot(data, "ttg", sel.code, odds ?? 0);
												const diag = !row ? unpricedDiagnosticReference(data, "ttg", sel.code) : null;
												const allowed = canPickTtg && (data.valuations === undefined || (!!row && eligible(row, now)));
												const positive = allowed && evLow !== null && evLow > 0;
												const labelText = sel.code === "7" ? "7+球" : `${sel.code}球`;
												return (
													<button
														key={sel.code}
														type="button"
														title={row ? formatValuation(row) : diag ? formatDiagnosticReference(diag) : undefined}
														data-testid={`pick-ttg-${sel.code}`}
														data-diagnostic-only={diag ? "true" : undefined}
														aria-pressed={inBasket}
														disabled={!allowed || odds === null || odds <= 1}
														onClick={() =>
															odds !== null &&
															toggleResearchGoalsLeg({
																market: "ttg",
																code: sel.code,
																odds,
																label: `总进球 ${labelText}`,
																evValue: evLow,
															})
														}
														className={`flex flex-col items-center rounded border px-2 py-1.5 ${TABULAR_NUMS} ${
															inBasket
																? "border-primary bg-primary text-primary-foreground"
																: positive
																	? "border-profit/50 bg-card font-medium text-profit hover:bg-muted"
																	: diag
																		? "border-border bg-surface-2 text-muted-foreground"
																		: "border-border bg-card text-foreground hover:bg-muted"
														} disabled:cursor-not-allowed disabled:opacity-50`}
													>
														<span>
															{labelText}
															{positive ? " +EV" : ""}
														</span>
														<span className="font-mono text-[11px]">{odds ? `@${odds.toFixed(2)}` : "—"}</span>
														{diag ? (
															<span className="mt-0.5 rounded border border-border bg-surface-2 px-1 text-[9px] text-muted-foreground">
																{blockingReasonLabel(diag.blocking_reason_code)}
															</span>
														) : null}
													</button>
												);
											})}
										</div>
									</div>
								) : null}

								{/* CRS "other" 3-tier buttons */}
								{data.crs_quote &&
								(data.crs_quote.selections ?? []).some((s) => s.code in CRS_OTHER_LABELS && s.odds && s.odds > 1) ? (
									<div className="flex flex-wrap gap-2 text-xs" data-testid="research-crs-other-strip">
										{(data.crs_quote.selections ?? [])
											.filter((s) => s.code in CRS_OTHER_LABELS)
											.map((s) => {
												const odds = s.odds ?? null;
												const evLow = s.ev_lower ?? null;
												const inBasket = selectedCrsCodes.has(s.code);
												const row = selectionSnapshot(data, "crs", s.code, odds ?? 0);
												const diag = !row ? unpricedDiagnosticReference(data, "crs", s.code) : null;
												const allowed = canPickCrs && (data.valuations === undefined || (!!row && eligible(row, now)));
												const positive = allowed && evLow !== null && evLow > 0;
												const lbl = CRS_OTHER_LABELS[s.code] ?? s.code;
												return (
													<button
														key={s.code}
														type="button"
														title={row ? formatValuation(row) : diag ? formatDiagnosticReference(diag) : undefined}
														data-testid={`pick-crs-${s.code}`}
														data-diagnostic-only={diag ? "true" : undefined}
														aria-pressed={inBasket}
														disabled={!allowed || odds === null || odds <= 1}
														onClick={() =>
															odds !== null &&
															toggleResearchGoalsLeg({
																market: "crs",
																code: s.code,
																odds,
																label: `比分 ${lbl}`,
																evValue: evLow,
															})
														}
														className={`rounded border px-2.5 py-1 ${TABULAR_NUMS} ${
															inBasket
																? "border-primary bg-primary text-primary-foreground"
																: positive
																	? "border-profit/50 bg-card font-medium text-profit hover:bg-muted"
																	: diag
																		? "border-border bg-surface-2 text-muted-foreground"
																		: "border-border bg-card text-foreground hover:bg-muted"
														} disabled:cursor-not-allowed disabled:opacity-50`}
													>
														{lbl} {odds ? `@${odds.toFixed(2)}` : "—"}
														{positive ? " (+EV)" : diag ? ` · ${blockingReasonLabel(diag.blocking_reason_code)}` : ""}
													</button>
												);
											})}
									</div>
								) : null}
							</section>
						) : null}

						{/* Panel 4: Lineup / schedule context / half-split npxG & Evidence chain */}
						{activeTab === "evidence" ? (
							<div className="space-y-4" data-testid="research-panel-evidence">
								<section
									aria-labelledby="research-lineup-heading"
									className="space-y-3 rounded-lg border border-border p-4"
									data-testid="research-panel-lineup"
								>
									<div className="flex flex-wrap items-center justify-between gap-2">
										<h3 id="research-lineup-heading" className="text-sm font-medium">
											首发身价、赛程语境与半场分拆真 npxG
										</h3>
										<span
											data-testid="lineup-status-badge"
											className={
												data.half_npxg_card?.lineup_status === "confirmed"
													? "rounded bg-info/10 px-2 py-0.5 text-xs text-info"
													: "rounded border border-border px-2 py-0.5 text-xs text-muted-foreground"
											}
										>
											{data.half_npxg_card?.lineup_status === "confirmed"
												? "官方首发已确认"
												: data.half_npxg_card?.lineup_status === "expected"
													? "预计首发（待 -75m 确认）"
													: "未获取 · 待 -75m 官方首发"}
										</span>
									</div>
									<div className={`grid gap-3 text-xs sm:grid-cols-3 ${TABULAR_NUMS}`}>
										<div className="rounded border border-border bg-surface-1 p-2.5">
											<p className="mb-1 font-medium">首发与身价折损</p>
											<p className="text-muted-foreground">
												身价变化：
												{data.half_npxg_card?.lineup_value_drop_pct !== null &&
												data.half_npxg_card?.lineup_value_drop_pct !== undefined
													? `${data.half_npxg_card.lineup_value_drop_pct.toFixed(1)}%`
													: "待首发确认"}
											</p>
											{data.half_npxg_card?.home_lineup?.length || data.half_npxg_card?.away_lineup?.length ? (
												<p className="mt-1 text-muted-foreground">
													主 {data.half_npxg_card.home_lineup?.length ?? 0} 人 / 客{" "}
													{data.half_npxg_card.away_lineup?.length ?? 0} 人已登记
												</p>
											) : (
												<p className="mt-1 text-muted-foreground">名单：暂无已入库 11 人名单</p>
											)}
										</div>
										<div className="rounded border border-border bg-surface-1 p-2.5">
											<p className="mb-1 font-medium">半场真 npxG / 红牌减员</p>
											<p className="text-muted-foreground">
												主：H1 {data.half_npxg_card?.home_h1_npxg?.toFixed(2) ?? "—"} / H2{" "}
												{data.half_npxg_card?.home_h2_npxg?.toFixed(2) ?? "—"} · 红牌{" "}
												{data.half_npxg_card?.home_red_minutes == null
													? "未知"
													: `${data.half_npxg_card.home_red_minutes}m`}
											</p>
											<p className="text-muted-foreground">
												客：H1 {data.half_npxg_card?.away_h1_npxg?.toFixed(2) ?? "—"} / H2{" "}
												{data.half_npxg_card?.away_h2_npxg?.toFixed(2) ?? "—"} · 红牌{" "}
												{data.half_npxg_card?.away_red_minutes == null
													? "未知"
													: `${data.half_npxg_card.away_red_minutes}m`}
											</p>
										</div>
										<div className="rounded border border-border bg-surface-1 p-2.5">
											<p className="mb-1 font-medium">伤停、赛程间隔与气象</p>
											<p className="text-muted-foreground">
												伤停：{data.half_npxg_card?.injuries?.length ? data.half_npxg_card.injuries.join("、") : "暂无"}
											</p>
											<p className="text-muted-foreground">
												休息间隔：
												{data.half_npxg_card?.home_rest_days !== null &&
												data.half_npxg_card?.home_rest_days !== undefined
													? `主 ${data.half_npxg_card.home_rest_days.toFixed(1)}天`
													: "主暂无"}
												{" / "}
												{data.half_npxg_card?.away_rest_days !== null &&
												data.half_npxg_card?.away_rest_days !== undefined
													? `客 ${data.half_npxg_card.away_rest_days.toFixed(1)}天`
													: "客暂无"}
											</p>
											<p className="text-muted-foreground">
												气象/阶段：{data.half_npxg_card?.weather_summary ?? "暂无严格赛前预报"}
												{data.half_npxg_card?.motivation_note ? ` · ${data.half_npxg_card.motivation_note}` : ""}
											</p>
										</div>
									</div>
								</section>
								<EvidenceChainSection fixtureId={fixtureId} />
							</div>
						) : null}

						{/* Panel 5: RPO=0 append-only research notes */}
						{activeTab === "notes" ? (
							<section
								aria-labelledby="research-notes-heading"
								className="space-y-4 rounded-lg border border-border p-4"
								data-testid="research-panel-notes"
							>
								<div className="flex flex-wrap items-center justify-between gap-2">
									<h3 id="research-notes-heading" className="text-sm font-medium">
										单场人工研判笔记（RPO=0 · 只追加不可改写）
									</h3>
									{asOf ? (
										<span className="rounded border border-warning/40 bg-warning/10 px-2 py-0.5 text-[11px] text-foreground">
											回放态仅展示截点前历史笔记
										</span>
									) : null}
								</div>

								<form
									className="space-y-2 rounded-md border border-border bg-surface-1 p-3 text-xs"
									onSubmit={(event) => {
										event.preventDefault();
										if (asOf || !noteBody.trim()) return;
										addNoteMutation.mutate();
									}}
								>
									<div className="flex flex-wrap items-center gap-2">
										<select
											data-testid="note-kind-select"
											aria-label="笔记类型"
											disabled={Boolean(asOf)}
											value={noteKind}
											onChange={(e) => setNoteKind(e.target.value as "prematch" | "postmatch")}
											className="rounded border border-border bg-card px-2 py-1 text-xs text-foreground disabled:opacity-50"
										>
											<option value="prematch">赛前判断</option>
											<option value="postmatch">赛后复盘</option>
										</select>
										<span className="text-[11px] text-muted-foreground">
											提交后写入工作台 RPO=0 库，附不可篡改时间戳。
										</span>
									</div>
									<textarea
										data-testid="note-body-input"
										rows={3}
										disabled={Boolean(asOf)}
										placeholder={asOf ? "PIT 回放态已禁用新增笔记" : "记录盘面观察、伤停线索或赛后复盘结论…"}
										value={noteBody}
										onChange={(e) => setNoteBody(e.target.value)}
										className="w-full rounded border border-border bg-card px-2.5 py-1.5 text-xs text-foreground placeholder:text-muted-foreground disabled:opacity-50"
									/>
									{noteError ? <p className="text-[11px] text-destructive">{noteError}</p> : null}
									<button
										type="submit"
										data-testid="note-submit-btn"
										disabled={Boolean(asOf) || !noteBody.trim() || addNoteMutation.isPending}
										className="rounded bg-primary px-3 py-1 font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
									>
										{addNoteMutation.isPending ? "保存中…" : "追加研判笔记"}
									</button>
								</form>

								{notesQuery.isPending ? (
									<p className="text-xs text-muted-foreground">读取笔记中…</p>
								) : notesQuery.data && notesQuery.data.length > 0 ? (
									<ul className="space-y-2" data-testid="fixture-notes-list">
										{notesQuery.data.map((note) => (
											<li key={note.id} className="rounded-md border border-border bg-card p-3 text-xs">
												<div className="mb-1 flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
													<span className="rounded bg-surface-2 px-1.5 py-0.5 font-medium text-foreground">
														{NOTE_KIND_LABELS[note.note_kind] ?? note.note_kind}
													</span>
													<span className={TABULAR_NUMS}>
														{localTime(note.created_at)}（{note.created_at.slice(0, 10)}）
													</span>
												</div>
												<p className="whitespace-pre-wrap leading-relaxed text-foreground">{note.body}</p>
											</li>
										))}
									</ul>
								) : (
									<p className="rounded border border-dashed border-border p-4 text-center text-xs text-muted-foreground">
										本场暂无人工研判笔记。
									</p>
								)}
							</section>
						) : null}
					</div>
				) : null}
			</div>
		</AppShell>
	);
}
