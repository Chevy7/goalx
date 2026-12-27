import type { QueryClient } from "@tanstack/react-query";
import type { Bet, CurrentQuote } from "../api/goalx";
import { withFreshRequestIds } from "./basket-store";
import { invalidateBets } from "./query-keys";
import { betTermsLabel, conflictRestoreMessage, currentQuotes, type ExistingBetSummary, intentConflict } from "./ui";

/**
 * 篮提交共享环（票 08 续作 / WC-01 扩展）：had 整注/had 逐腿单关/goals 逐腿单关
 * 与统一选注坞共用一个逐单元派发环——created / price_mismatch_409 /
 * intent_conflict_409 / partial_success 四族状态机单一出处。
 */

/** 提交单元腿最小形（幂等键 + 价变失效用的场次键）。 */
export type SubmitLeg = { fixture_id: number; request_id: string };

export interface PriceMismatchInfo<L extends SubmitLeg> {
	readonly created: Bet[];
	readonly failedUnit: L[];
	readonly unsubmittedUnits: L[][];
	readonly quotes: CurrentQuote[];
	readonly unitIndex: number;
}

export interface IntentConflictInfo<L extends SubmitLeg> {
	readonly created: Bet[];
	readonly failedUnit: L[];
	readonly unsubmittedUnits: L[][];
	readonly conflict: ExistingBetSummary;
	readonly unitIndex: number;
}

export type BasketSubmitConfig<L extends SubmitLeg> = {
	client: QueryClient;
	/** 提交单元（票型分叉在调用方：整注一单元 / 单关每腿一单元）。 */
	units: L[][];
	post: (unit: L[], index: number) => Promise<Bet>;
	/** 单元消息内缀（goals 单关「（场次 选项）」；had 两路无）。 */
	infix?: (unit: L[]) => string;
	/** 冲突/价变消息的单元前缀（整注传 () => ""）。 */
	unitLabel?: (index: number, unit: L[]) => string;
	/** 全部单元建成后的成功文案。 */
	successNote: (created: Bet[], labels: string[]) => string;
	/** 普通失败（非冲突非价变）的失败文案。 */
	failureNote: (error: unknown, created: Bet[], index: number) => string;
	/** 价变后价格源失效（goals 额外刷 goals-market；had=今日场次+研究页）。 */
	invalidatePriceSource: (client: QueryClient, fixtureIds: number[]) => void;
	/** 冲突恢复/失败留篮写（提交路径自写，不走冻结门）。 */
	replaceLegs: (legs: L[]) => void;
	report: (message: string) => void;
	closeBasket: () => void;
	/** WC-01: "retain" 保留失败腿与未提交腿原幂等键供一键按新价重试；默认 "clear" 兼容旧篮。 */
	priceMismatchPolicy?: "clear" | "retain";
	onPriceMismatch?: (info: PriceMismatchInfo<L>) => void;
	/** WC-01: "hold" 暂不自动换键以防误点落双注，由 UI 显式确认原注或换新键；默认 "auto-rekey"。 */
	intentConflictPolicy?: "auto-rekey" | "hold";
	onIntentConflict?: (info: IntentConflictInfo<L>) => void;
};

export async function submitBasketUnits<L extends SubmitLeg>(config: BasketSubmitConfig<L>): Promise<void> {
	const { client, units, post } = config;
	const infix = config.infix ?? (() => "");
	const unitLabel = config.unitLabel ?? ((index: number) => `第 ${index + 1} 笔`);
	const allLegs = units.flat();
	if (allLegs.length === 0) {
		return;
	}
	const created: Bet[] = [];
	const labels: string[] = [];
	for (const [index, unit] of units.entries()) {
		try {
			const bet = await post(unit, index);
			created.push(bet);
			labels.push(betTermsLabel(bet));
		} catch (error) {
			const unsubmitted = units.slice(index + 1);
			const conflict = intentConflict(error);
			if (conflict !== null) {
				invalidateBets(client);
				const retained =
					config.intentConflictPolicy === "hold"
						? [...unit, ...unsubmitted.flat()]
						: [...withFreshRequestIds(unit), ...unsubmitted.flat()];
				config.replaceLegs(retained);
				config.onIntentConflict?.({
					created,
					failedUnit: unit,
					unsubmittedUnits: unsubmitted,
					conflict,
					unitIndex: index,
				});
				config.report(
					conflictRestoreMessage(`${unitLabel(index, unit)}${infix(unit)}`, conflict) +
						(created.length > 0 ? `；此前已建 #${created.map((bet) => bet.id).join("、#")}` : ""),
				);
				return;
			}
			const quotes = currentQuotes(error);
			if (quotes !== null && quotes.length > 0) {
				if (created.length > 0) {
					invalidateBets(client);
				}
				config.invalidatePriceSource(
					client,
					allLegs.map((leg) => leg.fixture_id),
				);
				if (config.priceMismatchPolicy === "retain") {
					config.replaceLegs([...unit, ...unsubmitted.flat()]);
					config.onPriceMismatch?.({
						created,
						failedUnit: unit,
						unsubmittedUnits: unsubmitted,
						quotes,
						unitIndex: index,
					});
					const quoteSummary = quotes.map((q) => `最新价 @${q.server_odds.toFixed(2)}`).join("、");
					config.report(
						`${unitLabel(index, unit)}${infix(unit)}报价已变（${quoteSummary}）——` +
							`成功 ${created.length} · 冲突 1 · 未提交 ${unsubmitted.length}` +
							(created.length > 0 ? `（已建 #${created.map((bet) => bet.id).join("、#")}）` : ""),
					);
					return;
				}
				config.replaceLegs([]);
				config.closeBasket();
				config.report(
					`${unitLabel(index, unit)}${infix(unit)}报价已变（${quotes
						.map((q) => `${q.selection_code} → ${q.server_odds.toFixed(2)}`)
						.join(
							"、",
						)}）——已刷新列表${created.length > 0 ? `，已建 #${created.map((bet) => bet.id).join("、#")}` : ""}；请按新价重新选注`,
				);
				return;
			}
			// 普通失败：失败单元起整段留篮（同键重试只补发失败腿）；已成注保留账面
			config.replaceLegs(units.slice(index).flat());
			if (created.length > 0) {
				invalidateBets(client);
			}
			config.report(config.failureNote(error, created, index));
			return;
		}
	}
	config.report(config.successNote(created, labels));
	config.replaceLegs([]);
	config.closeBasket();
	invalidateBets(client);
}
