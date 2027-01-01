import { Link } from "@tanstack/react-router";
import { DualTrajectorySpark } from "../../components/data/dual-trajectory-spark";
import { EvIntervalBar, isQualifiedPositiveEv } from "../../components/data/ev-interval-bar";
import { GlossaryTerm } from "../../components/glossary-term";
import {
	DiagnosticBadge,
	EligibilityBadge,
	FLAG_GLOSSARY,
	FLAG_LABELS,
	isTradableCrossLine,
	kickoffInfo,
	localTime,
	minutesAgo,
	OddsButton,
	PRICE_BAND_DISCLAIMER,
	SELECTIONS,
} from "../../components/had-quote-ui";
import { TableCell } from "../../components/ui/table";
import { basketActions } from "../../lib/basket-store";
import {
	type DiagnosticMarketReference,
	eligible,
	formatDiagnosticDelta,
	formatDiagnosticReference,
	formatValuation,
	selectionSnapshot,
	unpricedDiagnosticReference,
} from "../../lib/selection-valuation";
import { formatFixtureScore, TABULAR_NUMS } from "../../lib/ui";
import {
	EvSpan,
	FairProbCell,
	StaleDriftCell,
	selectionMicroLabel,
	type TapeRowRenderContext,
} from "./fixtures-tape-cells";

