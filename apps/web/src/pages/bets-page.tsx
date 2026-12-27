import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
	type Bet,
	cancelBet,
	fetchBets,
	fetchDrawResults,
	fetchDrawSyncStatus,
	fetchPendingDrawFixtures,
	fetchPolymarketShadow,
	fetchSlips,
	fetchTodayFixtures,
	importDrawResults,
	previewDrawResults,
	recordPurchase,
	runDrawSync,
	runSettlement,
} from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { CrossVenueHedgeCalculator } from "../components/data/cross-venue-hedge-calculator";
import { StatusBadge } from "../components/status-badge";
import { Badge } from "../components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { ShopExecutionSheet } from "../features/betting";
import {
	betsListKey,
	drawResultsKey,
	drawSyncKey,
	invalidateSettlementViews,
	openBetsKey,
	pendingDrawFixturesKey,
	slipsKey,
	todayFixturesKey,
} from "../lib/query-keys";
import {
	currentQuotes,
	earliestKickoffMs,
	errorText,
	legText,
	localTime,
	openBetFixtureIds,
	pnlClass,
	shortTime,
	stakeText,
	TABULAR_NUMS,
} from "../lib/ui";
import { useNow } from "../lib/use-now";

/**
 * 票 16：投注生命周期落地（票 06 定稿 = 唯一事实源）。
 * 增强分组表三段（未锁定建议 / 已锁定[纸面+真金回录，行内徽章区分] / 已结算），
 * 组头计数+待办提示、行内状态徽章（胜=profit 红、负=loss 绿，与红涨绿跌一致；
 * 底纹徽章文字用前景色——票 15 对比度结论）、时间倒序。
 * 真实回录 = 右侧 Drawer（实际金额/逐腿赔率/时点 + 提交前"建议快照 vs 实际条款"对照，
 * 金额≠建议时提示按实际条款记账）。赛果区按 06 预裁决 = 同步优先：票 42 点亮自动
 * 同步（官方 uniform 源，状态 + 主动触发；异常场次进待人工清单），人工录入保留为
 * 兜底/更正通道（更正必填原因 + 影响预览，ADR-0001 冲正/重算语义不变）。
 * 规则前置补充：锁定时对应场次开赛 <5 分钟先警示，不阻止——警示后再次点击继续。
 * 零 contract 变更；服务器校验仍为唯一权威。
 */

const FORWARD_LABELS: Record<string, string> = {
	included: "前瞻纳入",
	excluded_unlocked: "未锁定, 排除",
	excluded_post_kickoff: "锁定晚于开赛, 排除",
	excluded_price_source: "价格未验证, 排除",
	live_separate: "live 单独分组",
	missing_closing: "缺 closing",
	unknown: "资格未知",
};

/** 价格来源三分类（boundary-hardening 票 04 裁决②：面板可见维度）。 */
const PRICE_SOURCE_LABELS: Record<string, string> = {
	system_paper: "系统纸面",
	live_backfill: "真实回录",
	manual_research: "手工假设",
};

function PriceSourceBadge({ source }: { source: string | null | undefined }) {
	if (source === null || source === undefined) {
		return null; // 历史注未回溯打标（裁决③）
	}
	return (
		<Badge variant="outline" className="ml-1 text-muted-foreground" data-testid={`price-source-${source}`}>
			{PRICE_SOURCE_LABELS[source] ?? source}
		</Badge>
	);
}

function ModeBadge({ mode }: { mode: string }) {
	return mode === "live" ? (
		<Badge className="bg-profit/10 text-foreground" data-testid="mode-live">
			真金
		</Badge>
	) : (
		<Badge variant="outline" className="text-muted-foreground" data-testid="mode-paper">
			纸面
		</Badge>
	);
}

function reviewText(bet: Bet): string {
	return bet.review ? (FORWARD_LABELS[bet.review.forward] ?? bet.review.forward) : "—";
}

/** 各段的"时间"取该阶段事实时点，倒序即最近动作在前。 */
function sortByDesc(rows: Bet[], pick: (bet: Bet) => string | null): Bet[] {
	const at = (bet: Bet): number => {
		const parsed = new Date(pick(bet) ?? "").getTime();
		return Number.isNaN(parsed) ? 0 : parsed;
	};
	return [...rows].sort((a, b) => at(b) - at(a));
}

