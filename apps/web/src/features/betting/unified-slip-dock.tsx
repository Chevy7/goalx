import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import type { Bet, CurrentQuote } from "../../api/types";
import {
	basketActions,
	basketStore,
	requestIdForLegs,
	selectUnifiedLegs,
	useBasket,
	withFreshRequestIds,
} from "../../lib/basket-store";
import { submitBasketUnits } from "../../lib/basket-submit";
import type { UnifiedLeg } from "../../lib/basket-types";
import { invalidateLegQuoteQueries, taxGroupExposureKey } from "../../lib/query-keys";
import { eligible, legReference, selectionSnapshot, ticketReferences } from "../../lib/selection-valuation";
import { formatTicketCommand, type OpenLiveTaxBetLike, taxGroupForLegs } from "../../lib/tax-exposure";
import { type ExistingBetSummary, TABULAR_NUMS } from "../../lib/ui";
import { useNow } from "../../lib/use-now";
import { useWorkstation } from "../../lib/workstation-store";
import { ParlayOptimizeHints } from "./parlay-optimize-hints";
import {
	bankrollQueryOptions,
	companionLegsQueryOptions,
	createBet,
	fetchFixtureResearchForSlip as fetchFixtureResearch,
	parlayOptimizeQueryOptions,
	portfolioKellyQueryOptions,
	quoteTicket,
	taxGroupExposureQueryOptions,
} from "./queries";
import { ShopExecutionSheet } from "./shop-execution-sheet";
import { SlipCompanionCard, SlipNoticeBanner } from "./slip-companion-card";
import {
	applyQuotesToLegs,
	buildParlayOptimizeLegs,
	computeUnitExistingPrize,
	formatApiDetail,
	hasDuplicateFixtures,
	maxParlayCap,
	stageCompanionCandidate,
	toDiscreteEvenStake,
	worstZoneSeverity,
} from "./slip-dock-math";
import { SlipKellyCard } from "./slip-kelly-card";
import { SlipLegsList } from "./slip-legs-list";
import { bankrollForAdvice, StakeAdviceNote } from "./stake-advice";
import { TaxCliffMeter } from "./tax-cliff-meter";

export { toDiscreteEvenStake };

