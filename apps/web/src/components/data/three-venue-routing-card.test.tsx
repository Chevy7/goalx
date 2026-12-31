import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { PolymarketMarkoutLabPanel } from "./polymarket-markout-lab-panel";
import { ThreeVenueRoutingCard } from "./three-venue-routing-card";

test("ThreeVenueRoutingCard renders Ex-E10 Jingcai stopped, Pool split-30/ghost, and Polymarket merge arb", () => {
	render(
		<ThreeVenueRoutingCard
			routing={{
				fixture_id: 42,
				match_code: "周四001",
				home_team: "拜仁",
				away_team: "多特",
				competition: "德甲",
				kickoff_utc: "2026-12-31T20:00:00+00:00",
				as_of: "2026-12-31T18:50:00+00:00",
				recommended_primary_venue: "pool",
				summary_reason: "传统足彩触发排平 30 双选优势",
				jingcai: {
					listed: true,
					sale_state: "stopped",
					is_single: false,
					business_date: "2026-12-31",
					had_odds: { h: 1.72, d: 3.9, a: 4.1 },
					parlay_advice: "已过 22:00 SaleStop 停售，竞彩不可交易",
					note: "已停售",
				},
				pool: {
					listed: true,
					games: ["pick9"],
					period_no: "26190",
					match_seq: 3,
					share_source: "measured",
					p_over_s: { h: 1.17, d: 0.66, a: 1.15 },
					anti_draw_verdict: "anti_draw_split_30",
					recommended_digit_code: "30",
					is_ghost_favorite: true,
					advice: "开放低平局且散户防平超买，建议排平 30",
					note: "pick9 第 26190 期 #3",
				},
				polymarket: {
					listed: true,
					market_count: 3,
					primary_semantics: "90m_3way",
					comparable_to_90m_had: true,
					best_channel: "Home Yes",
					best_vwap_500: 0.41,
					net_edge_500: 0.024,
					lag_seconds: 18.5,
					lag_status: "followed",
					maker_status: "lineup_window_pull",
					merge_arb_edge: 0.02,
					note: "检测到三向合并套利空间 +2.00pp",
				},
			}}
		/>,
	);

	expect(screen.getByTestId("three-venue-routing-card")).toBeInTheDocument();
	expect(screen.getByTestId("routing-primary-venue")).toHaveTextContent("传统足彩奖池");
	expect(screen.getByTestId("routing-card-jingcai")).toHaveTextContent("已停售");
	expect(screen.getByTestId("routing-pool-antidraw")).toHaveTextContent("排平走两头 30 (30)");
	expect(screen.getByTestId("routing-pool-ghost")).toHaveTextContent("虚热鬼场");
	expect(screen.getByTestId("routing-pm-maker-status")).toHaveTextContent("首发窗自动撤单");
	expect(screen.getByTestId("routing-pm-merge-arb")).toHaveTextContent("+2.00pp");
	expect(screen.getByTestId("routing-pm-merge-arb")).toHaveClass("text-profit");
	expect(screen.getByTestId("routing-pool-antidraw")).not.toHaveClass("text-positive");
	expect(screen.getByTestId("routing-pool-antidraw")).toHaveClass("text-info");
});

test("ThreeVenueRoutingCard uses neutral/sale-open styling for non-EV statuses", () => {
	render(
		<ThreeVenueRoutingCard
			routing={{
				fixture_id: 43,
				match_code: "周四002",
				home_team: "阿森纳",
				away_team: "切尔西",
				competition: "英超",
				kickoff_utc: "2026-12-31T20:00:00+00:00",
				as_of: "2026-12-31T18:00:00+00:00",
				recommended_primary_venue: "jingcai",
				summary_reason: "在售但合成无正优势",
				jingcai: {
					listed: true,
					sale_state: "on_sale",
					is_single: true,
					cross_pool_route: "dominant_synthetic_route",
					cross_pool_advantage_yuan: 0,
					note: "竞彩开列中",
				},
				pool: {
					listed: false,
					is_ghost_favorite: false,
					note: "未入期",
				},
				polymarket: {
					listed: false,
					market_count: 0,
					comparable_to_90m_had: false,
					lag_status: "unavailable",
					maker_status: "unavailable",
					note: "无快照",
				},
			}}
		/>,
	);
	expect(screen.getByText("在售")).toHaveClass("text-sale-open");
	expect(screen.getByTestId("routing-cross-pool-badge")).not.toHaveClass("text-profit");
});

