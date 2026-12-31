import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { expect, test } from "vitest";
import { poolPeriodDetailFixture, poolPeriodsFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { router } from "../router";

/**
 * 票 43 14场任9 页点亮测试：真实期次/对阵/分布（源B 同步）、三向
 * 概率-份额-估计赔率-EV 链路、AI 代采待命占位、纸面池票提交接线、
 * 红线（真金档禁用）、留位三块与降级路径。
 * 默认 mock：期次 26999（在售 14 场全量分布）+ 26998（已开赛）；bankroll 5004.2。
 */

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("caliber line shows pool-parimutuel wording and sync info row", async () => {
	await renderAt("/markets/pool");

	expect(await screen.findByRole("heading", { name: "GoalX · 作战台 · 彩池构票" })).toBeVisible();
	// 口径行 = 后端 caliber 原样（估计派彩赔率/份额/未建模说明；等 lazy chunk + detail 到位）
	expect(await screen.findByText(/未建模 price impact 与分彩风险/, undefined, { timeout: 5000 })).toBeVisible();
	const caliber = screen.getByTestId("pool-caliber");
	expect(caliber).toHaveTextContent("返奖率 65%");
	// 票 04(b) 研究入口身份三件：不计正式验证/不承诺结算/EV 依赖份额
	const note = screen.getByTestId("pool-research-note");
	expect(note).toHaveTextContent("不计入正式纸面验证");
	expect(note).toHaveTextContent("待结算");
	expect(note).toHaveTextContent("真金模式明确拒绝");
	expect(note).toHaveTextContent("官方池份额");
	// 同步状态行：上次同步时点/来源 + 触发按钮
	expect(screen.getByTestId("pool-sync-info")).toHaveTextContent("上次同步");
	expect(screen.getByTestId("pool-sync-info")).toHaveTextContent("okooo.com");
	expect(screen.getByTestId("pool-sync-run")).toBeEnabled();
	// desk-tabs 统一在页内提供切面入口且当前页点亮（embedded 下不重复渲染 MarketTabs）
	const tabs = screen.getByTestId("desk-tabs");
	expect(within(tabs).getByRole("link", { name: "彩池构票" })).toHaveAttribute("aria-current", "page");
	const poolSwitch = screen.getByTestId("pool-game-switcher");
	expect(within(poolSwitch).getByRole("link", { name: "14场 / 任9" })).toHaveAttribute("aria-current", "page");
}, 15_000);

test("real periods render 14 matches with probability/share/odds/ev chain", async () => {
	await renderAt("/markets/pool");

	// 期次下拉含真实期次（在售 + 已开赛标记）；默认选在售期
	const select = await screen.findByTestId("pool-period-select");
	expect(select).toHaveValue("26999");
	const option98 = within(select).getByRole("option", { name: /26998/ });
	expect(option98).toHaveTextContent("已开赛");

	// 14 场真实槽位（无虚线空槽——首期完整数据 → 骨架横幅已移除）
	await screen.findByTestId("pool-slot-1");
	const slots = screen.getByTestId("pool-slots");
	expect(within(slots).getAllByTestId(/^pool-slot-\d+$/)).toHaveLength(14);
	expect(slots.querySelectorAll('[data-testid^="pool-slot-empty-"]')).toHaveLength(0);
	expect(screen.queryByTestId("pool-skeleton-banner")).toBeNull();

	// 场 1 三向链路：概率 + 份额 + 估计赔率@ + EV；推荐标记（无整票增益冷门 → 无搏冷）
	const pickGroup = screen.getByTestId("pool-pick-1");
	expect(within(pickGroup).getByText(/推荐/)).toBeInTheDocument();
	expect(within(pickGroup).queryByText(/搏冷/)).toBeNull();
	const home = screen.getByTestId("pool-pick-1-h");
	expect(home).toHaveTextContent("45%"); // 概率
	expect(home).toHaveTextContent("份50%"); // 公众份额
	expect(home).toHaveTextContent("@1.30"); // 估计派彩赔率 = 0.65/0.5
	expect(home).toHaveTextContent("EV-42%"); // 0.45×1.3−1

	// 场 2 因子化搏冷（票 12）：客胜份额 18%<25% 且 p/s = 0.34/0.18 ≈ 1.89 压过
	// 基础向主胜 0.48/0.34 ≈ 1.41——单处替换后整票 EV 增益为正（与后端 cold_candidates 同口径）
	const coldSlot = screen.getByTestId("pool-pick-2-a");
	expect(within(coldSlot).getByText(/搏冷/)).toHaveAttribute("title", expect.stringContaining("整票 EV 增益为正"));
	expect(within(coldSlot).getByText(/搏冷/)).toHaveAttribute(
		"title",
		expect.stringContaining("p/s 1.89 > 基础向（最高概率）1.41"),
	);
});

test("picks are one-per-match toggles and prefill fills best selections", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 一场一选：点主胜 → 选中；再点主胜 = 取消
	await userEvent.click(screen.getByTestId("pool-pick-1-h"));
	expect(screen.getByTestId("pool-pick-1-h")).toHaveAttribute("aria-pressed", "true");
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 1/14");
	await userEvent.click(screen.getByTestId("pool-pick-1-h"));
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 0/14");

	// 预选：概率最高向填前 9 场 → C(9,9) = 1 注（票 01：组合数后端单源，异步回读）
	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 9/14");
	await waitFor(() => {
		expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("1 注");
	});
	expect(screen.getByTestId("pool-pick-1-h")).toHaveAttribute("aria-pressed", "true");
	// 场 2 概率最高 = 主 42%（票 pool-v2/01 fixture：搏冷样本的推荐位与冷门位分离）
	expect(screen.getByTestId("pool-pick-2-h")).toHaveAttribute("aria-pressed", "true");
	// 手动补选第 10 场 → C(10,9) = 10 注
	await userEvent.click(screen.getByTestId("pool-pick-10-h"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("10 注");
	});
});

