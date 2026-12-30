import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
	type BankrollEvent,
	type CostEntry,
	type CostEntryCreateInput,
	createCostEntry,
	createDeposit,
	createWithdrawal,
	type DepositCreated,
	type DepositInput,
	fetchBankroll,
	fetchCostSummary,
	type WithdrawalInput,
} from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { ChartErrorBoundary } from "../components/charts/chart-error-boundary";
import type { EChartsOption } from "../components/charts/echarts";
import { PortfolioAttributionChart } from "../components/charts/portfolio-attribution-chart";
import { computeFourStepAttribution, type EquityCurvePoint } from "../components/charts/portfolio-attribution-option";
import { useECharts, useThemeSnapshot } from "../components/charts/use-echarts";
import { EmptyState } from "../components/empty-state";
import { Button } from "../components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { resolveChartPalette } from "../lib/oklch";
import { bankrollKey, costsKey } from "../lib/query-keys";
import {
	beijingBusinessDate,
	errorText,
	parseShanghaiDateTimeLocal,
	pnlClass,
	shortTime,
	signedCny,
	TABULAR_NUMS,
} from "../lib/ui";

/**
 * 票 20：资金页重设计落地（票 09 定稿 = 唯一事实源）。
 *
 * 形态 = 余额大数字 + 近 30 天余额迷你曲线（ECharts；无流水不出图）+
 * 流水 compact 表 + 成本摘要（¥ 与 credits 分列、"未记录成本标缺失"警示保留）+
 * 空态入金引导（`POST /api/v1/bankroll/deposits`，票 10 定稿的唯一 contract 增量）。
 *
 * 口径红线（票 09/20 不变量）：
 * - Bankroll 只受真金（live）模式影响；纸面收益是模拟收益，不进入本页主呈现。
 * - 纸面锁定不产生资金流水（e2e:loop 断言依赖）。
 * - 成本摘要只统计已记账成本：未记录的成本标缺失，不视为总成本已覆盖。
 */

const KIND_LABELS: Record<string, string> = {
	deposit: "入金",
	withdraw: "出金",
	bet_stake: "投注",
	bet_payout: "兑付",
	cost: "成本",
};

const CATEGORY_LABELS: Record<string, string> = {
	odds_api_credit: "The Odds API credits",
	llm_api: "LLM 调用",
	data_subscription: "数据订阅",
	other: "其他成本",
};

// ---- 纯函数：余额曲线（use-echarts 测试约定：数据 → option 映射直接断言） ----

export type BalancePoint = { date: string; balance: number };

const THIRTY_DAYS_MS = 30 * 86_400_000;

/**
 * 近 30 天余额点（时间正序）。events 后端新→旧，这里统一按时间排序；
 * 窗口外/不可解析的时间剔除，不用冒充的数据凑点。
 */
export function balancePoints(events: readonly BankrollEvent[], now: Date = new Date()): BalancePoint[] {
	const cutoff = now.getTime() - THIRTY_DAYS_MS;
	return events
		.filter((event) => {
			const at = new Date(event.occurred_at).getTime();
			return !Number.isNaN(at) && at >= cutoff && at <= now.getTime() + 60_000;
		})
		.map((event) => ({ date: event.occurred_at, balance: event.balance_after }))
		.sort((a, b) => new Date(a.date).getTime() - new Date(b.date).getTime());
}

