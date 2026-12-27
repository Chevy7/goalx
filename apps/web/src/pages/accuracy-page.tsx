import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { type AccuracyReport, fetchAccuracyReport } from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { LabCalibrationCharts } from "../components/charts/lab-calibration-charts";
import type { CalibrationBinInput, ForestSliceInput } from "../components/charts/lab-charts-option";
import { EmptyState } from "../components/empty-state";
import { StatusToast } from "../components/status-toast";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { accuracyKey } from "../lib/query-keys";
import { TABULAR_NUMS } from "../lib/ui";

/**
 * auto-paper 票 02 / WC-08：前瞻准确率页 `/accuracy`（交互式切片 + 明确方向指示）。
 */

const VERDICT_MIN_N = 1800;

const MARKET_LABELS: Record<string, string> = {
	had: "胜平负（RPS）",
	hhad: "让球胜平负（RPS，仅整数线）",
	ttg: "总进球（Brier/log-loss）",
	crs: "比分（Brier/log-loss）",
	hafu: "半全场（Brier/log-loss）",
};

const pct4 = (value: number | null | undefined): string => (value == null ? "—" : value.toFixed(4));

const diffText = (diff: number | null, se: number | null): string =>
	diff == null ? "—" : `${diff >= 0 ? "+" : ""}${diff.toFixed(4)}${se == null ? "" : ` ±${(2 * se).toFixed(4)}`}`;

function DiffDirectionCell({ diff, se }: { diff: number | null; se: number | null }) {
	if (diff == null) {
		return <span className="text-muted-foreground">—</span>;
	}
	const significant = se != null && se > 0 ? Math.abs(diff) > 2 * se : diff !== 0;
	const badge = !significant
		? { label: "— 未达显著", cls: "text-muted-foreground" }
		: diff < 0
			? { label: "▼ 更优", cls: "text-info font-medium" }
			: { label: "▲ 更差", cls: "text-warning font-medium" };
	return (
		<div className="space-y-0.5">
			<div className={TABULAR_NUMS}>{diffText(diff, se)}</div>
			<div className={`text-[11px] ${badge.cls}`}>{badge.label}</div>
		</div>
	);
}

export function AccuracyPage({ embedded = false }: { embedded?: boolean } = {}) {
	const reportQuery = useQuery({ queryKey: accuracyKey, queryFn: fetchAccuracyReport });

	return (
		<PageFrame title="准确率" embedded={embedded}>
			{reportQuery.isPending ? (
				<div data-testid="accuracy-loading" className="h-24 max-w-2xl animate-pulse rounded bg-muted" />
			) : null}
			{reportQuery.isError ? (
				<EmptyState
					variant="backend-unavailable"
					message="连不上后端，准确率报告读取失败。"
					hint="请检查本地工作台服务连接后重试。"
					action={{ label: "重试", onClick: () => void reportQuery.refetch() }}
				/>
			) : null}
			{reportQuery.data ? <ReportBody report={reportQuery.data} /> : null}
		</PageFrame>
	);
}