export function SportteryRowCells({ ctx }: { ctx: TapeRowRenderContext }) {
	const { fixture, effectiveNow, now, asOf, canPick, secondaryColClass, legs, hhadLegs, pick } = ctx;
	const isTrap = fixture.adverse_selection_trap === true;
	const hhad = fixture.hhad_cross_line;
	const evInt = fixture.ev_interval;
	const cd = kickoffInfo(fixture.kickoff_utc, effectiveNow);
	const jcAgeRow = minutesAgo(fixture.jc_updated_at, effectiveNow);
	const score = formatFixtureScore(fixture);
	return (
		<>
			<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-muted-foreground`}>
				{localTime(fixture.kickoff_utc)}
				{score ? (
					<span className="ml-1 text-xs">{score.isVoid ? "已取消" : "完场"}</span>
				) : cd.passed ? (
					<span className="ml-1 text-warning">已开赛</span>
				) : null}
				<br />
				<span className="text-xs">
					{fixture.competition}
					{jcAgeRow === null ? null : <span className={jcAgeRow > 30 ? "text-warning" : ""}> · 彩 {jcAgeRow}m</span>}
				</span>
			</TableCell>
			<TableCell className={`${secondaryColClass} whitespace-nowrap`}>
				{fixture.match_code ?? "—"}
				{(fixture.flags ?? [])
					.filter((flag) => Object.hasOwn(FLAG_GLOSSARY, flag) && flag !== "low_confidence")
					.map((flag) => (
						<span
							key={flag}
							className="ml-1 rounded bg-warning/10 px-1.5 py-0.5 text-foreground"
							data-testid={`row-flag-${flag}-${fixture.fixture_id}`}
							title={flag === "price_band_2_0_2_6" ? PRICE_BAND_DISCLAIMER : undefined}
						>
							<GlossaryTerm id={FLAG_GLOSSARY[flag] ?? ""}>{FLAG_LABELS[flag]}</GlossaryTerm>
						</span>
					))}
			</TableCell>
			<TableCell className="whitespace-nowrap font-medium">
				<Link
					to="/fixtures/$id"
					params={{ id: String(fixture.fixture_id) }}
					search={asOf ? { asOf } : {}}
					className="text-foreground underline-offset-2 hover:text-primary hover:underline"
					data-testid={`fixtures-link-${fixture.fixture_id}`}
				>
					{fixture.home_team} vs {fixture.away_team}
				</Link>
				{score ? (
					<span
						data-testid={`fixture-score-${fixture.fixture_id}`}
						className={`ml-2 inline-flex items-center rounded border border-border bg-surface-2 px-1.5 py-0.5 text-xs font-semibold ${TABULAR_NUMS}`}
					>
						{score.full}
					</span>
				) : null}
			</TableCell>
			<TableCell className="whitespace-nowrap">
				<div className="flex flex-col gap-1">
					<EligibilityBadge quote={fixture.had_quote} />
					{isTrap ? (
						<span className="w-fit rounded bg-warning/15 px-1.5 py-0.5 text-[11px] font-medium text-warning">
							逆向保护拒单
						</span>
					) : null}
					{fixture.lineup_confirmed ? (
						<span className="w-fit rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground">
							已出首发
						</span>
					) : null}
				</div>
			</TableCell>
			<TableCell className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
				<span className="flex gap-1">
					{SELECTIONS.map((sel) => (
						<OddsButton
							key={sel}
							fixture={fixture}
							selection={sel}
							value={fixture.jc_odds[sel]}
							selected={legs.some((leg) => leg.fixture_id === fixture.fixture_id && leg.selection === sel)}
							disabled={!canPick}
							onPick={pick}
							testid={`pick-${fixture.fixture_id}-${sel}`}
						/>
					))}
				</span>
			</TableCell>
			<TableCell className={secondaryColClass}>
				<FairProbCell fixture={fixture} />
			</TableCell>
			<TableCell className={`${secondaryColClass} ${TABULAR_NUMS} whitespace-nowrap`} data-testid="ev-cell">
				{fixture.ev
					? SELECTIONS.map((sel) => (
							<EvSpan
								key={sel}
								value={fixture.ev?.[sel]}
								allowProfit={
									isQualifiedPositiveEv({
										eligible: canPick && !isTrap && evInt?.eligible === true,
										evLower: evInt?.ev_lower ?? -1,
										adverseSelectionTrap: isTrap || evInt?.adverse_selection_trap === true,
									}) &&
									evInt?.market_code === "had" &&
									sel === evInt.selection.toLowerCase()
								}
							/>
						))
					: (() => {
							const diagRefs = SELECTIONS.map((sel) => ({
								sel,
								ref: unpricedDiagnosticReference(fixture, "had", sel),
							})).filter(
								(entry): entry is { sel: (typeof SELECTIONS)[number]; ref: DiagnosticMarketReference } =>
									entry.ref !== null,
							);
							if (diagRefs.length === 0) return "—";
							return (
								<span
									data-testid={`diag-ev-cell-${fixture.fixture_id}`}
									className="inline-flex items-center gap-1 rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground"
								>
									{diagRefs.map(({ sel, ref }) => (
										<span key={sel} title={formatDiagnosticReference(ref)}>
											{formatDiagnosticDelta(ref.raw_price_delta_pct)}
										</span>
									))}
								</span>
							);
						})()}
			</TableCell>
			<TableCell
				className={`${TABULAR_NUMS} whitespace-nowrap text-xs`}
				data-testid={`hhad-cell-${fixture.fixture_id}`}
			>
				{hhad ? (
					<div className="flex flex-col gap-0.5">
						<span>线 {hhad.goal_line > 0 ? `+${hhad.goal_line}` : hhad.goal_line}</span>
						{hhad.cross_line_window
							? (() => {
									const canCrossPick = !asOf && isTradableCrossLine(fixture, now);
									const rawSel = hhad.best_selection?.toLowerCase();
									const selKey = rawSel === "h" || rawSel === "d" || rawSel === "a" ? rawSel : null;
									const oddVal = selKey ? (hhad.jc_odds?.[selKey] ?? null) : null;
									if (!canCrossPick || !selKey || oddVal === null || oddVal <= 1) {
										return (
											<span className="w-fit rounded bg-warning/15 px-1 text-[10px] font-medium text-foreground">
												HHAD 跨线
											</span>
										);
									}
									const valuation = selectionSnapshot(fixture, "hhad", selKey, oddVal, hhad.goal_line);
									if (!valuation || !eligible(valuation, now)) return null;
									const reqId = `hhad-${fixture.fixture_id}-${hhad.goal_line}-${selKey}`;
									const active = hhadLegs.some((leg) => leg.request_id === reqId);
									return (
										<button
											type="button"
											title={formatValuation(valuation)}
											data-testid={`hhad-quick-pick-${fixture.fixture_id}`}
											aria-pressed={active}
											onClick={(event) => {
												event.stopPropagation();
												basketActions.toggleHhadLeg({
													fixture_id: fixture.fixture_id,
													match_code: fixture.match_code ?? `#${fixture.fixture_id}`,
													business_date: fixture.business_date,
													home_team: fixture.home_team,
													away_team: fixture.away_team,
													kickoff_utc: fixture.kickoff_utc,
													market: "hhad",
													selection: selKey,
													goal_line: hhad.goal_line,
													label: `让球${hhad.goal_line > 0 ? `+${hhad.goal_line}` : hhad.goal_line} ${hhad.best_selection}`,
													odds: oddVal,
													single_eligible: valuation.single_eligible,
													valuation,
													request_id: reqId,
												});
											}}
											className={
												active
													? "w-fit rounded border border-warning bg-warning px-1.5 py-0.5 text-[10px] font-semibold text-warning-foreground"
													: "w-fit rounded border border-warning/40 bg-warning/15 px-1.5 py-0.5 text-[10px] font-medium text-warning hover:bg-warning/25"
											}
										>
											HHAD 跨线 {hhad.best_selection} @{oddVal.toFixed(2)}
										</button>
									);
								})()
							: null}
					</div>
				) : (
					<span className="text-muted-foreground">—</span>
				)}
			</TableCell>
			<TableCell className={secondaryColClass} data-testid={`ev-interval-cell-${fixture.fixture_id}`}>
				{evInt ? (
					<EvIntervalBar
						compact
						evPoint={evInt.ev_point}
						evLower={evInt.ev_lower}
						evUpper={evInt.ev_upper}
						eligible={evInt.eligible}
						adverseSelectionTrap={evInt.adverse_selection_trap}
					/>
				) : (
					(() => {
						const diag =
							unpricedDiagnosticReference(fixture, "had", "h") ??
							unpricedDiagnosticReference(fixture, "had", "d") ??
							unpricedDiagnosticReference(fixture, "had", "a") ??
							(hhad ? unpricedDiagnosticReference(fixture, "hhad", "h", hhad.goal_line) : null);
						if (!diag) return <span className="text-xs text-muted-foreground">—</span>;
						return (
							<div
								data-testid={`diag-interval-cell-${fixture.fixture_id}`}
								title={formatDiagnosticReference(diag)}
								className={`flex flex-wrap items-center gap-1 rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}
							>
								<DiagnosticBadge reference={diag} testid={`diag-blocking-badge-${fixture.fixture_id}`} />
								<span>
									{diag.consensus_prob_point != null ? `${(diag.consensus_prob_point * 100).toFixed(1)}%` : "—"}
								</span>
								<span>{diag.anchor_book_count}锚</span>
							</div>
						);
					})()
				)}
			</TableCell>
			<TableCell className={secondaryColClass}>
				<StaleDriftCell fixture={fixture} />
			</TableCell>
			<TableCell className={secondaryColClass}>
				<DualTrajectorySpark
					points={fixture.trajectory_24h ?? []}
					selectionLabel={selectionMicroLabel(fixture.trajectory_selection)}
				/>
			</TableCell>
			<TableCell className={`${secondaryColClass} ${TABULAR_NUMS} text-center`}>{fixture.books ?? "—"}</TableCell>
		</>
	);
}