/**
 * 统一计税组选注坞（Ticket 11 / MD-02 / WC-01）。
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

	const now = useNow();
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
		return override !== undefined && override >= 2 && override % 2 === 0 ? override : (stakeQueryVal ?? 0);
	});

	const exposureQuery = useQuery(taxGroupExposureQueryOptions({ enabled: basket.mode === "live", staleTime: 10_000 }));
	const liveOpenBets: readonly OpenLiveTaxBetLike[] =
		basket.mode === "live" ? (exposureQuery.data?.open_bets ?? []) : [];
	const exposureReady = basket.mode !== "live" || (!exposureQuery.isPending && !exposureQuery.isError);
	const unitExposures = units.map((_, idx) =>
		computeUnitExistingPrize({ openBets: liveOpenBets, units, unitIndex: idx, unitStakes, mode: basket.mode }),
	);

	const references = units.map((unit) => ticketReferences(unit, now));
	const needsValuation = references.some((refs) => refs === null);
	const unitCliffQueries = useQueries({
		queries: units.map((unit, idx) => {
			const refs = references[idx];
			const ticket_id = requestIdForLegs(unit) ?? "single";
			const stake = unitStakes[idx] ?? 0;
			return {
				queryKey: ["ticket-valuation", ticket_id, refs, stake, basket.mode, unitExposures[idx]?.existingPrize],
				queryFn: async () => {
					if (!refs) throw new Error("请先重新估值");
					const q = await quoteTicket({ ticket_id, legs: refs, stake, mode: basket.mode });
					if (q.valuation_ids.length !== refs.length || refs.some((ref, i) => ref.valuation_id !== q.valuation_ids[i]))
						throw new Error("报价版本已变");
					return { ...q.cliff, after_tax_ev: q.after_tax_lower, p_lower: q.p_lower, reasons: q.reasons };
				},
				enabled: !activeAsOf && !!refs && exposureReady && stakeValid && stake >= 2,
				retry: false,
				staleTime: 10_000,
			};
		}),
	});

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
	const displayQuote = unitCliffQueries[displayUnitIdx]?.data;
	const displayExposure = unitExposures[displayUnitIdx] ?? { taxGroup: taxGroupForLegs(displayUnit), existingPrize: 0 };
	const displayStake = unitStakes[displayUnitIdx] ?? (Number.isFinite(stakeNum) && stakeNum >= 0 ? stakeNum : 0);

	const bankrollQuery = useQuery(
		bankrollQueryOptions({ enabled: (kellyRequested || legs.length === 1) && legs.length > 0 }),
	);
	const kellyTickets = needsValuation
		? []
		: units.flatMap((unit, idx) => {
				const refs = references[idx];
				return refs ? [{ ticket_id: requestIdForLegs(unit) ?? "single", legs: refs }] : [];
			});
	const bankrollBalance = bankrollQuery.data?.balance ?? 0;
	const kellySignature = JSON.stringify([bankrollBalance, kellyTickets, basket.mode, unitExposures]);
	const kellyQuery = useQuery(
		portfolioKellyQueryOptions({
			signature: kellySignature,
			payload: { tickets: kellyTickets, mode: basket.mode },
			enabled:
				!activeAsOf &&
				exposureReady &&
				kellyRequested &&
				kellyTickets.length > 0 &&
				!bankrollQuery.isPending &&
				!bankrollQuery.isError &&
				bankrollBalance > 0,
			staleTime: 10_000,
			retry: false,
		}),
	);

	const primaryLeg = legs.length === 1 ? legs[0] : undefined;
	const primary = primaryLeg && legReference(primaryLeg, now);
	const wantsCompanion = Boolean(
		!activeAsOf &&
			primaryLeg &&
			primary &&
			(primaryLeg.single_eligible === false || basket.slipForm === "parlay") &&
			stakeValid,
	);
	const companionQuery = useQuery(
		companionLegsQueryOptions({
			signature: JSON.stringify([primary, stakeNum, basket.mode]),
			payload: {
				primary: primary ?? {
					fixture_id: 0,
					market_code: "had",
					selection_code: "h",
					goal_line: null,
					quoted_odds: 2,
					valuation_id: "",
				},
				stake: stakeNum,
				mode: basket.mode,
				top_k: 3,
			},
			enabled: wantsCompanion && Boolean(primary),
			staleTime: 15_000,
		}),
	);

	const parlayOptimizeLegs = buildParlayOptimizeLegs(legs);
	const parlayOptimizeQuery = useQuery(
		parlayOptimizeQueryOptions({
			signature: JSON.stringify([basket.mode, stakeNum, parlayOptimizeLegs]),
			payload: {
				mode: basket.mode,
				stake_yuan: stakeNum,
				bankroll_yuan: bankrollBalance > 0 ? bankrollBalance : 10_000,
				rho_stress: 0,
				legs: parlayOptimizeLegs,
			},
			enabled: !activeAsOf && stakeValid && parlayOptimizeLegs.length >= 2,
			staleTime: 15_000,
			retry: false,
		}),
	);
	const matchedParlays = parlayOptimizeQuery.data?.matched_parlays ?? [];
	const crossPoolChecks = parlayOptimizeQuery.data?.cross_pool_checks ?? [];
	const activeMatchedParlay = matchedParlays[0] ?? null;

	function resolveEffectiveUnitStake(unit: UnifiedLeg[]): number {
		if (!effectiveParlay) {
			const key = requestIdForLegs(unit) ?? "";
			const override = unitStakeOverrides[key] ?? unit[0]?.stake_override;
			if (override !== undefined && override >= 2 && override % 2 === 0) return override;
		}
		return stakeNum;
	}

	const submitMutation = useMutation({
		mutationFn: async () => {
			if (!units.length || needsValuation || units.some((unit) => !ticketReferences(unit, Date.now())))
				throw new Error("请先重新估值");
			const snapshotFloors = unitCliffQueries.map((q) => q.data?.walk_away_odds_floor ?? null);
			await basketStore.withFlight("had", () =>
				submitBasketUnits({
					client: queryClient,
					units,
					priceMismatchPolicy: "retain",
					intentConflictPolicy: "hold",
					post: (unit) =>
						createBet({
							mode: basket.mode,
							stake: resolveEffectiveUnitStake(unit),
							strategy_version: basket.strategyVersion.trim() === "" ? null : basket.strategyVersion.trim(),
							client_request_id: requestIdForLegs(unit),
							legs: unit.map((leg) => ({
								fixture_id: leg.fixture_id,
								market_code: leg.market,
								selection_code: leg.selection,
								locked_odds: leg.odds,
								valuation_id: leg.valuation?.valuation_id ?? null,
								goal_line: leg.goal_line ?? null,
							})),
						}),
					unitLabel: (index) => (units.length === 1 ? "" : `第 ${index + 1} 笔`),
					onPriceMismatch: ({ created, quotes }) => {
						setLastCreatedBets(created);
						setPendingPriceQuotes(quotes);
						setPendingConflict(null);
						if (created.length > 0) void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
					},
					onIntentConflict: ({ created, failedUnit, conflict }) => {
						setLastCreatedBets(created);
						setPendingPriceQuotes(null);
						setPendingConflict({ conflict, unitRequestIds: failedUnit.map((l) => l.request_id) });
						if (created.length > 0) void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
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
						if (created.length > 0) void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
						return (
							`建注失败：${formatApiDetail(error)}` +
							(created.length > 0
								? `——成功 ${created.length} · 失败 1 · 未提交 ${units.length - index - 1}，失败/未提交腿留篮可重试`
								: "")
						);
					},
					invalidatePriceSource: (client, fixtureIds) => {
						void client.invalidateQueries({ queryKey: ["goals-market"] });
						invalidateLegQuoteQueries(client, fixtureIds);
					},
					replaceLegs: basketActions.replaceUnifiedLegs,
					report: (message) => setNotice(message),
					closeBasket: () => {},
				}),
			);
		},
	});

	const refresh = useMutation({
		mutationFn: async () =>
			basketStore.withFlight("had", async () => {
				const expected = pendingPriceQuotes ? applyQuotesToLegs(legs, pendingPriceQuotes) : legs;
				const ids = [...new Set(expected.map((leg) => leg.fixture_id))];
				const pages = await Promise.all(ids.map((id) => fetchFixtureResearch(id)));
				const next = expected.map((leg) => {
					const page = pages.find((p) => p.fixture_id === leg.fixture_id);
					const v = page && selectionSnapshot(page, leg.market, leg.selection, leg.odds, leg.goal_line);
					if (!v || !eligible(v, Date.now())) throw new Error("原选项、价格或证据已失效，请返回盘口重新选择");
					return { ...leg, valuation: v, single_eligible: v.single_eligible };
				});
				basketActions.replaceUnifiedLegs(next);
				setPendingPriceQuotes(null);
				setOverrideAccepted(false);
				setUnitStakeOverrides({});
				setKellyRequested(false);
				await queryClient.invalidateQueries({ queryKey: ["ticket-valuation"] });
			}),
	});

	const isFrozen = refresh.isPending || submitMutation.isPending || basket.hadPending || basket.goalsPending;
	const allEvaluated =
		exposureReady &&
		units.length > 0 &&
		!needsValuation &&
		unitCliffQueries.every((q) => !q.isPending && !q.isError && q.data?.reasons.length === 0);
	const anyBlocked = unitCliffQueries.some(
		(q) =>
			q.data?.zone === "dead_zone" ||
			(q.data?.zone === "above_cliff" && (!q.data.allow_cross_cliff_override || !overrideAccepted)),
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
		anyBlocked ||
		isFrozen;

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
			setCopyFeedback(`已复制 #${bet.id} 打票口令：${cmd}`);
		} catch {
			setCopyFeedback(cmd);
		}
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
					<SlipLegsList
						legs={legs}
						effectiveParlay={effectiveParlay}
						unitStakeOverrides={unitStakeOverrides}
						pendingPriceQuotes={pendingPriceQuotes}
						now={now}
						isFrozen={isFrozen}
						onClear={() => {
							setUnitStakeOverrides({});
							setPendingPriceQuotes(null);
							setPendingConflict(null);
							setOverrideAccepted(false);
							setNotice(null);
						}}
					/>
					{needsValuation || unitCliffQueries.some((q) => q.isError) ? (
						<div role="status" className="space-y-1 text-warning">
							<p>
								估值缺失或已过期，已保留原选项和报价。
								{unitCliffQueries.some((q) => q.isError) ? (
									<span data-testid="tax-cliff-error">整票核价失败</span>
								) : null}
							</p>
							{!pendingPriceQuotes ? (
								<button
									type="button"
									disabled={isFrozen || !!activeAsOf}
									className="underline"
									onClick={() => refresh.mutate()}
								>
									重新估值
								</button>
							) : null}
						</div>
					) : null}
					{refresh.isError ? <p role="alert">{formatApiDetail(refresh.error)}</p> : null}
					{unitCliffQueries.map((q, i) =>
						q.data?.reasons.length ? (
							<p key={units[i]?.[0]?.request_id} className="text-warning">
								整票未通过 · {q.data.reasons.join(" / ")}
							</p>
						) : null,
					)}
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
					{primaryLeg ? (
						<StakeAdviceNote
							mode={basket.mode}
							bankroll={bankrollForAdvice(bankrollQuery)}
							ev={primaryLeg.valuation?.ev_lower ?? null}
							odds={primaryLeg.odds}
							taxGroup={taxGroupForLegs([primaryLeg])}
							pHat={primaryLeg.valuation?.p_hat ?? null}
							sigmaP={primaryLeg.valuation?.sigma_p ?? null}
							note="单关税前下界"
							testid="unified-slip-stake-advice"
						/>
					) : null}
					<TaxCliffMeter
						legOdds={displayUnit.map((leg) => leg.odds)}
						stake={displayStake}
						sameGroupExistingPrize={displayExposure.existingPrize}
						authoritative={displayQuote ?? null}
						conservativeProb={displayQuote?.p_lower ?? null}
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
					<SlipKellyCard
						kellyRequested={kellyRequested}
						kellyTicketsCount={kellyTickets.length}
						bankrollPending={bankrollQuery.isPending}
						bankrollError={bankrollQuery.isError}
						bankrollBalance={bankrollBalance}
						kellyPending={kellyQuery.isPending}
						kellyError={kellyQuery.error}
						kellyData={kellyQuery.data}
						effectiveParlay={effectiveParlay}
						legsCount={legs.length}
						isFrozen={isFrozen}
						onRequestKelly={() => setKellyRequested(true)}
						onApplyKellyStakes={handleApplyKellyStakes}
					/>
					{parlayOptimizeQuery.data ? (
						<ParlayOptimizeHints crossPoolChecks={crossPoolChecks} matchedParlays={matchedParlays} />
					) : null}
					{wantsCompanion ? (
						<SlipCompanionCard
							isPending={companionQuery.isPending}
							candidates={companionQuery.data?.candidates ?? []}
							emptyReason={companionQuery.data?.empty_reason}
							isFrozen={isFrozen}
							onAddCandidate={(cand) => !isFrozen && stageCompanionCandidate(cand, basket)}
						/>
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
						onClick={() => submitMutation.mutate()}
						className="w-full rounded-md bg-primary px-3 py-1.5 text-center text-xs font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
					>
						{activeAsOf ? "PIT 回放态已锁定" : isFrozen ? "提交中…" : "建立投注建议"}
					</button>
				</>
			)}
			{notice ? (
				<SlipNoticeBanner
					notice={notice}
					pendingPriceQuotes={pendingPriceQuotes}
					hasPendingConflict={Boolean(pendingConflict)}
					lastCreatedBets={lastCreatedBets}
					copyFeedback={copyFeedback}
					isFrozen={isFrozen}
					onRefreshNewPrice={() => refresh.mutate()}
					onRestoreConflict={() => {
						if (!pendingConflict) return;
						const dropSet = new Set(pendingConflict.unitRequestIds);
						basketActions.replaceUnifiedLegs(legs.filter((l) => !dropSet.has(l.request_id)));
						setNotice(`已确认原注 #${pendingConflict.conflict.id} 并从草稿移出，未产生重复注单。`);
						setPendingConflict(null);
					}}
					onRekeyConflict={() => {
						if (!pendingConflict) return;
						const rekeySet = new Set(pendingConflict.unitRequestIds);
						basketActions.replaceUnifiedLegs(
							legs.map((l) => (rekeySet.has(l.request_id) ? (withFreshRequestIds([l])[0] ?? l) : l)),
						);
						setNotice("已为冲突腿分配新幂等键，确认条款后点击「建立投注建议」可另建新注。");
						setPendingConflict(null);
					}}
					onOpenShop={(bet) => {
						setActiveShopBet(bet);
						setShopOpen(true);
					}}
					onCopyCommand={(bet) => void handleCopyCommand(bet)}
				/>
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
				signalTtlSeconds={activeMatchedParlay?.signal_ttl_seconds ?? null}
				shiftsTaxGroup={activeMatchedParlay?.shifts_tax_group ?? false}
				jointTaxGroup={activeMatchedParlay?.joint_tax_group ?? null}
				sequentialHedgeable={activeMatchedParlay?.sequential_hedgeable ?? false}
				leg2LockProfitMaxNoPrice={activeMatchedParlay?.leg2_lock_profit_max_no_price ?? null}
			/>
		</div>
	);
}