test("switching the period resets picks", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	await userEvent.click(screen.getByTestId("pool-pick-1-h"));
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 1/14");
	await userEvent.selectOptions(screen.getByTestId("pool-period-select"), "26998");
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 0/14");
});

test("被动换期清除旧选择，不产生新期 POST（票 04 验收）", async () => {
	const user = userEvent.setup();
	let synced = false;
	let slipPosts = 0;
	server.use(
		http.post("*/api/v1/pool-sync/run", () => {
			synced = true;
			return HttpResponse.json({});
		}),
		http.get("*/api/v1/pool/periods", () =>
			HttpResponse.json(
				synced
					? [
							// 同步后新在售期成为默认期（26999 降为已结束）
							{ ...poolPeriodsFixture[0], period_no: "27000" },
							{ ...poolPeriodsFixture[1], period_no: "26999", status: "finished" },
						]
					: poolPeriodsFixture,
			),
		),
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({ ...poolPeriodDetailFixture, period_no: "27000", pool_period_id: 2 }),
		),
		http.post("*/api/v1/pool-slips", () => {
			slipPosts += 1;
			return HttpResponse.json({}, { status: 201 });
		}),
	);
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 旧默认期 26999 预选 9 场（dormant 期先展开研究草稿，预览完成,提交可用）
	await user.click(screen.getByTestId("pool-study-toggle"));
	await user.click(screen.getByTestId("pool-prefill-recommended"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-submit")).toBeEnabled();
	});

	// 点"立即同步"→ 期次列表刷新出现新默认期 27000 → 页面自动切期
	await user.click(screen.getByTestId("pool-sync-run"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-period-select")).toHaveValue("27000");
	});

	// 旧期选择归零、studyDrawerOpen 重置后 dormant 期提交按钮重新隐藏——用户重新选择前不产生新期 POST
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 0/14");
	expect(screen.queryByTestId("pool-submit")).toBeNull();
	expect(slipPosts).toBe(0);
});

test("sales block shows AI-agent-pending placeholder without agent data", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 无代采销量 → 兜底层占位（不整页骨架；对阵照常点亮）
	const pending = screen.getByTestId("pool-sales-agent-pending");
	expect(pending).toHaveTextContent("AI 代采待命");
	expect(pending).toHaveTextContent("官方销量");
});

test("tier mapping is paper-flat only with live tiers disabled", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");
	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));

	// 红线：只呈现 flat 纸面档；标准/激进 live 档禁用占位
	const mapping = screen.getByTestId("pool-tier-mapping");
	expect(mapping).toHaveTextContent("只纸面低敞口");
	expect(mapping).toHaveTextContent("flat");
	const tiers = screen.getByTestId("pool-tiers");
	const conservative = within(tiers).getByTestId("pool-tier-conservative");
	expect(conservative).toHaveTextContent("保守档（flat，纸面）");
	expect(within(tiers).getByTestId("pool-tier-live-disabled")).toHaveTextContent("真金未开放");
	// mock 组合联合 EV 为负（任9 抽水后常态）→ 保守档诚实 ¥0
	await within(conservative).findByText("¥0.00");
	expect(within(conservative).getByTestId("pool-tier-conservative-reason")).toHaveTextContent("建议不投");
});

test("active rollover pool wakes up banner, shows submit directly (paper-only), and displays share drift note", async () => {
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({
				...poolPeriodDetailFixture,
				pool_regime: "active",
				effective_return_ratio: 1.55,
				bonus_yuan: 6_000_000,
				share_snapshot_count: 3,
				state: {
					sales_amount: 20_000_000,
					rollover_in: 18_000_000,
					published_at: "2026-12-25T08:00:00Z",
					source: "agent",
				},
			}),
		),
	);
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	expect(screen.getByTestId("pool-active-banner")).toHaveTextContent("155.0%");
	expect(screen.getByTestId("pool-active-banner")).toHaveTextContent("18,000,000");
	expect(screen.getByTestId("pool-active-banner")).toHaveTextContent("6,000,000");
	expect(screen.getByTestId("pool-share-drift-note")).toHaveTextContent("已采集 3 期次赛前份额快照");
	expect(screen.queryByTestId("pool-dormant-shield")).toBeNull();
	expect(screen.getByTestId("pool-submit")).toBeVisible();
});