/** 余额点 → option 纯映射：单线迷你趋势（面积弱化），x 轴 MM-DD。 */
export function balanceCurveOption(points: BalancePoint[], lineColor: string, axisColor: string): EChartsOption {
	return {
		grid: { left: 8, right: 16, top: 12, bottom: 8, containLabel: true },
		tooltip: { trigger: "axis" },
		xAxis: {
			type: "category",
			// x 轴取北京业务日（UTC 切片会把北京 0-8 点事件落前一天）
			data: points.map((point) => beijingBusinessDate(new Date(point.date).getTime()).slice(5, 10)),
			axisLine: { lineStyle: { color: axisColor } },
			axisTick: { show: false },
			axisLabel: { color: axisColor, fontSize: 11 },
		},
		yAxis: {
			type: "value",
			scale: true,
			axisLabel: { color: axisColor, fontSize: 11, formatter: (value: number) => `¥${Math.round(value)}` },
			splitLine: { lineStyle: { color: axisColor, opacity: 0.3 } },
		},
		series: [
			{
				name: "余额",
				type: "line",
				data: points.map((point) => point.balance),
				symbol: "circle",
				symbolSize: 5,
				lineStyle: { color: lineColor, width: 2 },
				itemStyle: { color: lineColor },
				areaStyle: { opacity: 0.08 },
			},
		],
	};
}

/**
 * 余额迷你曲线独立子组件（票 17/19 同模式）：useECharts 的 init effect 只在挂载时
 * 跑一次（deps=[]），容器必须随组件一起挂载——点数 ≥2 才挂，否则 init 拿不到容器。
 */
function BalanceChart({ points }: { points: BalancePoint[] }) {
	// 票 05 E17：option 引用稳定；W0-3 Bug 5：订阅主题切换实时重读 CSS token
	const theme = useThemeSnapshot();
	const option = useMemo(() => {
		const palette = resolveChartPalette(theme);
		return balanceCurveOption(points, palette.primary, palette.muted);
	}, [points, theme]);
	const ref = useECharts(option);
	return (
		<div ref={ref} data-testid="balance-curve" role="img" aria-label="近 30 天余额迷你曲线" className="h-32 w-full" />
	);
}

// ---- 纯函数：流水语义色（票 09 定稿：投注/兑付与盈亏色一致，入金/出金中性） ----

/** 红涨绿跌（票 02 钱层）：只有投注/兑付按盈亏着色，出入金是资金调度不改盈亏语义。 */
export function amountTone(kind: string, amount: number): "profit" | "loss" | "neutral" {
	if (kind === "bet_stake" || kind === "bet_payout") {
		if (amount > 0) return "profit";
		if (amount < 0) return "loss";
	}
	return "neutral";
}

const TONE_CLASS: Record<"profit" | "loss" | "neutral", string> = {
	profit: "text-profit",
	loss: "text-loss",
	neutral: "text-foreground",
};

// ---- 入金表单（空态引导与次级入口共用；金额必填 >0，日期/备注可选） ----

type DepositFormProps = {
	onSuccess: (result: DepositCreated) => void;
	onCancel: () => void;
};

