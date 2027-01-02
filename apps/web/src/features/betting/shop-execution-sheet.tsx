import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, SkipForward, Smartphone } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { Bet } from "../../api/types";
import {
	Drawer,
	DrawerClose,
	DrawerContent,
	DrawerDescription,
	DrawerFooter,
	DrawerHeader,
	DrawerTitle,
} from "../../components/ui/drawer";
import {
	bankrollKey,
	betsKey,
	executionReceiptsKey,
	paperAccountKey,
	slipsKey,
	stakeAdvicePrefixKey,
	taxGroupExposureKey,
} from "../../lib/query-keys";
import { computeConditionalGroupPrize, taxGroupForLegs } from "../../lib/tax-exposure";
import { errorText, parseShanghaiDateTimeLocal, SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";
import { MatchedParlaySummaryStrip } from "./parlay-optimize-hints";
import { recordExecutionReceipt, taxCliffQueryOptions, taxGroupExposureQueryOptions } from "./queries";

function formatMarketLabel(market: string, goalLine?: number | null): string {
	if (market === "had") return "胜平负";
	if (market === "hhad") return `让球胜平负 (${goalLine ?? "—"})`;
	if (market === "ttg") return "总进球";
	if (market === "crs") return "比分";
	if (market === "hafu") return "半全场";
	return market.toUpperCase();
}

function formatSelectionLabel(market: string, code: string): string {
	if ((market === "had" || market === "hhad") && (code === "h" || code === "d" || code === "a")) {
		return SELECTION_LABELS[code] ?? code;
	}
	return code;
}

function formatApiError(error: unknown): string {
	if (error && typeof error === "object" && "detail" in error) {
		const detail = (error as { detail?: unknown }).detail;
		if (typeof detail === "string") return detail;
	}
	return errorText(error);
}

function deriveBetTaxGroup(bet: Bet | null, matchingTaxGroup?: string): string {
	if (!bet) return "";
	if (typeof bet.tax_group === "string" && bet.tax_group.trim() !== "") {
		return bet.tax_group.trim();
	}
	const datedLegs = bet.legs.flatMap((leg) => {
		const hasBusinessDate = typeof leg.business_date === "string" && /^\d{4}-\d{2}-\d{2}$/u.test(leg.business_date);
		const hasKickoff = typeof leg.kickoff_utc === "string" && leg.kickoff_utc.trim() !== "";
		if (!hasBusinessDate && !hasKickoff) return [];
		return [{ business_date: leg.business_date, kickoff_utc: leg.kickoff_utc ?? "" }];
	});
	if (datedLegs.length > 0) {
		return taxGroupForLegs(datedLegs);
	}
	return matchingTaxGroup ?? "";
}

export interface ShopExecutionSheetProps {
	bet: Bet | null;
	open: boolean;
	onOpenChange: (open: boolean) => void;
	onRecorded?: (message: string) => void;
	/** 手机连续打票队列（WC-05 / Ex-A5）：确认或弃单后自动切至下一张，无需反复开关抽屉。 */
	queue?: readonly Bet[] | undefined;
	onSelectBet?: ((bet: Bet | null) => void) | undefined;
	/** PEVE-05 / Ex-E5: optional parlay optimization metadata. */
	signalTtlSeconds?: number | null | undefined;
	shiftsTaxGroup?: boolean | undefined;
	jointTaxGroup?: string | null | undefined;
	sequentialHedgeable?: boolean | undefined;
	leg2LockProfitMaxNoPrice?: number | null | undefined;
}

/**
 * 统一实票执行回录与手机竖屏照单打票面板（Ticket 11 + WC-05 / Ex-A5）。
 *
 * 合并“回录实际条款”与“照单打票”：支持逐腿录入实票打印赔率、实票金额（¥2 偶数元）与实际成交时间，
 * 复用服务端单源 `/api/v1/tax-cliff/evaluate` 按官方 ¥2 基础票银行家舍入计算预计派彩与最低赔率红线，
 * 并支持手机端连续队列模式逐张处理自动切换下一张。
 */
export function ShopExecutionSheet({
	bet,
	open,
	onOpenChange,
	onRecorded,
	queue,
	onSelectBet,
	signalTtlSeconds,
	shiftsTaxGroup,
	jointTaxGroup,
	sequentialHedgeable,
	leg2LockProfitMaxNoPrice,
}: ShopExecutionSheetProps) {
	const queryClient = useQueryClient();
	const lockedLegOdds = useMemo(() => (bet ? bet.legs.map((leg) => leg.locked_odds) : []), [bet]);
	const decisionJointOdds = useMemo(() => lockedLegOdds.reduce((acc, o) => acc * o, 1), [lockedLegOdds]);
	const conservativeProb = bet?.conservative_prob ?? null;

	const [legOddsMap, setLegOddsMap] = useState<Record<number, string>>({});
	const [legOddsTouched, setLegOddsTouched] = useState(false);
	const [terminalOdds, setTerminalOdds] = useState("");
	const [printedStake, setPrintedStake] = useState("");
	const [printedAt, setPrintedAt] = useState("");
	const [note, setNote] = useState("");
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	useEffect(() => {
		if (bet && open) {
			const initMap: Record<number, string> = {};
			for (const leg of bet.legs) {
				initMap[leg.fixture_id] = leg.locked_odds.toFixed(2);
			}
			const joint = bet.legs.reduce((acc, leg) => acc * leg.locked_odds, 1);
			setLegOddsMap(initMap);
			setLegOddsTouched(false);
			setTerminalOdds(joint.toFixed(2));
			setPrintedStake(String(Math.round(bet.stake)));
			setPrintedAt("");
			setNote("");
			setErrorMsg(null);
		}
	}, [bet, open]);

	const queueList = queue && queue.length > 0 ? queue : bet ? [bet] : [];
	const queueIndex = bet ? queueList.findIndex((item) => item.id === bet.id) : -1;
	const hasQueue = queueList.length > 1 && queueIndex >= 0;
	const nextQueueBet = hasQueue ? (queueList[queueIndex + 1] ?? null) : null;

	const parsedLegOddsList = useMemo(() => {
		if (!bet) return [];
		return bet.legs.map((leg) => Number(legOddsMap[leg.fixture_id] ?? ""));
	}, [bet, legOddsMap]);
	const allLegOddsValid = parsedLegOddsList.length > 0 && parsedLegOddsList.every((v) => Number.isFinite(v) && v > 1);

	const cliffLegOdds = useMemo(() => {
		if (!bet) return [];
		if (bet.legs.length > 1) {
			return legOddsTouched && allLegOddsValid ? parsedLegOddsList : lockedLegOdds;
		}
		const singleOdds = Number(terminalOdds);
		if (Number.isFinite(singleOdds) && singleOdds > 1) {
			return [singleOdds];
		}
		return lockedLegOdds;
	}, [bet, legOddsTouched, allLegOddsValid, parsedLegOddsList, lockedLegOdds, terminalOdds]);

	const parsedStakeNum = Number(printedStake);
	const validEvenStake =
		Number.isFinite(parsedStakeNum) &&
		parsedStakeNum >= 2 &&
		Number.isInteger(parsedStakeNum) &&
		parsedStakeNum % 2 === 0
			? parsedStakeNum
			: (bet?.stake ?? 0);

	const exposureQuery = useQuery(
		taxGroupExposureQueryOptions({
			enabled: Boolean(bet && open && bet.mode === "live"),
			staleTime: 10_000,
		}),
	);
	const liveOpenBets = bet?.mode === "live" ? (exposureQuery.data?.open_bets ?? []) : [];
	const matchingOpenBet = bet ? liveOpenBets.find((item) => item.bet_id === bet.id) : undefined;
	const targetTaxGroup = deriveBetTaxGroup(bet, matchingOpenBet?.tax_group);
	const sameGroupExistingPrize =
		bet && bet.mode === "live" && targetTaxGroup
			? computeConditionalGroupPrize(liveOpenBets, targetTaxGroup, bet.legs, bet.id)
			: 0;
	const exposureReady = bet?.mode !== "live" || (!exposureQuery.isPending && !exposureQuery.isError);

	const cliffQuery = useQuery(
		taxCliffQueryOptions({
			payload: {
				leg_odds: cliffLegOdds,
				stake: validEvenStake,
				same_group_existing_prize: sameGroupExistingPrize,
				conservative_prob: conservativeProb,
			},
			enabled: Boolean(bet && open && exposureReady && cliffLegOdds.length > 0 && cliffLegOdds.every((o) => o > 1)),
			staleTime: 10_000,
		}),
	);

	function handleLegOddsChange(fixtureId: number, raw: string) {
		if (!bet) return;
		const nextMap = { ...legOddsMap, [fixtureId]: raw };
		setLegOddsMap(nextMap);
		setLegOddsTouched(true);
		const nums = bet.legs.map((leg) => Number(nextMap[leg.fixture_id] ?? ""));
		if (nums.every((v) => Number.isFinite(v) && v > 1)) {
			const joint = nums.reduce((acc, v) => acc * v, 1);
			setTerminalOdds(String(Number(joint.toFixed(4))));
		}
	}

	const receiptMutation = useMutation({
		mutationFn: async (outcome: "purchased" | "aborted_below_floor") => {
			setErrorMsg(null);
			if (!bet) throw new Error("缺少注单");
			const parsedOdds = Number(terminalOdds);
			if (!Number.isFinite(parsedOdds) || parsedOdds <= 1) {
				throw new Error("请输入合法的实票/终端机赔率（> 1.00）");
			}
			const parsedStake = Number(printedStake);
			if (
				outcome === "purchased" &&
				bet.mode === "live" &&
				(!Number.isFinite(parsedStake) || parsedStake < 2 || !Number.isInteger(parsedStake) || parsedStake % 2 !== 0)
			) {
				throw new Error("实票金额须为 ¥2 的偶数整数倍");
			}
			const legActualPayload: Record<string, number> = {};
			if (outcome === "purchased" && bet.mode === "live") {
				if (bet.legs.length > 1 && legOddsTouched) {
					for (const leg of bet.legs) {
						const val = Number(legOddsMap[leg.fixture_id] ?? "");
						if (!Number.isFinite(val) || val <= 1) {
							throw new Error(`请输入合法的单腿实票赔率（场次 #${leg.fixture_id} > 1.00）`);
						}
						legActualPayload[String(leg.fixture_id)] = val;
					}
				} else if (bet.legs.length === 1 && bet.legs[0]) {
					legActualPayload[String(bet.legs[0].fixture_id)] = parsedOdds;
				}
			}
			const parsedPrintedTime = printedAt.trim() ? parseShanghaiDateTimeLocal(printedAt.trim()) : null;
			return recordExecutionReceipt(bet.id, {
				outcome,
				terminal_odds: parsedOdds,
				walk_away_floor: cliffQuery.data?.walk_away_odds_floor ?? bet.walk_away_floor ?? null,
				printed_stake: outcome === "purchased" && bet.mode === "live" ? parsedStake : null,
				printed_at: parsedPrintedTime ? parsedPrintedTime.toISOString() : new Date().toISOString(),
				...(Object.keys(legActualPayload).length > 0 ? { leg_actual_odds: legActualPayload } : {}),
				note: note.trim() === "" ? null : note.trim(),
			});
		},
		onSuccess: (receipt) => {
			void queryClient.invalidateQueries({ queryKey: betsKey });
			void queryClient.invalidateQueries({ queryKey: stakeAdvicePrefixKey });
			void queryClient.invalidateQueries({ queryKey: bankrollKey });
			void queryClient.invalidateQueries({ queryKey: paperAccountKey });
			void queryClient.invalidateQueries({ queryKey: slipsKey });
			void queryClient.invalidateQueries({ queryKey: executionReceiptsKey });
			void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
			const payoutSuffix =
				receipt.expected_payout != null ? `，预计实票派彩 ¥${receipt.expected_payout.toFixed(2)}` : "";
			const baseMsg =
				receipt.outcome === "aborted_below_floor"
					? `注 #${receipt.bet_id} 已标记跌破红线弃单（零资金扣款，纪律样本已归档）。`
					: `注 #${receipt.bet_id} 已回录实票 @${receipt.terminal_odds.toFixed(2)}（滑点 ${receipt.slippage_odds >= 0 ? "+" : ""}${receipt.slippage_odds.toFixed(4)}${payoutSuffix}）。`;
			if (nextQueueBet && onSelectBet) {
				onRecorded?.(`${baseMsg} 已自动切至下一张 #${nextQueueBet.id}。`);
				onSelectBet(nextQueueBet);
			} else {
				onRecorded?.(baseMsg);
				onSelectBet?.(null);
				onOpenChange(false);
			}
		},
		onError: (err) => {
			setErrorMsg(formatApiError(err));
		},
	});

	if (!bet) return null;

	const floor = cliffQuery.data?.walk_away_odds_floor ?? bet.walk_away_floor ?? null;
	const parsedOdds = Number(terminalOdds);
	const oddsValid = Number.isFinite(parsedOdds) && parsedOdds > 1;
	const belowFloor = floor !== null && oddsValid && parsedOdds < floor;
	const slippage = oddsValid ? parsedOdds - decisionJointOdds : null;
	const multiple = Math.max(1, Math.floor(validEvenStake / 2));
	const isParlay = bet.legs.length >= 2;

	return (
		<Drawer open={open} onOpenChange={onOpenChange}>
			<DrawerContent data-testid="shop-execution-sheet" className="mx-auto max-w-md bg-surface-1">
				<DrawerHeader className="border-b border-border pb-3">
					<div className="flex items-center justify-between gap-2">
						<DrawerTitle className="flex items-center gap-2 text-base">
							<Smartphone className="size-4 text-primary" aria-hidden="true" />
							<span>统一实票回录 / 照单打票 · #{bet.id}</span>
						</DrawerTitle>
						{hasQueue ? (
							<div className="flex items-center gap-1.5">
								<span
									data-testid="shop-queue-progress"
									className={`rounded border border-primary/40 bg-primary/10 px-2 py-0.5 text-xs font-semibold text-foreground ${TABULAR_NUMS}`}
								>
									队列 {queueIndex + 1} / {queueList.length}
								</span>
								{nextQueueBet && onSelectBet ? (
									<button
										type="button"
										data-testid="shop-queue-skip"
										onClick={() => onSelectBet(nextQueueBet)}
										className="inline-flex items-center gap-1 rounded border border-border bg-card px-2 py-0.5 text-[11px] text-muted-foreground hover:text-foreground"
									>
										<SkipForward className="size-3" aria-hidden="true" />
										跳过
									</button>
								) : null}
							</div>
						) : null}
					</div>
					<DrawerDescription className="text-xs">
						{bet.mode === "live"
							? "真金实盘 · 按实票条款记账并扣减 Bankroll（建议快照永久保留）"
							: "纸面模拟 · 仅记录影子滑点，零真金 Bankroll 变动"}
					</DrawerDescription>
				</DrawerHeader>

				<div className="space-y-4 overflow-y-auto p-4 text-sm">
					{/* High-contrast oversized ticket lines with per-leg printed odds entry */}
					<div className="space-y-2 rounded-lg border-2 border-foreground/20 bg-card p-3">
						<div className={`flex items-baseline justify-between border-b border-border pb-2 ${TABULAR_NUMS}`}>
							<span className="text-base font-bold text-foreground">{isParlay ? `${bet.legs.length}串1` : "单关"}</span>
							<span className="font-mono text-lg font-bold text-foreground">
								{multiple} 倍 · ¥{validEvenStake.toLocaleString("zh-CN")}
							</span>
						</div>
						<ul className="space-y-2">
							{bet.legs.map((leg) => (
								<li
									key={`${leg.fixture_id}-${leg.market_code}-${leg.selection_code}`}
									className="rounded bg-surface-0 p-2.5"
								>
									<div className={`flex items-center justify-between gap-2 ${TABULAR_NUMS}`}>
										<span className="font-mono text-base font-bold text-foreground">
											{leg.match_code ?? `场次 #${leg.fixture_id}`}
										</span>
										<div className="flex items-center gap-1.5">
											<span className="font-mono text-xs text-muted-foreground">
												快照 @{leg.locked_odds.toFixed(2)}
											</span>
											{isParlay ? (
												<input
													type="number"
													step="0.01"
													min="1.01"
													aria-label={`${leg.match_code ?? `场次 #${leg.fixture_id}`} 实票赔率`}
													data-testid={`shop-leg-odds-${leg.fixture_id}`}
													value={legOddsMap[leg.fixture_id] ?? ""}
													onChange={(e) => handleLegOddsChange(leg.fixture_id, e.target.value)}
													className={`w-20 rounded border border-border bg-card px-1.5 py-0.5 text-right font-mono text-sm font-bold text-foreground ${TABULAR_NUMS}`}
												/>
											) : (
												<span className="font-mono text-base font-bold text-foreground">
													@{leg.locked_odds.toFixed(2)}
												</span>
											)}
										</div>
									</div>
									{leg.home_team && leg.away_team ? (
										<p className="mt-0.5 text-sm font-semibold text-foreground">
											{leg.home_team} vs {leg.away_team}
										</p>
									) : null}
									<p className="mt-1 text-xs font-medium text-muted-foreground">
										{formatMarketLabel(leg.market_code, leg.goal_line)} ·{" "}
										{formatSelectionLabel(leg.market_code, leg.selection_code)}
									</p>
								</li>
							))}
						</ul>
						<div className={`flex justify-between pt-1 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
							<span>决策联合赔率</span>
							<span className="font-mono font-medium text-foreground">@{decisionJointOdds.toFixed(4)}</span>
						</div>
						{cliffQuery.data ? (
							<div
								data-testid="shop-expected-payout"
								className={`flex justify-between text-xs text-muted-foreground ${TABULAR_NUMS}`}
							>
								<span>预计实票毛派彩（¥2 基础票 ¥{cliffQuery.data.base_ticket_prize.toFixed(2)} 舍入）</span>
								<span className="font-mono font-semibold text-foreground">
									¥{cliffQuery.data.gross_prize.toFixed(2)}
								</span>
							</div>
						) : null}
					</div>

					<MatchedParlaySummaryStrip
						signalTtlSeconds={signalTtlSeconds}
						shiftsTaxGroup={shiftsTaxGroup}
						jointTaxGroup={jointTaxGroup}
						sequentialHedgeable={sequentialHedgeable}
						leg2LockProfitMaxNoPrice={leg2LockProfitMaxNoPrice}
					/>

					{/* Mandatory red-bordered Walk-Away Odds Floor */}
					<div
						data-testid="walk-away-floor-box"
						className="rounded-lg border-2 border-destructive bg-destructive/10 p-3 text-center"
					>
						<p className="text-xs font-medium text-destructive">
							最低可买{isParlay ? "联合" : ""}赔率红线（Walk-Away Odds Floor）
						</p>
						<p
							className={`mt-1 font-mono text-2xl font-bold text-destructive ${TABULAR_NUMS}`}
							data-testid="walk-away-floor-value"
						>
							{cliffQuery.isPending ? "计算中…" : floor !== null ? `≥ ${floor.toFixed(2)}` : "缺概率快照"}
						</p>
						<p className="mt-1 text-[11px] text-foreground">
							{floor !== null
								? `低于 @${floor.toFixed(2)} 停打弃单（正边际归零，请当场弃单）。`
								: "本注未携带建注概率快照，无法反算盈亏平衡红线。"}
						</p>
					</div>

					{/* 15-second receipt slippage recording */}
					<div className="space-y-2.5 rounded-lg border border-border bg-card p-3 text-xs">
						<p className="font-medium text-foreground">实票条款与滑点回录</p>
						<div className="grid grid-cols-2 gap-2">
							<label className="space-y-1">
								<span className="text-[11px] text-muted-foreground">实票{isParlay ? "联合" : ""}赔率</span>
								<input
									type="number"
									step="0.01"
									min="1.01"
									data-testid="shop-terminal-odds"
									value={terminalOdds}
									onChange={(event) => {
										setLegOddsTouched(false);
										setTerminalOdds(event.target.value);
									}}
									className={`w-full rounded border border-border bg-surface-0 px-2.5 py-2 font-mono text-sm text-foreground ${TABULAR_NUMS}`}
								/>
							</label>
							<label className="space-y-1">
								<span className="text-[11px] text-muted-foreground">实票金额（¥，偶数元）</span>
								<input
									type="number"
									step="2"
									min="2"
									data-testid="shop-printed-stake"
									value={printedStake}
									disabled={bet.mode !== "live"}
									onChange={(event) => setPrintedStake(event.target.value)}
									className={`w-full rounded border border-border bg-surface-0 px-2.5 py-2 font-mono text-sm text-foreground disabled:opacity-60 ${TABULAR_NUMS}`}
								/>
							</label>
						</div>

						<label className="block space-y-1">
							<span className="text-[11px] text-muted-foreground">实际成交时间（留空 = 当前时刻）</span>
							<input
								type="datetime-local"
								data-testid="shop-printed-at"
								value={printedAt}
								onChange={(event) => setPrintedAt(event.target.value)}
								className="w-full rounded border border-border bg-surface-0 px-2.5 py-1.5 text-xs text-foreground"
							/>
						</label>

						{oddsValid ? (
							<div
								data-testid="shop-floor-verdict"
								data-below-floor={belowFloor ? "true" : "false"}
								className={`flex items-center gap-1.5 rounded px-2 py-1.5 text-[11px] font-medium ${TABULAR_NUMS} ${
									belowFloor ? "bg-destructive/15 text-destructive" : "bg-success/15 text-foreground"
								}`}
							>
								{belowFloor ? (
									<AlertTriangle className="size-3.5 shrink-0" aria-hidden="true" />
								) : (
									<CheckCircle2 className="size-3.5 shrink-0 text-success" aria-hidden="true" />
								)}
								<span>
									{belowFloor ? "跌破正边际红线，建议当场弃单" : "高于红线可出票"} · 滑点{" "}
									{slippage !== null ? `${slippage >= 0 ? "+" : ""}${slippage.toFixed(4)}` : "—"}
								</span>
							</div>
						) : null}

						<label className="block space-y-1">
							<span className="text-[11px] text-muted-foreground">备注（可选）</span>
							<input
								type="text"
								data-testid="shop-receipt-note"
								placeholder="如：体彩店临场降赔，按纪律弃单"
								value={note}
								onChange={(event) => setNote(event.target.value)}
								className="w-full rounded border border-border bg-surface-0 px-2.5 py-1.5 text-xs text-foreground"
							/>
						</label>

						{errorMsg ? (
							<p data-testid="shop-receipt-error" className="text-[11px] font-medium text-destructive">
								{errorMsg}
							</p>
						) : null}
					</div>
				</div>

				<DrawerFooter className="grid grid-cols-2 gap-2 border-t border-border pt-3">
					<button
						type="button"
						data-testid="shop-abort-below-floor"
						disabled={receiptMutation.isPending}
						onClick={() => receiptMutation.mutate("aborted_below_floor")}
						className="rounded-md border border-destructive bg-card px-3 py-2 text-xs font-medium text-destructive hover:bg-destructive/10 disabled:opacity-50"
					>
						跌破红线弃单
					</button>
					<button
						type="button"
						data-testid="shop-confirm-purchased"
						disabled={receiptMutation.isPending}
						onClick={() => receiptMutation.mutate("purchased")}
						className="rounded-md bg-primary px-3 py-2 text-xs font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
					>
						确认出票回录
					</button>
					<DrawerClose className="col-span-2 rounded-md border border-border py-1.5 text-xs text-muted-foreground hover:text-foreground">
						关闭
					</DrawerClose>
				</DrawerFooter>
			</DrawerContent>
		</Drawer>
	);
}