test("submit wires pool-slips as paper-only and reports the created slip", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// Rule U2: dormant 期默认隐藏提交主按钮，须显式展开研究草稿
	expect(screen.getByTestId("pool-dormant-shield")).toBeVisible();
	expect(screen.queryByTestId("pool-submit")).toBeNull();
	await userEvent.click(screen.getByTestId("pool-study-toggle"));

	// 不足 9 场：disabled + 说明
	const submit = screen.getByTestId("pool-submit");
	expect(submit).toBeDisabled();
	expect(submit).toHaveTextContent("任9 需 ≥9 场");

	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));
	// 票 01/07：按钮注数 = 后端预览读数（异步回读后 1 注；预览新鲜才放行）
	await waitFor(() => {
		expect(submit).toBeEnabled();
		expect(submit).toHaveTextContent("1 注 × ¥2");
	});

	let captured: {
		mode?: string;
		pool_period_id?: number | null;
		market_code?: string;
		picks?: Array<{ match_seq: number; selection_code: string }>;
	} = {};
	server.use(
		http.post("*/api/v1/pool-slips", async ({ request }) => {
			captured = (await request.json()) as typeof captured;
			return HttpResponse.json(
				{
					id: 902,
					mode: "paper",
					placed_at: null,
					note: null,
					created_at: "t",
					bet_count: 0,
					stake_total: 0,
					profit_total: 0,
					combination_count: 1,
					pool_stake_total: 2,
					quarantined_combinations: 0,
				},
				{ status: 201 },
			);
		}),
	);
	await userEvent.click(submit);
	// 票 01：提交结果带后端回读的组合数/金额（三方一致的回读面）
	expect(await screen.findByTestId("pool-submit-result")).toHaveTextContent("已建纸面池票 #902（1 注 × ¥2，合计 ¥2.00");
	// 提交载荷：mode=paper + 任9 Market + 官方池码（h→3/d→1/a→0）
	expect(captured.mode).toBe("paper");
	expect(captured.market_code).toBe("pick9");
	// 票 04：池票携带真实期次身份（详情视图 pool_period_id，替代硬编码 null）
	expect(captured.pool_period_id).toBe(poolPeriodDetailFixture.pool_period_id);
	expect(captured.picks?.[0]).toEqual({ match_seq: 1, selection_code: "3" });
});

test("ticket-level advice feeds ∏p×R/∏s−1 and degrades beyond nine picks (票 08)", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");
	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));
	const conservative = screen.getByTestId("pool-tier-conservative");

	// 恰 9 场单选：票级 EV = 0.65×∏(p/s)−1 = −38.0%（fixture 7×0.45/0.5 +
	// 2×0.48/0.34——与后端 ticket_view 镜像测试同一组数字，同输入同输出）
	await waitFor(() => {
		expect(within(conservative).getByTestId("pool-tier-conservative-reason")).toHaveTextContent("EV -38.0%");
	});

	// 超九场（复式按实际展开组合口径）：不出单一票级 EV——不套串关公式
	await userEvent.click(screen.getByTestId("pool-pick-10-h"));
	await waitFor(() => {
		expect(within(conservative).getByTestId("pool-tier-conservative-reason")).toHaveTextContent("缺 EV/赔率数据");
	});
});

test("submit gate holds while the preview for current picks is in flight (票 07)", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");
	await userEvent.click(screen.getByTestId("pool-study-toggle"));

	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));
	const submit = screen.getByTestId("pool-submit");
	// 9 场签名预览完成 → 按确认金额 1 注 ¥2 可提交
	await waitFor(() => {
		expect(submit).toBeEnabled();
		expect(submit).toHaveTextContent("1 注 × ¥2");
	});

	// 加选第 10 场：新签名预览挂起（旧占位仍示 1 注）→ 提交门不放行
	let release: (() => void) | undefined;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	server.use(
		http.post("*/api/v1/pool-slips/preview", async ({ request }) => {
			const body = (await request.json()) as { picks?: unknown[] };
			if ((body.picks?.length ?? 0) > 9) {
				await gate;
			}
			return HttpResponse.json({
				market_code: "pick9",
				combination_count: (body.picks?.length ?? 0) > 9 ? 10 : 1,
				stake_per_combination: 2,
				total_stake: (body.picks?.length ?? 0) > 9 ? 20 : 2,
				combinations_sha256: "preview-fixture",
			});
		}),
	);
	await userEvent.click(screen.getByTestId("pool-pick-10-h"));
	expect(submit).toBeDisabled();
	expect(submit).toHaveTextContent("预览更新中");
	expect(screen.getByTestId("pool-preview-status")).toHaveTextContent("未完成前不可提交");

	// 预览完成 → 按新金额 10 注 × ¥2 放行
	release?.();
	await waitFor(() => {
		expect(submit).toBeEnabled();
		expect(submit).toHaveTextContent("10 注 × ¥2");
	});
});

