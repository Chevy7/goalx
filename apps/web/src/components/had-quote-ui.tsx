import type { HadQuoteStatus, TodayFixture } from "../api/types";
import { newRequestId } from "../lib/basket-store";
import type { Leg, ProbabilitySnapshot, ProbabilitySource } from "../lib/basket-types";
import { formatFixtureScore, localTime, SELECTION_LABELS, SELECTIONS, type Selection, TABULAR_NUMS } from "../lib/ui";
import { GlossaryTerm } from "./glossary-term";
import { Badge } from "./ui/badge";

/**
 * 场次轴共享 UI 原语（票 wb-02 抽出）：资格徽章/选注钮/had 判读助手。
 * 场次列表页与研究页共用，保证两页编码口径逐像素一致
 * （票 04 定稿的编码硬约束：EV 红涨绿跌、资格蓝红灰、琥珀警示）。
 * 票 wb-03：可投卡片从场次页下沉至此（玩法页推荐流复用同卡同编码），
 * 并加 feed 态——非可投场按钮禁用 + 资格徽章说明原因。
 */

import {
	blockingReasonLabel,
	type DiagnosticMarketReference,
	eligible,
	formatDiagnosticDelta,
	formatDiagnosticReference,
	formatValuation,
	type SelectionBook,
	selectionSnapshot,
	unpricedDiagnosticReference,
} from "../lib/selection-valuation";

export type { Selection };
export { SELECTIONS };

export const MAX_LEGS = 2;

export const FLAG_LABELS: Record<string, string> = {
	ev_deviation: "EV 偏差≥5%",
	few_books: "样本少",
	low_confidence: "共识低置信",
	not_joined: "未 join 欧赔",
	// 只读标注（misprice-bucket-display 票 01）：文案走词典（含"非投注信号"声明）
	price_band_2_0_2_6: "价段 2.0–2.6",
	// 真错价桶标注（票 02/03 裁决①=c 双件）：已开球=复盘面（late_move 族
	// + ou 大小线升），未开球=临场投影（as-of 现价，锚窗过后该档才判，
	// 仅 late_move 族——ou 是日频 silver 无 as-of 轨迹不投影）；
	// 词族见 misprice-buckets 词条
	"late_move_h:pos": "临场1h主热",
	"late_move24_h:pos": "24h主热",
	"late_move24_h:neg": "24h主冷",
	"ou_line_drift:pos": "大小线升",
};

/** 词典化 flag → 词条 id（渲染优先走词条；其余落 FLAG_LABELS 纯文本）。 */
export const FLAG_GLOSSARY: Record<string, string> = {
	low_confidence: "low-confidence",
	price_band_2_0_2_6: "price-band",
	"late_move_h:pos": "misprice-buckets",
	"late_move24_h:pos": "misprice-buckets",
	"late_move24_h:neg": "misprice-buckets",
	"ou_line_drift:pos": "misprice-buckets",
};

/** 只读标注的免责 title（票 01 文案明示要求——悬停即可见，不待词典页）。 */
export const PRICE_BAND_DISCLAIMER = "聚合统计发现，未经前向验证，非投注信号";

export const REASON_LABELS: Record<string, string> = {
	sale_stopped: "已停售",
	sale_not_on_sale: "未开售",
	sale_window_closed: "销售时段外",
	kickoff_passed: "已开赛",
	stale_source: "报价过期",
	jc_three_way_incomplete: "竞彩三向不全",
	jc_no_quote: "无竞彩报价",
	sale_status_unknown: "销售状态未知",
	sale_status_unknown_value: "销售状态未知",
	single_eligibility_unknown: "单固资格未知",
	jc_observed_at_unknown: "观测时点未知",
	jc_source_time_unknown: "源时间未知",
	eu_no_quote: "无欧赔",
	eu_no_valid_books: "无有效欧赔",
	eu_observed_at_unknown: "欧赔观测未知",
};

/** 选注交互所需的最小结构：今日列表行与研究页视图都满足（票 wb-02 共用）。 */
export type PickableFixture = SelectionBook & {
	fixture_id: number;
	match_code?: string | null | undefined;
	business_date?: string | null;
	home_team: string;
	away_team: string;
	kickoff_utc: string;
	had_quote?: HadQuoteStatus | null;
	adverse_selection_trap?: boolean | null;
};

