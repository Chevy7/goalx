import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	createPoolSlip,
	fetchBankroll,
	fetchPoolPeriodDetail,
	fetchPoolPeriods,
	fetchPoolSyncStatus,
	type PoolMatch,
	previewPoolSlip,
	runPoolSync,
} from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import { MarketTabs } from "../components/market-tabs";
import { PoolPreviewStatus, poolPreviewBlockLabel, poolPreviewGate } from "../components/pool-preview-status";
import { bankrollForAdvice, StakeAdviceNote } from "../features/betting";
import { PoolPayoutEntrySection } from "../features/pool";
import { poolTicketAdvice } from "../lib/pool-ticket-ev";
import {
	bankrollKey,
	invalidatePoolViews,
	poolPeriodDetailKeyFor,
	poolPeriodsKeyFor,
	poolSlipPreviewKey,
	poolSyncStatusKey,
	slipsKey,
} from "../lib/query-keys";
import { errorText, pct, shortTime, TABULAR_NUMS } from "../lib/ui";

const POOL4_PERIOD_PAGE_SIZE = 50;
const MARKET = "goals4";
const GOALS4_MATCHES = 4;
const STAKE_PER_COMBINATION = 2;
const BAND_LABELS = ["0球", "1球", "2球", "3+球"] as const;

type Goals4Picks = Record<number, string[]>;

function sideOf(code: string): "h" | "a" {
	return code.startsWith("h") ? "h" : "a";
}

function pairsOf(picks: string[]): Array<{ home: string; away: string }> {
	const homes = picks.filter((c) => sideOf(c) === "h").sort();
	const aways = picks.filter((c) => sideOf(c) === "a").sort();
	return homes.flatMap((home) => aways.map((away) => ({ away, home })));
}

function selectionOf(match: PoolMatch, code: string) {
	return match.selections.find((sel) => sel.code === code);
}

function pairJoint(match: PoolMatch, home: string, away: string): number | null {
	if (!match.goals4_joint) {
		return null;
	}
	const row = match.goals4_joint[home];
	const p = row?.[away];
	return p === undefined ? null : p;
}

export function matchHitProb(match: PoolMatch, picks: string[]): number | null {
	if (picks.length === 0) {
		return null;
	}
	const joints = pairsOf(picks).map(({ away, home }) => pairJoint(match, home, away));
	const values = joints.filter((joint): joint is number => joint !== null);
	if (values.length !== joints.length) {
		return null;
	}
	return values.reduce((acc, joint) => acc + joint, 0);
}

