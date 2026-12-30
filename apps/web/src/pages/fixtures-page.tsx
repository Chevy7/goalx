import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useMemo } from "react";
import { fetchTodayFixtures, type TodayFixture } from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { DeskFilterRibbon } from "../components/data/desk-filter-ribbon";
import { DualTrajectorySpark } from "../components/data/dual-trajectory-spark";
import { EvIntervalBar, isQualifiedPositiveEv } from "../components/data/ev-interval-bar";
import { formatLagBadge } from "../components/data/semantic-orderbook-ladder";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import {
	DiagnosticBadge,
	EligibilityBadge,
	evClass,
	evText,
	FLAG_GLOSSARY,
	FLAG_LABELS,
	isPickable,
	isTradableCrossLine,
	kickoffInfo,
	localTime,
	minutesAgo,
	OddsButton,
	PRICE_BAND_DISCLAIMER,
	SELECTIONS,
} from "../components/had-quote-ui";
import { StatusToast } from "../components/status-toast";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { UnifiedSlipDock, useHadBasket } from "../features/betting";
import { basketActions, selectUnifiedLegs, useBasket } from "../lib/basket-store";
import {
	applyDeskFilters,
	hasEligibleAnchorForEdge,
	parseLeaguesParam,
	resolveVenueLens,
	serializeLeaguesParam,
} from "../lib/desk-filter";
import { todayFixturesKey } from "../lib/query-keys";
import type {
	DeskMarketGroup,
	DeskSearch,
	DeskSortKey,
	DeskTierFilter,
	DeskVenueFilter,
	DeskWindowMode,
} from "../lib/route-search";
import {
	type DiagnosticMarketReference,
	eligible,
	formatDiagnosticDelta,
	formatDiagnosticReference,
	formatValuation,
	selectionSnapshot,
	unpricedDiagnosticReference,
} from "../lib/selection-valuation";
import {
	beijingBusinessDate,
	formatFixtureScore,
	isValidIsoDate,
	resolveDeskDateWindow,
	SELECTION_LABELS,
	TABULAR_NUMS,
} from "../lib/ui";
import { useNow } from "../lib/use-now";
import { useWorkstation, workstationActions } from "../lib/workstation-store";

const MarketGoalsPage = lazy(() => import("./market-goals-page").then((m) => ({ default: m.MarketGoalsPage })));

const ANCHOR_LABELS: Record<string, string> = {
	pinnacle: "平博锚",
	crown_fallback: "皇冠锚",
	sbobet_fallback: "利记锚",
	soft_only: "仅软书",
	missing: "仅观察（无尖锐锚）",
	none: "仅观察（无尖锐锚）",
};

const TIER_BADGES: Record<string, string> = {
	tier1: "T1",
	corpus_secondary: "C15",
	non_core: "次级",
};

function EvSpan({ value, allowProfit }: { value: number | null | undefined; allowProfit: boolean }) {
	if (value === null || value === undefined) {
		return <span className="mr-1.5 text-muted-foreground">—</span>;
	}
	const cls = value > 0.002 && !allowProfit ? "text-muted-foreground" : evClass(value);
	return <span className={`mr-1.5 ${cls}`}>{evText(value)}</span>;
}

function isInteractiveClick(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	return target.closest('a,button,input,select,textarea,label,[role="button"]') !== null;
}