function DepositForm({ onSuccess, onCancel }: DepositFormProps) {
	const [amount, setAmount] = useState("");
	const [occurredAt, setOccurredAt] = useState("");
	const [note, setNote] = useState("");
	const [problem, setProblem] = useState<string | null>(null);
	const queryClient = useQueryClient();

	const deposit = useMutation({
		mutationFn: (input: DepositInput) => createDeposit(input),
		onSuccess: (result) => {
			void queryClient.invalidateQueries({ queryKey: bankrollKey });
			onSuccess(result);
		},
		onError: (error) => setProblem(`入金失败：${errorText(error)}`),
	});

	function submit() {
		const amountValue = Number(amount);
		if (amount.trim() === "" || Number.isNaN(amountValue) || amountValue <= 0) {
			setProblem("金额必须大于 0。");
			return;
		}
		setProblem(null);
		const rawDate = occurredAt.trim();
		const parsed = parseShanghaiDateTimeLocal(rawDate);
		deposit.mutate({
			amount_cny: amountValue,
			occurred_at: parsed ? parsed.toISOString() : null,
			note: note.trim() === "" ? null : note.trim(),
		});
	}

	return (
		<form
			data-testid="deposit-form"
			className="mt-4 rounded-lg border border-border bg-card p-4"
			onSubmit={(event) => {
				event.preventDefault();
				submit();
			}}
		>
			<p className="text-sm font-medium">记录一笔入金</p>
			<p className="mt-1 text-xs text-muted-foreground">
				入金是 live 资金的起点：金额必填（&gt;0），时间缺省记为现在，备注可选。
			</p>
			<div className="mt-3 flex flex-wrap items-end gap-3">
				<div>
					<label htmlFor="deposit-amount" className="block text-xs text-muted-foreground">
						金额（¥）
					</label>
					<input
						id="deposit-amount"
						data-testid="deposit-amount"
						type="number"
						step="0.01"
						value={amount}
						onChange={(event) => setAmount(event.target.value)}
						className={`w-32 rounded-md border border-input bg-background px-2 py-1.5 text-sm ${TABULAR_NUMS}`}
					/>
				</div>
				<div>
					<label htmlFor="deposit-date" className="block text-xs text-muted-foreground">
						发生时间（留空 = 现在）
					</label>
					<input
						id="deposit-date"
						data-testid="deposit-date"
						type="datetime-local"
						value={occurredAt}
						onChange={(event) => setOccurredAt(event.target.value)}
						className="w-56 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
					/>
				</div>
				<div>
					<label htmlFor="deposit-note" className="block text-xs text-muted-foreground">
						备注
					</label>
					<input
						id="deposit-note"
						data-testid="deposit-note"
						type="text"
						value={note}
						onChange={(event) => setNote(event.target.value)}
						className="w-44 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
					/>
				</div>
				<Button type="submit" size="sm" disabled={deposit.isPending} data-testid="deposit-submit">
					{deposit.isPending ? "提交中…" : "提交入金"}
				</Button>
				<Button type="button" variant="ghost" size="sm" onClick={onCancel} data-testid="deposit-cancel">
					取消
				</Button>
			</div>
			{problem ? (
				<p data-testid="deposit-problem" className="mt-2 text-xs text-loss" role="alert">
					{problem}
				</p>
			) : null}
		</form>
	);
}

function WithdrawForm({
	maxBalance,
	onSuccess,
	onCancel,
}: {
	maxBalance: number;
	onSuccess: (result: DepositCreated) => void;
	onCancel: () => void;
}) {
	const [amount, setAmount] = useState("");
	const [occurredAt, setOccurredAt] = useState("");
	const [note, setNote] = useState("");
	const [problem, setProblem] = useState<string | null>(null);
	const queryClient = useQueryClient();

	const withdraw = useMutation({
		mutationFn: (input: WithdrawalInput) => createWithdrawal(input),
		onSuccess: (result) => {
			void queryClient.invalidateQueries({ queryKey: bankrollKey });
			onSuccess(result);
		},
		onError: (error) => setProblem(`出金失败：${errorText(error)}`),
	});

	function submit() {
		const amountValue = Number(amount);
		if (amount.trim() === "" || Number.isNaN(amountValue) || amountValue <= 0) {
			setProblem("出金金额必须大于 0。");
			return;
		}
		setProblem(null);
		const rawDate = occurredAt.trim();
		const parsed = parseShanghaiDateTimeLocal(rawDate);
		withdraw.mutate({
			amount_cny: amountValue,
			occurred_at: parsed ? parsed.toISOString() : null,
			note: note.trim() === "" ? null : note.trim(),
		});
	}

	return (
		<form
			data-testid="withdraw-form"
			className="mt-4 rounded-lg border border-border bg-card p-4"
			onSubmit={(event) => {
				event.preventDefault();
				submit();
			}}
		>
			<p className="text-sm font-medium">记录一笔出金</p>
			<p className="mt-1 text-xs text-muted-foreground">
				出金仅调减真金可用余额（当前最多 ¥{maxBalance.toFixed(2)}），绝不改变交易净盈亏与最大回撤。
			</p>
			<div className="mt-3 flex flex-wrap items-end gap-3">
				<div>
					<label htmlFor="withdraw-amount" className="block text-xs text-muted-foreground">
						出金金额（¥）
					</label>
					<input
						id="withdraw-amount"
						data-testid="withdraw-amount"
						type="number"
						step="0.01"
						value={amount}
						onChange={(event) => setAmount(event.target.value)}
						className={`w-32 rounded-md border border-input bg-background px-2 py-1.5 text-sm ${TABULAR_NUMS}`}
					/>
				</div>
				<div>
					<label htmlFor="withdraw-date" className="block text-xs text-muted-foreground">
						发生时间（留空 = 现在）
					</label>
					<input
						id="withdraw-date"
						data-testid="withdraw-date"
						type="datetime-local"
						value={occurredAt}
						onChange={(event) => setOccurredAt(event.target.value)}
						className="w-56 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
					/>
				</div>
				<div>
					<label htmlFor="withdraw-note" className="block text-xs text-muted-foreground">
						备注
					</label>
					<input
						id="withdraw-note"
						data-testid="withdraw-note"
						type="text"
						value={note}
						onChange={(event) => setNote(event.target.value)}
						className="w-44 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
					/>
				</div>
				<Button type="submit" size="sm" disabled={withdraw.isPending} data-testid="withdraw-submit">
					{withdraw.isPending ? "提交中…" : "提交出金"}
				</Button>
				<Button type="button" variant="ghost" size="sm" onClick={onCancel} data-testid="withdraw-cancel">
					取消
				</Button>
			</div>
			{problem ? (
				<p data-testid="withdraw-problem" className="mt-2 text-xs text-loss" role="alert">
					{problem}
				</p>
			) : null}
		</form>
	);
}

