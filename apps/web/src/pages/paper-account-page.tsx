import { useQuery } from "@tanstack/react-query";
import { type DailyEquityPoint, fetchPaperAccount, type PaperAccount, type StrategyFace } from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { PortfolioAttributionChart } from "../components/charts/portfolio-attribution-chart";
import { computeFourStepAttribution, type EquityCurvePoint } from "../components/charts/portfolio-attribution-option";
import { EmptyState } from "../components/empty-state";
import { StatusToast } from "../components/status-toast";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { paperAccountKey } from "../lib/query-keys";
import { pnlClass, signedCny, TABULAR_NUMS } from "../lib/ui";

/**
 * auto-paper 票 04：纸面账户 P&L 页 `/paper-account`（能力二·账户面）。
 *
 * 口径（prereg B，全部来自 /api/v1/paper-account 只读聚合）：
 * - 账户=初始 ¥1000+Σ已结算 P&L；待结算浮仓单列（open 注+彩池未开奖），
 *   绝不计入已实现——「浮仓」块与「已实现」块物理分栏。
 * - auto-v1 与人工纸面分列（两行账户行+两条曲线要点），不混一个数字。
 * - EV 实现差（实现 ROI vs 决策 EV 均值）为主指标列；ROI 双栏=等注口径
 *   （Σ利润/Σ注金）与按场口径（场 ROI 先并再跨场等权）并列（票 13）。
 * - 独立暴露（已结算、非退款、按场独立）<200 时页首挂「样本不足，只报
 *   曲线不判盈亏」横幅（sample_sufficient=false）。
 * - 税后=同人+同期+同游戏归集计税（2024 年第 12 号公告：≤1 万免/超限
 *   全额 20%），与毛额并排展示。
 */

const STRATEGY_LABELS: Record<string, string> = {
	"auto-v1": "auto-v1（系统组合）",
	manual: "人工纸面",
};

/** 策略行的主指标格式化：缺数据（无结算/无 EV 快照）如实显 —，不冒充。 */
export function evGapText(face: StrategyFace): string {
	if (face.ev_realization_gap === null || face.ev_realization_gap === undefined) {
		return "—";
	}
	const pct = (face.ev_realization_gap * 100).toFixed(1);
	return `${Number(pct) >= 0 ? "+" : ""}${pct}%`;
}

export function PaperAccountPage({ embedded = false }: { embedded?: boolean } = {}) {
	const accountQuery = useQuery({ queryKey: paperAccountKey, queryFn: fetchPaperAccount });

	return (
		<PageFrame title="纸面账户" embedded={embedded}>
			{accountQuery.isPending ? (
				<div data-testid="paper-account-loading" className="h-24 max-w-2xl animate-pulse rounded bg-muted" />
			) : null}
			{accountQuery.isError ? (
				<EmptyState
					variant="backend-unavailable"
					message="连不上后端，纸面账户读取失败。"
					hint="请稍后重试，或前往系统运维页检查服务连接。"
					action={{ label: "重试", onClick: () => void accountQuery.refetch() }}
				/>
			) : null}
			{accountQuery.data ? <AccountBody face={accountQuery.data} /> : null}
		</PageFrame>
	);
}

function buildAccountEquityCurve(face: PaperAccount): EquityCurvePoint[] {
	if (face.daily_equity && face.daily_equity.length > 0) {
		return face.daily_equity.map((pt) => ({
			date: pt.date,
			preTaxValue: pt.pre_tax_equity,
			afterTaxValue: pt.after_tax_equity,
		}));
	}
	const activeStrategies = face.strategies.filter((row) => row.curve.length > 0);
	if (activeStrategies.length === 0) return [];
	const allDates = [...new Set(activeStrategies.flatMap((row) => row.curve.map((pt) => pt.date)))].sort();
	const lastByStrategy = new Map<string, number>();
	for (const row of activeStrategies) {
		lastByStrategy.set(row.strategy, face.initial_bankroll);
	}
	return allDates.map((date) => {
		let totalProfit = 0;
		for (const row of activeStrategies) {
			const hit = row.curve.find((pt) => pt.date === date);
			if (hit) {
				lastByStrategy.set(row.strategy, hit.value);
			}
			totalProfit += (lastByStrategy.get(row.strategy) ?? face.initial_bankroll) - face.initial_bankroll;
		}
		const preTaxValue = face.initial_bankroll + totalProfit;
		return { date, preTaxValue, afterTaxValue: preTaxValue };
	});
}