function ReportBody({ report }: { report: AccuracyReport }) {
	const [monthFilter, setMonthFilter] = useState<string>("all");
	const [marketFilter, setMarketFilter] = useState<string>("all");
	const [competitionFilter, setCompetitionFilter] = useState<string>("__all__");

	const allRows = useMemo(() => report.months.flatMap((block) => block.rows), [report.months]);
	const monthOptions = useMemo(() => report.months.map((b) => b.coverage.month), [report.months]);
	const marketOptions = useMemo(() => Array.from(new Set(allRows.map((r) => r.market))), [allRows]);
	const competitionOptions = useMemo(
		() => Array.from(new Set(allRows.map((r) => r.competition).filter((c): c is string => c != null))),
		[allRows],
	);

	const matchesRow = (row: AccuracyReport["months"][number]["rows"][number]) => {
		if (monthFilter !== "all" && row.month !== monthFilter) return false;
		if (marketFilter !== "all" && row.market !== marketFilter) return false;
		if (competitionFilter === "__overall__" && row.competition !== null) return false;
		if (competitionFilter !== "__all__" && competitionFilter !== "__overall__" && row.competition !== competitionFilter)
			return false;
		return true;
	};

	const filteredRows = allRows.filter(matchesRow);
	const calRow =
		(marketFilter !== "all" || competitionFilter !== "__all__"
			? filteredRows.find((r) => r.calibration.length > 0)
			: filteredRows.find((r) => r.market === "had" && r.competition == null && r.calibration.length > 0)) ??
		filteredRows.find((r) => r.calibration.length > 0) ??
		null;

	const bins: CalibrationBinInput[] = calRow
		? calRow.calibration.map((bin) => ({ mean_conf: bin.mean_conf, hit_rate: bin.hit_rate }))
		: [];
	const calibrationLabel = calRow ? `${calRow.month} ${calRow.competition ?? "总体"} ${calRow.market}` : undefined;
	const slices: ForestSliceInput[] = filteredRows
		.filter((row) => row.diff_eu !== null || row.diff_jc !== null)
		.slice(0, 12)
		.map((row) => {
			const useEu = row.diff_eu !== null;
			return {
				label: `${row.month} ${row.competition ?? "总体"} ${row.market} [${useEu ? "欧" : "JC"}]`,
				diff: useEu ? row.diff_eu : row.diff_jc,
				se: useEu ? row.diff_eu_se : row.diff_jc_se,
				verdict_ready: row.verdict_ready,
				n: row.n,
			};
		});

	const filteredBlocks = report.months
		.filter((block) => monthFilter === "all" || block.coverage.month === monthFilter)
		.map((block) => ({
			coverage: block.coverage,
			rows: block.rows.filter(matchesRow),
		}))
		.filter((block) => block.rows.length > 0);

	return (
		<div className="space-y-6" data-testid="accuracy">
			<StatusToast testid="accuracy-reading-rule">{report.reading_rule}</StatusToast>
			{report.months.length > 0 ? (
				<>
					<div
						data-testid="accuracy-slice-controls"
						className="flex flex-wrap items-end gap-3 rounded-lg border border-border bg-card p-3 text-xs"
					>
						<label className="space-y-1">
							<span className="text-muted-foreground">时间窗 / 单月</span>
							<select
								data-testid="accuracy-filter-month"
								value={monthFilter}
								onChange={(e) => setMonthFilter(e.target.value)}
								className="block rounded-md border border-input bg-background px-2.5 py-1.5 text-xs text-foreground"
							>
								<option value="all">全部期次</option>
								{monthOptions.map((m) => (
									<option key={m} value={m}>
										{m}
									</option>
								))}
							</select>
						</label>
						<label className="space-y-1">
							<span className="text-muted-foreground">玩法</span>
							<select
								data-testid="accuracy-filter-market"
								value={marketFilter}
								onChange={(e) => setMarketFilter(e.target.value)}
								className="block rounded-md border border-input bg-background px-2.5 py-1.5 text-xs text-foreground"
							>
								<option value="all">全部玩法</option>
								{marketOptions.map((mkt) => (
									<option key={mkt} value={mkt}>
										{MARKET_LABELS[mkt] ?? mkt}
									</option>
								))}
							</select>
						</label>
						<label className="space-y-1">
							<span className="text-muted-foreground">赛事切片</span>
							<select
								data-testid="accuracy-filter-competition"
								value={competitionFilter}
								onChange={(e) => setCompetitionFilter(e.target.value)}
								className="block rounded-md border border-input bg-background px-2.5 py-1.5 text-xs text-foreground"
							>
								<option value="__all__">全部切片（总体 + 分联赛）</option>
								<option value="__overall__">仅总体（跨联赛汇总）</option>
								{competitionOptions.map((comp) => (
									<option key={comp} value={comp}>
										{comp}
									</option>
								))}
							</select>
						</label>
						<p data-testid="accuracy-direction-legend" className="ml-auto text-xs text-muted-foreground">
							注：误差损失差（模型 − 基准）<strong>负值代表优于基准</strong>（▼ 更优 / ▲ 更差 / — 未达显著）
						</p>
					</div>

					<LabCalibrationCharts bins={bins} slices={slices} {...(calibrationLabel ? { calibrationLabel } : {})} />
				</>
			) : null}
			{report.months.length === 0 ? (
				<EmptyState
					variant="no-data"
					message="尚无评分行——赛果落定后夜班结果链自动评分。"
					hint="首个月块在第一轮赛果同步落定后自动生成。"
				/>
			) : filteredBlocks.length === 0 ? (
				<p className="rounded-md border border-dashed border-border p-4 text-xs text-muted-foreground">
					当前筛选组合下暂无匹配切片，请放宽期次、玩法或赛事条件。
				</p>
			) : null}
			{filteredBlocks.map((block) => (
				<MonthSection key={block.coverage.month} block={block} />
			))}
		</div>
	);
}