export type { Leg, ProbabilitySnapshot, ProbabilitySource };

/** 欧赔共识观测钟（票 06 快照时点）：as_of − eu_age_seconds——两者同出
 * 一次服务器判定载荷，同钟域零换算（correctness：用点击时刻做减法基
 * 准会把页面驻留时长混进观测时点）。缺任一 = null 时点未知，不拿竞彩
 * 调盘钟冒充概率观测时点。 */
export function euObservedAt(hadQuote: HadQuoteStatus | null | undefined): string | null {
	const asOf = hadQuote?.as_of;
	const age = hadQuote?.eu_age_seconds;
	if (age === null || age === undefined || asOf === undefined) {
		return null;
	}
	const base = new Date(asOf).getTime();
	return Number.isNaN(base) ? null : new Date(base - age * 1000).toISOString();
}

export function oddsText(value: number | null | undefined): string {
	return value === null || value === undefined ? "—" : value.toFixed(2);
}

/** EV 数字永远只按正负红绿（票 04 定稿）：红 = 正、绿 = 负，近零中性。 */
export function evClass(value: number): string {
	if (value > 0.002) return "text-profit";
	if (value < -0.002) return "text-loss";
	return "text-muted-foreground";
}

export function evText(value: number): string {
	return `${value >= 0 ? "+" : ""}${(value * 100).toFixed(1)}%`;
}

// 本地 HH:MM 格式化正典在 lib/ui（review-20260928 票 08）：转发供既有导入方
export { localTime };

/** 开赛倒计时（前端可推导，不加 API 字段）：已开赛/分钟（<2h 琥珀紧迫）/小时。 */
export function kickoffInfo(utc: string, now: number): { passed: boolean; text: string; urgent: boolean } {
	const kickoff = new Date(utc).getTime();
	if (Number.isNaN(kickoff)) {
		return { passed: false, text: "—", urgent: false };
	}
	const offsetMin = (kickoff - now) / 60_000;
	if (offsetMin <= 0) {
		return { passed: true, text: "已开赛", urgent: false };
	}
	if (offsetMin < 120) {
		return { passed: false, text: `${Math.round(offsetMin)} 分钟后`, urgent: true };
	}
	return { passed: false, text: `${Math.floor(offsetMin / 60)} 小时后`, urgent: false };
}

/** 报价年龄（分钟）；jc_updated_at 缺失时返回 null（时间格省略该段）。 */
export function minutesAgo(iso: string | null | undefined, now: number): number | null {
	if (!iso) {
		return null;
	}
	const at = new Date(iso).getTime();
	if (Number.isNaN(at)) {
		return null;
	}
	return Math.max(0, Math.round((now - at) / 60_000));
}

/** 可投 = 判定 valid + 在售 + 未开赛 + 未命中逆向保护拒单（单源权威）。 */
export function isPickable(fixture: PickableFixture, now: number): boolean {
	if (!fixture.match_code || fixture.adverse_selection_trap === true) {
		return false;
	}
	if (fixture.valuations !== undefined) {
		return (
			Date.parse(fixture.kickoff_utc) > now &&
			fixture.valuations.some((v) => v.market_code === "had" && eligible(v, now))
		);
	}
	const quote = fixture.had_quote;
	if (quote?.status !== "valid" || quote.sale_state !== "on_sale") {
		return false;
	}
	const kickoff = new Date(fixture.kickoff_utc).getTime();
	return !Number.isNaN(kickoff) && kickoff > now;
}

/** 可执行 HHAD 跨线窗口 = 未开赛 + 未完场/未取消 + 非停售 + 未命中逆向保护拒单 + cross_line_window=true。 */
export function isTradableCrossLine(fixture: TodayFixture, now: number): boolean {
	if (fixture.hhad_cross_line?.cross_line_window !== true || fixture.adverse_selection_trap === true) {
		return false;
	}
	const hhad = fixture.hhad_cross_line;
	const sel = hhad.best_selection?.toLowerCase();
	if (sel !== "h" && sel !== "d" && sel !== "a") return false;
	const v = selectionSnapshot(fixture, "hhad", sel, hhad.jc_odds?.[sel] ?? 0, hhad.goal_line);
	if (!v || !eligible(v, now) || formatFixtureScore(fixture) !== null) {
		return false;
	}
	const kickoff = new Date(fixture.kickoff_utc).getTime();
	return !Number.isNaN(kickoff) && kickoff > now;
}

