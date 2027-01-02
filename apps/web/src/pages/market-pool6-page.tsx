import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { PageFrame } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import {
	poolPeriodDetailQueryOptions,
	poolPeriodsQueryOptions,
	poolSyncStatusQueryOptions,
	runPoolSync,
} from "../features/pool";
import { invalidatePoolViews } from "../lib/query-keys";
import { pct, shortTime, TABULAR_NUMS } from "../lib/ui";

const MARKET = "htft6";

function formatPoolYuan(amount: number | null | undefined): string {
	if (typeof amount !== "number" || !Number.isFinite(amount)) {
		return "—";
	}
	if (amount >= 10_000) {
		return `¥${(amount / 10_000).toFixed(1)} 万`;
	}
	return `¥${amount.toFixed(0)}`;
}

interface HafuOptionLike {
	readonly code: string;
	readonly label: string;
	readonly prob?: number | null | undefined;
}

function HafuNineWaySummary({ selections }: { readonly selections: readonly HafuOptionLike[] | undefined }) {
	const list = selections ?? [];
	const priced = list.filter((s): s is HafuOptionLike & { readonly prob: number } => typeof s.prob === "number");
	if (priced.length === 0) {
		return <span className="text-xs text-muted-foreground">暂无模型概率</span>;
	}
	const top = [...priced].sort((a, b) => b.prob - a.prob)[0];
	return (
		<div className={`flex flex-wrap items-center gap-1 text-xs ${TABULAR_NUMS}`}>
			{top ? (
				<span className="rounded border border-border bg-muted px-1.5 py-0.5 font-medium text-foreground">
					首选 {top.label} {pct(top.prob, 1)}
				</span>
			) : null}
			{list.map((sel) => (
				<span
					key={sel.code}
					className="rounded border border-border bg-surface-1 px-1 py-0.5 text-[11px] text-muted-foreground"
				>
					{sel.label} {pct(sel.prob, 0)}
				</span>
			))}
		</div>
	);
}

