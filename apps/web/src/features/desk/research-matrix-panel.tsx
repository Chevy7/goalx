import type { FixtureResearch } from "../../api/types";
import { type MatrixCrsCellQuote, ScoreMatrixHeatmap } from "../../components/data/score-matrix-heatmap";
import { DiagnosticBadge, SELECTIONS } from "../../components/had-quote-ui";
import {
	blockingReasonLabel,
	eligible,
	formatDiagnosticDelta,
	formatDiagnosticReference,
	formatValuation,
	selectionSnapshot,
	unpricedDiagnosticReference,
} from "../../lib/selection-valuation";
import { SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";

const CRS_OTHER_LABELS: Record<string, string> = {
	h_other: "胜其他",
	d_other: "平其他",
	a_other: "负其他",
};

export interface ResearchMatrixPanelProps {
	data: FixtureResearch;
	asOf: string | null;
	now: number;
	hhadSelectedSelections: ReadonlySet<string>;
	goalsSelectedKeys: ReadonlySet<string>;
	onToggleHhad: (sel: "h" | "d" | "a", odds: number) => void;
	onToggleGoals: (opts: {
		market: "ttg" | "crs";
		code: string;
		odds: number;
		label: string;
		evValue: number | null;
	}) => void;
}

export function ResearchMatrixPanel({
	data,
	asOf,
	now,
	hhadSelectedSelections,
	goalsSelectedKeys,
	onToggleHhad,
	onToggleGoals,
}: ResearchMatrixPanelProps) {
	const crsQuotesMap: Record<string, MatrixCrsCellQuote> = {};
	for (const item of data.crs_quote?.selections ?? []) {
		crsQuotesMap[item.code] = { odds: item.odds ?? null, ev_lower: item.ev_lower ?? null };
	}
	const selectedCrsCodes = new Set(
		Array.from(goalsSelectedKeys)
			.filter((k) => k.startsWith("crs:"))
			.map((k) => k.slice(4)),
	);
	const canPickCrs = Boolean(
		!asOf &&
			(data.valuations === undefined
				? data.crs_quote?.pickable === true
				: data.valuations.some((v) => v.market_code === "crs" && eligible(v, now))),
	);
	const canPickTtg = Boolean(
		!asOf &&
			(data.valuations === undefined
				? data.ttg_quote?.pickable === true
				: data.valuations.some((v) => v.market_code === "ttg" && eligible(v, now))),
	);
	const canPickHhad = Boolean(
		!asOf &&
			(data.valuations === undefined
				? data.hhad_quote?.pickable === true
				: data.valuations.some((v) => v.market_code === "hhad" && eligible(v, now))),
	);

	return (
		<section
			aria-labelledby="research-matrix-heading"
			className="space-y-4 rounded-lg border border-border p-4"
			data-testid="research-panel-matrix"
		>
			<h3 id="research-matrix-heading" className="text-sm font-medium">
				定价核瀑布与 7×7 ScoreMatrix / Skellam 全玩法选注台
			</h3>
			{data.kernel_lab ? (
				<ScoreMatrixHeatmap
					grid7x7={data.kernel_lab.grid_7x7}
					skellamMargins={data.kernel_lab.skellam_margins}
					hhadGoalLine={data.kernel_lab.hhad_goal_line}
					lamHome={data.kernel_lab.lam_home}
					lamAway={data.kernel_lab.lam_away}
					rho={data.kernel_lab.rho}
					alphaHt={data.kernel_lab.alpha_ht}
					htSource={data.kernel_lab.ht_source}
					sigmaP={data.kernel_lab.sigma_p}
					waterfall={data.kernel_lab.waterfall ?? []}
					crsQuotes={Object.keys(crsQuotesMap).length > 0 ? crsQuotesMap : undefined}
					selectedCrsCodes={selectedCrsCodes}
					canPickCrs={canPickCrs}
					pickDisabledReason={asOf ? "PIT 回放态已锁定选注" : !canPickCrs ? "当前场次已停售或无 CRS 挂牌" : undefined}
					onToggleCrs={(code, quote) => {
						if (quote.odds && quote.odds > 1) {
							onToggleGoals({
								market: "crs",
								code,
								odds: quote.odds,
								label: `比分 ${code}`,
								evValue: quote.ev_lower,
							});
						}
					}}
				/>
			) : (
				<p className="text-xs text-muted-foreground">暂无定价核矩阵——待市场隐含快照或模型预测入库。</p>
			)}

			{data.hhad_quote ? (
				<div
					data-testid="research-hhad-strip"
					className="space-y-2 rounded-md border border-border bg-surface-1 p-3 text-xs"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<span className="font-medium text-foreground">
							HHAD 让球胜平负（让球线{" "}
							{(data.hhad_quote.goal_line ?? 0) > 0
								? `+${data.hhad_quote.goal_line}`
								: (data.hhad_quote.goal_line ?? 0)}
							）
						</span>
						<span className="text-[11px] text-muted-foreground">
							{data.hhad_quote.single_eligible ? "支持单关" : "仅限串关"}
						</span>
					</div>
					<div className="grid grid-cols-3 gap-2">
						{SELECTIONS.map((sel) => {
							const odds = data.hhad_quote?.odds[sel] ?? null;
							const inBasket = hhadSelectedSelections.has(sel);
							const row = selectionSnapshot(data, "hhad", sel, odds ?? 0, data.hhad_quote?.goal_line);
							const diag = !row ? unpricedDiagnosticReference(data, "hhad", sel, data.hhad_quote?.goal_line) : null;
							const evLow =
								row?.ev_lower ?? (data.valuations === undefined ? (data.hhad_quote?.ev_lower?.[sel] ?? null) : null);
							const allowed = canPickHhad && (data.valuations === undefined || (!!row && eligible(row, now)));
							const positive = allowed && evLow !== null && evLow > 0;
							return (
								<button
									key={sel}
									type="button"
									title={row ? formatValuation(row) : diag ? formatDiagnosticReference(diag) : undefined}
									data-testid={`pick-hhad-${sel}`}
									data-diagnostic-only={diag ? "true" : undefined}
									aria-pressed={inBasket}
									disabled={!allowed || odds === null || odds <= 1}
									onClick={() => odds !== null && onToggleHhad(sel, odds)}
									className={`flex items-center justify-between rounded border px-2.5 py-1.5 ${TABULAR_NUMS} ${
										inBasket
											? "border-primary bg-primary text-primary-foreground"
											: positive
												? "border-profit/50 bg-card font-medium text-profit hover:bg-muted"
												: diag
													? "border-border bg-surface-2 text-muted-foreground"
													: "border-border bg-card text-foreground hover:bg-muted"
									} disabled:cursor-not-allowed disabled:opacity-50`}
								>
									<span className="flex items-center gap-1">
										<span>让{SELECTION_LABELS[sel]}</span>
										{diag ? <DiagnosticBadge reference={diag} /> : null}
									</span>
									<span className="font-mono">
										{odds ? `@${odds.toFixed(2)}` : "—"}
										{evLow !== null
											? ` (${evLow >= 0 ? "+" : ""}${(evLow * 100).toFixed(2)}%)`
											: diag
												? ` (${formatDiagnosticDelta(diag.raw_price_delta_pct)})`
												: ""}
									</span>
								</button>
							);
						})}
					</div>
				</div>
			) : null}

			{data.ttg_quote && (data.ttg_quote.selections ?? []).length > 0 ? (
				<div
					data-testid="research-ttg-strip"
					className="space-y-2 rounded-md border border-border bg-surface-1 p-3 text-xs"
				>
					<span className="font-medium text-foreground">TTG 总进球（0–7+ 球就地选注）</span>
					<div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 lg:grid-cols-8">
						{(data.ttg_quote.selections ?? []).map((sel) => {
							const odds = sel.odds ?? null;
							const evLow = sel.ev_lower ?? null;
							const inBasket = goalsSelectedKeys.has(`ttg:${sel.code}`);
							const row = selectionSnapshot(data, "ttg", sel.code, odds ?? 0);
							const diag = !row ? unpricedDiagnosticReference(data, "ttg", sel.code) : null;
							const allowed = canPickTtg && (data.valuations === undefined || (!!row && eligible(row, now)));
							const positive = allowed && evLow !== null && evLow > 0;
							const labelText = sel.code === "7" ? "7+球" : `${sel.code}球`;
							return (
								<button
									key={sel.code}
									type="button"
									title={row ? formatValuation(row) : diag ? formatDiagnosticReference(diag) : undefined}
									data-testid={`pick-ttg-${sel.code}`}
									data-diagnostic-only={diag ? "true" : undefined}
									aria-pressed={inBasket}
									disabled={!allowed || odds === null || odds <= 1}
									onClick={() =>
										odds !== null &&
										onToggleGoals({
											market: "ttg",
											code: sel.code,
											odds,
											label: `总进球 ${labelText}`,
											evValue: evLow,
										})
									}
									className={`flex flex-col items-center rounded border px-2 py-1.5 ${TABULAR_NUMS} ${
										inBasket
											? "border-primary bg-primary text-primary-foreground"
											: positive
												? "border-profit/50 bg-card font-medium text-profit hover:bg-muted"
												: diag
													? "border-border bg-surface-2 text-muted-foreground"
													: "border-border bg-card text-foreground hover:bg-muted"
									} disabled:cursor-not-allowed disabled:opacity-50`}
								>
									<span>
										{labelText}
										{positive ? " +EV" : ""}
									</span>
									<span className="font-mono text-[11px]">{odds ? `@${odds.toFixed(2)}` : "—"}</span>
									{diag ? (
										<span className="mt-0.5 rounded border border-border bg-surface-2 px-1 text-[9px] text-muted-foreground">
											{blockingReasonLabel(diag.blocking_reason_code)}
										</span>
									) : null}
								</button>
							);
						})}
					</div>
				</div>
			) : null}

			{data.crs_quote &&
			(data.crs_quote.selections ?? []).some((s) => s.code in CRS_OTHER_LABELS && s.odds && s.odds > 1) ? (
				<div className="flex flex-wrap gap-2 text-xs" data-testid="research-crs-other-strip">
					{(data.crs_quote.selections ?? [])
						.filter((s) => s.code in CRS_OTHER_LABELS)
						.map((s) => {
							const odds = s.odds ?? null;
							const evLow = s.ev_lower ?? null;
							const inBasket = selectedCrsCodes.has(s.code);
							const row = selectionSnapshot(data, "crs", s.code, odds ?? 0);
							const diag = !row ? unpricedDiagnosticReference(data, "crs", s.code) : null;
							const allowed = canPickCrs && (data.valuations === undefined || (!!row && eligible(row, now)));
							const positive = allowed && evLow !== null && evLow > 0;
							const lbl = CRS_OTHER_LABELS[s.code] ?? s.code;
							return (
								<button
									key={s.code}
									type="button"
									title={row ? formatValuation(row) : diag ? formatDiagnosticReference(diag) : undefined}
									data-testid={`pick-crs-${s.code}`}
									data-diagnostic-only={diag ? "true" : undefined}
									aria-pressed={inBasket}
									disabled={!allowed || odds === null || odds <= 1}
									onClick={() =>
										odds !== null &&
										onToggleGoals({
											market: "crs",
											code: s.code,
											odds,
											label: `比分 ${lbl}`,
											evValue: evLow,
										})
									}
									className={`rounded border px-2.5 py-1 ${TABULAR_NUMS} ${
										inBasket
											? "border-primary bg-primary text-primary-foreground"
											: positive
												? "border-profit/50 bg-card font-medium text-profit hover:bg-muted"
												: diag
													? "border-border bg-surface-2 text-muted-foreground"
													: "border-border bg-card text-foreground hover:bg-muted"
									} disabled:cursor-not-allowed disabled:opacity-50`}
								>
									{lbl} {odds ? `@${odds.toFixed(2)}` : "—"}
									{positive ? " (+EV)" : diag ? ` · ${blockingReasonLabel(diag.blocking_reason_code)}` : ""}
								</button>
							);
						})}
				</div>
			) : null}
		</section>
	);
}