function BetTable({
	rows,
	timePick,
	actions,
	leadingCell,
	leadingHeader,
	emptyText,
}: {
	rows: Bet[];
	timePick: (bet: Bet) => string | null;
	/** 操作列（仅未锁定建议段有）：渲染在行尾。 */
	actions?: ((bet: Bet) => React.ReactNode) | undefined;
	leadingCell?: ((bet: Bet) => React.ReactNode) | undefined;
	leadingHeader?: React.ReactNode;
	emptyText: string;
}) {
	if (rows.length === 0) {
		return <p className="text-sm text-muted-foreground">{emptyText}</p>;
	}
	return (
		<div className="overflow-x-auto rounded-lg border border-border">
			<Table data-density="compact">
				<TableHeader>
					<TableRow>
						{leadingCell ? <TableHead className="w-8">{leadingHeader ?? null}</TableHead> : null}
						<TableHead>#</TableHead>
						<TableHead>模式</TableHead>
						<TableHead>内容</TableHead>
						<TableHead>注金(建议→实际)</TableHead>
						<TableHead>状态</TableHead>
						<TableHead>盈亏</TableHead>
						<TableHead>时间</TableHead>
						<TableHead>复盘资格</TableHead>
						{actions ? <TableHead>操作</TableHead> : null}
					</TableRow>
				</TableHeader>
				<TableBody>
					{rows.map((bet) => (
						<TableRow key={bet.id} data-testid="bet-row">
							{leadingCell ? <TableCell>{leadingCell(bet)}</TableCell> : null}
							<TableCell className={TABULAR_NUMS}>{bet.id}</TableCell>
							<TableCell>
								<ModeBadge mode={bet.mode} />
								<PriceSourceBadge source={bet.price_source} />
							</TableCell>
							<TableCell className="whitespace-nowrap">{legText(bet)}</TableCell>
							<TableCell className={`${TABULAR_NUMS} whitespace-nowrap`}>{stakeText(bet)}</TableCell>
							<TableCell>
								<StatusBadge status={bet.status} />
								{bet.execution_receipt ? (
									<Badge
										variant="outline"
										data-testid={`receipt-badge-${bet.id}`}
										className={`ml-1 text-[10px] ${
											bet.execution_receipt.outcome === "aborted_below_floor"
												? "border-destructive text-destructive"
												: "text-muted-foreground"
										}`}
									>
										{bet.execution_receipt.outcome === "aborted_below_floor"
											? "红线弃单"
											: `实票滑点 ${bet.execution_receipt.slippage_odds >= 0 ? "+" : ""}${bet.execution_receipt.slippage_odds.toFixed(2)}`}
									</Badge>
								) : null}
							</TableCell>
							<TableCell className={`${TABULAR_NUMS} whitespace-nowrap ${pnlClass(bet.profit)}`}>
								{bet.profit === null ? "—" : `${bet.profit >= 0 ? "+" : ""}${bet.profit.toFixed(2)}`}
							</TableCell>
							<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
								{shortTime(timePick(bet))}
							</TableCell>
							<TableCell className="text-xs whitespace-nowrap text-muted-foreground">{reviewText(bet)}</TableCell>
							{actions ? <TableCell className="whitespace-nowrap">{actions(bet)}</TableCell> : null}
						</TableRow>
					))}
				</TableBody>
			</Table>
		</div>
	);
}

type DrawForm = {
	fixtureId: string;
	homeGoals: string;
	awayGoals: string;
	isVoid: boolean;
	voidReason: string;
	correctionReason: string;
};

const EMPTY_DRAW_FORM: DrawForm = {
	fixtureId: "",
	homeGoals: "",
	awayGoals: "",
	isVoid: false,
	voidReason: "",
	correctionReason: "",
};

