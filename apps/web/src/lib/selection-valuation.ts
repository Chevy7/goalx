import type { LegRef, PricedSelection, SelectionValuation } from "../api/types";
import type { UnifiedLeg } from "./basket-types";

export type SelectionBook = {
	fixture_id: number;
	valuations?: SelectionValuation[] | undefined;
};

type Key = Pick<UnifiedLeg, "fixture_id" | "market" | "selection" | "odds" | "goal_line">;

function matches(v: SelectionValuation, key: Key): v is PricedSelection {
	return (
		v?.status === "priced" &&
		v.identifiable === true &&
		v.evidence_grade === "A_STRICT_LIVE_PIT" &&
		v.fixture_id === key.fixture_id &&
		v.market_code === key.market &&
		v.selection_code === key.selection &&
		v.quoted_odds === key.odds &&
		v.goal_line === (key.goal_line ?? null) &&
		typeof v.valuation_id === "string" &&
		v.valuation_id.length > 0 &&
		!!v.model_version &&
		!!v.data_version &&
		!!v.quote_version &&
		!!v.calibration_version &&
		!!v.policy_version &&
		[v.p_hat, v.sigma_p, v.p_lower, v.ev_lower].every(Number.isFinite) &&
		v.p_lower >= 0 &&
		v.p_lower <= v.p_hat &&
		v.p_hat < 1 &&
		v.sigma_p >= 0 &&
		v.sigma_p <= 0.5 &&
		Math.abs(v.p_lower * v.quoted_odds - 1 - v.ev_lower) < 1e-8 &&
		Array.isArray(v.reasons)
	);
}

export function eligible(v: SelectionValuation, now: number): v is PricedSelection {
	return (
		v.status === "priced" &&
		!v.reasons.length &&
		v.ev_lower > 0 &&
		(v.single_eligible || v.parlay_eligible) &&
		Date.parse(v.effective_salestop_utc) > now
	);
}

export function selectionSnapshot(
	...[book, market, selection, odds, goal_line = null]: [
		book: SelectionBook,
		market: UnifiedLeg["market"],
		selection: string,
		odds: number,
		goal_line?: number | null,
	]
): PricedSelection | null {
	const key = { fixture_id: book.fixture_id, market, selection, odds, goal_line };
	const hits = book.valuations?.filter((v): v is PricedSelection => matches(v, key));
	return hits?.length === 1 ? (hits[0] ?? null) : null;
}

export function legReference(leg: UnifiedLeg, now: number): LegRef | null {
	const v = leg.valuation;
	if (!v || !matches(v, leg) || !eligible(v, now)) return null;
	return {
		fixture_id: v.fixture_id,
		market_code: v.market_code,
		selection_code: v.selection_code,
		goal_line: v.goal_line,
		quoted_odds: v.quoted_odds,
		valuation_id: v.valuation_id,
	};
}

export function ticketReferences(legs: UnifiedLeg[], now: number): LegRef[] | null {
	const refs: LegRef[] = [];
	for (const leg of legs) {
		const ref = legReference(leg, now);
		if (!ref) return null;
		refs.push(ref);
	}
	return refs.length > 0 ? refs : null;
}

export function formatValuation(v: PricedSelection): string {
	return `点估 ${(100 * v.p_hat).toFixed(2)}% · σ ${(100 * v.sigma_p).toFixed(2)}pp · 下界 ${(100 * v.p_lower).toFixed(2)}% · EV下界 ${v.ev_lower > 0 ? "+" : ""}${(100 * v.ev_lower).toFixed(2)}%`;
}

// --- G5 = Option A: strictly read-only diagnostic references on Unpriced only ---
// Never imported by basket-add, slip submission, or Kelly sizing code paths.

export type UnpricedSelection = Extract<SelectionValuation, { status: "unpriced" }>;
export type DiagnosticMarketReference = NonNullable<UnpricedSelection["diagnostic_reference"]>;

export const DIAGNOSTIC_BLOCKING_LABELS: Record<string, string> = {
	calibration_missing: "待校准认证",
	missing_reference: "缺尖锐锚",
	unverified_anchor: "缺尖锐锚",
	missing_official_receipt: "待官方回执",
	unidentifiable_for_market: "不可识别",
	wide_interval: "不可识别",
	half_anchor_missing: "不可识别",
	invalid_estimate: "不可识别",
};

export function blockingReasonLabel(code: string): string {
	return DIAGNOSTIC_BLOCKING_LABELS[code] ?? "暂不可交易";
}

export function unpricedDiagnosticReference(
	book: SelectionBook,
	market: UnifiedLeg["market"],
	selection: string,
	goal_line: number | null = null,
): DiagnosticMarketReference | null {
	const expectedLine = goal_line ?? null;
	const hits = book.valuations?.filter(
		(v): v is UnpricedSelection =>
			v?.status === "unpriced" &&
			v.fixture_id === book.fixture_id &&
			v.market_code === market &&
			v.selection_code === selection &&
			v.goal_line === expectedLine &&
			v.diagnostic_reference?.scope === "diagnostic_only_never_actionable",
	);
	return hits?.length === 1 ? (hits[0]?.diagnostic_reference ?? null) : null;
}

export function formatDiagnosticDelta(delta: number | null | undefined): string {
	if (delta === null || delta === undefined || !Number.isFinite(delta)) return "—";
	return `${delta >= 0 ? "+" : ""}${(100 * delta).toFixed(1)}%`;
}

export function formatDiagnosticReference(ref: DiagnosticMarketReference): string {
	const prob =
		ref.consensus_prob_point !== null &&
		ref.consensus_prob_point !== undefined &&
		Number.isFinite(ref.consensus_prob_point)
			? `${(100 * ref.consensus_prob_point).toFixed(1)}%`
			: "—";
	const delta = formatDiagnosticDelta(ref.raw_price_delta_pct);
	return `只读诊断（不可下单） · 共识 ${prob} · 参考价差 ${delta} · ${ref.anchor_book_count} 锚 · ${blockingReasonLabel(ref.blocking_reason_code)}`;
}
