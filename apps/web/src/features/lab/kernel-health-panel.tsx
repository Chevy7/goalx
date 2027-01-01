import type { PricingKernelHealth } from "../../api/types";
import { Badge } from "../../components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { TABULAR_NUMS } from "../../lib/ui";

function formatMetric(value: number | null | undefined, digits = 4): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	return value.toFixed(digits);
}

function formatExpiryCountdown(expiresAt: string | null | undefined, asOf: string): string {
	if (!expiresAt) return "未加载工件";
	const expMs = Date.parse(expiresAt);
	const nowMs = Date.parse(asOf);
	if (Number.isNaN(expMs) || Number.isNaN(nowMs)) return expiresAt.slice(0, 10);
	const hours = Math.round((expMs - nowMs) / 3_600_000);
	if (hours <= 0) return `已过期 (${expiresAt.slice(0, 10)})`;
	if (hours < 48) return `剩余 ${hours}h`;
	return `剩余 ${Math.floor(hours / 24)} 天`;
}

export function KernelHealthPanel({
	health,
	isPending,
	isError,
}: {
	health: PricingKernelHealth | undefined;
	isPending: boolean;
	isError: boolean;
}) {
	if (isPending) {
		return (
			<section
				data-testid="kernel-health-panel"
				className="mb-6 rounded-lg border border-border bg-card p-4 text-xs text-muted-foreground"
			>
				读取现役 PricingKernel (canonical) 四维体检面…
			</section>
		);
	}
	if (isError || !health) {
		return (
			<section
				data-testid="kernel-health-panel"
				className="mb-6 rounded-lg border border-warning/40 bg-warning/10 p-4 text-xs text-foreground"
			>
				PricingKernel (canonical) 体检面暂不可用，请检查服务端连接。
			</section>
		);
	}

	const coverage = health.interval_coverage;
	const clv = health.clv_distribution;
	const artifact = health.artifact_status;

	return (
		<section
			aria-labelledby="kernel-health-heading"
			data-testid="kernel-health-panel"
			className="mb-6 space-y-4 rounded-lg border border-border bg-card p-4"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div>
					<h2 id="kernel-health-heading" className="text-sm font-medium text-foreground">
						PricingKernel (canonical) 四维体检面
					</h2>
					<p className="text-xs text-muted-foreground">
						五玩法折外可靠性校准与 ECE · EV_lower 保守区间覆盖率 · 相对尖锐收盘 CLV 分布 · 校准工件到期状态
					</p>
				</div>
				<Badge variant="outline" className="text-foreground">
					track={health.track}
				</Badge>
			</div>

			<div className="grid gap-3 md:grid-cols-3">
				<div data-testid="kernel-health-coverage" className="rounded-md border border-border bg-surface-1 p-3 text-xs">
					<p className="text-muted-foreground">EV_lower 保守区间覆盖率</p>
					<p className={`mt-1 text-lg font-semibold text-foreground ${TABULAR_NUMS}`}>
						{coverage.empirical_coverage != null
							? `${(coverage.empirical_coverage * 100).toFixed(1)}%`
							: coverage.status === "accumulating"
								? "积累中"
								: "观测中"}
					</p>
					<p className={`mt-1 text-muted-foreground ${TABULAR_NUMS}`}>
						目标 {(coverage.nominal_coverage * 100).toFixed(0)}% · 样本 {coverage.sample_size}
					</p>
				</div>

				<div data-testid="kernel-health-clv" className="rounded-md border border-border bg-surface-1 p-3 text-xs">
					<p className="text-muted-foreground">相对尖锐收盘 CLV 分布</p>
					<p className={`mt-1 font-mono text-lg font-semibold text-foreground ${TABULAR_NUMS}`}>
						{clv.mean_clv != null ? `${clv.mean_clv >= 0 ? "+" : ""}${(clv.mean_clv * 100).toFixed(2)}%` : "—"}
					</p>
					<p className={`mt-1 text-muted-foreground ${TABULAR_NUMS}`}>
						n={clv.sample_size} · 正率 {clv.beat_rate != null ? `${(clv.beat_rate * 100).toFixed(1)}%` : "—"} · 中位{" "}
						{clv.median_clv != null ? `${(clv.median_clv * 100).toFixed(2)}%` : "—"}
					</p>
				</div>

				<div data-testid="kernel-health-artifact" className="rounded-md border border-border bg-surface-1 p-3 text-xs">
					<div className="flex items-center justify-between gap-2">
						<p className="text-muted-foreground">CalibrationArtifact 工件</p>
						<Badge variant="outline" className="text-foreground">
							{artifact.status}
						</Badge>
					</div>
					<p className="mt-1 truncate font-mono text-sm font-semibold text-foreground">
						{artifact.artifact_version ?? "未签发"}
					</p>
					<p className={`mt-1 text-muted-foreground ${TABULAR_NUMS}`}>
						到期：{formatExpiryCountdown(artifact.expires_at, health.as_of)}
					</p>
				</div>
			</div>

			<div data-testid="kernel-health-markets" className="overflow-x-auto rounded-md border border-border">
				<Table data-density="compact">
					<TableHeader>
						<TableRow>
							<TableHead>玩法</TableHead>
							<TableHead className="text-right">样本数</TableHead>
							<TableHead className="text-right">ECE</TableHead>
							<TableHead className="text-right">RPS / Brier</TableHead>
							<TableHead className="text-right">LogLoss</TableHead>
							<TableHead className="text-right">分桶数</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{health.markets.map((mkt) => (
							<TableRow key={mkt.market} data-testid={`kernel-market-row-${mkt.market}`}>
								<TableCell className="font-mono font-medium uppercase">{mkt.market}</TableCell>
								<TableCell className={`text-right ${TABULAR_NUMS}`}>{mkt.sample_size}</TableCell>
								<TableCell className={`text-right font-mono ${TABULAR_NUMS}`}>{formatMetric(mkt.ece, 4)}</TableCell>
								<TableCell className={`text-right font-mono ${TABULAR_NUMS}`}>
									{formatMetric(mkt.rps_or_brier, 4)}
								</TableCell>
								<TableCell className={`text-right font-mono ${TABULAR_NUMS}`}>{formatMetric(mkt.logloss, 4)}</TableCell>
								<TableCell className={`text-right ${TABULAR_NUMS}`}>{mkt.calibration_bins?.length ?? 0}</TableCell>
							</TableRow>
						))}
					</TableBody>
				</Table>
			</div>
		</section>
	);
}
