import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Smartphone } from "lucide-react";
import { useEffect, useState } from "react";
import { type Bet, evaluateTaxCliff, fetchTaxGroupExposure, recordExecutionReceipt } from "../../api/goalx";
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
	slipsKey,
	taxCliffKey,
	taxGroupExposureKey,
} from "../../lib/query-keys";
import { computeConditionalGroupPrize } from "../../lib/tax-exposure";
import { errorText, SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";

function formatMarketLabel(market: string, goalLine?: number | null): string {
	if (market === "had") return "胜平负";
	if (market === "hhad") return `让球胜平负 (${goalLine ?? "—"})`;
	if (market === "ttg") return "总进球";
	if (market === "crs") return "比分";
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

export interface ShopExecutionSheetProps {
	bet: Bet | null;
	open: boolean;
	onOpenChange: (open: boolean) => void;
	onRecorded?: (message: string) => void;
}

/**
 * 手机竖屏线下体彩店照单打票卡（Ticket 11 / D-4 / UX-3 / Rule U4）。
 *
 * 强制放大展示官方编号、选项、倍数与金额，后端计算「最低可买赔率红线」，
 * 并支持 15 秒实票滑点回录或一键「跌破红线弃单」（零 Bankroll 改动）。
 */
export function ShopExecutionSheet({ bet, open, onOpenChange, onRecorded }: ShopExecutionSheetProps) {
	const queryClient = useQueryClient();
	const legOdds = bet ? bet.legs.map((leg) => leg.locked_odds) : [];
	const decisionJointOdds = legOdds.reduce((acc, o) => acc * o, 1);
	const conservativeProb = bet?.ev_snapshot?.prob_model ?? bet?.ev_snapshot?.prob_consensus ?? null;

	const [terminalOdds, setTerminalOdds] = useState("");
	const [printedStake, setPrintedStake] = useState("");
	const [note, setNote] = useState("");
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	useEffect(() => {
		if (bet && open) {
			const joint = bet.legs.reduce((acc, leg) => acc * leg.locked_odds, 1);
			setTerminalOdds(joint.toFixed(2));
			setPrintedStake(String(Math.round(bet.stake)));
			setNote("");
			setErrorMsg(null);
		}
	}, [bet, open]);

	const exposureQuery = useQuery({
		queryKey: taxGroupExposureKey,
		queryFn: fetchTaxGroupExposure,
		enabled: Boolean(bet && open && bet.mode === "live"),
		staleTime: 10_000,
	});
	const liveOpenBets = bet?.mode === "live" ? (exposureQuery.data?.open_bets ?? []) : [];
	const matchingOpenBet = bet ? liveOpenBets.find((item) => item.bet_id === bet.id) : undefined;
	const targetTaxGroup = matchingOpenBet?.tax_group ?? liveOpenBets[0]?.tax_group ?? "";
	const sameGroupExistingPrize =
		bet && bet.mode === "live" && targetTaxGroup
			? computeConditionalGroupPrize(liveOpenBets, targetTaxGroup, bet.legs, bet.id)
			: 0;
	const exposureReady = bet?.mode !== "live" || (!exposureQuery.isPending && !exposureQuery.isError);

	const cliffQuery = useQuery({
		queryKey: taxCliffKey({
			leg_odds: legOdds,
			stake: bet?.stake ?? 0,
			same_group_existing_prize: sameGroupExistingPrize,
			conservative_prob: conservativeProb,
		}),
		queryFn: () =>
			evaluateTaxCliff({
				leg_odds: legOdds,
				stake: bet?.stake ?? 0,
				same_group_existing_prize: sameGroupExistingPrize,
				conservative_prob: conservativeProb,
			}),
		enabled: Boolean(bet && open && exposureReady && legOdds.length > 0 && legOdds.every((o) => o > 1)),
		staleTime: 10_000,
	});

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
			return recordExecutionReceipt(bet.id, {
				outcome,
				terminal_odds: parsedOdds,
				walk_away_floor: cliffQuery.data?.walk_away_odds_floor ?? null,
				printed_stake: outcome === "purchased" && bet.mode === "live" ? parsedStake : null,
				printed_at: new Date().toISOString(),
				note: note.trim() === "" ? null : note.trim(),
			});
		},
		onSuccess: (receipt) => {
			void queryClient.invalidateQueries({ queryKey: betsKey });
			void queryClient.invalidateQueries({ queryKey: bankrollKey });
			void queryClient.invalidateQueries({ queryKey: slipsKey });
			void queryClient.invalidateQueries({ queryKey: executionReceiptsKey });
			void queryClient.invalidateQueries({ queryKey: taxGroupExposureKey });
			const msg =
				receipt.outcome === "aborted_below_floor"
					? `注 #${receipt.bet_id} 已标记跌破红线弃单（零资金扣款，纪律样本已归档）。`
					: `注 #${receipt.bet_id} 已回录实票 @${receipt.terminal_odds.toFixed(2)}（滑点 ${receipt.slippage_odds >= 0 ? "+" : ""}${receipt.slippage_odds.toFixed(4)}）。`;
			onRecorded?.(msg);
			onOpenChange(false);
		},
		onError: (err) => {
			setErrorMsg(formatApiError(err));
		},
	});

	if (!bet) return null;

	const floor = cliffQuery.data?.walk_away_odds_floor ?? null;
	const parsedOdds = Number(terminalOdds);
	const oddsValid = Number.isFinite(parsedOdds) && parsedOdds > 1;
	const belowFloor = floor !== null && oddsValid && parsedOdds < floor;
	const slippage = oddsValid ? parsedOdds - decisionJointOdds : null;
	const multiple = Math.max(1, Math.floor(bet.stake / 2));
	const isParlay = bet.legs.length >= 2;

	return (
		<Drawer open={open} onOpenChange={onOpenChange}>
			<DrawerContent data-testid="shop-execution-sheet" className="mx-auto max-w-md bg-surface-1">
				<DrawerHeader className="border-b border-border pb-3">
					<DrawerTitle className="flex items-center gap-2 text-base">
						<Smartphone className="size-4 text-primary" aria-hidden="true" />
						<span>线下体彩店照单打票卡 · #{bet.id}</span>
					</DrawerTitle>
					<DrawerDescription className="text-xs">
						{bet.mode === "live" ? "真金实盘 · 出票后扣减 Bankroll" : "纸面模拟 · 仅记录影子滑点，零资金变动"}
					</DrawerDescription>
				</DrawerHeader>

				<div className="space-y-4 overflow-y-auto p-4 text-sm">
					{/* High-contrast oversized ticket lines */}
					<div className="space-y-2 rounded-lg border-2 border-foreground/20 bg-card p-3">
						<div className={`flex items-baseline justify-between border-b border-border pb-2 ${TABULAR_NUMS}`}>
							<span className="text-base font-bold text-foreground">{isParlay ? `${bet.legs.length}串1` : "单关"}</span>
							<span className="font-mono text-lg font-bold text-foreground">
								{multiple} 倍 · ¥{bet.stake.toLocaleString("zh-CN")}
							</span>
						</div>
						<ul className="space-y-2">
							{bet.legs.map((leg) => (
								<li
									key={`${leg.fixture_id}-${leg.market_code}-${leg.selection_code}`}
									className="rounded bg-surface-0 p-2.5"
								>
									<div className={`flex items-baseline justify-between gap-2 ${TABULAR_NUMS}`}>
										<span className="font-mono text-base font-bold text-foreground">
											{leg.match_code ?? `场次 #${leg.fixture_id}`}
										</span>
										<span className="font-mono text-base font-bold text-foreground">@{leg.locked_odds.toFixed(2)}</span>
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
					</div>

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
								? "终端机实时赔率低于此红线时，正边际归零，请当场弃单。"
								: "本注未携带建注概率快照，无法反算盈亏平衡红线。"}
						</p>
					</div>

					{/* 15-second receipt slippage recording */}
					<div className="space-y-2.5 rounded-lg border border-border bg-card p-3 text-xs">
						<p className="font-medium text-foreground">15 秒实票滑点回录</p>
						<div className="grid grid-cols-2 gap-2">
							<label className="space-y-1">
								<span className="text-[11px] text-muted-foreground">实票{isParlay ? "联合" : ""}赔率</span>
								<input
									type="number"
									step="0.01"
									min="1.01"
									data-testid="shop-terminal-odds"
									value={terminalOdds}
									onChange={(event) => setTerminalOdds(event.target.value)}
									className={`w-full rounded border border-border bg-surface-0 px-2.5 py-2 font-mono text-sm text-foreground ${TABULAR_NUMS}`}
								/>
							</label>
							<label className="space-y-1">
								<span className="text-[11px] text-muted-foreground">实票金额（¥）</span>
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