export function MarketPool6Page({ embedded = false }: { embedded?: boolean } = {}) {
	const queryClient = useQueryClient();
	const periodsQuery = useQuery(
		poolPeriodsQueryOptions({
			marketCode: MARKET,
			limit: 50,
			summaryOnly: true,
		}),
	);
	const syncQuery = useQuery(poolSyncStatusQueryOptions());
	const syncMutation = useMutation({
		mutationFn: runPoolSync,
		onSuccess: () => invalidatePoolViews(queryClient),
	});

	const periods = periodsQuery.data ?? [];
	const defaultPeriod = periods.find((p) => p.status === "on_sale") ?? periods[0];
	const [selectedPeriod, setSelectedPeriod] = useState<string | null>(null);
	const activePeriod = selectedPeriod ?? defaultPeriod?.period_no;

	const detailQuery = useQuery(
		poolPeriodDetailQueryOptions({
			periodNo: activePeriod ?? "",
			marketCode: MARKET,
			enabled: activePeriod !== undefined,
		}),
	);

	const detail = detailQuery.data;
	const matches = detail?.matches ?? [];

	return (
		<PageFrame title="六场半全场 (98)" embedded={embedded}>
			<div className="space-y-4 pb-10" data-testid="market-pool6-page">
				<div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-1 px-3 py-2 text-xs">
					<p data-testid="pool6-caliber" className="text-muted-foreground">
						传统足彩六场半全场（玩法编号 98 · 6 场 × 半/全场 9 态，支持当期自动同步与赛程检视）。
					</p>
					<button
						type="button"
						disabled={syncMutation.isPending}
						onClick={() => syncMutation.mutate()}
						className="rounded border border-border bg-card px-2.5 py-1 font-medium text-foreground hover:bg-muted disabled:opacity-50"
					>
						{syncMutation.isPending ? "同步中…" : "同步官方期次"}
					</button>
				</div>

				{syncQuery.data?.last_run ? (
					<p className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
						最近同步：{shortTime(syncQuery.data.last_run.observed_at)} · 来源 {syncQuery.data.last_run.source}
					</p>
				) : null}

				{periodsQuery.isPending ? (
					<p className="text-xs text-muted-foreground">读取六场半全场期次…</p>
				) : periodsQuery.isError ? (
					<EmptyState
						variant="backend-unavailable"
						message="六场半全场期次读取失败。"
						action={{ label: "重试", onClick: () => void periodsQuery.refetch() }}
					/>
				) : periods.length === 0 ? (
					<EmptyState
						variant="no-data"
						message="暂无已同步的六场半全场（98）期次。"
						hint="可点击右上角「同步官方期次」拉取当期在售赛程。"
					/>
				) : (
					<>
						<div className="flex flex-wrap items-center gap-2 text-xs">
							<label className="flex items-center gap-1.5">
								<span className="text-muted-foreground">期次</span>
								<select
									data-testid="pool6-period-select"
									value={activePeriod ?? ""}
									onChange={(e) => setSelectedPeriod(e.target.value)}
									className="rounded border border-border bg-card px-2 py-1 text-xs text-foreground"
								>
									{periods.map((p) => (
										<option key={p.period_no} value={p.period_no}>
											第 {p.period_no} 期（{p.status === "on_sale" ? "在售" : p.status === "finished" ? "已完" : "未知"}
											）
										</option>
									))}
								</select>
							</label>
							{detail?.sales_deadline ? (
								<span className={`text-muted-foreground ${TABULAR_NUMS}`}>
									截止：{shortTime(detail.sales_deadline)}
								</span>
							) : null}
							{detail?.state || typeof detail?.effective_return_ratio === "number" ? (
								<div
									data-testid="pool6-state-summary"
									className={`flex flex-wrap items-center gap-2 text-muted-foreground ${TABULAR_NUMS}`}
								>
									<span className="rounded border border-border bg-surface-1 px-2 py-0.5 text-foreground">
										滚存 {formatPoolYuan(detail.state?.rollover_in)}
									</span>
									{typeof detail.state?.sales_amount === "number" && detail.state.sales_amount > 0 ? (
										<span className="rounded border border-border bg-surface-1 px-2 py-0.5">
											销量 {formatPoolYuan(detail.state.sales_amount)}
										</span>
									) : null}
									{typeof detail.effective_return_ratio === "number" ? (
										<span className="rounded border border-border bg-surface-1 px-2 py-0.5">
											有效返奖率 {pct(detail.effective_return_ratio, 1)}
										</span>
									) : null}
								</div>
							) : null}
						</div>

						{detailQuery.isPending ? (
							<p className="text-xs text-muted-foreground">加载对阵详情…</p>
						) : detailQuery.isError ? (
							<p className="text-xs text-destructive">期次详情加载失败。</p>
						) : matches.length === 0 ? (
							<p className="text-xs text-muted-foreground">该期次暂无场次明细。</p>
						) : (
							<div className="overflow-x-auto rounded-lg border border-border">
								<Table data-density="compact">
									<TableHeader>
										<TableRow>
											<TableHead>场序</TableHead>
											<TableHead>联赛</TableHead>
											<TableHead>对阵</TableHead>
											<TableHead>开赛时间</TableHead>
											<TableHead>半全场九态概率</TableHead>
										</TableRow>
									</TableHeader>
									<TableBody>
										{matches.map((match) => (
											<TableRow key={match.match_seq} data-testid="pool6-match-row">
												<TableCell className={TABULAR_NUMS}>{match.match_seq}</TableCell>
												<TableCell>{match.league ?? "—"}</TableCell>
												<TableCell className="font-medium">
													{match.home_team} vs {match.away_team}
												</TableCell>
												<TableCell className={`${TABULAR_NUMS} text-muted-foreground`}>
													{shortTime(match.kickoff_utc)}
												</TableCell>
												<TableCell data-testid="pool6-hafu-summary">
													<HafuNineWaySummary selections={match.selections} />
												</TableCell>
											</TableRow>
										))}
									</TableBody>
								</Table>
							</div>
						)}
					</>
				)}
			</div>
		</PageFrame>
	);
}
