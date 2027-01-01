import { Link } from "@tanstack/react-router";
import type { TodayFixture } from "../../api/types";
import { DualTrajectorySpark } from "../../components/data/dual-trajectory-spark";
import { EvIntervalBar } from "../../components/data/ev-interval-bar";
import { formatLagBadge } from "../../components/data/semantic-orderbook-ladder";
import {
	evClass,
	evText,
	kickoffInfo,
	localTime,
	OddsButton,
	type PickableFixture,
	SELECTIONS,
	type Selection,
} from "../../components/had-quote-ui";
import { TableCell } from "../../components/ui/table";
import type { basketStore } from "../../lib/basket-store";
import { hasEligibleAnchorForEdge } from "../../lib/desk-filter";
import { formatFixtureScore, SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";

const ANCHOR_LABELS: Record<string, string> = {
	pinnacle: "平博锚",
	crown_fallback: "皇冠锚",
	sbobet_fallback: "利记锚",
	soft_only: "仅软书",
	missing: "仅观察（无尖锐锚）",
	none: "仅观察（无尖锐锚）",
};

const TIER_BADGES: Record<string, string> = {
	tier1: "T1",
	corpus_secondary: "C15",
	non_core: "次级",
};

export function EvSpan({ value, allowProfit }: { value: number | null | undefined; allowProfit: boolean }) {
	if (value === null || value === undefined) return <span className="mr-1.5 text-muted-foreground">—</span>;
	const cls = value > 0.002 && !allowProfit ? "text-muted-foreground" : evClass(value);
	return <span className={`mr-1.5 ${cls}`}>{evText(value)}</span>;
}

function stalenessText(minutes: number): string {
	if (minutes < 60) return `${minutes}m`;
	if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h${minutes % 60 > 0 ? `${minutes % 60}m` : ""}`;
	return `${Math.floor(minutes / (24 * 60))}d`;
}

export function selectionMicroLabel(sel: string | null | undefined): string | undefined {
	if (!sel) return undefined;
	const lower = sel.toLowerCase();
	if (lower === "h") return "主";
	if (lower === "d") return "平";
	if (lower === "a") return "客";
	return sel;
}

export function FairProbCell({ fixture }: { fixture: TodayFixture }) {
	const fp = fixture.fair_prob;
	const anchor = fixture.anchor_tier ?? "missing";
	const observeOnly =
		fixture.ev_interval?.reject_reason === "non_core_missing_sharp_anchor" ||
		anchor === "missing" ||
		anchor === "none" ||
		anchor === "soft_only";
	return (
		<div className={`space-y-0.5 text-xs ${TABULAR_NUMS}`} data-testid={`fair-prob-cell-${fixture.fixture_id}`}>
			{fp ? (
				<span className="font-mono text-foreground">
					{((fp.h ?? 0) * 100).toFixed(0)}/{((fp.d ?? 0) * 100).toFixed(0)}/{((fp.a ?? 0) * 100).toFixed(0)}
				</span>
			) : fixture.eu_prob ? (
				<span className="font-mono text-muted-foreground">
					{((fixture.eu_prob.h ?? 0) * 100).toFixed(0)}/{((fixture.eu_prob.d ?? 0) * 100).toFixed(0)}/
					{((fixture.eu_prob.a ?? 0) * 100).toFixed(0)}
				</span>
			) : (
				<span className="text-muted-foreground">—</span>
			)}
			<div className="flex flex-wrap items-center gap-1">
				<span
					data-testid={`anchor-badge-${fixture.fixture_id}`}
					className={
						observeOnly
							? "rounded border border-border bg-surface-2 px-1 text-[10px] text-muted-foreground"
							: "rounded bg-info/10 px-1 text-[10px] text-info"
					}
				>
					{observeOnly ? "仅观察（无尖锐锚）" : (ANCHOR_LABELS[anchor] ?? anchor)}
				</span>
				{fixture.ev_interval?.sigma_p != null ? (
					<span className="font-mono text-[10px] text-muted-foreground">
						σ {(fixture.ev_interval.sigma_p * 100).toFixed(1)}%
					</span>
				) : null}
			</div>
		</div>
	);
}

export function VenueBadges({ fixture }: { fixture: TodayFixture }) {
	const hasSporttery = fixture.sporttery_listing != null;
	const isSingle = Boolean(fixture.sporttery_listing?.is_single);
	const poolCount = fixture.pool_listings?.length ?? 0;
	const hasPm = fixture.polymarket_listing != null;
	return (
		<div className="flex flex-wrap items-center gap-1 text-[10px]" data-testid={`venue-badges-${fixture.fixture_id}`}>
			{hasSporttery ? (
				<span className="rounded border border-border bg-surface-2 px-1 py-0.5 font-medium text-foreground">
					彩{fixture.sporttery_listing?.match_code ? ` ${fixture.sporttery_listing.match_code}` : ""}
				</span>
			) : null}
			{isSingle ? <span className="rounded border border-info/40 bg-info/10 px-1 py-0.5 text-info">单</span> : null}
			{poolCount > 0 ? (
				<span className="rounded border border-border bg-surface-1 px-1 py-0.5 text-muted-foreground">
					池{poolCount > 1 ? `×${poolCount}` : ""}
				</span>
			) : null}
			{hasPm ? (
				<span className="rounded border border-border bg-surface-2 px-1 py-0.5 font-medium text-foreground">PM</span>
			) : null}
			{!hasSporttery && poolCount === 0 && !hasPm ? (
				<span className="rounded border border-dashed border-border px-1 py-0.5 text-muted-foreground">纯基准</span>
			) : null}
		</div>
	);
}

export function StaleDriftCell({ fixture }: { fixture: TodayFixture }) {
	const stale = fixture.stale_line;
	if (!stale) return <span className="text-xs text-muted-foreground">—</span>;
	const driftVal = stale.drift;
	return (
		<div
			data-testid={`stale-drift-cell-${fixture.fixture_id}`}
			className={`space-y-0.5 text-xs ${TABULAR_NUMS}`}
			title={`竞彩定格 ${localTime(stale.jc_last_move)}`}
		>
			<span className={stale.minutes_since_move >= 180 ? "font-medium text-warning" : "text-muted-foreground"}>
				定格 {stalenessText(stale.minutes_since_move)}
			</span>
			{driftVal != null && stale.drift_selection ? (
				<div className="text-[11px]">
					{SELECTION_LABELS[stale.drift_selection] ?? stale.drift_selection}{" "}
					<span className={Math.abs(driftVal) >= 0.02 ? "font-medium text-warning" : "text-muted-foreground"}>
						{driftVal >= 0 ? "+" : ""}
						{(driftVal * 100).toFixed(1)}%
					</span>
				</div>
			) : null}
		</div>
	);
}

export interface TapeRowRenderContext {
	fixture: TodayFixture;
	effectiveNow: number;
	now: number;
	asOf: string | undefined;
	canPick: boolean;
	isDualDock: boolean;
	secondaryColClass: string;
	legs: readonly { fixture_id: number; selection: string }[];
	hhadLegs: ReturnType<typeof basketStore.getSnapshot>["hhadLegs"];
	pick: (fixture: PickableFixture, selection: Selection, value: number) => void;
}

export function CrossVenueRowCells({ ctx }: { ctx: TapeRowRenderContext }) {
	const { fixture, effectiveNow, asOf, canPick, isDualDock, secondaryColClass, legs, pick } = ctx;
	const score = formatFixtureScore(fixture);
	const cd = kickoffInfo(fixture.kickoff_utc, effectiveNow);
	const pm = fixture.polymarket_listing;
	const evInt = fixture.ev_interval;
	const isTrap = fixture.adverse_selection_trap === true;
	return (
		<>
			<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-xs text-muted-foreground`}>
				<div>
					{localTime(fixture.kickoff_utc)}
					{score ? (
						<span className="ml-1">{score.isVoid ? "取消" : "完场"}</span>
					) : cd.passed ? (
						<span className="ml-1 text-warning">已开赛</span>
					) : null}
				</div>
				<div className="flex items-center gap-1">
					<span>{fixture.competition}</span>
					<span className="rounded border border-border px-1 text-[10px]">
						{TIER_BADGES[fixture.competition_liquidity_tier] ?? fixture.tier}
					</span>
				</div>
			</TableCell>
			<TableCell className={secondaryColClass}>
				<VenueBadges fixture={fixture} />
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
						className={`ml-1.5 rounded border border-border bg-surface-2 px-1.5 py-0.5 text-xs font-semibold ${TABULAR_NUMS}`}
					>
						{score.full}
					</span>
				) : null}
			</TableCell>
			<TableCell className={isDualDock ? "hidden" : undefined}>
				<FairProbCell fixture={fixture} />
			</TableCell>
			<TableCell className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
				{fixture.sporttery_listing ? (
					<div className="space-y-1">
						<div className="flex gap-1">
							{SELECTIONS.map((sel) => (
								<OddsButton
									key={sel}
									fixture={fixture}
									selection={sel}
									value={fixture.jc_odds[sel]}
									selected={legs.some((l) => l.fixture_id === fixture.fixture_id && l.selection === sel)}
									disabled={!canPick}
									onPick={pick}
									testid={`pick-${fixture.fixture_id}-${sel}`}
								/>
							))}
						</div>
						{evInt ? (
							<EvIntervalBar
								compact
								evPoint={evInt.ev_point}
								evLower={evInt.ev_lower}
								evUpper={evInt.ev_upper}
								eligible={evInt.eligible && !isTrap}
								adverseSelectionTrap={isTrap || evInt.adverse_selection_trap}
							/>
						) : null}
					</div>
				) : (
					<span className="text-xs text-muted-foreground">非国彩场</span>
				)}
			</TableCell>
			<TableCell className={`${secondaryColClass} text-xs ${TABULAR_NUMS}`}>
				{pm ? (
					<div className="space-y-0.5">
						<div className="flex items-center gap-1.5">
							<span className="font-mono text-foreground">
								{pm.vwap_500_price != null ? pm.vwap_500_price.toFixed(3) : "—"}
							</span>
							<span className="text-[10px] text-muted-foreground">{pm.best_side_label ?? ""}</span>
						</div>
						<div className="flex items-center gap-1.5">
							<span
								className={
									pm.comparable_to_90m_had
										? "rounded border border-info/40 bg-info/10 px-1 text-[10px] text-info"
										: "rounded border border-warning/40 bg-warning/10 px-1 text-[10px] text-warning"
								}
							>
								{pm.comparable_to_90m_had ? "90m_3way" : pm.primary_semantics}
							</span>
							{pm.comparable_to_90m_had && pm.net_edge_500 != null ? (
								<span
									className={
										pm.net_edge_500 > 0 && hasEligibleAnchorForEdge(fixture)
											? "font-medium text-profit"
											: "text-muted-foreground"
									}
								>
									{pm.net_edge_500 >= 0 ? "+" : ""}
									{(pm.net_edge_500 * 100).toFixed(1)}pp
								</span>
							) : null}
						</div>
					</div>
				) : (
					<span className="text-muted-foreground">—</span>
				)}
			</TableCell>
			<TableCell className={secondaryColClass}>
				<div className="flex items-center gap-2">
					<DualTrajectorySpark
						points={fixture.trajectory_24h ?? []}
						selectionLabel={selectionMicroLabel(fixture.trajectory_selection)}
					/>
					<StaleDriftCell fixture={fixture} />
				</div>
			</TableCell>
		</>
	);
}

