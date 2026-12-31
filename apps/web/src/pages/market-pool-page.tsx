import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	createPoolSlip,
	evaluatePoolSlipActuarial,
	fetchBankroll,
	fetchPoolPeriodDetail,
	fetchPoolPeriods,
	fetchPoolSyncStatus,
	type MatchTacticalAnnotation,
	previewPoolSlip,
	runPoolSync,
} from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import { MarketTabs } from "../components/market-tabs";
import { PoolPreviewStatus, poolPreviewBlockLabel, poolPreviewGate } from "../components/pool-preview-status";
import {
	bestSelection,
	MAX_PICK9_BANKERS,
	type PoolGame,
	type PoolPickEntry,
	type PoolSelectionCode,
	PoolSlotList,
	selectionOf,
} from "../components/pool-slots";
import { bankrollForAdvice, StakeAdviceNote } from "../features/betting";
import { EvidenceCardSection } from "../features/evidence";
import {
	type AdoptedPoolTicket,
	PoolGenerator,
	PoolPayoutEntrySection,
	PoolTargetPlanner,
	PoolWheelOptimizer,
} from "../features/pool";
import { poolTicketAdvice } from "../lib/pool-ticket-ev";
import {
	bankrollKey,
	invalidatePoolViews,
	poolPeriodDetailKey,
	poolPeriodsKeyFor,
	poolSlipPreviewKey,
	poolSyncStatusKey,
	slipsKey,
} from "../lib/query-keys";
import { errorText, shortTime, TABULAR_NUMS } from "../lib/ui";

const POOL_PERIOD_PAGE_SIZE = 50;
const POOL_SLOTS = 14;
const PICK9 = 9;
const HAD_TO_POOL_CODE: Record<PoolSelectionCode, string> = { h: "3", d: "1", a: "0" };
const SELECTION_ORDER: readonly PoolSelectionCode[] = ["h", "d", "a"];
const STAKE_PER_COMBINATION = 2;

function resolveUrlPoolGame(searchObj: Record<string, unknown>): PoolGame {
	if (searchObj["poolGame"] === "ttt14" || searchObj["market"] === "ttt14") {
		return "ttt14";
	}
	return "pick9";
}

