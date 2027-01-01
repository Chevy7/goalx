import { Clock, ShieldCheck, Shuffle } from "lucide-react";
import type { CrossPoolDominance, MatchedParlay } from "../../api/types";
import { TABULAR_NUMS } from "../../lib/ui";

export function formatSignalTtl(seconds: number): string {
	if (seconds < 60) return `${seconds}s`;
	const mins = Math.floor(seconds / 60);
	const rem = seconds % 60;
	return rem === 0 ? `${mins}m` : `${mins}m${rem}s`;
}

export interface ParlayOptimizeHintsProps {
	crossPoolChecks: readonly CrossPoolDominance[];
	matchedParlays: readonly MatchedParlay[];
}

/**
 * Compact display for PEVE-05 (Ex-E5) cross-pool dominance hints, tax-group shift
 * badges, sequential-hedge lock-profit thresholds, and signal TTL countdowns.
 */
export function ParlayOptimizeHints({ crossPoolChecks, matchedParlays }: ParlayOptimizeHintsProps) {
	if (crossPoolChecks.length === 0 && matchedParlays.length === 0) {
		return null;
	}
	return (
		<div data-testid="parlay-optimize-hints" className="space-y-1.5 text-[11px]">
			{crossPoolChecks.map((check) => (
				<div
					key={`${check.fixture_id}-${check.goal_line}-${check.event_key}`}
					data-testid="cross-pool-dominance-hint"
					data-route={check.recommended_route}
					className={
						check.has_dominant_synthetic
							? "rounded border border-info/40 bg-info/10 p-2 text-foreground"
							: "rounded border border-border bg-surface-1 p-2 text-muted-foreground"
					}
				>
					<div className={`flex items-center justify-between gap-2 ${TABULAR_NUMS}`}>
						<span className="inline-flex items-center gap-1 font-medium text-foreground">
							<Shuffle className="size-3 shrink-0" aria-hidden="true" />
							{check.has_dominant_synthetic ? "合成路线占优" : "直购路线占优"}
						</span>
						<span
							className={
								check.has_dominant_synthetic && check.advantage_yuan > 0
									? "font-mono font-medium text-profit"
									: "font-mono"
							}
						>
							{check.advantage_yuan >= 0 ? "+" : ""}¥{check.advantage_yuan.toFixed(2)}
						</span>
					</div>
					<p className={`mt-0.5 text-[10px] ${TABULAR_NUMS}`}>
						直购 ¥{check.direct_net_payout.toFixed(2)} vs 合成最差 ¥{check.synthetic_worst_branch_net_payout.toFixed(2)}
						{check.has_dominant_synthetic && check.synthetic_splits.length > 0
							? `（${check.synthetic_splits
									.map((s) => `${s.market_code.toUpperCase()} ${s.selection_code} ¥${s.stake_yuan}`)
									.join(" + ")}）`
							: ""}
					</p>
				</div>
			))}

			{matchedParlays.map((parlay) => (
				<div
					key={`${parlay.leg_a_ref}-${parlay.leg_b_ref}`}
					data-testid="matched-parlay-card"
					className="space-y-1 rounded border border-border bg-card p-2"
				>
					<div className="flex flex-wrap items-center justify-between gap-1">
						<span className="font-mono text-[10px] font-medium text-foreground">
							{parlay.leg_a_ref} × {parlay.leg_b_ref}
						</span>
						<span
							data-testid="parlay-signal-ttl"
							className={`inline-flex items-center gap-0.5 rounded bg-surface-2 px-1 py-0.5 font-mono text-[10px] text-muted-foreground ${TABULAR_NUMS}`}
						>
							<Clock className="size-2.5 shrink-0" aria-hidden="true" />
							TTL {formatSignalTtl(parlay.signal_ttl_seconds)}
						</span>
					</div>
					<div className={`flex flex-wrap items-center gap-1.5 text-[10px] ${TABULAR_NUMS}`}>
						{parlay.shifts_tax_group ? (
							<span
								data-testid="parlay-shifts-tax-badge"
								className="inline-flex items-center gap-0.5 rounded border border-info/40 bg-info/10 px-1 py-0.5 font-medium text-info"
							>
								<ShieldCheck className="size-2.5 shrink-0" aria-hidden="true" />
								移税至 {parlay.joint_tax_group}
							</span>
						) : null}
						<span className="text-muted-foreground">红线 ≥ {parlay.walk_away_joint_odds_floor.toFixed(2)}</span>
						<span className={parlay.after_tax_ev_lower > 0 ? "font-medium text-profit" : "font-medium text-foreground"}>
							税后 EV {parlay.after_tax_ev_lower * 100 >= 0 ? "+" : ""}
							{(parlay.after_tax_ev_lower * 100).toFixed(2)}%
						</span>
					</div>
					{parlay.sequential_hedgeable &&
					parlay.leg2_lock_profit_max_no_price !== null &&
					parlay.leg2_lock_profit_max_no_price !== undefined ? (
						<p data-testid="parlay-sequential-hedge" className={`text-[10px] text-foreground ${TABULAR_NUMS}`}>
							错时可对冲 · 次腿锁利互补价 ≤ {parlay.leg2_lock_profit_max_no_price.toFixed(3)}
						</p>
					) : null}
				</div>
			))}
		</div>
	);
}