/** 今日列表行 → 入篮时概率快照（票 06 单一出处：选注篮缺省来源与
 * 胜平负页一键带入共用；eu_prob 缺=依据缺失不冒充）。 */
export function todayProbabilitySnapshot(row: TodayFixture, selection: Selection): ProbabilitySnapshot | null {
	const value = row.eu_prob?.[selection];
	return value === null || value === undefined
		? null
		: { value, source: "today-list:eu_prob", at: euObservedAt(row.had_quote) };
}

export function makeLeg(
	fixture: PickableFixture,
	selection: Selection,
	odds: number,
	probability?: ProbabilitySnapshot | null,
): Leg {
	const valuation = selectionSnapshot(fixture, "had", selection, odds);
	return {
		valuation,
		fixture_id: fixture.fixture_id,
		match_code: fixture.match_code ?? `#${fixture.fixture_id}`,
		...(fixture.business_date !== undefined ? { business_date: fixture.business_date } : {}),
		home_team: fixture.home_team,
		away_team: fixture.away_team,
		kickoff_utc: fixture.kickoff_utc,
		selection,
		odds,
		single_eligible: valuation?.single_eligible ?? fixture.had_quote?.single_eligible ?? null,
		request_id: newRequestId(),
		probability: fixture.valuations === undefined ? (probability ?? null) : null,
	};
}

const MAX_CONFIRMED_OBSERVATION_AGE_SECONDS = 360;

function isFreshlyConfirmedUnchangedQuote(quote: HadQuoteStatus): boolean {
	const rawReasons = quote.reasons ?? [];
	const obsAge = quote.jc_observed_age_seconds;
	return (
		quote.status === "rejected" &&
		rawReasons.length === 1 &&
		rawReasons[0] === "stale_source" &&
		quote.sale_state === "on_sale" &&
		obsAge !== null &&
		obsAge !== undefined &&
		Number.isFinite(obsAge) &&
		obsAge >= 0 &&
		obsAge <= MAX_CONFIRMED_OBSERVATION_AGE_SECONDS
	);
}

function unchangedQuoteTooltip(quote: HadQuoteStatus): string {
	const obsSec = Math.max(0, Math.round(quote.jc_observed_age_seconds ?? 0));
	const priceAge = quote.jc_age_seconds;
	const movePart =
		priceAge !== null && priceAge !== undefined && Number.isFinite(priceAge)
			? `；竞彩距上次调盘 ${Math.max(1, Math.round(priceAge / 60))}m`
			: "";
	return `本机 ${obsSec}s 前确认在售${movePart}（现行 G2=strict_change_5m 仅放行 5m 内新调盘）`;
}

/** 资格徽章（票 04 编码）：蓝 = 可投 / 灰 = 在售横盘封板 / 红 = 拒绝 + 原因 / 灰框 = 证据未知；无判定弱化。 */
export function EligibilityBadge({ quote }: { quote: HadQuoteStatus | null | undefined }) {
	if (!quote) {
		return <span className="text-xs text-muted-foreground">无判定</span>;
	}
	const reasons = (quote.reasons ?? []).map((reason) => REASON_LABELS[reason] ?? reason).join("/");
	if (quote.status === "valid") {
		return (
			<span className="flex flex-wrap items-center gap-1" data-testid="had-quote-valid">
				<Badge className="bg-info/10 text-info">可投</Badge>
				{quote.single_eligible === true ? (
					// 票 18：单固徽章接词典 tooltip（克制——只接指标名，虚线下划线在框内）
					<span className="rounded border border-border px-1 text-xs text-muted-foreground">
						<GlossaryTerm id="single" />
					</span>
				) : null}
			</span>
		);
	}
	if (quote.status === "rejected") {
		if (isFreshlyConfirmedUnchangedQuote(quote)) {
			return (
				<span
					className="flex flex-wrap items-center gap-1"
					data-testid="had-quote-rejected"
					title={unchangedQuoteTooltip(quote)}
				>
					<Badge variant="outline" className="border-border bg-surface-2 text-muted-foreground">
						在售横盘
					</Badge>
					<span className="text-xs text-muted-foreground">未调盘 &gt;5m · 已确认</span>
				</span>
			);
		}
		return (
			<span className="flex flex-wrap items-center gap-1" data-testid="had-quote-rejected">
				<Badge variant="outline" className="border-destructive/40 text-destructive">
					拒绝
				</Badge>
				{reasons ? <span className="text-xs text-muted-foreground">{reasons}</span> : null}
			</span>
		);
	}
	return (
		<span className="flex flex-wrap items-center gap-1" data-testid="had-quote-unknown">
			<Badge variant="outline">证据未知</Badge>
			{reasons ? <span className="text-xs text-muted-foreground">{reasons}</span> : null}
		</span>
	);
}

