import type { PricedSelection } from "../api/types";
export type GoalsMarket = "ttg" | "crs";

import type { Selection } from "./ui";

/** 入篮时概率快照（报告审计票 06 人裁决）：fixture 身份在腿上，值+来源+
 * 时点随腿落篮——切页/刷新/离线 EV 不随当前页面漂移；仅用于篮内预览
 * 展示，锁票仍以服务器重验为准。 */
export type ProbabilitySource = "today-list:eu_prob" | "research:consensus";

export type ProbabilitySnapshot = {
	value: number;
	source: ProbabilitySource;
	at: string | null;
};

/** Immutable server snapshot. Missing on historical drafts until explicitly revalued. */
type Valued = { valuation?: PricedSelection | null };

export type Leg = Valued & {
	fixture_id: number;
	match_code: string;
	business_date?: string | null;
	home_team: string;
	away_team: string;
	kickoff_utc: string;
	selection: Selection;
	odds: number;
	single_eligible: boolean | null;
	/** 腿稳定幂等键（票 06）：pick 时生成，重试同键不落双行；开球时间随腿持久化（篮内截止展示）。 */
	request_id: string;
	/** 入篮时概率快照（票 06）：缺省/undefined=EV 依据缺失（旧篮恢复腿/无共识面）。 */
	probability?: ProbabilitySnapshot | null;
};

/** 进球类选注篮一注（独立单关，非串关腿）。 */
export type GoalsLeg = Valued & {
	fixture_id: number;
	match_code: string;
	business_date?: string | null;
	home_team: string;
	away_team: string;
	kickoff_utc: string;
	market: GoalsMarket;
	selection: string;
	/** 人话标签（提交仍用 market/selection 原码）。 */
	label: string;
	odds: number;
	/** 模型×竞彩价口径 EV（票 wb-06 选注篮建议仓位用；无模型场为 null）。 */
	ev: number | null;
	/** 逐笔独立注额覆盖（如荷兰赌配比或并发凯利分配；偶数元）。 */
	stake_override?: number;
	/** 腿稳定幂等键（票 06）：pick/带入时生成，重试同键；开球时间随注持久化（篮内截止展示）。 */
	request_id: string;
};

/** 固定赔率统一选注坞支持的四类玩法（Ticket 11 / UX-3）。 */
export type FixedMarketCode = "had" | "hhad" | "ttg" | "crs";

/** 统一持久化选注坞单腿模型（合并 had / hhad / ttg / crs）。 */
export type UnifiedLeg = Valued & {
	fixture_id: number;
	match_code: string;
	business_date?: string | null;
	home_team: string;
	away_team: string;
	kickoff_utc: string;
	market: FixedMarketCode;
	selection: string;
	goal_line?: number | null;
	label: string;
	odds: number;
	single_eligible: boolean | null;
	/** 逐笔独立注额覆盖（如荷兰赌配比或并发凯利分配；偶数元）。 */
	stake_override?: number;
	request_id: string;
};
