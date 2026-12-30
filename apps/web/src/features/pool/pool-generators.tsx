import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { buildTargetPlan, type ColdVariants, generateColdVariants } from "../../api/goalx";
import { POOL_LABELS, type PoolGame, type PoolPickEntry, type PoolSelectionCode } from "../../components/pool-slots";
import { errorText, TABULAR_NUMS } from "../../lib/ui";

const RISK_LABELS: Record<string, string> = { steady: "稳", balanced: "中", bold: "搏" };

export interface AdoptedPoolTicket {
	marketCode: PoolGame;
	picks: Record<number, PoolSelectionCode[]>;
}

function TicketRow({
	label,
	ticket,
	testid,
	onAdopt,
}: {
	label: string;
	ticket: ColdVariants["base"];
	testid: string;
	onAdopt?: () => void;
}) {
	return (
		<div
			className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border border-border p-3 text-sm"
			data-testid={testid}
		>
			<span className="font-medium">{label}</span>
			{ticket.swaps.length > 0 ? (
				<span className="text-xs text-muted-foreground">
					{ticket.swaps
						.map(
							(swap) =>
								`第${swap.match_seq}场 ${POOL_LABELS[swap.from_code]}→${POOL_LABELS[swap.to_code]}（EV+${(swap.ev_gain * 100).toFixed(0)}%）`,
						)
						.join("；")}
				</span>
			) : null}
			{ticket.hit_prob !== null && ticket.hit_prob !== undefined ? (
				<span className={TABULAR_NUMS} title="各场概率连乘">
					命中 {(ticket.hit_prob * 100).toFixed(1)}%
				</span>
			) : (
				<span className="text-muted-foreground">命中率缺数据</span>
			)}
			{ticket.est_odds !== null && ticket.est_odds !== undefined ? (
				<span className={TABULAR_NUMS} title="返奖率 65% ÷ 各场份额连乘">
					@{ticket.est_odds.toFixed(0)}
				</span>
			) : null}
			{ticket.ev !== null && ticket.ev !== undefined ? (
				<span className={`${TABULAR_NUMS} ${ticket.ev > 0 ? "text-info" : "text-muted-foreground"}`}>
					EV{ticket.ev >= 0 ? "+" : ""}
					{(ticket.ev * 100).toFixed(0)}%
				</span>
			) : null}
			{ticket.share_source === "diagnostic_proxy_share" ? (
				<span
					className="rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-[11px] text-warning"
					title="使用竞彩去水隐含概率作为公众份额代理，严禁冒充实测注数"
				>
					diagnostic_proxy_share
				</span>
			) : null}
			{ticket.actuarial ? (
				<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
					一等 ¥{ticket.actuarial.tier1_expected_payout.toFixed(2)}
					{ticket.actuarial.game === "ttt14" ? ` · 二等 ¥${ticket.actuarial.tier2_expected_payout.toFixed(2)}` : ""} ·
					税后期望 ¥{ticket.actuarial.expected_after_tax_return.toFixed(2)}
				</span>
			) : null}
			{onAdopt ? (
				<button
					type="button"
					data-testid={`${testid}-adopt`}
					className="ml-auto rounded-md border border-border px-2 py-1 text-xs"
					onClick={onAdopt}
				>
					采用
				</button>
			) : null}
		</div>
	);
}

function picksRecord(ticket: { picks: Record<string, string> }): Record<number, PoolSelectionCode[]> {
	const out: Record<number, PoolSelectionCode[]> = {};
	for (const [seq, code] of Object.entries(ticket.picks)) {
		if (code === "h" || code === "d" || code === "a") {
			out[Number(seq)] = [code];
		}
	}
	return out;
}