test("preview failure blocks submit with an honest error until retry recovers (票 07)", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");
	await userEvent.click(screen.getByTestId("pool-study-toggle"));
	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));
	const submit = screen.getByTestId("pool-submit");
	await waitFor(() => {
		expect(submit).toBeEnabled();
	});

	let fail = true;
	server.use(
		http.post("*/api/v1/pool-slips/preview", async ({ request }) => {
			const body = (await request.json()) as { picks?: unknown[] };
			const ten = (body.picks?.length ?? 0) > 9;
			if (fail && ten) {
				return HttpResponse.json({ detail: "preview down" }, { status: 500 });
			}
			return HttpResponse.json({
				market_code: "pick9",
				combination_count: ten ? 10 : 1,
				stake_per_combination: 2,
				total_stake: ten ? 20 : 2,
				combinations_sha256: "preview-fixture",
			});
		}),
	);
	await userEvent.click(screen.getByTestId("pool-pick-10-h"));
	await waitFor(() => {
		expect(submit).toBeDisabled();
		expect(submit).toHaveTextContent("预览失败");
	});
	expect(screen.getByTestId("pool-preview-status")).toHaveTextContent("旧金额不可提交");

	// 重试接 refetch：恢复后按新金额放行
	fail = false;
	await userEvent.click(screen.getByTestId("pool-preview-status-retry"));
	await waitFor(() => {
		expect(submit).toBeEnabled();
		expect(submit).toHaveTextContent("10 注 × ¥2");
	});
});

test("evidence cards render states with honest degradation (票 14 V1)", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	const section = screen.getByTestId("pool-evidence");
	expect(within(section).getByTestId("pool-evidence-caliber")).toHaveTextContent("不装懂");
	// 场 1：analyst 已复核 → 融合线概率 + 2 条情报 + JS 徽章
	const card1 = within(section).getByTestId("evidence-card-1");
	expect(card1).toHaveAttribute("data-state", "analyst_done");
	expect(card1).toHaveTextContent("胜 48% / 平 25% / 负 27%");
	await userEvent.click(within(card1).getByRole("button"));
	const detail1 = within(section).getByTestId("evidence-detail-1");
	expect(within(detail1).getAllByTestId("evidence-intel")).toHaveLength(2);
	expect(within(detail1).getByText(/JS 0.072/)).toHaveTextContent("已入复核");
	expect(within(detail1).getByTestId("evidence-state-1")).toHaveTextContent("analyst 已复核");
	// 场 6：无情报无产出 → 诚实降级（不出概率，仅官方份额）
	const card6 = within(section).getByTestId("evidence-card-6");
	expect(card6).toHaveAttribute("data-state", "no_intel");
	expect(card6).toHaveTextContent("概率 —（仅官方份额）");
	await userEvent.click(within(card6).getByRole("button"));
	expect(within(section).getByTestId("evidence-degraded-6")).toHaveTextContent("不装懂");
	expect(within(section).getByTestId("evidence-state-6")).toHaveTextContent("无情报无产出");
});

test("evidence cards cover scout state and no_forecast degradation (票 14 V1)", async () => {
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo/evidence-summary", () =>
			HttpResponse.json({
				period_no: "26999",
				market_code: "ttt14",
				generated_at: new Date().toISOString(),
				caliber: "证据卡 = 已存证工件渲染。",
				matches: [
					{
						match_seq: 2,
						fixture_id: 2,
						home_team: "利物浦",
						away_team: "曼城",
						league: "英超",
						kickoff_utc: new Date().toISOString(),
						forecast: {
							track: "llm",
							h: 0.36,
							d: 0.28,
							a: 0.36,
							issued_at: new Date().toISOString(),
							model_version: "glm:glm-5.3-flash",
							rationale: "双强对位平局权重上调",
							analyst: false,
						},
						intel_count: 1,
						intels: [
							{
								kind: "h2h",
								text: "近6次交锋主 3 胜",
								source: "fdhist:E0",
								collected_at: new Date().toISOString(),
							},
						],
						divergence: { js: 0.014, routed: false },
						state: "scout_done",
					},
					{
						match_seq: 3,
						fixture_id: 3,
						home_team: "维拉",
						away_team: "热刺",
						league: "英超",
						kickoff_utc: new Date().toISOString(),
						forecast: null,
						intel_count: 2,
						intels: [],
						divergence: { js: null, routed: false },
						state: "no_forecast",
					},
				],
			}),
		),
	);
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	const section = screen.getByTestId("pool-evidence");
	// scout 状态：LLM 轨概率 + 未路由 JS + 研判依据
	const card2 = within(section).getByTestId("evidence-card-2");
	expect(card2).toHaveAttribute("data-state", "scout_done");
	await userEvent.click(within(card2).getByRole("button"));
	expect(within(section).getByTestId("evidence-state-2")).toHaveTextContent("scout 已出概率");
	expect(within(section).getByText(/JS 0.014/)).toHaveTextContent("未路由");
	expect(within(section).getByTestId("evidence-detail-2")).toHaveTextContent("研判依据：双强对位");
	// no_forecast：有情报无产出 → 宁缺毋假降级文案
	const card3 = within(section).getByTestId("evidence-card-3");
	await userEvent.click(within(card3).getByRole("button"));
	expect(within(section).getByTestId("evidence-degraded-3")).toHaveTextContent("宁缺毋假");
});

