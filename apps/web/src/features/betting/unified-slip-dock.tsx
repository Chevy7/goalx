import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Trash2, X } from "lucide-react";
import { useState } from "react";
import {
	createBet,
	evaluateTaxCliff,
	fetchBankroll,
	recommendPortfolioKelly,
	type TaxCliffEvaluation,
} from "../../api/goalx";
import {
	basketActions,
	basketStore,
	removeUnifiedLeg,
	requestIdForLegs,
	selectUnifiedLegs,
	useBasket,
} from "../../lib/basket-store";
import type { UnifiedLeg } from "../../lib/basket-types";
import { bankrollKey, invalidateBets, portfolioKellyKey, taxCliffKey } from "../../lib/query-keys";
import { errorText, TABULAR_NUMS } from "../../lib/ui";
import { TaxCliffMeter } from "./tax-cliff-meter";

const MARKET_BADGE: Record<UnifiedLeg["market"], string> = {
	had: "HAD",
	hhad: "HHAD",
	ttg: "TTG",
	crs: "CRS",
};

const SHANGHAI_DATE_FMT = new Intl.DateTimeFormat("en-CA", {
	timeZone: "Asia/Shanghai",
	year: "numeric",
	month: "2-digit",
	day: "2-digit",
});

function shanghaiBusinessDate(iso: string): string {
	const parsed = new Date(iso);
	if (Number.isNaN(parsed.getTime())) return iso.slice(0, 10) || "default";
	return SHANGHAI_DATE_FMT.format(parsed);
}

function hasDuplicateFixtures(legs: UnifiedLeg[]): boolean {
	return new Set(legs.map((leg) => leg.fixture_id)).size !== legs.length;
}

function maxParlayCap(legs: UnifiedLeg[]): number {
	if (legs.some((leg) => leg.market === "crs")) return 4;
	if (legs.some((leg) => leg.market === "ttg")) return 6;
	return 8;
}

function jointConservativeProb(legs: UnifiedLeg[], isParlay: boolean): number | null {
	if (legs.length === 0) return null;
	if (!isParlay) {
		return legs[0]?.probability ?? null;
	}
	let product = 1;
	for (const leg of legs) {
		if (leg.probability === null || leg.probability === undefined || leg.probability <= 0) {
			return null;
		}
		product *= leg.probability;
	}
	return product;
}

function formatApiDetail(error: unknown): string {
	if (error && typeof error === "object" && "detail" in error) {
		const detail = (error as { detail?: unknown }).detail;
		if (typeof detail === "string") return detail;
		if (detail && typeof detail === "object" && "message" in detail) {
			return String((detail as { message: unknown }).message);
		}
		if (Array.isArray(detail) && detail.length > 0) {
			const first = detail[0];
			if (first && typeof first === "object" && "msg" in first) {
				return String((first as { msg: unknown }).msg);
			}
		}
	}
	return errorText(error);
}

function worstZoneSeverity(zone: TaxCliffEvaluation["zone"]): number {
	if (zone === "dead_zone") return 2;
	if (zone === "above_cliff") return 1;
	return 0;
}

/**
 * 统一计税组选注坞（Ticket 11 / D-4 / UX-3）。
 *
 * 合并 HAD / HHAD / TTG / CRS 为单一持久化草稿篮，逐单元调用后端税阶评估
 * （Fail-Closed：评估中或异常时禁用提交），默认硬拦截 [¥10,000.01, ¥12,500.00] 死区。
 */
