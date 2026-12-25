/**
 * EvIntervalBar — 不确定度收缩区间条 [EV_lower, EV_upper]（Ticket 16 / Rule U2）。
 *
 * 双层语义色防火墙（U2 硬不变量）：
 * 仅当同时满足 ``eligible === true && evLower > 0 && !adverseSelectionTrap`` 时，
 * 才允许渲染 ``--profit`` 正边际强调色；点估计为正但 ``evLower <= 0``、未过
 * 资格或命中逆向保护拒单时，一律渲染中性前景色（绝不亮绯红诱饵）。
 */

export interface EvIntervalBarProps {
	evPoint: number;
	evLower: number;
	evUpper: number;
	eligible: boolean;
	adverseSelectionTrap?: boolean;
	label?: string;
	compact?: boolean;
}

const SCALE_HALF_SPAN = 0.25; // ±25% 视觉量程（超出部分截断至两端）

export function isQualifiedPositiveEv({
	eligible,
	evLower,
	adverseSelectionTrap = false,
}: {
	eligible: boolean;
	evLower: number;
	adverseSelectionTrap?: boolean;
}): boolean {
	return eligible && !adverseSelectionTrap && evLower > 0;
}

function toPctPos(ev: number): number {
	const clamped = Math.max(-SCALE_HALF_SPAN, Math.min(SCALE_HALF_SPAN, ev));
	return ((clamped + SCALE_HALF_SPAN) / (2 * SCALE_HALF_SPAN)) * 100;
}

function formatSignedPct(value: number): string {
	return `${value >= 0 ? "+" : ""}${(value * 100).toFixed(1)}%`;
}

export function EvIntervalBar({
	evPoint,
	evLower,
	evUpper,
	eligible,
	adverseSelectionTrap = false,
	label,
	compact = false,
}: EvIntervalBarProps) {
	const qualifiedPositive = isQualifiedPositiveEv({ eligible, evLower, adverseSelectionTrap });
	const leftPct = toPctPos(Math.min(evLower, evUpper));
	const rightPct = toPctPos(Math.max(evLower, evUpper));
	const pointPct = toPctPos(evPoint);
	const widthPct = Math.max(2, rightPct - leftPct);

	const toneText = qualifiedPositive
		? "text-profit font-medium"
		: adverseSelectionTrap
			? "text-warning"
			: "text-muted-foreground";
	const toneBar = qualifiedPositive
		? "bg-profit/70"
		: adverseSelectionTrap
			? "bg-warning/50"
			: "bg-muted-foreground/35";
	const toneDot = qualifiedPositive ? "bg-profit" : "bg-muted-foreground";

	return (
		<div
			data-testid="ev-interval-bar"
			data-qualified-positive={qualifiedPositive ? "true" : "false"}
			className={compact ? "flex min-w-[110px] flex-col gap-0.5" : "flex min-w-[148px] flex-col gap-1"}
		>
			<div className="flex items-baseline justify-between gap-2 text-xs tabular-nums">
				<span className={toneText}>
					{label ? `${label} ` : ""}
					{formatSignedPct(evLower)}
				</span>
				<span className="text-[11px] text-muted-foreground">
					[{formatSignedPct(evPoint)} · {formatSignedPct(evUpper)}]
				</span>
			</div>
			<div className="relative h-2 w-full rounded-full bg-muted" aria-hidden="true">
				<div className="absolute top-0 bottom-0 left-1/2 w-px bg-border" />
				<div
					className={`absolute top-0.5 bottom-0.5 rounded-full ${toneBar}`}
					style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
				/>
				<div
					className={`absolute top-1/2 h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full ${toneDot}`}
					style={{ left: `${pointPct}%` }}
				/>
			</div>
		</div>
	);
}