function stalenessText(minutes: number): string {
	if (minutes < 60) return `${minutes}m`;
	if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h${minutes % 60 > 0 ? `${minutes % 60}m` : ""}`;
	return `${Math.floor(minutes / (24 * 60))}d`;
}

function selectionMicroLabel(sel: string | null | undefined): string | undefined {
	if (!sel) return undefined;
	const lower = sel.toLowerCase();
	if (lower === "h") return "主";
	if (lower === "d") return "平";
	if (lower === "a") return "客";
	return sel;
}

function FairProbCell({ fixture }: { fixture: TodayFixture }) {
	const fp = fixture.fair_prob;
	const anchor = fixture.anchor_tier ?? "missing";
	const observeOnly =
		fixture.ev_interval?.reject_reason === "non_core_missing_sharp_anchor" ||
		anchor === "missing" ||
		anchor === "none" ||
		anchor === "soft_only";
	return (
		<div className={`space-y-0.5 text-xs ${TABULAR_NUMS}`} data-testid={`fair-prob-cell-${fixture.fixture_id}`}>
			{fp ? (
				<span className="font-mono text-foreground">
					{((fp.h ?? 0) * 100).toFixed(0)}/{((fp.d ?? 0) * 100).toFixed(0)}/{((fp.a ?? 0) * 100).toFixed(0)}
				</span>
			) : fixture.eu_prob ? (
				<span className="font-mono text-muted-foreground">
					{((fixture.eu_prob.h ?? 0) * 100).toFixed(0)}/{((fixture.eu_prob.d ?? 0) * 100).toFixed(0)}/
					{((fixture.eu_prob.a ?? 0) * 100).toFixed(0)}
				</span>
			) : (
				<span className="text-muted-foreground">—</span>
			)}
			<div className="flex flex-wrap items-center gap-1">
				<span
					data-testid={`anchor-badge-${fixture.fixture_id}`}
					className={
						observeOnly
							? "rounded border border-border bg-surface-2 px-1 text-[10px] text-muted-foreground"
							: "rounded bg-info/10 px-1 text-[10px] text-info"
					}
				>
					{observeOnly ? "仅观察（无尖锐锚）" : (ANCHOR_LABELS[anchor] ?? anchor)}
				</span>
				{fixture.ev_interval?.sigma_p !== null && fixture.ev_interval?.sigma_p !== undefined ? (
					<span className="font-mono text-[10px] text-muted-foreground">
						σ {(fixture.ev_interval.sigma_p * 100).toFixed(1)}%
					</span>
				) : null}
			</div>
		</div>
	);
}

function VenueBadges({ fixture }: { fixture: TodayFixture }) {
	const hasSporttery = fixture.sporttery_listing !== null && fixture.sporttery_listing !== undefined;
	const isSingle = Boolean(fixture.sporttery_listing?.is_single);
	const poolCount = fixture.pool_listings?.length ?? 0;
	const hasPm = fixture.polymarket_listing !== null && fixture.polymarket_listing !== undefined;
	return (
		<div className="flex flex-wrap items-center gap-1 text-[10px]" data-testid={`venue-badges-${fixture.fixture_id}`}>
			{hasSporttery ? (
				<span className="rounded border border-border bg-surface-2 px-1 py-0.5 font-medium text-foreground">
					彩{fixture.sporttery_listing?.match_code ? ` ${fixture.sporttery_listing.match_code}` : ""}
				</span>
			) : null}
			{isSingle ? <span className="rounded border border-info/40 bg-info/10 px-1 py-0.5 text-info">单</span> : null}
			{poolCount > 0 ? (
				<span className="rounded border border-border bg-surface-1 px-1 py-0.5 text-muted-foreground">
					池{poolCount > 1 ? `×${poolCount}` : ""}
				</span>
			) : null}
			{hasPm ? (
				<span className="rounded border border-border bg-surface-2 px-1 py-0.5 font-medium text-foreground">PM</span>
			) : null}
			{!hasSporttery && poolCount === 0 && !hasPm ? (
				<span className="rounded border border-dashed border-border px-1 py-0.5 text-muted-foreground">纯基准</span>
			) : null}
		</div>
	);
}

function StaleDriftCell({ fixture }: { fixture: TodayFixture }) {
	const stale = fixture.stale_line;
	if (!stale) return <span className="text-xs text-muted-foreground">—</span>;
	const driftVal = stale.drift;
	return (
		<div
			data-testid={`stale-drift-cell-${fixture.fixture_id}`}
			className={`space-y-0.5 text-xs ${TABULAR_NUMS}`}
			title={`竞彩定格 ${localTime(stale.jc_last_move)}`}
		>
			<span className={stale.minutes_since_move >= 180 ? "font-medium text-warning" : "text-muted-foreground"}>
				定格 {stalenessText(stale.minutes_since_move)}
			</span>
			{driftVal !== null && driftVal !== undefined && stale.drift_selection ? (
				<div className="text-[11px]">
					{SELECTION_LABELS[stale.drift_selection] ?? stale.drift_selection}{" "}
					<span className={Math.abs(driftVal) >= 0.02 ? "font-medium text-warning" : "text-muted-foreground"}>
						{driftVal >= 0 ? "+" : ""}
						{(driftVal * 100).toFixed(1)}%
					</span>
				</div>
			) : null}
		</div>
	);
}

export function FixturesPage({ embedded = false }: { embedded?: boolean } = {}) {
	const rawSearch = useSearch({ strict: false }) as DeskSearch;
	const navigate = useNavigate();
	const workstation = useWorkstation();
	const basketState = useBasket();
	const now = useNow();

	const venue: DeskVenueFilter = rawSearch.venue ?? "all";
	const tier: DeskTierFilter = rawSearch.tier ?? "all";
	const leaguesList = useMemo(
		() => parseLeaguesParam(rawSearch.leagues ?? rawSearch.league),
		[rawSearch.leagues, rawSearch.league],
	);
	const marketGroup: DeskMarketGroup = rawSearch.marketGroup ?? "had_hhad";
	const windowMode: DeskWindowMode = rawSearch.window ?? "24h";
	const today = beijingBusinessDate(now);
	const urlDate = rawSearch.date && isValidIsoDate(rawSearch.date) ? rawSearch.date : undefined;
	const activeDate = urlDate ?? today;
	const hideClosed = rawSearch.hideClosed !== false;
	const onlyEdge = rawSearch.onlyEdge === true;
	const sort: DeskSortKey = rawSearch.sort ?? "ev_lower";
	const q = rawSearch.q ?? "";
	const asOf = rawSearch.asOf ?? undefined;

	const windowSpec = resolveDeskDateWindow(today, windowMode === "day" ? urlDate : undefined);
	const requestDays = windowMode === "72h" ? 4 : windowMode === "day" ? windowSpec.days : 3;
	const requestStart = windowMode === "day" ? windowSpec.startDate : undefined;

	const leaguesParam = serializeLeaguesParam(leaguesList);
	const fixturesQuery = useQuery({
		queryKey: todayFixturesKey(requestDays, requestStart, asOf, { windowMode, leagues: leaguesParam }),
		queryFn: () =>
			fetchTodayFixtures(requestStart, requestDays, {
				asOf,
				venue: "all",
				leagues: leaguesParam,
				window: windowMode,
			}),
		staleTime: 20_000,
		refetchInterval: workstation.autoPoll30s && !asOf ? 30_000 : false,
	});

	const fixtures = fixturesQuery.data ?? [];
	const effectiveNow = asOf ? new Date(asOf).getTime() : now;

	// Feed top-bar sync heartbeat & nearest SaleStop telemetry.
	useEffect(() => {
		if (!fixturesQuery.data) return;
		const stopTimes = fixtures
			.map((f) => (f.sporttery_listing?.sale_stop_utc ? new Date(f.sporttery_listing.sale_stop_utc).getTime() : null))
			.filter((t): t is number => t !== null && Number.isFinite(t) && t > now);
		const nearestStop = stopTimes.length > 0 ? Math.min(...stopTimes) : null;
		workstationActions.setBoardSyncTelemetry(fixturesQuery.dataUpdatedAt || Date.now(), nearestStop);
	}, [fixtures, fixturesQuery.data, fixturesQuery.dataUpdatedAt, now]);

	const {
		rows: visibleFixtures,
		collapsedClosedCount,
		facets,
	} = useMemo(
		() =>
			applyDeskFilters(fixtures, {
				venue,
				tier,
				leagues: leaguesList,
				hideClosed,
				onlyEdge,
				sort,
				q,
				nowMs: effectiveNow,
			}),
		[effectiveNow, fixtures, hideClosed, leaguesList, onlyEdge, q, sort, tier, venue],
	);

	const lens = resolveVenueLens(venue);
	const isDualDock = !workstation.railCollapsed && workstation.dockOpen;
	const secondaryColClass = isDualDock ? "hidden 2xl:table-cell" : "hidden xl:table-cell";
	const basket = useHadBasket(now, fixtures);
	const { legs, message, pick } = basket;
	const focusedFixtureId = workstation.focusedFixture?.fixture_id ?? null;

	function patchSearch(patch: {
		venue?: DeskVenueFilter;
		tier?: DeskTierFilter;
		leagues?: readonly string[];
		marketGroup?: DeskMarketGroup;
		window?: DeskWindowMode;
		date?: string | undefined;
		hideClosed?: boolean;
		onlyEdge?: boolean;
		sort?: DeskSortKey;
		q?: string;
	}) {
		const next: DeskSearch = { ...rawSearch, view: "tape" };
		if (patch.venue !== undefined) next.venue = patch.venue;
		if (patch.tier !== undefined) next.tier = patch.tier;
		if (patch.leagues !== undefined) {
			const serialized = serializeLeaguesParam(patch.leagues);
			if (serialized) {
				next.leagues = serialized;
			} else {
				delete next.leagues;
			}
			delete next.league;
		}
		if (patch.marketGroup !== undefined) next.marketGroup = patch.marketGroup;
		if (patch.window !== undefined) next.window = patch.window;
		if ("date" in patch) {
			if (patch.date && isValidIsoDate(patch.date)) {
				next.date = patch.date;
			} else {
				delete next.date;
			}
		}
		if (patch.hideClosed !== undefined) next.hideClosed = patch.hideClosed;
		if (patch.onlyEdge !== undefined) next.onlyEdge = patch.onlyEdge;
		if (patch.sort !== undefined) next.sort = patch.sort;
		if (patch.q !== undefined) {
			const trimmed = patch.q.trim();
			if (trimmed) {
				next.q = trimmed;
			} else {
				delete next.q;
			}
		}
		void navigate({ to: "/desk", replace: true, search: next });
	}

	function resetFilters() {
		const next: DeskSearch = { view: "tape" };
		if (asOf) next.asOf = asOf;
		void navigate({ to: "/desk", replace: true, search: next });
	}

	function handleRowFocus(fixture: TodayFixture, event: React.MouseEvent<HTMLTableRowElement>) {
		if (isInteractiveClick(event.target)) return;
		const totalLegs = selectUnifiedLegs(basketState).length;
		if (totalLegs === 0) {
			workstationActions.setDockTab("inspector");
		}
		workstationActions.setFocusedFixture({
			fixture_id: fixture.fixture_id,
			match_code: fixture.match_code ?? "",
			home_team: fixture.home_team,
			away_team: fixture.away_team,
			competition: fixture.competition,
			kickoff_utc: fixture.kickoff_utc,
		});
	}

	const canPickRow = (fixture: TodayFixture) =>
		!asOf && isPickable(fixture, now) && fixture.adverse_selection_trap !== true;

	return (
		<PageFrame title="盘面扫描" embedded={embedded} dockSlip={<UnifiedSlipDock />}>
			<div className="pb-20">
				{message ? <StatusToast testid="fixtures-message">{message}</StatusToast> : null}

				<DeskFilterRibbon
					venue={venue}
					tier={tier}
					leagues={leaguesList}
					marketGroup={marketGroup}
					windowMode={windowMode}
					date={activeDate}
					hideClosed={hideClosed}
					onlyEdge={onlyEdge}
					sort={sort}
					q={q}
					facets={facets}
					collapsedClosedCount={collapsedClosedCount}
					onPatch={patchSearch}
					onReset={resetFilters}
				/>

				{marketGroup === "goals" && venue !== "polymarket" ? (
					<Suspense fallback={<div className="py-6 text-sm text-muted-foreground">进球玩法加载中…</div>}>
						<MarketGoalsPage embedded asOf={asOf} />
					</Suspense>
				) : (
					<>
						<div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
							<span data-testid="tape-summary" className={TABULAR_NUMS}>
								当前透镜：
								<strong className="text-foreground">
									{lens === "cross_venue" ? "跨场域比价" : lens === "sporttery" ? "国彩专注" : "Polymarket 微观结构"}
								</strong>
								{" · "}显示 <strong className="text-foreground">{visibleFixtures.length}</strong> / {fixtures.length} 场
							</span>
							{hideClosed && collapsedClosedCount > 0 ? (
								<button
									type="button"
									data-testid="expand-closed-btn"
									onClick={() => patchSearch({ hideClosed: false })}
									className="rounded border border-border bg-card px-2 py-0.5 text-foreground hover:bg-muted"
								>
									已折叠 {collapsedClosedCount} 场已开赛/停售，点击展开
								</button>
							) : null}
						</div>

						{fixturesQuery.isPending ? (
							<div data-testid="fixtures-loading" className="space-y-2">
								<span className="sr-only">加载场次…</span>
								<div className="h-10 animate-pulse rounded bg-muted" />
								<div className="h-44 animate-pulse rounded-lg bg-muted" />
							</div>
						) : fixturesQuery.isError ? (
							<EmptyState
								variant="backend-unavailable"
								message="连不上后端，盘面加载失败。"
								hint="请确认本地 API 服务已启动，或前往语料与哨兵工作区检查运行状态。"
								action={{ label: "重试", onClick: () => void fixturesQuery.refetch() }}
							/>
						) : visibleFixtures.length === 0 ? (
							<EmptyState
								variant="no-data"
								message={
									fixtures.length === 0
										? "当前窗口暂无受控母体赛事。"
										: `当前筛选条件下无匹配场次（窗口共 ${fixtures.length} 场）。`
								}
								action={
									fixtures.length === 0
										? { label: "刷新", onClick: () => void fixturesQuery.refetch() }
										: { label: "重置筛选", onClick: resetFilters }
								}
							/>
						) : (
							<div
								className="overflow-x-auto rounded-lg border border-border"
								data-testid={`tape-lens-${lens}`}
								data-dual-dock={isDualDock ? "true" : "false"}
							>
								<Table data-density="compact">
									{lens === "cross_venue" ? (
										<>
											<TableHeader>
												<TableRow>
													<TableHead>开球 / 赛事</TableHead>
													<TableHead className={secondaryColClass}>场域</TableHead>
													<TableHead>对阵</TableHead>
													<TableHead className={isDualDock ? "hidden" : undefined}>
														<GlossaryTerm id="eu-consensus">统一公允锚</GlossaryTerm>
													</TableHead>
													<TableHead className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
														国彩最优 / 快选
													</TableHead>
													<TableHead className={secondaryColClass}>PM $500 VWAP / 净边际</TableHead>
													<TableHead className={secondaryColClass}>24h 剪刀差 / 陈盘</TableHead>
												</TableRow>
											</TableHeader>
											<TableBody>
												{visibleFixtures.map((fixture) => {
													const canPick = canPickRow(fixture);
													const score = formatFixtureScore(fixture);
													const cd = kickoffInfo(fixture.kickoff_utc, effectiveNow);
													const pm = fixture.polymarket_listing;
													const evInt = fixture.ev_interval;
													const isTrap = fixture.adverse_selection_trap === true;
													const sparkLabel = selectionMicroLabel(fixture.trajectory_selection);
													return (
														<TableRow
															key={fixture.fixture_id}
															data-testid="fixtures-row"
															data-fixture-id={fixture.fixture_id}
															data-match-code={fixture.match_code ?? ""}
															data-home-team={fixture.home_team}
															data-away-team={fixture.away_team}
															data-competition={fixture.competition}
															data-focused={focusedFixtureId === fixture.fixture_id ? "true" : undefined}
															onClick={(e) => handleRowFocus(fixture, e)}
															className={
																focusedFixtureId === fixture.fixture_id
																	? "cursor-pointer bg-accent/50 outline-1 outline-ring"
																	: "cursor-pointer hover:bg-muted/40"
															}
														>
															<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-xs text-muted-foreground`}>
																<div>
																	{localTime(fixture.kickoff_utc)}
																	{score ? (
																		<span className="ml-1">{score.isVoid ? "取消" : "完场"}</span>
																	) : cd.passed ? (
																		<span className="ml-1 text-warning">已开赛</span>
																	) : null}
																</div>
																<div className="flex items-center gap-1">
																	<span>{fixture.competition}</span>
																	<span className="rounded border border-border px-1 text-[10px]">
																		{TIER_BADGES[fixture.competition_liquidity_tier] ?? fixture.tier}
																	</span>
																</div>
															</TableCell>
															<TableCell className={secondaryColClass}>
																<VenueBadges fixture={fixture} />
															</TableCell>
															<TableCell className="whitespace-nowrap font-medium">
																<Link
																	to="/fixtures/$id"
																	params={{ id: String(fixture.fixture_id) }}
																	search={asOf ? { asOf } : {}}
																	className="text-foreground underline-offset-2 hover:text-primary hover:underline"
																	data-testid={`fixtures-link-${fixture.fixture_id}`}
																>
																	{fixture.home_team} vs {fixture.away_team}
																</Link>
																{score ? (
																	<span
																		data-testid={`fixture-score-${fixture.fixture_id}`}
																		className={`ml-1.5 rounded border border-border bg-surface-2 px-1.5 py-0.5 text-xs font-semibold ${TABULAR_NUMS}`}
																	>
																		{score.full}
																	</span>
																) : null}
															</TableCell>
															<TableCell className={isDualDock ? "hidden" : undefined}>
																<FairProbCell fixture={fixture} />
															</TableCell>
															<TableCell className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
																{fixture.sporttery_listing ? (
																	<div className="space-y-1">
																		<div className="flex gap-1">
																			{SELECTIONS.map((sel) => (
																				<OddsButton
																					key={sel}
																					fixture={fixture}
																					selection={sel}
																					value={fixture.jc_odds[sel]}
																					selected={legs.some(
																						(l) => l.fixture_id === fixture.fixture_id && l.selection === sel,
																					)}
																					disabled={!canPick}
																					onPick={pick}
																					testid={`pick-${fixture.fixture_id}-${sel}`}
																				/>
																			))}
																		</div>
																		{evInt ? (
																			<EvIntervalBar
																				compact
																				evPoint={evInt.ev_point}
																				evLower={evInt.ev_lower}
																				evUpper={evInt.ev_upper}
																				eligible={evInt.eligible && !isTrap}
																				adverseSelectionTrap={isTrap || evInt.adverse_selection_trap}
																			/>
																		) : null}
																	</div>
																) : (
																	<span className="text-xs text-muted-foreground">非国彩场</span>
																)}
															</TableCell>
															<TableCell className={`${secondaryColClass} text-xs ${TABULAR_NUMS}`}>
																{pm ? (
																	<div className="space-y-0.5">
																		<div className="flex items-center gap-1.5">
																			<span className="font-mono text-foreground">
																				{pm.vwap_500_price !== null && pm.vwap_500_price !== undefined
																					? pm.vwap_500_price.toFixed(3)
																					: "—"}
																			</span>
																			<span className="text-[10px] text-muted-foreground">
																				{pm.best_side_label ?? ""}
																			</span>
																		</div>
																		<div className="flex items-center gap-1.5">
																			<span
																				className={
																					pm.comparable_to_90m_had
																						? "rounded border border-info/40 bg-info/10 px-1 text-[10px] text-info"
																						: "rounded border border-warning/40 bg-warning/10 px-1 text-[10px] text-warning"
																				}
																			>
																				{pm.comparable_to_90m_had ? "90m_3way" : pm.primary_semantics}
																			</span>
																			{pm.comparable_to_90m_had &&
																			pm.net_edge_500 !== null &&
																			pm.net_edge_500 !== undefined ? (
																				<span
																					className={
																						pm.net_edge_500 > 0 && hasEligibleAnchorForEdge(fixture)
																							? "font-medium text-profit"
																							: "text-muted-foreground"
																					}
																				>
																					{pm.net_edge_500 >= 0 ? "+" : ""}
																					{(pm.net_edge_500 * 100).toFixed(1)}pp
																				</span>
																			) : null}
																		</div>
																	</div>
																) : (
																	<span className="text-muted-foreground">—</span>
																)}
															</TableCell>
															<TableCell className={secondaryColClass}>
																<div className="flex items-center gap-2">
																	<DualTrajectorySpark
																		points={fixture.trajectory_24h ?? []}
																		selectionLabel={sparkLabel}
																	/>
																	<StaleDriftCell fixture={fixture} />
																</div>
															</TableCell>
														</TableRow>
													);
												})}
											</TableBody>
										</>
									) : lens === "sporttery" ? (
										<>
											<TableHeader>
												<TableRow>
													<TableHead>时间 / 赛事</TableHead>
													<TableHead className={secondaryColClass}>编号</TableHead>
													<TableHead>对阵</TableHead>
													<TableHead>
														<GlossaryTerm id="eligibility">资格</GlossaryTerm>
													</TableHead>
													<TableHead className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
														竞彩 H/D/A
													</TableHead>
													<TableHead className={secondaryColClass}>统一公允锚</TableHead>
													<TableHead className={secondaryColClass}>
														<GlossaryTerm id="ev">EV H/D/A</GlossaryTerm>
													</TableHead>
													<TableHead>HHAD 跨线</TableHead>
													<TableHead className={secondaryColClass}>EV_lower 区间</TableHead>
													<TableHead className={secondaryColClass}>陈盘 / 尖锐漂移</TableHead>
													<TableHead className={secondaryColClass}>24h 轨迹</TableHead>
													<TableHead className={`${secondaryColClass} text-center`}>
														<GlossaryTerm id="books">books</GlossaryTerm>
													</TableHead>
												</TableRow>
											</TableHeader>
											<TableBody>
												{visibleFixtures.map((fixture) => {
													const isTrap = fixture.adverse_selection_trap === true;
													const canPick = canPickRow(fixture);
													const hhad = fixture.hhad_cross_line;
													const evInt = fixture.ev_interval;
													const cd = kickoffInfo(fixture.kickoff_utc, effectiveNow);
													const jcAgeRow = minutesAgo(fixture.jc_updated_at, effectiveNow);
													const score = formatFixtureScore(fixture);
													const sparkLabel = selectionMicroLabel(fixture.trajectory_selection);
													return (
														<TableRow
															key={fixture.fixture_id}
															data-testid="fixtures-row"
															data-fixture-id={fixture.fixture_id}
															data-match-code={fixture.match_code ?? ""}
															data-home-team={fixture.home_team}
															data-away-team={fixture.away_team}
															data-competition={fixture.competition}
															data-focused={focusedFixtureId === fixture.fixture_id ? "true" : undefined}
															onClick={(e) => handleRowFocus(fixture, e)}
															className={
																focusedFixtureId === fixture.fixture_id
																	? "cursor-pointer bg-accent/50 outline-1 outline-ring"
																	: canPick
																		? "cursor-pointer"
																		: "cursor-pointer bg-muted/50"
															}
														>
															<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
																{localTime(fixture.kickoff_utc)}
																{score ? (
																	<span className="ml-1 text-xs">{score.isVoid ? "已取消" : "完场"}</span>
																) : cd.passed ? (
																	<span className="ml-1 text-warning">已开赛</span>
																) : null}
																<br />
																<span className="text-xs">
																	{fixture.competition}
																	{jcAgeRow === null ? null : (
																		<span className={jcAgeRow > 30 ? "text-warning" : ""}> · 彩 {jcAgeRow}m</span>
																	)}
																</span>
															</TableCell>
															<TableCell className={`${secondaryColClass} whitespace-nowrap`}>
																{fixture.match_code ?? "—"}
																{(fixture.flags ?? [])
																	.filter((flag) => Object.hasOwn(FLAG_GLOSSARY, flag) && flag !== "low_confidence")
																	.map((flag) => (
																		<span
																			key={flag}
																			className="ml-1 rounded bg-warning/10 px-1.5 py-0.5 text-foreground"
																			data-testid={`row-flag-${flag}-${fixture.fixture_id}`}
																			title={flag === "price_band_2_0_2_6" ? PRICE_BAND_DISCLAIMER : undefined}
																		>
																			<GlossaryTerm id={FLAG_GLOSSARY[flag] ?? ""}>{FLAG_LABELS[flag]}</GlossaryTerm>
																		</span>
																	))}
															</TableCell>
															<TableCell className="whitespace-nowrap font-medium">
																<Link
																	to="/fixtures/$id"
																	params={{ id: String(fixture.fixture_id) }}
																	search={asOf ? { asOf } : {}}
																	className="text-foreground underline-offset-2 hover:text-primary hover:underline"
																	data-testid={`fixtures-link-${fixture.fixture_id}`}
																>
																	{fixture.home_team} vs {fixture.away_team}
																</Link>
																{score ? (
																	<span
																		data-testid={`fixture-score-${fixture.fixture_id}`}
																		className={`ml-2 inline-flex items-center rounded border border-border bg-surface-2 px-1.5 py-0.5 text-xs font-semibold ${TABULAR_NUMS}`}
																	>
																		{score.full}
																	</span>
																) : null}
															</TableCell>
															<TableCell className="whitespace-nowrap">
																<div className="flex flex-col gap-1">
																	<EligibilityBadge quote={fixture.had_quote} />
																	{isTrap ? (
																		<span className="w-fit rounded bg-warning/15 px-1.5 py-0.5 text-[11px] font-medium text-warning">
																			逆向保护拒单
																		</span>
																	) : null}
																	{fixture.lineup_confirmed ? (
																		<span className="w-fit rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground">
																			已出首发
																		</span>
																	) : null}
																</div>
															</TableCell>
															<TableCell className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
																<span className="flex gap-1">
																	{SELECTIONS.map((sel) => (
																		<OddsButton
																			key={sel}
																			fixture={fixture}
																			selection={sel}
																			value={fixture.jc_odds[sel]}
																			selected={legs.some(
																				(leg) => leg.fixture_id === fixture.fixture_id && leg.selection === sel,
																			)}
																			disabled={!canPick}
																			onPick={pick}
																			testid={`pick-${fixture.fixture_id}-${sel}`}
																		/>
																	))}
																</span>
															</TableCell>
															<TableCell className={secondaryColClass}>
																<FairProbCell fixture={fixture} />
															</TableCell>
															<TableCell
																className={`${secondaryColClass} ${TABULAR_NUMS} whitespace-nowrap`}
																data-testid="ev-cell"
															>
																{fixture.ev
																	? SELECTIONS.map((sel) => (
																			<EvSpan
																				key={sel}
																				value={fixture.ev?.[sel]}
																				allowProfit={
																					isQualifiedPositiveEv({
																						eligible: canPick && !isTrap && evInt?.eligible === true,
																						evLower: evInt?.ev_lower ?? -1,
																						adverseSelectionTrap: isTrap || evInt?.adverse_selection_trap === true,
																					}) &&
																					evInt?.market_code === "had" &&
																					sel === evInt.selection.toLowerCase()
																				}
																			/>
																		))
																	: (() => {
																			const diagRefs = SELECTIONS.map((sel) => ({
																				sel,
																				ref: unpricedDiagnosticReference(fixture, "had", sel),
																			})).filter(
																				(
																					entry,
																				): entry is {
																					sel: (typeof SELECTIONS)[number];
																					ref: DiagnosticMarketReference;
																				} => entry.ref !== null,
																			);
																			if (diagRefs.length === 0) return "—";
																			return (
																				<span
																					data-testid={`diag-ev-cell-${fixture.fixture_id}`}
																					className="inline-flex items-center gap-1 rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground"
																				>
																					{diagRefs.map(({ sel, ref }) => (
																						<span key={sel} title={formatDiagnosticReference(ref)}>
																							{formatDiagnosticDelta(ref.raw_price_delta_pct)}
																						</span>
																					))}
																				</span>
																			);
																		})()}
															</TableCell>
															<TableCell
																className={`${TABULAR_NUMS} whitespace-nowrap text-xs`}
																data-testid={`hhad-cell-${fixture.fixture_id}`}
															>
																{hhad ? (
																	<div className="flex flex-col gap-0.5">
																		<span>线 {hhad.goal_line > 0 ? `+${hhad.goal_line}` : hhad.goal_line}</span>
																		{hhad.cross_line_window
																			? (() => {
																					const canCrossPick = !asOf && isTradableCrossLine(fixture, now);
																					const rawSel = hhad.best_selection?.toLowerCase();
																					const selKey =
																						rawSel === "h" || rawSel === "d" || rawSel === "a" ? rawSel : null;
																					const oddVal = selKey ? (hhad.jc_odds?.[selKey] ?? null) : null;
																					if (!canCrossPick || !selKey || oddVal === null || oddVal <= 1) {
																						return (
																							<span className="w-fit rounded bg-warning/15 px-1 text-[10px] font-medium text-foreground">
																								HHAD 跨线
																							</span>
																						);
																					}
																					const valuation = selectionSnapshot(
																						fixture,
																						"hhad",
																						selKey,
																						oddVal,
																						hhad.goal_line,
																					);
																					if (!valuation || !eligible(valuation, now)) return null;
																					const reqId = `hhad-${fixture.fixture_id}-${hhad.goal_line}-${selKey}`;
																					const active = basketState.hhadLegs.some((leg) => leg.request_id === reqId);
																					return (
																						<button
																							type="button"
																							title={formatValuation(valuation)}
																							data-testid={`hhad-quick-pick-${fixture.fixture_id}`}
																							aria-pressed={active}
																							onClick={(event) => {
																								event.stopPropagation();
																								basketActions.toggleHhadLeg({
																									fixture_id: fixture.fixture_id,
																									match_code: fixture.match_code ?? `#${fixture.fixture_id}`,
																									business_date: fixture.business_date,
																									home_team: fixture.home_team,
																									away_team: fixture.away_team,
																									kickoff_utc: fixture.kickoff_utc,
																									market: "hhad",
																									selection: selKey,
																									goal_line: hhad.goal_line,
																									label: `让球${hhad.goal_line > 0 ? `+${hhad.goal_line}` : hhad.goal_line} ${hhad.best_selection}`,
																									odds: oddVal,
																									single_eligible: valuation.single_eligible,
																									valuation,
																									request_id: reqId,
																								});
																							}}
																							className={
																								active
																									? "w-fit rounded border border-warning bg-warning px-1.5 py-0.5 text-[10px] font-semibold text-warning-foreground"
																									: "w-fit rounded border border-warning/40 bg-warning/15 px-1.5 py-0.5 text-[10px] font-medium text-warning hover:bg-warning/25"
																							}
																						>
																							HHAD 跨线 {hhad.best_selection} @{oddVal.toFixed(2)}
																						</button>
																					);
																				})()
																			: null}
																	</div>
																) : (
																	<span className="text-muted-foreground">—</span>
																)}
															</TableCell>
															<TableCell
																className={secondaryColClass}
																data-testid={`ev-interval-cell-${fixture.fixture_id}`}
															>
																{evInt ? (
																	<EvIntervalBar
																		compact
																		evPoint={evInt.ev_point}
																		evLower={evInt.ev_lower}
																		evUpper={evInt.ev_upper}
																		eligible={evInt.eligible}
																		adverseSelectionTrap={evInt.adverse_selection_trap}
																	/>
																) : (
																	(() => {
																		const diag =
																			unpricedDiagnosticReference(fixture, "had", "h") ??
																			unpricedDiagnosticReference(fixture, "had", "d") ??
																			unpricedDiagnosticReference(fixture, "had", "a") ??
																			(hhad ? unpricedDiagnosticReference(fixture, "hhad", "h", hhad.goal_line) : null);
																		if (!diag) return <span className="text-xs text-muted-foreground">—</span>;
																		const probText =
																			diag.consensus_prob_point !== null && diag.consensus_prob_point !== undefined
																				? `${(diag.consensus_prob_point * 100).toFixed(1)}%`
																				: "—";
																		return (
																			<div
																				data-testid={`diag-interval-cell-${fixture.fixture_id}`}
																				title={formatDiagnosticReference(diag)}
																				className={`flex flex-wrap items-center gap-1 rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}
																			>
																				<DiagnosticBadge
																					reference={diag}
																					testid={`diag-blocking-badge-${fixture.fixture_id}`}
																				/>
																				<span>{probText}</span>
																				<span>{diag.anchor_book_count}锚</span>
																			</div>
																		);
																	})()
																)}
															</TableCell>
															<TableCell className={secondaryColClass}>
																<StaleDriftCell fixture={fixture} />
															</TableCell>
															<TableCell className={secondaryColClass}>
																<DualTrajectorySpark
																	points={fixture.trajectory_24h ?? []}
																	selectionLabel={sparkLabel}
																/>
															</TableCell>
															<TableCell className={`${secondaryColClass} ${TABULAR_NUMS} text-center`}>
																{fixture.books ?? "—"}
															</TableCell>
														</TableRow>
													);
												})}
											</TableBody>
										</>
									) : (
										<>
											<TableHeader>
												<TableRow>
													<TableHead>开球 / 赛事</TableHead>
													<TableHead>对阵</TableHead>
													<TableHead>合约语义锁</TableHead>
													<TableHead>统一公允锚</TableHead>
													<TableHead>最优 $500 VWAP</TableHead>
													<TableHead>Top-5 深度 (USDC)</TableHead>
													<TableHead>扣费净边际</TableHead>
													<TableHead>尖锐领先滞后</TableHead>
												</TableRow>
											</TableHeader>
											<TableBody>
												{visibleFixtures.map((fixture) => {
													const pm = fixture.polymarket_listing;
													return (
														<TableRow
															key={fixture.fixture_id}
															data-testid="fixtures-row"
															data-fixture-id={fixture.fixture_id}
															data-match-code={fixture.match_code ?? ""}
															data-home-team={fixture.home_team}
															data-away-team={fixture.away_team}
															data-competition={fixture.competition}
															data-focused={focusedFixtureId === fixture.fixture_id ? "true" : undefined}
															onClick={(e) => handleRowFocus(fixture, e)}
															className={
																focusedFixtureId === fixture.fixture_id
																	? "cursor-pointer bg-accent/50 outline-1 outline-ring"
																	: "cursor-pointer hover:bg-muted/40"
															}
														>
															<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-xs text-muted-foreground`}>
																<div>{localTime(fixture.kickoff_utc)}</div>
																<div>{fixture.competition}</div>
															</TableCell>
															<TableCell className="whitespace-nowrap font-medium">
																<Link
																	to="/fixtures/$id"
																	params={{ id: String(fixture.fixture_id) }}
																	search={asOf ? { asOf } : {}}
																	className="text-foreground underline-offset-2 hover:text-primary hover:underline"
																>
																	{fixture.home_team} vs {fixture.away_team}
																</Link>
															</TableCell>
															<TableCell>
																<span
																	className={
																		pm?.comparable_to_90m_had
																			? "rounded border border-info/40 bg-info/10 px-1.5 py-0.5 text-[11px] font-medium text-info"
																			: "rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-[11px] font-medium text-warning"
																	}
																>
																	{pm?.comparable_to_90m_had
																		? "90m_3way · 可对标"
																		: `${pm?.primary_semantics ?? "unmapped_rule"} · 语义隔离`}
																</span>
															</TableCell>
															<TableCell>
																<FairProbCell fixture={fixture} />
															</TableCell>
															<TableCell className={`text-xs ${TABULAR_NUMS}`}>
																<span className="font-mono font-medium text-foreground">
																	{pm?.vwap_500_price !== null && pm?.vwap_500_price !== undefined
																		? pm.vwap_500_price.toFixed(4)
																		: "—"}
																</span>
																{pm?.best_side_label ? (
																	<span className="ml-1.5 text-[11px] text-muted-foreground">{pm.best_side_label}</span>
																) : null}
															</TableCell>
															<TableCell className={`font-mono text-xs ${TABULAR_NUMS}`}>
																{pm ? `$${Math.round(pm.total_top5_depth_usdc ?? 0).toLocaleString("en-US")}` : "—"}
															</TableCell>
															<TableCell className={`font-mono text-xs ${TABULAR_NUMS}`}>
																{pm?.comparable_to_90m_had &&
																pm.net_edge_500 !== null &&
																pm.net_edge_500 !== undefined ? (
																	<span
																		className={
																			pm.net_edge_500 > 0 && hasEligibleAnchorForEdge(fixture)
																				? "font-medium text-profit"
																				: "text-muted-foreground"
																		}
																	>
																		{pm.net_edge_500 >= 0 ? "+" : ""}
																		{(pm.net_edge_500 * 100).toFixed(2)}pp
																	</span>
																) : (
																	<span className="text-warning">—（隔离）</span>
																)}
															</TableCell>
															<TableCell className={`text-xs ${TABULAR_NUMS}`}>
																{pm ? (
																	<span className="rounded border border-border bg-card px-1.5 py-0.5 text-[11px]">
																		{formatLagBadge(pm.lag_seconds, pm.lag_status)}
																	</span>
																) : (
																	"—"
																)}
															</TableCell>
														</TableRow>
													);
												})}
											</TableBody>
										</>
									)}
								</Table>
							</div>
						)}
					</>
				)}
			</div>
		</PageFrame>
	);
}
