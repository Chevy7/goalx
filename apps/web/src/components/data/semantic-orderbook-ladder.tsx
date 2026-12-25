import { useState } from "react";
import { TABULAR_NUMS } from "../../lib/ui";

export interface OrderbookLevel {
	price: number;
	size_usdc: number;
}

export interface VwapQuote {
	notional_usdc: number;
	vwap_price?: number | null | undefined;
	filled_usdc: number;
	unfilled_usdc: number;
	fully_filled: boolean;
	slippage_vs_top?: number | null | undefined;
	net_edge?: number | null | undefined;
}

export interface SemanticOrderbookMarket {
	market_id: string;
	outcome?: string | null | undefined;
	title: string;
	contract_semantics: string;
	comparable_to_90m_had: boolean;
	rules_hash: string;
	postponement_clause?: string | null | undefined;
	fee_bps?: number | undefined;
	observed_at: string;
	bids?: readonly OrderbookLevel[] | undefined;
	asks?: readonly OrderbookLevel[] | undefined;
	vwap_ladder?: readonly VwapQuote[] | undefined;
	fair_prob_90m?: number | null | undefined;
	lag_seconds?: number | null | undefined;
	net_edge?: number | null | undefined;
}

const NOTIONALS = [100, 500, 2000] as const;

const SEMANTICS_LABELS: Record<string, string> = {
	"90m_3way": "90m_3way · 同口径可对标",
	to_advance: "to_advance · 含加时点球禁止与90m胜率直比",
	outright: "outright · 夺冠合约禁止与90m胜率直比",
	ah_90m: "ah_90m · 让球盘线语义隔离",
	ou_90m: "ou_90m · 大小球语义隔离",
	unmapped_rule: "unmapped_rule · 规则未确认禁止对比",
};

function formatPrice(val: number | null | undefined): string {
	if (val === null || val === undefined || !Number.isFinite(val)) return "—";
	return val.toFixed(4);
}

/**
 * Pure read-only L2 Top-5 bid/ask ladder with hard contract_semantics lock
 * (Ticket 17 / Rules R6 & U3). Contains zero order/buy/sell/wallet controls.
 */
