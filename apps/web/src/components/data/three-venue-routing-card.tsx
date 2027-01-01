import type { ThreeVenueRouting } from "../../api/types";
import { TABULAR_NUMS } from "../../lib/ui";

type SelectionTripleInput = NonNullable<ThreeVenueRouting["jingcai"]["had_odds"]>;

const VENUE_LABELS: Record<string, string> = {
	jingcai: "竞彩固定赔率",
	pool: "传统足彩奖池",
	polymarket: "Polymarket",
	none: "暂无优先场域",
};

const MAKER_STATUS_LABELS: Record<string, string> = {
	active_quoting: "可被动挂单",
	lineup_window_pull: "首发窗自动撤单",
	velocity_pull: "急跌自动撤单",
	unavailable: "暂不可挂单",
};

const SALE_STATE_LABELS: Record<string, string> = {
	on_sale: "在售",
	stopped: "已停售",
	not_listed: "未开列",
	unknown: "状态未知",
};

const ANTI_DRAW_LABELS: Record<string, string> = {
	anti_draw_split_30: "排平走两头 30",
	anti_draw_shield: "反排平护盾",
	neutral: "中性",
};

function fmtSignedPp(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const pp = value * 100;
	return `${pp >= 0 ? "+" : ""}${pp.toFixed(2)}pp`;
}

function fmtTriple(triple: SelectionTripleInput | null | undefined, digits = 2): string {
	if (!triple) return "—";
	const fmt = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toFixed(digits));
	return `${fmt(triple.h)} / ${fmt(triple.d)} / ${fmt(triple.a)}`;
}

/**
 * Pure presentational card comparing one fixture across Jingcai (vs house),
 * Traditional Pool (vs crowd), and Polymarket (microstructure) — Ex-E10.
 * Zero React Query, zero write controls.
 */
