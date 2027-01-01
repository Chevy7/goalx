import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import type { Bet } from "../api/types";
import { PageFrame } from "../components/app-shell";
import { CrossVenueHedgeCalculator } from "../components/data/cross-venue-hedge-calculator";
import {
	BetLifecycleTable,
	betsQueryOptions,
	cancelBet,
	ExecutionSlippageCard,
	executionReceiptsQueryOptions,
	recordPurchase,
	ShopExecutionSheet,
	SlipsSummarySection,
	slipsQueryOptions,
} from "../features/betting";
import { polymarketShadowQueryOptions, todayFixturesQueryOptions } from "../features/desk";
import {
	DrawResultsSyncPanel,
	drawResultsQueryOptions,
	drawSyncStatusQueryOptions,
	pendingDrawFixturesQueryOptions,
	runSettlement,
} from "../features/ops";
import { invalidateSettlementViews } from "../lib/query-keys";
import { currentQuotes, earliestKickoffMs, errorText, openBetFixtureIds, TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";

function sortByDesc(rows: Bet[], pick: (bet: Bet) => string | null): Bet[] {
	const at = (bet: Bet): number => {
		const parsed = new Date(pick(bet) ?? "").getTime();
		return Number.isNaN(parsed) ? 0 : parsed;
	};
	return [...rows].sort((a, b) => at(b) - at(a));
}

export function BetsPage({
	embedded = false,
	mode: isolatedMode,
}: {
	embedded?: boolean;
	mode?: "paper" | "live";
} = {}) {
	const queryClient = useQueryClient();
	const [message, setMessage] = useState<string | null>(null);
	const [warnedBets, setWarnedBets] = useState<ReadonlySet<number>>(new Set());
	const [shopSheetBet, setShopSheetBet] = useState<Bet | null>(null);
	const [shopQueue, setShopQueue] = useState<readonly Bet[] | undefined>(undefined);
	const [selectedBatchIds, setSelectedBatchIds] = useState<ReadonlySet<number>>(new Set());
	const [cancelTargetId, setCancelTargetId] = useState<number | null>(null);
	const [cancelReason, setCancelReason] = useState("");
	const [hedgeBet, setHedgeBet] = useState<Bet | null>(null);
	const [priceConfirm, setPriceConfirm] = useState<{ betIds: number[]; odds: number; legCount: number } | null>(null);

	const hedgeFixtureId = hedgeBet?.legs[0]?.fixture_id;
	const hedgePmQuery = useQuery(
		polymarketShadowQueryOptions({
			fixtureId: hedgeFixtureId,
			enabled: hedgeFixtureId !== undefined,
			staleTime: 15_000,
		}),
	);
	const bets = useQuery(betsQueryOptions(isolatedMode ? { mode: isolatedMode } : undefined));
	const openBets = useQuery(betsQueryOptions({ onlyOpen: true }));
	const receiptsQuery = useQuery(executionReceiptsQueryOptions());
	const drawResults = useQuery(drawResultsQueryOptions());
	const pendingDraw = useQuery(pendingDrawFixturesQueryOptions());
	const drawSync = useQuery(drawSyncStatusQueryOptions());
	const today = useQuery(todayFixturesQueryOptions({ days: 1 }));
	const slips = useQuery(slipsQueryOptions());
	const now = useNow();

	const rawOpenRows = openBets.data ?? [];
	const openRows = useMemo(
		() => (isolatedMode ? rawOpenRows.filter((bet) => bet.mode === isolatedMode) : rawOpenRows),
		[rawOpenRows, isolatedMode],
	);
	const allRowsScoped = useMemo(() => {
		const rows = bets.data ?? [];
		return isolatedMode ? rows.filter((bet) => bet.mode === isolatedMode) : rows;
	}, [bets.data, isolatedMode]);
	const slipsScoped = useMemo(() => {
		const rows = slips.data ?? [];
		return isolatedMode ? rows.filter((slip) => slip.mode === isolatedMode) : rows;
	}, [slips.data, isolatedMode]);

	const kickoffById = new Map((today.data ?? []).map((fixture) => [fixture.fixture_id, fixture.kickoff_utc]));
	for (const p of pendingDraw.data ?? []) {
		if (!kickoffById.has(p.fixture_id)) kickoffById.set(p.fixture_id, p.kickoff_utc);
	}

	const suggestions = sortByDesc(
		openRows.filter((bet) => !bet.purchased && bet.status === "open"),
		(bet) => bet.created_at,
	);
	const locked = sortByDesc(
		openRows.filter((bet) => bet.purchased && bet.status !== "cancelled"),
		(bet) => bet.locked_at ?? bet.created_at,
	);
	const settled = sortByDesc(
		allRowsScoped.filter((bet) => bet.purchased && bet.settled_at !== null && bet.status !== "cancelled"),
		(bet) => bet.settled_at ?? bet.locked_at ?? bet.created_at,
	);
	const cancelledDrafts = sortByDesc(
		allRowsScoped.filter((bet) => bet.status === "cancelled"),
		(bet) => bet.cancelled_at ?? bet.created_at,
	);

	function kickoffWarning(bet: Bet): string | null {
		const earliest = earliestKickoffMs(bet.legs, kickoffById);
		if (earliest === null) return null;
		const minutes = Math.round((earliest - now) / 60_000);
		if (minutes >= 5) return null;
		return minutes <= 0
			? `建议 #${bet.id} 含已开赛场次——锁定后复盘将按"锁定晚于开赛"排除。再次点击确认锁定。`
			: `建议 #${bet.id} 含场次将在 ${minutes} 分钟后开赛（不足 5 分钟）——锁定后可能失去前瞻复盘资格。再次点击确认锁定。`;
	}

	const lockPaper = useMutation({
		mutationFn: (input: { betIds: number[]; allowPriceUpdate: boolean }) =>
			recordPurchase({ bet_ids: input.betIds, allow_price_update: input.allowPriceUpdate }),
		onSuccess: (slip) => {
			setMessage(
				slip.bet_count > 1
					? `已批量锁定 ${slip.bet_count} 笔纸面建议为票 #${slip.id}（¥${slip.stake_total.toFixed(2)}，不产生真金流水）`
					: `已锁定纸面票 #${slip.id}（¥${slip.stake_total.toFixed(2)}，不产生真金流水）`,
			);
			setPriceConfirm(null);
			setSelectedBatchIds(new Set());
			invalidateSettlementViews(queryClient);
		},
		onError: (error, variables) => {
			const quotes = currentQuotes(error);
			const first = quotes?.[0];
			if (quotes !== null && first !== undefined) {
				setPriceConfirm({ betIds: variables.betIds, odds: first.server_odds, legCount: quotes.length });
				setMessage(
					`报价已变（${quotes.map((q) => `${q.selection_code} → ${q.server_odds.toFixed(2)}`).join("、")}）——请确认按服务器新价锁定`,
				);
			} else {
				setMessage(`锁定失败：${errorText(error)}`);
			}
		},
	});

	const cancelMutation = useMutation({
		mutationFn: (input: { betId: number; reason: string }) =>
			cancelBet(input.betId, input.reason.trim() === "" ? null : input.reason.trim()),
		onSuccess: (cancelled) => {
			setMessage(`已作废建议 #${cancelled.id}（保留审计留痕，零资金与分母影响）`);
			setCancelTargetId(null);
			setCancelReason("");
			setSelectedBatchIds((prev) => {
				const next = new Set(prev);
				next.delete(cancelled.id);
				return next;
			});
			invalidateSettlementViews(queryClient);
		},
		onError: (error) => setMessage(`作废失败：${errorText(error)}`),
	});

	const settle = useMutation({
		mutationFn: () => runSettlement(),
		onSuccess: (stats) => {
			setMessage(
				`结算完成：${stats.settled} 注落定（胜 ${stats.won} / 负 ${stats.lost} / 退款 ${stats.void}），${stats.still_open} 注待开`,
			);
			invalidateSettlementViews(queryClient);
		},
		onError: (error) => setMessage(`结算失败：${errorText(error)}`),
	});

	const resultIds = new Set((drawResults.data ?? []).map((row) => row.fixture_id));
	const openFixtureIds = openBetFixtureIds(rawOpenRows);
	const pendingFixtures = useMemo(() => {
		const byId = new Map<
			number,
			{
				fixture_id: number;
				match_code: string | null;
				home_team: string;
				away_team: string;
				kickoff_utc: string;
				has_open_bet: boolean;
			}
		>();
		for (const item of pendingDraw.data ?? []) {
			if ((item.kicked_off || item.has_open_bet) && !resultIds.has(item.fixture_id)) {
				byId.set(item.fixture_id, {
					fixture_id: item.fixture_id,
					match_code: item.match_code ?? `#${item.fixture_id}`,
					home_team: item.home_team,
					away_team: item.away_team,
					kickoff_utc: item.kickoff_utc,
					has_open_bet: item.has_open_bet || openFixtureIds.has(item.fixture_id),
				});
			}
		}
		for (const fixture of today.data ?? []) {
			const kickoff = new Date(fixture.kickoff_utc).getTime();
			if (
				!Number.isNaN(kickoff) &&
				kickoff <= now &&
				!resultIds.has(fixture.fixture_id) &&
				!byId.has(fixture.fixture_id)
			) {
				byId.set(fixture.fixture_id, {
					fixture_id: fixture.fixture_id,
					match_code: fixture.match_code ?? null,
					home_team: fixture.home_team,
					away_team: fixture.away_team,
					kickoff_utc: fixture.kickoff_utc,
					has_open_bet: openFixtureIds.has(fixture.fixture_id),
				});
			}
		}
		return [...byId.values()];
	}, [pendingDraw.data, today.data, now, resultIds, openFixtureIds]);

	const paperSuggestions = suggestions.filter((bet) => bet.mode === "paper");
	const activeBatchIds = paperSuggestions.filter((bet) => selectedBatchIds.has(bet.id)).map((bet) => bet.id);
	const shopQueueCandidates = suggestions.filter(
		(bet) => bet.market_kind === "fixed" && bet.status === "open" && !bet.execution_receipt,
	);
	const suggestionHint = suggestions.some((bet) => bet.mode === "live")
		? "真金建议回录实际条款后入账；纸面锁定不产生真金流水"
		: "纸面锁定不产生真金流水；锁定后进入复盘样本";

	function lockBets(betIds: number[], allowPriceUpdate: boolean) {
		setPriceConfirm(null);
		lockPaper.mutate({ betIds, allowPriceUpdate });
	}

	return (
		<PageFrame title="投注" embedded={embedded}>
			<div className="pb-4">
				<header className="mb-5">
					<p className="text-sm text-muted-foreground">
						建议（未锁定）→ 锁定 / 真实回录 → 开奖导入 → 结算 → 复盘。纸面是模拟收益不进真金资金池；开奖是唯一事实源，
						更正保留原因并原子重算与冲正。
					</p>
				</header>

				<ExecutionSlippageCard
					receipts={receiptsQuery.data}
					isPending={receiptsQuery.isPending}
					isError={receiptsQuery.isError}
				/>

				{message ? (
					<p data-testid="bets-message" role="status" className="mb-4 rounded-md bg-muted px-3 py-2 text-sm">
						{message}
						{priceConfirm ? (
							<button
								type="button"
								data-testid={`price-confirm-${priceConfirm.betIds[0] ?? 0}`}
								className="ml-3 rounded-md bg-primary px-2 py-1 text-xs font-medium text-primary-foreground"
								disabled={lockPaper.isPending}
								onClick={() => lockBets(priceConfirm.betIds, true)}
							>
								{priceConfirm.legCount > 1
									? `按服务器新价确认锁定（${priceConfirm.legCount} 腿已变）`
									: `按新价 ${priceConfirm.odds.toFixed(2)} 确认锁定`}
							</button>
						) : null}
					</p>
				) : null}

				{bets.isPending || openBets.isPending ? <p data-testid="bets-loading">加载投注记录…</p> : null}
				{bets.isError || openBets.isError ? (
					<p data-testid="bets-error" className="text-sm text-muted-foreground">
						投注服务暂时不可用，请稍后重试或前往系统运维页检查数据连接。
					</p>
				) : null}

				{openBets.data ? (
					<>
						<section aria-labelledby="bets-suggestions-heading" className="mb-8" data-testid="section-suggestions">
							<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
								<h2 id="bets-suggestions-heading" className="text-sm font-medium">
									未锁定建议 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{suggestions.length}</span>
								</h2>
								<div className="flex flex-wrap items-center gap-2">
									{activeBatchIds.length > 0 ? (
										<button
											type="button"
											data-testid="batch-lock-btn"
											disabled={lockPaper.isPending}
											onClick={() => lockBets(activeBatchIds, false)}
											className="rounded-md bg-primary px-2.5 py-1 text-xs font-medium text-primary-foreground disabled:opacity-40"
										>
											批量锁定为同一票据（{activeBatchIds.length} 笔）
										</button>
									) : null}
									{shopQueueCandidates.length > 1 ? (
										<button
											type="button"
											data-testid="open-shop-queue"
											onClick={() => {
												setShopQueue(shopQueueCandidates);
												setShopSheetBet(shopQueueCandidates[0] ?? null);
											}}
											className="rounded-md border border-primary/50 bg-primary/5 px-2.5 py-1 text-xs font-medium text-foreground hover:bg-primary/10"
										>
											手机连续打票队列（{shopQueueCandidates.length} 张）
										</button>
									) : null}
									<span className="text-xs text-muted-foreground">{suggestionHint}</span>
								</div>
							</div>
							{cancelTargetId !== null ? (
								<div
									data-testid="cancel-confirm-bar"
									className="mb-3 flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-1 px-3 py-2 text-xs"
								>
									<span className="font-medium text-foreground">
										确认作废建议 #{cancelTargetId}（不可撤销，保留留痕）：
									</span>
									<input
										type="text"
										data-testid={`cancel-reason-${cancelTargetId}`}
										placeholder="作废原因（可选）"
										value={cancelReason}
										onChange={(e) => setCancelReason(e.target.value)}
										className="w-48 rounded border border-input bg-background px-2 py-1 text-xs"
									/>
									<button
										type="button"
										data-testid={`confirm-cancel-${cancelTargetId}`}
										disabled={cancelMutation.isPending}
										onClick={() => cancelMutation.mutate({ betId: cancelTargetId, reason: cancelReason })}
										className="rounded bg-destructive px-2.5 py-1 text-xs font-medium text-destructive-foreground disabled:opacity-50"
									>
										确认作废
									</button>
									<button
										type="button"
										onClick={() => {
											setCancelTargetId(null);
											setCancelReason("");
										}}
										className="rounded border border-border px-2 py-1 text-xs text-muted-foreground hover:text-foreground"
									>
										返回
									</button>
								</div>
							) : null}
							<BetLifecycleTable
								rows={suggestions}
								timePick={(bet) => bet.created_at}
								emptyText="无未锁定建议。"
								leadingCell={
									paperSuggestions.length > 0
										? (bet) =>
												bet.mode === "paper" ? (
													<input
														type="checkbox"
														aria-label={`勾选建议 #${bet.id}`}
														data-testid={`select-bet-${bet.id}`}
														checked={selectedBatchIds.has(bet.id)}
														onChange={() =>
															setSelectedBatchIds((prev) => {
																const next = new Set(prev);
																if (next.has(bet.id)) next.delete(bet.id);
																else next.add(bet.id);
																return next;
															})
														}
													/>
												) : null
										: undefined
								}
								actions={(bet) => (
									<span className="flex flex-wrap items-center gap-2">
										{bet.mode === "paper" ? (
											<button
												type="button"
												data-testid={`lock-${bet.id}`}
												className="rounded-md bg-primary px-2 py-1 text-xs font-medium text-primary-foreground disabled:opacity-40"
												disabled={lockPaper.isPending}
												onClick={() => {
													const warning = kickoffWarning(bet);
													if (warning && !warnedBets.has(bet.id)) {
														setWarnedBets(new Set(warnedBets).add(bet.id));
														setMessage(warning);
														return;
													}
													lockBets([bet.id], false);
												}}
											>
												锁定纸面
											</button>
										) : null}
										{bet.market_kind === "fixed" &&
										bet.status === "open" &&
										!bet.execution_receipt &&
										!(bet.mode === "live" && bet.purchased) ? (
											<button
												type="button"
												data-testid={`open-shop-sheet-${bet.id}`}
												className="rounded-md border border-primary/50 bg-primary/5 px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-primary/10"
												onClick={() => {
													setShopQueue(undefined);
													setShopSheetBet(bet);
												}}
											>
												实票回录 / 打票
											</button>
										) : null}
										<button
											type="button"
											data-testid={`cancel-bet-${bet.id}`}
											onClick={() => {
												setCancelTargetId(bet.id);
												setCancelReason("");
											}}
											className="rounded-md border border-border px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
										>
											作废
										</button>
									</span>
								)}
							/>
						</section>

						<section aria-labelledby="bets-locked-heading" className="mb-8" data-testid="section-locked">
							<div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
								<h2 id="bets-locked-heading" className="text-sm font-medium">
									已锁定 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{locked.length}</span>
									<span className="ml-2 text-xs font-normal text-muted-foreground">
										{locked.length > 0 ? `${locked.length} 注待开奖/结算` : "等待开奖与结算"}
									</span>
								</h2>
								<button
									type="button"
									className="rounded-md border border-border px-3 py-1.5 text-sm transition-colors hover:bg-muted disabled:opacity-40"
									disabled={settle.isPending}
									onClick={() => settle.mutate()}
								>
									结算批跑
								</button>
							</div>
							<BetLifecycleTable
								rows={locked}
								timePick={(bet) => bet.locked_at ?? bet.created_at}
								emptyText="无已锁定注——建议锁定后在这里等待开奖。"
								actions={(bet) =>
									bet.status === "open" && bet.legs.length === 1 && bet.legs[0]?.market_code === "had" ? (
										<button
											type="button"
											data-testid={`bet-hedge-toggle-${bet.id}`}
											onClick={() => setHedgeBet((prev) => (prev?.id === bet.id ? null : bet))}
											className="rounded-md border border-border bg-card px-2 py-1 text-xs text-foreground hover:bg-muted"
										>
											{hedgeBet?.id === bet.id ? "收起对冲" : "跨场域对冲试算"}
										</button>
									) : null
								}
							/>
							{hedgeBet?.legs[0] ? (
								<div className="mt-3" data-testid={`bet-hedge-panel-${hedgeBet.id}`}>
									{hedgePmQuery.isPending ? (
										<p className="text-xs text-muted-foreground">读取关联 Polymarket 深度…</p>
									) : (
										<CrossVenueHedgeCalculator
											compact
											markets={hedgePmQuery.data ?? []}
											defaultSelection={
												hedgeBet.legs[0].selection_code === "d" || hedgeBet.legs[0].selection_code === "a"
													? hedgeBet.legs[0].selection_code
													: "h"
											}
											defaultStakeCny={hedgeBet.stake}
											defaultLockedOdds={hedgeBet.legs[0].locked_odds}
										/>
									)}
								</div>
							) : null}
						</section>

						<section aria-labelledby="bets-settled-heading" className="mb-8" data-testid="section-settled">
							<div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
								<h2 id="bets-settled-heading" className="text-sm font-medium">
									已结算 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{settled.length}</span>
								</h2>
								<span className="text-xs text-muted-foreground">
									{(bets.data?.length ?? 0) === 100
										? "展示最新 100 注（历史页聚合为全量口径）"
										: "复盘资格按证据链判定；盈亏红盈绿亏"}
								</span>
							</div>
							{bets.data ? (
								<BetLifecycleTable
									rows={settled}
									timePick={(bet) => bet.settled_at ?? bet.locked_at ?? bet.created_at}
									emptyText="尚无已结算注——开奖导入并结算后在这里复盘。"
								/>
							) : null}
						</section>

						<SlipsSummarySection slips={slipsScoped} />

						{cancelledDrafts.length > 0 ? (
							<details className="mb-8 rounded-lg border border-border px-4 py-2.5" data-testid="section-cancelled">
								<summary className="cursor-pointer text-xs text-muted-foreground hover:text-foreground">
									已作废草稿留痕（{cancelledDrafts.length} 笔 · 不入敞口与验证分母）
								</summary>
								<div className="mt-3">
									<BetLifecycleTable
										rows={cancelledDrafts}
										timePick={(bet) => bet.cancelled_at ?? bet.created_at}
										emptyText="无已作废记录。"
									/>
								</div>
							</details>
						) : null}
					</>
				) : null}

				<DrawResultsSyncPanel
					drawSyncData={drawSync.data}
					drawSyncError={drawSync.isError}
					drawResultsData={drawResults.data}
					drawResultsError={drawResults.isError}
					pendingDrawData={pendingDraw.data}
					todayData={today.data}
					pendingFixtures={pendingFixtures}
					openFixtureIds={openFixtureIds}
					onMessage={setMessage}
					onRefresh={() => invalidateSettlementViews(queryClient)}
				/>
			</div>

			<ShopExecutionSheet
				bet={shopSheetBet}
				queue={shopQueue}
				onSelectBet={(next) => setShopSheetBet(next)}
				open={shopSheetBet !== null}
				onOpenChange={(open) => {
					if (!open) {
						setShopSheetBet(null);
						setShopQueue(undefined);
					}
				}}
				onRecorded={(msg) => setMessage(msg)}
			/>
		</PageFrame>
	);
}
