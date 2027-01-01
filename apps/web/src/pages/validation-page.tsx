import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useMemo, useState } from "react";
import type { StrategyPromoteInput } from "../api/types";
import { PageFrame } from "../components/app-shell";
import { ChartErrorBoundary } from "../components/charts/chart-error-boundary";
import { useECharts, useThemeSnapshot } from "../components/charts/use-echarts";
import { PolymarketMarkoutLabPanel } from "../components/data/polymarket-markout-lab-panel";
import { type StrategyStage, StrategyStateMachine } from "../components/data/strategy-state-machine";
import { EmptyState } from "../components/empty-state";
import { GlossaryTerm } from "../components/glossary-term";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { paperAccountQueryOptions } from "../features/betting";
import { polymarketShadowQueryOptions } from "../features/desk";
import {
	asNumber,
	backtestRunsQueryOptions,
	bestForwardSkill,
	type ConditionProgress,
	clvMetricRows,
	formatSigned,
	forwardMetricRows,
	KernelHealthPanel,
	polymarketMarkoutLabQueryOptions,
	pricingKernelHealthQueryOptions,
	promoteStrategyVersion,
	StrategyLifecycleComparisonTable,
	ValidationDrilldown,
	validationProgressQueryOptions,
	validationVerdict,
	verdictText,
	type YieldPoint,
	yieldCurveOption,
} from "../features/lab";
import { resolveChartPalette } from "../lib/oklch";
import { validationProgressKey } from "../lib/query-keys";
import { errorText, TABULAR_NUMS } from "../lib/ui";

export { bestForwardSkill, clvMetricRows, forwardMetricRows, validationVerdict, verdictText, yieldCurveOption };

function YieldChart({ points }: { points: YieldPoint[] }) {
	const theme = useThemeSnapshot();
	const option = useMemo(() => {
		const palette = resolveChartPalette(theme);
		return yieldCurveOption(points, palette.primary, palette.secondary, palette.muted);
	}, [points, theme]);
	const ref = useECharts(option);
	return (
		<div
			ref={ref}
			data-testid="yield-curve"
			role="img"
			aria-label="前瞻收益曲线：累计与滚动 100 注双线，虚线为 0 基准通过线"
			className="h-64 w-full"
		/>
	);
}

const CONDITION_HINTS: Record<string, ReactNode> = {
	clv_beat: (
		<>
			判读：beat rate ≥60% 且唯一注 ≥200 才算达成；分母是去重后的唯一注，腿数不凑。口径见{" "}
			<GlossaryTerm id="clv">CLV</GlossaryTerm> 词条。
		</>
	),
	market_skill: (
		<>
			判读：skill ≥0 是唯一通过线；只认前瞻口径（开球前 Forecast × 市场基准），回测 skill 不算此条。见{" "}
			<GlossaryTerm id="skill">skill</GlossaryTerm> 词条。
		</>
	),
	review_errors: <>判读：无复核记录 = 未评估（不做真空通过）；系统性错误的认定随复核线上线。</>,
	full_season: <>整赛季窗口覆盖独立验收，不计入三条件；缺真实整赛季证据前恒未完成。</>,
};

function ConditionCard({ condition }: { condition: ConditionProgress }) {
	return (
		<div
			className="rounded-lg border border-border bg-card p-4"
			data-testid="condition-row"
			data-condition-key={condition.key}
		>
			<div className="flex items-start justify-between gap-2">
				<p className="text-sm font-medium">{condition.label}</p>
				<span
					data-testid="condition-status"
					className={`shrink-0 rounded-full px-2 py-0.5 text-xs ${
						condition.achieved ? "bg-success/10 text-foreground" : "bg-muted text-foreground"
					}`}
				>
					{condition.achieved ? "达成" : "进行中"}
				</span>
			</div>
			<p className={`mt-2 text-xs ${TABULAR_NUMS}`}>当前 {condition.current}</p>
			<p className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>目标 {condition.target}</p>
			{CONDITION_HINTS[condition.key] ? (
				<p className="mt-2 text-xs text-muted-foreground">{CONDITION_HINTS[condition.key]}</p>
			) : null}
		</div>
	);
}

