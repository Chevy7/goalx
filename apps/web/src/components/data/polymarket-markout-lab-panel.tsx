import { TABULAR_NUMS } from "../../lib/ui";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../ui/table";

export interface MarkoutModeSummaryInput {
	mode: string;
	fill_count: number;
	sniped_fills: number;
	turnover_usdc: number;
	mean_markout_10s?: number | null | undefined;
	cumulative_markout_10s_usdc: number;
	mean_markout_60s?: number | null | undefined;
	cumulative_markout_60s_usdc: number;
	mean_markout_close?: number | null | undefined;
	cumulative_markout_close_usdc: number;
}

export interface MarkoutFillInput {
	mode: string;
	market_id: string;
	side: string;
	filled_at: string;
	fill_price: number;
	size_usdc: number;
	fee_cost: number;
	markout_10s?: number | null | undefined;
	markout_60s?: number | null | undefined;
	markout_close?: number | null | undefined;
	sniped: boolean;
	trigger_reason: string;
	trade_id?: string | null | undefined;
}

export interface PolymarketMarkoutLabInput {
	status: string;
	market_id?: string | null | undefined;
	as_of: string;
	cancel_latency_seconds: number;
	reaction_delay_seconds: number;
	recorded_frame_count?: number | undefined;
	recorded_trade_count?: number | undefined;
	maker: MarkoutModeSummaryInput;
	taker: MarkoutModeSummaryInput;
	auto_pull_counts?: Readonly<Record<string, number>> | undefined;
	fills?: readonly MarkoutFillInput[] | undefined;
	note?: string | undefined;
}

function fmtSignedEdge(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const pp = value * 100;
	return `${pp >= 0 ? "+" : ""}${pp.toFixed(2)}pp`;
}

function fmtSignedUsdc(value: number): string {
	if (!Number.isFinite(value)) return "—";
	return `${value >= 0 ? "+" : ""}$${value.toFixed(2)}`;
}

/**
 * Pure presentational dual-mode Maker vs Taker causal Markout lab panel (Ex-E10).
 * Zero React Query, zero signing/wallet/write controls.
 */
