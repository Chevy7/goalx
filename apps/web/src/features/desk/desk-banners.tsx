import { Link } from "@tanstack/react-router";
import type { NoCandidateAttribution, PoolPeriod } from "../../api/types";
import { TABULAR_NUMS } from "../../lib/ui";

const HIGH_ROLLOVER_THRESHOLD_CNY = 15_000_000;

export function DeskEmptyStateBanner({ attribution }: { attribution: NoCandidateAttribution | undefined }) {
	if (!attribution || attribution.empty_state_kind === "has_candidates") {
		return null;
	}
	if (attribution.empty_state_kind === "engineering_blocked") {
		const reasons = attribution.blocking_reasons ?? [];
		return (
			<div
				data-testid="desk-empty-blocked"
				role="status"
				className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warning/50 bg-warning/10 px-3 py-2 text-xs text-foreground"
			>
				<div className="space-y-0.5">
					<p className="font-medium">工程阻断零单（非精算无机会）</p>
					<p className={`text-muted-foreground ${TABULAR_NUMS}`}>
						{reasons.length > 0 ? `阻断原因：${reasons.join(" · ")}` : "数据采集、尖锐锚或校准工件未就绪"}
					</p>
				</div>
				<Link
					to="/ops"
					search={{ tab: "sentinel" }}
					data-testid="desk-empty-ops-link"
					className="shrink-0 rounded-md border border-warning/60 bg-card px-2.5 py-1 font-medium text-foreground hover:bg-muted"
				>
					前往语料与哨兵排查
				</Link>
			</div>
		);
	}
	const bestEvText =
		attribution.best_ev_lower !== null && attribution.best_ev_lower !== undefined
			? `${attribution.best_ev_lower >= 0 ? "+" : ""}${(attribution.best_ev_lower * 100).toFixed(2)}%`
			: "—";
	const gapText =
		attribution.closest_threshold_gap !== null && attribution.closest_threshold_gap !== undefined
			? `${(attribution.closest_threshold_gap * 100).toFixed(2)}pp`
			: "—";
	return (
		<div
			data-testid="desk-empty-valid-no-edge"
			role="status"
			className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-xs text-foreground"
		>
			<div className="space-y-0.5">
				<p className="font-medium">精算有效空仓（纪律持币，无正期望机会）</p>
				<p className={`text-muted-foreground ${TABULAR_NUMS}`}>
					已定价 {attribution.priced_fixture_count ?? 0} 场 · 最高 EV_lower {bestEvText} · 距出手门槛最近差值 {gapText}
				</p>
			</div>
		</div>
	);
}

export function HighRolloverBanner({ period }: { period: PoolPeriod | undefined }) {
	if (!period) return null;
	const rolloverIn = period.state?.rollover_in ?? 0;
	const bonusYuan = period.bonus_yuan ?? 0;
	if (rolloverIn < HIGH_ROLLOVER_THRESHOLD_CNY && bonusYuan <= 0) {
		return null;
	}
	const rolloverWan = (rolloverIn / 10_000).toFixed(1);
	const bonusWan = bonusYuan > 0 ? ` · 派奖 ¥${(bonusYuan / 10_000).toFixed(0)} 万` : "";
	return (
		<div
			data-testid="desk-high-rollover-banner"
			role="status"
			className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/50 bg-primary/10 px-3 py-2 text-xs text-foreground"
		>
			<div className="space-y-0.5">
				<p className="font-medium">高滚存战役期 · 14场 第 {period.period_no} 期</p>
				<p className={`text-muted-foreground ${TABULAR_NUMS}`}>
					上期滚存结转 ¥{rolloverWan} 万{bonusWan}
				</p>
			</div>
			<Link
				to="/desk"
				search={{ view: "pool", poolGame: "ttt14_pick9" }}
				data-testid="desk-high-rollover-link"
				className="shrink-0 rounded-md bg-primary px-2.5 py-1 font-medium text-primary-foreground hover:opacity-90"
			>
				一键进入彩池优化器
			</Link>
		</div>
	);
}