export function MarketPool4Page({ embedded = false }: { embedded?: boolean } = {}) {
	const [periodQueryText, setPeriodQueryText] = useState("");
	const [periodPage, setPeriodPage] = useState(0);
	const normalizedPeriodQuery = periodQueryText.trim();
	const periodsQuery = useQuery({
		queryKey: poolPeriodsKeyFor(MARKET, {
			limit: POOL4_PERIOD_PAGE_SIZE,
			offset: periodPage * POOL4_PERIOD_PAGE_SIZE,
			summaryOnly: true,
			...(normalizedPeriodQuery ? { q: normalizedPeriodQuery } : {}),
		}),
		queryFn: () =>
			fetchPoolPeriods({
				market_code: MARKET,
				limit: POOL4_PERIOD_PAGE_SIZE,
				offset: periodPage * POOL4_PERIOD_PAGE_SIZE,
				summary_only: true,
				...(normalizedPeriodQuery ? { q: normalizedPeriodQuery } : {}),
			}),
	});
	const syncQuery = useQuery({ queryKey: poolSyncStatusKey, queryFn: fetchPoolSyncStatus });
	const bankrollQuery = useQuery({ queryKey: bankrollKey, queryFn: fetchBankroll });
	const queryClient = useQueryClient();

	const syncMutation = useMutation({
		mutationFn: runPoolSync,
		onSuccess: () => {
			invalidatePoolViews(queryClient);
		},
	});

	const periods = periodsQuery.data ?? [];
	const defaultPeriod = periods.find((p) => p.status === "on_sale") ?? periods[0];
	const [period, setPeriod] = useState<string | null>(null);
	const activePeriod =
		period !== null && (normalizedPeriodQuery === "" || periods.some((p) => p.period_no === period))
			? period
			: defaultPeriod?.period_no;
	const hasNextPeriodPage = periods.length >= POOL4_PERIOD_PAGE_SIZE;
	const detailQuery = useQuery({
		queryKey: poolPeriodDetailKeyFor(MARKET, activePeriod),
		queryFn: () => fetchPoolPeriodDetail(activePeriod ?? "", MARKET),
		enabled: activePeriod !== undefined,
	});

	const [picks, setPicks] = useState<Goals4Picks>({});
	const [submitResult, setSubmitResult] = useState<string | null>(null);
	const userPickedPeriod = useRef<string | null>(null);
	useEffect(() => {
		if (activePeriod !== userPickedPeriod.current) {
			userPickedPeriod.current = activePeriod ?? null;
			setPicks({});
			setSubmitResult(null);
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
	const lastRun = syncQuery.data?.last_run;

	function toggle(matchSeq: number, code: string) {
		setSubmitResult(null);
		setPicks((current) => {
			const sel = current[matchSeq] ?? [];
			const next = sel.includes(code) ? sel.filter((c) => c !== code) : [...sel, code];
			return { ...current, [matchSeq]: next };
		});
	}

	function toggleJointCell(matchSeq: number, homeCode: string, awayCode: string) {
		setSubmitResult(null);
		setPicks((current) => {
			const sel = current[matchSeq] ?? [];
			const hasBoth = sel.includes(homeCode) && sel.includes(awayCode);
			if (hasBoth && sel.length === 2) {
				const next = { ...current };
				delete next[matchSeq];
				return next;
			}
			const nextSet = new Set(sel);
			nextSet.add(homeCode);
			nextSet.add(awayCode);
			return { ...current, [matchSeq]: [...nextSet] };
		});
	}

	function prefillRecommended() {
		const next: Goals4Picks = {};
		for (const match of matches) {
			if (Object.keys(next).length >= GOALS4_MATCHES) {
				break;
			}
			if (match.goals4_joint) {
				let best: { home: string; away: string; prob: number } | null = null;
				for (const [home, row] of Object.entries(match.goals4_joint)) {
					for (const [away, prob] of Object.entries(row)) {
						if (best === null || prob > best.prob) {
							best = { away, home, prob };
						}
					}
				}
				if (best) {
					next[match.match_seq] = [best.home, best.away];
					continue;
				}
			}
			const top = (side: "h" | "a") =>
				match.selections
					.filter((s) => sideOf(s.code) === side && s.prob !== null)
					.sort((a, b) => (b.prob ?? 0) - (a.prob ?? 0))[0];
			const home = top("h");
			const away = top("a");
			if (home && away) {
				next[match.match_seq] = [home.code, away.code];
			}
		}
		setPicks(next);
		setSubmitResult(null);
	}

	const picksPayload = useMemo(
		() =>
			matches.flatMap((m) =>
				(picks[m.match_seq] ?? []).map((code) => ({
					match_seq: m.match_seq,
					selection_code: code,
					...(m.fixture_id === null || m.fixture_id === undefined ? {} : { fixture_id: m.fixture_id }),
				})),
			),
		[matches, picks],
	);
	const picksSignature = useMemo(
		() => JSON.stringify(picksPayload.map(({ match_seq, selection_code }) => [match_seq, selection_code])),
		[picksPayload],
	);
	const previewQuery = useQuery({
		queryKey: poolSlipPreviewKey(MARKET, activePeriod, picksSignature),
		queryFn: () =>
			previewPoolSlip({
				market_code: MARKET,
				stake_per_combination: STAKE_PER_COMBINATION,
				picks: picksPayload,
			}),
		enabled: picksPayload.length > 0,
		placeholderData: (previous) => previous,
	});
	const previewGate = poolPreviewGate(previewQuery);
	const comboCount = previewQuery.data?.combination_count ?? 0;

	const pickedMatches = matches.filter((m) => (picks[m.match_seq] ?? []).length > 0);
	const complete =
		pickedMatches.length === GOALS4_MATCHES && pickedMatches.every((m) => pairsOf(picks[m.match_seq] ?? []).length > 0);

	const singlePairs = complete
		? pickedMatches.flatMap((m) => {
				const [pair, ...rest] = pairsOf(picks[m.match_seq] ?? []);
				return pair === undefined || rest.length > 0 ? [] : [{ match: m, pair }];
			})
		: [];

	const adviceInput = useMemo(
		() =>
			singlePairs.length === GOALS4_MATCHES
				? poolTicketAdvice(
						singlePairs.map(({ match, pair }) => {
							const joint = pairJoint(match, pair.home, pair.away);
							const homeSel = selectionOf(match, pair.home);
							const awaySel = selectionOf(match, pair.away);
							const shareH = homeSel?.share ?? null;
							const shareA = awaySel?.share ?? null;
							return {
								prob: joint,
								share: shareH !== null && shareA !== null ? shareH * shareA : null,
							};
						}),
					)
				: null,
		[singlePairs],
	);
	const bankroll = bankrollForAdvice(bankrollQuery);

	const ticketJointProb = useMemo(() => {
		if (!complete) {
			return null;
		}
		let prob = 1;
		for (const match of pickedMatches) {
			const hit = matchHitProb(match, picks[match.match_seq] ?? []);
			if (hit === null) {
				return null;
			}
			prob *= hit;
		}
		return prob;
	}, [complete, pickedMatches, picks]);

	function submitPaperSlip() {
		if (!detail) {
			return;
		}
		submitMutation.mutate({
			mode: "paper",
			pool_period_id: detail.pool_period_id,
			market_code: MARKET,
			stake_per_combination: STAKE_PER_COMBINATION,
			picks: picksPayload,
		});
	}

	return (
		<PageFrame title="四场进球" embedded={embedded}>
			<div className="pb-24">
				{embedded ? null : <MarketTabs />}

				<header className="mb-5">
					<p className="text-sm text-muted-foreground" data-testid="pool4-caliber">
						{detail ? (
							detail.caliber
						) : (
							<>
								四场进球：每场主/客各选一档（0/1/2/3+球）；同场联合 = 比分矩阵格聚合（非边际连乘）；
								<GlossaryTerm id="pool-ev">彩池 EV</GlossaryTerm> 为彩池口径，配对份额 = 主档 × 客档（独立近似）。
							</>
						)}
					</p>
				</header>

				<section className="mb-5 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
					<span data-testid="pool4-sync-info">
						{lastRun
							? `上次同步 ${shortTime(lastRun.observed_at)}（${lastRun.source}，${lastRun.matches} 场/${lastRun.share_rows} 份额行）`
							: "尚未同步过彩池数据"}
					</span>
					<button
						type="button"
						data-testid="pool4-sync-run"
						className="rounded-md border border-border px-3 py-1.5 transition-colors hover:bg-muted disabled:opacity-50"
						disabled={syncMutation.isPending}
						onClick={() => syncMutation.mutate()}
					>
						{syncMutation.isPending ? "同步中…" : "立即同步"}
					</button>
					{syncMutation.isError ? (
						<span className="text-destructive" data-testid="pool4-sync-error">
							同步失败（源不可达），稍后重试
						</span>
					) : null}
				</section>

				{periodsQuery.isError ? (
					<div className="mb-5">
						<EmptyState
							variant="backend-unavailable"
							message="连不上后端，goals4 期次数据加载失败。"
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
							message="尚无 goals4 期次数据"
							hint={<>点击上方“立即同步”拉取最新四场进球期次。</>}
						/>
					</div>
				) : null}

				{periods.length > 0 || normalizedPeriodQuery || periodPage > 0 ? (
					<>
						<section aria-labelledby="pool4-period-heading" className="mb-5">
							<div className="flex flex-wrap items-end justify-between gap-3">
								<h2 id="pool4-period-heading" className="text-sm font-medium">
									期次{" "}
									<span className="font-normal text-muted-foreground" data-testid="pool4-period-note">
										（四场进球，4 场固定，每场主/客各一档）
									</span>
								</h2>
								<div className="flex flex-wrap items-center gap-2">
									<input
										type="search"
										data-testid="pool4-period-search"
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
											data-testid="pool4-period-select"
											className="rounded-md border border-input bg-background px-2 py-1.5 text-sm"
											value={activePeriod ?? ""}
											onChange={(event) => {
												setPeriod(event.target.value);
												setPicks({});
												setSubmitResult(null);
											}}
										>
											{periods.slice(0, POOL4_PERIOD_PAGE_SIZE).map((p) => (
												<option key={p.period_no} value={p.period_no}>
													{p.period_no}
													{p.status === "finished" ? "（已开赛）" : ""} · {p.match_count} 场
												</option>
											))}
											{activePeriod &&
											!periods.slice(0, POOL4_PERIOD_PAGE_SIZE).some((p) => p.period_no === activePeriod) ? (
												<option value={activePeriod}>{activePeriod}</option>
											) : null}
										</select>
									</label>
									{periodPage > 0 || hasNextPeriodPage ? (
										<div className="flex items-center gap-1 text-xs">
											<button
												type="button"
												data-testid="pool4-period-prev"
												disabled={periodPage === 0}
												onClick={() => setPeriodPage((p) => Math.max(0, p - 1))}
												className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
											>
												上一页
											</button>
											<span className={`px-1 text-muted-foreground ${TABULAR_NUMS}`}>第 {periodPage + 1} 页</span>
											<button
												type="button"
												data-testid="pool4-period-next"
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
										data-testid="pool4-prefill-recommended"
										className="rounded-md border border-border px-3 py-1.5 text-sm transition-colors hover:bg-muted"
										onClick={prefillRecommended}
									>
										按推荐标记预选
									</button>
								</div>
							</div>
							<p className="mt-2 text-xs" data-testid="pool4-pick-count">
								已选{" "}
								<span className={TABULAR_NUMS}>
									{pickedMatches.length}/{GOALS4_MATCHES}
								</span>{" "}
								场（每场须主/客档各至少一选；当前组合数 <span className={TABULAR_NUMS}>{comboCount}</span> 注）
								{ticketJointProb !== null ? (
									<>
										；票级联合命中概率 <span className={TABULAR_NUMS}>{pct(ticketJointProb, 1)}</span>
										（跨场独立假设）
									</>
								) : null}
							</p>
						</section>

						<PoolPayoutEntrySection periodNo={activePeriod} marketCode="goals4" testidPrefix="pool4-payout" />

						<section aria-label="奖池期望门控状态" className="mb-5">
							{isPoolActive ? (
								<div
									className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm"
									data-testid="pool4-active-banner"
								>
									<p className="font-medium text-warning">唤醒态 · 高滚存/派奖窗口（仅纸面模式）</p>
									<p className={`mt-1 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
										有效返奖率：
										{detail?.effective_return_ratio !== null && detail?.effective_return_ratio !== undefined
											? `${(detail.effective_return_ratio * 100).toFixed(1)}%`
											: "—"}
									</p>
								</div>
							) : (
								<div
									className="rounded-lg border border-border bg-surface-1 p-3 text-sm"
									data-testid="pool4-dormant-shield"
								>
									<p className="font-medium text-foreground">
										休眠态 · 本期无滚存无派奖（理论返奖率 65%），仅供纸面矩阵联合概率与份额研究
									</p>
								</div>
							)}
						</section>

						<section aria-label="四场进球选择面" className="mb-8 space-y-3" data-testid="pool4-matches">
							{matches.map((match) => {
								const sel = picks[match.match_seq] ?? [];
								const jointReady = match.goals4_joint !== null && match.goals4_joint !== undefined;
								let maxJoint = 0;
								if (match.goals4_joint) {
									for (const row of Object.values(match.goals4_joint)) {
										for (const val of Object.values(row)) {
											if (val > maxJoint) maxJoint = val;
										}
									}
								}
								return (
									<div
										key={match.match_seq}
										className="rounded-lg border border-border bg-card p-3"
										data-testid="pool4-match"
									>
										<div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
											<p className="text-sm font-medium">
												{match.match_seq}. {match.home_team} vs {match.away_team}
												<span className="ml-2 text-xs font-normal text-muted-foreground">{match.league}</span>
											</p>
											{!jointReady ? (
												<span className="text-xs text-muted-foreground" data-testid="pool4-joint-missing">
													无联合面（未映射/无预测）——只展示档位，不出联合
												</span>
											) : null}
										</div>
										<div className="grid gap-3 lg:grid-cols-[1fr_auto]">
											<div className="grid gap-2 sm:grid-cols-2">
												{(["h", "a"] as const).map((side) => (
													<div key={side} className="flex flex-wrap items-center gap-1.5">
														<span className="w-8 text-xs text-muted-foreground">{side === "h" ? "主队" : "客队"}</span>
														{[0, 1, 2, 3].map((band) => {
															const code = `${side}${band}`;
															const view = selectionOf(match, code);
															const active = sel.includes(code);
															return (
																<button
																	key={code}
																	type="button"
																	data-testid={`pool4-band-${match.match_seq}-${code}`}
																	aria-pressed={active}
																	className={`rounded-md border px-2.5 py-1 text-sm transition-colors ${
																		active
																			? "border-primary bg-primary font-medium text-primary-foreground"
																			: "border-border text-foreground hover:bg-muted"
																	}`}
																	onClick={() => toggle(match.match_seq, code)}
																>
																	{BAND_LABELS[band]}
																	{view?.prob !== null && view?.prob !== undefined ? (
																		<span className={`ml-1 text-xs ${active ? "" : "text-muted-foreground"}`}>
																			{pct(view.prob, 1)}
																		</span>
																	) : null}
																</button>
															);
														})}
													</div>
												))}
											</div>

											{jointReady ? (
												<div
													className="rounded-md border border-border/80 bg-surface-1 p-2"
													data-testid={`pool4-heatmap-${match.match_seq}`}
												>
													<div className="mb-1 flex items-center justify-between text-[10px] text-muted-foreground">
														<span>主\客 4×4 联合概率</span>
														<span>点击格联动选档</span>
													</div>
													<div className="grid grid-cols-5 gap-1 text-center text-[11px]">
														<span />
														{BAND_LABELS.map((lbl) => (
															<span key={`col-${lbl}`} className="text-[10px] text-muted-foreground">
																客{lbl}
															</span>
														))}
														{[0, 1, 2, 3].map((hBand) => {
															const hCode = `h${hBand}`;
															return [
																<span
																	key={`row-${hCode}`}
																	className="flex items-center justify-end pr-1 text-[10px] text-muted-foreground"
																>
																	主{BAND_LABELS[hBand]}
																</span>,
																...[0, 1, 2, 3].map((aBand) => {
																	const aCode = `a${aBand}`;
																	const p = pairJoint(match, hCode, aCode);
																	const pairSelected = sel.includes(hCode) && sel.includes(aCode);
																	const intensity =
																		p !== null && maxJoint > 0 ? Math.min(0.45, (p / maxJoint) * 0.42) : 0;
																	return (
																		<button
																			key={`${hCode}-${aCode}`}
																			type="button"
																			data-testid={`pool4-cell-${match.match_seq}-${hCode}-${aCode}`}
																			aria-pressed={pairSelected}
																			aria-label={`第${match.match_seq}场 主${BAND_LABELS[hBand]} 客${BAND_LABELS[aBand]}`}
																			style={
																				!pairSelected && intensity > 0
																					? {
																							backgroundColor: `color-mix(in oklch, var(--chart-1) ${Math.round(
																								intensity * 100,
																							)}%, transparent)`,
																						}
																					: undefined
																			}
																			onClick={() => toggleJointCell(match.match_seq, hCode, aCode)}
																			className={`rounded border px-1.5 py-1 font-mono text-[11px] transition-colors ${TABULAR_NUMS} ${
																				pairSelected
																					? "border-primary bg-primary font-semibold text-primary-foreground"
																					: "border-border/70 text-foreground hover:border-foreground/40"
																			}`}
																		>
																			{p === null ? "—" : pct(p, 1)}
																		</button>
																	);
																}),
															];
														})}
													</div>
												</div>
											) : null}
										</div>
										{jointReady && pairsOf(sel).length > 0 ? (
											<p className="mt-2 text-xs text-muted-foreground" data-testid="pool4-pair-joint">
												已选配对联合：
												{pairsOf(sel)
													.map(({ away, home }) => {
														const joint = pairJoint(match, home, away);
														return `${home}/${away} = ${joint === null ? "—" : pct(joint, 1)}`;
													})
													.join(" · ")}
												（矩阵格聚合，非边际连乘）
											</p>
										) : null}
									</div>
								);
							})}
						</section>

						<section aria-labelledby="pool4-tiers-heading" className="mb-8">
							<h2 id="pool4-tiers-heading" className="mb-2 text-sm font-medium">
								额度建议 <span className="font-normal text-muted-foreground">纸面 flat（奖池型红线）</span>
							</h2>
							<p className="mb-3 text-xs text-muted-foreground" data-testid="pool4-tier-mapping">
								联合口径：每场配对 EV = 联合概率 × 配对估计赔率 − 1（配对份额 = 主档 × 客档，独立近似；份额无源时不出
								EV）；票级 EV = ∏联合概率 × 返奖率/∏配对份额 − 1（整票只扣一次返奖率；跨场独立假设）。EV≤0 时建议
								¥0。复式（一场多配对）时不出单一票级建议，按组合数 × ¥{STAKE_PER_COMBINATION} 计金额。
							</p>
							{pickedMatches.length === 0 ? (
								<p
									className="rounded-md border border-dashed border-border p-4 text-sm text-muted-foreground"
									data-testid="pool4-tiers-empty"
								>
									先在上方 4 场列表选择主/客档（或"按推荐标记预选"）——建议随所选组合计算。
								</p>
							) : (
								<div className="grid gap-2 sm:grid-cols-3" data-testid="pool4-tiers">
									<StakeAdviceNote
										mode="paper"
										bankroll={bankroll}
										ev={adviceInput?.ev ?? null}
										odds={adviceInput?.odds ?? 2}
										label="保守档（flat，纸面）"
										note={`组合 ${comboCount} 注 × ¥${STAKE_PER_COMBINATION}/注（goals4；联合口径估计）`}
										testid="pool4-tier-conservative"
									/>
									<p
										className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground"
										data-testid="pool4-tier-live-disabled"
									>
										标准/激进档（live ¼Kelly）——奖池型真金未开放（须用户单独裁决），禁用。
									</p>
								</div>
							)}
						</section>

						<section
							aria-labelledby="pool4-submit-heading"
							className="rounded-lg border border-border bg-card p-4"
							data-testid="pool4-submit"
						>
							<h2 id="pool4-submit-heading" className="text-sm font-medium">
								提交（纸面）
							</h2>
							<p className="mt-1 text-xs text-muted-foreground">
								提交建纸面 goals4 池票（复式组合物化落库，一注 ¥{STAKE_PER_COMBINATION}）——
								奖池型真金开放须用户单独裁决（当前只纸面，红线）。生成器（搏冷/目标票）对 goals4
								维持不放行（一场两档语义）。
							</p>
							<button
								type="button"
								data-testid="pool4-submit-button"
								disabled={!complete || submitMutation.isPending || !detail || !previewGate.submittable}
								className="mt-3 rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
								onClick={submitPaperSlip}
							>
								{submitMutation.isPending
									? "提交中…"
									: !complete
										? `提交（纸面，需 ${GOALS4_MATCHES} 场各选主/客档）`
										: (poolPreviewBlockLabel(previewGate) ??
											`提交纸面池票（${comboCount} 注 × ¥${STAKE_PER_COMBINATION}）`)}
							</button>
							{complete ? (
								<PoolPreviewStatus
									gate={previewGate}
									onRetry={() => void previewQuery.refetch()}
									testid="pool4-preview-status"
								/>
							) : null}
							{submitResult ? (
								<p className="mt-2 text-xs" data-testid="pool4-submit-result">
									{submitResult}
								</p>
							) : null}
						</section>
					</>
				) : null}
			</div>
		</PageFrame>
	);
}
