import type { PortfolioKellyResponse } from "../../api/types";
import { TABULAR_NUMS } from "../../lib/ui";
import { formatApiDetail, toDiscreteEvenStake } from "./slip-dock-math";

export interface SlipKellyCardProps {
	kellyRequested: boolean;
	kellyTicketsCount: number;
	bankrollPending: boolean;
	bankrollError: boolean;
	bankrollBalance: number;
	kellyPending: boolean;
	kellyError: unknown;
	kellyData: PortfolioKellyResponse | undefined;
	effectiveParlay: boolean;
	legsCount: number;
	isFrozen: boolean;
	onRequestKelly: () => void;
	onApplyKellyStakes: () => void;
}

export function SlipKellyCard({
	kellyRequested,
	kellyTicketsCount,
	bankrollPending,
	bankrollError,
	bankrollBalance,
	kellyPending,
	kellyError,
	kellyData,
	effectiveParlay,
	legsCount,
	isFrozen,
	onRequestKelly,
	onApplyKellyStakes,
}: SlipKellyCardProps) {
	const hasPositiveKellyAllocation = (kellyData?.allocations ?? []).some(
		(a) => toDiscreteEvenStake(a.recommended_stake) !== null,
	);

	return (
		<div className="space-y-1.5 rounded-md border border-border bg-card p-2">
			<div className="flex items-center justify-between">
				<span className="text-[11px] font-medium text-foreground">Baker-McHale 并发组合凯利</span>
				<button
					type="button"
					data-testid="unified-slip-kelly-btn"
					onClick={onRequestKelly}
					className="rounded border border-border bg-surface-2 px-2 py-0.5 text-[11px] text-foreground hover:bg-muted"
				>
					试算
				</button>
			</div>
			{kellyRequested ? (
				kellyTicketsCount === 0 ? (
					<p className="text-[11px] text-muted-foreground">请先重新估值，再试算凯利。</p>
				) : bankrollPending ? (
					<p className="text-[11px] text-muted-foreground">读取资金池…</p>
				) : bankrollError ? (
					<p data-testid="unified-slip-kelly-error" className="text-[11px] text-destructive">
						资金池读取失败，无法计算并发凯利（不伪造余额）。
					</p>
				) : bankrollBalance <= 0 ? (
					<p data-testid="unified-slip-kelly-unfunded" className="text-[11px] text-muted-foreground">
						资金池尚未入金（余额 ¥0），暂不给出凯利注额。
					</p>
				) : kellyError ? (
					<p className="text-destructive">{formatApiDetail(kellyError)}</p>
				) : kellyPending ? (
					<p className="text-[11px] text-muted-foreground">求解中…</p>
				) : kellyData ? (
					<div data-testid="unified-slip-kelly-result" className={`space-y-1.5 text-[11px] ${TABULAR_NUMS}`}>
						<p className="text-muted-foreground">
							总建议 <strong className="font-mono text-foreground">¥{kellyData.total_stake.toFixed(0)}</strong>
							{" · "}期望税负 ¥{kellyData.expected_tax.toFixed(2)}
						</p>
						{kellyData.allocations.length > 0 ? (
							<ul className="space-y-1 rounded border border-border bg-surface-1 p-1.5" data-testid="kelly-allocations">
								{kellyData.allocations.map((alloc, idx) => (
									<li key={alloc.ticket_id} className="flex items-center justify-between gap-2">
										<span className="truncate text-muted-foreground">
											{effectiveParlay
												? `${legsCount}串1 @${alloc.joint_odds.toFixed(2)}`
												: `票 ${idx + 1} @${alloc.joint_odds.toFixed(2)}`}
										</span>
										<span className="font-mono font-medium text-foreground">¥{alloc.recommended_stake.toFixed(0)}</span>
									</li>
								))}
							</ul>
						) : null}
						<div className="flex items-center justify-between gap-2">
							<span className="text-muted-foreground">
								方法：
								{kellyData.method === "exact_state_tree"
									? "精确赛果状态树"
									: kellyData.method === "stratified_mc"
										? "分层蒙特卡洛"
										: kellyData.method === "exact_joint"
											? "精确联合分布"
											: "前10联合+逐组封顶"}
							</span>
							<button
								type="button"
								data-testid="unified-slip-kelly-apply"
								disabled={!hasPositiveKellyAllocation || isFrozen}
								onClick={onApplyKellyStakes}
								className="rounded border border-primary bg-primary px-2 py-0.5 text-[11px] font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
							>
								一键填入建议金额
							</button>
						</div>
					</div>
				) : null
			) : (
				<p className="text-[11px] text-muted-foreground">同场同向 100% 合并扣帽，跨独立票联合期望效用。</p>
			)}
		</div>
	);
}
