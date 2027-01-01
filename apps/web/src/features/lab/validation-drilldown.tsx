import type { BacktestRun, StrategyLifecycleItem, ValidationProgress } from "../../api/types";
import { GlossaryTerm } from "../../components/glossary-term";
import { Badge } from "../../components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { formatBeijingTimestamp, pnlClass, signedCny, TABULAR_NUMS } from "../../lib/ui";
import { asNumber, formatPct, formatSignedPct, type MetricRow } from "./validation-metrics";

function MetricRowList({ rows, testid }: { rows: MetricRow[]; testid: string }) {
	if (rows.length === 0) {
		return (
			<p data-testid={testid} className="text-sm text-muted-foreground">
				本组暂无可呈现指标。
			</p>
		);
	}
	return (
		<ul className="space-y-2.5" data-testid={testid}>
			{rows.map((row) => (
				<li key={row.id} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5">
					<span className="text-sm">
						{row.term ? <GlossaryTerm id={row.term}>{row.label}</GlossaryTerm> : row.label}
					</span>
					<span className={`text-sm font-medium ${TABULAR_NUMS}`}>{row.value}</span>
					{row.hint ? <span className="w-full text-xs text-muted-foreground">{row.hint}</span> : null}
				</li>
			))}
		</ul>
	);
}

export function StrategyLifecycleComparisonTable({ strategies }: { strategies: readonly StrategyLifecycleItem[] }) {
	if (strategies.length === 0) return null;
	return (
		<section
			aria-labelledby="strategy-lifecycle-table-heading"
			data-testid="strategy-lifecycle-table"
			className="mt-3 rounded-lg border border-border bg-card p-3"
		>
			<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
				<h3 id="strategy-lifecycle-table-heading" className="text-xs font-medium text-foreground">
					多策略版本生命周期对比账（按 strategy_version 隔离统计）
				</h3>
				<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{strategies.length} 个注册版本</span>
			</div>
			<div className="overflow-x-auto">
				<Table data-density="compact">
					<TableHeader>
						<TableRow>
							<TableHead>版本标签</TableHead>
							<TableHead>当前梯级</TableHead>
							<TableHead>三元组 (估计器 / 校准 / 参数)</TableHead>
							<TableHead className="text-right">已结 / 总注</TableHead>
							<TableHead className="text-right">已结盈亏</TableHead>
							<TableHead className="text-right">平均 CLV</TableHead>
							<TableHead>最近审计记录</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{strategies.map((item) => (
							<TableRow key={item.version_id} data-testid={`strategy-row-${item.label}`}>
								<TableCell className="font-medium">{item.label}</TableCell>
								<TableCell>
									<Badge variant="outline">{item.state}</Badge>
								</TableCell>
								<TableCell className="font-mono text-xs text-muted-foreground">
									{item.estimator_version} / {item.calibration_version} / {item.params_version}
								</TableCell>
								<TableCell className={`text-right ${TABULAR_NUMS}`}>
									{item.settled_n} / {item.bets_n}
								</TableCell>
								<TableCell className={`text-right ${TABULAR_NUMS} ${pnlClass(item.profit_settled)}`}>
									{signedCny(item.profit_settled)}
								</TableCell>
								<TableCell className={`text-right ${TABULAR_NUMS}`}>
									{item.mean_clv != null ? `${formatSignedPct(item.mean_clv)} (n=${item.clv_n})` : "—"}
								</TableCell>
								<TableCell className="text-xs text-muted-foreground">
									{item.last_actor} · {formatBeijingTimestamp(item.last_transition_at)} · {item.last_reason}
								</TableCell>
							</TableRow>
						))}
					</TableBody>
				</Table>
			</div>
		</section>
	);
}