test("evidence card section degrades honestly when the endpoint is missing (票 14 V1)", async () => {
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo/evidence-summary", () =>
			HttpResponse.json({ detail: "not found" }, { status: 404 }),
		),
	);
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	const section = screen.getByTestId("pool-evidence");
	const empty = await within(section).findByTestId("empty-state");
	expect(empty).toHaveAttribute("data-variant", "not-available");
	expect(empty).toHaveTextContent("证据卡暂不可用");
});

test("target reverse builds a plan and adopting applies picks", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 默认中档 ¥10000 → 任9 票面 + 建议注数 + 不承诺口径
	await userEvent.click(screen.getByTestId("pool-target-generate"));
	const result = await screen.findByTestId("pool-target-result");
	expect(result).toBeVisible();
	expect(screen.getByTestId("pool-target-ticket")).toHaveTextContent("中档票面（9 场）");
	const units = screen.getByTestId("pool-target-units");
	expect(units).toHaveTextContent(/建议 \d+ 注/);
	expect(units).toHaveTextContent("¥2/注");

	// 搏档：任9 + 场 5/2 冷替换（两候选整票增益并列，镜像后端元组降序 → 大场号先）
	await userEvent.selectOptions(screen.getByTestId("pool-target-risk"), "bold");
	await userEvent.click(screen.getByTestId("pool-target-generate"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-target-ticket")).toHaveTextContent("搏档票面（9 场）");
	});
	expect(screen.getByTestId("pool-target-ticket")).toHaveTextContent("第2场 胜→负");

	// 采用 → 9 场选择回填
	await userEvent.click(screen.getByTestId("pool-target-ticket-adopt"));
	expect(await screen.findByTestId("pool-target-message")).toHaveTextContent("已采用反推票面");
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 9/14");
});

test("panels degrade honestly on missing data and endpoint errors", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 缺数据票面：估值字段全 null + 无冷门变体 → 票行降级文案 + 空变体说明
	server.use(
		http.post("*/api/v1/pool/cold-variants", () =>
			HttpResponse.json({
				period_no: "26999",
				base: { picks: { "1": "h" }, swaps: [], hit_prob: null, est_odds: null, ev: null },
				variants: [],
				caliber: "缺份额/概率的票面估值不可得（诚实降级）。",
			}),
		),
		http.post("*/api/v1/pool/target-plan", () =>
			HttpResponse.json({
				period_no: "26999",
				risk: "balanced",
				ticket: { picks: { "1": "h" }, swaps: [], hit_prob: null, est_odds: null, ev: null },
				est_payout_per_unit: null,
				suggested_units: 0,
				target_reached: false,
				note: "所选场次有缺份额/概率数据，估计派彩不可得——注数建议为 0（诚实降级）。",
				caliber: "不承诺目标达成。",
			}),
		),
	);
	await userEvent.click(screen.getByTestId("pool-generate"));
	expect(await screen.findByTestId("pool-variants")).toBeVisible();
	expect(screen.getByTestId("pool-variant-base")).toHaveTextContent("命中率缺数据");
	expect(screen.getByTestId("pool-variants-empty")).toHaveTextContent("无整票增益冷门");
	await userEvent.click(screen.getByTestId("pool-target-generate"));
	expect(await screen.findByTestId("pool-target-result")).toBeVisible();
	expect(screen.getByTestId("pool-target-ticket")).toHaveTextContent("命中率缺数据");
	expect(screen.getByTestId("pool-target-units")).toHaveTextContent("缺数据");
	expect(screen.getByTestId("pool-target-units")).toHaveTextContent("0 注");

	// 端点错误：生成失败信息如实呈现（不崩、可重试）
	server.use(http.post("*/api/v1/pool/cold-variants", () => HttpResponse.error()));
	await userEvent.click(screen.getByTestId("pool-generate"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-generator-error")).toBeInTheDocument();
	});
});

test("cold generator produces greedy variants and adopting applies picks", async () => {
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 默认冷度 2；fixture 场 2/5 为冷门样本（客胜 p/s 1.89 压过基础向主胜 1.41，
	// 整票增益 ≈ +12%）。两候选增益并列——镜像后端元组降序（gain→seq），大场号 5 先换
	await userEvent.click(screen.getByTestId("pool-generate"));
	const variants = await screen.findByTestId("pool-variants");
	expect(screen.getByTestId("pool-variant-base")).toHaveTextContent("基础票（14 场）");
	const variant1 = within(screen.getByTestId("pool-variant-1"));
	expect(variant1.getByText(/1 处冷门/)).toBeVisible();
	expect(screen.getByTestId("pool-variant-1")).toHaveTextContent("第5场 胜→负");
	expect(screen.getByTestId("pool-variant-1")).toHaveTextContent("EV+12%");
	expect(screen.getByTestId("pool-variant-2")).toHaveTextContent("第2场");
	expect(screen.getByTestId("pool-variant-2")).toHaveTextContent("第5场");
	expect(variants).toBeVisible();

	// 采用变体 1 → 场 5 选择变为负（冷选项），其余保持基础票（场 2 仍主胜）
	await userEvent.click(screen.getByTestId("pool-variant-1-adopt"));
	expect(await screen.findByTestId("pool-generator-message")).toHaveTextContent("已采用变体 1");
	expect(screen.getByTestId("pool-pick-5-a")).toHaveAttribute("aria-pressed", "true");
	expect(screen.getByTestId("pool-pick-5-h")).toHaveAttribute("aria-pressed", "false");
	expect(screen.getByTestId("pool-pick-2-h")).toHaveAttribute("aria-pressed", "true");
});

