import { useVirtualizer } from "@tanstack/react-virtual";
import { useRef } from "react";
import type { Bet, Slip } from "../../api/types";
import { StatusBadge } from "../../components/status-badge";
import { Badge } from "../../components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { legText, pnlClass, shortTime, stakeText, TABULAR_NUMS } from "../../lib/ui";
import { observeVirtualRect } from "../../lib/virtual-table";

const FORWARD_LABELS: Record<string, string> = {
	included: "前瞻纳入",
	excluded_unlocked: "未锁定, 排除",
	excluded_post_kickoff: "锁定晚于开赛, 排除",
	excluded_price_source: "价格未验证, 排除",
	live_separate: "live 单独分组",
	missing_closing: "缺 closing",
	unknown: "资格未知",
};

const PRICE_SOURCE_LABELS: Record<string, string> = {
	system_paper: "系统纸面",
	live_backfill: "真实回录",
	manual_research: "手工假设",
};

function PriceSourceBadge({ source }: { source: string | null | undefined }) {
	if (source === null || source === undefined) return null;
	return (
		<Badge variant="outline" className="ml-1 text-muted-foreground" data-testid={`price-source-${source}`}>
			{PRICE_SOURCE_LABELS[source] ?? source}
		</Badge>
	);
}

export function ModeBadge({ mode }: { mode: string }) {
	return mode === "live" ? (
		<Badge className="bg-profit/10 text-foreground" data-testid="mode-live">
			真金
		</Badge>
	) : (
		<Badge variant="outline" className="text-muted-foreground" data-testid="mode-paper">
			纸面
		</Badge>
	);
}

function reviewText(bet: Bet): string {
	return bet.review ? (FORWARD_LABELS[bet.review.forward] ?? bet.review.forward) : "—";
}

export function BetLifecycleTable({
	rows,
	timePick,
	actions,
	leadingCell,
	leadingHeader,
	emptyText,
}: {
	rows: Bet[];
	timePick: (bet: Bet) => string | null;
	actions?: ((bet: Bet) => React.ReactNode) | undefined;
	leadingCell?: ((bet: Bet) => React.ReactNode) | undefined;
	leadingHeader?: React.ReactNode;
	emptyText: string;
}) {
	const scrollRef = useRef<HTMLDivElement>(null);
	const useWindowing = rows.length > 50;
	const virtualizer = useVirtualizer({
		count: rows.length,
		getScrollElement: () => scrollRef.current,
		estimateSize: () => 44,
		overscan: 6,
		initialRect: { width: 1200, height: 520 },
		observeElementRect: observeVirtualRect(520),
	});

	if (rows.length === 0) {
		return <p className="text-sm text-muted-foreground">{emptyText}</p>;
	}

	const virtualItems = useWindowing ? virtualizer.getVirtualItems() : [];
	const paddingTop = useWindowing && virtualItems.length > 0 ? (virtualItems[0]?.start ?? 0) : 0;
	const paddingBottom =
		useWindowing && virtualItems.length > 0
			? Math.max(0, virtualizer.getTotalSize() - (virtualItems[virtualItems.length - 1]?.end ?? 0))
			: 0;
	const colCount = 8 + (leadingCell ? 1 : 0) + (actions ? 1 : 0);
	const renderIndices = useWindowing ? virtualItems.map((item) => item.index) : rows.map((_, idx) => idx);

	return (
		<div
			ref={scrollRef}
			className={
				useWindowing
					? "max-h-[520px] overflow-auto rounded-lg border border-border"
					: "overflow-x-auto rounded-lg border border-border"
			}
		>
			<Table data-density="compact">
				<TableHeader>
					<TableRow>
						{leadingCell ? <TableHead className="w-8">{leadingHeader ?? null}</TableHead> : null}
						<TableHead>#</TableHead>
						<TableHead>模式</TableHead>
						<TableHead>内容</TableHead>
						<TableHead>注金(建议→实际)</TableHead>
						<TableHead>状态</TableHead>
						<TableHead>盈亏</TableHead>
						<TableHead>时间</TableHead>
						<TableHead>复盘资格</TableHead>
						{actions ? <TableHead>操作</TableHead> : null}
					</TableRow>
				</TableHeader>
				<TableBody>
					{paddingTop > 0 ? (
						<tr>
							<td colSpan={colCount} style={{ height: paddingTop, padding: 0, border: 0 }} />
						</tr>
					) : null}
					{renderIndices.map((idx) => {
						const bet = rows[idx];
						if (!bet) return null;
						return (
							<TableRow key={bet.id} data-testid="bet-row">
								{leadingCell ? <TableCell>{leadingCell(bet)}</TableCell> : null}
								<TableCell className={TABULAR_NUMS}>{bet.id}</TableCell>
								<TableCell>
									<ModeBadge mode={bet.mode} />
									<PriceSourceBadge source={bet.price_source} />
								</TableCell>
								<TableCell className="whitespace-nowrap">{legText(bet)}</TableCell>
								<TableCell className={`${TABULAR_NUMS} whitespace-nowrap`}>{stakeText(bet)}</TableCell>
								<TableCell>
									<StatusBadge status={bet.status} />
									{bet.execution_receipt ? (
										<Badge
											variant="outline"
											data-testid={`receipt-badge-${bet.id}`}
											className={`ml-1 text-[10px] ${
												bet.execution_receipt.outcome === "aborted_below_floor"
													? "border-destructive text-destructive"
													: "text-muted-foreground"
											}`}
										>
											{bet.execution_receipt.outcome === "aborted_below_floor"
												? "红线弃单"
												: `实票滑点 ${bet.execution_receipt.slippage_odds >= 0 ? "+" : ""}${bet.execution_receipt.slippage_odds.toFixed(2)}`}
										</Badge>
									) : null}
								</TableCell>
								<TableCell className={`${TABULAR_NUMS} whitespace-nowrap ${pnlClass(bet.profit)}`}>
									{bet.profit === null ? "—" : `${bet.profit >= 0 ? "+" : ""}${bet.profit.toFixed(2)}`}
								</TableCell>
								<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
									{shortTime(timePick(bet))}
								</TableCell>
								<TableCell className="text-xs whitespace-nowrap text-muted-foreground">{reviewText(bet)}</TableCell>
								{actions ? <TableCell className="whitespace-nowrap">{actions(bet)}</TableCell> : null}
							</TableRow>
						);
					})}
					{paddingBottom > 0 ? (
						<tr>
							<td colSpan={colCount} style={{ height: paddingBottom, padding: 0, border: 0 }} />
						</tr>
					) : null}
				</TableBody>
			</Table>
		</div>
	);
}

