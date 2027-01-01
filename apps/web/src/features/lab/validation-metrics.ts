import type { ClvReport, ForwardSkillReport, ValidationProgress } from "../../api/types";
import type { EChartsOption } from "../../components/charts/echarts";
import type { GlossaryId } from "../../lib/glossary";

export type ConditionProgress = ValidationProgress["conditions"][number];
export type YieldPoint = ValidationProgress["yield_curve"][number];

export function asNumber(value: unknown): number | null {
	return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function formatPct(value: number | null | undefined, digits = 1): string {
	return value === null || value === undefined ? "—" : `${(value * 100).toFixed(digits)}%`;
}

export function formatSigned(value: number | null | undefined, digits = 4): string {
	if (value === null || value === undefined) return "—";
	return `${value >= 0 ? "+" : ""}${value.toFixed(digits)}`;
}

export function formatSignedPct(value: number | null | undefined, digits = 2): string {
	if (value === null || value === undefined) return "—";
	return `${value >= 0 ? "+" : ""}${(value * 100).toFixed(digits)}%`;
}

export type ValidationVerdict = {
	achieved: number;
	total: number;
	unmet: string[];
	fullSeason: ConditionProgress | null;
};

export function validationVerdict(conditions: readonly ConditionProgress[]): ValidationVerdict {
	const core = conditions.filter((condition) => condition.key !== "full_season");
	return {
		achieved: core.filter((condition) => condition.achieved).length,
		total: core.length,
		unmet: core.filter((condition) => !condition.achieved).map((condition) => condition.label),
		fullSeason: conditions.find((condition) => condition.key === "full_season") ?? null,
	};
}

export function verdictText(verdict: ValidationVerdict): string {
	if (verdict.total === 0) return "服务端暂未返回验证条件，无法下结论。";
	const base =
		verdict.total === 3
			? `纸面转真金三条件 ${verdict.achieved}/${verdict.total}`
			: `验证条件 ${verdict.achieved}/${verdict.total}`;
	return verdict.unmet.length === 0
		? `${base}——前瞻口径全部达成；整赛季窗口覆盖仍需独立验收。`
		: `${base}——还差：${verdict.unmet.join("；")}`;
}

export function yieldCurveOption(
	points: YieldPoint[],
	cumulativeColor: string,
	rollingColor: string,
	axisColor: string,
): EChartsOption {
	return {
		grid: { left: 8, right: 16, top: 28, bottom: 8, containLabel: true },
		tooltip: { trigger: "axis" },
		legend: { top: 0, textStyle: { color: axisColor, fontSize: 11 } },
		xAxis: {
			type: "category",
			data: points.map((point) => `#${point.index}`),
			axisLine: { lineStyle: { color: axisColor } },
			axisTick: { show: false },
			axisLabel: { color: axisColor, fontSize: 11 },
		},
		yAxis: {
			type: "value",
			axisLabel: { color: axisColor, fontSize: 11, formatter: (value: number) => `${Math.round(value * 100)}%` },
			splitLine: { lineStyle: { color: axisColor, opacity: 0.3 } },
		},
		series: [
			{
				name: "累计 yield",
				type: "line",
				data: points.map((point) => point.cumulative_yield),
				symbol: "none",
				lineStyle: { color: cumulativeColor, width: 2 },
				itemStyle: { color: cumulativeColor },
				markLine: {
					silent: true,
					symbol: "none",
					label: { show: false },
					lineStyle: { type: "dashed", color: axisColor },
					data: [{ yAxis: 0 }],
				},
			},
			{
				name: "滚动 100 注",
				type: "line",
				data: points.map((point) => point.rolling_yield ?? null),
				symbol: "none",
				lineStyle: { color: rollingColor, width: 2 },
				itemStyle: { color: rollingColor },
			},
		],
	};
}

export type MetricRow = {
	id: string;
	label: string;
	value: string;
	hint?: string;
	term?: GlossaryId;
};

const CLOSE_BASIS_LABELS: Record<string, string> = {
	pinnacle: "Pinnacle 主锚",
	betfair_ex: "Betfair 辅锚(扣佣)",
	consensus: "多书共识 fallback",
	legacy: "分层前共识(legacy)",
	mixed: "串关跨基准(mixed)",
};

export function clvMetricRows(clv: ClvReport): MetricRow[] {
	const rows: MetricRow[] = [];
	for (const [key, kind] of [
		["singles", "单关"],
		["parlay2", "2串1"],
	] as const) {
		for (const mode of ["paper", "live"] as const) {
			const stats = clv[key][mode] ?? { n_bets: 0 };
			rows.push({
				id: `${key}-${mode}`,
				label: `${kind} · ${mode === "paper" ? "纸面" : "真金"} beat rate`,
				term: "clv",
				value: formatPct(stats.beat_rate),
				hint: `n=${stats.n_bets} 注 · 平均 CLV ${formatSignedPct(stats.avg_clv)}（判读：≥60% 为门槛，正 = 买在好价）`,
			});
		}
	}

	const parts: string[] = [];
	for (const basis of ["pinnacle", "betfair_ex", "consensus", "legacy", "mixed"] as const) {
		const entry = clv.by_close_basis[basis];
		if (entry === undefined) continue;
		const paperSingle = entry.groups?.["single"]?.["paper"];
		const pieces = [
			`${entry.bets} 注`,
			entry.legs ? `${entry.legs} 腿` : null,
			paperSingle && paperSingle.n_bets > 0 && paperSingle.beat_rate != null
				? `纸面单关 beat ${formatPct(paperSingle.beat_rate)}(n=${paperSingle.n_bets})`
				: null,
		].filter((piece): piece is string => piece !== null);
		if (pieces.length > 0) parts.push(`${CLOSE_BASIS_LABELS[basis] ?? basis} ${pieces.join(" · ")}`);
	}
	if (parts.length > 0) {
		rows.push({
			id: "close-basis",
			label: "基准来源分层",
			term: "clv-basis",
			value: parts.join(" · "),
			hint: clv.close_basis_note,
		});
	}

	rows.push({
		id: "independence",
		label: "串关票级联合口径",
		value: clv.independence_assumed ? "两腿独立连乘（假设已声明）" : "未声明独立性假设",
		hint: "beat 按票级联合概率判定；腿级 CLV 仅诊断。",
	});

	const denom = clv.denominator;
	rows.push({
		id: "denominator",
		label: "样本分母（唯一注）",
		value: `${denom.unique_bets} 注`,
		hint: `原始 ${denom.raw_bets} · 重复去重 ${denom.deduped_duplicates} · 缺收盘 ${denom.no_close_bets} · 覆盖场次 ${denom.fixtures}`,
	});

	const bucketEntries = Object.entries(clv.by_minutes_bucket_single);
	if (bucketEntries.length > 0) {
		rows.push({
			id: "minutes-buckets",
			label: "距开赛分桶 beat rate（单关）",
			value: bucketEntries.map(([b, s]) => `${b} ${formatPct(s.beat_rate, 0)}（n=${s.n}）`).join(" · "),
			hint: "下注越早通常 CLV 越高；分桶看买入时点质量。",
		});
	}

	if (clv.regression.slope != null) {
		rows.push({
			id: "regression",
			label: "单关 CLV → 盈亏回归",
			value: `斜率 ${clv.regression.slope.toFixed(2)} · R²=${clv.regression.r_squared?.toFixed(2) ?? "—"}`,
			hint: `n=${clv.regression.n}（仅单关；串关不作独立样本）`,
		});
	}
	return rows;
}

export function forwardMetricRows(forward: ForwardSkillReport): MetricRow[] {
	const rows: MetricRow[] = [
		{
			id: "rule",
			label: "纳入规则（防时间泄漏）",
			term: "forward-inclusion",
			value: forward.rule,
			hint: "只计开球前发出的最新 Forecast；开球后补发一律排除。",
		},
		{
			id: "coverage",
			label: "前瞻覆盖（排除全计）",
			value: [
				`scored ${forward.coverage.scored}`,
				`无预测 ${forward.coverage.no_forecast}`,
				`仅赛后 ${forward.coverage.post_kickoff_only}`,
				`无基准 ${forward.coverage.no_market_baseline}`,
			].join(" · "),
			hint: `已结算 ${forward.coverage.settled_fixtures} 场；scored = 纳入计分，其余为排除分母（不静默丢弃）。`,
		},
	];
	for (const [version, metrics] of Object.entries(forward.groups)) {
		rows.push({
			id: `group-${version}`,
			label: `前瞻分组 ${version}`,
			term: "skill",
			value: `skill ${formatSigned(metrics.skill_rps)} · n=${metrics.n}`,
			hint: metrics.insufficient_samples
				? `样本不足（<30 场），不作通过依据 · RPS 模型 ${formatSigned(metrics.rps_model, 3)} vs 市场 ${formatSigned(metrics.rps_market, 3)}`
				: `RPS 模型 ${formatSigned(metrics.rps_model, 3)} vs 市场 ${formatSigned(metrics.rps_market, 3)}`,
		});
	}
	return rows;
}

export function bestForwardSkill(forward: ForwardSkillReport): {
	skill: number | null;
	version: string | null;
	allInsufficient: boolean;
} {
	let best: { skill: number; version: string } | null = null;
	let anyGroup = false;
	for (const [version, metrics] of Object.entries(forward.groups)) {
		if (metrics.insufficient_samples) continue;
		anyGroup = true;
		if (best === null || metrics.skill_rps > best.skill) best = { skill: metrics.skill_rps, version };
	}
	return { skill: best?.skill ?? null, version: best?.version ?? null, allInsufficient: !anyGroup };
}