function CostEntryForm({ onSuccess, onCancel }: { onSuccess: (entry: CostEntry) => void; onCancel: () => void }) {
	const [category, setCategory] = useState<CostEntryCreateInput["category"]>("data_subscription");
	const [amountCny, setAmountCny] = useState("");
	const [units, setUnits] = useState("");
	const [note, setNote] = useState("");
	const [problem, setProblem] = useState<string | null>(null);
	const queryClient = useQueryClient();

	const createCost = useMutation({
		mutationFn: (input: CostEntryCreateInput) => createCostEntry(input),
		onSuccess: (entry) => {
			void queryClient.invalidateQueries({ queryKey: costsKey });
			onSuccess(entry);
		},
		onError: (error) => setProblem(`成本记录失败：${errorText(error)}`),
	});

	function submit() {
		const cnyVal = amountCny.trim() === "" ? 0 : Number(amountCny);
		const unitsVal = units.trim() === "" ? 0 : Number(units);
		if (
			Number.isNaN(cnyVal) ||
			cnyVal < 0 ||
			Number.isNaN(unitsVal) ||
			unitsVal < 0 ||
			(cnyVal <= 0 && unitsVal <= 0)
		) {
			setProblem("金额（¥）与 API credits 至少填写一项大于 0 的数值。");
			return;
		}
		setProblem(null);
		createCost.mutate({
			category,
			amount_cny: cnyVal,
			units: unitsVal,
			note: note.trim() === "" ? null : note.trim(),
		});
	}

	return (
		<form
			data-testid="cost-form"
			className="mt-3 rounded-lg border border-border bg-surface-1 p-3"
			onSubmit={(e) => {
				e.preventDefault();
				submit();
			}}
		>
			<p className="text-xs font-medium text-foreground">
				新增独立期间成本（CostLedger · 物理隔离于投注盈亏与 Bankroll）
			</p>
			<div className="mt-2.5 flex flex-wrap items-end gap-3 text-xs">
				<label className="flex flex-col gap-1">
					<span className="text-muted-foreground">成本类别</span>
					<select
						data-testid="cost-category"
						value={category}
						onChange={(e) => setCategory(e.target.value as CostEntryCreateInput["category"])}
						className="rounded-md border border-input bg-background px-2 py-1.5 text-xs"
					>
						<option value="data_subscription">数据订阅</option>
						<option value="llm_api">LLM 调用</option>
						<option value="odds_api_credit">The Odds API credits</option>
						<option value="other">其他成本</option>
					</select>
				</label>
				<label className="flex flex-col gap-1">
					<span className="text-muted-foreground">金额（¥）</span>
					<input
						type="number"
						step="0.01"
						min="0"
						data-testid="cost-amount"
						value={amountCny}
						onChange={(e) => setAmountCny(e.target.value)}
						placeholder="0.00"
						className={`w-28 rounded-md border border-input bg-background px-2 py-1.5 text-xs ${TABULAR_NUMS}`}
					/>
				</label>
				<label className="flex flex-col gap-1">
					<span className="text-muted-foreground">units / credits</span>
					<input
						type="number"
						step="1"
						min="0"
						data-testid="cost-units"
						value={units}
						onChange={(e) => setUnits(e.target.value)}
						placeholder="0"
						className={`w-24 rounded-md border border-input bg-background px-2 py-1.5 text-xs ${TABULAR_NUMS}`}
					/>
				</label>
				<label className="flex flex-col gap-1">
					<span className="text-muted-foreground">备注</span>
					<input
						type="text"
						data-testid="cost-note"
						value={note}
						onChange={(e) => setNote(e.target.value)}
						placeholder="如：月度情报订阅"
						className="w-40 rounded-md border border-input bg-background px-2 py-1.5 text-xs"
					/>
				</label>
				<Button type="submit" size="sm" disabled={createCost.isPending} data-testid="cost-submit">
					{createCost.isPending ? "保存中…" : "保存成本"}
				</Button>
				<Button type="button" variant="ghost" size="sm" onClick={onCancel} data-testid="cost-cancel">
					取消
				</Button>
			</div>
			{problem ? (
				<p data-testid="cost-problem" className="mt-2 text-xs text-loss" role="alert">
					{problem}
				</p>
			) : null}
		</form>
	);
}