function CompareCard({
	label,
	value,
	hint,
	tone,
}: {
	label: string;
	value: string;
	hint: string;
	tone?: "neutral" | "positive" | "negative";
}) {
	const toneClass = tone === "positive" ? "text-profit" : tone === "negative" ? "text-loss" : "text-foreground";
	return (
		<div className="rounded-lg border border-border bg-card p-4">
			<p className="text-xs text-muted-foreground">{label}</p>
			<p data-testid={`metric-${label}`} className={`mt-1 text-xl font-semibold ${TABULAR_NUMS} ${toneClass}`}>
				{value}
			</p>
			<p className="mt-2 text-xs text-muted-foreground">{hint}</p>
		</div>
	);
}

function signedTone(value: number | null | undefined): "neutral" | "positive" | "negative" {
	if (value === null || value === undefined || value === 0) return "neutral";
	return value > 0 ? "positive" : "negative";
}

const VALID_STAGES: readonly StrategyStage[] = [
	"registered",
	"shadow",
	"probe",
	"candidate",
	"live-paper",
	"live-real",
];

function coerceStrategyStage(raw: string | undefined, fallbackMode: string): StrategyStage {
	if (raw && (VALID_STAGES as readonly string[]).includes(raw)) return raw as StrategyStage;
	return fallbackMode === "live" ? "live-real" : "live-paper";
}

const NEXT_STAGE_MAP: Record<string, StrategyPromoteInput["to_state"] | null> = {
	demoted: "registered",
	registered: "shadow",
	shadow: "probe",
	probe: "candidate",
	candidate: "live-paper",
	"live-paper": "live-real",
	"live-real": null,
	retired: null,
};