interface MonthlyEquityRow {
	month: string;
	activeDays: number;
	preTaxPnl: number;
	taxDeducted: number;
	afterTaxPnl: number;
	endingAfterTaxEquity: number;
	days: DailyEquityPoint[];
}

function buildMonthlyEquityRows(face: PaperAccount, curvePoints: EquityCurvePoint[]): MonthlyEquityRow[] {
	const daily: DailyEquityPoint[] =
		face.daily_equity && face.daily_equity.length > 0
			? face.daily_equity
			: curvePoints.map((pt, idx) => {
					const prevPre =
						idx > 0 ? (curvePoints[idx - 1]?.preTaxValue ?? face.initial_bankroll) : face.initial_bankroll;
					const prevAfter =
						idx > 0 ? (curvePoints[idx - 1]?.afterTaxValue ?? face.initial_bankroll) : face.initial_bankroll;
					const prePnl = Number((pt.preTaxValue - prevPre).toFixed(2));
					const afterPnl = Number((pt.afterTaxValue - prevAfter).toFixed(2));
					return {
						date: pt.date,
						pre_tax_pnl: prePnl,
						tax_deducted: Number((prePnl - afterPnl).toFixed(2)),
						after_tax_pnl: afterPnl,
						pre_tax_equity: pt.preTaxValue,
						after_tax_equity: pt.afterTaxValue,
					};
				});
	const byMonth = new Map<string, DailyEquityPoint[]>();
	for (const pt of daily) {
		const month = pt.date.slice(0, 7);
		const arr = byMonth.get(month) ?? [];
		arr.push(pt);
		byMonth.set(month, arr);
	}
	return [...byMonth.entries()]
		.sort(([a], [b]) => (a < b ? 1 : -1))
		.map(([month, days]) => {
			const preTaxPnl = Number(days.reduce((acc, d) => acc + d.pre_tax_pnl, 0).toFixed(2));
			const taxDeducted = Number(days.reduce((acc, d) => acc + d.tax_deducted, 0).toFixed(2));
			const afterTaxPnl = Number(days.reduce((acc, d) => acc + d.after_tax_pnl, 0).toFixed(2));
			const last = days[days.length - 1];
			return {
				month,
				activeDays: days.length,
				preTaxPnl,
				taxDeducted,
				afterTaxPnl,
				endingAfterTaxEquity: last?.after_tax_equity ?? face.initial_bankroll,
				days,
			};
		});
}

