/**
 * Read-only Cross-Venue Hedge / Lock-Profit Calculator (MD-09 / Ex-4 / M-2).
 *
 * Strictly zero wallet, signing, or order-submission controls.
 * Requires explicit user-entered FX rate (CNY / USDC).
 */

import { useState } from "react";
import { calculateCrossVenueHedge, type HedgeSelection } from "../../lib/hedge-calculator";
import { TABULAR_NUMS } from "../../lib/ui";
import type { SemanticOrderbookMarket } from "./semantic-orderbook-ladder";

export interface CrossVenueHedgeCalculatorProps {
	markets: readonly SemanticOrderbookMarket[];
	defaultSelection?: HedgeSelection;
	defaultStakeCny?: number;
	defaultLockedOdds?: number;
	compact?: boolean;
}

const SELECTION_OPTS: readonly { key: HedgeSelection; label: string }[] = [
	{ key: "h", label: "主胜" },
	{ key: "d", label: "平局" },
	{ key: "a", label: "客胜" },
];

export function CrossVenueHedgeCalculator({
	markets,
	defaultSelection = "h",
	defaultStakeCny = 1000,
	defaultLockedOdds = 2.1,
	compact = false,
}: CrossVenueHedgeCalculatorProps) {
	const [selection, setSelection] = useState<HedgeSelection>(defaultSelection);
	const [stakeInput, setStakeInput] = useState<string>(String(defaultStakeCny));
	const [oddsInput, setOddsInput] = useState<string>(String(defaultLockedOdds));
	const [fxInput, setFxInput] = useState<string>("");

	const parsedFx = fxInput.trim() === "" ? null : Number(fxInput);
	const result = calculateCrossVenueHedge({
		selection,
		stakeCny: Number(stakeInput),
		lockedOdds: Number(oddsInput),
		fxRateCnyPerUsdc: parsedFx,
		markets,
	});

	return (
		<section
			data-testid="cross-venue-hedge-calc"
			className={`rounded-lg border border-border bg-surface-1 ${compact ? "p-2.5" : "p-3"} text-xs`}
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<h4 className="font-medium text-foreground">跨场域对冲 / 锁利计算器（只读试算）</h4>
				<span className="rounded border border-border bg-card px-1.5 py-0.5 text-[11px] text-muted-foreground">
					零签名 · 不下单
				</span>
			</div>

			<div className="mt-2.5 grid gap-2 sm:grid-cols-4">
				<label className="space-y-1">
					<span className="text-[11px] text-muted-foreground">竞彩持仓方向</span>
					<select
						data-testid="hedge-selection"
						value={selection}
						onChange={(e) => setSelection(e.target.value as HedgeSelection)}
						className="w-full rounded border border-border bg-card px-2 py-1 text-xs text-foreground"
					>
						{SELECTION_OPTS.map((opt) => (
							<option key={opt.key} value={opt.key}>
								{opt.label}
							</option>
						))}
					</select>
				</label>
				<label className="space-y-1">
					<span className="text-[11px] text-muted-foreground">竞彩本金 (¥)</span>
					<input
						type="number"
						min={2}
						step={2}
						data-testid="hedge-stake"
						value={stakeInput}
						onChange={(e) => setStakeInput(e.target.value)}
						className={`w-full rounded border border-border bg-card px-2 py-1 font-mono text-xs text-foreground ${TABULAR_NUMS}`}
					/>
				</label>
				<label className="space-y-1">
					<span className="text-[11px] text-muted-foreground">锁定赔率</span>
					<input
						type="number"
						min={1.01}
						step={0.01}
						data-testid="hedge-odds"
						value={oddsInput}
						onChange={(e) => setOddsInput(e.target.value)}
						className={`w-full rounded border border-border bg-card px-2 py-1 font-mono text-xs text-foreground ${TABULAR_NUMS}`}
					/>
				</label>
				<label className="space-y-1">
					<span className="text-[11px] text-muted-foreground">参考汇率 (CNY/USDC)</span>
					<input
						type="number"
						min={0.01}
						step={0.01}
						placeholder="须显式输入，如 7.20"
						data-testid="hedge-fx-rate"
						value={fxInput}
						onChange={(e) => setFxInput(e.target.value)}
						className={`w-full rounded border border-border bg-card px-2 py-1 font-mono text-xs text-foreground placeholder:text-muted-foreground ${TABULAR_NUMS}`}
					/>
				</label>
			</div>

			{result.status === "blocked" ? (
				<p
					data-testid="hedge-blocked-reason"
					className="mt-2.5 rounded border border-warning/40 bg-warning/10 px-2.5 py-1.5 text-[11px] text-foreground"
				>
					{result.reason}
				</p>
			) : (
				<div className={`mt-2.5 space-y-2 ${TABULAR_NUMS}`} data-testid="hedge-ready-output">
					<p className="text-[11px] text-muted-foreground">
						路径：<strong>{result.routeLabel}</strong> · 竞彩毛派奖 ¥{result.jcGrossPayoutCny.toFixed(2)}
						{result.jcTaxCny > 0 ? `（含税 -¥${result.jcTaxCny.toFixed(2)}）` : ""} · 净派奖 ¥
						{result.jcNetPayoutIfHitCny.toFixed(2)}
					</p>
					<div className="grid gap-2 sm:grid-cols-2">
						{result.schemes.map((scheme) => (
							<div
								key={scheme.kind}
								data-testid={`hedge-scheme-${scheme.kind}`}
								className="rounded border border-border bg-card p-2.5"
							>
								<div className="flex items-center justify-between gap-2">
									<span className="font-medium text-foreground">{scheme.label}</span>
									{!scheme.filled ? <span className="text-[10px] text-warning">深度不足</span> : null}
								</div>
								<p className="mt-1 text-[11px] text-muted-foreground">
									需对冲 <strong className="font-mono text-foreground">{scheme.requiredUsdc.toFixed(2)} USDC</strong>（≈
									¥{scheme.requiredCny.toFixed(2)}）· {scheme.hedgeShares.toFixed(1)} 份 @{" "}
									<span className="font-mono">{scheme.hedgeVwap.toFixed(4)}</span>
								</p>
								<p className="mt-1 text-[11px] text-muted-foreground">
									竞彩命中净盈亏{" "}
									<strong className={scheme.pnlIfHitCny >= 0 ? "text-profit" : "text-loss"}>
										{scheme.pnlIfHitCny >= 0 ? "+" : ""}¥{scheme.pnlIfHitCny.toFixed(2)}
									</strong>
									{" · "}未中净盈亏{" "}
									<strong className={scheme.pnlIfMissCny >= 0 ? "text-profit" : "text-loss"}>
										{scheme.pnlIfMissCny >= 0 ? "+" : ""}¥{scheme.pnlIfMissCny.toFixed(2)}
									</strong>
								</p>
							</div>
						))}
					</div>
				</div>
			)}
		</section>
	);
}
