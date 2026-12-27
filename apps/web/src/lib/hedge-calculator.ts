/**
 * Pure read-only cross-venue hedge / lock-profit calculator (MD-09 / Ex-4 / M-2).
 *
 * Strictly zero side effects, zero wallet/signing logic.
 * - Requires explicit user-entered `fxRateCnyPerUsdc` (never hardcodes a silent FX rate).
 * - Hard semantic lock: refuses any contract where `contract_semantics !== "90m_3way"`.
 * - Matches actual Top-5 L2 complementary ladders (comparing Buy X No via `1 - Bid(X Yes)`
 *   against splitting `Buy Y Yes + Buy Z Yes`).
 */

export interface OrderbookLevel {
	price: number;
	size_usdc: number;
}

export interface HedgeMarketInput {
	outcome?: string | null | undefined;
	contract_semantics: string;
	comparable_to_90m_had: boolean;
	fee_bps?: number | undefined;
	bids?: readonly OrderbookLevel[] | undefined;
}

export type HedgeSelection = "h" | "d" | "a";

export interface HedgeSchemeResult {
	readonly kind: "equalized_pnl" | "break_even_stop";
	readonly label: string;
	readonly routeLabel: string;
	readonly requiredUsdc: number;
	readonly requiredCny: number;
	readonly hedgeShares: number;
	readonly hedgeVwap: number;
	readonly filled: boolean;
	readonly pnlIfHitCny: number;
	readonly pnlIfMissCny: number;
}

export type HedgeCalcOutput =
	| {
			readonly status: "blocked";
			readonly reason: string;
	  }
	| {
			readonly status: "ready";
			readonly jcGrossPayoutCny: number;
			readonly jcNetPayoutIfHitCny: number;
			readonly jcTaxCny: number;
			readonly routeLabel: string;
			readonly schemes: readonly [HedgeSchemeResult, HedgeSchemeResult];
	  };

function jingcaiNetPayout(stakeCny: number, lockedOdds: number): { gross: number; tax: number; net: number } {
	const mult = Math.floor(stakeCny / 2);
	const base = Math.round(2 * lockedOdds * 100) / 100;
	const gross = Math.round(base * mult * 100) / 100;
	const tax = gross > 10_000 ? Math.round(gross * 0.2 * 100) / 100 : 0;
	return { gross, tax, net: Math.round((gross - tax) * 100) / 100 };
}

function syntheticNoAsks(bids: readonly OrderbookLevel[]): OrderbookLevel[] {
	return bids
		.filter((lv) => lv.price > 0 && lv.price < 1 && lv.size_usdc > 0)
		.map((lv) => ({ price: Number((1 - lv.price).toFixed(6)), size_usdc: lv.size_usdc }))
		.sort((a, b) => a.price - b.price);
}

/** Match L2 ask ladder to purchase `targetShares` (1 share pays $1.00 if hedge wins). */
function fillShares(
	asks: readonly OrderbookLevel[],
	targetShares: number,
): { costUsdc: number; vwap: number; filled: boolean } | null {
	const sorted = [...asks]
		.filter((lv) => lv.price > 0 && lv.price <= 1 && lv.size_usdc > 0)
		.sort((a, b) => a.price - b.price);
	if (sorted.length === 0) return null;
	let remainingShares = targetShares;
	let costUsdc = 0;
	for (const lv of sorted) {
		if (remainingShares <= 1e-9) break;
		const levelMaxShares = lv.size_usdc / lv.price;
		const takeShares = Math.min(remainingShares, levelMaxShares);
		costUsdc += takeShares * lv.price;
		remainingShares -= takeShares;
	}
	const filledShares = targetShares - remainingShares;
	if (filledShares <= 1e-9) return null;
	return {
		costUsdc,
		vwap: costUsdc / filledShares,
		filled: remainingShares <= 1e-4,
	};
}