export function MarketPoolPage({ embedded = false }: { embedded?: boolean } = {}) {
	const location = useLocation();
	const navigate = useNavigate();
	const searchRecord = (location.search ?? {}) as Record<string, unknown>;
	const [game, setGame] = useState<PoolGame>(() => resolveUrlPoolGame(searchRecord));

	useEffect(() => {
		const nextFromUrl = resolveUrlPoolGame((location.search ?? {}) as Record<string, unknown>);
		setGame((cur) => (cur === nextFromUrl ? cur : nextFromUrl));
	}, [location.search]);

	function switchGame(nextGame: PoolGame) {
		setGame(nextGame);
		if (nextGame === "ttt14") {
			setBankers([]);
		}
		setSubmitResult(null);
		if (location.pathname === "/desk") {
			void navigate({
				to: "/desk",
				search: (prev) => ({ ...prev, view: "pool", poolGame: nextGame, market: nextGame }),
				replace: true,
			});
		} else if (location.pathname === "/markets/pool") {
			void navigate({
				to: "/markets/pool",
				search: (prev) => ({ ...prev, poolGame: nextGame, market: nextGame }),
				replace: true,
			});
		}
	}

	const [periodQueryText, setPeriodQueryText] = useState("");
	const [periodPage, setPeriodPage] = useState(0);
	const normalizedPeriodQuery = periodQueryText.trim();
	const periodsQuery = useQuery({
		queryKey: poolPeriodsKeyFor("ttt14", {
			limit: POOL_PERIOD_PAGE_SIZE,
			offset: periodPage * POOL_PERIOD_PAGE_SIZE,
			summaryOnly: true,
			...(normalizedPeriodQuery ? { q: normalizedPeriodQuery } : {}),
		}),
		queryFn: () =>
			fetchPoolPeriods({
				market_code: "ttt14",
				limit: POOL_PERIOD_PAGE_SIZE,
				offset: periodPage * POOL_PERIOD_PAGE_SIZE,
				summary_only: true,
				...(normalizedPeriodQuery ? { q: normalizedPeriodQuery } : {}),
			}),
	});
	const syncQuery = useQuery({ queryKey: poolSyncStatusKey, queryFn: fetchPoolSyncStatus });
	const bankrollQuery = useQuery({ queryKey: bankrollKey, queryFn: fetchBankroll });
	const queryClient = useQueryClient();

	const periods = periodsQuery.data ?? [];
	const defaultPeriod = periods.find((p) => p.status === "on_sale") ?? periods[0];
	const [period, setPeriod] = useState<string | null>(null);
	const activePeriod =
		period !== null && (normalizedPeriodQuery === "" || periods.some((p) => p.period_no === period))
			? period
			: defaultPeriod?.period_no;
	const hasNextPeriodPage = periods.length >= POOL_PERIOD_PAGE_SIZE;
	const detailQuery = useQuery({
		queryKey: poolPeriodDetailKey(activePeriod),
		queryFn: () => fetchPoolPeriodDetail(activePeriod ?? ""),
		enabled: activePeriod !== undefined,
	});

	const syncMutation = useMutation({
		mutationFn: runPoolSync,
		onSuccess: () => {
			invalidatePoolViews(queryClient);
		},
	});

	const [picks, setPicks] = useState<Record<number, PoolSelectionCode[]>>({});
	const [bankers, setBankers] = useState<number[]>([]);
	const [submitResult, setSubmitResult] = useState<string | null>(null);
	const [studyDrawerOpen, setStudyDrawerOpen] = useState(false);
	const [tacticalAnnotations, setTacticalAnnotations] = useState<MatchTacticalAnnotation[]>([]);
	const annotationsBySeq = useMemo(
		() => new Map(tacticalAnnotations.map((ann) => [ann.match_seq, ann])),
		[tacticalAnnotations],
	);

	const userPickedPeriod = useRef<string | null>(null);
	useEffect(() => {
		if (activePeriod !== userPickedPeriod.current) {
			userPickedPeriod.current = activePeriod ?? null;
			setPicks({});
			setBankers([]);
			setSubmitResult(null);
			setStudyDrawerOpen(false);
			setTacticalAnnotations([]);
		}
	}, [activePeriod]);

	const submitMutation = useMutation({
		mutationFn: createPoolSlip,
		onSuccess: (slip) => {
			setSubmitResult(
				`已建纸面池票 #${slip.id}（${slip.combination_count} 注 × ¥${STAKE_PER_COMBINATION}，合计 ¥${slip.pool_stake_total.toFixed(2)}）`,
			);
			void queryClient.invalidateQueries({ queryKey: slipsKey });
		},
		onError: (error) => setSubmitResult(`提交失败：${errorText(error)}`),
	});

	const detail = detailQuery.data;
	const matches = detail?.matches ?? [];
	const isPoolActive = detail?.pool_regime === "active";
	const hasProxyShare = useMemo(
		() => matches.some((m) => m.selections.some((s) => s.share_source === "diagnostic_proxy_share")),
		[matches],
	);
	const [estSalesYuan, setEstSalesYuan] = useState("40000000");
	const [estRolloverYuan, setEstRolloverYuan] = useState("0");
	const [estBonus1Yuan, setEstBonus1Yuan] = useState("0");
	const actuarialMutation = useMutation({ mutationFn: evaluatePoolSlipActuarial });

	const effectiveBankers = useMemo(
		() => (game === "pick9" ? bankers.filter((seq) => (picks[seq]?.length ?? 0) > 0) : []),
		[bankers, game, picks],
	);

	const pickedEntries: PoolPickEntry[] = useMemo(
		() =>
			matches.flatMap((m) => {
				const codes = picks[m.match_seq];
				return !codes || codes.length === 0
					? []
					: [{ match: m, codes, isBanker: effectiveBankers.includes(m.match_seq) }];
			}),
		[effectiveBankers, matches, picks],
	);

	const picksPayload = useMemo(
		() =>
			pickedEntries.flatMap(({ match, codes }) =>
				codes.map((code) => ({
					match_seq: match.match_seq,
					selection_code: HAD_TO_POOL_CODE[code],
					...(match.fixture_id === null || match.fixture_id === undefined ? {} : { fixture_id: match.fixture_id }),
				})),
			),
		[pickedEntries],
	);

	const picksSignature = useMemo(
		() =>
			JSON.stringify({
				game,
				picks: picksPayload.map(({ match_seq, selection_code }) => [match_seq, selection_code]),
				bankers: effectiveBankers,
			}),
		[effectiveBankers, game, picksPayload],
	);

	const previewQuery = useQuery({
		queryKey: poolSlipPreviewKey(game, activePeriod, picksSignature),
		queryFn: () =>
			previewPoolSlip({
				market_code: game,
				stake_per_combination: STAKE_PER_COMBINATION,
				picks: picksPayload,
				...(effectiveBankers.length > 0 ? { bankers: effectiveBankers } : {}),
			}),
		enabled: picksPayload.length > 0,
		placeholderData: (previous) => previous,
	});

	const previewGate = poolPreviewGate(previewQuery);
	const comboCount = previewQuery.data?.combination_count ?? 0;

	const requiredMatches = game === "ttt14" ? POOL_SLOTS : PICK9;
	const slotsSatisfied = game === "ttt14" ? pickedEntries.length === POOL_SLOTS : pickedEntries.length >= PICK9;
	const allSingleSelected = pickedEntries.every((entry) => entry.codes.length === 1);

	const adviceInput = useMemo(
		() =>
			allSingleSelected && pickedEntries.length === requiredMatches
				? poolTicketAdvice(
						pickedEntries.map(({ match, codes }) => {
							const sel = selectionOf(match, codes[0] ?? "h");
							return { prob: sel?.prob ?? null, share: sel?.share ?? null };
						}),
					)
				: null,
		[allSingleSelected, pickedEntries, requiredMatches],
	);
	const bankroll = bankrollForAdvice(bankrollQuery);

	function pick(matchSeq: number, selection: PoolSelectionCode) {
		setSubmitResult(null);
		setPicks((current) => {
			const existing = current[matchSeq] ?? [];
			const nextCodes = existing.includes(selection)
				? existing.filter((c) => c !== selection)
				: SELECTION_ORDER.filter((c) => c === selection || existing.includes(c));
			const next = { ...current };
			if (nextCodes.length === 0) {
				delete next[matchSeq];
				setBankers((prev) => prev.filter((b) => b !== matchSeq));
			} else {
				next[matchSeq] = nextCodes;
			}
			return next;
		});
	}

	function toggleBanker(matchSeq: number) {
		if (game !== "pick9") return;
		if ((picks[matchSeq]?.length ?? 0) === 0) return;
		setSubmitResult(null);
		setBankers((prev) => {
			if (prev.includes(matchSeq)) {
				return prev.filter((b) => b !== matchSeq);
			}
			if (prev.length >= MAX_PICK9_BANKERS) {
				return prev;
			}
			return [...prev, matchSeq].sort((a, b) => a - b);
		});
	}

	function prefillRecommended() {
		const targetCount = game === "ttt14" ? POOL_SLOTS : PICK9;
		const next: Record<number, PoolSelectionCode[]> = {};
		for (const match of matches) {
			if (Object.keys(next).length >= targetCount) {
				break;
			}
			const best = bestSelection(match);
			if (best !== null) {
				next[match.match_seq] = [best];
			}
		}
		setPicks(next);
		setBankers([]);
		setSubmitResult(null);
	}

	function submitPaperSlip() {
		if (!detail) {
			return;
		}
		submitMutation.mutate({
			mode: "paper",
			pool_period_id: detail.pool_period_id,
			market_code: game,
			stake_per_combination: STAKE_PER_COMBINATION,
			picks: picksPayload,
			...(effectiveBankers.length > 0 ? { bankers: effectiveBankers } : {}),
		});
	}

	const lastRun = syncQuery.data?.last_run;
	const emptySlots = Math.max(0, POOL_SLOTS - matches.length);

	function adoptTicket(adopted: AdoptedPoolTicket) {
		switchGame(adopted.marketCode);
		setPicks(adopted.picks);
		setBankers([]);
		setSubmitResult(null);
	}

	return (
		<PageFrame title="14场任9" embedded={embedded}>
			<div className="pb-24">
				{embedded ? null : <MarketTabs />}

				<header className="mb-5">
					<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
						<div
							role="tablist"
							aria-label="传统足彩子玩法切换"
							data-testid="pool-subgame-toggle"
							className="inline-flex rounded-md border border-border bg-surface-1 p-0.5 text-xs"
						>
							<button
								type="button"
								role="tab"
								data-testid="pool-mode-ttt14"
								aria-selected={game === "ttt14"}
								onClick={() => switchGame("ttt14")}
								className={`rounded px-3 py-1.5 transition-colors ${
									game === "ttt14"
										? "bg-primary font-medium text-primary-foreground"
										: "text-muted-foreground hover:text-foreground"
								}`}
							>
								14场胜负彩 (ttt14)
							</button>
							<button
								type="button"
								role="tab"
								data-testid="pool-mode-pick9"
								aria-selected={game === "pick9"}
								onClick={() => switchGame("pick9")}
								className={`rounded px-3 py-1.5 transition-colors ${
									game === "pick9"
										? "bg-primary font-medium text-primary-foreground"
										: "text-muted-foreground hover:text-foreground"
								}`}
							>
								任选9场 (pick9)
							</button>
						</div>
						<span className="text-xs text-muted-foreground">
							支持单场复式多选（31/30/10/310）{game === "pick9" ? "与最多 8 胆胆拖展开" : "（需选满 14 场）"}
						</span>
					</div>

					<p className="text-sm text-muted-foreground" data-testid="pool-caliber">
						{detail ? (
							detail.caliber
						) : (
							<>
								14 场胜负彩与任选 9 场；<GlossaryTerm id="pool-ev">彩池 EV</GlossaryTerm> 为彩池口径（估计派彩赔率 =
								返奖率 65% ÷ 份额）。推荐 = 概率最高向；搏冷 = 价值判定（冷选项份额低于 25% 且 p/s 压过基础向）。
							</>
						)}
					</p>
					<p className="mt-1 text-xs text-muted-foreground" data-testid="pool-research-note">
						当前属于研究构票：不计入正式纸面验证；未录官方派彩奖金前票面保持待结算（awaiting_payout_tier），录入官方奖级派彩后自动完成纸面结算，真金模式明确拒绝；EV
						依赖每场概率与官方池份额（返奖率 65% 假设，缺份额即降级不出建议）。
					</p>
				</header>

				<section className="mb-5 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
					<span data-testid="pool-sync-info">
						{lastRun
							? `上次同步 ${shortTime(lastRun.observed_at)}（${lastRun.source}，${lastRun.matches} 场/${lastRun.share_rows} 份额行）`
							: "尚未同步过彩池数据"}
					</span>
					<button
						type="button"
						data-testid="pool-sync-run"
						className="rounded-md border border-border px-3 py-1.5 transition-colors hover:bg-muted disabled:opacity-50"
						disabled={syncMutation.isPending}
						onClick={() => syncMutation.mutate()}
					>
						{syncMutation.isPending ? "同步中…" : "立即同步"}
					</button>
					{syncMutation.isError ? (
						<span className="text-destructive" data-testid="pool-sync-error">
							同步失败（源不可达），稍后重试
						</span>
					) : null}
				</section>

				{periodsQuery.isError ? (
					<div className="mb-5">
						<EmptyState
							variant="backend-unavailable"
							message="连不上后端，彩池期次数据加载失败——结构骨架照常展示。"
							hint={<>请确认本地后端服务已启动后点击重试；期次数据来自官方彩池同步。</>}
							action={{ label: "重试", onClick: () => void periodsQuery.refetch() }}
						/>
					</div>
				) : null}

				{!periodsQuery.isError &&
				periodsQuery.isSuccess &&
				periods.length === 0 &&
				!normalizedPeriodQuery &&
				periodPage === 0 ? (
					<div className="mb-5">
						<EmptyState
							variant="no-data"
							message="尚无彩池期次数据"
							hint={<>点上方"立即同步"拉取最新期次（或等定时同步）；历史期次会随同步累积。</>}
						/>
					</div>
				) : null}

				{periods.length > 0 || normalizedPeriodQuery || periodPage > 0 ? (
					<>
						<section aria-labelledby="pool-period-heading" className="mb-5">
							<div className="flex flex-wrap items-end justify-between gap-3">
								<h2 id="pool-period-heading" className="text-sm font-medium">
									期次{" "}
									<span className="font-normal text-muted-foreground" data-testid="pool-period-note">
										（真实期次，当前玩法：{game === "ttt14" ? "14场胜负彩" : "任选9场"}）
									</span>
								</h2>
								<div className="flex flex-wrap items-center gap-2">
									<input
										type="search"
										data-testid="pool-period-search"
										aria-label="检索期号"
										placeholder="搜索期号（如 24001）"
										value={periodQueryText}
										onChange={(event) => {
											setPeriodQueryText(event.target.value);
											setPeriodPage(0);
										}}
										className="w-40 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
									/>
									<label className="flex items-center gap-2 text-xs">
										<span className="text-muted-foreground">期次</span>
										<select
											data-testid="pool-period-select"
											className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
											value={activePeriod ?? ""}
											onChange={(event) => {
												setPeriod(event.target.value);
												setPicks({});
												setBankers([]);
												setSubmitResult(null);
											}}
										>
											{periods.slice(0, POOL_PERIOD_PAGE_SIZE).map((p) => (
												<option key={p.period_no} value={p.period_no}>
													{p.period_no}
													{p.status === "finished" ? "（已开赛）" : ""} · {p.match_count} 场
												</option>
											))}
											{activePeriod &&
											!periods.slice(0, POOL_PERIOD_PAGE_SIZE).some((p) => p.period_no === activePeriod) ? (
												<option value={activePeriod}>{activePeriod}</option>
											) : null}
										</select>
									</label>
									{periodPage > 0 || hasNextPeriodPage ? (
										<div className="flex items-center gap-1 text-xs">
											<button
												type="button"
												data-testid="pool-period-prev"
												disabled={periodPage === 0}
												onClick={() => setPeriodPage((p) => Math.max(0, p - 1))}
												className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
											>
												上一页
											</button>
											<span className={`px-1 text-muted-foreground ${TABULAR_NUMS}`}>第 {periodPage + 1} 页</span>
											<button
												type="button"
												data-testid="pool-period-next"
												disabled={!hasNextPeriodPage}
												onClick={() => setPeriodPage((p) => p + 1)}
												className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
											>
												下一页
											</button>
										</div>
									) : null}
									<button
										type="button"
										data-testid="pool-prefill-recommended"
										className="rounded-md border border-border px-3 py-1.5 text-sm transition-colors hover:bg-muted"
										onClick={prefillRecommended}
									>
										按推荐标记预选
									</button>
								</div>
							</div>
							<p className="mt-2 text-xs" data-testid="pool-pick-count">
								已选{" "}
								<span className={TABULAR_NUMS}>
									{pickedEntries.length}/{POOL_SLOTS}
								</span>{" "}
								场（{game === "ttt14" ? "14场胜负彩需满 14 场" : `任9 需 ≥${PICK9} 场`}
								{game === "pick9" && effectiveBankers.length > 0 ? ` · 已设 ${effectiveBankers.length} 胆` : ""}
								；当前组合数 <span className={TABULAR_NUMS}>{comboCount}</span> 注，合计 ¥
								<span className={TABULAR_NUMS}>{(comboCount * STAKE_PER_COMBINATION).toFixed(2)}</span>）
							</p>
						</section>

						<PoolPayoutEntrySection periodNo={activePeriod} marketCode={game} />

						<section aria-label="奖池期望门控状态" className="mb-5">
							{isPoolActive ? (
								<div
									className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm"
									data-testid="pool-active-banner"
								>
									<p className="font-medium text-warning">唤醒态 · 高滚存/派奖窗口（仅纸面模式）</p>
									<p className={`mt-1 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
										有效返奖率：
										{detail?.effective_return_ratio !== null && detail?.effective_return_ratio !== undefined
											? `${(detail.effective_return_ratio * 100).toFixed(1)}%`
											: "—"}
										{detail?.state?.rollover_in ? ` · 滚存 ¥${detail.state.rollover_in.toLocaleString("zh-CN")}` : ""}
										{detail?.bonus_yuan ? ` · 派奖 ¥${detail.bonus_yuan.toLocaleString("zh-CN")}` : ""}
									</p>
								</div>
							) : (
								<div
									className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-1 p-3 text-sm"
									data-testid="pool-dormant-shield"
								>
									<div>
										<p className="font-medium text-foreground">
											休眠态 · 本期无滚存无派奖（理论返奖率 65%），不建议建票
										</p>
										<p className="mt-0.5 text-xs text-muted-foreground">
											常规期负期望显著，主建票提交已默认隐藏；可展开仅供份额研究。
										</p>
									</div>
									<button
										type="button"
										data-testid="pool-study-toggle"
										className="shrink-0 rounded-md border border-border bg-card px-3 py-1.5 text-xs hover:bg-muted"
										onClick={() => setStudyDrawerOpen((open) => !open)}
									>
										{studyDrawerOpen ? "收起研究草稿" : "展开仅供份额研究"}
									</button>
								</div>
							)}
						</section>

						<section aria-label="彩池销量" className="mb-5" data-testid="pool-sales">
							{detail?.state && (detail.state.sales_amount !== null || detail.state.rollover_in !== null) ? (
								<p className="rounded-md border border-border bg-card p-3 text-sm">
									官方销量（AI 代采，公布时点 {detail.state.published_at?.slice(0, 10) ?? "未知"}）：
									<span className={TABULAR_NUMS}> ¥{(detail.state.sales_amount ?? 0).toLocaleString("zh-CN")}</span>
									{detail.state.rollover_in ? (
										<span className="ml-2 text-muted-foreground">
											滚存转入 ¥{detail.state.rollover_in.toLocaleString("zh-CN")}
										</span>
									) : null}
								</p>
							) : (
								<p
									className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground"
									data-testid="pool-sales-agent-pending"
								>
									官方销量/滚存暂无自动源（四源实证均不可直接拉取）——AI 代采待命：代理读官方公布页结构化回填后此处点亮。
								</p>
							)}
							{detail && detail.share_snapshot_count >= 2 ? (
								<p className={`mt-2 text-xs text-muted-foreground ${TABULAR_NUMS}`} data-testid="pool-share-drift-note">
									已采集 {detail.share_snapshot_count} 期次赛前份额快照，可追踪热度漂移
									{Object.keys(detail.share_drift ?? {}).length > 0
										? `（${Object.keys(detail.share_drift ?? {}).length} 场出现变动）`
										: ""}
									。
								</p>
							) : null}
						</section>

						<PoolSlotList
							game={game}
							matches={matches}
							picks={picks}
							bankers={effectiveBankers}
							emptySlots={emptySlots}
							annotationsBySeq={annotationsBySeq}
							onPick={(match, selection) => pick(match.match_seq, selection)}
							onToggleBanker={toggleBanker}
						/>

						{hasProxyShare ? (
							<div
								className="mb-4 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning"
								data-testid="pool-proxy-share-badge"
							>
								诊断代理份额（diagnostic_proxy_share）：当前部分或全部场次缺实测公众注数，使用竞彩去水隐含概率作为代理并附敏感性区间，严禁冒充实测份额。
							</div>
						) : null}

						<section
							aria-labelledby="pool-actuarial-heading"
							className="mb-8 rounded-lg border border-border bg-card p-4"
							data-testid="pool-actuarial-panel"
						>
							<h2 id="pool-actuarial-heading" className="text-sm font-medium">
								奖池精算估值（单式/复式 · 泊松稀释 · ¥500万封顶 · 20% 扣税）
							</h2>
							<p className="mt-1 text-xs text-muted-foreground">
								售前严格屏蔽开奖后官方销量与
								pool_after；请填入当期预计销量、已知滚存转入与派奖金额评估当前选号（含复式自稀释与 ttt14 二等奖）。
							</p>
							<div className="mt-3 flex flex-wrap items-end gap-2 text-xs">
								<label className="flex flex-col gap-1">
									<span className="text-muted-foreground">预计销量（¥）</span>
									<input
										type="number"
										data-testid="pool-actuarial-sales"
										value={estSalesYuan}
										onChange={(e) => setEstSalesYuan(e.target.value)}
										className="w-32 rounded border border-input bg-background px-2 py-1 text-sm"
									/>
								</label>
								<label className="flex flex-col gap-1">
									<span className="text-muted-foreground">滚存转入（¥）</span>
									<input
										type="number"
										data-testid="pool-actuarial-rollover"
										value={estRolloverYuan}
										onChange={(e) => setEstRolloverYuan(e.target.value)}
										className="w-32 rounded border border-input bg-background px-2 py-1 text-sm"
									/>
								</label>
								<label className="flex flex-col gap-1">
									<span className="text-muted-foreground">一等派奖（¥）</span>
									<input
										type="number"
										data-testid="pool-actuarial-bonus1"
										value={estBonus1Yuan}
										onChange={(e) => setEstBonus1Yuan(e.target.value)}
										className="w-32 rounded border border-input bg-background px-2 py-1 text-sm"
									/>
								</label>
								<button
									type="button"
									data-testid="pool-actuarial-eval"
									disabled={!activePeriod || !slotsSatisfied || actuarialMutation.isPending}
									onClick={() => {
										const sales = Number(estSalesYuan);
										const rollover = Number(estRolloverYuan) || 0;
										const bonus1 = Number(estBonus1Yuan) || 0;
										if (!Number.isFinite(sales) || sales <= 0 || !activePeriod) return;
										const picksMap: Record<string, string[]> = {};
										for (const { match, codes } of pickedEntries) {
											picksMap[String(match.match_seq)] = codes.map((c) => HAD_TO_POOL_CODE[c]);
										}
										actuarialMutation.mutate({
											period_no: activePeriod,
											market_code: game,
											picks: picksMap,
											...(effectiveBankers.length > 0 ? { bankers: effectiveBankers } : {}),
											estimated_sales_amount: sales,
											rollover_in: rollover,
											bonus_1: bonus1,
										});
									}}
									className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
								>
									{actuarialMutation.isPending ? "精算中…" : "执行精算估值"}
								</button>
							</div>
							{actuarialMutation.isError ? (
								<p className="mt-2 text-xs text-destructive" data-testid="pool-actuarial-error">
									精算失败：{errorText(actuarialMutation.error)}
								</p>
							) : null}
							{actuarialMutation.data ? (
								<div
									className={`mt-3 grid gap-2 rounded-md border border-border bg-surface-1 p-3 text-xs sm:grid-cols-3 ${TABULAR_NUMS}`}
									data-testid="pool-actuarial-result"
								>
									<div>
										本金 ¥{actuarialMutation.data.stake.toFixed(2)}（{actuarialMutation.data.combination_count} 注）
									</div>
									<div>一等期望 ¥{actuarialMutation.data.tier1_expected_payout.toFixed(2)}</div>
									<div>
										{actuarialMutation.data.game === "ttt14"
											? `二等期望 ¥${actuarialMutation.data.tier2_expected_payout.toFixed(2)}`
											: "任9 无二等奖"}
									</div>
									<div>税前期望 ¥{actuarialMutation.data.expected_pre_tax_return.toFixed(2)}</div>
									<div>期望扣税 ¥{actuarialMutation.data.expected_tax_withheld.toFixed(2)}</div>
									<div className={actuarialMutation.data.roi > 0 ? "font-medium text-info" : ""}>
										税后净期望 ¥{actuarialMutation.data.expected_after_tax_return.toFixed(2)}（ROI{" "}
										{(actuarialMutation.data.roi * 100).toFixed(2)}%）
									</div>
									{actuarialMutation.data.share_source === "diagnostic_proxy_share" ? (
										<div className="sm:col-span-3 text-warning">
											份额来源：diagnostic_proxy_share
											{actuarialMutation.data.ev_sensitivity_low !== null &&
											actuarialMutation.data.ev_sensitivity_low !== undefined &&
											actuarialMutation.data.ev_sensitivity_high !== null &&
											actuarialMutation.data.ev_sensitivity_high !== undefined
												? `（敏感性区间 ${(actuarialMutation.data.ev_sensitivity_low * 100).toFixed(1)}% ~ ${(actuarialMutation.data.ev_sensitivity_high * 100).toFixed(1)}%）`
												: ""}
										</div>
									) : null}
								</div>
							) : null}
						</section>

						<section aria-labelledby="pool-tiers-heading" className="mb-8">
							<h2 id="pool-tiers-heading" className="mb-2 text-sm font-medium">
								额度建议 <span className="font-normal text-muted-foreground">纸面 flat（奖池型红线）</span>
							</h2>
							<p className="mb-3 text-xs text-muted-foreground" data-testid="pool-tier-mapping">
								奖池型初期只纸面低敞口（调研红线）：仅 flat 档（纸面）；标准/激进（live ¼Kelly）在
								奖池真金开放经用户单独裁决前禁用不呈现。输入 = 票级口径（∏概率 × 返奖率/∏份额 − 1，
								返奖率整票只扣一次）；单式选满当前玩法腿数才出单一票级 EV——复式/超场按组合展开；EV≤0 时建议 ¥0。
							</p>
							{pickedEntries.length === 0 ? (
								<p
									className="rounded-md border border-dashed border-border p-4 text-sm text-muted-foreground"
									data-testid="pool-tiers-empty"
								>
									先在上方 14 场列表选择（或"按推荐标记预选"）——额度建议随所选组合计算。
								</p>
							) : (
								<div className="grid gap-2 sm:grid-cols-3" data-testid="pool-tiers">
									<StakeAdviceNote
										mode="paper"
										bankroll={bankroll}
										ev={adviceInput?.ev ?? null}
										odds={adviceInput?.odds ?? 2}
										label="保守档（flat，纸面）"
										note={`组合 ${comboCount} 注 × ¥${STAKE_PER_COMBINATION}/注（${game === "ttt14" ? "14场胜负彩" : "任选9场"}；估计派彩口径）`}
										testid="pool-tier-conservative"
									/>
									<p
										className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground"
										data-testid="pool-tier-live-disabled"
									>
										标准/激进档（live ¼Kelly）——奖池型真金未开放（须用户单独裁决），禁用。
									</p>
								</div>
							)}
						</section>

						<PoolGenerator
							activePeriod={activePeriod}
							game={game}
							pickedEntries={pickedEntries}
							matchCount={matches.length}
							onAdopt={adoptTicket}
						/>
						<PoolTargetPlanner activePeriod={activePeriod} game={game} onAdopt={adoptTicket} />
						<PoolWheelOptimizer
							activePeriod={activePeriod}
							game={game}
							defaultSalesYuan={estSalesYuan}
							defaultRolloverYuan={estRolloverYuan}
							defaultBonus1Yuan={estBonus1Yuan}
							onAdopt={adoptTicket}
							onResult={(res) => setTacticalAnnotations(res.annotations)}
						/>

						<section
							aria-labelledby="pool-evidence-heading"
							className="mb-8 rounded-lg border border-border bg-card p-4"
							data-testid="pool-evidence"
						>
							<h2 id="pool-evidence-heading" className="mb-2 text-sm font-medium">
								AI 证据总结{" "}
								<span className="font-normal text-muted-foreground">
									为何这样研判——情报/概率证据（advisory，不改注策）
								</span>
							</h2>
							{activePeriod ? <EvidenceCardSection periodNo={activePeriod} /> : null}
						</section>
					</>
				) : null}

				{isPoolActive || studyDrawerOpen ? (
					<section aria-labelledby="pool-submit-heading" className="rounded-lg border border-border bg-card p-4">
						<h2 id="pool-submit-heading" className="text-sm font-medium">
							提交（纸面 · {game === "ttt14" ? "14场胜负彩" : "任选9场"}）
						</h2>
						<p className="mt-1 text-xs text-muted-foreground">
							提交建纸面池票（服务端单源校验复式/胆拖组合并物化落库，一注 ¥{STAKE_PER_COMBINATION}）——
							奖池型真金开放须用户单独裁决（当前只纸面，红线）。
						</p>
						<button
							type="button"
							data-testid="pool-submit"
							disabled={!slotsSatisfied || submitMutation.isPending || !detail || !previewGate.submittable}
							className="mt-3 rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
							onClick={submitPaperSlip}
						>
							{submitMutation.isPending
								? "提交中…"
								: !slotsSatisfied
									? game === "ttt14"
										? "提交（纸面，14场胜负彩需满 14 场）"
										: `提交（纸面，任9 需 ≥${PICK9} 场）`
									: (poolPreviewBlockLabel(previewGate) ??
										`提交纸面池票（${comboCount} 注 × ¥${STAKE_PER_COMBINATION}）`)}
						</button>
						{slotsSatisfied ? (
							<PoolPreviewStatus
								gate={previewGate}
								onRetry={() => void previewQuery.refetch()}
								testid="pool-preview-status"
							/>
						) : null}
						{submitResult ? (
							<p className="mt-2 text-xs" data-testid="pool-submit-result">
								{submitResult}
							</p>
						) : null}
					</section>
				) : null}
			</div>
		</PageFrame>
	);
}