test("backend-unavailable degrades honestly with dashed slots", async () => {
	server.use(http.get("*/api/v1/pool/periods", () => HttpResponse.error()));
	await renderAt("/markets/pool");

	const degraded = await waitFor(() => {
		const found = screen
			.getAllByTestId("empty-state")
			.filter((node) => node.getAttribute("data-variant") === "backend-unavailable");
		expect(found).toHaveLength(1);
		return found[0] as HTMLElement;
	});
	// 重试动作接 refetch（点击不炸）；无期次时槽位区与证据卡区块都不渲染
	await userEvent.click(within(degraded).getByRole("button", { name: "重试" }));
	expect(screen.queryByTestId("pool-slots")).toBeNull();
	expect(screen.queryByTestId("pool-evidence")).toBeNull();
});

test("empty period list degrades to an honest no-data state", async () => {
	server.use(http.get("*/api/v1/pool/periods", () => HttpResponse.json([])));
	await renderAt("/markets/pool");

	const empty = await waitFor(() => {
		const found = screen
			.getAllByTestId("empty-state")
			.filter((node) => node.getAttribute("data-variant") === "no-data");
		expect(found).toHaveLength(1);
		return found[0] as HTMLElement;
	});
	expect(empty).toHaveTextContent("尚无彩池期次数据");
	expect(screen.queryByTestId("pool-slots")).toBeNull();
});

test("agent-imported sales light up the sales block", async () => {
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({
				...poolPeriodDetailFixture,
				state: {
					sales_amount: 12345678.5,
					rollover_in: 654321.0,
					published_at: "2026-09-21T12:00:00Z",
					source: "agent",
				},
			}),
		),
	);
	await renderAt("/markets/pool");

	expect(await screen.findByText(/12,345,678\.5/)).toBeVisible();
	const sales = screen.getByTestId("pool-sales");
	expect(sales).toHaveTextContent("官方销量");
	expect(sales).toHaveTextContent("AI 代采");
	expect(sales).toHaveTextContent("12,345,678.5");
	expect(sales).toHaveTextContent("滚存转入");
	expect(screen.queryByTestId("pool-sales-agent-pending")).toBeNull();
});

test("partial period keeps dashed slots with an honest note", async () => {
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({
				...poolPeriodDetailFixture,
				matches: poolPeriodDetailFixture.matches.slice(0, 12),
			}),
		),
	);
	await renderAt("/markets/pool");

	await screen.findByTestId("pool-slot-1");
	const slots = screen.getByTestId("pool-slots");
	expect(within(slots).getAllByTestId(/^pool-slot-\d+$/)).toHaveLength(12);
	const empty = within(slots).getAllByTestId(/^pool-slot-empty-/);
	expect(empty).toHaveLength(2);
	expect(empty[0]).toHaveTextContent("源未发布或期次不完整");
});

test("sync run failure shows an error hint without breaking the page", async () => {
	server.use(http.post("*/api/v1/pool-sync/run", () => HttpResponse.json({ detail: "x" }, { status: 502 })));
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	await userEvent.click(screen.getByTestId("pool-sync-run"));
	expect(await screen.findByTestId("pool-sync-error")).toHaveTextContent("同步失败");
	expect(screen.getByTestId("pool-slot-1")).toBeVisible();
});

test("a pick without distribution data degrades the tier input honestly", async () => {
	// 场 1 无份额（预售期无人气）：预选含该场 → 联合赔率毒化 → 缺数据不给比例建议
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({
				...poolPeriodDetailFixture,
				matches: poolPeriodDetailFixture.matches.map((match) =>
					match.match_seq === 1
						? {
								...match,
								selections: match.selections.map((sel) => ({
									...sel,
									share: null,
									implied_odds: null,
									ev: null,
								})),
							}
						: match,
				),
			}),
		),
	);
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// 场 1 概率仍在（推荐可标）但无份额/赔率/EV
	const home = screen.getByTestId("pool-pick-1-h");
	expect(home).toHaveTextContent("45%");
	expect(home).not.toHaveTextContent("@");

	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));
	const conservative = screen.getByTestId("pool-tier-conservative");
	await waitFor(() => {
		expect(within(conservative).getByTestId("pool-tier-conservative-reason")).toHaveTextContent("缺 EV/赔率数据");
	});
});