export function ValidationPage({ embedded = false }: { embedded?: boolean } = {}) {
	const queryClient = useQueryClient();
	const kernelHealth = useQuery(pricingKernelHealthQueryOptions());
	const progress = useQuery(validationProgressQueryOptions());
	const runs = useQuery(backtestRunsQueryOptions());
	const paperAccount = useQuery(paperAccountQueryOptions());
	const polymarketShadow = useQuery(polymarketShadowQueryOptions());
	const polymarketMarkoutLab = useQuery(polymarketMarkoutLabQueryOptions());

	const [showPromoteForm, setShowPromoteForm] = useState(false);
	const [selectedVersionId, setSelectedVersionId] = useState<number | null>(null);
	const [promoteActor, setPromoteActor] = useState("operator");
	const [promoteReason, setPromoteReason] = useState("");
	const [promoteFeedback, setPromoteFeedback] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

	const promoteMutation = useMutation({
		mutationFn: promoteStrategyVersion,
		onSuccess: (res) => {
			setPromoteFeedback({
				kind: "ok",
				text: `已写入 append-only 晋升审计：${res.label} (${res.from_state} → ${res.to_state} · ${res.actor})`,
			});
			setPromoteReason("");
			setShowPromoteForm(false);
			void queryClient.invalidateQueries({ queryKey: validationProgressKey });
		},
		onError: (err) => setPromoteFeedback({ kind: "error", text: `审签晋升被阻断：${errorText(err)}` }),
	});

	const data = progress.data ?? null;
	const verdict = data ? validationVerdict(data.conditions) : null;
	const pmMarkets = polymarketShadow.data ?? [];
	const exposuresN = data?.independent_exposures_n ?? paperAccount.data?.independent_exposures_n ?? 0;
	const strategies = data?.strategies ?? [];
	const activeStage = coerceStrategyStage(data?.active_stage, data?.yield_curve_mode ?? "paper");
	const promotableStrategies = strategies.filter((s) => NEXT_STAGE_MAP[s.state] != null);
	const activePromoteStrategy =
		promotableStrategies.find((s) => s.version_id === selectedVersionId) ?? promotableStrategies[0] ?? null;
	const curve = data?.yield_curve ?? [];
	const latestRun = data?.latest_run ?? runs.data?.[0] ?? null;
	const metrics = latestRun?.overall_metrics ?? null;
	const backtestSkill = metrics ? asNumber(metrics["skill_rps"]) : null;
	const clvRows = data ? clvMetricRows(data.clv) : [];
	const forwardRows = data ? forwardMetricRows(data.forward) : [];
	const bestForward = data ? bestForwardSkill(data.forward) : null;
	const backtestRuns = runs.data ?? [];

	return (
		<PageFrame title="验证" embedded={embedded}>
			<div className="pb-4">
				<header className="mb-5 space-y-1">
					<p className="text-sm text-muted-foreground">
						纸面转真金前三条件验证：只认前瞻 skill，回测口径不算通过线；达成与否由服务端判定，本页只做呈现。
					</p>
					{verdict ? (
						<p data-testid="validation-verdict" className="text-base font-semibold">
							{verdictText(verdict)}
						</p>
					) : null}
				</header>

				<KernelHealthPanel
					health={kernelHealth.data}
					isPending={kernelHealth.isPending}
					isError={kernelHealth.isError}
				/>

				{progress.isPending ? (
					<div className="space-y-4" data-testid="validation-loading">
						<span className="sr-only">加载验证进度…</span>
						<div className="h-8 w-2/3 animate-pulse rounded-lg bg-muted" />
						<div className="h-28 animate-pulse rounded-lg bg-muted" />
						<div className="h-64 animate-pulse rounded-lg bg-muted" />
					</div>
				) : null}

				{progress.isError ? (
					<div data-testid="validation-error">
						<EmptyState
							variant="backend-unavailable"
							message="验证进度加载失败。"
							hint="请检查本地工作台服务连接后点击重试。"
							action={{
								label: "重试",
								onClick: () => {
									void progress.refetch();
									void runs.refetch();
								},
							}}
						/>
					</div>
				) : null}

				{data && verdict ? (
					<>
						<div className="mb-6">
							<StrategyStateMachine
								currentStage={activeStage}
								independentExposuresN={exposuresN}
								conditionsMet={verdict.achieved}
								conditionsTotal={verdict.total}
								breakers={data.breakers && data.breakers.length > 0 ? data.breakers : undefined}
								onRequestPromote={() => {
									setPromoteFeedback(null);
									setShowPromoteForm((prev) => !prev);
								}}
							/>
							{promoteFeedback ? (
								<p
									role={promoteFeedback.kind === "error" ? "alert" : "status"}
									data-testid="promote-feedback"
									className={
										promoteFeedback.kind === "error"
											? "mt-2 rounded-md border border-destructive/40 bg-card px-3 py-2 text-xs text-destructive"
											: "mt-2 rounded-md border border-info/40 bg-card px-3 py-2 text-xs text-info"
									}
								>
									{promoteFeedback.text}
								</p>
							) : null}
							{showPromoteForm ? (
								<form
									data-testid="strategy-promote-dialog"
									className="mt-3 space-y-3 rounded-lg border border-border bg-surface-2 p-4 text-xs"
									onSubmit={(event) => {
										event.preventDefault();
										if (!activePromoteStrategy) return;
										const nextStage = NEXT_STAGE_MAP[activePromoteStrategy.state];
										if (!nextStage) return;
										const cleanReason = promoteReason.trim();
										if (cleanReason.length < 3) {
											setPromoteFeedback({ kind: "error", text: "请填写至少 3 个字的审签理由。" });
											return;
										}
										promoteMutation.mutate({
											version_id: activePromoteStrategy.version_id,
											to_state: nextStage,
											reason: cleanReason,
											actor_name: promoteActor.trim() || "operator",
										});
									}}
								>
									<div className="flex flex-wrap items-center justify-between gap-2">
										<p className="font-medium text-foreground">
											人工审签晋升确认（写入 append-only 转移账，永不自动晋升）
										</p>
										<Button type="button" size="sm" variant="ghost" onClick={() => setShowPromoteForm(false)}>
											取消
										</Button>
									</div>
									{activePromoteStrategy ? (
										<div className="grid gap-3 md:grid-cols-3">
											<label className="space-y-1">
												<span className="text-muted-foreground">目标策略版本</span>
												<select
													data-testid="promote-version-select"
													value={activePromoteStrategy.version_id}
													onChange={(e) => setSelectedVersionId(Number(e.target.value))}
													className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-xs text-foreground"
												>
													{promotableStrategies.map((s) => (
														<option key={s.version_id} value={s.version_id}>
															{s.label} ({s.state} → {NEXT_STAGE_MAP[s.state]})
														</option>
													))}
												</select>
											</label>
											<label className="space-y-1">
												<span className="text-muted-foreground">审签人</span>
												<input
													type="text"
													data-testid="promote-actor-input"
													value={promoteActor}
													onChange={(e) => setPromoteActor(e.target.value)}
													className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-xs text-foreground"
												/>
											</label>
											<label className="space-y-1">
												<span className="text-muted-foreground">审签理由（必填）</span>
												<input
													type="text"
													data-testid="promote-reason-input"
													value={promoteReason}
													onChange={(e) => setPromoteReason(e.target.value)}
													placeholder="例：前瞻三条件达成且零熔断，审签晋升一级"
													className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-xs text-foreground"
												/>
											</label>
										</div>
									) : (
										<p className="text-muted-foreground">当前无处于可晋升梯级的注册策略版本。</p>
									)}
									<div className="flex justify-end">
										<Button
											type="submit"
											size="sm"
											data-testid="promote-confirm-btn"
											disabled={!activePromoteStrategy || promoteMutation.isPending}
										>
											{promoteMutation.isPending ? "审签写入中…" : "确认写入晋升审计账"}
										</Button>
									</div>
								</form>
							) : null}
							<StrategyLifecycleComparisonTable strategies={strategies} />
						</div>

						<section aria-labelledby="validation-conditions-heading" className="mb-8">
							<h2 id="validation-conditions-heading" className="mb-3 text-sm font-medium">
								三条件进度
								<span className="ml-2 text-xs font-normal text-muted-foreground">
									达成/进行中以服务端判定为准 · 整赛季覆盖独立验收不计入
								</span>
							</h2>
							<div className="grid gap-3 md:grid-cols-3">
								{data.conditions
									.filter((condition) => condition.key !== "full_season")
									.map((condition) => (
										<ConditionCard key={condition.key} condition={condition} />
									))}
							</div>
							{verdict.fullSeason ? (
								<div
									className="mt-3 rounded-lg border border-dashed border-border bg-card p-4"
									data-testid="full-season-card"
								>
									<div className="flex items-start justify-between gap-2">
										<p className="text-sm font-medium">{verdict.fullSeason.label}</p>
										<Badge variant="outline" className="shrink-0 border-transparent bg-muted text-foreground">
											独立项 · 不计入三条件
										</Badge>
									</div>
									<p className={`mt-2 text-xs ${TABULAR_NUMS}`}>当前 {verdict.fullSeason.current}</p>
									<p className={`mt-2 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
										目标 {verdict.fullSeason.target}
									</p>
									{CONDITION_HINTS["full_season"] ? (
										<p className="mt-2 text-xs text-muted-foreground">{CONDITION_HINTS["full_season"]}</p>
									) : null}
								</div>
							) : null}
						</section>

						<section aria-labelledby="validation-yield-heading" className="mb-8">
							<h2 id="validation-yield-heading" className="mb-3 text-sm font-medium">
								前瞻收益曲线（{data.yield_curve_mode === "live" ? "真金" : "纸面"}唯一注）
								<span className="ml-2 text-xs font-normal text-muted-foreground">
									滚动 100 注 / 累计双口径 · 虚线 0 基准 = 唯一通过线（≥0 才算跑赢）
								</span>
							</h2>
							<div className="rounded-lg border border-border bg-card p-4">
								{curve.length < 2 ? (
									<p data-testid="yield-empty" className="text-sm text-muted-foreground">
										已结算注不足 2，曲线待积累。
									</p>
								) : (
									<ChartErrorBoundary
										label="前瞻收益曲线"
										className="h-64 w-full"
										resetKeys={[data.yield_curve_mode, curve.length, curve[0]?.index, curve[curve.length - 1]?.index]}
									>
										<YieldChart points={curve} />
									</ChartErrorBoundary>
								)}
							</div>
						</section>

						<section aria-labelledby="validation-compare-heading" className="mb-8">
							<h2
								id="validation-compare-heading"
								data-testid="validation-compare-heading"
								className="mb-3 text-sm font-medium"
							>
								回测 vs 前瞻对比
								<span className="ml-2 text-xs font-normal text-muted-foreground">
									回测是诊断量：三条件只认前瞻 skill，回测口径不算通过线
								</span>
							</h2>
							<div className="grid gap-3 md:grid-cols-2">
								<CompareCard
									label="回测 skill"
									value={formatSigned(backtestSkill)}
									tone={signedTone(backtestSkill)}
									hint={
										metrics
											? `walk-forward 口径 · 模型 RPS ${formatSigned(asNumber(metrics["rps_model"]), 3)} vs 市场 ${formatSigned(
													asNumber(metrics["rps_market"]),
													3,
												)}（n=${asNumber(metrics["n"]) ?? "—"}）· DM p=${formatSigned(asNumber(metrics["dm_p"]), 3)}（探索性）`
											: "暂无已完成的回测 run。"
									}
								/>
								<CompareCard
									label="前瞻 skill（通过线口径）"
									value={
										bestForward?.skill != null
											? formatSigned(bestForward.skill)
											: bestForward?.allInsufficient
												? "样本不足"
												: "无前瞻样本"
									}
									tone={signedTone(bestForward?.skill)}
									hint={
										bestForward?.version
											? `最好分组 ${bestForward.version} · skill ≥0 是唯一通过线（样本 ≥30 场才算数）`
											: "开球前 Forecast × 市场基准，与回测分开看；≥0 才是唯一通过线。"
									}
								/>
							</div>
						</section>

						<ValidationDrilldown
							data={data}
							clvRows={clvRows}
							forwardRows={forwardRows}
							runsError={runs.isError}
							backtestRuns={backtestRuns}
						/>

						<section aria-labelledby="lab-polymarket-heading" data-testid="lab-polymarket-summary" className="mt-6">
							<h3 id="lab-polymarket-heading" className="mb-2 text-sm font-medium">
								Polymarket 跨场域时滞与滑点实证总表（只读）
							</h3>
							{polymarketShadow.isError ? (
								<p className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
									Polymarket 影子数据加载失败，请稍后重试。
								</p>
							) : polymarketShadow.isPending ? (
								<p className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground">
									正在加载 Polymarket 影子样本…
								</p>
							) : pmMarkets.length === 0 ? (
								<p className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground">
									积累中：尚无已录制 Polymarket 影子样本（待后台零密钥只读录制器落盘）。
								</p>
							) : (
								<Table>
									<TableHeader>
										<TableRow>
											<TableHead>合约</TableHead>
											<TableHead>语义</TableHead>
											<TableHead>500 USDC VWAP</TableHead>
											<TableHead>滑点</TableHead>
											<TableHead>跟调时滞</TableHead>
											<TableHead>扣费净边际</TableHead>
										</TableRow>
									</TableHeader>
									<TableBody>
										{pmMarkets.map((m) => {
											const q500 = (m.vwap_ladder ?? []).find((q) => Math.abs(q.notional_usdc - 500) < 0.01);
											const comparable = m.contract_semantics === "90m_3way" && m.comparable_to_90m_had;
											return (
												<TableRow key={m.market_id}>
													<TableCell>{m.title}</TableCell>
													<TableCell>{m.contract_semantics}</TableCell>
													<TableCell className={TABULAR_NUMS}>
														{q500?.vwap_price != null ? q500.vwap_price.toFixed(4) : "—"}
													</TableCell>
													<TableCell className={TABULAR_NUMS}>
														{q500?.slippage_vs_top != null ? q500.slippage_vs_top.toFixed(4) : "—"}
													</TableCell>
													<TableCell className={TABULAR_NUMS}>
														{m.lag_seconds != null ? `${m.lag_seconds.toFixed(1)}s` : "—"}
													</TableCell>
													<TableCell className={TABULAR_NUMS}>
														{comparable
															? q500?.net_edge != null
																? `${(q500.net_edge * 100).toFixed(2)}pp`
																: "—"
															: "—（语义隔离）"}
													</TableCell>
												</TableRow>
											);
										})}
									</TableBody>
								</Table>
							)}
						</section>

						<div className="mt-6">
							<PolymarketMarkoutLabPanel
								report={polymarketMarkoutLab.data}
								isPending={polymarketMarkoutLab.isPending}
								isError={polymarketMarkoutLab.isError}
							/>
						</div>
					</>
				) : null}
			</div>
		</PageFrame>
	);
}