export function UnifiedSlipDock() {
	const basket = useBasket();
	const queryClient = useQueryClient();
	const legs = selectUnifiedLegs(basket);
	const [overrideAccepted, setOverrideAccepted] = useState(false);
	const [kellyRequested, setKellyRequested] = useState(false);
	const [notice, setNotice] = useState<string | null>(null);

	const multiLeg = legs.length >= 2;
	const duplicateFixture = multiLeg && hasDuplicateFixtures(legs);
	const parlayCap = maxParlayCap(legs);
	const overStrategyCap = multiLeg && basket.slipForm === "parlay" && legs.length > Math.min(2, parlayCap);
	const effectiveParlay = multiLeg && basket.slipForm === "parlay" && !duplicateFixture;

	const units: UnifiedLeg[][] = legs.length === 0 ? [] : effectiveParlay ? [legs] : legs.map((leg) => [leg]);

	const stakeNum = Number(basket.stake);
	const stakeValid = Number.isFinite(stakeNum) && stakeNum >= 2 && Number.isInteger(stakeNum) && stakeNum % 2 === 0;
	const stakeQueryVal = Number.isFinite(stakeNum) && stakeNum >= 0 && (stakeNum === 0 || stakeValid) ? stakeNum : null;

	// Evaluate EVERY unit (prevents Leg 2+ in singles mode from sneaking into the dead zone).
	const unitCliffQueries = useQueries({
		queries: units.map((unit) => {
			const unitOdds = unit.map((leg) => leg.odds);
			const unitProb = jointConservativeProb(unit, unit.length >= 2);
			return {
				queryKey: taxCliffKey({
					leg_odds: unitOdds,
					stake: stakeQueryVal ?? 0,
					same_group_existing_prize: 0,
					conservative_prob: unitProb,
				}),
				queryFn: () =>
					evaluateTaxCliff({
						leg_odds: unitOdds,
						stake: stakeQueryVal ?? 0,
						same_group_existing_prize: 0,
						conservative_prob: unitProb,
					}),
				enabled: stakeQueryVal !== null && unitOdds.length > 0 && unitOdds.every((o) => o > 1),
				staleTime: 10_000,
			};
		}),
	});

	// Pick worst-case unit for the visual TaxCliffMeter display.
	let displayUnitIdx = 0;
	let displaySeverity = -1;
	let displayOddsSum = -1;
	for (let i = 0; i < units.length; i += 1) {
		const data = unitCliffQueries[i]?.data;
		const oddsSum = units[i]?.reduce((acc, l) => acc * l.odds, 1) ?? 0;
		const severity = data ? worstZoneSeverity(data.zone) : -1;
		if (severity > displaySeverity || (severity === displaySeverity && oddsSum > displayOddsSum)) {
			displaySeverity = severity;
			displayOddsSum = oddsSum;
			displayUnitIdx = i;
		}
	}
	const displayUnit = units[displayUnitIdx] ?? [];
	const displayLegOdds = displayUnit.map((leg) => leg.odds);
	const displayConsProb = jointConservativeProb(displayUnit, displayUnit.length >= 2);

	const bankrollQuery = useQuery({
		queryKey: bankrollKey,
		queryFn: fetchBankroll,
		enabled: kellyRequested && legs.length > 0,
	});

	const kellyTickets = legs
		.filter(
			(leg) => leg.probability !== null && leg.probability !== undefined && leg.probability > 0 && leg.probability < 1,
		)
		.map((leg) => ({
			ticket_id: leg.request_id,
			tax_group: shanghaiBusinessDate(leg.kickoff_utc),
			correlation_group: `${leg.fixture_id}:${leg.market}:${leg.selection}`,
			leg_odds: [leg.odds],
			p_hat: leg.probability as number,
			sigma_p: leg.sigma_p ?? 0.015,
			existing_group_prize: 0,
		}));
	const bankrollBalance = bankrollQuery.data?.balance ?? 0;
	const kellySignature = `${bankrollBalance}:${kellyTickets
		.map((t) => `${t.ticket_id}@${t.tax_group}:${t.correlation_group}:${t.leg_odds[0]}:${t.p_hat}:${t.sigma_p}`)
		.join("|")}`;

	const kellyQuery = useQuery({
		queryKey: portfolioKellyKey(kellySignature),
		queryFn: () =>
			recommendPortfolioKelly({
				bankroll: bankrollBalance,
				tickets: kellyTickets,
				kelly_fraction: 0.25,
				max_single_fraction: 0.05,
				k_conservative: 1.0,
			}),
		enabled:
			kellyRequested &&
			kellyTickets.length > 0 &&
			!bankrollQuery.isPending &&
			!bankrollQuery.isError &&
			bankrollBalance > 0,
		staleTime: 10_000,
	});

	const submitMutation = useMutation({
		mutationFn: async () => {
			if (legs.length === 0) throw new Error("选注篮为空");
			return basketStore.withFlight("had", async () => {
				const ids: number[] = [];
				for (const unit of units) {
					const created = await createBet({
						mode: basket.mode,
						stake: stakeNum,
						strategy_version: basket.strategyVersion.trim() === "" ? null : basket.strategyVersion.trim(),
						client_request_id: requestIdForLegs(unit),
						legs: unit.map((leg) => ({
							fixture_id: leg.fixture_id,
							market_code: leg.market,
							selection_code: leg.selection,
							locked_odds: leg.odds,
							goal_line: leg.goal_line ?? null,
						})),
					});
					ids.push(created.id);
				}
				return ids;
			});
		},
		onSuccess: (ids) => {
			basketActions.clearUnifiedLegs();
			setOverrideAccepted(false);
			setNotice(`已建建议 #${ids.join("、#")}，可前往票据与账本打开打票照单卡。`);
			invalidateBets(queryClient);
		},
		onError: (err) => {
			setNotice(`建注失败：${formatApiDetail(err)}`);
		},
	});

	// Fail closed: require EVERY unit evaluated cleanly and non-blocked before enabling submit.
	const allEvaluated =
		units.length > 0 && unitCliffQueries.every((q) => !q.isPending && !q.isError && q.data !== undefined);
	const anyDeadZone = unitCliffQueries.some((q) => q.data?.zone === "dead_zone");
	const anyForbiddenAbove = unitCliffQueries.some(
		(q) => q.data?.zone === "above_cliff" && !q.data.allow_cross_cliff_override,
	);
	const anyAbovePendingOverride = unitCliffQueries.some(
		(q) => q.data?.zone === "above_cliff" && q.data.allow_cross_cliff_override && !overrideAccepted,
	);

	const cannotSubmit =
		legs.length === 0 ||
		!stakeValid ||
		duplicateFixture ||
		overStrategyCap ||
		!allEvaluated ||
		anyDeadZone ||
		anyForbiddenAbove ||
		anyAbovePendingOverride ||
		submitMutation.isPending;

	return (
		<div data-testid="unified-slip-dock" className="space-y-3 text-xs">
			<div className="flex items-center justify-between text-muted-foreground">
				<span>当前账本视角</span>
				<span className="rounded border border-border bg-card px-1.5 py-0.5 font-medium text-foreground">
					{basket.mode === "live" ? "真金实盘" : "纸面模拟"}
				</span>
			</div>

			{legs.length === 0 ? (
				<p className="rounded-md border border-dashed border-border p-3 text-muted-foreground">
					统一选注坞为空（支持 HAD / HHAD / TTG / CRS）。点击任一盘面赔率即可加入草稿。
				</p>
			) : (
				<>
					<div className="flex items-center justify-between">
						<span className={`font-medium text-foreground ${TABULAR_NUMS}`}>已选 {legs.length} 腿</span>
						<button
							type="button"
							data-testid="unified-slip-clear"
							onClick={() => {
								basketActions.clearUnifiedLegs();
								setOverrideAccepted(false);
								setNotice(null);
							}}
							className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-destructive"
						>
							<Trash2 className="size-3" aria-hidden="true" />
							清空
						</button>
					</div>

					<ul className="space-y-1.5" data-testid="unified-slip-legs">
						{legs.map((leg) => (
							<li key={leg.request_id} className="rounded-md border border-border bg-card p-2">
								<div className="flex items-center justify-between gap-1.5">
									<div className="flex min-w-0 items-center gap-1.5">
										<span className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[10px] font-medium text-foreground">
											{MARKET_BADGE[leg.market]}
										</span>
										<span className={`font-mono text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
											{leg.match_code}
										</span>
									</div>
									<div className="flex items-center gap-1">
										<span className={`font-mono font-medium text-foreground ${TABULAR_NUMS}`}>
											@{leg.odds.toFixed(2)}
										</span>
										<button
											type="button"
											aria-label={`移除 ${leg.match_code}`}
											onClick={() => removeUnifiedLeg(leg.request_id)}
											className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
										>
											<X className="size-3" aria-hidden="true" />
										</button>
									</div>
								</div>
								<p className="mt-0.5 truncate text-foreground">
									{leg.home_team} vs {leg.away_team} · {leg.label}
									{leg.goal_line !== null && leg.goal_line !== undefined ? ` (${leg.goal_line})` : ""}
								</p>
							</li>
						))}
					</ul>

					{multiLeg ? (
						<fieldset className="grid grid-cols-2 gap-1" aria-label="票型选择">
							<button
								type="button"
								aria-pressed={basket.slipForm === "singles"}
								data-testid="slip-form-singles"
								onClick={() => {
									basketActions.setSlipForm("singles");
									setOverrideAccepted(false);
								}}
								className={
									basket.slipForm === "singles"
										? "rounded border border-primary bg-primary px-2 py-1 font-medium text-primary-foreground"
										: "rounded border border-border bg-card px-2 py-1 text-muted-foreground hover:text-foreground"
								}
							>
								多笔单关
							</button>
							<button
								type="button"
								aria-pressed={basket.slipForm === "parlay"}
								data-testid="slip-form-parlay"
								onClick={() => {
									basketActions.setSlipForm("parlay");
									setOverrideAccepted(false);
								}}
								className={
									basket.slipForm === "parlay"
										? "rounded border border-primary bg-primary px-2 py-1 font-medium text-primary-foreground"
										: "rounded border border-border bg-card px-2 py-1 text-muted-foreground hover:text-foreground"
								}
							>
								一注 {legs.length}串1
							</button>
						</fieldset>
					) : null}

					{duplicateFixture && basket.slipForm === "parlay" ? (
						<p className="rounded border border-destructive/50 bg-destructive/10 p-2 text-[11px] text-destructive">
							竞彩禁止同场串关，请切换为多笔单关或移除重复场次。
						</p>
					) : null}

					{overStrategyCap ? (
						<p className="rounded border border-warning/50 bg-warning/10 p-2 text-[11px] text-foreground">
							当前策略上限为 2串1（本玩法物理上限 {parlayCap} 腿）。
						</p>
					) : null}

					<label className="block space-y-1">
						<span className="text-[11px] text-muted-foreground">单注金额（¥2 × 倍数，偶数整数元）</span>
						<input
							type="number"
							min={2}
							step={2}
							data-testid="unified-slip-stake"
							value={basket.stake}
							onChange={(event) => {
								basketActions.setStake(event.target.value);
								setOverrideAccepted(false);
							}}
							className={`w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground ${TABULAR_NUMS}`}
						/>
					</label>

					<TaxCliffMeter
						legOdds={displayLegOdds}
						stake={Number.isFinite(stakeNum) && stakeNum >= 0 ? stakeNum : 0}
						conservativeProb={displayConsProb}
						overrideAccepted={overrideAccepted}
						onOverrideChange={setOverrideAccepted}
						onSnapToCap={(cap) => {
							basketActions.setStake(String(cap));
							setOverrideAccepted(false);
						}}
					/>

					<div className="space-y-1.5 rounded-md border border-border bg-card p-2">
						<div className="flex items-center justify-between">
							<span className="text-[11px] font-medium text-foreground">Baker-McHale 并发组合凯利</span>
							<button
								type="button"
								data-testid="unified-slip-kelly-btn"
								onClick={() => setKellyRequested(true)}
								className="rounded border border-border bg-surface-2 px-2 py-0.5 text-[11px] text-foreground hover:bg-muted"
							>
								试算
							</button>
						</div>
						{kellyRequested ? (
							kellyTickets.length === 0 ? (
								<p className="text-[11px] text-muted-foreground">缺少入篮概率快照，暂无法求解并发凯利。</p>
							) : bankrollQuery.isPending ? (
								<p className="text-[11px] text-muted-foreground">读取资金池…</p>
							) : bankrollQuery.isError ? (
								<p data-testid="unified-slip-kelly-error" className="text-[11px] text-destructive">
									资金池读取失败，无法计算并发凯利（不伪造余额）。
								</p>
							) : bankrollBalance <= 0 ? (
								<p data-testid="unified-slip-kelly-unfunded" className="text-[11px] text-muted-foreground">
									资金池尚未入金（余额 ¥0），暂不给出凯利注额。
								</p>
							) : kellyQuery.isPending ? (
								<p className="text-[11px] text-muted-foreground">求解中…</p>
							) : kellyQuery.data ? (
								<div data-testid="unified-slip-kelly-result" className={`space-y-1 text-[11px] ${TABULAR_NUMS}`}>
									<p className="text-muted-foreground">
										总建议{" "}
										<strong className="font-mono text-foreground">¥{kellyQuery.data.total_stake.toFixed(0)}</strong>
										{" · "}期望税负 ¥{kellyQuery.data.expected_tax.toFixed(2)}
									</p>
									<p className="text-muted-foreground">
										方法：{kellyQuery.data.method === "exact_joint" ? "精确联合分布" : "前10联合+逐组封顶"}
									</p>
								</div>
							) : null
						) : (
							<p className="text-[11px] text-muted-foreground">同场同向 100% 合并扣帽，跨独立票联合期望效用。</p>
						)}
					</div>

					<button
						type="button"
						data-testid="unified-slip-submit"
						disabled={cannotSubmit}
						onClick={() => submitMutation.mutate()}
						className="w-full rounded-md bg-primary px-3 py-1.5 text-center text-xs font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
					>
						{submitMutation.isPending ? "提交中…" : "建立投注建议"}
					</button>
				</>
			)}

			{notice ? (
				<p
					data-testid="unified-slip-notice"
					role="status"
					className="rounded border border-border bg-card p-2 text-[11px] text-foreground"
				>
					{notice}
				</p>
			) : null}

			<Link
				to="/portfolio"
				search={{ tab: "lifecycle" }}
				className="block w-full rounded-md border border-border bg-card px-3 py-1.5 text-center text-xs font-medium text-foreground hover:bg-muted"
			>
				前往票据与账本锁单 / 打票卡
			</Link>
		</div>
	);
}
