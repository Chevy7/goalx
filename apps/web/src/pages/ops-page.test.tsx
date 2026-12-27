import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { workstationStore } from "../lib/workstation-store";
import { router } from "../router";

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

describe("Ops sentinel & append-only adjudication workbench (Ticket 10)", () => {
	it("renders degraded banner, publications, quarantine, disk, status-bar linkage, and dry-run alert test", async () => {
		const user = userEvent.setup();
		await renderAt("/ops");

		const banner = await screen.findByTestId("ops-overall-banner");
		expect(banner).toHaveTextContent("哨兵降级");
		expect(screen.getByTestId("ops-degraded-reasons")).toHaveTextContent("源T 夜班摘要");
		expect(screen.getByTestId("ops-publications-table")).toHaveTextContent("srct_silver_remat");
		expect(screen.getByTestId("ops-quarantine-card")).toHaveTextContent("1 件");
		expect(screen.getByTestId("ops-disk-card")).toHaveTextContent("82.4 GiB");

		await waitFor(() => {
			expect(workstationStore.getSnapshot().sentinelSummary.status).toBe("degraded");
			expect(screen.getByTestId("status-bar-sentinel")).toHaveTextContent("哨兵降级");
		});

		await user.click(screen.getByTestId("ops-alert-test-button"));
		expect(await screen.findByTestId("ops-alert-test-result")).toHaveTextContent("macOS: dry_run");
	});

	it("renders anchor coverage matrix with resolved bookmaker display names and raw cid tooltips on /ops?tab=anchors", async () => {
		await renderAt("/ops?tab=anchors");
		const table = await screen.findByTestId("ops-anchors-table");
		expect(table).toHaveTextContent("英超");
		expect(table).toHaveTextContent("90.0%");
		const cid177Header = within(table).getByTestId("anchor-col-cid177");
		expect(cid177Header).toHaveTextContent("平博 1X2 (Pinnacle)");
		expect(cid177Header).toHaveAttribute("title", "cid177");
		const cid47Header = within(table).getByTestId("anchor-col-cid47");
		expect(cid47Header).toHaveTextContent("平博亚盘 (Pinnacle AH)");
		expect(cid47Header).toHaveAttribute("title", "cid47");
	});

	it("Ex-A8: formats all /ops timestamps in Beijing +08:00, collapses right dock on /ops & /lab, and handles coalesced manual recovery", async () => {
		const { http, HttpResponse } = await import("msw");
		const { server } = await import("../mocks/server");
		const user = userEvent.setup();

		// 先把全局坞状态置为展开，验证进入 /ops 时右侧上下文坞默认收起（且可按需展开）
		workstationStore.setDockOpen(true);
		await renderAt("/ops");

		const banner = await screen.findByTestId("ops-overall-banner");
		expect(screen.getByTestId("dock-toggle")).toHaveAttribute("aria-label", "展开上下文坞");
		// 2026-12-25T12:00:00+00:00 -> 北京时间 2026-12-25 20:00:00 +08:00，零裸 UTC Z/+00:00
		expect(banner).toHaveTextContent("2026-12-25 20:00:00 +08:00");
		const sentinelPanel = screen.getByTestId("ops-panel-sentinel");
		expect(sentinelPanel.textContent).not.toContain("+00:00");
		expect(sentinelPanel.textContent).not.toMatch(/\d{2}:\d{2}:\d{2}Z/u);

		// 第一次触发：正常执行
		await user.click(screen.getByTestId("ops-recover-sync_results"));
		expect(await screen.findByTestId("ops-recovery-feedback")).toHaveTextContent("执行完成");

		// 第二次并发冲突：服务端返回 already_running / coalesced
		server.use(
			http.post("*/api/v1/ops/recover/:action", ({ params }) =>
				HttpResponse.json({
					action: String(params["action"]),
					status: "already_running",
					coalesced: true,
					duration_ms: 0,
					message: "同名后台定时任务正在运行，本次手动触发已幂等合并",
					ran_at: "2026-12-25T12:15:00Z",
					summary: {},
				}),
			),
		);
		await user.click(screen.getByTestId("ops-recover-sync_results"));
		const coalescedMsg = await screen.findByTestId("ops-recovery-feedback");
		expect(coalescedMsg).toHaveTextContent("already_running");
		expect(coalescedMsg).toHaveTextContent("2026-12-25 20:15:00 +08:00");

		// 服务端异常 502 时诚实提示失败原因
		server.use(
			http.post("*/api/v1/ops/recover/:action", () =>
				HttpResponse.json({ detail: "上游竞彩接口超时" }, { status: 502 }),
			),
		);
		await user.click(screen.getByTestId("ops-recover-ingest_jingcai"));
		await waitFor(() => expect(screen.getByTestId("ops-recovery-feedback")).toHaveTextContent("上游竞彩接口超时"));

		// 导航至 /lab（等待懒加载容器挂载完成）同样默认折叠右侧上下文坞，点击顶栏按钮可按需展开
		await router.navigate({ to: "/lab" });
		await screen.findByTestId("lab-tabs");
		expect(screen.getByTestId("dock-toggle")).toHaveAttribute("aria-label", "展开上下文坞");
		await user.click(screen.getByTestId("dock-toggle"));
		await waitFor(() => expect(screen.getByTestId("dock-toggle")).toHaveAttribute("aria-label", "收起上下文坞"));
	});

	it("renders 14-day identity ledger, submits append-only ruling, and blocks contradictory orientation", async () => {
		const user = userEvent.setup();
		await renderAt("/ops?tab=adjudication");

		const ledger = await screen.findByTestId("ops-identity-ledger-card");
		expect(ledger).toHaveTextContent("5/7");

		// 1. Contradictory confirm on same-direction asymmetric-score row (200001) is blocked
		await user.click(await screen.findByTestId("adj-select-200001"));
		expect(await screen.findByTestId("adj-contradiction-warning")).toHaveTextContent("否认换向");
		expect(screen.getByTestId("adj-submit-button")).toBeDisabled();

		// 2. Reversed pool_order / score_reversed row (109882) submits cleanly (append-only)
		await user.click(screen.getByTestId("adj-select-109882"));
		expect(screen.queryByTestId("adj-contradiction-warning")).not.toBeInTheDocument();
		await user.type(screen.getByTestId("adj-reason-input"), "足彩官方名单序核实主客反序");
		await user.type(screen.getByTestId("adj-evidence-input"), "manual-check-20261225");
		await user.click(screen.getByTestId("adj-submit-button"));

		expect(await screen.findByTestId("adjudication-feedback")).toHaveTextContent("已追加裁决");
		const history = await screen.findByTestId("adjudication-history-table");
		expect(within(history).getByText("109882")).toBeInTheDocument();
		// Zero in-place edit or delete buttons on historical rows
		expect(within(history).queryByRole("button", { name: /删除|编辑|修改/u })).not.toBeInTheDocument();
	});

	it("surfaces FastAPI 409 detail object on adjudication error and handles refetch failure", async () => {
		const { http, HttpResponse } = await import("msw");
		const { server } = await import("../mocks/server");
		const user = userEvent.setup();

		server.use(
			http.post("*/api/v1/ops/adjudications", () =>
				HttpResponse.json({ detail: "服务器拒绝：矛盾方向裁决" }, { status: 409 }),
			),
			http.post("*/api/v1/ops/alerts/test", () => HttpResponse.json({ detail: "smtp down" }, { status: 500 })),
		);

		await renderAt("/ops?tab=adjudication");
		await user.click(await screen.findByTestId("adj-select-109882"));
		await user.type(screen.getByTestId("adj-reason-input"), "测试服务端 409 透传");
		await user.type(screen.getByTestId("adj-evidence-input"), "ref-409");
		await user.click(screen.getByTestId("adj-submit-button"));
		expect(await screen.findByTestId("adjudication-feedback")).toHaveTextContent("服务器拒绝：矛盾方向裁决");

		await router.navigate({ to: "/ops", search: { tab: "sentinel" } });
		await user.click(await screen.findByTestId("ops-alert-test-button"));
		expect(await screen.findByTestId("ops-alert-test-error")).toBeInTheDocument();
	});

	it("flips status-bar sentinel to offline when a later refetch fails (Warning #13)", async () => {
		const { http, HttpResponse } = await import("msw");
		const { server } = await import("../mocks/server");

		await router.navigate({ to: "/ops" });
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		await waitFor(() => expect(workstationStore.getSnapshot().sentinelSummary.status).toBe("degraded"));
		expect(screen.getByTestId("status-bar-sentinel")).toHaveTextContent("哨兵降级");

		server.use(http.get("*/api/v1/ops/sentinel", () => HttpResponse.json({ detail: "offline" }, { status: 503 })));
		await queryClient.refetchQueries({ queryKey: ["ops", "sentinel"] });
		await waitFor(() => expect(screen.getByTestId("status-bar-sentinel")).toHaveTextContent("哨兵离线"));
	});

	it("renders alert findings, recent alerts, empty degraded tabs, and API error fallbacks", async () => {
		const { http, HttpResponse } = await import("msw");
		const { server } = await import("../mocks/server");

		server.use(
			http.get("*/api/v1/ops/sentinel", () =>
				HttpResponse.json({
					checked_at: "2026-12-25T12:00:00+00:00",
					overall_status: "alert",
					headline: "哨兵告警: 1 项失败",
					degraded_reasons: [],
					pending_adjudications: 0,
					findings: [{ fingerprint: "f1", severity: "critical", title: "remat 失败", body: "连续失败 3 次" }],
					publications: [
						{
							dataset: "srct_remat",
							status: "failed",
							ran_at: "2026-12-25T12:00:00+00:00",
							note: "",
							inputs: {},
							backlog: {},
						},
						{
							dataset: "gold",
							status: "deferred",
							ran_at: "2026-12-25T11:00:00+00:00",
							note: "mem",
							inputs: {},
							backlog: {},
						},
					],
					watermarks: [
						{
							job_key: "srct-remat",
							last_started_at: null,
							last_succeeded_at: null,
							last_status: "failed",
							last_error: "oom",
							missed_runs: 2,
							updated_at: "2026-12-25T12:00:00+00:00",
						},
					],
					quarantine: { status: "degraded", total: null, bronze_count: null, raw_count: null, recent: [] },
					disk: { path: "/tmp", free_gib: 10.2, total_gib: 100, threshold_gib: 25, status: "low" },
					channels: { macos_enabled: false, smtp_configured: true },
					recent_alerts: [
						{
							id: 1,
							fingerprint: "f1",
							kind: "alert",
							severity: "critical",
							title: "remat 失败",
							body: "err",
							macos_delivery: "skipped_disabled",
							email_delivery: "sent",
							created_at: "2026-12-25T12:00:00+00:00",
						},
					],
				}),
			),
			http.get("*/api/v1/ops/anchors", () =>
				HttpResponse.json({
					status: "degraded",
					degraded_reason: "no_fixtures_in_window",
					checked_at: "2026-12-25T12:00:00+00:00",
					weekly_axes: [],
					competitions: [],
				}),
			),
			http.get("*/api/v1/ops/identity/ledger", () =>
				HttpResponse.json({
					status: "degraded",
					degraded_reason: "identity_ledgers_missing",
					through_day: "2026-12-24",
					consecutive_green: 0,
					target_days: 7,
					weekend_covered: false,
					closure_ready: false,
					recompute_consistent: null,
					cutover_status: "pending_recompute",
					days: [{ day: "2026-12-24", present: true, green: false, problems: ["missed_run"], gates: {} }],
				}),
			),
			http.get("*/api/v1/ops/adjudications", () =>
				HttpResponse.json({
					status: "degraded",
					degraded_reason: "jc_srct_catalog_missing",
					items: [],
					history: [],
				}),
			),
		);

		await renderAt("/ops");
		expect(await screen.findByTestId("ops-overall-banner")).toHaveTextContent("哨兵告警");
		expect(screen.getByTestId("ops-recent-alerts-table")).toHaveTextContent("remat 失败");
		expect(screen.getByTestId("ops-quarantine-card")).toHaveTextContent("不可读");
		expect(screen.getByTestId("ops-disk-card")).toHaveTextContent("10.2 GiB");

		await router.navigate({ to: "/ops", search: { tab: "anchors" } });
		expect(await screen.findByTestId("ops-anchors-degraded")).toBeInTheDocument();

		await router.navigate({ to: "/ops", search: { tab: "adjudication" } });
		expect(await screen.findByTestId("adjudication-degraded-banner")).toBeInTheDocument();
		expect(screen.getByTestId("ops-identity-ledger-card")).toHaveTextContent("降级");
	});

	it("renders honest API error fallbacks on all three /ops tabs", async () => {
		const { http, HttpResponse } = await import("msw");
		const { server } = await import("../mocks/server");
		server.use(
			http.get("*/api/v1/ops/sentinel", () => HttpResponse.json({ detail: "down" }, { status: 500 })),
			http.get("*/api/v1/ops/anchors", () => HttpResponse.json({ detail: "down" }, { status: 500 })),
			http.get("*/api/v1/ops/identity/ledger", () => HttpResponse.json({ detail: "down" }, { status: 500 })),
			http.get("*/api/v1/ops/adjudications", () => HttpResponse.json({ detail: "down" }, { status: 500 })),
		);
		await renderAt("/ops");
		expect(await screen.findByText("无法获取哨兵状态（降级）")).toBeInTheDocument();
		await router.navigate({ to: "/ops", search: { tab: "anchors" } });
		expect(await screen.findByText("无法读取尖锐锚覆盖矩阵")).toBeInTheDocument();
		await router.navigate({ to: "/ops", search: { tab: "adjudication" } });
		expect(await screen.findByText("无法读取身份日账")).toBeInTheDocument();
		expect(await screen.findByText("无法读取身份裁决队列")).toBeInTheDocument();
	});

	it("handles unlinked orientation warning, supersedes hint, and Pydantic validation array detail", async () => {
		const { http, HttpResponse } = await import("msw");
		const { server } = await import("../mocks/server");
		const user = userEvent.setup();

		server.use(
			http.get("*/api/v1/ops/adjudications", () =>
				HttpResponse.json({
					status: "ok",
					degraded_reason: null,
					items: [
						{
							jc_match_id: "300099",
							sid: null,
							league_jc: "英超",
							league_srct: "英超",
							season: "2026-2027",
							home_jc: "主A",
							away_jc: "客B",
							home_srct: null,
							away_srct: null,
							last_change_date: "2026-12-25",
							kickoff_date: null,
							status: "ambiguous",
							cause: "name_unresolved",
							score_check: null,
							strict: false,
							pool_order: null,
							score_reversed: false,
							orientation_swap: false,
							orientation_conflict: false,
							jc_score: null,
							srct_score: null,
							orientation_confirm_blocked: false,
							orientation_block_reason: null,
							active_rulings: {
								catalog_link: {
									id: 42,
									decision: "defer",
									reason: "old",
									decided_by: "op",
									decided_at: "2026-12-24T00:00:00+00:00",
								},
							},
						},
					],
					history: [],
				}),
			),
			http.post("*/api/v1/ops/adjudications", () =>
				HttpResponse.json({ detail: [{ msg: "字段校验失败" }] }, { status: 422 }),
			),
		);

		await renderAt("/ops?tab=adjudication");
		await user.click(await screen.findByTestId("adj-select-300099"));
		expect(await screen.findByTestId("adj-supersedes-hint")).toHaveTextContent("#42");

		// Blank inputs fail client-side validation
		await user.click(screen.getByTestId("adj-submit-button"));
		expect(await screen.findByTestId("adjudication-feedback")).toHaveTextContent("请填写裁决理由");

		// Switching to catalog_orientation + confirm on unlinked row warns & disables submit
		await user.selectOptions(screen.getByTestId("adj-kind-select"), "catalog_orientation");
		await user.selectOptions(screen.getByTestId("adj-decision-select"), "confirm");
		expect(await screen.findByTestId("adj-unlinked-warning")).toBeInTheDocument();
		expect(screen.getByTestId("adj-submit-button")).toBeDisabled();

		// Switch back to catalog_link + defer and trigger Pydantic 422 array detail
		await user.selectOptions(screen.getByTestId("adj-kind-select"), "catalog_link");
		await user.selectOptions(screen.getByTestId("adj-decision-select"), "defer");
		await user.type(screen.getByTestId("adj-reason-input"), "测试 422");
		await user.type(screen.getByTestId("adj-evidence-input"), "ref-422");
		await user.click(screen.getByTestId("adj-submit-button"));
		expect(await screen.findByTestId("adjudication-feedback")).toHaveTextContent("字段校验失败");
	});
});
