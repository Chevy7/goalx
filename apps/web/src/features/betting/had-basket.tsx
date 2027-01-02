import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { TodayFixture } from "../../api/types";
import {
	isPickable,
	type Leg,
	MAX_LEGS,
	makeLeg,
	type PickableFixture,
	type ProbabilitySnapshot,
	type Selection,
	todayProbabilitySnapshot,
} from "../../components/had-quote-ui";
import { basketActions, basketStore, requestIdForLegs, useBasket } from "../../lib/basket-store";
import { submitBasketUnits } from "../../lib/basket-submit";
import { type SlipForm, type SlipFormPlan, slipFormSummary } from "../../lib/combo-engine";
import { invalidateLegQuoteQueries } from "../../lib/query-keys";
import { eligible, selectionSnapshot } from "../../lib/selection-valuation";
import { taxGroupForLegs } from "../../lib/tax-exposure";
import { errorText, TABULAR_NUMS } from "../../lib/ui";
import { createBet } from "./queries";

const SLIP_FORM_STORAGE_KEY = "goalx:slip-form";

function readStoredSlipForm(): SlipForm {
	try {
		return globalThis.localStorage?.getItem(SLIP_FORM_STORAGE_KEY) === "parlay" ? "parlay" : "singles";
	} catch {
		return "singles";
	}
}

function persistSlipForm(form: SlipForm): void {
	try {
		globalThis.localStorage?.setItem(SLIP_FORM_STORAGE_KEY, form);
	} catch {
		// Ignore storage failures.
	}
}

export type ProbabilityAtPick = (fixture: PickableFixture, selection: Selection) => ProbabilitySnapshot | null;

export function useHadBasket(now: number, fixtures: TodayFixture[], probabilityAtPick?: ProbabilityAtPick) {
	const { hadLegs: legs, stake, strategyVersion, mode, hadPending } = useBasket();
	const [basketOpen, setBasketOpen] = useState(false);
	const [message, setMessage] = useState<string | null>(null);
	const [slipForm, setSlipForm] = useState<SlipForm>(readStoredSlipForm);

	function chooseSlipForm(form: SlipForm) {
		if (hadPending) {
			return;
		}
		setSlipForm(form);
		persistSlipForm(form);
	}
	const setLegs = basketActions.setHadLegs;
	const queryClient = useQueryClient();

	const combinedOdds = legs.reduce((acc, leg) => acc * leg.odds, 1);

	const snapshotFor: ProbabilityAtPick =
		probabilityAtPick ??
		((fixture, selection) => {
			const row = fixtures.find((item) => item.fixture_id === fixture.fixture_id);
			return row ? todayProbabilitySnapshot(row, selection) : null;
		});
	const legEv = (leg: Leg): number | null => leg.valuation?.ev_lower ?? null;
	const multiLeg = legs.length >= 2;
	const firstLeg = legs[0];
	const basketAdvice =
		multiLeg && slipForm === "singles" && firstLeg !== undefined
			? {
					ev: legEv(firstLeg),
					odds: firstLeg.odds,
					taxGroup: taxGroupForLegs([firstLeg]),
					pHat: firstLeg.valuation?.p_hat ?? null,
					sigmaP: firstLeg.valuation?.sigma_p ?? null,
					note: "单关注额口径：每注独立（示例第一腿，第二腿同法各算各的）",
				}
			: multiLeg
				? {
						ev: null,
						odds: combinedOdds,
						taxGroup: taxGroupForLegs(legs),
						pHat: null,
						sigmaP: null,
						note: "串关税后下界见整票核价",
					}
				: legs.length === 1 && legs[0] !== undefined
					? {
							ev: legEv(legs[0]),
							odds: legs[0].odds,
							taxGroup: taxGroupForLegs([legs[0]]),
							pHat: legs[0].valuation?.p_hat ?? null,
							sigmaP: legs[0].valuation?.sigma_p ?? null,
							note: "单关税前下界",
						}
					: null;

	const planTicketLegs =
		legs.length === 0 ? null : legs.map((leg) => ({ ev: legEv(leg) ?? 0, stake: Number(stake) || 0 }));
	const planMissingEv = legs.length > 0 && legs.some((leg) => legEv(leg) === null);

	function pick(fixture: PickableFixture, selection: Selection, odds: number) {
		const v = selectionSnapshot(fixture, "had", selection, odds);
		if (!isPickable(fixture, now) || hadPending || (fixture.valuations !== undefined && (!v || !eligible(v, now)))) {
			return;
		}
		const existing = legs.find((leg) => leg.fixture_id === fixture.fixture_id);
		if (existing && existing.selection === selection) {
			setLegs(legs.filter((leg) => leg.fixture_id !== fixture.fixture_id));
			setMessage(null);
			return;
		}
		if (existing) {
			setLegs(
				legs.map((leg) =>
					leg.fixture_id === fixture.fixture_id
						? makeLeg(fixture, selection, odds, snapshotFor(fixture, selection))
						: leg,
				),
			);
			setMessage("同场只能选一腿（竞彩禁同场串关），已替换原选择");
			return;
		}
		if (legs.length >= MAX_LEGS) {
			setMessage(`已达 ${MAX_LEGS}串1 上限——先在选注篮移除一腿`);
			return;
		}
		if (legs.length === 0 && fixture.had_quote && fixture.had_quote.single_eligible !== true) {
			setMessage(`${fixture.match_code} 非单固：只能作为串关第二腿（先选单固场，提交时服务器校验）`);
		} else {
			setMessage(null);
		}
		setLegs([...legs, makeLeg(fixture, selection, odds, snapshotFor(fixture, selection))]);
	}

	function removeLeg(fixtureId: number) {
		if (hadPending) {
			return;
		}
		setLegs(legs.filter((leg) => leg.fixture_id !== fixtureId));
		setMessage(null);
	}

	const createSuggestion = useMutation({
		mutationFn: () => {
			if (legs.some((leg) => !leg.valuation || !eligible(leg.valuation, now))) throw new Error("请先重新估值");
			const strategy = strategyVersion.trim() === "" ? null : strategyVersion.trim();
			const post = (betLegs: Leg[]) =>
				createBet({
					mode,
					stake: Number(stake),
					strategy_version: strategy,
					client_request_id: requestIdForLegs(betLegs),
					legs: betLegs.map((leg) => ({
						fixture_id: leg.fixture_id,
						market_code: "had",
						selection_code: leg.selection,
						locked_odds: leg.odds,
						valuation_id: leg.valuation?.valuation_id ?? null,
					})),
				});
			const singles = slipForm === "singles" && legs.length >= 2;
			return basketStore.withFlight("had", () =>
				submitBasketUnits({
					client: queryClient,
					units: singles ? legs.map((leg) => [leg]) : [legs],
					post,
					successNote: (created, labels) =>
						singles
							? `已建建议 #${created.map((bet) => bet.id).join("、#")}（${created.length} 笔单关：${labels.join("、")}）— 去投注页锁定`
							: `已建建议 #${created[0]?.id}（${legs.length === 1 ? "单关" : `${legs.length}串1`}，${labels[0] ?? ""}）— 去投注页锁定`,
					failureNote: (error, created, index) =>
						singles
							? `第 ${index + 1} 笔失败：${errorText(error)}${created.length > 0 ? `（已建 #${created.map((bet) => bet.id).join("、#")}，失败腿留篮可重试）` : ""}`
							: `建注失败：${errorText(error)}`,
					unitLabel: singles ? (index) => `第 ${index + 1} 笔` : () => "",
					invalidatePriceSource: invalidateLegQuoteQueries,
					replaceLegs: basketActions.replaceHadLegs,
					report: setMessage,
					closeBasket: () => setBasketOpen(false),
				}),
			);
		},
	});

	return {
		legs,
		setLegs,
		hadPending,
		basketOpen,
		setBasketOpen,
		stake,
		setStake: basketActions.setStake,
		strategyVersion,
		setStrategyVersion: basketActions.setStrategyVersion,
		mode,
		setMode: basketActions.setMode,
		message,
		setMessage,
		slipForm,
		chooseSlipForm,
		combinedOdds,
		legEv,
		basketAdvice,
		planTicketLegs,
		planMissingEv,
		pick,
		removeLeg,
		createSuggestion,
	};
}

