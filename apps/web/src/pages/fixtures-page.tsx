import { useQuery } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useMemo } from "react";
import type { TodayFixture } from "../api/types";
import { PageFrame } from "../components/app-shell";
import { DeskFilterRibbon } from "../components/data/desk-filter-ribbon";
import { EmptyState } from "../components/empty-state";
import { isPickable } from "../components/had-quote-ui";
import { StatusToast } from "../components/status-toast";
import { UnifiedSlipDock, useHadBasket } from "../features/betting";
import {
	DeskEmptyStateBanner,
	FixturesTapeTable,
	HighRolloverBanner,
	noCandidateAttributionQueryOptions,
	todayFixturesQueryOptions,
} from "../features/desk";
import { poolPeriodsQueryOptions } from "../features/pool";
import { applyDeskFilters, parseLeaguesParam, resolveVenueLens, serializeLeaguesParam } from "../lib/desk-filter";
import type {
	DeskMarketGroup,
	DeskSearch,
	DeskSortKey,
	DeskTierFilter,
	DeskVenueFilter,
	DeskWindowMode,
} from "../lib/route-search";
import { beijingBusinessDate, isValidIsoDate, resolveDeskDateWindow, TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";
import { useWorkstation, workstationActions } from "../lib/workstation-store";

const MarketGoalsPage = lazy(() => import("./market-goals-page").then((m) => ({ default: m.MarketGoalsPage })));

export function FixturesPage({ embedded = false }: { embedded?: boolean } = {}) {
	const rawSearch = useSearch({ strict: false }) as DeskSearch;
	const navigate = useNavigate();
	const workstation = useWorkstation();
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

	const fixturesQuery = useQuery(
		todayFixturesQueryOptions({
			date: requestStart,
			days: requestDays,
			options: { asOf, venue: "all", leagues: leaguesParam, window: windowMode },
			staleTime: 20_000,
			refetchInterval: workstation.autoPoll30s && !asOf ? 30_000 : false,
		}),
	);
	const attributionQuery = useQuery(
		noCandidateAttributionQueryOptions({
			date: requestStart,
			days: requestDays,
			asOf,
			staleTime: 20_000,
		}),
	);
	const ttt14PeriodQuery = useQuery(
		poolPeriodsQueryOptions({
			marketCode: "ttt14",
			status: "on_sale",
			limit: 1,
			summaryOnly: true,
			staleTime: 60_000,
		}),
	);

	const fixtures = fixturesQuery.data ?? [];
	const effectiveNow = asOf ? new Date(asOf).getTime() : now;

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
			if (serialized) next.leagues = serialized;
			else delete next.leagues;
			delete next.league;
		}
		if (patch.marketGroup !== undefined) next.marketGroup = patch.marketGroup;
		if (patch.window !== undefined) next.window = patch.window;
		if ("date" in patch) {
			if (patch.date && isValidIsoDate(patch.date)) next.date = patch.date;
			else delete next.date;
		}
		if (patch.hideClosed !== undefined) next.hideClosed = patch.hideClosed;
		if (patch.onlyEdge !== undefined) next.onlyEdge = patch.onlyEdge;
		if (patch.sort !== undefined) next.sort = patch.sort;
		if (patch.q !== undefined) {
			const trimmed = patch.q.trim();
			if (trimmed) next.q = trimmed;
			else delete next.q;
		}
		void navigate({ to: "/desk", replace: true, search: next });
	}

	function resetFilters() {
		const next: DeskSearch = { view: "tape" };
		if (asOf) next.asOf = asOf;
		void navigate({ to: "/desk", replace: true, search: next });
	}

	const canPickRow = (fixture: TodayFixture) =>
		!asOf && isPickable(fixture, now) && fixture.adverse_selection_trap !== true;

	return (
		<PageFrame title="盘面扫描" embedded={embedded} dockSlip={<UnifiedSlipDock />}>
			<div className="pb-20">
				{message ? <StatusToast testid="fixtures-message">{message}</StatusToast> : null}

				<HighRolloverBanner period={ttt14PeriodQuery.data?.[0]} />
				<DeskEmptyStateBanner attribution={attributionQuery.data} />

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
							<FixturesTapeTable
								lens={lens}
								visibleFixtures={visibleFixtures}
								isDualDock={isDualDock}
								secondaryColClass={secondaryColClass}
								focusedFixtureId={focusedFixtureId}
								effectiveNow={effectiveNow}
								now={now}
								asOf={asOf}
								canPickRow={canPickRow}
								legs={legs}
								pick={pick}
							/>
						)}
					</>
				)}
			</div>
		</PageFrame>
	);
}
