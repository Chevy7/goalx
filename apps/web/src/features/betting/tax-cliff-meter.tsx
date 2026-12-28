import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ShieldAlert } from "lucide-react";
import { evaluateTaxCliff, type TaxCliffEvaluation } from "../../api/goalx";
import { taxCliffKey } from "../../lib/query-keys";
import { TABULAR_NUMS } from "../../lib/ui";

const SCALE_MAX = 15_000;
const TAX_FREE_PCT = (10_000 / SCALE_MAX) * 100;
const DEAD_ZONE_PCT = (2_500 / SCALE_MAX) * 100;
const ABOVE_PCT = 100 - TAX_FREE_PCT - DEAD_ZONE_PCT;

function clampPointer(prize: number): number {
	return Math.max(0, Math.min(100, (prize / SCALE_MAX) * 100));
}

function zoneLabel(zone: TaxCliffEvaluation["zone"]): string {
	if (zone === "dead_zone") return "20% 扣税死区";
	if (zone === "above_cliff") return "跨阶应税区";
	return "免税安全区";
}

function formatEv(value: number | null | undefined): string {
	if (value === null || value === undefined) return "—";
	const pct = value * 100;
	return `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

export interface TaxCliffMeterProps {
	legOdds: number[];
	authoritative?: TaxCliffEvaluation | null;
	stake: number;
	sameGroupExistingPrize?: number;
	conservativeProb?: number | null;
	mode?: "paper" | "live";
	taxGroup?: string;
	overrideAccepted?: boolean;
	onOverrideChange?: (accepted: boolean) => void;
	onSnapToCap?: (cap: number) => void;
	compact?: boolean;
}

/**
 * 计税组万元税阶悬崖仪（Ticket 11 / D-4 / Rule U4）。
 *
 * 所有税额、免税硬帽、死区判定与最低可买赔率红线均由后端
 * POST /api/v1/tax-cliff/evaluate 单一权威输出，前端仅负责呈现与吸附交互。
 */
export function TaxCliffMeter({
	legOdds,
	stake,
	sameGroupExistingPrize = 0,
	conservativeProb = null,
	mode,
	taxGroup,
	overrideAccepted = false,
	authoritative,
	onOverrideChange,
	onSnapToCap,
	compact = false,
}: TaxCliffMeterProps) {
	const validOdds = legOdds.length > 0 && legOdds.every((o) => Number.isFinite(o) && o > 1);
	const isEvenOrZero =
		Number.isFinite(stake) && stake >= 0 && (stake === 0 || (stake >= 2 && Number.isInteger(stake) && stake % 2 === 0));
	const enabled = validOdds && isEvenOrZero;

	const query = useQuery({
		queryKey: taxCliffKey({
			leg_odds: legOdds,
			stake,
			same_group_existing_prize: sameGroupExistingPrize,
			conservative_prob: conservativeProb,
		}),
		queryFn: () =>
			evaluateTaxCliff({
				leg_odds: legOdds,
				stake,
				same_group_existing_prize: sameGroupExistingPrize,
				conservative_prob: conservativeProb ?? null,
			}),
		enabled: enabled && authoritative === undefined,
		staleTime: 10_000,
	});

	if (!validOdds) {
		return null;
	}

	if (!isEvenOrZero) {
		return (
			<div
				data-testid="tax-cliff-invalid-stake"
				className="rounded-md border border-warning/40 bg-warning/10 p-2.5 text-xs text-foreground"
			>
				注额须为 ¥2 的偶数整数倍（当前：{stake}）。
			</div>
		);
	}

	if (authoritative === null) return <p className="text-muted-foreground">待整票核价</p>;
	if (!authoritative && query.isPending) {
		return (
			<div
				data-testid="tax-cliff-loading"
				className="rounded-md border border-border bg-card p-2.5 text-xs text-muted-foreground"
			>
				税阶评估中…
			</div>
		);
	}

	const data = authoritative ?? query.data;
	if ((!authoritative && query.isError) || !data) {
		return (
			<div
				data-testid="tax-cliff-error"
				className="rounded-md border border-border bg-card p-2.5 text-xs text-muted-foreground"
			>
				税阶评估服务暂不可用，提交前请人工确认单票潜在兑付 ≤ ¥10,000。
			</div>
		);
	}

	const pointerPct = clampPointer(data.combined_gross_prize);
	const isDead = data.zone === "dead_zone";
	const isAbove = data.zone === "above_cliff";

	return (
		<section
			aria-label="计税组税阶悬崖仪"
			data-testid="tax-cliff-meter"
			data-zone={data.zone}
			className={`space-y-2 rounded-md border p-2.5 text-xs ${
				isDead
					? "border-destructive bg-destructive/10"
					: isAbove
						? "border-warning bg-warning/10"
						: "border-border bg-card"
			}`}
		>
			<div className="flex items-center justify-between gap-2">
				<span className="inline-flex items-center gap-1 font-medium text-foreground">
					{isDead ? (
						<ShieldAlert className="size-3.5 text-destructive" aria-hidden="true" />
					) : isAbove ? (
						<AlertTriangle className="size-3.5 text-warning" aria-hidden="true" />
					) : (
						<CheckCircle2 className="size-3.5 text-success" aria-hidden="true" />
					)}
					<span>税阶悬崖仪 · {zoneLabel(data.zone)}</span>
				</span>
				<span className={`font-mono font-medium ${TABULAR_NUMS}`} data-testid="tax-cliff-combined-prize">
					¥{data.combined_gross_prize.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
				</span>
			</div>

			{/* 3-zone visual scale: ¥0–¥10k safe, ¥10k–¥12.5k diagonal dead zone, >¥12.5k above */}
			<div
				className="relative h-3 w-full overflow-hidden rounded-full border border-border bg-surface-0"
				aria-hidden="true"
			>
				<div className="absolute inset-y-0 left-0 bg-success/30" style={{ width: `${TAX_FREE_PCT}%` }} />
				<div
					className="absolute inset-y-0 bg-destructive/45"
					style={{
						left: `${TAX_FREE_PCT}%`,
						width: `${DEAD_ZONE_PCT}%`,
						backgroundImage:
							"repeating-linear-gradient(45deg, transparent, transparent 3px, var(--border) 3px, var(--border) 6px)",
					}}
				/>
				<div
					className="absolute inset-y-0 bg-warning/35"
					style={{ left: `${TAX_FREE_PCT + DEAD_ZONE_PCT}%`, width: `${ABOVE_PCT}%` }}
				/>
				<div
					data-testid="tax-cliff-pointer"
					className="absolute inset-y-0 w-1 -translate-x-1/2 rounded-full bg-foreground"
					style={{ left: `${pointerPct}%` }}
				/>
			</div>
			<div className={`flex justify-between text-[10px] text-muted-foreground ${TABULAR_NUMS}`}>
				<span>¥0</span>
				<span>¥10,000 免税线</span>
				<span>¥12,500</span>
			</div>

			{mode === "live" || sameGroupExistingPrize > 0 ? (
				<p
					data-testid="tax-cliff-headroom"
					className={`rounded border border-border/60 bg-surface-1 px-2 py-1 text-[11px] text-muted-foreground ${TABULAR_NUMS}`}
				>
					{taxGroup ? `计税组 ${taxGroup} · ` : ""}当期免税桶已占{" "}
					<strong className="font-mono text-foreground">
						¥{sameGroupExistingPrize.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}
					</strong>
					{" · "}剩余安全额度{" "}
					<strong className="font-mono text-foreground">
						¥{Math.max(0, 10_000 - sameGroupExistingPrize).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}
					</strong>
				</p>
			) : mode === "paper" ? (
				<p
					data-testid="tax-cliff-headroom"
					className="rounded border border-border/60 bg-surface-1 px-2 py-1 text-[11px] text-muted-foreground"
				>
					纸面模拟 · 零真金占用（等额税阶预览）
				</p>
			) : null}

			<div className={`grid grid-cols-2 gap-1.5 rounded bg-surface-1/80 p-2 ${TABULAR_NUMS}`}>
				<div>
					<p className="text-[11px] text-muted-foreground">预估扣税 / 实得</p>
					<p className="font-mono font-medium text-foreground">
						¥{data.estimated_tax.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} / ¥
						{data.net_payout_after_tax.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
					</p>
				</div>
				<div className="text-right">
					<p className="text-[11px] text-muted-foreground">税后净期望</p>
					<p
						className={`font-mono font-medium ${
							data.after_tax_ev !== null && data.after_tax_ev < 0 ? "text-destructive" : "text-foreground"
						}`}
						data-testid="tax-cliff-after-tax-ev"
					>
						{formatEv(data.after_tax_ev)}
					</p>
				</div>
			</div>

			{!compact && (
				<div className={`flex items-center justify-between gap-2 text-[11px] ${TABULAR_NUMS}`}>
					<span className="text-muted-foreground">
						免税硬帽：
						<strong className="font-mono text-foreground">¥{data.tax_free_stake_cap.toLocaleString("zh-CN")}</strong>
					</span>
					<span className="text-muted-foreground" data-testid="tax-cliff-floor">
						最低赔率红线：
						<strong className="font-mono text-foreground">
							{data.walk_away_odds_floor !== null ? `≥ ${data.walk_away_odds_floor.toFixed(2)}` : "无概率快照"}
						</strong>
					</span>
				</div>
			)}

			{data.warning_message ? (
				<p
					data-testid="tax-cliff-warning"
					className={`text-[11px] leading-relaxed ${isDead ? "font-medium text-destructive" : "text-foreground"}`}
				>
					{data.warning_message}
				</p>
			) : null}

			{isDead && onSnapToCap && data.tax_free_stake_cap >= 2 ? (
				<button
					type="button"
					data-testid="tax-cliff-snap-cap"
					onClick={() => onSnapToCap(data.tax_free_stake_cap)}
					className={`w-full rounded-md bg-primary px-2.5 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90 ${TABULAR_NUMS}`}
				>
					一键吸附免税上限 (¥{data.tax_free_stake_cap.toLocaleString("zh-CN")})
				</button>
			) : null}

			{isAbove && onOverrideChange ? (
				<label
					className={`flex items-center gap-2 rounded border border-warning/50 bg-card px-2 py-1.5 text-[11px] text-foreground ${
						data.allow_cross_cliff_override ? "cursor-pointer" : "cursor-not-allowed opacity-60"
					}`}
				>
					<input
						type="checkbox"
						data-testid="tax-cliff-override-checkbox"
						disabled={!data.allow_cross_cliff_override}
						checked={data.allow_cross_cliff_override && overrideAccepted}
						onChange={(event) => onOverrideChange(event.target.checked)}
						className="accent-primary"
					/>
					<span>
						已知晓跨阶扣税风险
						{!data.allow_cross_cliff_override ? "（当前税后期望非正，已禁止放行）" : ""}
					</span>
				</label>
			) : null}
		</section>
	);
}
