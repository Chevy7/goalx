/**
 * ScoreMatrixHeatmap — 7×7 比分概率热力图、Skellam 整数净胜球分布柱与定价核瀑布条（Ticket 16 / U3）。
 *
 * 纯展示原语（无 React Query，无硬编码十六进制色，仅使用 OKLCH CSS 变量 color-mix）。
 */

import { useState } from "react";
import { TABULAR_NUMS } from "../../lib/ui";

export interface KernelWaterfallItem {
	label: string;
	delta_s: number;
	delta_tau: number;
	kind: "prior" | "fundamental" | "lineup_weather" | "total";
}

export interface ScoreMatrixHeatmapProps {
	grid7x7: readonly (readonly number[])[];
	skellamMargins: Readonly<Record<string, number>>;
	hhadGoalLine?: number | null | undefined;
	lamHome: number;
	lamAway: number;
	rho: number;
	alphaHt: number;
	htSource: string;
	sigmaP: number;
	waterfall?: readonly KernelWaterfallItem[];
}

const MARGIN_KEYS = ["-4", "-3", "-2", "-1", "0", "1", "2", "3", "4"] as const;
const GOAL_LABELS = [0, 1, 2, 3, 4, 5, 6] as const;

export function ScoreMatrixHeatmap({
	grid7x7,
	skellamMargins,
	hhadGoalLine,
	lamHome,
	lamAway,
	rho,
	alphaHt,
	htSource,
	sigmaP,
	waterfall = [],
}: ScoreMatrixHeatmapProps) {
	const [selected, setSelected] = useState<{ h: number; a: number } | null>(null);
	const flatMax = Math.max(0.01, ...grid7x7.flat());
	const marginMax = Math.max(0.01, ...MARGIN_KEYS.map((k) => skellamMargins[k] ?? 0));
	const pushDiff =
		hhadGoalLine !== null && hhadGoalLine !== undefined && Number.isInteger(hhadGoalLine)
			? Math.round(-hhadGoalLine)
			: null;

	const selProb = selected ? (grid7x7[selected.h]?.[selected.a] ?? 0) : null;
	const fairOdds = selProb !== null && selProb > 0 ? (1 / selProb).toFixed(2) : "—";

	return (
		<div data-testid="score-matrix-lab" className="space-y-4">
			{/* 顶部：定价核参数摘要 + 瀑布拆解条 */}
			<div className="space-y-2 rounded-md border border-border bg-surface-1 p-3">
				<div className={`flex flex-wrap gap-x-4 gap-y-1 text-xs ${TABULAR_NUMS}`}>
					<span>
						λ<sub>H</sub> {lamHome.toFixed(2)}
					</span>
					<span>
						λ<sub>A</sub> {lamAway.toFixed(2)}
					</span>
					<span>ρ {rho.toFixed(3)}</span>
					<span>
						α<sub>HT</sub> {(alphaHt * 100).toFixed(1)}%
						<span className="ml-1 text-muted-foreground">({htSource === "market" ? "半场盘反解" : "先验"})</span>
					</span>
					<span className="text-muted-foreground">σ_p ±{(sigmaP * 100).toFixed(1)}%</span>
				</div>
				{waterfall.length > 0 ? (
					<div className="grid gap-1.5 sm:grid-cols-3" data-testid="kernel-waterfall">
						{waterfall.map((step) => (
							<div key={step.label} className="rounded border border-border bg-surface-2 px-2 py-1 text-xs">
								<span className="text-muted-foreground">{step.label}</span>
								<div className={`mt-0.5 flex gap-3 ${TABULAR_NUMS}`}>
									<span>
										Δs {step.delta_s >= 0 ? "+" : ""}
										{step.delta_s.toFixed(2)}
									</span>
									<span>
										Δτ {step.delta_tau >= 0 ? "+" : ""}
										{step.delta_tau.toFixed(2)}
									</span>
								</div>
							</div>
						))}
					</div>
				) : null}
			</div>

			{/* 下部：左 7×7 热力图 + 右 Skellam 整数净胜球分布柱 */}
			<div className="grid gap-4 lg:grid-cols-2">
				<div className="space-y-2">
					<div className="flex items-center justify-between text-xs text-muted-foreground">
						<span>7×7 比分概率矩阵（行=主，列=客）</span>
						{selected && selProb !== null ? (
							<span data-testid="matrix-selection-readout" className={`font-medium text-foreground ${TABULAR_NUMS}`}>
								{selected.h}:{selected.a} · {(selProb * 100).toFixed(1)}% · 公允 {fairOdds}
							</span>
						) : (
							<span>悬停或点击查看</span>
						)}
					</div>
					<div className="overflow-x-auto">
						<table className={`w-full border-collapse text-center text-[11px] ${TABULAR_NUMS}`}>
							<thead>
								<tr>
									<th className="p-1 text-muted-foreground">H\A</th>
									{GOAL_LABELS.slice(0, grid7x7[0]?.length ?? 0).map((a) => (
										<th key={`col-${a}`} className="p-1 font-normal text-muted-foreground">
											{a}
										</th>
									))}
								</tr>
							</thead>
							<tbody>
								{GOAL_LABELS.slice(0, grid7x7.length).map((h) => {
									const row = grid7x7[h] ?? [];
									return (
										<tr key={`row-${h}`}>
											<th className="p-1 font-normal text-muted-foreground">{h}</th>
											{GOAL_LABELS.slice(0, row.length).map((a) => {
												const prob = row[a] ?? 0;
												const intensity = Math.round((prob / flatMax) * 35);
												const isSel = selected?.h === h && selected?.a === a;
												return (
													<td key={`${h}:${a}`} className="p-0.5">
														<button
															type="button"
															data-testid={`matrix-cell-${h}-${a}`}
															onMouseEnter={() => setSelected({ h, a })}
															onFocus={() => setSelected({ h, a })}
															onClick={() => setSelected({ h, a })}
															style={{
																backgroundColor: `color-mix(in oklch, var(--chart-1) ${intensity}%, transparent)`,
															}}
															className={`w-full rounded px-1 py-1.5 transition-colors ${
																isSel ? "ring-1 ring-primary font-semibold" : ""
															}`}
															aria-label={`比分 ${h}:${a} 概率 ${(prob * 100).toFixed(1)}%`}
														>
															{(prob * 100).toFixed(1)}
														</button>
													</td>
												);
											})}
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				</div>

				<div className="space-y-2">
					<p className="text-xs text-muted-foreground">
						Skellam 净胜球分布（主 − 客）
						{pushDiff !== null ? ` · 整数线让球平聚焦 Δ=${pushDiff > 0 ? `+${pushDiff}` : pushDiff}` : ""}
					</p>
					<div className="space-y-1.5" data-testid="skellam-margin-bars">
						{MARGIN_KEYS.map((key) => {
							const p = skellamMargins[key] ?? 0;
							const diff = Number(key);
							const isPush = pushDiff !== null && diff === pushDiff;
							const barWidth = Math.max(2, (p / marginMax) * 100);
							return (
								<div
									key={key}
									data-push-highlight={isPush ? "true" : "false"}
									className="flex items-center gap-2 text-xs"
								>
									<span
										className={`w-8 text-right ${TABULAR_NUMS} ${isPush ? "font-semibold text-warning" : "text-muted-foreground"}`}
									>
										{diff > 0 ? `+${diff}` : key}
									</span>
									<div className="relative h-4 flex-1 rounded bg-muted">
										<div
											className={`h-full rounded ${isPush ? "bg-warning/70" : "bg-chart-1/70"}`}
											style={{ width: `${barWidth}%` }}
										/>
									</div>
									<span className={`w-12 text-right ${TABULAR_NUMS}`}>{(p * 100).toFixed(1)}%</span>
								</div>
							);
						})}
					</div>
				</div>
			</div>
		</div>
	);
}