export type HadBasket = ReturnType<typeof useHadBasket>;

export function SlipFormChooser({
	form,
	onChoose,
	singlesPlan,
	parlayPlan,
	testidPrefix,
	missingEvNote = false,
	disabled = false,
}: {
	form: SlipForm;
	onChoose: (form: SlipForm) => void;
	singlesPlan: SlipFormPlan | null;
	parlayPlan: SlipFormPlan | null;
	testidPrefix: string;
	missingEvNote?: boolean;
	disabled?: boolean;
}) {
	return (
		<div className="space-y-2 rounded-md border border-border p-3" data-testid={`${testidPrefix}-forms`}>
			<div className="flex gap-2" role="radiogroup" aria-label="票型">
				<label className="flex flex-1 cursor-pointer items-center gap-2 rounded border border-border px-2 py-1.5 text-sm has-[:checked]:border-primary">
					<input
						type="radio"
						name={`${testidPrefix}-slip-form`}
						data-testid={`${testidPrefix}-form-singles`}
						checked={form === "singles"}
						disabled={disabled}
						onChange={() => onChoose("singles")}
					/>
					两笔单关
				</label>
				<label className="flex flex-1 cursor-pointer items-center gap-2 rounded border border-border px-2 py-1.5 text-sm has-[:checked]:border-primary">
					<input
						type="radio"
						name={`${testidPrefix}-slip-form`}
						data-testid={`${testidPrefix}-form-parlay`}
						checked={form === "parlay"}
						disabled={disabled}
						onChange={() => onChoose("parlay")}
					/>
					一注 2串1
				</label>
			</div>
			{singlesPlan ? (
				<p
					className={`${TABULAR_NUMS} text-xs text-muted-foreground`}
					data-testid={`${testidPrefix}-form-plan-singles`}
				>
					两笔单关：{slipFormSummary(singlesPlan)}
				</p>
			) : null}
			{parlayPlan ? (
				<p className={`${TABULAR_NUMS} text-xs text-muted-foreground`} data-testid={`${testidPrefix}-form-plan-parlay`}>
					一注 2串1：{slipFormSummary(parlayPlan)}
				</p>
			) : null}
			{missingEvNote ? (
				<p className="text-xs text-warning" data-testid={`${testidPrefix}-form-plan-missing-ev`}>
					部分腿 EV 缺失，预期按 0 估——结构预览，非精确口径
				</p>
			) : null}
		</div>
	);
}