export function ThreeVenueRoutingCard({
	routing,
	compact = false,
}: {
	routing: ThreeVenueRouting | null | undefined;
	compact?: boolean | undefined;
}) {
	if (!routing) {
		return (
			<div
				data-testid="three-venue-routing-empty"
				className="rounded-lg border border-dashed border-border p-3 text-xs text-muted-foreground"
			>
				暂无三场域策略路由对照数据
			</div>
		);
	}

	const primaryVenue = routing.recommended_primary_venue;
	const jingcaiBadge =
		SALE_STATE_LABELS[routing.jingcai.sale_state ?? ""] ?? (routing.jingcai.listed ? "已开列" : "未开列");
	const makerBadge = MAKER_STATUS_LABELS[routing.polymarket.maker_status] ?? routing.polymarket.maker_status;
	const antiDrawLabel = routing.pool.anti_draw_verdict
		? (ANTI_DRAW_LABELS[routing.pool.anti_draw_verdict] ?? routing.pool.anti_draw_verdict)
		: null;
	const hasPositiveCrossPoolAdvantage =
		routing.jingcai.cross_pool_advantage_yuan !== null &&
		routing.jingcai.cross_pool_advantage_yuan !== undefined &&
		routing.jingcai.cross_pool_advantage_yuan > 0;

	return (
		<section
			aria-label="三场域策略路由对照"
			data-testid="three-venue-routing-card"
			className="space-y-2.5 rounded-lg border border-border bg-card p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<h3 className={compact ? "text-xs font-medium text-foreground" : "text-sm font-medium text-foreground"}>
						三场域策略路由对照（只读）
					</h3>
					<span
						data-testid="routing-primary-venue"
						className="rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] font-medium text-foreground"
					>
						首选：{VENUE_LABELS[primaryVenue] ?? primaryVenue}
					</span>
				</div>
				{!compact && routing.summary_reason ? (
					<span className="text-xs text-muted-foreground">{routing.summary_reason}</span>
				) : null}
			</div>

			<div className={compact ? "grid grid-cols-1 gap-2" : "grid grid-cols-1 gap-2.5 md:grid-cols-3"}>
				{/* 1. Jingcai */}
				<div
					data-testid="routing-card-jingcai"
					className={`space-y-1.5 rounded-md border p-2.5 text-xs ${
						primaryVenue === "jingcai" ? "border-primary bg-surface-1" : "border-border bg-surface-1"
					}`}
				>
					<div className="flex items-center justify-between gap-1.5">
						<span className="font-medium text-foreground">竞彩 · 对庄固定赔率</span>
						<span
							className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
								routing.jingcai.sale_state === "on_sale"
									? "border border-sale-open/40 bg-sale-open/10 text-sale-open"
									: "border border-border bg-surface-2 text-muted-foreground"
							}`}
						>
							{jingcaiBadge}
						</span>
					</div>
					{routing.jingcai.listed ? (
						<div className={`space-y-1 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
							<p>
								HAD：{fmtTriple(routing.jingcai.had_odds)}
								{routing.jingcai.is_single ? " · 单关" : " · 非单固"}
							</p>
							{routing.jingcai.cross_pool_route === "dominant_synthetic_route" ? (
								<p
									className={hasPositiveCrossPoolAdvantage ? "font-medium text-profit" : "font-medium text-foreground"}
									data-testid="routing-cross-pool-badge"
								>
									跨池合成占优 +{routing.jingcai.cross_pool_advantage_yuan?.toFixed(2) ?? "—"} 元/百元
								</p>
							) : null}
							<p className="text-foreground">{routing.jingcai.parlay_advice ?? routing.jingcai.note}</p>
						</div>
					) : (
						<p className="text-[11px] text-muted-foreground">{routing.jingcai.note}</p>
					)}
				</div>

				{/* 2. Traditional Pool */}
				<div
					data-testid="routing-card-pool"
					className={`space-y-1.5 rounded-md border p-2.5 text-xs ${
						primaryVenue === "pool" ? "border-primary bg-surface-1" : "border-border bg-surface-1"
					}`}
				>
					<div className="flex items-center justify-between gap-1.5">
						<span className="font-medium text-foreground">传统足彩 · 对人奖池</span>
						<span className="rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] text-muted-foreground">
							{routing.pool.listed
								? `${(routing.pool.games ?? []).join("/")} ${routing.pool.period_no ?? ""}`.trim()
								: "未入期"}
						</span>
					</div>
					{routing.pool.listed ? (
						<div className={`space-y-1 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
							<div className="flex flex-wrap items-center gap-1">
								{antiDrawLabel ? (
									<span
										data-testid="routing-pool-antidraw"
										className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
											routing.pool.anti_draw_verdict === "anti_draw_split_30"
												? "border border-info/40 bg-info/10 text-info"
												: routing.pool.anti_draw_verdict === "anti_draw_shield"
													? "border border-warning/40 bg-warning/10 text-warning"
													: "border border-border bg-surface-2 text-muted-foreground"
										}`}
									>
										{antiDrawLabel}
										{routing.pool.recommended_digit_code ? ` (${routing.pool.recommended_digit_code})` : ""}
									</span>
								) : null}
								{routing.pool.is_ghost_favorite ? (
									<span
										data-testid="routing-pool-ghost"
										className="rounded border border-destructive/40 bg-destructive/10 px-1.5 py-0.5 text-[10px] font-medium text-destructive"
									>
										虚热鬼场
									</span>
								) : null}
							</div>
							{routing.pool.p_over_s ? <p>p/s 价值比：{fmtTriple(routing.pool.p_over_s)}</p> : null}
							<p className="text-foreground">{routing.pool.advice ?? routing.pool.note}</p>
						</div>
					) : (
						<p className="text-[11px] text-muted-foreground">{routing.pool.note}</p>
					)}
				</div>

				{/* 3. Polymarket */}
				<div
					data-testid="routing-card-polymarket"
					className={`space-y-1.5 rounded-md border p-2.5 text-xs ${
						primaryVenue === "polymarket" ? "border-primary bg-surface-1" : "border-border bg-surface-1"
					}`}
				>
					<div className="flex items-center justify-between gap-1.5">
						<span className="font-medium text-foreground">Polymarket · 微观结构</span>
						<span
							data-testid="routing-pm-maker-status"
							className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
								routing.polymarket.maker_status === "lineup_window_pull" ||
								routing.polymarket.maker_status === "velocity_pull"
									? "border border-warning/40 bg-warning/10 text-warning"
									: "border border-border bg-surface-2 text-muted-foreground"
							}`}
						>
							{makerBadge}
						</span>
					</div>
					{routing.polymarket.listed ? (
						<div className={`space-y-1 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
							<p>
								语义：{routing.polymarket.primary_semantics ?? "—"}
								{routing.polymarket.best_channel ? ` · ${routing.polymarket.best_channel}` : ""}
							</p>
							<p>
								净边际(500)：
								<span className="font-medium text-foreground">{fmtSignedPp(routing.polymarket.net_edge_500)}</span>
								{" · "}
								时滞：
								{routing.polymarket.lag_seconds !== null && routing.polymarket.lag_seconds !== undefined
									? `${routing.polymarket.lag_seconds.toFixed(1)}s`
									: routing.polymarket.lag_status}
							</p>
							{routing.polymarket.merge_arb_edge !== null &&
							routing.polymarket.merge_arb_edge !== undefined &&
							routing.polymarket.merge_arb_edge > 0 ? (
								<p className="font-medium text-profit" data-testid="routing-pm-merge-arb">
									三向合并套利 {fmtSignedPp(routing.polymarket.merge_arb_edge)}
								</p>
							) : null}
							<p className="text-foreground">{routing.polymarket.note}</p>
						</div>
					) : (
						<p className="text-[11px] text-muted-foreground">{routing.polymarket.note}</p>
					)}
				</div>
			</div>
		</section>
	);
}