export function SlipsSummarySection({ slips }: { slips: readonly Slip[] }) {
	return (
		<section aria-labelledby="bets-slips-heading" className="mb-8" data-testid="section-slips">
			<h2 id="bets-slips-heading" className="mb-3 text-sm font-medium">
				票级状态 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{slips.length}</span>
			</h2>
			{slips.length > 0 ? (
				<div className="overflow-x-auto rounded-lg border border-border">
					<Table data-density="compact">
						<TableHeader>
							<TableRow>
								<TableHead>#</TableHead>
								<TableHead>模式</TableHead>
								<TableHead>注数</TableHead>
								<TableHead>票金</TableHead>
								<TableHead>票盈亏 / 奖级结算</TableHead>
								<TableHead>回录时点</TableHead>
							</TableRow>
						</TableHeader>
						<TableBody>
							{slips.map((slip) => {
								const isPoolSlip = slip.combination_count > 0 || slip.quarantined_combinations > 0;
								const poolNet = slip.pool_net_profit ?? null;
								return (
									<TableRow key={slip.id} data-testid="slip-row">
										<TableCell className={TABULAR_NUMS}>{slip.id}</TableCell>
										<TableCell>
											<ModeBadge mode={slip.mode} />
											{slip.pool_market_code ? (
												<Badge variant="outline" className="ml-1 text-[10px] text-muted-foreground">
													{slip.pool_market_code.toUpperCase()}
													{slip.pool_period_no ? ` · ${slip.pool_period_no}` : ""}
												</Badge>
											) : null}
										</TableCell>
										<TableCell className={TABULAR_NUMS}>
											{isPoolSlip ? slip.combination_count : slip.bet_count}
										</TableCell>
										<TableCell className={TABULAR_NUMS}>
											¥{(isPoolSlip ? slip.pool_stake_total : slip.stake_total).toFixed(2)}
										</TableCell>
										<TableCell
											className={
												isPoolSlip && slip.pool_settlement_status !== "settled"
													? "whitespace-nowrap text-xs text-muted-foreground"
													: `${TABULAR_NUMS} whitespace-nowrap ${pnlClass(isPoolSlip ? poolNet : slip.profit_total)}`
											}
										>
											{isPoolSlip ? (
												slip.pool_settlement_status === "settled" && poolNet !== null ? (
													<span data-testid="slip-pool-settled">
														{poolNet >= 0 ? "+" : ""}
														{poolNet.toFixed(2)}
														{(() => {
															const tierEntries = Object.entries(slip.pool_tier_hits ?? {}).filter(
																([, count]) => count > 0,
															);
															const details: string[] = [];
															if (tierEntries.length > 0) {
																details.push(
																	`命中 ${tierEntries
																		.map(
																			([lvl, count]) =>
																				`${count}注${lvl === "1" ? "一等奖" : lvl === "2" ? "二等奖" : lvl}`,
																		)
																		.join("、")}`,
																);
															}
															if (typeof slip.pool_gross_payout === "number" && slip.pool_gross_payout > 0) {
																details.push(`毛奖 ¥${slip.pool_gross_payout.toFixed(2)}`);
															}
															if (slip.pool_tax_withheld && slip.pool_tax_withheld > 0) {
																details.push(`已扣税 ¥${slip.pool_tax_withheld.toFixed(2)}`);
															}
															return details.length > 0 ? `（${details.join(" · ")}）` : "";
														})()}
													</span>
												) : slip.pool_settlement_status === "awaiting_payout_tier" ? (
													<span
														data-testid="slip-pool-awaiting-payout"
														className="rounded bg-warning/15 px-1.5 py-0.5 text-warning"
													>
														待补官方派彩奖金
													</span>
												) : (
													<span data-testid="slip-pool-pending">待结算（待赛果齐备）</span>
												)
											) : (
												<>
													{slip.profit_total >= 0 ? "+" : ""}
													{slip.profit_total.toFixed(2)}
												</>
											)}
										</TableCell>
										<TableCell className={`${TABULAR_NUMS} text-muted-foreground`}>
											{shortTime(slip.created_at)}
										</TableCell>
									</TableRow>
								);
							})}
						</TableBody>
					</Table>
				</div>
			) : (
				<p className="text-sm text-muted-foreground">无回录票。</p>
			)}
		</section>
	);
}