function buildScheme(params: {
	kind: "equalized_pnl" | "break_even_stop";
	label: string;
	routeLabel: string;
	targetShares: number;
	ladder: readonly OrderbookLevel[];
	stakeCny: number;
	jcNetPayoutIfHitCny: number;
	fxRateCnyPerUsdc: number;
	feeRate: number;
}): HedgeSchemeResult | null {
	const fill = fillShares(params.ladder, params.targetShares);
	if (!fill) return null;
	const effVwap = fill.vwap + params.feeRate;
	const requiredUsdc = fill.costUsdc + params.targetShares * params.feeRate;
	const requiredCny = requiredUsdc * params.fxRateCnyPerUsdc;
	const hedgePayoutCny = params.targetShares * params.fxRateCnyPerUsdc;
	const pnlIfHitCny = params.jcNetPayoutIfHitCny - params.stakeCny - requiredCny;
	const pnlIfMissCny = hedgePayoutCny - params.stakeCny - requiredCny;
	return {
		kind: params.kind,
		label: params.label,
		routeLabel: params.routeLabel,
		requiredUsdc: Number(requiredUsdc.toFixed(2)),
		requiredCny: Number(requiredCny.toFixed(2)),
		hedgeShares: Number(params.targetShares.toFixed(2)),
		hedgeVwap: Number(effVwap.toFixed(4)),
		filled: fill.filled,
		pnlIfHitCny: Number(pnlIfHitCny.toFixed(2)),
		pnlIfMissCny: Number(pnlIfMissCny.toFixed(2)),
	};
}

export function calculateCrossVenueHedge(params: {
	selection: HedgeSelection;
	stakeCny: number;
	lockedOdds: number;
	fxRateCnyPerUsdc: number | null;
	markets: readonly HedgeMarketInput[];
}): HedgeCalcOutput {
	const { selection, stakeCny, lockedOdds, fxRateCnyPerUsdc, markets } = params;
	if (!Number.isFinite(stakeCny) || stakeCny < 2 || !Number.isFinite(lockedOdds) || lockedOdds <= 1) {
		return { status: "blocked", reason: "竞彩注额须 ≥ ¥2 且锁定赔率须 > 1.00。" };
	}
	if (fxRateCnyPerUsdc === null || !Number.isFinite(fxRateCnyPerUsdc) || fxRateCnyPerUsdc <= 0) {
		return { status: "blocked", reason: "请显式输入参考汇率（CNY / USDC），系统不预设隐式汇率。" };
	}
	if (markets.length === 0) {
		return { status: "blocked", reason: "本场无已确认关联 Polymarket 合约。" };
	}
	const comparable = markets.filter((m) => m.contract_semantics === "90m_3way" && m.comparable_to_90m_had);
	if (comparable.length === 0) {
		const sem = markets[0]?.contract_semantics ?? "unmapped_rule";
		return {
			status: "blocked",
			reason: `规则语义隔离（${sem}）：非 90m_3way 合约含加时/点球或规则不对称，已硬性禁用对冲试算。`,
		};
	}

	const primaryMarket = comparable.find((m) => m.outcome === selection);
	const noLadder = primaryMarket ? syntheticNoAsks(primaryMarket.bids ?? []) : [];
	if (noLadder.length === 0) {
		return { status: "blocked", reason: "对应方向的 Polymarket 买盘（等价互补 No 卖盘）无可用深度。" };
	}

	const feeRate = Math.max(0, primaryMarket?.fee_bps ?? 0) / 10_000;
	const { gross, tax, net } = jingcaiNetPayout(stakeCny, lockedOdds);
	const labelMap: Record<HedgeSelection, string> = { h: "主胜", d: "平局", a: "客胜" };
	const routeLabel = `买 ${labelMap[selection]} No（1 - Bid 合成）`;

	const equalizedShares = net / fxRateCnyPerUsdc;
	const topNoPrice = (noLadder[0]?.price ?? 0.5) + feeRate;
	const breakEvenShares = stakeCny / fxRateCnyPerUsdc / Math.max(0.01, 1 - topNoPrice);

	const eq = buildScheme({
		kind: "equalized_pnl",
		label: "等额锁利",
		routeLabel,
		targetShares: equalizedShares,
		ladder: noLadder,
		stakeCny,
		jcNetPayoutIfHitCny: net,
		fxRateCnyPerUsdc,
		feeRate,
	});
	const be = buildScheme({
		kind: "break_even_stop",
		label: "零亏保本止损",
		routeLabel,
		targetShares: breakEvenShares,
		ladder: noLadder,
		stakeCny,
		jcNetPayoutIfHitCny: net,
		fxRateCnyPerUsdc,
		feeRate,
	});
	if (!eq || !be) {
		return { status: "blocked", reason: "互补侧 L2 挂单深度不足以撮合。" };
	}
	return {
		status: "ready",
		jcGrossPayoutCny: gross,
		jcNetPayoutIfHitCny: net,
		jcTaxCny: tax,
		routeLabel,
		schemes: [eq, be],
	};
}