// ---- 页面 ----

export function BankrollPage({ embedded = false }: { embedded?: boolean } = {}) {
	const bankroll = useQuery({ queryKey: bankrollKey, queryFn: () => fetchBankroll() });
	const costs = useQuery({ queryKey: costsKey, queryFn: () => fetchCostSummary() });
	const [depositOpen, setDepositOpen] = useState(false);
	const [withdrawOpen, setWithdrawOpen] = useState(false);
	const [costOpen, setCostOpen] = useState(false);
	const [message, setMessage] = useState<string | null>(null);

	const data = bankroll.data ?? null;
	const events = data?.events ?? [];
	const points = useMemo(() => (data ? balancePoints(events) : []), [data, events]);
	const tradingNetPnl = data?.trading_net_pnl ?? 0;
	const tradingMaxDd = data?.trading_max_drawdown ?? 0;
	const tradingCurDd = data?.trading_current_drawdown ?? 0;
	const liveAttrRaw = data?.attribution;
	const liveAttribution = useMemo(
		() =>
			computeFourStepAttribution({
				theoreticalEv: liveAttrRaw?.theoretical_ev ?? 0,
				slippageDelta: liveAttrRaw?.slippage_delta ?? 0,
				clvAdjustment: liveAttrRaw?.clv_delta ?? 0,
				taxDeducted: liveAttrRaw?.tax_total ?? 0,
				realizedAfterTaxPnl: liveAttrRaw?.realized_net_pnl ?? 0,
			}),
		[liveAttrRaw],
	);
	const tradingCurvePoints = useMemo<EquityCurvePoint[]>(() => {
		const raw = data?.trading_curve ?? [];
		return raw.map((pt) => ({
			date: pt.date,
			preTaxValue: pt.value,
			afterTaxValue: pt.after_tax_value ?? pt.value,
		}));
	}, [data?.trading_curve]);

	function openDeposit() {
		setMessage(null);
		setWithdrawOpen(false);
		setDepositOpen(true);
	}

	function openWithdraw() {
		setMessage(null);
		setDepositOpen(false);
		setWithdrawOpen(true);
	}

	return (
		<PageFrame title="资金" embedded={embedded}>
			{/* 口径行（票 09/20 不变量逐字落呈）：纸面不进本页主呈现 */}
			<p data-testid="bankroll-caliber" className="mb-4 text-sm text-muted-foreground">
				Bankroll 只受真金（live）模式影响；纸面收益是模拟收益，不进入本页。纸面与真实流水相互隔离。
			</p>
			{message ? (
				<p data-testid="bankroll-message" className="mb-4 text-sm">
					{message}
				</p>
			) : null}

			{bankroll.isPending ? (
				<div className="space-y-4" data-testid="bankroll-loading">
					<span className="sr-only">加载资金状态…</span>
					<div className="h-12 w-48 animate-pulse rounded-lg bg-muted" />
					<div className="h-32 animate-pulse rounded-lg bg-muted" />
				</div>
			) : null}

			{bankroll.isError ? (
				<div data-testid="bankroll-error">
					<EmptyState
						variant="backend-unavailable"
						message="资金状态加载失败。"
						hint="请稍后重试，或前往系统运维页检查服务连接。"
						action={{ label: "重试", onClick: () => void bankroll.refetch() }}
					/>
				</div>
			) : null}

			{data ? (
				<>
					{/* 双指标物理分栏：账户总余额（含出入金） vs 纯交易净盈亏与回撤（剔除出入金，WC-07） */}
					<section aria-labelledby="bankroll-balance-heading" className="mb-8">
						<h2 id="bankroll-balance-heading" className="sr-only">
							当前余额与纯交易净值
						</h2>
						<div className="grid gap-4 md:grid-cols-2">
							<div className="rounded-lg border border-border bg-card p-4">
								<div className="flex flex-wrap items-end justify-between gap-3">
									<div>
										<p className="text-xs text-muted-foreground">账户总余额（含出入金）</p>
										<p data-testid="bankroll-balance" className={`mt-1 text-3xl font-semibold ${TABULAR_NUMS}`}>
											{data.balance === null ? "尚未入金" : `¥${data.balance.toFixed(2)}`}
										</p>
									</div>
									{data.balance !== null ? (
										<div className="flex items-center gap-2">
											{!depositOpen ? (
												<Button variant="outline" size="sm" onClick={openDeposit} data-testid="deposit-open">
													记录入金
												</Button>
											) : null}
											{!withdrawOpen && data.balance > 0 ? (
												<Button variant="outline" size="sm" onClick={openWithdraw} data-testid="withdraw-open">
													记录出金
												</Button>
											) : null}
										</div>
									) : null}
								</div>
							</div>

							<div className="rounded-lg border border-border bg-card p-4" data-testid="bankroll-trading-card">
								<p className="text-xs text-muted-foreground">累计交易净盈亏（剔除出入金与成本）</p>
								<p
									data-testid="bankroll-trading-pnl"
									className={`mt-1 text-3xl font-semibold ${TABULAR_NUMS} ${pnlClass(tradingNetPnl)}`}
								>
									{signedCny(tradingNetPnl)}
								</p>
								<p
									data-testid="bankroll-trading-drawdown"
									className={`mt-1.5 text-xs text-muted-foreground ${TABULAR_NUMS}`}
								>
									当前回撤 ¥{tradingCurDd.toFixed(2)} · 最大回撤 ¥{tradingMaxDd.toFixed(2)}
									（追加大额入金不稀释实盘回撤）
								</p>
							</div>
						</div>

						{points.length >= 2 ? (
							<div className="mt-4 rounded-lg border border-border bg-card p-4">
								<p className="mb-2 text-xs text-muted-foreground">近 30 天余额</p>
								<ChartErrorBoundary
									label="近 30 天余额曲线"
									className="h-32 w-full"
									resetKeys={[points.length, points[0]?.date, points[points.length - 1]?.date]}
								>
									<BalanceChart points={points} />
								</ChartErrorBoundary>
							</div>
						) : events.length > 0 ? (
							<p data-testid="balance-curve-empty" className="mt-3 text-xs text-muted-foreground">
								近 30 天流水不足 2 笔，余额趋势待积累。
							</p>
						) : null}
						{depositOpen ? (
							<DepositForm
								onSuccess={(result) => {
									setDepositOpen(false);
									setMessage(`已入金 ¥${result.event.amount_cny.toFixed(2)}，最新余额 ¥${result.balance.toFixed(2)}`);
								}}
								onCancel={() => setDepositOpen(false)}
							/>
						) : null}
						{withdrawOpen && data.balance !== null ? (
							<WithdrawForm
								maxBalance={data.balance}
								onSuccess={(result) => {
									setWithdrawOpen(false);
									setMessage(
										`已出金 ¥${Math.abs(result.event.amount_cny).toFixed(2)}，最新余额 ¥${result.balance.toFixed(2)}（交易净盈亏不变）`,
									);
								}}
								onCancel={() => setWithdrawOpen(false)}
							/>
						) : null}
					</section>

					{/* 真金实盘四步税后归因瀑布（WC-07 / Ex-A6） */}
					<section
						aria-labelledby="bankroll-attribution-heading"
						className="mb-8 space-y-2"
						data-testid="bankroll-attribution-section"
					>
						<h2 id="bankroll-attribution-heading" className="text-sm font-medium">
							真金四步税后归因瀑布（理论 EV → 实票滑点 → CLV 调整 → 税负损耗 → 税后已实现净利）
						</h2>
						<PortfolioAttributionChart
							attribution={liveAttribution}
							curvePoints={tradingCurvePoints}
							attributionNote={`真金已结算 ${liveAttrRaw?.settled_n ?? 0} 注 · 实票回执 ${liveAttrRaw?.receipts_n ?? 0} 张 · CLV 快照 ${liveAttrRaw?.clv_bets_n ?? 0} 注（严格剔除出入金与 CostLedger）`}
						/>
					</section>

					{/* 流水 compact 表 / 空态入金引导 */}
					{events.length === 0 ? (
						<div data-testid="bankroll-empty" className="mb-8">
							<EmptyState
								variant="no-data"
								message="还没有真金流水——入金是记账的起点。"
								hint="记录第一笔入金后，这里会出现余额、流水与趋势；纸面锁定不产生资金变动。"
								action={depositOpen ? undefined : { label: "记录第一笔入金", onClick: openDeposit }}
							/>
						</div>
					) : (
						<section aria-labelledby="bankroll-events-heading" className="mb-8">
							<h2 id="bankroll-events-heading" className="mb-3 text-sm font-medium">
								真金流水
								<span className="ml-2 text-xs font-normal text-muted-foreground">
									投注/兑付按盈亏着色；入金/出金是资金调度，中性呈现
								</span>
							</h2>
							<div className="overflow-x-auto rounded-lg border border-border">
								<Table data-density="compact">
									<TableHeader>
										<TableRow>
											<TableHead>时间</TableHead>
											<TableHead>类型</TableHead>
											<TableHead>金额（¥）</TableHead>
											<TableHead>余额（¥）</TableHead>
											<TableHead>备注</TableHead>
										</TableRow>
									</TableHeader>
									<TableBody>
										{events.map((event) => {
											const tone = amountTone(event.kind, event.amount_cny);
											return (
												<tr key={event.id} data-testid="bankroll-event">
													<td className={`${TABULAR_NUMS} text-muted-foreground`}>{shortTime(event.occurred_at)}</td>
													<td>{KIND_LABELS[event.kind] ?? event.kind}</td>
													<td className={`${TABULAR_NUMS} font-medium ${TONE_CLASS[tone]}`}>
														{event.amount_cny >= 0 ? "+" : ""}
														{event.amount_cny.toFixed(2)}
													</td>
													<td className={TABULAR_NUMS}>{event.balance_after.toFixed(2)}</td>
													<td className="text-muted-foreground">{event.note ?? "—"}</td>
												</tr>
											);
										})}
									</TableBody>
								</Table>
							</div>
						</section>
					)}
				</>
			) : null}

			{/* 期间成本摘要：¥ 与 credits 分列；独立 CostLedger，不混入投注盈亏 */}
			<section className="rounded-lg border border-border p-4" data-testid="cost-summary">
				<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
					<h2 className="text-sm font-semibold">期间成本摘要（CostLedger 独立账 · 金额与 credits 分列）</h2>
					{!costOpen ? (
						<Button variant="outline" size="sm" onClick={() => setCostOpen(true)} data-testid="cost-open">
							记录期间成本
						</Button>
					) : null}
				</div>
				<p className="mb-3 text-xs text-muted-foreground">
					仅统计已记账成本，不混入投注盈亏或真金 Bankroll 余额；未记录的成本标缺失，不视为总成本已覆盖。
				</p>
				{costOpen ? (
					<CostEntryForm
						onSuccess={(entry) => {
							setCostOpen(false);
							setMessage(
								`已记录独立成本（${CATEGORY_LABELS[entry.category] ?? entry.category} ¥${entry.amount_cny.toFixed(2)} / ${entry.units} units，不扣减 Bankroll）`,
							);
						}}
						onCancel={() => setCostOpen(false)}
					/>
				) : null}
				{costs.isError ? (
					<p data-testid="cost-error" className="text-sm text-muted-foreground">
						成本摘要不可用。
					</p>
				) : costs.data ? (
					<div className="flex flex-wrap gap-6 text-sm">
						<p data-testid="cost-total" className={TABULAR_NUMS}>
							已记账金额：<span className="font-medium">¥{costs.data.total_cny.toFixed(2)}</span>
						</p>
						<p data-testid="cost-credits" className={TABULAR_NUMS}>
							API credits：<span className="font-medium">{costs.data.credits_used}</span>
						</p>
					</div>
				) : null}
				{costs.data && costs.data.items.length > 0 ? (
					<Table data-density="compact" className="mt-3 w-full">
						<TableHeader>
							<TableRow>
								<TableHead>类别</TableHead>
								<TableHead>units/credits</TableHead>
								<TableHead>金额（¥）</TableHead>
								<TableHead>笔数</TableHead>
							</TableRow>
						</TableHeader>
						<TableBody>
							{costs.data.items.map((item) => (
								<TableRow key={item.category} data-testid="cost-item">
									<TableCell>{CATEGORY_LABELS[item.category] ?? item.category}</TableCell>
									<TableCell className={TABULAR_NUMS}>{item.units}</TableCell>
									<TableCell className={TABULAR_NUMS}>{item.amount_cny.toFixed(2)}</TableCell>
									<TableCell className={TABULAR_NUMS}>{item.entries}</TableCell>
								</TableRow>
							))}
						</TableBody>
					</Table>
				) : (
					<p data-testid="cost-missing" className="mt-3 text-sm text-muted-foreground">
						暂无已记账成本（未知成本不在此冒充已覆盖）。
					</p>
				)}
				{costs.data?.entries && costs.data.entries.length > 0 ? (
					<div className="mt-3 border-t border-border pt-3" data-testid="cost-entries-list">
						<p className="mb-1.5 text-xs font-medium text-muted-foreground">最近成本流水</p>
						<ul className="space-y-1 text-xs">
							{costs.data.entries.slice(0, 10).map((entry) => (
								<li
									key={entry.id}
									data-testid="cost-entry-row"
									className={`flex flex-wrap items-center justify-between gap-2 rounded bg-surface-1 px-2.5 py-1 ${TABULAR_NUMS}`}
								>
									<span>
										{CATEGORY_LABELS[entry.category] ?? entry.category}
										{entry.note ? ` · ${entry.note}` : ""}
									</span>
									<span className="text-muted-foreground">
										¥{entry.amount_cny.toFixed(2)} · {entry.units} units · {shortTime(entry.occurred_at)}
									</span>
								</li>
							))}
						</ul>
					</div>
				) : null}
			</section>
		</PageFrame>
	);
}
