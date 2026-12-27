/**
 * DualTrajectorySpark — 近 24h 尖锐锚 vs 竞彩隐含概率步进对比火花线（Ticket 16）。
 *
 * 纯 SVG 展示原语，配色仅引用 OKLCH 语义 CSS 变量（var(--chart-1) / var(--chart-2)）。
 */

export interface SparkPoint {
	t: string;
	sharp_prob?: number | null | undefined;
	jc_prob?: number | null | undefined;
}

export interface DualTrajectorySparkProps {
	points: readonly SparkPoint[];
	width?: number;
	height?: number;
	selectionLabel?: string | undefined;
}

function buildStepPath(coords: readonly { x: number; y: number }[]): string {
	if (coords.length === 0) return "";
	const first = coords[0];
	if (!first) return "";
	const parts = [`M ${first.x.toFixed(1)} ${first.y.toFixed(1)}`];
	for (let i = 1; i < coords.length; i++) {
		const cur = coords[i];
		if (!cur) continue;
		parts.push(`H ${cur.x.toFixed(1)} V ${cur.y.toFixed(1)}`);
	}
	return parts.join(" ");
}

export function DualTrajectorySpark({ points, width = 84, height = 24, selectionLabel }: DualTrajectorySparkProps) {
	const vals = points
		.flatMap((p) => [p.sharp_prob, p.jc_prob])
		.filter((v): v is number => v !== null && v !== undefined && Number.isFinite(v));
	const timestamps = points.map((p) => new Date(p.t).getTime());
	const validTs = timestamps.filter((t) => Number.isFinite(t));
	const useTimeAxis = validTs.length === points.length && validTs.length >= 2;
	const tMin = useTimeAxis ? Math.min(...validTs) : 0;
	const tSpan = useTimeAxis ? Math.max(1, Math.max(...validTs) - tMin) : Math.max(1, points.length - 1);

	const pad = 2;
	const xAt = (idx: number) => {
		const rawPos = useTimeAxis ? ((timestamps[idx] ?? tMin) - tMin) / tSpan : idx / Math.max(1, points.length - 1);
		return pad + rawPos * (width - 2 * pad);
	};
	const lo = vals.length > 0 ? Math.min(...vals) : 0;
	const hi = vals.length > 0 ? Math.max(...vals) : 1;
	const span = Math.max(0.02, hi - lo);
	const yAt = (v: number) => height - pad - ((v - lo) / span) * (height - 2 * pad);

	const sharpCoords = points.flatMap((p, idx) =>
		p.sharp_prob === null || p.sharp_prob === undefined || !Number.isFinite(p.sharp_prob)
			? []
			: [{ x: xAt(idx), y: yAt(p.sharp_prob) }],
	);
	const jcCoords = points.flatMap((p, idx) =>
		p.jc_prob === null || p.jc_prob === undefined || !Number.isFinite(p.jc_prob)
			? []
			: [{ x: xAt(idx), y: yAt(p.jc_prob) }],
	);

	if (points.length < 2 || (sharpCoords.length < 2 && jcCoords.length < 2)) {
		return (
			<span
				data-testid="dual-trajectory-spark-empty"
				style={{ width, height }}
				className="inline-flex items-center justify-center text-[11px] text-muted-foreground"
			>
				—
			</span>
		);
	}

	return (
		<span className="inline-flex items-center gap-1">
			{selectionLabel ? (
				<span
					data-testid="spark-direction-tag"
					className="rounded border border-border bg-surface-1 px-1 text-[10px] font-medium text-muted-foreground"
				>
					{selectionLabel}
				</span>
			) : null}
			<svg
				data-testid="dual-trajectory-spark"
				width={width}
				height={height}
				viewBox={`0 0 ${width} ${height}`}
				role="img"
				aria-label={`24小时${selectionLabel ?? "主胜"}尖锐锚与竞彩隐含概率对比火花线`}
				className="shrink-0 overflow-visible"
			>
				{sharpCoords.length >= 2 ? (
					<path d={buildStepPath(sharpCoords)} fill="none" stroke="var(--chart-1)" strokeWidth={1.5} />
				) : null}
				{jcCoords.length >= 2 ? (
					<path
						d={buildStepPath(jcCoords)}
						fill="none"
						stroke="var(--chart-2)"
						strokeWidth={1.5}
						strokeDasharray="3 2"
					/>
				) : null}
			</svg>
		</span>
	);
}