export function SemanticOrderbookLadder({ market }: { market: SemanticOrderbookMarket }) {
	const [notional, setNotional] = useState<(typeof NOTIONALS)[number]>(500);
	const isComparable = market.contract_semantics === "90m_3way" && market.comparable_to_90m_had;
	const bids = market.bids ?? [];
	const asks = market.asks ?? [];
	const vwapLadder = market.vwap_ladder ?? [];
	const selectedVwap = vwapLadder.find((q) => Math.abs(q.notional_usdc - notional) < 0.01) ?? vwapLadder[0] ?? null;

	const maxLevelSize = Math.max(1, ...bids.map((lv) => lv.size_usdc), ...asks.map((lv) => lv.size_usdc));
	const badgeLabel = SEMANTICS_LABELS[market.contract_semantics] ?? `${market.contract_semantics} · 禁止与90m胜率直比`;

	// Single-source fee-adjusted net edge comes from backend per notional ladder entry.
	const edgeForNotional = isComparable ? (selectedVwap?.net_edge ?? null) : null;

	return (
		<article
			className="rounded-lg border border-border bg-surface-1 p-3 text-xs"
			data-testid={`semantic-ladder-${market.market_id}`}
		>
			<div className="flex flex-wrap items-start justify-between gap-2">
				<div className="min-w-0">
					<h4 className="font-medium text-foreground">{market.title}</h4>
					<p className={`mt-0.5 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
						只读影子录制 · 规则哈希 {market.rules_hash.slice(0, 12)} · 快照{" "}
						{market.observed_at.slice(0, 19).replace("T", " ")} UTC
					</p>
				</div>
				<span
					data-testid={`semantic-lock-${market.market_id}`}
					className={
						isComparable
							? "shrink-0 rounded border border-info/40 bg-info/10 px-2 py-0.5 font-medium text-info"
							: "shrink-0 rounded border border-warning/40 bg-warning/10 px-2 py-0.5 font-medium text-warning"
					}
				>
					{badgeLabel}
				</span>
			</div>

			{market.postponement_clause ? (
				<p
					className="mt-2 rounded border border-warning/30 bg-warning/5 px-2 py-1 text-[11px] text-warning"
					data-testid={`postponement-note-${market.market_id}`}
				>
					规则不对称提醒（vs 竞彩跨期退票）：{market.postponement_clause}
				</p>
			) : null}

			<div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-y border-border py-2">
				<fieldset className="flex items-center gap-1" aria-label="VWAP 试算名义规模">
					<span className="mr-1 text-muted-foreground">试算规模：</span>
					{NOTIONALS.map((amt) => (
						<button
							key={amt}
							type="button"
							aria-pressed={notional === amt}
							data-testid={`vwap-size-${market.market_id}-${amt}`}
							onClick={() => setNotional(amt)}
							className={
								notional === amt
									? "rounded border border-primary bg-primary px-2 py-0.5 font-medium text-primary-foreground"
									: "rounded border border-border bg-card px-2 py-0.5 text-muted-foreground hover:bg-muted"
							}
						>
							{amt.toLocaleString("en-US")} USDC
						</button>
					))}
				</fieldset>
				<div className={`flex flex-wrap items-center gap-3 ${TABULAR_NUMS}`}>
					<span data-testid={`vwap-price-${market.market_id}`}>
						吃单 VWAP：<strong>{formatPrice(selectedVwap?.vwap_price)}</strong>
						{selectedVwap && !selectedVwap.fully_filled ? "（深度不足）" : ""}
					</span>
					<span data-testid={`vwap-edge-${market.market_id}`}>
						跨场域价差：{" "}
						{isComparable ? (
							edgeForNotional !== null ? (
								<strong>
									{edgeForNotional >= 0 ? "+" : ""}
									{(edgeForNotional * 100).toFixed(2)}pp
								</strong>
							) : (
								<span className="text-muted-foreground">—</span>
							)
						) : (
							<strong className="text-warning">—（语义隔离）</strong>
						)}
					</span>
				</div>
			</div>

			<div className={`mt-3 grid gap-3 sm:grid-cols-2 ${TABULAR_NUMS}`}>
				<div>
					<p className="mb-1 text-[11px] font-medium text-muted-foreground">买盘 Top-5（Bids）</p>
					{bids.length === 0 ? (
						<p className="text-[11px] text-muted-foreground">无挂单</p>
					) : (
						<ul className="space-y-1">
							{bids.map((lv) => (
								<li key={`bid-${lv.price}-${lv.size_usdc}`} className="relative flex justify-between px-1.5 py-0.5">
									<span
										aria-hidden="true"
										className="absolute inset-y-0 right-0 rounded bg-info/15"
										style={{ width: `${Math.min(100, (lv.size_usdc / maxLevelSize) * 100)}%` }}
									/>
									<span className="relative font-medium">{lv.price.toFixed(4)}</span>
									<span className="relative text-muted-foreground">{lv.size_usdc.toFixed(0)} USDC</span>
								</li>
							))}
						</ul>
					)}
				</div>
				<div>
					<p className="mb-1 text-[11px] font-medium text-muted-foreground">卖盘 Top-5（Asks）</p>
					{asks.length === 0 ? (
						<p className="text-[11px] text-muted-foreground">无挂单</p>
					) : (
						<ul className="space-y-1">
							{asks.map((lv) => (
								<li key={`ask-${lv.price}-${lv.size_usdc}`} className="relative flex justify-between px-1.5 py-0.5">
									<span
										aria-hidden="true"
										className="absolute inset-y-0 left-0 rounded bg-warning/15"
										style={{ width: `${Math.min(100, (lv.size_usdc / maxLevelSize) * 100)}%` }}
									/>
									<span className="relative font-medium">{lv.price.toFixed(4)}</span>
									<span className="relative text-muted-foreground">{lv.size_usdc.toFixed(0)} USDC</span>
								</li>
							))}
						</ul>
					)}
				</div>
			</div>
		</article>
	);
}