test("submit failure reports the error honestly without crashing", async () => {
	server.use(http.post("*/api/v1/pool-slips", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");
	await userEvent.click(screen.getByTestId("pool-study-toggle"));
	await userEvent.click(screen.getByTestId("pool-prefill-recommended"));

	await userEvent.click(screen.getByTestId("pool-submit"));
	expect(await screen.findByTestId("pool-submit-result")).toHaveTextContent("提交失败");
});

test("Ex-A3 & Ex-A9: ttt14 adoption submits 1-comb ttt14 (never 2,002 pick9), supports duplex/bankers, and records official payouts", async () => {
	const user = userEvent.setup();
	const postedSlips: Array<{
		market_code?: string;
		bankers?: number[];
		picks?: Array<{ match_seq: number; selection_code: string }>;
	}> = [];
	const postedPayouts: Array<Record<string, unknown>> = [];
	server.use(
		http.post("*/api/v1/pool-slips", async ({ request }) => {
			const body = (await request.json()) as (typeof postedSlips)[number];
			postedSlips.push(body);
			return HttpResponse.json(
				{
					id: 950 + postedSlips.length,
					mode: "paper",
					placed_at: null,
					note: null,
					created_at: "2026-12-27T01:00:00Z",
					bet_count: 0,
					stake_total: 0,
					profit_total: 0,
					combination_count: body.market_code === "ttt14" ? 1 : 9,
					pool_stake_total: body.market_code === "ttt14" ? 2 : 18,
					quarantined_combinations: 0,
					pool_market_code: body.market_code,
					pool_settlement_status: "pending_results",
				},
				{ status: 201 },
			);
		}),
		http.post("*/api/v1/pool-states", async ({ request }) => {
			postedPayouts.push((await request.json()) as Record<string, unknown>);
			return HttpResponse.json(
				{
					period_no: "26999",
					market_code: "pick9",
					imported: true,
					settled_slips: 1,
				},
				{ status: 201 },
			);
		}),
	);

	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");
	await user.click(screen.getByTestId("pool-study-toggle"));

	// 1. Ex-A3 主实例 1：切换至 14场胜负彩(ttt14)，生成并采用变体 -> 提交严格为 ttt14 1 注 ¥2.00
	await user.click(screen.getByTestId("pool-mode-ttt14"));
	await user.click(screen.getByTestId("pool-generate"));
	await screen.findByTestId("pool-variant-1-adopt");
	await user.click(screen.getByTestId("pool-variant-1-adopt"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-submit")).toBeEnabled();
		expect(screen.getByTestId("pool-submit")).toHaveTextContent("1 注 × ¥2");
	});
	await user.click(screen.getByTestId("pool-submit"));
	await waitFor(() => expect(postedSlips).toHaveLength(1));
	expect(postedSlips[0]?.market_code).toBe("ttt14");
	expect(postedSlips[0]?.picks).toHaveLength(14);

	// 2. Ex-A3 主实例 2：ttt14 第1、2场复式双选 -> 2 × 2 = 4 注
	await user.click(screen.getByTestId("pool-pick-1-d"));
	await user.click(screen.getByTestId("pool-pick-2-d"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("4 注");
	});

	// 3. Ex-A3 主实例 3：切至 pick9，7 胆单选 + 4 拖(含 1 双选) -> 6 注 / 9 注，最多 8 胆
	await user.click(screen.getByTestId("pool-mode-pick9"));
	// 清空至 11 场单选
	await user.click(screen.getByTestId("pool-prefill-recommended"));
	await user.click(screen.getByTestId("pool-pick-10-h"));
	await user.click(screen.getByTestId("pool-pick-11-h"));
	for (const seq of [1, 2, 3, 4, 5, 6, 7]) {
		await user.click(screen.getByTestId(`pool-banker-${seq}`));
	}
	await waitFor(() => {
		expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("6 注");
	});
	// 第 8 场拖码改双选 -> 9 注
	await user.click(screen.getByTestId("pool-pick-8-d"));
	await waitFor(() => {
		expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("9 注");
	});
	// 设第 8 胆后，第 9 胆按钮禁用（最多 8 胆）
	await user.click(screen.getByTestId("pool-banker-8"));
	expect(screen.getByTestId("pool-banker-9")).toBeDisabled();

	// 4. Ex-A9：官方奖级派彩录入表单提交并反馈自动结算结果
	await user.click(screen.getByTestId("pool-payout-toggle"));
	const firstPrizeInput = screen.getByTestId("pool-payout-first");
	await user.clear(firstPrizeInput);
	await user.type(firstPrizeInput, "12000");
	await user.click(screen.getByTestId("pool-payout-submit"));
	expect(await screen.findByTestId("pool-payout-feedback")).toHaveTextContent("已结算 1 张");
	expect(postedPayouts[0]).toMatchObject({
		period_no: "26999",
		market_code: "pick9",
		first_prize: 12000,
	});

	// 5. Ex-A9 ttt14 二等奖 + 无效场次序号解析 + 错误回退分支
	await user.click(screen.getByTestId("pool-mode-ttt14"));
	await user.type(screen.getByTestId("pool-payout-second"), "350");
	await user.type(screen.getByTestId("pool-payout-void"), "14, 12");
	await user.click(screen.getByTestId("pool-payout-submit"));
	await waitFor(() =>
		expect(postedPayouts[1]).toMatchObject({
			period_no: "26999",
			market_code: "ttt14",
			first_prize: 12000,
			second_prize: 350,
			void_match_seqs: [14, 12],
		}),
	);

	server.use(
		http.post("*/api/v1/pool-states", () => HttpResponse.json({ detail: "官方公告尚未发布" }, { status: 404 })),
	);
	await user.click(screen.getByTestId("pool-payout-submit"));
	expect(await screen.findByTestId("pool-payout-feedback")).toHaveTextContent("录入失败");
}, 20_000);

test("Ex-V4-9: diagnostic_proxy_share badge and actuarial evaluation panel display sensitivity and tiers", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({
				...poolPeriodDetailFixture,
				matches: poolPeriodDetailFixture.matches.map((match) => ({
					...match,
					selections: match.selections.map((sel) => ({
						...sel,
						share_source: "diagnostic_proxy_share",
						share_uncertainty: 0.15,
					})),
				})),
			}),
		),
		http.post("*/api/v1/pool/evaluate-slip", () =>
			HttpResponse.json({
				game: "ttt14",
				valuation_model: "actuarial",
				estimation_method: "exact",
				share_source: "diagnostic_proxy_share",
				combination_count: 2,
				multiple: 1,
				stake: 4,
				fund_1_base: 52_920_000,
				fund_1_bonus: 10_000_000,
				fund_2_base: 7_680_000,
				fund_2_bonus: 0,
				tier1_hit_prob: 0.0001,
				tier2_only_hit_prob: 0.002,
				tier1_expected_payout: 3.1,
				tier2_expected_payout: 1.4,
				expected_pre_tax_return: 4.5,
				expected_tax_withheld: 0.6,
				expected_after_tax_return: 3.9,
				roi: -0.025,
				downside_quantiles: { p05: 0, p25: 0, p50: 0, p75: 0, p95: 0 },
				ev_sensitivity_low: -0.18,
				ev_sensitivity_high: 0.14,
				tier1_states_evaluated: 2,
				tier2_states_evaluated: 54,
			}),
		),
	);
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	// Proxy badge visible
	expect(screen.getByTestId("pool-proxy-share-badge")).toHaveTextContent("diagnostic_proxy_share");
	expect(screen.getByTestId("pool-pick-1-h")).toHaveTextContent("诊断代理");

	// Switch to ttt14, fill 14 matches + duplex on match 1, evaluate
	await user.click(screen.getByTestId("pool-mode-ttt14"));
	await user.click(screen.getByTestId("pool-prefill-recommended"));
	await user.click(screen.getByTestId("pool-pick-1-d"));
	await user.clear(screen.getByTestId("pool-actuarial-rollover"));
	await user.type(screen.getByTestId("pool-actuarial-rollover"), "35000000");
	await user.clear(screen.getByTestId("pool-actuarial-bonus1"));
	await user.type(screen.getByTestId("pool-actuarial-bonus1"), "10000000");
	await user.click(screen.getByTestId("pool-actuarial-eval"));

	const result = await screen.findByTestId("pool-actuarial-result");
	expect(result).toHaveTextContent("一等期望 ¥3.10");
	expect(result).toHaveTextContent("二等期望 ¥1.40");
	expect(result).toHaveTextContent("期望扣税 ¥0.60");
	expect(result).toHaveTextContent("税后净期望 ¥3.90");
	expect(result).toHaveTextContent("diagnostic_proxy_share");
	expect(result).toHaveTextContent("-18.0% ~ 14.0%");
});