test("ThreeVenueRoutingCard renders honest empty state when routing is absent", () => {
	render(<ThreeVenueRoutingCard routing={null} />);
	expect(screen.getByTestId("three-venue-routing-empty")).toHaveTextContent("暂无三场域策略路由对照数据");
});

test("PolymarketMarkoutLabPanel renders Maker vs Taker summary and sniped fill honesty", () => {
	render(
		<PolymarketMarkoutLabPanel
			report={{
				status: "simulated",
				market_id: "mkt-ucl-home",
				as_of: "2026-12-31T19:00:00+00:00",
				cancel_latency_seconds: 3.0,
				reaction_delay_seconds: 5.0,
				recorded_frame_count: 12,
				recorded_trade_count: 6,
				maker: {
					mode: "maker",
					fill_count: 2,
					sniped_fills: 1,
					turnover_usdc: 200,
					mean_markout_10s: -0.005,
					cumulative_markout_10s_usdc: -1.0,
					mean_markout_60s: -0.005,
					cumulative_markout_60s_usdc: -1.0,
					mean_markout_close: 0.01,
					cumulative_markout_close_usdc: 2.0,
				},
				taker: {
					mode: "taker",
					fill_count: 1,
					sniped_fills: 0,
					turnover_usdc: 200,
					mean_markout_10s: 0.01,
					cumulative_markout_10s_usdc: 2.0,
					mean_markout_60s: 0.015,
					cumulative_markout_60s_usdc: 3.0,
					mean_markout_close: 0.02,
					cumulative_markout_close_usdc: 4.0,
				},
				auto_pull_counts: {
					lineup_window_auto_pull: 1,
					sharp_velocity_auto_pull: 1,
				},
				fills: [
					{
						mode: "maker",
						market_id: "mkt-ucl-home",
						side: "buy",
						filled_at: "2026-12-31T17:30:01.500000+00:00",
						fill_price: 0.49,
						size_usdc: 100,
						fee_cost: 0,
						markout_10s: -0.015,
						markout_60s: -0.025,
						markout_close: -0.02,
						sniped: true,
						trigger_reason: "sniped_during_cancel_latency",
						trade_id: "tr-snipe-150",
					},
				],
				note: "",
			}}
		/>,
	);

	expect(screen.getByTestId("polymarket-markout-lab-panel")).toHaveTextContent("首发窗撤单 1 次");
	expect(screen.getByTestId("polymarket-markout-lab-panel")).toHaveTextContent("急跌撤单 1 次");
	expect(screen.getByTestId("markout-summary-maker")).toHaveTextContent("Maker 被动挂单");
	expect(screen.getByTestId("markout-summary-taker")).toHaveTextContent("Taker 滞后吃单");
	expect(screen.getByTestId("markout-fill-sniped")).toHaveTextContent("延迟窗被狙");
});

test("PolymarketMarkoutLabPanel renders honest insufficient_tape state without fake fills", () => {
	render(
		<PolymarketMarkoutLabPanel
			report={{
				status: "insufficient_tape",
				market_id: null,
				as_of: "2026-12-31T10:00:00+00:00",
				cancel_latency_seconds: 2.0,
				reaction_delay_seconds: 2.0,
				recorded_frame_count: 0,
				recorded_trade_count: 0,
				maker: {
					mode: "maker",
					fill_count: 0,
					sniped_fills: 0,
					turnover_usdc: 0,
					cumulative_markout_10s_usdc: 0,
					cumulative_markout_60s_usdc: 0,
					cumulative_markout_close_usdc: 0,
				},
				taker: {
					mode: "taker",
					fill_count: 0,
					sniped_fills: 0,
					turnover_usdc: 0,
					cumulative_markout_10s_usdc: 0,
					cumulative_markout_60s_usdc: 0,
					cumulative_markout_close_usdc: 0,
				},
				auto_pull_counts: {},
				fills: [],
				note: "尚无已录制 Polymarket L2 订单簿或逐笔成交磁带",
			}}
		/>,
	);

	expect(screen.getByTestId("markout-lab-insufficient")).toHaveTextContent("绝不造假成交");
});