export function PoolGenerator({
	activePeriod,
	game = "ttt14",
	pickedEntries,
	matchCount,
	onAdopt,
}: {
	activePeriod: string | undefined;
	game?: PoolGame;
	pickedEntries: PoolPickEntry[];
	matchCount: number;
	onAdopt: (adopted: AdoptedPoolTicket) => void;
}) {
	const [coldness, setColdness] = useState(2);
	const [generatorMessage, setGeneratorMessage] = useState<string | null>(null);
	const generatorMutation = useMutation({
		mutationFn: generateColdVariants,
		onSuccess: () => setGeneratorMessage(null),
	});
	const variants = generatorMutation.data;
	const singlePicked = pickedEntries.filter((entry) => entry.codes.length === 1);
	const gameLabel = game === "ttt14" ? "14场胜负彩" : "任选9场";
	const canPassBasePicks =
		(game === "ttt14" && singlePicked.length === matchCount && matchCount > 0) ||
		(game === "pick9" && singlePicked.length === 9);

	return (
		<section
			aria-labelledby="pool-generator-heading"
			className="mb-8 rounded-lg border border-border bg-card p-4"
			data-testid="pool-generator"
		>
			<h2 id="pool-generator-heading" className="text-sm font-medium">
				搏冷生成器（{gameLabel}单式变体）
			</h2>
			<p className="mt-1 text-xs text-muted-foreground">
				基础票 ={" "}
				{game === "ttt14"
					? "当前 14 场单选（未选满时用各场最高概率）"
					: "当前 9 场单选（未恰满 9 场时用前 9 高概率场）"}
				，按「单处替换的整票 EV 增益」降序贪心替换 1..N 处；冷选项 = 份额低于 25% 且 p/s
				压过基础向。点击「采用」将同步至当前 {gameLabel}选号（1 注 ¥2.00）。
			</p>
			<div className="mt-3 flex flex-wrap items-center gap-2">
				<label className="text-xs text-muted-foreground" htmlFor="pool-coldness">
					冷度（替换处数）
				</label>
				<select
					id="pool-coldness"
					data-testid="pool-coldness"
					value={coldness}
					onChange={(event) => setColdness(Number(event.target.value))}
					className="rounded-md border border-border bg-background px-2 py-1 text-sm"
				>
					<option value={1}>1 处</option>
					<option value={2}>2 处</option>
					<option value={3}>3 处</option>
				</select>
				<button
					type="button"
					data-testid="pool-generate"
					disabled={!activePeriod || generatorMutation.isPending}
					className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
					onClick={() =>
						generatorMutation.mutate({
							period_no: activePeriod ?? "",
							market_code: game,
							coldness,
							...(canPassBasePicks
								? {
										base_picks: Object.fromEntries(
											singlePicked.map(({ match, codes }) => [String(match.match_seq), codes[0] ?? "h"]),
										),
									}
								: {}),
						})
					}
				>
					{generatorMutation.isPending ? "生成中…" : "生成变体"}
				</button>
				{generatorMutation.isError ? (
					<span className="text-xs text-destructive" data-testid="pool-generator-error">
						生成失败：{errorText(generatorMutation.error)}
					</span>
				) : null}
			</div>
			{variants ? (
				<div className="mt-3 space-y-2" data-testid="pool-variants">
					<p className="text-xs text-muted-foreground" data-testid="pool-generator-caliber">
						{variants.caliber}
					</p>
					<TicketRow
						label={`基础票（${Object.keys(variants.base.picks).length} 场）`}
						ticket={variants.base}
						testid="pool-variant-base"
						onAdopt={() => {
							onAdopt({ marketCode: game, picks: picksRecord(variants.base) });
							setGeneratorMessage(`已采用基础票（已同步为 ${gameLabel}）`);
						}}
					/>
					{variants.variants.map((variant) => (
						<TicketRow
							key={variant.swaps.map((s) => `${s.match_seq}${s.to_code}`).join("-")}
							label={`变体 ${variant.swaps.length}（${variant.swaps.length} 处冷门）`}
							ticket={variant}
							testid={`pool-variant-${variant.swaps.length}`}
							onAdopt={() => {
								onAdopt({ marketCode: game, picks: picksRecord(variant) });
								setGeneratorMessage(`已采用变体 ${variant.swaps.length} 作为当前选择（${gameLabel}）`);
							}}
						/>
					))}
					{variants.variants.length === 0 ? (
						<p className="text-xs text-muted-foreground" data-testid="pool-variants-empty">
							本期无整票增益冷门可替换（冷选项份额均 ≥25% 或 p/s 未压过基础向；基础腿缺数据时增益不可证）——
							跟大众是更优解。
						</p>
					) : null}
					{generatorMessage ? (
						<p className="text-xs text-info" data-testid="pool-generator-message">
							{generatorMessage}
						</p>
					) : null}
				</div>
			) : null}
		</section>
	);
}

