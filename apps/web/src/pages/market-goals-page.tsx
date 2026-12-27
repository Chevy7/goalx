import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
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
import { buildGoalsCombo, GOALS_COMBO_CONFIG, type GoalsMarket, rankGoalsFixturesForFeed } from "../lib/combo-engine";
import { bankrollKey, goalsMarketKey } from "../lib/query-keys";
import { dayNoteOf, TABULAR_NUMS } from "../lib/ui";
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

/** 选注篮上限：与引擎 top-N 一致（单关为主，一篮最多 3 注独立单关）。 */
const MAX_GOALS_LEGS = GOALS_COMBO_CONFIG.maxPicks;

export function MarketGoalsPage({ embedded = false, asOf }: { embedded?: boolean; asOf?: string | undefined } = {}) {
	const goalsQuery = useQuery({
		queryKey: goalsMarketKey(GOALS_WINDOW_DAYS, asOf),
		queryFn: () => fetchGoalsMarket(undefined, GOALS_WINDOW_DAYS, asOf),
	});
	const bankrollQuery = useQuery({ queryKey: bankrollKey, queryFn: fetchBankroll });
	const [market, setMarket] = useState<GoalsMarket>("ttg");
	// 票 06：篮草稿走全站单源 store（与 had 三页共用一份草稿，路由/刷新不丢）
	const { goalsLegs: legs, goalsPending } = useBasket();
	const [message, setMessage] = useState<string | null>(null);
	const now = useNow(); // 共享滴答时钟：倒计时/年龄不冻结在一次性渲染

	const rows = goalsQuery.data ?? [];
	const feedOrder = goalsQuery.data !== undefined ? rankGoalsFixturesForFeed(rows) : [];
	const combo =
		goalsQuery.data !== undefined && bankrollQuery.isSuccess
			? buildGoalsCombo({ rows, bankroll: bankrollQuery.data.balance ?? 0, now })
			: null;

	/** 选注规则：同选项再点=移除；上限=行内提示；独立单关允许同场多注。
	 * request_id 生成于 pick（票 06）：重试同键，服务端不落双行。
	 * 提交中篮内容冻结（correctness F1）：逐腿派发期间 pick/移除/带入
	 * 全禁——失败处理按提交时快照留篮，中途变更会被快照覆写复活。
	 * 预检只认 store 布尔 goalsPending（票 08 收敛，本页 isPending 是其子集）。 */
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
		if (legs.length >= MAX_GOALS_LEGS) {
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
				ev: selection.ev ?? null,
				request_id: newRequestId(),
			},
		]);
		setMessage(null);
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
						hint={
							<>
								用 <code>task server</code> 启动 API；进球数据随 <code>task ingest-jingcai</code> 的 ttg/crs
								玩法一同拉取。
							</>
						}
						action={{ label: "重试", onClick: () => void goalsQuery.refetch() }}
					/>
				) : null}

				{goalsQuery.data && goalsQuery.data.length === 0 ? (
					<EmptyState
						variant="no-data"
						message="3 天内无在售场次。"
						hint={
							<>
								玩法推荐随竞彩开售更新；刚搭好环境先跑 <code>task ingest-jingcai</code>。
							</>
						}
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

						{/* 推荐流：玩法切换 + 全部场次按引擎排序 */}
						<section aria-labelledby="goals-feed-heading">
							<div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
								<h2 id="goals-feed-heading" className="text-sm font-medium">
									推荐流 <span className={`${TABULAR_NUMS} text-muted-foreground`}>{feedOrder.length}</span>{" "}
									<span className="text-xs font-normal text-muted-foreground">
										按模型 EV 排序；无模型场按开赛时间沉底
									</span>
								</h2>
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