export function DiagnosticBadge({ reference, testid }: { reference: DiagnosticMarketReference; testid?: string }) {
	return (
		<span
			data-testid={testid ?? "diagnostic-blocking-badge"}
			data-blocking-reason={reference.blocking_reason_code}
			title={formatDiagnosticReference(reference)}
			className="inline-flex w-fit items-center rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground"
		>
			{blockingReasonLabel(reference.blocking_reason_code)}
		</span>
	);
}

export function OddsButton({
	fixture,
	selection,
	value,
	selected,
	disabled,
	onPick,
	testid,
	size = "sm",
}: {
	fixture: PickableFixture;
	selection: Selection;
	value: number | null | undefined;
	selected: boolean;
	disabled: boolean;
	onPick: (fixture: PickableFixture, selection: Selection, odds: number) => void;
	/** 卡片与表格各有一组选注钮：卡片用 pick-card-* 前缀，表格保留 pick-*（e2e 契约）。 */
	testid: string;
	size?: "sm" | "md";
}) {
	const v = selectionSnapshot(fixture, "had", selection, value ?? 0);
	const diag = !v ? unpricedDiagnosticReference(fixture, "had", selection) : null;
	const allowed = fixture.valuations === undefined || (v && eligible(v, Date.now()));
	return (
		<button
			type="button"
			disabled={disabled || !fixture.match_code || value === null || value === undefined || !allowed}
			title={v ? formatValuation(v) : diag ? formatDiagnosticReference(diag) : undefined}
			data-testid={testid}
			data-diagnostic-only={diag ? "true" : undefined}
			aria-label={`${fixture.match_code ?? `#${fixture.fixture_id}`} ${SELECTION_LABELS[selection]} @${oddsText(value)}`}
			className={`rounded-md border ${TABULAR_NUMS} transition-colors ${
				size === "md" ? "px-3 py-1.5 text-sm" : "px-2 py-1 text-xs"
			} ${
				selected
					? "border-primary bg-primary text-primary-foreground"
					: disabled || !allowed
						? "border-border bg-surface-2 text-muted-foreground"
						: "border-border hover:bg-muted"
			}`}
			onClick={() => {
				if (value !== null && value !== undefined) {
					onPick(fixture, selection, value);
				}
			}}
		>
			{oddsText(value)}
		</button>
	);
}

/**
 * 可投卡片（票 04 定稿，票 wb-03 从场次页下沉为共享）：联赛/倒计时/EV 三向 +
 * 最强标注/快捷选注/仅串关标记。场次页区块即过滤结果，不重复"可投"徽章；
 * 玩法页推荐流（票 wb-03）渲染全部场次——非可投卡按钮禁用并以资格徽章说明原因。
 */
export function EligibleCard({
	fixture,
	now,
	legs,
	onPick,
	testidBase = "fixtures-card",
	pickTestidBase = "pick-card",
	dayNote,
}: {
	fixture: TodayFixture;
	now: number;
	legs: Leg[];
	onPick: (fixture: PickableFixture, selection: Selection, odds: number) => void;
	/** 卡片根 testid 前缀：场次页 fixtures-card-*（e2e 契约），玩法页 market-card-*。 */
	testidBase?: string;
	/** 快捷选注钮 testid 前缀：场次页 pick-card-*（e2e 契约），玩法页 market-pick-*。 */
	pickTestidBase?: string;
	/** 跨日标签（玩法页推荐流跨 3 日窗口时传入，如"明天"）；场次页按日过滤不传。 */
	dayNote?: string | undefined;
}) {
	const pickable = isPickable(fixture, now);
	const cd = kickoffInfo(fixture.kickoff_utc, now);
	const evValues = SELECTIONS.map((sel) => fixture.ev?.[sel]).filter((v): v is number => v !== null && v !== undefined);
	const best = evValues.length > 0 ? SELECTIONS.find((sel) => fixture.ev?.[sel] === Math.max(...evValues)) : undefined;
	const evInt = fixture.ev_interval;
	const allowPositiveFor = (sel: Selection) =>
		pickable &&
		fixture.adverse_selection_trap !== true &&
		evInt?.eligible === true &&
		!evInt.adverse_selection_trap &&
		evInt.ev_lower > 0 &&
		evInt.market_code === "had" &&
		evInt.selection.toLowerCase() === sel;
	const selected = (sel: Selection) =>
		legs.some((leg) => leg.fixture_id === fixture.fixture_id && leg.selection === sel);
	const hadDiagnostics = SELECTIONS.map((sel) => ({
		sel,
		ref: unpricedDiagnosticReference(fixture, "had", sel),
	})).filter((entry): entry is { sel: Selection; ref: DiagnosticMarketReference } => entry.ref !== null);
	const primaryDiagnostic = hadDiagnostics[0]?.ref ?? null;
	return (
		<article
			className="rounded-lg border border-border bg-card p-4"
			data-testid={`${testidBase}-${fixture.fixture_id}`}
		>
			<div className="mb-2 flex items-center justify-between gap-2">
				<span className="flex items-center gap-1.5 text-xs text-muted-foreground">
					{dayNote ? <span className="rounded border border-border px-1">{dayNote}</span> : null}
					{fixture.competition}
					{fixture.tier === "tier1" ? (
						<span className="rounded border border-border px-1 text-muted-foreground">T1</span>
					) : null}
					{fixture.had_quote?.single_eligible === true ? null : (
						<span className="rounded border border-border px-1 text-muted-foreground">仅串关</span>
					)}
				</span>
				<span className="flex items-center gap-2">
					{/* 推荐流含非可投场：徽章说明原因（可投场不重复徽章——区块即过滤结果的约束保留） */}
					{pickable ? null : <EligibilityBadge quote={fixture.had_quote} />}
					{!pickable && primaryDiagnostic ? (
						<DiagnosticBadge reference={primaryDiagnostic} testid={`diag-badge-${fixture.fixture_id}`} />
					) : null}
					{fixture.adverse_selection_trap === true ? (
						<span className="rounded bg-warning/15 px-1.5 py-0.5 text-[11px] font-medium text-warning">
							逆向保护拒单
						</span>
					) : null}
					<span
						className={`text-xs ${TABULAR_NUMS} ${cd.urgent ? "font-medium text-warning" : "text-muted-foreground"}`}
					>
						{localTime(fixture.kickoff_utc)} · {cd.text}
					</span>
				</span>
			</div>
			<p className="mb-1 text-sm font-medium">
				{fixture.home_team} <span className="text-muted-foreground">vs</span> {fixture.away_team}
				<span className="ml-2 text-xs font-normal text-muted-foreground">{fixture.match_code}</span>
			</p>
			<div className="mb-3 flex flex-wrap items-baseline gap-2 text-xs">
				<span className="text-muted-foreground">{fixture.ev ? "EV" : primaryDiagnostic ? "诊断参考" : "EV"}</span>
				{fixture.ev
					? SELECTIONS.map((sel) => {
							const value = fixture.ev?.[sel];
							return value === null || value === undefined ? (
								<span key={sel} className={`${TABULAR_NUMS} text-muted-foreground`}>
									{SELECTION_LABELS[sel]} —
								</span>
							) : (
								<span
									key={sel}
									className={`${TABULAR_NUMS} ${value > 0.002 && !allowPositiveFor(sel) ? "text-muted-foreground" : evClass(value)}`}
								>
									{SELECTION_LABELS[sel]} {evText(value)}
								</span>
							);
						})
					: primaryDiagnostic
						? hadDiagnostics.map(({ sel, ref }) => (
								<span
									key={sel}
									data-testid={`diag-ref-${fixture.fixture_id}-${sel}`}
									title={formatDiagnosticReference(ref)}
									className={`rounded border border-border bg-surface-2 px-1 py-0.5 ${TABULAR_NUMS} text-muted-foreground`}
								>
									{SELECTION_LABELS[sel]} {formatDiagnosticDelta(ref.raw_price_delta_pct)}
								</span>
							))
						: SELECTIONS.map((sel) => (
								<span key={sel} className={`${TABULAR_NUMS} text-muted-foreground`}>
									{SELECTION_LABELS[sel]} —
								</span>
							))}
				{(fixture.flags ?? [])
					.filter((flag) => flag in FLAG_LABELS)
					// 票 39：低置信（<4）覆盖 few_books（<3）区间——两标并打时只显示
					// 低置信文案，合并为一个显示位（方案待人追认，见词典 low-confidence）
					.filter((flag) => flag !== "few_books" || !(fixture.flags ?? []).includes("low_confidence"))
					.map((flag) => (
						<span
							key={flag}
							data-testid={`flag-${flag}`}
							className="rounded bg-warning/10 px-1.5 py-0.5 text-foreground"
							title={flag === "price_band_2_0_2_6" ? PRICE_BAND_DISCLAIMER : undefined}
						>
							{Object.hasOwn(FLAG_GLOSSARY, flag) ? (
								<GlossaryTerm id={FLAG_GLOSSARY[flag] ?? ""}>{FLAG_LABELS[flag]}</GlossaryTerm>
							) : (
								FLAG_LABELS[flag]
							)}
						</span>
					))}
				{best ? (
					<span className={`${TABULAR_NUMS} ml-auto text-muted-foreground`} title="共识 EV 最高的一向">
						最强 {SELECTION_LABELS[best]}
					</span>
				) : null}
			</div>
			{fixture.stale_line ? (
				<p
					className="mb-2 text-xs text-muted-foreground"
					data-testid={`stale-line-${fixture.fixture_id}`}
					title={`竞彩定格 ${localTime(fixture.stale_line.jc_last_move)} · as-of ${localTime(fixture.stale_line.as_of)}`}
				>
					上次调盘 {stalenessText(fixture.stale_line.minutes_since_move)} 前
					{fixture.stale_line.drift !== null &&
					fixture.stale_line.drift !== undefined &&
					fixture.stale_line.drift_selection
						? `；sharp 参考 ${staleSelectionLabel(fixture.stale_line.drift_selection)} ${driftText(fixture.stale_line.drift)}（${
								fixture.stale_line.sharp_ref === "pinnacle" ? "主锚" : "共识"
							}）`
						: ""}
				</p>
			) : null}
			<div className="flex items-center gap-2">
				{SELECTIONS.map((sel) => (
					<OddsButton
						key={sel}
						fixture={fixture}
						selection={sel}
						value={fixture.jc_odds[sel]}
						selected={selected(sel)}
						disabled={!pickable}
						onPick={onPick}
						testid={`${pickTestidBase}-${fixture.fixture_id}-${sel}`}
						size="md"
					/>
				))}
			</div>
		</article>
	);
}

/** 陈旧时长文案（票 48 只读信号）：分/时/天就地换算。 */
function stalenessText(minutes: number): string {
	if (minutes < 60) return `${minutes} 分钟`;
	if (minutes < 24 * 60) {
		const hours = Math.floor(minutes / 60);
		const rest = minutes % 60;
		return rest > 0 ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
	}
	return `${Math.floor(minutes / (24 * 60))} 天`;
}

/** sharp 参考漂移文案：带符号百分比（正=该向概率上行）；|pct|<0.05 归零。 */
function driftText(drift: number): string {
	const pct = drift * 100;
	if (Math.abs(pct) < 0.05) return "0.0%";
	return `${pct > 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

function staleSelectionLabel(selection: string): string {
	return SELECTION_LABELS[selection] ?? selection;
}