export function ValidationDrilldown({
	data,
	clvRows,
	forwardRows,
	runsError,
	backtestRuns,
}: {
	data: ValidationProgress;
	clvRows: MetricRow[];
	forwardRows: MetricRow[];
	runsError: boolean;
	backtestRuns: BacktestRun[];
}) {
	return (
		<details data-testid="validation-drilldown" className="rounded-lg border border-border px-4 py-3">
			<summary className="cursor-pointer text-sm font-medium">下钻：CLV 明细 · 前瞻评分 · 样本约束 · 回测 run</summary>
			<div className="mt-4 space-y-6 pb-2">
				<section aria-labelledby="validation-clv-heading">
					<h3 id="validation-clv-heading" className="mb-2 text-sm font-medium">
						CLV 明细（单关 / 2串1 × 纸面 / 真金 分开报告）
					</h3>
					<div className="rounded-lg border border-border p-4">
						<MetricRowList rows={clvRows} testid="clv-rows" />
					</div>
				</section>

				<section aria-labelledby="validation-forward-heading">
					<h3 id="validation-forward-heading" className="mb-2 text-sm font-medium">
						前瞻评分明细（纳入规则 · 覆盖四态 · 分组 skill）
					</h3>
					<div className="rounded-lg border border-border p-4">
						<MetricRowList rows={forwardRows} testid="forward-rows" />
					</div>
				</section>

				<section aria-labelledby="validation-sample-heading" data-testid="sample-constraints">
					<h3 id="validation-sample-heading" className="mb-2 text-sm font-medium">
						样本约束（唯一注为验证分母；纸面/真金分开）
					</h3>
					<div className="overflow-x-auto rounded-lg border border-border">
						<Table data-density="compact">
							<TableHeader>
								<TableRow>
									<TableHead>模式</TableHead>
									<TableHead>注</TableHead>
									<TableHead>唯一注</TableHead>
									<TableHead>腿</TableHead>
									<TableHead>场次</TableHead>
									<TableHead>注金</TableHead>
									<TableHead>盈亏</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{(
									[
										["paper", data.paper],
										["live", data.live],
									] as const
								).map(([mode, counts]) => (
									<TableRow key={mode} data-testid={`sample-${mode}`}>
										<TableCell>{mode === "paper" ? "纸面" : "真金"}</TableCell>
										<TableCell className={TABULAR_NUMS}>{counts.bets}</TableCell>
										<TableCell className={TABULAR_NUMS}>{counts.unique_bets}</TableCell>
										<TableCell className={TABULAR_NUMS}>{counts.legs}</TableCell>
										<TableCell className={TABULAR_NUMS}>{counts.fixtures}</TableCell>
										<TableCell className={TABULAR_NUMS}>{counts.staked.toFixed(2)}</TableCell>
										<TableCell className={TABULAR_NUMS}>{counts.profit.toFixed(2)}</TableCell>
									</TableRow>
								))}
							</TableBody>
						</Table>
					</div>
					<p className="mt-2 text-xs text-muted-foreground">
						另有 {data.unpurchased_open} 条未购买在途建议（不计入分母）；200 注门槛的唯一分母是唯一注，腿数不凑。
					</p>
				</section>

				<section aria-labelledby="validation-caliber-heading">
					<h3 id="validation-caliber-heading" className="mb-2 text-sm font-medium">
						条件口径说明
					</h3>
					<div className="rounded-lg border border-border p-4 text-xs text-muted-foreground">
						<p>
							三条件 = CLV beat（≥60% @ ≥200 唯一注）、前瞻对市场 skill（≥0，≥30
							场）、复核无系统性错误；整赛季窗口覆盖独立验收。
							判定与目标值由服务端（evaluation/validation）给出，前端不自行判达标。
						</p>
						<p className="mt-2">
							回测指标（RPS / skill / DM）仅供诊断——回测可过拟合，口径上不算通过线；前瞻纳入规则见词条
							<GlossaryTerm id="forward-inclusion">"前瞻纳入"</GlossaryTerm>。术语与数字实例见词典页。
						</p>
					</div>
				</section>

				<section aria-labelledby="validation-runs-heading">
					<h3 id="validation-runs-heading" className="mb-2 text-sm font-medium">
						回测 run（新 → 旧；诊断用，不算通过线）
					</h3>
					{runsError ? (
						<p data-testid="runs-error" className="text-sm text-muted-foreground">
							回测 run 列表加载失败。
						</p>
					) : backtestRuns.length === 0 ? (
						<p className="text-sm text-muted-foreground">暂无回测 run。</p>
					) : (
						<div className="overflow-x-auto rounded-lg border border-border">
							<Table data-density="compact">
								<TableHeader>
									<TableRow>
										<TableHead>ID</TableHead>
										<TableHead>标签</TableHead>
										<TableHead>状态</TableHead>
										<TableHead>场数</TableHead>
										<TableHead>注数</TableHead>
										<TableHead>ROI(注金加权)</TableHead>
									</TableRow>
								</TableHeader>
								<TableBody>
									{backtestRuns.map((run) => (
										<TableRow key={run.id} data-testid="backtest-run-row">
											<TableCell className={TABULAR_NUMS}>{run.id}</TableCell>
											<TableCell>{run.label}</TableCell>
											<TableCell>{run.status}</TableCell>
											<TableCell className={TABULAR_NUMS}>{asNumber(run.summary?.["predictions"]) ?? "—"}</TableCell>
											<TableCell className={TABULAR_NUMS}>{asNumber(run.summary?.["bets"]) ?? "—"}</TableCell>
											<TableCell className={TABULAR_NUMS}>
												{formatPct(asNumber(run.summary?.["roi_stake_weighted"] ?? run.summary?.["roi"]))}
											</TableCell>
										</TableRow>
									))}
								</TableBody>
							</Table>
						</div>
					)}
				</section>
			</div>
		</details>
	);
}