export function PolymarketMarkoutLabPanel({
	report,
	isPending = false,
	isError = false,
}: {
	report: PolymarketMarkoutLabInput | null | undefined;
	isPending?: boolean | undefined;
	isError?: boolean | undefined;
}) {
	if (isError) {
		return (
			<p
				data-testid="markout-lab-error"
				className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive"
			>
				Polymarket Maker/Taker Markout 回放实验室加载失败。
			</p>
		);
	}
	if (isPending || !report) {
		return (
			<p
				data-testid="markout-lab-loading"
				className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground"
			>
				正在加载 Maker / Taker 因果回放磁带…
			</p>
		);
	}

	const lineupPulls = report.auto_pull_counts?.["lineup_window_auto_pull"] ?? 0;
	const velocityPulls = report.auto_pull_counts?.["sharp_velocity_auto_pull"] ?? 0;
	const fills = report.fills ?? [];

	return (
		<section
			aria-labelledby="markout-lab-heading"
			data-testid="polymarket-markout-lab-panel"
			className="space-y-3 rounded-lg border border-border bg-card p-4"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<h3 id="markout-lab-heading" className="text-sm font-medium text-foreground">
					Maker 防狙击撤单 vs Taker 滞后吃单 Markout 实验室（只读）
				</h3>
				<div className={`flex flex-wrap gap-2 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
					<span>撤单延迟 {report.cancel_latency_seconds.toFixed(1)}s</span>
					<span>吃单延迟 {report.reaction_delay_seconds.toFixed(1)}s</span>
					<span>首发窗撤单 {lineupPulls} 次</span>
					<span>急跌撤单 {velocityPulls} 次</span>
				</div>
			</div>

			{report.status === "insufficient_tape" ? (
				<div
					data-testid="markout-lab-insufficient"
					className="rounded-md border border-dashed border-border bg-surface-1 p-3 text-xs text-muted-foreground"
				>
					<p>{report.note || "尚无足够录制磁带执行因果 Markout 回放。"}</p>
					<p className={`mt-1 text-[11px] ${TABULAR_NUMS}`}>
						已录制 L2 帧：{report.recorded_frame_count ?? 0} · 逐笔成交：{report.recorded_trade_count ?? 0}
						（零密钥只读，绝不造假成交）
					</p>
				</div>
			) : (
				<>
					<Table>
						<TableHeader>
							<TableRow>
								<TableHead>执行模式</TableHead>
								<TableHead>成交笔数</TableHead>
								<TableHead>被狙笔数</TableHead>
								<TableHead>周转 (USDC)</TableHead>
								<TableHead>+10s Markout</TableHead>
								<TableHead>+60s Markout</TableHead>
								<TableHead>收盘 Markout</TableHead>
							</TableRow>
						</TableHeader>
						<TableBody>
							{[report.maker, report.taker].map((row) => (
								<TableRow key={row.mode} data-testid={`markout-summary-${row.mode}`}>
									<TableCell className="font-medium">
										{row.mode === "maker" ? "Maker 被动挂单" : "Taker 滞后吃单"}
									</TableCell>
									<TableCell className={TABULAR_NUMS}>{row.fill_count}</TableCell>
									<TableCell className={TABULAR_NUMS}>{row.sniped_fills}</TableCell>
									<TableCell className={TABULAR_NUMS}>${row.turnover_usdc.toFixed(0)}</TableCell>
									<TableCell className={TABULAR_NUMS}>
										{fmtSignedEdge(row.mean_markout_10s)} ({fmtSignedUsdc(row.cumulative_markout_10s_usdc)})
									</TableCell>
									<TableCell className={TABULAR_NUMS}>
										{fmtSignedEdge(row.mean_markout_60s)} ({fmtSignedUsdc(row.cumulative_markout_60s_usdc)})
									</TableCell>
									<TableCell className={TABULAR_NUMS}>
										{fmtSignedEdge(row.mean_markout_close)} ({fmtSignedUsdc(row.cumulative_markout_close_usdc)})
									</TableCell>
								</TableRow>
							))}
						</TableBody>
					</Table>

					{fills.length > 0 ? (
						<div className="max-h-56 overflow-y-auto rounded border border-border">
							<Table>
								<TableHeader>
									<TableRow>
										<TableHead>模式</TableHead>
										<TableHead>方向</TableHead>
										<TableHead>成交价</TableHead>
										<TableHead>规模</TableHead>
										<TableHead>+60s</TableHead>
										<TableHead>原因</TableHead>
									</TableRow>
								</TableHeader>
								<TableBody>
									{fills.slice(0, 50).map((fill) => (
										<TableRow
											key={`${fill.mode}-${fill.side}-${fill.trade_id ?? fill.filled_at}-${fill.fill_price}-${fill.trigger_reason}`}
											data-testid={fill.sniped ? "markout-fill-sniped" : "markout-fill-row"}
										>
											<TableCell>{fill.mode}</TableCell>
											<TableCell>{fill.side}</TableCell>
											<TableCell className={TABULAR_NUMS}>{fill.fill_price.toFixed(3)}</TableCell>
											<TableCell className={TABULAR_NUMS}>${fill.size_usdc.toFixed(0)}</TableCell>
											<TableCell className={TABULAR_NUMS}>{fmtSignedEdge(fill.markout_60s)}</TableCell>
											<TableCell>
												{fill.sniped ? (
													<span className="rounded border border-destructive/40 bg-destructive/10 px-1.5 py-0.5 text-[10px] font-medium text-destructive">
														延迟窗被狙
													</span>
												) : (
													<span className="text-[11px] text-muted-foreground">{fill.trigger_reason}</span>
												)}
											</TableCell>
										</TableRow>
									))}
								</TableBody>
							</Table>
						</div>
					) : null}
				</>
			)}
		</section>
	);
}