test("Ex-E7: wheel optimizer displays split-30 badge, ghost-favorite warning, 2002 skeleton, and adopts first ticket", async () => {
	const user = userEvent.setup();
	await renderAt("/markets/pool");
	await screen.findByTestId("pool-slot-1");

	await user.click(screen.getByTestId("pool-wheel-optimize"));

	const result = await screen.findByTestId("pool-wheel-result");
	expect(result).toHaveTextContent("#3 排平 30");
	expect(result).toHaveTextContent("#1 虚热鬼场");
	expect(screen.getByTestId("pool-wheel-skeleton")).toHaveTextContent("C(14,9) = 2002");
	expect(screen.getByTestId("pool-wheel-skeleton")).toHaveTextContent("已剔除鬼场：1");
	// Negative-EV default dormant period shows honest warning
	expect(screen.getByTestId("pool-wheel-warning")).toHaveTextContent("本期税后负期望（仅限探针/观望）");

	// Slot badges appear directly on the 14-match board
	expect(screen.getByTestId("pool-badge-split30-3")).toHaveTextContent("排平 30");
	expect(screen.getByTestId("pool-badge-ghost-1")).toHaveTextContent("虚热鬼场");

	// One-click adoption updates selected match picks
	await user.click(screen.getByTestId("pool-wheel-adopt"));
	expect(await screen.findByTestId("pool-wheel-message")).toHaveTextContent("已采用缩水票包首票");
	expect(screen.getByTestId("pool-pick-3-a")).toHaveAttribute("aria-pressed", "true");
	expect(screen.getByTestId("pool-pick-count")).toHaveTextContent("已选 9/14");
});