function AccountBody({ face }: { face: PaperAccount }) {
	const missingEvCount = face.strategies.filter((s) => s.settled_n > 0 && s.mean_decision_ev == null).length;
	const theoreticalEv = face.strategies.reduce(
		(acc, row) => acc + (row.mean_decision_ev == null ? 0 : row.mean_decision_ev * row.stake_settled),
		0,
	);
	const slippageDelta = face.slippage_delta_total ?? 0;
	const receiptsN = face.receipts_n ?? 0;
	const clvDelta = face.clv_delta_total ?? 0;
	const clvBetsN = face.clv_bets_n ?? 0;
	const attribution = computeFourStepAttribution({
		theoreticalEv,
		slippageDelta,
		clvAdjustment: clvDelta,
		taxDeducted: face.tax_total,
		realizedAfterTaxPnl: face.profit_after_tax,
	});
	const curvePoints = buildAccountEquityCurve(face);
	const monthlyRows = buildMonthlyEquityRows(face, curvePoints);
	const attributionNote = [
		receiptsN > 0 ? `滑点基于 ${receiptsN} 张已结实票回执` : "滑点待回执录入",
		clvBetsN > 0 ? `CLV 基于 ${clvBetsN} 注收盘快照` : "CLV 待收盘快照",
		missingEvCount > 0 ? `含 ${missingEvCount} 个缺 EV 快照策略` : "",
		face.tax_total > 0 ? "税后净值按计税组所属业务日逐日归集扣减（无末日断崖）" : "",
	]
		.filter(Boolean)
		.join(" · ");

	return (
		<div className="space-y-6" data-testid="paper-account">
			{face.sample_sufficient ? null : (
				<StatusToast testid="paper-account-insufficient">
					样本不足（独立暴露 {face.independent_exposures_n} 场 &lt; 200）——只报曲线，不判盈亏
				</StatusToast>
			)}
			<header className="grid gap-3 sm:grid-cols-4">
				<StatCard label="账户现值（已实现）" value={`¥${face.bankroll_now.toFixed(2)}`} />
				<StatCard
					label="已实现 P&L"
					value={signedCny(face.total_profit_settled)}
					className={pnlClass(face.total_profit_settled)}
				/>
				<StatCard
					label={`待结算浮仓（open ¥${face.floating_stake_fixed.toFixed(2)} + 池 ¥${face.floating_stake_pool.toFixed(2)}）`}
					value={`¥${(face.floating_stake_fixed + face.floating_stake_pool).toFixed(2)}`}
					className="text-info"
				/>
				<StatCard
					label="税后已实现（同期同游戏归集计税）"
					value={signedCny(face.profit_after_tax)}
					className={pnlClass(face.profit_after_tax)}
				/>
			</header>

			<section aria-labelledby="paper-account-strategies">
				<h2 id="paper-account-strategies" className="mb-2 text-sm font-medium">
					策略分列{" "}
					<span className="text-xs font-normal text-muted-foreground">
						初始 ¥{face.initial_bankroll.toFixed(0)} · 不混一个数字
					</span>
				</h2>
				<Table>
					<TableHeader>
						<TableRow>
							<TableHead>策略</TableHead>
							<TableHead>注数（已结算/open）</TableHead>
							<TableHead>已结算投注</TableHead>
							<TableHead>已实现 P&L</TableHead>
							<TableHead>实现 ROI（等注）</TableHead>
							<TableHead>实现 ROI（按场）</TableHead>
							<TableHead>决策 EV 均值</TableHead>
							<TableHead>EV 实现差（主指标）</TableHead>
							<TableHead>最大回撤</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{face.strategies.map((row) => (
							<TableRow key={row.strategy} data-testid={`paper-account-${row.strategy}`}>
								<TableCell>{STRATEGY_LABELS[row.strategy] ?? row.strategy}</TableCell>
								<TableCell className={TABULAR_NUMS}>
									{row.bets_n}（{row.settled_n}/{row.open_n}）
								</TableCell>
								<TableCell className={TABULAR_NUMS}>¥{row.stake_settled.toFixed(2)}</TableCell>
								<TableCell className={`${TABULAR_NUMS} ${pnlClass(row.profit_settled)}`}>
									{signedCny(row.profit_settled)}
								</TableCell>
								<TableCell className={TABULAR_NUMS}>
									{row.realized_roi == null ? "—" : `${(row.realized_roi * 100).toFixed(1)}%`}
								</TableCell>
								<TableCell className={TABULAR_NUMS}>
									{row.realized_roi_per_match == null ? "—" : `${(row.realized_roi_per_match * 100).toFixed(1)}%`}
								</TableCell>
								<TableCell className={TABULAR_NUMS}>
									{row.mean_decision_ev == null ? "—" : `${(row.mean_decision_ev * 100).toFixed(1)}%`}
								</TableCell>
								<TableCell className={`${TABULAR_NUMS} font-medium`}>{evGapText(row)}</TableCell>
								<TableCell className={TABULAR_NUMS}>¥{row.max_drawdown.toFixed(2)}</TableCell>
							</TableRow>
						))}
					</TableBody>
				</Table>
			</section>

			<section aria-labelledby="paper-account-curve" className="space-y-3">
				<h2 id="paper-account-curve" className="text-sm font-medium">
					四步归因与累计净值曲线（按结算日）
				</h2>
				<PortfolioAttributionChart
					attribution={attribution}
					curvePoints={curvePoints}
					attributionNote={attributionNote}
				/>
				{monthlyRows.length === 0 ? (
					<p className="text-sm text-muted-foreground" data-testid="paper-account-curve-empty">
						尚无已结算注——账户停在初始 ¥{face.initial_bankroll.toFixed(0)}。
					</p>
				) : (
					<div className="space-y-2" data-testid="paper-account-monthly-summary">
						{monthlyRows.map((mRow, idx) => (
							<details
								key={mRow.month}
								open={idx === 0}
								data-testid={`paper-account-month-${mRow.month}`}
								className="rounded-lg border border-border bg-card px-3.5 py-2.5 text-xs"
							>
								<summary
									className={`flex cursor-pointer flex-wrap items-center justify-between gap-2 font-medium ${TABULAR_NUMS}`}
								>
									<span>
										{mRow.month}（{mRow.activeDays} 个结算业务日）
									</span>
									<span className="flex flex-wrap items-center gap-3">
										<span>税前 {signedCny(mRow.preTaxPnl)}</span>
										<span className="text-muted-foreground">计税 ¥{mRow.taxDeducted.toFixed(2)}</span>
										<span className={pnlClass(mRow.afterTaxPnl)}>税后 {signedCny(mRow.afterTaxPnl)}</span>
										<span>月末税后净值 ¥{mRow.endingAfterTaxEquity.toFixed(2)}</span>
									</span>
								</summary>
								<div className="mt-2.5 overflow-x-auto border-t border-border pt-2">
									<Table data-density="compact">
										<TableHeader>
											<TableRow>
												<TableHead>业务日</TableHead>
												<TableHead>税前盈亏</TableHead>
												<TableHead>当日计税组扣税</TableHead>
												<TableHead>税后盈亏</TableHead>
												<TableHead>税后累计净值</TableHead>
											</TableRow>
										</TableHeader>
										<TableBody>
											{mRow.days.map((d) => (
												<TableRow key={d.date} data-testid={`paper-account-day-${d.date}`}>
													<TableCell className={TABULAR_NUMS}>{d.date}</TableCell>
													<TableCell className={`${TABULAR_NUMS} ${pnlClass(d.pre_tax_pnl)}`}>
														{signedCny(d.pre_tax_pnl)}
													</TableCell>
													<TableCell className={TABULAR_NUMS}>¥{d.tax_deducted.toFixed(2)}</TableCell>
													<TableCell className={`${TABULAR_NUMS} ${pnlClass(d.after_tax_pnl)}`}>
														{signedCny(d.after_tax_pnl)}
													</TableCell>
													<TableCell className={TABULAR_NUMS}>¥{d.after_tax_equity.toFixed(2)}</TableCell>
												</TableRow>
											))}
										</TableBody>
									</Table>
								</div>
							</details>
						))}
					</div>
				)}
			</section>

			<section aria-labelledby="paper-account-markets">
				<h2 id="paper-account-markets" className="mb-2 text-sm font-medium">
					分玩法盈亏（已结算）
				</h2>
				<Table>
					<TableHeader>
						<TableRow>
							<TableHead>玩法</TableHead>
							<TableHead>已结算注数</TableHead>
							<TableHead>P&L</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{face.per_market.map((row) => (
							<TableRow key={row.market}>
								<TableCell>{row.market}</TableCell>
								<TableCell className={TABULAR_NUMS}>{String(row.bets_n)}</TableCell>
								<TableCell className={`${TABULAR_NUMS} ${pnlClass(row.profit)}`}>{signedCny(row.profit)}</TableCell>
							</TableRow>
						))}
					</TableBody>
				</Table>
				{face.tax_total > 0 ? (
					<p className="mt-2 text-xs text-muted-foreground" data-testid="paper-account-tax-note">
						税后口径：同人+同期+同游戏奖金归集（2024 年第 12 号公告：≤1 万免、超限全额 20%）， 本账已计税 ¥
						{face.tax_total.toFixed(2)}。
					</p>
				) : null}
			</section>
		</div>
	);
}

function StatCard({ label, value, className = "" }: { label: string; value: string; className?: string }) {
	return (
		<div className="rounded-lg border border-border bg-card p-3">
			<p className="text-xs text-muted-foreground">{label}</p>
			<p className={`mt-1 text-xl font-semibold ${TABULAR_NUMS} ${className}`}>{value}</p>
		</div>
	);
}
