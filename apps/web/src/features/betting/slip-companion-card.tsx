import { Copy, Smartphone } from "lucide-react";
import type { Bet, CompanionLegCandidate, CurrentQuote } from "../../api/types";
import { TABULAR_NUMS } from "../../lib/ui";

export interface SlipCompanionCardProps {
	isPending: boolean;
	candidates: readonly CompanionLegCandidate[];
	emptyReason: string | null | undefined;
	isFrozen: boolean;
	onAddCandidate: (cand: CompanionLegCandidate) => void;
}

export function SlipCompanionCard({
	isPending,
	candidates,
	emptyReason,
	isFrozen,
	onAddCandidate,
}: SlipCompanionCardProps) {
	return (
		<div
			data-testid="companion-leg-recommendations"
			className="space-y-1.5 rounded-md border border-border bg-surface-1 p-2"
		>
			<div className="flex items-center justify-between">
				<span className="text-[11px] font-medium text-foreground">2串1 低摩擦伴侣腿推荐</span>
				<span className="text-[10px] text-muted-foreground">税后 EV_lower</span>
			</div>
			{isPending ? (
				<p className="text-[11px] text-muted-foreground">筛选低抽水伴侣腿…</p>
			) : candidates.length > 0 ? (
				<ul className="space-y-1.5">
					{candidates.map((cand) => (
						<li
							key={`${cand.fixture_id}-${cand.market_code}-${cand.selection_code}-${cand.goal_line ?? 0}`}
							data-testid={`companion-cand-${cand.fixture_id}`}
							className="rounded border border-border bg-card p-2"
						>
							<div className="flex items-center justify-between gap-1">
								<span className="truncate font-medium text-foreground">
									{cand.match_code} · {cand.home_team} vs {cand.away_team}
								</span>
								<span className={`shrink-0 font-mono text-foreground ${TABULAR_NUMS}`}>@{cand.odds.toFixed(2)}</span>
							</div>
							<div className={`mt-1 flex flex-wrap items-center gap-1.5 text-[10px] ${TABULAR_NUMS}`}>
								<span className="rounded bg-surface-2 px-1 py-0.5 text-foreground">
									{cand.market_code.toUpperCase()} {cand.selection_code}
								</span>
								<span className="text-muted-foreground">摩擦 {(cand.leg_friction * 100).toFixed(1)}%</span>
								<span
									className={cand.joint_after_tax_ev_lower > 0 ? "font-medium text-profit" : "text-muted-foreground"}
								>
									EV_lower {cand.joint_after_tax_ev_lower >= 0 ? "+" : ""}
									{(cand.joint_after_tax_ev_lower * 100).toFixed(2)}%
								</span>
								{cand.shifts_tax_group ? (
									<span
										data-testid={`companion-shifts-tax-${cand.fixture_id}`}
										className="rounded border border-info/40 bg-info/10 px-1 py-0.5 text-info"
									>
										切换计税组
									</span>
								) : null}
							</div>
							<button
								type="button"
								disabled={isFrozen}
								data-testid={`companion-add-${cand.fixture_id}`}
								onClick={() => onAddCandidate(cand)}
								className="mt-1.5 w-full rounded border border-border bg-surface-2 py-1 text-[11px] font-medium text-foreground hover:bg-muted disabled:opacity-50"
							>
								配成 2串1
							</button>
						</li>
					))}
				</ul>
			) : (
				<p data-testid="companion-empty-reason" className="text-[11px] text-muted-foreground">
					{emptyReason === "no_positive_companion_leg"
						? "当前暂无满足双正边（EV_lower > 0）与整票准入条件的伴侣腿。"
						: (emptyReason ?? "当前暂无满足尖锐锚与摩擦阈值的伴侣腿。")}
				</p>
			)}
		</div>
	);
}

export interface SlipNoticeBannerProps {
	notice: string;
	pendingPriceQuotes: CurrentQuote[] | null;
	hasPendingConflict: boolean;
	lastCreatedBets: Bet[];
	copyFeedback: string | null;
	isFrozen: boolean;
	onRefreshNewPrice: () => void;
	onRestoreConflict: () => void;
	onRekeyConflict: () => void;
	onOpenShop: (bet: Bet) => void;
	onCopyCommand: (bet: Bet) => void;
}

export function SlipNoticeBanner({
	notice,
	pendingPriceQuotes,
	hasPendingConflict,
	lastCreatedBets,
	copyFeedback,
	isFrozen,
	onRefreshNewPrice,
	onRestoreConflict,
	onRekeyConflict,
	onOpenShop,
	onCopyCommand,
}: SlipNoticeBannerProps) {
	return (
		<div
			data-testid="unified-slip-notice"
			role="status"
			className="space-y-2 rounded border border-border bg-card p-2 text-[11px] text-foreground"
		>
			<p>{notice}</p>
			{pendingPriceQuotes && pendingPriceQuotes.length > 0 ? (
				<button
					type="button"
					data-testid="unified-slip-retry-new-price"
					disabled={isFrozen}
					onClick={onRefreshNewPrice}
					className="w-full rounded border border-primary bg-primary px-2.5 py-1 text-[11px] font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
				>
					按新价重新估值（保留原幂等键）
				</button>
			) : null}
			{hasPendingConflict ? (
				<div className="grid grid-cols-2 gap-1.5">
					<button
						type="button"
						data-testid="unified-slip-restore-conflict"
						disabled={isFrozen}
						onClick={onRestoreConflict}
						className="rounded border border-primary bg-primary px-2 py-1 text-[11px] font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
					>
						恢复原注并移出
					</button>
					<button
						type="button"
						data-testid="unified-slip-rekey-conflict"
						disabled={isFrozen}
						onClick={onRekeyConflict}
						className="rounded border border-border bg-surface-2 px-2 py-1 text-[11px] font-medium text-foreground hover:bg-muted disabled:opacity-50"
					>
						分配新幂等键改单
					</button>
				</div>
			) : null}
			{lastCreatedBets.length > 0 ? (
				<div className="space-y-1.5 pt-0.5">
					{lastCreatedBets.map((bet) => (
						<div key={bet.id} className="grid grid-cols-2 gap-1.5">
							<button
								type="button"
								data-testid={
									lastCreatedBets.length === 1
										? "unified-slip-open-shop-sheet"
										: `unified-slip-open-shop-sheet-${bet.id}`
								}
								onClick={() => onOpenShop(bet)}
								className="inline-flex items-center justify-center gap-1 rounded border border-primary bg-primary px-2 py-1 text-[11px] font-medium text-primary-foreground hover:opacity-90"
							>
								<Smartphone className="size-3" aria-hidden="true" />
								<span>{lastCreatedBets.length === 1 ? "立即打开照单卡" : `照单卡 #${bet.id}`}</span>
							</button>
							<button
								type="button"
								data-testid={
									lastCreatedBets.length === 1 ? "unified-slip-copy-command" : `unified-slip-copy-command-${bet.id}`
								}
								onClick={() => onCopyCommand(bet)}
								className="inline-flex items-center justify-center gap-1 rounded border border-border bg-surface-2 px-2 py-1 text-[11px] font-medium text-foreground hover:bg-muted"
							>
								<Copy className="size-3" aria-hidden="true" />
								<span>复制打票口令</span>
							</button>
						</div>
					))}
					{copyFeedback ? (
						<p data-testid="unified-slip-copy-feedback" className="break-all text-[10px] text-muted-foreground">
							{copyFeedback}
						</p>
					) : null}
				</div>
			) : null}
		</div>
	);
}