export function PolymarketRowCells({ ctx }: { ctx: TapeRowRenderContext }) {
	const { fixture, asOf } = ctx;
	const pm = fixture.polymarket_listing;
	return (
		<>
			<TableCell className={`${TABULAR_NUMS} whitespace-nowrap text-xs text-muted-foreground`}>
				<div>{localTime(fixture.kickoff_utc)}</div>
				<div>{fixture.competition}</div>
			</TableCell>
			<TableCell className="whitespace-nowrap font-medium">
				<Link
					to="/fixtures/$id"
					params={{ id: String(fixture.fixture_id) }}
					search={asOf ? { asOf } : {}}
					className="text-foreground underline-offset-2 hover:text-primary hover:underline"
				>
					{fixture.home_team} vs {fixture.away_team}
				</Link>
			</TableCell>
			<TableCell>
				<span
					className={
						pm?.comparable_to_90m_had
							? "rounded border border-info/40 bg-info/10 px-1.5 py-0.5 text-[11px] font-medium text-info"
							: "rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-[11px] font-medium text-warning"
					}
				>
					{pm?.comparable_to_90m_had ? "90m_3way · 可对标" : `${pm?.primary_semantics ?? "unmapped_rule"} · 语义隔离`}
				</span>
			</TableCell>
			<TableCell>
				<FairProbCell fixture={fixture} />
			</TableCell>
			<TableCell className={`text-xs ${TABULAR_NUMS}`}>
				<span className="font-mono font-medium text-foreground">
					{pm?.vwap_500_price != null ? pm.vwap_500_price.toFixed(4) : "—"}
				</span>
				{pm?.best_side_label ? (
					<span className="ml-1.5 text-[11px] text-muted-foreground">{pm.best_side_label}</span>
				) : null}
			</TableCell>
			<TableCell className={`font-mono text-xs ${TABULAR_NUMS}`}>
				{pm ? `$${Math.round(pm.total_top5_depth_usdc ?? 0).toLocaleString("en-US")}` : "—"}
			</TableCell>
			<TableCell className={`font-mono text-xs ${TABULAR_NUMS}`}>
				{pm?.comparable_to_90m_had && pm.net_edge_500 != null ? (
					<span
						className={
							pm.net_edge_500 > 0 && hasEligibleAnchorForEdge(fixture)
								? "font-medium text-profit"
								: "text-muted-foreground"
						}
					>
						{pm.net_edge_500 >= 0 ? "+" : ""}
						{(pm.net_edge_500 * 100).toFixed(2)}pp
					</span>
				) : (
					<span className="text-warning">—（隔离）</span>
				)}
			</TableCell>
			<TableCell className={`text-xs ${TABULAR_NUMS}`}>
				{pm ? (
					<span className="rounded border border-border bg-card px-1.5 py-0.5 text-[11px]">
						{formatLagBadge(pm.lag_seconds, pm.lag_status)}
					</span>
				) : (
					"—"
				)}
			</TableCell>
		</>
	);
}
