import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Copy, Smartphone, Trash2, X } from "lucide-react";
import { useState } from "react";
import {
	type Bet,
	type CompanionLegCandidate,
	type CurrentQuote,
	createBet,
	evaluateTaxCliff,
	fetchBankroll,
	fetchTaxGroupExposure,
	recommendCompanionLegs,
	recommendPortfolioKelly,
	type TaxCliffEvaluation,
} from "../../api/goalx";
import {
	basketActions,
	basketStore,
	removeUnifiedLeg,
	requestIdForLegs,
	selectUnifiedLegs,
	useBasket,
	withFreshRequestIds,
} from "../../lib/basket-store";
import { submitBasketUnits } from "../../lib/basket-submit";
import type { UnifiedLeg } from "../../lib/basket-types";
import {
	bankrollKey,
	companionLegsKey,
	invalidateLegQuoteQueries,
	portfolioKellyKey,
	taxCliffKey,
	taxGroupExposureKey,
} from "../../lib/query-keys";
import {
	areTaxLegsCompatible,
	computeConditionalGroupPrize,
	formatTicketCommand,
	type OpenLiveTaxBetLike,
	taxGroupForLegs,
	unifiedLegsToTaxRefs,
} from "../../lib/tax-exposure";
import { type ExistingBetSummary, errorText, SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";
import { useWorkstation } from "../../lib/workstation-store";
import { ShopExecutionSheet } from "./shop-execution-sheet";
import { TaxCliffMeter } from "./tax-cliff-meter";

const MARKET_BADGE: Record<UnifiedLeg["market"], string> = {
	had: "HAD",
	hhad: "HHAD",
	ttg: "TTG",
	crs: "CRS",
};

function hasDuplicateFixtures(legs: UnifiedLeg[]): boolean {
	return new Set(legs.map((leg) => leg.fixture_id)).size !== legs.length;
}

function maxParlayCap(legs: UnifiedLeg[]): number {
	if (legs.some((leg) => leg.market === "crs")) return 4;
	if (legs.some((leg) => leg.market === "ttg")) return 6;
	return 8;
}

/** Discrete ¥2 × m (m >= 1 integer) constraint enforcement (WC-01 / Ex-A1 invariant). */
export function toDiscreteEvenStake(raw: number): number | null {
	if (!Number.isFinite(raw) || raw < 2) return null;
	const even = Math.floor(raw / 2) * 2;
	return even >= 2 ? even : null;
}

function jointConservativeProb(legs: UnifiedLeg[], isParlay: boolean): number | null {
	if (legs.length === 0) return null;
	if (!isParlay) {
		return legs[0]?.probability ?? null;
	}
	let product = 1;
	for (const leg of legs) {
		if (leg.probability === null || leg.probability === undefined || leg.probability <= 0) {
			return null;
		}
		product *= leg.probability;
	}
	return product;
}

function jointSigmaP(legs: UnifiedLeg[]): number {
	if (legs.length === 0) return 0.015;
	if (legs.length === 1) return legs[0]?.sigma_p ?? 0.015;
	let sumSq = 0;
	for (let i = 0; i < legs.length; i += 1) {
		const sigmaI = legs[i]?.sigma_p ?? 0.015;
		let otherProd = 1;
		for (let j = 0; j < legs.length; j += 1) {
			if (i !== j) {
				otherProd *= legs[j]?.probability ?? 0.5;
			}
		}
		sumSq += (otherProd * sigmaI) ** 2;
	}
	return Math.min(0.5, Math.sqrt(sumSq));
}

function formatApiDetail(error: unknown): string {
	if (error && typeof error === "object" && "detail" in error) {
		const detail = (error as { detail?: unknown }).detail;
		if (typeof detail === "string") return detail;
		if (detail && typeof detail === "object" && "message" in detail) {
			return String((detail as { message: unknown }).message);
		}
		if (Array.isArray(detail) && detail.length > 0) {
			const first = detail[0];
			if (first && typeof first === "object" && "msg" in first) {
				return String((first as { msg: unknown }).msg);
			}
		}
	}
	return errorText(error);
}

function worstZoneSeverity(zone: TaxCliffEvaluation["zone"]): number {
	if (zone === "dead_zone") return 2;
	if (zone === "above_cliff") return 1;
	return 0;
}

function computeUnitExistingPrize(params: {
	openBets: readonly OpenLiveTaxBetLike[];
	units: UnifiedLeg[][];
	unitIndex: number;
	unitStakes: readonly number[];
	mode: "paper" | "live";
}): { taxGroup: string; existingPrize: number } {
	const { openBets, units, unitIndex, unitStakes, mode } = params;
	const unit = units[unitIndex] ?? [];
	const taxGroup = taxGroupForLegs(unit);
	if (mode !== "live") {
		return { taxGroup, existingPrize: 0 };
	}
	const unitRefs = unifiedLegsToTaxRefs(unit);
	let existing = computeConditionalGroupPrize(openBets, taxGroup, unitRefs);
	if (units.length > 1) {
		for (let j = 0; j < unitIndex; j += 1) {
			const priorStake = unitStakes[j] ?? 0;
			if (priorStake <= 0) continue;
			const prior = units[j] ?? [];
			if (taxGroupForLegs(prior) !== taxGroup) continue;
			const priorRefs = unifiedLegsToTaxRefs(prior);
			const compatible = priorRefs.every((pLeg) => unitRefs.every((uLeg) => areTaxLegsCompatible(pLeg, uLeg)));
			if (compatible) {
				const priorOdds = prior.reduce((acc, l) => acc * l.odds, 1);
				const basePrize = Math.round(2 * priorOdds * 100) / 100;
				existing += Math.round(basePrize * Math.floor(priorStake / 2) * 100) / 100;
			}
		}
	}
	return { taxGroup, existingPrize: Math.round(existing * 100) / 100 };
}

function computeWalkAwayFloorFromProb(
	prob: number | null,
	zone: TaxCliffEvaluation["zone"] | undefined,
): number | null {
	if (prob === null || !Number.isFinite(prob) || prob <= 0) return null;
	if (zone === "dead_zone" || zone === "above_cliff") {
		return Number((1 / (prob * 0.8)).toFixed(2));
	}
	return Number((1 / prob).toFixed(2));
}

function applyQuotesToLegs(legs: readonly UnifiedLeg[], quotes: readonly CurrentQuote[]): UnifiedLeg[] {
	return legs.map((leg) => {
		const hit = quotes.find(
			(q) => q.fixture_id === leg.fixture_id && q.selection_code.toLowerCase() === leg.selection.toLowerCase(),
		);
		if (!hit || hit.server_odds <= 1) return leg;
		return {
			...leg,
			odds: hit.server_odds,
			// Preserve leg.request_id verbatim (WC-01 / Ex-A1 stable idempotency invariant)
		};
	});
}

/**
 * 统一计税组选注坞（Ticket 11 / MD-02 / WC-01）。
 *
 * 合并 HAD / HHAD / TTG / CRS 为单一持久化草稿篮，补齐 409 价变留篮一键重试、
 * 409 意图冲突恢复与换键防重、部分成功留篮、2串1 并发组合凯利逐票分配与一键回填。
 */
export function UnifiedSlipDock() {
	const basket = useBasket();
	const workstation = useWorkstation();
	const activeAsOf = workstation.activeAsOf;
	const queryClient = useQueryClient();
	const legs = selectUnifiedLegs(basket);
	const [overrideAccepted, setOverrideAccepted] = useState(false);
	const [kellyRequested, setKellyRequested] = useState(false);
	const [unitStakeOverrides, setUnitStakeOverrides] = useState<Record<string, number>>({});
	const [pendingPriceQuotes, setPendingPriceQuotes] = useState<CurrentQuote[] | null>(null);
	const [pendingConflict, setPendingConflict] = useState<{
		conflict: ExistingBetSummary;
		unitRequestIds: string[];
	} | null>(null);
	const [notice, setNotice] = useState<string | null>(null);
	const [lastCreatedBets, setLastCreatedBets] = useState<Bet[]>([]);
	const [lastCreatedFloors, setLastCreatedFloors] = useState<Record<number, number | null>>({});
	const [activeShopBet, setActiveShopBet] = useState<Bet | null>(null);
	const [shopOpen, setShopOpen] = useState(false);
	const [copyFeedback, setCopyFeedback] = useState<string | null>(null);

	const multiLeg = legs.length >= 2;
	const duplicateFixture = multiLeg && hasDuplicateFixtures(legs);
	const parlayCap = maxParlayCap(legs);
	const overStrategyCap = multiLeg && basket.slipForm === "parlay" && legs.length > Math.min(2, parlayCap);
	const effectiveParlay = multiLeg && basket.slipForm === "parlay" && !duplicateFixture;

	const units: UnifiedLeg[][] = legs.length === 0 ? [] : effectiveParlay ? [legs] : legs.map((leg) => [leg]);

	const stakeNum = Number(basket.stake);
	const stakeValid = Number.isFinite(stakeNum) && stakeNum >= 2 && Number.isInteger(stakeNum) && stakeNum % 2 === 0;
	const stakeQueryVal = Number.isFinite(stakeNum) && stakeNum >= 0 && (stakeNum === 0 || stakeValid) ? stakeNum : null;

	const unitStakes = units.map((unit) => {
		const key = requestIdForLegs(unit) ?? "";
		const override = !effectiveParlay ? (unitStakeOverrides[key] ?? unit[0]?.stake_override) : undefined;
		if (override !== undefined && override >= 2 && override % 2 === 0) {
			return override;
		}
		return stakeQueryVal ?? 0;
	});

	const exposureQuery = useQuery({
		queryKey: taxGroupExposureKey,
		queryFn: fetchTaxGroupExposure,
		enabled: basket.mode === "live",
		staleTime: 10_000,
	});
	const liveOpenBets: readonly OpenLiveTaxBetLike[] =
		basket.mode === "live" ? (exposureQuery.data?.open_bets ?? []) : [];
	const exposureReady = basket.mode !== "live" || (!exposureQuery.isPending && !exposureQuery.isError);

	const unitExposures = units.map((_, idx) =>
		computeUnitExistingPrize({
			openBets: liveOpenBets,
			units,
			unitIndex: idx,
			unitStakes,
			mode: basket.mode,
		}),
	);

	// Evaluate EVERY unit (prevents Leg 2+ in singles mode from sneaking into the dead zone).
	const unitCliffQueries = useQueries({
		queries: units.map((unit, idx) => {
			const unitOdds = unit.map((leg) => leg.odds);
			const unitProb = jointConservativeProb(unit, unit.length >= 2);
			const existingPrize = unitExposures[idx]?.existingPrize ?? 0;
			const effStake = unitStakes[idx] ?? 0;
			return {
				queryKey: taxCliffKey({
					leg_odds: unitOdds,
					stake: effStake,
					same_group_existing_prize: existingPrize,
					conservative_prob: unitProb,
				}),
				queryFn: () =>
					evaluateTaxCliff({
						leg_odds: unitOdds,
						stake: effStake,
						same_group_existing_prize: existingPrize,
						conservative_prob: unitProb,
					}),
				enabled: exposureReady && stakeQueryVal !== null && unitOdds.length > 0 && unitOdds.every((o) => o > 1),
				staleTime: 10_000,
			};
		}),
	});

	// Pick worst-case unit for the visual TaxCliffMeter display.
	let displayUnitIdx = 0;
	let displaySeverity = -1;
	let displayOddsSum = -1;
	for (let i = 0; i < units.length; i += 1) {
		const data = unitCliffQueries[i]?.data;
		const oddsSum = units[i]?.reduce((acc, l) => acc * l.odds, 1) ?? 0;
		const severity = data ? worstZoneSeverity(data.zone) : -1;
		if (severity > displaySeverity || (severity === displaySeverity && oddsSum > displayOddsSum)) {
			displaySeverity = severity;
			displayOddsSum = oddsSum;
			displayUnitIdx = i;
		}
	}
	const displayUnit = units[displayUnitIdx] ?? [];
	const displayLegOdds = displayUnit.map((leg) => leg.odds);
	const displayConsProb = jointConservativeProb(displayUnit, displayUnit.length >= 2);
	const displayExposure = unitExposures[displayUnitIdx] ?? {
		taxGroup: taxGroupForLegs(displayUnit),
		existingPrize: 0,
	};
	const displayStake = unitStakes[displayUnitIdx] ?? (Number.isFinite(stakeNum) && stakeNum >= 0 ? stakeNum : 0);

	const bankrollQuery = useQuery({
		queryKey: bankrollKey,
		queryFn: fetchBankroll,
		enabled: kellyRequested && legs.length > 0,
	});

	const kellyTickets = (() => {
		if (effectiveParlay) {
			const jointProb = jointConservativeProb(legs, true);
			if (jointProb === null || jointProb <= 0 || jointProb >= 1) return [];
			const taxGroup = taxGroupForLegs(legs);
			const existingPrize =
				basket.mode === "live" ? computeConditionalGroupPrize(liveOpenBets, taxGroup, unifiedLegsToTaxRefs(legs)) : 0;
			return [
				{
					ticket_id: requestIdForLegs(legs) ?? "parlay",
					tax_group: taxGroup,
					correlation_group: legs
						.map((l) => `${l.fixture_id}:${l.market}:${l.selection}`)
						.sort()
						.join("|"),
					leg_odds: legs.map((l) => l.odds),
					p_hat: jointProb,
					sigma_p: jointSigmaP(legs),
					existing_group_prize: existingPrize,
				},
			];
		}
		return legs
			.filter(
				(leg) =>
					leg.probability !== null && leg.probability !== undefined && leg.probability > 0 && leg.probability < 1,
			)
			.map((leg) => {
				const taxGroup = taxGroupForLegs([leg]);
				const existingPrize =
					basket.mode === "live"
						? computeConditionalGroupPrize(liveOpenBets, taxGroup, unifiedLegsToTaxRefs([leg]))
						: 0;
				return {
					ticket_id: leg.request_id,
					tax_group: taxGroup,
					correlation_group: `${leg.fixture_id}:${leg.market}:${leg.selection}`,
					leg_odds: [leg.odds],
					p_hat: leg.probability as number,
					sigma_p: leg.sigma_p ?? 0.015,
					existing_group_prize: existingPrize,
				};
			});
	})();

	const bankrollBalance = bankrollQuery.data?.balance ?? 0;
	const kellySignature = `${bankrollBalance}:${kellyTickets
		.map(
			(t) =>
				`${t.ticket_id}@${t.tax_group}:${t.correlation_group}:${t.leg_odds.join("x")}:${t.p_hat}:${t.sigma_p}:${t.existing_group_prize}`,
		)
		.join("|")}`;

	const kellyQuery = useQuery({
		queryKey: portfolioKellyKey(kellySignature),
		queryFn: () =>
			recommendPortfolioKelly({
				bankroll: bankrollBalance,
				tickets: kellyTickets,
				kelly_fraction: 0.25,
				max_single_fraction: 0.05,
				k_conservative: 1.0,
			}),
		enabled:
			exposureReady &&
			kellyRequested &&
			kellyTickets.length > 0 &&
			!bankrollQuery.isPending &&
			!bankrollQuery.isError &&
			bankrollBalance > 0,
		staleTime: 10_000,
	});

	function resolveEffectiveUnitStake(unit: UnifiedLeg[]): number {
		if (!effectiveParlay) {
			const key = requestIdForLegs(unit) ?? "";
			const override = unitStakeOverrides[key] ?? unit[0]?.stake_override;
			if (override !== undefined && override >= 2 && override % 2 === 0) {
				return override;
			}
		}
		return stakeNum;
	}

	const submitMutation = useMutation({
		mutationFn: async (overrideUnits?: UnifiedLeg[][]) => {
			const targetUnits = overrideUnits ?? units;
			if (targetUnits.length === 0) throw new Error("选注篮为空");
			const snapshotFloors = targetUnits.map((unit, idx) => {
				const prob = jointConservativeProb(unit, unit.length >= 2);
				const qData = overrideUnits ? undefined : unitCliffQueries[idx]?.data;
				return qData?.walk_away_odds_floor ?? computeWalkAwayFloorFromProb(prob, qData?.zone);
			});
			await basketStore.withFlight("had", () =>
				submitBasketUnits({
					client: queryClient,
					units: targetUnits,
					priceMismatchPolicy: "retain",
					intentConflictPolicy: "hold",
					post: (unit, idx) => {
						const unitStake = resolveEffectiveUnitStake(unit);
						return createBet({
							mode: basket.mode,
							stake: unitStake,
							strategy_version: basket.strategyVersion.trim() === "" ? null : basket.strategyVersion.trim(),
							client_request_id: requestIdForLegs(unit),
							legs: unit.map((leg) => ({
								fixture_id: leg.fixture_id,
								market_code: leg.market,
								selection_code: leg.selection,
								locked_odds: leg.odds,
								goal_line: leg.goal_line ?? null,
							})),
						}).then((bet) => {
							void idx;
							return bet;
						});
					},
					unitLabel: (index) => (targetUnits.length === 1 ? "" : `第 ${index + 1} 笔`),
					onPriceMismatch: ({ created, quotes }) => {
						setLastCreatedBets(created);
						setPendingPriceQuotes(quotes);
						setPendingConflict(null);
						if (created.length > 0) {
							void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
						}
					},
					onIntentConflict: ({ created, failedUnit, conflict }) => {
						setLastCreatedBets(created);
						setPendingPriceQuotes(null);
						setPendingConflict({
							conflict,
							unitRequestIds: failedUnit.map((l) => l.request_id),
						});
						if (created.length > 0) {
							void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
						}
					},
					successNote: (created, labels) => {
						const floorMap: Record<number, number | null> = {};
						created.forEach((bet, idx) => {
							floorMap[bet.id] = snapshotFloors[idx] ?? null;
						});
						setLastCreatedBets(created);
						setLastCreatedFloors(floorMap);
						setPendingPriceQuotes(null);
						setPendingConflict(null);
						setUnitStakeOverrides({});
						setCopyFeedback(null);
						setOverrideAccepted(false);
						void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
						return `已建建议 #${created.map((b) => b.id).join("、#")}（${labels.join("、")}）`;
					},
					failureNote: (error, created, index) => {
						setLastCreatedBets(created);
						setPendingPriceQuotes(null);
						setPendingConflict(null);
						if (created.length > 0) {
							void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
						}
						return (
							`建注失败：${formatApiDetail(error)}` +
							(created.length > 0
								? `——成功 ${created.length} · 失败 1 · 未提交 ${targetUnits.length - index - 1}，失败/未提交腿留篮可重试`
								: "")
						);
					},
					invalidatePriceSource: (client, fixtureIds) => {
						void client.invalidateQueries({ queryKey: ["goals-market"] });
						invalidateLegQuoteQueries(client, fixtureIds);
					},
					replaceLegs: basketActions.replaceUnifiedLegs,
					report: (message) => setNotice(message),
					closeBasket: () => {
						/* Dock stays visible so user can open ShopExecutionSheet or copy command */
					},
				}),
			);
		},
	});

	function handleRetryWithNewPrice() {
		if (!pendingPriceQuotes || legs.length === 0) return;
		const updatedLegs = applyQuotesToLegs(legs, pendingPriceQuotes);
		basketActions.replaceUnifiedLegs(updatedLegs);
		setPendingPriceQuotes(null);
		const nextUnits: UnifiedLeg[][] = effectiveParlay ? [updatedLegs] : updatedLegs.map((l) => [l]);
		// Re-check simple dead-zone safety before immediate retry; if in dead zone, let TaxCliffMeter block
		const entersDeadZone = nextUnits.some((unit, idx) => {
			const joint = unit.reduce((acc, l) => acc * l.odds, 1);
			const st = resolveEffectiveUnitStake(unit);
			const gross = (Math.round(2 * joint * 100) / 100) * Math.floor(st / 2) + (unitExposures[idx]?.existingPrize ?? 0);
			return gross > 10_000 && gross <= 12_500;
		});
		if (!entersDeadZone) {
			submitMutation.mutate(nextUnits);
		}
	}

	function handleRestoreExistingConflict() {
		if (!pendingConflict) return;
		const dropSet = new Set(pendingConflict.unitRequestIds);
		const remaining = legs.filter((l) => !dropSet.has(l.request_id));
		basketActions.replaceUnifiedLegs(remaining);
		setNotice(`已确认原注 #${pendingConflict.conflict.id} 并从草稿移出，未产生重复注单。`);
		setPendingConflict(null);
	}

	function handleRekeyConflict() {
		if (!pendingConflict) return;
		const rekeySet = new Set(pendingConflict.unitRequestIds);
		const updated = legs.map((l) => (rekeySet.has(l.request_id) ? withFreshRequestIds([l])[0]! : l));
		basketActions.replaceUnifiedLegs(updated);
		setNotice("已为冲突腿分配新幂等键，确认条款后点击「建立投注建议」可另建新注。");
		setPendingConflict(null);
	}

	function handleApplyKellyStakes() {
		const allocations = kellyQuery.data?.allocations ?? [];
		if (allocations.length === 0 || isFrozen) return;
		if (effectiveParlay || allocations.length === 1) {
			const evenStake = toDiscreteEvenStake(allocations[0]?.recommended_stake ?? 0);
			if (evenStake === null) return;
			setUnitStakeOverrides({});
			basketActions.setStake(String(evenStake));
			setOverrideAccepted(false);
			return;
		}
		const overrides: Record<string, number> = {};
		let firstPositive: number | null = null;
		for (const alloc of allocations) {
			const evenStake = toDiscreteEvenStake(alloc.recommended_stake);
			if (evenStake !== null) {
				overrides[alloc.ticket_id] = evenStake;
				if (firstPositive === null) firstPositive = evenStake;
			}
		}
		if (firstPositive === null) return;
		setUnitStakeOverrides(overrides);
		basketActions.setStake(String(firstPositive));
		setOverrideAccepted(false);
	}

	async function handleCopyCommand(bet: Bet) {
		const cmd = formatTicketCommand({
			betId: bet.id,
			legs: bet.legs.map((leg) => ({
				match_code: leg.match_code ?? `场次#${leg.fixture_id}`,
				market: leg.market_code,
				selection: leg.selection_code,
				goal_line: leg.goal_line ?? null,
				odds: leg.locked_odds,
			})),
			stake: bet.stake,
			walkAwayFloor: lastCreatedFloors[bet.id] ?? null,
		});
		try {
			await navigator.clipboard.writeText(cmd);
			setCopyFeedback(`已复制 #${bet.id} 打票口令`);
		} catch {
			setCopyFeedback(cmd);
		}
	}

	const isFrozen = submitMutation.isPending || basket.hadPending || basket.goalsPending;

	// Fail closed: require exposure (in live mode) and EVERY unit evaluated cleanly before enabling submit.
	const allEvaluated =
		exposureReady &&
		units.length > 0 &&
		unitCliffQueries.every((q) => !q.isPending && !q.isError && q.data !== undefined);
	const anyDeadZone = unitCliffQueries.some((q) => q.data?.zone === "dead_zone");
	const anyForbiddenAbove = unitCliffQueries.some(
		(q) => q.data?.zone === "above_cliff" && !q.data.allow_cross_cliff_override,
	);
	const anyAbovePendingOverride = unitCliffQueries.some(
		(q) => q.data?.zone === "above_cliff" && q.data.allow_cross_cliff_override && !overrideAccepted,
	);

	const primaryLeg = legs.length === 1 ? legs[0] : undefined;
	const primaryMarket =
		primaryLeg && (primaryLeg.market === "had" || primaryLeg.market === "hhad") ? primaryLeg.market : null;
	const primarySelection =
		primaryLeg && (primaryLeg.selection === "h" || primaryLeg.selection === "d" || primaryLeg.selection === "a")
			? primaryLeg.selection
			: null;
	const wantsCompanion = Boolean(
		!activeAsOf &&
			primaryLeg &&
			primaryMarket &&
			primarySelection &&
			(primaryLeg.single_eligible === false || basket.slipForm === "parlay") &&
			primaryLeg.probability !== null &&
			primaryLeg.probability !== undefined &&
			primaryLeg.probability > 0 &&
			primaryLeg.odds > 1 &&
			stakeValid,
	);
	const companionSignature = primaryLeg
		? `${primaryLeg.fixture_id}:${primaryLeg.market}:${primaryLeg.selection}:${primaryLeg.goal_line ?? ""}:${primaryLeg.odds}:${primaryLeg.probability ?? ""}:${stakeNum}:${basket.mode}`
		: "";
	const companionQuery = useQuery({
		queryKey: companionLegsKey(companionSignature),
		queryFn: () => {
			if (!primaryLeg || !primaryMarket || !primarySelection) throw new Error("missing primary leg");
			return recommendCompanionLegs({
				primary: {
					fixture_id: primaryLeg.fixture_id,
					market_code: primaryMarket,
					selection_code: primarySelection,
					goal_line: primaryLeg.goal_line ?? null,
					odds: primaryLeg.odds,
					p_conservative: primaryLeg.probability as number,
				},
				stake: stakeNum,
				mode: basket.mode,
				top_k: 3,
			});
		},
		enabled: wantsCompanion,
		staleTime: 15_000,
	});
	const companionCandidates = companionQuery.data?.candidates ?? [];

	function addCompanionCandidate(cand: CompanionLegCandidate) {
		if (isFrozen) return;
		const reqId = `companion-${cand.fixture_id}-${cand.market_code}-${cand.selection_code}-${cand.goal_line ?? 0}`;
		const selLabel =
			SELECTION_LABELS[cand.selection_code.toLowerCase() as keyof typeof SELECTION_LABELS] ?? cand.selection_code;
		if (cand.market_code === "had") {
			const sel = cand.selection_code.toLowerCase();
			if (sel === "h" || sel === "d" || sel === "a") {
				basketActions.setHadLegs([
					...basket.hadLegs.filter((l) => l.fixture_id !== cand.fixture_id),
					{
						fixture_id: cand.fixture_id,
						match_code: cand.match_code,
						business_date: cand.business_date,
						home_team: cand.home_team,
						away_team: cand.away_team,
						kickoff_utc: cand.kickoff_utc,
						selection: sel,
						odds: cand.odds,
						single_eligible: cand.is_single,
						request_id: reqId,
						probability: {
							value: cand.p_conservative,
							source: "today-list:eu_prob",
							at: null,
						},
					},
				]);
			}
		} else if (cand.market_code === "hhad") {
			basketActions.toggleHhadLeg({
				fixture_id: cand.fixture_id,
				match_code: cand.match_code,
				business_date: cand.business_date,
				home_team: cand.home_team,
				away_team: cand.away_team,
				kickoff_utc: cand.kickoff_utc,
				market: "hhad",
				selection: cand.selection_code.toLowerCase(),
				goal_line: cand.goal_line ?? null,
				label: `让球${(cand.goal_line ?? 0) > 0 ? `+${cand.goal_line}` : (cand.goal_line ?? 0)} ${selLabel}`,
				odds: cand.odds,
				single_eligible: cand.is_single,
				probability: cand.p_conservative,
				sigma_p: null,
				request_id: reqId,
			});
		} else if (cand.market_code === "ttg" || cand.market_code === "crs") {
			basketActions.setGoalsLegs([
				...basket.goalsLegs.filter((l) => l.fixture_id !== cand.fixture_id),
				{
					fixture_id: cand.fixture_id,
					match_code: cand.match_code,
					business_date: cand.business_date,
					home_team: cand.home_team,
					away_team: cand.away_team,
					kickoff_utc: cand.kickoff_utc,
					market: cand.market_code,
					selection: cand.selection_code,
					label: `${cand.market_code.toUpperCase()} ${cand.selection_code}`,
					odds: cand.odds,
					ev: cand.joint_after_tax_ev_lower,
					request_id: reqId,
				},
			]);
		}
		basketActions.setSlipForm("parlay");
	}

	const hasPositiveKellyAllocation = (kellyQuery.data?.allocations ?? []).some(
		(a) => toDiscreteEvenStake(a.recommended_stake) !== null,
	);

	const cannotSubmit =
		Boolean(activeAsOf) ||
		Boolean(pendingConflict) ||
		legs.length === 0 ||
		!stakeValid ||
		(duplicateFixture && basket.slipForm === "parlay") ||
		overStrategyCap ||
		!exposureReady ||
		!allEvaluated ||
		anyDeadZone ||
		anyForbiddenAbove ||
		anyAbovePendingOverride ||
		isFrozen;

	return (
		<div data-testid="unified-slip-dock" className="space-y-3 text-xs">
			<div className="flex items-center justify-between text-muted-foreground">
				<span>当前账本视角</span>
				<span className="rounded border border-border bg-card px-1.5 py-0.5 font-medium text-foreground">
					{basket.mode === "live" ? "真金实盘" : "纸面模拟"}
				</span>
			</div>

			{basket.mode === "live" && exposureQuery.isError ? (
				<p
					data-testid="tax-exposure-error"
					className="rounded border border-destructive/50 bg-destructive/10 p-2 text-[11px] text-destructive"
				>
					在途计税组敞口读取失败，已锁定提交以防越过万元税阶红线。
				</p>
			) : null}

			{legs.length === 0 ? (
				<p className="rounded-md border border-dashed border-border p-3 text-muted-foreground">
					统一选注坞为空（支持 HAD / HHAD / TTG / CRS）。点击任一盘面赔率即可加入草稿。
				</p>
			) : (
				<>
					<div className="flex items-center justify-between">
						<span className={`font-medium text-foreground ${TABULAR_NUMS}`}>已选 {legs.length} 腿</span>
						<button
							type="button"
							data-testid="unified-slip-clear"
							disabled={isFrozen}
							onClick={() => {
								basketActions.clearUnifiedLegs();
								setUnitStakeOverrides({});
								setPendingPriceQuotes(null);
								setPendingConflict(null);
								setOverrideAccepted(false);
								setNotice(null);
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
								(q) =>
									q.fixture_id === leg.fixture_id && q.selection_code.toLowerCase() === leg.selection.toLowerCase(),
							);
							const legOverride = !effectiveParlay
								? (unitStakeOverrides[leg.request_id] ?? leg.stake_override)
								: undefined;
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
												<span
													className={`rounded bg-info/10 px-1 py-0.5 font-mono text-[10px] text-info ${TABULAR_NUMS}`}
												>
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
									</p>
								</li>
							);
						})}
					</ul>

					{multiLeg ? (
						<fieldset className="grid grid-cols-2 gap-1" aria-label="票型选择">
							<button
								type="button"
								disabled={isFrozen}
								aria-pressed={basket.slipForm === "singles"}
								data-testid="slip-form-singles"
								onClick={() => {
									basketActions.setSlipForm("singles");
									setOverrideAccepted(false);
								}}
								className={
									basket.slipForm === "singles"
										? "rounded border border-primary bg-primary px-2 py-1 font-medium text-primary-foreground"
										: "rounded border border-border bg-card px-2 py-1 text-muted-foreground hover:text-foreground"
								}
							>
								多笔单关
							</button>
							<button
								type="button"
								disabled={isFrozen}
								aria-pressed={basket.slipForm === "parlay"}
								data-testid="slip-form-parlay"
								onClick={() => {
									basketActions.setSlipForm("parlay");
									setUnitStakeOverrides({});
									setOverrideAccepted(false);
								}}
								className={
									basket.slipForm === "parlay"
										? "rounded border border-primary bg-primary px-2 py-1 font-medium text-primary-foreground"
										: "rounded border border-border bg-card px-2 py-1 text-muted-foreground hover:text-foreground"
								}
							>
								一注 {legs.length}串1
							</button>
						</fieldset>
					) : null}

					{duplicateFixture && basket.slipForm === "parlay" ? (
						<p className="rounded border border-destructive/50 bg-destructive/10 p-2 text-[11px] text-destructive">
							竞彩禁止同场串关，请切换为多笔单关或移除重复场次。
						</p>
					) : null}

					{overStrategyCap ? (
						<p className="rounded border border-warning/50 bg-warning/10 p-2 text-[11px] text-foreground">
							当前策略上限为 2串1（本玩法物理上限 {parlayCap} 腿）。
						</p>
					) : null}

					<label className="block space-y-1">
						<span className="text-[11px] text-muted-foreground">单注金额（¥2 × 倍数，偶数整数元）</span>
						<input
							type="number"
							min={2}
							step={2}
							disabled={isFrozen}
							data-testid="unified-slip-stake"
							value={basket.stake}
							onChange={(event) => {
								setUnitStakeOverrides({});
								basketActions.setStake(event.target.value);
								setOverrideAccepted(false);
							}}
							className={`w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground ${TABULAR_NUMS}`}
						/>
					</label>

					<TaxCliffMeter
						legOdds={displayLegOdds}
						stake={displayStake}
						sameGroupExistingPrize={displayExposure.existingPrize}
						conservativeProb={displayConsProb}
						mode={basket.mode}
						taxGroup={displayExposure.taxGroup}
						overrideAccepted={overrideAccepted}
						onOverrideChange={setOverrideAccepted}
						onSnapToCap={(cap) => {
							setUnitStakeOverrides({});
							basketActions.setStake(String(cap));
							setOverrideAccepted(false);
						}}
					/>

					<div className="space-y-1.5 rounded-md border border-border bg-card p-2">
						<div className="flex items-center justify-between">
							<span className="text-[11px] font-medium text-foreground">Baker-McHale 并发组合凯利</span>
							<button
								type="button"
								data-testid="unified-slip-kelly-btn"
								onClick={() => setKellyRequested(true)}
								className="rounded border border-border bg-surface-2 px-2 py-0.5 text-[11px] text-foreground hover:bg-muted"
							>
								试算
							</button>
						</div>
						{kellyRequested ? (
							kellyTickets.length === 0 ? (
								<p className="text-[11px] text-muted-foreground">缺少入篮概率快照，暂无法求解并发凯利。</p>
							) : bankrollQuery.isPending ? (
								<p className="text-[11px] text-muted-foreground">读取资金池…</p>
							) : bankrollQuery.isError ? (
								<p data-testid="unified-slip-kelly-error" className="text-[11px] text-destructive">
									资金池读取失败，无法计算并发凯利（不伪造余额）。
								</p>
							) : bankrollBalance <= 0 ? (
								<p data-testid="unified-slip-kelly-unfunded" className="text-[11px] text-muted-foreground">
									资金池尚未入金（余额 ¥0），暂不给出凯利注额。
								</p>
							) : kellyQuery.isPending ? (
								<p className="text-[11px] text-muted-foreground">求解中…</p>
							) : kellyQuery.data ? (
								<div data-testid="unified-slip-kelly-result" className={`space-y-1.5 text-[11px] ${TABULAR_NUMS}`}>
									<p className="text-muted-foreground">
										总建议{" "}
										<strong className="font-mono text-foreground">¥{kellyQuery.data.total_stake.toFixed(0)}</strong>
										{" · "}期望税负 ¥{kellyQuery.data.expected_tax.toFixed(2)}
									</p>
									{kellyQuery.data.allocations.length > 0 ? (
										<ul
											className="space-y-1 rounded border border-border bg-surface-1 p-1.5"
											data-testid="kelly-allocations"
										>
											{kellyQuery.data.allocations.map((alloc, idx) => (
												<li key={alloc.ticket_id} className="flex items-center justify-between gap-2">
													<span className="truncate text-muted-foreground">
														{effectiveParlay
															? `${legs.length}串1 @${alloc.joint_odds.toFixed(2)}`
															: `票 ${idx + 1} @${alloc.joint_odds.toFixed(2)}`}
													</span>
													<span className="font-mono font-medium text-foreground">
														¥{alloc.recommended_stake.toFixed(0)}
													</span>
												</li>
											))}
										</ul>
									) : null}
									<div className="flex items-center justify-between gap-2">
										<span className="text-muted-foreground">
											方法：{kellyQuery.data.method === "exact_joint" ? "精确联合分布" : "前10联合+逐组封顶"}
										</span>
										<button
											type="button"
											data-testid="unified-slip-kelly-apply"
											disabled={!hasPositiveKellyAllocation || isFrozen}
											onClick={handleApplyKellyStakes}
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

					{wantsCompanion ? (
						<div
							data-testid="companion-leg-recommendations"
							className="space-y-1.5 rounded-md border border-border bg-surface-1 p-2"
						>
							<div className="flex items-center justify-between">
								<span className="text-[11px] font-medium text-foreground">2串1 低摩擦伴侣腿推荐</span>
								<span className="text-[10px] text-muted-foreground">税后 EV_lower</span>
							</div>
							{companionQuery.isPending ? (
								<p className="text-[11px] text-muted-foreground">筛选低抽水伴侣腿…</p>
							) : companionCandidates.length > 0 ? (
								<ul className="space-y-1.5">
									{companionCandidates.map((cand) => (
										<li
											key={`${cand.fixture_id}-${cand.market_code}-${cand.selection_code}-${cand.goal_line ?? 0}`}
											data-testid={`companion-cand-${cand.fixture_id}`}
											className="rounded border border-border bg-card p-2"
										>
											<div className="flex items-center justify-between gap-1">
												<span className="truncate font-medium text-foreground">
													{cand.match_code} · {cand.home_team} vs {cand.away_team}
												</span>
												<span className={`shrink-0 font-mono text-foreground ${TABULAR_NUMS}`}>
													@{cand.odds.toFixed(2)}
												</span>
											</div>
											<div className={`mt-1 flex flex-wrap items-center gap-1.5 text-[10px] ${TABULAR_NUMS}`}>
												<span className="rounded bg-surface-2 px-1 py-0.5 text-foreground">
													{cand.market_code.toUpperCase()} {cand.selection_code}
												</span>
												<span className="text-muted-foreground">摩擦 {(cand.leg_friction * 100).toFixed(1)}%</span>
												<span
													className={
														cand.joint_after_tax_ev_lower > 0 ? "font-medium text-profit" : "text-muted-foreground"
													}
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
												onClick={() => addCompanionCandidate(cand)}
												className="mt-1.5 w-full rounded border border-border bg-surface-2 py-1 text-[11px] font-medium text-foreground hover:bg-muted disabled:opacity-50"
											>
												配成 2串1
											</button>
										</li>
									))}
								</ul>
							) : (
								<p className="text-[11px] text-muted-foreground">
									{companionQuery.data?.empty_reason ?? "当前暂无满足尖锐锚与摩擦阈值的伴侣腿。"}
								</p>
							)}
						</div>
					) : null}

					{activeAsOf ? (
						<p
							data-testid="unified-slip-pit-lock"
							className="rounded border border-warning/50 bg-warning/15 p-2 text-[11px] font-medium text-foreground"
						>
							PIT 历史回放态已锁定建注，退出回放回到实时后方可提交。
						</p>
					) : null}

					<button
						type="button"
						data-testid="unified-slip-submit"
						disabled={cannotSubmit}
						onClick={() => submitMutation.mutate(undefined)}
						className="w-full rounded-md bg-primary px-3 py-1.5 text-center text-xs font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
					>
						{activeAsOf ? "PIT 回放态已锁定" : isFrozen ? "提交中…" : "建立投注建议"}
					</button>
				</>
			)}

			{notice ? (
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
							onClick={handleRetryWithNewPrice}
							className="w-full rounded border border-primary bg-primary px-2.5 py-1 text-[11px] font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
						>
							按新价重试（保留原幂等键）
						</button>
					) : null}
					{pendingConflict ? (
						<div className="grid grid-cols-2 gap-1.5">
							<button
								type="button"
								data-testid="unified-slip-restore-conflict"
								disabled={isFrozen}
								onClick={handleRestoreExistingConflict}
								className="rounded border border-primary bg-primary px-2 py-1 text-[11px] font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
							>
								恢复原注并移出
							</button>
							<button
								type="button"
								data-testid="unified-slip-rekey-conflict"
								disabled={isFrozen}
								onClick={handleRekeyConflict}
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
										onClick={() => {
											setActiveShopBet(bet);
											setShopOpen(true);
										}}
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
										onClick={() => void handleCopyCommand(bet)}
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
			) : null}

			<Link
				to="/portfolio"
				search={{ tab: "lifecycle" }}
				className="block w-full rounded-md border border-border bg-card px-3 py-1.5 text-center text-xs font-medium text-foreground hover:bg-muted"
			>
				前往票据与账本锁单 / 打票卡
			</Link>

			<ShopExecutionSheet
				bet={activeShopBet}
				open={shopOpen}
				onOpenChange={setShopOpen}
				onRecorded={(msg) => setNotice(msg)}
			/>
		</div>
	);
}
