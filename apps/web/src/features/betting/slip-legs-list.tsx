import { Trash2, X } from "lucide-react";
import type { CurrentQuote } from "../../api/types";
import { basketActions, removeUnifiedLeg } from "../../lib/basket-store";
import type { UnifiedLeg } from "../../lib/basket-types";
import { formatValuation, legReference } from "../../lib/selection-valuation";
import { TABULAR_NUMS } from "../../lib/ui";
import { MARKET_BADGE } from "./slip-dock-math";

export function SlipLegsList({
	legs,
	effectiveParlay,
	unitStakeOverrides,
	pendingPriceQuotes,
	now,
	isFrozen,
	onClear,
}: {
	legs: UnifiedLeg[];
	effectiveParlay: boolean;
	unitStakeOverrides: Record<string, number>;
	pendingPriceQuotes: CurrentQuote[] | null;
	now: number;
	isFrozen: boolean;
	onClear: () => void;
}) {
	return (
		<>
			<div className="flex items-center justify-between">
				<span className={`font-medium text-foreground ${TABULAR_NUMS}`}>已选 {legs.length} 腿</span>
				<button
					type="button"
					data-testid="unified-slip-clear"
					disabled={isFrozen}
					onClick={() => {
						basketActions.clearUnifiedLegs();
						onClear();
					}}
					className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-destructive disabled:opacity-50"
				>
					<Trash2 className="size-3" aria-hidden="true" />
					清空
				</button>
			</div>
			<ul className="space-y-1.5" data-testid="unified-slip-legs">
				{legs.map((leg) => {
					const latestQuote = pendingPriceQuotes?.find(
						(q) => q.fixture_id === leg.fixture_id && q.selection_code.toLowerCase() === leg.selection.toLowerCase(),
					);
					const legOverride = !effectiveParlay ? (unitStakeOverrides[leg.request_id] ?? leg.stake_override) : undefined;
					return (
						<li key={leg.request_id} className="rounded-md border border-border bg-card p-2">
							<div className="flex items-center justify-between gap-1.5">
								<div className="flex min-w-0 items-center gap-1.5">
									<span className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[10px] font-medium text-foreground">
										{MARKET_BADGE[leg.market]}
									</span>
									<span className={`font-mono text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
										{leg.match_code}
									</span>
									{legOverride !== undefined ? (
										<span className={`rounded bg-info/10 px-1 py-0.5 font-mono text-[10px] text-info ${TABULAR_NUMS}`}>
											¥{legOverride}
										</span>
									) : null}
								</div>
								<div className="flex items-center gap-1">
									<span className={`font-mono font-medium text-foreground ${TABULAR_NUMS}`}>
										@{leg.odds.toFixed(2)}
									</span>
									{latestQuote ? (
										<span
											data-testid={`leg-server-odds-${leg.fixture_id}`}
											className={`rounded bg-warning/15 px-1 py-0.5 font-mono text-[10px] font-medium text-foreground ${TABULAR_NUMS}`}
										>
											最新价 @{latestQuote.server_odds.toFixed(2)}
										</span>
									) : null}
									<button
										type="button"
										disabled={isFrozen}
										aria-label={`移除 ${leg.match_code}`}
										onClick={() => removeUnifiedLeg(leg.request_id)}
										className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-50"
									>
										<X className="size-3" aria-hidden="true" />
									</button>
								</div>
							</div>
							<p className="mt-0.5 truncate text-foreground">
								{leg.home_team} vs {leg.away_team} · {leg.label}
								{leg.goal_line !== null && leg.goal_line !== undefined ? ` (${leg.goal_line})` : ""}
								{leg.valuation && legReference(leg, now) ? (
									<span className="block text-muted-foreground">{formatValuation(leg.valuation)}</span>
								) : null}
							</p>
						</li>
					);
				})}
			</ul>
		</>
	);
}