export function BetsPage({
	embedded = false,
	mode: isolatedMode,
}: {
	embedded?: boolean;
	mode?: "paper" | "live";
} = {}) {
	const queryClient = useQueryClient();
	const [message, setMessage] = useState<string | null>(null);
	// 已警示过的建议（票 06 规则前置：开赛 <5 分钟先警示，不阻止——再次点击继续）
	const [warnedBets, setWarnedBets] = useState<ReadonlySet<number>>(new Set());
	const [shopSheetBet, setShopSheetBet] = useState<Bet | null>(null);
	const [shopQueue, setShopQueue] = useState<readonly Bet[] | undefined>(undefined);
	const [selectedBatchIds, setSelectedBatchIds] = useState<ReadonlySet<number>>(new Set());
	const [cancelTargetId, setCancelTargetId] = useState<number | null>(null);
	const [cancelReason, setCancelReason] = useState("");
	const [hedgeBet, setHedgeBet] = useState<Bet | null>(null);
	const hedgeFixtureId = hedgeBet?.legs[0]?.fixture_id;
	const hedgePmQuery = useQuery({
		queryKey: ["polymarket", "shadow", hedgeFixtureId ?? 0],
		queryFn: () => fetchPolymarketShadow(hedgeFixtureId),
		enabled: hedgeFixtureId !== undefined,
		staleTime: 15_000,
	});
	const [drawForm, setDrawForm] = useState<DrawForm>(EMPTY_DRAW_FORM);
	const [preview, setPreview] = useState<Awaited<ReturnType<typeof previewDrawResults>> | null>(null);

	const bets = useQuery({
		queryKey: betsListKey(isolatedMode),
		queryFn: () => fetchBets(isolatedMode ? { mode: isolatedMode } : undefined),
	});
	// 票 10：列表面有界最新 100——未锁定建议/已锁定两段（待办集合，天然小）
	// 改走 only_open 面（服务端不有界），已结算段留有界列表（渲染事实）
	const openBets = useQuery({ queryKey: openBetsKey, queryFn: () => fetchBets({ only_open: true }) });
	const drawResults = useQuery({ queryKey: drawResultsKey, queryFn: () => fetchDrawResults() });
	const pendingDraw = useQuery({ queryKey: pendingDrawFixturesKey, queryFn: fetchPendingDrawFixtures });
	const drawSync = useQuery({ queryKey: drawSyncKey, queryFn: () => fetchDrawSyncStatus() });
	const today = useQuery({ queryKey: todayFixturesKey(1), queryFn: () => fetchTodayFixtures(undefined, 1) });
	const slips = useQuery({ queryKey: slipsKey, queryFn: () => fetchSlips() });
	const now = useNow(); // 共享滴答时钟：倒计时/年龄不冻结在一次性渲染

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
		if (!kickoffById.has(p.fixture_id)) {
			kickoffById.set(p.fixture_id, p.kickoff_utc);
		}
	}

	function refresh() {
		invalidateSettlementViews(queryClient);
	}

	// ---- 生命周期三段（票 06 + WC-05 双账本强隔离与作废隔离），各段倒序 ----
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

	// ---- 规则前置（票 06 补充）：锁定时段最早开赛 <5 分钟（或已开赛）先警示 ----
	function kickoffWarning(bet: Bet): string | null {
		const earliest = earliestKickoffMs(bet.legs, kickoffById);
		if (earliest === null) {
			return null;
		}
		const minutes = Math.round((earliest - now) / 60_000);
		if (minutes >= 5) {
			return null;
		}
		return minutes <= 0
			? `建议 #${bet.id} 含已开赛场次——锁定后复盘将按"锁定晚于开赛"排除。再次点击确认锁定。`
			: `建议 #${bet.id} 含场次将在 ${minutes} 分钟后开赛（不足 5 分钟）——锁定后可能失去前瞻复盘资格。再次点击确认锁定。`;
	}

	// 价变确认（票 04 裁决①）：锁定时服务器报价已变 → 409 展示新价，
	// 用户确认后按服务器价落库（allow_price_update）。attempts 走 ref：
	// onError 闭包里 mutation.variables 尚未提交本次值
	const [priceConfirm, setPriceConfirm] = useState<{
		betIds: number[];
		odds: number;
		legCount: number;
	} | null>(null);
	const lockPaper = useMutation({
		mutationFn: (input: { betIds: number[]; allowPriceUpdate: boolean }) =>
			recordPurchase({
				bet_ids: input.betIds,
				allow_price_update: input.allowPriceUpdate,
			}),
		onSuccess: (slip) => {
			setMessage(
				slip.bet_count > 1
					? `已批量锁定 ${slip.bet_count} 笔纸面建议为票 #${slip.id}（¥${slip.stake_total.toFixed(2)}，不产生真金流水）`
					: `已锁定纸面票 #${slip.id}（¥${slip.stake_total.toFixed(2)}，不产生真金流水）`,
			);
			setPriceConfirm(null);
			setSelectedBatchIds(new Set());
			refresh();
		},
		onError: (error, variables) => {
			const quotes = currentQuotes(error);
			const first = quotes?.[0];
			if (quotes !== null && first !== undefined) {
				setPriceConfirm({
					betIds: variables.betIds,
					odds: first.server_odds,
					legCount: quotes.length,
				});
				setMessage(
					`报价已变（${quotes
						.map((q) => `${q.selection_code} → ${q.server_odds.toFixed(2)}`)
						.join("、")}）——请确认按服务器新价锁定`,
				);
			} else {
				setMessage(`锁定失败：${errorText(error)}`);
			}
		},
	});

	function lockBets(betIds: number[], allowPriceUpdate: boolean) {
		setPriceConfirm(null);
		lockPaper.mutate({ betIds, allowPriceUpdate });
	}

	function handleLock(bet: Bet) {
		const warning = kickoffWarning(bet);
		if (warning && !warnedBets.has(bet.id)) {
			setWarnedBets(new Set(warnedBets).add(bet.id));
			setMessage(warning);
			return;
		}
		lockBets([bet.id], false);
	}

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
			refresh();
		},
		onError: (error) => setMessage(`作废失败：${errorText(error)}`),
	});

	function toggleBatchSelect(betId: number) {
		setSelectedBatchIds((prev) => {
			const next = new Set(prev);
			if (next.has(betId)) {
				next.delete(betId);
			} else {
				next.add(betId);
			}
			return next;
		});
	}

	// ---- 赛果同步面板（WC-05：近 3 日已开赛无赛果 ∪ 所有挂未结注场次，彻底消除跨夜场隐身） ----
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

	const settle = useMutation({
		mutationFn: () => runSettlement(),
		onSuccess: (stats) => {
			setMessage(
				`结算完成：${stats.settled} 注落定（胜 ${stats.won} / 负 ${stats.lost} / 退款 ${stats.void}），${stats.still_open} 注待开`,
			);
			refresh();
		},
		onError: (error) => setMessage(`结算失败：${errorText(error)}`),
	});

	const syncNow = useMutation({
		mutationFn: () => runDrawSync(),
		onSuccess: (status) => {
			const run = status.last_run;
			setMessage(
				run
					? `同步完成：新落库 ${run.imported} 场、一致 ${run.unchanged} 场、待人工 ${run.pending_manual.length} 场（来源 ${run.source}）`
					: "同步完成（无记录）",
			);
			refresh();
		},
		onError: (error) => setMessage(`同步失败：${errorText(error)}`),
	});

	function drawPayload() {
		return {
			source: "manual",
			results: [
				{
					fixture_id: Number(drawForm.fixtureId),
					home_goals: Number(drawForm.homeGoals),
					away_goals: Number(drawForm.awayGoals),
					void: drawForm.isVoid,
					void_reason: drawForm.isVoid && drawForm.voidReason.trim() !== "" ? drawForm.voidReason.trim() : null,
					correction_reason: drawForm.correctionReason.trim() === "" ? null : drawForm.correctionReason.trim(),
				},
			],
		};
	}

	const doPreview = useMutation({
		mutationFn: () => previewDrawResults(drawPayload()),
		onSuccess: (data) => {
			setPreview(data);
			setMessage(null);
		},
		onError: (error) => setMessage(`预览失败：${errorText(error)}`),
	});

	const importResult = useMutation({
		mutationFn: () => importDrawResults(drawPayload()),
		onSuccess: (result) => {
			setMessage(`已导入 ${result.imported} 条开奖结果（更正已原子重算与冲正）`);
			setPreview(null);
			setDrawForm(EMPTY_DRAW_FORM);
			refresh();
		},
		onError: (error) => setMessage(`导入失败：${errorText(error)}`),
	});

	const fixtureOptionsMap = new Map<number, string>();
	for (const fixture of today.data ?? []) {
		fixtureOptionsMap.set(fixture.fixture_id, `${fixture.match_code} ${fixture.home_team} vs ${fixture.away_team}`);
	}
	for (const pendingItem of pendingDraw.data ?? []) {
		if (!fixtureOptionsMap.has(pendingItem.fixture_id)) {
			const code = pendingItem.match_code ?? `#${pendingItem.fixture_id}`;
			fixtureOptionsMap.set(pendingItem.fixture_id, `${code} ${pendingItem.home_team} vs ${pendingItem.away_team}`);
		}
	}
	const fixtureOptions = [...fixtureOptionsMap.entries()].map(([value, label]) => ({ value, label }));
	const staleOpenFixtureIds: number[] = Array.from(openFixtureIds).filter(
		(fixtureId) => !fixtureOptionsMap.has(fixtureId),
	);
	const openBetFixtures = staleOpenFixtureIds.map((fixtureId) => ({
		value: fixtureId,
		label: `#${fixtureId}（历史在途场次）`,
	}));

	const paperSuggestions = suggestions.filter((bet) => bet.mode === "paper");
	const activeBatchIds = paperSuggestions.filter((bet) => selectedBatchIds.has(bet.id)).map((bet) => bet.id);
	const shopQueueCandidates = suggestions.filter(
		(bet) => bet.market_kind === "fixed" && bet.status === "open" && !bet.execution_receipt,
	);

	const existing = drawResults.data?.find((row) => row.fixture_id === Number(drawForm.fixtureId));
	const suggestionHint = suggestions.some((bet) => bet.mode === "live")
		? "真金建议回录实际条款后入账；纸面锁定不产生真金流水"
		: "纸面锁定不产生真金流水；锁定后进入复盘样本";

	return (
		<PageFrame title="投注" embedded={embedded}>
			<div className="pb-4">
				<header className="mb-5">
					<p className="text-sm text-muted-foreground">
						建议（未锁定）→ 锁定 / 真实回录 → 开奖导入 → 结算 → 复盘。纸面是模拟收益不进真金资金池；开奖是唯一事实源，
						更正保留原因并原子重算与冲正。
					</p>
				</header>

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
							<BetTable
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
														onChange={() => toggleBatchSelect(bet.id)}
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
												onClick={() => handleLock(bet)}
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
							<BetTable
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
									{/* 列表窗打满=更早注不在窗内（含混合 open 行挤占窗的情形）；
										展示面截断被明示，经济账始终走历史页全量口径 */}
									{(bets.data?.length ?? 0) === 100
										? "展示最新 100 注（历史页聚合为全量口径）"
										: "复盘资格按证据链判定；盈亏红盈绿亏"}
								</span>
							</div>
							{bets.data ? (
								<BetTable
									rows={settled}
									timePick={(bet) => bet.settled_at ?? bet.locked_at ?? bet.created_at}
									emptyText="尚无已结算注——开奖导入并结算后在这里复盘。"
								/>
							) : null}
						</section>

						<section aria-labelledby="bets-slips-heading" className="mb-8" data-testid="section-slips">
							<h2 id="bets-slips-heading" className="mb-3 text-sm font-medium">
								票级状态 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{slipsScoped.length}</span>
							</h2>
							{slipsScoped.length > 0 ? (
								<div className="overflow-x-auto rounded-lg border border-border">
									<Table data-density="compact">
										<TableHeader>
											<TableRow>
												<TableHead>#</TableHead>
												<TableHead>模式</TableHead>
												<TableHead>注数</TableHead>
												<TableHead>票金</TableHead>
												<TableHead>票盈亏 / 奖级结算</TableHead>
												<TableHead>回录时点</TableHead>
											</TableRow>
										</TableHeader>
										<TableBody>
											{slipsScoped.map((slip) => {
												const isPoolSlip = slip.combination_count > 0 || slip.quarantined_combinations > 0;
												const poolNet = slip.pool_net_profit ?? null;
												return (
													<TableRow key={slip.id} data-testid="slip-row">
														<TableCell className={TABULAR_NUMS}>{slip.id}</TableCell>
														<TableCell>
															<ModeBadge mode={slip.mode} />
															{slip.pool_market_code ? (
																<Badge variant="outline" className="ml-1 text-[10px] text-muted-foreground">
																	{slip.pool_market_code.toUpperCase()}
																	{slip.pool_period_no ? ` · ${slip.pool_period_no}` : ""}
																</Badge>
															) : null}
														</TableCell>
														<TableCell className={TABULAR_NUMS}>
															{isPoolSlip ? slip.combination_count : slip.bet_count}
														</TableCell>
														<TableCell className={TABULAR_NUMS}>
															¥{(isPoolSlip ? slip.pool_stake_total : slip.stake_total).toFixed(2)}
														</TableCell>
														<TableCell
															className={
																isPoolSlip && slip.pool_settlement_status !== "settled"
																	? "whitespace-nowrap text-xs text-muted-foreground"
																	: `${TABULAR_NUMS} whitespace-nowrap ${pnlClass(isPoolSlip ? poolNet : slip.profit_total)}`
															}
														>
															{isPoolSlip ? (
																slip.pool_settlement_status === "settled" && poolNet !== null ? (
																	<span data-testid="slip-pool-settled">
																		{poolNet >= 0 ? "+" : ""}
																		{poolNet.toFixed(2)}
																		{(() => {
																			const tierEntries = Object.entries(slip.pool_tier_hits ?? {}).filter(
																				([, count]) => count > 0,
																			);
																			const details: string[] = [];
																			if (tierEntries.length > 0) {
																				details.push(
																					`命中 ${tierEntries
																						.map(
																							([lvl, count]) =>
																								`${count}注${lvl === "1" ? "一等奖" : lvl === "2" ? "二等奖" : lvl}`,
																						)
																						.join("、")}`,
																				);
																			}
																			if (typeof slip.pool_gross_payout === "number" && slip.pool_gross_payout > 0) {
																				details.push(`毛奖 ¥${slip.pool_gross_payout.toFixed(2)}`);
																			}
																			if (slip.pool_tax_withheld && slip.pool_tax_withheld > 0) {
																				details.push(`已扣税 ¥${slip.pool_tax_withheld.toFixed(2)}`);
																			}
																			return details.length > 0 ? `（${details.join(" · ")}）` : "";
																		})()}
																	</span>
																) : slip.pool_settlement_status === "awaiting_payout_tier" ? (
																	<span
																		data-testid="slip-pool-awaiting-payout"
																		className="rounded bg-warning/15 px-1.5 py-0.5 text-warning"
																	>
																		待补官方派彩奖金
																	</span>
																) : (
																	<span data-testid="slip-pool-pending">待结算（待赛果齐备）</span>
																)
															) : (
																<>
																	{slip.profit_total >= 0 ? "+" : ""}
																	{slip.profit_total.toFixed(2)}
																</>
															)}
														</TableCell>
														<TableCell className={`${TABULAR_NUMS} text-muted-foreground`}>
															{shortTime(slip.created_at)}
														</TableCell>
													</TableRow>
												);
											})}
										</TableBody>
									</Table>
								</div>
							) : (
								<p className="text-sm text-muted-foreground">无回录票。</p>
							)}
						</section>
						{cancelledDrafts.length > 0 ? (
							<details className="mb-8 rounded-lg border border-border px-4 py-2.5" data-testid="section-cancelled">
								<summary className="cursor-pointer text-xs text-muted-foreground hover:text-foreground">
									已作废草稿留痕（{cancelledDrafts.length} 笔 · 不入敞口与验证分母）
								</summary>
								<div className="mt-3">
									<BetTable
										rows={cancelledDrafts}
										timePick={(bet) => bet.cancelled_at ?? bet.created_at}
										emptyText="无已作废记录。"
									/>
								</div>
							</details>
						) : null}
					</>
				) : null}

				{/* 赛果同步面板（票 06 预裁决 = 同步优先，人工兜底）：同步状态区 + 待出赛果 + 人工录入 */}
				<section
					aria-labelledby="bets-results-heading"
					className="rounded-lg border border-border p-4"
					data-testid="section-results"
				>
					<h2 id="bets-results-heading" className="mb-1 text-sm font-medium">
						赛果同步
					</h2>
					<p className="mb-4 text-xs text-muted-foreground">
						开奖为唯一事实源（ADR-0001）；更正保留来源、旧新值与原因，已结记录经重算与差额冲正更新。
					</p>

					{/* 同步状态区（票 42 点亮）：上次同步元信息 + 待人工清单 + 主动触发 */}
					<div data-testid="sync-status" className="mb-4 rounded-md border border-border bg-card px-3 py-2.5 text-sm">
						{drawSync.isError ? (
							<p className="text-xs text-muted-foreground">同步状态加载失败——同步触发仍可用。</p>
						) : drawSync.data ? (
							<>
								<div className="flex flex-wrap items-center gap-x-4 gap-y-1">
									{drawSync.data.last_run ? (
										<>
											<span>
												上次同步 <span className={TABULAR_NUMS}>{shortTime(drawSync.data.last_run.observed_at)}</span>{" "}
												（来源 {drawSync.data.last_run.source}）
											</span>
											<span className={TABULAR_NUMS}>
												新 {drawSync.data.last_run.imported} / 一致 {drawSync.data.last_run.unchanged}
											</span>
										</>
									) : (
										<span className="text-muted-foreground">从未同步</span>
									)}
									<span className={TABULAR_NUMS}>待出 {drawSync.data.pending_results} 场</span>
									<button
										type="button"
										data-testid="sync-trigger"
										className="ml-auto rounded-md border border-border px-2.5 py-1 text-xs transition-colors hover:bg-muted disabled:opacity-50"
										disabled={syncNow.isPending}
										onClick={() => syncNow.mutate()}
									>
										{syncNow.isPending ? "同步中…" : "立即同步"}
									</button>
								</div>
								{drawSync.data.last_run && drawSync.data.last_run.pending_manual.length > 0 ? (
									<div className="mt-2 border-t border-border pt-2" data-testid="sync-pending-manual">
										<p className="mb-1 text-xs text-muted-foreground">
											待人工 {drawSync.data.last_run.pending_manual.length}{" "}
											场（无效场次/对不上/与已存不一致——不同步，人工兜底）
										</p>
										<ul className="space-y-0.5 text-xs text-muted-foreground">
											{drawSync.data.last_run.pending_manual.map((item) => (
												<li key={`${item.business_date}-${item.code}`} className={TABULAR_NUMS}>
													{item.business_date} {item.code}：{item.reason}
												</li>
											))}
										</ul>
									</div>
								) : null}
							</>
						) : (
							<p className="text-xs text-muted-foreground">同步状态加载中…</p>
						)}
					</div>

					<div className="mb-4" data-testid="draw-pending">
						<h3 className="mb-2 text-xs font-medium text-muted-foreground">
							待出赛果 <span className={TABULAR_NUMS}>{pendingFixtures.length}</span> 场（已开赛、无开奖）
						</h3>
						{drawResults.isError ? (
							<p className="text-xs text-muted-foreground">开奖记录加载失败——待出判定暂缺。</p>
						) : pendingFixtures.length === 0 ? (
							<p className="text-xs text-muted-foreground">今日场次暂无待出赛果——已开赛场次会出现在这里。</p>
						) : (
							<ul className="space-y-1.5">
								{pendingFixtures.map((fixture) => (
									<li
										key={fixture.fixture_id}
										data-testid="draw-pending-row"
										className="flex flex-wrap items-center gap-2 rounded-md border border-border px-3 py-1.5 text-sm"
									>
										<span className="text-xs text-muted-foreground">{fixture.match_code}</span>
										<span>
											{fixture.home_team} vs {fixture.away_team}
										</span>
										<span className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
											{localTime(fixture.kickoff_utc)} 开赛
										</span>
										{fixture.has_open_bet ? (
											<span className="rounded bg-warning/10 px-1.5 py-0.5 text-xs text-foreground">挂未结注</span>
										) : null}
										<button
											type="button"
											aria-label={`录入 ${fixture.match_code}`}
											className="ml-auto rounded-md border border-border px-2 py-0.5 text-xs transition-colors hover:bg-muted"
											onClick={() => setDrawForm({ ...EMPTY_DRAW_FORM, fixtureId: String(fixture.fixture_id) })}
										>
											录入
										</button>
									</li>
								))}
							</ul>
						)}
					</div>

					{/* 人工录入 = 兜底/更正通道（同步冲突、无效场次、口径异常），更正必填原因 + 影响预览 */}
					<h3 className="mb-2 text-xs font-medium text-muted-foreground">人工录入（兜底/更正通道，官方口径）</h3>
					<form
						className="flex flex-wrap items-end gap-3 text-sm"
						onSubmit={(event) => {
							event.preventDefault();
							importResult.mutate();
						}}
					>
						<label className="flex flex-col gap-1">
							<span className="text-xs text-muted-foreground">场次</span>
							<select
								required
								data-testid="draw-fixture"
								className="w-56 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
								value={drawForm.fixtureId}
								onChange={(event) => setDrawForm({ ...drawForm, fixtureId: event.target.value })}
							>
								<option value="">选择场次…</option>
								{[...fixtureOptions, ...openBetFixtures].map((option) => (
									<option key={option.value} value={option.value}>
										{option.label}
									</option>
								))}
							</select>
						</label>
						<label className="flex flex-col gap-1">
							<span className="text-xs text-muted-foreground">主队进球</span>
							<input
								required
								type="number"
								min={0}
								data-testid="draw-home"
								className="w-20 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
								value={drawForm.homeGoals}
								onChange={(event) => setDrawForm({ ...drawForm, homeGoals: event.target.value })}
							/>
						</label>
						<label className="flex flex-col gap-1">
							<span className="text-xs text-muted-foreground">客队进球</span>
							<input
								required
								type="number"
								min={0}
								data-testid="draw-away"
								className="w-20 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
								value={drawForm.awayGoals}
								onChange={(event) => setDrawForm({ ...drawForm, awayGoals: event.target.value })}
							/>
						</label>
						<label className="flex items-center gap-1 pb-1.5">
							<input
								type="checkbox"
								data-testid="draw-void"
								checked={drawForm.isVoid}
								onChange={(event) => setDrawForm({ ...drawForm, isVoid: event.target.checked })}
							/>
							<span className="text-xs text-muted-foreground">无效场次</span>
						</label>
						{drawForm.isVoid ? (
							<label className="flex flex-col gap-1">
								<span className="text-xs text-muted-foreground">无效原因</span>
								<input
									data-testid="draw-void-reason"
									className="w-32 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
									value={drawForm.voidReason}
									onChange={(event) => setDrawForm({ ...drawForm, voidReason: event.target.value })}
								/>
							</label>
						) : null}
						{existing ? (
							<label className="flex flex-col gap-1">
								<span className="text-xs text-muted-foreground">
									更正原因（已有 {existing.home_goals}:{existing.away_goals}
									{existing.void ? " 无效" : ""}，必填）
								</span>
								<input
									required
									data-testid="draw-correction-reason"
									className="w-44 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
									value={drawForm.correctionReason}
									onChange={(event) => setDrawForm({ ...drawForm, correctionReason: event.target.value })}
								/>
							</label>
						) : null}
						<button
							type="button"
							data-testid="draw-preview"
							className="rounded-md border border-border px-3 py-1.5 transition-colors hover:bg-muted disabled:opacity-40"
							disabled={
								doPreview.isPending ||
								drawForm.fixtureId === "" ||
								(!drawForm.isVoid && (drawForm.homeGoals === "" || drawForm.awayGoals === ""))
							}
							onClick={() => doPreview.mutate()}
						>
							影响预览
						</button>
						<button
							type="submit"
							data-testid="draw-import"
							className="rounded-md bg-primary px-3 py-1.5 font-medium text-primary-foreground disabled:opacity-40"
							disabled={
								importResult.isPending || (!drawForm.isVoid && (drawForm.homeGoals === "" || drawForm.awayGoals === ""))
							}
						>
							导入
						</button>
					</form>

					{preview ? (
						<div
							className="mt-4 rounded-md border border-border bg-muted/40 p-3 text-sm"
							data-testid="draw-preview-result"
						>
							<p className="mb-2 font-medium">
								预览（只读，导入才执行重算与冲正）：
								{preview.results.map((change) => (
									<span key={change.fixture_id} className="ml-2 text-muted-foreground">
										#{change.fixture_id}
										{change.is_correction
											? ` 更正 ${change.previous?.["home_goals"]}:${change.previous?.["away_goals"]} → ${change.replacement["home_goals"]}:${change.replacement["away_goals"]}`
											: " 首次导入"}
									</span>
								))}
							</p>
							{preview.affected_bets.length === 0 ? (
								<p className="text-muted-foreground">无受影响注。</p>
							) : (
								<table className="w-full text-xs">
									<thead>
										<tr className="text-left text-muted-foreground">
											<th className="px-2 py-1">注</th>
											<th className="px-2 py-1">当前</th>
											<th className="px-2 py-1">投影</th>
											<th className="px-2 py-1">兑付差</th>
										</tr>
									</thead>
									<tbody>
										{preview.affected_bets.map((bet) => (
											<tr key={bet.bet_id} data-testid="preview-affected-row">
												<td className="px-2 py-1">#{bet.bet_id}</td>
												<td className="px-2 py-1">
													{bet.status_current}
													{bet.payout_current === null ? "" : ` ¥${bet.payout_current.toFixed(2)}`}
												</td>
												<td className="px-2 py-1">
													{bet.status_projected}
													{bet.payout_projected === null ? "" : ` ¥${bet.payout_projected.toFixed(2)}`}
												</td>
												<td className={`${TABULAR_NUMS} px-2 py-1`}>
													{bet.delta_payout === null
														? "—"
														: `${bet.delta_payout >= 0 ? "+" : ""}${bet.delta_payout.toFixed(2)}`}
												</td>
											</tr>
										))}
									</tbody>
								</table>
							)}
						</div>
					) : null}
				</section>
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