export interface MatchedParlaySummaryBadgeProps {
	signalTtlSeconds?: number | null | undefined;
	shiftsTaxGroup?: boolean | undefined;
	jointTaxGroup?: string | null | undefined;
	sequentialHedgeable?: boolean | undefined;
	leg2LockProfitMaxNoPrice?: number | null | undefined;
}

/** Compact ticket-sheet metadata strip used inside ShopExecutionSheet. */
export function MatchedParlaySummaryStrip({
	signalTtlSeconds,
	shiftsTaxGroup,
	jointTaxGroup,
	sequentialHedgeable,
	leg2LockProfitMaxNoPrice,
}: MatchedParlaySummaryBadgeProps) {
	const hasAny =
		(signalTtlSeconds !== null && signalTtlSeconds !== undefined) ||
		Boolean(shiftsTaxGroup) ||
		(Boolean(sequentialHedgeable) && leg2LockProfitMaxNoPrice !== null && leg2LockProfitMaxNoPrice !== undefined);
	if (!hasAny) return null;
	return (
		<div
			data-testid="shop-parlay-optimize-strip"
			className={`flex flex-wrap items-center gap-1.5 rounded border border-border bg-surface-0 px-2.5 py-1.5 text-[11px] ${TABULAR_NUMS}`}
		>
			{shiftsTaxGroup ? (
				<span
					data-testid="shop-shifts-tax-badge"
					className="inline-flex items-center gap-1 rounded border border-info/40 bg-info/10 px-1.5 py-0.5 font-medium text-info"
				>
					<ShieldCheck className="size-3 shrink-0" aria-hidden="true" />
					移税至 {jointTaxGroup ?? "次日计税组"}
				</span>
			) : null}
			{signalTtlSeconds !== null && signalTtlSeconds !== undefined ? (
				<span
					data-testid="shop-signal-ttl"
					className="inline-flex items-center gap-1 rounded bg-surface-2 px-1.5 py-0.5 font-mono text-muted-foreground"
				>
					<Clock className="size-3 shrink-0" aria-hidden="true" />
					打票窗口 TTL {formatSignalTtl(signalTtlSeconds)}
				</span>
			) : null}
			{sequentialHedgeable && leg2LockProfitMaxNoPrice !== null && leg2LockProfitMaxNoPrice !== undefined ? (
				<span data-testid="shop-sequential-hedge" className="w-full text-foreground">
					错时可对冲 · 次腿锁利互补价 ≤ {leg2LockProfitMaxNoPrice.toFixed(3)}
				</span>
			) : null}
		</div>
	);
}
