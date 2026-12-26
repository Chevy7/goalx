import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { Calendar, Search, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { fetchBankroll, fetchTodayFixtures, type TodayFixture } from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { DualTrajectorySpark } from "../components/data/dual-trajectory-spark";
import { EvIntervalBar, isQualifiedPositiveEv } from "../components/data/ev-interval-bar";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import {
	EligibilityBadge,
	EligibleCard,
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
import { BasketBar, BasketDrawer, bankrollForAdvice, useHadBasket } from "../features/betting";
import { basketActions, useBasket } from "../lib/basket-store";
import { bankrollKey, todayFixturesKey } from "../lib/query-keys";
import type { DeskSearch } from "../lib/route-search";
import {
	addDays,
	beijingBusinessDate,
	type DeskDateWindow,
	dayLabel,
	formatFixtureScore,
	isValidIsoDate,
	resolveDeskDateWindow,
	TABULAR_NUMS,
	weekdayLabel,
} from "../lib/ui";
import { useNow } from "../lib/use-now";
import { useWorkstation } from "../lib/workstation-store";

/**
 * 票 wb-01：今日页升级为"场次"页（票 14 的信息分层与编码硬约束全部继承）。
 * 展示今天起 3 天的在售场次：日期 Tab（默认今天）按行内 business_date 分组，
 * 空窗日诚实显示"该日暂无"。信息分层：可投卡片置顶 + 全量 compact 对照表；
 * 编码硬约束：EV 数字永远只按正负红绿（诊断量非机会信号）、|EV|≥5% 独立琥珀
 * 徽章、资格徽章蓝=可投/红=拒绝+原因/灰框=证据未知、新鲜度>30 分钟琥珀、
 * T1 中性灰；选注篮 = 底部常驻条 + 右侧 Drawer（跨日可选，服务器校验唯一权威）。
 * 票 18 增量：表头资格/欧共识/EV/books 与单固徽章接词典 tooltip。
 * 票 wb-03：可投卡片下沉到 had-quote-ui（玩法页推荐流复用），日期工具下沉 lib/ui。
 */

type BoardStateFilter = "all" | "upcoming" | "signal" | "played";

const STATE_FILTER_OPTIONS: readonly { readonly key: BoardStateFilter; readonly label: string }[] = [
	{ key: "all", label: "全部" },
	{ key: "upcoming", label: "未开赛" },
	{ key: "signal", label: "可投/跨线" },
	{ key: "played", label: "已开赛/完场" },
];

/**
 * 行的归属业务日。行内 ``business_date`` 缺失（旧后端/旧快照）时按今天兜底——
 * 双路径 e2e 兼容常驻旧后端，数据不因字段缺失而消失或炸页。
 */
function fixtureDay(fixture: TodayFixture, now: number): string {
	return fixture.business_date ?? beijingBusinessDate(now);
}

/** Tab 的日期清单：当前滚动窗口（默认昨天/今天/明天/后天）∪ 数据实际出现的业务日。 */
function dayTabs(fixtures: TodayFixture[], now: number, windowSpec: DeskDateWindow): string[] {
	const tabs = new Set<string>();
	for (let offset = 0; offset < windowSpec.days; offset += 1) {
		tabs.add(addDays(windowSpec.startDate, offset));
	}
	for (const fixture of fixtures) {
		tabs.add(fixtureDay(fixture, now));
	}
	return [...tabs].sort();
}

function EvSpan({ value, allowProfit }: { value: number | null | undefined; allowProfit: boolean }) {
	if (value === null || value === undefined) {
		return <span className="mr-1.5 text-muted-foreground">—</span>;
	}
	// Rule U2 双层语义色防火墙：未过资格或 EV_lower ≤ 0 绝不亮 --profit
	const cls = value > 0.002 && !allowProfit ? "text-muted-foreground" : evClass(value);
	return <span className={`mr-1.5 ${cls}`}>{evText(value)}</span>;
}

function buildDeskAllSearch(opts: {
	date?: string | undefined;
	league?: string | undefined;
	q?: string | undefined;
}): DeskSearch {
	const out: DeskSearch = { view: "all" };
	if (opts.date !== undefined && isValidIsoDate(opts.date)) {
		out.date = opts.date;
	}
	if (opts.league !== undefined && opts.league !== "") {
		out.league = opts.league;
	}
	const trimmedQ = opts.q?.trim();
	if (trimmedQ) {
		out.q = trimmedQ;
	}
	return out;
}

export function FixturesPage({ embedded = false }: { embedded?: boolean } = {}) {
	const rawSearch = useSearch({ strict: false }) as { date?: unknown; league?: unknown; q?: unknown };
	const navigate = useNavigate();
	const urlDate = typeof rawSearch.date === "string" && isValidIsoDate(rawSearch.date) ? rawSearch.date : undefined;
	const urlLeague = typeof rawSearch.league === "string" ? rawSearch.league : "";
	const urlQuery = typeof rawSearch.q === "string" ? rawSearch.q : "";

	const now = useNow(); // 共享滴答时钟：倒计时/年龄不冻结在一次性渲染
	const today = beijingBusinessDate(now);
	const yesterday = addDays(today, -1);
	const windowSpec = resolveDeskDateWindow(today, urlDate);

	const fixturesQuery = useQuery({
		queryKey: todayFixturesKey(windowSpec.days, windowSpec.startDate),
		queryFn: () => fetchTodayFixtures(windowSpec.startDate, windowSpec.days),
		staleTime: 20_000,
	});
	// 票 wb-06：选注篮建议仓位需要 bankroll（读取失败时建议块诚实降级）
	const bankrollQuery = useQuery({ queryKey: bankrollKey, queryFn: fetchBankroll });
	const [searchQuery, setSearchQuery] = useState<string>(urlQuery);
	const [stateFilter, setStateFilter] = useState<BoardStateFilter>("all");
	const focusedFixtureId = useWorkstation().focusedFixture?.fixture_id ?? null;

	useEffect(() => {
		setSearchQuery(urlQuery);
	}, [urlQuery]);

	const fixtures = fixturesQuery.data ?? [];
	const basket = useHadBasket(now, fixtures);
	const basketState = useBasket();
	const { legs, message, pick } = basket;
	const tabs = dayTabs(fixtures, now, windowSpec);
	const activeDay = tabs.includes(windowSpec.defaultDay) ? windowSpec.defaultDay : (tabs[0] ?? today);
	const dayFixtures = fixtures.filter((fixture) => fixtureDay(fixture, now) === activeDay);
	const yesterdayCount = fixtures.filter((fixture) => fixtureDay(fixture, now) === yesterday).length;

	const leagueCounts = useMemo(() => {
		const counts = new Map<string, number>();
		for (const fixture of dayFixtures) {
			counts.set(fixture.competition, (counts.get(fixture.competition) ?? 0) + 1);
		}
		return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
	}, [dayFixtures]);

	const activeLeague = urlLeague !== "" && leagueCounts.some(([comp]) => comp === urlLeague) ? urlLeague : "";

	const visibleFixtures = useMemo(() => {
		const needle = searchQuery.trim().toLowerCase();
		return dayFixtures.filter((fixture) => {
			if (activeLeague !== "" && fixture.competition !== activeLeague) {
				return false;
			}
			if (stateFilter !== "all") {
				const passed = kickoffInfo(fixture.kickoff_utc, now).passed;
				const hasScore = formatFixtureScore(fixture) !== null;
				const canPickRow = isPickable(fixture, now) && fixture.adverse_selection_trap !== true;
				const hasSignal = canPickRow || isTradableCrossLine(fixture, now);
				if (stateFilter === "upcoming" && (passed || hasScore)) return false;
				if (stateFilter === "signal" && !hasSignal) return false;
				if (stateFilter === "played" && !passed && !hasScore) return false;
			}
			if (needle !== "") {
				const haystack =
					`${fixture.match_code} ${fixture.competition} ${fixture.home_team} ${fixture.away_team}`.toLowerCase();
				if (!haystack.includes(needle)) return false;
			}
			return true;
		});
	}, [activeLeague, dayFixtures, now, searchQuery, stateFilter]);

	const isFiltered = searchQuery.trim() !== "" || activeLeague !== "" || stateFilter !== "all";
	const eligible = dayFixtures.filter((fixture) => isPickable(fixture, now));
	const joinedCount = dayFixtures.filter((fixture) => fixture.joined).length;
	const jcAge = dayFixtures
		.map((fixture) => minutesAgo(fixture.jc_updated_at, now))
		.filter((age): age is number => age !== null)
		.sort((a, b) => a - b)
		.at(0);

	function selectDate(nextDate: string) {
		if (!isValidIsoDate(nextDate)) return;
		void navigate({
			to: "/desk",
			search: buildDeskAllSearch({
				date: nextDate === today ? undefined : nextDate,
				league: urlLeague,
				q: searchQuery,
			}),
		});
	}

	function updateLeague(nextLeague: string) {
		void navigate({
			to: "/desk",
			replace: true,
			search: buildDeskAllSearch({ date: urlDate, league: nextLeague, q: searchQuery }),
		});
	}

	function updateSearchQuery(nextQuery: string) {
		setSearchQuery(nextQuery);
		void navigate({
			to: "/desk",
			replace: true,
			search: buildDeskAllSearch({ date: urlDate, league: urlLeague, q: nextQuery }),
		});
	}

	function resetFilters() {
		setSearchQuery("");
		setStateFilter("all");
		void navigate({
			to: "/desk",
			replace: true,
			search: buildDeskAllSearch({ date: urlDate }),
		});
	}
	return (
		<PageFrame title="场次" embedded={embedded}>
			<div className="pb-24">
				<header className="mb-5">
					<div className="flex flex-wrap items-baseline justify-between gap-3">
						<p className="text-sm text-muted-foreground">
							昨天、今天、明天与后天的滚动盘面（支持自选任意业务日回溯赛果或前瞻研究）。竞彩价对照欧洲共识（Shin
							去水）；EV 是诊断量非机会信号。
						</p>
						{/* 页头全局数据健康（票 04）：竞彩报价年龄（可推导）+ 欧赔接入覆盖（按所选日） */}
						<div className="flex items-center gap-3 text-xs" data-testid="fixtures-data-health">
							{jcAge === undefined ? (
								<span className="text-muted-foreground">竞彩报价 —</span>
							) : (
								<span className={jcAge > 30 ? "text-warning" : "text-muted-foreground"}>竞彩报价 {jcAge}分钟前</span>
							)}
							<span className="text-muted-foreground">
								欧赔 已接入 {joinedCount}/{dayFixtures.length} 场
							</span>
						</div>
					</div>
					{/* 配色图例行（票 04 定稿；票 39 琥珀警示含共识低置信） */}
					<p className="mt-1 text-xs text-muted-foreground">
						配色：红 = 正向 EV · 绿 = 负向 EV · 琥珀 = 数据警示（过期/共识低置信/偏差） · 蓝 = 可投资格
					</p>
				</header>

				{message ? <StatusToast testid="fixtures-message">{message}</StatusToast> : null}

				{fixturesQuery.isPending ? (
					// 加载骨架（票 14 验收）：形状与信息分层同构，sr-only 文本给读屏
					<div data-testid="fixtures-loading" className="space-y-4">
						<span className="sr-only">加载场次…</span>
						<div className="h-5 w-64 animate-pulse rounded bg-muted" />
						<div className="grid gap-3 sm:grid-cols-2">
							<div className="h-36 animate-pulse rounded-lg bg-muted" />
							<div className="h-36 animate-pulse rounded-lg bg-muted" />
						</div>
						<div className="h-44 animate-pulse rounded-lg bg-muted" />
					</div>
				) : null}

				{fixturesQuery.isError ? (
					// 票 13：后端不可用态——保留启动/灌数指引 + 重试（服务器校验仍是唯一权威）
					<EmptyState
						variant="backend-unavailable"
						message="连不上后端，场次加载失败。"
						hint={
							<>
								用 <code>task server</code> 启动 API；首次使用先跑 <code>task ingest-jingcai</code> 拉取竞彩数据。
							</>
						}
						action={{ label: "重试", onClick: () => void fixturesQuery.refetch() }}
					/>
				) : null}

				{fixturesQuery.data && fixturesQuery.data.length === 0 ? (
					// 票 13：无数据态——为何空 + 何时有 + 刷新（自选历史/远期日支持一键回今天）
					<EmptyState
						variant="no-data"
						message={windowSpec.isCustomWindow ? `${activeDay} 前后窗口暂无场次记录。` : "3 天内无在售场次。"}
						hint={
							windowSpec.isCustomWindow ? (
								<>该日期可能尚未开售或不在当前业务库范围内；可切换其他日期或返回今天。</>
							) : (
								<>
									场次通常在竞彩当日开售前更新；刚搭好环境先跑 <code>task ingest-jingcai</code>。
								</>
							)
						}
						action={
							windowSpec.isCustomWindow
								? { label: "返回今天", onClick: () => selectDate(today) }
								: { label: "刷新", onClick: () => void fixturesQuery.refetch() }
						}
					/>
				) : null}

				{fixturesQuery.data && fixturesQuery.data.length > 0 ? (
					<>
						{/* 日期导航条：昨天 / 今天 / 明天 / 后天 + 任意业务日选择器 */}
						<div className="mb-4 flex flex-wrap items-center justify-between gap-3">
							<fieldset className="flex flex-wrap gap-1.5" data-testid="fixtures-day-tabs">
								<legend className="sr-only">业务日</legend>
								{tabs.map((day) => {
									const count = fixtures.filter((fixture) => fixtureDay(fixture, now) === day).length;
									return (
										<button
											key={day}
											type="button"
											data-testid={`fixtures-day-tab-${day}`}
											aria-pressed={day === activeDay}
											className={`rounded-md border px-3 py-1.5 text-sm transition-colors ${
												day === activeDay
													? "border-primary bg-primary font-medium text-primary-foreground"
													: "border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground"
											}`}
											onClick={() => selectDate(day)}
										>
											{dayLabel(day, now)}
											<span className={`${TABULAR_NUMS} ml-1.5 text-xs`}>{count}</span>
										</button>
									);
								})}
							</fieldset>

							<div className="flex flex-wrap items-center gap-2 text-xs">
								<span className={`text-muted-foreground ${TABULAR_NUMS}`}>
									{activeDay}
									{weekdayLabel(activeDay) ? ` · ${weekdayLabel(activeDay)}` : ""}
								</span>
								<label className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-2.5 py-1 text-foreground focus-within:border-primary focus-within:ring-1 focus-within:ring-ring">
									<Calendar className="size-3.5 text-muted-foreground" aria-hidden="true" />
									<span className="sr-only">按日期查看场次</span>
									<input
										type="date"
										data-testid="fixtures-date-picker"
										aria-label="按日期查看场次"
										value={activeDay}
										onChange={(event) => {
											if (event.target.value) {
												selectDate(event.target.value);
											}
										}}
										className={`bg-transparent text-xs text-foreground focus-visible:outline-none ${TABULAR_NUMS}`}
									/>
								</label>
								{activeDay !== today || windowSpec.isCustomWindow ? (
									<button
										type="button"
										data-testid="fixtures-jump-today"
										onClick={() => selectDate(today)}
										className="rounded-md border border-border bg-card px-2.5 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
									>
										回今天
									</button>
								) : null}
							</div>
						</div>

						{dayFixtures.length === 0 ? (
							<div
								data-testid="fixtures-day-empty"
								className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed border-border p-6 text-sm text-muted-foreground"
							>
								<p>{dayLabel(activeDay, now)}暂无在售场次——竞彩按日开售，后两日场次随开售逐步入库。</p>
								{activeDay !== today && fixtures.some((f) => fixtureDay(f, now) === today) ? (
									<button
										type="button"
										onClick={() => selectDate(today)}
										className="rounded-md border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted"
									>
										切回今天
									</button>
								) : null}
							</div>
						) : (
							<>
								<section aria-labelledby="fixtures-eligible-heading" className="mb-6" data-testid="fixtures-eligible">
									<div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
										<h2 id="fixtures-eligible-heading" className="text-sm font-medium">
											可投场次 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{eligible.length}</span>
											<span className="ml-2 text-xs font-normal text-muted-foreground">
												可投 = 证据链完整且新鲜；不等于必成交
											</span>
										</h2>
										<span className="text-xs text-muted-foreground" data-testid="fixtures-not-eligible-count">
											{dayFixtures.length - eligible.length} 场不可投（停售/已开赛/证据未知）
										</span>
									</div>
									{eligible.length === 0 ? (
										<div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed border-border px-4 py-3 text-xs text-muted-foreground">
											<p>
												{activeDay < today
													? "历史业务日复盘视图——当前无可投场次（已完赛或已停售），下方全量盘面展示官方彩果比分与收盘欧共识对照。"
													: "当前无可投场次——可投要求在售、未开赛且证据新鲜；休市或未刷新时段下方全量盘面仍供赛前研判。"}
											</p>
											{activeDay === today && yesterdayCount > 0 ? (
												<button
													type="button"
													data-testid="fixtures-switch-yesterday"
													onClick={() => selectDate(yesterday)}
													className="shrink-0 rounded-md border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-muted"
												>
													查看昨天盘面与赛果（<span className={TABULAR_NUMS}>{yesterdayCount}</span> 场） →
												</button>
											) : null}
										</div>
									) : (
										<div className="grid gap-3 sm:grid-cols-2">
											{eligible.map((fixture) => (
												<EligibleCard key={fixture.fixture_id} fixture={fixture} now={now} legs={legs} onPick={pick} />
											))}
										</div>
									)}
								</section>

								<section aria-labelledby="fixtures-all-heading">
									<div className="mb-3 flex flex-wrap items-center justify-between gap-3">
										<h2 id="fixtures-all-heading" className="text-sm font-medium">
											全部场次{" "}
											<span className={`${TABULAR_NUMS} text-muted-foreground`}>
												{isFiltered ? `${visibleFixtures.length}/${dayFixtures.length}` : dayFixtures.length}
											</span>
										</h2>

										{/* 盘面快筛条：搜索 + 状态切面 + 联赛过滤 */}
										<div className="flex flex-wrap items-center gap-2 text-xs" data-testid="fixtures-filter-bar">
											<div className="relative flex items-center">
												<Search
													className="pointer-events-none absolute left-2.5 size-3.5 text-muted-foreground"
													aria-hidden="true"
												/>
												<input
													type="search"
													data-testid="fixtures-search-input"
													aria-label="搜索球队、联赛或编号"
													placeholder="搜队名 / 联赛 / 编号…"
													value={searchQuery}
													onChange={(event) => updateSearchQuery(event.target.value)}
													className="w-44 rounded-md border border-border bg-card py-1 pr-7 pl-8 text-xs text-foreground placeholder:text-muted-foreground focus-visible:border-primary focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none sm:w-52"
												/>
												{searchQuery ? (
													<button
														type="button"
														aria-label="清空搜索"
														onClick={() => updateSearchQuery("")}
														className="absolute right-2 text-muted-foreground hover:text-foreground"
													>
														<X className="size-3.5" aria-hidden="true" />
													</button>
												) : null}
											</div>

											<fieldset className="inline-flex rounded-md border border-border bg-card p-0.5">
												<legend className="sr-only">场次状态筛选</legend>
												{STATE_FILTER_OPTIONS.map((opt) => {
													const active = stateFilter === opt.key;
													return (
														<button
															key={opt.key}
															type="button"
															data-testid={`fixtures-state-${opt.key}`}
															aria-pressed={active}
															onClick={() => setStateFilter(opt.key)}
															className={
																active
																	? "rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground"
																	: "rounded px-2 py-0.5 text-muted-foreground hover:text-foreground"
															}
														>
															{opt.label}
														</button>
													);
												})}
											</fieldset>

											<select
												data-testid="fixtures-league-select"
												aria-label="按联赛筛选"
												value={activeLeague}
												onChange={(event) => updateLeague(event.target.value)}
												className="rounded-md border border-border bg-card px-2.5 py-1 text-xs text-foreground focus-visible:border-primary focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
											>
												<option value="">全部联赛 ({dayFixtures.length})</option>
												{leagueCounts.map(([comp, count]) => (
													<option key={comp} value={comp}>
														{comp} ({count})
													</option>
												))}
											</select>

											{isFiltered ? (
												<button
													type="button"
													data-testid="fixtures-filter-reset"
													onClick={resetFilters}
													className="rounded-md border border-border bg-card px-2 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
												>
													重置筛选
												</button>
											) : null}
										</div>
									</div>

									{visibleFixtures.length === 0 ? (
										<div
											data-testid="fixtures-filter-empty"
											className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed border-border px-4 py-5 text-sm text-muted-foreground"
										>
											<span>当前筛选条件下无匹配场次（本日共 {dayFixtures.length} 场）。</span>
											<button
												type="button"
												onClick={resetFilters}
												className="rounded-md border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted"
											>
												清除筛选条件
											</button>
										</div>
									) : (
										<div className="overflow-x-auto rounded-lg border border-border">
											{/* 票 04 表格结构：资格列第 4 位（筛行信号前置）；compact 密度，1440 无横滚 */}
											<Table data-density="compact">
												<TableHeader>
													<TableRow>
														<TableHead>时间</TableHead>
														<TableHead>编号</TableHead>
														<TableHead>对阵</TableHead>
														{/* 票 18：表头指标名接词典 tooltip（悬停/聚焦看定义+判读方向） */}
														<TableHead>
															<GlossaryTerm id="eligibility">资格</GlossaryTerm>
														</TableHead>
														<TableHead>竞彩 H/D/A</TableHead>
														<TableHead>
															<GlossaryTerm id="eu-consensus">欧共识</GlossaryTerm>
														</TableHead>
														<TableHead>
															<GlossaryTerm id="ev">EV H/D/A</GlossaryTerm>
														</TableHead>
														<TableHead>HHAD 跨线</TableHead>
														<TableHead>EV_lower 区间</TableHead>
														<TableHead>24h 轨迹</TableHead>
														<TableHead className="text-center">
															<GlossaryTerm id="books">books</GlossaryTerm>
														</TableHead>
													</TableRow>
												</TableHeader>
												<TableBody>
													{visibleFixtures.map((fixture) => {
														const isTrap = fixture.adverse_selection_trap === true;
														const canPick = isPickable(fixture, now) && !isTrap;
														const hhad = fixture.hhad_cross_line;
														const evInt = fixture.ev_interval;
														const cd = kickoffInfo(fixture.kickoff_utc, now);
														const jcAgeRow = minutesAgo(fixture.jc_updated_at, now);
														const score = formatFixtureScore(fixture);
														return (
															// 停售/已开赛/证据未知 → 禁用 + 行弱化（票 04 规则前置；弱化用背景 wash——
															// opacity 会把整行文字对比压到 AA 以下，过不了 axe 零 serious 基调）
															<TableRow
																key={fixture.fixture_id}
																data-testid="fixtures-row"
																data-fixture-id={fixture.fixture_id}
																data-match-code={fixture.match_code}
																data-home-team={fixture.home_team}
																data-away-team={fixture.away_team}
																data-competition={fixture.competition}
																data-focused={focusedFixtureId === fixture.fixture_id ? "true" : undefined}
																className={
																	focusedFixtureId === fixture.fixture_id
																		? "bg-accent/50 outline-1 outline-ring"
																		: canPick
																			? ""
																			: "bg-muted/50"
																}
															>
																<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
																	{localTime(fixture.kickoff_utc)}
																	{score ? (
																		<span className="ml-1 text-xs text-muted-foreground">
																			{score.isVoid ? "已取消" : "完场"}
																		</span>
																	) : cd.passed ? (
																		<span className="ml-1 text-warning">已开赛</span>
																	) : null}
																	<br />
																	<span className="text-xs">
																		{fixture.competition}
																		{fixture.tier === "tier1" ? (
																			<span className="ml-1 rounded border border-border px-1 text-muted-foreground">
																				T1
																			</span>
																		) : null}
																		{jcAgeRow === null ? null : (
																			<span className={jcAgeRow > 30 ? "text-warning" : ""}>
																				{" "}
																				· 彩 {jcAgeRow}分钟前
																			</span>
																		)}
																	</span>
																</TableCell>
																<TableCell className="whitespace-nowrap">
																	{fixture.match_code}
																	{/* 只读标注（票 01/02 复盘+临场投影双件）：词族 flag */}
																	{/* 全量行可见（低置信另有 books 显示位不重复）； */}
																	{/* 价段 title 明示非信号 */}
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
																		className="text-foreground underline-offset-2 hover:text-primary hover:underline"
																		data-testid={`fixtures-link-${fixture.fixture_id}`}
																	>
																		{fixture.home_team} vs {fixture.away_team}
																	</Link>
																	{score ? (
																		<span
																			data-testid={`fixture-score-${fixture.fixture_id}`}
																			className={`ml-2 inline-flex items-center rounded border border-border bg-surface-2 px-1.5 py-0.5 text-xs font-semibold ${TABULAR_NUMS} ${
																				score.isVoid ? "text-warning" : "text-foreground"
																			}`}
																		>
																			{score.full}
																		</span>
																	) : null}
																	{score?.half ? (
																		<span className={`ml-1 text-xs font-normal text-muted-foreground ${TABULAR_NUMS}`}>
																			({score.half})
																		</span>
																	) : null}
																</TableCell>
																<TableCell className="whitespace-nowrap">
																	<div className="flex flex-col gap-1">
																		<EligibilityBadge quote={fixture.had_quote} />
																		{isTrap ? (
																			<span
																				data-testid={`adverse-trap-${fixture.fixture_id}`}
																				className="w-fit rounded bg-warning/15 px-1.5 py-0.5 text-[11px] font-medium text-warning"
																			>
																				逆向保护拒单
																			</span>
																		) : null}
																		{fixture.lineup_confirmed ? (
																			<span
																				data-testid={`lineup-badge-${fixture.fixture_id}`}
																				className="w-fit rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground"
																			>
																				已出首发
																				{fixture.lineup_value_drop_pct !== null &&
																				fixture.lineup_value_drop_pct !== undefined
																					? ` ${fixture.lineup_value_drop_pct.toFixed(0)}%`
																					: ""}
																			</span>
																		) : null}
																	</div>
																</TableCell>
																<TableCell>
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
																<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
																	{fixture.eu_prob
																		? `${((fixture.eu_prob.h ?? 0) * 100).toFixed(0)}/${((fixture.eu_prob.d ?? 0) * 100).toFixed(0)}/${((fixture.eu_prob.a ?? 0) * 100).toFixed(0)}`
																		: "—"}
																</TableCell>
																<TableCell className={`${TABULAR_NUMS} whitespace-nowrap`} data-testid="ev-cell">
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
																						}) && sel === evInt?.selection
																					}
																				/>
																			))
																		: "—"}
																</TableCell>
																<TableCell
																	className={`${TABULAR_NUMS} whitespace-nowrap text-xs`}
																	data-testid={`hhad-cell-${fixture.fixture_id}`}
																>
																	{hhad ? (
																		<div className="flex flex-col gap-0.5">
																			<span>
																				线 {hhad.goal_line > 0 ? `+${hhad.goal_line}` : hhad.goal_line}
																				{hhad.sharp_ah_line !== null && hhad.sharp_ah_line !== undefined
																					? ` vs ${hhad.sharp_ah_line > 0 ? `+${hhad.sharp_ah_line}` : hhad.sharp_ah_line}`
																					: ""}
																			</span>
																			{hhad.cross_line_window
																				? (() => {
																						const canCrossPick = isTradableCrossLine(fixture, now);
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
																						const reqId = `hhad-${fixture.fixture_id}-${hhad.goal_line}-${selKey}`;
																						const active = basketState.hhadLegs.some((leg) => leg.request_id === reqId);
																						return (
																							<button
																								type="button"
																								data-testid={`hhad-quick-pick-${fixture.fixture_id}`}
																								aria-pressed={active}
																								onClick={(event) => {
																									event.stopPropagation();
																									basketActions.toggleHhadLeg({
																										fixture_id: fixture.fixture_id,
																										match_code: fixture.match_code,
																										home_team: fixture.home_team,
																										away_team: fixture.away_team,
																										kickoff_utc: fixture.kickoff_utc,
																										market: "hhad",
																										selection: selKey,
																										goal_line: hhad.goal_line,
																										label: `让球${hhad.goal_line > 0 ? `+${hhad.goal_line}` : hhad.goal_line} ${hhad.best_selection}`,
																										odds: oddVal,
																										single_eligible: fixture.is_single,
																										probability: hhad.p_point ?? null,
																										sigma_p: hhad.sigma_p ?? null,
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
																<TableCell data-testid={`ev-interval-cell-${fixture.fixture_id}`}>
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
																		<span className="text-xs text-muted-foreground">—</span>
																	)}
																</TableCell>
																<TableCell>
																	<DualTrajectorySpark points={fixture.trajectory_24h ?? []} />
																</TableCell>
																<TableCell className={`${TABULAR_NUMS} text-center`}>
																	{fixture.books ? (
																		fixture.flags?.includes("low_confidence") ? (
																			// 票 39：共识分母 <4——books 数字挂琥珀低置信
																			//（行内单显示位，接词条；few_books 区间已被覆盖）
																			<span
																				className="rounded bg-warning/10 px-1.5 py-0.5 text-foreground"
																				data-testid="books-low-confidence"
																			>
																				{fixture.books} <GlossaryTerm id="low-confidence" />
																			</span>
																		) : (
																			fixture.books
																		)
																	) : (
																		"—"
																	)}
																</TableCell>
															</TableRow>
														);
													})}
												</TableBody>
											</Table>
										</div>
									)}
								</section>
							</>
						)}
					</>
				) : null}
			</div>

			{/* 底部常驻选注条（票 04）：浏览全程可见已选腿摘要 + 组合赔率 */}
			<BasketBar basket={basket} emptyHint="点任意赔率加入；单关须单固，2串1 须不同场次" />

			<BasketDrawer
				basket={basket}
				bankroll={bankrollForAdvice(bankrollQuery)}
				emptyHint="未选择。点页面里任意赔率加入。"
			/>
		</PageFrame>
	);
}
