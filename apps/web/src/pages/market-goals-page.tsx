import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import type { GoalsFixture, GoalsSelection } from "../api/goalx";
import { fetchBankroll, fetchGoalsMarket } from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import { GoalsMarketCard, goalsLabel } from "../components/goals-ui";
import { evClass } from "../components/had-quote-ui";
import { MarketTabs } from "../components/market-tabs";
import { StatusToast } from "../components/status-toast";
import { bankrollForAdvice, StakeAdviceNote, UnifiedSlipDock } from "../features/betting";
import { basketActions, newRequestId, useBasket } from "../lib/basket-store";
import {
	buildGoalsCombo,
	GOALS_COMBO_CONFIG,
	type GoalsEvRankMode,
	type GoalsMarket,
	rankGoalsFixturesForFeed,
} from "../lib/combo-engine";
import { allocateDutchingStakes } from "../lib/dutching";
import { bankrollKey, goalsMarketKey } from "../lib/query-keys";
import { eligible, selectionSnapshot } from "../lib/selection-valuation";
import { dayNoteOf, signedCny, TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";
import { workstationActions } from "../lib/workstation-store";

/**
 * 票 wb-05：进球玩法页 `/markets/goals`——玩法轴第二页（ttg/crs）。
 * - 口径（页头词典标注）：概率由比分矩阵推导（单市场不独立建模）；EV =
 *   模型概率 × 竞彩价 − 1（模型×竞彩价，与胜平负页的共识 EV 不同源）；
 *   进球类以单关为主（不组串、单注 1–5% flat）。
 * - 组合头部：`buildGoalsCombo` 纯函数（EV 排序 top-N 独立单关；置信信号
 *   缺位不加权并如实标注）；推荐流：3 日窗口按最优选项 EV 降序，无模型
 *   场沉底；一键带入/就地选注都进本页选注篮（每注独立单关提交）。
 */

/** 场次窗口与场次/胜平负页同宽。 */
const GOALS_WINDOW_DAYS = 3;

/** 选注篮上限：跨场推荐上限 3 注；同场同玩法互斥荷兰赌模式放宽至 8 项。 */
const MAX_GOALS_LEGS = GOALS_COMBO_CONFIG.maxPicks;
const MAX_SAME_FIXTURE_DUTCHING_LEGS = 8;

export function MarketGoalsPage({ embedded = false, asOf }: { embedded?: boolean; asOf?: string | undefined } = {}) {
	const goalsQuery = useQuery({
		queryKey: goalsMarketKey(GOALS_WINDOW_DAYS, asOf),
		queryFn: () => fetchGoalsMarket(undefined, GOALS_WINDOW_DAYS, asOf),
	});
	const bankrollQuery = useQuery({ queryKey: bankrollKey, queryFn: fetchBankroll });
	const [market, setMarket] = useState<GoalsMarket>("ttg");
	const [rankMode, setRankMode] = useState<GoalsEvRankMode>("ev_lower");
	const [dutchingBudget, setDutchingBudget] = useState<string>("100");
	// 票 06：篮草稿走全站单源 store（与 had 三页共用一份草稿，路由/刷新不丢）
	const { goalsLegs: legs, goalsPending } = useBasket();
	const [message, setMessage] = useState<string | null>(null);
	const now = useNow(); // 共享滴答时钟：倒计时/年龄不冻结在一次性渲染

	const rows = goalsQuery.data ?? [];
	const feedOrder = goalsQuery.data !== undefined ? rankGoalsFixturesForFeed(rows, rankMode) : [];
	const combo =
		goalsQuery.data !== undefined && bankrollQuery.isSuccess
			? buildGoalsCombo({ rows, bankroll: bankrollQuery.data.balance ?? 0, now })
			: null;

	/** 同场同玩法 >= 2 个互斥选项时激活荷兰赌等收益配比器（禁止对跨场/跨玩法套用）。 */
	const dutchingGroup = useMemo(() => {
		const groups = new Map<string, typeof legs>();
		for (const leg of legs) {
			const key = `${leg.fixture_id}:${leg.market}`;
			const cur = groups.get(key) ?? [];
			cur.push(leg);
			groups.set(key, cur);
		}
		for (const groupLegs of groups.values()) {
			if (groupLegs.length >= 2) {
				return groupLegs;
			}
		}
		return null;
	}, [legs]);

	const dutchingResult = useMemo(() => {
		if (!dutchingGroup) return null;
		const parsedBudget = Number(dutchingBudget);
		return allocateDutchingStakes(
			dutchingGroup.map((leg) => ({
				code: leg.selection,
				label: leg.label,
				odds: leg.odds,
			})),
			parsedBudget,
		);
	}, [dutchingBudget, dutchingGroup]);

	function pick(fixture: GoalsFixture, pickedMarket: GoalsMarket, selection: GoalsSelection) {
		if (selection.odds === null || selection.odds === undefined || goalsPending || asOf) {
			return;
		}
		const existing = legs.find(
			(leg) => leg.fixture_id === fixture.fixture_id && leg.market === pickedMarket && leg.selection === selection.code,
		);
		if (existing) {
			basketActions.setGoalsLegs(legs.filter((leg) => leg !== existing));
			setMessage(null);
			return;
		}
		const valuation = selectionSnapshot(fixture, pickedMarket, selection.code, selection.odds);
		if (fixture.valuations !== undefined && (!valuation || !eligible(valuation, now))) {
			setMessage("该选项缺少可执行估值，请刷新核价");
			return;
		}
		const allSameFixtureMarket =
			legs.length > 0 && legs.every((leg) => leg.fixture_id === fixture.fixture_id && leg.market === pickedMarket);
		const cap = allSameFixtureMarket ? MAX_SAME_FIXTURE_DUTCHING_LEGS : MAX_GOALS_LEGS;
		if (legs.length >= cap) {
			setMessage(`已达 ${MAX_GOALS_LEGS} 注上限（进球类单关为主）——先在选注篮移除一注`);
			return;
		}
		basketActions.setGoalsLegs([
			...legs,
			{
				fixture_id: fixture.fixture_id,
				match_code: fixture.match_code,
				business_date: fixture.business_date,
				home_team: fixture.home_team,
				away_team: fixture.away_team,
				kickoff_utc: fixture.kickoff_utc,
				market: pickedMarket,
				selection: selection.code,
				label: goalsLabel(pickedMarket, selection.code),
				odds: selection.odds,
				ev: valuation?.ev_lower ?? selection.ev ?? null,
				valuation,
				request_id: newRequestId(),
			},
		]);
		setMessage(null);
	}

	function importDutchingToSlipDock() {
		if (!dutchingGroup || !dutchingResult?.ok || goalsPending || asOf) {
			return;
		}
		const stakeByCode = new Map(dutchingResult.allocations.map((a) => [a.code, a.stake]));
		const groupSet = new Set(dutchingGroup.map((l) => l.request_id));
		const firstStake = dutchingResult.allocations[0]?.stake ?? 2;
		basketActions.setSlipForm("singles");
		basketActions.setStake(String(firstStake));
		basketActions.setGoalsLegs(
			legs.map((leg) => {
				if (!groupSet.has(leg.request_id)) return leg;
				const allocated = stakeByCode.get(leg.selection);
				return allocated !== undefined ? { ...leg, stake_override: allocated } : leg;
			}),
		);
		workstationActions.setDockTab("slip");
		setMessage(
			`已按荷兰赌等收益配比导入 ${dutchingResult.allocations.length} 笔独立单关（总投入 ¥${dutchingResult.totalStake.toFixed(2)}）`,
		);
	}

	/** 一键带入：组合腿就地进统一选注坞（每注独立单关，注额预填）。 */
	function applyCombo() {
		// 全局冻结门（票 04，同 had 侧 F2）：别页/前次飞行本页 isPending 看不到
		if (combo === null || combo.picks.length === 0 || goalsPending || asOf) {
			return;
		}
		basketActions.setGoalsLegs(
			combo.picks.map((pickEntry) => ({
				fixture_id: pickEntry.fixture.fixture_id,
				match_code: pickEntry.fixture.match_code,
				business_date: pickEntry.fixture.business_date,
				home_team: pickEntry.fixture.home_team,
				away_team: pickEntry.fixture.away_team,
				kickoff_utc: pickEntry.fixture.kickoff_utc,
				market: pickEntry.market,
				selection: pickEntry.selection,
				label: goalsLabel(pickEntry.market, pickEntry.selection),
				odds: pickEntry.odds,
				ev: pickEntry.ev,
				valuation: selectionSnapshot(pickEntry.fixture, pickEntry.market, pickEntry.selection, pickEntry.odds),
				request_id: newRequestId(),
			})),
		);
		basketActions.setStake(String(combo.picks[0]?.stake ?? GOALS_COMBO_CONFIG.stake.minStakeCny));
		setMessage(
			`已带入 ${combo.picks.length} 条推荐至右侧选注坞——每条按独立单关提交（建议注额 ¥${combo.picks[0]?.stake.toFixed(2)}/注）`,
		);
		workstationActions.setDockTab("slip");
	}

	return (
		<PageFrame title="进球" embedded={embedded} dockSlip={<UnifiedSlipDock />}>
			<div className="pb-24">
				{embedded ? null : <MarketTabs />}
				<header className="mb-5">
					<div className="flex flex-wrap items-baseline justify-between gap-3">
						<p className="text-sm text-muted-foreground" data-testid="goals-caliber">
							总进球/比分，今天起 3 天窗口。<GlossaryTerm id="score-matrix">概率由比分矩阵推导</GlossaryTerm>；
							<GlossaryTerm id="model-prob">EV = 模型概率 × 竞彩价 − 1</GlossaryTerm>（模型×竞彩价，与胜平负页的共识 EV
							不同源）；<GlossaryTerm id="single">单关为主</GlossaryTerm>，不组串。
						</p>
						{/* 票 04(b) 研究入口身份三件：验证归属/结算/EV 依赖 */}
						<p className="mt-1 text-xs text-muted-foreground" data-testid="goals-research-note">
							当前属于研究样本：非胜平负（HAD）纸面注按手工研究假设分类（manual_research），不计入正式纸面验证分母；有官方赛果即自动结算（成绩不进正式面）；EV
							依赖比分矩阵推导的模型概率 × 竞彩价，概率空缺不冒充。
						</p>
						<p className="text-xs text-muted-foreground" data-testid="goals-bankroll-note">
							{bankrollQuery.isError ? (
								<span>资金池读取失败——按竞彩最低注建议，重试可去资金页</span>
							) : (
								<span className={TABULAR_NUMS}>
									flat 档单注 ¥
									{combo?.picks[0] !== undefined
										? combo.picks[0].stake.toFixed(2)
										: GOALS_COMBO_CONFIG.stake.minStakeCny.toFixed(2)}
									（bankroll ¥{(bankrollQuery.data?.balance ?? 0).toFixed(2)} ·{" "}
									{(GOALS_COMBO_CONFIG.stake.flatFraction * 100).toFixed(0)}%）
								</span>
							)}
						</p>
					</div>
					<p className="mt-1 text-xs text-muted-foreground">
						配色：红 = 正向 EV · 绿 = 负向 EV · 概率空缺 = 无模型覆盖（仅五大在售场有 Forecast）
					</p>
				</header>

				{message ? <StatusToast testid="goals-market-message">{message}</StatusToast> : null}

				{goalsQuery.isPending ? (
					<div data-testid="goals-loading" className="space-y-4">
						<span className="sr-only">加载进球玩法推荐…</span>
						<div className="h-5 w-64 animate-pulse rounded bg-muted" />
						<div className="h-32 animate-pulse rounded-lg bg-muted" />
						<div className="grid gap-3 sm:grid-cols-2">
							<div className="h-36 animate-pulse rounded-lg bg-muted" />
							<div className="h-36 animate-pulse rounded-lg bg-muted" />
						</div>
					</div>
				) : null}

				{goalsQuery.isError ? (
					<EmptyState
						variant="backend-unavailable"
						message="连不上后端，进球玩法加载失败。"
						hint={<>请确认本地后端服务已启动后点击重试；进球数据随竞彩总进球与比分盘面自动同步更新。</>}
						action={{ label: "重试", onClick: () => void goalsQuery.refetch() }}
					/>
				) : null}

				{goalsQuery.data && goalsQuery.data.length === 0 ? (
					<EmptyState
						variant="no-data"
						message="3 天内无在售场次。"
						hint={<>进球玩法推荐随竞彩开售窗口同步更新，可稍后点击刷新或前往语料与哨兵检查盘面水位。</>}
						action={{ label: "刷新", onClick: () => void goalsQuery.refetch() }}
					/>
				) : null}

				{goalsQuery.data && goalsQuery.data.length > 0 ? (
					<>
						{/* 组合头部卡（票 wb-05）：引擎产出 + 约束说明 + 一键带入 */}
						<section
							aria-labelledby="goals-combo-heading"
							data-testid="goals-combo"
							className="mb-8 rounded-lg border border-border bg-card p-4"
						>
							<div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
								<h2 id="goals-combo-heading" className="text-sm font-medium">
									组合推荐 v1{" "}
									<span className="font-normal text-muted-foreground">
										进球 · 单关注单{" "}
										<span className={TABULAR_NUMS} data-testid="goals-combo-count">
											{combo?.picks.length ?? 0}
										</span>
									</span>
								</h2>
								{combo && combo.picks.length > 0 ? (
									<p className={`${TABULAR_NUMS} text-sm`} data-testid="goals-combo-total">
										总注额 ¥{combo.totalStake.toFixed(2)} · 预期收益{" "}
										<span className={evClass(combo.expectedProfit)}>+¥{combo.expectedProfit.toFixed(2)}</span>
										<span className="text-xs font-normal text-muted-foreground">
											（<GlossaryTerm id="model-prob">EV×注额</GlossaryTerm> 模型×竞彩价口径）
										</span>
									</p>
								) : null}
							</div>

							{combo === null ? (
								<p className="text-sm text-muted-foreground" data-testid="goals-combo-pending">
									{bankrollQuery.isError
										? "资金池读取失败——注额建议暂缺，去资金页重试后再看组合"
										: "组合计算中（等待场次与资金池数据）…"}
								</p>
							) : combo.picks.length === 0 ? (
								<p
									data-testid="goals-combo-empty"
									className="rounded-md border border-dashed border-border p-4 text-sm text-muted-foreground"
								>
									当前窗口无正 EV 选项——EV≤0 不入选，或场次无模型覆盖（仅五大在售场有 Forecast）；下方推荐流供逐场研判。
								</p>
							) : (
								<>
									<ul className="mb-3 space-y-2">
										{combo.picks.map((pickEntry) => (
											<li
												key={`${pickEntry.fixture.fixture_id}-${pickEntry.market}-${pickEntry.selection}`}
												data-testid={`goals-combo-pick-${pickEntry.fixture.fixture_id}`}
												className="flex flex-wrap items-baseline justify-between gap-2 rounded-md border border-border p-3 text-sm"
											>
												<span>
													<span className="text-xs text-muted-foreground">{pickEntry.fixture.match_code}</span>{" "}
													{pickEntry.fixture.home_team} vs {pickEntry.fixture.away_team} ·{" "}
													<span className="font-medium">
														{pickEntry.market === "ttg" ? "总进球" : "比分"}{" "}
														{goalsLabel(pickEntry.market, pickEntry.selection)}
													</span>
													<span className={`${TABULAR_NUMS} ml-1.5 text-muted-foreground`}>
														@{pickEntry.odds.toFixed(2)}
													</span>
													<span className={`${TABULAR_NUMS} ml-2 text-muted-foreground`}>
														模型概率 {(pickEntry.probability * 100).toFixed(1)}%
													</span>
													<span className={`${TABULAR_NUMS} ml-2 ${evClass(pickEntry.ev)}`}>
														EV +{(pickEntry.ev * 100).toFixed(1)}%
													</span>
												</span>
												<span className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
													建议注额 ¥{pickEntry.stake.toFixed(2)} · 预期{" "}
													<span className={evClass(pickEntry.expectedProfit)}>
														+¥{pickEntry.expectedProfit.toFixed(2)}
													</span>
												</span>
											</li>
										))}
									</ul>
									{combo.bankrollNote ? (
										<p
											data-testid="goals-combo-bankroll-warning"
											className="mb-3 rounded bg-warning/10 px-2 py-1 text-xs text-foreground"
										>
											{combo.bankrollNote}
										</p>
									) : null}
									<button
										type="button"
										data-testid="goals-combo-apply"
										className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90"
										onClick={applyCombo}
									>
										一键带入选注篮
									</button>
									<div className="mt-3">
										<StakeAdviceNote
											mode="paper"
											bankroll={bankrollForAdvice(bankrollQuery)}
											ev={combo.picks[0]?.ev ?? null}
											odds={combo.picks[0]?.odds ?? null}
											note="组合卡按纸面 flat 档口径（每注同额）；真金 ¼Kelly 在选注篮切真金后给出"
											testid="goals-combo-stake-advice"
										/>
									</div>
								</>
							)}

							{combo ? (
								<ul className="mt-3 space-y-0.5 text-xs text-muted-foreground" data-testid="goals-combo-notes">
									{combo.notes.map((note) => (
										<li key={note}>· {note}</li>
									))}
								</ul>
							) : null}
						</section>

						{dutchingGroup ? (
							<section
								aria-label="同场荷兰赌等收益配比"
								data-testid="goals-dutching-panel"
								className="mb-6 rounded-lg border border-border bg-card p-4"
							>
								<div className="flex flex-wrap items-center justify-between gap-2">
									<div>
										<h3 className="text-sm font-medium">
											<GlossaryTerm id="dutching">荷兰赌（Dutching）等收益配比</GlossaryTerm> ·{" "}
											{dutchingGroup[0]?.match_code} {dutchingGroup[0]?.home_team} vs {dutchingGroup[0]?.away_team}
										</h3>
										<p className="text-xs text-muted-foreground">
											仅针对同场互斥 {dutchingGroup[0]?.market === "ttg" ? "总进球" : "比分"}（已选{" "}
											{dutchingGroup.length} 项），按 ¥2 偶数元离散平衡任意命中项净回报。
										</p>
									</div>
									<label className="flex items-center gap-2 text-xs">
										<span className="text-muted-foreground">总预算（¥偶数元）</span>
										<input
											type="number"
											min={2}
											step={2}
											data-testid="goals-dutching-budget"
											value={dutchingBudget}
											onChange={(e) => setDutchingBudget(e.target.value)}
											className={`w-24 rounded-md border border-border bg-background px-2 py-1 font-mono text-sm ${TABULAR_NUMS}`}
										/>
									</label>
								</div>

								{dutchingResult?.ok ? (
									<div className="mt-3 space-y-2">
										<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
											{dutchingResult.allocations.map((item) => (
												<div
													key={item.code}
													data-testid={`goals-dutching-item-${item.code}`}
													className={`rounded-md border border-border bg-surface-1 px-3 py-2 text-xs ${TABULAR_NUMS}`}
												>
													<div className="flex items-center justify-between font-medium">
														<span>
															{item.label} @{item.odds.toFixed(2)}
														</span>
														<span className="font-mono text-sm text-foreground">
															¥{item.stake}（{item.multiple}倍）
														</span>
													</div>
													<div className="mt-1 flex items-center justify-between text-muted-foreground">
														<span>命中回报 ¥{item.grossPayout.toFixed(2)}</span>
														<span className={item.netProfit >= 0 ? "text-foreground" : "text-loss"}>
															净 {signedCny(item.netProfit)}
														</span>
													</div>
												</div>
											))}
										</div>
										<div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
											<span className={`text-muted-foreground ${TABULAR_NUMS}`}>
												总投入 ¥{dutchingResult.totalStake.toFixed(2)} · 最差/最佳命中回报 ¥
												{dutchingResult.minGrossPayout.toFixed(2)} ~ ¥{dutchingResult.maxGrossPayout.toFixed(2)} ·
												有效综合隐含赔率 @{dutchingResult.effectiveOdds.toFixed(2)}
											</span>
											<button
												type="button"
												data-testid="goals-dutching-import"
												disabled={goalsPending || Boolean(asOf)}
												onClick={importDutchingToSlipDock}
												className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-40"
											>
												一键按配比导入统一选注坞
											</button>
										</div>
									</div>
								) : (
									<div className="mt-3 flex flex-wrap items-center justify-between gap-2">
										<p className="text-xs text-warning" data-testid="goals-dutching-error">
											{dutchingResult && !dutchingResult.ok ? dutchingResult.reason : "请输入合法偶数元预算"}
										</p>
										<button
											type="button"
											data-testid="goals-dutching-import"
											disabled
											className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground opacity-40"
										>
											一键按配比导入统一选注坞
										</button>
									</div>
								)}
							</section>
						) : null}

						{/* 推荐流：玩法切换 + 保守下界/点估计排序对照 */}
						<section aria-labelledby="goals-feed-heading">
							<div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
								<h2 id="goals-feed-heading" className="text-sm font-medium">
									推荐流 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{feedOrder.length}</span>{" "}
									<span className="text-xs font-normal text-muted-foreground">
										{rankMode === "ev_lower"
											? "默认按保守下界 EV_lower 排序（防高赔长尾噪声）；无模型场按开赛时间沉底"
											: "按点估计模型 EV 排序对照；无模型场按开赛时间沉底"}
									</span>
								</h2>
								<div className="flex flex-wrap items-center gap-2">
									<div className="flex gap-1 text-xs" data-testid="goals-rank-mode">
										<button
											type="button"
											aria-pressed={rankMode === "ev_lower"}
											onClick={() => setRankMode("ev_lower")}
											className={`rounded-md border px-2 py-1 transition-colors ${
												rankMode === "ev_lower"
													? "border-foreground/40 bg-muted font-medium text-foreground"
													: "border-border text-muted-foreground hover:text-foreground"
											}`}
										>
											保守 EV_lower
										</button>
										<button
											type="button"
											aria-pressed={rankMode === "ev"}
											onClick={() => setRankMode("ev")}
											className={`rounded-md border px-2 py-1 transition-colors ${
												rankMode === "ev"
													? "border-foreground/40 bg-muted font-medium text-foreground"
													: "border-border text-muted-foreground hover:text-foreground"
											}`}
										>
											点估计对照
										</button>
									</div>
									<div
										role="tablist"
										aria-label="玩法切换"
										className="flex gap-1 text-xs"
										data-testid="goals-market-toggle"
									>
										{(["ttg", "crs"] as const).map((code) => (
											<button
												key={code}
												type="button"
												role="tab"
												aria-selected={market === code}
												data-testid={`goals-market-tab-${code}`}
												className={`rounded-md border px-2.5 py-1 transition-colors ${
													market === code
														? "border-primary bg-primary font-medium text-primary-foreground"
														: "border-border text-muted-foreground hover:bg-muted hover:text-foreground"
												}`}
												onClick={() => setMarket(code)}
											>
												{code === "ttg" ? "总进球" : "比分"}
											</button>
										))}
									</div>
								</div>
							</div>
							<div className="grid gap-3 sm:grid-cols-2" data-testid="goals-feed">
								{feedOrder.map((fixture) => (
									<GoalsMarketCard
										key={fixture.fixture_id}
										fixture={fixture}
										market={market}
										now={now}
										legs={legs}
										onPick={(f, m, sel) => pick(f, m, sel)}
										dayNote={dayNoteOf(fixture.business_date, now)}
									/>
								))}
							</div>
						</section>
					</>
				) : null}
			</div>
		</PageFrame>
	);
}