function MonthSection({ block }: { block: AccuracyReport["months"][number] }) {
	const coverage = block.coverage;
	return (
		<section aria-labelledby={`accuracy-${coverage.month}`} data-testid={`accuracy-month-${coverage.month}`}>
			<h2 id={`accuracy-${coverage.month}`} className="mb-2 text-sm font-medium">
				{coverage.month} 期次{" "}
				<span className="text-xs font-normal text-muted-foreground">
					覆盖 {coverage.covered}/{coverage.total}（未覆盖：非FD联赛 {coverage.not_fd_league} · 无模型{" "}
					{coverage.no_model} · 无映射 {coverage.no_mapping} · 未知 {coverage.unknown}）
				</span>
			</h2>
			<Table>
				<TableHeader>
					<TableRow>
						<TableHead>玩法</TableHead>
						<TableHead>联赛</TableHead>
						<TableHead>n</TableHead>
						<TableHead>排除</TableHead>
						<TableHead>模型</TableHead>
						<TableHead>log-loss</TableHead>
						<TableHead>JC 基准</TableHead>
						<TableHead>欧赔基准</TableHead>
						<TableHead>差值 模型−JC（负=优）</TableHead>
						<TableHead>差值 模型−欧（负=优）</TableHead>
						<TableHead>定论门槛</TableHead>
						<TableHead>校准（箱:命中/置信）</TableHead>
					</TableRow>
				</TableHeader>
				<TableBody>
					{block.rows.map((row) => (
						<TableRow
							key={`${row.month}-${row.market}-${row.competition ?? "总体"}`}
							className={row.competition == null ? "font-medium" : undefined}
						>
							<TableCell>{MARKET_LABELS[row.market] ?? row.market}</TableCell>
							<TableCell>{row.competition ?? "总体"}</TableCell>
							<TableCell className={TABULAR_NUMS}>{String(row.n)}</TableCell>
							<TableCell className={TABULAR_NUMS}>{row.skipped === 0 ? "—" : String(row.skipped)}</TableCell>
							<TableCell className={TABULAR_NUMS}>{pct4(row.model_metric)}</TableCell>
							<TableCell className={TABULAR_NUMS}>{pct4(row.model_logloss)}</TableCell>
							<TableCell className={TABULAR_NUMS}>{pct4(row.jc_baseline)}</TableCell>
							<TableCell className={TABULAR_NUMS}>{pct4(row.eu_baseline)}</TableCell>
							<TableCell>
								<DiffDirectionCell diff={row.diff_jc} se={row.diff_jc_se} />
							</TableCell>
							<TableCell>
								<DiffDirectionCell diff={row.diff_eu} se={row.diff_eu_se} />
							</TableCell>
							<TableCell>
								{row.verdict_ready ? (
									<span className="rounded bg-warning/10 px-1">达标</span>
								) : (
									<span className="text-xs text-muted-foreground">
										{row.cum_n_baseline}/{VERDICT_MIN_N}
									</span>
								)}
							</TableCell>
							<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
								{row.calibration.length === 0
									? "—"
									: row.calibration
											.map(
												(bin) =>
													`${bin.bin_index}:${(bin.hit_rate * 100).toFixed(0)}%/${(bin.mean_conf * 100).toFixed(0)}%`,
											)
											.join(" ")}
							</TableCell>
						</TableRow>
					))}
				</TableBody>
			</Table>
		</section>
	);
}