export function PoolTargetPlanner({
	activePeriod,
	game = "ttt14",
	onAdopt,
}: {
	activePeriod: string | undefined;
	game?: PoolGame;
	onAdopt: (adopted: AdoptedPoolTicket) => void;
}) {
	const [targetAmount, setTargetAmount] = useState(10000);
	const [targetRisk, setTargetRisk] = useState<"steady" | "balanced" | "bold">("balanced");
	const [targetMessage, setTargetMessage] = useState<string | null>(null);
	const targetMutation = useMutation({ mutationFn: buildTargetPlan });
	const plan = targetMutation.data;
	const effectiveRisk: "steady" | "balanced" | "bold" =
		game === "pick9" && targetRisk === "steady" ? "balanced" : targetRisk;

	return (
		<section
			aria-labelledby="pool-target-heading"
			className="mb-8 rounded-lg border border-border bg-card p-4"
			data-testid="pool-target"
		>
			<h2 id="pool-target-heading" className="text-sm font-medium">
				目标金额反推（{game === "ttt14" ? "14场胜负彩" : "任选9场"}）
			</h2>
			<p className="mt-1 text-xs text-muted-foreground">
				输入目标奖金，反推推荐票面与建议注数（稳档归属
				14场胜负彩，中/搏档归属任选9场；采用时自动同步玩法码）。估计派彩随最终池变，不承诺达成。
			</p>
			<div className="mt-3 flex flex-wrap items-center gap-2">
				<label className="text-xs text-muted-foreground" htmlFor="pool-target-amount">
					目标（¥）
				</label>
				<input
					id="pool-target-amount"
					data-testid="pool-target-amount"
					type="number"
					min={1}
					value={targetAmount}
					onChange={(event) => setTargetAmount(Number(event.target.value))}
					className="w-32 rounded-md border border-border bg-background px-2 py-1 text-sm"
				/>
				<select
					aria-label="风险档"
					data-testid="pool-target-risk"
					value={effectiveRisk}
					onChange={(event) => setTargetRisk(event.target.value as "steady" | "balanced" | "bold")}
					className="rounded-md border border-border bg-background px-2 py-1 text-sm"
				>
					<option value="steady" disabled={game === "pick9"}>
						稳（14 场全稳）
					</option>
					<option value="balanced">中（任9 + 至多 1 冷）</option>
					<option value="bold">搏（任9 + 至多 3 冷）</option>
				</select>
				<button
					type="button"
					data-testid="pool-target-generate"
					disabled={!activePeriod || targetMutation.isPending || !Number.isFinite(targetAmount) || targetAmount <= 0}
					className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
					onClick={() =>
						targetMutation.mutate({
							period_no: activePeriod ?? "",
							market_code: effectiveRisk === "steady" ? "ttt14" : game,
							target_amount: targetAmount,
							risk: effectiveRisk,
						})
					}
				>
					{targetMutation.isPending ? "反推中…" : "反推票面"}
				</button>
			</div>
			{plan ? (
				<div className="mt-3 space-y-2" data-testid="pool-target-result">
					<p className="text-xs text-muted-foreground">{plan.note}</p>
					<TicketRow
						label={`${RISK_LABELS[plan.risk]}档票面（${Object.keys(plan.ticket.picks).length} 场）`}
						ticket={plan.ticket}
						testid="pool-target-ticket"
						onAdopt={() => {
							const adoptedGame: PoolGame = plan.risk === "steady" ? "ttt14" : "pick9";
							onAdopt({ marketCode: adoptedGame, picks: picksRecord(plan.ticket) });
							setTargetMessage(
								`已采用反推票面作为当前选择（已同步为 ${adoptedGame === "ttt14" ? "14场胜负彩" : "任选9场"}）`,
							);
						}}
					/>
					<p className="text-sm" data-testid="pool-target-units">
						单注估计派彩{" "}
						{plan.est_payout_per_unit === null || plan.est_payout_per_unit === undefined
							? "缺数据"
							: `¥${plan.est_payout_per_unit.toLocaleString("zh-CN")}`}
						，建议 <span className={TABULAR_NUMS}>{plan.suggested_units}</span> 注（¥2/注）达目标 ¥
						{targetAmount.toLocaleString("zh-CN")}
						{plan.target_reached ? "（单注即达标）" : ""}
					</p>
					{targetMessage ? (
						<p className="text-xs text-info" data-testid="pool-target-message">
							{targetMessage}
						</p>
					) : null}
				</div>
			) : null}
		</section>
	);
}
