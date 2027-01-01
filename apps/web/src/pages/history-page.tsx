import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Download } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import type { Bet, BetsDayBucket, BetsModeSummary, BetsSummaryFilters } from "../api/types";
import { PageFrame } from "../components/app-shell";
import { ChartErrorBoundary } from "../components/charts/chart-error-boundary";
import type { EChartsOption } from "../components/charts/echarts";
import { useECharts, useThemeSnapshot } from "../components/charts/use-echarts";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import { StatusBadge } from "../components/status-badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { betsHistoryQueryOptions, betsSummaryQueryOptions, fetchBetsHistory } from "../features/betting";
import { resolveChartPalette } from "../lib/oklch";
import { beijingBusinessDate, legText, pnlClass, shortTime, signedCny, stakeText, TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";
import { observeVirtualRect } from "../lib/virtual-table";

type Mode = "paper" | "live";

const PAGE_SIZE = 50;

const MODES: Array<{ key: Mode; label: string }> = [
	{ key: "paper", label: "纸面" },
	{ key: "live", label: "真金" },
];

const RANGES = [
	{ key: "7d", label: "近 7 天", days: 7 },
	{ key: "30d", label: "近 30 天", days: 30 },
	{ key: "90d", label: "近 90 天", days: 90 },
	{ key: "all", label: "全部", days: null },
] as const;

type RangeKey = (typeof RANGES)[number]["key"];

const STATUS_OPTIONS = [
	{ value: "won", label: "胜" },
	{ value: "lost", label: "负" },
	{ value: "void", label: "退款" },
] as const;

const SLIP_FORM_OPTIONS = [
	{ value: "single", label: "单关" },
	{ value: "parlay", label: "串关" },
] as const;

const MARKET_LABELS: Record<string, string> = {
	had: "胜平负 (HAD)",
	hhad: "让球胜平负 (HHAD)",
	ttg: "总进球 (TTG)",
	crs: "比分 (CRS)",
	hafu: "半全场 (HAFU)",
};

export type EvCaliber = "consensus" | "model";

export const EV_CALIBER_LABELS: Record<EvCaliber, string> = {
	consensus: "共识口径",
	model: "模型口径",
};

export type RangeMetrics = {
	settledN: number;
	wonN: number;
	decidedN: number;
	pnl: number;
	ev: { value: number; caliber: EvCaliber; count: number } | null;
};

/**
 * 防公式注入 CSV 文本单元格转义（WC-06 / Ex-A6）：
 * 以 `=`、`+`、`-`、`@`、`\t`、`\r` 开头的文本统一前置单引号 `'` 并按 RFC-4180 包裹双引号。
 */
export function escapeCsvCell(raw: string): string {
	const safe = /^[\s]*[=+\-@\t\r]/.test(raw) ? `'${raw}` : raw;
	if (/[",\n\r]/.test(safe) || safe !== raw) {
		return `"${safe.replaceAll('"', '""')}"`;
	}
	return safe;
}

export function buildHistoryCsv(rows: readonly Bet[]): string {
	const header = [
		"bet_id",
		"mode",
		"competition",
		"content",
		"stake_cny",
		"status",
		"profit_cny",
		"clv",
		"strategy_version",
		"settled_at",
	].join(",");
	const lines = rows.map((bet) => {
		const comps = [...new Set(bet.legs.map((l) => l.competition).filter((c): c is string => Boolean(c)))].join("/");
		const stakeVal = (bet.actual_stake ?? bet.stake).toFixed(2);
		const profitVal = bet.profit == null ? "" : bet.profit.toFixed(2);
		const clvVal = bet.clv == null ? "" : bet.clv.toFixed(6);
		return [
			String(bet.id),
			escapeCsvCell(bet.mode),
			escapeCsvCell(comps || "—"),
			escapeCsvCell(legText(bet)),
			stakeVal,
			escapeCsvCell(bet.status),
			profitVal,
			clvVal,
			escapeCsvCell(bet.strategy_version ?? ""),
			escapeCsvCell(bet.settled_at ?? ""),
		].join(",");
	});
	return [header, ...lines].join("\r\n");
}

export function summarizeRange(face: BetsModeSummary, startDay: string | null): RangeMetrics {
	const days = startDay === null ? face.days : face.days.filter((day) => day.date >= startDay);
	const sum = (pick: (day: BetsDayBucket) => number): number => days.reduce((acc, day) => acc + pick(day), 0);
	const nConsensus = sum((day) => day.n_ev_consensus);
	const nModel = sum((day) => day.n_ev_model);
	const ev =
		nConsensus > 0
			? { value: sum((day) => day.sum_ev_consensus) / nConsensus, caliber: "consensus" as const, count: nConsensus }
			: nModel > 0
				? { value: sum((day) => day.sum_ev_model) / nModel, caliber: "model" as const, count: nModel }
				: null;
	return {
		settledN: sum((day) => day.settled_n),
		wonN: sum((day) => day.won_n),
		decidedN: sum((day) => day.decided_n),
		pnl: Math.round(sum((day) => day.pnl) * 100) / 100,
		ev,
	};
}

export function buildDailyCumulativePoints(
	days: readonly BetsDayBucket[],
	startDay: string | null,
): Array<{ label: string; value: number }> {
	const scoped = startDay === null ? days : days.filter((day) => day.date >= startDay);
	let cumulative = 0;
	return scoped.map((day) => {
		cumulative += day.pnl;
		return { label: day.date.slice(5), value: Math.round(cumulative * 100) / 100 };
	});
}

export function cumulativePnlOption(
	points: Array<{ label: string; value: number }>,
	lineColor: string,
	axisColor: string,
): EChartsOption {
	return {
		grid: { left: 8, right: 16, top: 20, bottom: 8, containLabel: true },
		tooltip: { trigger: "axis" },
		xAxis: {
			type: "category",
			data: points.map((point) => point.label),
			axisLine: { lineStyle: { color: axisColor } },
			axisTick: { show: false },
			axisLabel: { color: axisColor, fontSize: 11 },
		},
		yAxis: {
			type: "value",
			axisLabel: { color: axisColor, fontSize: 11 },
			splitLine: { lineStyle: { color: axisColor, opacity: 0.3 } },
		},
		series: [
			{
				type: "line",
				data: points.map((point) => point.value),
				symbol: "circle",
				symbolSize: 5,
				lineStyle: { color: lineColor, width: 2 },
				itemStyle: { color: lineColor },
				markLine: {
					silent: true,
					symbol: "none",
					label: { show: false },
					lineStyle: { type: "dashed", color: axisColor },
					data: [{ yAxis: 0 }],
				},
			},
		],
	};
}

function CumulativeChart({ points }: { points: Array<{ label: string; value: number }> }) {
	const theme = useThemeSnapshot();
	const option = useMemo(() => {
		const palette = resolveChartPalette(theme);
		return cumulativePnlOption(points, palette.primary, palette.muted);
	}, [points, theme]);
	const ref = useECharts(option);
	return (
		<div ref={ref} data-testid="history-chart" role="img" aria-label="盈亏累计曲线（0 基准）" className="h-64 w-full" />
	);
}

export function HistoryPage({
	embedded = false,
	mode: controlledMode,
	onModeChange,
}: {
	embedded?: boolean;
	mode?: Mode;
	onModeChange?: (mode: Mode) => void;
} = {}) {
	const [localMode, setLocalMode] = useState<Mode>("paper");
	const mode = controlledMode ?? localMode;
	const setMode = onModeChange ?? setLocalMode;
	const [rangeKey, setRangeKey] = useState<RangeKey>("all");
	const [competition, setCompetition] = useState("");
	const [marketCode, setMarketCode] = useState("");
	const [strategy, setStrategy] = useState("");
	const [slipForm, setSlipForm] = useState("");
	const [status, setStatus] = useState("");
	const [detailOpen, setDetailOpen] = useState(false);
	const [page, setPage] = useState(0);
	const [exporting, setExporting] = useState(false);
	const now = useNow();

	const range = RANGES.find((item) => item.key === rangeKey) ?? RANGES[3];
	const startDay = range.days === null ? null : beijingBusinessDate(now - range.days * 86_400_000);
	const hasSubFilter = Boolean(competition || marketCode || strategy || slipForm || status);

	const summaryFilters = useMemo<BetsSummaryFilters>(
		() => ({
			...(startDay ? { start_date: startDay } : {}),
			...(competition ? { competition } : {}),
			...(marketCode ? { market_code: marketCode } : {}),
			...(strategy ? { strategy_version: strategy === "none" ? "__null__" : strategy } : {}),
			...(slipForm ? { slip_form: slipForm as "single" | "parlay" } : {}),
			...(status ? { status: status as "won" | "lost" | "void" } : {}),
		}),
		[startDay, competition, marketCode, strategy, slipForm, status],
	);

	const summaryQuery = useQuery(betsSummaryQueryOptions({ filters: summaryFilters, keepPreviousData: true }));

	const historyParams = useMemo(
		() => ({
			...summaryFilters,
			mode,
			limit: PAGE_SIZE,
			offset: page * PAGE_SIZE,
		}),
		[summaryFilters, mode, page],
	);

	const historyQuery = useQuery(betsHistoryQueryOptions({ ...historyParams, keepPreviousData: true }));

	const summaryData = summaryQuery.data;
	const face = summaryData?.[mode];
	const metrics = useMemo(() => (face ? summarizeRange(face, startDay) : null), [face, startDay]);
	const points = useMemo(() => (face ? buildDailyCumulativePoints(face.days, startDay) : []), [face, startDay]);

	const competitionOptions = summaryData?.competitions ?? [];
	const marketOptions = summaryData?.markets ?? [];
	const strategyOptions = summaryData?.strategy_versions ?? [];
	const hasUnversioned = summaryData?.has_unversioned_strategy ?? false;

	const totalRows = historyQuery.data?.total ?? metrics?.settledN ?? 0;
	const pageRows = historyQuery.data?.items ?? [];
	const totalPages = Math.max(1, Math.ceil(totalRows / PAGE_SIZE));

	const totalPnl = metrics?.pnl ?? 0;
	const hasPnl = (metrics?.settledN ?? 0) > 0;
	const hitRate = metrics && metrics.decidedN > 0 ? metrics.wonN / metrics.decidedN : null;
	const ev = metrics?.ev ?? null;
	const stakeSettled = face?.stake_settled ?? 0;
	const roiWeighted = face?.roi_stake_weighted ?? null;
	const maxDrawdown = face?.max_drawdown ?? 0;
	const avgClv = face?.avg_clv ?? null;
	const clvBeatRate = face?.clv_beat_rate ?? null;
	const clvN = face?.clv_n ?? 0;

	function clearFilters() {
		setRangeKey("all");
		setCompetition("");
		setMarketCode("");
		setStrategy("");
		setSlipForm("");
		setStatus("");
		setPage(0);
	}

	async function handleExportCsv() {
		setExporting(true);
		try {
			const fullPage = await fetchBetsHistory({
				...summaryFilters,
				mode,
				limit: 10000,
				offset: 0,
			});
			const csv = buildHistoryCsv(fullPage.items);
			const blob = new Blob([`\uFEFF${csv}`], { type: "text/csv;charset=utf-8;" });
			const url = URL.createObjectURL(blob);
			const anchor = document.createElement("a");
			anchor.href = url;
			anchor.download = `goalx-history-${mode}-${beijingBusinessDate(Date.now())}.csv`;
			document.body.appendChild(anchor);
			anchor.click();
			anchor.remove();
			URL.revokeObjectURL(url);
		} finally {
			setExporting(false);
		}
	}

	const detailScrollRef = useRef<HTMLDivElement>(null);
	const useDetailWindowing = pageRows.length > 50;
	const detailVirtualizer = useVirtualizer({
		count: pageRows.length,
		getScrollElement: () => detailScrollRef.current,
		estimateSize: () => 40,
		overscan: 6,
		initialRect: { width: 1200, height: 520 },
		observeElementRect: observeVirtualRect(520),
	});
	const detailVirtualItems = useDetailWindowing ? detailVirtualizer.getVirtualItems() : [];
	const detailPadTop = useDetailWindowing && detailVirtualItems.length > 0 ? (detailVirtualItems[0]?.start ?? 0) : 0;
	const detailPadBottom =
		useDetailWindowing && detailVirtualItems.length > 0
			? Math.max(0, detailVirtualizer.getTotalSize() - (detailVirtualItems[detailVirtualItems.length - 1]?.end ?? 0))
			: 0;
	const detailRenderIndices = useDetailWindowing
		? detailVirtualItems.map((item) => item.index)
		: pageRows.map((_, idx) => idx);

	return (
		<PageFrame title="历史" embedded={embedded}>
			<div className="pb-4">
				<header className="mb-5">
					<p data-testid="history-caliber" className="text-sm text-muted-foreground">
						统计已锁定且已结算的注；前瞻验证口径（含排除规则）见
						<Link to="/lab" search={{ tab: "lifecycle" }} className="text-primary underline underline-offset-2">
							验证页
						</Link>
						。术语
						<GlossaryTerm id="forward-inclusion">"前瞻纳入"</GlossaryTerm>
						见词典。
					</p>
				</header>

				<div className="mb-4 flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
					<div className="flex flex-wrap items-center gap-x-6 gap-y-3">
						<fieldset className="flex gap-2">
							<legend className="sr-only">模式</legend>
							{MODES.map((item) => (
								<button
									key={item.key}
									type="button"
									data-testid={`mode-${item.key}`}
									aria-pressed={mode === item.key}
									className={`rounded-lg border px-4 py-1.5 text-base font-medium transition-colors ${
										mode === item.key
											? "border-primary bg-primary text-primary-foreground"
											: "border-border text-muted-foreground hover:bg-muted hover:text-foreground"
									}`}
									onClick={() => {
										setMode(item.key);
										setPage(0);
									}}
								>
									{item.label}
								</button>
							))}
						</fieldset>
						<fieldset className="flex flex-wrap gap-1">
							<legend className="sr-only">时间范围</legend>
							{RANGES.map((item) => (
								<button
									key={item.key}
									type="button"
									data-testid={`range-${item.key}`}
									aria-pressed={rangeKey === item.key}
									className={`rounded-md px-2.5 py-1 text-sm transition-colors ${
										rangeKey === item.key
											? "bg-primary text-primary-foreground"
											: "text-muted-foreground hover:bg-muted hover:text-foreground"
									}`}
									onClick={() => {
										setRangeKey(item.key);
										setPage(0);
									}}
								>
									{item.label}
								</button>
							))}
						</fieldset>
					</div>
					<button
						type="button"
						data-testid="history-export-csv"
						disabled={exporting || (metrics?.settledN ?? 0) === 0}
						onClick={() => void handleExportCsv()}
						className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-muted disabled:opacity-40"
					>
						<Download className="size-3.5" aria-hidden="true" />
						{exporting ? "导出中…" : "导出当前切片 CSV"}
					</button>
				</div>

				{summaryQuery.isPending ? (
					<div className="space-y-4" data-testid="history-loading">
						<span className="sr-only">加载历史数据…</span>
						<div className="h-10 animate-pulse rounded-lg bg-muted" />
						<div className="h-40 animate-pulse rounded-lg bg-muted" />
					</div>
				) : null}

				{summaryQuery.isError ? (
					<EmptyState
						variant="backend-unavailable"
						message="历史聚合数据加载失败。"
						hint="请稍后重试，或前往系统运维页检查服务连接。"
						action={{ label: "重试", onClick: () => void summaryQuery.refetch() }}
					/>
				) : null}

				{face && metrics ? (
					<>
						<details data-testid="filters-more" className="mb-6 rounded-lg border border-border px-4 py-2.5">
							<summary className="cursor-pointer text-sm text-muted-foreground hover:text-foreground">
								多维切片筛选（联赛 / 玩法 / 过关形态 / 策略版本 / 结果状态 · 全量联动指标卡与曲线）
							</summary>
							<div className="mt-3 flex flex-wrap items-end gap-4 pb-1 text-sm">
								<label className="flex flex-col gap-1">
									<span className="text-xs text-muted-foreground">Competition</span>
									<select
										data-testid="filter-competition"
										className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
										value={competition}
										onChange={(event) => {
											setCompetition(event.target.value);
											setPage(0);
										}}
									>
										<option value="">全部</option>
										{competitionOptions.map((value) => (
											<option key={value} value={value}>
												{value}
											</option>
										))}
									</select>
								</label>
								<label className="flex flex-col gap-1">
									<span className="text-xs text-muted-foreground">玩法</span>
									<select
										data-testid="filter-market"
										className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
										value={marketCode}
										onChange={(event) => {
											setMarketCode(event.target.value);
											setPage(0);
										}}
									>
										<option value="">全部</option>
										{marketOptions.map((value) => (
											<option key={value} value={value}>
												{MARKET_LABELS[value] ?? value.toUpperCase()}
											</option>
										))}
									</select>
								</label>
								<label className="flex flex-col gap-1">
									<span className="text-xs text-muted-foreground">单关 / 串关</span>
									<select
										data-testid="filter-slip-form"
										className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
										value={slipForm}
										onChange={(event) => {
											setSlipForm(event.target.value);
											setPage(0);
										}}
									>
										<option value="">全部</option>
										{SLIP_FORM_OPTIONS.map((item) => (
											<option key={item.value} value={item.value}>
												{item.label}
											</option>
										))}
									</select>
								</label>
								<label className="flex flex-col gap-1">
									<span className="text-xs text-muted-foreground">策略版本</span>
									<select
										data-testid="filter-strategy"
										className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
										value={strategy}
										onChange={(event) => {
											setStrategy(event.target.value);
											setPage(0);
										}}
									>
										<option value="">全部</option>
										{strategyOptions.map((value) => (
											<option key={value} value={value}>
												{value}
											</option>
										))}
										{hasUnversioned ? <option value="none">未标注</option> : null}
									</select>
								</label>
								<label className="flex flex-col gap-1">
									<span className="text-xs text-muted-foreground">结果状态</span>
									<select
										data-testid="filter-status"
										className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
										value={status}
										onChange={(event) => {
											setStatus(event.target.value);
											setPage(0);
										}}
									>
										<option value="">全部</option>
										{STATUS_OPTIONS.map((item) => (
											<option key={item.value} value={item.value}>
												{item.label}
											</option>
										))}
									</select>
								</label>
								{hasSubFilter || rangeKey !== "all" ? (
									<button
										type="button"
										data-testid="filter-reset"
										onClick={clearFilters}
										className="rounded-md border border-border px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
									>
										重置筛选
									</button>
								) : null}
							</div>
						</details>

						{!hasSubFilter && rangeKey === "all" && face.settled_n === 0 ? (
							<EmptyState
								variant="no-data"
								message="该模式无已结算注"
								hint="切另一模式查看，或到投注页锁定建议后等结算。"
							/>
						) : !hasSubFilter && metrics.settledN === 0 ? (
							<EmptyState
								variant="no-data"
								message="该时间范围内无已结算注"
								hint="指标卡与曲线随时间范围联动；放宽范围或看全部。"
								action={{ label: "看全部", onClick: () => setRangeKey("all") }}
							/>
						) : (
							<>
								<section aria-labelledby="history-metrics-heading" className="mb-8" data-testid="history-metrics">
									<h2 id="history-metrics-heading" className="mb-3 text-sm font-medium">
										聚合指标
										<span className="ml-2 text-xs font-normal text-muted-foreground">
											服务端全量多维切片口径 · 指标卡 / 曲线 / 明细三处同步联动
										</span>
									</h2>
									<div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
										<div className="rounded-lg border border-border p-4" data-testid="metric-pnl">
											<p className="text-xs text-muted-foreground">总盈亏 / 最大回撤</p>
											<p
												className={`mt-1 text-2xl font-semibold ${TABULAR_NUMS} ${pnlClass(hasPnl ? totalPnl : null)}`}
											>
												{hasPnl ? signedCny(totalPnl) : "—"}
											</p>
											<p className={`mt-2 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
												最大回撤 ¥{maxDrawdown.toFixed(2)} · 红 = 盈 · 绿 = 亏
											</p>
										</div>
										<div className="rounded-lg border border-border p-4" data-testid="metric-roi">
											<p className="text-xs text-muted-foreground">总投入 / 注金加权 ROI</p>
											<p
												className={`mt-1 text-2xl font-semibold ${TABULAR_NUMS} ${
													roiWeighted != null ? pnlClass(roiWeighted) : "text-muted-foreground"
												}`}
											>
												{roiWeighted != null ? `${roiWeighted >= 0 ? "+" : ""}${(roiWeighted * 100).toFixed(1)}%` : "—"}
											</p>
											<p className={`mt-2 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
												已结算总投入 ¥{stakeSettled.toFixed(2)}（退款不入 ROI 分母）
											</p>
										</div>
										<div className="rounded-lg border border-border p-4" data-testid="metric-count">
											<p className="text-xs text-muted-foreground">注数</p>
											<p className={`mt-1 text-2xl font-semibold ${TABULAR_NUMS}`}>{metrics.settledN}</p>
											<p className="mt-2 text-xs text-muted-foreground">当前多维筛选下已结算的注（服务端全量）。</p>
										</div>
										<div className="rounded-lg border border-border p-4" data-testid="metric-hitrate">
											<p className="text-xs text-muted-foreground">命中率</p>
											<p className={`mt-1 text-2xl font-semibold ${TABULAR_NUMS}`}>
												{hitRate === null ? "—" : `${(hitRate * 100).toFixed(1)}%`}
											</p>
											<p className="mt-2 text-xs text-muted-foreground">
												判读：越高越准；胜 {metrics.wonN} / 已分胜负 {metrics.decidedN}（退款不计）。
											</p>
										</div>
										<div className="rounded-lg border border-border p-4" data-testid="metric-ev">
											<p className="text-xs text-muted-foreground">平均 EV</p>
											<p
												className={`mt-1 text-2xl font-semibold ${TABULAR_NUMS} ${
													ev ? pnlClass(ev.value) : "text-muted-foreground"
												}`}
											>
												{ev ? `${ev.value >= 0 ? "+" : ""}${(ev.value * 100).toFixed(1)}%` : "—"}
											</p>
											<p className="mt-2 text-xs text-muted-foreground">
												{ev ? (
													<>
														判读：正 = 有正期望。
														<GlossaryTerm id="bet-ev-snapshot">{EV_CALIBER_LABELS[ev.caliber]}</GlossaryTerm>
														快照均值 {ev.count}/{metrics.settledN} 注（无快照注不计）。
													</>
												) : (
													"判读：正 = 有正期望。暂无带 EV 快照的已结算注（快照随新注落库，存量注无快照不计）。"
												)}
											</p>
										</div>
										<div className="rounded-lg border border-border p-4" data-testid="metric-clv">
											<p className="text-xs text-muted-foreground">平均 CLV（去重决策）</p>
											<p
												className={`mt-1 text-2xl font-semibold ${TABULAR_NUMS} ${
													avgClv !== null ? pnlClass(avgClv) : "text-muted-foreground"
												}`}
											>
												{avgClv !== null ? `${avgClv >= 0 ? "+" : ""}${(avgClv * 100).toFixed(2)}%` : "—"}
											</p>
											<p className="mt-2 text-xs text-muted-foreground">
												{avgClv !== null ? (
													<>
														判读：正 = 买在好价 · Beat Rate{" "}
														<span className={TABULAR_NUMS}>
															{clvBeatRate !== null ? `${(clvBeatRate * 100).toFixed(1)}%` : "—"}
														</span>{" "}
														· 唯一决策{" "}
														<span className={TABULAR_NUMS}>
															{clvN}/{metrics.settledN}
														</span>
														（<GlossaryTerm id="clv-basis">基准分层</GlossaryTerm>
														）。
													</>
												) : (
													<>
														判读：正 = 买在好价。当前切片无收盘快照记录（有效样本 0/{metrics.settledN}
														，收盘基准已三级分层 <GlossaryTerm id="clv-basis">基准分层</GlossaryTerm>
														）。
													</>
												)}
											</p>
										</div>
									</div>
								</section>

								<section aria-labelledby="history-chart-heading" className="mb-8">
									<h2 id="history-chart-heading" className="mb-3 text-sm font-medium">
										盈亏累计曲线
										<span className="ml-2 text-xs font-normal text-muted-foreground">
											按结算日（北京业务日）累计 · 虚线为 0 基准
										</span>
									</h2>
									<div className="rounded-lg border border-border bg-card p-4">
										{points.length < 2 ? (
											<p data-testid="history-chart-empty" className="text-sm text-muted-foreground">
												有结算的业务日不足 2 天（曲线按日桶），待数据积累。
											</p>
										) : (
											<ChartErrorBoundary
												label="盈亏累计曲线"
												className="h-64 w-full"
												resetKeys={[mode, rangeKey, points.length, points[0]?.label, points[points.length - 1]?.label]}
											>
												<CumulativeChart points={points} />
											</ChartErrorBoundary>
										)}
									</div>
								</section>

								<section aria-labelledby="history-detail-heading" data-testid="history-detail-section">
									<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
										<h2 id="history-detail-heading" className="text-sm font-medium">
											注明细 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{totalRows}</span>
											{historyQuery.isError ? (
												<span className="ml-2 text-xs font-normal text-warning">明细加载失败——聚合指标不受影响。</span>
											) : null}
										</h2>
										<button
											type="button"
											data-testid="detail-toggle"
											aria-expanded={detailOpen}
											aria-controls="history-detail"
											className="rounded-md border border-border px-3 py-1.5 text-sm transition-colors hover:bg-muted"
											onClick={() => setDetailOpen(!detailOpen)}
										>
											{detailOpen ? "收起明细" : "查看明细"}
										</button>
									</div>
									{detailOpen ? (
										<div data-testid="history-detail" id="history-detail">
											{pageRows.length === 0 ? (
												<p
													data-testid="history-detail-empty"
													className="rounded-lg border border-border p-4 text-sm text-muted-foreground"
												>
													当前筛选下无已结算注——放宽时间范围或
													<button
														type="button"
														className="ml-1 text-primary underline-offset-2 hover:underline"
														onClick={clearFilters}
													>
														清二级筛选
													</button>
													。
												</p>
											) : (
												<>
													<div
														ref={detailScrollRef}
														className={
															useDetailWindowing
																? "max-h-[520px] overflow-auto rounded-lg border border-border"
																: "overflow-x-auto rounded-lg border border-border"
														}
													>
														<Table data-density="compact">
															<TableHeader>
																<TableRow>
																	<TableHead>内容</TableHead>
																	<TableHead>联赛</TableHead>
																	<TableHead>注金</TableHead>
																	<TableHead>状态</TableHead>
																	<TableHead>盈亏</TableHead>
																	<TableHead>结算时点</TableHead>
																	<TableHead>下钻</TableHead>
																</TableRow>
															</TableHeader>
															<TableBody>
																{detailPadTop > 0 ? (
																	<tr>
																		<td colSpan={7} style={{ height: detailPadTop, padding: 0, border: 0 }} />
																	</tr>
																) : null}
																{detailRenderIndices.map((idx) => {
																	const bet = pageRows[idx];
																	if (!bet) return null;
																	const firstFid = bet.legs[0]?.fixture_id;
																	const comps = [
																		...new Set(
																			bet.legs.map((l) => l.competition).filter((c): c is string => Boolean(c)),
																		),
																	].join(" / ");
																	return (
																		<TableRow key={bet.id} data-testid="history-detail-row">
																			<TableCell className="whitespace-nowrap">{legText(bet)}</TableCell>
																			<TableCell className="whitespace-nowrap text-xs text-muted-foreground">
																				{comps || "—"}
																			</TableCell>
																			<TableCell className={`${TABULAR_NUMS} whitespace-nowrap`}>
																				{stakeText(bet)}
																			</TableCell>
																			<TableCell>
																				<StatusBadge status={bet.status} />
																			</TableCell>
																			<TableCell
																				className={`${TABULAR_NUMS} whitespace-nowrap ${pnlClass(bet.profit)}`}
																			>
																				{bet.profit === null
																					? "—"
																					: `${bet.profit >= 0 ? "+" : ""}${bet.profit.toFixed(2)}`}
																			</TableCell>
																			<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
																				{shortTime(bet.settled_at)}
																			</TableCell>
																			<TableCell className="whitespace-nowrap">
																				{firstFid !== undefined ? (
																					<Link
																						to="/fixtures/$id"
																						params={{ id: String(firstFid) }}
																						data-testid={`history-drilldown-${bet.id}`}
																						className="text-xs font-medium text-primary hover:underline"
																					>
																						单场复盘
																					</Link>
																				) : (
																					"—"
																				)}
																			</TableCell>
																		</TableRow>
																	);
																})}
																{detailPadBottom > 0 ? (
																	<tr>
																		<td colSpan={7} style={{ height: detailPadBottom, padding: 0, border: 0 }} />
																	</tr>
																) : null}
															</TableBody>
														</Table>
													</div>
													{totalPages > 1 ? (
														<div
															data-testid="history-pagination"
															className={`mt-3 flex items-center justify-between text-xs text-muted-foreground ${TABULAR_NUMS}`}
														>
															<span>
																第 {page + 1} / {totalPages} 页 · 共 {totalRows} 注（每页 {PAGE_SIZE} 条）
															</span>
															<div className="flex items-center gap-2">
																<button
																	type="button"
																	data-testid="history-page-prev"
																	disabled={page === 0}
																	onClick={() => setPage((p) => Math.max(0, p - 1))}
																	className="rounded border border-border px-2.5 py-1 text-foreground hover:bg-muted disabled:opacity-40"
																>
																	上一页
																</button>
																<button
																	type="button"
																	data-testid="history-page-next"
																	disabled={page + 1 >= totalPages}
																	onClick={() => setPage((p) => p + 1)}
																	className="rounded border border-border px-2.5 py-1 text-foreground hover:bg-muted disabled:opacity-40"
																>
																	下一页
																</button>
															</div>
														</div>
													) : null}
												</>
											)}
										</div>
									) : null}
								</section>
							</>
						)}
					</>
				) : null}
			</div>
		</PageFrame>
	);
}
