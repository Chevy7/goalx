import type { ExecutionReceipt } from "../../api/types";
import { TABULAR_NUMS } from "../../lib/ui";

export function ExecutionSlippageCard({
	receipts,
	isPending,
	isError,
}: {
	receipts: readonly ExecutionReceipt[] | undefined;
	isPending: boolean;
	isError: boolean;
}) {
	if (isPending) {
		return (
			<div
				data-testid="execution-slippage-card"
				className="mb-6 rounded-lg border border-border bg-card px-4 py-3 text-xs text-muted-foreground"
			>
				读取实票回执滑点统计…
			</div>
		);
	}
	if (isError) {
		return (
			<div
				data-testid="execution-slippage-card"
				className="mb-6 rounded-lg border border-warning/40 bg-warning/10 px-4 py-3 text-xs text-foreground"
			>
				实票执行回执加载失败，暂不显示滑点损耗汇总。
			</div>
		);
	}
	const list = receipts ?? [];
	const purchased = list.filter((r) => r.outcome === "purchased");
	const aborted = list.filter((r) => r.outcome === "aborted_below_floor");
	const meanOddsSlip =
		purchased.length > 0 ? purchased.reduce((acc, r) => acc + r.slippage_odds, 0) / purchased.length : null;
	const evSamples = purchased
		.map((r) => r.slippage_ev_delta)
		.filter((v): v is number => typeof v === "number" && Number.isFinite(v));
	const meanEvSlip = evSamples.length > 0 ? evSamples.reduce((acc, v) => acc + v, 0) / evSamples.length : null;

	return (
		<section
			aria-label="实盘打票滑点与纪律弃单统计"
			data-testid="execution-slippage-card"
			className="mb-6 grid gap-3 rounded-lg border border-border bg-card p-4 text-xs sm:grid-cols-4"
		>
			<div>
				<p className="text-muted-foreground">实打回执笔数</p>
				<p className={`mt-1 text-lg font-semibold text-foreground ${TABULAR_NUMS}`} data-testid="slippage-purchased-n">
					{purchased.length}
				</p>
			</div>
			<div>
				<p className="text-muted-foreground">平均赔率滑点</p>
				<p
					className={`mt-1 font-mono text-lg font-semibold ${
						meanOddsSlip !== null && meanOddsSlip < 0 ? "text-warning" : "text-foreground"
					} ${TABULAR_NUMS}`}
					data-testid="slippage-mean-odds"
				>
					{meanOddsSlip === null ? "—" : `${meanOddsSlip >= 0 ? "+" : ""}${meanOddsSlip.toFixed(2)}`}
				</p>
			</div>
			<div>
				<p className="text-muted-foreground">平均 EV 滑点损耗</p>
				<p
					className={`mt-1 font-mono text-lg font-semibold ${
						meanEvSlip !== null && meanEvSlip < 0 ? "text-warning" : "text-foreground"
					} ${TABULAR_NUMS}`}
					data-testid="slippage-mean-ev"
				>
					{meanEvSlip === null ? "—" : `${meanEvSlip >= 0 ? "+" : ""}${(meanEvSlip * 100).toFixed(2)}%`}
				</p>
			</div>
			<div>
				<p className="text-muted-foreground">跌破红线纪律弃单</p>
				<p className={`mt-1 text-lg font-semibold text-foreground ${TABULAR_NUMS}`} data-testid="slippage-aborted-n">
					{aborted.length} 次
				</p>
			</div>
		</section>
	);
}
